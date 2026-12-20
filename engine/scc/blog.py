"""Blog engine (Phase 3): topics -> brief -> draft -> automatic quality gate -> proposal.

The tool does everything that can be computed (topic discovery, cannibalization, internal
links, word range, quality gate). The writing itself comes from an AI: by default Claude via
the MCP server, on the user's own subscription. A draft that passes the gate becomes a
`new_post` proposal; nothing is published without the user's approval.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import urlsplit

import httpx

from . import audit
from .config import USER_AGENT, utcnow
from .crawler import load_sitemaps, normalize_url, site_key

STOP = set("""a an and are as at be but by can do does for from how i in is it its me my of on or our
so that the their this to was we what when where which who why will with you your vs versus
best top guide tips ways 2024 2025 2026 2027 new""".split())

INTENT_WORDS = {
    "transactional": {"buy", "price", "pricing", "cost", "costs", "hire", "quote", "cheap", "affordable",
                      "near", "agency", "agencies", "company", "companies", "services", "service", "freelancer"},
    "commercial": {"best", "vs", "versus", "review", "reviews", "top", "compare", "comparison",
                   "alternative", "alternatives"},
    "informational": {"how", "what", "why", "when", "guide", "tips", "examples", "ideas", "checklist",
                      "tutorial", "meaning", "definition", "explained", "steps", "is", "are", "can", "should"},
}
WORD_RANGE = {"informational": (1200, 2200), "commercial": (1500, 2500), "transactional": (600, 1200),
              "question": (700, 1400)}
QUESTION_START = re.compile(r"^(how|what|why|when|where|which|who|can|should|is|are|does|do)\b", re.I)


class BlogError(ValueError):
    pass


# --------------------------------------------------------------------------- text helpers

def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    out = set()
    for w in words:
        if w in STOP or len(w) < 2:
            continue
        for suffix in ("ing", "es", "s"):
            if len(w) > 4 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        out.add(w)
    return out


def overlap(a: str, b: str) -> float:
    """Share of the topic's words found in the other text (containment, 0..1)."""
    ta, tb = tokens(a), tokens(b)
    return len(ta & tb) / len(ta) if ta else 0.0


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return re.sub(r"-{2,}", "-", s)[:80].strip("-") or "post"


def classify_intent(topic: str) -> str:
    words = set(re.findall(r"[a-z]+", topic.lower()))
    if QUESTION_START.match(topic.strip()) or topic.strip().endswith("?"):
        return "informational"
    for intent in ("transactional", "commercial", "informational"):
        if words & INTENT_WORDS[intent]:
            return intent
    return "informational"


def _slug_topic(url: str) -> str | None:
    """'https://x.com/blog/how-to-pick-a-cms/' -> 'how to pick a cms' (blog-like paths only)."""
    path = urlsplit(url).path.strip("/")
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2 and not any(k in path for k in ("blog", "guide", "article", "resources", "learn")):
        return None
    last = re.sub(r"\.(html?|php|aspx?)$", "", parts[-1]) if parts else ""
    if not last or last.isdigit() or len(last) < 8 or last in ("page", "tag", "category", "author"):
        return None
    if any(p in ("tag", "category", "author", "page", "wp-content", "feed") for p in parts[:-1]):
        return None
    words = re.sub(r"[-_]+", " ", last).strip()
    return words if len(words.split()) >= 2 else None


# --------------------------------------------------------------------------- site knowledge

def _own_pages(conn: sqlite3.Connection, site_id: int) -> list[sqlite3.Row]:
    """Indexable HTML pages from the latest crawl (url, title, h1)."""
    crawl = conn.execute("SELECT id FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                         (site_id,)).fetchone()
    if not crawl:
        return []
    return conn.execute(
        """SELECT p.url, s.title, s.h1, s.meta_description, s.meta_robots, s.canonical FROM crawl_snapshots s
           JOIN pages p ON p.id = s.page_id
           WHERE s.crawl_id = ? AND s.status_code = 200 AND s.final_url = p.url
             AND IFNULL(s.content_type, '') LIKE 'text/html%'
             AND IFNULL(s.meta_robots, '') NOT LIKE '%noindex%'""", (crawl["id"],)).fetchall()


def cannibalization(conn: sqlite3.Connection, site_id: int, topic: str) -> list[dict]:
    """Existing pages that already target this topic (from titles/H1/URL and GSC rankings)."""
    hits: dict[str, dict] = {}
    for p in _own_pages(conn, site_id):
        text = " ".join(filter(None, [p["title"], p["h1"], urlsplit(p["url"]).path.replace("-", " ")]))
        score = overlap(topic, text)
        if score >= 0.6:
            hits[p["url"]] = {"url": p["url"], "title": p["title"], "match": round(score, 2), "why": "same words"}
    for r in conn.execute(
        """SELECT page, SUM(impressions) imp, SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
           FROM gsc_metrics WHERE site_id = ? AND query = ? GROUP BY page ORDER BY imp DESC LIMIT 3""",
        (site_id, topic.lower().strip())):
        if r["imp"]:
            hits.setdefault(r["page"], {"url": r["page"], "title": None, "match": 1.0, "why": ""})
            hits[r["page"]]["why"] = f"already ranks for this query (avg position {r['pos']:.1f})"
    return sorted(hits.values(), key=lambda h: -h["match"])


def internal_link_candidates(conn: sqlite3.Connection, site_id: int, topic: str, limit: int = 8) -> list[dict]:
    scored = []
    for p in _own_pages(conn, site_id):
        text = " ".join(filter(None, [p["title"], p["h1"], p["meta_description"]]))
        s = overlap(topic, text)
        if s > 0:
            scored.append({"url": p["url"], "title": p["title"], "relevance": round(s, 2)})
    scored.sort(key=lambda x: -x["relevance"])
    return scored[:limit]


# --------------------------------------------------------------------------- discovery

@dataclass
class Topic:
    topic: str
    intent: str
    source: str
    score: float
    evidence: dict = field(default_factory=dict)
    action: str = "new"            # new | refresh
    target_url: str | None = None  # page to refresh


def gsc_topics(conn: sqlite3.Connection, site_id: int, *, days: int = 90, min_impressions: int = 20) -> list[Topic]:
    """Striking-distance queries (avg position 8-30) and question queries from Search Console."""
    end = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site_id,)).fetchone()[0]
    if not end:
        return []
    start = (date.fromisoformat(end) - timedelta(days=days - 1)).isoformat()
    page_text = {p["url"]: " ".join(filter(None, [urlsplit(p["url"]).path.replace("-", " ").replace("/", " "),
                                                  p["title"], p["h1"]]))
                 for p in _own_pages(conn, site_id)}
    rows = conn.execute(
        """SELECT query, SUM(impressions) imp, SUM(clicks) clicks,
                  SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
           FROM gsc_metrics WHERE site_id = ? AND query != '' AND date >= ?
           GROUP BY query HAVING imp >= ?""", (site_id, start, min_impressions)).fetchall()
    out = []
    for r in rows:
        q, pos, imp = r["query"], r["pos"] or 0, r["imp"]
        is_question = bool(QUESTION_START.match(q)) or q.endswith("?")
        if not (8 <= pos <= 30 or is_question):
            continue
        top_page = conn.execute(
            """SELECT page FROM gsc_metrics WHERE site_id = ? AND query = ? AND date >= ?
               GROUP BY page ORDER BY SUM(impressions) DESC LIMIT 1""", (site_id, q, start)).fetchone()
        # Closer to page 1 and more impressions = bigger opportunity.
        score = round(math.log10(imp + 1) * (31 - min(pos, 30)) / 10, 2)
        ev = {"impressions": imp, "clicks": r["clicks"], "avg_position": round(pos, 1),
              "ranking_page": top_page["page"] if top_page else None, "window": f"{start}..{end}"}
        # It already ranks with a page. Improving that page beats writing a competing post, as long as
        # it is the right page: Google shows it on the first two pages, or it is clearly about the query.
        # (A homepage sitting at position 25 for a how-to question is not the page to "refresh".)
        on_topic = bool(top_page) and (pos <= 20 or overlap(q, page_text.get(top_page["page"], "")) >= 0.5)
        action, target = ("refresh", top_page["page"]) if top_page and pos <= 30 and on_topic else ("new", None)
        out.append(Topic(q, classify_intent(q), "gsc_question" if is_question else "gsc_striking", score, ev,
                         action, target))
    return out


def own_texts(conn: sqlite3.Connection, site_id: int) -> list[str]:
    """What our pages are about: URL words + title + H1, for gap matching."""
    return [" ".join(filter(None, [urlsplit(p["url"]).path.replace("-", " ").replace("/", " "), p["title"], p["h1"]]))
            for p in _own_pages(conn, site_id)]


async def competitor_topics(own: list[str], competitors: list[str], *,
                            transport: httpx.AsyncBaseTransport | None = None,
                            max_per_competitor: int = 2000) -> list[Topic]:
    """Blog-style topics in competitors' sitemaps that no page of ours covers.

    Only sitemap files are fetched (no competitor pages), politely and with our user agent.
    """
    seen: dict[str, dict] = {}
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=20,
                                 transport=transport) as client:
        for comp in competitors:
            start = normalize_url(comp)
            if not start:
                continue
            urls, _ = await load_sitemaps(client, start)
            for url in sorted(urls)[:max_per_competitor]:
                t = _slug_topic(url)
                if not t:
                    continue
                key = " ".join(sorted(tokens(t)))
                if not key:
                    continue
                entry = seen.setdefault(key, {"topic": t, "competitors": set(), "urls": []})
                entry["competitors"].add(site_key(url))
                if len(entry["urls"]) < 3:
                    entry["urls"].append(url)
    out = []
    for e in seen.values():
        if any(overlap(e["topic"], o) >= 0.6 for o in own):
            continue
        n = len(e["competitors"])
        out.append(Topic(e["topic"], classify_intent(e["topic"]), "competitor_gap", round(1.0 + n, 2),
                         {"competitors": sorted(e["competitors"]), "examples": e["urls"]}))
    return out


def service_topics(services: list[str]) -> list[Topic]:
    return [Topic(s, classify_intent(s), "service", 1.5, {"from": "site config services"}) for s in services]


def rank_topics(conn: sqlite3.Connection, site_id: int, topics: list[Topic], limit: int = 20) -> list[dict]:
    """Dedupe, drop topics with an open brief, attach cannibalization, best first."""
    existing = [r[0] for r in conn.execute(
        "SELECT topic FROM content_briefs WHERE site_id = ? AND status != 'rejected'", (site_id,))]

    def has_brief(topic: str) -> bool:
        """An open brief already covers this topic (same words, or one contains the other)."""
        for e in existing:
            if topic.lower() == e.lower():
                return True
            if min(len(tokens(topic)), len(tokens(e))) >= 2 and max(overlap(topic, e), overlap(e, topic)) >= 0.75:
                return True
        return False

    best: dict[str, Topic] = {}
    for t in topics:
        key = " ".join(sorted(tokens(t.topic)))
        if not key or has_brief(t.topic):
            continue
        if key not in best or t.score > best[key].score:
            best[key] = t
    out = []
    for t in sorted(best.values(), key=lambda t: -t.score)[:limit]:
        cann = cannibalization(conn, site_id, t.topic) if t.action == "new" else []
        action, target = t.action, t.target_url
        if cann and action == "new":
            action, target = "refresh", cann[0]["url"]
        out.append({"topic": t.topic, "intent": t.intent, "source": t.source, "score": t.score,
                    "action": action, "target_url": target, "evidence": t.evidence,
                    "existing_pages": cann[:3]})
    return out


# --------------------------------------------------------------------------- briefs

COMPARISON = re.compile(r"\b(best|top \d+|top|vs\.?|versus|alternatives?|compar\w*|review(s)?|cheapest)\b", re.I)


def page_checklist(topic: str, intent: str) -> list[str]:
    """What a page needs to rank and be cited by AI answers (Google AI Overviews, ChatGPT, Claude)."""
    items = [
        "Key takeaways: 3-5 bullets right under the introduction that answer the question on their own.",
        "Clear ## headings, one idea per section; short paragraphs; one fact per bullet.",
        "Information gain: at least one thing only this business knows (own numbers, a case, a test, "
        "a screenshot from real use, a customer quote). Never invent it: leave a marked gap for the owner.",
        "FAQ: 5-8 specific questions buyers ask (not generic ones), each answered in 2-3 sentences.",
        "Author box: the real author's name, role and a link to their profile or About page.",
        "Sources linked for every statistic.",
    ]
    if intent in ("commercial", "transactional") or COMPARISON.search(topic):
        items[1:1] = [
            "Comparison table: options as rows, the criteria buyers care about as columns (AI answers reuse tables).",
            "Methodology: a short 'How we chose' section that says what was compared and how.",
        ]
        items.append("Calls to action that match the intent (book a call / get a quote): near the top, "
                     "in the middle and at the end.")
        items.append("Social proof next to the calls to action: a real testimonial, review or result.")
    else:
        items.append("One call to action that fits a reader who is still learning (a guide, checklist or newsletter).")
    items.append("After publishing: request indexing in Search Console. Optional: a LinkedIn article or YouTube "
                 "video on the same topic, written by the owner, linking back here.")
    return items


def create_brief(conn: sqlite3.Connection, site: sqlite3.Row, topic: str, *, intent: str | None = None,
                 source: str = "manual", evidence: dict | None = None, action: str | None = None,
                 target_url: str | None = None, created_by: str = "user") -> int:
    topic = re.sub(r"\s+", " ", topic).strip()
    if len(topic) < 4:
        raise BlogError("topic is too short")
    intent = intent or classify_intent(topic)
    if intent not in ("informational", "commercial", "transactional"):
        raise BlogError("intent must be informational, commercial or transactional")
    cann = cannibalization(conn, site["id"], topic)
    if action is None:
        action, target_url = ("refresh", cann[0]["url"]) if cann else ("new", None)
    is_q = bool(QUESTION_START.match(topic)) or topic.endswith("?")
    lo, hi = WORD_RANGE["question" if is_q and intent == "informational" else intent]
    brief = {
        "word_range": [lo, hi],
        "schema": "BlogPosting",
        "internal_links_to": internal_link_candidates(conn, site["id"], topic),
        "existing_pages": cann[:3],
        "page_checklist": page_checklist(topic, intent),
        "notes": [],
        "plan": None,  # outline/questions/angle/sources, written by the AI via save_brief_plan
    }
    if intent == "transactional":
        brief["notes"].append("Transactional intent: a service/landing page usually fits better than a blog post.")
    if action == "refresh":
        brief["notes"].append(f"An existing page already targets this: improve {target_url} instead of "
                              "publishing a competing post (keyword cannibalization).")
    try:
        with conn:
            bid = conn.execute(
                """INSERT INTO content_briefs (site_id, topic, intent, brief, status, source, evidence, action,
                       target_url, updated_at) VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)""",
                (site["id"], topic, intent, json.dumps(brief), source, json.dumps(evidence or {}), action,
                 target_url, utcnow())).lastrowid
    except sqlite3.IntegrityError:
        raise BlogError(f"a brief for {topic!r} already exists") from None
    audit.log(conn, "blog.brief", site_id=site["id"], actor=created_by,
              detail={"brief_id": bid, "topic": topic, "action": action})
    return bid


def get_brief(conn: sqlite3.Connection, brief_id: int) -> dict:
    row = conn.execute("SELECT * FROM content_briefs WHERE id = ?", (brief_id,)).fetchone()
    if row is None:
        raise BlogError(f"no brief #{brief_id}")
    d = dict(row)
    d["brief"] = json.loads(row["brief"] or "{}")
    d["evidence"] = json.loads(row["evidence"] or "{}")
    d["drafts"] = [{"id": r["id"], "version": r["version"], "title": r["title"], "slug": r["slug"],
                    "quality": json.loads(r["quality"] or "{}"), "created_at": r["created_at"]}
                   for r in conn.execute("SELECT * FROM drafts WHERE brief_id = ? ORDER BY version", (brief_id,))]
    return d


def save_brief_plan(conn: sqlite3.Connection, brief_id: int, *, outline: list[str], questions: list[str],
                    angle: str, sources: list[str]) -> dict:
    d = get_brief(conn, brief_id)
    if not outline or len(outline) < 2:
        raise BlogError("outline needs at least two sections")
    d["brief"]["plan"] = {"outline": outline, "questions": questions, "angle": angle.strip(),
                          "sources": [s for s in sources if normalize_url(s)]}
    with conn:
        conn.execute("UPDATE content_briefs SET brief = ?, status = 'planned', updated_at = ? WHERE id = ?",
                     (json.dumps(d["brief"]), utcnow(), brief_id))
    return get_brief(conn, brief_id)


# --------------------------------------------------------------------------- quality gate

LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
PLACEHOLDER = re.compile(r"\b(TODO|TBD|lorem ipsum|insert [a-z ]+ here)\b|\[insert|as an ai( language model)?|"
                         r"\{\{|\}\}|<placeholder>", re.I)
# A claim that needs a source: a number about the world, or "research says". Plain uses of the words
# ("keyword research", "we report back") are not claims and must not block a draft.
_NUM = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
STAT = re.compile(
    r"\d+(?:\.\d+)?\s?(?:%|percent\b)"
    r"|\b\d+(?:\.\d+)?\s?(?:x|times)\s+(?:more|less|faster|slower|higher|lower|as)\b"
    r"|\b\d{2,}(?:,\d{3})*\+?\s+(?:people|users|visitors|businesses|companies|sites|websites|customers|"
    r"shoppers|respondents)\b"
    rf"|\b{_NUM}\s+(?:in|out of)\s+{_NUM}\b"
    r"|\baccording to\b"
    r"|\b(?:stud(?:y|ies)|surveys?|research|reports?|data|statistics|analysis|experiments?)\s+(?:\w+\s+){0,3}?"
    r"(?:shows?|showed|found|finds|suggests?|reveals?|revealed|indicates?|confirms?|proves?|says?)\b", re.I)
FIRST_HAND = re.compile(r"\b(we (tested|measured|tried|found|built|ran|surveyed|analy[sz]ed|compared|interviewed)|"
                        r"in our (experience|tests?|data|projects?)|our (own )?(data|numbers|results|clients?|customers?)|"
                        r"case study|screenshot|first-?hand|I (tested|tried|used|built|found))\b", re.I)
CTA_TEXT = re.compile(r"\b(book (a|your) (call|consultation|demo)|get (a|your) (free )?(quote|estimate|audit|proposal)|"
                      r"contact us|talk to us|schedule (a|your)|request (a|your)|start (your|a) (free )?trial|sign up|"
                      r"get started|call us)\b", re.I)
CLAIMS_ABOUT_US = re.compile(r"\b(our clients?|we helped|testimonial|case study|award[- ]winning|"
                             r"trusted by|\d+\+? (clients|projects|years))\b", re.I)


# Phrases that mark text as machine-written filler (adapted from the public writing-with-agents and
# seo-writers skills). One is harmless; several in one draft read as AI text to people and reviewers.
STOCK_PHRASES = re.compile(
    r"\b(in today'?s (?:fast-paced|digital|modern|ever-changing|competitive) (?:world|landscape|age|era)|"
    r"in the (?:ever-evolving|ever-changing|fast-paced) (?:world|landscape) of|it'?s no secret that|"
    r"it'?s (?:worth|important to) not(?:e|ing) that|when it comes to|at the end of the day|"
    r"in conclusion|to sum up|look no further|unlock the (?:power|potential|secrets?) of|"
    r"delve (?:into|deeper)|dive (?:deep )?into|navigat(?:e|ing) the (?:complex|world|landscape)|"
    r"a testament to|game[- ]changer|elevate your|seamless(?:ly)?|robust solution|"
    r"whether you'?re a .{3,40} or a|let'?s (?:dive|explore|take a closer look))\b", re.I)
# Words from the writing process that must never reach readers.
LEAK_BLOCK = re.compile(r"\b(as an ai(?: language model)?|internal_links_to|brief #\d+|word_range|"
                        r"\[(?:insert|add|todo)[^\]]*\]|lorem ipsum)\b", re.I)
LEAK_WARN = re.compile(r"\b(target keyword|primary keyword|secondary keywords?|keyword density|search intent|"
                       r"serp features?|meta description:|seo title:|word count)\b", re.I)


def _sentences(text: str) -> list[str]:
    return [s for s in (x.strip() for x in re.split(r"(?<=[.!?])\s+", text)) if len(s.split()) >= 3]


def fk_grade(text: str) -> float | None:
    """Flesch-Kincaid grade level (school years needed). General readers: about 7-9."""
    sents = _sentences(text)
    words = re.findall(r"[A-Za-z]+", text)
    if len(words) < 100 or not sents:
        return None
    syl = sum(_syllables(w) for w in words)
    return round(0.39 * (len(words) / len(sents)) + 11.8 * (syl / len(words)) - 15.59, 1)


def writing_checks(body: str, faq: list[dict], *, technical: bool = False) -> list[str]:
    """Style warnings a person would notice: AI filler, leaked notes, monotone rhythm, walls of text."""
    out: list[str] = []
    plain = _plain(body)
    stock = [m.group(0).lower() for m in STOCK_PHRASES.finditer(plain)]
    if len(stock) >= 3 or re.match(r"\s*(?:#.*\n+\s*)?in today'?s", body, re.I):
        out.append(f"{len(stock)} stock AI phrase(s) ({', '.join(sorted(set(stock))[:5])}): say it plainly instead")
    leaks = sorted({m.group(0).lower() for m in LEAK_WARN.finditer(plain)})
    if leaks:
        out.append(f"words from the writing brief in the text ({', '.join(leaks)}): fine only if the post is about SEO")
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip() and not p.lstrip().startswith(("#", "|", "-", "*", ">", "1."))]
    run = 1
    for a, b in zip(paras, paras[1:]):
        fa, fb = a.split()[0].lower(), b.split()[0].lower()
        la, lb = len(a.split()), len(b.split())
        same = fa == fb and abs(la - lb) <= 0.1 * max(la, lb)
        run = run + 1 if same else 1
        if run >= 3:
            out.append(f"3+ paragraphs in a row start with \u201c{fa}\u201d and have the same length: vary them")
            break
    sents = _sentences(plain)
    lengths = [len(s.split()) for s in sents]
    limit = 50 if technical else 40
    long = [s for s in sents if len(s.split()) > limit]
    if long:
        out.append(f"{len(long)} sentence(s) over {limit} words, e.g. \u201c{' '.join(long[0].split()[:12])}\u2026\u201d")
    walls = [p for p in paras if len(_sentences(p)) > (8 if technical else 6)]
    if walls:
        out.append(f"{len(walls)} paragraph(s) with more than {8 if technical else 6} sentences: split them")
    if len(lengths) >= 15:
        import statistics

        spread = statistics.pstdev(lengths)
        if spread < 4:
            out.append(f"every sentence is about {round(statistics.fmean(lengths))} words long: mix short and long ones "
                       "(an even rhythm reads as machine-written)")
    grade = fk_grade(plain)
    top = 13 if technical else 10
    if grade is not None and grade > top:
        out.append(f"reading level is grade {grade} (aim for {'10-13' if technical else '7-9'}): shorter words and sentences")
    headings = {re.sub(r"\W+", " ", h).strip().lower() for h in re.findall(r"^#{2,3} (.+)$", body, re.M)}
    for item in faq:
        if not isinstance(item, dict):
            continue
        q = re.sub(r"\W+", " ", str(item.get("q", ""))).strip().lower()
        if q and q in headings:
            out.append(f"FAQ repeats a section heading (\u201c{item.get('q')}\u201d): ask something the post does not cover yet")
            break
    sizes = [len(str(i.get("a", "")).split()) for i in faq if isinstance(i, dict) and i.get("a")]
    if sizes and (sum(1 for n in sizes if n < 20 or n > 120) > len(sizes) / 2):
        out.append("most FAQ answers are under 20 or over 120 words: 40-80 words answers fully and still gets quoted")
    return out


def _plain(md: str) -> str:
    md = re.sub(r"```.*?```", " ", md, flags=re.S)
    md = LINK.sub(r"\1", md)
    md = re.sub(r"[#>*_`|-]", " ", md)
    return md


def _syllables(word: str) -> int:
    w = word.lower()
    groups = re.findall(r"[aeiouy]+", w)
    n = len(groups) - (1 if w.endswith("e") and len(groups) > 1 else 0)
    return max(1, n)


def flesch(text: str) -> float | None:
    sentences = [s for s in re.split(r"[.!?]+\s", text) if s.strip()]
    words = re.findall(r"[A-Za-z]+", text)
    if len(words) < 100 or not sentences:
        return None
    syl = sum(_syllables(w) for w in words)
    return round(206.835 - 1.015 * (len(words) / len(sentences)) - 84.6 * (syl / len(words)), 1)


def _shingles(text: str, n: int = 5) -> set[str]:
    w = re.findall(r"[a-z0-9]+", text.lower())
    return {" ".join(w[i:i + n]) for i in range(max(0, len(w) - n + 1))}


def quality_gate(conn: sqlite3.Connection, site: sqlite3.Row, brief: dict, *, title: str, description: str,
                 slug: str, body: str, faq: list[dict], sources: list[str], exclude_brief: int | None = None) -> dict:
    """Automatic checks before a human ever sees the draft. Blocking failures stop the proposal."""
    blocking: list[str] = []
    warnings: list[str] = []
    plain = _plain(body)
    words = len(re.findall(r"\b\w+\b", plain))
    lo, hi = brief["brief"].get("word_range", [600, 2500])

    if not 10 <= len(title) <= 70:
        blocking.append(f"title is {len(title)} characters (allowed 10-70)")
    elif not 30 <= len(title) <= 60:
        warnings.append(f"title is {len(title)} characters (best 30-60)")
    if not description:
        blocking.append("meta description is missing")
    elif not 70 <= len(description) <= 160:
        warnings.append(f"meta description is {len(description)} characters (best 70-160)")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug or ""):
        blocking.append("slug must be lowercase words joined by hyphens")
    if words < lo * 0.8:
        blocking.append(f"{words} words; the brief asks for {lo}-{hi}")
    elif words > hi * 1.3:
        warnings.append(f"{words} words; the brief asks for {lo}-{hi}")
    found = next((m for m in (PLACEHOLDER.search(t) for t in (title, description, body)) if m), None)
    if found:
        blocking.append(f"placeholder text left in: {found.group(0)!r}")
    leak = next((m for m in (LEAK_BLOCK.search(t) for t in (title, description, body)) if m), None)
    if leak:
        blocking.append(f"notes from the writing process left in the text: {leak.group(0)!r}")
    sentences = [re.sub(r"\W+", " ", s).strip().lower() for s in re.split(r"(?<=[.!?])\s+", plain)]
    sentences = [s for s in sentences if len(s.split()) >= 5]
    if len(sentences) >= 10:
        repeated = 1 - len(set(sentences)) / len(sentences)
        if repeated > 0.15:
            blocking.append(f"{repeated:.0%} of sentences are repeated: padding, not content")
    if re.search(r"^# ", body, re.M):
        warnings.append("body has an H1 (# ...); the page template already renders the title as H1")
    h2 = len(re.findall(r"^## ", body, re.M))
    if words > 600 and h2 < 2:
        warnings.append("fewer than two ## sections; long posts need structure")

    links = LINK.findall(body)
    base_key = site_key(site["base_url"])
    internal = [u for _, u in links if u.startswith("/") or site_key(u) == base_key]
    external = [u for _, u in links if u.startswith("http") and site_key(u) != base_key]
    if len(internal) < 2:
        warnings.append(f"{len(internal)} internal links; add at least 2 (see the brief's internal_links_to)")
    if not external and not sources and brief["intent"] != "transactional":
        warnings.append("no external sources cited")

    unsourced = []
    for para in re.split(r"\n\s*\n", body):
        if STAT.search(para) and not LINK.search(para):
            unsourced.append(para.strip()[:90])
    if unsourced:
        blocking.append(f"{len(unsourced)} paragraph(s) state statistics/research without a source link: "
                        + " | ".join(unsourced[:3]))
    claims = CLAIMS_ABOUT_US.findall(body)
    if claims:
        warnings.append("mentions clients/results/experience ("
                        + ", ".join(sorted({c[0] if isinstance(c, tuple) else c for c in claims}))
                        + "): confirm every one is real before approving")

    existing_titles = {(p["title"] or "").strip().lower() for p in _own_pages(conn, site["id"])}
    if title.strip().lower() in existing_titles:
        blocking.append("a page with this exact title already exists")
    mine = _shingles(plain)
    for r in conn.execute(
        """SELECT d.body, d.title, b.id FROM drafts d JOIN content_briefs b ON b.id = d.brief_id
           WHERE b.site_id = ? AND b.id != ?""", (site["id"], exclude_brief or -1)):
        other = _shingles(_plain(r["body"]))
        if mine and other and len(mine & other) / len(mine | other) > 0.35:
            blocking.append(f"too similar to the draft of brief #{r['id']} ({r['title']!r})")
            break

    for i, item in enumerate(faq):
        if not (isinstance(item, dict) and str(item.get("q", "")).strip() and str(item.get("a", "")).strip()):
            blocking.append(f"FAQ item {i + 1} needs both 'q' and 'a'")

    # The page checklist (warnings only: the owner decides).
    head = body[: max(600, len(body) // 4)]
    if words > 500 and not re.search(r"^#{2,3} .*(key takeaways?|summary|tl;?dr|at a glance|in short|quick answer)", head, re.I | re.M):
        warnings.append("no 'Key takeaways' section near the top (3-5 bullets that answer the question)")
    commercial = brief["intent"] in ("commercial", "transactional") or bool(COMPARISON.search(brief.get("topic", "")))
    if commercial and not re.search(r"^\s*\|.*\|\s*\n\s*\|[\s:|-]+\|", body, re.M):
        warnings.append("comparison topic without a comparison table")
    if commercial and not re.search(r"^#{2,3} .*(how we (chose|tested|picked|ranked|compared|evaluated)|methodology|our process)",
                                    body, re.I | re.M):
        warnings.append("no methodology section ('How we chose'): say what was compared and how")
    if words > 800 and len(faq) < 5:
        warnings.append(f"{len(faq)} FAQ item(s); 5-8 specific buyer questions capture more AI prompts")
    if not FIRST_HAND.search(plain):
        warnings.append("no first-hand information found (own data, a test, a case, a screenshot): "
                        "add something only you know; it's what AI answers cite")
    if commercial and not CTA_TEXT.search(_plain(body)):
        warnings.append("no call to action (book a call, get a quote, contact us)")
    fre = flesch(plain)
    if fre is not None and fre < 30:
        warnings.append(f"hard to read (Flesch {fre}); use shorter sentences")
    warnings += writing_checks(body, faq, technical=bool(re.search(r"\b(api|code|developer|technical|server|dns|javascript)\b",
                                                                   brief.get("topic", ""), re.I)))

    score = max(0, 100 - 25 * len(blocking) - 5 * len(warnings))
    return {"passed": not blocking, "score": score, "blocking": blocking, "warnings": warnings,
            "stats": {"words": words, "h2": h2, "internal_links": len(internal), "external_links": len(external),
                      "flesch": fre, "grade": fk_grade(plain)}}


def submit_draft(conn: sqlite3.Connection, site: sqlite3.Row, brief_id: int, *, title: str, description: str,
                 body: str, slug: str | None = None, faq: list[dict] | None = None, sources: list[str] | None = None,
                 tags: list[str] | None = None, ai_model: str | None = None, created_by: str = "mcp") -> dict:
    """Store a new draft version, run the gate, and queue a new_post proposal if it passes."""
    from . import proposals as P

    brief = get_brief(conn, brief_id)
    if brief["site_id"] != site["id"]:
        raise BlogError(f"brief #{brief_id} belongs to another site")
    if brief["action"] == "refresh":
        raise BlogError(f"brief #{brief_id} is a refresh of {brief['target_url']}: propose changes to that page "
                        "(propose_change) instead of a new post")
    title, description = title.strip(), description.strip()
    slug = slugify(slug or title)
    faq = faq or []
    sources = [s for s in (sources or []) if normalize_url(s)]
    quality = quality_gate(conn, site, brief, title=title, description=description, slug=slug, body=body,
                           faq=faq, sources=sources, exclude_brief=brief_id)
    version = (conn.execute("SELECT MAX(version) FROM drafts WHERE brief_id = ?", (brief_id,)).fetchone()[0] or 0) + 1
    with conn:
        draft_id = conn.execute(
            """INSERT INTO drafts (brief_id, version, body, ai_model, quality, title, description, slug, meta, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (brief_id, version, body, ai_model, json.dumps(quality), title, description, slug,
             json.dumps({"faq": faq, "sources": sources, "tags": tags or []}), created_by)).lastrowid
        conn.execute("UPDATE content_briefs SET status = ?, updated_at = ? WHERE id = ?",
                     ("drafted" if quality["passed"] else "needs_work", utcnow(), brief_id))
    proposal_id = None
    if quality["passed"]:
        cfg = json.loads(site["config"] or "{}")
        pattern = cfg.get("blog_url", "/blog/{slug}/")
        url = normalize_url(pattern.replace("{slug}", slug), site["base_url"])
        value = {"draft_id": draft_id, "brief_id": brief_id, "title": title, "description": description,
                 "slug": slug, "body": body, "faq": faq, "sources": sources, "tags": tags or []}
        # A newer passing draft replaces an older pending one for the same post.
        old = conn.execute("SELECT id FROM proposals WHERE site_id = ? AND url = ? AND kind = 'new_post' "
                           "AND status = 'pending'", (site["id"], url)).fetchone()
        if old:
            P.reject(conn, old["id"], decided_by="system", reason=f"superseded by draft v{version}")
        proposal_id = P.create(conn, site, url, "new_post", value,
                               reason=f"New post for brief #{brief_id} ({brief['topic']}); quality score "
                                      f"{quality['score']}", created_by=created_by, ai_model=ai_model)
    audit.log(conn, "blog.draft", site_id=site["id"], actor=created_by,
              detail={"brief_id": brief_id, "draft_id": draft_id, "passed": quality["passed"],
                      "proposal_id": proposal_id})
    return {"draft_id": draft_id, "version": version, "quality": quality, "proposal_id": proposal_id}


def list_briefs(conn: sqlite3.Connection, site_id: int) -> list[dict]:
    out = defaultdict(list)
    for r in conn.execute("SELECT id, topic, intent, status, action, target_url, source, updated_at "
                          "FROM content_briefs WHERE site_id = ? ORDER BY id DESC", (site_id,)):
        out["briefs"].append(dict(r))
    return out["briefs"]
