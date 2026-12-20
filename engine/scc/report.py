"""Inventory report over the latest crawl + GSC data. Facts only; audit rules come in Phase 1."""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

THIN_WORDS = 200
DEEP_CLICKS = 3


def latest_crawl(conn: sqlite3.Connection, site_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
        (site_id,),
    ).fetchone()


def _noindex(row) -> bool:
    return any("noindex" in (v or "").lower() for v in (row["meta_robots"], row["x_robots_tag"]))


def inventory(conn: sqlite3.Connection, site_id: int) -> dict:
    out: dict = {"crawl": None, "gsc": None}
    crawl = latest_crawl(conn, site_id)
    if crawl:
        rows = conn.execute(
            """SELECT p.url, p.in_sitemap, s.* FROM crawl_snapshots s
               JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""",
            (crawl["id"],),
        ).fetchall()
        html = [r for r in rows if r["status_code"] == 200
                and (r["content_type"] or "").startswith(("text/html", "application/xhtml"))
                and r["final_url"] == r["url"]]
        indexable = [r for r in html if not _noindex(r)
                     and (r["canonical"] is None or r["canonical"] == r["url"])]

        def dupes(field: str) -> dict[str, list[str]]:
            groups = defaultdict(list)
            for r in indexable:
                if r[field]:
                    groups[r[field].strip().lower()].append(r["url"])
            return {k: v for k, v in groups.items() if len(v) > 1}

        status = Counter(
            "error" if r["error"] else f"{str(r['status_code'])[0]}xx" for r in rows
        )
        out["crawl"] = {
            "crawl_id": crawl["id"],
            "finished_at": crawl["finished_at"],
            "truncated": bool(crawl["truncated"]),
            "robots_status": crawl["robots_status"],
            "pages_fetched": len(rows),
            "status": dict(sorted(status.items())),
            "html_pages": len(html),
            "indexable_pages": len(indexable),
            "lists": {
                "redirects": [r["url"] for r in rows if r["redirect_chain"]],
                "broken": [f"{r['status_code'] or 'ERR'} {r['url']}" for r in rows
                           if r["error"] or (r["status_code"] or 0) >= 400],
                "noindex": [r["url"] for r in html if _noindex(r)],
                "canonicalized_elsewhere": [r["url"] for r in html
                                            if r["canonical"] and r["canonical"] != r["url"]],
                "missing_title": [r["url"] for r in indexable if not r["title"]],
                "missing_meta_description": [r["url"] for r in indexable if not r["meta_description"]],
                "missing_h1": [r["url"] for r in indexable if not r["h1_count"]],
                "multiple_h1": [r["url"] for r in indexable if (r["h1_count"] or 0) > 1],
                f"under_{THIN_WORDS}_words": [r["url"] for r in indexable
                                              if (r["word_count"] or 0) < THIN_WORDS],
                "not_in_sitemap": [r["url"] for r in indexable if not r["in_sitemap"]],
                "orphans_sitemap_only": [r["url"] for r in html if r["depth"] is None],
                f"deeper_than_{DEEP_CLICKS}_clicks": [r["url"] for r in indexable
                                                      if r["depth"] is not None and r["depth"] > DEEP_CLICKS],
            },
            "duplicate_titles": dupes("title"),
            "duplicate_meta_descriptions": dupes("meta_description"),
        }

    span = conn.execute(
        "SELECT MIN(date), MAX(date), SUM(clicks), SUM(impressions) FROM gsc_metrics "
        "WHERE site_id = ? AND query = ''",
        (site_id,),
    ).fetchone()
    if span[0]:
        top = conn.execute(
            """SELECT page, SUM(clicks) c, SUM(impressions) i,
                      SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
               FROM gsc_metrics WHERE site_id = ? AND query = ''
               GROUP BY page ORDER BY c DESC, i DESC LIMIT 10""",
            (site_id,),
        ).fetchall()
        gsc_pages = {r[0] for r in conn.execute(
            "SELECT DISTINCT page FROM gsc_metrics WHERE site_id = ? AND query = '' AND impressions > 0",
            (site_id,))}
        out["gsc"] = {
            "start": span[0], "end": span[1], "clicks": span[2] or 0, "impressions": span[3] or 0,
            "top_pages": [{"page": r["page"], "clicks": r["c"], "impressions": r["i"],
                           "avg_position": round(r["pos"], 1) if r["pos"] else None} for r in top],
        }
        if out["crawl"]:
            crawled = {r["url"] for r in rows}
            out["gsc"]["in_gsc_not_crawled"] = sorted(gsc_pages - crawled)
            out["gsc"]["indexable_with_zero_impressions"] = sorted(
                r["url"] for r in indexable if r["url"] not in gsc_pages)
    return out
