"""Hack watch: signs that someone else is using the site.

Hacked sites usually hide the hack from the owner. Two common kinds:
- the page shows spam (pills, casino, Japanese keyword pages) or sends visitors to another site only to Googlebot or
  only to people who arrive from a Google search, so the owner, who types the address, never sees it;
- spam pages or spam links are added to the site's own pages.

Every night (and with ``seo hack-check``) the homepage and a few key pages are opened three ways: as a normal
visitor, as a phone visitor coming from a Google search, and as Googlebot. The answers are compared. The crawl itself
is checked for spam pages and spam links (``spam_findings``). A word the site itself uses on its homepage (a casino
review site, a pharmacy) never counts as spam.

Limit: some hacks recognise Google by its network address, not by its name; those are only seen by Google itself
(Search Console > Security issues). Firewalls often refuse a visitor who claims to be Googlebot; that is normal and
not reported.
"""

from __future__ import annotations

import html as htmllib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from .config import utcnow

SPAM = re.compile(
    r"\b(viagra|cialis|levitra|kamagra|tadalafil|sildenafil|casino|baccarat|roulette|slot gacor|slot online|"
    r"judi online|togel|sbobet|poker online|payday loans?|replica (?:watch|watches|bags|handbags)|"
    r"buy (?:cheap )?followers|cheap (?:jordans|uggs|oakleys|louis vuitton))\b", re.I)
# Not on the list: words a real business can use about its own work (a counsellor writes about porn addiction).
KANA = re.compile(r"[\u3040-\u30ff]{3,}")   # Japanese kana: the "Japanese keyword hack"
FRESH_DAYS = 8       # the audit uses three-way checks at most this old (they run every night)
PAGES = 5            # homepage plus key pages opened per run
DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 "
              "Safari/537.36")
PHONE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 "
            "Mobile Safari/537.36")
GOOGLEBOT_UA = ("Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Mobile Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)")
VIEWS = {
    "visitor": {"User-Agent": DESKTOP_UA},
    "from_google": {"User-Agent": PHONE_UA, "Referer": "https://www.google.com/"},
    "googlebot": {"User-Agent": GOOGLEBOT_UA},
}


def spam_words(text: str, allowed: set[str] = frozenset()) -> list[str]:
    """Spam words in a text, without the ones the site itself uses (lower case, each once)."""
    found = {m.group(1).lower() for m in SPAM.finditer(text or "")}
    return sorted(w for w in found if w not in allowed)


def allowed_words(*texts: str) -> set[str]:
    """Spam words that the site itself uses on its homepage: they are its business, not spam."""
    return set(spam_words(" ".join(t or "" for t in texts)))


def _host(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def same_site(url: str, base: str) -> bool:
    h, b = _host(url), _host(base)
    return bool(h) and (h == b or h.endswith("." + b) or b.endswith("." + h))


def _text(html: str) -> tuple[str, str]:
    """(title, visible-ish text) of an HTML page, without scripts and styles."""
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    title = htmllib.unescape(re.sub(r"\s+", " ", m.group(1)).strip()) if m else ""
    body = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html or "", flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    return title, htmllib.unescape(re.sub(r"\s+", " ", body))[:300_000]


def fetch_views(url: str, *, transport=None) -> dict:
    """The page as a visitor, as a phone visitor from Google, and as Googlebot."""
    out = {}
    for name, headers in VIEWS.items():
        try:
            with httpx.Client(headers=headers, timeout=20, follow_redirects=True, transport=transport) as c:
                r = c.get(url)
            title, text = _text(r.text if "html" in r.headers.get("content-type", "") else "")
            out[name] = {"status": r.status_code, "final_url": str(r.url), "title": title, "text": text,
                         "redirects": [str(h.url) for h in r.history]}
        except httpx.HTTPError as exc:
            out[name] = {"error": type(exc).__name__}
    return out


def compare(url: str, base: str, views: dict, allowed: set[str]) -> list[dict]:
    """Problems found by comparing the three views of one page."""
    normal = views.get("visitor") or {}
    if normal.get("error") or not normal.get("status"):
        return []  # the page did not open normally: nothing to compare with
    problems = []
    seen_normal = set(spam_words(normal.get("title", "") + " " + normal.get("text", ""), allowed))
    kana_normal = bool(KANA.search(normal.get("title", "")))
    for name in ("from_google", "googlebot"):
        v = views.get(name) or {}
        if v.get("error") or not v.get("status"):
            continue
        if v["status"] in (401, 403, 429, 503) and name == "googlebot":
            continue  # firewalls refuse fake Googlebots: normal
        if not same_site(v["final_url"], base) and same_site(normal.get("final_url", url), base):
            problems.append({"kind": "hacked_redirect", "view": name, "goes_to": v["final_url"],
                             "via": v.get("redirects", [])[:5]})
            continue
        extra = sorted(set(spam_words(v.get("title", "") + " " + v.get("text", ""), allowed)) - seen_normal)
        kana = bool(KANA.search(v.get("title", ""))) and not kana_normal
        if extra or kana:
            problems.append({"kind": "cloaking", "view": name, "spam_words": extra, "japanese_title": kana,
                             "title_for_them": v.get("title", "")[:200], "title_for_you": normal.get("title", "")[:200]})
    return problems


def key_pages(conn: sqlite3.Connection, site, limit: int = PAGES) -> list[str]:
    from . import indexwatch

    return indexwatch.candidates(conn, site)[:limit]


def run(conn: sqlite3.Connection, site, *, transport=None, limit: int = PAGES) -> dict:
    """Open the key pages three ways and store what differs. Live sites only (not a Launch Mode preview)."""
    from . import checks, launch

    if launch.preview_for(site):
        return {"skipped": "the site is in Launch Mode (not live yet)"}
    crawl = checks.latest_crawl(conn, site["id"])
    if crawl is None:
        return {"skipped": "no crawl yet"}
    urls = key_pages(conn, site, limit)
    home = conn.execute(
        """SELECT s.title, s.meta_description, s.h1 FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
           WHERE s.crawl_id = ? AND p.url = ?""", (crawl["id"], urls[0] if urls else crawl["start_url"])).fetchone()
    allowed = allowed_words(*(home or ()), site["name"])
    found = []
    for url in urls:
        views = fetch_views(url, transport=transport)
        problems = compare(url, site["base_url"], views, allowed)
        brief = {k: {x: v.get(x) for x in ("status", "final_url", "title", "error")} for k, v in views.items()}
        with conn:
            conn.execute("INSERT OR REPLACE INTO hack_checks (site_id, url, checked_at, result) VALUES (?, ?, ?, ?)",
                         (site["id"], url, utcnow(), json.dumps({"problems": problems, "views": brief})))
        found += [{"url": url, **p} for p in problems]
    return {"checked": len(urls), "problems": found}


def alerts(result: dict) -> list[dict]:
    """Nightly alerts (shown and notified like a site going offline)."""
    out = []
    for p in result.get("problems") or []:
        who = "visitors from Google" if p["view"] == "from_google" else "Google"
        msg = (f"{p['url']}: {who} are sent to {p['goes_to']}" if p["kind"] == "hacked_redirect"
               else f"{p['url']}: {who} are shown spam you can't see ({', '.join(p['spam_words']) or 'Japanese text'})")
        out.append({"kind": p["kind"], "severity": "high", "message": "Possible hack. " + msg})
    return out


def findings(conn: sqlite3.Connection, crawl, rows, home_final: str) -> list:
    """Audit findings: the last three-way checks, plus spam pages and spam links in the crawl (checks.evaluate)."""
    from .checks import Finding

    out = []
    by_url = {r["url"]: r for r in rows}
    home = by_url.get(home_final)
    site = conn.execute("SELECT name FROM sites WHERE id = ?", (crawl["site_id"],)).fetchone()
    allowed = allowed_words(*((home["title"], home["meta_description"], home["h1"]) if home else ()),
                            site["name"] if site else "")
    since = (datetime.now(timezone.utc) - timedelta(days=FRESH_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in conn.execute("SELECT url, result FROM hack_checks WHERE site_id = ? AND checked_at >= ?",
                          (crawl["site_id"], since)):
        for p in json.loads(r["result"]).get("problems") or []:
            if p["kind"] in ("hacked_redirect", "cloaking"):
                out.append(Finding(p["kind"], r["url"], subject=p["view"], detail=p))
    home_kana = bool(KANA.search((home["title"] if home else "") or ""))
    for r in rows:
        if r["status_code"] != 200 or r["url"] == home_final:
            continue
        words = spam_words(f"{r['title'] or ''} {r['h1'] or ''}", allowed)
        kana = bool(KANA.search(r["title"] or "")) and not home_kana
        if words or kana:
            out.append(Finding("spam_pages", r["url"], detail={"title": (r["title"] or "")[:200], "spam_words": words,
                                                               "japanese_title": kana}))
    bad_links: dict[str, list] = {}
    for lk in conn.execute(
            """SELECT p.url src, l.to_url, l.anchor FROM links l JOIN pages p ON p.id = l.from_page_id
               WHERE l.crawl_id = ? AND l.internal = 0 AND l.anchor IS NOT NULL AND l.anchor != ''""", (crawl["id"],)):
        if spam_words(lk["anchor"], allowed):
            bad_links.setdefault(lk["src"], []).append({"anchor": lk["anchor"][:120], "to": lk["to_url"][:300]})
    for src, links in bad_links.items():
        out.append(Finding("spam_links_out", src, detail={"links": links[:10], "count": len(links)}))
    return out
