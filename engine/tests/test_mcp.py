from __future__ import annotations

import asyncio
import functools
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from scc import mcp_server
from scc.crawler import Crawler

from .conftest import BASE


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch, transport):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("scc.launch.Crawler", functools.partial(Crawler, transport=transport))


def call(tool: str, /, **args):
    result = asyncio.run(mcp_server.server.call_tool(tool, args))
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_tools_are_registered_with_annotations():
    tools = {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}
    assert set(tools) == {"list_sites", "add_site", "crawl_site", "site_overview", "list_issues",
                          "get_page", "search_performance", "explain_issue", "propose_change",
                          "list_proposals", "blog_topics", "create_brief", "save_brief_plan", "get_brief",
                          "list_briefs", "submit_draft", "suggest_internal_links", "propose_internal_link",
                          "lost_backlinks", "propose_redirect", "check_page_for_links", "add_link_prospect",
                          "list_link_prospects", "save_outreach_draft", "citations_status", "speed_test",
                          "inspect_page", "keyword_insights", "track_keyword",
                          "keyword_ideas", "backlink_profile",
                          "ai_visibility_tasks", "record_ai_answer", "create_report",
                          "crawler_visits", "launch_checklist",
                          "traffic_check", "content_decay", "low_ctr_pages", "brand_split", "page_changes",
                          "prospect_snapshot", "redirect_plan", "lost_urls", "screenshot_pages", "design_review_tasks",
                          "record_design_finding", "list_design_findings", "remove_design_finding",
                          "get_business_profile", "draft_business_profile", "save_business_profile",
                          "record_design_score"}
    for name in ("list_sites", "site_overview", "list_issues", "get_page", "search_performance"):
        assert tools[name].annotations.read_only_hint is True
    assert tools["crawl_site"].annotations.read_only_hint is False


def test_end_to_end_flow():
    assert call("list_sites") == {"sites": []}
    assert call("add_site", name="demo", url=BASE)["added"]["url"] == f"{BASE}/"

    overview = call("site_overview", name="demo")
    assert overview["crawl"] is None and "crawl_site" in overview["next"]

    crawl = call("crawl_site", name="demo", max_pages=50)
    assert crawl["urls_fetched"] == 10 and crawl["issue_counts"]["total"] > 0

    overview = call("site_overview", name="demo")
    assert overview["crawl"]["urls_fetched"] == 10
    assert overview["ai_crawlers_blocked"] == ["GPTBot", "PerplexityBot"]
    assert overview["llms_txt"] is False
    assert overview["top_issues"][0]["severity"] == "high"
    assert overview["search_console"] == "not connected or no data yet"

    issues = call("list_issues", name="demo", severity="high")
    assert {g["code"] for g in issues["issues"]} == {"broken_page", "invalid_jsonld"}

    page = call("get_page", name="demo", url=f"{BASE}/about")
    assert page["snapshot"]["h1_count"] == 2
    assert page["snapshot"]["facts"]["jsonld_errors"] == 1
    assert page["internal_pages_linking_here"] == 1
    assert {g["code"] for g in page["issues"]} >= {"multiple_h1", "invalid_jsonld"}

    assert call("search_performance", name="demo")["available"] is False
    assert call("list_sites")["sites"][0]["open_issues"] == crawl["issue_counts"]["total"]


def test_explain_issue():
    assert call("explain_issue", code="orphan_page")["discipline"] == "internal_linking"
    assert len(call("explain_issue", code="all")["checks"]) > 30


@pytest.mark.parametrize("tool,args,message", [
    ("site_overview", {"name": "nope"}, "No site named"),
    ("explain_issue", {"code": "nope"}, "Unknown issue code"),
    ("add_site", {"name": "x", "url": "ftp://x"}, "Not an http"),
])
def test_anticipated_errors_reach_the_model(tool, args, message):
    with pytest.raises(ToolError, match=message):
        asyncio.run(mcp_server.server.call_tool(tool, args))


def test_get_page_unknown_url():
    call("add_site", name="demo", url=BASE)
    with pytest.raises(ToolError, match="has not been crawled"):
        asyncio.run(mcp_server.server.call_tool("get_page", {"name": "demo", "url": f"{BASE}/x"}))


def test_agents_cannot_approve_or_publish():
    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert not any(w in n for n in names for w in ("approve", "publish", "rollback", "reject"))


def test_propose_change_goes_to_queue():
    call("add_site", name="demo", url=BASE)
    call("crawl_site", name="demo", max_pages=50)
    out = call("propose_change", name="demo", url=f"{BASE}/about", kind="h1", value="About our team",
               reason="multiple H1s; keep one", ai_model="claude-opus-5-5")
    assert out["status"].startswith("pending") and out["risk"] == "medium"
    assert out["before"] == "About" and out["linked_issue"] == "multiple_h1"
    queued = call("list_proposals", name="demo")["proposals"]
    assert [q["id"] for q in queued] == [out["proposal_id"]]
    with pytest.raises(ToolError, match="already open"):
        asyncio.run(mcp_server.server.call_tool("propose_change", {
            "name": "demo", "url": f"{BASE}/about", "kind": "h1", "value": "Other", "reason": "x"}))
