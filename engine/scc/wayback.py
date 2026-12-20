"""Lost old addresses: pages the Web Archive saw on the site that now answer 404 or 410 with no redirect.

Old addresses keep links from other sites, bookmarks and Google history long after a redesign or a cleanup.
When they die without a redirect, that value is lost. The Wayback Machine's CDX index (free, no key) lists every
HTML address it archived for the site's host (with and without www). Addresses the latest crawl did not reach are
checked once each, politely, and the dead ones are ranked by what they still carry (links from other sites,
Google clicks) and matched to their best current page with the redesign redirect rules (``migrate.match``).
The redirects go through the approval queue like every other change. Results are kept in
``<data>/wayback/<site>.json``.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from . import migrate
from . import proposals as P
from .config import USER_AGENT, data_dir, http_problem, no_cookies

CDX = "https://web.archive.org/cdx/search/cdx"
TRANSPORT: httpx.BaseTransport | None = None  # tests replace this
ARCHIVE_LIMIT = 5000      # addresses read from the archive per host
CHECK_LIMIT = 300         # addresses checked on the live site per run
DELAY_S = 0.5             # between checks on the client's site
# Not pages: framework internals, feeds, admin and files that the archive sometimes labels text/html.
NOT_A_PAGE = re.compile(
    r"^/(?:_next|_nuxt|_vercel|_astro|cdn-cgi|wp-admin|wp-includes|wp-content|wp-json|xmlrpc\.php|wp-login\.php|"
    r"feed|comments/feed|cgi-bin)(?:/|$)|/feed/?$|/amp/?$|"
    r"\.(?:txt|xml|json|js|css|map|png|jpe?g|gif|webp|avif|svg|ico|pdf|zip|gz|mp4|mp3|woff2?|ttf|eot)$", re.I)


def _file(name: str) -> Path:
    return data_dir() / "wayback" / f"{re.sub(r'[^A-Za-z0-9._-]', '_', name)}.json"


def saved(name: str) -> dict | None:
    try:
        return json.loads(_file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _hosts(base_url: str) -> list[str]:
    host = (urlsplit(base_url).hostname or "").lower()
    other = host[4:] if host.startswith("www.") else "www." + host
    return [host, other] if host.count(".") >= 1 and not host.replace(".", "").isdigit() else [host]


def _path_of(url: str) -> str | None:
    """The page address an archived URL stands for: its path, without query strings (filters, tracking, sessions),
    ports or http/https differences. None for things that are not pages."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.query or not parts.path or NOT_A_PAGE.search(parts.path):
        return None
    path = re.sub(r"/{2,}", "/", parts.path)
    return path if path == "/" else path.rstrip("/") or "/"


def history(base_url: str, *, limit: int = ARCHIVE_LIMIT, client: httpx.Client | None = None, sleep=time.sleep) -> dict:
    """Every page address the Web Archive saw on the site's host: {"paths": {path: first_seen "YYYYMMDD"},
    "rows": n, "truncated": bool, "errors": [...]}."""
    own = client is None
    client = client or httpx.Client(timeout=120, transport=TRANSPORT, headers={"User-Agent": USER_AGENT})
    paths: dict[str, str] = {}
    rows, truncated, errors = 0, False, []
    try:
        for host in _hosts(base_url):
            params = {"url": host, "matchType": "host", "output": "json", "fl": "original,timestamp",
                      "filter": ["statuscode:200", "mimetype:text/html"], "collapse": "urlkey", "limit": str(limit)}
            data = None
            for attempt in range(3):
                try:
                    r = client.get(CDX, params=params)
                    if r.status_code in (429, 502, 503, 504) and attempt < 2:
                        sleep(10 * (attempt + 1))  # the archive is busy: wait and ask again
                        continue
                    if r.status_code != 200:
                        errors.append(f"{host}: the Web Archive answered {r.status_code}")
                    else:
                        data = r.json() if r.text.strip() else []
                except httpx.HTTPError as exc:
                    errors.append(f"{host}: {http_problem(exc)}")
                except ValueError:
                    errors.append(f"{host}: unreadable answer from the Web Archive")
                break
            if data is None:
                continue
            body = data[1:] if data and data[0] and data[0][0] == "original" else data
            rows += len(body)
            truncated = truncated or len(body) >= limit
            for row in body:
                path = _path_of(row[0]) if row else None
                if path and (path not in paths or row[1][:8] < paths[path]):
                    paths[path] = row[1][:8]
    finally:
        if own:
            client.close()
    return {"paths": paths, "rows": rows, "truncated": truncated, "errors": errors}


def _status(client: httpx.Client, url: str, max_hops: int = 5) -> dict:
    """Where an address ends up: {"status", "final", "hops"}; a redirect is followed (up to 5 hops) because one
    that ends on a missing page loses the visitor just the same. Only headers are read, never the body."""
    hops = 0
    try:
        while True:
            with client.stream("GET", url) as r:
                if r.is_redirect and r.headers.get("location") and hops < max_hops:
                    url = str(r.url.join(r.headers["location"]))
                    hops += 1
                    continue
                return {"status": r.status_code, "final": str(r.url), "hops": hops}
    except httpx.HTTPError as exc:
        return {"status": None, "error": http_problem(exc), "hops": hops}


def _order(paths: list[str], first_seen: dict[str, str], links: dict[str, int], clicks: dict[str, int]) -> list[str]:
    """What to check first: addresses with links from other sites or Google clicks, then the rest taking turns
    between site sections (/blog, /services, /ideas ...), shallow and recently archived first within each, so a
    big section of near-identical pages cannot use up the whole check."""
    value = lambda p: links.get(p, 0) * 5 + clicks.get(p, 0)  # noqa: E731
    valued = sorted((p for p in paths if value(p)), key=lambda p: (-value(p), p))
    sections: dict[str, list[str]] = {}
    for p in sorted((p for p in paths if not value(p)), key=lambda p: (p.count("/"), -int(first_seen.get(p) or 0), p)):
        sections.setdefault(p.strip("/").split("/", 1)[0] if p.count("/") > 1 else "", []).append(p)
    turns, queues = [], [list(reversed(q)) for q in sections.values()]
    while queues:
        turns += [q.pop() for q in queues]
        queues = [q for q in queues if q]
    return valued + turns


def _latest_crawl(conn: sqlite3.Connection, site_id: int):
    return conn.execute("""SELECT * FROM crawl_runs WHERE site_id = ? AND status = 'done'
                           AND json_extract(IFNULL(site_facts, '{}'), '$.preview') IS NULL
                           ORDER BY id DESC LIMIT 1""", (site_id,)).fetchone()


def check(conn: sqlite3.Connection, site: sqlite3.Row, *, check_limit: int = CHECK_LIMIT, delay: float = DELAY_S,
          archive: dict | None = None, client: httpx.Client | None = None, sleep=time.sleep) -> dict:
    """Find old addresses that now return 404/410 without a redirect, rank them, suggest where each should go,
    and save the result. ``archive`` is history() output (fetched when not given)."""
    base = site["base_url"]
    archive = archive if archive is not None else history(base)
    crawl = _latest_crawl(conn, site["id"])
    known: dict[str, int] = {}  # path -> status from the latest crawl
    current: list[dict] = []
    if crawl is not None:
        for r in conn.execute("""SELECT p.url, s.status_code, s.final_url, s.title, s.h1, s.content_type
                                 FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""",
                              (crawl["id"],)):
            path = _path_of(r["url"])
            if path:
                known[path] = r["status_code"] or 0
            if (r["status_code"] == 200 and r["final_url"] == r["url"]
                    and (r["content_type"] or "").startswith("text/html")):
                current.append({"url": r["url"], "title": r["title"], "h1": r["h1"]})
    clicks: dict[str, int] = {}
    for r in conn.execute("""SELECT page, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND query = ''
                             AND date >= date('now', '-90 days') GROUP BY page""", (site["id"],)):
        p = _path_of(r["page"])
        if p:
            clicks[p] = clicks.get(p, 0) + (r["c"] or 0)
    links: dict[str, int] = {}
    for r in conn.execute("""SELECT target_url, COUNT(DISTINCT source_url) n FROM backlinks WHERE site_id = ?
                             GROUP BY target_url""", (site["id"],)):
        p = _path_of(r["target_url"])
        if p:
            links[p] = links.get(p, 0) + r["n"]

    parts = urlsplit(base)
    unknown = [p for p in archive["paths"] if p not in known and p != "/"]
    to_check = _order(unknown, archive["paths"], links, clicks)[:check_limit]
    own = client is None
    client = client or httpx.Client(timeout=20, follow_redirects=False, transport=TRANSPORT,
                                    headers={"User-Agent": USER_AGENT}, cookies=no_cookies())
    results = {"live": 0, "redirected": 0, "lost": [], "other": 0, "redirect_examples": []}
    new_paths = {migrate._path(c["url"]): c for c in current}
    try:
        for i, path in enumerate(to_check):
            if i and delay:
                sleep(delay)
            url = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
            st = _status(client, url)
            code = st.get("status")
            if code in (404, 410):
                m = migrate.match({"url": url, "title": None, "h1": None}, current, new_paths)
                results["lost"].append({"url": url, "path": path, "status": code, "first_archived": archive["paths"][path],
                                        "via_redirect": st["final"] if st.get("hops") else None,
                                        "linking_sites": links.get(path, 0), "clicks": clicks.get(path, 0), **m})
            elif code == 200 and st.get("hops"):
                results["redirected"] += 1
                if len(results["redirect_examples"]) < 10:
                    results["redirect_examples"].append({"from": path, "to": st["final"]})
            elif code == 200:
                results["live"] += 1
            else:
                results["other"] += 1
    finally:
        if own:
            client.close()
    order = {"apply": 0, "review": 1, "skip": 2}
    results["lost"].sort(key=lambda x: (-(x["linking_sites"] * 5 + x["clicks"]), order[x["bucket"]], x["path"]))
    out = {"site": site["name"], "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "archived": len(archive["paths"]), "archive_rows": archive["rows"], "archive_truncated": archive["truncated"],
           "archive_errors": archive["errors"], "already_crawled": sum(1 for p in archive["paths"] if p in known),
           "to_check": len(unknown), "checked": len(to_check), "check_truncated": len(unknown) > len(to_check),
           "crawl_id": crawl["id"] if crawl is not None else None, **results}
    f = _file(site["name"])
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def propose(conn: sqlite3.Connection, site: sqlite3.Row, paths: list[str] | None = None, *, created_by: str) -> list[int]:
    """Queue 301 redirects for lost addresses (the 'apply' ones, or the given paths that have a target)."""
    res = saved(site["name"]) or {}
    chosen = [x for x in res.get("lost") or [] if x.get("target")
              and (x["path"] in set(paths) if paths is not None else x["bucket"] == "apply")]
    ids = []
    for x in chosen:  # the live-page guard stays on: a page that works again is never redirected
        ids.append(P.create(conn, site, x["url"], "redirect", {"to": x["target"], "status": 301},
                            reason=(f"Old address (in the Web Archive since {_date(x['first_archived'])}) now answers "
                                    f"{x['status']}. {x['why']} ({x['clicks']} Google clicks in 90 days, "
                                    f"{x['linking_sites']} linking site(s))."), created_by=created_by))
    return ids


def _date(stamp: str | None) -> str:
    s = str(stamp or "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) >= 8 else "?"


_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def status(name: str) -> dict:
    """{"running", "error"?} for the app to poll, plus the last saved result."""
    with _jobs_lock:
        job = dict(_jobs.get(name) or {"running": False})
    return {**job, "result": saved(name)}


def check_in_background(site_name: str, *, check_limit: int = CHECK_LIMIT) -> bool:
    """Run check() in a thread. False when one is already running for this site."""
    from . import db, sites

    with _jobs_lock:
        if (_jobs.get(site_name) or {}).get("running"):
            return False
        _jobs[site_name] = {"running": True, "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def work() -> None:
        conn = db.connect()
        try:
            check(conn, sites.get_site(conn, site_name), check_limit=check_limit)
            with _jobs_lock:
                _jobs[site_name] = {"running": False}
        except Exception as exc:  # noqa: BLE001  (shown in the app instead of a silent stop)
            with _jobs_lock:
                _jobs[site_name] = {"running": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        finally:
            conn.close()

    threading.Thread(target=work, name=f"scc-wayback-{site_name}", daemon=True).start()
    return True
