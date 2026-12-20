from __future__ import annotations

from pathlib import Path

import pytest

from scc import frontmatter, links, proposals as P, sites
from scc.adapters.git_repo import GitRepoAdapter

from .test_proposals import git

BASE = "https://example.test"


def test_candidate_phrases():
    p = links.candidate_phrases("How to Choose a Web Designer | Demo Agency")
    assert p[0] == "Choose a Web Designer"
    assert "Web Designer" in p and "How to" not in p
    assert "Demo Agency" in p                               # each title segment is read on its own ...
    assert not any("Designer Demo" in x for x in p)         # ... and no phrase runs across the separator
    assert links.candidate_phrases("Services | Acme | Web design, hosting and support")[:2] == \
        ["hosting and support", "Web design"]


def test_find_anchor_skips_protected_text():
    body = ("## Web design basics\n\nSee [web design](/x/) and `web design` in code.\n\n"
            "> web design in a quote\n\nGood web design starts here. Web design again.")
    a, b = links.find_anchor(body, "web design")
    assert body[a:b] == "web design" and body[:a].endswith("Good ")
    assert links.find_anchor("## web design only in heading\n", "web design") is None


def test_links_to():
    assert links.links_to("see [x](/services/) now", "/services/")
    assert links.links_to("see [x](https://e.test/services#a)", "/services")
    assert not links.links_to("see [x](/other/)", "/services/")


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "site"
    pages = r / "src/content/pages"
    blog = r / "src/content/blog"
    pages.mkdir(parents=True)
    blog.mkdir(parents=True)
    (pages / "services.md").write_text("---\ntitle: Web Design Services\n---\nWe offer web design services.\n",
                                       encoding="utf-8")
    (blog / "speed.md").write_text(
        "---\ntitle: Speed tips\n---\n## Why speed\n\nFast sites matter. Our web design services focus on speed.\n",
        encoding="utf-8")
    (blog / "colors.md").write_text("---\ntitle: Colors\n---\nPick colors carefully. Good web design uses few.\n",
                                    encoding="utf-8")
    (blog / "linked.md").write_text("---\ntitle: Linked\n---\nSee our [web design services](/services/).\n",
                                    encoding="utf-8")
    (blog / "hidden.md").write_text("---\ntitle: Hidden\ndraft: true\n---\nweb design services draft\n",
                                    encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "init")
    return r


@pytest.fixture
def site(conn, repo):
    sites.add_site(conn, "demo", BASE, "custom")
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main",
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"},
                                               {"dir": "src/content/blog", "url": "/blog/{slug}/"}]})
    return sites.get_site(conn, "demo")


def test_suggest_for_site(conn, site):
    found = links.suggest_for_site(conn, site, f"{BASE}/services/")
    by = {s.source_url: s for s in found}
    assert set(by) == {f"{BASE}/blog/speed/", f"{BASE}/blog/colors/"}   # not itself, not already-linked, not drafts
    assert by[f"{BASE}/blog/speed/"].anchor == "web design services"
    assert by[f"{BASE}/blog/speed/"].confidence == 0.9      # three meaningful words
    assert by[f"{BASE}/blog/colors/"].anchor == "web design"
    assert by[f"{BASE}/blog/colors/"].confidence < 1.0
    assert found[0].source_url == f"{BASE}/blog/speed/"


def test_brand_name_is_never_an_anchor(conn, site):
    sites.update_config(conn, "demo", nap={"name": "Acme Studio"})
    brand = links.brand_phrases(sites.get_site(conn, "demo"),
                                ["Web Design | Bright Pixel", "About | Bright Pixel", "Contact | Bright Pixel", "Speed tips"])
    assert brand == {"acme studio", "bright pixel"}        # the configured name + what most titles repeat


def test_link_proposal_publish_and_rollback(conn, site, repo):
    pid = P.create(conn, site, f"{BASE}/blog/speed/", "internal_link",
                   {"anchor": "web design services", "target": f"{BASE}/services/"}, reason="", created_by="mcp")
    assert P._get(conn, pid)["risk"] == "low"
    P.approve_low_risk(conn, site["id"], decided_by="me")
    P.publish(conn, pid, actor="me")
    text = (repo / "src/content/blog/speed.md").read_text(encoding="utf-8")
    assert "Our [web design services](/services/) focus on speed." in text
    assert frontmatter.read(text)["title"] == "Speed tips"
    P.rollback(conn, pid, actor="me")
    assert "[web design services]" not in (repo / "src/content/blog/speed.md").read_text(encoding="utf-8")


def test_link_already_present_is_refused(conn, site, repo):
    a = GitRepoAdapter({"repo_path": str(repo), "routes": [{"dir": "src/content/blog", "url": "/blog/{slug}/"}]})
    from scc.adapters import AdapterError
    with pytest.raises(AdapterError, match="already links"):
        a.add_internal_link("/blog/linked/", "web design services", "/services/", message="m")
    with pytest.raises(AdapterError, match="not found"):
        a.add_internal_link("/blog/colors/", "nonexistent phrase", "/services/", message="m")
    assert git(repo, "status", "--porcelain") == ""


def test_bad_internal_link_value(conn, site):
    with pytest.raises(P.ProposalError, match="anchor"):
        P.create(conn, site, f"{BASE}/blog/speed/", "internal_link", {"anchor": "", "target": "/x"},
                 reason="", created_by="t")
