"""WordPress publishing through the official WordPress MCP Adapter, against a simulated adapter.

The fake speaks the MCP Adapter's Streamable HTTP (JSON-RPC 2.0, Mcp-Session-Id) and its three
default tools, and runs the connector's scc-connector/* abilities on in-memory site state,
including the PHP rule that write abilities need the approval key.
"""
from __future__ import annotations

import hashlib
import itertools
import json

import httpx
import pytest

from scc import setup, sites, vault
from scc.adapters import AdapterError
from scc.adapters.wordpress import WordPressAdapter
from scc.adapters.wp_mcp import WordPressMcpClient

from .conftest import BASE

API = f"{BASE}/wp-json"
MCP_PATH = "/wp-json/mcp/mcp-adapter-default-server"
USER, PASSWORD = "seo-bot", "abcdefghijklmnopqrstuvwx"
CONFIG = {"adapter": "wordpress", "api_base": API, "username": USER, "keyring_ref": "wp:t", "via": "mcp",
          "mcp_key_ref": "wp-mcp-key:t"}
KEY = "k" * 43
WRITES = {"update-seo-fields", "create-draft", "add-redirect", "remove-redirect", "set-indexnow-key",
          "set-google-verification"}
OURS = ["info", "resolve-url", "read-seo-fields", "list-content", *sorted(WRITES)]


class AbilityError(Exception):
    pass


class FakeMcpWP:
    """WordPress 6.9 + MCP Adapter + connector 0.3.0. Post 7 = /about/, post 1 = front page."""

    def __init__(self, *, mcp_installed=True, connector="0.3.0", abilities=True, sse=False, structured=False):
        self.mcp_installed, self.connector, self.abilities, self.sse = mcp_installed, connector, abilities, sse
        self.structured = structured
        self.key_hash = ""
        self.posts = {1: {"title": "", "meta_description": "", "canonical": "", "robots_meta": "",
                          "schema_jsonld": None, "h1": "Home"},
                      7: {"title": "About", "meta_description": "", "canonical": "", "robots_meta": "",
                          "schema_jsonld": None, "h1": "About"}}
        self.links = {1: f"{BASE}/", 7: f"{BASE}/about/", 20: f"{BASE}/blog/hello/"}
        self.types = {1: "page", 7: "page", 20: "post"}
        self.redirects: dict[str, dict] = {}
        self.options: dict[str, str] = {}
        self.drafts: dict[int, dict] = {}
        self.sessions: set[str] = set()
        self._ids = itertools.count(1)
        self.initializes = 0
        self.expire_mode: str | None = None  # "expired" | "missing": the server forgets every session once
        self.calls: list[tuple[str, dict]] = []
        self.rest_paths: list[str] = []

    # -------------------------------------------------------------- http entry

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.headers.get("authorization") != httpx.BasicAuth(USER, PASSWORD)._auth_header:
            return httpx.Response(401, json={"code": "rest_not_logged_in", "message": "Bad credentials"})
        if req.url.path == MCP_PATH:
            if not self.mcp_installed:
                return httpx.Response(404, json={"code": "rest_no_route", "message": "No route was found"})
            return self.mcp(req)
        path = req.url.path.removeprefix("/wp-json")
        self.rest_paths.append(path)
        if path == "/scc/v1/info":
            return httpx.Response(200, json=self.ability_info())
        if path == "/scc/v1/mcp-key" and self.connector >= "0.3.0":
            key = json.loads(req.content)["key"]
            assert 32 <= len(key) <= 128
            self.key_hash = hashlib.sha256(key.encode()).hexdigest()
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"code": "rest_no_route", "message": "No route"})

    def mcp(self, req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(405)
        sid = req.headers.get("mcp-session-id")
        if req.method == "DELETE":
            self.sessions.discard(sid)
            return httpx.Response(200)
        msg = json.loads(req.content)
        method, rid = msg.get("method"), msg.get("id")
        if method == "initialize":
            self.initializes += 1
            assert msg["params"]["protocolVersion"]
            sid = f"sess-{next(self._ids)}"
            self.sessions.add(sid)
            return self.reply(rid, {"protocolVersion": "2025-06-18", "serverInfo": {"name": "mcp-adapter"},
                                    "capabilities": {"tools": {}}}, headers={"Mcp-Session-Id": sid})
        if self.expire_mode:
            self.sessions.clear()
            mode, self.expire_mode = self.expire_mode, None
            if mode == "missing":
                return httpx.Response(400, json={"jsonrpc": "2.0", "id": rid,
                                                 "error": {"code": -32600, "message": "Missing Mcp-Session-Id header"}})
        if not sid:
            return httpx.Response(400, json={"jsonrpc": "2.0", "id": rid,
                                             "error": {"code": -32600, "message": "Missing Mcp-Session-Id header"}})
        if sid not in self.sessions:
            return self.error(rid, -32602, "Invalid or expired session")
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method != "tools/call":
            return self.error(rid, -32601, "Method not found")
        name, args = msg["params"]["name"], msg["params"].get("arguments") or {}
        if name == "mcp-adapter-discover-abilities":
            listed = [{"name": "core/get-site-info", "label": "Site info", "description": ""}]
            if self.abilities:
                listed += [{"name": f"scc-connector/{a}", "label": a, "description": ""} for a in OURS]
            return self.tool(rid, {"abilities": listed})
        if name == "mcp-adapter-execute-ability":
            ability, params = args["ability_name"], dict(args.get("parameters") or {})
            self.calls.append((ability, params))
            try:
                data = self.run(ability, params)
            except AbilityError as exc:
                return self.tool(rid, {"success": False, "error": str(exc)}, is_error=True)
            return self.tool(rid, {"success": True, "data": data})
        return self.error(rid, -32602, f"Unknown tool {name}")

    def reply(self, rid, result, headers=None) -> httpx.Response:
        body = {"jsonrpc": "2.0", "id": rid, "result": result}
        if self.sse:
            text = f"event: message\ndata: {json.dumps(body)}\n\n"
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream", **(headers or {})})
        return httpx.Response(200, json=body, headers=headers or {})

    def error(self, rid, code, message) -> httpx.Response:
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    def tool(self, rid, payload, is_error=False) -> httpx.Response:
        result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
        if self.structured:
            result["structuredContent"] = payload
        if is_error:
            result["isError"] = True
        return self.reply(rid, result)

    # -------------------------------------------------------------- the connector's abilities

    def ability_info(self) -> dict:
        return {"connector": self.connector, "wordpress": "6.9", "seo_backend": "yoast", "user": USER,
                "roles": ["editor"]}

    def run(self, ability: str, p: dict):
        ns, _, short = ability.partition("/")
        if ns != "scc-connector" or short not in OURS or not self.abilities:
            raise AbilityError(f"Ability not found: {ability}")
        if short in WRITES:  # mirrors scc_mcp_key_check() in the PHP plugin
            given = p.pop("approval_key", "")
            if not self.key_hash:
                raise AbilityError("No approval key is set on this site.")
            if not given or hashlib.sha256(given.encode()).hexdigest() != self.key_hash:
                raise AbilityError("Changes through MCP need the approval key that only SEO Command Center holds.")
        if short == "info":
            return self.ability_info()
        if short == "resolve-url":
            pid = {"/": 1, "/about/": 7, "/about": 7}.get(httpx.URL(p["url"]).path)
            if pid is None:
                raise AbilityError("No editable post or page at this URL.")
            return {"id": pid, "type": "page", "link": self.links[pid]}
        if short == "read-seo-fields":
            return {"id": p["id"], "backend": "yoast", "fields": dict(self.posts[p["id"]])}
        if short == "list-content":
            ids = [i for i, t in self.types.items() if t == p.get("type", "page")]
            page = int(p.get("page", 1))
            per = 1  # tiny pages so pagination is exercised
            chunk = ids[(page - 1) * per: page * per]
            return {"items": [{"id": i, "link": self.links[i]} for i in chunk], "page": page,
                    "total_pages": max(1, len(ids))}
        if short == "update-seo-fields":
            pid, fields = p["id"], p["fields"]
            previous = {k: self.posts[pid][k] for k in fields}
            self.posts[pid].update(fields)
            return {"id": pid, "backend": "yoast", "previous": previous, "fields": self.posts[pid]}
        if short == "create-draft":
            if p.get("status", "draft") not in ("draft", "pending"):
                raise AbilityError("Drafts can only be created as draft or pending.")
            self.drafts[99] = p
            return {"id": 99, "status": p.get("status", "draft")}
        if short == "add-redirect":
            if p["from"] in self.redirects:
                raise AbilityError("A redirect for this path already exists.")
            self.redirects[p["from"]] = {"to": p["to"], "status": p["status"]}
            return {"ok": True, "from": p["from"]}
        if short == "remove-redirect":
            self.redirects.pop(p["from"], None)
            return {"ok": True}
        if short == "set-indexnow-key":
            self.options["indexnow"] = p["key"]
            return {"ok": True}
        if short == "set-google-verification":
            self.options["google"] = p["code"]
            return {"ok": True}
        raise AssertionError(short)


def mcp_adapter(fake, *, key=KEY, password=PASSWORD):
    fake.key_hash = fake.key_hash or hashlib.sha256(KEY.encode()).hexdigest()
    return WordPressAdapter(CONFIG, transport=httpx.MockTransport(fake), password=password, approval_key=key)


@pytest.fixture
def store(monkeypatch):
    data: dict[str, str] = {}
    monkeypatch.setattr(vault, "get", lambda ref: data.get(ref))
    monkeypatch.setattr(vault, "put", lambda ref, value: data.__setitem__(ref, value))
    monkeypatch.setattr(setup, "find_client_files", lambda: [])  # never look in the owner's real folders
    return data


# ---------------------------------------------------------------------- connect

def test_connect_via_mcp_stores_key_and_mode(conn, store):
    sites.add_site(conn, "wp", BASE, "wordpress")
    fake = FakeMcpWP()
    info = setup.connect_wordpress(conn, "wp", USER, "abcd efgh ijkl mnop qrst uvwx", api_base=API, via="mcp",
                                   transport=httpx.MockTransport(fake))
    assert info["via"] == "mcp" and info["connector"] == "0.3.0"
    cfg = json.loads(sites.get_site(conn, "wp")["config"])
    assert cfg["via"] == "mcp" and cfg["mcp_key_ref"] == "wp-mcp-key:wp"
    key = store["wp-mcp-key:wp"]
    assert len(key) >= 32 and fake.key_hash == hashlib.sha256(key.encode()).hexdigest()
    assert key not in json.dumps(cfg)  # the key lives only in the keychain
    assert store["wp:wp"] == PASSWORD
    # the stored config publishes through MCP with the key from the keychain
    a = WordPressAdapter(cfg, transport=httpx.MockTransport(fake))
    a.update_seo_fields(f"{BASE}/about/", {"title": "New"}, message="m")
    assert fake.posts[7]["title"] == "New"
    assert ("scc-connector/update-seo-fields", {"id": 7, "fields": {"title": "New"}}) in fake.calls
    st = {s["id"]: s for s in setup.status(conn, "wp", check_task=False)["steps"]}
    assert st["publishing"]["via"] == "mcp" and "MCP Adapter" in st["publishing"]["detail"]


def test_reconnect_via_rest_drops_the_mcp_mode(conn, store):
    sites.add_site(conn, "wp", BASE, "wordpress")
    fake = FakeMcpWP()
    t = httpx.MockTransport(fake)
    setup.connect_wordpress(conn, "wp", USER, PASSWORD, api_base=API, via="mcp", transport=t)
    setup.connect_wordpress(conn, "wp", USER, PASSWORD, api_base=API, via="rest", transport=t)
    cfg = json.loads(sites.get_site(conn, "wp")["config"])
    assert cfg["via"] == "rest" and "mcp_key_ref" not in cfg


@pytest.mark.parametrize("fake,match", [
    (FakeMcpWP(mcp_installed=False), r"MCP Adapter is not installed.*6\.9.*github\.com/WordPress/mcp-adapter/releases.*Connector REST"),
    (FakeMcpWP(connector="0.2.0"), r"version 0\.2\.0.*0\.3\.0"),
    (FakeMcpWP(abilities=False), r"scc-connector/info.*0\.3\.0"),
])
def test_connect_via_mcp_explains_what_to_install(conn, store, fake, match):
    sites.add_site(conn, "wp", BASE, "wordpress")
    with pytest.raises(setup.SetupError, match=match):
        setup.connect_wordpress(conn, "wp", USER, PASSWORD, api_base=API, via="mcp",
                                transport=httpx.MockTransport(fake))
    assert not fake.key_hash and "wp-mcp-key:wp" not in store  # nothing changed on the site or in the keychain
    assert json.loads(sites.get_site(conn, "wp")["config"] or "{}").get("adapter") is None
    if not fake.mcp_installed:  # REST mode still works without the MCP Adapter
        assert setup.connect_wordpress(conn, "wp", USER, PASSWORD, api_base=API, via="rest",
                                       transport=httpx.MockTransport(fake))["via"] == "rest"


def test_connect_rejects_unknown_mode(conn, store):
    sites.add_site(conn, "wp", BASE, "wordpress")
    with pytest.raises(setup.SetupError, match="mcp"):
        setup.connect_wordpress(conn, "wp", USER, PASSWORD, api_base=API, via="ftp")


# ---------------------------------------------------------------------- publishing over MCP

def test_update_and_rollback_over_mcp():
    fake = FakeMcpWP()
    a = mcp_adapter(fake)
    assert a.get_page(f"{BASE}/about").fields["title"] == "About"
    res = a.update_seo_fields(f"{BASE}/about", {"title": "About Example Co", "meta_description": "Who we are."},
                              message="m")
    assert res.rollback_ref == {"post_id": 7, "previous": {"title": "About", "meta_description": ""},
                                "applied": {"title": "About Example Co", "meta_description": "Who we are."}}
    a.rollback(res.rollback_ref, message="r")
    assert fake.posts[7]["title"] == "About" and fake.posts[7]["meta_description"] == ""
    assert not [p for p in fake.rest_paths if p.startswith("/scc/")]  # everything went through MCP
    assert fake.initializes == 1  # one session for the whole run


def test_rollback_over_mcp_keeps_later_edits():
    fake = FakeMcpWP()
    a = mcp_adapter(fake)
    res = a.update_seo_fields(f"{BASE}/about/", {"title": "Mine"}, message="m")
    fake.posts[7]["title"] = "Edited by hand in WordPress"
    with pytest.raises(AdapterError, match="changed after"):
        a.rollback(res.rollback_ref, message="r")
    assert fake.posts[7]["title"] == "Edited by hand in WordPress"


def test_redirect_draft_keys_and_listing_over_mcp():
    fake = FakeMcpWP()
    a = mcp_adapter(fake)
    res = a.add_redirect("/old", "/about/", 301, message="m")
    assert fake.redirects == {"/old": {"to": "/about/", "status": 301}}
    a.rollback(res.rollback_ref, message="r")
    assert fake.redirects == {}
    draft = a.create_draft(title="T", body="Hello **world**", fields={"meta_description": "d", "title": ""},
                           message="m", slug="t")
    assert draft.external_ref == "post:99" and not draft.live
    assert fake.drafts[99]["status"] == "draft" and "<strong>world</strong>" in fake.drafts[99]["content"]
    assert fake.drafts[99]["fields"] == {"meta_description": "d"}
    a.set_indexnow_key("abcdef0123456789")
    a.set_google_verification("g" * 30)
    assert fake.options == {"indexnow": "abcdef0123456789", "google": "g" * 30}
    pages = a.list_pages()
    assert [(p.url, p.source) for p in pages] == [(f"{BASE}/", "page:1"), (f"{BASE}/about/", "page:7"),
                                                  (f"{BASE}/blog/hello/", "post:20")]
    assert a.info()["connector"] == "0.3.0"


def test_ability_errors_are_passed_on():
    a = mcp_adapter(FakeMcpWP())
    with pytest.raises(AdapterError, match="No editable post"):
        a.get_page(f"{BASE}/nope/")
    a.add_redirect("/old", "/about/", 301, message="m")
    with pytest.raises(AdapterError, match="already exists"):
        a.add_redirect("/old", "/", 301, message="m")
    with pytest.raises(AdapterError, match="not supported"):
        a.update_seo_fields(f"{BASE}/about/", {"slug": "x"}, message="m")


# ---------------------------------------------------------------------- the approval key

def test_writes_without_the_approval_key_are_refused():
    """Another MCP client on the same site (e.g. an AI assistant) can read, but cannot write."""
    fake = FakeMcpWP()
    fake.key_hash = hashlib.sha256(KEY.encode()).hexdigest()
    with WordPressMcpClient(f"{BASE}{MCP_PATH}", USER, PASSWORD, transport=httpx.MockTransport(fake)) as other:
        assert other.execute("scc-connector/read-seo-fields", {"id": 7})["fields"]["title"] == "About"
        with pytest.raises(AdapterError, match="approval key"):
            other.execute("scc-connector/update-seo-fields", {"id": 7, "fields": {"title": "Hijacked"}})
        with pytest.raises(AdapterError, match="approval key"):
            other.execute("scc-connector/add-redirect", {"from": "/", "to": "https://evil.example/", "status": 301,
                                                         "approval_key": "guess" * 8})
    assert fake.posts[7]["title"] == "About" and fake.redirects == {}
    with pytest.raises(AdapterError, match="approval key"):
        mcp_adapter(fake, key="w" * 43).update_seo_fields(f"{BASE}/about/", {"title": "x"}, message="m")
    assert fake.posts[7]["title"] == "About"


def test_missing_key_in_keychain_is_explained(store):
    a = WordPressAdapter(CONFIG, transport=httpx.MockTransport(FakeMcpWP()), password=PASSWORD)
    assert a.get_page(f"{BASE}/about/").fields["h1"] == "About"  # reads need no key
    with pytest.raises(AdapterError, match="approval key .*keychain.*--via mcp"):
        a.update_seo_fields(f"{BASE}/about/", {"title": "x"}, message="m")


# ---------------------------------------------------------------------- transport edge cases

def test_missing_mcp_endpoint_is_explained():
    a = mcp_adapter(FakeMcpWP(mcp_installed=False))
    with pytest.raises(AdapterError, match=r"MCP Adapter is not installed.*6\.9.*mcp-adapter/releases"):
        a.get_page(f"{BASE}/about/")


def test_bad_password_is_explained():
    with pytest.raises(AdapterError, match=r"refused the MCP login \(401\).*application password"):
        mcp_adapter(FakeMcpWP(), password="wrong-password-123").get_page(f"{BASE}/about/")


@pytest.mark.parametrize("structured", [False, True])
def test_event_stream_responses(structured):
    fake = FakeMcpWP(sse=True, structured=structured)
    a = mcp_adapter(fake)
    a.update_seo_fields(f"{BASE}/about/", {"title": "SSE"}, message="m")
    assert fake.posts[7]["title"] == "SSE"
    with pytest.raises(AdapterError, match="approval key"):
        mcp_adapter(fake, key="w" * 43).update_seo_fields(f"{BASE}/about/", {"title": "x"}, message="m")


@pytest.mark.parametrize("mode", ["expired", "missing"])
def test_lost_session_is_reopened_once(mode):
    fake = FakeMcpWP()
    a = mcp_adapter(fake)
    a.get_page(f"{BASE}/about/")
    fake.expire_mode = mode
    a.update_seo_fields(f"{BASE}/about/", {"title": "After restart"}, message="m")
    assert fake.posts[7]["title"] == "After restart" and fake.initializes == 2


def test_session_is_closed():
    fake = FakeMcpWP()
    a = mcp_adapter(fake)
    a.info()
    assert len(fake.sessions) == 1
    a.mcp.close()
    assert fake.sessions == set()


def test_rest_mode_is_unchanged_by_default():
    a = WordPressAdapter({k: v for k, v in CONFIG.items() if k not in ("via", "mcp_key_ref")},
                         transport=httpx.MockTransport(FakeMcpWP()), password=PASSWORD)
    assert a.via == "rest" and a.mcp is None and a.info()["connector"] == "0.3.0"
    with pytest.raises(AdapterError, match="unknown WordPress connection"):
        WordPressAdapter({**CONFIG, "via": "ftp"}, password=PASSWORD)


def test_api_passes_the_mode(tmp_path, monkeypatch, store):
    from fastapi.testclient import TestClient

    from scc import api

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    seen = {}

    def fake_connect(conn, name, username, password, api_base=None, *, via="rest", transport=None):
        seen.update(name=name, via=via)
        return {"via": via}

    monkeypatch.setattr(setup, "connect_wordpress", fake_connect)
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    from scc import db

    conn = db.connect()
    sites.add_site(conn, "wp", BASE, "wordpress")
    conn.close()
    r = c.post("/api/sites/wp/setup/wordpress", json={"username": USER, "password": PASSWORD, "via": "mcp"})
    assert r.status_code == 200 and seen == {"name": "wp", "via": "mcp"}
