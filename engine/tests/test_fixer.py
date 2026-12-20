"""Fix it: Claude Code edits a coded site on a review branch (one 'Code fixes' proposal), or queues page
proposals for other sites. Claude Code itself is replaced by a fake runner here."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scc import fixer, proposals as P, sites

from .conftest import BASE

ITEMS = [{"ref": "SEO-01", "code": "title_too_long", "area": "seo", "severity": "medium",
          "title": "Titles too long", "found": "1 page", "why": "cut off in Google", "fix": ["Shorten it"],
          "pages": 1, "site_wide": False, "urls": [{"url": f"{BASE}/", "detail": None}]},
         {"ref": "A11Y-02", "code": "a11y_page_language", "area": "accessibility", "severity": "low",
          "title": "No page language", "found": "all pages", "why": "screen readers", "fix": ["Add lang"],
          "pages": 1, "site_wide": True, "urls": [{"url": f"{BASE}/", "detail": None}]}]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "site"
    r.mkdir()
    (r / "index.html").write_text("<html><head><title>A very very long title that goes on</title></head>"
                                  "<body>Hi</body></html>\n", encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "init")
    return r


@pytest.fixture
def site(conn, repo, monkeypatch):
    sites.add_site(conn, "demo", BASE, "custom")
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main", "routes": []})
    monkeypatch.setattr(fixer, "tasks",
                        lambda conn, site, refs=None: [i for i in ITEMS if not refs or i["ref"] in refs])
    return sites.get_site(conn, "demo")


def editing_runner(seen: dict):
    def run(cmd, prompt, cwd, timeout):
        seen.update(cmd=cmd, prompt=prompt, cwd=Path(cwd))
        f = Path(cwd) / "index.html"
        f.write_text(f.read_text(encoding="utf-8").replace("<html>", '<html lang="en">')
                     .replace("A very very long title that goes on", "Short title | Demo"), encoding="utf-8")
        report = {"fixed": [{"ref": "SEO-01", "what": "Shortened the title", "files": ["index.html"]},
                            {"ref": "A11Y-02", "what": "Added lang", "files": ["index.html"]}],
                  "needs_owner": []}
        return 0, json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.0,
                              "result": "Done.\n```json\n" + json.dumps(report) + "\n```"}), ""
    return run


def test_code_fix_makes_one_reviewable_proposal_and_leaves_main_alone(conn, site, repo):
    seen: dict = {}
    out = fixer.run(conn, site, runner=editing_runner(seen), claude="claude")
    # Claude Code ran in a separate worktree with edit tools only, never Bash or the web
    assert seen["cwd"] != repo and "Bash" in seen["cmd"][seen["cmd"].index("--disallowedTools") + 1]
    assert "SEO-01" in seen["prompt"] and "never invent facts" in seen["prompt"].lower()
    assert out["changed"] and out["files"] == ["index.html"]
    assert "very very long" in (repo / "index.html").read_text(encoding="utf-8")   # main untouched
    assert git(repo, "worktree", "list").count("\n") == 0                           # worktree removed
    pid = out["proposals"][0]
    p = P._get(conn, pid)
    assert p["kind"] == "code_change" and p["risk"] == "high" and p["status"] == "pending"
    d = fixer.diff(conn, pid)
    assert '+<html lang="en">' in d["diff"] and d["fixed"][0]["ref"] == "SEO-01"

    # a second run is refused while this one waits for approval
    with pytest.raises(fixer.FixError, match="waiting in Approvals"):
        fixer.run(conn, site, runner=editing_runner({}), claude="claude")

    P.approve(conn, pid, decided_by="me", typed_confirmation=P.confirmation_phrase(p))
    p = P.publish(conn, pid, actor="me")
    assert p["status"] == "published"
    text = (repo / "index.html").read_text(encoding="utf-8")
    assert 'lang="en"' in text and "Short title" in text
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(repo, "branch", "--list", "scc/*") == ""
    assert git(repo, "log", "-1", "--format=%s").startswith("SEO proposal #")

    P.rollback(conn, pid, actor="me")
    assert "very very long" in (repo / "index.html").read_text(encoding="utf-8")


def test_branch_changed_after_review_is_not_published(conn, site, repo):
    out = fixer.run(conn, site, runner=editing_runner({}), claude="claude")
    pid = out["proposals"][0]
    branch = json.loads(P._get(conn, pid)["after_value"])["branch"]
    git(repo, "checkout", "-q", branch)
    (repo / "extra.txt").write_text("sneaky", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "later edit")
    git(repo, "checkout", "-q", "main")
    P.approve(conn, pid, decided_by="me", typed_confirmation=P.confirmation_phrase(P._get(conn, pid)))
    with pytest.raises(Exception, match="changed after it was reviewed"):
        P.publish(conn, pid, actor="me")
    assert not (repo / "extra.txt").exists()


def test_no_changes_means_no_proposal(conn, site, repo):
    def idle(cmd, prompt, cwd, timeout):
        return 0, json.dumps({"result": 'Nothing to do.\n```json\n{"fixed": [], "needs_owner": '
                                        '[{"ref": "SEO-01", "why": "which address is right?"}]}\n```'}), ""
    out = fixer.run(conn, site, ["SEO-01"], runner=idle, claude="claude")
    assert out["changed"] is False and out["proposals"] == []
    assert out["needs_owner"][0]["why"] == "which address is right?"
    assert git(repo, "branch", "--list", "scc/*") == ""


def test_other_sites_get_page_proposals(conn, monkeypatch):
    sites.add_site(conn, "wp", BASE, "wordpress")
    site = sites.get_site(conn, "wp")
    monkeypatch.setattr(fixer, "tasks", lambda conn, site, refs=None: ITEMS[:1])
    seen: dict = {}

    def runner(cmd, prompt, cwd, timeout):  # stands in for Claude calling propose_change over MCP
        seen.update(cmd=cmd, prompt=prompt)
        P.create(conn, site, f"{BASE}/", "title", "Short title | Demo", reason="too long", created_by="mcp")
        return 0, json.dumps({"result": 'Queued 1.\n```json\n{"fixed": [{"ref": "SEO-01", "what": "x"}]}\n```'}), ""

    out = fixer.run(conn, site, runner=runner, claude="claude")
    assert fixer.route(site) == "proposals" and out["route"] == "proposals" and len(out["proposals"]) == 1
    allowed = seen["cmd"][seen["cmd"].index("--allowedTools") + 1]
    assert "propose_change" in allowed and "approve" not in allowed and "publish" not in allowed
    assert "--strict-mcp-config" in seen["cmd"]


def test_platform_click_paths_are_dropped_for_coded_sites(conn, repo, monkeypatch):
    from scc import audit_report

    sites.add_site(conn, "demo", BASE, "custom")
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main"})
    site = sites.get_site(conn, "demo")
    fake = {"findings": [{"ref": "SEO-01", "code": "x", "title": "t", "fix": ["Do it", "In Squarespace: click here"],
                          "source": "crawl", "where": ["/"], "minor": False}]}
    monkeypatch.setattr(audit_report, "build", lambda conn, site, **kw: fake)
    t = fixer.tasks(conn, site)
    assert t[0]["fix"] == ["Do it"] and t[0]["urls"][0]["url"].startswith(BASE)


def test_claude_path_env(monkeypatch, tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_text("")
    monkeypatch.setenv("SCC_CLAUDE", str(exe))
    monkeypatch.delenv("SCC_NO_CLAUDE", raising=False)
    assert fixer.claude_path() == str(exe)


def test_design_review_records_and_replaces_its_own_findings(conn, monkeypatch, tmp_path):
    from scc import visual

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    sites.add_site(conn, "look", BASE, "custom")
    site = sites.get_site(conn, "look")
    folder = visual.site_dir("look")
    visual._write(folder / "facts.json", {"site": "look", "captured_at": "2026-11-14T00:00:00Z",
                                          "pages": [{"url": f"{BASE}/", "viewports": {}}]})
    visual.add_expert_finding("look", area="ux", severity="low", effort="low", title="Owner note", found="x",
                              why="y", fix=["z"], recorded_by="owner")
    seen: dict = {}

    def runner(cmd, prompt, cwd, timeout):  # stands in for Claude calling record_design_finding over MCP
        seen.update(cmd=cmd, cwd=cwd, prompt=prompt)
        visual.add_expert_finding("look", area="ux", severity="high", effort="medium", title="Hero says nothing",
                                  found="The first screen only shows a slogan", why="visitors leave", fix=["Say what"])
        return 0, json.dumps({"result": "Verdict: decent."}), ""

    r = fixer.design_review(conn, site, runner=runner, claude="claude")
    assert r["ran"] and r["added"] == 1 and Path(seen["cwd"]) == folder
    allowed = seen["cmd"][seen["cmd"].index("--allowedTools") + 1]
    assert "record_design_finding" in allowed and "Bash" not in allowed and "invent" in seen["prompt"]
    titles = [f["title"] for f in visual.expert_findings("look")]
    assert titles == ["Owner note", "Hero says nothing"]
    # same screenshots again: no second run
    assert fixer.design_review(conn, site, runner=runner, claude="claude")["ran"] is False
    # forced: its own old finding is replaced, the owner's stays
    fixer.design_review(conn, site, runner=runner, claude="claude", force=True)
    assert [f["title"] for f in visual.expert_findings("look")] == ["Owner note", "Hero says nothing"]


def test_fix_api(tmp_path, monkeypatch, repo):
    from fastapi.testclient import TestClient

    from scc import api, db

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    c0 = db.connect()
    sites.add_site(c0, "demo", BASE, "custom")
    sites.set_config(c0, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main"})
    c0.close()
    c = TestClient(api.create_app("tok"), base_url="http://127.0.0.1")
    h = {"X-SCC-Token": "tok"}
    assert c.get("/api/sites/demo/fixes").status_code == 401
    info = c.get("/api/sites/demo/fixes", headers=h).json()
    assert info["route"] == "code" and info["claude"] is False and info["connected"] is True
    assert "missing_lang" in info["rule_codes"]
    started = []
    monkeypatch.setattr(fixer, "start_in_background",
                        lambda name, refs, use_claude=True: started.append((name, refs, use_claude)) or True)
    # without Claude Code the rules still run (no AI)
    assert c.post("/api/sites/demo/fixes", headers=h, json={"refs": ["SEO-01"]}).json() == {"started": True}
    monkeypatch.setattr(fixer, "claude_path", lambda: "claude")
    assert c.post("/api/sites/demo/fixes", headers=h, json={"refs": ["SEO-01", ""]}).json() == {"started": True}
    assert c.post("/api/sites/demo/fixes", headers=h, json={"refs": [], "use_claude": False}).json() == {"started": True}
    assert started == [("demo", ["SEO-01"], False), ("demo", ["SEO-01"], True), ("demo", [], False)]
    assert c.get("/api/proposals/999/diff", headers=h).status_code == 404


def test_fix_api_guards_a_site_that_is_not_connected(tmp_path, monkeypatch):
    """Without a publishing connection, fixes can only ever be drafts: the owner must agree to that first."""
    from fastapi.testclient import TestClient

    from scc import api, db

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    c0 = db.connect()
    sites.add_site(c0, "loose", BASE, "custom")
    c0.close()
    started = []
    monkeypatch.setattr(fixer, "start_in_background",
                        lambda name, refs, use_claude=True: started.append(name) or True)
    c = TestClient(api.create_app("tok"), base_url="http://127.0.0.1")
    h = {"X-SCC-Token": "tok"}
    info = c.get("/api/sites/loose/fixes", headers=h).json()
    assert info["adapter"] is None and info["connected"] is False and info["claude_account"] == "login"
    r = c.post("/api/sites/loose/fixes", headers=h, json={"refs": []})
    assert r.status_code == 409 and "not connected" in r.json()["detail"] and started == []
    assert c.post("/api/sites/loose/fixes", headers=h, json={"refs": [], "drafts_ok": True}).json() == {"started": True}
    assert started == ["loose"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert c.get("/api/sites/loose/fixes", headers=h).json()["claude_account"] == "api_key"
    assert c.get("/api/claude", headers=h).json() == {"installed": False, "account": "api_key"}
