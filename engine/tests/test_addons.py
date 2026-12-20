"""Paid add-ons: off until a key and a cap above $0; Claude and Perplexity visibility checks; batch drafts;
DataForSEO rank tracking with AI Overview citations, Maps grid, keyword ideas and LLM mentions. All with fake APIs
shaped like the official docs (no real calls, no real money)."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import httpx
import pytest

from scc import addons, ai, dfs, geo, paid, proposals as P, sites, vault

BASE = "https://northwind.example"


@pytest.fixture(autouse=True)
def fake_vault(monkeypatch, tmp_path):
    store: dict[str, str] = {}
    monkeypatch.setattr(vault, "get", lambda k: store.get(k))
    monkeypatch.setattr(vault, "put", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(vault, "delete", lambda k: store.pop(k, None))
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    return store


@pytest.fixture
def site(conn):
    sites.add_site(conn, "nw", BASE + "/", "custom")
    return sites.get_site(conn, "nw")


def test_everything_off_by_default(conn):
    st = {a["id"]: a for a in addons.status(conn)}
    assert set(st) == {"dataforseo", "anthropic", "perplexity"}
    assert all(not a["active"] and a["cap_usd"] == 0 for a in st.values())
    assert st["anthropic"]["settings"]["model"] == "claude-opus-5-5"
    assert {m["id"] for m in st["anthropic"]["models"]} == set(ai.CLAUDE_MODELS)
    addons.connect(conn, "dataforseo", "me@x.com:secret", actor="t")
    st = {a["id"]: a for a in addons.status(conn)}
    assert st["dataforseo"]["connected"] and not st["dataforseo"]["active"]  # a key alone spends nothing
    with pytest.raises(paid.PaidError):
        addons.connect(conn, "dataforseo", "no-colon", actor="t")
    addons.set_cap(conn, "dataforseo", 10, actor="t")
    assert {a["id"]: a for a in addons.status(conn)}["dataforseo"]["active"]


# --------------------------------------------------------------------------- Claude

class FakeClaude:
    def __init__(self, model_seen: list):
        self.model_seen = model_seen
        resp = NS(model="claude-haiku-5-5", stop_reason="end_turn",
                  usage=NS(input_tokens=12000, output_tokens=600, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                           server_tool_use=NS(web_search_requests=1)),
                  content=[NS(type="server_tool_use"),
                           NS(type="web_search_tool_result", content=[NS(url="https://rival.example/best"),
                                                                       NS(url=f"{BASE}/services")]),
                           NS(type="text", text="Northwind is a good choice.", citations=[NS(url=f"{BASE}/services")])])

        def create(**kw):
            self.model_seen.append(("plain", kw))
            return resp

        def beta_create(**kw):
            self.model_seen.append(("beta", kw))
            return resp
        self.messages = NS(create=create)
        self.beta = NS(messages=NS(create=beta_create))


def test_claude_check_parses_answer_sources_and_cost():
    seen: list = []
    res = ai.ask_claude("best web designer leeds", model="claude-haiku-5-5", client=FakeClaude(seen))
    assert res["answer"] == "Northwind is a good choice."
    assert res["sources"] == ["https://rival.example/best", f"{BASE}/services"]
    assert res["cost"] == pytest.approx(0.01 + (12000 * 0.10 + 600 * 0.50) / 1e6)
    kind, kw = seen[0]
    assert kind == "plain" and kw["tools"][0]["type"] == "web_search_20250305" and kw["tools"][0]["max_uses"] == 2
    seen.clear()
    ai.ask_claude("q", model="claude-opus-5-5", client=FakeClaude(seen))
    kind, kw = seen[0]
    assert kind == "beta" and kw["fallbacks"] == "default" and kw["tools"][0]["type"] == "web_search_20260209"
    assert kw["output_config"] == {"effort": "low"}


def test_run_checks_respects_the_cap_and_records(conn, site, fake_vault):
    geo.add_prompt(conn, site["id"], "best web designer in leeds", actor="t")
    fake_vault[ai.ANTHROPIC_KEY] = "sk-ant-test-key"
    ai.set_settings(model="claude-haiku-5-5", visibility_engines=["claude"])
    out = ai.run_checks(conn, site, claude_client=FakeClaude([]))
    assert out["checked"] == 0 and "budget" in out["stopped"]  # cap is $0: nothing spent
    addons.set_cap(conn, "anthropic", 1, actor="t")
    out = ai.run_checks(conn, site, claude_client=FakeClaude([]))
    assert out["checked"] == 1 and out["spent"] > 0
    v = geo.visibility(conn, site)
    ans = v["prompts"][0]["engines"]["claude"]
    assert ans["cited"] and ans["mentioned"] and "rival.example" in ans["competitors"]
    assert paid.budget(conn, "anthropic", ai.ANTHROPIC_KEY)["spent_usd"] == pytest.approx(out["spent"], abs=1e-6)


def test_batch_drafts_become_proposals(conn, site, fake_vault):
    from scc.checks import CATALOG  # noqa: F401  (issue codes exist)

    fake_vault[ai.ANTHROPIC_KEY] = "sk-ant-test-key"
    addons.set_cap(conn, "anthropic", 2, actor="t")
    with conn:
        conn.execute("INSERT INTO pages (site_id, url, first_seen, last_seen) VALUES (?, ?, 'x', 'x')",
                     (site["id"], f"{BASE}/services"))
        pid = conn.execute("SELECT id FROM pages WHERE url = ?", (f"{BASE}/services",)).fetchone()[0]
        conn.execute("INSERT INTO issues (site_id, page_id, discipline, code, severity) VALUES (?, ?, 'on_page', "
                     "'missing_meta_description', 'medium')", (site["id"], pid))
    created = {}

    class Batches:
        def create(self, requests):
            created["requests"] = requests
            return NS(id="msgbatch_1")

        def retrieve(self, bid):
            return NS(processing_status="ended")

        def results(self, bid):
            msg = NS(content=[NS(type="text", text='"Web design services for small businesses in Leeds: fast sites, '
                                                    'clear prices and support after launch."')],
                     usage=NS(input_tokens=2000, output_tokens=300))
            return [NS(custom_id="d0", result=NS(type="succeeded", message=msg))]

    client = NS(messages=NS(batches=Batches()))
    out = ai.start_drafts(conn, site, client=client, page_text=lambda u: ("Services", "", "We build websites in Leeds."))
    assert out["started"] and out["count"] == 1
    req = created["requests"][0]
    assert req["params"]["model"] == "claude-opus-5-5" and "never invent" in req["params"]["system"]
    assert ai.start_drafts(conn, sites.get_site(conn, "nw"), client=client)["started"] is False  # one batch at a time
    got = ai.collect_drafts(conn, sites.get_site(conn, "nw"), client=client)
    assert got["collected"] == 1
    p = P._get(conn, got["proposals"][0])
    assert p["kind"] == "meta_description" and p["status"] == "pending" and p["created_by"] == "ai:claude"
    assert not p["after_value"].startswith('"')


def test_perplexity_check(conn, site, fake_vault, monkeypatch):
    fake_vault[ai.PERPLEXITY_KEY] = "pplx-test-key-123"

    def handler(req):
        assert req.headers["authorization"] == "Bearer pplx-test-key-123"
        body = json.loads(req.content)
        assert body["tools"][0]["search_type"] == "fast"
        return httpx.Response(200, json={"model": "perplexity/sonar", "status": "completed", "output": [
            {"type": "search_results", "results": [{"id": 1, "url": "https://rival.example/"}]},
            {"type": "message", "content": [{"type": "output_text", "text": "Try Rival Studio [1]."}]}],
            "usage": {"cost": {"total_cost": 0.0031, "currency": "USD"}}})
    monkeypatch.setattr(ai, "TRANSPORT", httpx.MockTransport(handler))
    res = ai.ask_perplexity("best web designer leeds")
    assert res["answer"] == "Try Rival Studio [1]." and res["sources"] == ["https://rival.example/"] and res["cost"] == 0.0031


# --------------------------------------------------------------------------- DataForSEO

def dfs_handler(calls: list):
    def handler(req):
        path = req.url.path.replace("/v3/", "")
        calls.append(path)
        ok = {"status_code": 20000, "status_message": "Ok."}
        if path == "serp/google/organic/task_post":
            tasks = json.loads(req.content)
            return httpx.Response(200, json={**ok, "cost": 0.0006 * len(tasks), "tasks": [
                {"id": f"t{i}", "status_code": 20100, "data": t} for i, t in enumerate(tasks)]})
        if path == "serp/google/organic/tasks_ready":
            return httpx.Response(200, json={**ok, "cost": 0, "tasks": [{"result": [{"id": "t0"}, {"id": "other"}]}]})
        if path.startswith("serp/google/organic/task_get/advanced/"):
            return httpx.Response(200, json={**ok, "cost": 0, "tasks": [{"status_code": 20000, "result": [{
                "item_types": ["ai_overview", "organic"],
                "items": [
                    {"type": "ai_overview", "references": [{"domain": "rival.example", "url": "https://rival.example/x"}],
                     "items": [{"type": "ai_overview_element", "references": [{"domain": "www.northwind.example"}]}]},
                    {"type": "organic", "rank_absolute": 1, "domain": "rival.example", "url": "https://rival.example/"},
                    {"type": "organic", "rank_absolute": 4, "domain": "www.northwind.example",
                     "url": f"{BASE}/services"}]}]}]})
        if path == "serp/google/maps/task_post":
            tasks = json.loads(req.content)
            return httpx.Response(200, json={**ok, "cost": 0.0006 * len(tasks), "tasks": [
                {"id": f"m{i}", "status_code": 20100, "data": t} for i, t in enumerate(tasks)]})
        if path == "dataforseo_labs/google/keyword_ideas/live":
            return httpx.Response(200, json={**ok, "cost": 0.05, "tasks": [{"status_code": 20000, "result": [{"items": [
                {"keyword": "web design leeds", "keyword_info": {"search_volume": 590, "cpc": 9.1, "competition_level": "HIGH"},
                 "keyword_properties": {"keyword_difficulty": 31}, "search_intent_info": {"main_intent": "commercial"}}]}]}]})
        if path == "ai_optimization/llm_mentions/search_mentions/live":
            body = json.loads(req.content)[0]
            assert body["target"][0] == {"domain": "northwind.example", "search_filter": "include"}
            return httpx.Response(200, json={**ok, "cost": 0.11, "tasks": [{"status_code": 20000, "result": [{
                "total_count": 1, "items": [{"platform": "chat_gpt", "question": "who builds websites in leeds",
                                             "answer": "Northwind Studio builds fast sites.",
                                             "sources": [{"url": f"{BASE}/", "domain": "northwind.example"}]}]}]}]})
        if path == "appendix/user_data":
            return httpx.Response(200, json={**ok, "cost": 0, "tasks": [{"result": [{"money": {"balance": 48.5}}]}]})
        return httpx.Response(404)
    return handler


def test_rank_tracking_with_ai_overview(conn, site, fake_vault, monkeypatch):
    calls: list = []
    monkeypatch.setattr(paid, "TRANSPORT", httpx.MockTransport(dfs_handler(calls)))
    with pytest.raises(paid.PaidError):
        dfs.post_rank_tasks(conn, site, keywords=["web design leeds"])  # not connected
    fake_vault[paid.AUTH_REF] = "me@x.com:secret"
    with pytest.raises(paid.BudgetError):
        dfs.post_rank_tasks(conn, site, keywords=["web design leeds"])  # cap $0
    addons.set_cap(conn, "dataforseo", 5, actor="t")
    out = dfs.post_rank_tasks(conn, site, keywords=["web design leeds"], devices=("desktop",))
    assert out["posted"] == 1 and paid.budget(conn)["spent_usd"] == pytest.approx(0.0006)
    # Collecting is free and works even when the cap is used up.
    addons.set_cap(conn, "dataforseo", 0.0006, actor="t")
    assert dfs.collect(conn)["collected"] == 1
    r = dfs.ranks(conn, site)
    row = r["rows"][0]
    assert row["position"] == 4 and row["ai_overview"] and row["ai_cited"]
    assert row["ai_sources"] == ["rival.example", "northwind.example"] and r["ai_overview_share"] == 1.0
    assert conn.execute("SELECT collected_at FROM paid_tasks WHERE id = 't0'").fetchone()[0]


def test_maps_ideas_mentions_balance(conn, site, fake_vault, monkeypatch):
    calls: list = []
    monkeypatch.setattr(paid, "TRANSPORT", httpx.MockTransport(dfs_handler(calls)))
    fake_vault[paid.AUTH_REF] = "me@x.com:secret"
    addons.set_cap(conn, "dataforseo", 5, actor="t")
    pts = dfs.grid_points(53.8, -1.55, 5, 1.0)
    assert len(pts) == 25 and pts[12][1:] == (53.8, -1.55)
    assert dfs.post_maps_grid(conn, site, "web designer", lat=53.8, lng=-1.55)["posted"] == 25
    res = dfs.parse_maps(site, {"items": [
        {"type": "maps_search", "rank_group": 1, "title": "Rival", "domain": "rival.example", "rating": {"value": 4.9, "votes_count": 80}},
        {"type": "maps_search", "rank_group": 2, "title": "Northwind Studio", "domain": "northwind.example", "rating": {}}]})
    assert res["position"] == 2 and res["top"][0] == [1, "Rival", 4.9, 80]
    ideas = dfs.keyword_ideas(conn, site, ["web design"], actor="t")
    assert ideas[0] == {"keyword": "web design leeds", "volume": 590, "cpc": 9.1, "competition": "HIGH",
                        "difficulty": 31, "intent": "commercial"}
    assert conn.execute("SELECT volume FROM keyword_metrics WHERE keyword = 'web design leeds'").fetchone()[0] == 590
    m = dfs.llm_mentions(conn, site, actor="t")
    assert m["recorded"] == 1
    ans = geo.visibility(conn, site)["prompts"][0]["engines"]["chatgpt"]
    assert ans["cited"] and ans["mentioned"]
    assert dfs.balance(conn) == 48.5
    assert addons.test(conn, "dataforseo")["message"].endswith("$48.50.")


# --------------------------------------------------------------------------- API

def test_addons_api(fake_vault, tmp_path):
    from fastapi.testclient import TestClient

    from scc import api, db

    c0 = db.connect()
    sites.add_site(c0, "nw", BASE + "/", "custom")
    c0.close()

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>SCC</title>", encoding="utf-8")
    c = TestClient(api.create_app("tok", ui_dir=ui, actor="tester"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "tok"
    r = c.get("/api/addons").json()["addons"]
    assert [a["id"] for a in r] == ["dataforseo", "anthropic", "perplexity"] and "key_ref" not in r[0]
    assert c.post("/api/addons/dataforseo/key", json={"key": "bad"}).status_code == 422
    assert c.post("/api/addons/nope/cap", json={"usd": 1}).status_code == 422
    r = c.post("/api/addons/perplexity/key", json={"key": "pplx-1234567890"}).json()["addons"]
    assert r[2]["connected"] and not r[2]["active"]
    assert "pplx-1234567890" not in c.get("/api/addons").text  # keys never leave the vault
    assert c.post("/api/addons/perplexity/cap", json={"usd": 2}).json()["addons"][2]["active"]
    assert c.post("/api/addons/ai/settings", json={"model": "claude-sonnet-5-5"}).json()["addons"][1]["settings"]["model"] \
        == "claude-sonnet-5-5"
    assert c.post("/api/addons/ai/settings", json={"drafts": False}).json()["addons"][1]["settings"]["model"] \
        == "claude-sonnet-5-5"  # unchanged fields stay
    assert c.post("/api/addons/ai/settings", json={"model": "gpt-5"}).status_code == 422
    r = c.get("/api/sites/nw/paid-ranks").json()
    assert r["rows"] == [] and r["maps"] == [] and r["pending"] == 0
    assert c.post("/api/sites/nw/paid-ranks/start").status_code == 422  # DataForSEO not connected
    assert c.post("/api/sites/nw/llm-mentions?platform=bing").status_code == 422
    assert c.delete("/api/addons/perplexity/key").json()["addons"][2]["connected"] is False
