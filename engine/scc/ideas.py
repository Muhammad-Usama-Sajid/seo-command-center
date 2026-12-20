"""Keyword ideas: what people type into the search box, the questions they ask, and your own searches.

Sources (all free):
- Google's search-box suggestions (the public autocomplete endpoint browsers use). Unofficial, so it is used
  gently: one request at a time with a pause, a hard cap per run, and a 7-day cache.
- Your Search Console queries that contain the seed words (with your real position).

No search volumes: those need a paid source (DataForSEO, step 10). Suggestions are ordered by how
Google ranks them, which roughly follows popularity.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx

from .config import utcnow
from .keywords import _tokens, cluster

TRANSPORT: httpx.BaseTransport | None = None  # tests swap in a MockTransport
SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
CACHE_DAYS = 7
PAUSE_S = 0.7
QUESTION_WORDS = ("how", "what", "why", "when", "where", "who", "which", "can", "is", "are", "does", "do", "should", "will")
QUICK_PREFIXES = ("how", "what", "why", "can", "is", "best", "which", "where", "when", "does")
QUICK_SUFFIXES = ("vs", "for", "near me", "cost", "price", "examples", "without")
INTENTS = (
    ("question", re.compile(r"^(?:" + "|".join(QUESTION_WORDS) + r")\b|\?$", re.I)),
    ("comparison", re.compile(r"\b(?:vs\.?|versus|or|compare|comparison|alternative|alternatives|difference)\b", re.I)),
    ("local", re.compile(r"\b(?:near me|nearby|in my area|local)\b", re.I)),
    ("buying", re.compile(r"\b(?:buy|order|book|hire|quote|price|prices|pricing|cost|costs|cheap|affordable|deal|discount)\b", re.I)),
    ("research", re.compile(r"\b(?:best|top|review|reviews|examples|ideas|list|tips|guide|template|templates)\b", re.I)),
)


class IdeasError(Exception):
    pass


def intent(q: str) -> str:
    for name, rx in INTENTS:
        if rx.search(q):
            return name
    return "other"


def _cached(conn: sqlite3.Connection, locale: str, query: str) -> list[str] | None:
    row = conn.execute("SELECT suggestions, fetched_at FROM suggest_cache WHERE engine = 'google' AND locale = ? AND query = ?",
                       (locale, query)).fetchone()
    if row is None:
        return None
    fetched = datetime.fromisoformat(row["fetched_at"].replace("Z", "+00:00"))
    if fetched < datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS):
        return None
    return json.loads(row["suggestions"])


def suggest(conn: sqlite3.Connection, client: httpx.Client, query: str, *, lang: str, country: str) -> tuple[list[str], bool]:
    """(suggestions, came_from_network)."""
    locale = f"{lang}-{country}".lower()
    hit = _cached(conn, locale, query)
    if hit is not None:
        return hit, False
    resp = client.get(SUGGEST_URL, params={"client": "firefox", "hl": lang, "gl": country, "q": query})
    if resp.status_code == 429 or resp.status_code >= 500:
        raise IdeasError(f"Google suggestions are rate-limiting us (HTTP {resp.status_code}). Try again later.")
    if resp.status_code != 200:
        raise IdeasError(f"Google suggestions answered HTTP {resp.status_code}.")
    try:
        data = json.loads(resp.content.decode(resp.encoding or "utf-8", errors="replace"))
        out = [s.strip() for s in data[1] if isinstance(s, str) and s.strip()]
    except (ValueError, IndexError, TypeError):
        raise IdeasError("Unexpected answer from Google suggestions.") from None
    with conn:
        conn.execute("""INSERT INTO suggest_cache (engine, locale, query, suggestions, fetched_at) VALUES ('google', ?, ?, ?, ?)
                        ON CONFLICT (engine, locale, query) DO UPDATE SET suggestions = excluded.suggestions,
                        fetched_at = excluded.fetched_at""", (locale, query, json.dumps(out), utcnow()))
    return out, True


def expansions(seed: str, deep: bool) -> list[str]:
    s = " ".join(seed.lower().split())
    out = [s] + [f"{p} {s}" for p in QUICK_PREFIXES] + [f"{s} {x}" for x in QUICK_SUFFIXES]
    if deep:
        out += [f"{s} {c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    return out


def ideas(conn: sqlite3.Connection, site_id: int | None, seed: str, *, lang: str = "en", country: str = "us",
          deep: bool = False, max_requests: int = 45, sleep=time.sleep, progress=None) -> dict:
    """Ideas for a seed keyword, grouped. Stops early (keeping what it has) if Google starts refusing."""
    seed = " ".join(seed.split())
    if not seed or len(seed) > 80:
        raise IdeasError("Give a seed keyword of 1-80 characters.")
    found: dict[str, dict] = {}
    rank = Counter()
    requests, note = 0, None
    queries = expansions(seed, deep)
    with httpx.Client(timeout=10, transport=TRANSPORT, headers={"User-Agent": "Mozilla/5.0 (SEO Command Center)"}) as client:
        for n, q in enumerate(queries):
            if requests >= max_requests:
                note = f"Stopped after {requests} lookups (the per-run cap)."
                break
            try:
                got, network = suggest(conn, client, q, lang=lang, country=country)
            except (IdeasError, httpx.HTTPError) as exc:
                note = f"Stopped early: {exc}" if isinstance(exc, IdeasError) else f"Stopped early: {type(exc).__name__}"
                break
            if network:
                requests += 1
                if n < len(queries) - 1:
                    sleep(PAUSE_S)
            for pos, s in enumerate(got):
                key = s.lower()
                if key == seed.lower():
                    continue
                found.setdefault(key, {"keyword": s, "sources": set(), "from": q})["sources"].add("google")
                rank[key] += 10 - min(pos, 9)  # earlier suggestions, and suggestions seen often, rank higher
            if progress:
                progress(n + 1, len(queries))

    # Your own Search Console searches that contain the seed's words.
    all_q: dict[str, dict] = {}
    if site_id is not None:
        from .insights import keywords
        seed_toks = _tokens(seed)
        for k in keywords(conn, site_id, days=90, limit=5000):
            key = k["query"].lower()
            all_q[key] = k
            if seed_toks and seed_toks <= _tokens(k["query"]):
                found.setdefault(key, {"keyword": k["query"], "sources": set(), "from": None})["sources"].add("search_console")
                rank[key] += 5

    rows = []
    for key, item in found.items():
        mine = all_q.get(key)
        rows.append({"keyword": item["keyword"], "intent": intent(item["keyword"]), "sources": sorted(item["sources"]),
                     "score": rank[key], "your_position": mine["position"] if mine else None,
                     "your_impressions": mine["impressions"] if mine else None,
                     "your_page": mine["page"] if mine else None})
    rows.sort(key=lambda r: (-r["score"], r["keyword"]))
    groups = []
    seed_toks = _tokens(seed)
    loose = [i for i, r in enumerate(rows) if not (_tokens(r["keyword"]) - seed_toks)]  # nothing beyond the seed
    clusters = [idx for idx in cluster([r["keyword"] for r in rows], ignore=seed_toks) if not set(idx) & set(loose)]
    for idx in clusters + ([loose] if loose else []):
        members = sorted((rows[i] for i in idx), key=lambda r: -r["score"])
        groups.append({"name": members[0]["keyword"], "size": len(members), "keywords": [m["keyword"] for m in members],
                       "score": sum(m["score"] for m in members),
                       "covered": sum(1 for m in members if m["your_position"] is not None)})
    groups.sort(key=lambda g: (-g["score"], g["name"]))
    return {"seed": seed, "locale": f"{lang}-{country}", "ideas": rows, "groups": groups,
            "questions": [r["keyword"] for r in rows if r["intent"] == "question"],
            "requests": requests, "note": note,
            "counts": dict(Counter(r["intent"] for r in rows))}
