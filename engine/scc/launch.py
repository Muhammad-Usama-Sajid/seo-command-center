"""Launch Mode: get a site ready before it has its domain, then follow its first 90 days in Google.

1. Preview. The site is added under its future address (https://youragency.com) and crawled from a
   preview: a local build (http://localhost:4321) or a staging copy. Pages are stored under the future
   URLs, so the audit, the inspector and the approval queue all work before the domain exists.
2. Checklist. Pass/fail launch items built from the audit, blockers first.
3. Went live. The owner records the launch day; from then on crawls use the real domain.
4. Discovery ladder. Each page climbs: live -> seen in Google -> top 30 -> top 10 -> first click,
   from Search Console data. Milestones instead of flat zero charts while a new site is still unknown.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from urllib.parse import urlsplit

import httpx

from . import audit, checks, sites
from .config import USER_AGENT, utcnow
from .crawler import Crawler, normalize_url, site_key

LADDER_DAYS = 90
RUNGS = [
    ("live", "Live on the domain"),
    ("seen", "Seen in Google"),
    ("top30", "Top 30"),
    ("top10", "Top 10"),
    ("click", "First click"),
]
MILESTONE_TEXT = {"seen": "First page seen in Google", "top30": "First page in the top 30",
                  "top10": "First page in the top 10", "click": "First click from Google"}
STUCK_DAYS = 21  # live this long without a single impression: worth a look


class LaunchError(ValueError):
    pass


# --------------------------------------------------------------------------- state

def state(site: sqlite3.Row) -> dict:
    return dict(json.loads(site["config"] or "{}").get("launch") or {})


def preview_for(site: sqlite3.Row) -> str | None:
    """The preview to crawl instead of the real domain, while the site is not live yet."""
    st = state(site)
    return None if st.get("launched_at") else st.get("preview_url")


def make_crawler(site: sqlite3.Row, **kwargs) -> Crawler:
    """The crawler for a site: from its preview in Launch Mode, otherwise from its address."""
    return Crawler(site["base_url"], preview_url=preview_for(site), **kwargs)


def check_preview(url: str, *, timeout: float = 6.0, transport: httpx.BaseTransport | None = None) -> dict:
    """Is the preview running? A local build is often stopped, and a crawl of it would only fail."""
    try:
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True,
                          transport=transport) as c:
            r = c.get(url)
    except httpx.HTTPError as exc:
        return {"ok": False, "url": url, "status": None,
                "error": f"Nothing answers at {url} ({type(exc).__name__}). Start the site's preview "
                         "(for example `npm run dev` or `npm run preview`) and try again."}
    ok = r.status_code < 400
    return {"ok": ok, "url": url, "status": r.status_code,
            "error": None if ok else f"The preview answered with error {r.status_code}.",
            "wordpress": bool(re.search(r"/wp-content/|/wp-includes/", r.text[:400_000]))}


def _future_address(address: str) -> str:
    address = (address or "").strip()
    if not address:
        raise LaunchError("Type the address the site will have, for example youragency.com")
    if not re.match(r"^https?://", address, re.I):
        address = "https://" + address
    url = normalize_url(address)
    host = urlsplit(url or "").hostname or ""
    if url and checks.dev_host(url, "https://placeholder.invalid/"):
        raise LaunchError(f"{host} is a development address. Type the real domain the site will have; "
                          "the local address goes in the preview field.")
    if not url or "." not in host:
        raise LaunchError(f"{address!r} does not look like a website address.")
    parts = urlsplit(url)
    return normalize_url(f"{parts.scheme}://{parts.netloc}/")


def _preview_address(preview: str) -> str:
    preview = (preview or "").strip()
    if not re.match(r"^https?://", preview, re.I):
        preview = "http://" + preview
    url = normalize_url(preview)
    if not url:
        raise LaunchError(f"{preview!r} is not a web address. Example: http://localhost:4321")
    parts = urlsplit(url)
    if parts.path not in ("", "/"):
        raise LaunchError("The preview must be the root of the site (http://localhost:4321, not .../about). "
                          "Sites served from a sub-folder are not supported yet.")
    return normalize_url(f"{parts.scheme}://{parts.netloc}/")


def start(conn: sqlite3.Connection, address: str, preview_url: str, *, name: str | None = None,
          kind: str | None = None, check: bool = True, transport: httpx.BaseTransport | None = None) -> dict:
    """Put a site in Launch Mode, adding it under its future address if it is new."""
    from .setup import _name_for

    future = _future_address(address)
    preview = _preview_address(preview_url)
    if site_key(future) == site_key(preview):
        raise LaunchError("The preview and the future address are the same. If the site is already live, "
                          "add it normally (Setup) instead.")
    existing = next((r for r in sites.list_sites(conn, clients=True) if normalize_url(r["base_url"]) == future), None)
    owner = preview_owner(conn, preview, other_than=existing["name"] if existing else None)
    if owner:
        raise _shared_preview_error(preview, owner)
    probe = check_preview(preview, transport=transport) if check else {"ok": None}
    if existing is None:
        taken = {r["name"] for r in sites.list_sites(conn, clients=True)}
        name = name or _name_for(urlsplit(future).hostname or "site", taken)
        if name in taken:
            raise LaunchError(f"There is already a site named {name!r}.")
        sites.add_site(conn, name, future, kind or ("wordpress" if probe.get("wordpress") else "custom"))
    else:
        name = existing["name"]
    site = sites.get_site(conn, name)
    old = state(site)
    sites.update_config(conn, name, launch={
        "preview_url": preview, "started_at": old.get("started_at") or utcnow(), "launched_at": None})
    audit.log(conn, "launch.start", site_id=site["id"], detail={"future": future, "preview": preview})
    return {"site": name, "base_url": future, "preview_url": preview, "new": existing is None, "preview": probe}


def preview_owner(conn: sqlite3.Connection, preview: str, *, other_than: str | None = None) -> str | None:
    """Another site in Launch Mode (not live yet) that reads this same preview address, or None. Two sites on one
    preview would each record the other's pages (a crawl reads whatever the preview serves)."""
    want = normalize_url(preview)
    for r in sites.list_sites(conn, clients=True):
        if r["name"] != other_than and normalize_url(preview_for(r) or "") == want:
            return r["name"]
    return None


def _shared_preview_error(preview: str, owner: str) -> LaunchError:
    return LaunchError(f"{preview} is already the preview of {owner!r}. Each site needs its own preview (another "
                       f"port, e.g. npm run preview -- --port 4322), or first take {owner!r} out of Launch Mode.")


def set_preview(conn: sqlite3.Connection, name: str, preview_url: str) -> dict:
    site = sites.get_site(conn, name)
    st = state(site)
    preview = _preview_address(preview_url)
    if site_key(preview) == site_key(site["base_url"]):
        raise LaunchError("The preview cannot be the site's own address.")
    owner = preview_owner(conn, preview, other_than=name)
    if owner:
        raise _shared_preview_error(preview, owner)
    st.update(preview_url=preview, started_at=st.get("started_at") or utcnow(), launched_at=None)
    sites.update_config(conn, name, launch=st)
    audit.log(conn, "launch.preview", site_id=site["id"], detail={"preview": preview})
    return st


def went_live(conn: sqlite3.Connection, name: str, on: str | None = None) -> dict:
    """The site is on its real domain now. Crawls stop using the preview; the ladder starts."""
    site = sites.get_site(conn, name)
    st = state(site)
    day = on or date.today().isoformat()
    try:
        if date.fromisoformat(day) > date.today():
            raise LaunchError("The launch day cannot be in the future.")
    except ValueError as exc:
        raise LaunchError(str(exc) if isinstance(exc, LaunchError) else f"{day!r} is not a date (YYYY-MM-DD).") from None
    st.update(launched_at=day, started_at=st.get("started_at") or utcnow())
    sites.update_config(conn, name, launch=st)
    audit.log(conn, "launch.live", site_id=site["id"], detail={"launched_at": day})
    return st


def stop(conn: sqlite3.Connection, name: str) -> None:
    """Leave Launch Mode entirely (no preview, no ladder)."""
    site = sites.get_site(conn, name)
    sites.update_config(conn, name, launch=None)
    audit.log(conn, "launch.stop", site_id=site["id"])


# --------------------------------------------------------------------------- checklist

# key, group, title, issue codes that make it fail, what to do
ITEMS: list[tuple[str, str, str, list[str], str]] = [
    ("home", "blocker", "Homepage loads", [], "The homepage must answer 200 with a web page."),
    ("robots", "blocker", "robots.txt lets Google in", ["robots_blocks_site", "robots_unreachable"],
     "Staging copies often ship 'Disallow: /'. Remove it before launch."),
    ("home_index", "blocker", "Homepage can be indexed", ["noindex_homepage"],
     "Remove the noindex tag (often a 'discourage search engines' setting left on from building)."),
    ("noindex", "blocker", "No leftover noindex", ["noindex_in_sitemap"],
     "Pages meant for Google must not carry noindex. Builders often add it to every page on staging."),
    ("dev", "blocker", "No links or tags to the preview address", ["dev_address"],
     "Set the site's base URL to the real domain in your site builder or CMS, then rebuild."),
    ("broken", "blocker", "No broken pages or links",
     ["broken_page", "server_error", "fetch_error", "broken_internal_link", "sitemap_lists_error"],
     "Fix or remove every link to a missing page."),
    ("titles", "blocker", "Every page has a title", ["missing_title"], "Give every page its own <title>."),
    ("placeholder", "blocker", "No placeholder text", ["lorem_ipsum"], "Replace all lorem ipsum with real copy."),
    ("sitemap", "blocker", "XML sitemap", ["sitemap_missing"], "Publish /sitemap.xml listing every page."),
    ("not_found", "blocker", "Missing pages return 404", ["soft_404"],
     "Unknown addresses must answer 404, or Google indexes empty 'not found' pages."),
    ("canonical", "blocker", "Canonicals point at your own pages",
     ["canonical_to_bad_url", "canonical_cross_domain", "multiple_canonicals"],
     "Each page's canonical should be its own address on the real domain."),
    ("https", "blocker", "Address uses https", [], "Plan the domain with a certificate (most hosts include one free)."),
    ("descriptions", "recommended", "Meta descriptions", ["missing_meta_description"],
     "A one-sentence description per page: it is the text under your link in Google."),
    ("h1", "recommended", "A main heading (H1) on every page", ["missing_h1"], "One clear H1 per page."),
    ("unique", "recommended", "Unique titles", ["duplicate_title"], "No two pages should share a title."),
    ("mobile", "recommended", "Works on phones", ["missing_viewport", "viewport_blocks_zoom", "viewport_fixed_width"],
     "Add <meta name=viewport content=\"width=device-width, initial-scale=1\">."),
    ("favicon", "recommended", "Favicon", ["favicon_missing"], "Google shows it next to your result."),
    ("social", "recommended", "Share previews (Open Graph)", ["missing_open_graph"],
     "og:title, og:description and og:image make links look right when shared."),
    ("entity", "recommended", "Business details for Google (schema)", ["homepage_no_entity_schema", "invalid_jsonld"],
     "Organization or LocalBusiness JSON-LD on the homepage."),
    ("trust", "recommended", "About, contact and privacy pages", ["no_about_page", "no_contact_page", "no_privacy_page"],
     "People and Google look for who is behind the site."),
    ("robots_sitemap", "recommended", "robots.txt lists the sitemap", ["robots_no_sitemap", "robots_missing"],
     "Add 'Sitemap: https://your-domain/sitemap.xml' to robots.txt."),
    ("speed", "recommended", "Speed tested and acceptable",
     ["speed_not_tested", "speed_score_low", "cwv_lcp_poor", "cwv_cls_poor"],
     "Run a speed test on the main pages (Page speed screen)."),
    ("cta", "recommended", "Calls to action on money pages", ["no_cta"],
     "Every service or pricing page needs a clear next step."),
    ("live", "after", "Live on the real domain", [], "After launch, the next check reads the real domain."),
    ("gsc", "after", "Search Console connected", [], "Setup screen: sign in with Google and add the site."),
    ("sitemap_sent", "after", "Sitemap sent to Google", [], "Setup sends it once Search Console is connected."),
    ("gsc_data", "after", "Search data arriving", [], "Google needs a few days after launch to show anything."),
]


# Checks that still work when every page is set to noindex.
SEEN_THROUGH_NOINDEX = {"home", "robots", "home_index", "noindex", "dev", "broken", "placeholder", "sitemap",
                        "not_found", "https", "speed", "trust", "robots_sitemap", "favicon", "mobile"}


def _latest(conn: sqlite3.Connection, site_id: int) -> sqlite3.Row | None:
    return checks.latest_crawl(conn, site_id)


def checklist(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    st = state(site)
    cfg = json.loads(site["config"] or "{}")
    launched = st.get("launched_at")
    crawl = _latest(conn, site["id"])
    facts = json.loads(crawl["site_facts"] or "{}") if crawl else {}
    open_by_code: dict[str, list[str]] = {}
    if crawl:
        for r in conn.execute(
                """SELECT i.code, COALESCE(p.url, i.subject, '') AS url FROM issues i
                   LEFT JOIN pages p ON p.id = i.page_id
                   WHERE i.site_id = ? AND i.resolved_at IS NULL ORDER BY p.url""", (site["id"],)):
            label = r["url"]
            if label.startswith("sitemap:"):
                label = f"sitemap.xml lists {label[8:]} addresses"
            elif label.startswith("robots:"):
                label = f"robots.txt points to a sitemap on {label[7:]}"
            if label:
                open_by_code.setdefault(r["code"], []).append(label)
            else:
                open_by_code.setdefault(r["code"], [])
                open_by_code.setdefault("_site_" + r["code"], []).append("")
    snaps = {}
    if crawl:
        snaps = {r["url"]: r for r in conn.execute(
            """SELECT p.url, s.status_code, s.content_type, s.final_url, s.meta_robots, s.x_robots_tag, s.error
               FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""", (crawl["id"],))}
    html = [r for r in snaps.values() if r["status_code"] == 200 and (r["content_type"] or "").startswith("text/html")
            and r["final_url"] == r["url"]]
    noindexed = [r["url"] for r in html
                 if any("noindex" in (v or "").lower() for v in (r["meta_robots"], r["x_robots_tag"]))]

    home = snaps.get(crawl["start_url"]) if crawl else None
    home_ok = bool(home) and home["status_code"] == 200 and not home["error"]
    # Most page checks only look at pages Google may index. With noindex everywhere (a staging setting)
    # they would pass without having looked at anything.
    mostly_noindex = bool(noindexed) and len(noindexed) * 2 >= len(html)

    items = []
    for key, group, title, codes, fix in ITEMS:
        item = {"key": key, "group": group, "title": title, "fix": fix, "count": 0, "examples": []}
        hits = [u for c in codes for u in open_by_code.get(c, [])]
        site_level = any(open_by_code.get("_site_" + c) for c in codes)
        if group == "after":
            item["state"] = "later" if not launched else "todo"
            if key == "live" and launched:
                live_crawl = conn.execute(
                    """SELECT * FROM crawl_runs WHERE site_id = ? AND status = 'done' AND finished_at >= ?
                       ORDER BY id DESC LIMIT 1""", (site["id"], launched)).fetchone()
                live_facts = json.loads(live_crawl["site_facts"] or "{}") if live_crawl else {}
                home = conn.execute(
                    """SELECT s.status_code FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
                       WHERE s.crawl_id = ? AND p.url = ?""",
                    (live_crawl["id"], live_crawl["start_url"])).fetchone() if live_crawl else None
                if live_crawl and not live_facts.get("preview"):
                    item["state"] = "pass" if home and home["status_code"] == 200 else "fail"
                    item["detail"] = (f"Checked {live_crawl['finished_at'][:10]}." if item["state"] == "pass"
                                      else "The real domain did not answer with the homepage. Check DNS and hosting.")
            elif key == "gsc" and site["gsc_property"]:
                item.update(state="pass", detail=site["gsc_property"])
            elif key == "sitemap_sent" and cfg.get("gsc_sitemap"):
                item.update(state="pass", detail=cfg["gsc_sitemap"].get("url"))
            elif key == "gsc_data":
                until = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site["id"],)).fetchone()[0]
                if until:
                    item.update(state="pass", detail=f"Data until {until}.")
            items.append(item)
            continue
        if crawl is None:
            item["state"] = "unknown"
        elif key != "home" and not home_ok:
            item.update(state="unknown", detail="Fix the homepage first: nothing else can be checked without it.")
        elif mostly_noindex and key not in SEEN_THROUGH_NOINDEX:
            item.update(state="unknown", detail="Checked once noindex is removed: these checks only look at "
                                                "pages Google is allowed to index.")
        elif key == "home":
            item["state"] = "pass" if home_ok else "fail"
            if not home_ok:
                item["detail"] = (home["error"] if home and home["error"] else
                                  f"Answered {home['status_code']}." if home else "Not reached.")
        elif key == "https":
            item["state"] = "pass" if site["base_url"].startswith("https://") else "fail"
        elif key == "noindex":
            # Every page noindexed (a staging setting) is a blocker even without a sitemap.
            hits = sorted(set(hits) | (set(noindexed) if len(noindexed) * 2 >= max(len(html), 1) else set()))
            item["state"] = "fail" if hits else ("warn" if noindexed else "pass")
            if noindexed and not hits:
                item["detail"] = f"{len(noindexed)} page(s) set to noindex. Fine if they are meant to stay out of Google."
                hits = noindexed
        else:
            fail = "fail" if group == "blocker" else "warn"
            item["state"] = fail if hits or site_level else "pass"
        item["count"] = len(hits)
        item["examples"] = hits[:8]
        items.append(item)

    blockers = [i for i in items if i["group"] == "blocker" and i["state"] in ("fail", "unknown")]
    return {
        "items": items,
        "blockers_open": len(blockers),
        "ready": crawl is not None and not blockers,
        "crawl": {"id": crawl["id"], "finished_at": crawl["finished_at"], "pages": crawl["pages_crawled"],
                  "from_preview": facts.get("preview")} if crawl else None,
    }


# --------------------------------------------------------------------------- discovery ladder

def _days_since(day: str) -> int:
    return (date.today() - date.fromisoformat(day[:10])).days


def ladder(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    st = state(site)
    launched = st.get("launched_at")
    if not launched:
        return {"started": False}
    day_n = _days_since(launched)
    # Pages: the indexable HTML pages of the latest crawl, plus any page Google already shows.
    crawl = _latest(conn, site["id"])
    pages: dict[str, dict] = {}
    if crawl:
        for r in conn.execute(
                """SELECT p.url, s.status_code, s.content_type, s.final_url, s.meta_robots, s.x_robots_tag
                   FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""", (crawl["id"],)):
            if (r["status_code"] == 200 and (r["content_type"] or "").startswith("text/html") and r["final_url"] == r["url"]
                    and not any("noindex" in (v or "").lower() for v in (r["meta_robots"], r["x_robots_tag"]))):
                pages[r["url"]] = {"url": r["url"], "rungs": dict.fromkeys(k for k, _ in RUNGS)}
    # live: first crawl of the real domain (not the preview) after launch that found the page answering 200.
    for r in conn.execute(
            """SELECT p.url, MIN(c.finished_at) AS first FROM crawl_snapshots s
               JOIN crawl_runs c ON c.id = s.crawl_id JOIN pages p ON p.id = s.page_id
               WHERE c.site_id = ? AND c.status = 'done' AND c.finished_at >= ? AND s.status_code = 200
                 AND COALESCE(json_extract(c.site_facts, '$.preview'), '') = ''
               GROUP BY p.url""", (site["id"], launched)):
        if r["url"] in pages:
            pages[r["url"]]["rungs"]["live"] = r["first"][:10]
    gsc_rows = conn.execute(
        """SELECT page,
                  MIN(CASE WHEN impressions > 0 THEN date END) AS seen,
                  MIN(CASE WHEN impressions > 0 AND position <= 30 THEN date END) AS top30,
                  MIN(CASE WHEN impressions > 0 AND position <= 10 THEN date END) AS top10,
                  MIN(CASE WHEN clicks > 0 THEN date END) AS click,
                  MIN(CASE WHEN impressions > 0 THEN position END) AS best,
                  SUM(CASE WHEN query = '' THEN impressions ELSE 0 END) AS impressions,
                  SUM(CASE WHEN query = '' THEN clicks ELSE 0 END) AS clicks
           FROM gsc_metrics WHERE site_id = ? AND date >= ? GROUP BY page""", (site["id"], launched)).fetchall()
    for g in gsc_rows:
        url = normalize_url(g["page"]) or g["page"]
        p = pages.setdefault(url, {"url": url, "rungs": dict.fromkeys(k for k, _ in RUNGS)})
        for k in ("seen", "top30", "top10", "click"):
            p["rungs"][k] = g[k]
        if g["seen"] and not p["rungs"]["live"]:
            p["rungs"]["live"] = g["seen"]  # Google showed it, so it was live
        p.update(best_position=round(g["best"], 1) if g["best"] is not None else None,
                 impressions=g["impressions"] or 0, clicks=g["clicks"] or 0)

    order = [k for k, _ in RUNGS]
    out_pages = []
    for p in pages.values():
        p.setdefault("best_position", None)
        p.setdefault("impressions", 0)
        p.setdefault("clicks", 0)
        reached = [k for k in order if p["rungs"][k]]
        p["step"] = reached[-1] if reached else None
        p["hint"] = None
        live_day = p["rungs"]["live"]
        if live_day and not p["rungs"]["seen"] and _days_since(live_day) >= STUCK_DAYS:
            p["hint"] = (f"Live {_days_since(live_day)} days and Google has not shown it once. Check it in the Page "
                         "inspector, link to it from a page Google already shows, and ask for indexing in Search Console.")
        elif p["rungs"]["top30"] and not p["rungs"]["top10"] and p["impressions"] >= 50:
            p["hint"] = "On pages 2-3 of Google: improve the content and add internal links to move it up."
        out_pages.append(p)
    out_pages.sort(key=lambda p: (-(order.index(p["step"]) if p["step"] else -1), -p["impressions"], p["url"]))

    counts = {k: sum(1 for p in out_pages if p["rungs"][k]) for k in order}
    milestones = []
    for k, label in RUNGS[1:]:
        firsts = [(p["rungs"][k], p["url"]) for p in out_pages if p["rungs"][k]]
        if firsts:
            d, url = min(firsts)
            milestones.append({"rung": k, "label": label, "text": MILESTONE_TEXT[k], "date": d,
                               "day": (date.fromisoformat(d) - date.fromisoformat(launched)).days, "url": url})
    milestones.sort(key=lambda m: (m["date"], order.index(m["rung"])))
    has_gsc = bool(site["gsc_property"])
    data_until = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site["id"],)).fetchone()[0]
    return {"started": True, "launched_at": launched, "day": day_n, "days": LADDER_DAYS,
            "done": day_n >= LADDER_DAYS, "rungs": [{"key": k, "label": l, "pages": counts[k]} for k, l in RUNGS],
            "total": len(out_pages), "pages": out_pages, "milestones": milestones,
            "gsc_connected": has_gsc, "data_until": data_until}


# --------------------------------------------------------------------------- everything for the screen

def overview(conn: sqlite3.Connection, name: str, *, probe: bool = True) -> dict:
    site = sites.get_site(conn, name)
    st = state(site)
    mode = "off" if not st else ("live" if st.get("launched_at") else "preview")
    out = {"site": name, "base_url": site["base_url"], "mode": mode, "state": st}
    if mode == "off":
        return out
    if mode == "preview" and probe and st.get("preview_url"):
        out["preview"] = check_preview(st["preview_url"], timeout=3)
    out["checklist"] = checklist(conn, site)
    out["ladder"] = ladder(conn, site)
    return out


def ensure_preview_running(site: sqlite3.Row, conn: sqlite3.Connection | None = None) -> None:
    """Raise LaunchError when the site is in Launch Mode and its preview is not answering, or (given the caller's
    connection) when another site uses the same preview. A crawl of a stopped preview would only record a wall of
    fetch errors; one of a shared preview would record the other site's pages."""
    preview = preview_for(site)
    if preview:
        owner = preview_owner(conn, preview, other_than=site["name"]) if conn is not None else None
        if owner:  # set up like this before the check existed: refuse rather than record the other site's pages
            raise LaunchError(f"Launch Mode: {preview} is also the preview of {owner!r}, so a crawl would read "
                              f"whichever site is running there. Give one of them its own preview address "
                              f"(Launch screen), or take one out of Launch Mode.")
        probe = check_preview(preview, timeout=5)
        if not probe["ok"]:
            raise LaunchError(f"Launch Mode: {probe['error']}")
