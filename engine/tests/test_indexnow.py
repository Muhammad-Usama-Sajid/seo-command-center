from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from scc import cli, db, indexnow, proposals as P, sites

from .conftest import BASE
from .test_proposals import repo  # noqa: F401  (fixture)


@pytest.fixture
def pings(monkeypatch):
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(202)

    monkeypatch.setattr(indexnow, "TRANSPORT", httpx.MockTransport(handler))
    return sent


def test_submit_and_statuses(monkeypatch, pings):
    r = indexnow.submit([f"{BASE}/a/", f"{BASE}/b/"], "k" * 32, f"{BASE}/{'k' * 32}.txt")
    assert r["ok"] and pings[0]["host"] == "example.test" and len(pings[0]["urlList"]) == 2
    monkeypatch.setattr(indexnow, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(403)))
    assert indexnow.submit([f"{BASE}/a/"], "k", "x")["detail"].startswith("key not valid")
    with pytest.raises(ValueError, match="one host"):
        indexnow.submit([f"{BASE}/a/", "https://other.test/"], "k", "x")


def test_publish_pings_only_when_enabled_and_never_fails_publish(conn, repo, pings, monkeypatch):  # noqa: F811
    sites.add_site(conn, "demo", BASE, "custom")
    cfg = {"adapter": "git", "repo_path": str(repo), "branch": "main", "live_from_repo": True,
           "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}]}
    sites.set_config(conn, "demo", cfg)
    site = sites.get_site(conn, "demo")
    pid = P.create(conn, site, f"{BASE}/about/", "title", "About Example Co", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    P.publish(conn, pid, actor="me")
    assert pings == []  # not enabled

    sites.update_config(conn, "demo", indexnow={"enabled": True, "key": "a" * 32,
                                                "key_location": f"{BASE}/{'a' * 32}.txt"})
    site = sites.get_site(conn, "demo")
    pid2 = P.create(conn, site, f"{BASE}/", "meta_description", "Example Co builds fast websites for small "
                    "businesses that want more customers.", reason="", created_by="t")
    P.approve(conn, pid2, decided_by="me")
    P.publish(conn, pid2, actor="me")
    assert pings[-1]["urlList"] == [f"{BASE}/"]

    # IndexNow down: the rollback still succeeds and the error is only logged.
    monkeypatch.setattr(indexnow, "TRANSPORT", httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down"))))
    assert P.rollback(conn, pid2, actor="me")["status"] == "rolled_back"


def test_cli_enable_commits_key_file(tmp_path, monkeypatch, repo):  # noqa: F811
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sites.add_site(conn, "demo", BASE, "custom")
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main"})
    conn.close()
    out = CliRunner().invoke(cli.app, ["site", "indexnow", "demo"])
    assert out.exit_code == 0, out.output
    keyfiles = list((repo / "public").glob("*.txt"))
    assert len(keyfiles) == 1 and keyfiles[0].read_text().strip() == keyfiles[0].stem
    conn = db.connect()
    cfg = json.loads(sites.get_site(conn, "demo")["config"])["indexnow"]
    assert cfg["enabled"] and cfg["key_location"] == f"{BASE}/{keyfiles[0].stem}.txt"
    conn.close()
    assert CliRunner().invoke(cli.app, ["site", "indexnow", "demo", "--disable"]).exit_code == 0
