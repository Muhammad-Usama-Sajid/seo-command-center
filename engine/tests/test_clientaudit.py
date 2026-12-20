"""Client audits (kept apart from the owner's sites) and removing a site safely, even while it is being read."""

from __future__ import annotations

import json

import pytest

from scc import clientaudit, setup, sites

from .conftest import BASE


@pytest.fixture
def offline_detect(monkeypatch):
    """setup.detect opens the site once; here the address is taken as it is."""
    def detect(address, *, taken=None):
        host = address.replace("https://", "").replace("http://", "").strip("/").split("/")[0]
        name = host.split(".")[0]
        while taken and name in taken:
            name += "-2"
        return {"address": address, "base_url": f"https://{host}/", "https": True, "platform": "custom",
                "name": name, "title": None}
    monkeypatch.setattr(setup, "detect", detect)


def test_client_audit_stays_apart_and_writes_the_report(conn, transport, offline_detect, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    sites.add_site(conn, "mine", "https://mine.test/", "custom")
    found = clientaudit.add(conn, "example.test")
    assert found == {"name": "example", "base_url": BASE + "/", "existing": False}
    # not one of the owner's websites: not in the site list (picker, Setup, nightly jobs)
    assert [s["name"] for s in sites.list_sites(conn)] == ["mine"]
    assert {s["name"] for s in sites.list_sites(conn, clients=True)} == {"mine", "example"}

    last = clientaudit.run(conn, "example", pages=20, review="none", pdf=False, speed=0, transport=transport)
    assert last["pages_read"] > 0 and last["findings"] > 0 and "example-website-audit" in last["html_path"]
    listed = clientaudit.list_(conn)
    assert listed[0]["name"] == "example" and listed[0]["last"]["overall"] == last["overall"]

    # the same address again reuses it; an owner's own site is refused
    assert clientaudit.add(conn, "https://example.test")["existing"] is True
    with pytest.raises(clientaudit.ClientAuditError, match="already one of your websites"):
        clientaudit.add(conn, "mine.test")

    clientaudit.delete(conn, "example")
    assert clientaudit.list_(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM crawl_runs").fetchone()[0] == 0


def test_adding_a_client_as_own_site_makes_it_one(conn, offline_detect):
    clientaudit.add(conn, "example.test")
    out = setup.add_site(conn, "example.test")
    assert out["existing"] is True and out["name"] == "example"
    assert [s["name"] for s in sites.list_sites(conn)] == ["example"]
    assert not sites.is_client_audit(sites.get_site(conn, "example"))


def test_deleted_while_reading_saves_nothing(conn, transport, offline_detect, monkeypatch):
    clientaudit.add(conn, "example.test")
    monkeypatch.setattr(sites, "exists", lambda conn, site_id: False)  # deleted during the crawl
    with pytest.raises(clientaudit.ClientAuditError, match="deleted while"):
        clientaudit.run(conn, "example", pages=5, review="none", pdf=False, speed=0, transport=transport)
    assert conn.execute("SELECT COUNT(*) FROM crawl_runs").fetchone()[0] == 0


def test_setup_stops_when_the_site_is_removed_during_its_first_crawl(conn, transport, monkeypatch):
    from scc import launch
    from scc.crawler import Crawler

    sites.add_site(conn, "demo", BASE, "custom")
    monkeypatch.setattr(launch, "make_crawler", lambda site, max_pages: Crawler(BASE, delay=0, transport=transport,
                                                                               max_pages=max_pages))
    monkeypatch.setattr(sites, "exists", lambda conn, site_id: False)
    out = setup.run_auto(conn, "demo", crawl_pages=5, install_task=False)
    assert out[-1]["message"] == "The site was removed, so setup stopped."
    assert conn.execute("SELECT COUNT(*) FROM crawl_runs").fetchone()[0] == 0


def test_client_audit_api(tmp_path, monkeypatch, offline_detect):
    from fastapi.testclient import TestClient

    from scc import api, db

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    started = []
    monkeypatch.setattr(clientaudit, "start", lambda name, **kw: started.append((name, kw)) or True)
    c = TestClient(api.create_app("tok"), base_url="http://127.0.0.1")
    h = {"X-SCC-Token": "tok"}
    r = c.post("/api/client-audits", headers=h, json={"address": "example.test", "pages": 100})
    assert r.json()["name"] == "example" and r.json()["started"] is True
    assert started == [("example", {"pages": 100, "review": "local", "pdf": True, "speed": 3})]
    assert [a["name"] for a in c.get("/api/client-audits", headers=h).json()["audits"]] == ["example"]
    assert c.get("/api/sites", headers=h).json()["sites"] == []          # not in the site picker
    assert c.post("/api/client-audits/nope/run", headers=h, json={}).status_code == 409
    assert c.delete("/api/client-audits/example", headers=h).json()["removed"] == "example"
    c0 = db.connect()
    assert json.loads(json.dumps([dict(r) for r in c0.execute("SELECT name FROM sites")])) == []


def test_bot_firewall_is_named_not_called_down():
    import httpx

    cf = httpx.Response(403, headers={"server": "cloudflare", "cf-mitigated": "challenge", "content-type": "text/html"},
                        text="<title>Challenge - Upwork</title>")
    assert setup.bot_firewall(cf) == "Cloudflare's bot protection"
    assert setup.bot_firewall(httpx.Response(403, headers={"x-datadome": "protected"})) == "DataDome bot protection"
    assert setup.bot_firewall(httpx.Response(404, headers={"cf-mitigated": "challenge"})) is None   # a real 404
    assert setup.bot_firewall(httpx.Response(403, headers={"content-type": "text/html"}, text="Forbidden")) is None


def test_client_audit_tests_speed_of_key_pages(conn, transport, offline_detect, tmp_path, monkeypatch):
    from scc import speed
    from scc.speed import SpeedResult

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "data"))
    tested = []

    def fake(url, device):
        tested.append((url, device))
        return SpeedResult(url=url, device=device, source="lighthouse", scores={"performance": 55}, lab={"lcp_ms": 3100})
    monkeypatch.setattr(speed, "test_url", fake)
    clientaudit.add(conn, "example.test")
    last = clientaudit.run(conn, "example", pages=20, review="none", pdf=False, speed=2, transport=transport)
    assert 1 <= len(tested) <= 2 and tested[0] == (BASE + "/", "mobile") and last["speed_error"] is None
    assert conn.execute("SELECT COUNT(*) FROM speed_tests").fetchone()[0] == len(tested)
    from scc import checks
    assert "speed_not_tested" not in {i["code"] for i in checks.open_issues(conn, sites.get_site(conn, "example")["id"])}


def test_cookie_check_is_read_through_not_reported_as_redirects():
    """A site that sends cookie-less visitors round a sign-in host and back (a large publisher site) is not 'redirecting'."""
    import asyncio

    import httpx

    from scc.crawler import Crawler

    def handler(req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        if host == "idp.shop.test":
            return httpx.Response(302, headers={"location": "https://shop.test" + req.url.params["back"] + "?error=cookies_not_supported",
                                                "set-cookie": "sid=1; Domain=shop.test; Path=/"})
        if "sid=1" not in (req.headers.get("cookie") or ""):
            if "error" in str(req.url):
                return httpx.Response(200, html="<html><head><title>Cookies please</title></head><body>no</body></html>")
            return httpx.Response(303, headers={"location": f"https://idp.shop.test/authorize?back={path}"})
        links = '<a href="/a">A</a> <a href="/b">B</a>'
        return httpx.Response(200, html=f"<html><head><title>Page {path}</title></head><body><h1>{path}</h1>{links}</body></html>")

    res = asyncio.run(Crawler("https://shop.test/", delay=0, transport=httpx.MockTransport(handler)).run())
    home = res.pages["https://shop.test/"]
    assert home.status == 200 and home.final_url == "https://shop.test/" and home.redirect_chain == []
    assert home.title == "Page /" and "https://shop.test/a" in res.pages
    assert res.site_facts["cookie_check"]["pages"] == 3
    assert "idp.shop.test/authorize" in res.site_facts["cookie_check"]["example"]["hops"][1]


def test_plain_https_redirect_is_not_a_cookie_check():
    import httpx

    from scc.crawler import cookie_check

    req = httpx.Request("GET", "http://a.test/x")
    h1 = httpx.Response(301, request=req, headers={"location": "https://a.test/x"})
    h2 = httpx.Response(301, request=httpx.Request("GET", "https://a.test/x"), headers={"location": "https://a.test/x/"})
    final = httpx.Response(200, request=httpx.Request("GET", "https://a.test/x/"))
    final.history = [h1, h2]
    assert cookie_check("http://a.test/x", final) is False
