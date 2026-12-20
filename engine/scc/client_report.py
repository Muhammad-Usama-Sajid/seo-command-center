"""Shareable SEO report: one self-contained HTML file (inline styles and charts, no scripts) and a PDF.

For a client, a manager or your own records. Covers a period (default: last 28 days): what changed in
Google, work published, site health, speed, backlinks, AI visibility and what to do next. Every number
comes from the local database; text from crawled pages is escaped.
"""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import authority, checks, geo, insights, speed
from .config import data_dir

SEV = {"high": "Error", "medium": "Warning", "low": "Notice"}


def build(conn: sqlite3.Connection, site, days: int = 28) -> dict:
    sid = site["id"]
    periods = insights.gsc_periods(conn, sid, days=days)
    kws = insights.keywords(conn, sid, days=days)
    movers = sorted([k for k in kws if k["position_change"] is not None and abs(k["position_change"]) >= 1],
                    key=lambda k: -abs(k["position_change"]) * (k["impressions"] ** 0.5))
    trend = checks.trends(conn, sid)
    end = date.today()
    start = end - timedelta(days=days)
    work = [dict(r) for r in conn.execute(
        """SELECT id, kind, url, after_value, published_at, status, results FROM proposals
           WHERE site_id = ? AND published_at IS NOT NULL AND published_at >= ? ORDER BY published_at""",
        (sid, start.isoformat()))]
    pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE site_id = ? AND status = 'pending'", (sid,)).fetchone()[0]
    open_issues = checks.open_issues(conn, sid)
    whats_new = checks.whats_new(conn, sid)
    bl = authority.summary(conn, site)
    ai = geo.visibility(conn, site)
    return {
        "site": {"name": site["name"], "url": site["base_url"]},
        "period": {"days": days, "start": start.isoformat(), "end": end.isoformat(),
                   "search_data_end": periods["end"] if periods else None},
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "search": {"periods": periods, "daily": insights.gsc_daily(conn, sid, days=days),
                   "keywords": len(kws), "bands": insights.position_bands(kws),
                   "top_keywords": kws[:10], "movers_up": [k for k in movers if k["position_change"] > 0][:5],
                   "movers_down": [k for k in movers if k["position_change"] < 0][:5]},
        "health": {"now": trend[-1]["health"] if trend else None,
                   "before": trend[-2]["health"] if len(trend) > 1 else None,
                   "counts": checks.counts(open_issues),
                   "top": [r for r in whats_new if r["count"]][:8]},
        "work": [{"kind": w["kind"], "url": w["url"], "published_at": w["published_at"][:10], "status": w["status"],
                  "results": json.loads(w["results"] or "{}")} for w in work],
        "pending": pending,
        "speed": insights.speed_summary(conn, sid), "speed_pages": speed.latest(conn, sid)[:8],
        "backlinks": bl["totals"], "top_domains": bl["domains"][:8],
        "ai": {"totals": ai["totals"], "gaps": [p["prompt"] for p in ai["prompts"] if p["gap"]][:5]},
    }


# --------------------------------------------------------------------------- the monthly brief

REAL_MOVE = 3  # places: smaller moves that cross no boundary (top 3, top 10) are noise


def _real(prev: float | None, now: float | None) -> bool:
    if prev is None or now is None:
        return False
    crossed = any((prev > b) != (now > b) for b in (3.5, 10.5))
    return abs(prev - now) >= REAL_MOVE or crossed


def brief(conn: sqlite3.Connection, site, d: dict) -> dict:
    """What a busy owner reads first: the numbers against where we started, three wins, one problem, three next
    actions, one decision. Small wobbles are called flat, never wins. Agency monthly-review practice (public
    manifold and agency-mcp skills)."""
    from . import trends

    sid, days = site["id"], d["period"]["days"]
    end = trends._end(conn, sid)
    first = trends._start(conn, sid)
    kpis = []
    if end:
        cur_start = end - timedelta(days=days - 1)
        windows = {"now": (cur_start, end), "before": (cur_start - timedelta(days=days), cur_start - timedelta(days=1))}
        if (end - first).days >= days * 2:
            windows["start"] = (first, first + timedelta(days=days - 1))
        ly = (cur_start - timedelta(days=364), end - timedelta(days=364))  # 364: same weekdays a year ago
        if first <= ly[0]:
            windows["last_year"] = ly
        vals = {k: trends._window(conn, sid, a, b) for k, (a, b) in windows.items()}
        terms = trends.brand_terms(site)

        def non_brand(a, b):
            return sum(r["c"] or 0 for r in conn.execute(
                """SELECT query, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND query != '' AND date BETWEEN ? AND ?
                   GROUP BY query""", (sid, a.isoformat(), b.isoformat())) if not trends.is_brand(r["query"], terms))
        for key, label in (("clicks", "Clicks from Google"), ("impressions", "Times shown in Google"),
                           ("position", "Average position (lower is better)")):
            kpis.append({"label": label, **{k: v[key] for k, v in vals.items()}})
        kpis.append({"label": "Clicks from people who didn't search your name",
                     **{k: non_brand(a, b) for k, (a, b) in windows.items()}})
    wins, problems = [], []
    nb = next((k for k in kpis if k["label"].startswith("Clicks from people")), None)
    if nb and nb.get("before") is not None and nb["now"] - nb["before"] >= max(10, 0.2 * nb["before"]):
        pct = f" (+{round((nb['now'] - nb['before']) / nb['before'] * 100)}%)" if nb["before"] else ""
        wins.append(f"{nb['now'] - nb['before']} more clicks from people who didn't search your name{pct}: "
                    "new customers finding you through rankings.")
    elif nb and nb.get("before") and nb["before"] - nb["now"] >= max(10, 0.2 * nb["before"]):
        problems.append(f"Clicks from people who didn't search your name fell from {nb['before']} to {nb['now']}.")
    for k in d["search"]["movers_up"]:
        if k["impressions"] >= 20 and _real(k["previous_position"], k["position"]):
            wins.append(f"\u201c{k['query']}\u201d moved from position {k['previous_position']} to {k['position']}.")
    for w in d["work"]:
        res = w["results"].get("30") or w["results"].get("14") or {}
        if res.get("verdict") == "worked":
            wins.append(f"The change to {_path(w['url'])} worked: {res.get('verdict_note')}")
        elif res.get("verdict") == "worse":
            problems.append(f"The change to {_path(w['url'])} did worse than untouched pages ({res.get('verdict_note')}). "
                            "Rolling it back is one click in History.")
    h = d["health"]
    if h["now"] is not None and h["before"] is not None and h["now"] - h["before"] >= 5:
        wins.append(f"Site health rose from {h['before']} to {h['now']}.")
    if d["backlinks"].get("new_domains_30d"):
        wins.append(f"{d['backlinks']['new_domains_30d']} new site(s) started linking to you.")
    alerts = trends.anomalies(conn, site)
    drop = trends.diagnose_drop(conn, site)
    if drop.get("found"):
        why = drop["likely"][0] if drop.get("likely") else "no single cause fits yet"
        around = "; ".join(e["label"] for e in drop.get("outside_events") or [])
        problems.insert(0, f"Clicks fell {abs(round((drop['clicks_change'] or 0) * 100))}% from {drop['break']}. Most likely: {why}."
                        + (f" Around that date: {around}." if around else ""))
    elif alerts["alerts"]:
        problems.insert(0, alerts["alerts"][0]["message"])
    for k in d["search"]["movers_down"]:
        if k["impressions"] >= 20 and _real(k["previous_position"], k["position"]):
            problems.append(f"\u201c{k['query']}\u201d slipped from position {k['previous_position']} to {k['position']}.")
            break
    if not problems:
        high = [r for r in h["top"] if r["severity"] == "high"]
        if high:
            problems.append(f"{high[0]['title']} ({high[0]['count']} page{'s' if high[0]['count'] != 1 else ''}).")
    p = d["search"]["periods"]
    flat = (p and p["previous"]["clicks"] and abs(p["current"]["clicks"] - p["previous"]["clicks"]) / p["previous"]["clicks"] < 0.1)
    note = None
    if drop.get("found") and any(c["key"] == "ctr" and c["fits"] for c in drop.get("causes", [])):
        note = ("Clicks fell while rankings held: Google is showing more on the results page (AI answers, ads, maps), "
                "so fewer people scroll to the links. The titles of the pages that lost most are the lever.")
    elif flat:
        note = "Clicks moved less than 10%: that is normal week-to-week variation, not a trend."
    decision = None
    if d["pending"]:
        decision = f"{d['pending']} proposed change(s) are ready. Approve or reject them in the dashboard so they can go live."
    else:
        decay = trends.content_decay(conn, site)
        if decay["pages"]:
            x = decay["pages"][0]
            decision = f"{_path(x['page'])} lost {x['lost']} clicks since its best month. Refresh it, or merge it into another page?"
    return {"kpis": kpis, "wins": wins[:3], "problem": problems[0] if problems else None,
            "decision": decision, "note": note}


# --------------------------------------------------------------------------- HTML

def e(v) -> str:
    return html.escape("" if v is None else str(v))


def _num(n) -> str:
    return "–" if n is None else f"{n:,}" if isinstance(n, int) else f"{n:,.1f}" if isinstance(n, float) else e(n)


def _delta(now, before, *, up_good=True, fmt="{:+,}") -> str:
    if now is None or before is None:
        return ""
    d = now - before
    if not d:
        return '<span class="flat">±0</span>'
    good = (d > 0) == up_good
    return f'<span class="{"up" if good else "down"}">{"▲" if d > 0 else "▼"} {fmt.format(abs(d)).lstrip("+")}</span>'


def _svg_line(points: list[tuple[str, int]], width=680, height=150) -> str:
    if len(points) < 2:
        return ""
    pl, pr, pt, pb = 40, 10, 10, 22
    top = max(1, max(v for _, v in points))
    x = lambda i: pl + i / (len(points) - 1) * (width - pl - pr)  # noqa: E731
    y = lambda v: pt + (1 - v / top) * (height - pt - pb)  # noqa: E731
    line = " ".join(f"{'M' if i == 0 else 'L'}{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(points))
    area = f"{line} L{x(len(points) - 1):.1f},{y(0):.1f} L{x(0):.1f},{y(0):.1f} Z"
    labels = "".join(f'<text x="{x(i):.1f}" y="{height - 6}" text-anchor="{a}">{e(points[i][0][5:])}</text>'
                     for i, a in ((0, "start"), (len(points) // 2, "middle"), (len(points) - 1, "end")))
    grid = "".join(f'<line x1="{pl}" x2="{width - pr}" y1="{y(t):.1f}" y2="{y(t):.1f}" class="g"/>'
                   f'<text x="{pl - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{t:,}</text>'
                   for t in sorted({0, round(top / 2), top}))
    return (f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" aria-label="Clicks per day">{grid}'
            f'<path d="{area}" class="a"/><path d="{line}" class="l"/>{labels}</svg>')


CSS = """
.glance .cols{display:grid;grid-template-columns:1fr 1fr;gap:18px}.glance h3{font-size:15px;margin:12px 0 4px}
.decision{background:#fdf1d8;border-left:4px solid #8a5a00;padding:8px 12px;border-radius:4px}
@media (max-width:640px){.glance .cols{grid-template-columns:1fr}}
*{box-sizing:border-box}body{margin:0;background:#f6f5f2;color:#1b1a18;font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 24px 48px}h1{font-size:26px;margin:0}h2{font-size:17px;margin:0 0 10px}
.muted{color:#6b675f}.small{font-size:12px}section{background:#fff;border:1px solid #e4e0d8;border-radius:10px;padding:18px;margin-top:14px;break-inside:avoid}
.head{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap;border-bottom:3px solid #1f5f4a;padding-bottom:12px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}.tile{border:1px solid #e4e0d8;border-radius:8px;padding:10px 12px}
.tile b{display:block;font-size:22px}.tile span{color:#6b675f;font-size:12px}.up{color:#006300;font-weight:600}.down{color:#b42318;font-weight:600}.flat{color:#6b675f}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #eee;vertical-align:top}
th{color:#6b675f;font-size:11px;text-transform:uppercase;letter-spacing:.03em}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.chart{width:100%;height:auto}.chart .l{fill:none;stroke:#2a78d6;stroke-width:2}.chart .a{fill:rgba(42,120,214,.1)}.chart .g{stroke:#e1e0d9}
.chart text{fill:#898781;font-size:10px}.pill{display:inline-block;padding:0 7px;border-radius:99px;font-size:11px;font-weight:600}
.high{background:#fde8e6;color:#b42318}.medium{background:#fdf1d8;color:#8a5a00}.low{background:#e4eef8;color:#2b5c8a}
ul{margin:6px 0 0;padding-left:18px}.url{word-break:break-all}footer{margin-top:20px;text-align:center}
@media print{body{background:#fff}main{padding:0}section{border-color:#ddd}}
"""


def _tile(label, value, delta="") -> str:
    return f'<div class="tile"><span>{e(label)}</span><b>{value}</b>{delta}</div>'


def _path(url: str) -> str:
    from urllib.parse import urlsplit
    p = urlsplit(url or "")
    return (p.path or "/") + (f"?{p.query}" if p.query else "")


KIND = {"title": "Title tag", "meta_description": "Meta description", "h1": "Main heading", "schema_jsonld": "Structured data",
        "canonical": "Canonical", "robots_meta": "Robots tag", "new_post": "New blog post", "internal_link": "Internal link",
        "redirect": "Redirect"}


def render_html(d: dict) -> str:
    s, p = d["search"], d["search"]["periods"]
    parts = [f'<div class="head"><div><div class="muted small">SEO report</div><h1>{e(d["site"]["name"])}</h1>'
             f'<div class="muted">{e(d["site"]["url"])}</div></div><div class="muted small">Last {d["period"]["days"]} days'
             f'{f" · Google data up to {e(p["end"])}" if p else ""}<br>Generated {e(d["generated"])}</div></div>']

    # --- at a glance (the monthly brief)
    b = d.get("brief")
    if b:
        cols = [("start", "When we started"), ("before", "Previous period"), ("now", "This period"),
                ("last_year", "Same time last year")]
        cols = [c for c in cols if any(c[0] in k for k in b["kpis"])]
        rows = "".join("<tr><td>" + e(k["label"]) + "</td>" + "".join(f'<td class="n">{_num(k.get(c))}</td>' for c, _ in cols)
                       + "</tr>" for k in b["kpis"])
        head = "".join(f'<th class="n">{e(lbl)}</th>' for _, lbl in cols)
        wins = "".join(f"<li>{e(w)}</li>" for w in b["wins"]) or "<li>No real change this period (moves under 3 places are noise).</li>"
        parts.append('<section class="glance"><h2>At a glance</h2>'
                     + (f'<table><thead><tr><th></th>{head}</tr></thead><tbody>{rows}</tbody></table>' if rows else "")
                     + f'<div class="cols"><div><h3>Wins</h3><ul>{wins}</ul></div>'
                     + f'<div><h3>Problem</h3><p>{e(b["problem"] or "Nothing serious this period.")}</p></div></div>'
                     + (f'<p class="muted small">{e(b["note"])}</p>' if b["note"] else "")
                     + (f'<p class="decision"><b>Your decision:</b> {e(b["decision"])}</p>' if b["decision"] else "")
                     + "</section>")

    # --- summary
    tiles = []
    h = d["health"]
    if h["now"] is not None:
        tiles.append(_tile("Site health", f'{h["now"]}/100', _delta(h["now"], h["before"])))
    if p:
        tiles += [_tile("Clicks from Google", _num(p["current"]["clicks"]), _delta(p["current"]["clicks"], p["previous"]["clicks"])),
                  _tile("Times shown in Google", _num(p["current"]["impressions"]),
                        _delta(p["current"]["impressions"], p["previous"]["impressions"])),
                  # Places gained (previous - current), so ▲ = moved up, as in the dashboard.
                  _tile("Average position", _num(p["current"]["position"]),
                        _delta(p["previous"]["position"], p["current"]["position"], fmt="{:+.1f}"))]
    if d["speed"]["median_performance"] is not None:
        tiles.append(_tile("Speed score (mobile)", f'{d["speed"]["median_performance"]}/100'))
    if d["backlinks"]["referring_domains"]:
        tiles.append(_tile("Sites linking to you", _num(d["backlinks"]["referring_domains"]),
                           f'<span class="muted small">+{d["backlinks"]["new_domains_30d"]} in 30 days</span>'))
    if d["ai"]["totals"]["answers"]:
        a = d["ai"]["totals"]
        tiles.append(_tile("Cited by AI assistants", f'{round(100 * a["cited"] / a["answers"])}%',
                           f'<span class="muted small">{a["answers"]} answers checked</span>'))
    parts.append(f'<section><h2>Summary</h2><div class="tiles">{"".join(tiles)}</div>'
                 + (f'<p class="muted small">Compared with the {p["days"]} days before. Average position: lower is better.</p>' if p else "")
                 + "</section>")

    # --- search
    if p:
        chart = _svg_line([(x["date"], x["clicks"]) for x in s["daily"]])
        rows = "".join(f'<tr><td>{e(k["query"])}</td><td class="n">{_num(k["position"])}</td>'
                       f'<td class="n">{_delta(k["previous_position"], k["position"], fmt="{:+.1f}") if k["previous_position"] else "new"}</td>'
                       f'<td class="n">{_num(k["clicks"])}</td><td class="n">{_num(k["impressions"])}</td></tr>' for k in s["top_keywords"])
        movers = "".join(f'<li>{e(k["query"])}: position {_num(k["previous_position"])} → <b>{_num(k["position"])}</b></li>'
                         for k in s["movers_up"])
        parts.append(f'<section><h2>Google search</h2>{f"<div class=muted>Clicks per day</div>{chart}" if chart else ""}'
                     f'<table><thead><tr><th>Top searches</th><th class="n">Position</th><th class="n">Change</th><th class="n">Clicks</th>'
                     f'<th class="n">Shown</th></tr></thead><tbody>{rows}</tbody></table>'
                     + (f'<p><b>Biggest climbers</b></p><ul>{movers}</ul>' if movers else "") + "</section>")

    # --- work done
    if d["work"]:
        rows = []
        for w in d["work"]:
            res = w["results"].get("30") or w["results"].get("14") or {}
            effect = (f'{res["before"]["clicks"]} → {res["after"]["clicks"]} clicks' if res.get("enough_data") else "measuring")
            rows.append(f'<tr><td>{e(w["published_at"])}</td><td>{e(KIND.get(w["kind"], w["kind"]))}</td>'
                        f'<td class="url">{e(_path(w["url"]))}</td><td>{e(effect)}</td></tr>')
        parts.append(f'<section><h2>Changes published</h2><table><thead><tr><th>Date</th><th>Change</th><th>Page</th>'
                     f'<th>Effect (30 days)</th></tr></thead><tbody>{"".join(rows)}</tbody></table></section>')

    # --- health
    if h["now"] is not None:
        c = h["counts"]["by_severity"]
        rows = "".join(f'<tr><td><span class="pill {e(r["severity"])}">{SEV[r["severity"]]}</span> {e(r["title"])}</td>'
                       f'<td class="n">{r["count"]}</td><td class="n">{_delta(r["count"], r["count"] - r["change"], up_good=False) if r["change"] is not None else ""}</td></tr>'
                       for r in h["top"])
        counts = ", ".join(f'{n} {w}{"" if n == 1 else "s"}' for n, w in
                           ((c.get("high", 0), "error"), (c.get("medium", 0), "warning"), (c.get("low", 0), "notice")))
        parts.append(f'<section><h2>Site health</h2><p>{counts}.</p>'
                     f'<table><thead><tr><th>Most important issues</th><th class="n">Pages</th><th class="n">Since last check</th></tr></thead>'
                     f'<tbody>{rows}</tbody></table></section>')

    # --- speed
    if d["speed_pages"]:
        rows = "".join(f'<tr><td class="url">{e(_path(t["url"]))}</td><td class="n">{_num(t["performance"])}</td>'
                       f'<td class="n">{"–" if t["lcp_ms"] is None else f"{t["lcp_ms"] / 1000:.1f} s"}</td>'
                       f'<td class="n">{"–" if t["cls"] is None else f"{t["cls"]:.2f}"}</td></tr>' for t in d["speed_pages"] if not t["error"])
        parts.append(f'<section><h2>Page speed (mobile)</h2><table><thead><tr><th>Page</th><th class="n">Score</th>'
                     f'<th class="n">Main content shows</th><th class="n">Layout shift</th></tr></thead><tbody>{rows}</tbody></table>'
                     f'<p class="muted small">Good: score 90+, main content within 2.5 s, layout shift under 0.1.</p></section>')

    # --- backlinks
    if d["top_domains"]:
        rows = "".join(f'<tr><td>{e(x["domain"])}</td><td class="n">{_num(x["domain_rating"])}</td><td class="n">{x["links"]}</td>'
                       f'<td>{"followed" if x["followed"] else "nofollow"}</td></tr>' for x in d["top_domains"])
        parts.append(f'<section><h2>Backlinks</h2><table><thead><tr><th>Strongest sites linking to you</th><th class="n">DR</th>'
                     f'<th class="n">Links</th><th>Type</th></tr></thead><tbody>{rows}</tbody></table></section>')

    # --- AI
    if d["ai"]["totals"]["prompts"]:
        a = d["ai"]["totals"]
        gaps = "".join(f"<li>{e(g)}</li>" for g in d["ai"]["gaps"])
        parts.append(f'<section><h2>AI assistants</h2><p>{a["prompts"]} questions tracked. Cited in {a["cited"]} and named in '
                     f'{a["mentioned"]} of {a["answers"]} latest answers.</p>'
                     + (f'<p><b>Competitors are cited instead of you for:</b></p><ul>{gaps}</ul>' if gaps else "") + "</section>")

    # --- next
    nxt = []
    if d["pending"]:
        nxt.append(f'{d["pending"]} proposed change(s) are waiting for approval.')
    nxt += [f'Fix: {r["title"]} ({r["count"]} page{"s" if r["count"] != 1 else ""}).' for r in h["top"] if r["severity"] == "high"][:3]
    if s["bands"].get("11-20"):
        nxt.append(f'{s["bands"]["11-20"]} search(es) sit on page two (positions 11-20): the closest wins.')
    if d["ai"]["gaps"]:
        nxt.append("Write or improve pages that answer the AI questions where competitors are cited.")
    if nxt:
        parts.append("<section><h2>Next steps</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in nxt) + "</ul></section>")

    parts.append('<footer class="muted small">Made with SEO Command Center. Figures from Google Search Console, the site crawl, '
                 "speed tests and imported link data.</footer>")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>SEO report: {e(d["site"]["name"])}</title><style>{CSS}</style></head><body><main>{"".join(parts)}</main></body></html>')


# --------------------------------------------------------------------------- files

def to_pdf(html_text: str, pdf_path: Path) -> str | None:
    """Print the HTML to PDF with headless Chromium. Returns an error message, or None when it worked."""
    try:
        from playwright.sync_api import Error as PwError, sync_playwright
    except ImportError:
        return 'PDF needs the render extra: pip install "seo-command-center[render]"'
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except PwError:
                exe = speed.chrome_path()
                if not exe:
                    return "No Chromium found for PDF printing (run: playwright install chromium)"
                browser = p.chromium.launch(executable_path=exe)
            try:
                page = browser.new_page()
                page.set_content(html_text, wait_until="load")
                page.pdf(path=str(pdf_path), format="A4", print_background=True,
                         margin={"top": "14mm", "bottom": "14mm", "left": "12mm", "right": "12mm"})
            finally:
                browser.close()
    except Exception as exc:  # report it; the HTML is still there
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    return None


def save(conn: sqlite3.Connection, site, days: int = 28, *, pdf: bool = True, folder: Path | None = None) -> dict:
    """Write the report files. (build() + brief() feed render_html.)"""
    data = build(conn, site, days)
    data["brief"] = brief(conn, site, data)
    text = render_html(data)
    folder = folder or data_dir() / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{site['name']}-seo-report-{date.today().isoformat()}"
    html_path = folder / f"{stem}.html"
    html_path.write_text(text, encoding="utf-8")
    out = {"html_path": str(html_path), "pdf_path": None, "pdf_error": None, "html": text}
    if pdf:
        pdf_path = folder / f"{stem}.pdf"
        err = to_pdf(text, pdf_path)
        out["pdf_path"] = None if err else str(pdf_path)
        out["pdf_error"] = err
    return out
