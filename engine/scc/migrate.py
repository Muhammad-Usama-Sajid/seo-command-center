"""Redesign redirect map: every old address that disappears in the new site gets the right new page.

Compares two crawls of a site by path: the old site (the live crawl) and the new one (usually the
Launch Mode preview of the redesign). Each old page that the new site no longer has is matched to its
best new page by its address words and its title/H1, with a stricter bar for ordinary pages than for
category pages, a fallback to the parent section, and never to the homepage (a mass redirect to the
homepage is treated by Google as a missing page). Old pages are ranked by what they would lose: Google
clicks and links from other sites. Matching rules from the public awesome-ecom-skills redirect mapping
skill; the redirects themselves go through the approval queue like every other change.
"""

from __future__ import annotations

import json
import re
import sqlite3
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from . import proposals as P

THRESHOLD = {"page": 0.85, "category": 0.70}
REVIEW_GAP = 0.25
CATEGORY = re.compile(r"/(?:category|categories|tag|tags|collections?|topics?|archive|shop)/", re.I)
STOP = {"the", "and", "for", "a", "an", "of", "to", "in", "on", "with", "your", "our", "html", "htm", "php", "index"}


def _path(url: str) -> str:
    p = urlsplit(url).path or "/"
    return p if p == "/" else p.rstrip("/")


def _kind(path: str) -> str:
    return "category" if CATEGORY.search(path + "/") else "page"


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOP and len(w) > 1}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _score(old: dict, new: dict) -> float:
    po, pn = _path(old["url"]), _path(new["url"])
    if po == pn:
        return 1.0
    last_o, last_n = po.rsplit("/", 1)[-1], pn.rsplit("/", 1)[-1]
    by_path = max(SequenceMatcher(None, last_o, last_n).ratio(), _jaccard(_tokens(po), _tokens(pn)))
    by_text = max(_jaccard(_tokens(old.get("title")), _tokens(new.get("title"))),
                  _jaccard(_tokens(old.get("h1")), _tokens(new.get("h1"))))
    score = 0.5 * by_path + 0.5 * by_text if by_text else by_path * 0.9
    if by_text >= 0.9:  # (almost) the same title or heading: the same page under a new address
        score = max(score, 0.9)
    return round(score, 3)


def _pages(conn, crawl_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT p.url, s.title, s.h1 FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
           WHERE s.crawl_id = ? AND s.status_code = 200 AND s.content_type LIKE 'text/html%' AND s.final_url = p.url""",
        (crawl_id,))]


def _default_crawls(conn, site) -> tuple[int, int] | None:
    runs = conn.execute("SELECT id, site_facts FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC",
                        (site["id"],)).fetchall()
    preview = [r["id"] for r in runs if json.loads(r["site_facts"] or "{}").get("preview")]
    live = [r["id"] for r in runs if not json.loads(r["site_facts"] or "{}").get("preview")]
    if preview and live:  # Launch Mode on a redesign: the live site is the old one, the preview the new one
        return live[0], preview[0]
    if len(runs) >= 2:
        return runs[1]["id"], runs[0]["id"]
    return None


def match(o: dict, new: list[dict], new_paths: dict[str, dict]) -> dict:
    """The best new page for one old page ({url, title, h1}): {target, score, bucket, why, kind}. Never the homepage."""
    path = _path(o["url"])
    kind = _kind(path)
    same_kind = [n for n in new if _kind(_path(n["url"])) == kind and _path(n["url"]) != "/"]
    scored = sorted(((_score(o, n), n) for n in same_kind or new if _path(n["url"]) != "/"), key=lambda x: -x[0])
    best_score, best = (scored[0] if scored else (0.0, None))
    bucket, target, why = "skip", None, "No new page matches it."
    if best and best_score >= THRESHOLD[kind]:
        bucket, target, why = "apply", best["url"], f"Matches “{best.get('title') or _path(best['url'])}”."
    else:
        parent = path.rsplit("/", 1)[0]
        while parent and parent not in new_paths:
            parent = parent.rsplit("/", 1)[0]
        if best and best_score >= THRESHOLD[kind] - REVIEW_GAP:
            bucket, target, why = "review", best["url"], f"Probably “{best.get('title') or _path(best['url'])}”: check it."
        elif parent:
            bucket, target, why = "review", new_paths[parent]["url"], "No close match; the parent section is the next best place."
    return {"target": target, "score": round(best_score, 2), "bucket": bucket, "why": why, "kind": kind}


def plan(conn: sqlite3.Connection, site: sqlite3.Row, *, old_crawl: int | None = None, new_crawl: int | None = None) -> dict:
    if old_crawl is None or new_crawl is None:
        pair = _default_crawls(conn, site)
        if pair is None:
            return {"items": [], "note": "Needs a crawl of the old site and one of the new site (for example the Launch "
                                         "Mode preview of the redesign)."}
        old_crawl, new_crawl = old_crawl or pair[0], new_crawl or pair[1]
    old, new = _pages(conn, old_crawl), _pages(conn, new_crawl)
    new_paths = {_path(n["url"]): n for n in new}
    clicks = {r["page"]: r["c"] for r in conn.execute(
        """SELECT page, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND query = '' AND date >= date('now', '-90 days')
           GROUP BY page""", (site["id"],))}
    links = {r["target_url"]: r["n"] for r in conn.execute(
        "SELECT target_url, COUNT(DISTINCT source_url) n FROM backlinks WHERE site_id = ? GROUP BY target_url", (site["id"],))}
    items = []
    for o in old:
        path = _path(o["url"])
        if path in new_paths or path == "/":
            continue
        m = match(o, new, new_paths)
        value_clicks = clicks.get(o["url"], 0) or 0
        value_links = links.get(o["url"], 0) or 0
        items.append({"old": o["url"], "old_title": o.get("title"), **m,
                      "clicks_90d": value_clicks, "linking_sites": value_links})
    order = {"apply": 0, "review": 1, "skip": 2}
    items.sort(key=lambda i: (-(i["clicks_90d"] + 5 * i["linking_sites"]), order[i["bucket"]], i["old"]))
    return {"old_crawl": old_crawl, "new_crawl": new_crawl, "old_pages": len(old), "new_pages": len(new),
            "kept": sum(1 for o in old if _path(o["url"]) in new_paths), "items": items,
            "counts": {b: sum(1 for i in items if i["bucket"] == b) for b in order}}


def propose(conn: sqlite3.Connection, site: sqlite3.Row, items: list[dict], *, created_by: str) -> list[int]:
    """Queue redirects for the owner's approval (high risk: a typed confirmation each)."""
    ids = []
    for i in items:
        if not i.get("target"):
            continue
        to = i["target"]
        pid = P.create(conn, site, i["old"], "redirect", {"to": to, "status": 301},
                       reason=f"Redesign: {i['why']} ({i['clicks_90d']} Google clicks in 90 days, {i['linking_sites']} "
                              "linking site(s)).", created_by=created_by, redesign=True)
        ids.append(pid)
    return ids
