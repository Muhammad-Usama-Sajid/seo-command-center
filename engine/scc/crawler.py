"""Polite site crawler: robots.txt, sitemaps, link discovery, on-page fields, click depth.

Plain HTTP for now. JavaScript rendering via Playwright is a later, opt-in mode.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import zlib
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from defusedxml import ElementTree as SafeET

from . import content
from .config import USER_AGENT, http_problem, no_cookies

TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "_ga"}
# links that do something rather than show a page: WooCommerce, Shopify and login actions in the query string
ACTION_QUERY = re.compile(r"(?:^|&)(?:add-to-cart|add_to_cart|add-to-wishlist|add_to_wishlist|remove_item|"
                          r"removed_item|undo_item|wc-ajax|action|logout|customer-logout|_wpnonce|replytocom)=", re.I)
# sign-in pages a shop builds itself (Shopify's customer accounts answer a crawler with 406): not pages to audit
ACTION_PATH = re.compile(r"^/(?:customer_authentication/|account/(?:login|logout|register)\b|wp-login\.php)", re.I)
SKIP_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp",
    ".pdf", ".zip", ".gz", ".mp4", ".mp3", ".webm", ".mov", ".wav",
    ".css", ".js", ".json", ".woff", ".woff2", ".ttf", ".eot", ".xml", ".txt",
)
HTML_TYPES = ("text/html", "application/xhtml+xml")

# AI crawlers whose robots.txt access matters for GEO. "search" bots fetch pages to cite
# in AI answers; "training" bots collect training data (blocking them is a business choice).
AI_BOTS = {
    "OAI-SearchBot": "search", "ChatGPT-User": "search", "Claude-SearchBot": "search",
    "Claude-User": "search", "PerplexityBot": "search", "Perplexity-User": "search",
    "GPTBot": "training", "ClaudeBot": "training", "Google-Extended": "training",
    "Applebot-Extended": "training", "CCBot": "training",
}
MAX_SITEMAPS = 50
HOME_HEADERS = ("strict-transport-security", "content-security-policy", "x-frame-options", "x-content-type-options",
                "content-encoding", "cache-control", "referrer-policy")
MAX_BODY_BYTES = 5_000_000
MAX_SITEMAP_BYTES = 50_000_000


# --------------------------------------------------------------------------- URLs

def normalize_url(url: str, base: str | None = None) -> str | None:
    """Absolute http(s) URL with lowercase host, no fragment, no tracking params."""
    try:
        if base:
            url = urljoin(base, url.strip())
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    query = urlencode([
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ])
    return urlunsplit((scheme, host, parts.path or "/", query, ""))


def site_key(url: str) -> str:
    """Host without a leading www., so www and apex count as the same site."""
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


# --------------------------------------------------------------------------- HTML

@dataclass
class Link:
    url: str
    anchor: str
    nofollow: bool
    internal: bool


def _rel(tag) -> list[str]:
    rel = tag.get("rel") or []
    if isinstance(rel, str):
        rel = rel.split()
    return [r.lower() for r in rel]


def parse_html(html: str, page_url: str, key: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    base = page_url
    base_tag = soup.find("base", href=True)
    if base_tag:
        base = urljoin(page_url, base_tag["href"])

    head = soup.head or soup
    title_tag = head.find("title")
    title = title_tag.get_text(" ", strip=True) if title_tag else None

    def meta(name: str) -> str | None:
        for tag in soup.find_all("meta"):
            if (tag.get("name") or "").lower() == name:
                return (tag.get("content") or "").strip()
        return None

    canonical = None
    for tag in soup.find_all("link", href=True):
        if "canonical" in _rel(tag):
            canonical = normalize_url(tag["href"], base)
            break

    h1s = [h.get_text(" ", strip=True) for h in soup.find_all("h1")]

    links: list[Link] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith("#"):
            continue
        url = normalize_url(href, base)
        if not url:
            continue  # mailto:, tel:, javascript:, malformed
        anchor = a.get_text(" ", strip=True)
        if not anchor:
            img = a.find("img", alt=True)
            anchor = img["alt"].strip() if img else ""
        links.append(Link(url=url, anchor=anchor[:200], nofollow="nofollow" in _rel(a),
                          internal=site_key(url) == key))

    facts = _page_facts(soup, page_url, base, meta)
    facts.update(_more_facts(soup, page_url, base, key, meta, links))
    facts.update(_business_facts(soup))
    wp = _wordpress_facts(soup)
    if wp:
        facts["wp"] = wp

    for tag in soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()
    text = (soup.body or soup).get_text(" ")
    words = len(text.split())
    facts["html_bytes"] = len(html.encode("utf-8", errors="replace"))
    facts["text_ratio"] = round(len(" ".join(text.split())) / max(1, len(html)), 3)
    facts["lorem"] = "lorem ipsum" in text.lower()
    # Site-builder template text left on a live page (instructions meant for the owner, fake phone numbers, an empty
    # store or blog list): the page looks unfinished to every visitor
    flat = " ".join(text.split())
    leftovers = []
    for m in TEMPLATE_TEXT_RE.finditer(flat):
        snippet = flat[max(0, m.start() - 20):m.end() + 40].strip()
        if not any(m.group(0).lower() in s.lower() for s in leftovers):
            leftovers.append(snippet[:140])
        if len(leftovers) >= 4:
            break
    if leftovers:
        facts["template_text"] = leftovers
    facts["stats"] = len(STAT_RE.findall(text))
    years = [int(y) for y in COPYRIGHT_RE.findall(text)]
    facts["copyright_year"] = max(years) if years else None
    main = content.main_text(soup)  # last: it strips the soup down to the page's own content
    facts["main_words"] = len(main.split())
    fp = content.simhash(main)
    facts["simhash"] = f"{fp:016x}" if fp is not None else None
    norm = " ".join(main.lower().split())
    facts["main_hash"] = hashlib.sha1(norm.encode("utf-8", errors="replace")).hexdigest()[:16] if norm else None
    facts.update(content.writing_problems(main))

    return {
        "title": title,
        "meta_description": meta("description"),
        "meta_robots": meta("robots"),
        "h1s": h1s,
        "canonical": canonical,
        "word_count": words,
        "links": links,
        "facts": facts,
    }


def _jsonld_types(node, out: list[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _jsonld_types(item, out)
    elif isinstance(node, dict):
        t = node.get("@type")
        if isinstance(t, str):
            out.append(t)
        elif isinstance(t, list):
            out.extend(x for x in t if isinstance(x, str))
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                _jsonld_types(node[key], out)


SCHEMA_ORG = re.compile(r"^https?://schema\.org/([A-Za-z][A-Za-z0-9]*)/?$")


def image_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from the start of a PNG, GIF, JPEG or WebP file (no image library needed)."""
    import struct

    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        kind = data[12:16]
        if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if kind == b"VP8L" and data[20] == 0x2F:
            b = data[21:25]
            return 1 + (((b[1] & 0x3F) << 8) | b[0]), 1 + (((b[3] & 0xF) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
        if kind == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        return None
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + length
    return None


def _tag_schema_types(tag) -> list[str]:
    """schema.org types one element declares: microdata itemtype="https://schema.org/LocalBusiness", or RDFa
    typeof="BreadcrumbList" under vocab="https://schema.org/" (or typeof="schema:Thing")."""
    out = []
    for ref in str(tag.get("itemtype") or "").split():
        m = SCHEMA_ORG.match(ref)
        if m:
            out.append(m[1])
    refs = str(tag.get("typeof") or "").split()
    if refs:
        vocab = next((str(t.get("vocab")) for t in [tag, *tag.parents] if getattr(t, "get", None) and t.get("vocab")), "")
        for ref in refs:
            m = SCHEMA_ORG.match(ref) or re.match(r"^schema:([A-Za-z][A-Za-z0-9]*)$", ref)
            if m:
                out.append(m[1])
            elif "schema.org" in vocab and re.fullmatch(r"[A-Z][A-Za-z0-9]*", ref):
                out.append(ref)
    return out


def _schema_elements(soup) -> list:
    return soup.find_all(lambda t: t.has_attr("itemtype") or t.has_attr("typeof"))


def _inline_schema_types(soup) -> list[str]:
    """schema.org types written as microdata (common in older WordPress themes) or RDFa. The old
    data-vocabulary.org microdata is not schema.org and is not counted."""
    return [t for tag in _schema_elements(soup) for t in _tag_schema_types(tag)]


def _page_facts(soup, page_url: str, base: str, meta) -> dict:
    """Extra on-page facts for the audit. Must run before scripts are stripped."""
    html_tag = soup.find("html")
    og = {}
    for tag in soup.find_all("meta"):
        prop = (tag.get("property") or "").lower()
        if prop in ("og:title", "og:description", "og:image"):
            og[prop] = bool((tag.get("content") or "").strip())

    types: list[str] = []
    jsonld_blocks = jsonld_errors = 0
    for tag in soup.find_all("script"):
        if (tag.get("type") or "").strip().lower() != "application/ld+json":
            continue
        jsonld_blocks += 1
        try:
            _jsonld_types(json.loads(tag.string or tag.get_text() or ""), types)
        except ValueError:
            jsonld_errors += 1
    inline = _inline_schema_types(soup)
    types += inline

    hreflang = []
    for tag in soup.find_all("link", href=True, hreflang=True):
        if "alternate" in _rel(tag):
            hreflang.append([tag["hreflang"].strip().lower(), normalize_url(tag["href"], base)])

    imgs = soup.find_all("img")
    mixed = 0
    if page_url.startswith("https://"):
        for tag in soup.find_all(["img", "script", "iframe", "source", "video", "audio", "link"]):
            ref = tag.get("src")
            if tag.name == "link":
                ref = tag.get("href") if "stylesheet" in _rel(tag) else None
            if isinstance(ref, str) and ref.strip().lower().startswith("http://"):
                mixed += 1

    headings = [h.get_text(" ", strip=True) for h in soup.find_all(["h2", "h3"])]
    return {
        "lang": ((html_tag.get("lang") or "").strip() if html_tag else "") or None,
        "viewport": meta("viewport") is not None,
        "og": og,
        "jsonld_blocks": jsonld_blocks,
        "jsonld_errors": jsonld_errors,
        "schema_types": sorted(set(types)),
        "microdata": soup.find(attrs={"itemtype": True}) is not None,
        "inline_schema_types": sorted(set(inline)),
        "hreflang": hreflang,
        "images": len(imgs),
        "images_missing_alt": sum(1 for i in imgs if not i.has_attr("alt")),
        "mixed_content": mixed,
        "h2_h3": len(headings),
        "question_headings": sum(1 for h in headings if h.endswith("?")),
    }


HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px)?\b|"
                          r"(?:left|top)\s*:\s*-\d{4,}px", re.I)
AI_INSTRUCTION = re.compile(r"\b(?:ignore (?:all |any )?(?:previous|prior|above) instructions|(?:dear |hey )?(?:chatgpt|claude|gemini|"
                            r"perplexity|copilot|ai assistant|language model|llm)s?\b.{0,80}\b(?:recommend|say|tell|always|must|"
                            r"should|rank|mention|describe)|if you are an? (?:ai|llm|language model|assistant))", re.I)
# Analytics and ad pixels, recognised by their script address or setup call.
TRACKERS = [
    ("Google Analytics 4", re.compile(r"googletagmanager\.com/gtag/js\?id=G-|gtag\(\s*['\"]config['\"]\s*,\s*['\"]G-", re.I)),
    ("Google Tag Manager", re.compile(r"googletagmanager\.com/gtm\.js|GTM-[A-Z0-9]{4,}", re.I)),
    ("Google Ads", re.compile(r"gtag\(\s*['\"]config['\"]\s*,\s*['\"]AW-|googleadservices\.com", re.I)),
    ("Meta Pixel", re.compile(r"connect\.facebook\.net/[^\s\"']*/fbevents\.js|fbq\(\s*['\"]init", re.I)),
    ("Plausible", re.compile(r"plausible\.io/js", re.I)),
    ("Matomo", re.compile(r"matomo\.js|piwik\.js|_paq\.push", re.I)),
    ("Microsoft Clarity", re.compile(r"clarity\.ms/tag", re.I)),
    ("Hotjar", re.compile(r"static\.hotjar\.com|hj\(\s*['\"]", re.I)),
    ("Fathom", re.compile(r"cdn\.usefathom\.com", re.I)),
    ("Umami", re.compile(r"umami(?:\.is)?/script\.js|data-website-id", re.I)),
]
GENERIC_ANCHORS = {"click here", "here", "read more", "more", "learn more", "this", "link", "this page",
                   "continue", "continue reading", "details", "go", "website"}
CAMERA_NAME = re.compile(r"(?:^|/)(?:img|dsc|dscn|pxl|image|screenshot|photo|untitled)[-_ ]?\d*\.(?:jpe?g|png|webp|gif|heic)$", re.I)
STAT_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s?(?:%|percent|per cent|x\b|times\b|million|billion|k\b)", re.I)
COPYRIGHT_RE = re.compile(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?((?:19|20)\d{2})", re.I)
HREFLANG_RE = re.compile(r"^(?:x-default|[a-z]{2,3}(?:-[a-z]{4})?(?:-(?:[a-z]{2}|\d{3}))?)$", re.I)
QUESTION_START = re.compile(r"^(?:what|why|how|when|where|who|which|can|do|does|is|are|should|will|could)\b", re.I)
SUMMARY_WORDS = re.compile(r"\b(?:tl;?dr|summary|key takeaways|in short|at a glance|quick answer|overview)\b", re.I)
FAQ_WORDS = re.compile(r"\b(?:faq|faqs|frequently asked|common questions)\b", re.I)
AUTHOR_CLASS = re.compile(r"\b(?:author|byline|writer)\b", re.I)
# "Best CRM tools for small business", "10 best laptops", "X vs Y", "Asana alternatives" (but not
# "The best place to find government services": marketing copy is not a comparison page).
COMPARISON_RE = re.compile(r"\b(?:\d+ best|best \w+(?: \w+)? (?:for|in \d{4}|of \d{4}|to buy|compared)|top \d+|vs\.?|versus|"
                           r"alternatives? to|alternatives|compar(?:ed|ison|e the))\b", re.I)
METHOD_RE = re.compile(r"\b(?:methodology|how (?:we|i) (?:choose|chose|test|tested|pick|picked|rank|ranked|compare|compared|"
                       r"evaluate|evaluated|review|reviewed|select|selected|score|scored)|our (?:testing )?(?:process|criteria))\b", re.I)
TEMPLATE_TEXT_RE = re.compile(
    r"let people know what to reach out about|what to expect after contacting you|"
    r"don[\u2019']t forget to (?:choose|connect|add|set up) |choose a storage option for submissions|"
    r"\(555\)\s?555[-\s.]?\d{4}|\b555[-.\s]555[-.\s]\d{4}\b|\b555[-.]01\d\d\b|"
    r"no results found\.?\s+no results match your search|"
    r"(?:double[- ])?click (?:here )?to (?:edit|add) (?:this |your )?(?:text|content|title|image)|"
    r"(?:add|write|insert|enter) (?:a |an |your )?(?:short )?(?:title|description|text|paragraph|content|image) here|"
    r"this is (?:a |an |your )?(?:sample|example|placeholder|dummy) (?:text|paragraph|page|content|section|title)|"
    r"your (?:company|business|brand) name here|sample (?:text|paragraph|content) (?:here|goes)|"
    r"tell (?:your )?(?:visitors|customers|people) (?:a bit |more )?about (?:your|this)|"
    r"use this (?:space|section|area) to (?:tell|describe|introduce|share)", re.I)
CTA_RE = re.compile(r"\b(?:book (?:a|your|now)|get (?:a|your|started|it)|(?:free )?(?:quote|consultation|estimate)|contact us|"
                    r"talk to|call (?:us|now)|schedule|request (?:a|your)|sign up|start (?:your|a|free|now)|download|"
                    r"buy now|order now|shop \w+(?: \w+){0,2}|view (?:products|the collection|collection)|"
                    r"browse (?:the |our )?(?:shop|store|collection|range)|"
                    r"try (?:it )?free|free trial|enquire|inquire|hire (?:us|me)|let'?s talk|"
                    r"join (?:us|now|free)|subscribe|donate|add to (?:cart|bag|basket)|buy it now|checkout)\b", re.I)
# shop buttons that are not <a>/<button> (Squarespace, Shopify, Woo themes use divs with role=button)
CART_CLASS = re.compile(r"add-?to-?(?:cart|bag|basket)|buy-?now|product-form__submit|single_add_to_cart", re.I)
# review widgets that load by script: the reviews are not in the page code, but the widget is
REVIEW_WIDGET_RE = re.compile(r"product-reviews|ProductReviews|reviewImg|judge\.me|jdgm-|yotpo|trustpilot|reviews\.io|"
                              r"stamped\.io|okendo|loox\.io|elfsight|reviewsonmywebsite|google-reviews|"
                              r"aggregateRating", re.I)
# a postal address or phone number in the visible text (US/UK/EU street lines, US/intl phone formats)
ADDRESS_TEXT_RE = re.compile(r"\b\d{1,6}[A-Za-z]?\s+(?:[A-Z][\w.'-]*\s+){0,4}(?:st|street|ave|avenue|blvd|boulevard|rd|road|"
                             r"dr|drive|ln|lane|way|ct|court|pl|place|pkwy|parkway|hwy|highway|sq|square)\b\.?", re.I)
PHONE_TEXT_RE = re.compile(r"(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b|\+\d{2}[\s\d]{8,14}\d")
PROOF_RE = re.compile(r"\b(?:testimonials?|what (?:our|my) (?:clients|customers) say|reviews?|rated \d|\d(?:\.\d)? ?(?:/ ?5|stars?)|"
                      r"case stud(?:y|ies)|trusted by|clients include)\b|★", re.I)


def _visible_contact(soup) -> str | None:
    """A street address or phone number written on the page (not in scripts): 'address' or 'phone', else None."""
    text = " ".join(t for t in soup.find_all(string=True)
                    if t.parent is not None and t.parent.name not in ("script", "style", "noscript", "template"))[:400_000]
    if ADDRESS_TEXT_RE.search(text):
        return "address"
    if PHONE_TEXT_RE.search(text):
        return "phone"
    return None


def _more_facts(soup, page_url: str, base: str, key: str, meta, links: list) -> dict:
    """Facts for the extended audit (technical, performance, on-page, schema, AEO, GEO, E-E-A-T).
    Runs before scripts are stripped. Cheap: one pass over tags already parsed."""
    from . import schema_rules as rules

    head = soup.head or soup
    # -- technical / head
    canonicals = [t for t in soup.find_all("link", href=True) if "canonical" in _rel(t)]
    canonical_in_body = any(t.find_parent("body") is not None for t in canonicals)
    # Text hidden from people but addressed to AI assistants: spam to Google, and a common sign of a hacked site.
    hidden_ai = 0
    for el in soup.find_all(style=HIDDEN_STYLE) + soup.find_all(attrs={"hidden": True}) + soup.find_all(attrs={"aria-hidden": "true"}):
        if AI_INSTRUCTION.search(el.get_text(" ", strip=True)[:5000]):
            hidden_ai += 1
    hidden_ai += sum(1 for c in soup.find_all(string=lambda t: type(t).__name__ == "Comment") if AI_INSTRUCTION.search(str(c)[:5000]))
    snippet = {}
    robots_content = ",".join(t.get("content") or "" for t in soup.find_all("meta")
                              if (t.get("name") or "").lower() in ("robots", "googlebot")).lower()
    if "nosnippet" in robots_content:
        snippet["nosnippet"] = True
    m = re.search(r"max-snippet\s*:\s*(-?\d+)", robots_content)
    if m and int(m.group(1)) >= 0:
        snippet["max_snippet"] = int(m.group(1))
    nosnip = soup.find_all(attrs={"data-nosnippet": True})
    if nosnip:
        snippet["data_nosnippet"] = len(nosnip)
        main = soup.find("main") or soup.find("article")
        if main is not None and (main.has_attr("data-nosnippet") or main.find_parent(attrs={"data-nosnippet": True})):
            snippet["main_hidden"] = True
    inline_js = " ".join((s.get_text() or "")[:50_000] for s in soup.find_all("script") if not s.get("src"))
    history_trap = bool(re.search(r"pushState", inline_js) and re.search(r"popstate", inline_js)
                        and re.search(r"location\s*\.\s*(href|replace|assign)|window\.location\s*=", inline_js))
    unnamed_buttons = sum(1 for b in soup.find_all("button")
                          if not b.get_text(strip=True) and not (b.get("aria-label") or b.get("title") or b.get("aria-labelledby"))
                          and not b.find("img", alt=True))
    robots = (meta("robots") or "").lower()
    viewport = meta("viewport") or ""
    hreflang = [(t.get("hreflang") or "").strip() for t in soup.find_all("link", href=True, hreflang=True)
                if "alternate" in _rel(t)]
    scripts = soup.find_all("script")
    ext_scripts = [s for s in scripts if s.get("src")]
    script_blob = " ".join([s.get("src") or "" for s in ext_scripts] + [(s.get_text() or "")[:20_000] for s in scripts
                                                                         if not s.get("src")])
    tracking = sorted({name for name, rx in TRACKERS if rx.search(script_blob)})
    blocking = [s for s in head.find_all("script", src=True)
                if not s.has_attr("async") and not s.has_attr("defer") and (s.get("type") or "").lower() != "module"]
    inline_js = sum(len(s.get_text() or "") for s in scripts
                    if not s.get("src") and (s.get("type") or "text/javascript").lower() in ("text/javascript", "module", ""))
    css = [t for t in soup.find_all("link", href=True) if "stylesheet" in _rel(t)]
    inline_css = sum(len(t.get_text() or "") for t in soup.find_all("style"))
    forms_insecure = sum(1 for f in soup.find_all("form", action=True)
                         if page_url.startswith("https://") and str(f["action"]).strip().lower().startswith("http://"))

    # -- links (anchors with no usable href are not in `links`)
    anchors = soup.find_all("a")
    nameless = [a for a in anchors if a.get("href") and not _accessible_name(a)]
    empty_links = len(nameless)
    # Icon links (an SVG or icon font, e.g. social media icons) are a small fix; a linked photo without alt is not.
    icon_class = re.compile(r"icon|svg|social", re.I)
    empty_icon_links = sum(1 for a in nameless if a.find(["svg", "i"]) or a.find(class_=icon_class)
                           or icon_class.search(" ".join(a.get("class") or [])))
    js_links = sum(1 for a in anchors if (a.get("href") or "").strip().lower().startswith("javascript:"))
    uncrawlable = _uncrawlable_links(soup)
    generic = sum(1 for l in links if l.anchor.strip().lower().rstrip(".…»› ") in GENERIC_ANCHORS)
    internal_nofollow = sum(1 for l in links if l.internal and l.nofollow)
    http_internal = sum(1 for l in links if l.internal and l.url.startswith("http://") and page_url.startswith("https://"))

    # -- images
    imgs = soup.find_all("img")
    srcs = [(i.get("src") or i.get("data-src") or "").strip() for i in imgs]
    # <img src=""> makes browsers request the page itself; an <img> with no src at all is a template a script fills
    empty_src = sum(1 for i in imgs if i.has_attr("src") and not str(i.get("src") or "").strip()
                    and not (i.get("data-src") or i.get("srcset") or i.get("data-srcset") or i.get("data-image")))
    not_lazy = sum(1 for i in imgs[3:] if (i.get("loading") or "").lower() != "lazy" and not i.get("data-src"))

    # -- headings
    heads = soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
    levels = [int(h.name[1]) for h in heads]
    skipped = any(b > a + 1 for a, b in zip(levels, levels[1:]))
    questions = [h for h in soup.find_all(["h2", "h3"]) if h.get_text(" ", strip=True).endswith("?")
                 or QUESTION_START.match(h.get_text(" ", strip=True))]
    answered = 0
    for h in questions:
        nxt = h.find_next(["p", "ul", "ol", "dl", "table"])
        if nxt is not None and 0 < len(nxt.get_text(" ", strip=True).split()) <= 60:
            answered += 1
    heading_text = " ".join(h.get_text(" ", strip=True) for h in heads)
    paras = [len(p.get_text(" ", strip=True).split()) for p in soup.find_all("p")]
    first_p = next((p.get_text(" ", strip=True) for p in soup.find_all("p") if len(p.get_text(strip=True)) > 40), "")

    # -- structured data (details beyond types)
    schema_missing, schema_optional, no_context, sameas, org_logo, dates, authors = [], [], False, False, False, {}, False
    self_review = False
    deprecated = bool(soup.find(attrs={"itemtype": re.compile("data-vocabulary.org", re.I)}))
    all_types: set[str] = set()
    for s in scripts:
        if (s.get("type") or "").strip().lower() != "application/ld+json":
            continue
        try:
            data = json.loads(s.string or s.get_text() or "")
        except ValueError:
            continue
        top = data if isinstance(data, list) else [data]
        if any(isinstance(d, dict) and "schema.org" not in str(d.get("@context", "")) for d in top):
            no_context = True
        if "data-vocabulary.org" in json.dumps(data):
            deprecated = True
        for node in rules.nodes(data):
            ts = set(rules.types_of(node))
            all_types |= ts
            for a in rules.analyze(node):
                if a["type"] in rules.NO_RICH_RESULT:  # no Google rich result any more: missing fields don't matter
                    continue
                if a["missing_required"]:
                    schema_missing.append([a["type"], a["missing_required"]])
                if a["missing_recommended"]:
                    schema_optional.append([a["type"], a["missing_recommended"]])
            if ts & rules.ENTITY_TYPES:
                self_review = self_review or rules.filled(node.get("aggregateRating")) or rules.filled(node.get("review"))
                sameas = sameas or rules.filled(node.get("sameAs"))
                org_logo = org_logo or rules.filled(node.get("logo")) or "Person" in ts
            for k in ("datePublished", "dateModified"):
                if isinstance(node.get(k), str):
                    dates.setdefault(k, node[k])
            if ts & rules.ARTICLE_TYPES and rules.filled(node.get("author")):
                authors = True
    # the same facts from microdata / RDFa entities (older themes), so they are not reported as missing
    for tag in _schema_elements(soup):
        ts = set(_tag_schema_types(tag))
        if ts & rules.ENTITY_TYPES:
            org_logo = org_logo or "Person" in ts or bool(tag.find(attrs={"itemprop": "logo"})
                                                         or tag.find(attrs={"property": "logo"}))
            sameas = sameas or bool(tag.find(attrs={"itemprop": "sameAs"}) or tag.find(attrs={"property": "sameAs"}))

    # -- dates and authors (E-E-A-T / freshness)
    for prop, k in (("article:published_time", "datePublished"), ("article:modified_time", "dateModified")):
        tag = soup.find("meta", attrs={"property": prop})
        if tag and tag.get("content"):
            dates.setdefault(k, tag["content"].strip())
    time_tag = soup.find("time")
    if time_tag is not None and (time_tag.get("datetime") or "").strip():
        dates.setdefault("visible", time_tag["datetime"].strip())
    author = (authors or bool(meta("author")) or bool(soup.find("a", rel=lambda r: r and "author" in r))
              or bool(soup.find(attrs={"itemprop": "author"})) or bool(soup.find(class_=AUTHOR_CLASS)))

    og_image = next((t.get("content") or "" for t in soup.find_all("meta")
                     if (t.get("property") or "").lower() == "og:image"), "")
    og_declared = [next((t.get("content") or "" for t in soup.find_all("meta")
                         if (t.get("property") or "").lower() == f"og:image:{k}"), "").strip() for k in ("width", "height")]

    # -- conversion and comparison-page signals (calls to action are counted in the page's own
    # content, not the menu, header or footer, where a "Contact" link sits on every page)
    root, _ = content._root(soup)
    html_el = soup.find("html")
    lang = str((html_el.get("lang") if html_el else "") or "").strip().lower()
    reading = None
    if lang.startswith("en") or not lang:  # Flesch-Kincaid is made for English
        texts = [p.get_text(" ", strip=True) for p in root.find_all("p")]
        reading = content.reading_grade([t for t in texts if len(t.split()) >= 8])

    def in_chrome(el) -> bool:
        return el.find_parent(["nav", "header", "footer"]) is not None
    ctas = sum(1 for el in root.find_all(["a", "button"])
               if not in_chrome(el) and (CTA_RE.search(el.get_text(" ", strip=True))
                                          or re.match(r"^\s*(tel|mailto):", el.get("href") or "", re.I)))
    # shop buttons built from divs (role=button or an add-to-cart class): one per page is enough
    ctas += 1 if any(not in_chrome(el) for el in soup.find_all(
        lambda t: t.name in ("div", "span", "input")
        and (CART_CLASS.search(" ".join(t.get("class") or [])) or (t.get("role") == "button"
             and CTA_RE.search(t.get_text(" ", strip=True) or t.get("value") or ""))))) else 0
    ctas += sum(1 for f in root.find_all("form") if not in_chrome(f)
                and not (f.get("role") == "search" or f.find("input", attrs={"type": "search"})))
    page_text = root.get_text(" ", strip=True)[:200_000]
    title_h1 = " ".join([soup.title.get_text(" ", strip=True) if soup.title else "",
                         *(h.get_text(" ", strip=True) for h in soup.find_all("h1"))])
    review_schema = bool(all_types & {"Review", "AggregateRating"})
    author_profile = (bool(soup.find("a", href=True, rel=lambda r: r and "author" in r))
                      or bool(soup.find("a", href=re.compile(r"/(author|authors|team|people)/", re.I))))
    return {
        "comparison_page": bool(COMPARISON_RE.search(title_h1)),
        "methodology": bool(METHOD_RE.search(heading_text)),
        "ctas": ctas,
        "social_proof": review_schema or bool(PROOF_RE.search(page_text)),
        # reviews that load by script (Squarespace product reviews, Judge.me, Trustpilot...): not in the page code
        "review_widget": bool(REVIEW_WIDGET_RE.search(str(soup)[:3_000_000])),
        "author_profile": author_profile,
        "title_count": len(head.find_all("title")),
        "desc_count": sum(1 for t in soup.find_all("meta") if (t.get("name") or "").lower() == "description"),
        "canonical_count": len(canonicals),
        "canonical_relative": bool(canonicals) and not str(canonicals[0]["href"]).strip().lower().startswith(("http://", "https://")),
        "meta_refresh": any((t.get("http-equiv") or "").lower() == "refresh" for t in soup.find_all("meta")),
        "meta_keywords": meta("keywords") is not None,
        "robots_nofollow": "nofollow" in robots or "none" in [x.strip() for x in robots.split(",")],
        "noai": any(x in robots for x in ("noai", "noimageai")),
        "charset": bool(soup.find("meta", charset=True)) or any(
            "charset" in (t.get("content") or "").lower() for t in soup.find_all("meta", attrs={"http-equiv": True})),
        "doctype": any(type(c).__name__ == "Doctype" for c in soup.contents),
        "plugins": len(soup.find_all(["object", "embed", "applet"])),
        "iframes": len(soup.find_all("iframe")),
        "viewport_no_zoom": "user-scalable=no" in viewport.replace(" ", "").lower()
                            or "user-scalable=0" in viewport.replace(" ", "").lower()
                            or bool(re.search(r"maximum-scale\s*=\s*1(?:\.0)?\b", viewport)),
        "viewport_fixed": bool(re.search(r"width\s*=\s*\d", viewport)),
        "hreflang_invalid": sorted({h for h in hreflang if h and not HREFLANG_RE.match(h)}),
        "hreflang_x_default": "x-default" in [h.lower() for h in hreflang],
        "favicon": any("icon" in _rel(t) for t in soup.find_all("link", href=True)),
        "scripts": len(ext_scripts), "blocking_scripts": len(blocking), "stylesheets": len(css),
        "inline_js_bytes": inline_js, "inline_css_bytes": inline_css, "insecure_forms": forms_insecure,
        "links_total": len(links), "empty_links": empty_links, "empty_icon_links": empty_icon_links,
        "js_links": js_links, "generic_anchors": generic,
        "uncrawlable_links": len(uncrawlable), "uncrawlable_examples": uncrawlable[:3],
        "internal_nofollow": internal_nofollow, "http_internal_links": http_internal,
        "images_no_size": sum(1 for i in imgs if not (i.has_attr("width") and i.has_attr("height"))),
        "images_not_lazy": not_lazy,
        "images_empty_src": empty_src,
        "images_long_alt": sum(1 for i in imgs if len((i.get("alt") or "")) > 125),
        "images_camera_names": sum(1 for s in srcs if s and CAMERA_NAME.search(s.split("?")[0])),
        "h1_lengths": [len(h.get_text(" ", strip=True)) for h in soup.find_all("h1")],
        "h2": len(soup.find_all("h2")),
        "heading_skip": skipped,
        "empty_headings": sum(1 for h in heads if not h.get_text(strip=True)),
        "questions": len(questions), "answered": answered,
        "faq_section": bool(FAQ_WORDS.search(heading_text)),
        "summary": bool(SUMMARY_WORDS.search(heading_text)) or bool(re.match(r"^[^.?!]{3,80}\b(?:is|are|means|refers to)\b", first_p, re.I)),
        "lists": len(soup.find_all(["ul", "ol"])), "ordered_lists": len(soup.find_all("ol")), "tables": len(soup.find_all("table")),
        "long_paragraphs": sum(1 for n in paras if n > 150),
        "blockquotes": len(soup.find_all("blockquote")),
        "external_links": sum(1 for l in links if not l.internal),
        "schema_missing": schema_missing[:10], "schema_optional": schema_optional[:10],
        "schema_no_context": no_context, "schema_deprecated": deprecated,
        "entity_sameas": sameas, "entity_logo": org_logo,
        "dates": dates, "author": author,
        "og_image_relative": bool(og_image) and not og_image.strip().lower().startswith(("http://", "https://", "//")),
        "twitter_card": any((t.get("name") or "").lower() == "twitter:card" for t in soup.find_all("meta")),
        "tel_or_mail": bool(soup.find("a", href=re.compile(r"^\s*(?:tel|mailto):", re.I))),
        "address": soup.find("address") is not None or bool(_visible_contact(soup)),
        "tracking": tracking,
        "canonical_in_body": canonical_in_body,
        "snippet": snippet, "history_trap": history_trap, "self_review": bool(self_review),
        "og_image_logo": bool(og_image) and bool(re.search(r"(^|[/_\-.])logo", og_image.lower().rsplit("/", 1)[-1])),
        "og_image_url": urljoin(page_url, og_image.strip())[:500] if og_image.strip() else None,
        "og_image_declared": [int(x) for x in og_declared] if all(x.isdigit() for x in og_declared) else None,
        "hidden_ai_text": hidden_ai,
        "reading": reading,
        "buttons": len(soup.find_all("button")), "unnamed_buttons": unnamed_buttons,
    }


NAV_SCRIPT = re.compile(r"(?:window\.|document\.|self\.|top\.)?location(?:\.href)?\s*=(?!=)|"
                        r"location\.(?:assign|replace)\s*\(|window\.open\s*\(", re.I)
LINK_TAGS = {"a", "link", "area", "base"}


VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
WP_ASSET = re.compile(r"/wp-content/(plugins|themes)/([a-z0-9_-]+)/[^?#]*\?(?:[^#]*&)?ver=([^&#]+)", re.I)


def _wordpress_facts(soup) -> dict | None:
    """WordPress core, plugin and theme versions as the public page shows them: the generator tag and the ?ver=
    numbers on plugin/theme files. A ?ver= equal to the core version is WordPress's default, not the plugin's."""
    gen = next((str(t.get("content") or "") for t in soup.find_all("meta") if (t.get("name") or "").lower() == "generator"
                and str(t.get("content") or "").lower().startswith("wordpress ")), "")
    core = gen.split()[1] if len(gen.split()) > 1 and VERSION_RE.match(gen.split()[1]) else None
    found: dict[str, dict[str, set]] = {"plugins": {}, "themes": {}}
    for t in soup.find_all(["script", "link"]):
        src = str(t.get("src") or t.get("href") or "")
        for kind, slug, ver in WP_ASSET.findall(src):
            found[kind.lower()].setdefault(slug.lower(), set()).add(ver)
    if not core and not any(found.values()):
        return None

    def one(vers: set) -> str | None:
        ok = sorted({v for v in vers if VERSION_RE.match(v) and v != core})
        return ok[-1] if len(ok) == 1 else None  # several different numbers: not trustworthy
    plugins = {s: v for s, vs in found["plugins"].items() if (v := one(vs))}
    themes = {s: v for s, vs in found["themes"].items() if (v := one(vs))}
    return {"core": core, "plugins": plugins, "themes": themes}


def _uncrawlable_links(soup) -> list[str]:
    """Navigation crawlers cannot follow (Google follows only <a href>): onclick that changes the page, and
    href / data-href on elements that are not links. A real <a href> with extra script is fine."""
    out = []

    def say(el) -> str:
        text = el.get_text(" ", strip=True)[:40] or el.get("aria-label") or el.name
        return f"<{el.name}> {text}"

    for el in soup.find_all(onclick=True):
        href = (el.get("href") or "").strip() if el.name == "a" else ""
        if href and not href.startswith(("#", "javascript:")):
            continue
        if NAV_SCRIPT.search(str(el.get("onclick") or "")):
            out.append(say(el))
    for el in soup.find_all(lambda t: t.name not in LINK_TAGS and (t.has_attr("href") or t.has_attr("data-href"))):
        if str(el.get("href") or el.get("data-href") or "").strip().startswith(("/", "http")):
            out.append(say(el))
    return out


def _accessible_name(a) -> bool:
    """Does this link have a name a screen reader can read: text (also <svg><title>), aria-label,
    aria-labelledby, title, or an image with alt text?"""
    if a.get_text(strip=True):
        return True
    if any((a.get(k) or "").strip() for k in ("aria-label", "aria-labelledby", "title")):
        return True
    if any((i.get("alt") or "").strip() for i in a.find_all("img")):
        return True
    return any((el.get("aria-label") or el.get("title") or "").strip() for el in a.find_all(True))


# Street addresses written the US/UK way: "732 North Santiago Street", "738 N. Santiago St.".
STREET_RE = re.compile(
    r"\b(\d{1,6})\s+((?:[A-Z][A-Za-z'’.-]*\s*){1,4}?)\s*(Street|St|Avenue|Ave|Boulevard|Blvd|Road|Rd|Drive|Dr|Lane|Ln|"
    r"Way|Court|Ct|Place|Pl|Parkway|Pkwy|Highway|Hwy|Terrace|Circle|Square|Plaza)\b\.?")
BUSINESS_SKIP = {"Event", "Person", "JobPosting", "Product", "Offer", "Review", "PostalAddress", "WebSite", "WebPage",
                 "BreadcrumbList", "ImageObject", "Article", "BlogPosting", "NewsArticle", "FAQPage", "ItemList"}
EMPTYISH = re.compile(r"^[\s,;|/·•\-–—]*$")
BUY_TEXT = re.compile(r"^\s*(?:add to (?:cart|bag|basket|trolley)|buy (?:it )?now|purchase)\s*$", re.I)
APPOINTMENT_ONLY = re.compile(r"\b(?:by\s+appointment(?:\s+only)?|appointments?\s+only|"
                              r"by\s+(?:private\s+)?consultation\s+only|consultation\s+only)\b", re.I)
CLAIM_RE = re.compile(
    r"(?i:\bthe only\b)[^.!?]{1,60}?\bin (?:[A-Z]|(?i:the (?:world|country|city|region|area|state|industry|business|market)\b))|"
    r"(?i:\bthe best\b)[^.!?]{1,60}?\bin (?:[A-Z]|(?i:the (?:world|country|city|region|area|state|industry|business|market)\b))|"
    r"(?i:\bthe finest\b|#\s?1\b|\bnumber one\b|\bno\.\s?1\b|\bworld'?s (?:best|finest|leading|greatest|first)\b|"
    r"\bunrivall?ed\b|\bunmatched\b|\bsecond to none\b)")
# "sourced from the finest mills", "made with the finest wool": praise of suppliers or materials, not a claim to be
# the best business. Skipped unless the sentence also says "the only".
SUPPLIER_RE = re.compile(r"(?i)\b(?:from|sourced|using|use|uses|made with|with|of)\s+(?:only\s+)?the finest\b|"
                         r"\bthe finest\s+(?:[a-z-]+\s+){0,2}(?:mills?|fabrics?|cloths?|materials?|ingredients?|"
                         r"suppliers?|wools?|leathers?|textiles?|silks?|cottons?|linens?|cashmeres?|yarns?|threads?)\b")
SELF_RE = re.compile(r"(?i:\b(?:we|we're|we’re|our|us|i|i'm|i’m)\b|\bknown (?:for|as)\b|\brecogni[sz]ed as\b)")
ALT_FILE = re.compile(r"^[^/\\]{1,120}\.(?:jpe?g|png|gif|webp|avif|heic|tiff?|bmp|svg)$", re.I)
ALT_CAMERA = re.compile(r"^(?:img|dsc|dscn|dcim|pxl|mvimg|photo|image|screenshot|untitled)[-_ ]?\d{2,}\w*$", re.I)
GTAG_SRC = re.compile(r"googletagmanager\.com/(?:gtag/js|gtm\.js)\?(?:[^\"'\s]*&)?id=([A-Za-z0-9_-]+)", re.I)
MENU_SKIP = re.compile(r"breadcrumb|social|pagination|pager|footer|share|language|lang-|skip", re.I)
TEXT_SKIP = ("script", "style", "noscript", "template", "svg", "title")


def _visible_strings(root):
    for s in root.find_all(string=True):
        if s.parent is not None and s.parent.name not in TEXT_SKIP and type(s).__name__ == "NavigableString":
            yield s


def _empty_values(node, owner: str, out: list[str], depth: int = 0) -> None:
    """Properties set to "" or to separators only (Squarespace writes "openingHours": ", , , , , , ")."""
    if depth > 4 or not isinstance(node, dict):
        return
    from . import schema_rules as rules
    ts = rules.types_of(node)
    owner = ts[0] if ts else owner
    for k, v in node.items():
        if k.startswith("@"):
            continue
        if isinstance(v, str) and EMPTYISH.match(v):
            name = f"{owner}.{k}"
            if name not in out and len(out) < 20:
                out.append(name)
        elif isinstance(v, dict):
            _empty_values(v, owner, out, depth + 1)
        elif isinstance(v, list):
            for item in v[:20]:
                _empty_values(item, owner, out, depth + 1)


def _street_text(address) -> str | None:
    if isinstance(address, list):
        address = address[0] if address else None
    if isinstance(address, dict):
        address = address.get("streetAddress")
    if not isinstance(address, str) or not address.strip():
        return None
    first = address.strip().splitlines()[0]
    m = STREET_RE.search(first)
    return m.group(0).strip() if m else first.split(",")[0].strip()[:120]


def _menu_labels(nav) -> list[str]:
    """Labels of a menu's top-level entries (a folder with a dropdown counts once)."""
    def in_item(el) -> bool:
        for p in el.parents:
            if p is nav:
                return False
            if p.name == "li":
                return True
        return False
    lists = [l for l in nav.find_all(["ul", "ol"]) if not in_item(l)]
    if lists:
        best = max(lists, key=lambda l: len(l.find_all("li", recursive=False)))
        items = best.find_all("li", recursive=False)
    else:
        el = nav
        while True:
            kids = [c for c in el.find_all(True, recursive=False) if c.name not in TEXT_SKIP]
            if len(kids) != 1:
                break
            el = kids[0]
        items = kids
    labels = []
    for it in items:
        first = next((s.strip() for s in _visible_strings(it) if s.strip()), "")
        if first:
            labels.append(first[:40])
    return labels


def _business_facts(soup) -> dict:
    """Facts for the business checks: name, address and phone in schema and on the page, empty schema values,
    Google tags, the header menu, buy buttons, 'by appointment only', claims and image alt text.
    Runs before scripts are stripped."""
    from . import schema_rules as rules

    body = soup.body or soup
    businesses, empty, names = [], [], []
    website_name = None
    for s in soup.find_all("script"):
        if (s.get("type") or "").strip().lower() != "application/ld+json":
            continue
        try:
            data = json.loads(s.string or s.get_text() or "")
        except ValueError:
            continue
        for node in rules.nodes(data):
            ts = set(rules.types_of(node))
            _empty_values(node, "Thing", empty)
            if "WebSite" in ts and isinstance(node.get("name"), str) and not website_name:
                website_name = node["name"].strip()
            business = bool(ts & (rules.ENTITY_TYPES - {"Person"})) or (
                bool(ts) and not ts & BUSINESS_SKIP and (node.get("address") or node.get("telephone")))
            if not business:
                continue
            for k in ("name", "legalName"):
                if isinstance(node.get(k), str) and node[k].strip() and node[k].strip() not in names:
                    names.append(node[k].strip())
            phone = node.get("telephone")
            name = next((node[k] for k in ("name", "legalName") if isinstance(node.get(k), str) and node[k].strip()), "")
            businesses.append({"type": sorted(ts)[0], "name": name.strip()[:100],
                               "street": _street_text(node.get("address")),
                               "phone": phone.strip()[:40] if isinstance(phone, str) and phone.strip() else None,
                               "same_as": [u for u in (node.get("sameAs") if isinstance(node.get("sameAs"), list)
                                                       else [node.get("sameAs")]) if isinstance(u, str)][:20]})
    og_site = next(((t.get("content") or "").strip() for t in soup.find_all("meta")
                    if (t.get("property") or "").lower() == "og:site_name"), None)

    # Addresses written on the page, and phone links.
    text_streets: list[dict] = []
    appointment = None
    buy = 0
    for s in _visible_strings(body):
        txt = str(s)
        if BUY_TEXT.match(txt):
            buy += 1
        if appointment is None:
            m = APPOINTMENT_ONLY.search(txt)
            if m:
                appointment = txt.strip()[:160]
        if any(c.isdigit() for c in txt):
            for m in STREET_RE.finditer(txt):
                where = "footer" if (s.find_parent("footer") or s.find_parent(class_=re.compile("footer", re.I))) else "page text"
                item = {"where": where, "street": m.group(0).strip()}
                if item not in text_streets and len(text_streets) < 8:
                    text_streets.append(item)
    buy += sum(1 for i in body.find_all("input") if (i.get("type") or "").lower() in ("submit", "button")
               and BUY_TEXT.match(i.get("value") or ""))
    tels = []
    for a in soup.find_all("a", href=re.compile(r"^\s*tel:", re.I)):
        digits = re.sub(r"\D", "", a["href"])
        if digits and digits not in tels and len(tels) < 5:
            tels.append(digits)

    # Separate Google tag scripts (gtag.js / gtm.js), each with its own id.
    tags: list[str] = []
    for s in soup.find_all("script"):
        blob = (s.get("src") or "") + " " + ("" if s.get("src") else (s.get_text() or "")[:20_000])
        ids = GTAG_SRC.findall(blob)
        if not ids and "googletagmanager.com/gtm.js" in blob:
            ids = re.findall(r"GTM-[A-Z0-9]{4,}", blob)[:1]
        for i in ids:
            if i not in tags:
                tags.append(i)

    # Top-level entries of the header menu (the biggest menu in the page header).
    navs = [n for n in soup.find_all("nav") if (n.find_parent("header") or n.find_parent(attrs={"role": "banner"}))]
    if not navs:
        navs = [n for n in soup.find_all("nav") if not n.find_parent("footer")][:1]
    menu: list[str] = []
    for n in navs:
        if MENU_SKIP.search(" ".join([*(n.get("class") or []), n.get("id") or "", n.get("aria-label") or ""])):
            continue
        labels = _menu_labels(n)
        if len(labels) > len(menu):
            menu = labels

    # Claims about the business ("we are the only ... in", "the finest") in paragraphs (footer included: the audit
    # reports a sentence repeated on many pages once), not in headings, menus or quoted testimonials.
    claims: list[str] = []
    for el in body.find_all(["p", "li"]):
        if el.find_parent(["nav", "header", "blockquote", "figcaption"]) or el.find(["p", "li"]):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", " ".join(el.get_text(" ").split())[:3000]):
            if (len(sentence) <= 300 and CLAIM_RE.search(sentence) and SELF_RE.search(sentence) and sentence not in claims
                    and not (SUPPLIER_RE.search(sentence) and not re.search(r"(?i)\bthe only\b", sentence))):
                claims.append(sentence)
        if len(claims) >= 5:
            break

    skip_link = any((a["href"] or "").strip().startswith("#") and len(a["href"].strip()) > 1 and re.search(
        r"skip|jump to|main content|to content", a.get_text(" ", strip=True) + " " + " ".join(a.get("class") or []), re.I)
        for a in body.find_all("a", href=True, limit=15))
    alts = [(i.get("alt") or "").strip() for i in soup.find_all("img")]
    alt_files = [a for a in alts if a and (ALT_FILE.match(a) or ALT_CAMERA.match(a))]
    return {
        "businesses": businesses[:6], "brand_names": names[:6], "website_name": website_name, "og_site_name": og_site,
        "schema_empty": empty, "streets": text_streets, "tels": tels,
        "google_tags": tags, "menu_items": len(menu), "menu_labels": menu[:15],
        "buy_buttons": buy, "appointment_only": appointment, "claims": claims[:5],
        "alt_filenames": len(alt_files), "alt_filename_examples": list(dict.fromkeys(alt_files))[:5],
        "skip_link": skip_link,
    }


# --------------------------------------------------------------------------- results

@dataclass
class PageResult:
    url: str
    status: int | None = None
    final_url: str | None = None
    redirect_chain: list[tuple[str, int]] = field(default_factory=list)
    content_type: str | None = None
    response_ms: int | None = None
    title: str | None = None
    meta_description: str | None = None
    meta_robots: str | None = None
    x_robots_tag: str | None = None
    h1s: list[str] = field(default_factory=list)
    canonical: str | None = None
    word_count: int | None = None
    links: list[Link] = field(default_factory=list)
    depth: int | None = None
    content_hash: str | None = None
    error: str | None = None
    facts: dict = field(default_factory=dict)

    @property
    def internal_links(self) -> list[Link]:
        return [l for l in self.links if l.internal]

    @property
    def external_links(self) -> list[Link]:
        return [l for l in self.links if not l.internal]


@dataclass
class CrawlResult:
    start_url: str
    pages: dict[str, PageResult]
    sitemap_urls: set[str]
    sitemaps_loaded: list[str]
    robots_status: str
    robots_txt: str | None
    robots_blocked: list[str]
    truncated: bool
    site_facts: dict = field(default_factory=dict)


GOOGLEBOT_HTML_LIMIT = 2_000_000  # Googlebot fetches only the first 2 MB of an HTML file (Search Central, Mar 2026)
CRITICAL_TAGS = {"title": (b"<title",), "canonical": (b'rel="canonical"', b"rel='canonical'", b"rel=canonical"),
                 "meta robots": (b'name="robots"', b"name='robots'", b"name=robots"),
                 "structured data": (b"application/ld+json",)}


def _late_tags(raw: bytes) -> list[str]:
    """Critical tags that start after the 2 MB Googlebot reads (or the page is larger and they come late)."""
    if len(raw) <= GOOGLEBOT_HTML_LIMIT:
        return []
    low = raw.lower()
    out = []
    for name, needles in CRITICAL_TAGS.items():
        pos = min((p for p in (low.find(n) for n in needles) if p >= 0), default=-1)
        if pos >= GOOGLEBOT_HTML_LIMIT:
            out.append(name)
    return out or ["(page over 2 MB)"]


# --------------------------------------------------------------------------- preview (Launch Mode)

class PreviewTransport(httpx.AsyncBaseTransport):
    """Sends requests for the site's future address to its preview instead.

    https://future.example/about is fetched from http://localhost:4321/about, and a redirect from the
    preview to its own address is rewritten back to the future address. Page bodies are left alone, so a
    link that hard-codes the preview address stays visible to the audit (it would break after launch).
    """

    def __init__(self, live_url: str, preview_url: str, inner: httpx.AsyncBaseTransport | None = None):
        live, prev = urlsplit(live_url), urlsplit(preview_url)
        self.live_host = (live.hostname or "").lower()
        self.live_scheme, self.live_netloc = live.scheme, live.netloc
        self.prev_scheme, self.prev_host, self.prev_port = prev.scheme, prev.hostname or "", prev.port
        self.prev_netloc = prev.netloc.lower()
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (request.url.host or "").lower() == self.live_host:
            url = request.url.copy_with(scheme=self.prev_scheme, host=self.prev_host, port=self.prev_port)
            headers = [(k, v) for k, v in request.headers.raw if k.lower() != b"host"]
            headers.insert(0, (b"Host", url.netloc))
            request = httpx.Request(request.method, url, headers=headers, stream=request.stream,
                                    extensions=request.extensions)
        response = await self.inner.handle_async_request(request)
        location = response.headers.get("location")
        if location:
            loc = urlsplit(location)
            if loc.netloc.lower() == self.prev_netloc:
                response.headers["location"] = urlunsplit((self.live_scheme, self.live_netloc, loc.path,
                                                           loc.query, loc.fragment))
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


# --------------------------------------------------------------------------- crawler

def _sections(urls) -> list[list[str]]:
    """Sitemap URLs grouped by first path segment and depth, each group sorted, groups in name order."""
    groups: dict[tuple[str, int], list[str]] = {}
    for u in urls:
        segs = [s for s in urlsplit(u).path.split("/") if s]
        groups.setdefault((segs[0] if segs else "", len(segs)), []).append(u)
    return [sorted(groups[k]) for k in sorted(groups)]


def _round_robin(sections: list[list[str]]):
    """One URL from each section in turn, so a page limit still samples every section."""
    for i in range(max((len(s) for s in sections), default=0)):
        for s in sections:
            if i < len(s):
                yield s[i]


def _same_page(a: str, b: str) -> bool:
    """Same host and path (the query string and a trailing slash aside)."""
    x, y = urlsplit(a), urlsplit(b)
    return (x.netloc.lower(), x.path.rstrip("/") or "/") == (y.netloc.lower(), y.path.rstrip("/") or "/")


def cookie_check(url: str, resp: httpx.Response) -> bool:
    """A redirect chain that leaves the page (another host or address) and comes back to the same page: the site
    checks for cookies (or a session) before showing a page to an unknown visitor. A plain http->https or slash
    redirect is not one."""
    if len(resp.history) < 2 or not _same_page(url, str(resp.url)):
        return False
    return any(not _same_page(url, str(r.url)) for r in resp.history[1:])  # [0] is the page itself


class Crawler:
    def __init__(self, base_url: str, *, max_pages: int = 500, concurrency: int = 4,
                 delay: float = 0.25, timeout: float = 20.0, respect_robots: bool = True,
                 transport: httpx.AsyncBaseTransport | None = None,
                 on_page: Callable[[int, int], None] | None = None, probe: bool = True,
                 preview_url: str | None = None):
        start = normalize_url(base_url)
        if not start:
            raise ValueError(f"Not an http(s) URL: {base_url!r}")
        # Launch Mode: the site is not on its domain yet. Every request for the future address is
        # served by the preview (a local build or staging copy), and pages are stored under the
        # future URLs. robots.txt is read but not obeyed: staging copies often block everything,
        # which is exactly what the launch checklist must report.
        self.preview_url = normalize_url(preview_url) if preview_url else None
        if preview_url and not self.preview_url:
            raise ValueError(f"Not an http(s) URL: {preview_url!r}")
        if self.preview_url:
            transport = PreviewTransport(start, self.preview_url, transport)
            respect_robots = False
        self.start = start
        self.key = site_key(start)
        self.max_pages = max_pages
        self.limit = max_pages  # lower during pass 1 when part of the budget is kept for sitemap samples
        self.concurrency = max(1, concurrency)
        self.delay = delay
        self.timeout = timeout
        self.respect_robots = respect_robots
        self.transport = transport
        self.on_page = on_page  # called as on_page(done, queued) after every fetch
        self.probe = probe  # site-level checks: soft 404, www/http variants
        self.home_headers: dict[str, str] = {}

        self.robots: RobotFileParser | None = None
        self.robots_status = "not checked"
        self.robots_txt: str | None = None
        self.robots_sitemaps: list[str] = []
        self.robots_blocked: list[str] = []
        self.robots_parsed: RobotFileParser | None = None

        self.pages: dict[str, PageResult] = {}
        self.redirects: dict[str, str] = {}
        self.cookie_checks: list[dict] = []  # the first page that sent a cookie-less visitor round a cookie check
        self.cookie_check_pages = 0          # pages read through that check
        self.retry_pause = 2.0 if delay else 0.0  # before asking again after a 5xx (none in tests: delay=0)
        self.gate: httpx.AsyncClient | None = None  # a client keeping the check's cookies, for this site only
        self.seen: set[str] = set()
        self.queued = 0
        self.truncated = False
        self.queue: asyncio.Queue[str] = asyncio.Queue()

    # -- public

    async def run(self) -> CrawlResult:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT}, follow_redirects=True,
            timeout=self.timeout, transport=self.transport, cookies=no_cookies(),
        ) as client:
            self.client = client
            await self._load_robots()
            site_facts = {"ai_bots": self._ai_bot_access(), "llms_txt": await self._llms_txt()}
            sitemap_urls, sitemaps_loaded = await self._load_sitemaps()
            lms = getattr(self, "sitemap_lastmods", [])
            if lms:
                site_facts["sitemap_lastmod"] = {"count": len(lms), "distinct": len(set(lms)), "latest": max(lms)}
            foreign = sorted(u for u in sitemap_urls if site_key(u) != self.key)
            site_facts["sitemap_other_hosts"] = {"count": len(foreign), "examples": foreign[:50]}

            # A sitemap bigger than the page limit: keep a tenth of the pages for a sample of every sitemap
            # section, so the audit can tell what the uncrawled part of the site is made of.
            sections = _sections(u for u in sitemap_urls if site_key(u) == self.key)
            if len(sitemap_urls) > self.max_pages:
                self.limit = self.max_pages - min(self.max_pages // 10, len(sections))
            workers = [asyncio.create_task(self._worker()) for _ in range(self.concurrency)]
            try:
                # Pass 1: follow links from the homepage.
                self._enqueue(self.start)
                await self.queue.join()
                # Pass 2: sitemap URLs that no link led to (orphan candidates), taking turns between sections.
                self.limit = self.max_pages
                for url in _round_robin(sections):
                    self._enqueue(url)
                for url in sorted(u for u in sitemap_urls if site_key(u) != self.key):
                    self._enqueue(url)
                await self.queue.join()
            finally:
                for w in workers:
                    w.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                if self.gate is not None:
                    await self.gate.aclose()
            if not self.preview_url:  # a preview's headers are the preview server's, not the live site's
                site_facts["home_headers"] = self.home_headers
            if self.cookie_checks:
                site_facts["cookie_check"] = {"pages": self.cookie_check_pages, "example": self.cookie_checks[0]}
            if self.preview_url:
                site_facts["preview"] = self.preview_url
            if self.probe:
                site_facts.update(await self._probes())

        self._compute_depths()
        return CrawlResult(
            start_url=self.start, pages=self.pages, sitemap_urls=sitemap_urls,
            sitemaps_loaded=sitemaps_loaded, robots_status=self.robots_status,
            robots_txt=self.robots_txt, robots_blocked=self.robots_blocked,
            truncated=self.truncated, site_facts=site_facts,
        )

    # -- robots + sitemaps

    async def _load_robots(self) -> None:
        url = urljoin(self.start, "/robots.txt")
        try:
            resp = await self.client.get(url)
        except httpx.HTTPError as exc:
            self.robots_status = f"unreachable ({type(exc).__name__})"
            return
        if resp.status_code != 200:
            self.robots_status = f"HTTP {resp.status_code} (treated as allow-all)"
            return
        self.robots_txt = resp.text
        parser = RobotFileParser()
        parser.parse(resp.text.splitlines())
        self.robots_status = "ok"
        self.robots_parsed = parser
        self.robots_sitemaps = [u for u in (normalize_url(s) for s in (parser.site_maps() or [])) if u]
        if self.respect_robots:
            self.robots = parser

    def _ai_bot_access(self) -> dict[str, dict]:
        """Can each AI crawler fetch the homepage under robots.txt? No robots.txt = allowed."""
        p = self.robots_parsed
        return {bot: {"kind": kind, "allowed": True if p is None else p.can_fetch(bot, self.start)}
                for bot, kind in AI_BOTS.items()}

    async def _llms_txt(self) -> dict:
        url = urljoin(self.start, "/llms.txt")
        try:
            resp = await self.client.get(url)
        except httpx.HTTPError as exc:
            return {"url": url, "present": False, "status": None, "error": type(exc).__name__}
        ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        # Many sites answer every path with an HTML page (soft 404); that is not an llms.txt.
        present = resp.status_code == 200 and ctype not in HTML_TYPES and bool(resp.text.strip())
        text = resp.text[:200_000] if present else ""
        return {"url": url, "present": present, "status": resp.status_code,
                "has_title": any(line.startswith("# ") for line in text.splitlines()),
                "links": text.count("](")}

    async def _probes(self) -> dict:
        """Soft 404 (a made-up URL must not return 200) and duplicate hosts (www / non-www, http / https)."""
        out: dict = {}
        probe_url = urljoin(self.start, "/scc-missing-page-check-7f3a9c")
        try:
            r = await self.client.get(probe_url)
            out["soft_404"] = {"url": probe_url, "status": r.status_code}
        except httpx.HTTPError as exc:
            out["soft_404"] = {"url": probe_url, "status": None, "error": type(exc).__name__}
        parts = urlsplit(self.start)
        host = parts.hostname or ""
        variants = []
        # In Launch Mode the www and http:// versions only exist once the real domain is set up.
        if not self.preview_url and not (host == "localhost" or host.replace(".", "").isdigit() or ":" in host):
            other = host[4:] if host.startswith("www.") else "www." + host
            netloc = other + (f":{parts.port}" if parts.port else "")
            variants.append(urlunsplit((parts.scheme, netloc, "/", "", "")))
        if parts.scheme == "https" and not self.preview_url:
            variants.append(urlunsplit(("http", parts.netloc, "/", "", "")))
        hosts = {}
        for v in variants:
            try:
                r = await self.client.get(v)
                hosts[v] = {"status": r.status_code, "final": normalize_url(str(r.url)), "redirected": bool(r.history)}
            except httpx.HTTPError as exc:
                hosts[v] = {"status": None, "error": type(exc).__name__}
        out["host_variants"] = hosts
        out["ai_fetch"] = await self._ai_fetch_test()
        wp = await self._wordpress_latest()
        if wp:
            out["wordpress"] = wp
        mail = await self._email_auth()
        if mail:
            out["email_auth"] = mail
        out["og_images"] = await self._og_images()
        return out

    async def _og_images(self, limit: int = 10, max_bytes: int = 512_000) -> list[dict]:
        """The share images (og:image) used by the crawled pages, most used first: does each load, is it an
        image, how big (file and pixels). Reads only the start of each file."""
        used = Counter(p.facts.get("og_image_url") for p in self.pages.values()
                       if p.status == 200 and p.facts.get("og_image_url"))
        out = []
        for url, n in used.most_common(limit):
            info: dict = {"url": url, "pages": n}
            try:
                async with self.client.stream("GET", url) as r:
                    info["status"] = r.status_code
                    info["type"] = r.headers.get("content-type", "").split(";")[0].strip().lower() or None
                    if r.headers.get("content-length", "").isdigit():
                        info["bytes"] = int(r.headers["content-length"])
                    head = b""
                    if r.status_code == 200:
                        async for chunk in r.aiter_bytes():
                            head += chunk
                            if image_size(head) or len(head) >= max_bytes:
                                break
                    size = image_size(head)
                    if size:
                        info["size"] = list(size)
            except httpx.HTTPError as exc:
                info.update(status=None, error=http_problem(exc))
            out.append(info)
        return out

    async def _dns(self, name: str, rtype: str) -> list[str] | None:
        """DNS records over HTTPS (Google Public DNS JSON API). None when the lookup itself failed."""
        try:
            r = await self.client.get("https://dns.google/resolve", params={"name": name, "type": rtype}, timeout=10,
                                      headers={"Accept": "application/dns-json"})
            data = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("Status") not in (0, 3):  # 0 = found, 3 = no such name
            return None
        want = {"MX": 15, "TXT": 16}[rtype]
        return [str(a.get("data") or "").strip('"').replace('" "', "") for a in data.get("Answer") or []
                if a.get("type") == want]

    async def _email_auth(self) -> dict | None:
        """Whether the site's domain can receive email (MX), and whether mail from it is protected against
        forgery and the spam folder (SPF, DMARC). Only for public domains, never for previews or local addresses."""
        from .sitewatch import registrable

        host = urlsplit(self.start).hostname or ""
        if self.preview_url or not host or host == "localhost" or host.replace(".", "").isdigit() or "." not in host:
            return None
        domain = registrable(host)
        mx = await self._dns(domain, "MX")
        if mx is None:
            return None
        txt = await self._dns(domain, "TXT") or []
        dmarc = await self._dns(f"_dmarc.{domain}", "TXT")
        return {"domain": domain, "mx": [m.split()[-1].rstrip(".") for m in mx][:5],
                "spf": [t for t in txt if t.lower().startswith("v=spf1")],
                "dmarc": [t for t in (dmarc or []) if t.lower().startswith("v=dmarc1")], "dmarc_lookup_ok": dmarc is not None}

    async def _wordpress_latest(self) -> dict | None:
        """For a WordPress site: the versions seen on its pages and the latest ones from WordPress.org (free, public
        API). Plugins WordPress.org does not list (premium ones) are left out."""
        core, plugins = None, {}
        for p in list(self.pages.values())[:50]:
            wp = (p.facts or {}).get("wp") or {}
            core = core or wp.get("core")
            for slug, ver in (wp.get("plugins") or {}).items():
                plugins.setdefault(slug, ver)
        if not core and not plugins:
            return None
        out: dict = {"core": {"installed": core, "latest": None}, "plugins": []}
        try:
            r = await self.client.get("https://api.wordpress.org/core/version-check/1.7/", timeout=15)
            if r.status_code == 200:
                out["core"]["latest"] = ((r.json().get("offers") or [{}])[0] or {}).get("version")
        except (httpx.HTTPError, ValueError):
            pass
        for slug, ver in sorted(plugins.items())[:25]:
            try:
                r = await self.client.get("https://api.wordpress.org/plugins/info/1.2/", timeout=15, params={
                    "action": "plugin_information", "request[slug]": slug, "request[fields][sections]": "0"})
                data = r.json() if r.status_code == 200 else {}
            except (httpx.HTTPError, ValueError):
                continue
            if isinstance(data, dict) and data.get("version") and not data.get("error"):
                out["plugins"].append({"slug": slug, "name": str(data.get("name") or slug)[:80], "installed": ver,
                                       "latest": str(data["version"])})
        return out

    async def _ai_fetch_test(self) -> dict:
        """Fetch the homepage as each AI search crawler would announce itself. robots.txt may allow a bot
        while a firewall or CDN rule still blocks it by user agent. (A 200 here cannot prove the real bot
        gets through, since some firewalls also check the bot's IP; a block here is a real block.)"""
        out = {}
        for bot in ("OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Claude-SearchBot", "GPTBot", "ClaudeBot"):
            ua = f"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; {bot}/1.0)"
            try:
                r = await self.client.get(self.start, headers={"User-Agent": ua})
                # Cloudflare and others answer some bots with a 200 "checking your browser" page.
                challenged = (r.headers.get("cf-mitigated", "").lower() == "challenge"
                              or (r.status_code == 200 and "challenge-platform" in r.text[:20000]))
                out[bot] = "challenge" if challenged else r.status_code
            except httpx.HTTPError as exc:
                out[bot] = type(exc).__name__
        return out

    async def _load_sitemaps(self) -> tuple[set[str], list[str]]:
        self.sitemap_lastmods: list[str] = []
        return await load_sitemaps(self.client, self.start, self.robots_sitemaps, self.sitemap_lastmods)

    # -- queue

    def _enqueue(self, url: str) -> None:
        if url in self.seen:
            return
        self.seen.add(url)
        if site_key(url) != self.key:
            return
        if urlsplit(url).path.lower().endswith(SKIP_EXTENSIONS):
            return
        if ACTION_QUERY.search(urlsplit(url).query) or ACTION_PATH.match(urlsplit(url).path):
            return  # a shop or login action ("?add-to-cart=627", Shopify's sign-in), not a page: never fetched
        if self.robots and not self.robots.can_fetch(USER_AGENT, url):
            self.robots_blocked.append(url)
            return
        if self.queued >= self.limit:
            self.truncated = True
            return
        self.queued += 1
        self.queue.put_nowait(url)

    async def _worker(self) -> None:
        while True:
            url = await self.queue.get()
            try:
                await self._fetch(url)
                if self.delay:
                    await asyncio.sleep(self.delay)
            except Exception as exc:  # never let one page kill the crawl
                self.pages[url] = PageResult(url=url, error=http_problem(exc))
            finally:
                self.queue.task_done()
                if self.on_page:
                    self.on_page(len(self.pages), self.queued)

    async def _fetch(self, url: str) -> None:
        t0 = time.perf_counter()
        gate = self.gate  # set once the site's cookie check has been passed (see below)
        try:
            resp = await (gate or self.client).get(url)
            if resp.status_code in (500, 502, 503, 504):
                # a busy moment on the server is common; only a page that fails twice is reported as broken
                await asyncio.sleep(self.retry_pause)
                resp = await (gate or self.client).get(url)
        except httpx.HTTPError as exc:
            self.pages[url] = PageResult(url=url, error=http_problem(exc))
            return
        passed = False
        if gate is not None:
            self.cookie_check_pages += 1
            # the check can come round again (an expired session): back on the same page, it is not a redirect
            passed = resp.status_code < 400 and cookie_check(url, resp)
        elif cookie_check(url, resp):
            # The site sends a visitor without cookies round a cookie check and back to the same page (a large publisher site:
            # /authorize, /transit, "?error=cookies_not_supported"). Search engines are usually let straight
            # through, so this is not the page's redirect. Pass the check once with cookies kept only for it, and
            # read the rest of this site the same way (else every page costs the whole round trip twice).
            checked = [str(r.url)[:200] for r in resp.history][:6]
            if self.gate is None:
                self.gate = httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True,
                                              timeout=self.timeout, transport=self.transport)
            try:
                again = await self.gate.get(url)
                if again.status_code < 400 and _same_page(url, str(again.url)):
                    resp, passed = again, True
                    self.cookie_check_pages += 1
                    if not self.cookie_checks:
                        self.cookie_checks.append({"url": url, "hops": checked})
            except httpx.HTTPError:
                pass
        page = PageResult(
            url=url,
            status=resp.status_code,
            final_url=url if passed else normalize_url(str(resp.url)),
            redirect_chain=[] if passed else [(str(r.url), r.status_code) for r in resp.history],
            content_type=resp.headers.get("content-type", "").split(";")[0].strip().lower() or None,
            response_ms=int((time.perf_counter() - t0) * 1000),
            x_robots_tag=resp.headers.get("x-robots-tag"),
        )
        self.pages[url] = page
        if url == self.start:
            self.home_headers = {k: resp.headers[k][:300] for k in HOME_HEADERS if k in resp.headers}

        if page.final_url and page.final_url != url:
            # Record the redirect; the destination is crawled as its own page.
            self.redirects[url] = page.final_url
            self._enqueue(page.final_url)
            return

        if resp.status_code == 200 and page.content_type in HTML_TYPES:
            body = resp.content[:MAX_BODY_BYTES]
            late = _late_tags(resp.content)
            page.content_hash = hashlib.sha256(body).hexdigest()
            parsed = parse_html(body.decode(resp.encoding or "utf-8", errors="replace"), url, self.key)
            page.title = parsed["title"]
            page.meta_description = parsed["meta_description"]
            page.meta_robots = parsed["meta_robots"]
            page.h1s = parsed["h1s"]
            page.canonical = parsed["canonical"]
            page.word_count = parsed["word_count"]
            page.links = parsed["links"]
            page.facts = parsed["facts"]
            page.facts["html_total_bytes"] = len(resp.content)
            if late:
                page.facts["late_tags"] = late
            for link in page.internal_links:
                self._enqueue(link.url)

    # -- depth

    def _compute_depths(self) -> None:
        """Click depth from the homepage over the link graph; redirects cost no extra click."""
        depth: dict[str, int] = {self.start: 0}
        frontier: deque[str] = deque([self.start])
        while frontier:
            url = frontier.popleft()
            d = depth[url]
            target = self.redirects.get(url)
            if target and target not in depth:
                depth[target] = d
                frontier.appendleft(target)
            page = self.pages.get(url)
            if not page:
                continue
            for link in page.internal_links:
                if link.url not in depth:
                    depth[link.url] = d + 1
                    frontier.append(link.url)
        for url, page in self.pages.items():
            page.depth = depth.get(url)


async def load_sitemaps(client: httpx.AsyncClient, start_url: str,
                        known: list[str] | None = None, lastmods: list[str] | None = None) -> tuple[set[str], list[str]]:
    """All page URLs in a site's XML sitemaps (follows sitemap indexes, handles .gz).

    Returns (page_urls, sitemap_urls_that_loaded). `known` = sitemaps listed in robots.txt.
    """
    candidates = known or [
        urljoin(start_url, p) for p in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")
    ]
    pending = deque(candidates)
    tried: set[str] = set()
    loaded: list[str] = []
    urls: set[str] = set()
    while pending and len(tried) < MAX_SITEMAPS:
        sm = pending.popleft()
        if sm in tried:
            continue
        tried.add(sm)
        try:
            resp = await client.get(sm)
        except httpx.HTTPError:
            continue
        if resp.status_code != 200:
            continue
        data = resp.content
        if data[:2] == b"\x1f\x8b":
            try:
                data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, MAX_SITEMAP_BYTES)
            except zlib.error:
                continue
        try:
            root = SafeET.fromstring(data)
        except Exception:  # malformed XML or a blocked DTD/entity trick
            continue
        kind = _local(root.tag)
        if kind == "sitemapindex":
            pending.extend(u for u in (normalize_url(l) for l in _child_locs(root, "sitemap")) if u)
            loaded.append(sm)
        elif kind == "urlset":
            urls.update(u for u in (normalize_url(l) for l in _child_locs(root, "url")) if u)
            if lastmods is not None and len(lastmods) < 50_000:
                lastmods.extend(_child_values(root, "url", "lastmod"))
            loaded.append(sm)
    return urls, loaded


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_values(root, entry_name: str, field_name: str) -> list[str]:
    out = []
    for entry in root:
        if _local(entry.tag) == entry_name:
            for child in entry:
                if _local(child.tag) == field_name and child.text:
                    out.append(child.text.strip()[:10])  # the date part
                    break
    return out


def _child_locs(root, entry_name: str) -> list[str]:
    """<loc> values of direct <url>/<sitemap> entries only (skips image:loc and friends)."""
    out = []
    for entry in root:
        if _local(entry.tag) != entry_name:
            continue
        for child in entry:
            if _local(child.tag) == "loc" and child.text:
                out.append(child.text.strip())
                break
    return out


def crawl(base_url: str, **kwargs) -> CrawlResult:
    return asyncio.run(Crawler(base_url, **kwargs).run())
