"""The dashboard's side of Index watch, Hack watch, local SEO and the backlink tools (2026-11-29)."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from scc import api, background, bing, checks, db, hackwatch, indexwatch, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE

TOKEN = "t0ken"


@pytest.fixture
def client(tmp_path, monkeypatch, transport):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>SCC</title>", encoding="utf-8")
    conn = db.connect()
    sid = sites.add_site(conn, "demo", BASE, "custom", "sc-domain:example.test")
    save_crawl(conn, sid, asyncio.run(Crawler(BASE, delay=0, transport=transport).run()),
               started_at="2026-11-29T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    conn.close()
    c = TestClient(api.create_app(TOKEN, ui_dir=ui, actor="tester"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = TOKEN
    return c


def _wait(kind: str, key: str = "demo") -> dict:
    for _ in range(200):
        job = background.get(kind, key)
        if not job.get("running"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_watch_screen_data_and_hack_check(client, monkeypatch, transport):
    d = client.get("/api/sites/demo/watch").json()
    assert d["index"]["connected"] and d["index"]["pages"] > 0 and d["hack"]["checked"] == 0
    real_run = hackwatch.run
    monkeypatch.setattr(hackwatch, "run", lambda conn, site: real_run(conn, site, transport=transport, limit=2))
    assert client.post("/api/sites/demo/watch/hack").json()["running"]
    job = _wait("hack_check")
    assert job["result"] == {"checked": 2, "problems": 0}
    assert client.get("/api/sites/demo/watch").json()["hack"]["checked"] == 2


def test_index_check_needs_a_sign_in(client, monkeypatch):
    from scc import jobs

    monkeypatch.setattr(jobs, "_gsc_session", lambda: None)
    client.post("/api/sites/demo/watch/index")
    assert "Not signed in" in _wait("index_check")["error"]
    monkeypatch.setattr(jobs, "_gsc_session", lambda: object())
    monkeypatch.setattr(indexwatch, "run", lambda conn, site, session: {"checked": 4, "not_indexed": 0, "dropped": []})
    client.post("/api/sites/demo/watch/index")
    assert _wait("index_check")["result"]["checked"] == 4


def test_backlink_tools(client, monkeypatch):
    assert client.post("/api/sites/demo/backlinks/bing").status_code == 409          # no key yet
    spam = client.get("/api/sites/demo/backlinks/spam").json()
    assert spam["bing_key"] is False and spam["spam_domains"] == []
    r = client.get("/api/sites/demo/backlinks/disavow")
    assert r.status_code == 200 and r.text.startswith("# Disavow file") and "attachment" in r.headers["content-disposition"]
    assert client.post("/api/sites/demo/backlinks/broken", json={"urls": [" "]}).status_code == 422
    monkeypatch.setattr(bing, "key", lambda: "k" * 20)
    monkeypatch.setattr(bing, "import_links", lambda conn, site: {"links": 1, "added": 1, "updated": 0, "skipped": 0})
    client.post("/api/sites/demo/backlinks/bing")
    assert _wait("bing")["result"]["added"] == 1


def test_broken_link_job_reports_each_page(client, monkeypatch):
    from scc import linkfinder

    monkeypatch.setattr(linkfinder, "scan", lambda conn, site, u: {"page": u, "checked": 3, "dead": []})
    client.post("/api/sites/demo/backlinks/broken", json={"urls": ["https://blog.test/a", f"{BASE}/"]})
    pages = _wait("broken_links")["result"]["pages"]
    assert [p["page"] for p in pages] == ["https://blog.test/a", f"{BASE}/"] and pages[0]["prospect"] is False
    assert client.get("/api/sites/demo/backlinks/broken").json()["result"]["pages"]


def test_local_data(client):
    d = client.get("/api/sites/demo/local").json()
    assert d["local"] is False and d["places"] == [] and "rule" in d
