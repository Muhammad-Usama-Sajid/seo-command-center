from __future__ import annotations

import asyncio

import httpx
import pytest

from scc import checks, citations, geo, offpage, outreach, proposals as P, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE
from .test_proposals import git, repo  # noqa: F401  (fixture)


@pytest.fixture
def site(conn, transport, repo):  # noqa: F811
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main", "site_url": BASE,
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}],
                                    "services": ["web design", "seo audits"],
                                    "nap": {"name": "Example Co", "phone": "+92 300 1234567", "city": "Lahore"}})
    return sites.get_site(conn, "demo")


@pytest.fixture
def web(monkeypatch):
    """Fake third-party pages for link checks and prospect scoring."""
    pages: dict[str, tuple[int, str]] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        status, html = pages.get(str(req.url), (404, "<html><title>Not found</title></html>"))
        return httpx.Response(status, text=html, headers={"content-type": "text/html; charset=utf-8"})

    monkeypatch.setattr(offpage, "TRANSPORT", httpx.MockTransport(handler))
    return pages


def write_csv(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_bytes(text.encode(encoding))
    return p


# ------------------------------------------------------------------ import

def test_import_pairs_and_summaries(conn, site, tmp_path):
    bing = write_csv(tmp_path, "bing.csv",
                     "Source Url,Target Url,Anchor Text\n"
                     "https://blog.other.test/post,https://example.test/missing,our guide\n"
                     "https://news.test/a,https://example.test/about,Example Co\n"
                     "https://example.test/internal,https://example.test/about,self link\n"
                     "https://news.test/b,https://unrelated.test/,not ours\n")
    s = offpage.import_backlinks(conn, site, bing, origin="bing")
    assert (s["added"], s["skipped"]) == (2, 2)
    assert s["columns"]["source"] == "Source Url" and s["columns"]["anchor"] == "Anchor Text"
    assert offpage.import_backlinks(conn, site, bing, origin="bing")["updated"] == 2

    gsc = write_csv(tmp_path, "gsc.csv", "Target page,Incoming links,Linking sites\n"
                                         "https://example.test/orphan-page-old,12,3\n", encoding="utf-16")
    s = offpage.import_backlinks(conn, site, gsc, origin="gsc")
    assert s["added"] == 1 and s["columns"]["source"] is None
    row = conn.execute("SELECT * FROM backlinks WHERE source_url = ''").fetchone()
    assert row["link_count"] == 12

    with pytest.raises(offpage.OffpageError, match="headers were"):
        offpage.import_backlinks(conn, site, write_csv(tmp_path, "x.csv", "Foo,Bar\n1,2\n"))


def test_lost_links_and_suggestions(conn, site, tmp_path, web):
    offpage.import_backlinks(conn, site, write_csv(
        tmp_path, "b.csv", "Source Url,Target Url\nhttps://a.test/1,https://example.test/missing\n"
                           "https://b.test/2,https://example.test/missing\nhttps://c.test/3,https://example.test/about\n"
                           "https://d.test/4,https://example.test/orphan-page-old\n"))
    assert offpage.lost_links(conn, site) != []  # /missing is a 404 in the crawl
    lost = {t.target_url: t for t in offpage.lost_links(conn, site, check_live=True)}  # orphan-page-old -> 404 (web)
    assert set(lost) == {f"{BASE}/missing", f"{BASE}/orphan-page-old"}
    assert lost[f"{BASE}/missing"].referring_domains == ["a.test", "b.test"]
    assert lost[f"{BASE}/missing"].suggestion == f"{BASE}/" and lost[f"{BASE}/missing"].confidence == 0.3
    assert lost[f"{BASE}/orphan-page-old"].suggestion == f"{BASE}/orphan"
    assert lost[f"{BASE}/orphan-page-old"].confidence >= 0.5


# ------------------------------------------------------------------ redirect proposals

def test_redirect_proposal_end_to_end(conn, site, repo):  # noqa: F811
    with pytest.raises(P.ProposalError, match="live page"):
        P.create(conn, site, f"{BASE}/about", "redirect", {"to": "/"}, reason="", created_by="t")
    with pytest.raises(P.ProposalError, match="status"):
        P.create(conn, site, f"{BASE}/missing", "redirect", {"to": "/", "status": 200}, reason="", created_by="t")
    pid = P.create(conn, site, f"{BASE}/missing", "redirect", {"to": f"{BASE}/about"}, reason="2 sites link here",
                   created_by="mcp")
    p = P.as_dict(P._get(conn, pid))
    assert p["risk"] == "high" and p["before_value"] == "returns 404"
    assert p["evidence"]["issue_code"] == "broken_page"
    with pytest.raises(P.ProposalError, match=f"APPROVE {pid}"):
        P.approve(conn, pid, decided_by="me")
    P.approve(conn, pid, decided_by="me", typed_confirmation=f"APPROVE {pid}")
    P.publish(conn, pid, actor="me")
    assert (repo / "public/_redirects").read_text() == "/missing /about 301\n"

    pid2 = P.create(conn, site, f"{BASE}/old", "redirect", {"to": "/new/"}, reason="", created_by="t")
    P.approve(conn, pid2, decided_by="me", typed_confirmation=f"APPROVE {pid2}")
    P.publish(conn, pid2, actor="me")
    assert (repo / "public/_redirects").read_text().splitlines() == ["/missing /about 301", "/old /new/ 301"]

    P.rollback(conn, pid, actor="me")
    assert (repo / "public/_redirects").read_text().splitlines() == ["/old /new/ 301"]
    assert git(repo, "status", "--porcelain") == ""


def test_redirect_refuses_existing_page_and_duplicates(repo):  # noqa: F811
    from scc.adapters import AdapterError
    from scc.adapters.git_repo import GitRepoAdapter

    a = GitRepoAdapter({"repo_path": str(repo), "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}]})
    with pytest.raises(AdapterError, match="still a page"):
        a.add_redirect("/about/", "/", 301, message="m")
    a.add_redirect("/gone/", "/", 301, message="m")
    with pytest.raises(AdapterError, match="already has a rule"):
        a.add_redirect("/gone", "/about/", 301, message="m")


# ------------------------------------------------------------------ outreach

def test_prospect_scoring_and_drafts(conn, site, web):
    web["https://good.test/resources/"] = (200, "<html><head><title>Small business web design resources</title></head>"
                                                "<body>Our favourite web design and SEO audits guides.</body></html>")
    web["https://spam.test/"] = (200, "<html><title>Guest posts</title><body>Casino bonus! Buy backlinks today, "
                                      "paid guest posts from $20.</body></html>")
    good = outreach.add_prospect(conn, site, "https://good.test/resources/", "resource_page")
    bad = outreach.add_prospect(conn, site, "https://spam.test/", "guest_post")
    assert good["relevance"] > 0 and good["spam_risk"] == 0
    assert bad["spam_risk"] >= 0.6 and any("sells links" in s for s in bad["signals"])
    with pytest.raises(outreach.OutreachError, match="spammy"):
        outreach.save_draft(conn, site, bad["id"], "Hi", "x " * 60)
    with pytest.raises(outreach.OutreachError, match="already"):
        outreach.add_prospect(conn, site, "https://good.test/resources/", "resource_page")
    with pytest.raises(outreach.OutreachError, match="our own site"):
        outreach.add_prospect(conn, site, f"{BASE}/about", "partner")

    lazy = outreach.save_draft(conn, site, good["id"], "Link request",
                               "Dear Sir/Madam, please add a dofollow link to our site. " + "Thanks. " * 20)
    warns = " | ".join(lazy["warnings"])
    assert "generic greeting" in warns and "payment" in warns and "their site" in warns
    subject, body = outreach.template_draft(conn, site, good["id"], f"{BASE}/about/", sender="Moiz")
    assert "Small business web design resources" in body and f"{BASE}/about/" in body
    ok = outreach.save_draft(conn, site, good["id"], subject, body)
    assert ok["warnings"] == []


def test_live_link_tracking(conn, site, web):
    page = "https://good.test/resources/"
    web[page] = (200, "<html><title>Resources</title><body>web design</body></html>")
    pid = outreach.add_prospect(conn, site, page, "resource_page")["id"]
    oid = outreach.save_draft(conn, site, pid, "A resource for Resources",
                              f"Hi, your page Resources at good.test is useful. Ours fits: {BASE}/about/ " + "ok " * 40)[
        "outreach_id"]
    outreach.set_status(conn, oid, "sent", actor="me")
    assert outreach.check_live(conn, site, oid)["live"] is False
    web[page] = (200, f'<html><body><a href="{BASE}/about/" rel="nofollow">Example Co</a></body></html>')
    r = outreach.check_live(conn, site, oid)
    assert r["live"] and r["links"][0]["rel"] == "nofollow"
    assert conn.execute("SELECT status FROM outreach WHERE id = ?", (oid,)).fetchone()[0] == "live"
    assert conn.execute("SELECT live FROM backlinks WHERE source_url = ?", (page,)).fetchone()[0] == 1
    web[page] = (200, "<html><body>link removed</body></html>")
    outreach.check_live(conn, site, oid)
    assert conn.execute("SELECT status FROM outreach WHERE id = ?", (oid,)).fetchone()[0] == "lost"
    with pytest.raises(outreach.OutreachError):
        outreach.set_status(conn, oid, "bought", actor="me")


# ------------------------------------------------------------------ citations + GEO

def test_citations_and_nap(conn, site, web):
    assert citations.init(conn, site) == len(citations.DIRECTORIES)
    assert citations.init(conn, site) == 0
    web["https://clutch.test/example"] = (200, "<html><body>Example Co, Lahore. Call 0300-1234567</body></html>")
    web["https://goodfirms.test/example"] = (200, "<html><body>Example Company, Karachi</body></html>")
    citations.update(conn, site, "clutch", status="live", url="https://clutch.test/example")
    citations.update(conn, site, "GoodFirms", status="live", url="https://goodfirms.test/example")
    with pytest.raises(citations.CitationError):
        citations.update(conn, site, "Clutch", status="bought")
    res = {r["directory"]: r for r in citations.check_nap(conn, site)}
    assert res["Clutch"]["nap_ok"] is True
    assert res["GoodFirms"]["nap_ok"] is False and res["GoodFirms"]["city"] is False


def test_geo_import_and_manual_checks(conn, site, tmp_path):
    f = write_csv(tmp_path, "ai.csv", "Date,Cited page,Citations\n2026-10-01,https://example.test/about,4\n"
                                      "10/02/2026,https://example.test/,2\nbad-date,https://example.test/,9\n")
    s = geo.import_bing_ai(conn, site, f)
    assert s["rows"] == 2
    geo.log_check(conn, site, engine="chatgpt", prompt="best web design agency in Lahore", cited=False)
    with pytest.raises(ValueError):
        geo.log_check(conn, site, engine="altavista", prompt="x", cited=True)
    r = geo.report(conn, site["id"])
    assert r["top_pages"][0] == {"page": f"{BASE}/about", "citations": 4}
    assert r["manual_checks"] == {"checks": 1, "cited": 0}
    with pytest.raises(offpage.OffpageError):
        geo.import_bing_ai(conn, site, write_csv(tmp_path, "y.csv", "Foo\nbar\n"))
