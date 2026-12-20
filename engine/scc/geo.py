"""GEO tracking: how often AI answer engines cite the site.

Sources: Bing Webmaster Tools' AI Performance report (CSV export only; no API) for
Copilot citations, and manual prompt checks logged by the user. Never estimated.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import audit
from .config import utcnow
from .crawler import normalize_url
from .offpage import OffpageError, _looks_like_url, _pick, read_csv

ENGINES = ("bing_copilot", "chatgpt", "perplexity", "gemini", "google_ai_overviews", "claude", "other")
DATE_HEADERS = ("date", "day")
PAGE_HEADERS = ("page", "url", "cited page", "cited url", "page url", "target url")
COUNT_HEADERS = ("citations", "cited", "times cited", "count", "impressions")
QUERY_HEADERS = ("query", "prompt", "grounding query", "question")


def _parse_date(s: str) -> str | None:
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%b %d, %Y", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def import_bing_ai(conn: sqlite3.Connection, site: sqlite3.Row, path: str | Path) -> dict:
    """Import Bing Webmaster Tools' AI Performance CSV. Column names are matched loosely,
    because Bing's export format may change; unknown layouts fail with the headers listed."""
    headers, rows = read_csv(path)
    di, pi = _pick(headers, DATE_HEADERS), _pick(headers, PAGE_HEADERS)
    ci, qi = _pick(headers, COUNT_HEADERS), _pick(headers, QUERY_HEADERS)
    if ci is None or (di is None and pi is None):
        raise OffpageError(f"not an AI Performance export I understand; headers were: {headers}")
    today = date.today().isoformat()
    n = 0
    with conn:
        for r in rows:
            cell = lambda i: (r[i].strip() if i is not None and i < len(r) else "")  # noqa: E731
            d = _parse_date(cell(di)) if di is not None else today
            if d is None:
                continue
            count = int(re.sub(r"[^\d]", "", cell(ci)) or 0)
            page = ""
            if pi is not None and _looks_like_url(cell(pi), allow_path=True):
                page = normalize_url(cell(pi), site["base_url"]) or ""
            conn.execute(
                """INSERT INTO ai_citations (site_id, date, engine, page, query, citations, source)
                   VALUES (?, ?, 'bing_copilot', ?, ?, ?, 'bing_csv')
                   ON CONFLICT (site_id, date, engine, page, query) DO UPDATE SET citations = excluded.citations""",
                (site["id"], d, page, cell(qi)[:500], count))
            n += 1
    summary = {"file": str(path), "rows": n, "columns": [headers[i] for i in (di, pi, ci, qi) if i is not None]}
    audit.log(conn, "geo.import_bing", site_id=site["id"], detail=summary)
    return summary


def log_check(conn: sqlite3.Connection, site: sqlite3.Row, *, engine: str, prompt: str, cited: bool,
              page: str | None = None, note: str | None = None, when: str | None = None) -> None:
    """Record a manual check: you asked an AI engine a question; were we cited?"""
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {ENGINES}")
    if not prompt.strip():
        raise ValueError("prompt is required")
    with conn:
        conn.execute(
            """INSERT INTO ai_citations (site_id, date, engine, page, query, citations, source, note)
               VALUES (?, ?, ?, ?, ?, ?, 'manual', ?)
               ON CONFLICT (site_id, date, engine, page, query) DO UPDATE SET citations = excluded.citations,
                 note = excluded.note""",
            (site["id"], when or date.today().isoformat(), engine,
             (normalize_url(page, site["base_url"]) or "") if page else "", prompt.strip()[:500], int(cited), note))


# --------------------------------------------------------------------------- AI visibility (prompt tracking)

def add_prompt(conn: sqlite3.Connection, site_id: int, prompt: str, *, actor: str) -> int:
    p = " ".join(prompt.split())
    if not 3 <= len(p) <= 300:
        raise ValueError("A prompt must be 3-300 characters.")
    with conn:
        conn.execute("""INSERT INTO ai_prompts (site_id, prompt, added_at) VALUES (?, ?, ?)
                        ON CONFLICT (site_id, prompt) DO UPDATE SET active = 1""", (site_id, p, utcnow()))
    audit.log(conn, "ai.prompt_add", site_id=site_id, actor=actor, detail={"prompt": p})
    return conn.execute("SELECT id FROM ai_prompts WHERE site_id = ? AND prompt = ?", (site_id, p)).fetchone()[0]


def remove_prompt(conn: sqlite3.Connection, site_id: int, prompt_id: int, *, actor: str) -> bool:
    with conn:
        n = conn.execute("UPDATE ai_prompts SET active = 0 WHERE site_id = ? AND id = ?", (site_id, prompt_id)).rowcount
    if n:
        audit.log(conn, "ai.prompt_remove", site_id=site_id, actor=actor, detail={"prompt_id": prompt_id})
    return bool(n)


def _brand_terms(site) -> set[str]:
    from .authority import _brand_words, domain_of
    return {w.lower() for w in _brand_words(site)} | {domain_of(site["base_url"])}


def analyze_answer(site, answer: str, sources: list[str]) -> dict:
    """Did the answer cite us (our domain among its sources), name us (brand or domain in the text), and whom else did it cite?"""
    from .authority import domain_of

    own = domain_of(site["base_url"])
    text = " ".join((answer or "").lower().split())
    squashed = text.replace(" ", "").replace("-", "")
    mentioned = any(t in text or t.replace(" ", "").replace("-", "") in squashed for t in _brand_terms(site) if len(t) >= 3)
    ours, others, position = [], [], None
    for i, u in enumerate(s.strip() for s in sources if s and s.strip()):
        d = domain_of(u if "://" in u else "https://" + u)
        if not d:
            continue
        if d == own or d.endswith("." + own):
            ours.append(u)
            position = position or i + 1
        elif d not in others:
            others.append(d)
    return {"cited": bool(ours), "mentioned": mentioned or bool(ours and own in text), "position": position,
            "cited_urls": ours, "competitors": others}


def record_answer(conn: sqlite3.Connection, site, *, prompt: str, engine: str, answer: str, sources: list[str],
                  recorded_by: str) -> dict:
    """Store one engine's answer to a tracked prompt (the prompt is added if new) and what it means for us."""
    import json

    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}")
    pid = add_prompt(conn, site["id"], prompt, actor=recorded_by)
    a = analyze_answer(site, answer, sources)
    with conn:
        conn.execute(
            """INSERT INTO ai_answers (site_id, prompt_id, engine, checked_at, cited, mentioned, position, cited_urls,
                   competitors, excerpt, recorded_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (site["id"], pid, engine, utcnow(), int(a["cited"]), int(a["mentioned"]), a["position"],
             json.dumps(a["cited_urls"][:20]), json.dumps(a["competitors"][:30]), (answer or "").strip()[:600], recorded_by))
    audit.log(conn, "ai.answer_record", site_id=site["id"], actor=recorded_by,
              detail={"prompt_id": pid, "engine": engine, "cited": a["cited"], "mentioned": a["mentioned"]})
    return {"prompt_id": pid, **a}


# Kinds of AI questions (public ai-seo skills by grayskripko): headline numbers use unbranded questions only,
# because "what is <your brand>" is answered with your name almost by definition.
BUCKETS = [
    ("comparison", re.compile(r"\b(vs\.?|versus|compared? (to|with)|better than|or\b.+\?$)", re.I)),
    ("alternatives", re.compile(r"\b(alternatives?|instead of|similar to|like\s+\w+\s+but)\b", re.I)),
    ("problem", re.compile(r"\b(fix|not working|problem|issue|error|why (is|does|won'?t)|slow|broken)\b", re.I)),
    ("cost", re.compile(r"\b(how much|cost|costs|price|prices|pricing|cheap|affordable|budget|quote|fees?)\b", re.I)),
    ("discovery", re.compile(r"\b(best|top|recommend\w*|which|who (is|are) the|who (can|does|will|should)|"
                             r"where (can|do) i (find|get|hire)|good|near me|hire)\b", re.I)),
    ("use_case", re.compile(r"\b(how (do|can|to|should)|for (a|my|small|local)|what should)\b", re.I)),
]
RUN_WINDOW_DAYS = 30


def prompt_bucket(prompt: str, brand: set[str]) -> tuple[str, bool]:
    squashed = re.sub(r"[\s\-_.]", "", prompt.lower())
    branded = any(len(t) >= 3 and (t in prompt.lower() or t.replace(" ", "").replace("-", "") in squashed) for t in brand)
    if branded:
        return "brand", True
    return next((k for k, rx in BUCKETS if rx.search(prompt)), "other"), False


def visibility(conn: sqlite3.Connection, site, *, stale_days: int = 7) -> dict:
    """Latest answer per prompt and engine; cited/mentioned rates; competitor share of voice; gaps; what is due."""
    import json
    from collections import Counter

    prompts = conn.execute("SELECT * FROM ai_prompts WHERE site_id = ? AND active = 1 ORDER BY id", (site["id"],)).fetchall()
    latest = {}
    for r in conn.execute("""SELECT a.* FROM ai_answers a JOIN (SELECT prompt_id, engine, MAX(id) mid FROM ai_answers
                             WHERE site_id = ? GROUP BY prompt_id, engine) m ON a.id = m.mid""", (site["id"],)):
        latest[(r["prompt_id"], r["engine"])] = r
    cutoff = (datetime.now(timezone.utc) - timedelta(days=stale_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows, voice, engines = [], Counter(), Counter()
    for p in prompts:
        per = {}
        for (pid, eng), r in latest.items():
            if pid != p["id"]:
                continue
            comps = json.loads(r["competitors"])
            voice.update(set(comps))
            engines[eng] += 1
            per[eng] = {"cited": bool(r["cited"]), "mentioned": bool(r["mentioned"]), "position": r["position"],
                        "competitors": comps[:8], "checked_at": r["checked_at"], "excerpt": r["excerpt"],
                        "cited_urls": json.loads(r["cited_urls"])}
        last = max((v["checked_at"] for v in per.values()), default=None)
        rows.append({"id": p["id"], "prompt": p["prompt"], "engines": per, "last_checked": last,
                     "due": last is None or last < cutoff,
                     "gap": bool(per) and not any(v["cited"] or v["mentioned"] for v in per.values())
                            and any(v["competitors"] for v in per.values())})
    # Repeated checks: AI answers vary from run to run, so one answer proves little. Over the last 30 days:
    # stable = every run agreed on whether we were named (needs 2+ runs); lost = 3+ runs, never named, and over
    # half of them cite someone else.
    brand = _brand_terms(site)
    since = (datetime.now(timezone.utc) - timedelta(days=RUN_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs: dict[int, list] = {}
    for r in conn.execute("SELECT prompt_id, mentioned, cited, competitors FROM ai_answers WHERE site_id = ? AND checked_at >= ?",
                          (site["id"], since)):
        runs.setdefault(r["prompt_id"], []).append(r)
    for row in rows:
        row["bucket"], row["branded"] = prompt_bucket(row["prompt"], brand)
        rs = runs.get(row["id"], [])
        named = [bool(r["mentioned"] or r["cited"]) for r in rs]
        others = sum(1 for r in rs if json.loads(r["competitors"] or "[]"))
        row["runs"] = {"count": len(rs), "named": sum(named),
                       "stable": (len(set(named)) == 1) if len(rs) >= 2 else None,
                       "lost": len(rs) >= 3 and not any(named) and others > len(rs) / 2}
    answers = [v for r in rows for v in r["engines"].values()]
    unbranded = [v for r in rows if not r["branded"] for v in r["engines"].values()]
    multi = [r for r in rows if r["runs"]["stable"] is not None]
    by_engine = {}
    for eng in engines:
        vs = [r["engines"][eng] for r in rows if eng in r["engines"]]
        by_engine[eng] = {"checked": len(vs), "cited": sum(v["cited"] for v in vs), "mentioned": sum(v["mentioned"] for v in vs)}
    trend = [dict(r) for r in conn.execute(
        """SELECT substr(checked_at, 1, 10) day, COUNT(*) checks, SUM(cited) cited, SUM(mentioned) mentioned
           FROM ai_answers WHERE site_id = ? GROUP BY day ORDER BY day""", (site["id"],))]
    return {
        "prompts": rows,
        "totals": {"prompts": len(rows), "answers": len(answers), "cited": sum(a["cited"] for a in answers),
                   "mentioned": sum(a["mentioned"] for a in answers), "due": sum(r["due"] for r in rows),
                   "gaps": sum(r["gap"] for r in rows),
                   "unbranded_answers": len(unbranded), "unbranded_cited": sum(a["cited"] for a in unbranded),
                   "unbranded_mentioned": sum(a["mentioned"] for a in unbranded),
                   "stable_share": round(sum(r["runs"]["stable"] for r in multi) / len(multi), 2) if multi else None,
                   "lost": sum(r["runs"]["lost"] for r in rows)},
        "by_engine": by_engine,
        "share_of_voice": [{"domain": d, "answers": n} for d, n in voice.most_common(15)],
        "trend": trend,
        "brand_terms": sorted(_brand_terms(site)),
        "bing": report(conn, site["id"]),
    }


def suggest_prompts(conn: sqlite3.Connection, site_id: int, limit: int = 12) -> list[str]:
    """Prompts worth watching: question searches people already use to find you, then your top topics as questions."""
    from .insights import keywords
    from .keywords import groups

    have = {r[0].lower() for r in conn.execute("SELECT prompt FROM ai_prompts WHERE site_id = ? AND active = 1", (site_id,))}
    out = []
    kws = keywords(conn, site_id, days=90, limit=500)
    for k in kws:
        q = k["query"]
        if re.match(r"^(how|what|why|which|who|where|when|can|should|is|are|do|does)\b", q) and q.lower() not in have:
            out.append(q)
    site = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
    brand = {t.replace(" ", "").replace("-", "") for t in _brand_terms(site)}
    for g in groups(conn, site_id, days=90)[:10]:
        q = f"What are the best options for {g['name']}?"
        is_brand = any(b and b in g["name"].replace(" ", "").replace("-", "") for b in brand)  # people already know you
        if (g["name"] not in out and q.lower() not in have and not is_brand
                and not re.match(r"^(how|what|why|which|who|where|when|can|is|are|do|does|should)\b", g["name"])):
            out.append(q)
    return out[:limit]


def report(conn: sqlite3.Connection, site_id: int) -> dict:
    by_month = [dict(r) for r in conn.execute(
        """SELECT substr(date, 1, 7) AS month, engine, SUM(citations) AS citations, COUNT(*) AS rows
           FROM ai_citations WHERE site_id = ? GROUP BY month, engine ORDER BY month DESC, engine""", (site_id,))]
    top_pages = [dict(r) for r in conn.execute(
        """SELECT page, SUM(citations) AS citations FROM ai_citations
           WHERE site_id = ? AND page != '' GROUP BY page ORDER BY citations DESC LIMIT 15""", (site_id,))]
    manual = conn.execute(
        """SELECT COUNT(*) AS checks, SUM(citations > 0) AS cited FROM ai_citations
           WHERE site_id = ? AND source = 'manual'""", (site_id,)).fetchone()
    return {"by_month": by_month, "top_pages": top_pages,
            "manual_checks": {"checks": manual["checks"], "cited": manual["cited"] or 0}}
