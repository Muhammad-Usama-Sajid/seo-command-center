"""Off-page SEO (Phase 4): backlinks, lost-link recovery, link checks.

The tool never creates links on other sites. It imports what the free tools report
(Search Console, Bing Webmaster Tools, Ahrefs Webmaster Tools exports), finds links that
point at our broken pages, and proposes 301 redirects (high risk: they need a typed
confirmation). Link checks fetch one page at a time, politely, with our user agent.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from . import audit
from .config import USER_AGENT, http_problem, utcnow
from .crawler import normalize_url, site_key

TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock here


class OffpageError(ValueError):
    pass


# --------------------------------------------------------------------------- CSV import

SOURCE_HEADERS = ("linking page", "source url", "source page", "referring page", "referring page url",
                  "from url", "backlink", "source")
TARGET_HEADERS = ("target page", "target url", "linked page", "destination url", "to url", "target",
                  "url", "page")
ANCHOR_HEADERS = ("anchor text", "anchor")
COUNT_HEADERS = ("incoming links", "links", "backlinks", "link count")
RATING_HEADERS = ("domain rating", "dr")
TITLE_HEADERS = ("referring page title", "source title", "page title")
FIRST_SEEN_HEADERS = ("first seen", "first found", "discovered", "first crawled")
FLAG_HEADERS = {"nofollow": ("nofollow",), "sponsored": ("sponsored",), "ugc": ("ugc",)}
LINK_TYPE_HEADERS = ("link type", "rel")


def _exact(headers: list[str], wanted: tuple[str, ...]) -> int | None:
    normed = [_norm_header(h) for h in headers]
    return next((normed.index(w) for w in wanted if w in normed), None)


def _truthy(cell: str) -> bool:
    return cell.strip().lower() in ("true", "yes", "1", "y", "x")


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").strip().lower().replace("_", " "))


def _pick(headers: list[str], wanted: tuple[str, ...]) -> int | None:
    normed = [_norm_header(h) for h in headers]
    for w in wanted:                      # exact names first, in priority order
        if w in normed:
            return normed.index(w)
    for w in wanted:                      # then "contains"
        for i, h in enumerate(normed):
            if w in h:
                return i
    return None


def read_csv(path: str | Path) -> tuple[list[str], list[list[str]]]:
    return read_csv_bytes(Path(path).read_bytes())


def read_csv_bytes(raw: bytes) -> tuple[list[str], list[list[str]]]:
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise OffpageError("could not decode the file (expected UTF-8 or UTF-16 CSV)")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise OffpageError("the file has no data rows")
    return rows[0], rows[1:]


def _looks_like_url(cell: str, *, allow_path: bool = False) -> bool:
    """Guards against count columns ("12") or labels being read as addresses."""
    c = cell.strip().lower()
    return c.startswith(("http://", "https://")) or (allow_path and c.startswith("/"))


def import_backlinks(conn: sqlite3.Connection, site: sqlite3.Row, path: str | Path, *, origin: str = "csv",
                     data: bytes | None = None) -> dict:
    """Import a backlinks export. Accepts source->target pair exports (Bing, Ahrefs, GSC per-page)
    and target-only summaries (GSC "Top linked pages": target + incoming link count).
    `data` = the file's bytes (uploads from the dashboard); otherwise `path` is read."""
    headers, rows = read_csv_bytes(data) if data is not None else read_csv(path)
    si, ti = _pick(headers, SOURCE_HEADERS), _pick(headers, TARGET_HEADERS)
    # Counts need an exact header: "contains" would read Ahrefs' "External links" (the referring page's
    # outgoing links) as links to us.
    ai, ci = _pick(headers, ANCHOR_HEADERS), _exact(headers, COUNT_HEADERS)
    # Ahrefs (Webmaster Tools) export extras; exact header names only, so nothing is misread.
    ri, tti, fi, li = (_exact(headers, RATING_HEADERS), _exact(headers, TITLE_HEADERS),
                       _exact(headers, FIRST_SEEN_HEADERS), _exact(headers, LINK_TYPE_HEADERS))
    flags = {name: _exact(headers, names) for name, names in FLAG_HEADERS.items()}
    if ri is not None and origin == "csv":
        origin = "ahrefs"
    if ti is not None and si == ti:
        ti = None
    if ti is None and si is None:
        raise OffpageError(f"no link columns found; headers were: {headers}")
    own = site_key(site["base_url"])
    now = utcnow()
    added = updated = skipped = 0
    with conn:
        for r in rows:
            cell = lambda i: (r[i].strip() if i is not None and i < len(r) else "")  # noqa: E731
            source = normalize_url(cell(si)) if si is not None and _looks_like_url(cell(si)) else ""
            target = (normalize_url(cell(ti), site["base_url"])
                      if ti is not None and _looks_like_url(cell(ti), allow_path=True) else None)
            if target is None and source and site_key(source) == own:
                target, source = source, ""  # a one-column export of our own pages
            if not target or site_key(target) != own or (source and site_key(source) == own):
                skipped += 1                  # not a link *to* us from elsewhere
                continue
            if si is not None and not source and cell(si):
                skipped += 1
                continue
            count = int(re.sub(r"[^\d]", "", cell(ci)) or 1) if ci is not None else 1
            try:
                rating = float(cell(ri)) if ri is not None and cell(ri) else None
            except ValueError:
                rating = None
            attrs = {n for n, i in flags.items() if i is not None and _truthy(cell(i))}
            if li is not None:
                attrs |= {a for a in ("nofollow", "sponsored", "ugc") if a in cell(li).lower()}
            has_attrs = li is not None or any(i is not None for i in flags.values())
            found = cell(fi)[:10] if fi is not None and re.match(r"\d{4}-\d{2}-\d{2}", cell(fi)) else None
            exists = conn.execute("SELECT 1 FROM backlinks WHERE site_id = ? AND source_url = ? AND target_url = ?",
                                  (site["id"], source or "", target)).fetchone()
            conn.execute(
                """INSERT INTO backlinks (site_id, source_url, target_url, anchor, link_count, origin,
                       first_seen, last_seen, source_title, source_rating, link_attrs, found_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (site_id, source_url, target_url) DO UPDATE SET
                     last_seen = excluded.last_seen, link_count = excluded.link_count,
                     anchor = COALESCE(excluded.anchor, backlinks.anchor),
                     source_title = COALESCE(excluded.source_title, backlinks.source_title),
                     source_rating = COALESCE(excluded.source_rating, backlinks.source_rating),
                     link_attrs = COALESCE(excluded.link_attrs, backlinks.link_attrs),
                     found_at = COALESCE(backlinks.found_at, excluded.found_at)""",
                (site["id"], source or "", target, cell(ai) or None, count, origin, now, now,
                 cell(tti) or None, rating, ",".join(sorted(attrs)) if has_attrs else None, found))
            updated += bool(exists)
            added += not exists
    summary = {"file": str(path), "rows": len(rows), "added": added, "updated": updated, "skipped": skipped,
               "columns": {"source": headers[si] if si is not None else None,
                           "target": headers[ti] if ti is not None else None,
                           "anchor": headers[ai] if ai is not None else None,
                           "count": headers[ci] if ci is not None else None,
                           "domain_rating": headers[ri] if ri is not None else None}}
    audit.log(conn, "backlinks.import", site_id=site["id"], detail=summary)
    from .authority import snapshot
    snapshot(conn, site["id"])  # history point for the referring-domain trend
    return summary


# --------------------------------------------------------------------------- lost links

@dataclass
class LostTarget:
    target_url: str
    status: str                   # e.g. "404", "error", "410"
    links: int
    referring_domains: list[str]
    suggestion: str | None
    confidence: float
    why: str
    examples: list[str] = field(default_factory=list)


# Words that say nothing about a page's topic ("/old-pricing/" is about pricing, not about "old").
GENERIC_WORDS = {"html", "htm", "php", "aspx", "index", "www", "page", "pages", "post", "posts", "blog", "the",
                 "and", "for", "with", "our", "your", "old", "new", "copy", "test", "draft", "final", "temp", "home"}


def _slug_words(url: str) -> set[str]:
    path = urlsplit(url).path.lower()
    return {w for w in re.split(r"[^a-z0-9]+", path) if len(w) > 2 and not w.isdigit() and w not in GENERIC_WORDS}


def _live_pages(conn: sqlite3.Connection, site_id: int) -> list[sqlite3.Row]:
    crawl = conn.execute("SELECT id FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                         (site_id,)).fetchone()
    if not crawl:
        return []
    return conn.execute(
        """SELECT p.url, s.title, s.h1, s.meta_description, s.status_code, s.final_url, s.error,
                  s.content_type, s.meta_robots
           FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""", (crawl["id"],)).fetchall()


def best_destination(target: str, live: list[sqlite3.Row], home: str) -> tuple[str, float, str]:
    """Closest live page for a dead URL: same topic words > same section > homepage."""
    words = _slug_words(target)
    best, score, where = None, 0.0, ""
    for p in live:
        if not words:
            break
        strong = _slug_words(p["url"]) | {w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}", p["title"] or "")}
        weak = {w.lower() for w in re.findall(r"[A-Za-z0-9]{3,}",
                                              f"{p['h1'] or ''} {p['meta_description'] or ''}")}
        # A match in the URL or title counts fully; one only in the H1/description counts a little less.
        s = (len(words & strong) + 0.8 * len((words & weak) - strong)) / len(words)
        if s > score:
            best, score = p["url"], s
            where = "URL/title" if words & strong else "heading/description"
    if best and score >= 0.5:
        return best, round(min(1.0, 0.5 + score / 2), 2), f"same topic words in {where}"
    parts = [x for x in urlsplit(target).path.split("/") if x]
    live_urls = {p["url"] for p in live}
    for i in range(len(parts) - 1, 0, -1):
        parent = normalize_url("/" + "/".join(parts[:i]) + "/", home)
        if parent in live_urls or (parent and parent.rstrip("/") in live_urls):
            return parent if parent in live_urls else parent.rstrip("/"), 0.45, "closest live parent section"
    return home, 0.3, "no closer page; homepage (weak: Google may treat it as a soft 404)"


def check_status(urls: list[str]) -> dict[str, str]:
    """HTTP status of our own URLs (GET, no redirects followed)."""
    out = {}
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=False,
                      transport=TRANSPORT) as c:
        for u in urls:
            try:
                out[u] = str(c.get(u).status_code)
            except httpx.HTTPError as exc:
                out[u] = f"error ({type(exc).__name__})"
    return out


def lost_links(conn: sqlite3.Connection, site: sqlite3.Row, *, check_live: bool = False) -> list[LostTarget]:
    """Our URLs that other sites link to but that are broken now, with a redirect suggestion."""
    by_target: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM backlinks WHERE site_id = ?", (site["id"],)):
        by_target[r["target_url"]].append(r)
    if not by_target:
        return []
    live = _live_pages(conn, site["id"])
    crawled = {p["url"]: p for p in live}
    statuses: dict[str, str] = {}
    unknown = []
    for t in by_target:
        p = crawled.get(t)
        if p is None:
            unknown.append(t)
        elif p["error"]:
            statuses[t] = "error"
        else:
            statuses[t] = str(p["status_code"])
    if check_live and unknown:
        statuses.update(check_status(unknown))
    ok_pages = [p for p in live if p["status_code"] == 200 and p["final_url"] == p["url"] and not p["error"]
                and "noindex" not in (p["meta_robots"] or "").lower()
                and (p["content_type"] or "").startswith("text/html")]
    home = normalize_url(site["base_url"])
    out = []
    for t, rows in by_target.items():
        st = statuses.get(t)
        if st is None or not (st.startswith("4") or st.startswith("5") or st.startswith("error")):
            continue
        dest, conf, why = best_destination(t, ok_pages, home)
        domains = sorted({site_key(r["source_url"]) for r in rows if r["source_url"]})
        links = sum(r["link_count"] for r in rows)
        out.append(LostTarget(t, st, links, domains, dest, conf, why,
                              [r["source_url"] for r in rows if r["source_url"]][:5]))
    out.sort(key=lambda x: (-len(x.referring_domains), -x.links))
    return out


# --------------------------------------------------------------------------- link checks

@dataclass
class LinkCheck:
    page_url: str
    status: int | None
    links_to_us: list[dict]
    mentions: int
    title: str | None
    error: str | None = None

    @property
    def live(self) -> bool:
        return bool(self.links_to_us)


def check_page(page_url: str, site: sqlite3.Row, brand: str | None = None) -> LinkCheck:
    """Fetch one external page: does it link to us (and how), and does it mention the brand?"""
    url = normalize_url(page_url)
    if not url:
        raise OffpageError(f"not a URL: {page_url!r}")
    own = site_key(site["base_url"])
    try:
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True,
                          transport=TRANSPORT) as c:
            resp = c.get(url)
    except httpx.HTTPError as exc:
        return LinkCheck(url, None, [], 0, None, http_problem(exc))
    if "html" not in resp.headers.get("content-type", "html"):
        return LinkCheck(url, resp.status_code, [], 0, None, "not an HTML page")
    soup = BeautifulSoup(resp.content[:5_000_000], "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    found = []
    for a in soup.find_all("a", href=True):
        target = normalize_url(a["href"], str(resp.url))
        if target and site_key(target) == own:
            rel = a.get("rel") or []
            rel = rel.split() if isinstance(rel, str) else rel
            found.append({"href": target, "anchor": a.get_text(" ", strip=True)[:200],
                          "rel": " ".join(r.lower() for r in rel) or None})
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    mentions = 0
    if brand:
        text = soup.get_text(" ")
        mentions = len(re.findall(rf"(?<!\w){re.escape(brand)}(?!\w)", text, re.I))
    return LinkCheck(url, resp.status_code, found, mentions, title)


def record_link_check(conn: sqlite3.Connection, site: sqlite3.Row, chk: LinkCheck, *, origin: str = "outreach") -> None:
    now = utcnow()
    with conn:
        if chk.links_to_us:
            for link in chk.links_to_us:
                conn.execute(
                    """INSERT INTO backlinks (site_id, source_url, target_url, anchor, origin, first_seen, last_seen,
                           live, rel, last_checked) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                       ON CONFLICT (site_id, source_url, target_url) DO UPDATE SET live = 1, rel = excluded.rel,
                         last_checked = excluded.last_checked, last_seen = excluded.last_seen""",
                    (site["id"], chk.page_url, link["href"], link["anchor"], origin, now, now, link["rel"], now))
        else:
            conn.execute("UPDATE backlinks SET live = 0, last_checked = ? WHERE site_id = ? AND source_url = ?",
                         (now, site["id"], chk.page_url))
