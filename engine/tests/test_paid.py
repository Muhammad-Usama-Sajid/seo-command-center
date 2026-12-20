from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from scc import api, db, mcp_server, paid

import asyncio


@pytest.fixture
def creds(monkeypatch):
    store = {"dataforseo:auth": "me@example.com:secret"}
    monkeypatch.setattr(paid.vault, "get", lambda ref: store.get(ref))
    return store


def dfs(calls, cost=0.01):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        assert req.headers["authorization"].startswith("Basic ")
        body = __import__("json").loads(req.content)
        path = req.url.path
        if path.endswith("search_volume/live"):
            result = [{"keyword": k, "search_volume": 100 * (i + 1), "cpc": 1.5, "competition": "LOW"}
                      for i, k in enumerate(body[0]["keywords"])]
        elif path.endswith("bulk_keyword_difficulty/live"):
            result = [{"items": [{"keyword": k, "keyword_difficulty": 30} for k in body[0]["keywords"]]}]
        elif path.endswith("organic/live/advanced"):
            result = [{"items": [{"type": "organic", "rank_absolute": 1, "url": "https://a.example/", "domain": "a.example", "title": "A"},
                                 {"type": "people_also_ask", "rank_absolute": 2}]}]
        else:
            result = [{"backlinks": 1200, "referring_domains": 80, "rank": 300}]
        return httpx.Response(200, json={"status_code": 20000, "cost": cost,
                                         "tasks": [{"status_code": 20000, "status_message": "Ok.", "result": result}]})
    return handler


def test_cap_is_zero_by_default_and_blocks_everything(conn, creds, monkeypatch):
    calls = []
    monkeypatch.setattr(paid, "TRANSPORT", httpx.MockTransport(dfs(calls)))
    b = paid.budget(conn)
    assert b["cap_usd"] == 0 and b["configured"]
    with pytest.raises(paid.BudgetError, match="Monthly budget reached"):
        paid.keyword_metrics(conn, ["web design"], actor="t")
    assert calls == []  # refused before any request


def test_volumes_cached_and_spend_recorded(conn, creds, monkeypatch):
    calls = []
    monkeypatch.setattr(paid, "TRANSPORT", httpx.MockTransport(dfs(calls, cost=0.0123)))
    paid.set_cap(conn, 1, actor="t")
    r = paid.keyword_metrics(conn, ["Web Design", "web design", "seo agency"], country="gb", actor="t")
    assert r["metrics"]["web design"]["volume"] == 100 and r["metrics"]["seo agency"]["difficulty"] == 30
    assert r["fetched"] == 2 and len(calls) == 2 and r["budget"]["spent_usd"] == 0.0246
    assert calls[0].url.path.endswith("search_volume/live")
    again = paid.keyword_metrics(conn, ["web design", "seo agency"], country="gb", actor="t")
    assert again["from_cache"] == 2 and len(calls) == 2  # nothing paid twice
    assert paid.serp(conn, "web design", actor="t") == [
        {"position": 1, "type": "organic", "url": "https://a.example/", "domain": "a.example", "title": "A"}]
    assert paid.backlinks_summary(conn, "rival.example", actor="t")["referring_domains"] == 80
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE action LIKE 'paid.%'")]
    assert actions.count("paid.call") == 4 and "paid.cap" in actions


def test_cap_stops_spending_mid_month(conn, creds, monkeypatch):
    calls = []
    monkeypatch.setattr(paid, "TRANSPORT", httpx.MockTransport(dfs(calls, cost=0.08)))
    paid.set_cap(conn, 0.15, actor="t")
    paid.serp(conn, "a", actor="t")          # 0.08 spent; next estimate 0.01 still fits
    with pytest.raises(paid.BudgetError):
        paid.keyword_metrics(conn, ["b"], actor="t")  # 0.08 + 0.10 estimate > 0.15
    with pytest.raises(paid.PaidError):
        paid.set_cap(conn, 9999, actor="t")


def test_errors(conn, monkeypatch):
    monkeypatch.setattr(paid.vault, "get", lambda ref: None)
    with pytest.raises(paid.PaidError, match="not set up"):
        paid.serp(conn, "x", actor="t")
    assert paid.parse_auth(" me@x.com:p:w ") == "me@x.com:p:w"
    with pytest.raises(paid.PaidError):
        paid.parse_auth("nocolon")


def test_api_and_no_mcp_spending(tmp_path, monkeypatch, creds):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    db.connect().close()
    calls = []
    monkeypatch.setattr(paid, "TRANSPORT", httpx.MockTransport(dfs(calls)))
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    assert c.get("/api/paid").json()["cap_usd"] == 0
    assert c.post("/api/paid/keyword-metrics", json={"keywords": ["x"]}).status_code == 409
    assert c.post("/api/paid/cap", json={"usd": 2}).json()["cap_usd"] == 2
    assert c.post("/api/paid/keyword-metrics", json={"keywords": ["x"]}).json()["metrics"]["x"]["volume"] == 100
    tools = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert not any("paid" in t or "volume" in t or "serp" in t or "cap" in t for t in tools)
