"""Overview dashboard: area scores from the crawl summary, 'not measured' instead of 100, notices capped,
the overall score as the average of measured areas, and 'do these first' ranked by effect per effort."""

import json

from scc import insights, sites


def _crawl(conn, sid, by_code, pages=100, at="2026-11-01T00:00:00Z"):
    with conn:
        conn.execute("""INSERT INTO crawl_runs (site_id, started_at, finished_at, status, start_url, pages_crawled, max_pages,
                        audit_summary) VALUES (?, ?, ?, 'done', 'https://a.example/', ?, 500, ?)""",
                     (sid, at, at, pages, json.dumps({"health": 90, "pages": pages, "pages_with_errors": 1,
                                                      "by_code": by_code, "by_severity": {}})))


def test_scores_and_next_steps(conn, monkeypatch):
    # The simple area formula is the fallback when the client report cannot be built.
    monkeypatch.setattr(insights, "_report_scores", lambda *a, **k: None)
    sid = sites.add_site(conn, "a", "https://a.example/", "custom")
    _crawl(conn, sid, {"multiple_h1": 100, "thin_content": 100, "duplicate_meta_description": 100,
                       "missing_title": 1, "duplicate_title": 50})
    d = insights.dashboard(conn, sid)
    areas = {a["key"]: a for a in d["areas"]}
    assert areas["speed"]["score"] is None  # nothing tested: not measured, never 100
    assert areas["access"]["score"] == 100 or areas["access"]["score"] is None
    content = areas["content"]["score"]
    # missing_title (high, 1 page) 10.5 + duplicate_title (medium, half the pages) 17.5 + notices capped at 20
    # missing_title (high, 1 page) 10.5 + duplicate_title (medium, half the pages) 17.5 + 3 template-wide notices 3 x 6
    assert content == round(100 - 10.5 - 17.5 - 18)
    measured = [a["score"] for a in d["areas"] if a["score"] is not None]
    assert d["score"] == round(sum(measured) / len(measured)) and d["band"] in ("Good", "Needs work", "Poor")
    assert d["next"][0]["code"] == "missing_title" or d["next"][0]["code"] == "duplicate_title"
    assert all(r["severity"] in ("high", "medium") for r in d["next"])
    _crawl(conn, sid, {"missing_title": 1}, at="2026-11-08T00:00:00Z")
    d2 = insights.dashboard(conn, sid)
    assert d2["change"]["fixed"] >= 300 and d2["change"]["score"] > 0
    assert insights.health_band(95) == "Good" and insights.health_band(49) == "Poor"


def test_dashboard_uses_report_scores(conn):
    """When the client report builds, the dashboard shows exactly its overall and area scores."""
    from scc import audit_report

    sid = sites.add_site(conn, "b", "https://b.example/", "custom")
    _crawl(conn, sid, {"missing_title": 1})
    rep = audit_report.build(conn, sites.get_site(conn, "b"))
    d = insights.dashboard(conn, sid)
    assert d["score"] == rep["overall"]
    assert [a["key"] for a in d["areas"]] == [a["key"] for a in rep["areas"]]
