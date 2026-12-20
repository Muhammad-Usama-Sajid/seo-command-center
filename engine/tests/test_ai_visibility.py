from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from scc import api, db, geo, mcp_server, sites

BASE = "https://acme-studio.test"


@pytest.fixture
def site(conn):
    sites.add_site(conn, "acme", BASE, "custom")
    return sites.get_site(conn, "acme")


def test_analyze_answer(site):
    a = geo.analyze_answer(site, "Top picks: BigAgency and Acme Studio offer fixed prices.",
                           ["https://bigagency.example/x", "https://www.acme-studio.test/services", "bigagency.example/y",
                            "https://reviews.example/list"])
    assert a == {"cited": True, "mentioned": True, "position": 2, "cited_urls": ["https://www.acme-studio.test/services"],
                 "competitors": ["bigagency.example", "reviews.example"]}
    b = geo.analyze_answer(site, "Try BigAgency.", ["https://bigagency.example/"])
    assert not b["cited"] and not b["mentioned"] and b["position"] is None
    c = geo.analyze_answer(site, "acme-studio.test is good", [])
    assert c["mentioned"] and not c["cited"]


def test_record_and_visibility(conn, site):
    geo.record_answer(conn, site, prompt="best web design agency for startups", engine="claude",
                      answer="Acme Studio is a good choice.", sources=[f"{BASE}/", "https://rival.example/"], recorded_by="mcp")
    geo.record_answer(conn, site, prompt="best web design agency for startups", engine="perplexity",
                      answer="Rival is popular.", sources=["https://rival.example/"], recorded_by="manual")
    geo.record_answer(conn, site, prompt="how much does a website cost", engine="claude",
                      answer="Prices vary.", sources=["https://rival.example/pricing", "https://other.example"], recorded_by="mcp")
    pid = geo.add_prompt(conn, site["id"], "  who builds fast websites  ", actor="t")
    v = geo.visibility(conn, site)
    want = {"prompts": 3, "answers": 3, "cited": 1, "mentioned": 1, "due": 1, "gaps": 1}
    assert {k: v["totals"][k] for k in want} == want
    assert v["by_engine"]["claude"] == {"checked": 2, "cited": 1, "mentioned": 1}
    assert v["share_of_voice"][0] == {"domain": "rival.example", "answers": 3}
    gap = next(p for p in v["prompts"] if p["prompt"] == "how much does a website cost")
    assert gap["gap"] and not gap["due"]
    assert next(p for p in v["prompts"] if p["id"] == pid)["due"]
    assert geo.remove_prompt(conn, site["id"], pid, actor="t")
    assert geo.visibility(conn, site)["totals"]["prompts"] == 2
    with pytest.raises(ValueError):
        geo.record_answer(conn, site, prompt="x y z", engine="altavista", answer="", sources=[], recorded_by="t")


def test_suggested_prompts_come_from_question_searches(conn, site):
    with conn:
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            (site["id"], "2026-11-01", f"{BASE}/blog/cost", "how much does a website cost uk", 1, 50, 0.02, 8.0),
            (site["id"], "2026-11-01", f"{BASE}/services", "web design agency london", 2, 80, 0.02, 12.0),
        ])
    s = geo.suggest_prompts(conn, site["id"])
    assert s[0] == "how much does a website cost uk"
    assert any("web design agency london" in x for x in s[1:])


def test_mcp_and_api(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sites.add_site(conn, "acme", BASE, "custom")
    conn.close()
    r = asyncio.run(mcp_server.server.call_tool("record_ai_answer", {
        "name": "acme", "prompt": "best studio for small firms", "answer": "Acme Studio.", "sources": [f"{BASE}/about"]}))
    assert not r.is_error and json.loads(r.content[0].text)["cited"] is True
    tasks = json.loads(asyncio.run(mcp_server.server.call_tool("ai_visibility_tasks", {"name": "acme"})).content[0].text)
    assert tasks["all_prompts"] == ["best studio for small firms"] and tasks["due"] == []
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    pid = c.post("/api/sites/acme/ai-visibility/prompts", json={"prompt": "who designs fast websites"}).json()["id"]
    assert c.post("/api/sites/acme/ai-visibility/prompts", json={"prompt": "x"}).status_code == 422
    rec = c.post("/api/sites/acme/ai-visibility/answers", json={"prompt": "who designs fast websites", "engine": "chatgpt",
                                                                "answer": "Rival.", "sources": ["https://rival.example"]}).json()
    assert rec["prompt_id"] == pid and rec["competitors"] == ["rival.example"]
    v = c.get("/api/sites/acme/ai-visibility").json()
    assert v["totals"]["prompts"] == 2 and "chatgpt" in v["by_engine"] and "claude" in v["engines"]
    assert c.request("DELETE", f"/api/sites/acme/ai-visibility/prompts/{pid}").json() == {"removed": True}


def test_buckets_runs_and_unbranded_headline(conn, site):
    rec = lambda prompt, answer, sources: geo.record_answer(conn, site, prompt=prompt, engine="chatgpt", answer=answer,  # noqa: E731
                                                            sources=sources, recorded_by="t")
    lost = "best plumbers in leeds"
    for _ in range(3):
        rec(lost, "Try Rival Plumbing or Pipe Pros.", ["https://rivalplumbing.example/", "https://pipepros.example/"])
    flip = "how do I fix a leaking tap"
    rec(flip, "Acme explains it well.", [f"{BASE}/taps"])
    rec(flip, "Turn off the water first.", [])
    rec("what does acme charge", "Acme charges by the hour.", [f"{BASE}/prices"])
    v = geo.visibility(conn, site)
    by = {p["prompt"]: p for p in v["prompts"]}
    assert by[lost]["bucket"] == "discovery" and by[lost]["runs"]["lost"] and by[lost]["runs"]["count"] == 3
    assert by[flip]["bucket"] == "problem" and by[flip]["runs"]["stable"] is False
    assert by["what does acme charge"]["branded"]
    t = v["totals"]
    assert t["unbranded_answers"] == 2 and t["unbranded_cited"] == 0  # the brand question's citation is left out
    assert t["cited"] == 1 and t["lost"] == 1 and t["stable_share"] == 0.5
