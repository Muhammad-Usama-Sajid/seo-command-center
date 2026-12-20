"""Internal-link suggestions and safe insertion into Markdown bodies.

Lexical matching for now (the plan's "local embeddings" can replace the phrase scoring later
without changing the proposal flow). Only phrases that already appear in the source text are
linked, so the wording of the page never changes beyond adding the link.

Anchor candidates for a target page come from what that page is known for: its title, its H1
and the Search Console queries it already gets impressions for (the words people actually use
to find it). The brand name is never used as an anchor for an inner page.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

STOP = set("""a an and are as at be but by can do for from how i in is it its of on or our so that the
their this to was we what when where which who why will with you your""".split())
MIN_CONFIDENCE = 0.5
# " | Brand", " - Subtitle", ": subtitle", commas: a phrase never runs across one of these.
SEGMENTS = re.compile(r"\s+[|–—-]\s+|\s*[|,;]\s*|:\s+")


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text)


def candidate_phrases(text: str, max_words: int = 6) -> list[str]:
    """Anchor candidates from a title, heading or search query, longest first.

    Word runs inside one segment of the text, with at least two meaningful words, that do not
    start or end with a filler word ("How to Choose a Web Designer" -> "Choose a Web Designer").
    """
    found: list[str] = []
    for segment in SEGMENTS.split(text or ""):
        words = _words(segment)
        for n in range(min(max_words, len(words)), 1, -1):
            for i in range(len(words) - n + 1):
                gram = words[i:i + n]
                if gram[0].lower() in STOP or gram[-1].lower() in STOP:
                    continue
                if sum(w.lower() not in STOP for w in gram) < 2:
                    continue
                found.append(" ".join(gram))
    unique: dict[str, str] = {}
    for phrase in sorted(found, key=lambda p: -len(p.split())):  # stable: keeps text order within a length
        unique.setdefault(phrase.lower(), phrase)
    return list(unique.values())


def _content_words(phrase: str) -> int:
    return sum(w.lower() not in STOP for w in _words(phrase))


def _protected_spans(body: str) -> list[tuple[int, int]]:
    """Regions where a link must not be inserted: headings, code, existing links, HTML, quotes, bare URLs."""
    spans = []
    # Only code fences may span lines; every other pattern is line-bound (no DOTALL!).
    for pat, flags in ((r"```.*?```", re.S), (r"^#{1,6} [^\n]*$", re.M), (r"`[^`\n]*`", 0),
                       (r"\[[^\]\n]*\]\([^)\n]*\)", 0), (r"<[^>\n]+>", 0), (r"^[ \t]*>[^\n]*$", re.M),
                       (r"https?://\S+", 0)):
        spans.extend(m.span() for m in re.finditer(pat, body, flags))
    return spans


def find_anchor(body: str, phrase: str) -> tuple[int, int] | None:
    """First occurrence of phrase (case-insensitive, whole words) outside protected spans."""
    spans = _protected_spans(body)
    for m in re.finditer(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", body, re.I):
        if not any(a < m.end() and m.start() < b for a, b in spans):  # any overlap at all
            return m.span()
    return None


def links_to(body: str, target_path: str) -> bool:
    t = target_path.rstrip("/")
    return any(m.group(1).split("#")[0].rstrip("/").endswith(t) and t
               for m in re.finditer(r"\]\(([^)\s]+)", body)) or (t == "" and "](/)" in body)


@dataclass
class Suggestion:
    source_url: str
    anchor: str          # exact text as it appears in the source
    target_url: str
    confidence: float
    context: str


def suggest(sources: list[tuple[str, str]], target_url: str, target_path: str, phrases: list[str],
            limit: int = 10) -> list[Suggestion]:
    """sources = [(url, markdown_body)]; phrases = anchor candidates, best (longest) first.

    One suggestion per source page. Confidence grows with how specific the matched phrase is:
    two meaningful words 0.7, three 0.9, four or more 1.0.
    """
    out = []
    for url, body in sources:
        if url.rstrip("/") == target_url.rstrip("/") or links_to(body, target_path):
            continue
        for phrase in phrases:
            span = find_anchor(body, phrase)
            if not span:
                continue
            confidence = round(min(1.0, 0.3 + 0.2 * _content_words(phrase)), 2)
            if confidence >= MIN_CONFIDENCE:
                a, b = span
                ctx = body[max(0, a - 60):min(len(body), b + 60)].replace("\n", " ")
                out.append(Suggestion(url, body[a:b], target_url, confidence, ctx.strip()))
            break
    return sorted(out, key=lambda s: -s.confidence)[:limit]


def brand_phrases(site, titles: list[str]) -> set[str]:
    """Phrases that name the business, not a page: the configured name and anything repeated
    across the titles of many pages (" | Brand" tails)."""
    import json

    brand = set()
    name = (json.loads(site["config"] or "{}").get("nap") or {}).get("name")
    if name:
        brand.add(name.lower())
    titles = [t for t in titles if t]
    counts: dict[str, int] = {}
    for title in titles:
        for phrase in {p.lower() for p in candidate_phrases(title)}:
            counts[phrase] = counts.get(phrase, 0) + 1
    need = max(3, math.ceil(0.3 * len(titles)))
    brand.update(p for p, n in counts.items() if n >= need)
    return brand


def suggest_for_site(conn, site, target_url: str, limit: int = 10) -> list[Suggestion]:
    """Read-only: scan the site's content (via its adapter) for places to link to target_url.

    Uses the adapter only to *read* content; any change still goes through a proposal.
    """
    from urllib.parse import urljoin, urlsplit

    from . import adapters
    from .crawler import normalize_url

    target = normalize_url(target_url, site["base_url"])
    if not target:
        raise ValueError(f"not a URL: {target_url!r}")
    adapter = adapters.for_site(site)
    bodies = adapter.page_bodies()
    tpath = urlsplit(target).path or "/"
    texts = [t for path, t, _ in bodies if path.rstrip("/") == tpath.rstrip("/") and t]
    snap = conn.execute(
        """SELECT s.title, s.h1 FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
           WHERE p.site_id = ? AND p.url = ? ORDER BY s.crawl_id DESC LIMIT 1""", (site["id"], target)).fetchone()
    if snap:
        texts += [t for t in (snap["title"], snap["h1"]) if t and t not in texts]
    if not texts:
        raise ValueError(f"no title known for {target}; crawl the site first")
    # The queries this page already appears for are the most natural anchor texts.
    texts += [r["query"] for r in conn.execute(
        """SELECT query, SUM(impressions) imp FROM gsc_metrics WHERE site_id = ? AND page = ? AND query != ''
           GROUP BY query ORDER BY imp DESC LIMIT 10""", (site["id"], target))]
    brand = brand_phrases(site, [t for _, t, _ in bodies])
    seen: set[str] = set()
    phrases = []
    for text in texts:
        for phrase in candidate_phrases(text):
            key = phrase.lower()
            if key not in seen and key not in brand and not any(key in b or b in key for b in brand):
                seen.add(key)
                phrases.append(phrase)
    phrases.sort(key=lambda p: -len(p.split()))  # most specific first, across all sources
    sources = [(urljoin(site["base_url"], path), body) for path, _, body in bodies]
    return suggest(sources, target, tpath, phrases, limit)


ORPHAN_LINKS_PER_RUN = 5   # new link proposals per site per night
ORPHAN_MIN_CONFIDENCE = 0.7


def propose_for_orphans(conn, site, *, limit: int = ORPHAN_LINKS_PER_RUN,
                        min_confidence: float = ORPHAN_MIN_CONFIDENCE) -> list[int]:
    """For pages nothing links to (open orphan_page issues), queue one internal link each from a page that already
    uses the target's words. Low risk, no AI, and it waits for the owner's approval like every change. Sites whose
    publishing connection cannot read page bodies (or have none) are skipped."""
    from . import proposals as P
    from .adapters import AdapterError

    orphans = [r["url"] for r in conn.execute(
        """SELECT p.url FROM issues i JOIN pages p ON p.id = i.page_id
           WHERE i.site_id = ? AND i.code = 'orphan_page' AND i.resolved_at IS NULL ORDER BY i.id""", (site["id"],))]
    if not orphans:
        return []
    queued = set()
    for r in conn.execute(
            f"SELECT after_value FROM proposals WHERE site_id = ? AND kind = 'internal_link' AND status IN {P.OPEN}",
            (site["id"],)):
        try:
            queued.add(P._decode("internal_link", r["after_value"]).get("target"))
        except (ValueError, TypeError, AttributeError):
            pass
    made: list[int] = []
    for target in orphans:
        if len(made) >= limit:
            break
        if target in queued:
            continue
        try:
            found = suggest_for_site(conn, site, target, limit=5)
        except AdapterError:
            return made  # no connection that can read the pages: nothing to do for this site
        except ValueError:
            continue
        for s in found:
            if s.confidence < min_confidence:
                break
            try:
                made.append(P.create(conn, site, s.source_url, "internal_link", {"anchor": s.anchor, "target": target},
                                     reason=f"Rule (no AI): nothing links to {target}; this page already says "
                                            f"\"{s.anchor}\".", created_by="rules"))
                break
            except P.ProposalError:
                continue  # that page already has a link waiting: try the next one
    return made
