from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from scc import api, checks, client_report, db, geo, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE
from .test_speed_insights import seed_gsc


def setup_site(conn, transport):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    seed_gsc(conn, sid)
    site = sites.get_site(conn, "demo")
    geo.record_answer(conn, site, prompt="who builds <script>alert(1)</script> sites", engine="claude",
                      answer="Rival.", sources=["https://rival.example"], recorded_by="t")
    with conn:  # a crawled title with markup must come out escaped
        conn.execute("UPDATE gsc_metrics SET query = '<b>web design</b>' WHERE query = 'web design'")
    return site


def test_report_html_is_complete_and_escaped(conn, transport, tmp_path):
    site = setup_site(conn, transport)
    r = client_report.save(conn, site, 28, pdf=False, folder=tmp_path)
    text = (tmp_path / r["html_path"].split("\\")[-1].split("/")[-1]).read_text(encoding="utf-8")
    for heading in ("Summary", "Google search", "Site health", "AI assistants", "Next steps"):
        assert f"<h2>{heading}</h2>" in text, heading
    assert "<script" not in text and "&lt;script&gt;" in text and "&lt;b&gt;web design&lt;/b&gt;" in text
    assert "<svg" in text and "Clicks from Google" in text and r["pdf_path"] is None


def test_pdf_falls_back_cleanly(conn, transport, tmp_path, monkeypatch):
    site = setup_site(conn, transport)
    monkeypatch.setattr(client_report, "to_pdf", lambda html, path: "no browser here")
    r = client_report.save(conn, site, 28, pdf=True, folder=tmp_path)
    assert r["pdf_path"] is None and r["pdf_error"] == "no browser here" and r["html_path"].endswith(".html")


def test_endpoint(tmp_path, monkeypatch, transport):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    setup_site(conn, transport)
    conn.close()
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    r = c.post("/api/sites/demo/report", json={"days": 28, "pdf": False}).json()
    assert r["html"].startswith("<!doctype html>") and (tmp_path / "reports").exists()


def test_monthly_brief_noise_rules():
    from scc.client_report import _real

    assert not _real(13.0, 11.5)   # 1.5 places, no boundary: noise
    assert _real(14.0, 9.0)        # 5 places
    assert _real(11.0, 10.0)       # crossed into the top 10
    assert _real(4.0, 3.0)         # crossed into the top 3
    assert not _real(None, 3.0)
