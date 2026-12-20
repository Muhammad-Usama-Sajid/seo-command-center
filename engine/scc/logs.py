"""Server log analysis: which search-engine and AI crawlers really visit, what they fetch, what errors they get.

Reads access logs in the common/combined format (Apache, Nginx, most hosts and CDNs can export it),
plain or .gz. Only bot requests are kept, aggregated per day, bot, page and status; visitors' IP
addresses and personal data are never stored. Bots are recognised by their user agent, which can be
faked, so counts are "claimed" visits.
"""

from __future__ import annotations

import gzip
import io
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from urllib.parse import urlsplit

from . import audit

LINE = re.compile(r'^\S+ \S+ \S+ \[(?P<time>[^\]]+)\] "(?P<method>[A-Z]+) (?P<target>\S+)[^"]*" (?P<status>\d{3}) \S+'
                  r'(?: "(?P<referer>[^"]*)" "(?P<ua>[^"]*)")?')
# (bot label, kind, user-agent pattern) — the first match wins, so specific names come before general ones.
BOTS = [
    ("OAI-SearchBot", "ai_search", r"OAI-SearchBot"), ("ChatGPT-User", "ai_user", r"ChatGPT-User"),
    ("GPTBot", "ai_training", r"GPTBot"), ("Claude-SearchBot", "ai_search", r"Claude-SearchBot"),
    ("Claude-User", "ai_user", r"Claude-User"), ("ClaudeBot", "ai_training", r"ClaudeBot|anthropic-ai"),
    ("PerplexityBot", "ai_search", r"PerplexityBot"), ("Perplexity-User", "ai_user", r"Perplexity-User"),
    ("Google-CloudVertexBot", "ai_training", r"Google-CloudVertexBot"), ("Applebot", "search", r"Applebot"),
    ("Amazonbot", "ai_training", r"Amazonbot"), ("Bytespider", "ai_training", r"Bytespider"),
    ("Meta-ExternalAgent", "ai_training", r"meta-externalagent|meta-externalfetcher"), ("CCBot", "ai_training", r"CCBot"),
    ("DuckAssistBot", "ai_search", r"DuckAssistBot"), ("MistralAI-User", "ai_user", r"MistralAI-User"),
    ("Googlebot", "search", r"Googlebot|Google-InspectionTool|GoogleOther"), ("Bingbot", "search", r"bingbot|BingPreview"),
    ("YandexBot", "search", r"YandexBot"), ("DuckDuckBot", "search", r"DuckDuckBot"), ("Baiduspider", "search", r"Baiduspider"),
]
BOT_RE = [(name, kind, re.compile(rx, re.I)) for name, kind, rx in BOTS]
KIND = {name: kind for name, kind, _ in BOTS}
SKIP_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".map", ".avif")


class LogError(Exception):
    pass


def bot_of(ua: str) -> str | None:
    for name, _, rx in BOT_RE:
        if rx.search(ua or ""):
            return name
    return None


def _open_text(data: bytes) -> io.TextIOBase:
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return io.StringIO(data.decode("utf-8", errors="replace"))


def parse(data: bytes, *, include_assets: bool = False) -> dict:
    """Aggregate bot requests: {(date, bot, path, status): hits}, plus counts for the import summary."""
    agg: Counter = Counter()
    lines = matched = bots = 0
    for raw in _open_text(data):
        lines += 1
        m = LINE.match(raw)
        if not m:
            continue
        matched += 1
        bot = bot_of(m["ua"] or "")
        if bot is None:
            continue
        path = urlsplit(m["target"]).path or "/"
        if not include_assets and path.lower().endswith(SKIP_EXT):
            continue
        try:
            day = datetime.strptime(m["time"].split()[0], "%d/%b/%Y:%H:%M:%S").date().isoformat()
        except ValueError:
            continue
        bots += 1
        agg[(day, bot, path[:500], int(m["status"]))] += 1
    if lines and not matched:
        raise LogError("No line looks like an access log in the common/combined format "
                       '(IP - - [date] "GET /path HTTP/1.1" status size "referer" "user agent").')
    return {"agg": agg, "lines": lines, "parsed": matched, "bot_requests": bots}


def import_log(conn: sqlite3.Connection, site_id: int, data: bytes, *, name: str = "log", actor: str) -> dict:
    p = parse(data)
    with conn:
        conn.executemany(
            """INSERT INTO bot_hits (site_id, date, bot, path, status, hits) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (site_id, date, bot, path, status) DO UPDATE SET hits = excluded.hits""",
            [(site_id, d, b, path, s, n) for (d, b, path, s), n in p["agg"].items()])
    days = sorted({k[0] for k in p["agg"]})
    summary = {"file": name[:200], "lines": p["lines"], "parsed": p["parsed"], "bot_requests": p["bot_requests"],
               "from": days[0] if days else None, "to": days[-1] if days else None,
               "bots": sorted({k[1] for k in p["agg"]})}
    audit.log(conn, "logs.import", site_id=site_id, actor=actor, detail=summary)
    return summary


def report(conn: sqlite3.Connection, site_id: int) -> dict:
    rows = conn.execute("SELECT * FROM bot_hits WHERE site_id = ?", (site_id,)).fetchall()
    if not rows:
        return {"bots": [], "daily": [], "errors": [], "top_ai_pages": [], "not_crawled": [], "range": None}
    per_bot: dict[str, dict] = defaultdict(lambda: {"hits": 0, "pages": set(), "last": "", "status": Counter()})
    daily: dict[str, Counter] = defaultdict(Counter)
    ai_pages, errors = Counter(), Counter()
    for r in rows:
        b = per_bot[r["bot"]]
        b["hits"] += r["hits"]
        b["pages"].add(r["path"])
        b["last"] = max(b["last"], r["date"])
        b["status"][f"{r['status'] // 100}xx"] += r["hits"]
        group = "search engines" if KIND.get(r["bot"]) == "search" else "AI crawlers"
        daily[r["date"]][group] += r["hits"]
        if KIND.get(r["bot"], "").startswith("ai") and r["status"] < 400:
            ai_pages[r["path"]] += r["hits"]
        if r["status"] >= 400:
            errors[(r["path"], r["status"])] += r["hits"]
    bots = sorted(({"bot": k, "kind": KIND.get(k, "other"), "hits": v["hits"], "pages": len(v["pages"]), "last_seen": v["last"],
                    "status": dict(v["status"])} for k, v in per_bot.items()), key=lambda x: -x["hits"])
    # Indexable pages from the latest crawl that Googlebot never requested in the log period.
    google_paths = {r["path"] for r in rows if r["bot"] == "Googlebot"}
    not_crawled = []
    crawl = conn.execute("SELECT id FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                         (site_id,)).fetchone()
    if crawl and google_paths:
        for r in conn.execute("""SELECT p.url FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
                                 WHERE s.crawl_id = ? AND s.status_code = 200 AND s.final_url = p.url
                                   AND IFNULL(s.meta_robots, '') NOT LIKE '%noindex%'""", (crawl["id"],)):
            path = urlsplit(r["url"]).path or "/"
            if path not in google_paths:
                not_crawled.append(r["url"])
    dates = sorted(daily)
    return {"bots": bots,
            "daily": [{"date": d, **daily[d]} for d in dates],
            "errors": [{"path": p, "status": s, "hits": n} for (p, s), n in errors.most_common(20)],
            "top_ai_pages": [{"path": p, "hits": n} for p, n in ai_pages.most_common(15)],
            "not_crawled": not_crawled[:50], "range": {"from": dates[0], "to": dates[-1]}}
