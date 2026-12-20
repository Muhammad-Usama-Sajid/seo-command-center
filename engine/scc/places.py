"""The Google Business Profile, as Google's Places API shows it: reviews, rating, hours, photos, and the nearby
competitors for the same kind of business. Local SEO and reputation, weekly.

Optional. It needs the owner's Places API key (Google Cloud > APIs & Services > enable "Places API (New)" >
Credentials > Create API key; Google requires a billing card on the project). Text Search with rating, review count,
hours and website is Google's "Enterprise" level: 1,000 free requests a month, then about $35 per 1,000. This module
makes two requests per local site a week (the business itself, and its kind of business in its town), about 10 a
month per site, far below the free amount. Without a key nothing is called.

The business is found by its name and town, and only a result whose website is this site counts as its listing
(a same-name business elsewhere is never taken for it). The comparison search ("clothing store in Lahore") shows where
the listing stands among the first results, like a Maps search from the town centre would.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import httpx

from . import vault

API = "https://places.googleapis.com/v1/places:searchText"
KEY_REF = "places:key"
FIELDS = ",".join(f"places.{f}" for f in (
    "id", "displayName", "formattedAddress", "websiteUri", "rating", "userRatingCount", "primaryType",
    "regularOpeningHours", "businessStatus", "googleMapsUri", "photos"))
EVERY_DAYS = 7
FRESH_DAYS = 21          # the audit uses a snapshot at most this old
TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock here


class PlacesError(RuntimeError):
    pass


def key() -> str | None:
    return vault.get(KEY_REF)


def search(text: str, apikey: str, *, transport=None, page_size: int = 20) -> list[dict]:
    """Text Search (New): the places Google shows for a search, in Google's order."""
    try:
        with httpx.Client(timeout=30, transport=transport or TRANSPORT) as c:
            r = c.post(API, json={"textQuery": text, "pageSize": page_size},
                       headers={"X-Goog-Api-Key": apikey, "X-Goog-FieldMask": FIELDS})
    except httpx.HTTPError as exc:
        raise PlacesError(f"Google Places API unreachable ({type(exc).__name__})") from None
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        err = (data.get("error") or {}) if isinstance(data, dict) else {}
        raise PlacesError(f"Google Places refused the search: {err.get('message') or f'HTTP {r.status_code}'}"[:300])
    out = []
    for p in data.get("places") or []:
        out.append({"id": p.get("id"), "name": (p.get("displayName") or {}).get("text") or "",
                    "address": p.get("formattedAddress"), "website": p.get("websiteUri"), "rating": p.get("rating"),
                    "reviews": p.get("userRatingCount") or 0, "type": p.get("primaryType"),
                    "has_hours": bool(p.get("regularOpeningHours")), "status": p.get("businessStatus"),
                    "maps_url": p.get("googleMapsUri"), "photos": len(p.get("photos") or [])})
    return out


def _name_and_town(site) -> tuple[str, str | None]:
    from .localseo import places

    cfg = json.loads(site["config"] or "{}")
    name = (cfg.get("nap") or {}).get("name") or site["name"]
    towns = places(site)
    return name, towns[0] if towns else None


def check(conn: sqlite3.Connection, site, *, apikey: str | None = None, transport=None) -> dict:
    """Find the site's listing and compare it with the first results for its kind of business in its town."""
    from .hackwatch import same_site

    apikey = apikey or key()
    if not apikey:
        raise PlacesError("No Places API key yet: seo keys set places (or Setup > Free data keys).")
    name, town = _name_and_town(site)
    found = search(f"{name} {town}" if town else name, apikey, transport=transport, page_size=10)
    own = next((p for p in found if p["website"] and same_site(p["website"], site["base_url"])), None)
    query, rank, comps = None, None, []
    if own and own.get("type") and town:
        query = f"{own['type'].replace('_', ' ')} in {town}"
        results = search(query, apikey, transport=transport)
        rank = next((i + 1 for i, p in enumerate(results) if p["id"] == own["id"]), None)
        comps = [{"name": p["name"], "rating": p["rating"], "reviews": p["reviews"], "website": p["website"]}
                 for p in results if p["id"] != own["id"]][:5]
    snap = {"date": date.today().isoformat(), "place_id": own["id"] if own else None,
            "name": own["name"] if own else None, "rating": own["rating"] if own else None,
            "reviews": own["reviews"] if own else None, "status": own["status"] if own else None,
            "has_hours": int(own["has_hours"]) if own else None, "photos": own["photos"] if own else None,
            "maps_url": own["maps_url"] if own else None, "query": query, "rank": rank, "competitors": comps}
    with conn:
        conn.execute(
            """INSERT OR REPLACE INTO gbp_snapshots (site_id, date, place_id, name, rating, reviews, status, has_hours,
                   photos, maps_url, query, rank, competitors) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (site["id"], snap["date"], snap["place_id"], snap["name"], snap["rating"], snap["reviews"], snap["status"],
             snap["has_hours"], snap["photos"], snap["maps_url"], query, rank, json.dumps(comps)))
    return {**snap, "searched": f"{name} {town}" if town else name}


def latest(conn: sqlite3.Connection, site_id: int, *, offset: int = 0):
    return conn.execute("SELECT * FROM gbp_snapshots WHERE site_id = ? ORDER BY date DESC LIMIT 1 OFFSET ?",
                        (site_id, offset)).fetchone()


def alerts(conn: sqlite3.Connection, site) -> list[dict]:
    """Reputation alerts between the last two snapshots: rating down, reviews gone, listing not open."""
    now, before = latest(conn, site["id"]), latest(conn, site["id"], offset=1)
    out = []
    if now is None or not now["place_id"]:
        return out
    if now["status"] and now["status"] != "OPERATIONAL":
        out.append({"kind": "gbp_status", "severity": "high",
                    "message": f"Google Maps shows the business as {now['status'].replace('_', ' ').lower()}."})
    if before is not None and before["place_id"] == now["place_id"]:
        if before["rating"] and now["rating"] and now["rating"] <= before["rating"] - 0.2:
            out.append({"kind": "gbp_rating_down", "severity": "medium",
                        "message": f"Google rating fell from {before['rating']:.1f} to {now['rating']:.1f}: read the "
                                   "newest reviews and answer them."})
        if before["reviews"] and now["reviews"] is not None and now["reviews"] < before["reviews"]:
            out.append({"kind": "gbp_reviews_gone", "severity": "low",
                        "message": f"Google reviews went from {before['reviews']} to {now['reviews']} (Google removed "
                                   "some, or people deleted them)."})
    return out


def due(conn: sqlite3.Connection, site, *, today: date | None = None) -> bool:
    last = latest(conn, site["id"])
    today = today or date.today()
    return last is None or date.fromisoformat(last["date"]) <= today - timedelta(days=EVERY_DAYS)


def nightly(conn: sqlite3.Connection, site) -> dict | None:
    """Weekly, for local businesses, when the owner added a Places key. None when there is nothing to do."""
    from . import checks, launch, localseo

    if not key() or launch.preview_for(site) or not due(conn, site):
        return None
    crawl = checks.latest_crawl(conn, site["id"])
    home = conn.execute("""SELECT s.facts FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
                           WHERE s.crawl_id = ? AND p.url = ?""",
                        (crawl["id"], crawl["start_url"])).fetchone() if crawl else None
    if not localseo.is_local(site, json.loads(home["facts"] or "{}") if home and home["facts"] else {}):
        return None
    return check(conn, site)


def findings(conn: sqlite3.Connection, crawl, home_final: str) -> list:
    """Audit findings from the latest snapshot (checks.evaluate). Nothing before the first check."""
    from .checks import Finding

    snap = latest(conn, crawl["site_id"])
    if snap is None:
        return []
    when = datetime.fromisoformat(snap["date"]).replace(tzinfo=timezone.utc)
    if when < datetime.now(timezone.utc) - timedelta(days=FRESH_DAYS):
        return []
    if not snap["place_id"]:
        return [Finding("gbp_not_found", home_final)]
    out = []
    detail = {"listing": snap["name"], "maps": snap["maps_url"], "rating": snap["rating"], "reviews": snap["reviews"]}
    if snap["status"] and snap["status"] != "OPERATIONAL":
        out.append(Finding("gbp_not_operational", home_final, detail={**detail, "status": snap["status"]}))
    if not snap["has_hours"]:
        out.append(Finding("gbp_no_hours", home_final, detail=detail))
    comps = [c for c in json.loads(snap["competitors"] or "[]") if c.get("reviews")][:3]
    if len(comps) >= 2:
        typical = sorted(c["reviews"] for c in comps)[len(comps) // 2]
        if typical >= 10 and (snap["reviews"] or 0) < typical / 2:
            out.append(Finding("gbp_few_reviews", home_final, detail={
                **detail, "search": snap["query"], "your_place": snap["rank"],
                "nearby": [{"name": c["name"], "reviews": c["reviews"], "rating": c["rating"]} for c in comps]}))
    if snap["rating"] is not None and snap["rating"] < 4.0 and (snap["reviews"] or 0) >= 5:
        out.append(Finding("gbp_low_rating", home_final, detail=detail))
    if (snap["photos"] or 0) < 3:
        out.append(Finding("gbp_few_photos", home_final, detail={**detail, "photos": snap["photos"]}))
    return out
