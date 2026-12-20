"""Regression tests for problems found in the multi-agent review (2026-11-12)."""
from __future__ import annotations

import threading

import httpx
import pytest

from scc import proposals as P, sites
from scc.adapters import AdapterError
from scc.adapters.wordpress import WordPressAdapter, markdown_to_html

from .conftest import BASE
from .test_proposals import git, repo  # noqa: F401  (fixture)
from .test_wordpress import CONFIG, FakeWP


@pytest.fixture
def site(conn, repo, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))  # lock files go here
    sites.add_site(conn, "demo", BASE, "custom")
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main",
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}]})
    return sites.get_site(conn, "demo")


def test_overlapping_publishes_cannot_both_run(conn, site, repo, tmp_path):
    """Critical finding: two quick clicks used to interleave Git operations."""
    from scc import db

    pid = P.create(conn, site, f"{BASE}/about/", "title", "About Example Co", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    results, errors = [], []

    def click():
        c = db.connect(tmp_path / "test.db")
        try:
            results.append(P.publish(c, pid, actor="me")["status"])
        except P.ProposalError as exc:
            errors.append(str(exc))
        finally:
            c.close()

    threads = [threading.Thread(target=click) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["published"] and len(errors) == 2
    assert all("is published" in e for e in errors)
    assert git(repo, "log", "--format=%s").count("SEO proposal") == 1
    assert git(repo, "status", "--porcelain") == ""


def test_batch_approves_only_what_was_shown(conn, site):
    shown = P.create(conn, site, f"{BASE}/", "meta_description", "Example Co builds fast websites for small "
                     "businesses that want more customers.", reason="", created_by="t")
    later = P.create(conn, site, f"{BASE}/about/", "meta_description", "Who we are and how we work with small "
                     "businesses on their websites.", reason="", created_by="mcp")
    assert P.approve_low_risk(conn, site["id"], decided_by="me", only=[shown]) == [shown]
    assert P._get(conn, later)["status"] == "pending"


def test_changes_stay_on_the_site(conn, site):
    with pytest.raises(P.ProposalError, match="not on demo"):
        P.create(conn, site, "https://other.test/", "title", "Hijack", reason="", created_by="mcp")
    with pytest.raises(P.ProposalError, match="same site"):
        P.create(conn, site, f"{BASE}/gone/", "redirect", {"to": "https://evil.test/"}, reason="", created_by="mcp")
    with pytest.raises(P.ProposalError, match="itself"):
        P.create(conn, site, f"{BASE}/gone/", "redirect", {"to": "/gone/"}, reason="", created_by="mcp")
    with pytest.raises(P.ProposalError, match="same site"):
        P.create(conn, site, f"{BASE}/about/", "internal_link", {"anchor": "About", "target": "https://evil.test/"},
                 reason="", created_by="mcp")


def test_local_commit_is_not_called_live(conn, site):
    pid = P.create(conn, site, f"{BASE}/about/", "title", "About Example Co", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    d = P.as_dict(P.publish(conn, pid, actor="me"))
    assert d["status"] == "published" and d["published_at"] is None   # no measurement of a change nobody sees
    assert d["evidence"]["live"] is False and "git push" in d["evidence"]["live_note"]
    assert "local commit only" in P.history(conn, pid)["publish_events"][-1]["detail"]


def test_wordpress_posts_become_html_and_drafts_are_not_live():
    html = markdown_to_html("## Why\n\nA **bold** claim, [source](https://example.org/s).\n\n<script>alert(1)</script>",
                            faq=[{"q": "Cost?", "a": "It depends."}])
    assert "<h2>Why</h2>" in html and "<strong>bold</strong>" in html and '<a href="https://example.org/s">' in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<h3>Cost?</h3>" in html
    fake = FakeWP()
    a = WordPressAdapter(CONFIG, transport=httpx.MockTransport(fake), password="secretpass")
    r = a.create_draft(title="T", body="## A\n\ntext", fields={}, message="m", slug="t", meta={})
    assert r.live is False and "Publish" in r.live_note


def test_wordpress_rollback_does_not_overwrite_later_edits():
    fake = FakeWP()
    a = WordPressAdapter(CONFIG, transport=httpx.MockTransport(fake), password="secretpass")
    res = a.update_seo_fields(f"{BASE}/about/", {"title": "About Example Co"}, message="m")
    fake.posts[7]["title"] = "Edited by hand in WordPress"
    with pytest.raises(AdapterError, match="changed after this proposal"):
        a.rollback(res.rollback_ref, message="r")
    assert fake.posts[7]["title"] == "Edited by hand in WordPress"


def test_wordpress_needs_https():
    with pytest.raises(AdapterError, match="not https"):
        WordPressAdapter({**CONFIG, "api_base": "http://example.test/wp-json"}, password="x")
