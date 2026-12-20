"""Local SEO: what a business that serves one town or area needs to show up in local searches and Google Maps.

Only for local businesses: the business profile says local service, bookings or "visit in person", or (without a
profile) the homepage's structured data names a LocalBusiness with an address. The places come from the profile's
"Area served" and the NAP city (``seo site nap``). Free, no AI, no accounts:

- audit checks (``findings``): the homepage title and H1 name the place; LocalBusiness structured data (the exact
  type, e.g. Dentist) on the homepage; a link to the Google Business Profile or Maps listing; an address or a map
  for businesses people visit;
- the local page planner (``page_ideas``, ``seo local pages``): places people already search for with the
  business (Search Console queries that name a place, or "near me") that have no page of their own. One honest page
  per place with real facts for it (staff, projects, prices, reviews, directions there) helps; copies with only the
  town name changed are what Google calls scaled content abuse, so each idea lists the facts the page needs.

Google Business Profile itself (reviews, posts, opening hours) needs Google's approval for its API; it is not used.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from urllib.parse import urlsplit

LOCAL_KINDS = {"local_service", "booking"}
NOT_LOCAL_KINDS = {"shop", "saas", "publisher"}
MAPS_LINK = re.compile(r"^https?://(?:www\.)?(?:google\.[a-z.]+/maps|maps\.google\.[a-z.]+|maps\.app\.goo\.gl|"
                       r"goo\.gl/maps|g\.page|business\.google\.com|g\.co/kgs|share\.google)", re.I)
CONTACT_PATH = re.compile(r"/(contact|contact-us|visit|location|locations|find-us|directions|about)(/|$)", re.I)
NEAR_ME = re.compile(r"\bnear me\b|\bnearby\b", re.I)
PAGE_FACTS = ["what you do there (services, prices, opening hours if different)",
              "real proof from there: projects, photos, reviews from customers in that place",
              "how to reach you from there (travel time, parking, the areas you cover)",
              "a person: who serves that area"]


def _profile(site) -> dict:
    cfg = json.loads(site["config"] or "{}")
    return cfg.get("business") or {}


def places(site) -> list[str]:
    """The town(s) or area(s) the business serves: profile "Area served" (comma list) plus the NAP city."""
    cfg = json.loads(site["config"] or "{}")
    raw = [(cfg.get("business") or {}).get("area") or "", (cfg.get("nap") or {}).get("city") or ""]
    out: list[str] = []
    for part in re.split(r"[,;/\n]|\band\b", " , ".join(raw)):
        p = re.sub(r"\s+", " ", part).strip(" .-")
        p = re.sub(r"^(?:in|around|across|all of|greater|the)\s+", "", p, flags=re.I)
        if 2 <= len(p) <= 40 and not re.search(r"\d|worldwide|online|international|nationwide|anywhere", p, re.I):
            if p.lower() not in {x.lower() for x in out}:
                out.append(p)
    return out[:20]


def is_local(site, home_facts: dict | None = None) -> bool:
    prof = _profile(site)
    if prof.get("kind") in LOCAL_KINDS or prof.get("main_action") == "visit":
        return True
    if prof.get("kind") in NOT_LOCAL_KINDS or prof.get("main_action") in ("read", "buy", "signup", "subscribe"):
        return False
    from .schema_rules import LOCAL_BUSINESS_TYPES

    for b in (home_facts or {}).get("businesses") or []:
        types = b.get("type") if isinstance(b.get("type"), list) else [b.get("type")]
        if set(types) & LOCAL_BUSINESS_TYPES and b.get("street"):
            return True
    return False


def _mentions(text: str, place: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(place)}(?!\w)", text or "", re.I))


def findings(conn: sqlite3.Connection, crawl, html, home_final: str) -> list:
    """Local audit findings (checks.evaluate). Nothing for sites that are not local businesses."""
    from .checks import Finding
    from .schema_rules import LOCAL_BUSINESS_TYPES, ORGANIZATION_TYPES

    site = conn.execute("SELECT * FROM sites WHERE id = ?", (crawl["site_id"],)).fetchone()
    facts = {r["url"]: json.loads(r["facts"] or "{}") for r in html}
    home = next((r for r in html if r["url"] == home_final), None)
    hf = facts.get(home_final) or {}
    if site is None or home is None or not is_local(site, hf):
        return []
    out = []
    where = places(site)
    head = f"{home['title'] or ''} {home['h1'] or ''}"
    if where and not any(_mentions(head, p) for p in where):
        out.append(Finding("local_place_not_in_title", home_final, detail={
            "title": home["title"], "h1": home["h1"], "places": where[:5]}))
    types = set(hf.get("schema_types") or [])
    if types & ORGANIZATION_TYPES and not types & LOCAL_BUSINESS_TYPES:  # none at all: homepage_no_entity_schema
        out.append(Finding("local_business_schema_missing", home_final, detail={"schema_types": sorted(types)}))
    maps = [r["to_url"] for r in conn.execute(
        "SELECT DISTINCT to_url FROM links WHERE crawl_id = ? AND internal = 0", (crawl["id"],)) if MAPS_LINK.match(r["to_url"])]
    same_as = [u for f in facts.values() for b in f.get("businesses") or [] for u in (b.get("same_as") or [])
               if isinstance(u, str) and MAPS_LINK.match(u)]
    if not maps and not same_as:
        out.append(Finding("local_no_maps_link", home_final))
    prof = _profile(site)
    visited = prof.get("main_action") == "visit" or prof.get("kind") == "booking"
    if visited:
        pages = [u for u in facts if u == home_final or CONTACT_PATH.search(urlsplit(u).path)]
        shown = any(facts[u].get("streets") or any(b.get("street") for b in facts[u].get("businesses") or [])
                    for u in pages)
        if not shown and not maps:
            out.append(Finding("local_no_address", home_final, detail={"pages_checked": pages[:10]}))
    return out


def page_ideas(conn: sqlite3.Connection, site, *, days: int = 90, limit: int = 20) -> dict:
    """Places people search for with the business that have no page of their own, from Search Console."""
    from . import checks

    where = places(site)
    crawl = checks.latest_crawl(conn, site["id"])
    pages = []
    if crawl:
        pages = [dict(r) for r in conn.execute(
            """SELECT p.url, s.title, s.h1 FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
               WHERE s.crawl_id = ? AND s.status_code = 200""", (crawl["id"],))]

    def page_for(place: str) -> str | None:
        slug = re.sub(r"[^a-z0-9]+", "-", place.lower()).strip("-")
        for p in pages:
            if slug and slug in urlsplit(p["url"]).path.lower():
                return p["url"]
            if p["url"].rstrip("/") != site["base_url"].rstrip("/") and _mentions(f"{p['title'] or ''} {p['h1'] or ''}", place):
                return p["url"]
        return None

    queries = conn.execute(
        """SELECT query, SUM(impressions) imp, SUM(clicks) clicks FROM gsc_metrics
           WHERE site_id = ? AND query != '' AND date >= date('now', ?) GROUP BY query""",
        (site["id"], f"-{days} days")).fetchall()
    by_place: dict[str, dict] = defaultdict(lambda: {"impressions": 0, "clicks": 0, "queries": []})
    near_me = {"impressions": 0, "queries": []}
    for q in queries:
        hit = next((p for p in where if _mentions(q["query"], p)), None)
        if hit:
            x = by_place[hit]
            x["impressions"] += q["imp"] or 0
            x["clicks"] += q["clicks"] or 0
            x["queries"].append((q["query"], q["imp"] or 0))
        elif NEAR_ME.search(q["query"]):
            near_me["impressions"] += q["imp"] or 0
            near_me["queries"].append((q["query"], q["imp"] or 0))
    ideas, covered = [], []
    for place in where:
        existing = page_for(place)
        demand = by_place.get(place)
        item = {"place": place, "impressions": demand["impressions"] if demand else 0,
                "clicks": demand["clicks"] if demand else 0,
                "queries": [q for q, _ in sorted(demand["queries"], key=lambda x: -x[1])[:5]] if demand else []}
        if existing:
            covered.append({**item, "page": existing})
        else:
            ideas.append({**item, "needs": PAGE_FACTS})
    ideas.sort(key=lambda i: -i["impressions"])
    return {"places": where, "has_search_data": bool(queries), "ideas": ideas[:limit], "covered": covered,
            "near_me": {"impressions": near_me["impressions"],
                        "queries": [q for q, _ in sorted(near_me["queries"], key=lambda x: -x[1])[:5]]},
            "rule": "Make a page only for a place where you have real facts for it. Pages that only swap the town "
                    "name are scaled content abuse in Google's spam policies and can pull the whole site down."}
