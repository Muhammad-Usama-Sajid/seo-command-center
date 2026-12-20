"""Rule fixes: the audit's mechanical problems fixed by fixed rules, with no Claude or other AI.

The owner's principle: what software can do professionally without AI, it does; AI is used only where
judgement is needed (writing a title, describing a photo, design, code it has never seen).

A rule only acts when it can prove the change is right:
- It edits literal text found in the site's own tracked source files (`git ls-files`), never build output and
  never a value computed by template code (`<html lang={lang}>` is left alone).
- Edits are surgical: the rest of the file stays byte for byte the same (line endings, indentation, quotes).
- Every edit is checked before it is kept:
  1. the problem is gone: the audit's own test (the crawler's page parser), run on the edited file;
  2. nothing else changed: title, description, headings, canonical, robots, every link, images, the text and the
     structured data are compared before and after; any difference the rule was not meant to make undoes it;
  3. it is stable: running the rule again changes nothing.
- Whatever a rule cannot do with certainty is left for Claude (when allowed) or the owner, with the reason.
After publishing, the Proof Trail (scc.verify) runs the same tests on the live pages (`live_checks`).

Facts come from the latest crawl only (language, redirect targets, live pages, sitemap); rules never guess.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from .crawler import EMPTYISH, normalize_url, parse_html, site_key

TEMPLATE_EXT = frozenset({".html", ".htm", ".xhtml", ".astro", ".php", ".njk", ".liquid", ".hbs", ".handlebars",
                          ".mustache", ".ejs", ".erb", ".jsx", ".tsx", ".vue", ".svelte", ".twig", ".jinja",
                          ".jinja2", ".j2", ".cshtml", ".razor"})
JSX_EXT = frozenset({".jsx", ".tsx"})
NO_DOCTYPE_EXT = frozenset({".jsx", ".tsx", ".vue", ".svelte", ".astro"})  # these frameworks write it themselves
MARKDOWN_EXT = frozenset({".md", ".mdx", ".markdown"})
SKIP_DIRS = {"node_modules", "vendor", "dist", "build", "out", ".next", ".nuxt", ".svelte-kit", "_site",
             "coverage", "test", "tests", "__tests__", "fixtures", "spec", "email", "emails", "mail", ".github"}
MAX_FILE_BYTES = 3_000_000
TEMPLATE_SYNTAX = re.compile(r"\{|<\?|<%|\$\{")
LANG_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
VIEWPORT = "width=device-width, initial-scale=1"
LIVE_PAGES_PER_FIX = 3
MAX_LIVE_CHECKS = 30


# --------------------------------------------------------------------------- HTML source scanning

@dataclass
class Tag:
    name: str
    start: int
    end: int
    raw: str
    attrs: dict


class _Scanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.found: list[tuple[str, tuple[int, int], str, list]] = []
        self.ends: list[tuple[str, tuple[int, int]]] = []

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, self.getpos(), self.get_starttag_text() or "", attrs))

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        self.ends.append((tag, self.getpos()))


@dataclass
class Scan:
    tags: list[Tag]
    ends: list[tuple[str, int]]

    def named(self, name: str) -> list[Tag]:
        return [t for t in self.tags if t.name == name]

    def end_of(self, name: str) -> list[int]:
        return [pos for n, pos in self.ends if n == name]


def scan(text: str) -> Scan:
    """Start tags with their exact place in the file. A tag whose recorded text does not match the file at that
    place (template code confused the parser) is dropped, so an edit can only ever hit what was really read."""
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    p = _Scanner()
    try:
        p.feed(text)
        p.close()
    except Exception:  # noqa: BLE001  (malformed template code: no rule touches this file)
        return Scan([], [])
    tags = []
    for name, (line, col), raw, attrs in p.found:
        if line - 1 >= len(starts):
            continue
        pos = starts[line - 1] + col
        written = raw[1:1 + len(name)]
        # <head> or <HEAD>, never a component like <Head> (JSX) that only looks like it
        if raw and text[pos:pos + len(raw)] == raw and written in (name, name.upper()):
            tags.append(Tag(name, pos, pos + len(raw), raw, {k: v for k, v in attrs}))
    ends = []
    for name, (line, col) in p.ends:
        if line - 1 < len(starts):
            pos = starts[line - 1] + col
            if text[pos:pos + len(name) + 2] in (f"</{name}", f"</{name.upper()}"):
                ends.append((name, pos))
    return Scan(tags, ends)


def _literal(raw: str, attr: str) -> tuple[str, int, int] | None:
    """A quoted, literal attribute value in a start tag: (value, start, end) inside raw. None when the attribute is
    missing, unquoted or computed by template code."""
    m = re.search(r"\s" + re.escape(attr) + r"""\s*=\s*(["'])(.*?)\1""", raw, re.I | re.S)
    if not m or TEMPLATE_SYNTAX.search(m.group(2)):
        return None
    return m.group(2), m.start(2), m.end(2)


def _nl(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _indent_at(text: str, pos: int) -> str:
    s = _line_start(text, pos)
    return re.match(r"[ \t]*", text[s:]).group(0)


def _void(text: str, ext: str) -> str:
    """How this file closes empty tags like <meta>: JSX needs '/>', HTML files follow their own habit."""
    if ext in JSX_EXT or ext in (".astro", ".vue", ".svelte") or re.search(r"<(?:meta|link)\b[^>]*/>", text):
        return " />"
    return ">"


def _apply(text: str, edits: list[tuple[int, int, str]]) -> str:
    for start, end, new in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _only_head(sc: Scan) -> Tag | None:
    heads = sc.named("head")
    return heads[0] if len(heads) == 1 else None


def _insert_after(text: str, tag: Tag, snippet: str, *, child: bool) -> str:
    """Put snippet right after tag: on its own line when the tag ends its line (indented like the next line for a
    parent tag, like the tag itself for a sibling), inline when the file is minified."""
    nl = _nl(text)
    line_end = text.find("\n", tag.end)
    rest = text[tag.end:line_end if line_end >= 0 else len(text)]
    if rest.strip():
        return text[:tag.end] + snippet + text[tag.end:]
    if child:
        nxt = re.search(r"\n([ \t]*)\S", text[tag.end:])
        indent = nxt.group(1) if nxt else _indent_at(text, tag.start) + "  "
        if nxt and text[tag.end + nxt.end() - 1:].startswith("</head"):
            indent = _indent_at(text, tag.start) + "  "
    else:
        indent = _indent_at(text, tag.start)
    return text[:tag.end] + nl + indent + snippet + text[tag.end:]


def _insert_before_head_end(text: str, sc: Scan, snippet: str) -> str | None:
    ends = sc.end_of("head")
    if len(ends) != 1:
        return None
    pos = ends[0]
    s = _line_start(text, pos)
    if text[s:pos].strip() == "":  # </head> starts its line
        prev = text.rfind("\n", 0, max(0, s - 1))
        prev_line = text[prev + 1:s]
        indent = re.match(r"[ \t]*", prev_line).group(0) if prev_line.strip() else text[s:pos] + "  "
        return text[:s] + indent + snippet + _nl(text) + text[s:]
    return text[:pos] + snippet + text[pos:]


def _outside_markup(text: str) -> list[tuple[int, int]]:
    """Script/style blocks and comments: text inside them is never edited by text rules."""
    return [m.span() for m in re.finditer(r"<(script|style)\b.*?</\1\s*>|<!--.*?-->", text, re.I | re.S)]


def _in_tag(text: str, pos: int) -> bool:
    return text.rfind("<", 0, pos) > text.rfind(">", 0, pos)


# --------------------------------------------------------------------------- facts from the crawl

@dataclass
class Ctx:
    origin: str
    key: str
    https: bool
    year: int = field(default_factory=lambda: date.today().year)
    lang: str | None = None
    lang_note: str = ""
    redirects: dict = field(default_factory=dict)   # url that redirects -> its final live url
    broken: dict = field(default_factory=dict)      # broken url -> the one live page it clearly meant
    broken_why: dict = field(default_factory=dict)
    live: dict = field(default_factory=dict)        # live html url -> title
    sitemap: str | None = None
    http_redirects: bool = True
    old_year: int | None = None


def _origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


STOPWORDS = {
    "en": "the and of to in is for with on that this you your are we our from by at as be or an it can how what".split(),
    "de": "der die das und ist nicht mit für auf den ein eine zu von wir sie ihr unsere im dem des auch wie bei".split(),
    "fr": "le la les et est des pour une dans un du sur pas vous nous avec au qui votre nos sont ce cette".split(),
    "es": "el los las y es para con por una un del que su nuestros más al como sus este esta nuestro".split(),
    "it": "il lo gli e è per con una un del che di della sono non nostro nostra alla dei delle come".split(),
    "nl": "het een en is van voor met op niet wij jouw uw onze dat zijn te bij ook hoe wat".split(),
    "pt": "o os as e é para com uma um do da que não nosso em por são dos das seu sua como".split(),
}


def detect_language(text: str) -> tuple[str | None, int]:
    """Language from common little words, only when the evidence is clear (12+ hits, twice the runner-up)."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    sets = {k: set(v) for k, v in STOPWORDS.items()}
    score = Counter({k: sum(1 for w in words if w in s) for k, s in sets.items()})
    (top, n), *rest = score.most_common() or [(None, 0)]
    second = rest[0][1] if rest else 0
    return (top, n) if top and n >= 12 and n >= 2 * second else (None, n)


def context(conn: sqlite3.Connection, site) -> Ctx:
    from .checks import latest_crawl

    base = site["base_url"]
    ctx = Ctx(origin=_origin(base), key=site_key(base), https=base.startswith("https://"))
    crawl = latest_crawl(conn, site["id"])
    if crawl is None:
        ctx.lang_note = "the site has not been crawled yet"
        return ctx
    rows = conn.execute(
        """SELECT p.url, s.status_code, s.final_url, s.title, s.meta_description, s.h1, s.content_type, s.error, s.facts
           FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""", (crawl["id"],)).fetchall()
    by_url = {r["url"]: r for r in rows}
    home = by_url.get(normalize_url(base) or base)
    if home is not None and home["final_url"]:
        ctx.origin = _origin(home["final_url"])
        ctx.https = home["final_url"].startswith("https://")
    for r in rows:
        if (r["status_code"] == 200 and not r["error"] and (r["final_url"] or r["url"]) == r["url"]
                and (r["content_type"] or "").startswith(("text/html", "application/xhtml"))):
            ctx.live[r["url"]] = r["title"] or ""
    for r in rows:
        final = r["final_url"]
        if final and final != r["url"] and final in ctx.live:
            ctx.redirects[r["url"]] = final
    live = sorted(ctx.live)
    for r in rows:
        if r["status_code"] in (404, 410) and not urlsplit(r["url"]).query:
            hit = closest_live(r["url"], live)
            if hit:
                ctx.broken[r["url"]], ctx.broken_why[r["url"]] = hit
    facts = [json.loads(r["facts"] or "{}") for r in rows if r["url"] in ctx.live]
    langs = Counter(str(f["lang"]).strip() for f in facts if f.get("lang") and LANG_RE.match(str(f["lang"]).strip()))
    if langs:
        ctx.lang = langs.most_common(1)[0][0]
        ctx.lang_note = f"used by {langs[ctx.lang]} other page(s) of the site"
    else:
        sample = " ".join(" ".join(filter(None, (r["title"], r["meta_description"], r["h1"]))) for r in rows
                          if r["url"] in ctx.live)
        lang, hits = detect_language(sample)
        if lang:
            ctx.lang = lang
            ctx.lang_note = f"detected from the site's own titles and headings ({hits} common {lang} words)"
        else:
            ctx.lang_note = "no page declares a language and the text is too short to tell it for certain"
    try:
        maps = json.loads(crawl["sitemaps"] or "[]")
    except ValueError:
        maps = []
    ctx.sitemap = next((u for u in maps if isinstance(u, str) and site_key(u) == ctx.key), None)
    ctx.http_redirects = not conn.execute(
        "SELECT 1 FROM issues WHERE site_id = ? AND code = 'http_not_redirected' AND resolved_at IS NULL",
        (site["id"],)).fetchone()
    if home is not None:
        ctx.old_year = json.loads(home["facts"] or "{}").get("copyright_year")
    return ctx


def _path_key(path: str) -> str:
    v = re.sub(r"/{2,}", "/", path.lower())
    v = re.sub(r"(?:/index)?\.(?:html?|php|aspx?)$", "", v)
    v = re.sub(r"/index$", "", v)
    return v.rstrip("/.,;:)]'\"") or "/"


def closest_live(url: str, live: list[str]) -> tuple[str, str] | None:
    """The one live page a broken address clearly meant, or None. Only two kinds of evidence count: the same
    address apart from capitals, a trailing slash or a .html ending; or a page with the same (long) name that is
    unique on the site. Anything less certain is left to a person."""
    key = _path_key(urlsplit(url).path)
    same = [u for u in live if u != url and _path_key(urlsplit(u).path) == key]
    if len(same) == 1:
        return same[0], "the same address apart from capitals or its ending"
    slug = key.rsplit("/", 1)[-1]
    if len(slug) >= 6 and not same:
        named = [u for u in live if _path_key(urlsplit(u).path).rsplit("/", 1)[-1] == slug]
        if len(named) == 1:
            return named[0], "the only page with the same name (moved to another section)"
    return None


# --------------------------------------------------------------------------- proof: the audit's own tests

def _f(pg: dict, key: str):
    return (pg.get("facts") or {}).get(key)


def _links_to(pg: dict, urls) -> list[str]:
    want = set(urls)
    return [lk.url for lk in pg.get("links") or [] if lk.url in want]


# code -> test on a parsed page (crawler.parse_html): (fixed?, what was found). Shared by the checks made before
# approval and the live checks after publishing; also used for Claude's fixes.
PAGE_TESTS: dict[str, Callable[[dict, dict], tuple[bool, str]]] = {
    "missing_lang": lambda pg, d: (bool(_f(pg, "lang")), f"lang={_f(pg, 'lang')!r}"),
    "a11y_page_language": lambda pg, d: (bool(_f(pg, "lang")), f"lang={_f(pg, 'lang')!r}"),
    "missing_viewport": lambda pg, d: (bool(_f(pg, "viewport")), "viewport tag" if _f(pg, "viewport") else "no viewport tag"),
    "viewport_blocks_zoom": lambda pg, d: (not _f(pg, "viewport_no_zoom"), "zoom allowed" if not _f(pg, "viewport_no_zoom") else "zoom still blocked"),
    "viewport_fixed_width": lambda pg, d: (not _f(pg, "viewport_fixed"), "device width" if not _f(pg, "viewport_fixed") else "fixed width"),
    "missing_charset": lambda pg, d: (bool(_f(pg, "charset")), "charset declared" if _f(pg, "charset") else "no charset"),
    "missing_doctype": lambda pg, d: (bool(_f(pg, "doctype")), "doctype" if _f(pg, "doctype") else "no doctype"),
    "twitter_card_missing": lambda pg, d: (bool(_f(pg, "twitter_card")), "twitter:card" if _f(pg, "twitter_card") else "no twitter:card"),
    "meta_keywords": lambda pg, d: (not _f(pg, "meta_keywords"), "removed" if not _f(pg, "meta_keywords") else "still there"),
    "canonical_relative": lambda pg, d: (not _f(pg, "canonical_relative"), str(pg.get("canonical"))),
    "og_image_relative": lambda pg, d: (not _f(pg, "og_image_relative"), "absolute" if not _f(pg, "og_image_relative") else "relative"),
    "schema_no_context": lambda pg, d: (not _f(pg, "schema_no_context"), "@context set" if not _f(pg, "schema_no_context") else "no @context"),
    "schema_empty_values": lambda pg, d: (not _f(pg, "schema_empty"), ", ".join(_f(pg, "schema_empty") or []) or "no empty fields"),
    "outdated_copyright": lambda pg, d: ((_f(pg, "copyright_year") or 9999) >= date.today().year - 1,
                                         f"copyright {_f(pg, 'copyright_year')}"),
    "http_internal_links": lambda pg, d: (not _f(pg, "http_internal_links"), f"{_f(pg, 'http_internal_links') or 0} http:// links"),
    "internal_nofollow": lambda pg, d: (not _f(pg, "internal_nofollow"), f"{_f(pg, 'internal_nofollow') or 0} nofollow links"),
    "link_to_redirect": lambda pg, d: (not _links_to(pg, d.get("avoid") or []),
                                       "; ".join(_links_to(pg, d.get("avoid") or [])[:3]) or "no links through redirects"),
    "broken_internal_link": lambda pg, d: (not _links_to(pg, d.get("avoid") or []),
                                           "; ".join(_links_to(pg, d.get("avoid") or [])[:3]) or "no links to the broken page"),
    "canonical_missing": lambda pg, d: (bool(pg.get("canonical")) and (not d.get("expect") or pg["canonical"] == d["expect"]),
                                        str(pg.get("canonical") or "no canonical")),
    # fixes Claude makes are checked the same way
    "missing_title": lambda pg, d: (bool((pg.get("title") or "").strip()), str(pg.get("title") or "no title")),
    "title_too_long": lambda pg, d: (0 < len((pg.get("title") or "").strip()) <= 60, f"{len(pg.get('title') or '')} characters"),
    "title_too_short": lambda pg, d: (len((pg.get("title") or "").strip()) >= 10, f"{len(pg.get('title') or '')} characters"),
    "title_under_30": lambda pg, d: (len((pg.get("title") or "").strip()) >= 30, f"{len(pg.get('title') or '')} characters"),
    "missing_meta_description": lambda pg, d: (bool((pg.get("meta_description") or "").strip()), "description" if pg.get("meta_description") else "no description"),
    "meta_description_too_long": lambda pg, d: (len((pg.get("meta_description") or "").strip()) <= 160, f"{len(pg.get('meta_description') or '')} characters"),
    "meta_description_too_short": lambda pg, d: (len((pg.get("meta_description") or "").strip()) >= 50, f"{len(pg.get('meta_description') or '')} characters"),
    "missing_h1": lambda pg, d: (bool(pg.get("h1s")), f"{len(pg.get('h1s') or [])} H1"),
    "multiple_h1": lambda pg, d: (len(pg.get("h1s") or []) <= 1, f"{len(pg.get('h1s') or [])} H1"),
    "images_missing_alt": lambda pg, d: (not _f(pg, "images_missing_alt"), f"{_f(pg, 'images_missing_alt') or 0} images without alt"),
    "a11y_image_alt": lambda pg, d: (not _f(pg, "images_missing_alt"), f"{_f(pg, 'images_missing_alt') or 0} images without alt"),
    "alt_is_filename": lambda pg, d: (not _f(pg, "alt_filenames"), f"{_f(pg, 'alt_filenames') or 0} file-name alts"),
    "empty_links": lambda pg, d: (not _f(pg, "empty_links"), f"{_f(pg, 'empty_links') or 0} empty links"),
    "missing_open_graph": lambda pg, d: (all((_f(pg, "og") or {}).get(k) for k in ("og:title", "og:description", "og:image")),
                                         ", ".join(k for k, v in (_f(pg, "og") or {}).items() if v) or "no Open Graph"),
}


def page_test(code: str, pg: dict, data: dict | None = None) -> tuple[bool, str] | None:
    t = PAGE_TESTS.get(code)
    return t(pg, data or {}) if t else None


def _fingerprint(pg: dict) -> dict:
    """Everything a visitor or Google sees that a rule must not change by accident."""
    f = pg["facts"]
    keep = ("lang", "viewport", "viewport_no_zoom", "viewport_fixed", "charset", "doctype", "twitter_card",
            "meta_keywords", "canonical_relative", "og_image_relative", "schema_no_context", "schema_types",
            "schema_empty", "schema_missing", "schema_optional", "jsonld_errors", "jsonld_blocks", "images",
            "images_missing_alt", "copyright_year", "main_hash", "http_internal_links", "internal_nofollow",
            "desc_count", "title_count", "canonical_count", "favicon", "og", "hreflang", "meta_refresh", "noai",
            "robots_nofollow", "scripts", "stylesheets", "iframes", "ctas", "tel_or_mail")
    out = {k: json.dumps(f.get(k), sort_keys=True, default=str) for k in keep}
    out.update(title=pg["title"], meta_description=pg["meta_description"], meta_robots=pg["meta_robots"],
               h1s=json.dumps(pg["h1s"]), canonical=pg["canonical"], words=pg["word_count"],
               links=json.dumps([(lk.url, lk.anchor, lk.nofollow) for lk in pg["links"]]))
    return out


_PARSED: dict[tuple[str, str], tuple[dict, dict]] = {}


def _parse(text: str, url: str, key: str) -> tuple[dict, dict]:
    k = (hashlib.sha1(text.encode("utf-8", "replace")).hexdigest(), url)
    if k not in _PARSED:
        if len(_PARSED) > 2000:
            _PARSED.clear()
        pg = parse_html(text, url, key)
        _PARSED[k] = (pg, _fingerprint(pg))
    return _PARSED[k]


# --------------------------------------------------------------------------- the file rules

@dataclass
class SrcFile:
    rel: str
    ext: str
    url: str | None = None   # the crawled page this static file is; None for layouts and templates


def _e_lang(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    if not ctx.lang:
        return None
    edits = []
    for t in scan(text).named("html"):
        if "lang" in t.attrs or "xml:lang" in t.attrs or TEMPLATE_SYNTAX.search(t.raw[5:]):
            continue
        edits.append((t.start + 5, t.start + 5, f' lang="{ctx.lang}"'))
    return _apply(text, edits) if edits else None


def _e_viewport_add(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    sc = scan(text)
    if any((t.attrs.get("name") or "").lower() == "viewport" for t in sc.named("meta")):
        return None
    head = _only_head(sc)
    if head is None:
        return None
    charset = [t for t in sc.named("meta") if "charset" in t.attrs and t.start > head.start]
    snippet = f'<meta name="viewport" content="{VIEWPORT}"{_void(text, f.ext)}'
    if charset:
        return _insert_after(text, charset[0], snippet, child=False)
    return _insert_after(text, head, snippet, child=True)


def _fixed_viewport(content: str) -> str:
    """Keep what is harmless (initial-scale, viewport-fit ...); drop what blocks zooming; device width."""
    parts = [p.strip() for p in re.split(r"[,;]", content) if p.strip()]
    out = []
    for p in parts:
        k, _, v = p.partition("=")
        k, v = k.strip().lower(), v.strip()
        if k == "user-scalable" or (k == "maximum-scale" and _num(v) < 2):
            continue
        if k == "width":
            p = "width=device-width"
        out.append(p)
    if not any(p.lower().startswith("width") for p in out):
        out.insert(0, "width=device-width")
    if not any(p.lower().startswith("initial-scale") for p in out):
        out.insert(1, "initial-scale=1")
    return ", ".join(out)


def _num(v: str) -> float:
    try:
        return float(v)
    except ValueError:
        return 0.0


def _e_viewport_fix(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    edits = []
    for t in scan(text).named("meta"):
        if (t.attrs.get("name") or "").lower() != "viewport":
            continue
        lit = _literal(t.raw, "content")
        if not lit:
            continue
        value, a, b = lit
        new = _fixed_viewport(value)
        if new != value:
            edits.append((t.start + a, t.start + b, new))
    return _apply(text, edits) if edits else None


def _e_charset(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    sc = scan(text)
    metas = sc.named("meta")
    if any("charset" in t.attrs or (t.attrs.get("http-equiv") or "").lower() == "content-type" for t in metas):
        return None
    head = _only_head(sc)
    return _insert_after(text, head, f'<meta charset="utf-8"{_void(text, f.ext)}', child=True) if head else None


def _e_doctype(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    if f.ext in NO_DOCTYPE_EXT or re.search(r"<!doctype", text, re.I):
        return None
    tags = scan(text).named("html")
    if len(tags) != 1:
        return None
    t = tags[0]
    at_line_start = text[_line_start(text, t.start):t.start].strip() == ""
    return text[:t.start] + "<!DOCTYPE html>" + (_nl(text) if at_line_start else "") + text[t.start:]


def _e_twitter(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    sc = scan(text)
    metas = sc.named("meta")
    if any((t.attrs.get("name") or "").lower() == "twitter:card" for t in metas):
        return None
    head = _only_head(sc)
    if head is None:
        return None
    og = [t for t in metas if (t.attrs.get("property") or "").lower().startswith("og:") and t.start > head.start]
    big = any((t.attrs.get("property") or "").lower() == "og:image" for t in og)
    snippet = f'<meta name="twitter:card" content="{"summary_large_image" if big else "summary"}"{_void(text, f.ext)}'
    if og:
        return _insert_after(text, og[-1], snippet, child=False)
    return _insert_before_head_end(text, sc, snippet)


def _e_meta_keywords(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    edits = []
    for t in scan(text).named("meta"):
        if (t.attrs.get("name") or "").lower() != "keywords":
            continue
        s = _line_start(text, t.start)
        e = text.find("\n", t.end)
        e = len(text) if e < 0 else e + 1
        if (text[s:t.start] + text[t.end:e]).strip() == "":
            edits.append((s, e, ""))
        else:
            edits.append((t.start, t.end, ""))
    return _apply(text, edits) if edits else None


def _absolute_value(text: str, ctx: Ctx, tag: str, match: Callable[[Tag], bool], attr: str) -> str | None:
    edits = []
    for t in scan(text).named(tag):
        if not match(t):
            continue
        lit = _literal(t.raw, attr)
        if not lit:
            continue
        value, a, b = lit
        v = value.strip()
        if v.startswith("/") and not v.startswith("//"):
            edits.append((t.start + a, t.start + b, ctx.origin + v))
    return _apply(text, edits) if edits else None


def _e_canonical_abs(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    return _absolute_value(text, ctx, "link", lambda t: "canonical" in (t.attrs.get("rel") or "").lower().split(), "href")


def _e_og_abs(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    return _absolute_value(text, ctx, "meta", lambda t: (t.attrs.get("property") or "").lower() == "og:image", "content")


LD_BLOCK = re.compile(r"(<script\b[^>]*\btype\s*=\s*[\"']application/ld\+json[\"'][^>]*>)(.*?)(</script\s*>)", re.I | re.S)


def _ld_rewrite(text: str, f: SrcFile, change: Callable[[object], object]) -> str | None:
    if f.ext in JSX_EXT or f.ext in (".vue", ".svelte"):
        return None
    edits = []
    for m in LD_BLOCK.finditer(text):
        body = m.group(2)
        if not body.strip() or re.search(r"\{\{|\{%|<\?|<%|\$\{", body):
            continue
        try:
            data = json.loads(body)
        except ValueError:
            continue
        new = change(json.loads(body))
        if new == data:
            continue
        if "\n" in body.strip():
            indent = re.match(r"\s*?\n?([ \t]*)", body).group(1)
            dumped = json.dumps(new, ensure_ascii=False, indent=2).replace("</", "<\\/")
            lead = body[:len(body) - len(body.lstrip())]
            trail = body[len(body.rstrip()):]
            out = lead + dumped.replace("\n", _nl(text) + indent) + trail
        else:
            out = body[:len(body) - len(body.lstrip())] + json.dumps(new, ensure_ascii=False).replace("</", "<\\/") \
                  + body[len(body.rstrip()):]
        edits.append((m.start(2), m.end(2), out))
    return _apply(text, edits) if edits else None


def _with_context(data):
    if isinstance(data, dict) and "@context" not in data:
        return {"@context": "https://schema.org", **data}
    if isinstance(data, list):
        return [_with_context(x) for x in data]
    return data


def _without_empty(node, depth: int = 0):
    if depth > 8:
        return node
    if isinstance(node, dict):
        return {k: _without_empty(v, depth + 1) for k, v in node.items()
                if k.startswith("@") or not (isinstance(v, str) and EMPTYISH.match(v))}
    if isinstance(node, list):
        return [_without_empty(x, depth + 1) for x in node if not (isinstance(x, str) and EMPTYISH.match(x))]
    return node


def _e_schema_context(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    return _ld_rewrite(text, f, _with_context)


def _e_schema_empty(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    return _ld_rewrite(text, f, _without_empty)


COPYRIGHT = re.compile(r"(©|&copy;|&#169;|&#xa9;|\(c\)|copyright)((?:\s|&nbsp;)*)(?:(\d{4})(\s*(?:-|–|—|&ndash;|&mdash;)\s*))?"
                       r"(\d{4})\b", re.I)


def _e_copyright(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    if not ctx.old_year:
        return None
    blocked = _outside_markup(text)
    edits = []
    for m in COPYRIGHT.finditer(text):
        end_year = int(m.group(5))
        if end_year != ctx.old_year or end_year >= ctx.year - 1:
            continue
        if any(a <= m.start() < b for a, b in blocked) or _in_tag(text, m.start()):
            continue
        if m.group(3):  # "2015-2021" -> "2015-2026"
            edits.append((m.start(5), m.end(5), str(ctx.year)))
        else:           # "2021" -> "2021–2026" (first published - last updated)
            dash = "&ndash;" if m.group(1).startswith("&") else "–"
            edits.append((m.start(5), m.end(5), f"{end_year}{dash}{ctx.year}"))
    return _apply(text, edits) if edits else None


def _href_abs(href: str, ctx: Ctx, page: str | None) -> str | None:
    h = href.strip()
    if not h or TEMPLATE_SYNTAX.search(h) or h.startswith(("#", "//")):
        return None
    if h.startswith("/"):
        return normalize_url(ctx.origin + h)
    if h.lower().startswith(("http://", "https://")):
        return normalize_url(h) if site_key(h) == ctx.key else None
    if page and not re.match(r"^[a-z][a-z0-9+.-]*:", h, re.I):  # relative, only known for a static page
        return normalize_url(h, page)
    return None


def _new_href(href: str, target: str, ctx: Ctx) -> str:
    frag = "#" + href.split("#", 1)[1] if "#" in href else ""
    t = urlsplit(target)
    if href.strip().startswith("/") and _origin(target) == ctx.origin:
        return (t.path or "/") + (f"?{t.query}" if t.query else "") + frag
    return target + frag


def _rewrite_links(text: str, ctx: Ctx, f: SrcFile, mapping: Callable[[str], str | None]) -> str | None:
    edits = []
    if f.ext in MARKDOWN_EXT:
        for m in re.finditer(r"\]\(\s*([^)\s]+)", text):
            url = _href_abs(m.group(1), ctx, None)
            target = mapping(url) if url else None
            if target:
                edits.append((m.start(1), m.end(1), _new_href(m.group(1), target, ctx)))
    for t in scan(text).named("a"):
        lit = _literal(t.raw, "href")
        if not lit:
            continue
        value, a, b = lit
        url = _href_abs(value, ctx, f.url)
        target = mapping(url) if url else None
        if target:
            edits.append((t.start + a, t.start + b, _new_href(value, target, ctx)))
    return _apply(text, edits) if edits else None


def _e_links_redirect(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    return _rewrite_links(text, ctx, f, lambda u: ctx.redirects.get(u))


def _e_links_https(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    if not ctx.https:
        return None

    def to_https(u: str) -> str | None:
        if not u.startswith("http://"):
            return None
        return ctx.redirects.get(u) or "https://" + u[len("http://"):]
    return _rewrite_links(text, ctx, f, to_https)


def _e_links_broken(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    return _rewrite_links(text, ctx, f, lambda u: ctx.broken.get(u))


def _e_nofollow(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    edits = []
    for t in scan(text).named("a"):
        href = _literal(t.raw, "href")
        rel = _literal(t.raw, "rel")
        if not href or not rel or "nofollow" not in rel[0].lower().split():
            continue
        if not _href_abs(href[0], ctx, f.url):
            continue
        tokens = [x for x in rel[0].split() if x.lower() != "nofollow"]
        if tokens:
            edits.append((t.start + rel[1], t.start + rel[2], " ".join(tokens)))
        else:  # remove the whole rel attribute with the space before it
            m = re.search(r"\s+rel\s*=\s*([\"']).*?\1", t.raw, re.I | re.S)
            edits.append((t.start + m.start(), t.start + m.end(), ""))
    return _apply(text, edits) if edits else None


def _e_canonical_self(text: str, ctx: Ctx, f: SrcFile) -> str | None:
    if not f.url:
        return None
    sc = scan(text)
    if any("canonical" in (t.attrs.get("rel") or "").lower().split() for t in sc.named("link")):
        return None
    return _insert_before_head_end(text, sc, f'<link rel="canonical" href="{f.url}"{_void(text, f.ext)}')


@dataclass(frozen=True)
class FileRule:
    key: str
    codes: tuple
    what: str                       # what was done, for the owner ({n} = number of files)
    may_change: frozenset           # fingerprint parts this rule is meant to change
    edit: Callable
    needs: Callable[[Ctx], str | None] = lambda ctx: None
    exts: frozenset = TEMPLATE_EXT
    page_only: bool = False         # only static files that ARE a crawled page
    links: str | None = None        # "map": link targets swapped; "nofollow": nofollow removed


def _avoid(rule: FileRule, ctx: Ctx) -> dict:
    return {"redirect": ctx.redirects, "broken": ctx.broken}.get(rule.key, {})


FILE_RULES = [
    FileRule("lang", ("missing_lang", "a11y_page_language"),
             "Set the page language (lang=\"{lang}\") in {n} file(s)", frozenset({"lang"}), _e_lang,
             needs=lambda ctx: None if ctx.lang else f"the page language is not certain: {ctx.lang_note}"),
    FileRule("viewport", ("missing_viewport",), "Added the standard mobile viewport tag in {n} file(s)",
             frozenset({"viewport"}), _e_viewport_add),
    FileRule("viewport_zoom", ("viewport_blocks_zoom", "viewport_fixed_width"),
             "Let people zoom and use the device width (viewport) in {n} file(s)",
             frozenset({"viewport_no_zoom", "viewport_fixed"}), _e_viewport_fix),
    FileRule("charset", ("missing_charset",), "Declared the character encoding (UTF-8) in {n} file(s)",
             frozenset({"charset"}), _e_charset),
    FileRule("doctype", ("missing_doctype",), "Added <!DOCTYPE html> in {n} file(s)", frozenset({"doctype"}), _e_doctype),
    FileRule("twitter", ("twitter_card_missing",), "Added the twitter:card tag (share preview) in {n} file(s)",
             frozenset({"twitter_card"}), _e_twitter),
    FileRule("keywords", ("meta_keywords",), "Removed the unused meta keywords tag in {n} file(s)",
             frozenset({"meta_keywords"}), _e_meta_keywords),
    FileRule("canonical_abs", ("canonical_relative",), "Made the canonical address absolute in {n} file(s)",
             frozenset({"canonical_relative"}), _e_canonical_abs),
    FileRule("og_abs", ("og_image_relative",), "Made the share image address absolute in {n} file(s)",
             frozenset({"og_image_relative"}), _e_og_abs),
    FileRule("schema_context", ("schema_no_context",), "Added the schema.org @context to structured data in {n} file(s)",
             frozenset({"schema_no_context", "schema_types", "schema_missing", "schema_optional"}), _e_schema_context),
    FileRule("schema_empty", ("schema_empty_values",), "Removed empty fields from structured data in {n} file(s)",
             frozenset({"schema_empty"}), _e_schema_empty),
    FileRule("copyright", ("outdated_copyright",), "Updated the copyright year to {year} in {n} file(s)",
             frozenset({"copyright_year", "main_hash"}), _e_copyright,
             needs=lambda ctx: None if ctx.old_year else "the old copyright year is not known from the crawl"),
    FileRule("redirect", ("link_to_redirect",), "Pointed internal links straight at the final page (no redirect hop) "
             "in {n} file(s)", frozenset({"links", "http_internal_links"}), _e_links_redirect,
             exts=TEMPLATE_EXT | MARKDOWN_EXT, links="map",
             needs=lambda ctx: None if ctx.redirects else "the crawl found no redirecting links to replace"),
    FileRule("https", ("http_internal_links",), "Changed internal http:// links to https:// in {n} file(s)",
             frozenset({"links", "http_internal_links"}), _e_links_https, exts=TEMPLATE_EXT | MARKDOWN_EXT, links="map",
             needs=lambda ctx: None if ctx.https else "the site itself is not on https"),
    FileRule("broken", ("broken_internal_link",), "Pointed links to a missing page at the page they clearly meant "
             "in {n} file(s)", frozenset({"links"}), _e_links_broken, exts=TEMPLATE_EXT | MARKDOWN_EXT, links="map",
             needs=lambda ctx: None if ctx.broken else "no missing page has one clear replacement; a person must choose"),
    FileRule("nofollow", ("internal_nofollow",), "Removed nofollow from links to the site's own pages in {n} file(s)",
             frozenset({"links", "internal_nofollow"}), _e_nofollow, links="nofollow"),
    FileRule("canonical_self", ("canonical_missing",), "Added a canonical tag pointing at the page itself in {n} file(s)",
             frozenset({"canonical", "canonical_count"}), _e_canonical_self, exts=frozenset({".html", ".htm", ".xhtml"}),
             page_only=True),
]


def _links_ok(rule: FileRule, before: dict, after: dict, ctx: Ctx, mapping: dict) -> bool:
    a, b = json.loads(before["links"]), json.loads(after["links"])
    if len(a) != len(b):
        return False
    for (u1, t1, n1), (u2, t2, n2) in zip(a, b):
        if t1 != t2:
            return False
        if rule.links == "map":
            want = mapping.get(u1) or ("https://" + u1[7:] if rule.key == "https" and u1.startswith("http://") else None)
            if n1 != n2 or (u2 != u1 and u2 != normalize_url(want or "")):
                return False
        else:
            if u1 != u2 or (n1 != n2 and not (n1 and not n2 and site_key(u1) == ctx.key)):
                return False
    return True


def _fixed(rule: FileRule, before_pg: dict, after_pg: dict, ctx: Ctx) -> bool:
    if rule.links == "map":
        mapping = _avoid(rule, ctx) or {u: u for u in (lk.url for lk in before_pg["links"]) if u.startswith("http://")}
        return len(_links_to(after_pg, mapping)) < len(_links_to(before_pg, mapping))
    if rule.key == "canonical_self":
        return bool(after_pg["canonical"])
    for code in rule.codes:
        res = page_test(code, after_pg)
        if res is not None:
            return res[0]
    return True


def guard(rule: FileRule, before: str, after: str, ctx: Ctx, f: SrcFile) -> str | None:
    """None when the edit is proven: problem gone, nothing else changed, stable. Else the reason it is not."""
    if f.ext in MARKDOWN_EXT:  # only link rules touch Markdown: the edit is the link target and nothing else
        return None if rule.edit(after, ctx, f) is None else "a second run would change the file again"
    url = f.url or ctx.origin + "/"
    pg_a, fp_a = _parse(before, url, ctx.key)
    pg_b, fp_b = _parse(after, url, ctx.key)
    changed = {k for k in fp_a if fp_a[k] != fp_b[k]}
    mapping = _avoid(rule, ctx) or (ctx.redirects if rule.key == "https" else {})
    if "links" in changed and rule.links and _links_ok(rule, fp_a, fp_b, ctx, mapping):
        changed.discard("links")
    extra = sorted(changed - rule.may_change)
    if extra:
        return "the edit would also change " + ", ".join(extra)
    if not _fixed(rule, pg_a, pg_b, ctx):
        return "the problem is still there after the edit"
    if rule.edit(after, ctx, f) not in (None, after):
        return "a second run would change the file again"
    return None


# --------------------------------------------------------------------------- the site's files

def tracked_files(repo: Path) -> list[str]:
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        return []
    out = []
    for rel in proc.stdout.split("\0"):
        if not rel or any(part.lower() in SKIP_DIRS for part in rel.split("/")[:-1]):
            continue
        out.append(rel)
    return out


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


WEB_ROOT_GUESSES = ("", "public/", "docs/", "site/", "www/", "static/", "html/", "src/")


def map_pages(files: list[str], texts: dict[str, str], ctx: Ctx) -> dict[str, str]:
    """Static HTML files that ARE a crawled page: same address and the same <title> as the crawl saw."""
    from html import unescape

    by_path = {(urlsplit(u).path or "/"): u for u in ctx.live}
    out = {}
    for rel in files:
        if not rel.lower().endswith((".html", ".htm")) or rel not in texts:
            continue
        m = re.search(r"<title[^>]*>(.*?)</title>", texts[rel], re.I | re.S)
        if not m:
            continue
        title = " ".join(unescape(m.group(1)).split())
        for root in WEB_ROOT_GUESSES:
            if not rel.startswith(root):
                continue
            p = "/" + rel[len(root):]
            stem = re.sub(r"\.html?$", "", p, flags=re.I)
            cands = [stem[:-len("index")] if stem.endswith("/index") else p]
            if not stem.endswith("/index"):
                cands += [stem, stem + "/"]
            hit = next((by_path[c] for c in cands if c in by_path
                        and " ".join((ctx.live[by_path[c]] or "").split()) == title), None)
            if hit:
                out[rel] = hit
                break
    return out


# --------------------------------------------------------------------------- hosting files: headers, robots, redirects

HEADER_LINES = {
    "hsts_missing": ("Strict-Transport-Security", "max-age=31536000"),
    "nosniff_missing": ("X-Content-Type-Options", "nosniff"),
    "clickjack_protection_missing": ("X-Frame-Options", "SAMEORIGIN"),
}


def web_root(files: list[str]) -> str | None:
    """The folder whose files are served at the site's root, only when it is clear."""
    fs = set(files)
    for name in ("_headers", "_redirects"):
        hits = sorted({f.rsplit("/", 1)[0] + "/" if "/" in f else "" for f in fs if f.rsplit("/", 1)[-1] == name})
        if len(hits) == 1:
            return hits[0]
    if "package.json" in fs:
        if any(f.startswith("public/") for f in fs):
            return "public/"
        if any(f.startswith("static/") for f in fs) and ("svelte.config.js" in fs or "svelte.config.ts" in fs):
            return "static/"
        return None
    if any(f in fs for f in ("hugo.toml", "config.toml", "hugo.yaml")) and any(f.startswith("static/") for f in fs):
        return "static/"
    if "index.html" in fs:
        return ""
    return None


def host_kind(files: list[str]) -> str | None:
    fs = set(files)
    names = {f.rsplit("/", 1)[-1] for f in fs}
    if "vercel.json" in fs:
        return "vercel"
    if "netlify.toml" in fs or "_headers" in names or fs & {"wrangler.toml", "wrangler.json", "wrangler.jsonc"}:
        return "headers-file"   # Netlify and Cloudflare Pages read _headers and _redirects from the web root
    if ".htaccess" in names:
        return "apache"
    return None


def _headers_file(text: str, lines: list[tuple[str, str]]) -> str:
    """Add header lines to the '/*' block of a Netlify/Cloudflare _headers file (made when missing)."""
    nl = _nl(text) if text else "\n"
    rows = text.splitlines(keepends=True)
    have = {ln.split(":", 1)[0].strip().lower() for ln in rows if ":" in ln and ln[:1] in (" ", "\t")}
    add = [f"  {k}: {v}" for k, v in lines if k.lower() not in have]
    if not add:
        return text
    idx = next((i for i, ln in enumerate(rows) if ln.strip() == "/*"), None)
    if idx is None:
        lead = "" if not text else ("" if text.endswith(("\n", "\r\n")) else nl) + nl
        return text + lead + "/*" + nl + nl.join(add) + nl
    j = idx + 1
    while j < len(rows) and rows[j][:1] in (" ", "\t") and rows[j].strip():
        j += 1
    block = "".join(a + nl for a in add)
    if j > 0 and not rows[j - 1].endswith("\n"):
        block = nl + block
    return "".join(rows[:j]) + block + "".join(rows[j:])


def _vercel(text: str, headers: list[tuple[str, str]] | None = None, redirects: list[tuple[str, str]] | None = None
            ) -> str | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None  # comments or broken JSON: leave it to a person
    if not isinstance(data, dict):
        return None
    if headers:
        rules = data.setdefault("headers", [])
        entry = next((r for r in rules if isinstance(r, dict) and r.get("source") in ("/(.*)", "/:path*")), None)
        if entry is None:
            entry = {"source": "/(.*)", "headers": []}
            rules.append(entry)
        have = {str(h.get("key", "")).lower() for h in entry.get("headers") or []}
        entry.setdefault("headers", []).extend({"key": k, "value": v} for k, v in headers if k.lower() not in have)
    if redirects:
        rd = data.setdefault("redirects", [])
        have = {str(r.get("source")) for r in rd if isinstance(r, dict)}
        rd.extend({"source": s, "destination": d, "permanent": True} for s, d in redirects if s not in have)
    indent = re.search(r"\n([ \t]+)\"", text)
    out = json.dumps(data, ensure_ascii=False, indent=indent.group(1) if indent else 2)
    return out + ("\n" if text.endswith("\n") else "")


def _htaccess(text: str, headers: list[tuple[str, str]] | None = None,
              redirects: list[tuple[str, str]] | None = None) -> str:
    nl = _nl(text) if text else "\n"
    out = text if text.endswith(("\n", "\r\n")) or not text else text + nl
    if headers:
        add = [f'  Header always set {k} "{v}"' for k, v in headers if k.lower() not in text.lower()]
        if add:
            out += nl + "<IfModule mod_headers.c>" + nl + nl.join(add) + nl + "</IfModule>" + nl
    for s, d in redirects or []:
        if re.search(r"^\s*Redirect(?:Match)?\s+\S+\s+" + re.escape(s) + r"\s", text, re.M | re.I):
            continue
        out += f"Redirect 301 {s} {d}" + nl
    return out


# --------------------------------------------------------------------------- one run on a code base

@dataclass
class Outcome:
    applied: list[dict] = field(default_factory=list)     # {"ref", "code", "rule", "what", "files", "proof"}
    declined: list[dict] = field(default_factory=list)    # {"ref", "why"}
    partial: dict = field(default_factory=dict)           # ref -> what the rules could not reach
    live_checks: list[dict] = field(default_factory=list)
    checked_files: int = 0
    rejected_edits: list[dict] = field(default_factory=list)  # edits undone by the safety check

    @property
    def handled(self) -> set[str]:
        done = {a["ref"] for a in self.applied}
        return done - set(self.partial)


def rule_for(code: str | None) -> str | None:
    for r in FILE_RULES:
        if code in r.codes:
            return r.key
    if code in HEADER_LINES:
        return "headers"
    return {"robots_no_sitemap": "robots_sitemap", "robots_missing": "robots_create",
            "broken_page": "redirect_broken"}.get(code or "")


def fixable_codes() -> list[str]:
    codes = [c for r in FILE_RULES for c in r.codes] + list(HEADER_LINES)
    return codes + ["robots_no_sitemap", "robots_missing", "broken_page"]


def apply_code(conn: sqlite3.Connection, site, items: list[dict], repo: Path, *, say=lambda m: None) -> Outcome:
    """Fix what rules can in the working copy at `repo` (a review branch). Writes files; does not commit."""
    ctx = context(conn, site)
    out = Outcome()
    want: dict[str, list[dict]] = {}
    for it in items:
        key = rule_for(it.get("code"))
        if key:
            want.setdefault(key, []).append(it)
    if not want:
        return out
    say(f"Rules are fixing {sum(len(v) for v in want.values())} findings (no AI)")
    files = tracked_files(repo)
    texts = {rel: t for rel in files if Path(rel).suffix.lower() in TEMPLATE_EXT | MARKDOWN_EXT
             and (t := _read(repo / rel)) is not None}
    pages = map_pages(files, texts, ctx)

    rules = [r for r in FILE_RULES if r.key in want]
    final = dict(texts)
    done: dict[str, list[str]] = {r.key: [] for r in rules}
    proofs: dict[str, list[dict]] = {r.key: [] for r in rules}
    for r in list(rules):
        why = r.needs(ctx)
        if why:
            rules.remove(r)
            for it in want[r.key]:
                out.declined.append({"ref": it["ref"], "why": f"Not fixed by a rule: {why}."})
    # A static site: the files that ARE the live pages are known, so only those are edited (not an old template
    # or a partial lying around). A built site: the pages come from templates, so the templates are edited.
    static = bool(pages)
    for rel, text in texts.items():
        f = SrcFile(rel, Path(rel).suffix.lower(), pages.get(rel))
        if static and not f.url:
            continue
        original = text
        for r in rules:
            if f.ext not in r.exts or (r.page_only and not f.url):
                continue
            new = r.edit(text, ctx, f)
            if not new or new == text:
                continue
            problem = guard(r, text, new, ctx, f)
            out.checked_files += 1
            if problem:
                out.rejected_edits.append({"rule": r.key, "file": rel, "why": problem})
                continue
            text = new
            done[r.key].append(rel)
            if f.url:
                proofs[r.key].append({"url": f.url, "file": rel})
        if text != original:
            _write(repo / rel, text)
            final[rel] = text

    for r in rules:
        its = want[r.key]
        # what the rules work on: on a static site only the files that are live pages
        seen_before = {k: v for k, v in texts.items() if not static or k in pages}
        seen_after = {k: v for k, v in final.items() if not static or k in pages}
        if not done[r.key] and any(done.values()) and _already_fixed(r, ctx, seen_before, seen_after, pages):
            for it in its:  # e.g. the redirect rule already turned every http:// link into its https:// page
                out.applied.append({"ref": it["ref"], "code": it.get("code"), "rule": r.key, "files": [],
                                    "what": "Fixed by the same edits as the other link fixes",
                                    "proof": "Checked in every file: no such link is left in the code."})
                _plan_live(out, r, it, ctx, set(pages.values()) if static else None)
            continue
        if not done[r.key]:
            rej = [x for x in out.rejected_edits if x["rule"] == r.key]
            mapped = set(pages.values())
            if rej:
                why = f"the safety check undid the edit ({rej[0]['why']} in {rej[0]['file']})"
            elif static and not any(u.get("url") in mapped for it in its for u in it.get("urls") or []):
                why = "the pages with this problem are not files in this code base (they are made somewhere else)"
            else:
                why = "the value is set by code the rules cannot read (template expressions or a framework setting)"
            for it in its:
                out.declined.append({"ref": it["ref"], "why": f"Not fixed by a rule: {why}."})
            continue
        what = r.what.format(n=len(done[r.key]), lang=ctx.lang, year=ctx.year)
        if r.key == "lang":
            what += f" ({ctx.lang_note})"
        for it in its:
            out.applied.append({"ref": it["ref"], "code": it.get("code"), "rule": r.key, "what": what,
                                "files": done[r.key][:50], "proof": _proof_line(r, done[r.key], proofs[r.key])})
            _plan_live(out, r, it, ctx, {p["url"] for p in proofs[r.key]} if static else None)
            left = _left_over(r, it, ctx, seen_before, seen_after, pages)
            if left:
                out.partial[it["ref"]] = left
    _hosting(conn, site, want, files, repo, ctx, out)
    out.live_checks = out.live_checks[:MAX_LIVE_CHECKS]
    return out


def _already_fixed(r: FileRule, ctx: Ctx, before: dict, after: dict, pages: dict) -> bool:
    """A rule found nothing to do because another rule's edit fixed it: the problem was in the code before, and
    is in no file now. (Only link rules overlap like this.)"""
    if r.links != "map":
        return False

    def bad(texts: dict) -> bool:
        for rel, text in texts.items():
            sf = SrcFile(rel, Path(rel).suffix.lower(), pages.get(rel))
            if sf.ext in r.exts and r.edit(text, ctx, sf):
                return True
        return False
    return _had(r, ctx, before, pages) and not bad(after)


def _had(r: FileRule, ctx: Ctx, before: dict, pages: dict) -> bool:
    for rel, text in before.items():
        hrefs = _hrefs(text, ctx, SrcFile(rel, Path(rel).suffix.lower(), pages.get(rel)))
        if r.key == "https" and any(u.startswith("http://") for u in hrefs):
            return True
        if any(u in _avoid(r, ctx) for u in hrefs):
            return True
    return False


def _proof_line(r: FileRule, files: list[str], pages: list[dict]) -> str:
    base = (f"Checked in {len(files)} file(s) with the audit's own test: problem gone, nothing else on the page "
            "changed (title, description, headings, links, text, structured data), a second run changes nothing.")
    if pages:
        base += f" {len(pages)} of them are the live pages themselves (static HTML)."
    return base


def _hrefs(text: str, ctx: Ctx, f: SrcFile) -> set[str]:
    """Every literal link target in a file, as an absolute address (what the link rules can see)."""
    seen: set[str] = set()

    def record(u: str) -> None:
        seen.add(u)
    _rewrite_links(text, ctx, f, lambda u: record(u))
    return seen


def _left_over(r: FileRule, it: dict, ctx: Ctx, before: dict, after: dict, pages: dict) -> str | None:
    """What a link rule could not reach: targets the audit found that are not literal links in the code (built by
    code), or that the safety check left alone."""
    if r.links != "map" or r.key == "https":
        return None
    mapping = _avoid(r, ctx)
    targets = {(u.get("detail") or {}).get("target") for u in it.get("urls") or [] if isinstance(u.get("detail"), dict)}
    targets = {t for t in targets if t in mapping}
    if not targets:
        return None

    def found(texts: dict) -> set[str]:
        out: set[str] = set()
        for rel, text in texts.items():
            out |= _hrefs(text, ctx, SrcFile(rel, Path(rel).suffix.lower(), pages.get(rel)))
        return out
    was, still = found(before), found(after)
    hidden = sorted(urlsplit(t).path or "/" for t in targets if t not in was)
    kept = sorted(urlsplit(t).path or "/" for t in targets if t in still)
    parts = []
    if hidden:
        parts.append(f"links to {', '.join(hidden[:5])} are built by code the rules cannot read")
    if kept:
        parts.append(f"links to {', '.join(kept[:5])} were left alone by the safety check")
    return "; ".join(parts) or None


def _plan_live(out: Outcome, r: FileRule, it: dict, ctx: Ctx, edited: set | None = None) -> None:
    """Pick the pages to re-check after publishing: affected pages the rules really edited (static sites), else
    affected pages (built sites, where one layout makes them all)."""
    urls = [u["url"] for u in it.get("urls") or [] if u.get("url")]
    if edited is not None:
        urls = [u for u in urls if u in edited] or sorted(edited)
    urls = urls[:LIVE_PAGES_PER_FIX] or [ctx.origin + "/"]
    code = it.get("code")
    data = {}
    if r.links == "map":
        mapping = _avoid(r, ctx)
        data = {"avoid": sorted(mapping)[:200]} if mapping else {}
        if code not in PAGE_TESTS:
            return
    if code not in PAGE_TESTS:
        code = next((c for c in r.codes if c in PAGE_TESTS), None)
    if code:
        out.live_checks += [{"code": code, "url": u, "data": data} for u in urls]


def _hosting(conn, site, want: dict, files: list[str], repo: Path, ctx: Ctx, out: Outcome) -> None:
    root = web_root(files)
    host = host_kind(files)
    fs = set(files)

    def decline(key: str, why: str) -> None:
        for it in want.get(key, []):
            out.declined.append({"ref": it["ref"], "why": why})

    if "headers" in want:
        codes = [it["code"] for it in want["headers"]]
        lines = [HEADER_LINES[c] for c in codes]
        if "hsts_missing" in codes and not (ctx.https and ctx.http_redirects):
            lines = [x for x in lines if x[0] != "Strict-Transport-Security"]
        snippet = "; ".join(f"{k}: {v}" for k, v in lines)
        changed = None
        if host == "vercel":
            new = _vercel(_read(repo / "vercel.json") or "", headers=lines)
            changed = ("vercel.json", new) if new else None
        elif host == "headers-file" and root is not None:
            rel = root + "_headers"
            changed = (rel, _headers_file(_read(repo / rel) or "", lines))
        elif host == "apache":
            rel = root + ".htaccess" if root is not None and root + ".htaccess" in fs else ".htaccess"
            if rel in fs:
                changed = (rel, _htaccess(_read(repo / rel) or "", headers=lines))
        if not lines:
            decline("headers", "Not fixed by a rule: HSTS is only safe once every http:// address redirects to https://.")
        elif not changed:
            decline("headers", "Not fixed by a rule: it is not clear from the code where the site is hosted, so the "
                               f"server must be told by hand to send: {snippet}.")
        elif changed[1] == (_read(repo / changed[0]) or ""):
            decline("headers", f"Not fixed by a rule: {changed[0]} already asks for these headers, but the live site "
                               "does not send them; the host may not read that file. A developer must check it.")
        else:
            rel, text = changed
            _write(repo / rel, text)
            for it in want["headers"]:
                k, v = HEADER_LINES[it["code"]]
                if (k, v) not in lines:
                    out.declined.append({"ref": it["ref"], "why": "Not fixed by a rule: HSTS is only safe once every "
                                                                  "http:// address redirects to https://."})
                    continue
                out.applied.append({"ref": it["ref"], "code": it["code"], "rule": "headers",
                                    "what": f"Told the host to send {k}: {v} (in {rel})", "files": [rel],
                                    "proof": f"{rel} checked: the header line is in the block for every page. "
                                             "Confirmed on the live site after publishing."})
                out.live_checks.append({"code": it["code"], "url": ctx.origin + "/", "data": {"header": k.lower()}})

    if "robots_sitemap" in want:
        rel = (root or "") + "robots.txt"
        text = _read(repo / rel) if root is not None and rel in fs else None
        if text is None or not ctx.sitemap:
            decline("robots_sitemap", "Not fixed by a rule: " + ("robots.txt is generated by code, not a plain file in "
                    "the repository" if ctx.sitemap else "the sitemap address is not known from the crawl") + ".")
        else:
            nl = _nl(text) if text else "\n"
            body = text if not text or text.endswith("\n") else text + nl
            new = body + (nl if body.strip() else "") + f"Sitemap: {ctx.sitemap}" + nl
            problem = _robots_same(text, new, ctx)
            if problem:
                decline("robots_sitemap", f"Not fixed by a rule: {problem}.")
            else:
                _write(repo / rel, new)
                for it in want["robots_sitemap"]:
                    out.applied.append({"ref": it["ref"], "code": it["code"], "rule": "robots_sitemap",
                                        "what": f"Listed the sitemap in robots.txt ({ctx.sitemap})", "files": [rel],
                                        "proof": "robots.txt read back: the sitemap is listed and every crawled page "
                                                 "is allowed or blocked exactly as before."})
                    out.live_checks.append({"code": "robots_no_sitemap", "url": ctx.origin + "/robots.txt", "data": {}})

    if "robots_create" in want:
        generated = [f for f in fs if re.search(r"(^|/)robots\.(txt|ts|js|mjs|php|xml)(\.\w+)?$", f)]
        if root is None or generated or not ctx.sitemap:
            decline("robots_create", "Not fixed by a rule: " + (
                "a robots file is already generated by the site's code" if generated else
                "it is not clear which folder is served as the site's root" if root is None else
                "the site has no sitemap yet; add one first, so robots.txt can point to it") + ".")
        else:
            rel = root + "robots.txt"
            text = f"User-agent: *\nAllow: /\n\nSitemap: {ctx.sitemap}\n"
            _write(repo / rel, text)
            for it in want["robots_create"]:
                out.applied.append({"ref": it["ref"], "code": it["code"], "rule": "robots_create",
                                    "what": "Added a robots.txt that allows everything and lists the sitemap",
                                    "files": [rel], "proof": "Allows every crawler on every page, so nothing that was "
                                                             "found before can be blocked by it."})
                out.live_checks.append({"code": "robots_missing", "url": ctx.origin + "/robots.txt", "data": {}})

    if "redirect_broken" in want:
        pairs = []
        for it in want["redirect_broken"]:
            for u in it.get("urls") or []:
                tgt = ctx.broken.get(u.get("url"))
                if tgt:
                    pairs.append((it, u["url"], tgt))
        if not pairs:
            decline("redirect_broken", "Not fixed by a rule: no missing page has one clear replacement, so a person "
                                       "must choose where it should lead.")
        else:
            simple = [(urlsplit(a).path, urlsplit(b).path or "/") for _, a, b in pairs]
            if host == "vercel":
                new = _vercel(_read(repo / "vercel.json") or "", redirects=simple)
                changed = ("vercel.json", new) if new else None
            elif host == "headers-file" and root is not None or (root is not None and root + "_redirects" in fs):
                rel = root + "_redirects"
                cur = _read(repo / rel) or ""
                have = {ln.split()[0] for ln in cur.splitlines() if ln.split() and not ln.startswith("#")}
                add = "".join(f"{a} {b} 301{_nl(cur) if cur else chr(10)}" for a, b in simple if a not in have)
                changed = (rel, cur + ("" if not cur or cur.endswith("\n") else _nl(cur)) + add) if add else None
            elif host == "apache":
                rel = (root or "") + ".htaccess"
                changed = (rel, _htaccess(_read(repo / rel) or "", redirects=simple)) if rel in fs else None
            else:
                changed = None
            if not changed:
                decline("redirect_broken", "Not fixed by a rule: it is not clear from the code how this host does "
                        "redirects. Wanted: " + "; ".join(f"{a} -> {b}" for a, b in simple[:5]) + ".")
            else:
                rel, text = changed
                _write(repo / rel, text)
                for it in want["redirect_broken"]:
                    mine = [(a, b) for i, a, b in pairs if i is it]
                    if not mine:
                        out.declined.append({"ref": it["ref"], "why": "Not fixed by a rule: no clear replacement page."})
                        continue
                    out.applied.append({
                        "ref": it["ref"], "code": "broken_page", "rule": "redirect_broken",
                        "what": "Redirected " + "; ".join(f"{urlsplit(a).path} to {urlsplit(b).path or '/'} "
                                                          f"({ctx.broken_why[a]})" for a, b in mine[:5]),
                        "files": [rel], "proof": "Each target is a live page (200) in the latest crawl."})
                    for a, b in mine[:LIVE_PAGES_PER_FIX]:
                        out.live_checks.append({"code": "broken_page", "url": a, "data": {"to": b}})


def _robots_same(old: str, new: str, ctx: Ctx) -> str | None:
    a, b = RobotFileParser(), RobotFileParser()
    a.parse(old.splitlines())
    b.parse(new.splitlines())
    for url in list(ctx.live)[:300] + [ctx.origin + "/"]:
        for bot in ("Googlebot", "bingbot", "*"):
            if a.can_fetch(bot, url) != b.can_fetch(bot, url):
                return f"the edit would change whether {bot} may read {url}"
    if ctx.sitemap not in (b.site_maps() or []):
        return "the sitemap line did not read back"
    return None


# --------------------------------------------------------------------------- sites without code access (proposals)

MAX_CANONICAL_PROPOSALS = 10


def propose(conn: sqlite3.Connection, site, items: list[dict]) -> Outcome:
    """For sites published through page fields (WordPress ...): rule-made proposals in the approval queue."""
    from . import proposals as P

    ctx = context(conn, site)
    out = Outcome()
    for it in items:
        code = it.get("code")
        if code == "broken_page":
            made = []
            for u in it.get("urls") or []:
                tgt = ctx.broken.get(u.get("url"))
                if not tgt:
                    continue
                try:
                    pid = P.create(conn, site, u["url"], "redirect", {"to": tgt, "status": 301},
                                   reason=f"Rule (no AI): {urlsplit(u['url']).path} is missing; {urlsplit(tgt).path} is "
                                          f"{ctx.broken_why[u['url']]} and is live.", created_by="rules")
                    made.append(pid)
                    out.live_checks.append({"code": "broken_page", "url": u["url"], "data": {"to": tgt}})
                except P.ProposalError:
                    continue
            if made:
                out.applied.append({"ref": it["ref"], "code": code, "rule": "redirect_broken", "proposals": made,
                                    "what": f"Queued {len(made)} redirect(s) from missing pages to the page they clearly meant",
                                    "files": [], "proof": "Each target is a live page (200) in the latest crawl."})
            else:
                out.declined.append({"ref": it["ref"], "why": "Not fixed by a rule: no missing page has one clear "
                                                              "replacement; a person must choose."})
        elif code == "canonical_missing":
            urls = [u["url"] for u in it.get("urls") or [] if u.get("url") in ctx.live]
            if not urls or len(urls) > MAX_CANONICAL_PROPOSALS:
                out.declined.append({"ref": it["ref"], "why": "Not fixed by a rule: canonical tags are missing on many "
                                     "pages, which is a site setting (turn them on in the SEO plugin) rather than "
                                     "page-by-page changes."})
                continue
            made = []
            for u in urls:
                try:
                    made.append(P.create(conn, site, u, "canonical", u, reason="Rule (no AI): the page points at "
                                         "itself as the main version.", created_by="rules"))
                except P.ProposalError:
                    continue
            if made:
                out.applied.append({"ref": it["ref"], "code": code, "rule": "canonical_self", "proposals": made,
                                    "what": f"Queued a self-canonical for {len(made)} page(s)", "files": [],
                                    "proof": "The value is the page's own live address from the crawl."})
    return out


# --------------------------------------------------------------------------- after publishing: the live site

def live_check(checks: list[dict], fetch) -> dict:
    """Run planned checks on the live site. fetch(url, follow) -> httpx.Response. Returns
    {"state": confirmed|missing|error, "passed": n, "total": n, "results": [...]}."""
    pages: dict[str, object] = {}
    results = []
    for c in checks[:MAX_LIVE_CHECKS]:
        code, url, data = c["code"], c["url"], c.get("data") or {}
        try:
            if code == "broken_page":
                r = fetch(url, False)
                loc = normalize_url(r.headers.get("location", ""), url) if r.headers.get("location") else None
                ok = r.status_code in (301, 302, 307, 308, 308) and loc == normalize_url(data["to"], url)
                results.append({"code": code, "url": url, "ok": ok, "found": f"{r.status_code}" + (f" -> {loc}" if loc else "")})
                continue
            if code in HEADER_LINES:
                r = fetch(url, True)
                ok = data.get("header", HEADER_LINES[code][0].lower()) in {k.lower() for k in r.headers}
                results.append({"code": code, "url": url, "ok": ok, "found": "header sent" if ok else "header missing"})
                continue
            if code in ("robots_no_sitemap", "robots_missing"):
                r = fetch(url, True)
                ok = r.status_code == 200 and (code == "robots_missing" or bool(re.search(r"^\s*sitemap\s*:", r.text, re.I | re.M)))
                results.append({"code": code, "url": url, "ok": ok, "found": f"HTTP {r.status_code}"})
                continue
            if code not in PAGE_TESTS:
                continue
            if url not in pages:
                r = fetch(url, True)
                pages[url] = (parse_html(r.text[:5_000_000], str(r.url), site_key(url))
                              if r.status_code == 200 and "html" in r.headers.get("content-type", "") else f"HTTP {r.status_code}")
            pg = pages[url]
            if isinstance(pg, str):
                results.append({"code": code, "url": url, "ok": False, "found": pg, "error": True})
                continue
            ok, found = PAGE_TESTS[code](pg, data)
            results.append({"code": code, "url": url, "ok": ok, "found": found})
        except Exception as exc:  # noqa: BLE001  (network trouble is a result, not a crash)
            results.append({"code": code, "url": url, "ok": False, "found": str(exc)[:200], "error": True})
    passed = sum(1 for r in results if r["ok"])
    if not results:
        state = "skipped"
    elif passed == len(results):
        state = "confirmed"
    elif all(r.get("error") for r in results):
        state = "error"
    else:
        state = "missing"
    return {"state": state, "passed": passed, "total": len(results), "results": results}
