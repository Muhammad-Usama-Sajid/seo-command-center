"""Proof Trail: is a published change really on the live page, and has Google seen it since?

Every published proposal gets a receipt: approved -> published -> seen on the live page -> crawled by
Google (Search Console URL Inspection, when connected) -> result (14/30/90 days). "Published" alone can
mean a commit that never deployed, a cache that still serves the old page, or a theme that overrides
the field; this module looks at the real page.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from . import audit
from .config import USER_AGENT, http_problem, utcnow
from .crawler import normalize_url, parse_html, site_key

RECHECK_DAYS = 14   # keep checking a published change this long before calling it missing
INSPECT_API = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().casefold()


def _fetch(url: str, *, transport=None, follow: bool = True) -> httpx.Response:
    with httpx.Client(headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache", "Pragma": "no-cache"},
                      timeout=20, follow_redirects=follow, transport=transport) as c:
        return c.get(url)


def check_live(p: sqlite3.Row | dict, *, transport=None) -> dict:
    """Look at the live page for the published value. state: confirmed | missing | error | skipped."""
    from .proposals import _decode

    kind, url = p["kind"], p["url"]
    value = _decode(kind, p["after_value"])
    out = {"checked_at": utcnow(), "url": url, "kind": kind}
    if kind == "code_change":
        return {**out, **_check_code_change(value, transport=transport)}
    try:
        if kind == "redirect":
            r = _fetch(url, transport=transport, follow=False)
            loc = normalize_url(r.headers.get("location", ""), url) if r.headers.get("location") else None
            want = normalize_url(value["to"], url)
            ok = r.status_code in (301, 302, 307, 308) and loc == want
            return {**out, "state": "confirmed" if ok else "missing", "expected": f"{value['status']} -> {want}",
                    "found": f"{r.status_code}" + (f" -> {loc}" if loc else "")}
        if kind == "new_post":
            target = normalize_url(url)
            r = _fetch(target, transport=transport)
            return {**out, "state": "confirmed" if r.status_code == 200 else "missing", "expected": "page answers 200",
                    "found": str(r.status_code)}
        r = _fetch(url, transport=transport)
    except httpx.HTTPError as exc:
        return {**out, "state": "error", "found": http_problem(exc)}
    if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
        return {**out, "state": "error", "found": f"HTTP {r.status_code}"}
    page = parse_html(r.text[:5_000_000], str(r.url), site_key(url))
    if kind in ("title", "meta_description"):
        found = page["title"] if kind == "title" else page["meta_description"]
        ok = _norm(found) == _norm(value)
    elif kind == "h1":
        found = " | ".join(page["h1s"])
        ok = any(_norm(h) == _norm(value) for h in page["h1s"])
    elif kind == "canonical":
        found = page["canonical"]
        ok = normalize_url(value, url) == found
    elif kind == "robots_meta":
        found = page["meta_robots"]
        ok = {t.strip() for t in _norm(found).split(",") if t.strip()} == {t.strip() for t in _norm(value).split(",") if t.strip()}
    elif kind == "schema_jsonld":
        want = value.get("@type") if isinstance(value, dict) else None
        want = {want} if isinstance(want, str) else set(want or [])
        have = set(page["facts"].get("schema_types") or [])
        found = ", ".join(sorted(have)) or "no structured data"
        ok = bool(want) and want <= have
    elif kind == "internal_link":
        target = normalize_url(value["target"], url)
        links = [lk for lk in page["links"] if lk.url == target]
        found = "; ".join(f"{lk.anchor!r} -> {lk.url}" for lk in links[:3]) or "no link to the target"
        ok = any(_norm(lk.anchor) == _norm(value["anchor"]) for lk in links) or bool(links)
    else:
        return {**out, "state": "skipped", "found": "this kind is not checked"}
    expected = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)[:200]
    return {**out, "state": "confirmed" if ok else "missing", "expected": str(expected)[:300], "found": str(found or "")[:300]}


def _check_code_change(value: dict, *, transport=None) -> dict:
    """Code fixes: run the audit's own tests for each fixed finding on the live pages (planned when the fix was
    made, scc.rulefix.live_check)."""
    from . import rulefix

    checks = value.get("live_checks") or []
    if not checks:
        return {"state": "skipped", "found": "no live checks were planned for these fixes"}
    res = rulefix.live_check(checks, lambda u, follow: _fetch(u, transport=transport, follow=follow))
    failed = [r for r in res["results"] if not r["ok"]]
    found = f"{res['passed']} of {res['total']} checks passed on the live site"
    if failed:
        found += "; still failing: " + "; ".join(
            f"{r['code']} on {urlsplit(r['url']).path or '/'} ({r['found']})" for r in failed[:4])
    return {"state": res["state"], "expected": f"{res['total']} checks pass", "found": found[:600],
            "checks": res["results"][:30]}


def inspect_url(session, prop: str, url: str) -> dict:
    """Google's view of one URL (Search Console URL Inspection): indexed?, last crawl, Google's canonical."""
    r = session.post(INSPECT_API, json={"inspectionUrl": url, "siteUrl": prop}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"URL Inspection failed: HTTP {r.status_code} {r.text[:200]}")
    res = (r.json().get("inspectionResult") or {}).get("indexStatusResult") or {}
    return {"verdict": res.get("verdict"), "coverage": res.get("coverageState"), "last_crawl": res.get("lastCrawlTime"),
            "google_canonical": res.get("googleCanonical"), "user_canonical": res.get("userCanonical"),
            "robots": res.get("robotsTxtState"), "indexing": res.get("indexingState"), "fetch": res.get("pageFetchState")}


def _due(p: sqlite3.Row, now: datetime) -> bool:
    ev = json.loads(p["evidence"] or "{}")
    v = ev.get("verify") or {}
    if v.get("state") == "confirmed" and (v.get("google") or {}).get("crawled_after"):
        return False
    pub = datetime.fromisoformat((p["published_at"] or p["updated_at"]).replace("Z", "+00:00"))
    return now - pub <= timedelta(days=RECHECK_DAYS + 30)


def run(conn: sqlite3.Connection, *, site_id: int | None = None, proposal_id: int | None = None, transport=None,
        session=None, now: datetime | None = None) -> list[dict]:
    """Check published changes that are not proven yet. Called nightly and from the History screen."""
    now = now or datetime.now(timezone.utc)
    sql = "SELECT * FROM proposals WHERE status IN ('published', 'measured')"
    args: list = []
    if proposal_id is not None:
        sql += " AND id = ?"
        args.append(proposal_id)
    elif site_id is not None:
        sql += " AND site_id = ?"
        args.append(site_id)
    out = []
    for p in conn.execute(sql, args).fetchall():
        ev = json.loads(p["evidence"] or "{}")
        if ev.get("live") is False and p["kind"] != "new_post":
            continue  # the adapter already said it is not live (local commit, WordPress draft)
        if proposal_id is None and not _due(p, now):
            continue
        prev = ev.get("verify") or {}
        if prev.get("state") == "confirmed" and proposal_id is None:
            res = prev
        else:
            res = check_live(p, transport=transport)
            res["first_confirmed"] = prev.get("first_confirmed") or (res["checked_at"] if res["state"] == "confirmed" else None)
            pub = datetime.fromisoformat((p["published_at"] or p["updated_at"]).replace("Z", "+00:00"))
            if res["state"] == "missing":
                res["overdue"] = now - pub > timedelta(days=2)
        site = conn.execute("SELECT * FROM sites WHERE id = ?", (p["site_id"],)).fetchone()
        if res.get("state") == "confirmed" and site["gsc_property"] and session is not None:
            try:
                g = inspect_url(session, site["gsc_property"], p["url"])
                crawled = g.get("last_crawl")
                g["crawled_after"] = bool(crawled and p["published_at"] and crawled > p["published_at"])
                res["google"] = g
            except Exception as exc:  # inspection is a bonus; never block the check on it
                res["google_error"] = str(exc)[:200]
        ev["verify"] = res
        with conn:
            conn.execute("UPDATE proposals SET evidence = ? WHERE id = ?", (json.dumps(ev), p["id"]))
        out.append({"proposal_id": p["id"], "state": res["state"], "overdue": res.get("overdue", False)})
    if out:
        audit.log(conn, "verify.run", actor="scheduler" if proposal_id is None else "user",
                  detail={"checked": len(out), "missing": sum(1 for o in out if o["state"] == "missing")})
    return out


def receipt(p: sqlite3.Row | dict) -> list[dict]:
    """The steps of one change, each with a date or a reason it is not reached yet."""
    ev = json.loads(p["evidence"] or "{}")
    v = ev.get("verify") or {}
    g = v.get("google") or {}
    results = json.loads(p["results"] or "{}")
    last = results[max(results, key=int)] if results else None
    steps = [
        {"step": "published", "done": bool(p["published_at"]) or p["status"] in ("published", "measured"),
         "at": p["published_at"], "note": ev.get("live_note") if ev.get("live") is False else None},
        {"step": "on the live page", "done": v.get("state") == "confirmed", "at": v.get("first_confirmed"),
         "note": None if v.get("state") == "confirmed" else
         (f"Not found on the live page yet: expected {v.get('expected')!r}, found {v.get('found')!r}."
          if v.get("state") == "missing" else v.get("found") if v.get("state") == "error" else "Checked nightly.")},
        {"step": "crawled by Google", "done": bool(g.get("crawled_after")), "at": g.get("last_crawl") if g.get("crawled_after") else None,
         "note": None if g.get("crawled_after") else ("Google has not re-crawled the page since the change."
                                                      if g else "Needs Search Console (URL Inspection).")},
        {"step": "result", "done": bool(last and last.get("verdict") and last["verdict"] not in ("too little data", "no comparison")),
         "at": None, "note": (last.get("verdict_note") if last else "Measured 14, 30 and 90 days after publishing.")},
    ]
    return steps
