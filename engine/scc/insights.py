"""Numbers for the dashboard screens: overview cards, Search Console trends, keyword tables.

Everything here reads data already in the database (crawls, audits, Search Console rows,
speed tests, backlinks). Nothing is estimated: a number the data cannot support is None.
"""

from __future__ import annotations

import sqlite3
import statistics
from datetime import date, timedelta

from . import checks


def _gsc_end(conn: sqlite3.Connection, site_id: int) -> date | None:
    end = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site_id,)).fetchone()[0]
    return date.fromisoformat(end) if end else None


def gsc_daily(conn: sqlite3.Connection, site_id: int, days: int = 90) -> list[dict]:
    end = _gsc_end(conn, site_id)
    if not end:
        return []
    start = end - timedelta(days=days - 1)
    return [dict(r) for r in conn.execute(
        """SELECT date, SUM(clicks) clicks, SUM(impressions) impressions FROM gsc_metrics
           WHERE site_id = ? AND query = '' AND date >= ? GROUP BY date ORDER BY date""",
        (site_id, start.isoformat()))]


def _period(conn, site_id: int, start: date, end: date) -> dict:
    r = conn.execute(
        """SELECT SUM(clicks) c, SUM(impressions) i, SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
           FROM gsc_metrics WHERE site_id = ? AND query = '' AND date BETWEEN ? AND ?""",
        (site_id, start.isoformat(), end.isoformat())).fetchone()
    c, i = r["c"] or 0, r["i"] or 0
    return {"clicks": c, "impressions": i, "ctr": round(c / i, 4) if i else None,
            "position": round(r["pos"], 1) if r["pos"] else None}


def gsc_periods(conn: sqlite3.Connection, site_id: int, days: int = 28) -> dict | None:
    """Last `days` vs the `days` before (Search Console data only)."""
    end = _gsc_end(conn, site_id)
    if not end:
        return None
    cur_start = end - timedelta(days=days - 1)
    prev_end, prev_start = cur_start - timedelta(days=1), cur_start - timedelta(days=days)
    return {"days": days, "end": end.isoformat(), "current": _period(conn, site_id, cur_start, end),
            "previous": _period(conn, site_id, prev_start, prev_end)}


def keywords(conn: sqlite3.Connection, site_id: int, days: int = 28, limit: int = 500) -> list[dict]:
    """Search Console queries: clicks, impressions, CTR, position now vs the previous period, best page."""
    end = _gsc_end(conn, site_id)
    if not end:
        return []
    cur_start = end - timedelta(days=days - 1)
    prev_start, prev_end = cur_start - timedelta(days=days), cur_start - timedelta(days=1)

    def agg(start: date, stop: date) -> dict:
        return {r["query"]: r for r in conn.execute(
            """SELECT query, SUM(clicks) c, SUM(impressions) i,
                      SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
               FROM gsc_metrics WHERE site_id = ? AND query != '' AND date BETWEEN ? AND ?
               GROUP BY query""", (site_id, start.isoformat(), stop.isoformat()))}

    cur, prev = agg(cur_start, end), agg(prev_start, prev_end)
    pages = {}
    for r in conn.execute(
        """SELECT query, page, SUM(impressions) i FROM gsc_metrics
           WHERE site_id = ? AND query != '' AND date BETWEEN ? AND ? GROUP BY query, page""",
            (site_id, cur_start.isoformat(), end.isoformat())):
        if r["query"] not in pages or r["i"] > pages[r["query"]][1]:
            pages[r["query"]] = (r["page"], r["i"])
    out = []
    for q, r in cur.items():
        p = prev.get(q)
        pos = round(r["pos"], 1) if r["pos"] else None
        ppos = round(p["pos"], 1) if p is not None and p["pos"] else None
        out.append({"query": q, "page": pages.get(q, (None,))[0], "clicks": r["c"] or 0,
                    "impressions": r["i"] or 0, "ctr": round((r["c"] or 0) / r["i"], 4) if r["i"] else None,
                    "position": pos, "previous_position": ppos,
                    # Positive = moved up (a smaller position number is better).
                    "position_change": round(ppos - pos, 1) if pos is not None and ppos is not None else None,
                    "clicks_change": (r["c"] or 0) - ((p["c"] or 0) if p is not None else 0),
                    "new": p is None})
    out.sort(key=lambda k: (-k["clicks"], -k["impressions"]))
    return out[:limit]


def position_bands(rows: list[dict]) -> dict:
    """How many queries sit in positions 1-3, 4-10, 11-20, 21+ (the Rank Tracker split)."""
    bands = {"1-3": 0, "4-10": 0, "11-20": 0, "21+": 0}
    for r in rows:
        p = r["position"]
        if p is None:
            continue
        bands["1-3" if p <= 3.5 else "4-10" if p <= 10.5 else "11-20" if p <= 20.5 else "21+"] += 1
    return bands


def speed_summary(conn: sqlite3.Connection, site_id: int) -> dict:
    from . import speed

    rows = [r for r in speed.latest(conn, site_id) if not r["error"]]
    perf = [r["performance"] for r in rows if r["performance"] is not None]
    lcp = [r["lcp_ms"] for r in rows if r["lcp_ms"] is not None]
    return {"pages_tested": len(rows), "median_performance": round(statistics.median(perf)) if perf else None,
            "median_lcp_ms": round(statistics.median(lcp)) if lcp else None,
            "slow_pages": sum(1 for p in perf if p < 50),
            "last_tested": max((r["tested_at"] for r in rows), default=None)}


def _ai_totals(conn: sqlite3.Connection, site_id: int) -> dict:
    """Latest answer per tracked prompt and engine: how many cite or name the site."""
    r = conn.execute(
        """SELECT COUNT(*) answers, SUM(a.cited) cited, SUM(a.mentioned) mentioned FROM ai_answers a
           JOIN (SELECT prompt_id, engine, MAX(id) mid FROM ai_answers WHERE site_id = ? GROUP BY prompt_id, engine) m
             ON a.id = m.mid
           JOIN ai_prompts p ON p.id = a.prompt_id AND p.active = 1""", (site_id,)).fetchone()
    prompts = conn.execute("SELECT COUNT(*) FROM ai_prompts WHERE site_id = ? AND active = 1", (site_id,)).fetchone()[0]
    return {"prompts": prompts, "answers": r["answers"] or 0, "cited": r["cited"] or 0, "mentioned": r["mentioned"] or 0}


# Dashboard areas: each groups some check disciplines. An area starts at 100 and every open problem costs points:
#   cost = weight(severity) x (10 + 50 x share of crawled pages it touches)
# with weight high 1.0, medium 0.5, low 0.1. So one serious problem on one page costs 10 points, a template-wide
# medium problem about 30, a template-wide notice about 6 (notices together at most 20). Speed and accessibility also take the median Lighthouse
# score of the tested pages into account. An area with nothing measured shows None, never 100.
AREAS = [
    ("crawl", "Crawling and indexing", ("technical",)),
    ("content", "Content and on-page", ("on_page", "internal_linking")),
    ("speed", "Speed", ("performance",)),
    ("access", "Accessibility", ("accessibility",)),
    ("schema", "Structured data and local", ("schema", "local")),
    ("ai", "AI search readiness", ("geo", "aeo")),
    ("trust", "Trust and conversion", ("eeat", "conversion", "ux", "security")),
]
SEV_WEIGHT = {"high": 1.0, "medium": 0.5, "low": 0.1}
# Rough effort per fix (for "what to do next"); anything not listed is medium.
EFFORT = {
    "missing_title": "low", "missing_meta_description": "low", "title_too_long": "low", "title_too_short": "low",
    "title_under_30": "low", "meta_description_too_long": "low", "multiple_h1": "low", "missing_h1": "low",
    "broken_internal_link": "low", "broken_page": "low", "images_missing_alt": "low", "alt_is_filename": "low",
    "temporary_redirect": "low", "link_to_redirect": "low", "nap_mismatch": "low", "schema_empty_values": "low",
    "site_name_not_brand": "low", "no_social_proof": "low", "noindex_homepage": "low", "robots_blocks_site": "low",
    "duplicate_title": "medium", "duplicate_meta_description": "medium", "thin_content": "high",
    "thin_template_pages_dominate": "medium", "speed_score_low": "high", "cwv_lcp_poor": "high", "cwv_tbt_high": "high",
    "render_blocking_scripts": "high", "page_too_heavy": "medium", "a11y_contrast": "low",
}
EFFORT_RANK = {"low": 1, "medium": 2, "high": 3}


def health_band(score: int | None) -> str | None:
    """Same bands as Lighthouse and the client audit report: Good 90-100, Needs work 50-89, Poor 0-49."""
    if score is None:
        return None
    return "Good" if score >= 90 else "Needs work" if score >= 50 else "Poor"


def _area_of(discipline: str) -> str:
    for key, _, disc in AREAS:
        if discipline in disc:
            return key
    return "trust"


def _area_score(by_code: dict, pages: int, area: str, lighthouse: dict | None = None) -> int | None:
    if not pages:
        return None
    cost = notices = 0.0
    for code, n in by_code.items():
        c = checks.CATALOG.get(code)
        if c is None or _area_of(c.discipline) != area or code == "speed_not_tested":
            continue
        pts = SEV_WEIGHT.get(c.severity, 0) * (10 + 50 * min(n, pages) / pages)
        if c.severity == "low":
            notices += pts
        else:
            cost += pts
    cost += min(notices, 20)  # minor notices together cost at most 20 points
    score = max(0, round(100 - cost))
    lh = (lighthouse or {}).get(area)
    if area in ("speed", "access"):
        if lh is None:
            return None if area == "speed" or not cost else score  # not measured: say so instead of 100
        return min(score, lh)
    return score


def _lighthouse(conn: sqlite3.Connection, site_id: int) -> dict:
    """Median mobile Lighthouse performance and accessibility of the latest tests (None when nothing was tested)."""
    from . import speed

    rows = [r for r in speed.latest(conn, site_id) if not r["error"] and r["device"] == "mobile"]
    perf = [r["performance"] for r in rows if r["performance"] is not None]
    acc = [r["accessibility"] for r in rows if r["accessibility"] is not None]
    return {"speed": round(statistics.median(perf)) if perf else None,
            "access": round(statistics.median(acc)) if acc else None}


def overall_score(areas: list[dict]) -> int | None:
    vals = [a["score"] for a in areas if a["score"] is not None]
    return round(sum(vals) / len(vals)) if vals else None


def page_status(conn: sqlite3.Connection, site_id: int) -> dict | None:
    """Crawled URLs of the latest crawl, split into one stacked bar: healthy, with problems, redirects, broken, noindex."""
    crawl = conn.execute("SELECT id FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                         (site_id,)).fetchone()
    if not crawl:
        return None
    flagged = {r[0] for r in conn.execute("SELECT DISTINCT page_id FROM issues WHERE site_id = ? AND resolved_at IS NULL "
                                          "AND severity IN ('high', 'medium') AND page_id IS NOT NULL", (site_id,))}
    out = {"healthy": 0, "issues": 0, "redirects": 0, "broken": 0, "noindex": 0}
    for r in conn.execute("""SELECT s.page_id, s.status_code, s.error, s.meta_robots, s.x_robots_tag, p.url, s.final_url
                             FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""", (crawl["id"],)):
        code = r["status_code"] or 0
        robots = f"{r['meta_robots'] or ''} {r['x_robots_tag'] or ''}".lower()
        if r["error"] or code >= 400:
            out["broken"] += 1
        elif 300 <= code < 400 or (r["final_url"] and r["final_url"] != r["url"]):
            out["redirects"] += 1
        elif "noindex" in robots:
            out["noindex"] += 1
        elif r["page_id"] in flagged:
            out["issues"] += 1
        else:
            out["healthy"] += 1
    return out


def _report_scores(conn: sqlite3.Connection, site_id: int, t: list[dict]) -> dict | None:
    """Area and overall scores from the client audit report (same formula as the PDF), cached on each crawl so the
    dashboard can draw a trend. The latest crawl is always recomputed (speed tests and screenshots change it)."""
    import json

    from . import audit_report

    site = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
    try:
        d = audit_report.build(conn, site)
    except Exception:  # never break the dashboard over the report; fall back to the simple area scores
        return None
    crawl_id = (d.get("crawl") or {}).get("id")
    scores = {"overall": d.get("overall"), "areas": {a["key"]: a.get("score") for a in d.get("areas") or []}}
    if crawl_id:
        row = conn.execute("SELECT audit_summary FROM crawl_runs WHERE id = ?", (crawl_id,)).fetchone()
        if row and row[0]:
            summary = json.loads(row[0])
            if summary.get("scores") != scores:
                summary["scores"] = scores
                with conn:
                    conn.execute("UPDATE crawl_runs SET audit_summary = ? WHERE id = ?", (json.dumps(summary), crawl_id))
    hist = [x.get("scores") or {} for x in t]
    if t and t[-1].get("crawl_id") == crawl_id:
        hist[-1] = scores
    findings = d.get("findings") or []
    areas = []
    for a in d.get("areas") or []:
        mine = [f for f in findings if f.get("area") == a["key"]]
        areas.append({"key": a["key"], "label": a["label"], "score": a.get("score"),
                      "series": [h.get("areas", {}).get(a["key"]) for h in hist], "issues": len(mine),
                      "worst": mine[0]["title"] if mine else None, "disciplines": []})
    return {"areas": areas, "series": [h.get("overall") for h in hist], "findings": findings,
            "counts": d.get("counts"), "minor": d.get("minor_count")}


def dashboard(conn: sqlite3.Connection, site_id: int) -> dict:
    """Health with its band, area mini-scores with trends, the top issues with change, and what to do next."""
    t = checks.trends(conn, site_id)
    if not t:
        return {"areas": [], "top_issues": [], "next": [], "status": None, "change": None}
    pages = t[-1].get("pages") or 0
    prev = t[-2] if len(t) > 1 else None
    lh = _lighthouse(conn, site_id)
    areas = []
    for key, label, _ in AREAS:
        series = [_area_score(x.get("by_code") or {}, x.get("pages") or 0, key, lh) for x in t]
        codes = [(code, n) for code, n in (t[-1].get("by_code") or {}).items()
                 if code in checks.CATALOG and _area_of(checks.CATALOG[code].discipline) == key]
        codes.sort(key=lambda cn: (checks.SEVERITY_ORDER[checks.CATALOG[cn[0]].severity], -cn[1]))
        areas.append({"key": key, "label": label, "score": series[-1], "series": series,
                      "issues": sum(n for _, n in codes),
                      "worst": checks.CATALOG[codes[0][0]].title if codes else None,
                      "disciplines": list(next(d for k, _, d in AREAS if k == key))})
    rows = checks.whats_new(conn, site_id)
    pending = {r[0] for r in conn.execute(
        "SELECT DISTINCT json_extract(evidence, '$.issue_code') FROM proposals WHERE site_id = ? AND status = 'pending'",
        (site_id,)) if r[0]}
    for r in rows:
        r["template_wide"] = bool(pages) and r["count"] >= max(20, pages // 2)
        r["effort"] = EFFORT.get(r["code"], "medium")
        r["area"] = _area_of(r["discipline"])
        r["has_proposals"] = r["code"] in pending
    live = [r for r in rows if r["count"]]
    live.sort(key=lambda r: (checks.SEVERITY_ORDER[r["severity"]], -r["count"]))
    # What to do next: biggest impact for the least effort among high/medium problems.
    impact = lambda r: SEV_WEIGHT[r["severity"]] * min(r["count"], pages or r["count"])  # noqa: E731
    nxt = sorted((r for r in live if r["severity"] in ("high", "medium")),
                 key=lambda r: (-impact(r) / EFFORT_RANK[r["effort"]], checks.SEVERITY_ORDER[r["severity"]]))[:3]
    fixed = sum(max(0, -(r["change"] or 0)) for r in rows) if prev else None
    new = sum(max(0, r["change"] or 0) for r in rows) if prev else None
    score_series = [overall_score([{"score": a["series"][i]} for a in areas]) for i in range(len(t))]
    rep = _report_scores(conn, site_id, t)
    if rep:  # one score everywhere: the dashboard shows exactly what the client audit report says
        areas, score_series = rep["areas"], rep["series"]
        by_code = {r["code"]: r for r in rows}
        sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        items = []
        for f in rep["findings"]:
            w = by_code.get(f.get("code")) or {}
            fix = f.get("fix")
            items.append({"code": f.get("code"), "ref": f.get("ref"), "title": f.get("title"),
                          "severity": f.get("severity"), "discipline": w.get("discipline", ""),
                          "fix": fix[0] if isinstance(fix, list) and fix else fix, "count": f.get("pages") or 0,
                          "site_level": not f.get("pages"), "change": w.get("change"), "trend": w.get("trend") or [],
                          "template_wide": bool(f.get("template")), "effort": f.get("effort") or "medium",
                          "area": f.get("area"), "has_proposals": f.get("code") in pending,
                          "source": f.get("source")})
        live = items
        nxt = sorted((i for i in items if i["severity"] in ("critical", "high")),
                     key=lambda i: (EFFORT_RANK.get(i["effort"], 2), sev_rank.get(i["severity"], 3)))[:3]
    return {"score": score_series[-1], "band": health_band(score_series[-1]), "score_series": score_series,
            "finding_counts": rep["counts"] if rep else None, "minor_count": rep["minor"] if rep else None,
            "pages": pages, "pages_with_errors": t[-1].get("pages_with_errors"),
            "areas": areas, "top_issues": live[:10], "next": nxt, "status": page_status(conn, site_id),
            "change": None if prev is None else {"score": (score_series[-1] - score_series[-2])
                                                 if None not in (score_series[-1], score_series[-2]) else None,
                                                 "new": new, "fixed": fixed, "since": prev["at"]}}


def _ai_readiness(open_issues: list[dict]) -> dict:
    """Can AI search tools reach and quote the site? (Separate from measured citations, which are 'ai'.)"""
    ai = [i for i in open_issues if i["discipline"] in ("geo", "aeo")]
    blocked = sorted({i["code"] for i in ai if i["code"] in (
        "ai_search_bot_blocked", "ai_bot_firewall_blocked", "bing_blocked", "content_signal_no_ai", "noai_meta",
        "snippet_blocked", "main_content_nosnippet")})
    return {"issues": len(ai), "serious": sum(1 for i in ai if i["severity"] in ("high", "medium")),
            "blocked": [checks.CATALOG[c].title for c in blocked if c in checks.CATALOG]}


def overview(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    sid = site["id"]
    t = checks.trends(conn, sid)
    open_issues = checks.open_issues(conn, sid)
    kw = keywords(conn, sid)
    backlinks = conn.execute("SELECT COUNT(*) n, COUNT(DISTINCT source_url) pages FROM backlinks WHERE site_id = ?",
                             (sid,)).fetchone()
    domains = {r[0].split("/")[2] for r in conn.execute(
        "SELECT source_url FROM backlinks WHERE site_id = ? AND source_url LIKE 'http%'", (sid,))}
    pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE site_id = ? AND status = 'pending'",
                           (sid,)).fetchone()[0]
    return {
        "site": {"name": site["name"], "url": site["base_url"], "kind": site["kind"]},
        "health": {"now": t[-1]["health"] if t else None, "pages": t[-1]["pages"] if t else 0,
                   "band": health_band(t[-1]["health"] if t else None),
                   "pages_with_errors": t[-1].get("pages_with_errors") if t else None,
                   "series": [{"at": x["at"], "health": x["health"]} for x in t]},
        "dashboard": dashboard(conn, sid),
        "ai_readiness": _ai_readiness(open_issues),
        "issues": checks.counts(open_issues),
        "search": {"periods": gsc_periods(conn, sid), "daily": gsc_daily(conn, sid),
                   "keywords": len(kw), "bands": position_bands(kw)},
        "speed": speed_summary(conn, sid),
        "backlinks": {"links": backlinks["n"], "referring_domains": len(domains)},
        "ai": _ai_totals(conn, sid),
        "pending_proposals": pending,
    }
