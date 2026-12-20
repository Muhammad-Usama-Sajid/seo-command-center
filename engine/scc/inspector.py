"""Page inspector: everything about one URL, fetched live.

Indexability (status, robots.txt, meta robots, X-Robots-Tag, canonical), content (title,
description, headings, words, language), structured data (JSON-LD with required-field
checks), social tags, images, links, hreflang, HTTP headers, and optionally the page as a
browser renders it (to catch content that only appears after JavaScript runs).

The fetched page is data, never instructions: nothing here follows text found in it.
"""

from __future__ import annotations

import json
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from . import schema_rules as rules
from .config import USER_AGENT, http_problem
from .crawler import HTML_TYPES, MAX_BODY_BYTES, _rel, normalize_url, parse_html, site_key

TRANSPORT: httpx.BaseTransport | None = None  # tests swap in a MockTransport

HEADERS_SHOWN = ("content-type", "content-length", "content-encoding", "cache-control", "expires", "last-modified",
                 "etag", "vary", "x-robots-tag", "link", "strict-transport-security", "content-security-policy",
                 "x-frame-options", "x-content-type-options", "referrer-policy", "server", "location")

SOCIAL_NEEDED = ("og:title", "og:description", "og:image", "og:url", "og:type")


class InspectError(Exception):
    pass


def _client(timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=timeout, headers={"User-Agent": USER_AGENT},
                        transport=TRANSPORT, max_redirects=10)


# --------------------------------------------------------------------------- structured data

def structured_data(soup: BeautifulSoup) -> dict:
    items, errors = [], []
    for i, tag in enumerate(s for s in soup.find_all("script")
                            if (s.get("type") or "").strip().lower() == "application/ld+json"):
        raw = tag.string or tag.get_text() or ""
        try:
            data = json.loads(raw)
        except ValueError as exc:
            errors.append({"block": i + 1, "error": f"Not valid JSON: {exc}"[:200]})
            continue
        for node in rules.nodes(data):
            fields = sorted(k for k in node if not k.startswith("@"))[:30]
            items += [{**a, "block": i + 1, "fields": fields} for a in rules.analyze(node)]
    microdata = sorted({str(t.get("itemtype")).rsplit("/", 1)[-1] for t in soup.find_all(attrs={"itemtype": True})})
    return {"jsonld": items, "errors": errors, "microdata": microdata}


# --------------------------------------------------------------------------- the rest of the page

def _social(soup: BeautifulSoup) -> dict:
    og, tw = {}, {}
    for tag in soup.find_all("meta"):
        prop = (tag.get("property") or tag.get("name") or "").strip().lower()
        content = (tag.get("content") or "").strip()
        if prop.startswith("og:"):
            og.setdefault(prop, content)
        elif prop.startswith("twitter:"):
            tw.setdefault(prop, content)
    return {"open_graph": og, "twitter": tw, "missing": [k for k in SOCIAL_NEEDED if not og.get(k)]}


def _headings(soup: BeautifulSoup) -> list[dict]:
    return [{"level": int(h.name[1]), "text": h.get_text(" ", strip=True)[:200]}
            for h in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])][:150]


def _images(soup: BeautifulSoup, base: str) -> list[dict]:
    out = []
    for img in soup.find_all("img")[:300]:
        src = img.get("src") or img.get("data-src") or ""
        out.append({"src": urljoin(base, src) if src else None,
                    "alt": img.get("alt"),  # None = attribute missing, "" = decorative
                    "has_size": img.has_attr("width") and img.has_attr("height"),
                    "lazy": (img.get("loading") or "").lower() == "lazy"})
    return out


def _links(soup: BeautifulSoup, base: str, key: str) -> list[dict]:
    out = []
    for a in soup.find_all("a", href=True)[:1000]:
        url = normalize_url(a["href"].strip(), base) if a["href"].strip() and not a["href"].startswith("#") else None
        if not url:
            continue
        rel = _rel(a)
        anchor = a.get_text(" ", strip=True) or ((a.find("img", alt=True) or {}).get("alt") if a.find("img") else "") or ""
        out.append({"url": url, "anchor": anchor[:150], "internal": site_key(url) == key,
                    "nofollow": "nofollow" in rel, "sponsored": "sponsored" in rel, "ugc": "ugc" in rel})
    return out


def robots_allows(client: httpx.Client, url: str, agent: str = "Googlebot") -> dict:
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        resp = client.get(robots_url)
    except httpx.HTTPError as exc:
        return {"allowed": True, "note": f"robots.txt unreachable ({type(exc).__name__}); treated as allowed"}
    if resp.status_code != 200:
        return {"allowed": True, "note": f"no robots.txt (HTTP {resp.status_code})"}
    parser = RobotFileParser()
    parser.parse(resp.text.splitlines())
    ok = parser.can_fetch(agent, url)
    return {"allowed": ok, "note": "allowed by robots.txt" if ok else f"robots.txt blocks {agent}"}


def indexability(status: int | None, final_url: str | None, url: str, robots: dict, meta_robots: str | None,
                 x_robots: str | None, canonical: str | None, content_type: str | None) -> dict:
    reasons = []
    if status is None or status >= 400:
        reasons.append(f"returns HTTP {status}" if status else "could not be fetched")
    if final_url and final_url != url:
        reasons.append(f"redirects to {final_url}")
    if content_type and content_type not in HTML_TYPES:
        reasons.append(f"not an HTML page ({content_type})")
    if not robots["allowed"]:
        reasons.append(robots["note"])
    for where, value in (("meta robots", meta_robots), ("X-Robots-Tag header", x_robots)):
        v = (value or "").lower()
        if "noindex" in v or "none" in [s.strip() for s in v.split(",")]:
            reasons.append(f"{where} says noindex")
    target = final_url or url
    if canonical and canonical != target:
        reasons.append(f"canonical points to another URL ({canonical})")
    return {"indexable": not reasons, "reasons": reasons}


# --------------------------------------------------------------------------- rendering

def render(url: str, timeout_ms: int = 30_000) -> dict:
    """Load the page in headless Chromium and read what a browser (and Google's renderer) sees."""
    try:
        from playwright.sync_api import Error as PwError, sync_playwright
    except ImportError:
        return {"available": False, "note": "Install the render extra: pip install \"seo-command-center[render]\""}
    from . import speed

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except PwError:
                exe = speed.chrome_path()
                if not exe:
                    return {"available": False, "note": "No Chromium found (run: playwright install chromium)"}
                browser = p.chromium.launch(executable_path=exe)
            try:
                page = browser.new_page(user_agent=USER_AGENT)
                page.goto(url, wait_until="networkidle", timeout=timeout_ms)
                html = page.content()
                final = page.url
            finally:
                browser.close()
    except Exception as exc:  # timeouts, crashes: report, never raise into the caller
        return {"available": True, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    parsed = parse_html(html, final, site_key(final))
    return {"available": True, "title": parsed["title"], "meta_description": parsed["meta_description"],
            "canonical": parsed["canonical"], "meta_robots": parsed["meta_robots"], "h1s": parsed["h1s"],
            "word_count": parsed["word_count"], "links": len(parsed["links"]),
            "schema_types": parsed["facts"]["schema_types"]}


def compare_render(raw: dict, rendered: dict) -> list[str]:
    """What changes once JavaScript runs. Google renders, but late content is indexed later and AI crawlers often don't run JS."""
    if not rendered.get("available") or rendered.get("error"):
        return []
    out = []
    for key, label in (("title", "Title"), ("meta_description", "Meta description"), ("canonical", "Canonical"),
                       ("meta_robots", "Meta robots")):
        if (raw.get(key) or None) != (rendered.get(key) or None):
            out.append(f"{label} changes after JavaScript: {raw.get(key) or '(none)'!r} → {rendered.get(key) or '(none)'!r}")
    if raw.get("h1s") != rendered.get("h1s"):
        out.append(f"H1 changes after JavaScript: {raw.get('h1s') or '(none)'} → {rendered.get('h1s') or '(none)'}")
    rw, jw = raw.get("word_count") or 0, rendered.get("word_count") or 0
    if jw > max(50, rw * 1.5):
        out.append(f"Most text appears only after JavaScript ({rw} words in the HTML, {jw} rendered). "
                   "AI crawlers that don't run JavaScript see the smaller version.")
    if rendered.get("links", 0) > raw.get("links", 0) * 1.5 + 5:
        out.append(f"Links appear only after JavaScript ({raw.get('links', 0)} in the HTML, {rendered['links']} rendered).")
    added = sorted(set(rendered.get("schema_types") or []) - set(raw.get("schema_types") or []))
    if added:
        out.append(f"Structured data added by JavaScript: {', '.join(added)}")
    return out


# --------------------------------------------------------------------------- main entry

def inspect(url: str, *, do_render: bool = False) -> dict:
    target = normalize_url(url)
    if not target:
        raise InspectError(f"not a web address: {url!r}")
    with _client() as client:
        t0 = time.perf_counter()
        try:
            resp = client.get(target)
        except httpx.HTTPError as exc:
            raise InspectError(f"Could not open {target}: {http_problem(exc)}.") from None
        elapsed = int((time.perf_counter() - t0) * 1000)
        robots = robots_allows(client, target)

    final = normalize_url(str(resp.url))
    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower() or None
    body = resp.content[:MAX_BODY_BYTES]
    http = {"status": resp.status_code, "final_url": final, "response_ms": elapsed, "bytes": len(resp.content),
            "redirects": [{"url": str(r.url), "status": r.status_code} for r in resp.history],
            "http_version": resp.http_version, "content_type": ctype,
            "headers": {k: resp.headers[k][:500] for k in HEADERS_SHOWN if k in resp.headers}}
    report: dict = {"url": target, "http": http, "robots_txt": robots}
    if resp.status_code != 200 or ctype not in HTML_TYPES:
        report["indexability"] = indexability(resp.status_code, final, target, robots, None,
                                              resp.headers.get("x-robots-tag"), None, ctype)
        return report

    html = body.decode(resp.encoding or "utf-8", errors="replace")
    key = site_key(final or target)
    parsed = parse_html(html, final or target, key)
    soup = BeautifulSoup(html, "html.parser")
    base_tag = soup.find("base", href=True)
    base = urljoin(final or target, base_tag["href"]) if base_tag else (final or target)

    links = _links(soup, base, key)
    images = _images(soup, base)
    report["indexability"] = indexability(resp.status_code, final, target, robots, parsed["meta_robots"],
                                          resp.headers.get("x-robots-tag"), parsed["canonical"], ctype)
    report["content"] = {
        "title": parsed["title"], "title_length": len(parsed["title"] or ""),
        "meta_description": parsed["meta_description"], "meta_description_length": len(parsed["meta_description"] or ""),
        "h1s": parsed["h1s"], "headings": _headings(soup), "word_count": parsed["word_count"],
        "main_words": parsed["facts"].get("main_words"),
        "lang": parsed["facts"]["lang"], "viewport": parsed["facts"]["viewport"],
        "canonical": parsed["canonical"], "meta_robots": parsed["meta_robots"],
        "x_robots_tag": resp.headers.get("x-robots-tag"),
    }
    report["structured_data"] = structured_data(soup)
    report["social"] = _social(soup)
    report["images"] = {"total": len(images), "missing_alt": sum(1 for i in images if i["alt"] is None),
                        "missing_size": sum(1 for i in images if not i["has_size"]), "items": images[:100]}
    report["links"] = {"internal": sum(1 for x in links if x["internal"]),
                       "external": sum(1 for x in links if not x["internal"]),
                       "nofollow": sum(1 for x in links if x["nofollow"]), "items": links[:300]}
    report["hreflang"] = [{"lang": h[0], "url": h[1]} for h in parsed["facts"]["hreflang"]]
    report["mixed_content"] = parsed["facts"]["mixed_content"]
    if do_render:
        rendered = render(final or target)
        raw = {**report["content"], "links": len(parsed["links"]), "schema_types": parsed["facts"]["schema_types"]}
        report["rendered"] = {**rendered, "differences": compare_render(raw, rendered)}
    report["summary"] = summarize(report)
    return report


def summarize(r: dict) -> list[dict]:
    """The findings worth acting on, most serious first (severity: high / medium / low)."""
    out: list[dict] = []
    add = lambda sev, text: out.append({"severity": sev, "text": text})  # noqa: E731
    for reason in r["indexability"]["reasons"]:
        add("high", f"Not indexable: {reason}")
    c = r.get("content") or {}
    if not c.get("title"):
        add("high", "No title tag")
    elif not 30 <= c["title_length"] <= 60:
        add("low", f"Title is {c['title_length']} characters (aim for 30–60)")
    if not c.get("meta_description"):
        add("medium", "No meta description")
    elif not 70 <= c["meta_description_length"] <= 160:
        add("low", f"Meta description is {c['meta_description_length']} characters (aim for 70–160)")
    if len(c.get("h1s") or []) != 1:
        add("medium", f"{len(c.get('h1s') or [])} H1 headings (use exactly one)")
    if not c.get("viewport"):
        add("medium", "No mobile viewport tag")
    if not c.get("lang"):
        add("low", "No language set on the <html> tag")
    sd = r.get("structured_data") or {}
    for e in sd.get("errors", []):
        add("high", f"Structured data block {e['block']} is broken: {e['error']}")
    for item in sd.get("jsonld", []):
        if item["missing_required"]:
            add("medium", f"{item['type']} structured data is missing {', '.join(item['missing_required'])}")
    if sd and not sd.get("jsonld") and not sd.get("microdata"):
        add("low", "No structured data")
    soc = r.get("social") or {}
    if soc.get("missing"):
        add("low", f"Missing social tags: {', '.join(soc['missing'])}")
    im = r.get("images") or {}
    if im.get("missing_alt"):
        add("medium", f"{im['missing_alt']} image(s) without alt text")
    if im.get("missing_size"):
        add("low", f"{im['missing_size']} image(s) without width/height (can make the page jump while loading)")
    if r.get("mixed_content"):
        add("high", f"{r['mixed_content']} insecure (http://) resource(s) on an https page")
    if r["http"]["response_ms"] > 1500:
        add("medium", f"Slow server response: {r['http']['response_ms']} ms")
    if len(r["http"]["redirects"]) > 1:
        add("medium", f"Redirect chain of {len(r['http']['redirects'])} hops")
    for d in (r.get("rendered") or {}).get("differences", []):
        add("medium", d)
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda x: order[x["severity"]])


def with_site_data(conn, site, report: dict) -> dict:
    """Add what the database knows: Search Console numbers, internal links in, latest speed test, open issues."""
    from . import checks, speed

    url = report["http"].get("final_url") or report["url"]
    page = conn.execute("SELECT id FROM pages WHERE site_id = ? AND url = ?", (site["id"], url)).fetchone()
    crawl = checks.latest_crawl(conn, site["id"])
    inbound = []
    if crawl:
        inbound = [dict(r) for r in conn.execute(
            """SELECT DISTINCT p.url, l.anchor FROM links l JOIN pages p ON p.id = l.from_page_id
               WHERE l.crawl_id = ? AND l.to_url = ? AND l.internal = 1 LIMIT 50""", (crawl["id"], url))]
    gsc = conn.execute(
        """SELECT SUM(clicks) clicks, SUM(impressions) impressions,
                  SUM(position * impressions) / NULLIF(SUM(impressions), 0) position
           FROM gsc_metrics WHERE site_id = ? AND page = ? AND query = ''""", (site["id"], url)).fetchone()
    queries = [dict(r) for r in conn.execute(
        """SELECT query, SUM(clicks) clicks, SUM(impressions) impressions,
                  ROUND(SUM(position * impressions) / NULLIF(SUM(impressions), 0), 1) position
           FROM gsc_metrics WHERE site_id = ? AND page = ? AND query != ''
           GROUP BY query ORDER BY impressions DESC LIMIT 10""", (site["id"], url))]
    tests = [t for t in speed.latest(conn, site["id"]) if t["url"] == url]
    report["site"] = {
        "name": site["name"],
        "inbound_links": inbound,
        "search": {"clicks": gsc["clicks"] or 0, "impressions": gsc["impressions"] or 0,
                   "position": round(gsc["position"], 1) if gsc["position"] else None, "queries": queries},
        "speed": tests[0] if tests else None,
        "issues": [{"code": i["code"], "severity": i["severity"], "subject": i["subject"],
                    "title": checks.CATALOG[i["code"]].title if i["code"] in checks.CATALOG else i["code"]}
                   for i in checks.open_issues(conn, site["id"]) if page and i["page_id"] == page["id"]],
    }
    if crawl and not inbound and url != normalize_url(site["base_url"]):
        report["summary"].append({"severity": "medium", "text": "No internal links point to this page (orphan)"})
    return report
