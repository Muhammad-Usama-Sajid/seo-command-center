"""The practice sandbox, end to end: real local HTTP servers, real crawl, real Git commits."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from typer.testing import CliRunner

from scc import blog, checks, cli, db, demo, links, offpage, outreach, sites
from scc import proposals as P
from scc.config import utcnow
from scc.crawler import Crawler
from scc.store import save_crawl

KINDS = ["internal_link", "meta_description", "new_post", "redirect", "schema_jsonld", "title"]


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))  # restored afterwards; demo.start() repoints it
    d = demo.start(site_port=0, competitor_port=0)
    yield d
    d.stop()


def test_render_markdown():
    out = demo.render_markdown("## Title & more\n\nSome **bold** text with a [link](/x/).\n\n- one\n- two\n\n<img src=\"/a.png\">")
    assert "<h2>Title &amp; more</h2>" in out
    assert '<p>Some <strong>bold</strong> text with a <a href="/x/">link</a>.</p>' in out
    assert "<ul><li>one</li><li>two</li></ul>" in out and '<img src="/a.png">' in out


def test_sandbox_is_separate_and_complete(sandbox, tmp_path):
    assert sandbox.base == tmp_path / "demo" and demo.is_demo_dir(sandbox.base)
    assert not (tmp_path / "scc.db").exists()  # the real database was never opened
    assert demo.info()["site_url"] == sandbox.site_url

    conn = db.connect()
    site = sites.get_site(conn, "demo")
    codes = {i["code"] for i in checks.open_issues(conn, site["id"])}
    assert {"broken_page", "broken_internal_link", "missing_meta_description", "homepage_no_entity_schema",
            "orphan_page", "ai_search_bot_blocked", "title_too_long", "title_too_short", "multiple_h1",
            "duplicate_meta_description", "images_missing_alt", "thin_content"} <= codes
    assert "https_missing" not in codes  # a site served from this PC is not told to buy a certificate

    pending = P.list_(conn, site["id"], "pending")
    assert sorted(p["kind"] for p in pending) == KINDS
    assert {p["risk"] for p in pending} == {"low", "medium", "high"}
    assert all(P.as_dict(p)["summary"] for p in pending)

    old = P.as_dict(P._get(conn, sandbox.summary["historic_proposal"]))
    assert set(old["results"]) == {"14", "30"}
    assert old["results"]["30"]["delta"]["clicks"] > 0 and old["results"]["30"]["delta"]["avg_position"] < 0
    conn.close()


def test_site_server_behaves_like_a_host(sandbox):
    get = lambda path, **kw: httpx.get(sandbox.site_url + path, follow_redirects=False, **kw)  # noqa: E731
    assert get("/services").headers["location"] == "/services/"
    assert get("/nope/").status_code == 404 and "noindex" in get("/nope/").text
    assert get("/robots.txt").headers["content-type"].startswith("text/plain")
    assert "PerplexityBot" in get("/robots.txt").text
    assert get("/_redirects").status_code == 404 and get("/../demo.json").status_code == 404
    sitemap = get("/sitemap.xml").text
    assert f"{sandbox.site_url}/portfolio-old/</loc>" in sitemap and "old-pricing" not in sitemap
    assert httpx.head(sandbox.site_url + "/").status_code == 200
    assert "Small business website resources" in httpx.get(sandbox.competitor_url + "/resources/").text


def test_approved_changes_show_on_the_site_at_once(sandbox):
    url = sandbox.site_url
    get = lambda path: httpx.get(url + path, follow_redirects=False)  # noqa: E731
    conn = db.connect()
    site = sites.get_site(conn, "demo")
    ids = {p["kind"]: p["id"] for p in P.list_(conn, site["id"], "pending")}

    def approve_and_publish(kind: str) -> None:
        confirm = f"APPROVE {ids[kind]}" if kind == "redirect" else None
        P.approve(conn, ids[kind], decided_by="tester", typed_confirmation=confirm)
        P.publish(conn, ids[kind], actor="tester")

    assert "<title>Services | Demo Agency" in get("/services/").text
    approve_and_publish("title")
    assert "<title>Web Design Services for Small Businesses | Demo Agency</title>" in get("/services/").text

    assert get("/old-pricing/").status_code == 404
    approve_and_publish("redirect")
    moved = get("/old-pricing/")
    assert moved.status_code == 301 and moved.headers["location"] == "/services/"

    approve_and_publish("new_post")
    post = get("/blog/how-to-choose-a-web-designer-for-your-small-business/")
    assert post.status_code == 200 and "FAQPage" in post.text and "<h2>Frequently asked questions</h2>" in post.text
    assert "How to Choose a Web Designer" in get("/blog/").text

    for kind in ("meta_description", "schema_jsonld", "internal_link"):
        approve_and_publish(kind)
    home = get("/").text
    assert '<meta name="description" content="Demo Agency designs' in home and "ProfessionalService" in home
    assert '<a href="/services/">web design services</a>' in get("/blog/website-speed-basics/").text

    result = asyncio.run(Crawler(url + "/", max_pages=200, delay=0).run())
    crawl_id = save_crawl(conn, site["id"], result, started_at=utcnow(), max_pages=200)
    summary = checks.run_audit(conn, site["id"], crawl_id)
    codes = {i["code"] for i in checks.open_issues(conn, site["id"])}
    assert summary["resolved"] >= 5
    assert not {"broken_page", "broken_internal_link", "missing_meta_description", "title_too_long",
                "homepage_no_entity_schema"} & codes

    P.rollback(conn, ids["title"], actor="tester")
    assert "<title>Services | Demo Agency" in get("/services/").text
    P.rollback(conn, ids["new_post"], actor="tester")
    assert get("/blog/how-to-choose-a-web-designer-for-your-small-business/").status_code == 404
    conn.close()


def test_topics_lost_links_and_outreach_work_offline(sandbox):
    url = sandbox.site_url
    conn = db.connect()
    site = sites.get_site(conn, "demo")
    cfg = json.loads(site["config"])
    topics = (blog.gsc_topics(conn, site["id"]) + blog.service_topics(cfg["services"])
              + asyncio.run(blog.competitor_topics(blog.own_texts(conn, site["id"]), cfg["competitors"])))
    ranked = {t["topic"]: t for t in blog.rank_topics(conn, site["id"], topics, 30)}
    assert ranked["website maintenance checklist"]["source"] == "competitor_gap"
    assert ranked["how much does a website cost"]["action"] == "new"
    assert ranked["web design services for small business"]["action"] == "refresh"
    assert ranked["web design services for small business"]["target_url"] == url + "/services/"
    assert "how to choose a web designer" not in ranked  # the sample brief already covers it
    assert "choosing a domain name" not in ranked        # we already have that post

    lost = offpage.lost_links(conn, site)
    assert [t.target_url for t in lost] == [url + "/old-pricing/"]
    assert lost[0].suggestion == url + "/services/" and len(lost[0].referring_domains) == 2

    # The services title starts with one word and a brand name, so the anchor comes from the
    # Search Console query the page already ranks for.
    found = links.suggest_for_site(conn, site, url + "/services/")
    assert [(s.source_url, s.anchor) for s in found] == [(url + "/blog/website-speed-basics/", "web design services")]

    prospects = {p["tactic"]: p for p in outreach.list_prospects(conn, site["id"])}
    assert prospects["resource_page"]["spam_risk"] == 0 and prospects["resource_page"]["outreach_id"]
    assert prospects["guest_post"]["spam_risk"] >= 0.6 and not prospects["guest_post"]["outreach_id"]
    conn.close()


def test_cli_demo_flag_reuse_and_reset(tmp_path, monkeypatch):
    runner = CliRunner()

    def seo(*args: str):
        monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))  # each real run is a fresh process
        return runner.invoke(cli.app, list(args))

    out = seo("--demo", "site", "list")
    assert out.exit_code == 1 and "seo demo" in out.output  # not created yet

    out = seo("demo", "--setup-only", "--site-port", "0", "--competitor-port", "0")
    assert out.exit_code == 0, out.output
    assert "Created the practice sandbox" in out.output and "6 changes waiting" in out.output

    out = seo("--demo", "proposals", "list")
    assert out.exit_code == 0 and "Redirect" in out.output and "New blog post" in out.output
    out = seo("--demo", "results")
    assert out.exit_code == 0 and "30 days" in out.output
    assert "No sites yet" in seo("site", "list").output  # real data is untouched

    out = seo("demo", "--setup-only")
    assert out.exit_code == 0 and "Opened the practice sandbox" in out.output
    out = seo("demo", "--setup-only", "--reset", "--site-port", "0", "--competitor-port", "0")
    assert out.exit_code == 0 and "Created the practice sandbox" in out.output


def test_reset_only_removes_its_own_files(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    base = tmp_path / "demo"
    base.mkdir()
    (base / "my-notes.txt").write_text("keep me")
    d = demo.start(site_port=0, competitor_port=0)
    d.stop()
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    d = demo.start(reset=True, site_port=0, competitor_port=0)
    d.stop()
    assert (base / "my-notes.txt").read_text() == "keep me"
