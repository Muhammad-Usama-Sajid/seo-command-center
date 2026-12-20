"""IndexNow: tell Bing, Yandex, Seznam, Naver... that a URL changed (Google does not use it).

Opt-in per site. The key file must be reachable on the site itself; enabling it on a Git site
commits <static_dir>/<key>.txt (a user-run command, so the user's own action approves it).
Submission is best effort and never undoes or blocks a publish.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from urllib.parse import urlsplit

import httpx

from . import audit
from .config import USER_AGENT, http_problem

ENDPOINT = "https://api.indexnow.org/indexnow"
TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock here
STATUS = {200: "accepted", 202: "accepted (key validation pending)", 400: "bad request",
          403: "key not valid (is the key file live on the site?)", 422: "URLs don't belong to this host/key",
          429: "too many requests"}


def generate_key() -> str:
    return secrets.token_hex(16)


def submit(urls: list[str], key: str, key_location: str) -> dict:
    hosts = {urlsplit(u).hostname for u in urls}
    if len(hosts) != 1:
        raise ValueError("IndexNow submissions must be for one host at a time")
    payload = {"host": hosts.pop(), "key": key, "keyLocation": key_location, "urlList": urls[:10_000]}
    try:
        with httpx.Client(timeout=20, transport=TRANSPORT, headers={"User-Agent": USER_AGENT}) as c:
            resp = c.post(ENDPOINT, json=payload, headers={"Content-Type": "application/json; charset=utf-8"})
    except httpx.HTTPError as exc:
        return {"ok": False, "status": None, "detail": http_problem(exc)}
    return {"ok": resp.status_code in (200, 202), "status": resp.status_code,
            "detail": STATUS.get(resp.status_code, resp.text[:200])}


def submit_for_site(conn: sqlite3.Connection, site: sqlite3.Row, urls: list[str]) -> dict | None:
    cfg = json.loads(site["config"] or "{}").get("indexnow")
    if not cfg or not cfg.get("enabled"):
        return None
    result = submit(urls, cfg["key"], cfg["key_location"])
    audit.log(conn, "indexnow.submit", site_id=site["id"], actor="engine", detail={"urls": urls, **result})
    return result
