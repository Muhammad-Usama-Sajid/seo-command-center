"""Unattended jobs: scheduled publishing, results tracking, nightly maintenance.

None of these can approve anything. `run_due` only executes publishes a human already
approved (and scheduled); `measure` only reads Search Console data.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

from . import audit
from .gsc import DATA_LAG_DAYS

WINDOWS = (14, 30, 90)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_when(text: str) -> str:
    """'2026-11-20' or '2026-11-20T09:30' (local time) -> UTC ISO string."""
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"not a date/time: {text!r} (use 2026-11-20 or 2026-11-20T09:30)") from None
    if dt.tzinfo is None:
        dt = dt.astimezone()  # interpret as local time
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def schedule(conn: sqlite3.Connection, proposal_id: int, when_utc: str | None, *, actor: str) -> None:
    row = conn.execute("SELECT status, site_id FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None:
        raise ValueError(f"no proposal #{proposal_id}")
    if row["status"] != "approved":
        raise ValueError(f"proposal #{proposal_id} is {row['status']}; only approved proposals can be scheduled")
    with conn:
        conn.execute("UPDATE proposals SET scheduled_at = ? WHERE id = ?", (when_utc, proposal_id))
    audit.log(conn, "proposal.schedule", site_id=row["site_id"], actor=actor,
              detail={"proposal_id": proposal_id, "scheduled_at": when_utc})


def run_due(conn: sqlite3.Connection, *, now: datetime | None = None, adapter_for=None) -> list[dict]:
    """Publish approved proposals whose scheduled time has come."""
    from . import proposals as P
    from .adapters import AdapterError

    stamp = (now or _now()).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for row in conn.execute("SELECT id, site_id FROM proposals WHERE status = 'approved' AND scheduled_at IS NOT NULL "
                            "AND scheduled_at <= ? ORDER BY scheduled_at, id", (stamp,)).fetchall():
        try:
            adapter = adapter_for(row["site_id"]) if adapter_for else None
            P.publish(conn, row["id"], actor="scheduler", adapter=adapter)
            out.append({"id": row["id"], "ok": True})
        except (P.ProposalError, AdapterError) as exc:
            out.append({"id": row["id"], "ok": False, "error": str(exc)})
    return out


def _window(conn, site_id: int, url: str, start: date, end: date) -> dict:
    r = conn.execute(
        """SELECT COUNT(DISTINCT date) days, SUM(clicks) clicks, SUM(impressions) imp,
                  SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
           FROM gsc_metrics WHERE site_id = ? AND page = ? AND query = '' AND date BETWEEN ? AND ?""",
        (site_id, url, start.isoformat(), end.isoformat())).fetchone()
    clicks, imp = r["clicks"] or 0, r["imp"] or 0
    return {"start": start.isoformat(), "end": end.isoformat(), "days_with_data": r["days"],
            "clicks": clicks, "impressions": imp, "ctr": round(clicks / imp, 4) if imp else None,
            "avg_position": round(r["pos"], 1) if r["pos"] else None}


def _versus_control(conn, p, before: dict, after: dict, start: date, end: date) -> dict:
    """Compare the changed page with the site's untouched pages over the same days, so a Google update or a
    season does not get credited to (or blamed on) the change.

    expected = clicks before x growth of the untouched pages; uplift = clicks after - expected.
    """
    touched = {r[0] for r in conn.execute(
        """SELECT DISTINCT url FROM proposals WHERE site_id = ? AND published_at IS NOT NULL
           AND published_at BETWEEN ? AND ?""", (p["site_id"], start.isoformat(), end.isoformat() + "T23:59:59Z"))}
    touched.add(p["url"])
    mid = datetime.fromisoformat(p["published_at"].replace("Z", "+00:00")).date()
    rows = conn.execute(
        """SELECT page, SUM(CASE WHEN date < ? THEN clicks ELSE 0 END) b, SUM(CASE WHEN date >= ? THEN clicks ELSE 0 END) a
           FROM gsc_metrics WHERE site_id = ? AND query = '' AND date BETWEEN ? AND ? GROUP BY page""",
        (mid.isoformat(), mid.isoformat(), p["site_id"], start.isoformat(), end.isoformat())).fetchall()
    cb = sum(r["b"] or 0 for r in rows if r["page"] not in touched)
    ca = sum(r["a"] or 0 for r in rows if r["page"] not in touched)
    pages = sum(1 for r in rows if r["page"] not in touched)
    if not cb:
        return {"control": {"pages": pages, "clicks_before": cb, "clicks_after": ca}, "verdict": "no comparison",
                "verdict_note": "No untouched pages with clicks to compare against."}
    growth = ca / cb
    expected = before["clicks"] * growth
    uplift = after["clicks"] - expected
    small = before["clicks"] + after["clicks"] < 100 or cb + ca < 100
    rel = uplift / expected if expected else None
    if small:
        verdict, note = "too little data", "Under 100 clicks: a real effect can't be told apart from chance yet."
    elif rel is not None and rel >= 0.10:
        verdict, note = "worked", f"{rel:+.0%} against the untouched pages."
    elif rel is not None and rel <= -0.10:
        verdict, note = "worse", f"{rel:+.0%} against the untouched pages. Consider rolling it back."
    else:
        verdict, note = "no clear effect", "Within 10% of what the untouched pages did."
    return {"control": {"pages": pages, "clicks_before": cb, "clicks_after": ca, "growth": round(growth, 3)},
            "expected_clicks": round(expected, 1), "uplift_clicks": round(uplift, 1),
            "uplift": round(rel, 3) if rel is not None else None, "verdict": verdict, "verdict_note": note}


def measure(conn: sqlite3.Connection, *, today: date | None = None) -> list[dict]:
    """Before/after Search Console numbers for published changes at 14/30/90 days.

    Windows are equal length, immediately before and after the publish date, and only once
    Search Console has data for the whole after-window (it lags ~3 days).
    """
    today = today or date.today()
    latest_data = today - timedelta(days=DATA_LAG_DAYS)
    done = []
    for p in conn.execute("SELECT * FROM proposals WHERE status IN ('published', 'measured') "
                          "AND published_at IS NOT NULL").fetchall():
        results = json.loads(p["results"] or "{}")
        pub = datetime.fromisoformat(p["published_at"].replace("Z", "+00:00")).date()
        changed = False
        for w in WINDOWS:
            if str(w) in results:
                continue
            after_end = pub + timedelta(days=w - 1)
            if after_end > latest_data:
                continue
            b_start, b_end = pub - timedelta(days=w), pub - timedelta(days=1)
            before = _window(conn, p["site_id"], p["url"], b_start, b_end)
            after = _window(conn, p["site_id"], p["url"], pub, after_end)
            delta = {k: (None if before[k] is None or after[k] is None else round(after[k] - before[k], 4))
                     for k in ("clicks", "impressions", "ctr", "avg_position")}
            results[str(w)] = {"before": before, "after": after, "delta": delta,
                               "enough_data": bool(after["days_with_data"]) and bool(before["days_with_data"]
                                                                                     or p["kind"] == "new_post")}
            if p["kind"] != "new_post":
                results[str(w)].update(_versus_control(conn, p, before, after, b_start, after_end))
            changed = True
            done.append({"proposal_id": p["id"], "window": w, "delta": delta})
        if changed:
            status = "measured" if all(str(w) in results for w in WINDOWS) else p["status"]
            with conn:
                conn.execute("UPDATE proposals SET results = ?, status = ? WHERE id = ?",
                             (json.dumps(results), status, p["id"]))
    if done:
        audit.log(conn, "results.measure", actor="scheduler", detail={"measurements": len(done)})
    return done


def weekly_speed(conn: sqlite3.Connection, site, *, pages: int = 5, every_days: int = 7) -> dict | None:
    """Re-test the most important pages once a week (skipped when tested recently or no tester is set up)."""
    from . import checks, speed

    avail = speed.available()
    if not (avail["lighthouse"] or avail["psi_key"]):
        return None
    last = conn.execute("SELECT MAX(tested_at) FROM speed_tests WHERE site_id = ?", (site["id"],)).fetchone()[0]
    if last and datetime.fromisoformat(last.replace("Z", "+00:00")) > _now() - timedelta(days=every_days):
        return {"skipped": "tested recently"}
    results = speed.test_site(conn, site, limit=pages)
    if checks.latest_crawl(conn, site["id"]):
        checks.run_audit(conn, site["id"])
    return {"tested": len(results), "errors": sum(1 for r in results if r.error)}


def _gsc_session():
    """A signed-in Search Console session, or None (not connected, or the sign-in expired)."""
    from . import gsc, vault

    if not vault.get(gsc.KEYRING_REF):
        return None
    try:
        return gsc.authorized_session()
    except Exception:
        return None


def _watches(conn: sqlite3.Connection, site, session) -> dict:
    """Index watch (is each page in Google?) and Hack watch (what Google and its visitors get), for live sites."""
    from . import hackwatch, indexwatch

    out: dict = {}
    try:
        res = indexwatch.run(conn, site, session)
        if "skipped" not in res:
            out["index"] = res
    except Exception as exc:
        out["index_error"] = f"{type(exc).__name__}: {exc}"
    try:
        res = hackwatch.run(conn, site)
        if "skipped" not in res:
            out["hack"] = {"checked": res["checked"], "problems": len(res["problems"])}
            if res["problems"]:
                out["hack_alerts"] = hackwatch.alerts(res)
    except Exception as exc:
        out["hack_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _orphan_links(conn: sqlite3.Connection, site) -> dict:
    """Pages nothing links to: propose a link from a page that already uses their words (waits for approval)."""
    from . import links

    try:
        made = links.propose_for_orphans(conn, site)
    except Exception as exc:
        return {"orphan_links_error": f"{type(exc).__name__}: {exc}"}
    return {"orphan_links": made} if made else {}


def _business_profile(conn: sqlite3.Connection, site) -> dict:
    """Weekly Google Business Profile check (Places key, local businesses only) and review alerts."""
    from . import places

    out: dict = {}
    try:
        res = places.nightly(conn, site)
        if res:
            out["business_profile"] = {k: res.get(k) for k in ("place_id", "rating", "reviews", "rank")}
            alerts = places.alerts(conn, site)
            if alerts:
                out["review_alerts"] = alerts
    except Exception as exc:
        out["business_profile_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _backlinks(conn: sqlite3.Connection, site) -> dict:
    """Weekly backlinks from Bing (free key), then the spam-link watch over all stored backlinks."""
    from . import authority, bing

    out: dict = {}
    try:
        res = bing.nightly(conn, site)
        if res:
            out["bing"] = res
    except Exception as exc:
        out["bing_error"] = f"{type(exc).__name__}: {exc}"
    try:
        alerts = authority.link_alerts(authority.spam_watch(conn, site))
        if alerts:
            out["link_alerts"] = alerts
    except Exception as exc:
        out["link_watch_error"] = f"{type(exc).__name__}: {exc}"
    return out


def nightly(conn: sqlite3.Connection, *, crawl: bool = True, gsc_pull: bool = True, speed_tests: bool = True,
            log=print) -> dict:
    """Everything a nightly run does, per site: crawl+audit, GSC pull, due publishes, results."""
    import asyncio

    from . import checks, gsc, launch, sites, trends
    from .config import utcnow
    from .store import save_crawl

    summary: dict = {"sites": {}, "published": [], "measured": []}
    session = _gsc_session()
    for site in sites.list_sites(conn):
        s: dict = {}
        if crawl:
            try:
                launch.ensure_preview_running(site, conn)
                started = utcnow()
                result = asyncio.run(launch.make_crawler(site, max_pages=500).run())
                cid = save_crawl(conn, site["id"], result, started_at=started, max_pages=500)
                s.update(_watches(conn, site, session))  # before the audit, so it reports what they found
                s["audit"] = checks.run_audit(conn, site["id"], cid)
                s.update(_orphan_links(conn, site))
                from . import drift

                ch = drift.compare(conn, site, after_id=cid)
                red = [p for p in ch.get("pages", []) if p["level"] == "red"]
                if red:
                    s["page_changes"] = {"red": len(red), "examples": [
                        {"url": p["url"], "why": next(c["why"] for c in p["changes"] if c["level"] == "red" and not c["expected"])}
                        for p in red[:5]]}
            except launch.LaunchError as exc:  # the local preview is not running tonight: nothing to check
                s["crawl_skipped"] = str(exc)
            except Exception as exc:  # one broken site must not stop the others
                s["crawl_error"] = f"{type(exc).__name__}: {exc}"
        if speed_tests:
            try:
                s["speed"] = weekly_speed(conn, site)
            except Exception as exc:
                s["speed_error"] = f"{type(exc).__name__}: {exc}"
        if gsc_pull and site["gsc_property"]:
            try:
                # Once per site: Google keeps 16 months; decaying pages and seasons need that history.
                need_history = not json.loads(site["config"] or "{}").get("gsc_backfill")
                s["gsc"] = gsc.pull(conn, site, days=gsc.HISTORY_DAYS if need_history else 7)
                if need_history:
                    sites.update_config(conn, site["name"], gsc_backfill=utcnow())
            except Exception as exc:
                s["gsc_error"] = f"{type(exc).__name__}: {exc}"
            try:
                alerts = trends.anomalies(conn, sites.get_site(conn, site["name"]))["alerts"]
                if alerts:
                    s["alerts"] = [{"kind": a["kind"], "severity": a["severity"], "message": a["message"]} for a in alerts]
            except Exception as exc:
                s["alerts_error"] = f"{type(exc).__name__}: {exc}"
        s.update(_backlinks(conn, site))
        s.update(_business_profile(conn, site))
        try:
            from . import ai, dfs

            paid_out = {k: v for k, v in (("dataforseo", dfs.nightly(conn, site)), ("ai", ai.nightly(conn, site))) if v}
            if paid_out:
                s["addons"] = paid_out
        except Exception as exc:
            s["addons_error"] = f"{type(exc).__name__}: {exc}"
        summary["sites"][site["name"]] = s
        log(f"{site['name']}: {s}")
    try:  # certificates, domains, nameservers, homepage up (live sites only)
        from . import sitewatch

        watched = sitewatch.run(conn)
        for name, res in watched.items():
            if res.get("alerts"):
                summary["sites"].setdefault(name, {})["site_alerts"] = [
                    {"kind": a["kind"], "severity": a["severity"], "message": a["message"]} for a in res["alerts"]]
    except Exception as exc:
        summary["site_watch_error"] = f"{type(exc).__name__}: {exc}"
    summary["published"] = run_due(conn)
    summary["measured"] = measure(conn)
    try:  # Proof Trail: are published changes really on the live pages (and has Google re-crawled them)?
        from . import verify

        summary["verified"] = verify.run(conn, session=session)
    except Exception as exc:
        summary["verify_error"] = f"{type(exc).__name__}: {exc}"
    audit.log(conn, "jobs.nightly", actor="scheduler",
              detail={"sites": len(summary["sites"]), "published": len(summary["published"]),
                      "measured": len(summary["measured"])})
    return summary
