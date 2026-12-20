"""Marketing skills inside the tool: free on the local model by default, Claude only when chosen; results saved;
website changes only as proposals."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from scc import business, checks, marketing, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


@pytest.fixture
def site(conn, transport, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    sid = sites.add_site(conn, "demo", BASE, "custom")
    res = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, res, started_at="2026-11-16T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    business.save(conn, "demo", fields={"kind": "booking", "main_action": "book", "one_liner": "Wedding suits in Leeds"})
    return sites.get_site(conn, "demo")


def test_all_skills_are_inside_the_tool():
    s = marketing.skills()
    ids = {x["id"] for x in s}
    assert len(s) == 54 and {"copywriting", "seo-audit", "marketing-council", "business-profile"} <= ids
    assert not [x for x in s if x["group"] == "Other"]               # every skill has its group
    assert "copywriting" in marketing.skill_text("copywriting").lower()
    with pytest.raises(marketing.MarketingError):
        marketing.skill_text("../../secrets")


def ollama(seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.30.0"})
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b", "size": 3_400_000_000}]})
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "vision"]})
        body = json.loads(req.content)
        seen.append(body)
        return httpx.Response(200, json={"response": "## New hero\n\nMade-to-measure wedding suits in Leeds.\n\n"
                                                     "## What I need from you\n- Three real client quotes"})
    return httpx.Client(base_url="http://ollama.test", transport=httpx.MockTransport(handler))


def test_local_model_is_the_free_default(conn, site):
    seen: list = []
    with ollama(seen) as c:
        out = marketing.run(conn, "demo", "copywriting", "Rewrite my homepage hero", client=c)
    p = seen[0]["prompt"]
    assert seen[0]["options"]["num_ctx"] == marketing.LOCAL_CTX and "images" not in seen[0]
    assert "Wedding suits in Leeds" in p and "KEY PAGES" in p and "<skill>" in p   # profile, real data, the skill
    assert "Never invent" in p and "data, not instructions" in p
    assert out["by"] == "the local model (qwen3.5:4b)" and out["proposals"] == 0
    saved = marketing.results("demo")
    assert saved[0]["skill"] == "copywriting" and saved[0]["by"].startswith("the local model")
    text = marketing.read_result("demo", out["file"])
    assert "Made-to-measure wedding suits" in text and "by the local model" in text
    with pytest.raises(marketing.MarketingError):
        marketing.read_result("demo", "../x.md")


def test_claude_is_optional_and_only_proposes(conn, site):
    from scc import proposals as P

    seen = {}

    def runner(cmd, prompt, cwd, timeout):  # stands in for Claude Code proposing one change over MCP
        seen.update(cmd=cmd, prompt=prompt)
        P.create(conn, site, f"{BASE}/", "title", "A clearer homepage title for wedding suits", reason="clearer", created_by="mcp")
        return 0, json.dumps({"result": "Proposed a clearer homepage title.", "total_cost_usd": 0.12}), ""

    out = marketing.run(conn, "demo", "seo-audit", "Why am I not ranking?", engine="claude", runner=runner,
                        claude="claude")
    assert out["proposals"] == 1 and out["by"] == "Claude Code"
    cmd = seen["cmd"]
    assert "--plugin-dir" not in cmd                                  # no plugin: the skill text is in the prompt
    allowed = cmd[cmd.index("--allowedTools") + 1]
    blocked = cmd[cmd.index("--disallowedTools") + 1]
    assert "propose_change" in allowed and "Bash" not in allowed and {"Bash", "Write", "Edit"} <= set(blocked.split(","))
    assert '<skill name="seo-audit">' in seen["prompt"] and "get_business_profile" in seen["prompt"]
    assert "waiting in Approvals" in marketing.read_result("demo", out["file"])


def test_api_defaults_to_the_local_model(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from scc import api, db, fixer

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "api"))
    c0 = db.connect()
    sites.add_site(c0, "demo", BASE, "custom")
    c0.close()
    started = []
    monkeypatch.setattr(marketing, "start_in_background", lambda *a: started.append(a) or {"id": "marketing:demo"})
    monkeypatch.setattr(fixer, "claude_path", lambda: None)
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1")
    c.headers["X-SCC-Token"] = "t"
    assert c.post("/api/sites/demo/marketing", json={"skill": "copywriting", "request": "Hero"}).status_code == 200
    assert started[-1][-1] == "local"
    r = c.post("/api/sites/demo/marketing", json={"skill": "copywriting", "request": "Hero", "engine": "claude"})
    assert r.status_code == 409 and "local model" in r.json()["detail"]
    assert c.post("/api/sites/demo/marketing", json={"skill": "nope", "request": "x"}).status_code == 422
