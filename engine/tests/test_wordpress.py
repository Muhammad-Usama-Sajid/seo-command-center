"""WordPress adapter against a simulated Connector plugin (same routes and payloads)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from scc import checks, proposals as P, sites
from scc.adapters import AdapterError
from scc.adapters.wordpress import WordPressAdapter
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE

API = f"{BASE}/wp-json"
CONFIG = {"adapter": "wordpress", "api_base": API, "username": "seo-bot", "keyring_ref": "wp:test"}


class FakeWP:
    """In-memory WordPress + connector. Post 7 = /about/, post 1 = front page."""

    def __init__(self, plugin_active=True):
        self.plugin_active = plugin_active
        self.posts = {1: {"title": "", "meta_description": "", "canonical": "", "robots_meta": "",
                          "schema_jsonld": None, "h1": "Home"},
                      7: {"title": "About", "meta_description": "", "canonical": "", "robots_meta": "",
                          "schema_jsonld": None, "h1": "About"}}
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.headers.get("authorization") != httpx.BasicAuth("seo-bot", "secretpass")._auth_header:
            return httpx.Response(401, json={"code": "rest_not_logged_in", "message": "Bad credentials"})
        path = req.url.path.removeprefix("/wp-json")
        if not self.plugin_active and path.startswith("/scc/"):
            return httpx.Response(404, json={"code": "rest_no_route", "message": "No route"})
        if path == "/scc/v1/info":
            return httpx.Response(200, json={"connector": "0.1.0", "wordpress": "6.9", "seo_backend": "yoast",
                                             "user": "seo-bot", "roles": ["editor"]})
        if path == "/scc/v1/resolve":
            p = httpx.URL(req.url.params["url"]).path
            pid = {"/": 1, "/about/": 7, "/about": 7}.get(p)
            if pid is None:
                return httpx.Response(404, json={"code": "scc_not_found", "message": "No editable post"})
            return httpx.Response(200, json={"id": pid, "type": "page"})
        if path.startswith("/scc/v1/seo/"):
            pid = int(path.rsplit("/", 1)[1])
            if req.method == "GET":
                return httpx.Response(200, json={"id": pid, "backend": "yoast", "fields": self.posts[pid]})
            fields = json.loads(req.content)["fields"]
            previous = {k: self.posts[pid][k] for k in fields}
            self.posts[pid].update(fields)
            return httpx.Response(200, json={"id": pid, "backend": "yoast", "previous": previous,
                                             "fields": self.posts[pid]})
        if path == "/scc/v1/drafts":
            body = json.loads(req.content)
            assert body["status"] == "draft"
            return httpx.Response(200, json={"id": 99, "status": "draft"})
        if path in ("/wp/v2/pages", "/wp/v2/posts"):
            items = [{"id": 1, "link": f"{BASE}/"}, {"id": 7, "link": f"{BASE}/about/"}] if path.endswith("pages") else []
            return httpx.Response(200, json=items, headers={"X-WP-TotalPages": "1"})
        return httpx.Response(404, json={"code": "rest_no_route"})


def adapter(fake, password="secretpass"):
    return WordPressAdapter(CONFIG, transport=httpx.MockTransport(fake), password=password)


def test_info_and_list_pages():
    fake = FakeWP()
    a = adapter(fake)
    assert a.info()["seo_backend"] == "yoast"
    assert [p.url for p in a.list_pages()] == [f"{BASE}/", f"{BASE}/about/"]


def test_update_and_rollback_round_trip():
    fake = FakeWP()
    a = adapter(fake)
    res = a.update_seo_fields(f"{BASE}/about", {"title": "About Example Co", "meta_description": "Who we are."},
                              message="m")
    assert fake.posts[7]["title"] == "About Example Co"
    assert res.rollback_ref == {"post_id": 7, "previous": {"title": "About", "meta_description": ""},
                                "applied": {"title": "About Example Co", "meta_description": "Who we are."}}
    a.rollback(res.rollback_ref, message="r")
    assert fake.posts[7]["title"] == "About" and fake.posts[7]["meta_description"] == ""


@pytest.mark.parametrize("fake,password,match", [
    (FakeWP(), "wrong", "refused"),
    (FakeWP(plugin_active=False), "secretpass", "Connector plugin is not active"),
])
def test_errors_are_explained(fake, password, match):
    with pytest.raises(AdapterError, match=match):
        adapter(fake, password).get_page(f"{BASE}/about/")


def test_unknown_url_and_field():
    a = adapter(FakeWP())
    with pytest.raises(AdapterError, match="No editable post"):
        a.get_page(f"{BASE}/nope/")
    with pytest.raises(AdapterError, match="not supported"):
        a.update_seo_fields(f"{BASE}/about/", {"slug": "x"}, message="m")


def test_missing_password_in_keychain(monkeypatch):
    from scc import vault
    monkeypatch.setattr(vault, "get", lambda name: None)
    with pytest.raises(AdapterError, match="keychain"):
        WordPressAdapter(CONFIG)


def test_draft_is_never_published():
    a = adapter(FakeWP())
    assert a.create_draft(title="t", body="b", fields={}, message="m").external_ref == "post:99"


def test_full_queue_flow_with_wordpress(conn, transport):
    """Approve -> publish -> rollback through proposals, exactly like the dashboard does."""
    sid = sites.add_site(conn, "wp", BASE, "wordpress")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    sites.set_config(conn, "wp", CONFIG)
    site = sites.get_site(conn, "wp")
    fake = FakeWP()
    a = adapter(fake)
    pid = P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="", created_by="mcp")
    P.approve(conn, pid, decided_by="me")
    P.publish(conn, pid, actor="me", adapter=a)
    assert fake.posts[7]["title"] == "About Example Co"
    assert P._get(conn, pid)["status"] == "published"
    P.rollback(conn, pid, actor="me", adapter=a)
    assert fake.posts[7]["title"] == "About"
    assert [e["action"] for e in P.history(conn, pid)["publish_events"]] == ["publish", "rollback"]
