"""Launch Mode: preview crawls under the future domain, the launch checklist, the discovery ladder."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest

from scc import checks, jobs, launch, sites
from scc.config import utcnow
from scc.crawler import Crawler
from scc.store import save_crawl

FUTURE = "https://agency.example"
PREVIEW = "http://localhost:4321"


def html(title: str, body: str, head: str = "") -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">{head}</head>'
            f"<body>{body}</body></html>")


def preview_handler(staging: bool, seen: list[str] | None = None):
    """A local build. staging=True: the leftovers a launch must catch."""
    noindex = '<meta name="robots" content="noindex, nofollow">' if staging else ""
    abs_contact = f"{PREVIEW}/contact" if staging else "/contact"
    about_canon = f"{PREVIEW}/about" if staging else f"{FUTURE}/about"
    sm_host = PREVIEW if staging else FUTURE
    pages = {
        "/": html("Agency: websites for small businesses", f"""
            <h1>We build websites</h1><a href="/about">About</a><a href="{abs_contact}">Contact</a>
            <a href="/services">Services</a><a href="/old">Old</a>""",
                  noindex + f'<link rel="canonical" href="{FUTURE}/">'
                  '<meta name="description" content="A small web design agency building fast websites.">'),
        "/about": html("About the agency team", "<h1>About</h1><a href='/'>Home</a>",
                       noindex + f'<link rel="canonical" href="{about_canon}">'),
        "/contact": html("Contact the agency", "<h1>Contact</h1><a href='/'>Home</a>",
                         noindex + f'<link rel="canonical" href="{FUTURE}/contact">'),
        "/services": html("Web design services", "<h1>Services</h1><a href='/'>Home</a>",
                          noindex + f'<link rel="canonical" href="{FUTURE}/services">'),
        "/new": html("New page here", "<h1>New</h1><a href='/'>Home</a>",
                     noindex + f'<link rel="canonical" href="{FUTURE}/new">'),
    }
    robots = ("User-agent: *\nDisallow: /\n" if staging else "User-agent: *\nAllow: /\n") + f"Sitemap: {sm_host}/sitemap.xml\n"
    sitemap = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               + "".join(f"<url><loc>{sm_host}{p}</loc></url>" for p in ("/", "/about", "/contact", "/services"))
               + "</urlset>")

    def handler(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(req.url))
        assert req.url.host == "localhost", f"a preview crawl must never reach {req.url}"
        path = req.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text=robots)
        if path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap, headers={"content-type": "application/xml"})
        if path == "/old":  # dev servers redirect to their own absolute address
            return httpx.Response(301, headers={"location": f"{PREVIEW}/new"})
        if path in pages:
            return httpx.Response(200, text=pages[path], headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(404, text="nope", headers={"content-type": "text/html"})
    return handler


@pytest.fixture
def started(conn):
    res = launch.start(conn, "agency.example", "localhost:4321", check=False)
    return sites.get_site(conn, res["site"])


def run(conn, site, handler) -> int:
    t = httpx.MockTransport(handler)
    result = asyncio.run(launch.make_crawler(site, transport=t, delay=0).run())
    cid = save_crawl(conn, site["id"], result, started_at=utcnow(), max_pages=100)
    checks.run_audit(conn, site["id"], cid)
    return cid


def test_preview_crawl_stores_future_urls(started):
    seen: list[str] = []
    t = httpx.MockTransport(preview_handler(staging=True, seen=seen))
    result = asyncio.run(Crawler(FUTURE, preview_url=PREVIEW, transport=t, delay=0).run())
    assert set(result.pages) >= {f"{FUTURE}/", f"{FUTURE}/about", f"{FUTURE}/services", f"{FUTURE}/old", f"{FUTURE}/new"}
    assert all(u.startswith(FUTURE) or u.startswith(PREVIEW) for u in result.pages)
    # The redirect to the preview's own address was mapped back to the future domain.
    assert result.pages[f"{FUTURE}/old"].final_url == f"{FUTURE}/new"
    # robots.txt says Disallow: / (staging) but the owner's own build is still read.
    assert result.robots_blocked == []
    assert result.site_facts["preview"] == f"{PREVIEW}/"
    assert result.site_facts["host_variants"] == {}
    assert all(u.startswith(PREVIEW) for u in seen)


def test_start_validates_addresses(conn):
    with pytest.raises(launch.LaunchError, match="development address"):
        launch.start(conn, "localhost:3000", PREVIEW, check=False)
    with pytest.raises(launch.LaunchError, match="same"):
        launch.start(conn, "agency.example", "https://agency.example", check=False)
    with pytest.raises(launch.LaunchError, match="root"):
        launch.start(conn, "agency.example", "http://localhost:4321/about", check=False)
    res = launch.start(conn, "https://www.agency.example/some/page", PREVIEW, check=False)
    assert res["base_url"] == "https://www.agency.example/" and res["new"]
    again = launch.start(conn, "www.agency.example", "http://127.0.0.1:8080", check=False)
    assert not again["new"] and again["site"] == res["site"]
    site = sites.get_site(conn, res["site"])
    assert launch.preview_for(site) == "http://127.0.0.1:8080/"


def test_checklist_catches_staging_leftovers_then_passes(conn, started):
    site = started
    cl = launch.checklist(conn, site)
    assert cl["crawl"] is None and not cl["ready"]

    run(conn, site, preview_handler(staging=True))
    cl = launch.checklist(conn, site)
    by = {i["key"]: i for i in cl["items"]}
    assert by["home"]["state"] == "pass"
    assert by["robots"]["state"] == "fail"
    assert by["home_index"]["state"] == "fail"
    assert by["noindex"]["state"] == "fail" and by["noindex"]["count"] >= 4
    assert by["dev"]["state"] == "fail"
    leaks = {json.loads(r["detail"])["found_in"][0] for r in conn.execute(
        "SELECT detail FROM issues WHERE code = 'dev_address' AND resolved_at IS NULL")}
    assert {"link", "canonical", "sitemap", "robots.txt"} <= leaks
    assert by["https"]["state"] == "pass"
    assert by["gsc"]["state"] == "later" and by["live"]["state"] == "later"
    assert not cl["ready"] and cl["blockers_open"] >= 4
    assert cl["crawl"]["from_preview"] == f"{PREVIEW}/"

    run(conn, site, preview_handler(staging=False))
    cl = launch.checklist(conn, site)
    failing = [i["key"] for i in cl["items"] if i["group"] == "blocker" and i["state"] != "pass"]
    assert failing == [] and cl["ready"]


def test_preview_not_running(conn, started, monkeypatch):
    def down(req):
        raise httpx.ConnectError("refused", request=req)
    probe = launch.check_preview(PREVIEW, transport=httpx.MockTransport(down))
    assert not probe["ok"] and "npm run dev" in probe["error"]

    monkeypatch.setattr(launch, "check_preview", lambda url, **kw: {"ok": False, "error": "Nothing answers."})
    with pytest.raises(launch.LaunchError):
        launch.ensure_preview_running(started)
    # The nightly run skips the crawl quietly instead of recording a wall of errors.
    summary = jobs.nightly(conn, gsc_pull=False, speed_tests=False, log=lambda *a: None)
    assert "Nothing answers" in summary["sites"][started["name"]]["crawl_skipped"]
    assert checks.latest_crawl(conn, started["id"]) is None


def test_went_live_and_discovery_ladder(conn, started):
    site = started
    run(conn, site, preview_handler(staging=False))
    with pytest.raises(launch.LaunchError):
        launch.went_live(conn, site["name"], (date.today() + timedelta(days=2)).isoformat())
    launched = (date.today() - timedelta(days=30)).isoformat()
    launch.went_live(conn, site["name"], launched)
    site = sites.get_site(conn, site["name"])
    assert launch.preview_for(site) is None  # crawls use the real domain now

    def live(req: httpx.Request) -> httpx.Response:  # the real domain, same pages
        if req.url.host != "agency.example" or req.url.scheme != "https":
            return httpx.Response(301, headers={"location": f"{FUTURE}{req.url.path}"})
        req = httpx.Request(req.method, str(req.url).replace(FUTURE, PREVIEW))
        return preview_handler(staging=False)(req)
    t = httpx.MockTransport(live)
    result = asyncio.run(launch.make_crawler(site, transport=t, delay=0).run())
    assert "preview" not in result.site_facts
    save_crawl(conn, site["id"], result, started_at=utcnow(), max_pages=100)

    def day(n: int) -> str:
        return (date.fromisoformat(launched) + timedelta(days=n)).isoformat()
    rows = [  # (date, page, query, clicks, impressions, position)
        (day(3), f"{FUTURE}/", "", 0, 4, 48.0), (day(3), f"{FUTURE}/", "agency", 0, 4, 48.0),
        (day(9), f"{FUTURE}/", "", 0, 30, 22.0), (day(9), f"{FUTURE}/", "web agency", 0, 30, 22.0),
        (day(20), f"{FUTURE}/", "", 2, 80, 8.5), (day(20), f"{FUTURE}/", "small agency", 2, 80, 8.5),
        (day(12), f"{FUTURE}/services", "", 0, 60, 25.0), (day(12), f"{FUTURE}/services", "web design", 0, 60, 25.0),
        (day(-5), f"{FUTURE}/about", "", 9, 9, 1.0),  # before launch: ignored
    ]
    conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                     [(site["id"], d, p, q, c, i, pos) for d, p, q, c, i, pos in rows])
    conn.commit()

    lad = launch.ladder(conn, site)
    assert lad["started"] and lad["day"] == 30 and not lad["done"]
    counts = {r["key"]: r["pages"] for r in lad["rungs"]}
    assert counts == {"live": 5, "seen": 2, "top30": 2, "top10": 1, "click": 1}
    home = next(p for p in lad["pages"] if p["url"] == f"{FUTURE}/")
    assert home["step"] == "click" and home["rungs"]["seen"] == day(3) and home["rungs"]["top10"] == day(20)
    assert home["impressions"] == 114 and home["clicks"] == 2 and home["best_position"] == 8.5
    assert lad["pages"][0]["url"] == f"{FUTURE}/"  # furthest climbed first
    assert [(m["rung"], m["day"]) for m in lad["milestones"]] == [("seen", 3), ("top30", 9), ("top10", 20), ("click", 20)]
    services = next(p for p in lad["pages"] if p["url"] == f"{FUTURE}/services")
    assert services["hint"] and "pages 2-3" in services["hint"]

    cl = launch.checklist(conn, site)
    by = {i["key"]: i for i in cl["items"]}
    assert by["live"]["state"] == "pass" and by["gsc_data"]["state"] == "pass" and by["gsc"]["state"] == "todo"


def test_dev_address_check_on_a_live_site(conn, transport):
    """Not only for launches: a live page linking to localhost is broken for every visitor."""
    from scc.crawler import crawl as do_crawl
    from tests.conftest import BASE, PAGES

    PAGES["/about"] = PAGES["/about"].replace("</body>", '<a href="http://localhost:3000/pricing">Pricing</a></body>')
    try:
        sid = sites.add_site(conn, "demo", BASE, "custom")
        result = do_crawl(BASE, transport=transport, delay=0)
        cid = save_crawl(conn, sid, result, started_at=utcnow(), max_pages=100)
        checks.run_audit(conn, sid, cid)
    finally:
        PAGES["/about"] = PAGES["/about"].replace('<a href="http://localhost:3000/pricing">Pricing</a>', "")
    hits = conn.execute("SELECT subject, detail FROM issues WHERE code = 'dev_address'").fetchall()
    assert [h["subject"] for h in hits] == ["localhost"]
    assert json.loads(hits[0]["detail"])["examples"] == ["http://localhost:3000/pricing"]


def test_stop_leaves_launch_mode(conn, started):
    launch.stop(conn, started["name"])
    site = sites.get_site(conn, started["name"])
    assert launch.state(site) == {} and launch.preview_for(site) is None
    assert launch.overview(conn, site["name"])["mode"] == "off"


def test_launch_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from scc import api

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>SCC</title>", encoding="utf-8")
    t = httpx.MockTransport(preview_handler(staging=True))
    monkeypatch.setattr("scc.launch.Crawler", lambda url, **kw: Crawler(url, transport=t, **{**kw, "delay": 0}))
    monkeypatch.setattr(launch, "check_preview", lambda url, **kw: {"ok": True, "url": url, "status": 200, "error": None})
    c = TestClient(api.create_app("tok", ui_dir=ui, actor="tester"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "tok"

    r = c.post("/api/launch/start", json={"address": "localhost", "preview_url": PREVIEW})
    assert r.status_code == 422 and "development address" in r.json()["detail"]
    r = c.post("/api/launch/start", json={"address": "agency.example", "preview_url": PREVIEW})
    assert r.status_code == 200, r.text
    name = r.json()["site"]
    ov = c.get(f"/api/sites/{name}/launch").json()
    assert ov["mode"] == "preview" and ov["checklist"]["crawl"] is None and ov["preview"]["ok"]

    r = c.post(f"/api/sites/{name}/crawl", json={"max_pages": 50})
    assert r.status_code == 200, r.text
    ov = c.get(f"/api/sites/{name}/launch").json()
    assert not ov["checklist"]["ready"] and ov["checklist"]["blockers_open"] >= 4

    monkeypatch.setattr(launch, "check_preview", lambda url, **kw: {"ok": False, "url": url, "status": None, "error": "Nothing answers."})
    r = c.post(f"/api/sites/{name}/crawl", json={"max_pages": 50})
    assert r.status_code == 409 and "Nothing answers" in r.json()["detail"]

    assert c.post(f"/api/sites/{name}/launch/live", json={"date": "2999-01-01"}).status_code == 422
    ov = c.post(f"/api/sites/{name}/launch/live", json={}).json()
    assert ov["mode"] == "live" and ov["ladder"]["started"] and ov["ladder"]["day"] == 0
    assert c.post(f"/api/sites/{name}/launch/stop").json()["mode"] == "off"
