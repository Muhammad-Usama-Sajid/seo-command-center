"""Optional paid data (DataForSEO): search volumes, keyword difficulty, live Google results, any site's backlinks.

Off by default. Every call passes a hard monthly budget check first (the cap starts at $0, so nothing
is spent until the owner raises it). The check uses a deliberately high cost estimate; the real cost
DataForSEO reports is recorded afterwards. Only the owner can spend: there is no MCP tool for this.
Credentials live in Windows Credential Manager (seo keys set dataforseo).
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import httpx

from . import audit, vault
from .config import utcnow

TRANSPORT: httpx.BaseTransport | None = None  # tests swap in a MockTransport
API = "https://api.dataforseo.com/v3"
AUTH_REF = "dataforseo:auth"   # "login:api-password"
PROVIDER = "dataforseo"
CACHE_DAYS = 30
# Upper-bound guesses per request in USD, used only to refuse calls that could break the cap.
ESTIMATE = {"search_volume": 0.10, "keyword_difficulty": 0.05, "serp": 0.01, "backlinks_summary": 0.03}
LOCATIONS = {"us": 2840, "gb": 2826, "ca": 2124, "au": 2036, "in": 2356, "pk": 2586, "ae": 2784, "sa": 2682,
             "de": 2276, "fr": 2250, "es": 2724, "nl": 2528, "ie": 2372, "nz": 2554, "za": 2710, "sg": 2702}


class PaidError(Exception):
    pass


class BudgetError(PaidError):
    pass


def _month() -> str:
    return date.today().strftime("%Y-%m")


def budget(conn: sqlite3.Connection, provider: str = PROVIDER, key_ref: str | None = None) -> dict:
    """This month's cap and spend for one paid provider (the spend resets on the 1st). Every provider starts at $0."""
    row = conn.execute("SELECT * FROM budgets WHERE provider = ? AND period = 'monthly'", (provider,)).fetchone()
    if row is None:
        with conn:
            conn.execute("INSERT OR IGNORE INTO budgets (provider, period, cap_usd, spent_usd, period_start) "
                         "VALUES (?, 'monthly', 0, 0, ?)", (provider, _month()))
        row = conn.execute("SELECT * FROM budgets WHERE provider = ? AND period = 'monthly'", (provider,)).fetchone()
    if row["period_start"] != _month():
        with conn:
            conn.execute("UPDATE budgets SET spent_usd = 0, period_start = ? WHERE id = ?", (_month(), row["id"]))
        row = conn.execute("SELECT * FROM budgets WHERE id = ?", (row["id"],)).fetchone()
    return {"cap_usd": row["cap_usd"], "spent_usd": round(row["spent_usd"], 4), "month": row["period_start"],
            "remaining_usd": round(max(0.0, row["cap_usd"] - row["spent_usd"]), 4),
            "configured": bool(vault.get(key_ref or AUTH_REF))}


def set_cap(conn: sqlite3.Connection, usd: float, *, actor: str, provider: str = PROVIDER, key_ref: str | None = None) -> dict:
    if not 0 <= usd <= 500:
        raise PaidError("The monthly cap must be between $0 and $500.")
    budget(conn, provider, key_ref)
    with conn:
        conn.execute("UPDATE budgets SET cap_usd = ? WHERE provider = ? AND period = 'monthly'", (round(usd, 2), provider))
    audit.log(conn, "paid.cap", actor=actor, detail={"provider": provider, "cap_usd": usd})
    return budget(conn, provider, key_ref)


def guard(conn: sqlite3.Connection, provider: str, estimate_usd: float, *, key_ref: str, label: str) -> None:
    """Refuse a paid call that is not set up or could break this month's cap (estimates are deliberately high)."""
    b = budget(conn, provider, key_ref)
    if not b["configured"]:
        raise PaidError(f"{label} is not connected. Add the key on the Add-ons screen.")
    if b["spent_usd"] + estimate_usd > b["cap_usd"]:
        raise BudgetError(f"{label}: monthly budget reached (${b['spent_usd']:.2f} spent of a ${b['cap_usd']:.2f} cap; "
                          f"this could cost up to ${estimate_usd:.2f}). Raise the cap on the Add-ons screen.")


def charge(conn: sqlite3.Connection, provider: str, usd: float, *, actor: str, detail: dict | None = None) -> None:
    """Record what a call really cost."""
    budget(conn, provider)
    with conn:
        conn.execute("UPDATE budgets SET spent_usd = spent_usd + ? WHERE provider = ? AND period = 'monthly'",
                     (round(usd, 6), provider))
    audit.log(conn, "paid.call", actor=actor, detail={"provider": provider, "cost_usd": round(usd, 6), **(detail or {})})


def _call(conn: sqlite3.Connection, kind: str, path: str, payload: list[dict], *, actor: str) -> list:
    b = budget(conn)
    if not b["configured"]:
        raise PaidError("DataForSEO is not set up. Add your login and API password with: seo keys set dataforseo")
    estimate = ESTIMATE[kind]
    if b["spent_usd"] + estimate > b["cap_usd"]:
        raise BudgetError(f"Monthly budget reached: ${b['spent_usd']:.2f} spent of a ${b['cap_usd']:.2f} cap "
                          f"(this request could cost up to ${estimate:.2f}). Raise it with: seo paid cap <dollars>")
    login, _, password = (vault.get(AUTH_REF) or "").partition(":")
    with httpx.Client(timeout=60, transport=TRANSPORT, auth=(login, password)) as client:
        resp = client.post(f"{API}/{path}", json=payload)
    if resp.status_code == 401:
        raise PaidError("DataForSEO refused the login (check it with: seo keys set dataforseo).")
    if resp.status_code != 200:
        raise PaidError(f"DataForSEO answered HTTP {resp.status_code}.")
    data = resp.json()
    cost = float(data.get("cost") or 0.0)
    with conn:
        conn.execute("UPDATE budgets SET spent_usd = spent_usd + ? WHERE provider = ? AND period = 'monthly'", (cost, PROVIDER))
    audit.log(conn, "paid.call", actor=actor, detail={"provider": PROVIDER, "endpoint": path, "cost_usd": cost})
    tasks = data.get("tasks") or []
    if data.get("status_code") != 20000 or not tasks or tasks[0].get("status_code") != 20000:
        msg = (tasks[0].get("status_message") if tasks else None) or data.get("status_message") or "unknown error"
        raise PaidError(f"DataForSEO: {msg}")
    return tasks[0].get("result") or []


def _locale(country: str, lang: str) -> tuple[int, str]:
    code = LOCATIONS.get(country.lower())
    if code is None:
        raise PaidError(f"No location code for country {country!r} (supported: {', '.join(sorted(LOCATIONS))}).")
    return code, lang.lower()


def keyword_metrics(conn: sqlite3.Connection, keywords: list[str], *, country: str = "us", lang: str = "en",
                    with_difficulty: bool = True, actor: str) -> dict:
    """Monthly search volume (and difficulty) for up to 1,000 keywords; cached keywords are free."""
    kws = list(dict.fromkeys(" ".join(k.lower().split()) for k in keywords if k and k.strip()))[:1000]
    locale = f"{lang}-{country}".lower()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cached = {r["keyword"]: dict(r) for r in conn.execute(
        f"SELECT * FROM keyword_metrics WHERE locale = ? AND fetched_at >= ? AND keyword IN ({','.join('?' * len(kws))})",
        (locale, cutoff, *kws))} if kws else {}
    todo = [k for k in kws if k not in cached]
    if todo:
        loc, language = _locale(country, lang)
        got: dict[str, dict] = {k: {"keyword": k} for k in todo}
        for item in _call(conn, "search_volume", "keywords_data/google_ads/search_volume/live",
                          [{"keywords": todo, "location_code": loc, "language_code": language}], actor=actor):
            k = (item.get("keyword") or "").lower()
            if k in got:
                got[k].update(volume=item.get("search_volume"), cpc=item.get("cpc"), competition=item.get("competition"))
        if with_difficulty:
            res = _call(conn, "keyword_difficulty", "dataforseo_labs/google/bulk_keyword_difficulty/live",
                        [{"keywords": todo, "location_code": loc, "language_code": language}], actor=actor)
            for item in (res[0].get("items") or []) if res else []:
                k = (item.get("keyword") or "").lower()
                if k in got:
                    got[k]["difficulty"] = item.get("keyword_difficulty")
        now = utcnow()
        with conn:
            for k, m in got.items():
                conn.execute("""INSERT INTO keyword_metrics (keyword, locale, volume, cpc, competition, difficulty, fetched_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (keyword, locale) DO UPDATE SET volume = excluded.volume,
                                cpc = excluded.cpc, competition = excluded.competition,
                                difficulty = COALESCE(excluded.difficulty, keyword_metrics.difficulty), fetched_at = excluded.fetched_at""",
                             (k, locale, m.get("volume"), m.get("cpc"), m.get("competition"), m.get("difficulty"), now))
                cached[k] = {"keyword": k, "locale": locale, **{f: m.get(f) for f in ("volume", "cpc", "competition", "difficulty")}}
    return {"metrics": {k: cached[k] for k in kws if k in cached}, "fetched": len(todo), "from_cache": len(kws) - len(todo),
            "budget": budget(conn)}


def serp(conn: sqlite3.Connection, keyword: str, *, country: str = "us", lang: str = "en", actor: str) -> list[dict]:
    """The live top 10 Google results for a keyword (who you compete with)."""
    loc, language = _locale(country, lang)
    res = _call(conn, "serp", "serp/google/organic/live/advanced",
                [{"keyword": keyword, "location_code": loc, "language_code": language, "depth": 10}], actor=actor)
    items = (res[0].get("items") or []) if res else []
    return [{"position": i.get("rank_absolute"), "type": i.get("type"), "url": i.get("url"), "domain": i.get("domain"),
             "title": i.get("title")} for i in items if i.get("type") in ("organic", "featured_snippet")][:10]


def backlinks_summary(conn: sqlite3.Connection, target: str, *, actor: str) -> dict:
    """Backlink totals for any domain (e.g. a competitor)."""
    res = _call(conn, "backlinks_summary", "backlinks/summary/live", [{"target": target, "include_subdomains": True}], actor=actor)
    r = res[0] if res else {}
    return {"target": target, "backlinks": r.get("backlinks"), "referring_domains": r.get("referring_domains"),
            "rank": r.get("rank"), "broken_backlinks": r.get("broken_backlinks")}


def parse_auth(value: str) -> str:
    login, sep, password = value.strip().partition(":")
    if not (sep and login and password):
        raise PaidError("Enter it as login:api-password (the API password from your DataForSEO dashboard).")
    return f"{login}:{password}"
