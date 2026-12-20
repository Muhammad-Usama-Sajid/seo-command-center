"""Step 3 of the plan (2026-11-29): local SEO checks and the town/area page planner."""

from __future__ import annotations

import asyncio
import json

import httpx

from scc import checks, localseo, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import page

ORG = '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization","name":"Smith"}</script>'
PLUMBER = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Plumber","name":"Smith",'
           '"telephone":"+44 113 496 0000","address":{"@type":"PostalAddress","streetAddress":"12 Park Row",'
           '"addressLocality":"Leeds"},"sameAs":["https://maps.app.goo.gl/abc123"]}</script>')


def _crawl(conn, name, pages, profile, tmp_path, monkeypatch, nap=None):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    base = f"https://{name}.test"

    def handler(req):
        return httpx.Response(200, html=pages[req.url.path]) if req.url.path in pages else httpx.Response(404)
    sid = sites.add_site(conn, name, f"{base}/", "custom")
    sites.update_config(conn, name, business=profile, **({"nap": nap} if nap else {}))
    res = asyncio.run(Crawler(f"{base}/", delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, res, started_at="2026-11-29T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    return sites.get_site(conn, name)


def _codes(conn, site):
    return {r["code"] for r in conn.execute("SELECT code FROM issues WHERE site_id = ? AND resolved_at IS NULL "
                                            "AND code LIKE 'local_%'", (site["id"],))}


def test_places_come_from_the_profile_and_the_city():
    site = {"config": json.dumps({"business": {"area": "Lahore, Islamabad and Rawalpindi; worldwide shipping"},
                                  "nap": {"city": "lahore"}})}
    assert localseo.places(site) == ["Lahore", "Islamabad", "Rawalpindi"]


def test_a_local_business_gets_local_checks(conn, tmp_path, monkeypatch):
    pages = {"/": page("Smith Plumbing", '<h1>Plumbing you can trust</h1><a href="/contact">Contact</a>', ORG),
             "/contact": page("Contact", "<h1>Contact</h1><p>Call us</p>")}
    site = _crawl(conn, "smith", pages, {"kind": "local_service", "area": "Leeds"}, tmp_path, monkeypatch)
    assert _codes(conn, site) == {"local_place_not_in_title", "local_business_schema_missing", "local_no_maps_link"}
    d = json.loads(conn.execute("SELECT detail FROM issues WHERE code = 'local_place_not_in_title'").fetchone()[0])
    assert d["places"] == ["Leeds"]


def test_a_well_set_up_local_business_passes(conn, tmp_path, monkeypatch):
    pages = {"/": page("Plumber in Leeds | Smith", '<h1>Plumber in Leeds</h1><a href="/contact">Contact</a>', PLUMBER),
             "/contact": page("Contact", "<h1>Contact</h1><address>12 Park Row, Leeds LS1 5HD</address>")}
    site = _crawl(conn, "smith", pages, {"kind": "booking", "area": "Leeds"}, tmp_path, monkeypatch)
    assert _codes(conn, site) == set()


def test_visited_business_without_address_or_map(conn, tmp_path, monkeypatch):
    pages = {"/": page("Salon in Leeds", "<h1>Salon in Leeds</h1>", ORG.replace("Organization", "HairSalon"))}
    site = _crawl(conn, "salon", pages, {"kind": "booking", "area": "Leeds"}, tmp_path, monkeypatch)
    assert _codes(conn, site) == {"local_no_maps_link", "local_no_address"}


def test_a_shop_or_a_blog_gets_no_local_checks(conn, tmp_path, monkeypatch):
    pages = {"/": page("Shoes", "<h1>Shoes</h1>", ORG)}
    site = _crawl(conn, "shoes", pages, {"kind": "shop", "area": "Leeds"}, tmp_path, monkeypatch)
    assert _codes(conn, site) == set()


def test_page_planner_uses_real_searches(conn, tmp_path, monkeypatch):
    pages = {"/": page("Plumber | Smith", '<h1>Plumber</h1><a href="/plumber-leeds">Leeds</a>'),
             "/plumber-leeds": page("Plumber in Leeds", "<h1>Plumber in Leeds</h1>")}
    site = _crawl(conn, "smith", pages, {"kind": "local_service", "area": "Leeds, York, Harrogate"}, tmp_path,
                  monkeypatch)
    with conn:
        for q, imp in (("plumber leeds", 100), ("emergency plumber york", 40), ("plumber near me", 30)):
            conn.execute("INSERT INTO gsc_metrics (site_id, date, page, query, clicks, impressions, ctr, position) "
                         "VALUES (?, date('now', '-3 days'), ?, ?, 1, ?, 0.01, 9)",
                         (site["id"], "https://smith.test/", q, imp))
    res = localseo.page_ideas(conn, site)
    assert [c["place"] for c in res["covered"]] == ["Leeds"]
    assert [i["place"] for i in res["ideas"]] == ["York", "Harrogate"]                  # most searched first
    assert res["ideas"][0]["queries"] == ["emergency plumber york"] and res["ideas"][0]["needs"]
    assert res["near_me"]["impressions"] == 30 and "scaled content abuse" in res["rule"]
