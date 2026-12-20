from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from scc import api, checks, db, insights, sites, speed
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


def lhr(perf=0.42, lcp=4800.0, cls=0.31, tbt=700.0, bytes_=3_500_000) -> dict:
    return {"categories": {"performance": {"score": perf}, "accessibility": {"score": 0.9},
                           "best-practices": {"score": 1.0}, "seo": {"score": 0.83}},
            "audits": {"largest-contentful-paint": {"numericValue": lcp},
                       "cumulative-layout-shift": {"numericValue": cls},
                       "total-blocking-time": {"numericValue": tbt},
                       "first-contentful-paint": {"numericValue": 1200.0},
                       "speed-index": {"numericValue": 3000.0}, "server-response-time": {"numericValue": 90.0},
                       "total-byte-weight": {"numericValue": bytes_},
                       "uses-optimized-images": {"title": "Efficiently encode images", "score": 0.2,
                                                 "details": {"type": "opportunity", "overallSavingsMs": 900,
                                                             "overallSavingsBytes": 800_000}},
                       "unused-javascript": {"title": "Reduce unused JavaScript", "score": 0.5,
                                             "details": {"type": "opportunity", "overallSavingsMs": 1500}},
                       "tiny": {"title": "Tiny", "score": 0.5,
                                "details": {"type": "opportunity", "overallSavingsMs": 10}}}}


def test_parse_lighthouse():
    r = speed.parse_lighthouse(lhr(), f"{BASE}/", "mobile", "lighthouse")
    assert r.scores == {"performance": 42, "accessibility": 90, "best_practices": 100, "seo": 83}
    assert r.lab["lcp_ms"] == 4800.0 and r.lab["page_bytes"] == 3_500_000
    assert [o["id"] for o in r.opportunities] == ["unused-javascript", "uses-optimized-images"]
    bad = speed.parse_lighthouse({"runtimeError": {"code": "ERRORED_DOCUMENT_REQUEST", "message": "404"}},
                                 "u", "mobile", "lighthouse")
    assert bad.error.startswith("ERRORED_DOCUMENT_REQUEST")


def test_psi_adds_real_visitor_data(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["strategy"] == "mobile" and req.url.params["key"] == "k"
        return httpx.Response(200, json={"lighthouseResult": lhr(), "loadingExperience": {
            "id": "https://x.test/", "overall_category": "SLOW",
            "metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 3100},
                        "INTERACTION_TO_NEXT_PAINT": {"percentile": 650},
                        "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5}}}})

    monkeypatch.setattr(speed, "TRANSPORT", httpx.MockTransport(handler))
    r = speed.run_psi("https://x.test/", "mobile", "k")
    assert r.source == "psi" and r.field == {"lcp_ms": 3100, "inp_ms": 650, "cls": 0.05,
                                             "category": "SLOW", "scope": "page"}
    monkeypatch.setattr(speed, "TRANSPORT", httpx.MockTransport(
        lambda req: httpx.Response(400, json={"error": {"message": "API key not valid"}})))
    assert "API key not valid" in speed.run_psi("https://x.test/", "mobile", "bad").error


@pytest.fixture
def site(conn, transport):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    return sites.get_site(conn, "demo")


def test_speed_results_become_issues(conn, site):
    fake = lambda url, device: speed.parse_lighthouse(lhr(), url, device, "lighthouse")  # noqa: E731
    results = speed.test_site(conn, site, urls=[f"{BASE}/"], runner=fake)
    assert len(results) == 1
    checks.run_audit(conn, site["id"])
    codes = {i["code"] for i in checks.open_issues(conn, site["id"]) if i["url"] == f"{BASE}/"}
    assert {"speed_score_low", "cwv_lcp_poor", "cwv_cls_poor", "cwv_tbt_high", "page_too_heavy"} <= codes

    good = lambda url, device: speed.parse_lighthouse(lhr(0.95, 1200, 0.01, 50, 400_000), url, device, "lighthouse")  # noqa: E731
    speed.test_site(conn, site, urls=[f"{BASE}/"], runner=good)
    checks.run_audit(conn, site["id"])
    codes = {i["code"] for i in checks.open_issues(conn, site["id"]) if i["url"] == f"{BASE}/"}
    assert not codes & {"speed_score_low", "cwv_lcp_poor", "cwv_cls_poor", "cwv_tbt_high", "page_too_heavy"}
    assert speed.latest(conn, site["id"])[0]["performance"] == 95


def test_health_trends_and_whats_new(conn, site, transport):
    t = checks.trends(conn, site["id"])
    assert len(t) == 1 and 0 <= t[0]["health"] <= 100 and t[0]["by_code"]["broken_page"] == 1
    rows = checks.whats_new(conn, site["id"])
    assert rows[0]["severity"] == "high" and all(r["change"] is None for r in rows)  # first crawl: no change yet
    second = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, site["id"], second, started_at="2026-11-13T00:00:00Z", max_pages=500)
    checks.run_audit(conn, site["id"])
    assert len(checks.trends(conn, site["id"])) == 2
    rows = {r["code"]: r for r in checks.whats_new(conn, site["id"])}
    assert rows["broken_page"]["change"] == 0 and rows["broken_page"]["trend"] == [1, 1]


def seed_gsc(conn, site_id):
    end = date(2026, 11, 9)
    rows = []
    for i in range(56):
        d = (end - timedelta(days=i)).isoformat()
        recent = i < 28
        rows.append((site_id, d, f"{BASE}/", "", 10 if recent else 5, 100, 0.1, 6.0))
        rows.append((site_id, d, f"{BASE}/", "web design", 3 if recent else 1, 40, 0.07, 4.0 if recent else 9.0))
        rows.append((site_id, d, f"{BASE}/about", "about us", 0, 10, 0.0, 15.0))
        if recent:
            rows.append((site_id, d, f"{BASE}/about", "brand new query", 0, 5, 0.0, 25.0))
    with conn:
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)


def test_keywords_periods_and_bands(conn, site):
    seed_gsc(conn, site["id"])
    kw = {k["query"]: k for k in insights.keywords(conn, site["id"])}
    assert kw["web design"]["position"] == 4.0 and kw["web design"]["position_change"] == 5.0
    assert kw["web design"]["clicks"] == 84 and kw["web design"]["clicks_change"] == 56
    assert kw["brand new query"]["new"] and kw["brand new query"]["position_change"] is None
    assert insights.position_bands(list(kw.values())) == {"1-3": 0, "4-10": 1, "11-20": 1, "21+": 1}
    p = insights.gsc_periods(conn, site["id"])
    assert p["current"]["clicks"] == 280 and p["previous"]["clicks"] == 140
    assert len(insights.gsc_daily(conn, site["id"])) == 56


def test_dashboard_endpoints(tmp_path, monkeypatch, transport):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    seed_gsc(conn, sid)
    conn.close()
    monkeypatch.setattr(speed, "test_url", lambda url, device: speed.parse_lighthouse(lhr(), url, device, "lighthouse"))
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    ov = c.get("/api/sites/demo/overview").json()
    assert ov["health"]["now"] is not None and ov["search"]["keywords"] == 3
    assert ov["search"]["periods"]["current"]["clicks"] == 280
    assert c.get("/api/sites/demo/audit").json()["whats_new"][0]["severity"] == "high"
    assert len(c.get("/api/sites/demo/keywords").json()["keywords"]) == 3
    r = c.post("/api/sites/demo/speed", json={"urls": [f"{BASE}/"]}).json()
    assert r["tested"] == 1 and r["errors"] == []
    tests = c.get("/api/sites/demo/speed").json()["tests"]
    assert tests[0]["performance"] == 42 and tests[0]["opportunities"][0]["id"] == "unused-javascript"
    assert json.dumps(c.get("/api/sites/demo/overview").json()["speed"])  # serialisable


def test_heavy_third_party_scripts_are_named(conn, site):
    from scc import audit_report

    def with_widgets(url, device):
        data = lhr()
        data["audits"]["third-party-summary"] = {"details": {"items": [
            {"entity": "Google Tag Manager", "transferSize": 310_000, "mainThreadTime": 820.0},
            {"entity": "Intercom", "transferSize": 420_000, "mainThreadTime": 910.0},
            {"entity": "Tiny pixel", "transferSize": 2_000, "mainThreadTime": 3.0}]}}
        return speed.parse_lighthouse(data, url, device, "lighthouse")
    speed.test_site(conn, site, urls=[f"{BASE}/"], runner=with_widgets)
    checks.run_audit(conn, site["id"])
    issue = next(i for i in checks.open_issues(conn, site["id"]) if i["code"] == "third_party_heavy")
    assert issue["severity"] == "medium"                        # 1.7 s of other companies' code
    text = audit_report._detail_text("third_party_heavy", json.loads(issue["detail"]))
    assert "Intercom (410 KB, 910 ms)" in text and "Google Tag Manager" in text

    light = lambda url, device: speed.parse_lighthouse(lhr(0.95, 1200, 0.01, 50, 400_000), url, device, "lighthouse")  # noqa: E731
    speed.test_site(conn, site, urls=[f"{BASE}/"], runner=light)
    checks.run_audit(conn, site["id"])
    assert "third_party_heavy" not in {i["code"] for i in checks.open_issues(conn, site["id"])}
