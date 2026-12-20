"""Changes between two crawls: surprises are flagged, approved changes are marked expected."""

from __future__ import annotations

import asyncio
import time

import httpx

from scc import checks, drift, proposals as P, sites
from scc.config import utcnow
from scc.crawler import Crawler
from scc.store import save_crawl

from . import conftest
from .conftest import BASE


def crawl(conn, sid, transport):
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    cid = save_crawl(conn, sid, result, started_at=utcnow(), max_pages=100)
    checks.run_audit(conn, sid, cid)
    return cid


def test_changes_between_crawls(conn, transport, monkeypatch):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    site = sites.get_site(conn, "demo")
    first = crawl(conn, sid, transport)
    assert "Needs two crawls" in drift.compare(conn, site)["note"]

    # Between the crawls: the owner approves a new title for /new through the tool; someone else adds noindex to
    # /about (a plugin setting), and /orphan disappears from the site and the sitemap.
    pid = P.create(conn, site, f"{BASE}/new", "title", "A much better new page title", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    time.sleep(1.1)  # timestamps have second resolution
    with conn:
        conn.execute("UPDATE proposals SET status = 'published', published_at = ?, updated_at = ? WHERE id = ?",
                     (utcnow(), utcnow(), pid))
    pages = dict(conftest.PAGES)
    pages["/about"] = pages["/about"].replace("<head>", '<head><meta name="robots" content="noindex">')
    pages["/new"] = pages["/new"].replace("<title>New</title>", "<title>A much better new page title</title>")
    del pages["/orphan"]
    sitemap = conftest.SITEMAP.replace(f"<url><loc>{BASE}/orphan</loc></url>", "")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap, headers={"content-type": "application/xml"})
        if req.url.path in conftest.PAGES and req.url.path not in pages:
            return httpx.Response(404, text="gone", headers={"content-type": "text/html"})
        if req.url.path in pages and req.url.scheme == "https" and not req.url.host.startswith("www."):
            return httpx.Response(200, text=pages[req.url.path], headers={"content-type": "text/html; charset=utf-8"})
        return conftest.handler(req)

    time.sleep(1.1)
    second = crawl(conn, sid, httpx.MockTransport(handler))
    out = drift.compare(conn, site)
    assert out["before"]["id"] == first and out["after"]["id"] == second
    by = {p["url"]: p for p in out["pages"]}

    about = by[f"{BASE}/about"]
    assert about["level"] == "red"
    robots = next(c for c in about["changes"] if c["field"] == "robots")
    assert robots["level"] == "red" and not robots["expected"] and "noindex" in robots["why"]

    new = by[f"{BASE}/new"]
    title = next(c for c in new["changes"] if c["field"] == "title")
    assert title["expected"] == pid and new["level"] == "expected"

    assert by[f"{BASE}/orphan"]["level"] == "red"
    assert out["counts"]["red"] == 2 and out["pages"][0]["level"] == "red"
    # Unchanged pages are not listed.
    assert f"{BASE}/deep/2" not in by
