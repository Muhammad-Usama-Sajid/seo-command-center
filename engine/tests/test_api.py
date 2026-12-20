from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from scc import api, proposals as P, sites
from scc import checks, db
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE
from .test_proposals import repo  # noqa: F401  (fixture)

TOKEN = "t0ken"


@pytest.fixture
def client(tmp_path, monkeypatch, transport, repo):  # noqa: F811
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>SCC</title>", encoding="utf-8")
    (ui / "app.js").write_text("console.log(1)", encoding="utf-8")
    conn = db.connect()
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main",
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}]})
    site = sites.get_site(conn, "demo")
    P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="too short", created_by="mcp")
    P.create(conn, site, f"{BASE}/", "meta_description", "Example Co builds fast, accessible websites "
             "for small businesses.", reason="", created_by="mcp")
    P.create(conn, site, f"{BASE}/about", "robots_meta", "noindex, follow", reason="", created_by="mcp")
    conn.close()
    monkeypatch.setattr("scc.launch.Crawler", lambda url, **kw: Crawler(url, transport=transport, delay=0, **kw))
    c = TestClient(api.create_app(TOKEN, ui_dir=ui, actor="tester"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = TOKEN
    return c


def test_token_required(client):
    r = client.get("/api/sites", headers={"X-SCC-Token": "wrong"})
    assert r.status_code == 401
    r = client.post("/api/proposals/1/approve", json={}, headers={"X-SCC-Token": ""})
    assert r.status_code == 401


def test_foreign_host_rejected(client):
    r = client.get("/api/health", headers={"Host": "evil.example:8765"})
    assert r.status_code == 403
    assert client.get("/api/health", headers={"Host": "testserver"}).status_code == 403  # no test-only back door
    assert client.get("/api/health", headers={"Host": "127.0.0.1:8765"}).json()["actor"] == "tester"


def test_security_headers_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>SCC</title>" in r.text
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert client.get("/app.js").text == "console.log(1)"
    assert "<title>SCC" in client.get("/some/route").text            # SPA fallback
    assert client.get("/../../etc/passwd").status_code in (200, 404)  # never escapes ui dir
    assert "SCC" in client.get("/..%2f..%2fpyproject.toml").text


def test_sites_and_issues(client):
    s = client.get("/api/sites").json()["sites"][0]
    assert s["name"] == "demo" and s["publishing"] == "git" and s["pending_proposals"] == 3
    issues = client.get("/api/sites/demo/issues", params={"severity": "high"}).json()
    assert {g["code"] for g in issues["groups"]} == {"broken_page", "invalid_jsonld"}
    assert client.get("/api/sites/nope/issues").status_code == 404


def test_queue_order_and_detail(client):
    queue = client.get("/api/proposals").json()["proposals"]
    assert [p["risk"] for p in queue] == ["high", "medium", "low"]
    high = queue[0]
    assert high["confirmation_phrase"] == f"APPROVE {high['id']}"
    title = client.get(f"/api/proposals/{queue[1]['id']}").json()
    assert title["before_value"] == "About" and title["issue"]["code"] == "title_too_short"


def test_approve_publish_rollback(client, repo):  # noqa: F811
    pid = next(p["id"] for p in client.get("/api/proposals").json()["proposals"] if p["kind"] == "title")
    r = client.post(f"/api/proposals/{pid}/approve", json={"edited_value": "About Example Co - Team", "publish": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "published"
    assert 'title: "About Example Co - Team"' in (repo / "src/content/pages/about.md").read_text(encoding="utf-8")
    r = client.post(f"/api/proposals/{pid}/rollback")
    assert r.json()["status"] == "rolled_back"
    assert "title: About\n" in (repo / "src/content/pages/about.md").read_text(encoding="utf-8")


def test_high_risk_and_reject_rules(client):
    queue = client.get("/api/proposals").json()["proposals"]
    high = queue[0]["id"]
    r = client.post(f"/api/proposals/{high}/approve", json={})
    assert r.status_code == 409 and f"APPROVE {high}" in r.json()["detail"]
    assert client.post(f"/api/proposals/{high}/reject", json={"reason": " "}).status_code == 422
    r = client.post(f"/api/proposals/{high}/reject", json={"reason": "about page must stay indexed"})
    assert r.json()["status"] == "rejected"
    assert r.json()["history"]["approvals"][0]["decided_by"] == "tester"


def test_batch_low_risk(client):
    r = client.post("/api/sites/demo/approve-low-risk").json()
    assert len(r["approved"]) == 1
    statuses = {p["kind"]: p["status"] for p in client.get("/api/proposals", params={"status": "all"}).json()["proposals"]}
    assert statuses == {"meta_description": "approved", "title": "pending", "robots_meta": "pending"}


def test_publish_failure_is_409_and_stays_approved(client):
    conn = db.connect()
    site = sites.get_site(conn, "demo")
    pid = P.create(conn, site, f"{BASE}/new", "title", "New thing", reason="", created_by="t")
    conn.close()
    r = client.post(f"/api/proposals/{pid}/approve", json={"publish": True})
    assert r.status_code == 409 and "publishing failed" in r.json()["detail"]
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "approved"


def test_crawl_endpoint(client):
    r = client.post("/api/sites/demo/crawl", json={"max_pages": 50}).json()
    assert r["urls"] == 10 and r["audit"]["new"] == 0
