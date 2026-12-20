"""What changed on the site between two crawls, and was it expected?

A theme update, a plugin, or someone editing a page can silently add noindex, change a canonical or drop
a heading. Comparing every page with the previous crawl catches that within a night. Changes the owner
approved through the tool are marked as expected, so only surprises raise an alert. The same comparison
works between a preview crawl and the first live crawl (Launch Mode) or before/after a redesign.

Thresholds adapted from SE Ranking's public seo-drift skill.
"""

from __future__ import annotations

import json
import sqlite3

RED = "red"        # can drop a page from Google or break it
YELLOW = "yellow"  # worth a look
LINKS_SWING = 0.25
WORDS_SWING = 0.50


def _crawls(conn: sqlite3.Connection, site_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC",
                        (site_id,)).fetchall()


def _snapshots(conn, crawl_id: int) -> dict[str, dict]:
    out = {}
    for r in conn.execute(
            """SELECT p.url, s.* FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""",
            (crawl_id,)):
        d = dict(r)
        d["facts"] = json.loads(r["facts"] or "{}")
        out[r["url"]] = d
    return out


def _noindex(s: dict) -> bool:
    return any("noindex" in (v or "").lower() for v in (s.get("meta_robots"), s.get("x_robots_tag")))


def _clean(v):
    return " ".join(str(v).split()) if v is not None else None


def compare(conn: sqlite3.Connection, site: sqlite3.Row, *, before_id: int | None = None,
            after_id: int | None = None) -> dict:
    crawls = _crawls(conn, site["id"])
    if after_id is None:
        if len(crawls) < 2:
            return {"pages": [], "note": "Needs two crawls to compare. The next crawl will show what changed."}
        after_id, before_id = crawls[0]["id"], before_id or crawls[1]["id"]
    elif before_id is None:
        older = [c for c in crawls if c["id"] < after_id]
        if not older:
            return {"pages": [], "note": "No earlier crawl to compare with."}
        before_id = older[0]["id"]
    a_run = conn.execute("SELECT * FROM crawl_runs WHERE id = ? AND site_id = ?", (before_id, site["id"])).fetchone()
    b_run = conn.execute("SELECT * FROM crawl_runs WHERE id = ? AND site_id = ?", (after_id, site["id"])).fetchone()
    if not a_run or not b_run:
        raise LookupError("Unknown crawl for this site.")
    a, b = _snapshots(conn, before_id), _snapshots(conn, after_id)
    # Changes the owner approved and published between the two crawls are expected.
    published = conn.execute(
        """SELECT id, url, kind FROM proposals WHERE site_id = ? AND status IN ('published', 'measured', 'rolled_back')
           AND updated_at BETWEEN ? AND ?""", (site["id"], a_run["finished_at"], b_run["finished_at"])).fetchall()
    expected = {(p["url"], p["kind"]): p["id"] for p in published}
    field_kind = {"title": "title", "meta_description": "meta_description", "h1": "h1", "canonical": "canonical",
                  "robots": "robots_meta", "schema": "schema_jsonld", "links": "internal_link"}
    pages = []

    def ok(s: dict | None) -> bool:
        return bool(s) and s["status_code"] == 200 and not s["error"]

    for url in sorted(set(a) | set(b)):
        sa, sb = a.get(url), b.get(url)
        changes = []

        def add(level: str, field: str, before, after, why: str) -> None:
            pid = expected.get((url, field_kind.get(field, "")))
            changes.append({"level": level, "field": field, "before": before, "after": after, "why": why,
                            "expected": pid})

        if sa and not sb:
            if ok(sa) and not b_run["truncated"]:
                add(RED, "page", "200", "not found by the crawl",
                    "The page was there last time and no link or sitemap leads to it now. Removed or unlinked?")
        elif sb and not sa:
            if ok(sb):
                add(YELLOW, "page", "-", "new page", "A new page appeared.")
        else:
            if ok(sa) and not ok(sb):
                add(RED, "status", sa["status_code"], sb["status_code"] or sb["error"],
                    "The page worked last time and fails now.")
            if ok(sa) and ok(sb):
                if not _noindex(sa) and _noindex(sb):
                    add(RED, "robots", sa["meta_robots"] or sa["x_robots_tag"] or "indexable",
                        sb["meta_robots"] or sb["x_robots_tag"], "The page is now hidden from Google (noindex).")
                elif _noindex(sa) and not _noindex(sb):
                    add(YELLOW, "robots", sa["meta_robots"] or sa["x_robots_tag"], "indexable",
                        "The page can now be indexed (noindex removed). Intended?")
                if _clean(sa["canonical"]) != _clean(sb["canonical"]):
                    add(RED, "canonical", sa["canonical"], sb["canonical"],
                        "The canonical changed: Google may move ranking signals to another address.")
                if _clean(sa["h1"]) != _clean(sb["h1"]):
                    add(RED, "h1", sa["h1"], sb["h1"], "The main heading changed.")
                la, lb = sa["facts"].get("lang"), sb["facts"].get("lang")
                if la and lb and la != lb:
                    add(RED, "lang", la, lb, "The page language changed.")
                if _clean(sa["title"]) != _clean(sb["title"]):
                    add(YELLOW, "title", sa["title"], sb["title"], "The title changed (it is what Google shows).")
                if _clean(sa["meta_description"]) != _clean(sb["meta_description"]):
                    add(YELLOW, "meta_description", sa["meta_description"], sb["meta_description"], "The description changed.")
                ta, tb = set(sa["facts"].get("schema_types") or []), set(sb["facts"].get("schema_types") or [])
                if sa["facts"] and sb["facts"] and ta != tb:
                    gone, new = sorted(ta - tb), sorted(tb - ta)
                    add(YELLOW, "schema", ", ".join(sorted(ta)) or "none", ", ".join(sorted(tb)) or "none",
                        ("Structured data removed: " + ", ".join(gone) + ". " if gone else "")
                        + ("Added: " + ", ".join(new) + "." if new else ""))
                ia, ib = sa["internal_links_out"] or 0, sb["internal_links_out"] or 0
                if max(ia, ib) >= 4 and abs(ib - ia) >= 3 and abs(ib - ia) / max(ia, 1) >= LINKS_SWING:
                    add(YELLOW, "links", ia, ib, "Internal links on the page changed a lot (menu or template change?).")
                wa = sa["facts"].get("main_words", sa["word_count"]) or 0
                wb = sb["facts"].get("main_words", sb["word_count"]) or 0
                if max(wa, wb) >= 100 and abs(wb - wa) / max(wa, 1) >= WORDS_SWING:
                    add(YELLOW, "words", wa, wb, "The amount of text changed by half or more.")
        if changes:
            level = RED if any(c["level"] == RED and not c["expected"] for c in changes) else (
                YELLOW if any(not c["expected"] for c in changes) else "expected")
            pages.append({"url": url, "level": level, "changes": changes})
    order = {RED: 0, YELLOW: 1, "expected": 2}
    pages.sort(key=lambda p: (order[p["level"]], p["url"]))
    removed = sum(1 for p in pages if any(c["field"] == "page" and c["level"] == RED for c in p["changes"]))
    many_removed = removed >= 5 and removed >= 0.3 * max(len(a), 1)
    return {"before": {"id": a_run["id"], "finished_at": a_run["finished_at"], "pages": a_run["pages_crawled"]},
            "after": {"id": b_run["id"], "finished_at": b_run["finished_at"], "pages": b_run["pages_crawled"]},
            "counts": {k: sum(1 for p in pages if p["level"] == k) for k in (RED, YELLOW, "expected")},
            "pages": pages,
            "note": ("Many pages vanished at once: check the crawl reached the whole site (robots.txt, a login wall, "
                     "a server error) before acting on these." if many_removed else None)}
