"""Backlink authority: referring domains, anchor-text mix, history, and Open PageRank scores.

Data comes from what you import (Search Console links export, Ahrefs Webmaster Tools export, Bing)
plus links the tool has checked itself. Open PageRank (free key) scores domains 0-10 from Common
Crawl link data; it is cached for 30 days. Nothing here contacts the linking sites.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from . import vault
from .config import utcnow
from .crawler import GENERIC_ANCHORS

TRANSPORT: httpx.BaseTransport | None = None  # tests swap in a MockTransport
OPR_URL = "https://openpagerank.com/api/v1.0/getPageRank"
OPR_KEY_REF = "openpagerank:key"
CACHE_DAYS = 30


class AuthorityError(Exception):
    pass


def domain_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _brand_words(site) -> set[str]:
    dom = domain_of(site["base_url"])
    label = dom.split(".")[0] if dom else ""
    words = {label, label.replace("-", " "), label.replace("-", ""), site["name"].lower()}
    return {w for w in words if len(w) >= 3}


def anchor_kind(anchor: str | None, brand: set[str], domain: str) -> str:
    a = " ".join((anchor or "").lower().split())
    if not a:
        return "empty"
    if domain and (domain in a or a.startswith(("http://", "https://", "www."))):
        return "url"
    squashed = a.replace(" ", "").replace("-", "")
    if any(b.replace(" ", "") in squashed for b in brand):
        return "brand"
    if a.rstrip(".…»› ") in GENERIC_ANCHORS:
        return "generic"
    return "keyword"


def _followed(attrs: str | None) -> bool:
    return not attrs or not ({"nofollow", "sponsored", "ugc"} & set(attrs.split(",")))


def referring_domains(conn: sqlite3.Connection, site_id: int) -> list[dict]:
    rows = conn.execute("""SELECT source_url, target_url, anchor, link_count, source_rating, link_attrs, found_at,
                                  first_seen, live FROM backlinks WHERE site_id = ? AND source_url != ''""",
                        (site_id,)).fetchall()
    scores = {r["domain"]: r for r in conn.execute("SELECT * FROM domain_authority WHERE source = 'openpagerank'")}
    by: dict[str, dict] = {}
    for r in rows:
        d = domain_of(r["source_url"])
        if not d:
            continue
        x = by.setdefault(d, {"domain": d, "links": 0, "pages": set(), "targets": set(), "followed": False,
                              "rating": None, "first_seen": None, "anchors": Counter(), "lost": 0})
        x["links"] += r["link_count"] or 1
        x["pages"].add(r["source_url"])
        x["targets"].add(r["target_url"])
        x["followed"] = x["followed"] or _followed(r["link_attrs"])
        if r["source_rating"] is not None:
            x["rating"] = max(x["rating"] or 0, r["source_rating"])
        seen = (r["found_at"] or r["first_seen"] or "")[:10]
        if seen and (x["first_seen"] is None or seen < x["first_seen"]):
            x["first_seen"] = seen
        if r["anchor"]:
            x["anchors"][r["anchor"]] += 1
        if r["live"] == 0:
            x["lost"] += 1
    out = []
    for d, x in by.items():
        s = scores.get(d)
        out.append({"domain": d, "links": x["links"], "pages": len(x["pages"]), "targets": len(x["targets"]),
                    "followed": x["followed"], "domain_rating": x["rating"],
                    "page_rank": s["score"] if s else None, "first_seen": x["first_seen"],
                    "top_anchors": [a for a, _ in x["anchors"].most_common(3)], "lost_links": x["lost"]})
    out.sort(key=lambda r: (-(r["domain_rating"] or -1), -(r["page_rank"] or -1), -r["links"], r["domain"]))
    return out


def anchor_mix(conn: sqlite3.Connection, site) -> dict:
    brand, dom = _brand_words(site), domain_of(site["base_url"])
    kinds, top = Counter(), Counter()
    for r in conn.execute("SELECT anchor, link_count FROM backlinks WHERE site_id = ? AND source_url != ''", (site["id"],)):
        k = anchor_kind(r["anchor"], brand, dom)
        kinds[k] += 1
        if r["anchor"]:
            top[" ".join(r["anchor"].split())] += 1
    total = sum(kinds.values())
    share = {k: round(n / total, 3) for k, n in kinds.items()} if total else {}
    warn = None
    if total >= 10 and share.get("keyword", 0) > 0.5:
        warn = ("Over half of your links use keyword anchors. Natural link profiles are mostly brand and URL "
                "anchors; a keyword-heavy mix can look manipulated.")
    return {"total": total, "kinds": dict(kinds), "share": share, "top": top.most_common(15), "warning": warn}


def snapshot(conn: sqlite3.Connection, site_id: int, day: date | None = None) -> dict:
    """Record today's totals (called after every import or link check) so trends can be drawn."""
    doms = referring_domains(conn, site_id)
    row = {"date": (day or date.today()).isoformat(), "links": sum(d["links"] for d in doms),
           "referring_domains": len(doms), "followed_domains": sum(1 for d in doms if d["followed"])}
    with conn:
        conn.execute("""INSERT INTO backlink_history (site_id, date, links, referring_domains, followed_domains)
                        VALUES (?, ?, ?, ?, ?) ON CONFLICT (site_id, date) DO UPDATE SET links = excluded.links,
                        referring_domains = excluded.referring_domains, followed_domains = excluded.followed_domains""",
                     (site_id, row["date"], row["links"], row["referring_domains"], row["followed_domains"]))
    return row


def history(conn: sqlite3.Connection, site_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT date, links, referring_domains, followed_domains FROM backlink_history WHERE site_id = ? ORDER BY date",
        (site_id,))]


# --------------------------------------------------------------------------- Open PageRank

def page_rank(conn: sqlite3.Connection, domains: list[str], key: str | None = None) -> dict:
    """Open PageRank (0-10) for domains: cached ones from the database, the rest fetched 100 at a time."""
    key = key or vault.get(OPR_KEY_REF)
    if not key:
        raise AuthorityError("No Open PageRank key. Get a free one at openpagerank.com, then run: seo keys set openpagerank")
    wanted = sorted({d.lower() for d in domains if d})
    cutoff = (datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = {r["domain"] for r in conn.execute(
        f"SELECT domain FROM domain_authority WHERE source = 'openpagerank' AND fetched_at >= ? "
        f"AND domain IN ({','.join('?' * len(wanted))})", (cutoff, *wanted))} if wanted else set()
    todo = [d for d in wanted if d not in fresh]
    fetched = 0
    with httpx.Client(timeout=20, transport=TRANSPORT) as client:
        for i in range(0, len(todo), 100):
            batch = todo[i:i + 100]
            resp = client.get(OPR_URL, params=[("domains[]", d) for d in batch], headers={"API-OPR": key})
            if resp.status_code in (401, 403):
                raise AuthorityError("Open PageRank refused the key (check it with: seo keys set openpagerank).")
            if resp.status_code != 200:
                raise AuthorityError(f"Open PageRank answered HTTP {resp.status_code}.")
            now = utcnow()
            with conn:
                for item in resp.json().get("response", []):
                    d = (item.get("domain") or "").lower()
                    if not d:
                        continue
                    ok = item.get("status_code") == 200
                    score = item.get("page_rank_decimal") if ok else None
                    rank = item.get("rank")
                    conn.execute("""INSERT INTO domain_authority (domain, source, score, global_rank, fetched_at)
                                    VALUES (?, 'openpagerank', ?, ?, ?) ON CONFLICT (domain, source) DO UPDATE SET
                                    score = excluded.score, global_rank = excluded.global_rank, fetched_at = excluded.fetched_at""",
                                 (d, float(score) if score not in (None, "") else None,
                                  int(rank) if str(rank or "").isdigit() else None, now))
                    fetched += 1
    scores = {r["domain"]: {"score": r["score"], "global_rank": r["global_rank"]} for r in conn.execute(
        f"SELECT * FROM domain_authority WHERE source = 'openpagerank' AND domain IN ({','.join('?' * len(wanted))})",
        wanted)} if wanted else {}
    return {"scores": scores, "fetched": fetched, "cached": len(wanted) - len(todo)}


# --------------------------------------------------------------------------- summary for the screen

def summary(conn: sqlite3.Connection, site) -> dict:
    doms = referring_domains(conn, site["id"])
    own = conn.execute("SELECT score, global_rank FROM domain_authority WHERE source = 'openpagerank' AND domain = ?",
                       (domain_of(site["base_url"]),)).fetchone()
    month_ago = (date.today() - timedelta(days=30)).isoformat()
    ratings = [d["domain_rating"] for d in doms if d["domain_rating"] is not None]
    targets = Counter()
    for r in conn.execute("""SELECT target_url, COUNT(DISTINCT source_url) n FROM backlinks
                             WHERE site_id = ? AND source_url != '' GROUP BY target_url""", (site["id"],)):
        targets[r["target_url"]] = r["n"]
    by_month = defaultdict(int)
    for d in doms:
        if d["first_seen"]:
            by_month[d["first_seen"][:7]] += 1
    return {
        "totals": {"links": sum(d["links"] for d in doms), "referring_domains": len(doms),
                   "followed_domains": sum(1 for d in doms if d["followed"]),
                   "new_domains_30d": sum(1 for d in doms if (d["first_seen"] or "") >= month_ago),
                   "lost_links": sum(d["lost_links"] for d in doms),
                   "median_domain_rating": sorted(ratings)[len(ratings) // 2] if ratings else None},
        "own_page_rank": dict(own) if own else None,
        "domains": doms[:500],
        "anchors": anchor_mix(conn, site),
        "top_pages": [{"url": u, "domains": n} for u, n in targets.most_common(10)],
        "new_by_month": [{"month": m, "domains": n} for m, n in sorted(by_month.items())][-12:],
        "history": history(conn, site["id"]),
        "has_key": bool(vault.get(OPR_KEY_REF)),
    }


SPIKE_MIN = 20       # new linking domains in 30 days before a jump can count as unusual
SPIKE_TIMES = 3      # ... and this many times the usual month


def spam_watch(conn: sqlite3.Connection, site, *, today: date | None = None) -> dict:
    """Negative SEO watch over the stored backlinks: linking domains with spam anchors or spammy addresses, and a
    sudden jump in new linking domains. Google ignores most spam links by itself; this is to know, not to panic."""
    from . import hackwatch
    from .outreach import RISKY_TLDS

    today = today or date.today()
    month_ago = (today - timedelta(days=30)).isoformat()
    year_ago = (today - timedelta(days=365)).isoformat()
    own = set(hackwatch.allowed_words(site["name"]))
    by: dict[str, dict] = {}
    for r in conn.execute("""SELECT source_url, anchor, found_at, first_seen FROM backlinks
                             WHERE site_id = ? AND source_url != ''""", (site["id"],)):
        d = domain_of(r["source_url"])
        if not d:
            continue
        x = by.setdefault(d, {"domain": d, "first_seen": None, "why": set(), "examples": []})
        seen = (r["found_at"] or r["first_seen"] or "")[:10]
        if seen and (x["first_seen"] is None or seen < x["first_seen"]):
            x["first_seen"] = seen
        words = hackwatch.spam_words(f"{r['anchor'] or ''} {r['source_url']}", own)
        if words:
            x["why"].add("spam words: " + ", ".join(words))
            if len(x["examples"]) < 3:
                x["examples"].append({"page": r["source_url"], "anchor": (r["anchor"] or "")[:120]})
        if d.rsplit(".", 1)[-1] in RISKY_TLDS:
            x["why"].add(f".{d.rsplit('.', 1)[-1]} address (often spam)")
    spam = [{"domain": x["domain"], "first_seen": x["first_seen"], "why": sorted(x["why"]), "examples": x["examples"]}
            for x in by.values() if x["why"]]
    spam.sort(key=lambda s: (s["first_seen"] or "", s["domain"]), reverse=True)
    new_30 = sum(1 for x in by.values() if (x["first_seen"] or "") >= month_ago)
    older = sum(1 for x in by.values() if year_ago <= (x["first_seen"] or "") < month_ago)
    usual = older / 11  # the eleven months before
    spike = new_30 >= SPIKE_MIN and new_30 >= SPIKE_TIMES * max(usual, 1)
    return {"domains": len(by), "new_30d": new_30, "usual_month": round(usual, 1), "spike": spike,
            "spam_domains": spam, "new_spam_30d": sum(1 for s in spam if (s["first_seen"] or "") >= month_ago)}


def link_alerts(watch: dict) -> list[dict]:
    """Nightly alerts from spam_watch (low: Google mostly ignores spam links; the owner should still know)."""
    out = []
    if watch["spike"] and watch["new_spam_30d"]:
        out.append({"kind": "spam_link_spike", "severity": "medium",
                    "message": f"{watch['new_30d']} new sites linked to you in 30 days (usually about "
                               f"{watch['usual_month']:g}), {watch['new_spam_30d']} of them spammy: possible negative "
                               "SEO. Check Backlinks; usually Google ignores them."})
    elif watch["new_spam_30d"] >= 5:
        out.append({"kind": "spam_links", "severity": "low",
                    "message": f"{watch['new_spam_30d']} spammy sites started linking to you in 30 days."})
    return out


def disavow_file(watch: dict) -> str:
    """A disavow file for Google (domain: lines) of the spammy linking domains. Only for a real attack or a
    manual action: Google warns that disavowing good links can hurt."""
    lines = ["# Disavow file made by SEO Command Center from links with spam words or spammy addresses.",
             "# Upload it only if Google sent a manual action for unnatural links, or for a clear attack.",
             "# Google ignores most spam links by itself; disavowing good links can hurt your rankings.",
             "# Check every line before you upload: https://search.google.com/search-console/disavow-links", ""]
    for s in sorted(watch["spam_domains"], key=lambda s: s["domain"]):
        lines.append(f"# {'; '.join(s['why'])}")
        lines.append(f"domain:{s['domain']}")
    return "\n".join(lines) + "\n"
