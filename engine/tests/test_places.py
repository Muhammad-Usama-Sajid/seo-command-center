"""Google Business Profile through the Places API (2026-11-29): listing, reviews against nearby businesses, alerts."""

from __future__ import annotations

import json

import httpx
import pytest

from scc import checks, jobs, places, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import page


def _place(pid, name, site=None, rating=4.6, reviews=12, ptype="clothing_store", hours=True, status="OPERATIONAL",
           photos=5):
    p = {"id": pid, "displayName": {"text": name, "languageCode": "en"}, "formattedAddress": "Lahore",
         "rating": rating, "userRatingCount": reviews, "primaryType": ptype, "businessStatus": status,
         "googleMapsUri": f"https://maps.google.com/?cid={pid}", "photos": [{}] * photos}
    if site:
        p["websiteUri"] = site
    if hours:
        p["regularOpeningHours"] = {"openNow": True}
    return p


def _google(own_reviews=12, own_rating=4.6, own_site="https://www.tailor.test/", hours=True):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["X-Goog-Api-Key"] == "k" * 30 and "places.userRatingCount" in req.headers["X-Goog-FieldMask"]
        q = json.loads(req.content)["textQuery"]
        if q == "Tailor Co Lahore":
            return httpx.Response(200, json={"places": [
                _place("other", "Tailor Co", "https://someone-else.test/", reviews=300),   # same name, not us
                _place("us", "Tailor Co", own_site, rating=own_rating, reviews=own_reviews, hours=hours)]})
        if q == "clothing store in Lahore":
            return httpx.Response(200, json={"places": [
                _place("a", "Big Store", reviews=400), _place("b", "Second", reviews=150), _place("us", "Tailor Co"),
                _place("c", "Third", reviews=90)]})
        return httpx.Response(200, json={})
    return httpx.MockTransport(handler)


def _site(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sid = sites.add_site(conn, "tailor", "https://tailor.test/", "custom")
    sites.update_config(conn, "tailor", business={"kind": "local_service", "area": "Lahore"}, nap={"name": "Tailor Co"})
    pages = {"/": page("Tailor in Lahore", "<h1>Tailor in Lahore</h1>")}
    res = asyncio_run(Crawler("https://tailor.test/", delay=0, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, html=pages.get(r.url.path, "")) if r.url.path in pages else httpx.Response(404))))
    save_crawl(conn, sid, res, started_at="2026-11-29T00:00:00Z", max_pages=10)
    return sites.get_site(conn, "tailor")


def asyncio_run(crawler):
    import asyncio

    return asyncio.run(crawler.run())


def _codes(conn, site):
    checks.run_audit(conn, site["id"])
    return {r["code"] for r in conn.execute("SELECT code FROM issues WHERE site_id = ? AND resolved_at IS NULL "
                                            "AND code LIKE 'gbp_%'", (site["id"],))}


def test_finds_our_listing_by_website_and_compares_reviews(conn, tmp_path, monkeypatch):
    site = _site(conn, tmp_path, monkeypatch)
    snap = places.check(conn, site, apikey="k" * 30, transport=_google())
    assert snap["place_id"] == "us" and snap["reviews"] == 12                    # not the same-name business
    assert snap["query"] == "clothing store in Lahore" and snap["rank"] == 3
    assert [c["name"] for c in snap["competitors"]][:3] == ["Big Store", "Second", "Third"]
    assert _codes(conn, site) == {"gbp_few_reviews"}                             # 12 against a typical 150
    d = json.loads(conn.execute("SELECT detail FROM issues WHERE code = 'gbp_few_reviews'").fetchone()[0])
    assert d["your_place"] == 3 and d["nearby"][0]["name"] == "Big Store"


def test_no_listing_for_this_website(conn, tmp_path, monkeypatch):
    site = _site(conn, tmp_path, monkeypatch)
    snap = places.check(conn, site, apikey="k" * 30, transport=_google(own_site="https://elsewhere.test/"))
    assert snap["place_id"] is None and _codes(conn, site) == {"gbp_not_found"}


def test_hours_rating_and_alerts(conn, tmp_path, monkeypatch):
    site = _site(conn, tmp_path, monkeypatch)
    with conn:
        conn.execute("INSERT INTO gbp_snapshots (site_id, date, place_id, rating, reviews, status, has_hours, photos) "
                     "VALUES (?, date('now', '-7 days'), 'us', 4.4, 20, 'OPERATIONAL', 1, 5)", (site["id"],))
    places.check(conn, site, apikey="k" * 30, transport=_google(own_reviews=18, own_rating=3.8, hours=False))
    assert {"gbp_no_hours", "gbp_low_rating"} <= _codes(conn, site)
    kinds = {a["kind"] for a in places.alerts(conn, site)}
    assert kinds == {"gbp_rating_down", "gbp_reviews_gone"}


def test_refusal_and_no_key(conn, tmp_path, monkeypatch):
    site = _site(conn, tmp_path, monkeypatch)
    bad = httpx.MockTransport(lambda r: httpx.Response(403, json={"error": {"code": 403, "message": "API key not valid",
                                                                            "status": "PERMISSION_DENIED"}}))
    with pytest.raises(places.PlacesError, match="API key not valid"):
        places.check(conn, site, apikey="k" * 30, transport=bad)
    monkeypatch.setattr(places, "key", lambda: None)
    assert places.nightly(conn, site) is None and jobs._business_profile(conn, site) == {}


def test_nightly_weekly_for_local_sites_only(conn, tmp_path, monkeypatch):
    site = _site(conn, tmp_path, monkeypatch)
    monkeypatch.setattr(places, "key", lambda: "k" * 30)
    monkeypatch.setattr(places, "TRANSPORT", _google())
    out = jobs._business_profile(conn, site)
    assert out["business_profile"]["rank"] == 3
    assert jobs._business_profile(conn, site) == {}                              # again next week
    sites.update_config(conn, "tailor", business={"kind": "shop", "area": "Lahore"})
    with conn:
        conn.execute("DELETE FROM gbp_snapshots")
    assert places.nightly(conn, sites.get_site(conn, "tailor")) is None          # a shop: not a local business
