"""Index watch: is each page of the site really in Google, and if not, why?

Every night (and with ``seo index-check``) the pages Google should index (the latest crawl's 200 pages that are
not noindex and point at themselves as canonical) are looked up in Search Console's URL Inspection, free with
the site's Search Console connection. Each page is looked up again after a week; the homepage every night. The
quota is 2,000 lookups a day per property, so at most PER_NIGHT pages are checked a night.

The audit turns the answers into findings: a page Google has not indexed (with Google's own reason and what to do
about it), a page that was in Google and dropped out, and a page where Google chose a different main address
than the site's canonical.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone

from .config import utcnow

PER_NIGHT = 100        # lookups per site per run (Google allows 2,000 a day per property)
EVERY_DAYS = 7         # look a page up again after this many days (the homepage every run)
FRESH_DAYS = 30        # the audit uses answers at most this old
NEW_PAGE_DAYS = 14     # a page first seen this recently is not reported as missing yet: Google needs time
PAUSE_S = 0.2          # between lookups (Google allows 600 a minute)

# Google's coverage words (lower case, matched as a part) -> what it means and what to do. First match wins.
REASONS = [
    ("crawled - currently not indexed",
     "Google read the page and decided not to show it. Usually the page looks thin, too like another page, or of "
     "little use on its own.",
     "Make the page clearly useful on its own: more of its own text, real details, and links to it from your "
     "important pages. Then ask Google to index it again in Search Console (URL Inspection > Request indexing)."),
    ("discovered - currently not indexed",
     "Google knows the address but has not read the page yet. Often the site has many weak pages, or few links "
     "point to this one.",
     "Link to the page from your homepage or a main page, keep it in the sitemap, and request indexing in Search "
     "Console."),
    ("url is unknown to google",
     "Google has never seen this address.",
     "Put the page in the sitemap, link to it from a page Google already knows, and request indexing in Search "
     "Console."),
    ("duplicate without user-selected canonical",
     "Google sees this page as a copy of another page and picked the other one.",
     "Add a canonical tag pointing at the page you want in Google, or make this page's content different."),
    ("duplicate, google chose different canonical",
     "Google sees this page as a copy and chose another page as the main one, against your canonical tag.",
     "Make the pages clearly different, or point the canonical at the page Google chose."),
    ("duplicate, submitted url not selected",
     "Google sees this page as a copy and shows another page instead.",
     "Make the content different, or point the canonical at the page Google shows."),
    ("excluded by 'noindex'",
     "Google saw a noindex instruction on this page, although our crawl did not. It may come from an old version "
     "of the page or an X-Robots-Tag header.",
     "Check the page and its headers for noindex, remove it if the page should be in Google, then request "
     "indexing."),
    ("blocked by robots.txt",
     "robots.txt stops Google from reading this page.",
     "Remove the rule in robots.txt that blocks this address."),
    ("soft 404",
     "Google thinks the page is an error or empty page, although it answers 200.",
     "Give the page real content, or let it answer 404 or redirect it if it is really gone."),
    ("blocked due to access forbidden", "Google was refused (403) when it tried to read the page.",
     "Let Googlebot through your firewall or security plugin."),
    ("blocked due to unauthorized", "The page asked Google for a login (401).", "Make the page public."),
    ("server error", "Your server answered Google with an error (5xx).",
     "Check the server or hosting: Google drops pages that keep failing."),
    ("redirect error", "Google could not follow the redirect.", "Fix the redirect: one step, to a live page."),
    ("page with redirect", "Google sees this address as a redirect.",
     "Link to and list the final address instead, or remove the redirect if the page should be here."),
    ("not found (404)", "Google got a 404 for this address.",
     "Check the page is live for Google; a firewall or a missing page on another server can cause this."),
]
GENERAL = ("Google has not indexed this page.",
           "Open the page in Search Console's URL Inspection for the full answer, fix what it names, then request "
           "indexing.")


def explain(coverage: str | None) -> tuple[str, str]:
    """(what it means, what to do) for Google's coverage words."""
    low = (coverage or "").lower()
    for part, means, todo in REASONS:
        if part in low:
            return means, todo
    return GENERAL


def is_indexed(row) -> bool:
    return (row["verdict"] or "").upper() in ("PASS", "PARTIAL")


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def candidates(conn: sqlite3.Connection, site) -> list[str]:
    """Pages Google should index, from the latest crawl: the homepage first, then the closest to the homepage."""
    from . import checks

    crawl = checks.latest_crawl(conn, site["id"])
    if crawl is None:
        return []
    rows = conn.execute(
        """SELECT p.url, s.* FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""",
        (crawl["id"],)).fetchall()
    home = crawl["start_url"]
    final = {r["url"]: r["final_url"] for r in rows}.get(home) or home  # http:// -> https:// and the like
    out = []
    for r in rows:
        if (r["status_code"] != 200 or r["error"] or r["final_url"] != r["url"]
                or not (r["content_type"] or "").startswith(("text/html", "application/xhtml"))):
            continue
        if checks._noindex(r) or (r["canonical"] and r["canonical"] != r["url"]):
            continue
        out.append(r)
    out.sort(key=lambda r: (r["url"] not in (home, final), r["depth"] if r["depth"] is not None else 99, r["url"]))
    return [r["url"] for r in out]


def due(conn: sqlite3.Connection, site, *, now: datetime | None = None, limit: int = PER_NIGHT) -> list[str]:
    """The pages to look up this run: never looked up first, then the oldest; the homepage every run."""
    now = now or datetime.now(timezone.utc)
    pages = candidates(conn, site)
    if not pages:
        return []
    last = {r["url"]: _when(r["checked_at"]) for r in conn.execute(
        "SELECT url, checked_at FROM index_status WHERE site_id = ?", (site["id"],))}
    home, rest = pages[0], pages[1:]
    stale = [u for u in rest if last.get(u) is None or last[u] < now - timedelta(days=EVERY_DAYS)]
    stale.sort(key=lambda u: (last.get(u) is not None, last.get(u) or now))
    return ([home] + stale)[:limit]


def record(conn: sqlite3.Connection, site, url: str, res: dict) -> dict:
    """Store one URL Inspection answer; remembers whether the page was ever indexed."""
    prev = conn.execute("SELECT * FROM index_status WHERE site_id = ? AND url = ?", (site["id"], url)).fetchone()
    indexed = (res.get("verdict") or "").upper() in ("PASS", "PARTIAL")
    was = int(bool(indexed or (prev and prev["was_indexed"])))
    with conn:
        conn.execute(
            """INSERT OR REPLACE INTO index_status (site_id, url, checked_at, verdict, coverage, indexing, fetch, robots,
                   last_crawl, google_canonical, user_canonical, was_indexed)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (site["id"], url, utcnow(), res.get("verdict"), res.get("coverage"), res.get("indexing"), res.get("fetch"),
             res.get("robots"), res.get("last_crawl"), res.get("google_canonical"), res.get("user_canonical"), was))
    return {"url": url, "indexed": indexed, "dropped": bool(prev and prev["was_indexed"] and not indexed),
            "coverage": res.get("coverage")}


def run(conn: sqlite3.Connection, site, session, *, limit: int = PER_NIGHT, inspect=None, now=None,
        pause: float = PAUSE_S) -> dict:
    """Look up the due pages of one site. Needs the site's Search Console property and a signed-in session."""
    from . import launch, verify

    if launch.preview_for(site):
        return {"skipped": "the site is in Launch Mode (not in Google yet)"}
    if not site["gsc_property"]:
        return {"skipped": "Search Console is not connected for this site"}
    if session is None and inspect is None:
        return {"skipped": "not signed in to Search Console"}
    inspect = inspect or (lambda url: verify.inspect_url(session, site["gsc_property"], url))
    urls = due(conn, site, now=now, limit=limit)
    done, errors = [], []
    for i, url in enumerate(urls):
        try:
            done.append(record(conn, site, url, inspect(url)))
        except Exception as exc:  # quota used up, no permission for the property, network: stop for tonight
            errors.append(f"{url}: {exc}"[:300])
            break
        if pause and i + 1 < len(urls):
            time.sleep(pause)
    out = {"checked": len(done), "not_indexed": sum(1 for d in done if not d["indexed"]),
           "dropped": [d["url"] for d in done if d["dropped"]]}
    if errors:
        out["error"] = errors[0]
    return out


def summary(conn: sqlite3.Connection, site) -> dict:
    """What Google says about the site's pages, from the stored answers."""
    rows = conn.execute("SELECT * FROM index_status WHERE site_id = ? ORDER BY url", (site["id"],)).fetchall()
    pages = candidates(conn, site)
    have = {r["url"]: r for r in rows}
    missing = [dict(url=r["url"], coverage=r["coverage"], checked_at=r["checked_at"], dropped=bool(r["was_indexed"]))
               for r in rows if r["url"] in set(pages) and not is_indexed(r)]
    return {"pages": len(pages), "checked": sum(1 for u in pages if u in have),
            "indexed": sum(1 for u in pages if u in have and is_indexed(have[u])),
            "not_indexed": missing, "last_check": max((r["checked_at"] for r in rows), default=None)}


def findings(conn: sqlite3.Connection, crawl, indexable_urls: set[str], home: str) -> list:
    """Audit findings from the stored answers (called by checks.evaluate)."""
    from .checks import Finding

    now = datetime.now(timezone.utc)
    first_seen = dict(conn.execute("SELECT url, first_seen FROM pages WHERE site_id = ?", (crawl["site_id"],)).fetchall())
    out = []
    for r in conn.execute("SELECT * FROM index_status WHERE site_id = ?", (crawl["site_id"],)):
        url = r["url"]
        checked = _when(r["checked_at"])
        if url not in indexable_urls or checked is None or checked < now - timedelta(days=FRESH_DAYS):
            continue
        g, u = (r["google_canonical"] or "").rstrip("/"), (r["user_canonical"] or "").rstrip("/")
        if not is_indexed(r):
            means, todo = explain(r["coverage"])
            if r["was_indexed"]:
                out.append(Finding("dropped_from_google", url, detail={
                    "google_says": r["coverage"], "means": means, "what_to_do": todo, "checked_at": r["checked_at"]}))
                continue
            seen = _when(first_seen.get(url))
            if seen and seen > now - timedelta(days=NEW_PAGE_DAYS) and url != home:
                continue  # a new page: Google needs a little time
            out.append(Finding("not_in_google", url, detail={
                "google_says": r["coverage"] or "not indexed", "means": means, "what_to_do": todo,
                "last_google_visit": r["last_crawl"], "checked_at": r["checked_at"]}))
        elif g and u and g != u:
            out.append(Finding("google_other_canonical", url, detail={"google_chose": r["google_canonical"],
                                                                     "your_canonical": r["user_canonical"]}))
    return out
