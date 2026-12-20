from __future__ import annotations

import asyncio
from datetime import date

import pytest

from scc import gsc, report, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


@pytest.fixture
def crawled(conn, transport):
    site_id = sites.add_site(conn, "demo", BASE, "custom", "sc-domain:example.test")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    crawl_id = save_crawl(conn, site_id, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    return site_id, crawl_id


def test_save_crawl(conn, crawled):
    site_id, crawl_id = crawled
    run = conn.execute("SELECT * FROM crawl_runs WHERE id = ?", (crawl_id,)).fetchone()
    assert run["status"] == "done" and run["pages_crawled"] == 10
    in_sitemap = {r[0] for r in conn.execute("SELECT url FROM pages WHERE in_sitemap = 1")}
    assert in_sitemap == {f"{BASE}/", f"{BASE}/about", f"{BASE}/orphan"}
    assert conn.execute("SELECT COUNT(*) FROM links WHERE crawl_id = ?", (crawl_id,)).fetchone()[0] > 0
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["site.add", "crawl.done"]


def test_recrawl_keeps_page_ids(conn, transport, crawled):
    site_id, _ = crawled
    before = dict(conn.execute("SELECT url, id FROM pages"))
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, site_id, result, started_at="2026-11-13T00:00:00Z", max_pages=500)
    assert dict(conn.execute("SELECT url, id FROM pages")) == before


def test_inventory(conn, crawled):
    site_id, _ = crawled
    inv = report.inventory(conn, site_id)["crawl"]
    L = inv["lists"]
    assert inv["status"] == {"2xx": 9, "4xx": 1}
    assert L["redirects"] == [f"{BASE}/old"]
    assert L["broken"] == [f"404 {BASE}/missing"]
    assert L["noindex"] == [f"{BASE}/deep/4"]
    assert f"{BASE}/about" in L["multiple_h1"]
    assert f"{BASE}/orphan" in L["orphans_sitemap_only"]
    assert f"{BASE}/new" in L["not_in_sitemap"]
    assert f"{BASE}/new" not in L["under_200_words"]
    assert set(L["deeper_than_3_clicks"]) == {f"{BASE}/deep/3"}  # deep/4 is noindex
    assert inv["duplicate_titles"] == {"deep": [f"{BASE}/deep/1", f"{BASE}/deep/2"]}


class FakeSession:
    """Stands in for google.auth AuthorizedSession; records requests."""

    def __init__(self, rows_by_dims):
        self.rows_by_dims = rows_by_dims
        self.bodies = []

    def post(self, url, json, timeout):
        self.bodies.append(json)
        rows = self.rows_by_dims[tuple(json["dimensions"])]
        chunk = rows[json["startRow"]: json["startRow"] + json["rowLimit"]]
        return _Resp({"rows": chunk})


class _Resp:
    status_code = 200
    text = ""

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def test_gsc_pull_and_report(conn, crawled, monkeypatch):
    site_id, _ = crawled
    monkeypatch.setattr(gsc, "ROW_LIMIT", 2)  # force pagination
    page_rows = [
        {"keys": ["2026-11-01", f"{BASE}/"], "clicks": 5, "impressions": 100, "ctr": 0.05, "position": 4.0},
        {"keys": ["2026-11-01", f"{BASE}/about"], "clicks": 1, "impressions": 50, "ctr": 0.02, "position": 12.0},
        {"keys": ["2026-11-02", f"{BASE}/"], "clicks": 3, "impressions": 100, "ctr": 0.03, "position": 6.0},
        {"keys": ["2026-11-02", f"{BASE}/gone"], "clicks": 0, "impressions": 7, "ctr": 0.0, "position": 30.0},
    ]
    query_rows = [
        {"keys": ["2026-11-01", f"{BASE}/", "web design"], "clicks": 5, "impressions": 90, "ctr": 0.05, "position": 4.0},
    ]
    dims = {("date", "country"): [{"keys": ["2026-11-01", "usa"], "clicks": 6, "impressions": 150, "position": 5.0}],
            ("date", "device"): [{"keys": ["2026-11-01", "MOBILE"], "clicks": 6, "impressions": 150, "position": 5.0}]}
    session = FakeSession({("date", "page"): page_rows, ("date", "page", "query"): query_rows, **dims})
    site = sites.get_site(conn, "demo")
    summary = gsc.pull(conn, site, days=28, session=session, today=date(2026, 11, 12))

    assert summary == {"property": "sc-domain:example.test", "start": "2026-10-13", "end": "2026-11-09",
                       "page_rows": 4, "query_rows": 1, "country_device_rows": 2}
    assert [b["startRow"] for b in session.bodies] == [0, 2, 4, 0, 0, 0]

    # Re-pulling is idempotent (upsert, no duplicates).
    gsc.pull(conn, site, days=28, session=FakeSession({("date", "page"): page_rows,
                                                       ("date", "page", "query"): query_rows, **dims}),
             today=date(2026, 11, 12))
    assert conn.execute("SELECT COUNT(*) FROM gsc_metrics").fetchone()[0] == 5

    g = report.inventory(conn, site_id)["gsc"]
    assert (g["clicks"], g["impressions"]) == (9, 257)
    assert g["top_pages"][0] == {"page": f"{BASE}/", "clicks": 8, "impressions": 200, "avg_position": 5.0}
    assert g["in_gsc_not_crawled"] == [f"{BASE}/gone"]
    assert f"{BASE}/orphan" in g["indexable_with_zero_impressions"]


def test_gsc_pull_needs_property(conn):
    sites.add_site(conn, "nogsc", BASE, "wordpress")
    with pytest.raises(gsc.GSCError, match="no GSC property"):
        gsc.pull(conn, sites.get_site(conn, "nogsc"), session=object())
