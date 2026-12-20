from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from scc import checks, frontmatter, proposals as P, sites
from scc.adapters import AdapterError, for_site
from scc.adapters.git_repo import GitRepoAdapter
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "site"
    pages = r / "src/content/pages"
    blog = r / "src/content/blog"
    pages.mkdir(parents=True)
    blog.mkdir(parents=True)
    (pages / "index.md").write_text("---\ntitle: Home\ndescription: Home page\n---\nHello\n", encoding="utf-8")
    (pages / "about.md").write_text("---\ntitle: About\n---\nAbout us\n", encoding="utf-8")
    (blog / "first-post.mdx").write_text("---\ntitle: First\n---\nPost\n", encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "init")
    return r


@pytest.fixture
def site(conn, transport, repo):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main",
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"},
                                               {"dir": "src/content/blog", "url": "/blog/{slug}/"}]})
    return sites.get_site(conn, "demo")


# ------------------------------------------------------------------ git adapter

def test_git_adapter_maps_routes(repo):
    a = GitRepoAdapter({"repo_path": str(repo), "routes": [
        {"dir": "src/content/pages", "url": "/{slug}/"}, {"dir": "src/content/blog", "url": "/blog/{slug}/"}]})
    assert {p.url: p.source for p in a.list_pages()} == {
        "/about/": "src/content/pages/about.md",
        "/": "src/content/pages/index.md",
        "/blog/first-post/": "src/content/blog/first-post.mdx",
    }
    assert a.get_page(f"{BASE}/about").fields == {"title": "About"}
    assert a.get_page("https://anything.test/").fields == {"title": "Home", "meta_description": "Home page"}
    with pytest.raises(AdapterError, match="no content file"):
        a.get_page(f"{BASE}/nope")


def test_git_adapter_refuses_dirty_repo(repo):
    a = GitRepoAdapter({"repo_path": str(repo)})
    (repo / "scratch.txt").write_text("mine")
    with pytest.raises(AdapterError, match="uncommitted"):
        a.update_seo_fields("/about/", {"title": "X"}, message="SEO proposal #1: title")
    assert (repo / "scratch.txt").read_text() == "mine"


def test_no_adapter_configured(conn):
    sites.add_site(conn, "bare", BASE, "custom")
    with pytest.raises(AdapterError, match="no publishing connection"):
        for_site(sites.get_site(conn, "bare"))


# ------------------------------------------------------------------ proposals

def test_create_captures_before_and_links_issue(conn, site):
    pid = P.create(conn, site, f"{BASE}/about", "title", "  About Example Co: our team and story ",
                   reason="title too short", created_by="mcp", ai_model="claude")
    d = P.as_dict(P._get(conn, pid))
    assert d["status"] == "pending" and d["risk"] == "medium"
    assert d["before_value"] == "About"
    assert d["after_value"] == "About Example Co: our team and story"
    assert d["evidence"]["issue_code"] == "title_too_short"  # 'About' < 10 chars

    pid2 = P.create(conn, site, f"{BASE}/about", "schema_jsonld", '{"@type": "AboutPage"}',
                    reason="fix invalid JSON-LD", created_by="mcp")
    d2 = P.as_dict(P._get(conn, pid2))
    assert d2["evidence"]["issue_code"] == "invalid_jsonld"
    assert d2["after_value"] == {"@type": "AboutPage"}


@pytest.mark.parametrize("kind,value,msg", [
    ("delete_page", "x", "unsupported kind"),
    ("title", "   ", "cannot be empty"),
    ("schema_jsonld", "{oops", "valid JSON"),
    ("canonical", "/relative", "absolute"),
    ("title", "Home", "equals the current"),
])
def test_create_validation(conn, site, kind, value, msg):
    with pytest.raises(P.ProposalError, match=msg):
        P.create(conn, site, f"{BASE}/", kind, value, reason="", created_by="t")


def test_one_open_proposal_per_page_and_kind(conn, site):
    pid = P.create(conn, site, f"{BASE}/", "title", "Home of Example", reason="", created_by="t")
    with pytest.raises(P.ProposalError, match=f"#{pid}"):
        P.create(conn, site, f"{BASE}/", "title", "Another", reason="", created_by="t")
    P.reject(conn, pid, decided_by="me", reason="too generic")
    P.create(conn, site, f"{BASE}/", "title", "Another", reason="", created_by="t")


def test_cannot_publish_without_approval(conn, site):
    pid = P.create(conn, site, f"{BASE}/", "title", "Home of Example", reason="", created_by="t")
    with pytest.raises(P.ProposalError, match="only approved"):
        P.publish(conn, pid, actor="t")
    # Even a direct SQL update is refused by the database trigger.
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("UPDATE proposals SET status = 'published' WHERE id = ?", (pid,))


def test_high_risk_needs_typed_confirmation(conn, site):
    pid = P.create(conn, site, f"{BASE}/about", "robots_meta", "noindex, follow", reason="", created_by="t")
    assert P._get(conn, pid)["risk"] == "high"
    with pytest.raises(P.ProposalError, match=f"APPROVE {pid}"):
        P.approve(conn, pid, decided_by="me")
    with pytest.raises(P.ProposalError):
        P.approve(conn, pid, decided_by="me", typed_confirmation="approve")
    assert P.approve(conn, pid, decided_by="me", typed_confirmation=f"APPROVE {pid}")["status"] == "approved"


def test_batch_approves_only_low_risk(conn, site):
    low = P.create(conn, site, f"{BASE}/", "meta_description", "Example Co builds fast websites for "
                   "small businesses in Lahore and beyond.", reason="", created_by="t")
    med = P.create(conn, site, f"{BASE}/", "title", "Home of Example", reason="", created_by="t")
    assert P.approve_low_risk(conn, site["id"], decided_by="me") == [low]
    assert P._get(conn, med)["status"] == "pending"


def test_publish_and_rollback_through_git(conn, site, repo):
    pid = P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="r", created_by="mcp")
    P.approve(conn, pid, decided_by="me", edited_value="About Example Co - Team")
    p = P.publish(conn, pid, actor="me")
    assert p["status"] == "published"

    about = repo / "src/content/pages/about.md"
    assert frontmatter.read(about.read_text(encoding="utf-8"))["title"] == "About Example Co - Team"
    assert about.read_text(encoding="utf-8").endswith("About us\n")
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(repo, "branch", "--list", "scc/*") == ""          # work branch cleaned up
    assert "SEO proposal #" in git(repo, "log", "-1", "--format=%s")
    ref = json.loads(p["rollback_ref"])
    assert ref["previous"] == {"title": "About"}

    r = P.rollback(conn, pid, actor="me")
    assert r["status"] == "rolled_back"
    assert frontmatter.read(about.read_text(encoding="utf-8"))["title"] == "About"
    assert git(repo, "log", "-1", "--format=%s").startswith("Roll back SEO proposal")
    events = P.history(conn, pid)["publish_events"]
    assert [(e["action"], e["ok"]) for e in events] == [("publish", 1), ("rollback", 1)]
    with pytest.raises(P.ProposalError):
        P.rollback(conn, pid, actor="me")


def test_failed_publish_is_recorded_and_stays_approved(conn, site, repo):
    pid = P.create(conn, site, f"{BASE}/missing", "title", "Missing page", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    with pytest.raises(AdapterError, match="no content file"):
        P.publish(conn, pid, actor="me")
    assert P._get(conn, pid)["status"] == "approved"
    assert P.history(conn, pid)["publish_events"][0]["ok"] == 0
    assert git(repo, "status", "--porcelain") == ""


def test_rollback_after_later_edit_to_same_file(conn, site, repo):
    """Undo a title change after a later description change in the same file (adjacent lines:
    a plain git revert conflicts there); and refuse when the field itself was edited since."""
    t = P.create(conn, site, f"{BASE}/", "title", "Home of Example Co", reason="", created_by="t")
    d = P.create(conn, site, f"{BASE}/", "meta_description", "Example Co builds fast websites for small "
                 "businesses that want more customers.", reason="", created_by="t")
    for pid in (t, d):
        P.approve(conn, pid, decided_by="me")
        P.publish(conn, pid, actor="me")
    P.rollback(conn, t, actor="me")
    fm = frontmatter.read((repo / "src/content/pages/index.md").read_text(encoding="utf-8"))
    assert fm["title"] == "Home" and fm["description"].startswith("Example Co builds")

    # A human edits the description by hand afterwards: rolling back #d must not clobber that.
    idx = repo / "src/content/pages/index.md"
    idx.write_text(idx.read_text(encoding="utf-8").replace("Example Co builds", "We build"), encoding="utf-8")
    git(repo, "commit", "-qam", "manual edit")
    with pytest.raises(AdapterError, match="changed after this proposal"):
        P.rollback(conn, d, actor="me")
    assert "We build" in idx.read_text(encoding="utf-8")
