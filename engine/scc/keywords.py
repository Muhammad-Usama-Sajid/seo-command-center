"""Keyword views on Search Console data: countries and devices, a rank tracker, keyword groups.

All numbers come from Search Console. Positions are Google's own averages (weighted by
impressions); a day without impressions has no position, which is shown as a gap, never zero.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit

from . import audit
from .config import utcnow

COUNTRIES = {  # ISO 3166 alpha-3 -> name (the common ones; others show their code)
    "usa": "United States", "gbr": "United Kingdom", "can": "Canada", "aus": "Australia", "ind": "India",
    "pak": "Pakistan", "deu": "Germany", "fra": "France", "esp": "Spain", "ita": "Italy", "nld": "Netherlands",
    "bra": "Brazil", "mex": "Mexico", "are": "United Arab Emirates", "sau": "Saudi Arabia", "irl": "Ireland",
    "nzl": "New Zealand", "zaf": "South Africa", "sgp": "Singapore", "phl": "Philippines", "bgd": "Bangladesh",
    "tur": "Turkey", "pol": "Poland", "swe": "Sweden", "che": "Switzerland", "bel": "Belgium", "aut": "Austria",
    "jpn": "Japan", "kor": "South Korea", "chn": "China", "idn": "Indonesia", "mys": "Malaysia", "egy": "Egypt",
    "nga": "Nigeria", "ken": "Kenya", "qat": "Qatar", "kwt": "Kuwait", "omn": "Oman", "dnk": "Denmark",
    "nor": "Norway", "fin": "Finland", "prt": "Portugal", "arg": "Argentina", "col": "Colombia", "chl": "Chile",
}
DEVICES = {"DESKTOP": "Desktop", "MOBILE": "Mobile", "TABLET": "Tablet"}


def _end(conn, site_id: int, table: str = "gsc_metrics") -> date | None:
    v = conn.execute(f"SELECT MAX(date) FROM {table} WHERE site_id = ?", (site_id,)).fetchone()[0]  # noqa: S608 (fixed names)
    return date.fromisoformat(v) if v else None


# --------------------------------------------------------------------------- countries & devices

def breakdown(conn: sqlite3.Connection, site_id: int, dimension: str, days: int = 28) -> list[dict]:
    """Clicks, impressions, CTR and position per country or device: last `days` vs the `days` before."""
    if dimension not in ("country", "device"):
        raise ValueError("dimension must be country or device")
    end = _end(conn, site_id, "gsc_dims")
    if not end:
        return []
    cur_start = end - timedelta(days=days - 1)
    prev_start, prev_end = cur_start - timedelta(days=days), cur_start - timedelta(days=1)

    def agg(a: date, b: date) -> dict:
        return {r["value"]: r for r in conn.execute(
            """SELECT value, SUM(clicks) c, SUM(impressions) i,
                      SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
               FROM gsc_dims WHERE site_id = ? AND dimension = ? AND date BETWEEN ? AND ? GROUP BY value""",
            (site_id, dimension, a.isoformat(), b.isoformat()))}

    cur, prev = agg(cur_start, end), agg(prev_start, prev_end)
    total = sum(r["c"] or 0 for r in cur.values()) or 1
    out = []
    for value, r in cur.items():
        p = prev.get(value)
        out.append({"value": value,
                    "name": (COUNTRIES.get(value, value.upper()) if dimension == "country" else DEVICES.get(value, value.title())),
                    "clicks": r["c"] or 0, "impressions": r["i"] or 0,
                    "ctr": round((r["c"] or 0) / r["i"], 4) if r["i"] else None,
                    "position": round(r["pos"], 1) if r["pos"] else None,
                    "share": round((r["c"] or 0) / total, 4),
                    "clicks_change": (r["c"] or 0) - ((p["c"] or 0) if p is not None else 0)})
    out.sort(key=lambda x: (-x["clicks"], -x["impressions"]))
    return out


# --------------------------------------------------------------------------- rank tracker

def track(conn: sqlite3.Connection, site_id: int, query: str, target_url: str | None = None, *, actor: str) -> dict:
    q = " ".join(query.lower().split())
    if not q:
        raise ValueError("empty keyword")
    with conn:
        conn.execute("""INSERT INTO tracked_keywords (site_id, query, target_url, added_at) VALUES (?, ?, ?, ?)
                        ON CONFLICT (site_id, query) DO UPDATE SET target_url = COALESCE(excluded.target_url, target_url)""",
                     (site_id, q, target_url, utcnow()))
    audit.log(conn, "keyword.track", site_id=site_id, actor=actor, detail={"query": q})
    return {"query": q, "target_url": target_url}


def untrack(conn: sqlite3.Connection, site_id: int, query: str, *, actor: str) -> bool:
    q = " ".join(query.lower().split())
    with conn:
        n = conn.execute("DELETE FROM tracked_keywords WHERE site_id = ? AND query = ?", (site_id, q)).rowcount
    if n:
        audit.log(conn, "keyword.untrack", site_id=site_id, actor=actor, detail={"query": q})
    return bool(n)


def _avg_pos(conn, site_id: int, query: str, a: date, b: date) -> float | None:
    r = conn.execute("""SELECT SUM(position * impressions) / NULLIF(SUM(impressions), 0) FROM gsc_metrics
                        WHERE site_id = ? AND query = ? AND date BETWEEN ? AND ?""",
                     (site_id, query, a.isoformat(), b.isoformat())).fetchone()[0]
    return round(r, 1) if r else None


def rank_tracker(conn: sqlite3.Connection, site_id: int, days: int = 90) -> dict:
    """Daily Google position for each tracked keyword (from Search Console), with 7- and 28-day change."""
    end = _end(conn, site_id)
    tracked = conn.execute("SELECT * FROM tracked_keywords WHERE site_id = ? ORDER BY query", (site_id,)).fetchall()
    if not end:
        return {"end": None, "keywords": [{"query": t["query"], "target_url": t["target_url"], "series": [],
                                           "position": None} for t in tracked]}
    start = end - timedelta(days=days - 1)
    out = []
    for t in tracked:
        rows = conn.execute(
            """SELECT date, SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos, SUM(clicks) c, SUM(impressions) i
               FROM gsc_metrics WHERE site_id = ? AND query = ? AND date >= ? GROUP BY date ORDER BY date""",
            (site_id, t["query"], start.isoformat())).fetchall()
        series = [{"date": r["date"], "position": round(r["pos"], 1) if r["pos"] else None, "clicks": r["c"], "impressions": r["i"]}
                  for r in rows]
        week = _avg_pos(conn, site_id, t["query"], end - timedelta(days=6), end)
        prev_week = _avg_pos(conn, site_id, t["query"], end - timedelta(days=13), end - timedelta(days=7))
        month = _avg_pos(conn, site_id, t["query"], end - timedelta(days=27), end)
        prev_month = _avg_pos(conn, site_id, t["query"], end - timedelta(days=55), end - timedelta(days=28))
        page = conn.execute(
            """SELECT page FROM gsc_metrics WHERE site_id = ? AND query = ? AND date >= ?
               GROUP BY page ORDER BY SUM(impressions) DESC LIMIT 1""",
            (site_id, t["query"], (end - timedelta(days=27)).isoformat())).fetchone()
        best = min((s["position"] for s in series if s["position"]), default=None)
        out.append({
            "query": t["query"], "target_url": t["target_url"], "ranking_url": page["page"] if page else None,
            "wrong_page": bool(t["target_url"] and page and page["page"] != t["target_url"]),
            "position": week, "best": best,
            # Positive = moved up (a smaller position number is better).
            "change_7d": round(prev_week - week, 1) if week and prev_week else None,
            "change_28d": round(prev_month - month, 1) if month and prev_month else None,
            "clicks_28d": sum(s["clicks"] for s in series[-28:]), "series": series,
        })
    return {"end": end.isoformat(), "keywords": out}


def suggestions(conn: sqlite3.Connection, site_id: int, limit: int = 10) -> list[dict]:
    """Keywords worth tracking: many impressions, sitting on page 1's edge or page 2 (positions 4-20)."""
    from .insights import keywords

    tracked = {r[0] for r in conn.execute("SELECT query FROM tracked_keywords WHERE site_id = ?", (site_id,))}
    rows = [k for k in keywords(conn, site_id) if k["query"] not in tracked and k["position"] and 3.5 < k["position"] <= 20.5]
    rows.sort(key=lambda k: -k["impressions"])
    return [{"query": k["query"], "position": k["position"], "impressions": k["impressions"], "page": k["page"]}
            for k in rows[:limit]]


# --------------------------------------------------------------------------- keyword groups

STOP = set("""a an and are as at be by can do does for from how i in is it its me my of on or our should that the
this to was what when where which who why will with you your vs versus near best top""".split())


def _stem(w: str) -> str:
    if w.endswith(("ss", "us", "is")):  # business, status, analysis: not plurals
        return w
    for suf in ("ing", "ies", "es", "s", "ed"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def _tokens(q: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[^\W_]+", q.lower()) if w not in STOP and len(w) > 1}


def cluster(queries: list[str], pages: list[str | None] | None = None, min_overlap: float = 0.5,
            ignore: set[str] | None = None) -> list[list[int]]:
    """Indexes of queries that mean the same thing, grouped. Two queries pair up when they share at least half
    their words (after filler words and plurals), or land on the same page and share a word. Groups only merge
    while every member still shares a word (no chaining "demo agency" -> "web design agency" -> "web designer")."""
    toks = [_tokens(q) - (ignore or set()) for q in queries]  # ignore: words every query shares (a seed)
    parent = list(range(len(queries)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    pairs = []
    for i in range(len(queries)):
        for j in range(i + 1, len(queries)):
            inter = toks[i] & toks[j]
            if not inter:
                continue
            jacc = len(inter) / len(toks[i] | toks[j])
            if jacc >= min_overlap or (pages and pages[i] and pages[i] == pages[j]):
                pairs.append((-jacc, i, j))
    core = {i: set(t) for i, t in enumerate(toks)}
    for _, i, j in sorted(pairs):
        a, b = find(i), find(j)
        if a != b and core[a] & core[b]:
            parent[a] = b
            core[b] = core[a] & core[b]
    members: dict[int, list[int]] = defaultdict(list)
    for i in range(len(queries)):
        members[find(i)].append(i)
    return list(members.values())


def groups(conn: sqlite3.Connection, site_id: int, days: int = 28, min_overlap: float = 0.5) -> list[dict]:
    """Group searches that mean the same thing: shared words (after removing filler words and plurals),
    or the same landing page plus at least one shared word. Explainable, no AI or paid data needed."""
    from .insights import keywords

    rows = [k for k in keywords(conn, site_id, days=days, limit=2000) if _tokens(k["query"])]
    toks = [_tokens(k["query"]) for k in rows]
    out = []
    for idx in cluster([k["query"] for k in rows], [k["page"] for k in rows], min_overlap):
        qs = [rows[i] for i in idx]
        qs.sort(key=lambda k: -k["impressions"])
        words = Counter(w for i in idx for w in toks[i])
        common = [w for w, n in words.most_common(3) if n > 1] or [w for w, _ in words.most_common(2)]
        imp = sum(k["impressions"] for k in qs)
        pos = sum((k["position"] or 0) * k["impressions"] for k in qs) / imp if imp else None
        pages = Counter(k["page"] for k in qs if k["page"])
        out.append({"name": qs[0]["query"], "words": common, "keywords": [k["query"] for k in qs],
                    "size": len(qs), "clicks": sum(k["clicks"] for k in qs), "impressions": imp,
                    "position": round(pos, 1) if pos else None,
                    "pages": [p for p, _ in pages.most_common(3)],
                    "split": len(pages) > 1,  # several pages compete for one topic
                    "opportunity": _opportunity(pos, imp, len(pages))})
    out.sort(key=lambda g: (-g["impressions"], -g["size"]))
    return out


# --------------------------------------------------------------------------- cannibalization

def cannibalization(conn: sqlite3.Connection, site_id: int, days: int = 28, *, min_impressions: int = 20,
                    min_share: float = 0.1) -> list[dict]:
    """Searches where two or more of your own pages get shown: Google can't tell which one to rank.

    This is the 'Google test' with real data: a page counts when it gets at least `min_share` of the
    search's impressions (and 5+), so one stray impression does not raise an alarm.
    """
    end = _end(conn, site_id)
    if not end:
        return []
    start = end - timedelta(days=days - 1)
    by_query: dict[str, list] = defaultdict(list)
    for r in conn.execute(
        """SELECT query, page, SUM(clicks) c, SUM(impressions) i,
                  SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
           FROM gsc_metrics WHERE site_id = ? AND query != '' AND date BETWEEN ? AND ?
           GROUP BY query, page""", (site_id, start.isoformat(), end.isoformat())):
        by_query[r["query"]].append(r)
    out = []
    for q, rows in by_query.items():
        total = sum(r["i"] or 0 for r in rows)
        if total < min_impressions:
            continue
        pages = [r for r in rows if (r["i"] or 0) >= max(5, min_share * total)]
        if len(pages) < 2:
            continue
        # The page to keep: most clicks; without clicks, the one Google already ranks highest.
        pages.sort(key=lambda r: (-(r["c"] or 0), r["pos"] or 999, -(r["i"] or 0)))
        main = pages[0]["page"]
        urls = [r["page"] for r in pages]
        # How evenly the impressions split (0 = one page has them all, 1 = perfectly even): the more even, the worse.
        shares = [(r["i"] or 0) / total for r in pages]
        evenness = (-sum(s * math.log(s) for s in shares if s) / math.log(len(shares))) if len(shares) > 1 else 0.0
        # Google swapping which page it shows from day to day is the strongest sign it can't decide.
        daily: dict[str, tuple[str, int]] = {}
        for r in conn.execute(
                """SELECT date, page, impressions FROM gsc_metrics WHERE site_id = ? AND query = ? AND date BETWEEN ? AND ?""",
                (site_id, q, start.isoformat(), end.isoformat())):
            if r["page"] in urls and (r["date"] not in daily or r["impressions"] > daily[r["date"]][1]):
                daily[r["date"]] = (r["page"], r["impressions"])
        days_sorted = [daily[d][0] for d in sorted(daily)]
        flips = sum(1 for a, b in zip(days_sorted, days_sorted[1:]) if a != b)
        best = min((r["pos"] for r in pages if r["pos"]), default=None)
        variants = len({_bare_url(u) for u in urls}) < len(urls)
        if variants:
            kind = "url_variants"
            advice = ("These are the same page under different addresses (http/https, www, a trailing slash or a "
                      "parameter). Redirect the extra addresses to one and set its canonical: no content work needed.")
        else:
            kind = "pages"
            advice = ("Make one page the main page for this search (the marked one: most clicks, or the best position "
                      "when nobody clicked yet). Merge the others into it and 301-redirect them, or rewrite them for a "
                      "different search; then point your internal links for this topic at the main page.")
        out.append({"query": q, "impressions": total, "clicks": sum(r["c"] or 0 for r in rows),
                    "pages": [{"page": r["page"], "clicks": r["c"] or 0, "impressions": r["i"] or 0,
                               "position": round(r["pos"], 1) if r["pos"] else None} for r in pages],
                    "main": main, "kind": kind, "evenness": round(evenness, 2), "swaps": flips,
                    "act": best is not None and best <= 20,
                    "signal": ("strong" if flips >= 3 or evenness >= 0.8 else "medium" if flips or evenness >= 0.5 else "weak"),
                    "advice": advice if best is None or best <= 20 else
                    advice + " (Low priority: none of these pages ranks in the top 20 yet.)"})
    order = {"strong": 0, "medium": 1, "weak": 2}
    out.sort(key=lambda x: (not x["act"], order[x["signal"]], -x["impressions"]))
    return out


def _bare_url(url: str) -> str:
    """The same page regardless of http/https, www, a trailing slash or query parameters."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return host + (parts.path.rstrip("/") or "/")


# --------------------------------------------------------------------------- what a ranking is worth

# Typical organic click-through rate by position (rounded from public CTR studies; real CTRs vary a lot
# by search type, so the tool shows these as estimates and uses your own CTR where it already ranks).
CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.018}


def expected_ctr(position: float) -> float:
    p = max(1, round(position))
    return CTR.get(p, 0.01 if p <= 20 else 0.003)


def opportunities(conn: sqlite3.Connection, site_id: int, days: int = 28, *, target: int = 3,
                  conversion_rate: float | None = None, customer_value: float | None = None,
                  limit: int = 50) -> dict:
    """Extra visits per month if each search moved up to `target`, and what they would be worth.

    Worth = extra visits x conversion rate x value of a customer (both set by the owner). Searches
    already at or above the target are left out; brand searches usually are.
    """
    from .insights import keywords

    rows = keywords(conn, site_id, days=days, limit=5000)
    scale = 30 / days
    out = []
    for k in rows:
        pos = k["position"]
        if pos is None or pos <= target or not k["impressions"]:
            continue
        monthly_impr = k["impressions"] * scale
        now = k["clicks"] * scale
        then = monthly_impr * expected_ctr(target)
        extra = then - now
        if extra < 1:
            continue
        item = {"query": k["query"], "page": k["page"], "position": pos, "impressions_month": round(monthly_impr),
                "clicks_month": round(now, 1), "clicks_at_target": round(then, 1), "extra_clicks": round(extra, 1)}
        if conversion_rate and customer_value:
            item["extra_customers"] = round(extra * conversion_rate, 2)
            item["extra_value"] = round(extra * conversion_rate * customer_value, 2)
        out.append(item)
    out.sort(key=lambda x: -x["extra_clicks"])
    total = sum(x["extra_clicks"] for x in out)
    return {"target": target, "days": days, "conversion_rate": conversion_rate, "customer_value": customer_value,
            "total_extra_clicks": round(total), "total_extra_value": round(sum(x.get("extra_value", 0) for x in out), 2)
            if conversion_rate and customer_value else None, "searches": out[:limit]}


def _opportunity(pos: float | None, imp: int, pages: int) -> str | None:
    if pos is None:
        return None
    if pages > 1:
        return "Several pages compete for this topic: pick one main page and link the others to it."
    if 3.5 < pos <= 10.5:
        return "On page one but below the top 3: improve the title and add a section for these searches."
    if 10.5 < pos <= 20.5:
        return "On page two: a stronger page (more depth, internal links) could reach page one."
    if pos > 20.5 and imp >= 100:
        return "Google shows it rarely and low: consider a dedicated page for this topic."
    return None
