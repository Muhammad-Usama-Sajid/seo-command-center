"""Persist crawl results."""

from __future__ import annotations

import json
import sqlite3

from . import audit
from .config import utcnow
from .crawler import CrawlResult


def save_crawl(conn: sqlite3.Connection, site_id: int, result: CrawlResult, *,
               started_at: str, max_pages: int) -> int:
    now = utcnow()
    with conn:
        crawl_id = conn.execute(
            """INSERT INTO crawl_runs (site_id, started_at, finished_at, status, start_url,
                   pages_crawled, max_pages, truncated, robots_status, robots_txt, sitemaps, site_facts)
               VALUES (?, ?, ?, 'done', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (site_id, started_at, now, result.start_url, len(result.pages), max_pages,
             int(result.truncated), result.robots_status, result.robots_txt,
             json.dumps(result.sitemaps_loaded), json.dumps(result.site_facts)),
        ).lastrowid

        page_ids: dict[str, int] = {}
        for url in sorted(set(result.pages) | result.sitemap_urls):
            page_ids[url] = conn.execute(
                """INSERT INTO pages (site_id, url, first_seen, last_seen, in_sitemap)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (site_id, url) DO UPDATE
                     SET last_seen = excluded.last_seen, in_sitemap = excluded.in_sitemap
                   RETURNING id""",
                (site_id, url, now, now, int(url in result.sitemap_urls)),
            ).fetchone()[0]

        for url, p in result.pages.items():
            conn.execute(
                """INSERT INTO crawl_snapshots (crawl_id, page_id, status_code, final_url,
                       redirect_chain, content_type, response_ms, title, meta_description, h1,
                       h1_count, canonical, meta_robots, x_robots_tag, word_count,
                       internal_links_out, external_links_out, depth, content_hash, error, fetched_at, facts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (crawl_id, page_ids[url], p.status, p.final_url,
                 json.dumps(p.redirect_chain) if p.redirect_chain else None,
                 p.content_type, p.response_ms, p.title, p.meta_description,
                 p.h1s[0] if p.h1s else None, len(p.h1s), p.canonical, p.meta_robots,
                 p.x_robots_tag, p.word_count, len(p.internal_links), len(p.external_links),
                 p.depth, p.content_hash, p.error, now, json.dumps(p.facts) if p.facts else None),
            )
            conn.executemany(
                """INSERT INTO links (crawl_id, from_page_id, to_url, anchor, nofollow, internal)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(crawl_id, page_ids[url], l.url, l.anchor, int(l.nofollow), int(l.internal))
                 for l in p.links],
            )

    audit.log(conn, "crawl.done", site_id=site_id, detail={
        "crawl_id": crawl_id, "pages": len(result.pages), "truncated": result.truncated,
        "robots_blocked": len(result.robots_blocked),
    })
    return crawl_id
