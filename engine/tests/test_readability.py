"""Reading grade of key pages (homepage, services, pricing): a visitor-clarity check, not a ranking factor."""

from __future__ import annotations

import asyncio

import httpx

from scc import audit_report, checks, content, sites
from scc.crawler import Crawler, parse_html
from scc.store import save_crawl

BASE = "https://roofer.example"
PLAIN = "<p>We fix roofs in Leeds. Call us and we come the same day. You get a fixed price before we start work.</p>"
DENSE = ("<p>Our comprehensive multidisciplinary roofing methodology facilitates sustainable structural optimisation "
         "across heterogeneous residential environments, leveraging proprietary diagnostic frameworks and "
         "evidence-based implementation strategies for exceptional longevity.</p>")


def test_syllables_and_grade():
    assert [content._syllables(w) for w in ("estimates", "engagement", "started", "table", "places", "implementation")] \
        == [3, 3, 2, 2, 2, 5]
    assert content.reading_grade([PLAIN[3:-4]] * 10)["grade"] < 5
    assert content.reading_grade([DENSE[3:-4]] * 8)["grade"] > 20
    assert content.reading_grade(["Too little text to judge."]) is None
    # a heading or list item without a full stop ends its own sentence instead of running into the next one
    g = content.reading_grade(["Roof repair", "Gutter cleaning"] * 40 + [PLAIN[3:-4]] * 5)
    assert g["words_per_sentence"] < 6


def test_reading_grade_is_only_for_english():
    assert parse_html(f"<html lang='en'><body>{PLAIN * 10}</body></html>", BASE + "/", "x")["facts"]["reading"]
    assert parse_html(f"<html lang='de'><body>{PLAIN * 10}</body></html>", BASE + "/", "x")["facts"]["reading"] is None


def test_hard_to_read_key_pages(conn):
    pages = {"/": PLAIN * 10, "/services": DENSE * 8, "/blog/history-of-slate": DENSE * 8}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path in pages:
            body = pages[req.url.path] + '<a href="/services">Services</a> <a href="/blog/history-of-slate">Blog</a>'
            return httpx.Response(200, html=f"<html lang='en'><head><title>Roofer</title></head><body>{body}</body></html>")
        return httpx.Response(404, text="no")

    sid = sites.add_site(conn, "roofer", BASE + "/", "custom")
    result = asyncio.run(Crawler(BASE + "/", delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    hard = {i["url"].removeprefix(BASE): i for i in checks.open_issues(conn, sid) if i["code"] == "hard_to_read"}
    assert set(hard) == {"/services"}  # plain homepage passes; blog posts are not judged
    assert audit_report._detail_text("hard_to_read", {"grade": 13.4, "words_per_sentence": 24.0, "words": 640}) == \
        "reading grade 13 (sentences average 24.0 words, over 640 words of text)"
