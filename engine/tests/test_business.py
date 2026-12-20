"""The business profile: saved per site, drafted from the website, and read by the checks (a blog is not told to
add a booking button) and by Claude through MCP."""

from __future__ import annotations

import asyncio

import pytest

from scc import business, checks, sites, visual
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


@pytest.fixture
def crawled(conn, transport, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    sid = sites.add_site(conn, "demo", BASE, "custom")
    res = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, res, started_at="2026-11-16T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    return sid


def test_save_get_and_validate(conn, crawled):
    p = business.get(conn, "demo")
    assert p["document"] is None and p["enquiry_site"] is None and "publisher" in p["kinds"]
    business.save(conn, "demo", fields={"kind": "booking", "one_liner": "Wedding suits in Leeds"},
                  document="# Product Marketing Context\n\nTailor.")
    p = business.get(conn, "demo")
    assert p["fields"]["kind"] == "booking" and p["enquiry_site"] is True and p["document"].startswith("# Product")
    business.save(conn, "demo", fields={"main_action": "read"})   # other fields stay
    p = business.get(conn, "demo")
    assert p["fields"]["one_liner"] == "Wedding suits in Leeds" and p["enquiry_site"] is False
    with pytest.raises(business.BusinessError, match="kind must be one of"):
        business.save(conn, "demo", fields={"kind": "bakery"})
    with pytest.raises(business.BusinessError, match="unknown field"):
        business.save(conn, "demo", fields={"secret": "x"})
    business.save(conn, "demo", document="")                      # an empty document removes it
    assert business.get(conn, "demo")["document"] is None


def test_draft_uses_only_what_the_site_says(conn, crawled):
    doc = business.draft(conn, "demo")
    assert doc.startswith("# Product Marketing Context") and "## Competitive Landscape" in doc
    assert "_(to fill in)_" in doc and "Key pages: /" in doc and BASE in doc


def test_reader_site_is_not_judged_on_calls_to_action(conn, crawled):
    codes = lambda: {i["code"] for i in checks.open_issues(conn, crawled)}  # noqa: E731
    business.save(conn, "demo", fields={"kind": "publisher", "main_action": "read"})
    checks.run_audit(conn, crawled)
    assert not codes() & checks.READER_SITE_SKIP


def test_profile_decides_the_booking_checks(conn, crawled):
    """No booking link anywhere on the pages: unknown site -> not judged; a salon by its profile -> judged."""
    page = {"url": BASE + "/", "path": "/", "viewports": {"mobile": {
        "status": 200, "viewport": [390, 844], "ctas": [], "first_cta_y": None, "business_ctas": 0, "overlays": [],
        "forms": [], "screenshots": {}}}}
    visual._write(visual.site_dir("demo") / "facts.json", {"site": "demo", "captured_at": "2026-11-16T00:00:00Z",
                                                            "pages": [page]})
    found = lambda: {f["code"] for f in visual.findings(conn, sites.get_site(conn, "demo"))}  # noqa: E731
    assert "no_cta_first_screen_mobile" not in found()
    business.save(conn, "demo", fields={"kind": "booking", "main_action": "book"})
    assert "no_cta_first_screen_mobile" in found()
    business.save(conn, "demo", fields={"kind": "publisher", "main_action": "read"})
    assert "no_cta_first_screen_mobile" not in found()


def test_mcp_tools(tmp_path, monkeypatch):
    from scc import db, mcp_server

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "mcpdata"))
    conn = db.connect()
    sites.add_site(conn, "demo", BASE, "custom")

    import json

    async def run_async(tool, **args):
        result = await mcp_server.server.call_tool(tool, args)
        assert not result.is_error, result.content
        return json.loads(result.content[0].text)
    run = run_async
    got = asyncio.run(run("get_business_profile", name="demo"))
    assert got["document"] is None and "draft_business_profile" in got["next"]
    draft = asyncio.run(run("draft_business_profile", name="demo"))
    assert draft["saved"] is False and draft["document"].startswith("# Product Marketing Context")
    saved = asyncio.run(run("save_business_profile", name="demo", kind="agency", main_action="enquire",
                            document=draft["document"]))
    assert saved["saved"] and saved["fields"]["main_action"] == "enquire"
    assert business.get(conn, "demo")["document"].startswith("# Product Marketing Context")


def test_two_sites_cannot_share_one_preview(conn, tmp_path, monkeypatch):
    """A preview serves one site: a second site on it would record the first one's pages as its own."""
    from scc import launch

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "prev"))
    launch.start(conn, "one.example", "http://localhost:4321", check=False)
    with pytest.raises(launch.LaunchError, match="already the preview of 'one'"):
        launch.start(conn, "two.example", "http://localhost:4321/", check=False)
    two = launch.start(conn, "two.example", "http://localhost:4322", check=False)
    with pytest.raises(launch.LaunchError, match="already the preview of 'one'"):
        launch.set_preview(conn, two["site"], "localhost:4321")
    assert launch.start(conn, "one.example", "http://localhost:4321", check=False)["site"] == "one"  # its own: fine
