"""Lighthouse 13 reports (insight audits), the LCP breakdown, and plain words when a page is too slow to test."""

from __future__ import annotations

import asyncio
import json

import httpx

from scc import audit_report, checks, sites, speed
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


def lh13_audits() -> dict:
    """A trimmed copy of a real Lighthouse 13.6 mobile report (example-hospital.org, 2026-11-14)."""
    return {
        "render-blocking-insight": {"title": "Render-blocking requests", "score": 0, "scoreDisplayMode": "metricSavings",
                                    "metricSavings": {"FCP": 2000, "LCP": 0},
                                    "details": {"type": "table", "items": [{"url": "a.css", "wastedMs": 1215}]}},
        "image-delivery-insight": {"title": "Improve image delivery", "score": 0, "scoreDisplayMode": "metricSavings",
                                   "metricSavings": {"FCP": 0, "LCP": 1950},
                                   "details": {"type": "table", "items": [{"url": "hero.jpg", "wastedBytes": 330353}],
                                               "debugData": {"type": "debugdata", "wastedBytes": 946435}}},
        "cache-insight": {"title": "Use efficient cache lifetimes", "score": 0.5, "scoreDisplayMode": "metricSavings",
                          "metricSavings": {"FCP": 0, "LCP": 0},
                          "details": {"type": "table", "items": [{"url": "x.jpg", "wastedBytes": 20167.5},
                                                                 {"url": "y.js", "wastedBytes": 441.5}]}},
        "font-display-insight": {"title": "Font display", "score": 0, "scoreDisplayMode": "metricSavings",
                                 "metricSavings": {"FCP": 150, "INP": 0},
                                 "details": {"type": "table", "skipSumming": ["wastedMs"],
                                             "items": [{"url": "f.woff", "wastedMs": 130}]}},
        "modern-http-insight": {"title": "Modern HTTP", "score": 1, "scoreDisplayMode": "metricSavings",
                                "metricSavings": {"FCP": 0, "LCP": 0}, "details": {"type": "table", "items": []}},
        "bootup-time": {"title": "Reduce JavaScript execution time", "score": 0, "scoreDisplayMode": "metricSavings",
                        "metricSavings": {"TBT": 900}, "details": {"type": "table", "summary": {"wastedMs": 1765}}},
        "mainthread-work-breakdown": {"title": "Minimize main-thread work", "score": 0,
                                      "scoreDisplayMode": "metricSavings", "metricSavings": {"TBT": 1050},
                                      "details": {"type": "table"}},
        "unsized-images": {"title": "Image elements do not have explicit width and height", "score": 0.5,
                           "scoreDisplayMode": "metricSavings", "metricSavings": {"CLS": 0},
                           "details": {"type": "table"}},
        "unused-javascript": {"title": "Reduce unused JavaScript", "score": 0, "scoreDisplayMode": "metricSavings",
                              "metricSavings": {"FCP": 400, "LCP": 300},
                              "details": {"type": "opportunity", "overallSavingsMs": 300,
                                          "overallSavingsBytes": 125074}},
        # Lighthouse 12 reports carry both; the insight replaces the old audit.
        "uses-optimized-images": {"title": "Efficiently encode images", "score": 0.3,
                                  "details": {"type": "opportunity", "overallSavingsMs": 600,
                                              "overallSavingsBytes": 500_000}},
        "lcp-breakdown-insight": {"title": "LCP breakdown", "score": 0, "scoreDisplayMode": "numeric",
                                  "details": {"type": "list", "items": [
                                      {"type": "table", "items": [
                                          {"subpart": "timeToFirstByte", "label": "Time to first byte", "duration": 1111.0},
                                          {"subpart": "resourceLoadDelay", "label": "Resource load delay", "duration": 3051.6},
                                          {"subpart": "resourceLoadDuration", "label": "Resource load duration", "duration": 153.6},
                                          {"subpart": "elementRenderDelay", "label": "Element render delay", "duration": 517.5}]},
                                      {"type": "node", "selector": "section.hero", "nodeLabel": "We Restore Lives"}]}},
    }


def test_lighthouse_13_insights_are_speed_fixes():
    opps = speed.opportunities(lh13_audits())
    ids = [o["id"] for o in opps]
    assert ids[:2] == ["render-blocking-insight", "image-delivery-insight"]
    by = {o["id"]: o for o in opps}
    assert by["image-delivery-insight"]["savings_ms"] == 1950 and by["image-delivery-insight"]["savings_bytes"] == 946435
    assert by["cache-insight"]["savings_bytes"] == 20609  # summed from the rows
    assert by["font-display-insight"]["savings_ms"] == 150
    assert by["bootup-time"]["savings_ms"] == 900
    # passed (score 1), overlapping, no-saving and replaced audits are left out
    assert not {"modern-http-insight", "mainthread-work-breakdown", "unsized-images", "uses-optimized-images"} & set(ids)
    assert by["render-blocking-insight"]["title"] == "Render-blocking CSS and scripts delay the first view"


def test_older_reports_keep_their_opportunities():
    a = lh13_audits()
    del a["image-delivery-insight"]
    assert "uses-optimized-images" in [o["id"] for o in speed.opportunities(a)]


def test_lcp_phases_and_the_part_to_fix_first():
    phases = speed.lcp_phases(lh13_audits())
    assert [p["phase"] for p in phases] == ["timeToFirstByte", "resourceLoadDelay", "resourceLoadDuration",
                                            "elementRenderDelay"]
    assert phases[1]["ms"] == 3052
    top = speed.biggest_lcp_phase(phases)
    assert top["phase"] == "resourceLoadDelay" and top["share"] == 63
    even = [{"phase": "a", "label": "a", "ms": 100}, {"phase": "b", "label": "b", "ms": 100},
            {"phase": "c", "label": "c", "ms": 100}]
    assert speed.biggest_lcp_phase(even) is None  # no single part dominates
    r = speed.parse_lighthouse({"categories": {}, "audits": lh13_audits()}, "u", "mobile", "lighthouse")
    assert r.audits["lcp_phases"] == phases


def test_a_page_too_slow_to_test_is_explained(monkeypatch):
    ticks = iter([0.0, 3.0, 26.0])
    monkeypatch.setattr(speed, "TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(200, content=b"<html>")))
    t = speed.page_timing("https://slow.test/", clock=lambda: next(ticks))
    assert t == {"status": 200, "first_byte_s": 3.0, "total_s": 26.0}
    msg = speed._slow_page_message(t)
    assert "26 s to send this page" in msg and "first byte after 3.0 s" in msg
    assert speed._slow_page_message({"status": 200, "first_byte_s": 0.3, "total_s": 1.2}) is None
    assert "after 60 s" in speed._slow_page_message({"error": "timeout", "total_s": 60.0})


def test_no_fcp_failure_says_the_server_is_slow(monkeypatch):
    lhr = {"runtimeError": {"code": "NO_FCP", "message": "The page did not paint any content."}}

    class Proc:
        stdout, stderr, returncode = json.dumps(lhr), "", 1

    monkeypatch.setattr(speed, "lighthouse_cli", lambda: "cli.js")
    monkeypatch.setattr(speed, "chrome_path", lambda: "chrome.exe")
    monkeypatch.setattr(speed.shutil, "which", lambda name: "node")
    monkeypatch.setattr(speed.subprocess, "run", lambda *a, **k: Proc())
    monkeypatch.setattr(speed, "page_timing", lambda url: {"status": 200, "first_byte_s": 4.7, "total_s": 26.3})
    r = speed.run_lighthouse("https://slow.test/")
    assert r.error.startswith("The server took 26 s to send this page")
    monkeypatch.setattr(speed, "page_timing", lambda url: {"status": 200, "first_byte_s": 0.2, "total_s": 0.9})
    assert speed.run_lighthouse("https://slow.test/").error.startswith("NO_FCP")  # fast page: keep Lighthouse's words


def test_very_slow_pages_are_a_high_issue(conn, transport):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    with conn:
        conn.execute("""UPDATE crawl_snapshots SET response_ms = 26000
                        WHERE page_id = (SELECT id FROM pages WHERE url = ?)""", (f"{BASE}/",))
        conn.execute("""UPDATE crawl_snapshots SET response_ms = 2000
                        WHERE page_id = (SELECT id FROM pages WHERE url = ?)""", (f"{BASE}/about",))
    checks.run_audit(conn, sid)
    found = {(i["code"], i["url"]): i for i in checks.open_issues(conn, sid)}
    assert ("very_slow_response", f"{BASE}/") in found and ("slow_response", f"{BASE}/") not in found
    assert found[("very_slow_response", f"{BASE}/")]["severity"] == "high"
    assert ("slow_response", f"{BASE}/about") in found
    assert audit_report._detail_text("very_slow_response", {"ms": 26000}) == "the server took 26.0 s to answer"
