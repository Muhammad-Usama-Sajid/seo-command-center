from __future__ import annotations

import asyncio
import json
import sys
import types

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from scc import api, audit_report as A, checks, cli, db, sites, speed
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE
from .test_speed_insights import seed_gsc


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "scc.visual", raising=False)  # each test decides whether a visual module exists


def crawl_site(conn, transport, *, name="demo"):
    sid = sites.add_site(conn, name, BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    return sites.get_site(conn, name)


def add_speed(conn, site, url, *, lcp=12_500, perf=24, a11y=88):
    speed.save(conn, site["id"], speed.SpeedResult(
        url=url, device="mobile", source="lighthouse",
        scores={"performance": perf, "accessibility": a11y, "best_practices": 77, "seo": 92},
        lab={"lcp_ms": lcp, "cls": 0.02, "tbt_ms": 3800, "fcp_ms": 7000, "si_ms": 9000, "ttfb_ms": 110,
             "page_bytes": 4_200_000},
        opportunities=[{"id": "unused-javascript", "title": "Reduce unused JavaScript", "savings_ms": 2400}]))


def test_build_numbers_refs_and_template_flags(conn, transport):
    site = crawl_site(conn, transport)
    d = A.build(conn, site)
    snaps = conn.execute("SELECT COUNT(*) FROM crawl_snapshots").fetchone()[0]
    ov = d["overview"]
    assert ov["crawled"] == snaps and ov["indexable"] <= ov["crawled"] and ov["broken"] >= 1  # /missing is a 404
    assert ov["internal_urls"] + ov["external_urls"] == ov["total_urls"] and ov["external_urls"] >= 1
    b = ov["breakdown"]
    assert b["noindex"] == 1 and b["redirect"] >= 1  # /deep/4 is noindex; /old redirects
    # one finding per issue code: no code twice
    codes = [f["code"] for f in d["findings"] + d["minor"]]
    assert len(codes) == len(set(codes))
    # refs: AREA-NN, numbered in order of severity then effort within each area
    for a in d["areas"]:
        fs = [f for f in d["findings"] if f["area"] == a["key"]]
        assert [f["ref"] for f in fs] == [f"{a['prefix']}-{i:02d}" for i in range(1, len(fs) + 1)]
        keys = [(A.SEV_RANK[f["severity"]], A.EFF_RANK[f["effort"]]) for f in fs]
        assert keys == sorted(keys)
    total = len([r for r in conn.execute("SELECT status_code, content_type, error FROM crawl_snapshots")
                 if r[0] == 200 and not r[2] and (r[1] or "").startswith("text/html")])
    for f in d["findings"] + d["minor"]:
        if f["share"] is not None:
            assert f["template"] == (f["pages"] / total > A.TEMPLATE_SHARE)
            assert f"{f['pages']:,}" in f["title"] or f["title"] == f["check_title"] or f["minor"] or "page" in f["title"]
    # counts match the cards; every card has text to act on
    assert sum(d["counts"].values()) == len(d["findings"])
    assert all(f["found"] and f["why"] and f["fix"] for f in d["findings"])
    # the priorities are cards, most severe first
    sev = [A.SEV_RANK[f["severity"]] for f in d["priorities"]]
    assert sev == sorted(sev) and len(d["priorities"]) <= 10


def test_sparse_data_says_what_was_not_measured(conn, transport):
    site = crawl_site(conn, transport)
    d = A.build(conn, site)
    perf = next(a for a in d["areas"] if a["key"] == "performance")
    ux = next(a for a in d["areas"] if a["key"] == "ux")
    assert perf["score"] is None and perf["basis"] == "not_measured"
    assert ux["score"] is None  # no visual review: UI and UX is not scored
    assert d["overall"] is not None and d["search"] is None and d["lighthouse"] == []
    labels = [k for k, _ in d["not_measured"]]
    assert {"Page speed", "Search Console", "Visual design and layout", "AI assistant answers"} <= set(labels)
    html = A.render_html(d)
    assert html.startswith("<!doctype html>") and "<script" not in html.lower()
    assert "Not measured in this audit" in html and "seo speed demo" in html and "Not scored" in html
    for junk in ("None", "nan", "{'", "Traceback"):
        assert f">{junk}<" not in html and f" {junk} " not in html, junk


def test_speed_escalation_and_lighthouse_cards(conn, transport):
    site = crawl_site(conn, transport)
    add_speed(conn, site, f"{BASE}/", lcp=12_500, perf=24)
    checks.run_audit(conn, site["id"])
    d = A.build(conn, site)
    lcp = next(f for f in d["findings"] if f["code"] == "cwv_lcp_poor")
    assert lcp["severity"] == "critical" and lcp["rule"] == "mobile LCP over 10 s" and lcp["ref"] == "PERF-01"
    assert "12.5 s" in lcp["title"]
    perf = next(a for a in d["areas"] if a["key"] == "performance")
    assert perf["score"] == 24 and perf["basis"] == "lighthouse"
    a11y = next(a for a in d["areas"] if a["key"] == "accessibility")
    assert a11y["basis"] == "blend" and a11y["score"] == round((88 + a11y["formula_score"]) / 2)
    card = d["lighthouse"][0]
    assert card["scores"]["Performance"] == 24 and card["metrics"][1]["status"] == A.POOR
    assert d["kpis"][0]["value"] == "12.5 s" and d["kpis"][0]["status"] == A.POOR
    assert d["priorities"][0]["code"] == "cwv_lcp_poor"


def test_severity_rules_and_score_formula():
    g = {"urls": [f"{BASE}/a"], "targets": [], "pages": 1}
    speed_ = {"worst_lcp": None, "min_perf": None}
    assert A._severity("noindex_homepage", "high", g, None, speed_, set())[0] == "critical"
    assert A._severity("broken_page", "high", g, 0.01, speed_, {f"{BASE}/a"}) == ("high", "touches the homepage or a key page")
    assert A._severity("missing_title", "high", g, 0.01, speed_, set())[0] == "medium"  # rare, not a key page
    assert A._severity("duplicate_title", "medium", g, 0.8, speed_, set()) == ("high", "on most pages (template-wide)")
    assert A._severity("multiple_h1", "low", g, 0.8, speed_, set())[0] == "medium"
    assert A._severity("url_too_long", "low", g, 0.8, speed_, set())[0] == "low"  # not one that matters when wide
    assert A._severity("speed_score_low", "medium", g, None, {"worst_lcp": 5000, "min_perf": 20}, set())[0] == "high"
    assert A.area_score([]) == 100
    one_high_wide = [{"severity": "high", "share": 0.9, "template": True, "minor": False}]
    assert A.area_score(one_high_wide) == 75  # 85 by weight, held to 75 by the one-high ceiling
    rare = [{"severity": "medium", "share": 0.01, "template": False, "minor": False}]
    assert 95 < A.area_score(rare) < 100
    assert A.status_of(90) == A.GOOD and A.status_of(89) == A.NEEDS and A.status_of(49) == A.POOR


def test_owner_narrative_and_escaping(conn, transport):
    site = crawl_site(conn, transport)
    sites.update_config(conn, "demo", audit_report={
        "headline": "Great suits <b>deserve</b> a faster site.", "summary": ["First paragraph.", "Second."],
        "recommendation": "rebuild", "client_name": "The Demo Company"})
    with conn:  # crawled text with markup must come out escaped
        conn.execute("UPDATE crawl_snapshots SET title = '<script>alert(1)</script> Home' WHERE title = 'Home'")
    d = A.build(conn, sites.get_site(conn, "demo"))
    assert d["headline"].startswith("Great suits") and d["narrative_source"] == "owner"
    assert d["recommendation"] == "rebuild" and d["client"] == "The Demo Company"
    html = A.render_html(d)
    assert "Great suits &lt;b&gt;deserve&lt;/b&gt;" in html and "Our recommendation" in html
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt; Home" in html


def test_visual_module_is_optional_and_tolerated(conn, transport, monkeypatch):
    site = crawl_site(conn, transport)
    fake = types.ModuleType("scc.visual")
    fake.findings = lambda conn, site: [
        {"code": "cta_hidden", "area": "conversion", "severity": "high", "effort": "low",
         "title": "No booking button on the first phone screen", "found": "On / the first button is 900 px down.",
         "why": "Visitors leave.", "fix": ["Add a button."], "urls": [f"{BASE}/"], "screenshot": None},
        {"area": "ux", "title": ""},  # malformed: skipped
    ]
    monkeypatch.setitem(sys.modules, "scc.visual", fake)
    import scc

    monkeypatch.setattr(scc, "visual", fake, raising=False)
    d = A.build(conn, site)
    f = next(f for f in d["findings"] if f["code"] == "cta_hidden")
    assert f["ref"] == "CRO-01" and f["source"] == "visual" and f["where"] == ["/"]
    assert next(a for a in d["areas"] if a["key"] == "ux")["score"] is not None  # a visual review happened

    def broken(conn, site):
        raise RuntimeError("capture failed")

    fake.findings = broken
    assert A.build(conn, site)["findings"]  # still builds


def test_expert_findings_from_file_each_kept(conn, transport, tmp_path):
    site = crawl_site(conn, transport)
    folder = tmp_path / "visual" / "demo"
    folder.mkdir(parents=True)
    items = [{"id": i, "code": "expert_review", "area": "ux", "severity": "medium", "effort": "medium",
              "title": f"Design note {i}", "found": "Seen on the phone.", "why": "Looks dated.", "fix": ["Fix it."],
              "urls": [f"{BASE}/"]} for i in (1, 2)]
    (folder / "expert.json").write_text(json.dumps({"findings": items}), encoding="utf-8")
    d = A.build(conn, site)
    expert = [f for f in d["findings"] if f["source"] == "expert"]
    assert [f["title"] for f in expert] == ["Design note 1", "Design note 2"]


def test_page_by_page_uses_stored_facts_and_proposals(conn, transport):
    site = crawl_site(conn, transport)
    with conn:
        conn.execute("""INSERT INTO proposals (site_id, kind, risk, status, url, after_value, created_by)
                        VALUES (?, 'meta_description', 'low', 'pending', ?, 'A better description.', 't')""",
                     (site["id"], f"{BASE}/about"))
    d = A.build(conn, site, pages_limit=3)
    assert 1 <= len(d["pages"]) <= 3 and d["pages"][0]["path"] == "/"
    about = next((p for p in A.build(conn, site, pages_limit=10)["pages"] if p["path"] == "/about"), None)
    assert about is not None
    assert about["description"]["suggestion"] == "A better description."
    assert about["h1"]["count"] == 2 and about["h1"]["status"] == A.NEEDS
    assert about["keywords"]["stored_only"] and d["tool"]["pending"] == 1


def test_keyword_table():
    t = A.keyword_table("Bespoke suits made in Santa Ana. Our bespoke suits fit. Bespoke suits last.",
                        "Bespoke Suits | Santa Ana", "Tailored suits.", ["Bespoke suits", "Pricing"])
    terms = {r["term"]: r for r in t["terms"]}
    assert terms["bespoke"]["uses"] == 3 and terms["bespoke"]["title"] and not terms["bespoke"]["description"]
    assert terms["suits"]["description"] and terms["suits"]["headings"]
    assert any(r["term"] == "bespoke suits" and r["uses"] == 3 for r in t["phrases"])


def test_read_pages_cache_adds_outline_and_keywords(conn, transport):
    site = crawl_site(conn, transport)
    data = A.read_pages(conn, site, pages_limit=2, delay=0, transport=transport)
    assert data["pages"] and A._cache_path(site).exists()
    d = A.build(conn, site, pages_limit=2)
    home = d["pages"][0]
    assert home["headings"] and home["headings"][0]["level"] == 1 and not home["keywords"].get("stored_only")
    assert d["live_pages"] and "Heading outline" in A.render_html(d)


def test_save_writes_files_and_logs(conn, transport, tmp_path, monkeypatch):
    site = crawl_site(conn, transport)
    monkeypatch.setattr(A, "to_pdf", lambda html, path, d: "no browser here")
    r = A.save(conn, site, pdf=True, folder=tmp_path / "out")
    assert r["pdf_path"] is None and r["pdf_error"] == "no browser here"
    assert (tmp_path / "out").exists() and r["html_path"].endswith(".html") and r["html"].startswith("<!doctype html>")
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'report.audit'").fetchone()[0] == 1


def _chromium_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            A._browser(p).close()
        return True
    except Exception:  # noqa: BLE001
        return False


def test_pdf_is_printed_when_chromium_is_there(conn, transport, tmp_path):
    if not _chromium_ok():
        pytest.skip("Chromium not available")
    site = crawl_site(conn, transport)
    add_speed(conn, site, f"{BASE}/")
    checks.run_audit(conn, site["id"])
    r = A.save(conn, site, pdf=True, folder=tmp_path / "pdf")
    assert r["pdf_error"] is None and r["pdf_path"] and r["pages"] and r["pages"] >= 8
    head = open(r["pdf_path"], "rb").read(5)
    assert head == b"%PDF-" and r["pdf_bytes"] < 15_000_000
    # Nothing may be wider than the A4 text column, or Chromium shrinks every page to fit it.
    A.read_pages(conn, site, pages_limit=3, delay=0, transport=transport)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = A._browser(p)
        page = browser.new_page(viewport={"width": 680, "height": 1000})
        page.emulate_media(media="print")
        page.set_content(A.render_html(A.build(conn, site)))
        assert page.evaluate("document.documentElement.scrollWidth") <= 682
        browser.close()


def test_cli_and_api(transport, tmp_path):
    conn = db.connect()  # the database in SCC_DATA_DIR, which the CLI and API use
    crawl_site(conn, transport)
    seed_gsc(conn, sites.get_site(conn, "demo")["id"])
    conn.close()
    res = CliRunner().invoke(cli.app, ["audit-report", "demo", "--no-pdf"])
    assert res.exit_code == 0, res.output
    assert "HTML:" in res.output and "findings" in res.output
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    r = c.post("/api/sites/demo/audit-report", json={"pdf": False}).json()
    assert r["html"].startswith("<!doctype html>") and r["findings"] > 0 and "Google Search Console" in r["html"]
    f = c.get("/api/sites/demo/audit-report/file")
    assert f.status_code == 200 and f.text.startswith("<!doctype html>")
    assert c.get("/api/sites/demo/audit-report/file?pdf=true").status_code == 404
    assert c.post("/api/sites/nope/audit-report", json={}).status_code == 404


def test_no_crawl_yet(conn):
    sites.add_site(conn, "empty", BASE, "custom")
    with pytest.raises(LookupError):
        A.build(conn, sites.get_site(conn, "empty"))


def test_platform_detection(conn, transport):
    site = crawl_site(conn, transport)
    crawl = checks.latest_crawl(conn, site["id"])
    assert A.detect_platform(conn, site, crawl) == "custom"
    with conn:
        conn.execute("UPDATE crawl_runs SET robots_txt = '# Squarespace Robots Txt' WHERE id = ?", (crawl["id"],))
    crawl = checks.latest_crawl(conn, site["id"])
    assert A.detect_platform(conn, site, crawl) == "squarespace"
    d = A.build(conn, site)
    assert d["platform_label"] == "Squarespace"
    assert any("Squarespace" in s for f in d["findings"] for s in f["fix"])
    sites.update_config(conn, "demo", platform="wordpress")
    assert A.detect_platform(conn, sites.get_site(conn, "demo"), crawl) == "wordpress"


def test_second_audit_says_what_changed_since_the_last(conn, transport, tmp_path, monkeypatch):
    import asyncio

    from scc import audit_report, checks, sites
    from scc.crawler import Crawler
    from scc.store import save_crawl

    from . import conftest

    monkeypatch.setenv("SCC_NO_VISUAL", "1")
    sid = sites.add_site(conn, "since", conftest.BASE, "custom")

    def crawl(at):
        res = asyncio.run(Crawler(conftest.BASE, delay=0, transport=transport).run())
        save_crawl(conn, sid, res, started_at=at, max_pages=50)
        checks.run_audit(conn, sid)

    crawl("2026-11-01T00:00:00Z")
    first = audit_report.save(conn, sites.get_site(conn, "since"), pdf=False, folder=tmp_path)
    assert first["since"] is None and "Since the last audit" not in first["html"]
    # the same crawl again: no comparison with itself
    assert audit_report.save(conn, sites.get_site(conn, "since"), pdf=False, folder=tmp_path)["since"] is None

    monkeypatch.setitem(conftest.PAGES, "/about", conftest.page("About", '<h1>About</h1><a href="/deep/1">More</a>',
                                                                '<link rel="canonical" href="/about">'))
    crawl("2026-11-14T00:00:00Z")
    second = audit_report.save(conn, sites.get_site(conn, "since"), pdf=False, folder=tmp_path)
    assert second["since"]["fixed"] >= 1 and "Since the last audit" in second["html"]
    d = audit_report.build(conn, sites.get_site(conn, "since"))
    hist = json.loads(sites.get_site(conn, "since")["config"])["audit_history"]
    assert len(hist) == 2 and hist[-1]["crawl_id"] == d["crawl"]["id"]
