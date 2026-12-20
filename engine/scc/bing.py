"""Backlinks from Bing Webmaster Tools, free, fetched automatically (no more export files).

Bing shows the links it found to a verified site. Its Webmaster API gives them with one free key per user (Bing
Webmaster Tools > Settings > API Access > Generate API Key; it works for every site verified in that account):
GetLinkCounts lists the site's pages that have links, GetUrlLinks the linking pages and anchor texts of one page.
The links go into the same backlinks table as an import (origin "bing"), so lost links, referring domains, the
anchor mix and the spam-link watch use them at once. Fetched once a week by the nightly run, and with
``seo backlinks bing <site>``.

Microsoft retired the SOAP and POX versions of this API on 31 Aug 2026 and points to its JSON/REST API; this module
uses the JSON one (https://ssl.bing.com/webmaster/api.svc/json/...). If Bing refuses a call, the message says why.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from . import vault
from .config import utcnow

API = "https://ssl.bing.com/webmaster/api.svc/json/"
KEY_REF = "bing:key"
EVERY_DAYS = 7
MAX_COUNT_PAGES = 20     # pages of GetLinkCounts (each lists many of our pages)
MAX_TARGETS = 300        # our pages whose links are fetched per run
MAX_LINK_PAGES = 10      # pages of GetUrlLinks per target
TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock here


class BingError(RuntimeError):
    pass


def key() -> str | None:
    return vault.get(KEY_REF)


def _call(client: httpx.Client, method: str, apikey: str, **params) -> dict:
    try:
        r = client.get(API + method, params={**params, "apikey": apikey})
    except httpx.HTTPError as exc:
        raise BingError(f"Bing Webmaster API unreachable ({type(exc).__name__})") from None
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        msg = data.get("Message") if isinstance(data, dict) else None
        hint = {"InvalidApiKey": "the key is wrong: copy it again from Bing Webmaster Tools > Settings > API Access",
                "NotAuthorized": "this site is not verified in your Bing Webmaster Tools account",
                "InvalidUrl": "Bing does not know this site address: use the address exactly as verified in Bing"}
        raise BingError(f"Bing refused {method}: {hint.get(msg or '', msg or f'HTTP {r.status_code}')}")
    return (data or {}).get("d") or {}


def bing_site(site) -> str:
    """The address the site is verified under in Bing (default: its base URL)."""
    return json.loads(site["config"] or "{}").get("bing_site") or site["base_url"]


def fetch(site, apikey: str, *, transport=None) -> list[dict]:
    """Every link Bing knows to the site: [{source, target, anchor}]."""
    url = bing_site(site)
    out = []
    with httpx.Client(timeout=30, transport=transport or TRANSPORT) as c:
        targets: list[str] = []
        page = 0
        while page < MAX_COUNT_PAGES:
            d = _call(c, "GetLinkCounts", apikey, siteUrl=url, page=page)
            targets += [x["Url"] for x in d.get("Links") or [] if x.get("Url") and (x.get("Count") or 0) > 0]
            page += 1
            if page >= int(d.get("TotalPages") or 0):
                break
        for target in targets[:MAX_TARGETS]:
            page = 0
            while page < MAX_LINK_PAGES:
                d = _call(c, "GetUrlLinks", apikey, siteUrl=url, link=target, page=page)
                out += [{"source": x["Url"], "target": target, "anchor": (x.get("AnchorText") or "").strip()}
                        for x in d.get("Details") or [] if x.get("Url")]
                page += 1
                if page >= int(d.get("TotalPages") or 0):
                    break
    return out


def import_links(conn: sqlite3.Connection, site, *, apikey: str | None = None, transport=None) -> dict:
    """Fetch from Bing and store like an import (origin "bing")."""
    from . import offpage, sites

    apikey = apikey or key()
    if not apikey:
        raise BingError("No Bing Webmaster key yet: seo keys set bing (or Setup > Free data keys).")
    links = fetch(site, apikey, transport=transport)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Source URL", "Target URL", "Anchor Text"])
    for x in links:
        w.writerow([x["source"], x["target"], x["anchor"]])
    res = offpage.import_backlinks(conn, site, "Bing Webmaster API", origin="bing", data=buf.getvalue().encode("utf-8"))
    sites.update_config(conn, site["name"], bing_backlinks_at=utcnow())
    return {"links": len(links), "added": res["added"], "updated": res["updated"], "skipped": res["skipped"]}


def due(site, *, now: datetime | None = None) -> bool:
    last = json.loads(site["config"] or "{}").get("bing_backlinks_at")
    if not last:
        return True
    now = now or datetime.now(timezone.utc)
    return datetime.fromisoformat(last.replace("Z", "+00:00")) < now - timedelta(days=EVERY_DAYS)


def nightly(conn: sqlite3.Connection, site) -> dict | None:
    """Weekly, when a key is set and the site is live. None when there is nothing to do."""
    from . import launch

    if not key() or launch.preview_for(site) or not due(site):
        return None
    return import_links(conn, site)
