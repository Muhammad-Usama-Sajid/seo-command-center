"""schema.org in microdata and RDFa counts as structured data (older WordPress themes, Drupal), so sites using it
are not told their business or breadcrumb schema is missing."""

from __future__ import annotations

import asyncio

import httpx

from scc import checks, sites
from scc.crawler import Crawler, parse_html
from scc.store import save_crawl

BASE = "https://plumber.example"

MICRODATA_HOME = """<html lang="en"><head><title>Joe's Plumbing | Emergency plumber in Leeds</title>
<meta name="description" content="Emergency plumbing in Leeds, 24 hours a day. Boilers, leaks and blocked drains fixed fast by Joe.">
<meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
<div itemscope itemtype="https://schema.org/Plumber">
  <img itemprop="logo" src="/logo.png" alt="Joe's Plumbing logo">
  <h1 itemprop="name">Joe's Plumbing</h1>
  <a itemprop="sameAs" href="https://www.facebook.com/joesplumbing">Facebook</a>
  <span itemprop="telephone">0113 496 0000</span>
</div>
<div itemscope itemtype="https://schema.org/WebSite"><meta itemprop="url" content="https://plumber.example/"></div>
<p><a href="/services/boilers">Boiler repair</a></p>
</body></html>"""

RDFA_SERVICE = """<html lang="en"><head><title>Boiler repair in Leeds | Joe's Plumbing</title>
<meta name="description" content="Boiler repair and servicing in Leeds by Gas Safe engineers. Same-day visits, fixed prices.">
<meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
<ol vocab="https://schema.org/" typeof="BreadcrumbList">
  <li property="itemListElement" typeof="ListItem"><a property="item" typeof="WebPage" href="/"><span property="name">Home</span></a></li>
  <li property="itemListElement" typeof="ListItem"><span property="name">Boiler repair</span></li>
</ol>
<h1>Boiler repair in Leeds</h1><p><a href="/">Home</a></p>
</body></html>"""


def facts(html: str, path: str = "/") -> dict:
    return parse_html(html, BASE + path, "plumber.example")["facts"]


def test_microdata_and_rdfa_types_are_read():
    f = facts(MICRODATA_HOME)
    assert {"Plumber", "WebSite"} <= set(f["schema_types"])
    assert f["inline_schema_types"] == ["Plumber", "WebSite"]
    assert f["entity_logo"] and f["entity_sameas"]
    g = facts(RDFA_SERVICE, "/services/boilers")
    assert {"BreadcrumbList", "ListItem", "WebPage"} <= set(g["schema_types"])
    # not schema.org: the retired data-vocabulary.org microdata, other vocabularies, bare typeof without a vocab
    h = facts('<html><body><div itemscope itemtype="http://data-vocabulary.org/Breadcrumb"></div>'
              '<div typeof="foaf:Person"></div><div typeof="Person"></div><div typeof="schema:FAQPage"></div></body></html>')
    assert h["inline_schema_types"] == ["FAQPage"]


def test_sites_using_microdata_are_not_told_schema_is_missing(conn):
    pages = {"/": MICRODATA_HOME, "/services/boilers": RDFA_SERVICE}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path in pages:
            return httpx.Response(200, html=pages[req.url.path])
        return httpx.Response(404, text="not found")

    sid = sites.add_site(conn, "joe", BASE + "/", "custom")
    result = asyncio.run(Crawler(BASE + "/", delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    codes = {(i["code"], i["url"]) for i in checks.open_issues(conn, sid)}
    assert not {c for c, _ in codes} & {"homepage_no_entity_schema", "website_schema_missing", "org_no_logo"}
    assert ("breadcrumb_missing", f"{BASE}/services/boilers") not in codes


def test_specific_business_types_count_as_the_business(conn):
    """JSON-LD with a LocalBusiness subtype (what Google recommends) was reported as 'no business schema'."""
    from scc import schema_rules as rules

    assert {"Plumber", "Dentist", "Restaurant", "LegalService", "HVACBusiness", "NGO"} <= rules.ENTITY_TYPES
    assert rules.rule_type("Dentist") == "LocalBusiness" and rules.rule_type("NGO") == "Organization"
    assert rules.analyze({"@type": "Dentist", "name": "Smile"})[0]["missing_required"] == ["address"]
    home = ('<html lang="en"><head><title>Smile Dental | Dentist in York</title>'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<script type="application/ld+json">{"@context": "https://schema.org", "@graph": ['
            '{"@type": "Dentist", "name": "Smile Dental", "logo": "https://dentist.example/logo.png",'
            ' "address": {"@type": "PostalAddress", "addressLocality": "York"}},'
            '{"@type": "WebSite", "name": "Smile Dental", "url": "https://dentist.example/"}]}</script>'
            '</head><body><h1>Smile Dental</h1></body></html>')

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html=home) if req.url.path == "/" else httpx.Response(404, text="no")

    sid = sites.add_site(conn, "smile", "https://dentist.example/", "custom")
    result = asyncio.run(Crawler("https://dentist.example/", delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    codes = {i["code"] for i in checks.open_issues(conn, sid)}
    assert not codes & {"homepage_no_entity_schema", "org_no_logo", "website_schema_missing"}
