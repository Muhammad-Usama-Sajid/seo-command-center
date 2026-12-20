"""Business citations checklist + NAP (name, address, phone) consistency.

A citation is a listing of the business on a directory (Google Business Profile, Clutch...).
The tool keeps the checklist and checks live listings show the same NAP as the site config;
signing up stays manual (most directories need the owner to verify by phone/email/postcard).
"""

from __future__ import annotations

import json
import re
import sqlite3

from . import audit, offpage
from .config import utcnow

DIRECTORIES = [
    ("Google Business Profile", "https://www.google.com/business/", "local"),
    ("Bing Places", "https://www.bingplaces.com/", "local"),
    ("Apple Business Connect", "https://businessconnect.apple.com/", "local"),
    ("LinkedIn company page", "https://www.linkedin.com/company/setup/new/", "trust"),
    ("Facebook page", "https://www.facebook.com/pages/create", "trust"),
    ("Clutch", "https://clutch.co/", "agency"),
    ("GoodFirms", "https://www.goodfirms.co/", "agency"),
    ("DesignRush", "https://www.designrush.com/", "agency"),
    ("Sortlist", "https://www.sortlist.com/", "agency"),
    ("Behance", "https://www.behance.net/", "portfolio"),
    ("Dribbble", "https://dribbble.com/", "portfolio"),
    ("Local chamber of commerce", None, "local"),
]
STATUSES = ("todo", "submitted", "live", "rejected", "not_relevant")


class CitationError(ValueError):
    pass


def init(conn: sqlite3.Connection, site: sqlite3.Row) -> int:
    now = utcnow()
    with conn:
        cur = conn.executemany(
            "INSERT OR IGNORE INTO citations (site_id, directory, notes, updated_at) VALUES (?, ?, ?, ?)",
            [(site["id"], name, f"{kind}; sign up: {url}" if url else kind, now) for name, url, kind in DIRECTORIES])
    return cur.rowcount


def update(conn: sqlite3.Connection, site: sqlite3.Row, directory: str, *, status: str | None = None,
           url: str | None = None, notes: str | None = None) -> None:
    if status and status not in STATUSES:
        raise CitationError(f"status must be one of {STATUSES}")
    row = conn.execute("SELECT id FROM citations WHERE site_id = ? AND lower(directory) = lower(?)",
                       (site["id"], directory)).fetchone()
    with conn:
        if row is None:
            conn.execute("INSERT INTO citations (site_id, directory, status, url, notes, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (site["id"], directory, status or "todo", url, notes, utcnow()))
        else:
            conn.execute("UPDATE citations SET status = COALESCE(?, status), url = COALESCE(?, url), "
                         "notes = COALESCE(?, notes), updated_at = ? WHERE id = ?",
                         (status, url, notes, utcnow(), row["id"]))
    audit.log(conn, "citations.update", site_id=site["id"], detail={"directory": directory, "status": status})


def nap(site: sqlite3.Row) -> dict:
    return json.loads(site["config"] or "{}").get("nap") or {}


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def check_nap(conn: sqlite3.Connection, site: sqlite3.Row) -> list[dict]:
    """For each live listing with a URL: does the page show our name, phone and city?"""
    want = nap(site)
    if not want.get("name"):
        raise CitationError("set the business name/phone/city first: seo site nap <site> --name ... --phone ... --city ...")
    out = []
    for c in conn.execute("SELECT * FROM citations WHERE site_id = ? AND status = 'live' AND url IS NOT NULL",
                          (site["id"],)).fetchall():
        chk = offpage.check_page(c["url"], site, brand=want["name"])
        detail: dict = {"name": chk.mentions > 0, "links_to_site": chk.live}
        if chk.error:
            detail = {"error": chk.error}
        else:
            import httpx

            from .config import USER_AGENT
            try:
                with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True,
                                  transport=offpage.TRANSPORT) as cl:
                    text = cl.get(c["url"]).text
            except httpx.HTTPError:
                text = ""
            if want.get("phone"):
                tail = _digits(want["phone"])[-9:]
                detail["phone"] = bool(tail) and tail in _digits(text)
            if want.get("city"):
                detail["city"] = want["city"].lower() in text.lower()
        ok = "error" not in detail and all(v for k, v in detail.items() if k != "links_to_site")
        with conn:
            conn.execute("UPDATE citations SET nap_ok = ?, nap_detail = ?, updated_at = ? WHERE id = ?",
                         (int(ok), json.dumps(detail), utcnow(), c["id"]))
        out.append({"directory": c["directory"], "url": c["url"], "nap_ok": ok, **detail})
    return out


def listing(conn: sqlite3.Connection, site_id: int) -> list[dict]:
    rows = conn.execute("SELECT * FROM citations WHERE site_id = ? ORDER BY "
                        "CASE status WHEN 'todo' THEN 0 WHEN 'submitted' THEN 1 WHEN 'live' THEN 2 ELSE 3 END, directory",
                        (site_id,)).fetchall()
    return [{**dict(r), "nap_detail": json.loads(r["nap_detail"]) if r["nap_detail"] else None} for r in rows]
