"""Old addresses from the Web Archive that now answer 404: found, ranked, matched to a current page, proposed."""

from __future__ import annotations

import asyncio
import json

import httpx

from scc import checks, proposals as P, sites, wayback
from scc.crawler import Crawler
from scc.store import save_crawl

BASE = "https://bakery.example"
LIVE = {"/": "Home", "/cakes/wedding-cakes": "Wedding cakes", "/cakes/birthday-cakes": "Birthday cakes",
        "/contact": "Contact", "/about": "About us"}
REDIRECTS = {"/old-contact": "/contact", "/cakes/kids": "/cakes/gone-too"}


def site_handler(seen_cookies: list | None = None):
    def handler(req: httpx.Request) -> httpx.Response:
        if seen_cookies is not None:
            seen_cookies.append(req.headers.get("cookie"))
        p = req.url.path.rstrip("/") or "/"
        if p in LIVE:
            links = " ".join(f'<a href="{x}">{t}</a>' for x, t in LIVE.items())
            return httpx.Response(200, html=f"<html><head><title>{LIVE[p]}</title></head><body><h1>{LIVE[p]}</h1>{links}</body></html>",
                                  headers={"set-cookie": "lang=fr; Path=/"} if p == "/about" else {})
        if p in REDIRECTS:
            return httpx.Response(301, headers={"location": REDIRECTS[p]})
        return httpx.Response(404, text="not found")
    return handler


ARCHIVE = [["original", "timestamp"],
           ["http://bakery.example:80/wedding-cakes.html", "20120301000000"],     # old static site page: lost
           ["https://bakery.example/cakes/wedding-cakes", "20200101000000"],       # still live (crawled)
           ["https://www.bakery.example/old-contact/", "20150101000000"],          # redirects: fine
           ["https://bakery.example/cakes/kids", "20160101000000"],                # redirects to a 404: lost
           ["https://bakery.example/blog/our-new-oven?utm_source=x", "20170101000000"],  # query string: skipped
           ["https://bakery.example/wp-json/wp/v2/posts", "20180101000000"],      # not a page
           ["https://bakery.example/feed/", "20180101000000"],                     # not a page
           ["https://bakery.example/birthday", "20190101000000"]]                 # lost, close to a current page


def cdx_handler(calls: list):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.params["url"])
        assert req.url.params["matchType"] == "host" and req.url.params["collapse"] == "urlkey"
        if req.url.params["url"].startswith("www.") and calls.count(req.url.params["url"]) == 1:
            return httpx.Response(503, text="busy")  # the archive is busy once: asked again after a pause
        rows = [ARCHIVE[0]] + [r for r in ARCHIVE[1:] if ("www." in r[0]) == req.url.params["url"].startswith("www.")]
        return httpx.Response(200, json=rows)
    return handler


def archive():
    calls, waits = [], []
    with httpx.Client(transport=httpx.MockTransport(cdx_handler(calls))) as c:
        res = wayback.history(BASE + "/", client=c, sleep=waits.append)
    return res, calls, waits


def test_history_reads_both_hosts_and_skips_non_pages():
    res, calls, waits = archive()
    assert calls == ["bakery.example", "www.bakery.example", "www.bakery.example"] and waits == [10]
    assert res["errors"] == []
    assert set(res["paths"]) == {"/wedding-cakes.html", "/cakes/wedding-cakes", "/old-contact", "/cakes/kids", "/birthday"}
    assert res["paths"]["/wedding-cakes.html"] == "20120301"


def test_order_takes_turns_between_sections():
    paths = [f"/ideas/{i}" for i in range(5)] + ["/blog/a", "/about-us", "/services/x"]
    order = wayback._order(paths, {}, {"/ideas/3": 1}, {})
    assert order[0] == "/ideas/3"                     # links from other sites first
    assert order[1] == "/about-us"                     # then the shallowest
    assert set(order[2:5]) == {"/blog/a", "/ideas/0", "/services/x"}  # one from each section in turn


def test_lost_old_addresses(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sid = sites.add_site(conn, "bakery", BASE + "/", "custom")
    result = asyncio.run(Crawler(BASE + "/", delay=0, transport=httpx.MockTransport(site_handler())).run())
    save_crawl(conn, sid, result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    with conn:
        conn.execute("INSERT INTO backlinks (site_id, source_url, target_url, origin, first_seen, last_seen) "
                     "VALUES (?, ?, ?, 'csv', '2026-01-01', '2026-11-01')",
                     (sid, "https://news.example/best-bakeries", f"{BASE}/wedding-cakes.html"))
    site = sites.get_site(conn, "bakery")
    res, _, _ = archive()
    seen: list = []
    with httpx.Client(transport=httpx.MockTransport(site_handler(seen)), follow_redirects=False,
                      cookies=wayback.no_cookies()) as c:
        out = wayback.check(conn, site, archive=res, client=c, sleep=lambda s: None)
    assert out["archived"] == 5 and out["already_crawled"] == 1 and out["checked"] == 4
    assert (out["live"], out["redirected"]) == (0, 1)
    lost = {x["path"]: x for x in out["lost"]}
    assert set(lost) == {"/wedding-cakes.html", "/cakes/kids", "/birthday"}
    assert out["lost"][0]["path"] == "/wedding-cakes.html"           # it still has a link from another site
    assert lost["/wedding-cakes.html"]["linking_sites"] == 1
    assert lost["/wedding-cakes.html"]["target"] == f"{BASE}/cakes/wedding-cakes"
    assert lost["/cakes/kids"]["via_redirect"] == f"{BASE}/cakes/gone-too"  # a redirect to a missing page is lost too
    assert lost["/birthday"]["target"] == f"{BASE}/cakes/birthday-cakes"
    assert all(x["target"] != f"{BASE}/" for x in out["lost"])         # never the homepage
    assert wayback.saved("bakery")["lost"][0]["path"] == "/wedding-cakes.html"

    # the audit reports it once, as a site-level finding (medium: one still has a link from another site)
    checks.run_audit(conn, sid)
    f = [i for i in checks.open_issues(conn, sid) if i["code"] == "old_urls_lost"]
    assert len(f) == 1 and f[0]["severity"] == "medium" and json.loads(f[0]["detail"])["count"] == 3

    # redirects go to the approval queue, with the live-page guard still on
    ids = wayback.propose(conn, site, created_by="test")
    assert ids and all(conn.execute("SELECT kind, status FROM proposals WHERE id = ?", (i,)).fetchone()["kind"] == "redirect"
                       for i in ids)
    try:
        wayback.propose(conn, site, ["/cakes/wedding-cakes"], created_by="test")  # not in the lost list: nothing queued
    except P.ProposalError:
        raise AssertionError("a path that is not lost must simply be ignored") from None


def test_crawler_keeps_no_cookies():
    """Search engines crawl without cookies: one page setting a language cookie must not change the others."""
    seen: list = []
    asyncio.run(Crawler(BASE + "/", delay=0, concurrency=1, transport=httpx.MockTransport(site_handler(seen))).run())
    assert seen and all(c is None for c in seen)
