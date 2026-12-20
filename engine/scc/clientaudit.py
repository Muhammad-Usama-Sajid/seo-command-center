"""Client audits: the full website audit (HTML + PDF) for any address, without making it one of the owner's sites.

A client audit is stored as a site whose config says "client_audit": true. It is crawled once per audit and the
same report as for the owner's own sites is written (scores, findings, UI/UX review, roadmap). It never shows up in
the site picker, Setup, the nightly jobs or site watch, and nothing is ever published to it. "Run again" crawls
it afresh; "Delete" removes it and its stored data. If the owner later adds the same address as one of their own
websites, it simply becomes one (scc.setup.add_site).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading

from . import audit, sites
from .config import utcnow
from .crawler import normalize_url

DEFAULT_PAGES = 500
SPEED_PAGES = 3   # key pages speed-tested on a phone (Lighthouse on this PC, or Google's API with a key)
MAX_PAGES = 2000


class ClientAuditError(RuntimeError):
    pass


_jobs: dict[str, dict] = {}
_lock = threading.Lock()


def add(conn: sqlite3.Connection, address: str) -> dict:
    """The client site for an address: an earlier client audit of it, or a new one. Refuses the owner's own sites."""
    from . import setup

    try:
        found = setup.detect(address, taken={r["name"] for r in sites.list_sites(conn, clients=True)})
    except setup.SetupError as exc:
        raise ClientAuditError(str(exc)) from None
    for row in sites.list_sites(conn, clients=True):
        if normalize_url(row["base_url"]) == found["base_url"]:
            if sites.is_client_audit(row):
                return {"name": row["name"], "base_url": row["base_url"], "existing": True}
            raise ClientAuditError(f"{found['base_url']} is already one of your websites ({row['name']}). "
                                   "Make its audit under Reports.")
    sites.add_site(conn, found["name"], found["base_url"], found["platform"])
    sites.update_config(conn, found["name"], client_audit=True, client_added=utcnow())
    audit.log(conn, "client_audit.add", detail={"name": found["name"], "base_url": found["base_url"]})
    return {"name": found["name"], "base_url": found["base_url"], "existing": False}


def _client(conn: sqlite3.Connection, name: str):
    try:
        site = sites.get_site(conn, name)
    except Exception:
        raise ClientAuditError(f"no client audit called {name!r}") from None
    if not sites.is_client_audit(site):
        raise ClientAuditError(f"{name} is one of your own websites, not a client audit")
    return site


REVIEWERS = ("local", "claude", "none")  # who looks at the screenshots like a designer


def run(conn: sqlite3.Connection, name: str, *, pages: int = DEFAULT_PAGES, review: str = "local",
        pdf: bool = True, review_only: bool = False, speed: int = SPEED_PAGES, say=lambda m: None,
        transport=None) -> dict:
    """Crawl the client site afresh and write its website audit. Returns the report summary.
    review: "local" (Ollama on this PC, free), "claude" (Claude Code, the owner's plan) or "none".
    review_only: keep the last crawl and screenshots, only review the design again (e.g. with Claude) and rewrite.
    speed: how many key pages to speed-test on a phone (0: none)."""
    from . import audit_report, checks
    from .crawler import Crawler
    from .store import save_crawl

    if review not in REVIEWERS:
        raise ClientAuditError(f"review must be one of {', '.join(REVIEWERS)}")
    site = _client(conn, name)
    before = json.loads(site["config"] or "{}").get("client_last") or {}
    speed_error = None
    if review_only:
        if not before:
            raise ClientAuditError("there is no audit of this website yet: make one first")
        pages_read = before.get("pages_read")
    else:
        pages = max(1, min(int(pages), MAX_PAGES))
        say(f"Reading up to {pages} pages of {site['base_url']}")
        started = utcnow()
        result = asyncio.run(Crawler(site["base_url"], max_pages=pages, transport=transport).run())
        if not sites.exists(conn, site["id"]):
            raise ClientAuditError("this client audit was deleted while its pages were being read; nothing was saved")
        cid = save_crawl(conn, site["id"], result, started_at=started, max_pages=pages)
        pages_read = len(result.pages)
        speed_error = _speed(conn, site, speed, say) if speed > 0 else None
        checks.run_audit(conn, site["id"], cid)
    say("Writing the audit" + (" (screenshots and design review first)" if review != "none" else " (screenshots first)"))
    out = audit_report.save(conn, site, pdf=pdf, visual=True, design_review=review != "none", reviewer=review,
                            say=say)
    last = {"at": utcnow(), "overall": out.get("overall"), "findings": out.get("findings"),
            "pdf_path": out.get("pdf_path"), "html_path": out.get("html_path"), "pages_read": pages_read,
            "pdf_error": out.get("pdf_error"), "visual_error": out.get("visual_error"),
            "design_review": review != "none", "review": review if not (review_only and review == "none") else
            before.get("review", review),
            "reviewed_by": out.get("reviewed_by") or (before.get("reviewed_by") if review_only else None),
            "speed_error": speed_error,
            "since": out.get("since") if not review_only else before.get("since")}
    sites.update_config(conn, name, client_last=last)
    audit.log(conn, "client_audit.run", site_id=site["id"],
              detail={**{k: last[k] for k in ("overall", "findings", "pages_read", "reviewed_by")},
                      "review_only": review_only})
    return last


def _speed(conn: sqlite3.Connection, site, limit: int, say) -> str | None:
    """Speed-test the key pages (phone) so the audit's Performance section is measured. Never stops the audit."""
    from . import speed as speed_mod

    try:
        urls = speed_mod.pick_pages(conn, site, limit)
        results = speed_mod.test_site(conn, site, urls=urls, device="mobile",
                                      progress=lambda i, n, u: say(f"Speed test {i} of {n} (phone): {u}"))
    except Exception as exc:  # noqa: BLE001  (the audit goes on without speed)
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    bad = [r for r in results if r.error]
    return None if len(bad) < len(results) else (bad[0].error or "no speed result")[:300]


def start(name: str, **kw) -> bool:
    """run() in the background (the screen polls list_()). False when this client is already being audited."""
    from . import db

    with _lock:
        if (_jobs.get(name) or {}).get("running"):
            return False
        _jobs[name] = {"running": True, "started_at": utcnow(), "step": "Starting"}

    def say(msg: str) -> None:
        with _lock:
            _jobs[name]["step"] = msg

    def work() -> None:
        conn = db.connect()
        try:
            run(conn, name, say=say, **kw)
            with _lock:
                _jobs[name] = {"running": False, "finished_at": utcnow()}
        except Exception as exc:  # noqa: BLE001  (shown on the screen)
            with _lock:
                _jobs[name] = {"running": False, "finished_at": utcnow(),
                               "error": str(exc)[:400] if isinstance(exc, ClientAuditError)
                               else f"{type(exc).__name__}: {str(exc)[:300]}"}
        finally:
            conn.close()

    threading.Thread(target=work, name=f"scc-client-{name}", daemon=True).start()
    return True


def status(name: str) -> dict:
    with _lock:
        return dict(_jobs.get(name) or {"running": False})


def list_(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for s in sites.list_sites(conn, clients=True):
        if not sites.is_client_audit(s):
            continue
        cfg = json.loads(s["config"] or "{}")
        out.append({"name": s["name"], "url": s["base_url"], "added": cfg.get("client_added"),
                    "last": cfg.get("client_last"), "job": status(s["name"])})
    return sorted(out, key=lambda x: str((x["last"] or {}).get("at") or x["added"] or ""), reverse=True)


def delete(conn: sqlite3.Connection, name: str) -> dict:
    """Remove it and everything stored for it. Allowed while it runs: the run checks before saving anything."""
    _client(conn, name)
    out = sites.remove_site(conn, name)
    with _lock:
        _jobs.pop(name, None)
    return out
