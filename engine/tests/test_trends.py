"""Search Console analyses: alerts, drop diagnosis, decay, CTR gaps, brand split, query types."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from scc import sites, trends

BASE = "https://northwind.example"
END = date(2026, 11, 1)


@pytest.fixture
def site(conn):
    sites.add_site(conn, "nw", BASE + "/", "custom")
    return sites.get_site(conn, "nw")


def put(conn, site, rows):
    """rows: (day, page, query, clicks, impressions, position)."""
    conn.executemany("INSERT OR REPLACE INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                     [(site["id"], d.isoformat(), BASE + p, q, c, i, pos) for d, p, q, c, i, pos in rows])
    conn.commit()


def steady(days: int, *, clicks=40, impressions=800, drop_from: int | None = None, factor=1.0, pages=("/a", "/b")):
    rows = []
    for k in range(days):
        d = END - timedelta(days=days - 1 - k)
        f = factor if drop_from is not None and k >= drop_from else 1.0
        for p in pages:
            c, i = round(clicks / len(pages) * f), round(impressions / len(pages) * f)
            rows += [(d, p, "", c, i, 6.0), (d, p, f"web design {p[1:]}", c, i, 6.0)]
    return rows


def test_quiet_when_nothing_moved(conn, site):
    put(conn, site, steady(56))
    a = trends.anomalies(conn, site)
    assert a["all_clear"] and a["alerts"] == []


def test_level_shift_alert_and_diagnosis(conn, site):
    put(conn, site, steady(90, drop_from=80, factor=0.5))
    a = trends.anomalies(conn, site)
    kinds = [x["kind"] for x in a["alerts"]]
    assert "level_shift" in kinds and "week_clicks" not in kinds  # one alert for one drop
    shift = next(x for x in a["alerts"] if x["kind"] == "level_shift")
    assert shift["since"] == (END - timedelta(days=9)).isoformat()

    d = trends.diagnose_drop(conn, site)
    assert d["found"] and d["break"] == shift["since"]
    assert d["clicks_change"] == pytest.approx(-0.5, abs=0.05)
    # Same ranking, impressions halved too -> fewer searches or pages left Google, not a CTR problem.
    assert d["likely"][0] == "Fewer searches, or pages left Google"
    assert not next(c for c in d["causes"] if c["key"] == "ctr")["fits"]


def test_ctr_cause(conn, site):
    rows = []
    for k in range(60):
        d = END - timedelta(days=59 - k)
        c = 40 if k < 45 else 15
        rows += [(d, "/a", "", c, 800, 4.0), (d, "/a", "web design", c, 800, 4.0)]
    put(conn, site, rows)
    d = trends.diagnose_drop(conn, site)
    assert d["found"] and d["likely"][0] == "Fewer people click (same rankings)"


def test_pages_gone_and_bad_day(conn, site):
    rows = steady(40, pages=("/a",))
    rows += [(END - timedelta(days=k), "/gone", "", 3, 30, 9.0) for k in range(8, 40)]
    rows = [r for r in rows if not (r[0] == END - timedelta(days=1) and r[1] == "/a")]
    rows += [(END - timedelta(days=1), "/a", "", 2, 40, 6.0)]
    put(conn, site, rows)
    a = trends.anomalies(conn, site)
    gone = next(x for x in a["alerts"] if x["kind"] == "pages_gone")
    assert gone["pages"][0]["page"] == BASE + "/gone"
    assert any(x["kind"] == "bad_day" for x in a["alerts"])


def test_content_decay_actions(conn, site):
    rows = []
    for k in range(200):
        d = END - timedelta(days=199 - k)
        old = k < 120
        # /refresh slipped in rank; /snippet kept its rank but lost clicks; /retarget lost one big search.
        rows += [(d, "/refresh", "", 10 if old else 3, 200, 4.0 if old else 9.0)]
        rows += [(d, "/snippet", "", 10 if old else 4, 300, 3.0)]
        rows += [(d, "/retarget", "", 10 if old else 3, 200, 5.0),
                 (d, "/retarget", "main search", 8 if old else 1, 150, 5.0),
                 (d, "/retarget", "side search", 2, 50, 5.0)]
        rows += [(d, "/fine", "", 5, 100, 5.0)]
    put(conn, site, rows)
    dec = trends.content_decay(conn, site)
    by = {p["page"]: p for p in dec["pages"]}
    assert BASE + "/fine" not in by
    assert by[BASE + "/refresh"]["action"] == "Refresh"
    assert by[BASE + "/snippet"]["action"] == "Rewrite title"
    assert by[BASE + "/retarget"]["action"] == "Retarget"
    assert by[BASE + "/refresh"]["severity"] == "severe"
    assert dec["pages"][0]["lost"] >= dec["pages"][-1]["lost"]


def test_decay_needs_history(conn, site):
    put(conn, site, steady(30))
    assert "3 months" in trends.content_decay(conn, site)["note"]


def test_ctr_gaps_and_brand(conn, site):
    rows = []
    for k in range(28):
        d = END - timedelta(days=27 - k)
        rows += [(d, "/a", "web design agency", 0, 20, 2.0),          # position 2, no clicks: big gap
                 (d, "/b", "website prices", 3, 20, 2.1),             # healthy
                 (d, "/", "northwind studio", 0, 20, 1.0),            # brand: never a CTR task
                 (d, "/c", "jumpy search", 0, 20, 3.0 if k % 2 else 9.0)]  # unstable position: skipped
    put(conn, site, rows)
    gaps = trends.ctr_gaps(conn, site)
    assert [p["page"] for p in gaps["pages"]] == [BASE + "/a"]
    assert gaps["searches"][0]["query"] == "web design agency" and gaps["searches"][0]["missed_clicks"] > 30

    assert trends.brand_terms(site) == ["northwind"]
    assert trends.is_brand("Northwind Studio prices", ["northwind"])
    assert trends.is_brand("north wind studio", ["northwind"])
    assert trends.is_brand("nw studio", ["re:\\bnw\\b"])
    assert not trends.is_brand("web design", ["northwind"])
    split = trends.brand_split(conn, site)
    assert split["current"]["brand"]["impressions"] == 560 and split["terms_automatic"]


def test_brand_suggestions_and_setting(conn, site):
    put(conn, site, [(END, "/", "northwnd reviews", 1, 30, 1.0), (END, "/", "", 1, 30, 1.0)])
    assert "northwnd" in trends.suggest_brand_terms(conn, site)
    assert trends.set_brand_terms(conn, "nw", ["Northwind", " ", "re:\\bnw\\b"]) == ["northwind", "re:\\bnw\\b"]
    with pytest.raises(ValueError):
        trends.set_brand_terms(conn, "nw", ["re:("])
    assert not trends.brand_split(conn, sites.get_site(conn, "nw"))["terms_automatic"]


def test_query_types():
    assert trends.query_type("site:example.com") == "operator"
    assert trends.query_type("what about the price for a small shop") == "follow_up"
    assert trends.query_type("can you write a homepage headline for my bakery") == "prompt"
    assert trends.query_type("how much does a website cost for a small bakery business in 2026") == "question"
    assert trends.query_type("how to choose a domain name for a business") == "keyword"
    assert trends.query_type("yes") == "reply"
    assert trends.query_type("web design") == "keyword"


def test_noise_is_not_a_drop(conn, site):
    """A few quiet days on a small site are not a drop (Poisson noise)."""
    import random

    rng = random.Random(3)
    rows = []
    for k in range(60):
        d = END - timedelta(days=59 - k)
        c = rng.choice([0, 1, 2, 3])
        rows += [(d, "/a", "", c, 60, 9.0)]
    put(conn, site, rows)
    assert not trends.diagnose_drop(conn, site)["found"]
    assert trends.anomalies(conn, site)["all_clear"]


def test_site_change_only_on_losing_pages(conn, site):
    from scc import proposals as P

    put(conn, site, steady(90, drop_from=75, factor=0.4, pages=("/a",)) + [
        (END - timedelta(days=89 - k), "/b", "", 20, 300, 4.0) for k in range(90)])
    pid_other = P.create(conn, site, BASE + "/b", "title", "Unrelated page title here", reason="", created_by="t")
    pid_loser = P.create(conn, site, BASE + "/a", "title", "Changed title on the losing page", reason="", created_by="t")
    when = (END - timedelta(days=15)).isoformat() + "T09:00:00Z"
    P.approve(conn, pid_other, decided_by="me")
    P.approve(conn, pid_loser, decided_by="me")
    with conn:
        conn.execute("UPDATE proposals SET status = 'published', published_at = ? WHERE id = ?", (when, pid_other))
    d = trends.diagnose_drop(conn, site)
    assert d["found"] and not next(c for c in d["causes"] if c["key"] == "site_change")["fits"]
    with conn:
        conn.execute("UPDATE proposals SET status = 'published', published_at = ? WHERE id = ?", (when, pid_loser))
    d = trends.diagnose_drop(conn, site)
    assert next(c for c in d["causes"] if c["key"] == "site_change")["fits"]


def test_rank_slip_on_one_page_is_not_called_a_ctr_problem(conn, site):
    """One page slips 3 places among steady pages: the site average barely moves, the diagnosis must still see it."""
    rows = []
    for k in range(60):
        d = END - timedelta(days=59 - k)
        late = k >= 40
        rows += [(d, "/home", "", 8 if late else 25, 500, 9.0 if late else 4.0),
                 (d, "/home", "web agency", 8 if late else 25, 500, 9.0 if late else 4.0)]
        for p in ("/x", "/y", "/z", "/w"):
            rows += [(d, p, "", 10, 400, 12.0), (d, p, f"topic {p}", 10, 400, 12.0)]
    put(conn, site, rows)
    d = trends.diagnose_drop(conn, site)
    assert d["found"] and d["likely"][0] == "The pages that lost also fell in Google"
    assert not next(c for c in d["causes"] if c["key"] == "ctr")["fits"]


def test_outside_events_explain_a_drop(conn, site):
    # A drop that starts the day the May 2026 core update began.
    end = date(2026, 6, 20)
    rows = []
    for k in range(70):
        d = end - timedelta(days=69 - k)
        late = d >= date(2026, 5, 21)
        rows += [(d, "/a", "", 20 if late else 40, 800, 6.0), (d, "/a", "web design", 20 if late else 40, 800, 6.0)]
    put(conn, site, rows)
    d = trends.diagnose_drop(conn, site)
    assert d["found"] and any("May 2026 core update" in e["label"] for e in d["outside_events"])
    alg = next(c for c in d["causes"] if c["key"] == "algorithm")
    assert alg["fits"] and "May 2026 core update" in alg["evidence"]
    evs = trends.events(conn, site, date(2025, 9, 1), date(2025, 9, 30))
    assert any(e["kind"] == "data" and "num=100" in e["label"] for e in evs)
