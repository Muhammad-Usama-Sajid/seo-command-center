from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from scc import blog, checks, frontmatter, proposals as P, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE
from .test_proposals import git, repo  # noqa: F401  (fixture)


@pytest.fixture
def site(conn, transport, repo):  # noqa: F811
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main",
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"},
                                               {"dir": "src/content/blog", "url": "/blog/{slug}/"}]})
    return sites.get_site(conn, "demo")


SUBJECTS = ["A clear homepage", "A short contact form", "Every product page", "A simple menu", "Our blog index",
            "A fast checkout", "Each service page", "The about page", "A good footer", "A plain pricing table"]
VERBS = ["helps visitors", "lets readers", "makes it easy for people to", "encourages customers to",
         "invites new visitors to", "allows busy owners to"]
OBJECTS = ["find answers quickly", "trust the business", "compare options calmly", "book a call",
           "read on a small screen", "understand the offer", "share the page with friends"]
COMBOS = [f"{s} {v} {o}." for s in SUBJECTS for v in VERBS for o in OBJECTS]  # 420 distinct sentences


def body(n_sections: int = 6, extra: str = "", variant: int = 0) -> str:
    """Varied, non-repetitive text. Different variants share almost no sentences."""
    pool = COMBOS[variant::2] if variant < 2 else COMBOS
    parts = []
    for i in range(n_sections):
        para = " ".join(pool[(i * 30 + j) % len(pool)] for j in range(30))
        parts.append(f"## Section {i + 1}\n\n{para}")
    parts.append("Read [about us](/about/) and our [home page](/) for more. "
                 "Google explains this in its [guide](https://developers.google.com/search/docs).")
    return "\n\n".join(parts) + extra


# ------------------------------------------------------------------ helpers

def test_text_helpers():
    assert blog.slugify("How to Choose a CMS in 2026?!") == "how-to-choose-a-cms-in-2026"
    assert blog.classify_intent("how to choose a web designer") == "informational"
    assert blog.classify_intent("web design agency pricing") == "transactional"
    assert blog.classify_intent("webflow vs wordpress") == "commercial"
    assert blog.overlap("web design pricing", "Pricing for web design projects") == 1.0
    assert blog._slug_topic("https://c.test/blog/how-to-pick-a-cms/") == "how to pick a cms"
    assert blog._slug_topic("https://c.test/about/") is None
    assert blog._slug_topic("https://c.test/blog/tag/seo-tips/") is None


def test_gsc_topics(conn, site):
    rows = [  # date, page, query, clicks, impressions, position
        ("2026-11-01", f"{BASE}/about", "about example co team", 1, 200, 12.0),   # striking -> refresh /about
        ("2026-11-01", f"{BASE}/", "how much does a website cost", 0, 80, 41.0),  # question, poor rank
        ("2026-11-01", f"{BASE}/", "example co", 50, 300, 1.5),                   # already top: skip
        ("2026-11-01", f"{BASE}/", "rare query", 0, 3, 15.0),                     # too few impressions
        ("2026-11-01", f"{BASE}/", "how to pick a logo designer", 0, 60, 25.0),   # ranks 25 with an off-topic page
    ]
    with conn:
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         [(site["id"], d, p, q, c, i, c / i, pos) for d, p, q, c, i, pos in rows])
    topics = {t.topic: t for t in blog.gsc_topics(conn, site["id"])}
    assert set(topics) == {"about example co team", "how much does a website cost", "how to pick a logo designer"}
    # The homepage at position 25 is not "the page to refresh" for a how-to question: write a post.
    assert topics["how to pick a logo designer"].action == "new"
    assert topics["about example co team"].action == "refresh"
    assert topics["about example co team"].target_url == f"{BASE}/about"
    assert topics["how much does a website cost"].source == "gsc_question"


def test_competitor_gaps(conn, site):
    def comp(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if request.url.path == "/sitemap.xml":
            locs = {"a.test": ["/blog/choosing-a-web-designer/", "/blog/website-speed-checklist/", "/about/"],
                    "b.test": ["/articles/choosing-a-web-designer", "/blog/lonely-orphan-page/"]}[host]
            xml = "".join(f"<url><loc>https://{host}{p}</loc></url>" for p in locs)
            return httpx.Response(200, text=f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{xml}</urlset>')
        return httpx.Response(404)

    own = blog.own_texts(conn, site["id"])
    topics = asyncio.run(blog.competitor_topics(own, ["https://a.test", "https://b.test"],
                                                transport=httpx.MockTransport(comp)))
    by = {t.topic: t for t in topics}
    assert by["choosing a web designer"].evidence["competitors"] == ["a.test", "b.test"]
    assert by["choosing a web designer"].score > by["website speed checklist"].score
    assert "lonely orphan page" not in by  # our /orphan page (H1 "Lonely") covers it


def test_brief_and_cannibalization(conn, site):
    bid = blog.create_brief(conn, site, "How to choose a web designer")
    b = blog.get_brief(conn, bid)
    assert b["action"] == "new" and b["intent"] == "informational"
    assert b["brief"]["word_range"] == [700, 1400]  # question-style informational
    with pytest.raises(blog.BlogError, match="already exists"):
        blog.create_brief(conn, site, "how to choose a web designer")
    refresh = blog.get_brief(conn, blog.create_brief(conn, site, "About"))
    assert refresh["action"] == "refresh" and refresh["target_url"] == f"{BASE}/about"
    with pytest.raises(blog.BlogError, match="refresh"):
        blog.submit_draft(conn, site, refresh["id"], title="About our team today", description="x" * 100, body=body())
    plan = blog.save_brief_plan(conn, bid, outline=["Why it matters", "What to ask"], questions=["Cost?"],
                                angle="practical", sources=["https://example.org/a", "not a url"])
    assert plan["status"] == "planned" and plan["brief"]["plan"]["sources"] == ["https://example.org/a"]


def test_quality_gate_rules(conn, site):
    b = blog.get_brief(conn, blog.create_brief(conn, site, "Website speed for small businesses",
                                               intent="informational"))
    good = dict(title="Website Speed for Small Businesses: A Practical Guide",
                description="Why page speed matters for small business websites and the simple fixes that make "
                            "the biggest difference.", slug="website-speed-small-business", body=body(), faq=[],
                sources=[])
    q = blog.quality_gate(conn, site, b, **good)
    assert q["passed"], q
    assert q["stats"]["internal_links"] == 2 and q["stats"]["external_links"] == 1

    def fails(**over):
        return blog.quality_gate(conn, site, b, **{**good, **over})["blocking"]

    assert any("placeholder" in x for x in fails(body=body() + "\n\nTODO add example"))
    assert any("without a source" in x for x in fails(body=body() + "\n\n## Data\n\n73% of users leave slow sites."))
    assert not fails(body=body() + "\n\n## Data\n\n73% of users leave slow sites ([source](https://x.org/s)).")
    assert any("words" in x for x in fails(body="## A\n\nShort.\n\n## B\n\nToo short."))
    assert any("exact title" in x for x in fails(title="About"))  # an existing page's title
    assert any("slug" in x for x in fails(slug="Bad Slug"))
    assert any("FAQ" in x for x in fails(faq=[{"q": "Why?"}]))
    warn = blog.quality_gate(conn, site, b, **{**good, "body": body() + "\n\nWe helped 40 clients last year."})
    assert any("confirm every one is real" in w for w in warn["warnings"])


def test_submit_draft_queues_proposal_and_publishes_via_git(conn, site, repo):  # noqa: F811
    bid = blog.create_brief(conn, site, "Website speed for small businesses", intent="informational")
    bad = blog.submit_draft(conn, site, bid, title="Speed", description="", body="## A\n\nTODO")
    assert bad["proposal_id"] is None and not bad["quality"]["passed"]
    assert blog.get_brief(conn, bid)["status"] == "needs_work"

    args = dict(title="Website Speed for Small Businesses: A Practical Guide",
                description="Why page speed matters for small business websites and the simple fixes that make "
                            "the biggest difference.", body=body(),
                faq=[{"q": "Does speed affect rankings?", "a": "Yes, as one of many signals."}],
                tags=["performance"], ai_model="claude")
    first = blog.submit_draft(conn, site, bid, **args)
    assert first["version"] == 2 and first["proposal_id"]
    second = blog.submit_draft(conn, site, bid, **args)  # new version supersedes the pending proposal
    assert P._get(conn, first["proposal_id"])["status"] == "rejected"
    pid = second["proposal_id"]
    p = P.as_dict(P._get(conn, pid))
    assert p["kind"] == "new_post" and p["risk"] == "medium"
    assert p["url"] == f"{BASE}/blog/website-speed-for-small-businesses-a-practical-guide/"

    P.approve(conn, pid, decided_by="me")
    P.publish(conn, pid, actor="me")
    post = repo / "src/content/blog/website-speed-for-small-businesses-a-practical-guide.md"
    text = post.read_text(encoding="utf-8")
    fm = frontmatter.read(text)
    assert fm["title"].startswith("Website Speed") and fm["draft"] is False and fm["tags"] == ["performance"]
    assert fm["schema"]["@type"] == "FAQPage"
    assert "## Frequently asked questions" in text and "### Does speed affect rankings?" in text
    P.rollback(conn, pid, actor="me")
    assert not post.exists()
    assert git(repo, "status", "--porcelain") == ""


def test_similar_drafts_are_blocked(conn, site):
    a = blog.create_brief(conn, site, "Website speed for small businesses", intent="informational")
    b = blog.create_brief(conn, site, "Page speed tips for local shops", intent="informational")
    kw = dict(description="Why page speed matters for small business websites and the simple fixes that make "
                          "the biggest difference.", body=body())
    assert blog.submit_draft(conn, site, a, title="Website Speed for Small Businesses Guide", **kw)["quality"]["passed"]
    second = blog.submit_draft(conn, site, b, title="Page Speed Tips for Local Shops Today", **kw)
    assert any("too similar" in x for x in second["quality"]["blocking"])


def test_blog_mcp_tools(tmp_path, monkeypatch, transport):
    from scc import mcp_server

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("scc.launch.Crawler", lambda url, **kw: Crawler(url, transport=transport, **{**kw, "delay": 0}))

    def call(tool, /, **a):
        r = asyncio.run(mcp_server.server.call_tool(tool, a))
        return json.loads(r.content[0].text)

    call("add_site", name="demo", url=BASE)
    call("crawl_site", name="demo", max_pages=50)
    topics = call("blog_topics", name="demo")
    assert topics["topics"] == [] and len(topics["notes"]) == 2
    brief = call("create_brief", name="demo", topic="Website speed for small businesses")
    call("save_brief_plan", brief_id=brief["id"], outline=["Why", "How"], questions=["What is fast?"],
         angle="practical", sources=["https://web.dev/"])
    out = call("submit_draft", brief_id=brief["id"], title="Website Speed for Small Businesses: A Guide",
               description="Why page speed matters for small business websites and the simple fixes that make "
                           "the biggest difference.", body_markdown=body())
    assert out["quality"]["passed"] and out["proposal_id"]
    assert call("list_briefs", name="demo")["briefs"][0]["status"] == "drafted"
    assert call("list_proposals", name="demo")["proposals"][0]["kind"] == "new_post"


def test_padding_is_blocked(conn, site):
    """Regression: a body that repeats the same paragraph must not pass (it scored 100 before)."""
    b = blog.get_brief(conn, blog.create_brief(conn, site, "Choosing a web designer", intent="informational"))
    para = ("Write down the pages you need, who will update them, and what a visitor should do on each page. "
            "A clear list makes quotes comparable and keeps the project from drifting. ")
    padded = "\n\n".join(f"## Part {i}\n\n" + para * 12 for i in range(6)) + \
        "\n\nSee [about](/about/) and [home](/). [Guide](https://developers.google.com/search/docs)."
    q = blog.quality_gate(conn, site, b, title="How to Choose a Web Designer: A Checklist",
                          description="A practical checklist for picking a web designer and comparing quotes "
                                      "fairly before you sign anything.", slug="choose-web-designer", body=padded,
                          faq=[], sources=[])
    assert not q["passed"] and any("repeated" in x for x in q["blocking"])
