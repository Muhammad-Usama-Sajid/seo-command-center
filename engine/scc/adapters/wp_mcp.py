"""Client for the official WordPress MCP Adapter (github.com/WordPress/mcp-adapter).

WordPress 6.9+ registers "abilities"; the MCP Adapter plugin serves them as MCP tools over
HTTP (JSON-RPC 2.0, Streamable HTTP without SSE streams) at
{site}/wp-json/mcp/mcp-adapter-default-server. Auth is HTTP Basic with the same dedicated
user + Application Password the REST connection uses.

The default server exposes three tools; abilities are run through them:
  mcp-adapter-discover-abilities  -> {"abilities": [{name, label, description}]}
  mcp-adapter-get-ability-info    -> {"ability_name"}
  mcp-adapter-execute-ability     -> {"ability_name", "parameters"} -> {"success", "data" | "error"}

Only the approval queue reaches this (through WordPressAdapter); the engine's own MCP server
never gets a client.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from ..config import USER_AGENT
from .base import AdapterError

PROTOCOL_VERSION = "2025-06-18"
DEFAULT_SERVER_PATH = "/mcp/mcp-adapter-default-server"
NAMESPACE = "scc-connector"
ABILITIES = ("info", "resolve-url", "read-seo-fields", "list-content", "update-seo-fields", "create-draft",
             "add-redirect", "remove-redirect", "set-indexnow-key", "set-google-verification")

INSTALL_ADAPTER = ("The WordPress MCP Adapter is not installed or not active on this site (nothing answers at {url}). "
                   "It needs WordPress 6.9 or newer plus the \"MCP Adapter\" plugin: download the zip from "
                   "github.com/WordPress/mcp-adapter/releases, then in WordPress: Plugins → Add New → Upload Plugin → "
                   "Activate. Or connect with \"Connector REST\" instead, which works without it.")
UPDATE_CONNECTOR = ("The SEO Command Center Connector on this site does not offer its MCP abilities ({missing}). "
                    "Install or update the connector plugin to version 0.3.0 or newer (download it from Setup, then "
                    "Plugins → Add New → Upload Plugin → Replace current with uploaded), on WordPress 6.9 or newer.")
BAD_LOGIN = ("WordPress refused the MCP login ({status}): {msg}. Check the username and the application password "
             "(Users → Profile → Application Passwords) and that the user has the Editor role.")


def ability_name(short: str) -> str:
    return f"{NAMESPACE}/{short}"


class WordPressMcpClient:
    """One MCP session with the WordPress MCP Adapter. Opens lazily, re-opens once if it expired."""

    def __init__(self, endpoint: str, username: str, password: str, *,
                 transport: httpx.BaseTransport | None = None, timeout: float = 30):
        self.endpoint = endpoint
        self.client = httpx.Client(auth=(username, password), timeout=timeout, transport=transport,
                                   headers={"User-Agent": USER_AGENT, "Content-Type": "application/json",
                                            "Accept": "application/json, text/event-stream"})
        self.session_id: str | None = None
        self._open = False
        self._next_id = 0

    # ------------------------------------------------------------------ transport

    def _post(self, payload: dict) -> tuple[httpx.Response, Any]:
        headers = {"Mcp-Session-Id": self.session_id} if self.session_id else {}
        try:
            resp = self.client.post(self.endpoint, content=json.dumps(payload), headers=headers)
        except httpx.HTTPError as exc:
            raise AdapterError(f"WordPress unreachable: {type(exc).__name__}: {exc}") from None
        return resp, _decode(resp)

    def _check_http(self, resp: httpx.Response, data: Any) -> None:
        """HTTP-level problems that are not JSON-RPC errors."""
        if resp.status_code in (401, 403):
            msg = _message(data) or resp.reason_phrase
            raise AdapterError(BAD_LOGIN.format(status=resp.status_code, msg=msg))
        has_rpc = isinstance(data, dict) and ("result" in data or "error" in data) and "jsonrpc" in data
        if resp.status_code == 404 and not has_rpc:
            raise AdapterError(INSTALL_ADAPTER.format(url=self.endpoint))
        if resp.status_code >= 400 and not has_rpc:
            raise AdapterError(f"WordPress MCP error {resp.status_code}: {_message(data) or resp.text[:200]}")

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    # ------------------------------------------------------------------ session

    def initialize(self) -> dict:
        self.session_id, self._open = None, False
        resp, data = self._post({"jsonrpc": "2.0", "id": self._id(), "method": "initialize",
                                 "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                            "clientInfo": {"name": "seo-command-center", "version": "1"}}})
        self._check_http(resp, data)
        if isinstance(data, dict) and data.get("error"):
            raise AdapterError(f"WordPress MCP Adapter refused to start a session: {_message(data['error'])}")
        if not isinstance(data, dict) or "result" not in data:
            raise AdapterError(f"WordPress answered the MCP handshake with something else than MCP "
                               f"({resp.status_code}). " + INSTALL_ADAPTER.format(url=self.endpoint))
        self.session_id = resp.headers.get("Mcp-Session-Id")
        resp, _ = self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        if resp.status_code in (401, 403):
            self._check_http(resp, None)
        self._open = True
        return data["result"]

    def close(self) -> None:
        if self.session_id:
            try:
                self.client.delete(self.endpoint, headers={"Mcp-Session-Id": self.session_id})
            except httpx.HTTPError:
                pass
            self.session_id = None
        self._open = False
        self.client.close()

    def __enter__(self) -> "WordPressMcpClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def request(self, method: str, params: dict | None = None) -> Any:
        """One JSON-RPC request; opens the session first and re-opens it once if it expired."""
        if not self._open:
            self.initialize()
        for attempt in (1, 2):
            resp, data = self._post({"jsonrpc": "2.0", "id": self._id(), "method": method, "params": params or {}})
            if attempt == 1 and _session_problem(resp, data):
                self.initialize()
                continue
            self._check_http(resp, data)
            if not isinstance(data, dict):
                raise AdapterError(f"WordPress MCP Adapter returned no JSON for {method} ({resp.status_code})")
            if data.get("error"):
                raise AdapterError(f"WordPress MCP error: {_message(data['error'])}")
            return data.get("result")
        raise AdapterError("the WordPress MCP session expired twice in a row; try again")  # pragma: no cover

    # ------------------------------------------------------------------ tools

    def call_tool(self, name: str, arguments: dict) -> Any:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise AdapterError(f"WordPress MCP tool {name} returned no result")
        payload = result.get("structuredContent")
        if payload is None:
            texts = [c.get("text") for c in result.get("content") or []
                     if isinstance(c, dict) and c.get("type", "text") == "text" and c.get("text") is not None]
            payload = texts[0] if texts else None
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    pass
        if result.get("isError"):
            raise AdapterError(_refused(name, payload))
        return payload

    def discover(self) -> list[dict]:
        payload = self.call_tool("mcp-adapter-discover-abilities", {})
        if isinstance(payload, dict):
            payload = payload.get("abilities", payload.get("data", []))
            if isinstance(payload, dict):
                payload = payload.get("abilities", [])
        return [a for a in payload or [] if isinstance(a, dict)]

    def require_abilities(self, names: tuple[str, ...] = ABILITIES) -> None:
        have = {a.get("name") for a in self.discover()}
        missing = [ability_name(n) for n in names if ability_name(n) not in have]
        if missing:
            raise AdapterError(UPDATE_CONNECTOR.format(missing=", ".join(missing)))

    def execute(self, ability: str, params: dict) -> Any:
        """Runs an ability; returns its data or raises AdapterError with WordPress's own message."""
        try:
            payload = self.call_tool("mcp-adapter-execute-ability", {"ability_name": ability, "parameters": params})
        except AdapterError as exc:
            raise AdapterError(_with_hint(str(exc), ability)) from None
        if isinstance(payload, dict) and "success" in payload:
            if not payload["success"]:
                raise AdapterError(_with_hint(_refused(ability, payload), ability))
            return payload.get("data")
        return payload


# ---------------------------------------------------------------------- helpers

def _decode(resp: httpx.Response) -> Any:
    """JSON body, or the JSON-RPC message inside a text/event-stream body."""
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        messages = []
        for event in resp.text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
            if data:
                try:
                    messages.append(json.loads(data))
                except ValueError:
                    continue
        replies = [m for m in messages if isinstance(m, dict) and ("result" in m or "error" in m)]
        return replies[-1] if replies else (messages[-1] if messages else None)
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def _message(data: Any) -> str:
    if isinstance(data, dict):
        if isinstance(data.get("error"), dict):
            return _message(data["error"])
        for key in ("message", "error"):
            if isinstance(data.get(key), str) and data[key]:
                return data[key]
    if isinstance(data, str):
        return data
    return ""


def _refused(name: str, payload: Any) -> str:
    msg = _message(payload) or (json.dumps(payload)[:200] if payload is not None else "no details")
    return f"WordPress refused {name}: {msg}"


def _with_hint(msg: str, ability: str) -> str:
    low = msg.lower()
    if ("not found" in low or "not registered" in low or "does not exist" in low) and \
            ("abilit" in low or ability in msg) and "editable" not in low:
        return f"{msg}. " + UPDATE_CONNECTOR.format(missing=ability)
    return msg


def _session_problem(resp: httpx.Response, data: Any) -> bool:
    """The server lost or expired our session (missing/unknown Mcp-Session-Id)."""
    if resp.status_code in (401, 403):
        return False
    err = data.get("error") if isinstance(data, dict) else None
    text = (_message(err) if err else "") or (resp.text if resp.status_code >= 400 else "")
    if "session" not in text.lower():
        return False
    if isinstance(err, dict) and err.get("code") in (-32600, -32602, -32001, -32000):
        return True
    return resp.status_code in (400, 404)
