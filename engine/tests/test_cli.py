from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from scc import cli
from scc.crawler import Crawler

from .conftest import BASE

runner = CliRunner()


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))


def invoke(*args):
    result = runner.invoke(cli.app, list(args))
    return result.exit_code, result.output


def test_site_add_list_and_duplicates():
    assert invoke("site", "add", "demo", BASE, "--kind", "wordpress")[0] == 0
    code, out = invoke("site", "list")
    assert code == 0 and "demo" in out and "wordpress" in out
    code, out = invoke("site", "add", "demo", BASE)
    assert code == 1 and "already exists" in out
    assert invoke("site", "add", "bad", "ftp://x")[0] == 1
    assert invoke("site", "add", "shop", BASE, "--kind", "shopify")[0] == 1


def test_unknown_site():
    code, out = invoke("crawl", "nope")
    assert code == 1 and "No site named" in out


def test_crawl_then_report(transport, monkeypatch):
    import asyncio

    def fake_crawl(url, **kw):
        return asyncio.run(Crawler(url, transport=transport, **{**kw, "delay": 0}).run())

    monkeypatch.setattr(cli, "run_crawl", fake_crawl)
    invoke("site", "add", "demo", BASE)
    code, out = invoke("crawl", "demo")
    assert code == 0, out
    assert "10 URLs fetched" in out

    code, out = invoke("report", "demo")
    assert code == 0 and "broken" in out and "No Search Console data" in out

    code, out = invoke("report", "demo", "--json")
    data = json.loads(out)
    assert data["crawl"]["lists"]["broken"] == [f"404 {BASE}/missing"]
    assert data["gsc"] is None


def test_status():
    code, out = invoke("status")
    from scc import db
    assert code == 0 and f"schema v{len(db.MIGRATIONS)}" in out


def test_client_audit_commands():
    code, out = invoke("client", "list")
    assert code == 0 and "No client audits yet" in out
    assert invoke("site", "add", "mine", BASE)[0] == 0
    code, out = invoke("client", "delete", "mine")       # an own website is never deleted as a client audit
    assert code == 1 and "one of your own websites" in out
    assert invoke("client", "delete", "nope")[0] == 1


def test_speed_tests_phone_and_desktop_by_default(monkeypatch):
    """Like the dashboard's Page speed button: one command tests both screen sizes (method list, 2026-11-29)."""
    from scc import speed

    seen = []

    def fake(conn, site, *, urls=None, limit=10, device="mobile", progress=None):
        seen.append(device)
        return [speed.SpeedResult(url=BASE, device=device, source="lighthouse", scores={"performance": 90})]
    monkeypatch.setattr(speed, "test_site", fake)
    assert invoke("site", "add", "demo", BASE)[0] == 0
    code, out = invoke("speed", "demo")
    assert code == 0 and seen == ["mobile", "desktop"] and "desktop" in out
    seen.clear()
    assert invoke("speed", "demo", "--desktop")[0] == 0 and seen == ["desktop"]
    seen.clear()
    assert invoke("speed", "demo", "--device", "mobile")[0] == 0 and seen == ["mobile"]
