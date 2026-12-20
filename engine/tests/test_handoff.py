"""The fix list for the website builder, and two false alarms a Shopify store in Launch Mode showed (a client store)."""

from __future__ import annotations

import asyncio
import json

import httpx

from scc import checks, handoff, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


def _crawled(conn, transport, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SCC_NO_VISUAL", "1")
    sid = sites.add_site(conn, "demo", BASE, "custom")
    res = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, res, started_at="2026-11-21T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    return sites.get_site(conn, "demo")


def test_fix_list_holds_every_finding_with_its_pages(conn, transport, tmp_path, monkeypatch):
    site = _crawled(conn, transport, tmp_path, monkeypatch)
    out = handoff.save(conn, site)
    d = json.loads(open(out["json"], encoding="utf-8").read())
    md = open(out["md"], encoding="utf-8").read()
    assert out["findings"] == len(d["findings"]) > 0
    first = d["findings"][0]
    assert first["ref"] in md and first["title"] in md and "## How to work" in md
    assert any(u["url"] in md for t in d["findings"] for u in t["urls"])     # the builder sees which pages
    assert handoff.latest(site)["md"] == out["md"]
    only = handoff.build(conn, site, [first["ref"]])["findings"]
    assert [t["ref"] for t in only] == [first["ref"]]


def test_fix_list_needs_a_crawl(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sites.add_site(conn, "fresh", "https://fresh.example/", "custom")
    try:
        handoff.build(conn, sites.get_site(conn, "fresh"))
    except ValueError as exc:
        assert "crawl" in str(exc)
    else:
        raise AssertionError("expected a ValueError")


def test_shop_sign_in_links_are_not_crawled():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path.startswith("/customer_authentication"):
            return httpx.Response(406)
        return httpx.Response(200, html='<html><title>Shop</title><body>'
                              '<a href="/customer_authentication/redirect?locale=en">Log in</a>'
                              '<a href="/account/login">Account</a><a href="/collections/all">All</a></body></html>')
    res = asyncio.run(Crawler("https://shop.example/", delay=0, transport=httpx.MockTransport(handler)).run())
    assert not [p for p in seen if p.startswith(("/customer_authentication", "/account/login"))]
    assert "https://shop.example/collections/all" in res.pages


def test_a_preview_servers_headers_are_not_judged():
    def handler(req: httpx.Request) -> httpx.Response:  # a local preview program: no compression header
        return httpx.Response(200, html="<html><title>Home</title><body>Hi</body></html>")
    res = asyncio.run(Crawler("https://shop.example/", preview_url="http://127.0.0.1:8787/", delay=0,
                              transport=httpx.MockTransport(handler)).run())
    assert "home_headers" not in res.site_facts                            # so no "HTML is not compressed"
    live = asyncio.run(Crawler("https://shop.example/", delay=0, transport=httpx.MockTransport(handler)).run())
    assert "home_headers" in live.site_facts


def test_a_shopify_store_is_recognised(conn, tmp_path, monkeypatch):
    from scc import audit_report

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sites.add_site(conn, "store", "https://abc123-v0.myshopify.com/", "custom")
    site = sites.get_site(conn, "store")
    assert audit_report.detect_platform(conn, site, {"robots_txt": "", "id": 0}) == "shopify"
    assert "Search engine listing" in audit_report.PLATFORM_STEPS["shopify"]["titles"]
