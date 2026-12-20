"""The extended audit (technical, security, performance, content, schema, AEO, GEO, E-E-A-T)."""
from __future__ import annotations

import asyncio

import httpx

from scc import checks, sites
from scc.crawler import Crawler
from scc.store import save_crawl

BAD = "https://bad.test"
GOOD = "https://good.test"

LONG = " ".join(["Websites need care and attention to stay fast and useful for visitors."] * 70)  # ~840 words


def doc(head: str, body: str, doctype: bool = True) -> str:
    return ("<!DOCTYPE html>" if doctype else "") + f"<html lang='en'><head>{head}</head><body>{body}</body></html>"


BAD_PAGES = {
    "/": doc("<title>Home</title><title>Home again</title><meta name='viewport' content='width=500, user-scalable=no'>"
             "<link rel='canonical' href='/'><link rel='canonical' href='https://bad.test/x'>"
             "<meta name='keywords' content='a,b'><script src='/a.js'></script>"
             "<script type='application/ld+json'>{\"@context\":\"https://schema.org\",\"@type\":\"Organization\",\"name\":\"Bad\",\"url\":\"https://bad.test\"}</script>",
             "<h1>Welcome</h1><p>lorem ipsum dolor sit amet</p><a href='/blog/post-one'>Post</a>"
             "<a href='javascript:void(0)'>Menu</a><a href='/x'></a><img src='IMG_1234.jpg' alt='x'><img src=''>"
             "<form action='http://bad.test/send'></form><footer>© 2019 Bad Ltd</footer>", doctype=False),
    "/blog/post-one": doc("<meta charset='utf-8'><title>How to speed up your website how website website</title>"
                          "<meta name='robots' content='nofollow'>",
                          "<h1>How to speed up your website</h1><h3>Why is my site slow?</h3><p>" + LONG + "</p>"
                          "<h2>FAQ</h2><h3>What is LCP?</h3><p>" + LONG + "</p><a href='/blog/post-copy'>copy</a>"
                          "<a href='/' rel='nofollow'>Home</a><a href='/'>click here</a><a href='/'>read more</a>"),
    "/blog/post-copy": doc("<meta charset='utf-8'><title>Copy</title>", "<h1>Copy</h1><p>same</p><a href='/'>home</a><a href='/blog/post-copy2'>more</a>"),
    "/blog/post-copy2": doc("<meta charset='utf-8'><title>Copy</title>", "<h1>Copy</h1><p>same</p><a href='/'>home</a><a href='/blog/post-copy2'>more</a>"),
}


def bad_site(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    if "PerplexityBot" in request.headers.get("user-agent", ""):
        return httpx.Response(403, text="blocked by firewall")
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: bingbot\nDisallow: /\n")
    if p == "/x":
        return httpx.Response(302, headers={"location": f"{BAD}/"})
    html = BAD_PAGES.get(p, BAD_PAGES["/"] if p.startswith("/scc-missing") else None)
    if p == "/blog/post-one":
        html = BAD_PAGES[p].replace("click here", "click here")
    if html is None:
        return httpx.Response(404, text="nope", headers={"content-type": "text/html"})
    return httpx.Response(200, text=html, headers={"content-type": "text/html"})  # also for www./http:// (no redirect)


GOOD_HOME = doc(
    "<meta charset='utf-8'><title>Good Studio: web design for small firms</title>"
    "<meta name='description' content='Good Studio designs fast, clear websites for small firms, with fixed prices and SEO built in.'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'><link rel='canonical' href='https://good.test/'>"
    "<link rel='icon' href='/favicon.ico'><meta name='twitter:card' content='summary'>"
    "<script type='application/ld+json'>{\"@context\":\"https://schema.org\",\"@graph\":["
    "{\"@type\":\"Organization\",\"name\":\"Good\",\"url\":\"https://good.test\",\"logo\":\"https://good.test/l.png\","
    "\"sameAs\":[\"https://www.linkedin.com/company/good\"]},{\"@type\":\"WebSite\",\"name\":\"Good\",\"url\":\"https://good.test\"}]}</script>",
    "<h1>Web design for small firms</h1><a href='/about'>About us</a><a href='/contact'>Contact</a>"
    "<a href='/privacy'>Privacy policy</a><a href='/terms'>Terms</a><a href='/blog/fast-sites'>Fast sites guide</a>"
    "<a href='tel:+441234'>Call</a><footer>© 2026 Good</footer>")
GOOD_ARTICLE = doc(
    "<meta charset='utf-8'><title>How to make a website load faster</title><link rel='canonical' href='https://good.test/blog/fast-sites'>"
    "<meta name='viewport' content='width=device-width'><meta name='author' content='Sam Lee'><meta name='twitter:card' content='summary'>"
    "<script type='application/ld+json'>{\"@context\":\"https://schema.org\",\"@type\":\"BlogPosting\",\"headline\":\"Fast\","
    "\"author\":{\"@type\":\"Person\",\"name\":\"Sam\"},\"datePublished\":\"2026-09-01\",\"dateModified\":\"2026-10-01\","
    "\"image\":\"https://good.test/i.png\",\"publisher\":{\"@type\":\"Organization\",\"name\":\"Good\"}}</script>"
    "<script type='application/ld+json'>{\"@context\":\"https://schema.org\",\"@type\":\"BreadcrumbList\",\"itemListElement\":[{\"@type\":\"ListItem\",\"position\":1,\"name\":\"Blog\",\"item\":\"https://good.test/blog/\"}]}</script>",
    "<h1>How to make a website load faster</h1><h2>Key takeaways</h2><ul><li>Compress images</li></ul>"
    "<h2>What slows a website down?</h2><p>Large images and too much JavaScript, mostly. Pages over 3 MB load 40% slower.</p>"
    "<ol><li>Measure</li><li>Fix</li></ol><p>" + LONG + "</p><a href='https://web.dev/lcp'>Google's guide</a>"
    "<a href='/'>Home</a><a href='/about'>About</a>")


def good_site(request: httpx.Request) -> httpx.Response:
    if request.url.scheme == "http" or request.url.host.startswith("www."):
        return httpx.Response(301, headers={"location": f"{GOOD}{request.url.path}"})
    p = request.url.path
    sec = {"content-type": "text/html", "strict-transport-security": "max-age=31536000", "x-content-type-options": "nosniff",
           "x-frame-options": "SAMEORIGIN", "content-security-policy": "default-src 'self'", "content-encoding": "identity",
           "cache-control": "max-age=300"}
    if p == "/robots.txt":
        return httpx.Response(200, text=f"User-agent: *\nAllow: /\nSitemap: {GOOD}/sitemap.xml\n")
    if p == "/":
        return httpx.Response(200, text=GOOD_HOME, headers=sec)
    if p == "/blog/fast-sites":
        return httpx.Response(200, text=GOOD_ARTICLE, headers=sec)
    if p in ("/about", "/contact", "/privacy", "/terms"):
        page = doc(f"<meta charset='utf-8'><title>{p[1:].title()} | Good Studio web design</title>",
                   f"<h1>{p[1:].title()}</h1><a href='/'>Home</a><a href='/blog/fast-sites'>Guide</a>")
        return httpx.Response(200, text=page, headers=sec)
    return httpx.Response(404, text="not found", headers={"content-type": "text/html"})


def audit(conn, base, handler):
    sid = sites.add_site(conn, base.split("//")[1].split(".")[0], base, "custom")
    result = asyncio.run(Crawler(base, delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=100)
    crawl = checks.latest_crawl(conn, sid)
    return {(f.code, f.url) for f in checks.evaluate(conn, crawl)}


def test_catalog_has_150_plus_checks_with_unique_codes():
    assert len(checks.CHECKS) >= 150 and len(checks.CATALOG) == len(checks.CHECKS)
    assert {"aeo", "geo", "eeat", "security"} <= {c.discipline for c in checks.CHECKS}


def test_bad_site_trips_the_new_checks(conn):
    found = audit(conn, BAD, bad_site)
    codes = {c for c, _ in found}
    expected = {
        "soft_404", "duplicate_host", "http_not_redirected", "robots_no_sitemap", "bing_blocked", "ai_bot_firewall_blocked",
        "hsts_missing", "nosniff_missing", "clickjack_protection_missing", "csp_missing", "no_compression",
        "no_cache_headers", "speed_not_tested",
        "multiple_canonicals", "canonical_relative", "multiple_title_tags", "missing_doctype", "missing_charset",
        "viewport_blocks_zoom", "viewport_fixed_width", "lorem_ipsum", "javascript_links", "empty_links",
        "image_camera_filename", "image_empty_src", "insecure_form", "render_blocking_scripts", "favicon_missing",
        "outdated_copyright", "no_contact_details", "website_schema_missing", "org_no_logo", "entity_no_sameas",
        "no_about_page", "no_contact_page", "no_privacy_page", "no_terms_page", "temporary_redirect",
        "page_nofollow", "internal_nofollow", "generic_anchor_text", "title_keyword_stuffing", "heading_level_skipped",
        "questions_not_answered", "faq_no_schema", "article_no_schema", "no_author", "no_date", "no_summary",
        "no_lists_or_tables", "no_statistics", "no_citations", "duplicate_content", "duplicate_h1", "twitter_card_missing",
    }
    assert ("twitter_card_missing", f"{BAD}/blog/post-one") not in found  # template setting: homepage only
    assert expected <= codes, sorted(expected - codes)


def test_well_built_site_stays_quiet(conn):
    found = audit(conn, GOOD, good_site)
    codes = {c for c, _ in found}
    must_not = {
        "soft_404", "duplicate_host", "http_not_redirected", "robots_no_sitemap", "bing_blocked", "hsts_missing", "ai_bot_firewall_blocked",
        "csp_missing", "no_compression", "no_cache_headers", "favicon_missing", "website_schema_missing",
        "org_no_logo", "entity_no_sameas", "no_about_page", "no_contact_page", "no_privacy_page", "no_terms_page",
        "no_contact_details", "outdated_copyright", "article_no_schema", "no_author", "no_date", "stale_content",
        "no_summary", "no_lists_or_tables", "no_statistics", "no_citations", "questions_not_answered",
        "no_question_headings", "schema_missing_required", "breadcrumb_missing", "multiple_canonicals",
        "missing_doctype", "missing_charset", "lorem_ipsum", "empty_links", "generic_anchor_text",
    }
    assert not codes & must_not, sorted(codes & must_not)
