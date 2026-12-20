"""Google Search Console: OAuth, Search Analytics sync, and automatic property setup.

Setup (once): Google Cloud project -> enable "Google Search Console API" (and, for
automatic verification, "Site Verification API") -> OAuth consent screen (External,
add yourself as a test user) -> Credentials -> OAuth client ID of type "Desktop app"
-> download the JSON. Then the dashboard's Setup screen, or:
    seo gsc auth --client-secrets path/to/client_secret.json

Two permission levels. Read-only (``SCOPES``) is enough for reports. The setup
assistant asks for ``SETUP_SCOPES`` instead: manage Search Console properties and
sitemaps, and verify site ownership. Google shows the owner exactly that on its
consent screen; nothing here can delete a property or remove an owner.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta
from urllib.parse import quote, urlsplit

from . import audit, vault
from .crawler import normalize_url

SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
SETUP_SCOPES = ["https://www.googleapis.com/auth/webmasters",
                "https://www.googleapis.com/auth/siteverification.verify_only"]
API = "https://www.googleapis.com/webmasters/v3"
VERIFY_API = "https://www.googleapis.com/siteVerification/v1"
KEYRING_REF = "gsc:default"
CLIENT_REF = "gsc:client"  # the OAuth "Desktop app" client JSON, so sign-in works from the dashboard
USABLE = ("siteOwner", "siteFullUser", "siteRestrictedUser")
ROW_LIMIT = 25_000
DATA_LAG_DAYS = 3  # recent days are incomplete in GSC
HISTORY_DAYS = 486  # Google keeps about 16 months; the first pull takes all of it


class GSCError(RuntimeError):
    pass


class NotAuthorized(GSCError):
    pass


def check_client(data: dict) -> dict:
    """Validate an OAuth client JSON from Google Cloud; returns the 'installed' section."""
    if "web" in data and "installed" not in data:
        raise GSCError("This is a 'Web application' client. Create an OAuth client of type 'Desktop app' instead "
                       "(Google Cloud → Credentials → Create credentials → OAuth client ID → Desktop app).")
    inst = data.get("installed")
    if not isinstance(inst, dict) or not all(inst.get(k) for k in ("client_id", "client_secret", "auth_uri", "token_uri")):
        raise GSCError("That file is not a Google OAuth client file (client_secret_….json from Google Cloud → Credentials).")
    if not str(inst["client_id"]).endswith(".apps.googleusercontent.com"):
        raise GSCError("The client ID in that file does not look like a Google OAuth client ID.")
    return inst


def save_client(data: dict) -> dict:
    inst = check_client(data)
    vault.put(CLIENT_REF, json.dumps({"installed": inst}))
    return {"project_id": inst.get("project_id"), "client_id": inst["client_id"][:12] + "…"}


def client_config() -> dict | None:
    raw = vault.get(CLIENT_REF)
    return json.loads(raw) if raw else None


def authorize(conn: sqlite3.Connection, client_secrets_path: str | None = None, *, scopes: list[str] | None = None,
              client: dict | None = None, timeout: int | None = None) -> list[str]:
    """Google sign-in in the browser. Returns the scopes granted."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    scopes = scopes or SCOPES
    if client_secrets_path:
        with open(client_secrets_path, encoding="utf-8") as f:
            client = json.load(f)
        check_client(client)
    client = client or client_config()
    if not client:
        raise GSCError("No Google client file yet. Add it on the Setup screen, or run: seo gsc auth --client-secrets <file>")
    flow = InstalledAppFlow.from_client_config(client, scopes)
    creds = flow.run_local_server(port=0, open_browser=True, timeout_seconds=timeout,
                                  success_message="Signed in. You can close this tab and go back to SEO Command Center.")
    if not creds.refresh_token:
        raise GSCError("Google returned no refresh token; remove the app's access at "
                       "myaccount.google.com/permissions and run auth again.")
    granted = sorted(set(creds.granted_scopes or scopes))
    # Store only what refresh needs; keeps the blob small for Windows Credential Manager.
    vault.put(KEYRING_REF, json.dumps({
        "refresh_token": creds.refresh_token,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "token_uri": creds.token_uri,
        "scopes": granted,
    }))
    if client_secrets_path:
        vault.put(CLIENT_REF, json.dumps(client))
    with conn:
        conn.execute(
            """INSERT INTO connections (provider, account, keyring_ref, scopes)
               VALUES ('gsc', 'default', ?, ?)
               ON CONFLICT (provider, account) DO UPDATE SET scopes = excluded.scopes""",
            (KEYRING_REF, " ".join(granted)),
        )
    audit.log(conn, "gsc.authorize", detail={"scopes": granted})
    return granted


def granted_scopes() -> list[str]:
    raw = vault.get(KEYRING_REF)
    if not raw:
        return []
    return json.loads(raw).get("scopes") or SCOPES  # tokens from before scopes were stored were read-only


def can_manage() -> bool:
    return set(SETUP_SCOPES) <= set(granted_scopes())


def authorized_session():
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials

    raw = vault.get(KEYRING_REF)
    if not raw:
        raise NotAuthorized("Search Console is not connected. Open Setup in the dashboard, or run: "
                            "seo gsc auth --client-secrets <file>")
    info = json.loads(raw)
    creds = Credentials.from_authorized_user_info(info, info.get("scopes") or SCOPES)
    creds.refresh(Request())
    return AuthorizedSession(creds)


# --------------------------------------------------------------------------- property setup

def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _bare(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def find_property(entries: list[dict], base_url: str) -> str | None:
    """The Search Console property that covers this site, preferring a domain property."""
    host = _host(base_url)
    usable = [e for e in entries if e.get("permissionLevel") in USABLE]
    for e in usable:
        url = e.get("siteUrl", "")
        if url.startswith("sc-domain:"):
            domain = url[len("sc-domain:"):].lower()
            if host == domain or host.endswith("." + domain):
                return url
    want = normalize_url(base_url)
    for e in usable:
        url = e.get("siteUrl", "")
        if not url.startswith("sc-domain:") and normalize_url(url) == want:
            return url
    for e in usable:  # http/https or www/non-www variant of the same site
        url = e.get("siteUrl", "")
        if not url.startswith("sc-domain:") and _bare(_host(url)) == _bare(host) and urlsplit(url).path in ("", "/"):
            return url
    return None


def _check(resp, what: str) -> dict:
    if resp.status_code in (200, 204):
        return resp.json() if resp.content else {}
    text = resp.text[:400]
    if resp.status_code == 403 and ("accessNotConfigured" in text or "has not been used" in text or "disabled" in text):
        raise GSCError(f"{what}: the API is not turned on in your Google Cloud project. Open the link in this message, "
                       f"click Enable, wait a minute and try again. ({text})")
    if resp.status_code == 403 and "insufficient" in text.lower():
        raise NotAuthorized(f"{what}: Google was not given permission for this. Sign in again on the Setup screen.")
    raise GSCError(f"{what} failed: HTTP {resp.status_code} {text}")


def verification_token(session, site_url: str, method: str) -> str:
    """META -> the full <meta name="google-site-verification" ...> tag; FILE -> the file name (google….html)."""
    resp = session.post(f"{VERIFY_API}/token", json={"site": {"type": "SITE", "identifier": site_url},
                                                     "verificationMethod": method}, timeout=60)
    return _check(resp, "Getting Google's verification code")["token"]


def verify(session, site_url: str, method: str) -> dict:
    resp = session.post(f"{VERIFY_API}/webResource", params={"verificationMethod": method},
                        json={"site": {"type": "SITE", "identifier": site_url}}, timeout=60)
    return _check(resp, "Verifying the site with Google")


def add_property(session, site_url: str) -> None:
    _check(session.put(f"{API}/sites/{quote(site_url, safe='')}", timeout=60), "Adding the site to Search Console")


def submit_sitemap(session, prop: str, sitemap_url: str) -> None:
    _check(session.put(f"{API}/sites/{quote(prop, safe='')}/sitemaps/{quote(sitemap_url, safe='')}", timeout=60),
           "Submitting the sitemap")


def list_properties(session) -> list[dict]:
    resp = session.get(f"{API}/sites", timeout=60)
    if resp.status_code != 200:
        raise GSCError(f"GSC sites.list failed: HTTP {resp.status_code} {resp.text[:300]}")
    return resp.json().get("siteEntry", [])


def query_all(session, prop: str, start: date, end: date, dimensions: list[str]) -> Iterator[dict]:
    url = f"{API}/sites/{quote(prop, safe='')}/searchAnalytics/query"
    start_row = 0
    while True:
        resp = session.post(url, json={
            "startDate": start.isoformat(), "endDate": end.isoformat(),
            "dimensions": dimensions, "type": "web",
            "rowLimit": ROW_LIMIT, "startRow": start_row,
        }, timeout=120)
        if resp.status_code != 200:
            raise GSCError(f"GSC query failed: HTTP {resp.status_code} {resp.text[:300]}")
        rows = resp.json().get("rows", [])
        yield from rows
        if len(rows) < ROW_LIMIT:
            return
        start_row += ROW_LIMIT


def _store(conn: sqlite3.Connection, site_id: int, rows: Iterator[dict], with_query: bool) -> int:
    count = 0
    batch = []
    for row in rows:
        keys = row["keys"]
        page = normalize_url(keys[1]) or keys[1]
        batch.append((site_id, keys[0], page, keys[2] if with_query else "",
                      int(row.get("clicks", 0)), int(row.get("impressions", 0)),
                      float(row.get("ctr", 0.0)), float(row.get("position", 0.0))))
        if len(batch) >= 5000:
            count += _flush(conn, batch)
    return count + _flush(conn, batch)


def _flush(conn: sqlite3.Connection, batch: list) -> int:
    n = len(batch)
    if n:
        with conn:
            conn.executemany(
                """INSERT INTO gsc_metrics (site_id, date, page, query, clicks, impressions, ctr, position)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (site_id, date, page, query) DO UPDATE SET
                     clicks = excluded.clicks, impressions = excluded.impressions,
                     ctr = excluded.ctr, position = excluded.position""",
                batch,
            )
        batch.clear()
    return n


def store_dims(conn: sqlite3.Connection, site_id: int, dimension: str, rows) -> int:
    """Site totals per day by country or device (Search Console's own split, not estimates)."""
    batch = [(site_id, r["keys"][0], dimension, str(r["keys"][1]).lower() if dimension == "country" else str(r["keys"][1]).upper(),
              int(r.get("clicks", 0)), int(r.get("impressions", 0)), float(r.get("position", 0.0))) for r in rows]
    with conn:
        conn.executemany(
            """INSERT INTO gsc_dims (site_id, date, dimension, value, clicks, impressions, position)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (site_id, date, dimension, value) DO UPDATE SET
                 clicks = excluded.clicks, impressions = excluded.impressions, position = excluded.position""", batch)
    return len(batch)


def pull(conn: sqlite3.Connection, site: sqlite3.Row, *, days: int = 90,
         session=None, today: date | None = None) -> dict:
    prop = site["gsc_property"]
    if not prop:
        raise GSCError(f"Site {site['name']!r} has no GSC property. "
                       "Run: seo site set-gsc <name> <property>  (see: seo gsc properties)")
    end = (today or date.today()) - timedelta(days=DATA_LAG_DAYS)
    start = end - timedelta(days=days - 1)
    session = session or authorized_session()
    page_rows = _store(conn, site["id"], query_all(session, prop, start, end, ["date", "page"]), False)
    query_rows = _store(conn, site["id"], query_all(session, prop, start, end, ["date", "page", "query"]), True)
    dim_rows = sum(store_dims(conn, site["id"], dim, query_all(session, prop, start, end, ["date", dim]))
                   for dim in ("country", "device"))
    summary = {"property": prop, "start": start.isoformat(), "end": end.isoformat(),
               "page_rows": page_rows, "query_rows": query_rows, "country_device_rows": dim_rows}
    audit.log(conn, "gsc.pull", site_id=site["id"], detail=summary)
    return summary
