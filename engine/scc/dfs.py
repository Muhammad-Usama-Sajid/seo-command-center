"""DataForSEO add-on features beyond keyword volumes: weekly Google rank tracking with AI Overview citations, a Maps rank
grid for local clients, keyword ideas, competitors' referring domains, and ChatGPT / Google AI answers that mention the
site (LLM Mentions). All go through the same hard monthly cap as the rest of the paid data (paid.py). Scheduled work
uses DataForSEO's standard queue (posted one night, collected the next), about a third of the live price.

Without DataForSEO the tool uses Search Console positions, Google autocomplete ideas, imported backlink exports and
manually recorded AI answers.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, timedelta
from urllib.parse import urlsplit

import httpx

from . import audit, paid, vault
from .config import utcnow

API = paid.API
PROVIDER = paid.PROVIDER
# Upper-bound estimates in USD (standard queue), checked against the cap before each call.
EST = {"rank_page": 0.0012 * 2, "maps_point": 0.0012, "ideas": 0.012 + 0.00012 * 1000,
       "llm_mentions": 0.10 + 0.001 * 100}
NOT_READY = {40601, 40602}


def _auth() -> tuple[str, str]:
    login, _, password = (vault.get(paid.AUTH_REF) or "").partition(":")
    return login, password


def _request(conn, method: str, path: str, payload=None, *, estimate: float, actor: str, what: str) -> dict:
    if estimate > 0:
        paid.guard(conn, PROVIDER, estimate, key_ref=paid.AUTH_REF, label="DataForSEO")
    elif not vault.get(paid.AUTH_REF):  # free calls (results, balance) only need the login
        raise paid.PaidError("DataForSEO is not connected. Add the login on the Add-ons screen.")
    with httpx.Client(timeout=150, transport=paid.TRANSPORT, auth=_auth()) as c:
        r = c.request(method, f"{API}/{path}", json=payload)
    if r.status_code == 401:
        raise paid.PaidError("DataForSEO refused the login (check it on the Add-ons screen).")
    if r.status_code == 402:
        raise paid.PaidError("DataForSEO: the account balance is empty. Top it up at app.dataforseo.com.")
    if r.status_code != 200:
        raise paid.PaidError(f"DataForSEO answered HTTP {r.status_code}.")
    data = r.json()
    cost = float(data.get("cost") or 0.0)
    if cost:
        paid.charge(conn, PROVIDER, cost, actor=actor, detail={"task": what, "endpoint": path})
    if data.get("status_code") in (40200, 40210):
        raise paid.PaidError("DataForSEO: insufficient funds. Top up the account balance.")
    if data.get("status_code") != 20000:
        raise paid.PaidError(f"DataForSEO: {data.get('status_message') or 'unknown error'}")
    return data


def _location(site: sqlite3.Row) -> tuple[int, str]:
    cfg = json.loads(site["config"] or "{}")
    country = (cfg.get("paid") or {}).get("country") or "us"
    lang = (cfg.get("paid") or {}).get("language") or "en"
    return paid._locale(country, lang)


def _domain(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


# --------------------------------------------------------------------------- rank tracking (weekly, standard queue)

def tracking_keywords(conn: sqlite3.Connection, site: sqlite3.Row, limit: int = 100) -> list[str]:
    """The owner's tracked keywords first, then the searches that bring the most impressions."""
    kws = [r[0] for r in conn.execute("SELECT query FROM tracked_keywords WHERE site_id = ? ORDER BY id", (site["id"],))]
    for r in conn.execute(
            """SELECT query, SUM(impressions) i FROM gsc_metrics WHERE site_id = ? AND query != ''
               AND date >= date('now', '-35 days') GROUP BY query ORDER BY i DESC LIMIT ?""", (site["id"], limit)):
        if r[0] not in kws:
            kws.append(r[0])
    return kws[:limit]


def post_rank_tasks(conn: sqlite3.Connection, site: sqlite3.Row, *, keywords: list[str] | None = None,
                    devices: tuple[str, ...] = ("desktop", "mobile"), depth: int = 10, ai_overview: bool = False,
                    actor: str = "scheduler") -> dict:
    if not vault.get(paid.AUTH_REF):
        raise paid.PaidError("DataForSEO is not connected. Add the login on the Add-ons screen.")
    loc, lang = _location(site)
    kws = keywords if keywords is not None else tracking_keywords(conn, site)
    if not kws:
        return {"posted": 0, "note": "No keywords: track some, or connect Search Console."}
    pages = max(1, math.ceil(depth / 10))
    tasks = [{"keyword": k, "location_code": loc, "language_code": lang, "device": d, "depth": depth,
              "load_async_ai_overview": ai_overview, "tag": f"rank|{site['id']}|{d}"} for k in kws for d in devices]
    posted = 0
    for i in range(0, len(tasks), 100):
        chunk = tasks[i:i + 100]
        est = len(chunk) * EST["rank_page"] * pages * (2 if ai_overview else 1)
        data = _request(conn, "POST", "serp/google/organic/task_post", chunk, estimate=est, actor=actor, what="rank_post")
        with conn:
            for t in data.get("tasks") or []:
                if t.get("status_code") == 20100 and t.get("id"):
                    d = t.get("data") or {}
                    conn.execute("""INSERT OR IGNORE INTO paid_tasks (id, provider, kind, site_id, keyword, device, posted_at, status)
                                    VALUES (?, ?, 'rank', ?, ?, ?, ?, 'posted')""",
                                 (t["id"], PROVIDER, site["id"], d.get("keyword"), d.get("device"), utcnow()))
                    posted += 1
    audit.log(conn, "dfs.rank_post", site_id=site["id"], actor=actor, detail={"tasks": posted})
    return {"posted": posted}


def parse_rank(site_url: str, result: dict) -> dict:
    """Our position, the AI Overview (if any) and whether it cites us, from one advanced SERP result."""
    ours = _domain(site_url)
    items = result.get("items") or []
    pos = url = None
    top = []
    ai_sources: list[str] = []
    ai = "ai_overview" in (result.get("item_types") or []) or any(i.get("type") == "ai_overview" for i in items)
    for i in items:
        if i.get("type") == "organic":
            dom = (i.get("domain") or "").lower().removeprefix("www.")
            if len(top) < 10:
                top.append([i.get("rank_absolute"), dom])
            if pos is None and (dom == ours or dom.endswith("." + ours)):
                pos, url = i.get("rank_absolute"), i.get("url")
        elif i.get("type") == "ai_overview":
            refs = list(i.get("references") or [])
            for el in i.get("items") or []:
                refs += el.get("references") or []
            ai_sources += [(r.get("domain") or _domain(r.get("url") or "")).lower().removeprefix("www.") for r in refs]
    ai_sources = list(dict.fromkeys(d for d in ai_sources if d))
    return {"position": pos, "url": url, "ai_overview": ai, "ai_sources": ai_sources,
            "ai_cited": any(d == ours or d.endswith("." + ours) for d in ai_sources), "top": top}


def collect(conn: sqlite3.Connection, *, actor: str = "scheduler") -> dict:
    """Fetch results of posted rank and Maps tasks that are ready (fetching results is free)."""
    open_tasks = {r["id"]: r for r in conn.execute("SELECT * FROM paid_tasks WHERE collected_at IS NULL")}
    if not open_tasks or not vault.get(paid.AUTH_REF):
        return {"collected": 0}
    got = 0
    for kind, ready_path, get_path in (("rank", "serp/google/organic/tasks_ready", "serp/google/organic/task_get/advanced"),
                                       ("maps", "serp/google/maps/tasks_ready", "serp/google/maps/task_get/advanced")):
        if not any(t["kind"] == kind for t in open_tasks.values()):
            continue
        ready = _request(conn, "GET", ready_path, estimate=0, actor=actor, what=f"{kind}_ready")
        ids = [r.get("id") for t in ready.get("tasks") or [] for r in (t.get("result") or []) if r.get("id") in open_tasks]
        for tid in ids:
            data = _request(conn, "GET", f"{get_path}/{tid}", estimate=0, actor=actor, what=f"{kind}_get")
            task = (data.get("tasks") or [{}])[0]
            if task.get("status_code") in NOT_READY:
                continue
            row = open_tasks[tid]
            site = conn.execute("SELECT * FROM sites WHERE id = ?", (row["site_id"],)).fetchone()
            result = (task.get("result") or [{}])[0] or {}
            day = date.today().isoformat()
            with conn:
                if kind == "rank" and site is not None:
                    p = parse_rank(site["base_url"], result)
                    conn.execute("""INSERT OR REPLACE INTO serp_ranks (site_id, date, keyword, device, position, url, ai_overview,
                                    ai_cited, ai_sources, top) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                 (site["id"], day, row["keyword"], row["device"] or "desktop", p["position"], p["url"],
                                  int(p["ai_overview"]), int(p["ai_cited"]), json.dumps(p["ai_sources"]), json.dumps(p["top"])))
                elif kind == "maps" and site is not None:
                    p = parse_maps(site, result)
                    conn.execute("""INSERT OR REPLACE INTO maps_ranks (site_id, date, keyword, point, coordinate, position, top)
                                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                                 (site["id"], day, row["keyword"], row["point"], row["coordinate"], p["position"],
                                  json.dumps(p["top"])))
                conn.execute("UPDATE paid_tasks SET collected_at = ?, status = ? WHERE id = ?",
                             (utcnow(), str(task.get("status_code")), tid))
            got += 1
    return {"collected": got}


def ranks(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    """Latest tracked positions with the change since the previous check, and AI Overview presence."""
    dates = [r[0] for r in conn.execute("SELECT DISTINCT date FROM serp_ranks WHERE site_id = ? ORDER BY date DESC LIMIT 2",
                                         (site["id"],))]
    if not dates:
        return {"rows": [], "date": None}
    prev = {(r["keyword"], r["device"]): r["position"] for r in conn.execute(
        "SELECT keyword, device, position FROM serp_ranks WHERE site_id = ? AND date = ?", (site["id"], dates[-1]))} \
        if len(dates) > 1 else {}
    rows = []
    for r in conn.execute("SELECT * FROM serp_ranks WHERE site_id = ? AND date = ? ORDER BY keyword, device",
                          (site["id"], dates[0])):
        before = prev.get((r["keyword"], r["device"]))
        rows.append({"keyword": r["keyword"], "device": r["device"], "position": r["position"], "url": r["url"],
                     "previous": before, "ai_overview": bool(r["ai_overview"]), "ai_cited": bool(r["ai_cited"]),
                     "ai_sources": json.loads(r["ai_sources"] or "[]"), "top": json.loads(r["top"] or "[]")})
    with_ai = [x for x in rows if x["ai_overview"]]
    return {"date": dates[0], "previous_date": dates[1] if len(dates) > 1 else None, "rows": rows,
            "ai_overview_share": round(len(with_ai) / len(rows), 3) if rows else None,
            "ai_cited": sum(1 for x in with_ai if x["ai_cited"])}


# --------------------------------------------------------------------------- Maps grid

def grid_points(lat: float, lng: float, size: int = 5, spacing_km: float = 1.0) -> list[tuple[str, float, float]]:
    """A size x size grid centred on the business, spacing_km apart (1 km in a city, 2-3 km in suburbs)."""
    out = []
    half = (size - 1) / 2
    for row in range(size):
        for col in range(size):
            dlat = (row - half) * spacing_km / 111.0
            dlng = (col - half) * spacing_km / (111.0 * max(0.1, math.cos(math.radians(lat))))
            out.append((f"{row},{col}", round(lat + dlat, 7), round(lng + dlng, 7)))
    return out


def post_maps_grid(conn: sqlite3.Connection, site: sqlite3.Row, keyword: str, *, lat: float, lng: float, size: int = 5,
                   spacing_km: float = 1.0, actor: str = "scheduler") -> dict:
    loc, lang = _location(site)
    pts = grid_points(lat, lng, size, spacing_km)
    tasks = [{"keyword": keyword, "location_coordinate": f"{a},{b},14z", "language_code": lang, "depth": 20,
              "tag": f"maps|{site['id']}|{p}"} for p, a, b in pts]
    data = _request(conn, "POST", "serp/google/maps/task_post", tasks, estimate=len(tasks) * EST["maps_point"],
                    actor=actor, what="maps_post")
    posted = 0
    coords = {f"{a},{b},14z": p for p, a, b in pts}
    with conn:
        for t in data.get("tasks") or []:
            if t.get("status_code") == 20100 and t.get("id"):
                coord = (t.get("data") or {}).get("location_coordinate")
                conn.execute("""INSERT OR IGNORE INTO paid_tasks (id, provider, kind, site_id, keyword, point, coordinate,
                                posted_at, status) VALUES (?, ?, 'maps', ?, ?, ?, ?, ?, 'posted')""",
                             (t["id"], PROVIDER, site["id"], keyword, coords.get(coord, "?"), coord, utcnow()))
                posted += 1
    return {"posted": posted, "points": len(pts)}


def parse_maps(site: sqlite3.Row, result: dict) -> dict:
    ours = _domain(site["base_url"])
    name = (json.loads(site["config"] or "{}").get("nap") or {}).get("name", "").lower()
    pos, top = None, []
    for i in result.get("items") or []:
        if i.get("type") != "maps_search":
            continue
        dom = (i.get("domain") or "").lower().removeprefix("www.")
        rating = i.get("rating") or {}
        if len(top) < 5:
            top.append([i.get("rank_group"), i.get("title"), rating.get("value"), rating.get("votes_count")])
        if pos is None and ((dom and (dom == ours or dom.endswith("." + ours)))
                            or (name and name in (i.get("title") or "").lower())):
            pos = i.get("rank_group")
    return {"position": pos, "top": top}


def maps_report(conn: sqlite3.Connection, site: sqlite3.Row) -> list[dict]:
    """Per keyword, the latest grid: share of points in the top 3 / top 10, average rank (20+ counted as 21)."""
    out = []
    for kw in [r[0] for r in conn.execute("SELECT DISTINCT keyword FROM maps_ranks WHERE site_id = ?", (site["id"],))]:
        d = conn.execute("SELECT MAX(date) FROM maps_ranks WHERE site_id = ? AND keyword = ?", (site["id"], kw)).fetchone()[0]
        pts = [dict(r) for r in conn.execute("SELECT point, position, top FROM maps_ranks WHERE site_id = ? AND keyword = ? "
                                              "AND date = ? ORDER BY point", (site["id"], kw, d))]
        ranks_ = [p["position"] or 21 for p in pts]
        out.append({"keyword": kw, "date": d, "points": [{"point": p["point"], "position": p["position"]} for p in pts],
                    "top3_share": round(sum(1 for r in ranks_ if r <= 3) / len(ranks_), 2) if ranks_ else None,
                    "top10_share": round(sum(1 for r in ranks_ if r <= 10) / len(ranks_), 2) if ranks_ else None,
                    "average": round(sum(ranks_) / len(ranks_), 1) if ranks_ else None,
                    "competitors": json.loads(pts[len(pts) // 2]["top"] or "[]") if pts else []})
    return out


# --------------------------------------------------------------------------- live endpoints

def keyword_ideas(conn: sqlite3.Connection, site: sqlite3.Row | None, seeds: list[str], *, country: str = "us",
                  lang: str = "en", limit: int = 300, actor: str) -> list[dict]:
    loc, language = paid._locale(country, lang)
    seeds = [s.strip() for s in seeds if s.strip()][:200]
    est = 0.012 + 0.00012 * limit
    data = _request(conn, "POST", "dataforseo_labs/google/keyword_ideas/live",
                    [{"keywords": seeds, "location_code": loc, "language_code": language, "limit": limit}],
                    estimate=est, actor=actor, what="keyword_ideas")
    res = ((data.get("tasks") or [{}])[0].get("result") or [{}])[0] or {}
    out = []
    locale = f"{language}-{country}".lower()
    with conn:
        for i in res.get("items") or []:
            ki, kp = i.get("keyword_info") or {}, i.get("keyword_properties") or {}
            row = {"keyword": i.get("keyword"), "volume": ki.get("search_volume"), "cpc": ki.get("cpc"),
                   "competition": ki.get("competition_level"), "difficulty": kp.get("keyword_difficulty"),
                   "intent": (i.get("search_intent_info") or {}).get("main_intent")}
            out.append(row)
            if row["keyword"]:
                conn.execute("""INSERT INTO keyword_metrics (keyword, locale, volume, cpc, competition, difficulty, fetched_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (keyword, locale) DO UPDATE SET volume = excluded.volume,
                                cpc = excluded.cpc, competition = excluded.competition, difficulty = excluded.difficulty,
                                fetched_at = excluded.fetched_at""",
                             (row["keyword"].lower(), locale, row["volume"], row["cpc"], row["competition"], row["difficulty"],
                              utcnow()))
    out.sort(key=lambda r: -(r["volume"] or 0))
    return out


def llm_mentions(conn: sqlite3.Connection, site: sqlite3.Row, *, platform: str = "chat_gpt", limit: int = 50,
                 actor: str) -> dict:
    """Questions where ChatGPT or Google's AI Overviews mention or cite the site; recorded as AI-visibility answers."""
    from . import geo

    loc, lang = _location(site)
    if platform == "chat_gpt":
        loc, lang = 2840, "en"  # ChatGPT data is US English only
    body = [{"target": [{"domain": _domain(site["base_url"]), "search_filter": "include"}], "platform": platform,
             "location_code": loc, "language_code": lang, "limit": limit}]
    data = _request(conn, "POST", "ai_optimization/llm_mentions/search_mentions/live", body,
                    estimate=0.10 + 0.001 * limit, actor=actor, what="llm_mentions")
    res = ((data.get("tasks") or [{}])[0].get("result") or [{}])[0] or {}
    engine = "chatgpt" if platform == "chat_gpt" else "google_ai_overviews"
    recorded = 0
    for i in res.get("items") or []:
        if not i.get("question"):
            continue
        sources = [s.get("url") for s in i.get("sources") or [] if s.get("url")]
        geo.record_answer(conn, site, prompt=i["question"][:300], engine=engine, answer=i.get("answer") or "",
                          sources=sources, recorded_by="api:dataforseo")
        recorded += 1
    return {"platform": platform, "found": res.get("total_count"), "recorded": recorded}


def balance(conn: sqlite3.Connection) -> float | None:
    """The DataForSEO account balance in USD (a free call)."""
    data = _request(conn, "GET", "appendix/user_data", estimate=0, actor="user", what="balance")
    res = ((data.get("tasks") or [{}])[0].get("result") or [{}])[0] or {}
    return (res.get("money") or {}).get("balance")


# --------------------------------------------------------------------------- nightly

def nightly(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    """Collect yesterday's tasks; once a week post rank tracking (and the Maps grid where set up). Never raises."""
    out: dict = {}
    if not vault.get(paid.AUTH_REF) or paid.budget(conn)["cap_usd"] <= 0:
        return out
    cfg = (json.loads(site["config"] or "{}").get("paid") or {})
    try:
        out["collected"] = collect(conn)
        last = conn.execute("SELECT MAX(posted_at) FROM paid_tasks WHERE site_id = ? AND kind = 'rank'", (site["id"],)).fetchone()[0]
        if cfg.get("rank_tracking", True) and (last is None or last[:10] <= (date.today() - timedelta(days=7)).isoformat()):
            first_of_month = date.today().day <= 7
            out["ranks"] = post_rank_tasks(conn, site, depth=int(cfg.get("depth", 10)),
                                           ai_overview=bool(cfg.get("ai_overview_monthly", True) and first_of_month))
        grid = cfg.get("maps_grid")
        if grid and grid.get("keywords"):
            lastm = conn.execute("SELECT MAX(posted_at) FROM paid_tasks WHERE site_id = ? AND kind = 'maps'", (site["id"],)).fetchone()[0]
            if lastm is None or lastm[:10] <= (date.today() - timedelta(days=7)).isoformat():
                out["maps"] = [post_maps_grid(conn, site, kw, lat=grid["lat"], lng=grid["lng"],
                                              spacing_km=float(grid.get("spacing_km", 1.0)))
                               for kw in grid["keywords"][:5]]
        if cfg.get("llm_mentions", True) and date.today().day == 1:
            out["llm_mentions"] = llm_mentions(conn, site, actor="scheduler")
    except paid.PaidError as exc:
        out["note"] = str(exc)
    except Exception as exc:  # a paid add-on must never break the nightly run
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out
