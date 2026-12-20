"""Prospect Snapshot: check a prospect's site, pick three fixes, draft honest emails, keep a pipeline."""

from __future__ import annotations

import httpx
import pytest

from scc import prospect, sites

SITE = "https://bakery.example"
HOME = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Rosie's Bakery</title>
<meta name="description" content="Fresh bread and cakes in Leeds, baked every morning.">
<script async src="https://www.googletagmanager.com/gtag/js?id=G-XYZ123"></script></head>
<body><header><nav><a href="/">Home</a><a href="/about">About</a><a href="/contact">Contact</a></nav></header>
<main><h1>Fresh bread every morning</h1><p>We bake sourdough, rolls and birthday cakes in Leeds.</p>
<p><a href="/cakes">Our cakes</a> <a href="/old-menu">Old menu</a></p></main>
<footer>&copy; 2019 Rosie's Bakery</footer></body></html>"""
PAGES = {
    "/": HOME,
    "/about": "<!doctype html><html lang='en'><head><title>About Rosie's Bakery</title><meta name='viewport' content='width=device-width'></head><body><h1>About</h1><p>Family bakery since 1998.</p></body></html>",
    "/contact": "<!doctype html><html lang='en'><head><title>Contact Rosie's Bakery</title></head><body><h1>Contact</h1><p>Visit us.</p></body></html>",
    "/cakes": "<!doctype html><html lang='en'><head><title>Cakes</title></head><body><h1>Cakes</h1><p>Lemon, chocolate.</p></body></html>",
    "/private/staff": "<html><body>should never be fetched</body></html>",
}
fetched: list[str] = []


def handler(req: httpx.Request) -> httpx.Response:
    fetched.append(req.url.path)
    if req.url.scheme == "http" or req.url.host.startswith("www."):
        return httpx.Response(301, headers={"location": f"{SITE}{req.url.path}"})
    if req.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
    if req.url.path in PAGES:
        body = PAGES[req.url.path]
        if req.url.path == "/":
            body = body.replace("<p><a", "<p><a href='/private/staff'>staff</a> <a")
        return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"})
    return httpx.Response(404, text="nope", headers={"content-type": "text/html"})


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    fetched.clear()


def snap(**kw):
    return prospect.check("bakery.example", name="Rosie Smith", city="Leeds", speed_test=False,
                          transport=httpx.MockTransport(handler), delay=0, **kw)


def test_snapshot_sections_fixes_and_honesty(conn):
    s = snap()
    assert "/private/staff" not in fetched  # robots.txt is obeyed for other people's sites
    assert s["domain"] == "bakery.example" and s["pages_checked"] >= 4
    codes = [t["code"] for t in s["top"]]
    assert len(s["top"]) == 3 and codes[0] == "missing_viewport"  # high impact, small effort first
    assert "no_cta" in codes or any(t["code"] == "no_cta" for t in s["more"])
    sec = {x["key"]: x for x in s["sections"]}
    assert sec["basics"]["status"] == "critical"
    assert sec["tracking"]["status"] == "ok" and "Google Analytics 4" in sec["tracking"]["note"]
    assert sec["speed"]["status"] == "unverified"  # not tested is never reported as bad
    assert any("Google Business Profile" in x for x in s["not_checked"])
    for t in s["top"] + s["more"]:
        assert t["check"] and "{" not in t["check"] and "{" not in t["title"]
    sm = next(t for t in s["top"] + s["more"] if t["code"] == "sitemap_missing")
    assert sm["check"] == "Open https://bakery.example/sitemap.xml."  # a full address the prospect can click
    assert sites.list_sites(conn) == []  # nothing leaks into the owner's own sites


def test_emails_follow_the_rules():
    prospect.set_agency(name="Northwind Studio", sender="Sam", email="sam@northwind.example", address="1 High St, Leeds")
    s = snap()
    first = s["emails"]["first"]
    assert first["words"] <= 120 and "bakery.example" in first["body"] and "http" not in first["body"]
    assert first["body"].startswith("Hi Rosie,") and "reply “no”" in first["body"]
    assert s["emails"]["checks"] == []
    follow = s["emails"]["follow_up"]["body"]
    assert "1. " in follow and "How to check" in follow and "1 High St" in follow
    assert "CAN-SPAM" in s["emails"]["legal"]  # .example is not an EU/UK domain


def test_services_filter_and_uk_note():
    prospect.set_agency(services=["seo"])
    s = snap()
    assert all(t["service"] == "seo" for t in s["top"] + s["more"])
    assert not any(x["key"] == "tracking" for x in s["sections"])
    with pytest.raises(prospect.ProspectError):
        prospect.set_agency(services=["magic"])
    s["domain"] = "bakery.co.uk"
    assert "sole traders" in prospect.emails(s)["legal"]


def test_pipeline_and_report(conn):
    s = snap()
    saved = prospect.save(conn, s, pdf=False)
    html = open(saved["report_path"], encoding="utf-8").read()
    assert "bakery.example" in html and "Could not check" in html and "<script" not in html
    assert prospect.list_(conn)[0]["status"] == "new"
    prospect.set_status(conn, saved["id"], "emailed", "sent 13 Nov")
    got = prospect.get(conn, saved["id"])
    assert got["status"] == "emailed" and got["notes"] == "sent 13 Nov" and got["top"]
    with pytest.raises(prospect.ProspectError):
        prospect.set_status(conn, saved["id"], "spammed")


def test_bad_address():
    with pytest.raises(prospect.ProspectError):
        prospect.check("not a site", speed_test=False)
