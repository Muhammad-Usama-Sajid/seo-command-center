from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from scc import api, checks, db, inspector, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE, handler

RICH = """<html lang="en"><head><title>Web design for small firms that need leads</title>
<meta name="viewport" content="width=device-width">
<meta name="description" content="We design fast websites for small firms. Fixed prices, launch in four weeks, and SEO built in from day one.">
<meta property="og:title" content="Web design"><meta property="og:image" content="/og.png">
<link rel="canonical" href="https://shop.test/services">
<link rel="alternate" hreflang="de" href="https://shop.test/de/services">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Article","headline":"Hi"}</script>
<script type="application/ld+json">{"@type": "Organization", oops}</script>
</head><body><h1>Services</h1><h2>Pricing?</h2><p>Some words here.</p>
<img src="/a.jpg" alt="A" width="10" height="10"><img src="/b.jpg">
<a href="/contact">Contact</a><a href="https://partner.test/" rel="sponsored nofollow">Partner</a>
<script src="http://cdn.test/x.js"></script></body></html>"""


def shop(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /blocked\n")
    if p == "/services":
        return httpx.Response(200, text=RICH, headers={"content-type": "text/html", "cache-control": "max-age=60",
                                                       "x-robots-tag": "all"})
    if p == "/hop":
        return httpx.Response(301, headers={"location": "https://shop.test/services"})
    if p == "/blocked":
        return httpx.Response(200, text="<html><head><title>x</title></head><body>x</body></html>",
                              headers={"content-type": "text/html"})
    if p == "/file.pdf":
        return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
    return httpx.Response(404, text="nope", headers={"content-type": "text/html"})


@pytest.fixture
def mock(monkeypatch):
    def route(req: httpx.Request) -> httpx.Response:
        return shop(req) if req.url.host == "shop.test" else handler(req)
    monkeypatch.setattr(inspector, "TRANSPORT", httpx.MockTransport(route))


def test_full_report_for_a_rich_page(mock):
    r = inspector.inspect("https://shop.test/services")
    assert r["http"]["status"] == 200 and r["http"]["headers"]["cache-control"] == "max-age=60"
    assert r["indexability"] == {"indexable": True, "reasons": []}
    c = r["content"]
    assert c["lang"] == "en" and c["h1s"] == ["Services"] and c["headings"][1] == {"level": 2, "text": "Pricing?"}
    sd = r["structured_data"]
    assert sd["jsonld"][0]["type"] == "Article" and sd["jsonld"][0]["missing_required"] == ["author", "datePublished"]
    assert sd["errors"][0]["block"] == 2
    assert r["social"]["missing"] == ["og:description", "og:url", "og:type"]
    assert r["images"]["missing_alt"] == 1 and r["images"]["missing_size"] == 1
    partner = [x for x in r["links"]["items"] if not x["internal"]][0]
    assert partner["sponsored"] and partner["nofollow"]
    assert r["hreflang"] == [{"lang": "de", "url": "https://shop.test/de/services"}]
    assert r["mixed_content"] == 1  # the http:// script on an https page
    texts = [f["text"] for f in r["summary"]]
    assert any("broken" in t for t in texts) and any("Article structured data is missing" in t for t in texts)
    assert r["summary"][0]["severity"] == "high"


def test_reasons_a_page_is_not_indexable(mock):
    hop = inspector.inspect("https://shop.test/hop")
    assert hop["http"]["redirects"][0]["status"] == 301
    blocked = inspector.inspect("https://shop.test/blocked")
    assert blocked["indexability"]["reasons"] == ["robots.txt blocks Googlebot"]
    missing = inspector.inspect("https://shop.test/nothing")
    assert missing["indexability"]["reasons"] == ["returns HTTP 404"] and "content" not in missing
    pdf = inspector.inspect("https://shop.test/file.pdf")
    assert any("not an HTML page" in x for x in pdf["indexability"]["reasons"])
    noindex = inspector.inspect(f"{BASE}/deep/4")
    assert "meta robots says noindex" in noindex["indexability"]["reasons"]
    with pytest.raises(inspector.InspectError):
        inspector.inspect("mailto:a@b.c")


def test_mcp_tool_keeps_the_answer_small(mock):
    import json

    from scc import mcp_server

    result = asyncio.run(mcp_server.server.call_tool("inspect_page", {"url": "https://shop.test/services"}))
    assert not result.is_error, result.content
    data = json.loads(result.content[0].text)
    assert "items" not in data["links"] and data["links"]["external"] == 1
    assert [i["src"] for i in data["images"]["items"]] == ["https://shop.test/b.jpg"]


def test_render_differences():
    raw = {"title": "App", "meta_description": None, "canonical": None, "meta_robots": None, "h1s": [],
           "word_count": 12, "links": 1, "schema_types": []}
    rendered = {"available": True, "title": "App – Home", "meta_description": None, "canonical": None,
                "meta_robots": None, "h1s": ["Home"], "word_count": 800, "links": 40, "schema_types": ["Product"]}
    d = inspector.compare_render(raw, rendered)
    assert len(d) == 5 and any("Most text appears only after JavaScript" in x for x in d)
    assert inspector.compare_render(raw, {"available": False}) == []


def test_site_data_and_endpoint(tmp_path, monkeypatch, mock):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    conn.close()
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    r = c.get("/api/sites/demo/inspect", params={"url": f"{BASE}/about"}).json()
    assert r["site"]["inbound_links"][0]["url"] == f"{BASE}/"
    assert {i["code"] for i in r["site"]["issues"]} >= {"multiple_h1"}
    orphan = c.get("/api/sites/demo/inspect", params={"url": f"{BASE}/orphan"}).json()
    assert any("orphan" in f["text"] for f in orphan["summary"])
    other = c.get("/api/sites/demo/inspect", params={"url": "https://shop.test/services"}).json()
    assert "site" not in other  # another site's page: live data only
    assert c.get("/api/sites/demo/inspect", params={"url": "file:///etc/passwd"}).status_code == 422
    pages = c.get("/api/sites/demo/pages").json()["pages"]
    assert pages[0]["url"] == f"{BASE}/"
