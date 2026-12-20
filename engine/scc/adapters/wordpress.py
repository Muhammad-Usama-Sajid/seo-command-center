"""WordPress adapter: talks to the SEO Command Center Connector plugin.

Auth: a dedicated WordPress user (Editor role) with an Application Password. The password
lives in the OS keychain (vault); only its keyring reference is in the site config:
{
  "adapter": "wordpress",
  "api_base": "https://example.com/wp-json",
  "username": "seo-bot",
  "keyring_ref": "wp:mysite",
  "via": "rest" | "mcp",               # optional, default "rest"
  "mcp_key_ref": "wp-mcp-key:mysite",  # via mcp: the approval key in the vault
  "mcp_endpoint": "..."                # optional, default <api_base>/mcp/mcp-adapter-default-server
}
via "rest": the connector's own REST routes (scc/v1). via "mcp": the same operations as
abilities, through the official WordPress MCP Adapter (WordPress 6.9+); write abilities also
carry the approval key, which only this tool holds. Everything above _req is identical.
Rollback writes back the previous values the connector returned when the change was made.
"""

from __future__ import annotations

import re

import httpx

from .. import vault
from ..config import USER_AGENT
from .base import AdapterError, ChangeResult, NotSupported, PageContent, PageRef, SiteAdapter

FIELDS = ("title", "meta_description", "canonical", "robots_meta", "schema_jsonld", "h1")

# (method, REST path pattern, ability, write?) -- REST call -> connector ability over MCP
MCP_ROUTES = (
    ("GET", r"/scc/v1/info", "info", False),
    ("GET", r"/scc/v1/resolve", "resolve-url", False),
    ("GET", r"/scc/v1/seo/(?P<id>\d+)", "read-seo-fields", False),
    ("POST", r"/scc/v1/seo/(?P<id>\d+)", "update-seo-fields", True),
    ("POST", r"/scc/v1/drafts", "create-draft", True),
    ("POST", r"/scc/v1/redirects", "add-redirect", True),
    ("POST", r"/scc/v1/redirects/remove", "remove-redirect", True),
    ("POST", r"/scc/v1/indexnow-key", "set-indexnow-key", True),
    ("POST", r"/scc/v1/google-verification", "set-google-verification", True),
)


def markdown_to_html(body: str, faq: list[dict] | None = None) -> str:
    """WordPress stores HTML, not Markdown. Raw HTML in the draft is escaped, never passed through."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"html": False})
    text = body.strip()
    if faq:
        text += "\n\n## Frequently asked questions\n" + "".join(f"\n### {f['q']}\n\n{f['a']}\n" for f in faq)
    return md.render(text)


class WordPressAdapter(SiteAdapter):
    name = "wordpress"

    def __init__(self, config: dict, *, transport: httpx.BaseTransport | None = None,
                 password: str | None = None, approval_key: str | None = None):
        try:
            self.api = config["api_base"].rstrip("/")
            user = config["username"]
        except KeyError as exc:
            raise AdapterError(f"wordpress adapter needs {exc.args[0]} in the site config") from None
        from urllib.parse import urlsplit

        if urlsplit(self.api).scheme != "https" and urlsplit(self.api).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise AdapterError(f"{self.api} is not https; refusing to send the application password unencrypted")
        secret = password if password is not None else vault.get(config.get("keyring_ref", ""))
        if not secret:
            raise AdapterError("WordPress application password not found in the keychain; "
                               "run: seo site connect-wordpress <site> ...")
        self.client = httpx.Client(auth=(user, secret), timeout=30, transport=transport,
                                   headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.via = config.get("via") or "rest"
        if self.via not in ("rest", "mcp"):
            raise AdapterError(f"unknown WordPress connection {self.via!r} (use 'rest' or 'mcp')")
        self.mcp = None
        if self.via == "mcp":
            from .wp_mcp import DEFAULT_SERVER_PATH, WordPressMcpClient

            self.mcp = WordPressMcpClient(config.get("mcp_endpoint") or f"{self.api}{DEFAULT_SERVER_PATH}",
                                          user, secret, transport=transport)
        self._mcp_key_ref = config.get("mcp_key_ref", "")
        self._approval_key = approval_key

    # ------------------------------------------------------------------ mcp

    def _approval(self) -> str:
        if not self._approval_key and self._mcp_key_ref:
            self._approval_key = vault.get(self._mcp_key_ref)
        if not self._approval_key:
            raise AdapterError("The approval key for publishing through the WordPress MCP Adapter is missing from this "
                               "PC's keychain. Connect the site again (Setup → Publishing connection, or "
                               "seo site connect-wordpress <site> --username <user> --via mcp).")
        return self._approval_key

    def _req_mcp(self, method: str, path: str, *, params: dict | None = None, json: dict | None = None) -> dict | list:
        from .wp_mcp import ability_name

        for m, pattern, ability, write in MCP_ROUTES:
            match = re.fullmatch(pattern, path)
            if m == method and match:
                args = dict(params or {}) if method == "GET" else dict(json or {})
                if "id" in match.groupdict():
                    args["id"] = int(match["id"])
                if write:
                    args["approval_key"] = self._approval()
                data = self.mcp.execute(ability_name(ability), args)
                if data is None:
                    raise AdapterError(f"WordPress returned nothing for {ability_name(ability)}")
                return data
        raise AdapterError(f"{method} {path} has no WordPress MCP ability")  # a programming error, not the owner's

    def check_mcp(self) -> dict:
        """Opens an MCP session, confirms the connector's abilities are there and reads the connector info."""
        if self.mcp is None:
            raise AdapterError("this WordPress connection does not use MCP")
        self.mcp.require_abilities()
        return self.info()

    # ------------------------------------------------------------------ http

    def _req(self, method: str, path: str, **kw) -> dict | list:
        if self.mcp is not None:
            return self._req_mcp(method, path, **kw)
        return self._rest(method, path, **kw)

    def set_approval_key(self, key: str) -> None:
        """Stores the MCP approval key's hash on the site. Always over REST (connector 0.3.0+)."""
        self._rest("POST", "/scc/v1/mcp-key", json={"key": key})

    def _rest(self, method: str, path: str, **kw) -> dict | list:
        try:
            resp = self.client.request(method, f"{self.api}{path}", **kw)
        except httpx.HTTPError as exc:
            raise AdapterError(f"WordPress unreachable: {type(exc).__name__}: {exc}") from None
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code == 404 and isinstance(data, dict) and data.get("code") == "rest_no_route":
            raise AdapterError("the SEO Command Center Connector plugin is not active on this site "
                               "(wp-connector/ in the repo); install and activate it")
        if resp.status_code in (401, 403):
            msg = data.get("message") if isinstance(data, dict) else resp.reason_phrase
            raise AdapterError(f"WordPress refused the request ({resp.status_code}): {msg}. "
                               "Check the username/application password and that the user can edit this content")
        if resp.status_code >= 400:
            msg = data.get("message") if isinstance(data, dict) else resp.text[:200]
            raise AdapterError(f"WordPress error {resp.status_code}: {msg}")
        if data is None:
            raise AdapterError(f"WordPress returned non-JSON for {path}")
        return data

    def info(self) -> dict:
        return self._req("GET", "/scc/v1/info")

    def _resolve(self, url: str) -> int:
        return int(self._req("GET", "/scc/v1/resolve", params={"url": url})["id"])

    # ------------------------------------------------------------------ operations

    def list_pages(self) -> list[PageRef]:
        out = []
        if self.mcp is not None:
            from .wp_mcp import ability_name

            for kind in ("page", "post"):
                page, total = 1, 1
                while page <= total:
                    data = self.mcp.execute(ability_name("list-content"), {"type": kind, "page": page}) or {}
                    out.extend(PageRef(url=i["link"], source=f"{kind}:{i['id']}") for i in data.get("items", []))
                    total = int(data.get("total_pages") or 1)
                    page += 1
            return out
        for kind in ("pages", "posts"):
            page = 1
            while True:
                try:
                    resp = self.client.get(f"{self.api}/wp/v2/{kind}",
                                           params={"per_page": 100, "page": page, "_fields": "id,link",
                                                   "status": "publish"})
                except httpx.HTTPError as exc:
                    raise AdapterError(f"WordPress unreachable: {exc}") from None
                if resp.status_code == 400:  # past the last page
                    break
                if resp.status_code >= 400:
                    raise AdapterError(f"WordPress error {resp.status_code} listing {kind}")
                items = resp.json()
                out.extend(PageRef(url=i["link"], source=f"{kind[:-1]}:{i['id']}") for i in items)
                if page >= int(resp.headers.get("X-WP-TotalPages", "1")):
                    break
                page += 1
        return out

    def get_page(self, url: str) -> PageContent:
        pid = self._resolve(url)
        data = self._req("GET", f"/scc/v1/seo/{pid}")
        return PageContent(ref=PageRef(url=url, source=f"id:{pid}"), fields=data["fields"])

    def update_seo_fields(self, url: str, fields: dict, *, message: str) -> ChangeResult:
        unknown = set(fields) - set(FIELDS)
        if unknown:
            raise AdapterError(f"fields not supported: {sorted(unknown)}")
        pid = self._resolve(url)
        data = self._req("POST", f"/scc/v1/seo/{pid}", json={"fields": fields})
        return ChangeResult(rollback_ref={"post_id": pid, "previous": data["previous"], "applied": dict(fields)},
                            external_ref=f"post:{pid}",
                            detail=f"post {pid} updated via {data.get('backend', '?')} fields")

    def rollback(self, rollback_ref: dict, *, message: str) -> ChangeResult:
        if "redirect_from" in rollback_ref:
            self._req("POST", "/scc/v1/redirects/remove", json={"from": rollback_ref["redirect_from"]})
            return ChangeResult(rollback_ref={}, external_ref=None,
                                detail=f"redirect for {rollback_ref['redirect_from']} removed")
        pid = int(rollback_ref["post_id"])
        if rollback_ref.get("draft"):
            raise AdapterError(f"the tool never deletes content: move draft {pid} to the Trash in WordPress "
                               "(Posts > Drafts) if you no longer want it")
        previous = rollback_ref["previous"]
        applied = rollback_ref.get("applied")
        if applied:
            current = self._req("GET", f"/scc/v1/seo/{pid}").get("fields", {})
            changed = [f for f, v in applied.items() if current.get(f) != v]
            if changed:
                raise AdapterError(f"post {pid}: {', '.join(changed)} changed after this proposal was published; "
                                   "not overwriting someone's edit. Change it in WordPress or propose a new change.")
        data = self._req("POST", f"/scc/v1/seo/{pid}", json={"fields": previous})
        return ChangeResult(rollback_ref={"post_id": pid, "previous": data["previous"]},
                            external_ref=f"post:{pid}", detail=f"post {pid} restored")

    def create_draft(self, *, title: str, body: str, fields: dict, message: str,
                     slug: str | None = None, meta: dict | None = None) -> ChangeResult:
        data = self._req("POST", "/scc/v1/drafts",
                         json={"title": title, "content": markdown_to_html(body, (meta or {}).get("faq")),
                               "status": "draft", "slug": slug or "",
                               "fields": {k: v for k, v in fields.items() if v}})
        return ChangeResult(rollback_ref={"post_id": data["id"], "draft": True},
                            external_ref=f"post:{data['id']}", detail=f"draft {data['id']} created in WordPress",
                            live=False, live_note="WordPress holds it as a draft: open Posts > Drafts in "
                                                  "WordPress, check it and click Publish")

    def add_redirect(self, from_path: str, to: str, status: int, *, message: str) -> ChangeResult:
        data = self._req("POST", "/scc/v1/redirects", json={"from": from_path, "to": to, "status": status})
        return ChangeResult(rollback_ref={"redirect_from": data.get("from", from_path)}, external_ref=None,
                            detail=f"{from_path} -> {to} ({status}) stored by the connector plugin")

    def set_indexnow_key(self, key: str) -> ChangeResult:
        self._req("POST", "/scc/v1/indexnow-key", json={"key": key})
        return ChangeResult(rollback_ref={}, external_ref=None, detail="key stored by the connector plugin")

    def set_google_verification(self, code: str) -> ChangeResult:
        """Google Search Console ownership tag on the homepage (needs connector 0.2.0+)."""
        try:
            self._req("POST", "/scc/v1/google-verification", json={"code": code})
        except AdapterError as exc:
            if "plugin is not active" in str(exc):  # the route is missing: an older connector (or none)
                raise AdapterError("The SEO Command Center Connector plugin on this site is missing or too old to add "
                                   "Google's verification tag. Install or update it (version 0.2.0 or newer) and try again.") from exc
            raise
        return ChangeResult(rollback_ref={}, external_ref=None, detail="verification tag stored by the connector plugin")

    def publish(self, ref: dict) -> ChangeResult:  # scheduling/publishing posts comes with the blog engine
        raise NotSupported("publishing drafts from the tool arrives with the blog engine (Phase 3)")
