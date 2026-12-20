from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from scc import api, crawler, db, gsc, setup, sites, vault
from scc.adapters.base import ChangeResult

from .conftest import BASE

CLIENT = {"installed": {"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "s3cret", "project_id": "p",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": ["http://localhost"]}}


@pytest.fixture(autouse=True)
def fake_vault(monkeypatch):
    """Never touch the real Windows Credential Manager or the owner's real folders."""
    store: dict[str, str] = {}
    monkeypatch.setattr(vault, "get", lambda ref: store.get(ref))
    monkeypatch.setattr(vault, "put", lambda ref, value: store.__setitem__(ref, value))
    monkeypatch.setattr(setup, "find_client_files", lambda: [])
    return store


def site_transport():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "shop.example":
            return httpx.Response(301, headers={"location": "https://www.shop.example/"})
        if req.url.host == "www.shop.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text='<html><head><title> Shop  home </title><link href="/wp-content/x.css"></head></html>')
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_detect_and_add(conn, monkeypatch):
    monkeypatch.setattr(setup, "TRANSPORT", site_transport())
    d = setup.detect("shop.example")  # https://shop.example -> www, WordPress markup
    assert d["base_url"] == "https://www.shop.example/" and d["platform"] == "wordpress"
    assert d["name"] == "shop" and d["title"] == "Shop home" and d["https"]
    first = setup.add_site(conn, "https://shop.example/")
    again = setup.add_site(conn, "www.shop.example")
    assert not first["existing"] and again["existing"] and again["name"] == "shop"
    assert sites.get_site(conn, "shop")["kind"] == "wordpress"
    with pytest.raises(setup.SetupError):
        setup.detect("not a site")
    with pytest.raises(setup.SetupError, match="error 404"):
        setup.detect("https://missing.example/")


def test_find_property():
    entries = [{"siteUrl": "https://other.example/", "permissionLevel": "siteOwner"},
               {"siteUrl": "sc-domain:shop.example", "permissionLevel": "siteUnverifiedUser"},
               {"siteUrl": "http://shop.example/", "permissionLevel": "siteFullUser"}]
    assert gsc.find_property(entries, "https://www.shop.example/") == "http://shop.example/"  # variant; unverified skipped
    entries.append({"siteUrl": "sc-domain:shop.example", "permissionLevel": "siteOwner"})
    assert gsc.find_property(entries, "https://www.shop.example/") == "sc-domain:shop.example"
    assert gsc.find_property(entries, "https://nobody.example/") is None


def test_client_file(fake_vault):
    assert setup.import_client(content=json.dumps(CLIENT).encode())["project_id"] == "p"
    assert gsc.client_config() == CLIENT
    with pytest.raises(setup.SetupError, match="Desktop app"):
        setup.import_client(content=json.dumps({"web": CLIENT["installed"]}).encode())
    with pytest.raises(setup.SetupError, match="not JSON"):
        setup.import_client(content=b"<html>")
    with pytest.raises(setup.SetupError):
        setup.import_client(path="C:/Windows/win.ini")  # only client_secret*.json files are read


class FakeResp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data or {}
        self.content = json.dumps(self._data).encode() if data is not None else b""
        self.text = self.content.decode()

    def json(self):
        return self._data


class FakeGoogle:
    """Search Console + Site Verification, as far as setup uses them."""

    def __init__(self, props=None, verify_ok=True):
        self.props, self.verify_ok, self.calls = list(props or []), verify_ok, []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        if url.endswith("/sites"):
            return FakeResp(200, {"siteEntry": self.props})
        return FakeResp(200, {"rows": []})

    def post(self, url, json=None, params=None, **kw):
        self.calls.append(("POST", url, params))
        if url.endswith("/token"):
            return FakeResp(200, {"token": '<meta name="google-site-verification" content="abcDEF123_-xyzXYZ7890abcd" />'
                                  if json["verificationMethod"] == "META" else "google1234.html"})
        if url.endswith("/webResource"):
            return FakeResp(200, {"id": "x"}) if self.verify_ok else FakeResp(400, {"error": "not found"})
        if url.endswith("/searchAnalytics/query"):
            return FakeResp(200, {"rows": []})
        return FakeResp(404)

    def put(self, url, **kw):
        self.calls.append(("PUT", url))
        return FakeResp(204)


def crawl_site(conn, transport, name="demo"):
    from scc import checks
    from scc.store import save_crawl

    sid = sites.add_site(conn, name, BASE, "wordpress")
    result = asyncio.run(crawler.Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    return sid


def test_verification_flow(conn, transport, monkeypatch, fake_vault):
    crawl_site(conn, transport)
    fake_vault[gsc.KEYRING_REF] = json.dumps({"refresh_token": "r", "scopes": gsc.SETUP_SCOPES})
    google = FakeGoogle(props=[{"siteUrl": "https://other.example/", "permissionLevel": "siteOwner"}])
    assert setup.link_property(conn, "demo", session=google)["status"] == "needs_verification"
    code = setup.verification_code(conn, "demo", session=google)
    assert code["method"] == "META" and not code["automatic"]  # no publishing connection yet
    with pytest.raises(setup.SetupError, match="by hand"):
        setup.place_verification(conn, "demo", approved_by="owner")

    placed = []

    class FakeWp:
        def set_google_verification(self, c):
            placed.append(c)
            return ChangeResult(rollback_ref={}, external_ref=None, detail="stored")

    sites.update_config(conn, "demo", adapter="wordpress")
    monkeypatch.setattr("scc.adapters.for_site", lambda site: FakeWp())
    setup.place_verification(conn, "demo", approved_by="owner")
    assert placed == ["abcDEF123_-xyzXYZ7890abcd"]  # just the code; the plugin builds the tag

    with pytest.raises(setup.SetupError, match="could not find"):
        setup.finish_verification(conn, "demo", session=FakeGoogle(verify_ok=False))
    assert setup.finish_verification(conn, "demo", session=google) == {"status": "linked", "property": f"{BASE}/"}
    assert ("PUT", f"{gsc.API}/sites/https%3A%2F%2Fexample.test%2F") in google.calls
    sm = setup.submit_sitemap(conn, "demo", session=google)
    assert sm["submitted"] == f"{BASE}/sitemap.xml"
    st = {s["id"]: s for s in setup.status(conn, "demo", check_task=False)["steps"]}
    assert st["search_console"]["state"] == "done" and st["sitemap"]["state"] == "done"
    assert st["publishing"]["state"] == "done" and st["google_signin"]["state"] == "done"


def test_status_and_auto(conn, transport, monkeypatch, fake_vault):
    st = setup.status(conn, check_task=False)
    assert st["site"] is None and st["next"] == "site"
    sites.add_site(conn, "demo", BASE, "custom")
    st = {s["id"]: s for s in setup.status(conn, "demo", check_task=False)["steps"]}
    assert st["crawl"]["state"] == "todo" and st["google_file"]["state"] == "needs_you"
    assert st["google_signin"]["state"] == "waiting" and st["publishing"]["state"] == "optional"
    assert st["search_console"]["state"] == "waiting" and st["search_console"]["detail"].startswith("After you sign in")

    real = crawler.Crawler
    monkeypatch.setattr("scc.launch.Crawler", lambda url, **kw: real(url, delay=0, transport=transport, **kw))
    fake_vault[gsc.KEYRING_REF] = json.dumps({"refresh_token": "r"})  # an older read-only connection
    google = FakeGoogle(props=[{"siteUrl": f"{BASE}/", "permissionLevel": "siteOwner"}])
    log = []
    out = setup.run_auto(conn, "demo", log=log.append, install_task=False, session_factory=lambda: google)
    steps = {o["step"]: o for o in out}
    assert steps["crawl"]["ok"] and "Checked" in steps["crawl"]["message"]
    assert steps["search_console"]["ok"] and sites.get_site(conn, "demo")["gsc_property"] == f"{BASE}/"
    assert "sitemap" not in steps  # read-only permission: setup does not try to write to Search Console
    assert steps["gsc_data"]["ok"] and log == out
    st = {s["id"]: s for s in setup.status(conn, "demo", check_task=False)["steps"]}
    assert st["google_signin"]["state"] == "needs_you" and "once more" in st["google_signin"]["detail"]


def test_keys_and_wordpress_checks(conn):
    with pytest.raises(setup.SetupError):
        setup.set_key("psi", "short")
    setup.set_key("psi", "AIzaSyExampleKey1234567890")
    assert vault.get("psi:key") == "AIzaSyExampleKey1234567890"
    sites.add_site(conn, "plain", "http://plain.example/", "wordpress")
    with pytest.raises(setup.SetupError, match="not https"):
        setup.connect_wordpress(conn, "plain", "editor", "abcd efgh ijkl mnop qrst uvwx")


def test_endpoints(tmp_path, monkeypatch, fake_vault):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(setup, "TRANSPORT", site_transport())
    started = []
    monkeypatch.setattr(setup, "start_auto", lambda name, **kw: started.append(name) or {"state": "running"})
    monkeypatch.setattr("scc.watch.scheduled_task", lambda: {"installed": False})
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    assert c.get("/api/setup").json()["next"] == "site"
    r = c.post("/api/setup/site", json={"address": "shop.example"})
    assert r.status_code == 200 and r.json()["name"] == "shop" and started == ["shop"]
    assert c.post("/api/setup/site", json={"address": "nope"}).status_code == 422
    up = c.post("/api/setup/google/client", json={"content_b64": base64.b64encode(json.dumps(CLIENT).encode()).decode()})
    assert up.status_code == 200 and gsc.client_config() == CLIENT
    assert c.post("/api/setup/keys", json={"which": "openpagerank", "value": "k" * 40}).json() == {"saved": "openpagerank"}
    assert c.post("/api/setup/keys", json={"which": "nope", "value": "k" * 40}).status_code == 422
    st = {s["id"]: s for s in c.get("/api/setup?site=shop").json()["steps"]}
    assert st["google_file"]["state"] == "done" and st["google_signin"]["state"] == "needs_you"
    assert st["keys"]["keys"] == {"psi": False, "openpagerank": True, "bing": False, "places": False}
    assert c.post("/api/sites/nope/setup/wordpress", json={"username": "a", "password": "b"}).status_code == 404


def test_mcp_has_no_setup_tools():
    from scc import mcp_server

    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert names and not any(w in n for n in names for w in ("setup", "auth", "verif", "connect", "api_key", "set_key"))
