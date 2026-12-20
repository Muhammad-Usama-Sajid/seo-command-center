from __future__ import annotations

import asyncio

import httpx
import pytest

from scc import checks, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE, PAGES, handler, page


def crawl_into(conn, site_id, transport):
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    return save_crawl(conn, site_id, result, started_at="2026-11-12T00:00:00Z", max_pages=500)


@pytest.fixture
def site_id(conn, transport):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    crawl_into(conn, sid, transport)
    return sid


def found(conn, site_id) -> set[tuple[str, str | None, str]]:
    return {(i["code"], i["url"], i["subject"]) for i in checks.open_issues(conn, site_id)}


def test_catalog_is_consistent():
    assert len(checks.CATALOG) == len(checks.CHECKS)
    for c in checks.CHECKS:
        assert c.severity in checks.SEVERITY_ORDER
        assert c.title and c.fix


def test_audit_findings(conn, site_id):
    summary = checks.run_audit(conn, site_id)
    assert summary["new"] == summary["open"] > 0 and summary["resolved"] == 0
    f = found(conn, site_id)
    expected = {
        ("broken_page", f"{BASE}/missing", ""),
        ("broken_internal_link", f"{BASE}/", f"{BASE}/missing"),
        ("link_to_redirect", f"{BASE}/", f"{BASE}/old"),
        ("orphan_page", f"{BASE}/orphan", ""),
        ("deep_page", f"{BASE}/deep/3", ""),
        ("duplicate_title", f"{BASE}/deep/1", ""),
        ("duplicate_title", f"{BASE}/deep/2", ""),
        ("multiple_h1", f"{BASE}/about", ""),
        ("invalid_jsonld", f"{BASE}/about", ""),
        ("not_in_sitemap", f"{BASE}/new", ""),
        ("canonical_missing", f"{BASE}/", ""),
        ("missing_viewport", f"{BASE}/", ""),
        ("missing_lang", f"{BASE}/", ""),
        ("ai_search_bot_blocked", None, "PerplexityBot"),
        ("ai_training_bot_blocked", None, "GPTBot"),
    }
    assert expected <= f, expected - f
    codes = {c for c, _, _ in f}
    # Things that must NOT be reported for this site:
    assert "homepage_no_entity_schema" not in codes      # homepage has Organization in @graph
    assert "https_missing" not in codes
    assert "sitemap_missing" not in codes
    assert ("ai_search_bot_blocked", None, "OAI-SearchBot") not in f
    # noindex pages are skipped by on-page checks
    assert not any(u == f"{BASE}/deep/4" and c not in ("missing_viewport", "missing_lang", "missing_charset", "missing_doctype")
                   for c, u, _ in f)


def test_audit_is_idempotent_and_resolves(conn, site_id):
    checks.run_audit(conn, site_id)
    first = {(i["id"], i["first_seen"]) for i in checks.open_issues(conn, site_id)}
    again = checks.run_audit(conn, site_id)
    assert again["new"] == 0 and again["resolved"] == 0
    assert {(i["id"], i["first_seen"]) for i in checks.open_issues(conn, site_id)} == first

    # The site owner fixes /missing; next crawl + audit resolves both related issues.
    def fixed(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/missing":
            return httpx.Response(200, text=page("Back", "<h1>Back</h1>"), headers={"content-type": "text/html"})
        return handler(request)

    crawl_into(conn, site_id, httpx.MockTransport(fixed))
    result = checks.run_audit(conn, site_id)
    assert result["resolved"] >= 2
    f = found(conn, site_id)
    assert ("broken_page", f"{BASE}/missing", "") not in f
    assert ("broken_internal_link", f"{BASE}/", f"{BASE}/missing") not in f
    resolved = conn.execute("SELECT code FROM issues WHERE resolved_at IS NOT NULL").fetchall()
    assert {"broken_page", "broken_internal_link"} <= {r[0] for r in resolved}


def test_filters_grouping_and_counts(conn, site_id):
    checks.run_audit(conn, site_id)
    geo = checks.open_issues(conn, site_id, discipline="geo")
    assert geo and all(i["discipline"] == "geo" for i in geo)
    high = checks.open_issues(conn, site_id, severity="high")
    assert {i["code"] for i in high} == {"broken_page", "invalid_jsonld"}

    groups = checks.grouped(checks.open_issues(conn, site_id), max_urls=1)
    sev = [checks.SEVERITY_ORDER[g["severity"]] for g in groups]
    assert sev == sorted(sev)  # worst first
    dup = next(g for g in groups if g["code"] == "duplicate_title")
    assert dup["count"] == 2 and len(dup["examples"]) == 1 and dup["fix"]

    c = checks.counts(checks.open_issues(conn, site_id))
    assert c["total"] == sum(c["by_severity"].values()) == sum(c["by_discipline"].values())


def test_site_level_failures(conn):
    """No sitemap, no robots.txt, plain http, homepage without entity schema."""
    def bare(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=PAGES["/new"], headers={"content-type": "text/html"})
        return httpx.Response(404, text="nope", headers={"content-type": "text/html"})

    sid = sites.add_site(conn, "bare", "http://bare.test", "custom")
    result = asyncio.run(Crawler("http://bare.test", delay=0, transport=httpx.MockTransport(bare)).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=10)
    checks.run_audit(conn, sid)
    codes = {i["code"] for i in checks.open_issues(conn, sid)}
    assert {"https_missing", "sitemap_missing", "robots_missing", "homepage_no_entity_schema"} <= codes
    assert "llms_txt_missing" not in codes  # only suggested for documentation sites (2026 evidence)
    assert "not_in_sitemap" not in codes  # pointless without a sitemap
    assert not any(c.startswith("ai_") for c in codes)  # no robots.txt = all bots allowed


def test_audit_without_crawl(conn):
    sid = sites.add_site(conn, "empty", BASE, "custom")
    with pytest.raises(LookupError):
        checks.run_audit(conn, sid)
