"""Broken-link building: dead links on other people's pages, where one of our pages is a fair replacement.

Give it pages that fit the site (a resources page, a guide, a supplier list, a blog that covers the topic). For each
page it reads the outgoing links, checks which are dead (404, 410 or a domain that no longer exists), and looks for
our page that covers what the dead link was about (its anchor text and address words against our titles and
headings). A good match becomes an outreach prospect (tactic "broken_link"): the owner gets a reason to write that
helps the other site too ("your link to X is dead; this page covers the same").

It only reads pages; it never contacts anyone. One page at a time, with our user agent, robots.txt respected.
"""

from __future__ import annotations

import re
import sqlite3
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from .config import USER_AGENT, http_problem
from .crawler import normalize_url, site_key

TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock here
MAX_LINKS = 150          # outgoing links checked per page
MIN_SCORE = 2            # topic words shared with our page
STOP = set("""a an and are as at be by for from how in into is it its of on or our that the their this to was we
what when where which who why will with you your page home index html htm php www com org net more read click here
link website site official""".split())


class LinkFinderError(ValueError):
    pass


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(w) > 2 and not w.isdigit() and w not in STOP}


def _allowed(client: httpx.Client, url: str) -> bool:
    parts = urlsplit(url)
    try:
        r = client.get(f"{parts.scheme}://{parts.netloc}/robots.txt")
    except httpx.HTTPError:
        return True
    if r.status_code != 200:
        return True
    rp = RobotFileParser()
    rp.parse(r.text.splitlines())
    return rp.can_fetch(USER_AGENT, url)


# Big platforms that hide pages from tools or answer them differently: a 404 there proves nothing.
UNSURE_HOSTS = ("books.google.", "google.com", "facebook.com", "instagram.com", "linkedin.com", "x.com",
                "twitter.com", "tiktok.com", "amazon.", "youtube.com", "pinterest.")
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 "
              "Safari/537.36")


def domain_exists(client: httpx.Client, host: str) -> bool | None:
    """Google Public DNS (DNS over HTTPS): False only for an official 'no such domain' (NXDOMAIN). A local lookup
    failure is not enough: a firewall or a busy router fails lookups for domains that exist."""
    try:
        r = client.get("https://dns.google/resolve", params={"name": host, "type": "A"}, timeout=10)
        status = r.json().get("Status")
    except (httpx.HTTPError, ValueError):
        return None
    return False if status == 3 else True if status == 0 else None


def dead(client: httpx.Client, url: str) -> str | None:
    """Why a link is dead ("404", "410", "domain gone"), or None when it works or we can't be sure."""
    host = (urlsplit(url).hostname or "").lower()
    if any(h in host for h in UNSURE_HOSTS):
        return None
    try:
        r = client.head(url)
        if r.status_code in (404, 410, 405, 403, 400, 501):  # ask again properly, as a browser would
            r = client.get(url, headers={"User-Agent": BROWSER_UA})
    except httpx.ConnectError:
        return "domain gone" if domain_exists(client, host) is False else None
    except httpx.HTTPError:
        return None  # a timeout proves nothing
    return str(r.status_code) if r.status_code in (404, 410) else None


def our_pages(conn: sqlite3.Connection, site) -> list[dict]:
    """Our live, indexable pages with their topic words (latest crawl)."""
    from . import indexwatch

    urls = set(indexwatch.candidates(conn, site))
    from .offpage import _live_pages

    out = []
    for r in _live_pages(conn, site["id"]):
        if r["url"] in urls:
            out.append({"url": r["url"], "title": r["title"] or "",
                        "words": _words(f"{r['title'] or ''} {r['h1'] or ''} {urlsplit(r['url']).path}")})
    return out


def best_match(anchor: str, dead_url: str, pages: list[dict]) -> tuple[dict | None, int]:
    want = _words(anchor) | _words(urlsplit(dead_url).path)
    best, score = None, 0
    for p in pages:
        s = len(want & p["words"])
        if s > score:
            best, score = p, s
    return (best, score) if score >= MIN_SCORE else (None, score)


def scan(conn: sqlite3.Connection, site, page_url: str, *, transport=None) -> dict:
    """Dead outgoing links on one page, each with our best replacement (if any)."""
    url = normalize_url(page_url)
    if not url:
        raise LinkFinderError(f"not a URL: {page_url!r}")
    if site_key(url) == site_key(site["base_url"]):
        raise LinkFinderError("that is our own site: give pages of other sites")
    pages = our_pages(conn, site)
    if not pages:
        raise LinkFinderError(f"crawl {site['name']} first: the tool needs to know your pages")
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=15, follow_redirects=True,
                      transport=transport or TRANSPORT) as c:
        if not _allowed(c, url):
            return {"page": url, "skipped": "robots.txt asks tools like ours not to read this page", "dead": []}
        try:
            resp = c.get(url)
        except httpx.HTTPError as exc:
            return {"page": url, "skipped": http_problem(exc), "dead": []}
        if resp.status_code != 200 or "html" not in resp.headers.get("content-type", "html"):
            return {"page": url, "skipped": f"HTTP {resp.status_code}", "dead": []}
        soup = BeautifulSoup(resp.content[:5_000_000], "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        own_page, ours = site_key(url), site_key(site["base_url"])
        links, seen = [], set()
        for a in soup.find_all("a", href=True):
            target = normalize_url(a["href"], str(resp.url))
            if not target or target in seen or not target.startswith(("http://", "https://")):
                continue
            if site_key(target) in (own_page, ours):
                continue  # their own pages, or already us
            seen.add(target)
            links.append((target, a.get_text(" ", strip=True)[:200]))
        found = []
        for target, anchor in links[:MAX_LINKS]:
            why = dead(c, target)
            if not why:
                continue
            match, score = best_match(anchor, target, pages)
            found.append({"dead_link": target, "anchor": anchor, "why": why,
                          "our_page": match["url"] if match else None, "our_title": match["title"] if match else None,
                          "score": score})
    return {"page": url, "title": title, "checked": min(len(links), MAX_LINKS), "dead": found}


def add_prospects(conn: sqlite3.Connection, site, result: dict) -> list[int]:
    """A page with at least one dead link we can replace becomes a broken_link prospect (once)."""
    from . import outreach

    fits = [d for d in result.get("dead") or [] if d["our_page"]]
    if not fits:
        return []
    notes = "; ".join(f"dead link {d['dead_link']} ('{d['anchor'] or 'no anchor text'}', {d['why']}): "
                      f"offer {d['our_page']}" for d in fits[:5])
    try:
        res = outreach.add_prospect(conn, site, result["page"], "broken_link", notes=notes, created_by="rules")
    except outreach.OutreachError:
        return []  # already a prospect
    return [res["id"]]
