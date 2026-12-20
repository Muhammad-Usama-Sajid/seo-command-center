"""Search Console analyses: traffic alerts, why traffic dropped, decaying pages, titles that underperform,
brand vs non-brand, and what kinds of searches arrive.

Everything reads Search Console rows already stored (gsc_metrics: query = '' rows are page totals per day;
other rows are page x query per day; gsc_dims: country and device per day). Nothing is estimated beyond
the stated formulas, and every rule says why it fired. Ideas and thresholds were adapted from public
Claude SEO skills (seo-gsc-wizard, SE Ranking seo-skills), rebuilt here to run on local data.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit

from .keywords import expected_ctr

MIN_WEEK_CLICKS = 100      # below this, percentage rules need twice the change to fire (small numbers jump)
WOW_DROP = 0.20            # week over week
SHIFT_DROP = 0.15          # level shift (the days since a break vs the 28 days before it)
DECAY_MIN_PEAK = 20        # clicks in the best 28 days before a page counts as decaying
CTR_MIN_IMPRESSIONS = 50   # per search and page in the window
SITE_CURVE_MIN = 100       # impressions at a position before the site's own CTR replaces the benchmark


# --------------------------------------------------------------------------- outside events

# Dates when Search numbers moved for reasons outside the site (Google Search Status Dashboard and Search Central;
# update when Google announces more). (start, end or None while rolling out, kind, label)
SEARCH_EVENTS = [
    ("2025-03-13", "2025-03-27", "core", "Google March 2025 core update"),
    ("2025-06-30", "2025-07-17", "core", "Google June 2025 core update"),
    ("2025-08-26", "2025-09-22", "spam", "Google August 2025 spam update"),
    ("2025-09-10", "2025-09-10", "data", "Google stopped 100-result pages (num=100): Search Console impressions fell and "
                                         "average position rose for many sites without any real change"),
    ("2025-12-11", "2025-12-29", "core", "Google December 2025 core update"),
    ("2026-02-05", "2026-02-26", "discover", "Google Discover core update"),
    ("2026-03-24", "2026-03-26", "spam", "Google March 2026 spam update"),
    ("2026-03-27", "2026-04-15", "core", "Google March 2026 core update"),
    ("2026-05-21", "2026-06-08", "core", "Google May 2026 core update"),
    ("2026-06-24", "2026-06-26", "spam", "Google June 2026 spam update"),
    ("2026-08-18", "2026-08-20", "spam", "Google August 2026 spam update"),
    ("2026-09-24", "2026-10-08", "spam", "Google September 2026 spam update"),
    ("2026-10-09", "2026-10-15", "analytics", "ChatGPT links lost their tracking tag: ChatGPT visits show up as Direct in analytics"),
    ("2026-11-10", None, "core", "Google November 2026 core update (rolling out)"),
]


def events(conn: sqlite3.Connection, site: sqlite3.Row, start: date, end: date) -> list[dict]:
    """Outside events and the owner's own published changes between two dates (for charts, drops and reports)."""
    out = []
    for s, e, kind, label in SEARCH_EVENTS:
        a = date.fromisoformat(s)
        b = date.fromisoformat(e) if e else date.today()
        if a <= end and b >= start:
            out.append({"date": s, "end": e, "kind": kind, "label": label})
    for r in conn.execute(
            """SELECT id, url, kind, published_at FROM proposals WHERE site_id = ? AND published_at BETWEEN ? AND ?
               ORDER BY published_at""", (site["id"], start.isoformat(), end.isoformat() + "T23:59:59Z")):
        out.append({"date": r["published_at"][:10], "end": None, "kind": "change",
                    "label": f"You published change #{r['id']} ({r['kind'].replace('_', ' ')})", "url": r["url"]})
    out.sort(key=lambda x: x["date"])
    return out


def _near(evs: list[dict], day: date, days: int = 7) -> list[dict]:
    hits = []
    for ev in evs:
        a = date.fromisoformat(ev["date"])
        b = date.fromisoformat(ev["end"]) if ev.get("end") else a if ev["kind"] == "change" else date.today()
        if a - timedelta(days=days) <= day <= b + timedelta(days=days):
            hits.append(ev)
    return hits


# --------------------------------------------------------------------------- helpers

def _end(conn: sqlite3.Connection, site_id: int) -> date | None:
    v = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site_id,)).fetchone()[0]
    return date.fromisoformat(v) if v else None


def _start(conn: sqlite3.Connection, site_id: int) -> date | None:
    v = conn.execute("SELECT MIN(date) FROM gsc_metrics WHERE site_id = ?", (site_id,)).fetchone()[0]
    return date.fromisoformat(v) if v else None


def _daily(conn, site_id: int, start: date, end: date) -> dict[date, dict]:
    """Site totals per day (sum of the page totals), every day present (0 when Google showed nothing)."""
    rows = {r["date"]: r for r in conn.execute(
        """SELECT date, SUM(clicks) c, SUM(impressions) i FROM gsc_metrics
           WHERE site_id = ? AND query = '' AND date BETWEEN ? AND ? GROUP BY date""",
        (site_id, start.isoformat(), end.isoformat()))}
    out, d = {}, start
    while d <= end:
        r = rows.get(d.isoformat())
        out[d] = {"clicks": (r["c"] or 0) if r else 0, "impressions": (r["i"] or 0) if r else 0}
        d += timedelta(days=1)
    return out


def _window(conn, site_id: int, start: date, end: date, *, page: str | None = None) -> dict:
    sql = """SELECT SUM(clicks) c, SUM(impressions) i, SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
             FROM gsc_metrics WHERE site_id = ? AND query = '' AND date BETWEEN ? AND ?"""
    args: list = [site_id, start.isoformat(), end.isoformat()]
    if page:
        sql += " AND page = ?"
        args.append(page)
    r = conn.execute(sql, args).fetchone()
    c, i = r["c"] or 0, r["i"] or 0
    return {"start": start.isoformat(), "end": end.isoformat(), "clicks": c, "impressions": i,
            "ctr": round(c / i, 4) if i else None, "position": round(r["pos"], 1) if r["pos"] else None}


def _pct(new: float, old: float) -> float | None:
    return round((new - old) / old, 3) if old else None


def _real_drop(series: list[tuple[date, int]], cp: tuple[date, float, float], *, min_daily: float = 3) -> bool:
    """A step down that chance can't explain: 20%+ lower, at least 3 clicks a day before, and the clicks since
    the break at least 3 standard deviations below what the old rate predicts (clicks are counts: Poisson)."""
    brk, before_mean, after_mean = cp
    n_after = sum(1 for d, _ in series if d >= brk)
    expected = before_mean * n_after
    observed = after_mean * n_after
    return (before_mean >= min_daily and after_mean <= 0.8 * before_mean
            and expected > 0 and (expected - observed) / expected ** 0.5 >= 3)


def _changepoint(series: list[tuple[date, int]], earliest: date, latest: date) -> tuple[date, float, float] | None:
    """The day traffic stepped down most: for each candidate day, mean of the days since vs the 28 days
    before. Returns (day, mean_before, mean_after) for the lowest after/before ratio."""
    values = dict(series)
    best = None
    d = earliest
    while d <= latest:
        before = [values[d - timedelta(days=k)] for k in range(1, 29) if d - timedelta(days=k) in values]
        after = [v for day, v in series if day >= d]
        if len(before) >= 14 and len(after) >= 3:
            mb, ma = statistics.fmean(before), statistics.fmean(after)
            if mb > 0 and (best is None or ma / mb < best[2] / best[1]):
                best = (d, mb, ma)
        d += timedelta(days=1)
    return best


# --------------------------------------------------------------------------- 1. quiet nightly alerts

def anomalies(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    """Alerts only when something really moved; otherwise 'all clear'.

    - week over week: clicks or impressions down 20% or more (40% when last week had under 100 clicks);
    - level shift: since a break in the last 14 days, the daily average is 15%+ below the 28 days before (30% when small);
    - one bad day in the last 7: far below the normal range of the 28 days before it;
    - pages that Google showed every week for a month and not once in the last 7 days.
    """
    end = _end(conn, site["id"])
    if not end:
        return {"end": None, "alerts": [], "all_clear": True, "note": "No Search Console data yet."}
    days = _daily(conn, site["id"], end - timedelta(days=55), end)
    clicks = sorted((d, v["clicks"]) for d, v in days.items())
    impr = sorted((d, v["impressions"]) for d, v in days.items())
    alerts: list[dict] = []

    def week(series, offset):
        return sum(v for d, v in series if end - timedelta(days=offset + 6) <= d <= end - timedelta(days=offset))

    prev_clicks = week(clicks, 7)
    small = prev_clicks < MIN_WEEK_CLICKS
    shift = _changepoint(clicks, end - timedelta(days=13), end - timedelta(days=2))
    shift_fired = False
    if shift and _real_drop(clicks, shift, min_daily=1.5):
        ratio = shift[2] / shift[1]
        if ratio <= 1 - SHIFT_DROP * (2 if small else 1):
            shift_fired = True
            alerts.append({"kind": "level_shift", "severity": "high" if ratio <= 0.6 else "medium",
                           "since": shift[0].isoformat(), "change": round(ratio - 1, 3),
                           "message": f"Google clicks dropped {round((1 - ratio) * 100)}% since {shift[0].isoformat()} "
                                      f"({shift[2]:.1f} a day, was {shift[1]:.1f})."})
    for name, series, prev in (("clicks", clicks, prev_clicks), ("impressions", impr, week(impr, 7))):
        if name == "clicks" and shift_fired:
            continue
        cur = week(series, 0)
        floor = 10 if name == "clicks" else 100
        limit = WOW_DROP * (2 if small else 1)
        # Percent rule plus a count test: on small numbers 20% is often just chance.
        if prev >= floor and (prev - cur) / prev >= limit and (prev - cur) / prev ** 0.5 >= 3:
            alerts.append({"kind": f"week_{name}", "severity": "high" if (prev - cur) / prev >= 2 * limit else "medium",
                           "change": _pct(cur, prev),
                           "message": f"Google {name} last 7 days: {cur:,} (week before: {prev:,}, "
                                      f"{round((prev - cur) / prev * 100)}% down)."})
    values = dict(clicks)
    for k in range(7):
        d = end - timedelta(days=k)
        base = [values[d - timedelta(days=j)] for j in range(1, 29) if d - timedelta(days=j) in values]
        if len(base) < 21:
            continue
        med = statistics.median(base)
        mad = statistics.median(abs(x - med) for x in base) * 1.4826
        if med >= 10 and values[d] < 0.5 * med and values[d] < med - 4 * max(mad, 1):
            alerts.append({"kind": "bad_day", "severity": "medium", "date": d.isoformat(),
                           "message": f"{d.isoformat()}: {values[d]} clicks, a normal day has about {round(med)}. "
                                      "One day can be a Google reporting glitch; it matters if it repeats."})
            break
    gone = []
    for r in conn.execute(
            """SELECT page, SUM(clicks) c, SUM(impressions) i,
                      COUNT(DISTINCT CAST((julianday(?) - julianday(date)) / 7 AS INTEGER)) weeks
               FROM gsc_metrics WHERE site_id = ? AND query = '' AND impressions > 0 AND date BETWEEN ? AND ?
               GROUP BY page""",
            (end.isoformat(), site["id"], (end - timedelta(days=34)).isoformat(), (end - timedelta(days=7)).isoformat())):
        if r["weeks"] >= 4 and r["i"] >= 20:
            recent = conn.execute(
                """SELECT COALESCE(SUM(impressions), 0) FROM gsc_metrics WHERE site_id = ? AND query = ''
                   AND page = ? AND date > ?""", (site["id"], r["page"], (end - timedelta(days=7)).isoformat())).fetchone()[0]
            if recent == 0:
                gone.append({"page": r["page"], "clicks_before": r["c"], "impressions_before": r["i"]})
    if gone:
        gone.sort(key=lambda g: -g["clicks_before"])
        alerts.append({"kind": "pages_gone", "severity": "high" if any(g["clicks_before"] >= 10 for g in gone) else "medium",
                       "pages": gone[:10], "count": len(gone),
                       "message": f"{len(gone)} page(s) Google showed every week for a month got no impressions in the "
                                  f"last 7 days (for example {gone[0]['page']}). Check them in the Page inspector."})
    order = {"high": 0, "medium": 1}
    alerts.sort(key=lambda a: order[a["severity"]])
    return {"end": end.isoformat(), "alerts": alerts, "all_clear": not alerts,
            "note": "Search Console data runs about 3 days behind." if not alerts else None}


# --------------------------------------------------------------------------- 2. why did traffic drop?

def _bands(conn, site_id: int, start: date, end: date) -> dict[str, float]:
    bands = {"1-3": 0, "4-10": 0, "11-20": 0, "21+": 0}
    total = 0
    for r in conn.execute(
            """SELECT position, impressions FROM gsc_metrics WHERE site_id = ? AND query != '' AND date BETWEEN ? AND ?""",
            (site_id, start.isoformat(), end.isoformat())):
        p, i = r["position"], r["impressions"]
        total += i
        bands["1-3" if p <= 3.5 else "4-10" if p <= 10.5 else "11-20" if p <= 20.5 else "21+"] += i
    return {k: round(v / total, 3) if total else 0.0 for k, v in bands.items()}


def _by(conn, site_id: int, sql_group: str, start: date, end: date) -> dict[str, dict]:
    if sql_group in ("country", "device"):
        rows = conn.execute(
            """SELECT value k, SUM(clicks) c, SUM(impressions) i FROM gsc_dims WHERE site_id = ? AND dimension = ?
               AND date BETWEEN ? AND ? GROUP BY value""", (site_id, sql_group, start.isoformat(), end.isoformat()))
    elif sql_group == "page":
        rows = conn.execute(
            """SELECT page k, SUM(clicks) c, SUM(impressions) i,
                      SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
               FROM gsc_metrics WHERE site_id = ? AND query = '' AND date BETWEEN ? AND ? GROUP BY page""",
            (site_id, start.isoformat(), end.isoformat()))
    else:
        rows = conn.execute(
            """SELECT query k, SUM(clicks) c, SUM(impressions) i,
                      SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
               FROM gsc_metrics WHERE site_id = ? AND query != '' AND date BETWEEN ? AND ? GROUP BY query""",
            (site_id, start.isoformat(), end.isoformat()))
    return {r["k"]: dict(r) for r in rows}


def _hidden_clicks(conn, site_id: int, start: date, end: date) -> tuple[int, int]:
    """(site clicks, clicks Google reports without the search: anonymised and rare searches)."""
    total = _window(conn, site_id, start, end)["clicks"]
    q = conn.execute("""SELECT COALESCE(SUM(clicks), 0) FROM gsc_metrics WHERE site_id = ? AND query != ''
                        AND date BETWEEN ? AND ?""", (site_id, start.isoformat(), end.isoformat())).fetchone()[0]
    return total, max(0, total - q)


def diagnose_drop(conn: sqlite3.Connection, site: sqlite3.Row, *, days: int = 90, since: str | None = None) -> dict:
    """Find the day traffic broke, compare equal windows before and after, and test the usual causes in
    order. Each cause says whether the data fits it and shows the numbers."""
    sid = site["id"]
    end = _end(conn, sid)
    if not end:
        return {"found": False, "note": "No Search Console data yet."}
    first = max(_start(conn, sid), end - timedelta(days=days - 1))
    if since:
        brk = date.fromisoformat(since)
    else:
        series = sorted((d, v["clicks"]) for d, v in _daily(conn, sid, first, end).items())
        # At least 7 days after the break, so a few quiet days are not called a drop.
        cp = _changepoint(series, first + timedelta(days=14), end - timedelta(days=6))
        if not cp or not _real_drop(series, cp):
            return {"found": False, "end": end.isoformat(),
                    "note": "No real drop in Google clicks in this period: day-to-day ups and downs only."}
        brk = cp[0]
    span = min(28, (end - brk).days + 1)
    a_start, a_end = brk, brk + timedelta(days=span - 1)
    b_start, b_end = brk - timedelta(days=span), brk - timedelta(days=1)
    before, after = _window(conn, sid, b_start, b_end), _window(conn, sid, a_start, a_end)
    loss = before["clicks"] - after["clicks"]
    out: dict = {"found": True, "break": brk.isoformat(), "before": before, "after": after,
                 "clicks_change": _pct(after["clicks"], before["clicks"]),
                 "impressions_change": _pct(after["impressions"], before["impressions"])}
    causes: list[dict] = []

    def cause(key: str, title: str, fits: bool, evidence: str, action: str) -> None:
        causes.append({"key": key, "title": title, "fits": fits, "evidence": evidence, "action": action})

    ic = out["impressions_change"] or 0
    cc = out["clicks_change"] or 0
    # Judge rankings and click rates on the pages that carry the loss: a site average hides one page's slip.
    pb0, pa0 = _by(conn, sid, "page", b_start, b_end), _by(conn, sid, "page", a_start, a_end)
    lost_by_page = {p: (pb0[p]["c"] or 0) - (pa0.get(p, {}).get("c") or 0) for p in pb0}
    lost_total = sum(v for v in lost_by_page.values() if v > 0)
    weight = slip = imp_b = imp_a = 0.0
    for p, v in lost_by_page.items():
        if v > 0 and pb0[p]["pos"] and pa0.get(p, {}).get("pos"):
            weight += v
            slip += v * (pa0[p]["pos"] - pb0[p]["pos"])
            imp_b += pb0[p]["i"] or 0
            imp_a += pa0[p]["i"] or 0
    loser_slip = slip / weight if weight else None
    loser_impr = (imp_a - imp_b) / imp_b if imp_b else None
    covered = weight / lost_total if lost_total else 0
    cause("rankings", "The pages that lost also fell in Google",
          cc <= -0.15 and loser_slip is not None and loser_slip >= 2 and covered >= 0.5,
          f"On the pages that lost clicks, the position moved {loser_slip:+.1f} places on average (weighted by clicks lost)."
          if loser_slip is not None else "No position data for the pages that lost.",
          "Competitors overtook these pages. Compare them with the pages now above them: update facts and dates, "
          "answer the search better, add internal links. Check the Google update dashboard for the date.")
    cause("ctr", "Fewer people click (same rankings)",
          cc <= -0.15 and loser_slip is not None and abs(loser_slip) < 1 and (loser_impr or 0) > -0.15,
          f"Clicks {cc:+.0%}; on the pages that lost, position moved {loser_slip:+.1f} and impressions {loser_impr:+.0%}."
          if loser_slip is not None and loser_impr is not None else f"Clicks {cc:+.0%}, impressions {ic:+.0%}.",
          "Your result looks less attractive, or Google added something above it (ads, AI answer, maps). "
          "Rewrite titles and descriptions of the pages that lost most; check the search results by hand.")
    bb, ba = _bands(conn, sid, b_start, b_end), _bands(conn, sid, a_start, a_end)
    band_move = max(abs(ba[k] - bb[k]) for k in bb)
    cause("demand", "Fewer searches, or pages left Google",
          ic <= -0.20 and band_move < 0.05,
          f"Impressions {ic:+.0%} while the share of impressions per ranking band barely moved "
          f"(largest change {band_move:.0%}).",
          "Either people search less (season, news) or some pages dropped out of Google. Check the pages that lost "
          "most in the Page inspector and Search Console's Pages report.")
    for dim, label in (("device", "device"), ("country", "country")):
        b, a = _by(conn, sid, dim, b_start, b_end), _by(conn, sid, dim, a_start, a_end)
        losses = sorted(((k, (b[k]["c"] or 0) - (a.get(k, {}).get("c") or 0)) for k in b), key=lambda x: -x[1])
        dim_loss = sum(max(0, x[1]) for x in losses)
        top = losses[0] if losses else None
        fits = bool(top) and dim_loss >= 10 and top[1] >= 0.7 * dim_loss and len(b) > 1
        cause(f"{dim}", f"One {label} carries the loss",
              fits, f"{top[0] if top else '-'}: {top[1] if top else 0} of {dim_loss} lost clicks." if top else "No data.",
              "A problem specific to that " + ("device: check the mobile or desktop layout and speed of the pages that lost."
                                               if dim == "device" else "country: check hreflang, local pages and that country's search results."))
    tb, hb = _hidden_clicks(conn, sid, b_start, b_end)
    ta, ha = _hidden_clicks(conn, sid, a_start, a_end)
    sb, sa = (hb / tb if tb else 0), (ha / ta if ta else 0)
    cause("reporting", "A reporting effect, not a real loss",
          sa - sb >= 0.15 and abs(cc) < 0.10,
          f"Clicks Google reports without the search: {sb:.0%} before, {sa:.0%} after.",
          "Search Console hid more searches; per-search reports shrink while real traffic holds. Nothing to fix.")
    qb, qa = _by(conn, sid, "query", b_start, b_end), _by(conn, sid, "query", a_start, a_end)
    compared = [(q, qb[q]["pos"], qa[q]["pos"]) for q in qb if q in qa and qb[q]["pos"] and qa[q]["pos"] and (qb[q]["i"] or 0) >= 5]
    slipped = sum(1 for _, p0, p1 in compared if 1 <= p1 - p0 <= 5)
    share = slipped / len(compared) if compared else 0
    nearby = [e for e in _near(events(conn, site, brk - timedelta(days=30), brk + timedelta(days=30)), brk)
              if e["kind"] in ("core", "spam", "data")]
    update_note = (" Around that date: " + "; ".join(e["label"] for e in nearby) + ".") if nearby else ""
    out["outside_events"] = nearby
    cause("algorithm", "A Google update or a reporting change",
          (len(compared) >= 10 and share >= 0.5) or any(e["kind"] in ("core", "spam", "data") for e in nearby),
          f"{slipped} of {len(compared)} searches lost 1-5 places.{update_note}",
          "Typical of a Google ranking update. Compare the date with Google's Search Status Dashboard "
          "(status.search.google.com); improve the pages that lost most rather than chasing every search.")
    pb, pa = _by(conn, sid, "page", b_start, b_end), _by(conn, sid, "page", a_start, a_end)
    lost_pages = {p for p in pb if (pb[p]["c"] or 0) - (pa.get(p, {}).get("c") or 0) >= max(3, 0.1 * max(loss, 0))}
    window = ((brk - timedelta(days=7)).isoformat(), (brk + timedelta(days=7)).isoformat() + "T23:59:59Z")
    published = [dict(r) for r in conn.execute(
        """SELECT id, url, kind, published_at FROM proposals WHERE site_id = ? AND published_at BETWEEN ? AND ?
           ORDER BY published_at""", (sid, *window))]
    on_losers = [p for p in published if p["url"] in lost_pages]
    new_issues = [dict(r) for r in conn.execute(
        """SELECT i.code, p.url FROM issues i JOIN pages p ON p.id = i.page_id WHERE i.site_id = ? AND i.severity = 'high'
           AND i.first_seen BETWEEN ? AND ?""", (sid, *window)) if r["url"] in lost_pages]
    cause("site_change", "A change on the site, on the pages that lost",
          bool(on_losers or new_issues),
          (f"{len(on_losers)} change(s) published within a week of the break on pages that lost clicks"
           if on_losers else "No published change on the pages that lost clicks")
          + (f"; new serious issues there: {', '.join(sorted({i['code'] for i in new_issues}))}." if new_issues else "."),
          "Look at those first: roll back a change that touched a losing page (History screen), or fix the new issue.")
    out["published_nearby"] = published
    causes.sort(key=lambda c: not c["fits"])
    losers = sorted(({"page": p, "clicks_before": pb[p]["c"] or 0, "clicks_after": (pa.get(p, {}).get("c") or 0),
                      "position_before": round(pb[p]["pos"], 1) if pb[p]["pos"] else None,
                      "position_after": round(pa[p]["pos"], 1) if pa.get(p, {}).get("pos") else None}
                     for p in pb), key=lambda x: x["clicks_after"] - x["clicks_before"])
    q_losers = sorted(({"query": q, "clicks_before": qb[q]["c"] or 0, "clicks_after": (qa.get(q, {}).get("c") or 0),
                        "position_before": round(qb[q]["pos"], 1) if qb[q]["pos"] else None,
                        "position_after": round(qa[q]["pos"], 1) if qa.get(q, {}).get("pos") else None}
                       for q in qb), key=lambda x: x["clicks_after"] - x["clicks_before"])
    out.update(causes=causes, likely=[c["title"] for c in causes if c["fits"]], lost_clicks=loss,
               pages=[x for x in losers if x["clicks_after"] < x["clicks_before"]][:10],
               queries=[x for x in q_losers if x["clicks_after"] < x["clicks_before"]][:10],
               bands={"before": bb, "after": ba})
    return out


# --------------------------------------------------------------------------- 3. decaying pages

def content_decay(conn: sqlite3.Connection, site: sqlite3.Row, *, recent_days: int = 28) -> dict:
    """Pages whose clicks fell from their best 28 days (at least 8 weeks ago) to the last 28 days, with one
    action each, chosen by which number moved first. Ranked by clicks lost, not by percentage."""
    sid = site["id"]
    end, first = _end(conn, sid), _start(conn, sid)
    if not end or (end - first).days < 84:
        return {"pages": [], "note": "Needs at least 3 months of Search Console data (more is better: up to 16 months).",
                "history_days": (end - first).days + 1 if end else 0}
    r_start = end - timedelta(days=recent_days - 1)
    brand = brand_terms(site)
    last_peak_end = end - timedelta(days=56)
    blocks = []
    b_end = last_peak_end
    while b_end - timedelta(days=27) >= first:
        blocks.append((b_end - timedelta(days=27), b_end))
        b_end -= timedelta(days=7)
    if not blocks:
        return {"pages": [], "note": "Not enough history before the last two months."}
    per_page: dict[str, dict] = {}
    for bs, be in blocks:
        for r in conn.execute(
                """SELECT page, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND query = '' AND date BETWEEN ? AND ?
                   GROUP BY page""", (sid, bs.isoformat(), be.isoformat())):
            cur = per_page.get(r["page"])
            if cur is None or (r["c"] or 0) > cur["clicks"]:
                per_page[r["page"]] = {"clicks": r["c"] or 0, "start": bs, "end": be}
    out = []
    for page, peak in per_page.items():
        if peak["clicks"] < DECAY_MIN_PEAK:
            continue
        now = _window(conn, sid, r_start, end, page=page)
        then = _window(conn, sid, peak["start"], peak["end"], page=page)
        lost = then["clicks"] - now["clicks"]
        if lost <= 0 or lost / then["clicks"] < 0.2:
            continue
        drop = lost / then["clicks"]
        pos_change = (now["position"] - then["position"]) if now["position"] and then["position"] else None
        impr_ratio = now["impressions"] / then["impressions"] if then["impressions"] else 0
        ctr_ratio = (now["ctr"] / then["ctr"]) if now["ctr"] and then["ctr"] else 0
        qthen = {r["query"]: r["c"] or 0 for r in conn.execute(
            """SELECT query, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND page = ? AND query != ''
               AND date BETWEEN ? AND ? GROUP BY query""", (sid, page, peak["start"].isoformat(), peak["end"].isoformat()))}
        qnow = {r["query"]: r["c"] or 0 for r in conn.execute(
            """SELECT query, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND page = ? AND query != ''
               AND date BETWEEN ? AND ? GROUP BY query""", (sid, page, r_start.isoformat(), end.isoformat()))}
        q_losses = sorted(((q, c - qnow.get(q, 0)) for q, c in qthen.items()), key=lambda x: -x[1])
        q_lost_total = sum(max(0, x[1]) for x in q_losses)
        top_q = q_losses[0] if q_losses else None
        if top_q and q_lost_total and top_q[1] >= 0.6 * q_lost_total and top_q[1] >= 5 and is_brand(top_q[0], brand):
            action, why = "Protect your name", (f"Your own name lost the clicks: “{top_q[0]}” ({top_q[1]} clicks). Search it "
                                                "yourself: a directory, a competitor's ad or a review site may now sit above you. "
                                                "Keep your Google Business Profile and homepage title clear.")
        elif top_q and q_lost_total and top_q[1] >= 0.6 * q_lost_total and top_q[1] >= 5:
            action, why = "Retarget", f"One search carried the loss: “{top_q[0]}” ({top_q[1]} clicks). See who ranks for it now and rework the page for it."
        elif pos_change is not None and pos_change >= 2:
            action, why = "Refresh", f"It slipped {pos_change:.1f} places. Update facts and dates, add what newer pages cover, and link to it from strong pages."
        elif impr_ratio <= 0.5 and (pos_change is None or abs(pos_change) < 2):
            action, why = "Consolidate or retire", "Google shows it half as often at the same rank: fewer searches. Check the season first; if the topic faded, merge it into a related page and redirect."
        elif ctr_ratio and ctr_ratio <= 0.7 and pos_change is not None and abs(pos_change) < 1:
            action, why = "Rewrite title", "Same rank, fewer clicks: the title and description lost their pull, or Google added something above it."
        else:
            action, why = "Internal links", "A mild, mixed decline. Link to it from your most visited pages and keep it up to date."
        out.append({"page": page, "clicks_peak": then["clicks"], "clicks_now": now["clicks"], "lost": lost,
                    "drop": round(drop, 3), "severity": "severe" if drop > 0.5 else "moderate" if drop >= 0.2 else "mild",
                    "peak": {"start": peak["start"].isoformat(), "end": peak["end"].isoformat()},
                    "position_peak": then["position"], "position_now": now["position"],
                    "impressions_peak": then["impressions"], "impressions_now": now["impressions"],
                    "action": action, "why": why, "top_lost_queries": [{"query": q, "lost": n} for q, n in q_losses[:3] if n > 0]})
    out.sort(key=lambda x: -x["lost"])
    # Pages Google never shows: indexable pages from the latest crawl with no impressions in 28 days.
    from .checks import latest_crawl
    crawl = latest_crawl(conn, sid)
    never = []
    if crawl and (end - first).days >= 27:
        shown = {r[0] for r in conn.execute(
            "SELECT DISTINCT page FROM gsc_metrics WHERE site_id = ? AND query = '' AND impressions > 0 AND date >= ?",
            (sid, r_start.isoformat()))}
        for r in conn.execute(
                """SELECT p.url FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?
                   AND s.status_code = 200 AND s.content_type LIKE 'text/html%' AND s.final_url = p.url
                   AND COALESCE(s.meta_robots, '') NOT LIKE '%noindex%' AND COALESCE(s.x_robots_tag, '') NOT LIKE '%noindex%'""",
                (crawl["id"],)):
            if r["url"] not in shown:
                never.append(r["url"])
    return {"pages": out, "history_days": (end - first).days + 1, "recent": {"start": r_start.isoformat(), "end": end.isoformat()},
            "not_shown": sorted(never), "not_shown_note":
            "Indexable pages Google did not show once in 28 days. A few are normal; many mean thin or duplicate pages "
            "(index bloat) or pages Google has not indexed."}


# --------------------------------------------------------------------------- 4. titles that underperform

def site_ctr_curve(conn: sqlite3.Connection, site_id: int, start: date, end: date, brand: list[str]) -> dict[int, float]:
    """The site's own click-through rate per rounded position (non-brand searches, 100+ impressions)."""
    acc: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for r in conn.execute(
            """SELECT query, position, clicks, impressions FROM gsc_metrics WHERE site_id = ? AND query != ''
               AND date BETWEEN ? AND ?""", (site_id, start.isoformat(), end.isoformat())):
        if is_brand(r["query"], brand):
            continue
        p = max(1, round(r["position"]))
        acc[p][0] += r["clicks"]
        acc[p][1] += r["impressions"]
    return {p: c / i for p, (c, i) in acc.items() if i >= SITE_CURVE_MIN}


def ctr_gaps(conn: sqlite3.Connection, site: sqlite3.Row, *, days: int = 28, limit: int = 30) -> dict:
    """Searches where your result gets fewer clicks than results at the same position usually get, while
    the position held steady. Missed clicks = impressions x (expected CTR - your CTR)."""
    sid = site["id"]
    end = _end(conn, sid)
    if not end:
        return {"pages": [], "searches": [], "note": "No Search Console data yet."}
    start = end - timedelta(days=days - 1)
    brand = brand_terms(site)
    curve = site_ctr_curve(conn, sid, start, end, brand)
    rows: dict[tuple[str, str], dict] = {}
    for r in conn.execute(
            """SELECT query, page, date, clicks, impressions, position FROM gsc_metrics WHERE site_id = ? AND query != ''
               AND date BETWEEN ? AND ?""", (sid, start.isoformat(), end.isoformat())):
        k = (r["query"], r["page"])
        d = rows.setdefault(k, {"c": 0, "i": 0, "pi": 0.0, "positions": []})
        d["c"] += r["clicks"]
        d["i"] += r["impressions"]
        d["pi"] += r["position"] * r["impressions"]
        if r["impressions"] >= 2:
            d["positions"].append(r["position"])
    searches = []
    for (q, page), d in rows.items():
        if d["i"] < CTR_MIN_IMPRESSIONS or is_brand(q, brand):
            continue
        pos = d["pi"] / d["i"]
        if pos > 20 or len(d["positions"]) < 3 or max(d["positions"]) - min(d["positions"]) > 2.5:
            continue
        p = max(1, round(pos))
        expected = curve.get(p, expected_ctr(pos))
        actual = d["c"] / d["i"]
        gap = d["i"] * (expected - actual)
        if gap < 2 or actual >= 0.7 * expected:
            continue
        searches.append({"query": q, "page": page, "position": round(pos, 1), "impressions": d["i"], "clicks": d["c"],
                         "ctr": round(actual, 4), "expected_ctr": round(expected, 4), "missed_clicks": round(gap, 1),
                         "expected_from": "your site" if p in curve else "typical CTR"})
    searches.sort(key=lambda s: -s["missed_clicks"])
    by_page: dict[str, dict] = {}
    for s in searches:
        pg = by_page.setdefault(s["page"], {"page": s["page"], "missed_clicks": 0.0, "searches": []})
        pg["missed_clicks"] += s["missed_clicks"]
        pg["searches"].append(s["query"])
    pages = sorted(by_page.values(), key=lambda p: -p["missed_clicks"])
    for p in pages:
        p["missed_clicks"] = round(p["missed_clicks"] * 30 / days, 1)
        p["searches"] = p["searches"][:5]
        p["action"] = ("Rewrite the title and description so they answer these searches directly; "
                       "re-check the click rate at the same position after 4 weeks.")
    return {"days": days, "pages": pages[:limit], "searches": searches[:limit * 2],
            "curve_positions": sorted(curve), "brand_terms": brand}


# --------------------------------------------------------------------------- 5. brand vs non-brand

def _label(base_url: str) -> str:
    host = (urlsplit(base_url).hostname or "").lower().removeprefix("www.")
    return host.split(".")[0] if host else ""


def brand_terms(site: sqlite3.Row) -> list[str]:
    """The owner's brand terms; without any set, the domain name (e.g. 'northwind' for northwind.com)."""
    cfg = json.loads(site["config"] or "{}")
    terms = cfg.get("brand_terms")
    if terms:
        return list(terms)
    from .authority import _brand_words

    label = _label(site["base_url"])
    words = {w for w in _brand_words(site) if len(w) >= 4 and not w.isdigit()}
    if len(label) >= 4 and not label.isdigit():
        words.add(label)
    return sorted(words)


def _squash(s: str) -> str:
    return re.sub(r"[\s\-_.']", "", s.lower())


def is_brand(query: str, terms: list[str]) -> bool:
    q = query.lower()
    for t in terms:
        if t.startswith("re:"):
            try:
                if re.search(t[3:], q, re.I):
                    return True
            except re.error:
                continue
        elif t and (t.lower() in q or _squash(t) in _squash(q)):
            return True
    return False


def suggest_brand_terms(conn: sqlite3.Connection, site: sqlite3.Row, days: int = 90) -> list[str]:
    """Searches that look like the brand but no term matches yet: the domain with or without its extension,
    split words, typos one letter off."""
    label = _label(site["base_url"])
    terms = brand_terms(site)
    if len(label) < 4:
        return []
    end = _end(conn, site["id"])
    if not end:
        return []
    out = []
    for r in conn.execute(
            """SELECT query, SUM(impressions) i FROM gsc_metrics WHERE site_id = ? AND query != '' AND date >= ?
               GROUP BY query ORDER BY i DESC LIMIT 2000""", (site["id"], (end - timedelta(days=days)).isoformat())):
        q = r["query"]
        if is_brand(q, terms):
            continue
        for word in re.findall(r"[a-z0-9]+", q.lower()):
            if len(word) >= 4 and _close(word, label):
                out.append(word)
    return sorted(set(out))[:20]


def _close(a: str, b: str) -> bool:
    """One edit apart (a typo of the brand)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return a == b
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, l = (a, b) if len(a) < len(b) else (b, a)
    return any(l[:i] + l[i + 1:] == s for i in range(len(l)))


def brand_split(conn: sqlite3.Connection, site: sqlite3.Row, *, days: int = 28) -> dict:
    """Clicks from people who already know you (brand searches) vs new people (everything else), now vs the
    period before. Growth carried by brand searches is demand, not SEO. Searches Google hides are counted
    as 'not reported', so the brand share shown is a minimum."""
    sid = site["id"]
    end = _end(conn, sid)
    if not end:
        return {"note": "No Search Console data yet."}
    terms = brand_terms(site)
    cur_start = end - timedelta(days=days - 1)
    prev_start, prev_end = cur_start - timedelta(days=days), cur_start - timedelta(days=1)

    def period(a: date, b: date) -> dict:
        total = _window(conn, sid, a, b)
        brand = {"clicks": 0, "impressions": 0}
        other = {"clicks": 0, "impressions": 0}
        for r in conn.execute(
                """SELECT query, SUM(clicks) c, SUM(impressions) i FROM gsc_metrics WHERE site_id = ? AND query != ''
                   AND date BETWEEN ? AND ? GROUP BY query""", (sid, a.isoformat(), b.isoformat())):
            tgt = brand if is_brand(r["query"], terms) else other
            tgt["clicks"] += r["c"] or 0
            tgt["impressions"] += r["i"] or 0
        hidden = max(0, total["clicks"] - brand["clicks"] - other["clicks"])
        return {"total_clicks": total["clicks"], "brand": brand, "non_brand": other, "not_reported_clicks": hidden,
                "brand_share": round(brand["clicks"] / total["clicks"], 3) if total["clicks"] else None,
                "not_reported_share": round(hidden / total["clicks"], 3) if total["clicks"] else None}

    cur, prev = period(cur_start, end), period(prev_start, prev_end)
    growth = {"total": cur["total_clicks"] - prev["total_clicks"],
              "brand": cur["brand"]["clicks"] - prev["brand"]["clicks"],
              "non_brand": cur["non_brand"]["clicks"] - prev["non_brand"]["clicks"]}
    notes = []
    pb = prev["brand"]["clicks"]
    if growth["total"] > 0 and growth["brand"] > growth["non_brand"]:
        notes.append("Most of the growth came from brand searches: more people looking for you by name, not new rankings.")
    elif growth["non_brand"] > 0:
        notes.append("Non-brand searches grew: new people are finding you through rankings.")
    elif growth["non_brand"] < 0:
        notes.append("Non-brand clicks fell: rankings or demand for your topics dropped (see the drop analysis).")
    if pb >= 10 and growth["brand"] <= -0.2 * pb:
        notes.append(f"Brand clicks fell {round(-growth['brand'] / pb * 100)}%: fewer people search your name, or something now "
                     "ranks above you for it (search your name and look).")
    verdict = " ".join(notes) or None
    return {"days": days, "terms": terms, "terms_automatic": not json.loads(site["config"] or "{}").get("brand_terms"),
            "current": cur, "previous": prev, "growth": growth, "verdict": verdict,
            "suggested_terms": suggest_brand_terms(conn, site)}


def set_brand_terms(conn: sqlite3.Connection, name: str, terms: list[str]) -> list[str]:
    from . import sites

    clean = []
    for t in terms:
        t = t.strip()
        if not t:
            continue
        if t.startswith("re:"):
            try:
                re.compile(t[3:])
            except re.error as exc:
                raise ValueError(f"{t!r} is not a valid pattern: {exc}") from None
        clean.append(t if t.startswith("re:") else t.lower())
    sites.update_config(conn, name, brand_terms=clean or None)
    return clean


# --------------------------------------------------------------------------- 6. what kind of searches arrive

QUERY_TYPES = [
    ("operator", "Search operators (site:, inurl:)", re.compile(r"(^|\s)(site|inurl|intitle|intext|related|cache|filetype):", re.I)),
    ("error", "Pasted error messages", re.compile(r"\b(error|exception|traceback|failed to|cannot find|0x[0-9a-f]{4,})\b", re.I)),
    ("reply", "Chat replies (“yes”, “show me”)", re.compile(r"^(yes|no|ok|okay|sure|thanks|thank you|show me|tell me more|continue|go on|more)\b.{0,20}$", re.I)),
    ("follow_up", "Follow-ups (“what about…”)", re.compile(r"^(what about|how about|and what|what if|also|and how)\b", re.I)),
    ("prompt", "Instructions to an assistant", re.compile(r"^(please |can you |could you |help me |write |give me |list |create |make me |explain |compare |act as )", re.I)),
    ("question", "Long conversational questions (10+ words)", re.compile(r"^(what|why|how|when|where|who|which|can|do|does|is|are|should|will|could)\b(\s+\S+){9,}", re.I)),
]


def query_type(query: str) -> str:
    for key, _, rx in QUERY_TYPES:
        if rx.search(query.strip()):
            return key
    return "long" if len(query.split()) >= 10 else "keyword"


def query_types(conn: sqlite3.Connection, site: sqlite3.Row, *, months: int = 6) -> dict:
    """Share of impressions by kind of search, per month. Assistant-style searches (long questions, follow-ups,
    pasted prompts) are growing as people search the way they talk to AI; operator searches are often SEO tools."""
    sid = site["id"]
    end = _end(conn, sid)
    if not end:
        return {"months": [], "types": []}
    start = (end.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    acc: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    examples: dict[str, list[str]] = defaultdict(list)
    for r in conn.execute(
            """SELECT substr(date, 1, 7) m, query, SUM(impressions) i FROM gsc_metrics WHERE site_id = ? AND query != ''
               AND date >= ? GROUP BY m, query""", (sid, start.isoformat())):
        t = query_type(r["query"])
        acc[r["m"]][t] += r["i"] or 0
        if t not in ("keyword",) and len(examples[t]) < 3 and r["query"] not in examples[t]:
            examples[t].append(r["query"])
    labels = {k: label for k, label, _ in QUERY_TYPES} | {"long": "Long searches (10+ words)", "keyword": "Classic keywords"}
    months_out = []
    for m in sorted(acc):
        total = sum(acc[m].values())
        months_out.append({"month": m, "impressions": total,
                           "share": {k: round(v / total, 3) for k, v in acc[m].items()} if total else {}})
    return {"months": months_out, "types": [{"key": k, "label": v, "examples": examples.get(k, [])} for k, v in labels.items()],
            "note": "Leave operator searches out of keyword work: they are usually SEO tools, not customers."}


# --------------------------------------------------------------------------- everything for the screen

def report(conn: sqlite3.Connection, site: sqlite3.Row) -> dict:
    end = _end(conn, site["id"]) or date.today()
    return {"events": events(conn, site, end - timedelta(days=120), date.today()),"alerts": anomalies(conn, site), "drop": diagnose_drop(conn, site), "decay": content_decay(conn, site),
            "ctr": ctr_gaps(conn, site), "brand": brand_split(conn, site), "query_types": query_types(conn, site)}
