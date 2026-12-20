"""The approval queue: the product's core.

Lifecycle: pending -> approved | rejected -> published -> (rolled_back)
- Anyone (CLI, MCP/Claude, future AI jobs) may *create* a proposal.
- Only a human may approve/reject (CLI or desktop UI); the MCP server has no such tool,
  and the database trigger refuses approved/published without a human approval row.
- High-risk proposals also need a typed confirmation.
- Only approved proposals are published, through the site's adapter.
"""

from __future__ import annotations

import getpass
import json
import time
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass

from . import adapters, audit
from .adapters.base import SEO_FIELDS, AdapterError
from .config import utcnow
from .crawler import normalize_url

# Risk by change kind (master plan, "Approval, safety and data model").
KIND_RISK = {
    "meta_description": "low",
    "title": "medium",
    "h1": "medium",
    "schema_jsonld": "medium",
    "canonical": "high",
    "robots_meta": "high",
    "new_post": "medium",
    "internal_link": "low",
    "redirect": "high",
    # A set of code edits made by Claude Code on its own branch (scc.fixer); the diff is shown before approval.
    "code_change": "high",
}
# Issue codes a proposal of each kind can fix (used to link proposal -> issue).
KIND_FIXES = {
    "title": {"missing_title", "title_too_long", "title_too_short", "duplicate_title"},
    "meta_description": {"missing_meta_description", "meta_description_too_long",
                         "meta_description_too_short", "duplicate_meta_description"},
    "h1": {"missing_h1", "multiple_h1"},
    "schema_jsonld": {"invalid_jsonld", "homepage_no_entity_schema"},
    "canonical": {"canonical_missing", "canonical_to_bad_url", "canonical_elsewhere_in_sitemap"},
    "robots_meta": {"noindex_in_sitemap"},
    "redirect": {"broken_page"},
}
SNAPSHOT_FIELD = {"title": "title", "meta_description": "meta_description", "h1": "h1",
                  "canonical": "canonical", "robots_meta": "meta_robots"}
OPEN = ("draft", "pending", "approved")


class ProposalError(ValueError):
    pass


def human() -> str:
    try:
        return getpass.getuser()
    except Exception:  # pragma: no cover
        return "user"


def confirmation_phrase(p: sqlite3.Row | dict) -> str:
    return f"APPROVE {p['id']}"


@dataclass
class Validated:
    value: object
    stored: str


def _validate(kind: str, value) -> Validated:
    if kind not in KIND_RISK:
        raise ProposalError(f"unsupported kind {kind!r}; one of {sorted(KIND_RISK)}")
    if kind == "code_change":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ProposalError(f"code_change must be JSON: {exc}") from None
        if (not isinstance(value, dict) or not re.fullmatch(r"scc/fix-[0-9a-z-]+", str(value.get("branch", "")))
                or not re.fullmatch(r"[0-9a-f]{40}", str(value.get("commit", "")))):
            raise ProposalError("code_change needs the fix branch (scc/fix-...) and its full commit id")
        return Validated(value, json.dumps(value, ensure_ascii=False))
    if kind == "redirect":
        if isinstance(value, str):
            value = {"to": value} if not value.strip().startswith("{") else json.loads(value)
        if not isinstance(value, dict):
            raise ProposalError("redirect needs {'to': URL, 'status': 301}")
        to = str(value.get("to", "")).strip()
        status = int(value.get("status", 301))
        if status not in (301, 302, 307, 308):
            raise ProposalError("redirect status must be 301, 302, 307 or 308")
        if not (to.startswith("/") or normalize_url(to)):
            raise ProposalError("redirect target must be a site path (/new/) or an absolute URL")
        value = {"to": to if to.startswith("/") else normalize_url(to), "status": status}
        return Validated(value, json.dumps(value))
    if kind == "internal_link":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ProposalError(f"internal_link must be JSON: {exc}") from None
        if not isinstance(value, dict) or not str(value.get("anchor", "")).strip()                 or not normalize_url(str(value.get("target", ""))):
            raise ProposalError("internal_link needs anchor text and an absolute target URL")
        return Validated(value, json.dumps(value, ensure_ascii=False))
    if kind == "new_post":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ProposalError(f"new_post must be JSON: {exc}") from None
        if not isinstance(value, dict) or not all(str(value.get(k, "")).strip() for k in ("title", "slug", "body")):
            raise ProposalError("new_post needs title, slug and body")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", str(value["slug"])) or len(str(value["slug"])) > 100:
            raise ProposalError("new_post slug must be lowercase letters, digits and hyphens (it becomes a file name)")
        return Validated(value, json.dumps(value, ensure_ascii=False))
    if kind == "schema_jsonld":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ProposalError(f"schema_jsonld must be valid JSON: {exc}") from None
        if not isinstance(value, (dict, list)):
            raise ProposalError("schema_jsonld must be a JSON object or list")
        return Validated(value, json.dumps(value, ensure_ascii=False, indent=2))
    if not isinstance(value, str):
        raise ProposalError(f"{kind} must be text")
    value = value.strip()
    if kind == "canonical":
        norm = normalize_url(value)
        if not norm:
            raise ProposalError("canonical must be an absolute http(s) URL")
        value = norm
    if kind in ("title", "meta_description", "h1") and not value:
        raise ProposalError(f"{kind} cannot be empty")
    if kind == "title" and len(value) > 120:
        raise ProposalError("title over 120 characters; that's not a title")
    if kind == "meta_description" and len(value) > 320:
        raise ProposalError("meta description over 320 characters")
    return Validated(value, value)


def _decode(kind: str, stored: str | None):
    if stored is None:
        return None
    structured = ("schema_jsonld", "new_post", "internal_link", "redirect", "code_change")
    return json.loads(stored) if kind in structured else stored


def _get(conn: sqlite3.Connection, proposal_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None:
        raise ProposalError(f"no proposal #{proposal_id}")
    return row


def create(conn: sqlite3.Connection, site: sqlite3.Row, url: str, kind: str, value, *,
           reason: str, created_by: str, ai_model: str | None = None, redesign: bool = False) -> int:
    """Queue a change for human review. Never touches the website.

    redesign=True: a redirect for a page that is live on the old site but gone in the new build (Launch Mode
    redesigns). It still needs the owner's typed confirmation like every redirect."""
    v = _validate(kind, value)
    norm = normalize_url(url, site["base_url"])
    if not norm:
        raise ProposalError(f"not a URL: {url!r}")
    from .crawler import site_key

    if site_key(norm) != site_key(site["base_url"]):
        raise ProposalError(f"{norm} is not on {site['name']} ({site['base_url']}); changes can only "
                            "target the site's own pages")
    if kind == "redirect":
        to = _decode("redirect", v.stored)["to"]
        if to.startswith("http") and site_key(to) != site_key(site["base_url"]):
            raise ProposalError("a redirect can only send visitors to another page of the same site")
        if normalize_url(to, site["base_url"]) == norm:
            raise ProposalError("a redirect cannot point to itself")
    if kind == "internal_link":
        target = _decode("internal_link", v.stored)["target"]
        if site_key(target) != site_key(site["base_url"]):
            raise ProposalError("an internal link must point to a page of the same site")
    page = conn.execute("SELECT * FROM pages WHERE site_id = ? AND url = ?", (site["id"], norm)).fetchone()
    snap = None
    if page:
        snap = conn.execute("SELECT * FROM crawl_snapshots WHERE page_id = ? ORDER BY crawl_id DESC LIMIT 1",
                            (page["id"],)).fetchone()
    before = None
    if snap is not None and kind in SNAPSHOT_FIELD:
        before = snap[SNAPSHOT_FIELD[kind]]
    elif snap is not None and kind == "schema_jsonld":
        types = json.loads(snap["facts"] or "{}").get("schema_types")
        before = json.dumps({"existing_schema_types": types}) if types else None
    if kind in ("new_post", "internal_link"):
        before = None
    if kind == "redirect":
        if (not redesign and snap is not None and snap["status_code"] == 200 and snap["final_url"] == norm
                and not snap["error"]):
            raise ProposalError(f"{norm} is a live page (200); redirecting it would remove it. "
                                "Only broken URLs get redirects here.")
        before = f"returns {snap['status_code'] or snap['error']}" if snap is not None else None
    if before is not None and kind != "schema_jsonld" and str(before).strip() == v.stored:
        raise ProposalError("the proposed value equals the current one")

    issue = None
    if page:
        codes = KIND_FIXES.get(kind, set())
        issue = conn.execute(
            f"""SELECT id, code FROM issues WHERE site_id = ? AND page_id = ? AND resolved_at IS NULL
                AND code IN ({','.join('?' * len(codes))}) ORDER BY id LIMIT 1""",
            (site["id"], page["id"], *codes)).fetchone() if codes else None

    evidence = {"crawl_id": snap["crawl_id"] if snap else None,
                "issue_code": issue["code"] if issue else None}
    try:
        with conn:
            pid = conn.execute(
                """INSERT INTO proposals (site_id, page_id, issue_id, kind, risk, status, evidence,
                       before_value, after_value, ai_model, url, reason, created_by)
                   VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)""",
                (site["id"], page["id"] if page else None, issue["id"] if issue else None, kind,
                 KIND_RISK[kind], json.dumps(evidence), before, v.stored, ai_model, norm,
                 reason.strip() or None, created_by),
            ).lastrowid
    except sqlite3.IntegrityError:
        existing = conn.execute(
            f"SELECT id FROM proposals WHERE site_id = ? AND url = ? AND kind = ? AND status IN {OPEN}",
            (site["id"], norm, kind)).fetchone()
        raise ProposalError(f"proposal #{existing['id']} for {kind} on {norm} is already open; "
                            "reject it first or edit it when approving") from None
    audit.log(conn, "proposal.create", site_id=site["id"], actor=created_by,
              detail={"proposal_id": pid, "kind": kind, "url": norm, "risk": KIND_RISK[kind]})
    return pid


def list_(conn: sqlite3.Connection, site_id: int | None = None, status: str | tuple | None = "pending",
          ) -> list[sqlite3.Row]:
    sql = "SELECT p.*, s.name AS site FROM proposals p JOIN sites s ON s.id = p.site_id WHERE 1=1"
    args: list = []
    if site_id is not None:
        sql += " AND p.site_id = ?"
        args.append(site_id)
    if status:
        statuses = (status,) if isinstance(status, str) else tuple(status)
        sql += f" AND p.status IN ({','.join('?' * len(statuses))})"
        args.extend(statuses)
    sql += " ORDER BY CASE p.risk WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, p.id"
    return conn.execute(sql, args).fetchall()


KIND_LABEL = {
    "title": "Title tag", "meta_description": "Meta description", "h1": "Main heading (H1)",
    "schema_jsonld": "Structured data", "canonical": "Canonical URL", "robots_meta": "Robots meta",
    "new_post": "New blog post", "internal_link": "Internal link", "redirect": "Redirect",
    "code_change": "Code fixes",
}


def url_path(url: str | None) -> str:
    """'/services/?x=1' for 'https://site/services/?x=1': what an owner recognises as "the page"."""
    from urllib.parse import urlsplit

    if not url:
        return ""
    parts = urlsplit(url)
    if not parts.scheme:
        return url
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def describe(kind: str, value, site_base: str | None = None) -> str:
    """One plain-language line saying what a proposal would do (used by the CLI and the dashboard)."""
    from .crawler import site_key

    def short(u) -> str:  # same-site URLs as paths, others in full
        u = str(u or "")
        return url_path(u) if site_base and u.startswith("http") and site_key(u) == site_key(site_base) else u

    if isinstance(value, dict):
        if kind == "redirect":
            return f"{value.get('status', 301)} redirect to {short(value.get('to'))}"
        if kind == "internal_link":
            return f"link the words \"{value.get('anchor')}\" to {short(value.get('target'))}"
        if kind == "new_post":
            return f"\"{value.get('title')}\" ({len(str(value.get('body', '')).split())} words)"
        if kind == "code_change":
            files = value.get("files") or []
            refs = ", ".join(value.get("refs") or [])
            return (f"{len(files)} file(s) changed on branch {value.get('branch')}"
                    + (f" for {refs}" if refs else ""))
    if kind == "schema_jsonld" and isinstance(value, (dict, list)):
        nodes = value if isinstance(value, list) else value.get("@graph") if isinstance(value.get("@graph"), list) else [value]
        types = [str(n.get("@type")) for n in nodes if isinstance(n, dict) and n.get("@type")]
        return "JSON-LD: " + (", ".join(types) or "structured data")
    return "" if value is None else str(value)


def as_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["after_value"] = _decode(row["kind"], row["after_value"])
    d["label"] = KIND_LABEL.get(row["kind"], row["kind"])
    d["summary"] = describe(row["kind"], d["after_value"], row["url"])
    d["path"] = url_path(row["url"])
    d["evidence"] = json.loads(row["evidence"] or "{}")
    d["rollback_ref"] = json.loads(row["rollback_ref"]) if row["rollback_ref"] else None
    d["results"] = json.loads(row["results"]) if "results" in row.keys() and row["results"] else None
    d["field"] = SEO_FIELDS.get(row["kind"])
    return d


def approve(conn: sqlite3.Connection, proposal_id: int, *, decided_by: str,
            edited_value=None, typed_confirmation: str | None = None) -> sqlite3.Row:
    p = _get(conn, proposal_id)
    if p["status"] != "pending":
        raise ProposalError(f"proposal #{proposal_id} is {p['status']}, not pending")
    if p["risk"] == "high" and (typed_confirmation or "").strip() != confirmation_phrase(p):
        raise ProposalError(f"high-risk change: type exactly '{confirmation_phrase(p)}' to approve")
    after = p["after_value"]
    if edited_value is not None:
        after = _validate(p["kind"], edited_value).stored
    with conn:
        conn.execute(
            """INSERT INTO approvals (proposal_id, decision, typed_confirmation, decided_by)
               VALUES (?, ?, ?, ?)""",
            (proposal_id, "edited" if edited_value is not None else "approved", typed_confirmation, decided_by))
        conn.execute("UPDATE proposals SET status = 'approved', after_value = ?, updated_at = ? WHERE id = ?",
                     (after, utcnow(), proposal_id))
    audit.log(conn, "proposal.approve", site_id=p["site_id"], actor=decided_by,
              detail={"proposal_id": proposal_id, "edited": edited_value is not None})
    return _get(conn, proposal_id)


def approve_low_risk(conn: sqlite3.Connection, site_id: int, *, decided_by: str,
                     only: list[int] | None = None) -> list[int]:
    """Batch-approve pending low-risk proposals of a site (master plan: low = batch).

    `only` = the ids the owner was actually shown. A proposal an AI agent added a second later
    is not approved by a click that never displayed it.
    """
    ids = [r["id"] for r in list_(conn, site_id, "pending") if r["risk"] == "low"
           and (only is None or r["id"] in set(only))]
    for pid in ids:
        approve(conn, pid, decided_by=decided_by)
    return ids


def reject(conn: sqlite3.Connection, proposal_id: int, *, decided_by: str, reason: str) -> sqlite3.Row:
    p = _get(conn, proposal_id)
    if p["status"] not in ("pending", "approved"):
        raise ProposalError(f"proposal #{proposal_id} is {p['status']}; only pending/approved can be rejected")
    with conn:
        conn.execute("INSERT INTO approvals (proposal_id, decision, reason, decided_by) VALUES (?, 'rejected', ?, ?)",
                     (proposal_id, reason, decided_by))
        conn.execute("UPDATE proposals SET status = 'rejected', updated_at = ? WHERE id = ?", (utcnow(), proposal_id))
    audit.log(conn, "proposal.reject", site_id=p["site_id"], actor=decided_by,
              detail={"proposal_id": proposal_id, "reason": reason})
    return _get(conn, proposal_id)


def _site(conn: sqlite3.Connection, site_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()


@contextmanager
def site_lock(site_id: int, *, wait: float = 30.0):
    """One publish or rollback per site at a time, across the dashboard, CLI and scheduler.

    Two overlapping clicks must not both change the site: the second waits, then re-checks.
    """
    from .config import data_dir

    folder = data_dir() / "locks"
    folder.mkdir(exist_ok=True)
    path = folder / f"site-{site_id}.lock"
    deadline = time.monotonic() + wait
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > 600:  # left behind by a crashed process
                    path.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                raise ProposalError("another publish or rollback for this site is still running; "
                                    "try again in a moment") from None
            time.sleep(0.2)
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def publish(conn: sqlite3.Connection, proposal_id: int, *, actor: str, adapter=None) -> sqlite3.Row:
    """Apply an approved proposal to the site through its adapter (one at a time per site)."""
    p = _get(conn, proposal_id)
    with site_lock(p["site_id"]):
        return _publish(conn, proposal_id, actor=actor, adapter=adapter)


def _publish(conn: sqlite3.Connection, proposal_id: int, *, actor: str, adapter=None) -> sqlite3.Row:
    p = _get(conn, proposal_id)  # re-read under the lock: an overlapping click may have published it
    if p["status"] != "approved":
        raise ProposalError(f"proposal #{proposal_id} is {p['status']}; only approved proposals are published")
    site = _site(conn, p["site_id"])
    adapter = adapter or adapters.for_site(site)
    message = f"SEO proposal #{proposal_id}: {p['kind']} for {p['url']}"
    try:
        if p["kind"] == "redirect":
            from urllib.parse import urlsplit as _us
            rd = _decode("redirect", p["after_value"])
            result = adapter.add_redirect(_us(p["url"]).path or "/", rd["to"], rd["status"], message=message)
        elif p["kind"] == "internal_link":
            link = _decode("internal_link", p["after_value"])
            from urllib.parse import urlsplit as _us
            result = adapter.add_internal_link(p["url"], link["anchor"], _us(link["target"]).path or "/",
                                               message=message)
        elif p["kind"] == "code_change":
            fix = _decode("code_change", p["after_value"])
            if not hasattr(adapter, "apply_branch"):
                raise AdapterError("code changes can only be published to a site connected to its Git repository")
            refs = ", ".join(fix.get("refs") or [])
            result = adapter.apply_branch(fix["branch"], fix["commit"],
                                          message=f"SEO proposal #{proposal_id}: code fixes{f' ({refs})' if refs else ''}"
                                                  + "\n\n" + str(fix.get("summary") or "")[:3000])
        elif p["kind"] == "new_post":
            post = _decode("new_post", p["after_value"])
            result = adapter.create_draft(title=post["title"], body=post["body"],
                                          fields={"meta_description": post.get("description", "")},
                                          message=message, slug=post["slug"], meta=post)
        else:
            result = adapter.update_seo_fields(p["url"], {p["kind"]: _decode(p["kind"], p["after_value"])},
                                               message=message)
    except AdapterError as exc:
        with conn:
            conn.execute("INSERT INTO publish_events (proposal_id, action, adapter, ok, detail) "
                         "VALUES (?, 'publish', ?, 0, ?)", (proposal_id, adapter.name, str(exc)))
        audit.log(conn, "proposal.publish_failed", site_id=p["site_id"], actor=actor,
                  detail={"proposal_id": proposal_id, "error": str(exc)})
        raise
    live = getattr(result, "live", True)
    evidence = json.loads(p["evidence"] or "{}")
    evidence["live"] = live
    if not live:
        evidence["live_note"] = getattr(result, "live_note", "")
    with conn:
        conn.execute("INSERT INTO publish_events (proposal_id, action, adapter, external_ref, ok, detail) "
                     "VALUES (?, 'publish', ?, ?, 1, ?)",
                     (proposal_id, adapter.name, result.external_ref, result.detail))
        now = utcnow()
        # Results are only measured from the day a change is live: no live date, no measurement.
        conn.execute("UPDATE proposals SET status = 'published', rollback_ref = ?, updated_at = ?, published_at = ?, "
                     "evidence = ? WHERE id = ?",
                     (json.dumps(result.rollback_ref), now, now if live else None, json.dumps(evidence), proposal_id))
    audit.log(conn, "proposal.publish", site_id=p["site_id"], actor=actor,
              detail={"proposal_id": proposal_id, "external_ref": result.external_ref, "live": live})
    if live:
        _notify_indexnow(conn, site, p["url"])
    return _get(conn, proposal_id)


def _notify_indexnow(conn: sqlite3.Connection, site: sqlite3.Row, url: str) -> None:
    from . import indexnow

    try:
        indexnow.submit_for_site(conn, site, [url])
    except Exception as exc:  # never let a ping failure look like a publish failure
        audit.log(conn, "indexnow.error", site_id=site["id"], actor="engine", detail={"error": str(exc)})


def rollback(conn: sqlite3.Connection, proposal_id: int, *, actor: str, adapter=None) -> sqlite3.Row:
    p = _get(conn, proposal_id)
    with site_lock(p["site_id"]):
        return _rollback(conn, proposal_id, actor=actor, adapter=adapter)


def _rollback(conn: sqlite3.Connection, proposal_id: int, *, actor: str, adapter=None) -> sqlite3.Row:
    p = _get(conn, proposal_id)
    if p["status"] not in ("published", "measured"):
        raise ProposalError(f"proposal #{proposal_id} is {p['status']}; only published changes can be rolled back")
    site = _site(conn, p["site_id"])
    adapter = adapter or adapters.for_site(site)
    try:
        result = adapter.rollback(json.loads(p["rollback_ref"]),
                                  message=f"Roll back SEO proposal #{proposal_id}: {p['kind']} for {p['url']}")
    except AdapterError as exc:
        with conn:
            conn.execute("INSERT INTO publish_events (proposal_id, action, adapter, ok, detail) "
                         "VALUES (?, 'rollback', ?, 0, ?)", (proposal_id, adapter.name, str(exc)))
        raise
    with conn:
        conn.execute("INSERT INTO publish_events (proposal_id, action, adapter, external_ref, ok, detail) "
                     "VALUES (?, 'rollback', ?, ?, 1, ?)",
                     (proposal_id, adapter.name, result.external_ref, result.detail))
        conn.execute("UPDATE proposals SET status = 'rolled_back', updated_at = ? WHERE id = ?",
                     (utcnow(), proposal_id))
    audit.log(conn, "proposal.rollback", site_id=p["site_id"], actor=actor,
              detail={"proposal_id": proposal_id, "external_ref": result.external_ref})
    _notify_indexnow(conn, site, p["url"])
    return _get(conn, proposal_id)


def history(conn: sqlite3.Connection, proposal_id: int) -> dict:
    return {
        "approvals": [dict(r) for r in conn.execute(
            "SELECT decision, reason, typed_confirmation, decided_by, decided_at FROM approvals "
            "WHERE proposal_id = ? ORDER BY id", (proposal_id,))],
        "publish_events": [dict(r) for r in conn.execute(
            "SELECT action, adapter, external_ref, ok, detail, at FROM publish_events "
            "WHERE proposal_id = ? ORDER BY id", (proposal_id,))],
    }
