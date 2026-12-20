"""Checks and numbers from the 'rank in AI search and convert' playbook: calls to action, social proof,
comparison tables, methodology, author profiles, cannibalization, what a better ranking is worth, and
the page checklist in blog briefs."""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

import httpx

from scc import blog, checks, keywords, sites
from scc.crawler import Crawler, parse_html
from scc.store import save_crawl

SITE = "https://shop.test"
WORDS = " ".join(["Choosing software is easier when you know what matters for a small team."] * 60)  # ~780 words


def doc(title: str, body: str) -> str:
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{title}</title></head><body>"
            f"<header><nav><a href='/'>Home</a><a href='/contact'>Contact us</a><a href='/services/web-design'>Services</a>"
            f"<a href='/blog/best-crm-tools'>Blog</a><a href='/blog/guide'>Guide</a><a href='/blog/good'>Good</a></nav></header>"
            f"<main>{body}</main><footer><a href='/contact'>Get a quote</a></footer></body></html>")


PAGES = {
    "/": doc("Shop studio", "<h1>We build websites</h1><p>" + WORDS[:400] + "</p>"),  # CTAs only in menu/footer
    "/services/web-design": doc("Web design service", "<h1>Web design</h1><p>" + WORDS[:600] + "</p>"
                                "<a class='btn' href='/contact'>Get a free quote</a>"),
    "/blog/best-crm-tools": doc("Best CRM tools for small business",
                                "<h1>Best CRM tools for small business</h1><p class='byline'>By <span class='author'>Sam</span></p>"
                                "<p>" + WORDS + "</p><p>Rated 4.8/5 by our clients.</p>"),
    "/blog/guide": doc("A guide to website care", "<h1>A guide to website care</h1><p>" + WORDS + " " + WORDS + "</p>"),
    "/blog/good": doc("Best CRM tools compared", "<h1>Best CRM tools compared</h1>"
                      "<p>By <a rel='author' href='/team/sam'>Sam</a></p><h2>How we tested</h2><p>" + WORDS + "</p>"
                      "<table><tr><th>Tool</th><th>Price</th></tr><tr><td>A</td><td>$10</td></tr></table>"
                      "<blockquote>What our clients say: great.</blockquote><a href='/contact'>Book a call</a>"),
    "/contact": doc("Contact", "<h1>Contact</h1><form action='/send' method='post'><input name='email'></form>"),
}


def handler(req: httpx.Request) -> httpx.Response:
    p = req.url.path
    if p == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")
    html = PAGES.get(p)
    if html is None:
        return httpx.Response(404, text="no", headers={"content-type": "text/html"})
    return httpx.Response(200, text=html, headers={"content-type": "text/html"})


def test_page_facts():
    f = parse_html(PAGES["/"], f"{SITE}/", "shop.test")["facts"]
    assert f["ctas"] == 0  # menu and footer links are not calls to action in the page
    f = parse_html(PAGES["/services/web-design"], f"{SITE}/services/web-design", "shop.test")["facts"]
    assert f["ctas"] == 1 and not f["social_proof"] and not f["comparison_page"]
    f = parse_html(PAGES["/blog/good"], f"{SITE}/blog/good", "shop.test")["facts"]
    assert f["comparison_page"] and f["methodology"] and f["social_proof"] and f["author_profile"] and f["ctas"] == 1
    f = parse_html(PAGES["/contact"], f"{SITE}/contact", "shop.test")["facts"]
    assert f["ctas"] == 1  # the contact form


def test_checks(conn):
    sid = sites.add_site(conn, "shop", SITE, "custom")
    result = asyncio.run(Crawler(SITE, delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    found = {(r["code"], r["url"]) for r in conn.execute(
        "SELECT i.code, p.url FROM issues i LEFT JOIN pages p ON p.id = i.page_id WHERE i.site_id = ?", (sid,))}

    def has(code, path):
        return (code, f"{SITE}{path}") in found

    assert has("no_cta", "/") and not has("no_cta", "/services/web-design")
    assert has("no_social_proof", "/") and has("no_social_proof", "/services/web-design")
    assert has("comparison_no_table", "/blog/best-crm-tools") and has("no_methodology", "/blog/best-crm-tools")
    assert has("author_no_profile", "/blog/best-crm-tools")
    assert has("few_ctas", "/blog/guide")
    good = {c for c, u in found if u == f"{SITE}/blog/good"}
    assert not good & {"comparison_no_table", "no_methodology", "author_no_profile", "no_cta", "few_ctas"}
    assert checks.CATALOG["no_cta"].discipline == "conversion"


def gsc_rows(conn, sid, rows):
    end = date(2026, 11, 9)
    with conn:
        for d in range(28):
            day = (end - timedelta(days=d)).isoformat()
            for q, page, clicks, impr, pos in rows:
                conn.execute("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (sid, day, page, q, clicks, impr, clicks / impr if impr else 0, pos))


def test_cannibalization_and_value(conn):
    sid = sites.add_site(conn, "shop", SITE, "custom")
    gsc_rows(conn, sid, [
        ("crm for small business", f"{SITE}/blog/best-crm-tools", 1, 10, 8.0),
        ("crm for small business", f"{SITE}/blog/good", 0, 6, 14.0),
        ("crm for small business", f"{SITE}/", 0, 0, 40.0),        # never shown: not competing
        ("web design agency", f"{SITE}/services/web-design", 0, 20, 12.0),
        ("web design agency", f"{SITE}/blog/guide", 0, 1, 30.0),    # under 10% share: not competing
        ("shop studio", f"{SITE}/", 3, 4, 1.0),                      # brand, already #1
    ])
    can = keywords.cannibalization(conn, sid)
    assert [c["query"] for c in can] == ["crm for small business"]
    assert can[0]["main"] == f"{SITE}/blog/best-crm-tools" and len(can[0]["pages"]) == 2

    opp = keywords.opportunities(conn, sid)
    by_q = {s["query"]: s for s in opp["searches"]}
    assert "shop studio" not in by_q  # already above the target
    web = by_q["web design agency"]  # 21 impressions/day * 28 days -> 630/month; 10% at #3 = 63
    assert web["impressions_month"] == 630 and web["clicks_at_target"] == 63.0 and "extra_value" not in web
    opp = keywords.opportunities(conn, sid, conversion_rate=0.02, customer_value=500)
    web = next(s for s in opp["searches"] if s["query"] == "web design agency")
    assert web["extra_value"] == round(web["extra_clicks"] * 0.02 * 500, 2) and opp["total_extra_value"] > 0


def test_brief_checklist_and_gate(conn):
    sid = sites.add_site(conn, "shop", SITE, "custom")
    site = sites.get_site(conn, "shop")
    bid = blog.create_brief(conn, site, "best crm tools for small business", intent="commercial")
    b = blog.get_brief(conn, bid)
    text = " ".join(b["brief"]["page_checklist"])
    assert "Comparison table" in text and "Methodology" in text and "Key takeaways" in text and "FAQ" in text
    info = blog.create_brief(conn, site, "how to back up a website", intent="informational")
    assert "Comparison table" not in " ".join(blog.get_brief(conn, info)["brief"]["page_checklist"])

    body = "Intro.\n\n## Options\n\n" + WORDS + "\n\n## More\n\n" + WORDS
    q = blog.quality_gate(conn, site, b, title="Best CRM tools for small business in 2026", description="x" * 120,
                          slug="best-crm-tools", body=body, faq=[], sources=[])
    w = " | ".join(q["warnings"])
    for part in ("Key takeaways", "comparison table", "methodology", "FAQ", "first-hand", "call to action"):
        assert part.lower() in w.lower(), part
    good = ("Intro.\n\n## Key takeaways\n\n- one\n- two\n\n## How we tested\n\nWe tested each tool for a month.\n\n"
            "| Tool | Price |\n|---|---|\n| A | $10 |\n\n## Options\n\n" + WORDS + "\n\nBook a call with us.")
    q = blog.quality_gate(conn, site, b, title="Best CRM tools for small business in 2026", description="x" * 120,
                          slug="best-crm-tools", body=good, faq=[{"q": f"q{i}?", "a": "a"} for i in range(5)], sources=[])
    w = " | ".join(q["warnings"]).lower()
    assert not any(p in w for p in ("key takeaways", "comparison table", "methodology", "faq item", "first-hand", "call to action"))


def test_competing_pages_signals(conn):
    from datetime import date, timedelta

    sid = sites.add_site(conn, "shop", SITE, "custom")
    end = date(2026, 11, 1)
    rows = []
    for k in range(28):
        d = (end - timedelta(days=k)).isoformat()
        # Google swaps between two real pages every other day: a strong signal.
        a, b = (12, 3) if k % 2 else (3, 12)
        rows += [(sid, d, f"{SITE}/pricing", "website prices", 0, a, 0.0, 9.0),
                 (sid, d, f"{SITE}/blog/prices", "website prices", 0, b, 0.0, 11.0)]
        # The same page under two addresses (trailing slash): a canonical problem, not content.
        rows += [(sid, d, f"{SITE}/about", "about the studio", 0, 5, 0.0, 6.0),
                 (sid, d, f"{SITE}/about/", "about the studio", 0, 5, 0.0, 6.0)]
        # Two pages far down: low priority.
        rows += [(sid, d, f"{SITE}/x", "obscure topic", 0, 5, 0.0, 45.0),
                 (sid, d, f"{SITE}/y", "obscure topic", 0, 5, 0.0, 48.0)]
    conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    can = {c["query"]: c for c in keywords.cannibalization(conn, sid)}
    prices = can["website prices"]
    assert prices["swaps"] >= 20 and prices["signal"] == "strong" and prices["act"] and prices["kind"] == "pages"
    about = can["about the studio"]
    assert about["kind"] == "url_variants" and "canonical" in about["advice"]
    obscure = can["obscure topic"]
    assert not obscure["act"] and "Low priority" in obscure["advice"]
    assert list(can)[-1] == "obscure topic"  # sorted last
