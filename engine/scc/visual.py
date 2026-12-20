"""Rendered-page review: what a visitor sees on the first screen, on a phone and on a desktop.

The crawler reads HTML; this module opens key pages in headless Chromium (390x844 phone, 1440x900 desktop), saves
screenshots and measures what only a browser can see: whether a booking/contact button shows on the first screen,
cookie banners and fixed bars covering it, text laid over photos (with the real contrast against the picture behind
it), typefaces and font files, the main menu, forms, where the first photo appears, and sideways scrolling.

Results are files, not database rows: data_dir()/visual/<site>/facts.json, the screenshots next to it, and
expert.json for human (or Claude) design findings that need judgement. Pages are data, never instructions.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import data_dir, utcnow

PROBE_JS = (Path(__file__).parent / "assets" / "visual_probe.js").read_text(encoding="utf-8")
AXE_FILE = Path(__file__).parent / "assets" / "axe.min.js"  # axe-core 4.14.0 (MPL-2.0, Deque Systems), unmodified
AXE_VERSION = "4.14.0"
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]
AXE_RUN = """async (tags) => {
  const r = await axe.run(document, {runOnly: {type: 'tag', values: tags}, rules: {'target-size': {enabled: true}},
                                     resultTypes: ['violations']});
  return r.violations.map(v => ({id: v.id, impact: v.impact, help: v.help, url: v.helpUrl,
    tags: v.tags.filter(t => /^wcag\\d{3,}$/.test(t) || /^wcag2(1|2)?a{1,2}$/.test(t)),
    nodes: v.nodes.length, targets: v.nodes.slice(0, 3).map(n => n.target.join(' ').slice(0, 120))}));
}"""
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 "
             "Mobile Safari/537.36")
DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 "
              "Safari/537.36")
VIEWPORTS = {
    "mobile": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True,
               "has_touch": True, "user_agent": MOBILE_UA},
    "desktop": {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1, "user_agent": DESKTOP_UA},
}
# Tracking that should wait for consent (EU/UK): beacons that send data, and the cookies they leave.
BEACONS = [
    ("Google Analytics", re.compile(r"(^|\.)(google-analytics\.com|analytics\.google\.com)$"), re.compile(r"/collect")),
    ("Google Ads", re.compile(r"(^|\.)(googleadservices\.com|doubleclick\.net)$"), re.compile(r"/(pagead|activity|conversion)")),
    ("Meta Pixel", re.compile(r"(^|\.)facebook\.com$"), re.compile(r"^/tr")),
    ("Microsoft Ads", re.compile(r"^bat\.bing\.com$"), re.compile(r"^/action")),
    ("TikTok Pixel", re.compile(r"^analytics\.tiktok\.com$"), re.compile(r"^/api")),
    ("LinkedIn Insight", re.compile(r"^px\.ads\.linkedin\.com$"), re.compile(r"")),
    ("Microsoft Clarity", re.compile(r"(^|\.)clarity\.ms$"), re.compile(r"/collect")),
    ("Hotjar", re.compile(r"(^|\.)(hotjar\.com|hotjar\.io)$"), re.compile(r"")),
]
TRACKING_COOKIE = re.compile(r"^(_ga(_.*)?|_gid|_gcl_au|_gcl_aw|_fbp|_fbc|_clck|_clsk|_hjSession.*|_hjSessionUser.*|"
                             r"_uetsid|_uetvid|_ttp|MUID|IDE|li_sugr|AnalyticsSyncHistory)$")
ACCEPT_WORDS = re.compile(r"\b(accept|allow|agree|got it|okay|ok|i understand|akzeptieren|zustimmen|accepter|aceptar|accetta)\b", re.I)
REJECT_WORDS = re.compile(r"\b(reject|decline|deny|refuse|disagree|no,? thanks|necessary only|only necessary|essential only|"
                          r"only essential|strictly necessary|ablehnen|refuser|rechazar|rifiuta)\b", re.I)
BANNER_BUTTONS_JS = """(sel) => {
  const el = document.querySelector(sel); if (!el) return null;
  return [...el.querySelectorAll('button, a, [role=button], input[type=button], input[type=submit]')]
    .filter(b => b.getClientRects().length)
    .map(b => ({tag: b.tagName.toLowerCase(), text: (b.innerText || b.value || b.getAttribute('aria-label') || '').trim().slice(0, 60)}))
    .slice(0, 15);
}"""


GOOGLE_HIT = re.compile(r"^https?://([a-z0-9-]+\.)*(google-analytics\.com|analytics\.google\.com|doubleclick\.net|"
                        r"googleadservices\.com)/[^?]*\?(.*&)?gcd=([^&]+)", re.I)
# Google's consent string on every Analytics/Ads hit (sent even when Consent Mode is not used): a letter per
# signal, in the order ad_storage, analytics_storage, ad_user_data, ad_personalization; "l" means not set
# (documented example: gcd=13l3l3l2l2, "no consent mode active").
CONSENT_SIGNALS = ("ad_storage", "analytics_storage", "ad_user_data", "ad_personalization")
GCD = re.compile(r"^\d+([a-zA-Z])\d+([a-zA-Z])\d+([a-zA-Z])\d+([a-zA-Z])")


def _gcd(url: str) -> str | None:
    m = GOOGLE_HIT.match(url)
    return m.group(4)[:40] if m else None


def consent_mode(gcd: str | None) -> dict | None:
    """What a gcd value says: {"signals": {name: letter}, "v1": bool, "v2": bool}, or None when unreadable."""
    m = GCD.match(gcd or "")
    if not m:
        return None
    sig = dict(zip(CONSENT_SIGNALS, (x.lower() for x in m.groups())))
    return {"signals": sig, "v1": sig["ad_storage"] != "l" or sig["analytics_storage"] != "l",
            "v2": sig["ad_user_data"] != "l" and sig["ad_personalization"] != "l"}


def _beacon(url: str) -> str | None:
    """The tracker a request reports to, or None. Google consent-mode pings sent with consent denied
    (gcs=G100 / G1-0 style) are cookieless and allowed before consent, so they do not count."""
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path or "/"
    for name, h, pth in BEACONS:
        if h.search(host) and pth.search(path):
            if name == "Google Analytics" and re.search(r"[?&]gcs=G1[0-]0", url):
                return None
            return name
    return None
FULL_MAX_PX = 6000          # full-page screenshots stop here (keeps files small)
PAUSE_S = 1.0               # between pages: be polite to the site
CAPTURE_WORKERS = 2         # pages captured at the same time (one browser each)
SETTLE_MS = 1500            # after load: cookie banners and pop-ups often appear a moment later
AREAS = ("ux", "conversion", "accessibility", "performance")
SEVERITIES = ("critical", "high", "medium", "low")
EFFORTS = ("low", "medium", "high")
SAFE_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.(?:jpg|png)$")

LCP_INIT = """
window.__sccLcp = null;
try {
  new PerformanceObserver((list) => { for (const e of list.getEntries()) window.__sccLcp = e; })
    .observe({type: 'largest-contentful-paint', buffered: true});
} catch (e) {}
"""
HIDE_TEXT_CSS = ("*, *::before, *::after { color: transparent !important; -webkit-text-fill-color: transparent !important; "
                 "text-shadow: none !important; -webkit-text-stroke: 0 !important; caret-color: transparent !important; "
                 "transition: none !important; text-decoration-color: transparent !important; }")

# Runs in a blank helper page: reads a PNG screenshot taken with all text hidden, and measures, for each text box,
# the contrast between the text colour and every sampled pixel of the picture behind it (WCAG relative luminance).
ANALYZE_JS = """
async ({b64, boxes, vw}) => {
  const img = new Image();
  img.src = 'data:image/png;base64,' + b64;
  await img.decode();
  const c = document.createElement('canvas');
  c.width = img.width; c.height = img.height;
  const ctx = c.getContext('2d');
  ctx.drawImage(img, 0, 0);
  const k = img.width / vw;
  const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const lum = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  return boxes.map((b) => {
    const x0 = Math.max(0, Math.floor(b.box[0] * k)), y0 = Math.max(0, Math.floor(b.box[1] * k));
    const w = Math.min(img.width - x0, Math.ceil((b.box[2] - b.box[0]) * k)), h = Math.min(img.height - y0, Math.ceil((b.box[3] - b.box[1]) * k));
    if (w < 2 || h < 2 || !b.color) return {id: b.id, samples: 0};
    const d = ctx.getImageData(x0, y0, w, h).data;
    const [tr, tg, tb, ta] = b.color;
    const ratios = [], lums = [];
    const stepPx = Math.max(1, Math.floor(Math.sqrt(w * h / 4000)));
    for (let y = 0; y < h; y += stepPx) {
      for (let x = 0; x < w; x += stepPx) {
        const i = (y * w + x) * 4;
        const br = d[i], bg = d[i + 1], bb = d[i + 2];
        const a = ta === undefined ? 1 : ta;
        const lt = lum(tr * a + br * (1 - a), tg * a + bg * (1 - a), tb * a + bb * (1 - a));
        const lb = lum(br, bg, bb);
        lums.push(lb);
        ratios.push((Math.max(lt, lb) + 0.05) / (Math.min(lt, lb) + 0.05));
      }
    }
    ratios.sort((p, q) => p - q);
    const q = (f) => ratios[Math.min(ratios.length - 1, Math.floor(f * ratios.length))];
    const need = b.large ? 3 : 4.5;
    const mean = lums.reduce((s, v) => s + v, 0) / lums.length;
    const sd = Math.sqrt(lums.reduce((s, v) => s + (v - mean) * (v - mean), 0) / lums.length);
    return {id: b.id, samples: ratios.length, median: Math.round(q(0.5) * 100) / 100, p10: Math.round(q(0.1) * 100) / 100,
            below_pct: Math.round(1000 * ratios.filter((r) => r < need).length / ratios.length) / 10,
            busy: Math.round(sd * 1000) / 1000, need};
  });
}
"""

OVERFLOW_JS = """
() => {
  // Too-wide content shows two ways on a phone: the page scrolls sideways, or the browser zooms the whole page out
  // to fit it (the layout gets wider than the screen). Both count.
  const before = window.scrollX, vw = Math.min(window.innerWidth, screen.width || window.innerWidth);
  window.scrollTo(5000, window.scrollY);
  const x = window.scrollX;
  window.scrollTo(before, window.scrollY);
  const layout = Math.max(window.innerWidth, document.documentElement.clientWidth);
  const out = {scroll_x: Math.round(x), layout_width: layout, screen_width: screen.width,
               scroll_width: document.documentElement.scrollWidth, offenders: []};
  if (x > 0 || layout > vw + 2) {
    const found = [];
    for (const el of document.body.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.right > vw + 2 && r.width > 0 && r.height > 0 && !found.some((f) => f.contains(el))) found.push(el);
      if (found.length >= 5) break;
    }
    out.offenders = found.map((el) => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
      (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.') : '') +
      ' (' + Math.round(el.getBoundingClientRect().right) + ' px wide)');
  }
  return out;
}
"""

BOOKING_PATH = re.compile(r"(booking|/book(-now|-online|-an?-[a-z-]+|-appointment)?/?$|appointment|consult|contact|quote|enquir|inquir|schedule|reserv)", re.I)
# a booking page: /booking, /book, /book-now, /appointments... not /book/<id> or /book-series (a shop's or publisher's books)
BOOKING_ONLY = re.compile(r"(booking|/book(-now|-online|-an?-[a-z-]+|-appointment)?/?$|appointment|consultation|"
                          r"schedule|reserv)", re.I)
PRODUCT_PATH = re.compile(r"/(?:p|product|products|item|items|shop/[^/]+)/[^/]+/?$", re.I)
ARTICLE_PATH = re.compile(r"/(article|articles|blog|posts?|news|chapter|insights|stories|journal)/", re.I)
PRICE_PATH = re.compile(r"(pric|package|plans?(/|$|-)|rates|cost|fees)", re.I)
SKIP_PATH = re.compile(r"/(cart|checkout|account|login|signin|search|tag|tags|category|author|feed|wp-admin|wp-login)(/|$|\?)", re.I)
SKIP_EXT = re.compile(r"\.(pdf|jpe?g|png|gif|webp|svg|zip|docx?|xlsx?|mp4|mp3)$", re.I)


class VisualError(RuntimeError):
    pass


# --------------------------------------------------------------------------- files

def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name).strip(".") or "site"


def site_dir(name: str, *, create: bool = True) -> Path:
    d = data_dir() / "visual" / _safe_name(name)
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def facts(name: str) -> dict | None:
    """The latest capture for a site (None when there is none)."""
    return _read(site_dir(name, create=False) / "facts.json", None)


def file_path(name: str, filename: str) -> Path | None:
    """A screenshot of this site by file name, only from the site's own folder (no path tricks)."""
    if not SAFE_FILE.match(filename or ""):
        return None
    base = site_dir(name, create=False).resolve()
    p = (base / filename).resolve()
    return p if p.parent == base and p.is_file() else None


def _slug(url: str) -> str:
    path = urlsplit(url).path.strip("/")
    if not path:
        return "home"
    s = re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")[:50] or "page"
    return f"{s}-{hashlib.sha1(url.encode()).hexdigest()[:6]}"


def _path(url: str) -> str:
    p = urlsplit(url)
    return (p.path or "/") + (f"?{p.query}" if p.query else "")


# --------------------------------------------------------------------------- which pages

def pick_pages(conn: sqlite3.Connection, site: sqlite3.Row, limit: int = 8) -> list[str]:
    """Homepage, then the booking/contact page, pricing pages, service/product pages, then the pages most linked
    from inside the site (the latest crawl). Carts, accounts, tag pages and files are skipped."""
    from . import checks
    from .crawler import normalize_url

    home = normalize_url(site["base_url"])
    crawl = checks.latest_crawl(conn, site["id"])
    rows: list[tuple[str, int, int]] = []
    if crawl:
        rows = [(r["url"], r["inbound"] or 0, r["depth"] if r["depth"] is not None else 99) for r in conn.execute(
            """SELECT p.url, s.depth,
                      (SELECT COUNT(DISTINCT l.from_page_id) FROM links l
                        WHERE l.crawl_id = s.crawl_id AND l.to_url = p.url AND l.internal = 1) inbound
               FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
               WHERE s.crawl_id = ? AND s.status_code = 200 AND s.final_url = p.url
                 AND IFNULL(s.content_type, '') LIKE 'text/html%' AND IFNULL(s.meta_robots, '') NOT LIKE '%noindex%'""",
            (crawl["id"],))]
    rows = [r for r in rows if not SKIP_PATH.search(urlsplit(r[0]).path + "/") and not SKIP_EXT.search(urlsplit(r[0]).path)]
    rows.sort(key=lambda r: (-r[1], r[2], len(r[0])))
    by_path = lambda rx: [u for u, _, _ in rows if rx.search(urlsplit(u).path)]  # noqa: E731
    from .checks import MONEY_PATH

    # a shop: one product page too (where buyers decide, and where reviews and the cart button live)
    product = by_path(PRODUCT_PATH)[:1]
    ordered = ([home] + product + by_path(BOOKING_PATH)[:1] + by_path(PRICE_PATH)[:2] + by_path(MONEY_PATH)[:2]
               + [u for u, _, _ in rows])
    out: list[str] = []
    for u in ordered:
        if u and u not in out:
            out.append(u)
    return out[:limit]


# --------------------------------------------------------------------------- capture

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def status(name: str) -> dict:
    with _jobs_lock:
        return dict(_jobs.get(name) or {"running": False})


def _launch(p):
    from playwright.sync_api import Error as PwError

    from . import speed

    try:
        return p.chromium.launch()
    except PwError:
        exe = speed.chrome_path()
        if not exe:
            raise VisualError("No Chromium found. Run: playwright install chromium") from None
        return p.chromium.launch(executable_path=exe)


def _contrast(page, lab, boxes: list[dict], vw: int) -> dict:
    """Screenshot the first screen with all text made transparent, then measure each box against what is behind it."""
    if not boxes:
        return {}
    handle = page.add_style_tag(content=HIDE_TEXT_CSS)
    try:
        page.wait_for_timeout(100)
        png = page.screenshot(type="png", scale="css")
    finally:
        handle.evaluate("el => el.remove()")
    res = lab.evaluate(ANALYZE_JS, {"b64": base64.b64encode(png).decode(), "vw": vw,
                                    "boxes": [{"id": b["id"], "box": b["box"], "color": b["color"], "large": b["large"]}
                                              for b in boxes]})
    return {r["id"]: r for r in res}


def _scroll_through(page, max_px: int = FULL_MAX_PX) -> None:
    """Scroll down a screen at a time so lazy pictures load, then back to the top."""
    h = page.evaluate("() => document.documentElement.scrollHeight")
    vh = page.evaluate("() => window.innerHeight")
    y = 0
    while y < min(h, max_px):
        y += vh
        page.evaluate("y => window.scrollTo(0, y)", y)
        page.wait_for_timeout(250)
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_timeout(400)


def _measure(browser, lab, url: str, vp: str, out: Path, slug: str, timeout_ms: int) -> dict:
    ctx = browser.new_context(locale="en-US", **VIEWPORTS[vp])
    fonts: dict[str, str] = {}
    try:
        page = ctx.new_page()
        page.on("request", lambda r: fonts.setdefault(r.url, urlsplit(r.url).hostname or "") if r.resource_type == "font" else None)
        beacons: dict[str, str] = {}
        page.on("request", lambda r: beacons.setdefault(b, r.url[:160]) if (b := _beacon(r.url)) else None)
        gcds: list[str] = []  # Google's consent string on Analytics/Ads hits, consented or not
        page.on("request", lambda r: gcds.append(g) if len(gcds) < 5 and (g := _gcd(r.url)) else None)
        page.add_init_script(LCP_INIT)
        t0 = time.perf_counter()
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception as exc:  # a slow site: settle for the first response and whatever has rendered
            if "Timeout" not in type(exc).__name__:
                raise
            resp = None
            page.wait_for_timeout(SETTLE_MS)
        for state, ms in (("load", 25_000), ("networkidle", 10_000)):
            try:
                page.wait_for_load_state(state, timeout=ms)
            except Exception:  # a hanging widget or tracker, or a page that never goes idle: measure what is there
                pass
        page.wait_for_timeout(SETTLE_MS)
        page.evaluate("() => window.scrollTo(0, 0)")
        result: dict = {"status": resp.status if resp else None, "final_url": page.url,
                        "load_ms": int((time.perf_counter() - t0) * 1000)}
        first = f"{slug}-{vp}-first.jpg"
        page.screenshot(path=str(out / first), type="jpeg", quality=75, scale="css", timeout=60_000)
        f = page.evaluate(PROBE_JS, {})
        if vp == "desktop":  # before any click or scroll: what tracking already ran, and what the banner offers
            f["consent"] = _consent(page, ctx, f, dict(beacons))
            f["consent"]["google_gcd"] = gcds[:3]
        stats = _contrast(page, lab, f["over_image"], f["viewport"][0])
        for b in f["over_image"]:
            b["contrast"] = stats.get(b["id"])
        if vp == "mobile":
            f["overflow"] = page.evaluate(OVERFLOW_JS)
        _scroll_through(page)
        late = page.evaluate(PROBE_JS, {})  # lazy pictures and sections now have their real size and place
        f["pictures"], f["fonts"] = late["pictures"], late["fonts"]
        if vp == "mobile":  # accessibility rules on the phone screen most visitors use
            f["axe"] = _axe(page)
        f["rendered"] = _rendered(page, url)  # both screens: Google indexes the phone version (parity check)
        f["font_files"] = {"count": len(fonts), "hosts": _count(fonts.values())}
        full = f"{slug}-{vp}-full.jpg"
        height = min(page.evaluate("() => document.documentElement.scrollHeight"), FULL_MAX_PX)
        try:  # best effort: a very long or heavy page may not fit in one picture; the measurements still count
            page.screenshot(path=str(out / full), type="jpeg", quality=60, scale="css", full_page=True, timeout=45_000,
                            clip={"x": 0, "y": 0, "width": f["viewport"][0], "height": max(height, f["viewport"][1])})
        except Exception:
            full = None
        result.update(f)
        result["screenshots"] = {"first": first, "full": full}
        return result
    finally:
        ctx.close()


def _consent(page, ctx, f: dict, beacons: dict) -> dict:
    try:
        cookies = sorted({c["name"] for c in ctx.cookies() if TRACKING_COOKIE.match(c["name"])})
    except Exception:  # noqa: BLE001
        cookies = []
    banner = next((o for o in f.get("overlays") or [] if o.get("kind") == "cookie"), None)
    buttons = None
    if banner and banner.get("selector"):
        try:
            buttons = page.evaluate(BANNER_BUTTONS_JS, banner["selector"])
        except Exception:  # noqa: BLE001
            buttons = None
    return {"beacons": beacons, "cookies": cookies, "banner": bool(banner), "buttons": buttons}


def _rendered(page, url: str) -> dict | None:
    """The page as a browser shows it after JavaScript: the same facts the crawler reads from the raw HTML."""
    from .crawler import parse_html, site_key

    try:
        pg = parse_html(page.content()[:5_000_000], page.url, site_key(url))
    except Exception:  # noqa: BLE001
        return None
    return {"title": pg["title"], "canonical": pg["canonical"], "meta_robots": pg["meta_robots"],
            "main_words": pg["facts"].get("main_words"), "internal_links": len({lk.url for lk in pg["links"] if lk.internal})}


def _raw(conn, site, urls: list[str]) -> dict:
    """What the crawler read without JavaScript for these pages (latest crawl)."""
    from . import checks

    crawl = checks.latest_crawl(conn, site["id"]) if conn is not None else None
    if crawl is None:
        return {}
    out = {}
    for u in urls:
        r = conn.execute("""SELECT s.title, s.canonical, s.meta_robots, s.facts, s.internal_links_out FROM crawl_snapshots s
                            JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ? AND p.url = ?""", (crawl["id"], u)).fetchone()
        if r is not None:
            out[u] = {"title": r["title"], "canonical": r["canonical"], "meta_robots": r["meta_robots"],
                      "main_words": json.loads(r["facts"] or "{}").get("main_words"), "internal_links": r["internal_links_out"]}
    return out


def _axe(page) -> dict:
    """axe-core's WCAG 2.0-2.2 A/AA rules on the open page (the 2.2 tap-target rule switched on). Never raises."""
    try:
        if not AXE_FILE.exists():
            return {"error": "axe-core is not installed with this copy of the tool"}
        page.evaluate(AXE_FILE.read_text(encoding="utf-8") + "\n;void 0")  # runs even under a strict CSP
        return {"version": AXE_VERSION, "violations": page.evaluate(AXE_RUN, AXE_TAGS)}
    except Exception as exc:  # noqa: BLE001  (a page that breaks axe still gets its screenshots)
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}


def _count(values) -> dict:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def capture(conn: sqlite3.Connection, site: sqlite3.Row, *, urls: list[str] | None = None, max_pages: int = 8,
            progress=None, timeout_ms: int = 45_000) -> dict:
    """Open each key page on a phone and a desktop screen, save screenshots and measure what visitors see.
    One page failing never stops the run. Writes data_dir()/visual/<site>/facts.json and returns it."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise VisualError('Screenshots need the render extra: pip install -e ".[render]" then playwright install chromium') from None
    from . import audit
    from .crawler import normalize_url

    name = site["name"]
    targets = [normalize_url(u) or u for u in urls] if urls else pick_pages(conn, site, max_pages)
    targets = list(dict.fromkeys(u for u in targets if u))[:max(1, max_pages if not urls else len(urls))]
    out = site_dir(name)
    # Launch Mode: the real address does not exist yet; open the same pages on the preview (saved under the real
    # addresses, like the crawl and the speed test), and say so when the preview is stopped
    from . import launch, speed

    preview = launch.preview_for(site)
    if preview:
        chk = launch.check_preview(preview)
        if not chk["ok"]:
            raise VisualError(f"Launch Mode: the preview is not running. {chk['error']}")

    def opened(url: str) -> str:
        return speed._on_preview(url, site["base_url"], preview) if preview else url
    with _jobs_lock:
        _jobs[name] = {"running": True, "started_at": utcnow(), "done": 0, "total": len(targets), "current": None}
    started = [0]

    def one_browser(share: list[tuple[int, str]]) -> list[tuple[int, dict]]:
        """Capture some of the pages in a browser of its own (Playwright's sync API works per thread)."""
        got = []
        with sync_playwright() as p:
            browser = _launch(p)
            try:
                lab = browser.new_page()
                lab.set_content("<!doctype html><html><body></body></html>")
                for k, (i, url) in enumerate(share):
                    if k:
                        time.sleep(PAUSE_S)
                    with _jobs_lock:
                        started[0] += 1
                        _jobs[name].update(current=url, done=started[0] - 1)
                        n = started[0]
                    if progress:
                        progress(n, len(targets), url)
                    entry: dict = {"url": url, "path": _path(url), "slug": _slug(url), "viewports": {}}
                    for vp in ("mobile", "desktop"):
                        for attempt in (1, 2):  # one retry: slow sites and crashed tabs often work the second time
                            if not browser.is_connected():  # the browser itself crashed: start a new one
                                browser = _launch(p)
                                lab = browser.new_page()
                                lab.set_content("<!doctype html><html><body></body></html>")
                            try:
                                entry["viewports"][vp] = _measure(browser, lab, opened(url), vp, out, entry["slug"],
                                                                  timeout_ms * attempt)
                                break
                            except Exception as exc:  # a timeout or a crashed tab: note it, go on
                                entry["viewports"][vp] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                    got.append((i, entry))
            finally:
                browser.close()
        return got

    try:
        # Two pages at a time (two browsers): about half the time on slow or heavy sites, and still polite (each
        # browser pauses between its pages). One browser for a single page.
        workers = max(1, min(CAPTURE_WORKERS, len(targets)))
        shares = [[(i, u) for i, u in enumerate(targets) if i % workers == w] for w in range(workers)]
        if workers == 1:
            done = one_browser(shares[0])
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scc-shots") as pool:
                done = [x for part in pool.map(one_browser, shares) for x in part]
        pages = [e for _, e in sorted(done, key=lambda t: t[0])]
        raw = _raw(conn, site, [pg["url"] for pg in pages])
        for pg in pages:
            pg["raw"] = raw.get(pg["url"])
        data = {"site": name, "base_url": site["base_url"], "captured_at": utcnow(), "pages": pages}
        _write(out / "facts.json", data)
        audit.log(conn, "visual.capture", site_id=site["id"],
                  detail={"pages": len(pages), "errors": sum(1 for pg in pages for v in pg["viewports"].values() if v.get("error"))})
        return data
    finally:
        with _jobs_lock:
            _jobs[name] = {"running": False, "finished_at": utcnow(), "done": started[0], "total": len(targets)}


def capture_in_background(site_name: str, *, urls: list[str] | None = None, max_pages: int = 8,
                          review: bool = False, reviewer: str = "local") -> bool:
    """Start a capture in a thread (the dashboard polls status). False when one is already running for this site."""
    from . import db, sites

    with _jobs_lock:
        if (_jobs.get(site_name) or {}).get("running"):
            return False
        _jobs[site_name] = {"running": True, "started_at": utcnow(), "done": 0, "total": None, "current": None}

    def work() -> None:
        conn = db.connect()
        try:
            site = sites.get_site(conn, site_name)
            data = capture(conn, site, urls=urls, max_pages=max_pages)
            views = [v for pg in data.get("pages") or [] for v in (pg.get("viewports") or {}).values()]
            if views and all(v.get("error") for v in views):  # nothing to review: say why instead of finishing quietly
                raise VisualError(f"none of the {len(data['pages'])} pages could be opened ({views[0]['error'][:160]})")
            if review:  # then a designer's look at the screenshots: the local model (free) unless Claude is chosen
                from . import audit_report

                with _jobs_lock:
                    _jobs[site_name] = {"running": True, "started_at": utcnow(), "step": "design review"}
                out = audit_report.design_review_by(conn, site, reviewer)
                with _jobs_lock:
                    _jobs[site_name] = {"running": False, "finished_at": utcnow(),
                                        **({"error": f"design review: {out['error']}"} if out.get("error") else {})}
        except Exception as exc:
            msg = str(exc) if isinstance(exc, VisualError) else f"{type(exc).__name__}: {exc}"
            with _jobs_lock:
                _jobs[site_name] = {"running": False, "finished_at": utcnow(), "error": msg[:300]}
        finally:
            conn.close()

    threading.Thread(target=work, name=f"scc-visual-{site_name}", daemon=True).start()
    return True


def is_fresh(conn: sqlite3.Connection, site) -> bool:
    """True when a capture exists and was made after the latest finished crawl."""
    data = facts(site["name"])
    if not data or not data.get("pages"):
        return False
    row = conn.execute("SELECT MAX(finished_at) AS f FROM crawl_runs WHERE site_id = ? AND status = 'done'",
                       (site["id"],)).fetchone()
    last = row["f"] if row else None
    return not last or str(data.get("captured_at") or "") >= str(last)


def ensure_fresh(conn: sqlite3.Connection, site, *, max_pages: int = 8, wait_s: int = 900) -> dict:
    """Make sure the UI/UX review has screenshots from after the latest crawl: wait for a capture that is already
    running, else capture now. Never raises; returns {"captured": bool, "fresh": bool, "error": str|None}."""
    name = site["name"]
    waited = 0.0
    while status(name).get("running") and waited < wait_s:
        time.sleep(2)
        waited += 2
    if is_fresh(conn, site):
        return {"captured": False, "fresh": True, "error": None}
    try:
        capture(conn, site, max_pages=max_pages)
        return {"captured": True, "fresh": True, "error": None}
    except VisualError as exc:
        return {"captured": False, "fresh": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001  (the report still works without screenshots)
        return {"captured": False, "fresh": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


# --------------------------------------------------------------------------- findings from the measured facts

def _ok(pg: dict, vp: str) -> dict | None:
    v = (pg.get("viewports") or {}).get(vp) or {}
    if v.get("error") or not v.get("viewport") or (v.get("status") or 200) >= 400:  # error pages are not judged
        return None
    return v


def _shot(name: str, pg: dict, vp: str, kind: str = "first") -> str | None:
    v = _ok(pg, vp)
    f = v and (v.get("screenshots") or {}).get(kind)
    return str(site_dir(name, create=False) / f) if f else None


def _money(path: str) -> bool:
    from .checks import MONEY_PATH

    return path == "/" or bool(MONEY_PATH.search(path) or PRICE_PATH.search(path) or BOOKING_PATH.search(path))


def _label(text: str) -> str:
    """A form question's label without the "(required)" / "*" marker, shortened."""
    t = re.sub(r"\(required\)|\*", "", text or "", flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" :")
    return t[:40] + ("…" if len(t) > 40 else "")


def _ratio(fg, bg) -> float:
    """WCAG contrast ratio of two [r, g, b, a] colours (a see-through text colour is blended onto the background)."""
    def lum(c):
        def ch(v):
            v = v / 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])
    try:
        a = float(fg[3]) if len(fg) > 3 else 1.0
        f = [fg[i] * a + bg[i] * (1 - a) for i in range(3)]
        hi, lo = sorted((lum(f), lum(bg)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)
    except (TypeError, IndexError, ValueError):
        return 0.0


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# axe rule -> the audit's own check code (so a problem Lighthouse already reported is not listed twice)
AXE_CODES = {"color-contrast": "a11y_contrast", "image-alt": "a11y_image_alt", "link-name": "a11y_link_name",
             "button-name": "a11y_button_name", "label": "a11y_form_labels", "select-name": "a11y_form_labels",
             "html-has-lang": "a11y_page_language", "html-lang-valid": "a11y_page_language",
             "heading-order": "a11y_heading_order", "target-size": "a11y_tap_targets"}
AXE_SEVERITY = {"critical": "high", "serious": "medium", "moderate": "low", "minor": "low"}
AXE_LEVEL = {"wcag2a": "A", "wcag21a": "A", "wcag2aa": "AA", "wcag21aa": "AA", "wcag22aa": "AA"}


def _robots_noindex(v: str | None) -> bool:
    return "noindex" in (v or "").lower() or "none" in [x.strip() for x in (v or "").lower().split(",")]


def js_findings(data: dict | None, name: str) -> list[dict]:
    """Compare each key page as the crawler read it (raw HTML) with the rendered page (after JavaScript)."""
    text_pages, link_pages, head = [], [], []
    for pg in (data or {}).get("pages") or []:
        v, raw = _ok(pg, "mobile"), pg.get("raw")
        ren = (v or {}).get("rendered")
        if not raw or not ren:
            continue
        rw, rr = raw.get("main_words") or 0, ren.get("main_words") or 0
        if rr - rw >= 150 and rw < rr / 2:
            text_pages.append((pg, rw, rr))
        rl, ll = raw.get("internal_links") or 0, ren.get("internal_links") or 0
        if ll - rl >= 10 and rl < ll / 2:
            link_pages.append((pg, rl, ll))
        if (raw.get("canonical") or None) != (ren.get("canonical") or None):
            head.append((pg, "canonical", raw.get("canonical") or "none", ren.get("canonical") or "none"))
        if _robots_noindex(raw.get("meta_robots")) != _robots_noindex(ren.get("meta_robots")):
            head.append((pg, "robots", raw.get("meta_robots") or "none", ren.get("meta_robots") or "none"))
    out = []
    why_ai = ("The crawlers behind ChatGPT, Claude and Perplexity do not run JavaScript, so they see the page without "
              "it; Google does run it, but later and not always completely.")
    if text_pages:
        home = any(pg["path"] in ("/", "") for pg, _, _ in text_pages)
        ex = "; ".join(f"{pg['path']}: {rw} words without JavaScript, {rr} with it" for pg, rw, rr in text_pages[:3])
        out.append({"code": "js_only_content", "area": "seo", "severity": "high" if home or len(text_pages) >= 3 else "medium",
                    "effort": "high", "title": f"Most of the text only appears after JavaScript ({len(text_pages)} key "
                    f"page{'s' if len(text_pages) != 1 else ''})", "found": ex + ".", "why": why_ai,
                    "fix": ["Render the main text on the server (server-side rendering or static generation), so it is in "
                            "the HTML the server sends.", "Then check the page with JavaScript switched off."],
                    "urls": [pg["url"] for pg, _, _ in text_pages], "screenshot": _shot(name, text_pages[0][0], "mobile"),
                    "source": "auto"})
    if link_pages:
        ex = "; ".join(f"{pg['path']}: {rl} links without JavaScript, {ll} with it" for pg, rl, ll in link_pages[:3])
        out.append({"code": "js_only_links", "area": "seo", "severity": "medium", "effort": "medium",
                    "title": f"Menu or links that only appear after JavaScript ({len(link_pages)} key page"
                    f"{'s' if len(link_pages) != 1 else ''})", "found": ex + ".",
                    "why": why_ai + " Pages reached only through these links may not be found at all.",
                    "fix": ["Put the menu and the main links in the HTML the server sends, as real <a href> links."],
                    "urls": [pg["url"] for pg, _, _ in link_pages], "screenshot": _shot(name, link_pages[0][0], "mobile"),
                    "source": "auto"})
    if head:
        ex = "; ".join(f"{pg['path']}: {what} {a} in the HTML, {b} after JavaScript" for pg, what, a, b in head[:3])
        out.append({"code": "js_changes_head", "area": "seo", "severity": "high", "effort": "medium",
                    "title": "JavaScript changes the canonical or robots tag", "found": ex + ".",
                    "why": "Search engines may use either version, so the page can be indexed under the wrong address, "
                           "or dropped from or kept in Google against your wishes.",
                    "fix": ["Send the final canonical and robots tags in the HTML from the server; do not change them "
                            "with scripts."],
                    "urls": list(dict.fromkeys(pg["url"] for pg, *_ in head)), "screenshot": None, "source": "auto"})
    return out


def parity_findings(data: dict | None, name: str) -> list[dict]:
    """Google indexes the phone version of a page: text, links and head tags that only the desktop version has
    are missing from Google. Compares the rendered page (after JavaScript) on both screens; content that is only
    hidden with CSS on phones is still in the page and is not counted."""
    text, links, head = [], [], []
    for pg in (data or {}).get("pages") or []:
        m, d = ((_ok(pg, vp) or {}).get("rendered") for vp in ("mobile", "desktop"))
        if not m or not d:
            continue
        mw, dw = m.get("main_words") or 0, d.get("main_words") or 0
        if dw - mw >= 150 and mw < 0.7 * dw:
            text.append((pg, mw, dw))
        ml, dl = m.get("internal_links") or 0, d.get("internal_links") or 0
        if dl - ml >= 10 and ml < 0.6 * dl:
            links.append((pg, ml, dl))
        if (m.get("canonical") or None) != (d.get("canonical") or None):
            head.append((pg, "canonical", m.get("canonical") or "none", d.get("canonical") or "none"))
        if _robots_noindex(m.get("meta_robots")) != _robots_noindex(d.get("meta_robots")):
            head.append((pg, "robots", m.get("meta_robots") or "none", d.get("meta_robots") or "none"))
    why = ("Google ranks the phone version of every page (mobile-first indexing): what only the desktop version "
           "has does not count, for phone and desktop searches alike.")
    s = lambda n: "s" if n != 1 else ""  # noqa: E731
    out = []
    if text:
        home = any(pg["path"] in ("/", "") for pg, *_ in text)
        out.append({"code": "mobile_missing_content", "area": "seo", "severity": "high" if home or len(text) >= 3 else "medium",
                    "effort": "medium", "title": f"Text missing on the phone version ({len(text)} key page{s(len(text))})",
                    "found": "; ".join(f"{pg['path']}: {mw:,} words on a phone, {dw:,} on a computer"
                                       for pg, mw, dw in text[:3]) + ".",
                    "why": why,
                    "fix": ["Serve the same text to phones and computers; to save space on phones, collapse sections "
                            "(accordions, tabs) instead of leaving them out."],
                    "urls": [pg["url"] for pg, *_ in text], "screenshot": _shot(name, text[0][0], "mobile"),
                    "source": "auto"})
    if links:
        out.append({"code": "mobile_missing_links", "area": "seo", "severity": "medium", "effort": "medium",
                    "title": f"Fewer links on the phone version ({len(links)} key page{s(len(links))})",
                    "found": "; ".join(f"{pg['path']}: {ml:,} links to other pages on a phone, {dl:,} on a computer"
                                       for pg, ml, dl in links[:3]) + ".",
                    "why": why + " Often the phone menu is only built when tapped, so Google never sees its links.",
                    "fix": ["Put the full menu in the phone page as normal <a href> links (hidden until tapped is fine; "
                            "built only when tapped is not).", "Keep footer and in-text links on phones too."],
                    "urls": [pg["url"] for pg, *_ in links], "screenshot": _shot(name, links[0][0], "mobile"),
                    "source": "auto"})
    if head:
        out.append({"code": "mobile_head_differs", "area": "seo", "severity": "high", "effort": "low",
                    "title": "The phone version has a different canonical or robots tag",
                    "found": "; ".join(f"{pg['path']}: {what} {a} on a phone, {b} on a computer"
                                       for pg, what, a, b in head[:3]) + ".",
                    "why": why + " So Google uses the phone version's tag.",
                    "fix": ["Send the same canonical and robots tags to every screen size."],
                    "urls": list(dict.fromkeys(pg["url"] for pg, *_ in head)), "screenshot": None, "source": "auto"})
    return out


def consent_findings(data: dict | None, name: str) -> list[dict]:
    """Site-wide (consent is set once for the whole site): reported once, with the pages where it was seen."""
    seen = [(pg, (_ok(pg, "desktop") or {}).get("consent")) for pg in (data or {}).get("pages") or []]
    seen = [(pg, c) for pg, c in seen if isinstance(c, dict)]
    out = []
    tracked = [(pg, c) for pg, c in seen if c.get("beacons") or c.get("cookies")]
    note = (" This is a technical observation, not legal advice: it matters for visitors from the EU and UK (GDPR and "
            "the ePrivacy rules) and from US states with privacy laws.")
    if tracked:
        names = sorted({b for _, c in tracked for b in c.get("beacons") or {}})
        cookies = sorted({k for _, c in tracked for k in c.get("cookies") or []})
        banner = any(c.get("banner") for _, c in seen)
        what = ", ".join(names) or "tracking"
        out.append({
            "code": "tracking_before_consent", "area": "conversion", "severity": "medium", "effort": "medium",
            "title": ("Tracking starts before visitors answer the cookie banner" if banner
                      else "Tracking runs and there is no cookie banner"),
            "found": (f"On the first load of {len(tracked)} of {len(seen)} key pages, before any click: "
                      + (f"data sent to {what}" if names else "no data sent yet")
                      + (f"; tracking cookies set: {', '.join(cookies[:8])}" if cookies else "") + "."),
            "why": "Analytics and advertising cookies need the visitor's consent first in the EU and UK, and data "
                   "sent before consent cannot be taken back." + note,
            "fix": ["Load analytics and ad tags only after consent: use the blocking feature of your consent tool, or "
                    "Google Consent Mode v2 with everything set to 'denied' until the visitor agrees.",
                    "Then reload the site in a private window and check that no tracking cookie appears before you click."],
            "urls": [pg["url"] for pg, _ in tracked], "screenshot": _shot(name, tracked[0][0], "desktop"), "source": "auto"})
    for pg, c in seen:
        btns = c.get("buttons") or []
        texts = [b.get("text") or "" for b in btns]
        if c.get("banner") and any(ACCEPT_WORDS.search(t) for t in texts):
            rejects = [b for b in btns if REJECT_WORDS.search(b.get("text") or "")]
            if not rejects:
                out.append({
                    "code": "consent_no_reject", "area": "conversion", "severity": "low", "effort": "low",
                    "title": "The cookie banner has no 'Reject' on its first screen",
                    "found": f"On {pg['path']} the banner offers: {', '.join(repr(t) for t in texts if t)[:200]}.",
                    "why": "European regulators expect rejecting cookies to be as easy as accepting them (one click, a "
                           "button of equal weight)." + note,
                    "fix": ["Add a 'Reject all' button next to 'Accept all', in the same size and style."],
                    "urls": [pg["url"]], "screenshot": _shot(name, pg, "desktop"), "source": "auto"})
            break  # the banner is the same on every page: judge it once
    # A banner asks visitors, but do the Google tags hear the answer? (Consent Mode v2, needed for Google Ads
    # audiences and conversions from the EEA and UK since March 2024.)
    modes = [(pg, g, consent_mode(g)) for pg, c in seen if c.get("banner") for g in c.get("google_gcd") or []]
    modes = [(pg, g, m) for pg, g, m in modes if m]
    if modes and not any(m["v2"] for *_, m in modes):
        pg, gcd, m = modes[0]
        v1 = any(x["v1"] for *_, x in modes)
        out.append({
            "code": "consent_mode_v2_missing", "area": "conversion", "severity": "low", "effort": "low",
            "title": ("The cookie banner does not pass the v2 consent signals to Google" if v1
                      else "The cookie banner does not tell Google's tags the visitor's choice (Consent Mode)"),
            "found": (f"On {pg['path']} the Google tags report "
                      + ", ".join(f"{k} {'not set' if v == 'l' else 'set'}" for k, v in m["signals"].items())
                      + f" (gcd={gcd})."),
            "why": "Without Consent Mode v2 (ad_user_data and ad_personalization), Google Ads cannot use data from "
                   "EEA and UK visitors for remarketing audiences and conversion measurement, and Google Analytics "
                   "cannot model the visitors who decline." + note,
            "fix": ["Turn on Google Consent Mode v2 in the consent tool (most have a Google Consent Mode switch), or "
                    "add gtag('consent', 'default', {...}) with all four signals before the Google tag loads and "
                    "gtag('consent', 'update', {...}) when the visitor chooses.",
                    "Check: reload in a private window and look for gcd= in the google-analytics.com/g/collect "
                    "request; its letters should no longer be 'l'."],
            "urls": [pg["url"]], "screenshot": _shot(name, pg, "desktop"), "source": "auto"})
    return out


def axe_summary(data: dict | None) -> dict:
    """How many pages axe checked (phone screen) and with which version; used for the report's method note."""
    pages = [pg for pg in (data or {}).get("pages") or [] if isinstance(_ok(pg, "mobile"), dict)
             and isinstance(_ok(pg, "mobile").get("axe"), dict) and "violations" in _ok(pg, "mobile")["axe"]]
    return {"pages": len(pages), "version": AXE_VERSION if pages else None}


def axe_findings(data: dict | None) -> list[dict]:
    """One finding per axe rule that failed, across the checked pages (worst first)."""
    by_rule: dict[str, dict] = {}
    checked = 0
    for pg in (data or {}).get("pages") or []:
        v = _ok(pg, "mobile")
        axe = (v or {}).get("axe") or {}
        if "violations" not in axe:
            continue
        checked += 1
        for x in axe["violations"]:
            r = by_rule.setdefault(x["id"], {**x, "urls": [], "elements": 0, "examples": [],
                                             "shot": (v.get("screenshots") or {}).get("first")})
            r["urls"].append(pg["url"])
            r["elements"] += int(x.get("nodes") or 0)
            r["examples"] += [t for t in x.get("targets") or [] if t not in r["examples"]][:3 - len(r["examples"])]
    out = []
    for rid, r in by_rule.items():
        crit = sorted({f"{t[4]}.{t[5]}.{t[6:]}" for t in r.get("tags") or [] if re.fullmatch(r"wcag\d{3,}", t)})
        level = next((AXE_LEVEL[t] for t in r.get("tags") or [] if t in AXE_LEVEL), "A/AA")
        wcag = f"WCAG {', '.join(crit)} (level {level})" if crit else f"WCAG level {level}"
        n = len(r["urls"])
        sev = AXE_SEVERITY.get(r.get("impact") or "", "low")
        out.append({
            "code": AXE_CODES.get(rid, f"axe_{rid.replace('-', '_')}"), "area": "accessibility", "severity": sev,
            "effort": "low" if r["elements"] <= 5 else "medium",
            "title": f"{r['help']} ({n} of {checked} page{'s' if checked != 1 else ''})",
            "found": (f"axe-core found {r['elements']} element(s) on {n} page(s) checked on a phone screen. {wcag}."
                      + (f" For example: {'; '.join(r['examples'])}." if r["examples"] else "")),
            "why": {"high": "Some visitors cannot use this part of the page at all (screen readers, keyboard only).",
                    "medium": "It makes the page hard to use for people with disabilities, and it is a common item "
                              "in accessibility complaints."}.get(sev, "It makes the page a little harder to use "
                                                                    "for some visitors."),
            "fix": [f"Fix each listed element: {r['help'].rstrip('.')}.", f"How to fix it (Deque): {r.get('url')}"],
            "urls": r["urls"], "screenshot": r.get("shot"), "source": "auto"})
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    out.sort(key=lambda f: (order[f["severity"]], -len(f["urls"])))
    return out


def _profile_enquiry(conn: sqlite3.Connection | None, site) -> bool | None:
    """From the site's business profile: True/False when it says what visitors should do, else None."""
    from . import business

    try:
        if isinstance(site, str):
            if conn is None:
                return None
            from . import sites

            site = sites.get_site(conn, site)
        return business.enquiry_site(business.fields_for(site))
    except Exception:  # noqa: BLE001  (no profile: guess from the pages, as before)
        return None


def findings(conn: sqlite3.Connection | None, site) -> list[dict]:
    """Turn the latest capture into findings (most serious first). `site` is a site row or a site name."""
    name = site if isinstance(site, str) else site["name"]
    data = facts(name)
    if not data:
        return []
    pages = data.get("pages") or []
    out: list[dict] = []

    def add(code, area, severity, effort, title, found, why, fix, urls, screenshot):
        out.append({"code": code, "area": area, "severity": severity, "effort": effort, "title": title, "found": found,
                    "why": why, "fix": fix, "urls": urls, "screenshot": screenshot, "source": "auto"})

    mobile = [(pg, _ok(pg, "mobile")) for pg in pages if _ok(pg, "mobile")]
    desktop = [(pg, _ok(pg, "desktop")) for pg in pages if _ok(pg, "desktop")]
    # A site whose next step is an appointment: a booking-type link or button, or a booking page, and no shop buttons.
    booking_site = (any(c.get("booking") for _, v in mobile + desktop for c in v.get("ctas") or [])
                    or any(v.get("nav", {}).get("booking_index") for _, v in desktop)
                    or any(BOOKING_ONLY.search(pg["path"]) for pg in pages)) \
        and not any(v.get("shop_buttons") for _, v in mobile + desktop)

    # 1. No call to action on the first phone screen. A visible, uncovered booking/contact/call button counts, and so
    #    does the top of a form (the booking page itself). A small text link alone is reported but not as "none".
    #    Money pages (home, pricing, services) weigh more.
    #    Sites with no booking/contact/call link on any captured page (docs, blogs) are not judged here.
    site_has_ctas = any(v.get("business_ctas", v.get("ctas") or v.get("first_cta_y") is not None)  # older captures
                        for _, v in mobile + desktop)
    # ...and only where the next step is a booking, a call or an enquiry (not a publisher, a shop or a docs site)
    enquiry_site = (any(c.get("booking") or str(c.get("href") or "").startswith("tel:")
                        for _, v in mobile + desktop for c in v.get("ctas") or [])
                    or any(v.get("nav", {}).get("booking_index") for _, v in desktop)
                    or any(BOOKING_ONLY.search(pg["path"]) for pg in pages))
    # The business profile, when filled in, decides: a publisher or a shop is never told to add a booking button,
    # and a salon is judged even when its pages hide the booking link well.
    known = _profile_enquiry(conn, site)
    if known is not None:
        enquiry_site = site_has_ctas = known
        booking_site = booking_site and known
    site_has_ctas = site_has_ctas and enquiry_site
    missing, money_missing = [], False
    for pg, v in (mobile if site_has_ctas else []):
        vh = v["viewport"][1]
        clear = [c for c in v.get("ctas") or [] if not c.get("covered_by")]
        form_top = any(f.get("in_first_screen") and f.get("questions", 0) >= 2 for f in v.get("forms") or [])
        if form_top or any(c.get("button_like") or c.get("in_header") for c in clear):
            continue
        covered = sorted((c for c in v.get("ctas") or [] if c.get("covered_by")),
                         key=lambda c: (not c.get("booking"), not c.get("button_like"), c["y"]))
        notes = []
        if clear:
            notes.append(f"only a small text link, “{clear[0]['text'][:40]}”")
        if covered:
            notes.append(f"“{covered[0]['text'][:40] or covered[0]['href']}” is there but covered by the "
                         f"{covered[0]['covered_by'].replace('_', ' ')}")
        if not notes:
            notes.append(f"the first one is {v['first_cta_y']:,} px down ({v['first_cta_y'] / vh:.1f} screens)"
                         if v.get("first_cta_y") is not None else "none anywhere on the page")
        missing.append((pg, "; ".join(notes)))
        money_missing = money_missing or _money(pg["path"])
    if missing:
        add("no_cta_first_screen_mobile", "conversion", "high" if money_missing else "medium", "low",
            "No booking or contact button on the first phone screen",
            f"On {len(missing)} of {len(mobile)} pages a phone visitor (390×844) sees no clear booking, contact or call "
            "button before scrolling: " + "; ".join(f"{pg['path']} ({note})" for pg, note in missing[:8]) + ".",
            "Most phone visitors decide on the first screen. If the next step is not visible there, many leave without "
            "looking for it.",
            ["Add one clear button for the main next step (book, call, ask for a quote) inside the first screen of each "
             "key page, under the headline.",
             "Make it look like a button (solid colour, at least 44 px tall), not a text link.",
             "Keep cookie banners and fixed bars from covering it (see the related finding)."],
            [pg["url"] for pg, _ in missing], _shot(name, missing[0][0], "mobile"))

    # 2. Fixed layers (cookie banner, pop-up, chat, bottom bars; not the normal header) covering the first phone screen.
    #    15%+ is noticeable, 25%+ or covering the main button is serious.
    worst = []
    for pg, v in mobile:
        layers = [o for o in v.get("overlays") or [] if o["kind"] != "header" and o["coverage_pct"] >= 1]
        total = round(sum(o["coverage_pct"] for o in layers), 1)
        covers_cta = any(c.get("covered_by") and c["covered_by"] != "header" for c in v.get("ctas") or [])
        if total >= 15 or covers_cta:
            worst.append((total, pg, layers, covers_cta))
    if worst:
        worst.sort(key=lambda w: -w[0])
        total, pg, layers, _ = worst[0]
        kinds = ", ".join(f"{o['kind'].replace('_', ' ')} {o['coverage_pct']:.0f}%" for o in sorted(layers, key=lambda o: -o["coverage_pct"]))
        any_cta = any(w[3] for w in worst)
        add("overlay_covers_first_screen", "ux", "high" if total >= 25 or any_cta else "medium", "low",
            "Banners and fixed bars cover the first phone screen",
            f"On {_plural(len(worst), 'page')} fixed layers cover up to {total:.0f}% of the first phone screen "
            f"(worst: {pg['path']} — {kinds})." + (" They cover the main button." if any_cta else ""),
            "A visitor's first view is the brand's first impression; a large banner hides the headline and the next step, "
            "and many people leave instead of dismissing it.",
            ["Make the cookie notice a slim bar (one line plus an OK button), at most about 10–15% of a phone screen.",
             "Show any sign-up pop-up only after real engagement (e.g. 30 seconds or half the page), never on arrival.",
             "Check that no fixed bar sits on top of the main button."],
            [w[1]["url"] for w in worst], _shot(name, pg, "mobile"))

    # 3. A shopping-cart bar or icon fixed on screen on a site whose next step is a booking, not a purchase.
    carts = [(pg, o, vp) for vp, group in (("mobile", mobile), ("desktop", desktop)) for pg, v in group
             for o in v.get("overlays") or [] if o["kind"] == "commerce"]
    if carts and booking_site:
        pg, o, vp = next(((pg, o, vp) for pg, o, vp in carts if vp == "mobile"), carts[0])
        pages_with = sorted({c[0]["path"] for c in carts})
        vw, vh = _ok(pg, vp)["viewport"]
        share = 100 * min(o["rect"][2], vw) * min(o["rect"][3], vh) / (vw * vh)
        shape = "bar" if o["rect"][2] >= vw * 0.8 else "button"
        add("commerce_bar_on_service_site", "conversion", "medium", "low",
            "Shopping-cart bar on a site that takes appointments",
            f"A fixed shopping-cart {shape} ({o['rect'][2]}×{o['rect'][3]} px, {share:.0f}% of the {vp} screen"
            + (" at the bottom" if o.get("at_bottom") else "") + f") shows on {_plural(len(pages_with), 'captured page')}, "
            "while the site's next step is booking an appointment.",
            "An empty cart on a service site looks unfinished, takes screen space from the booking button, and suggests "
            "the visitor should buy something online.",
            ["If nothing is sold online, turn the cart off in the site builder (on Squarespace: hide the cart in the "
             "site styles / Style Editor, or remove commerce pages; other builders: header or shop settings).",
             "If you do sell online, keep the cart in the header instead of a full-width bar."],
            sorted({c[0]["url"] for c in carts}), _shot(name, pg, vp))

    # 4. Text over a photo, and header text, with low contrast against what is really behind it (measured on the
    #    pixels with all text hidden). WCAG asks 4.5:1 (3:1 for large text). Over a photo we flag when the median is
    #    below that, or when a quarter or more of the text area is (parts of the letters vanish into the picture).
    weak: dict[str, list] = {"picture": [], "plain": []}
    # Plain text (a solid bar behind it) passing clearly on the other screen size, in the same colour: a low reading
    # on this one caught something else in the screenshot (a bar sliding in, an overlay), not what visitors read.
    passes = {(pg["url"], b["text"][:40], tuple(b.get("color") or ())) for vp, group in (("mobile", mobile),
              ("desktop", desktop)) for pg, v in group for b in v.get("over_image") or []
              if b.get("over") == "plain" and (b.get("contrast") or {}).get("samples")
              and b["contrast"]["median"] >= max(b["contrast"]["need"] * 1.5, 7)}
    for vp, group in (("mobile", mobile), ("desktop", desktop)):
        for pg, v in group:
            for b in v.get("over_image") or []:
                c = b.get("contrast") or {}
                if not c.get("samples"):
                    continue
                kind = b.get("over", "picture")
                if kind == "plain" and (pg["url"], b["text"][:40], tuple(b.get("color") or ())) in passes:
                    continue
                if kind == "plain" and b.get("css_bg") and b.get("color") \
                        and _ratio(b["color"], b["css_bg"]) >= c["need"]:
                    continue  # the page's own colours pass; the screenshot read something passing over it
                if c["median"] < c["need"] or (kind == "picture" and c["below_pct"] >= 25):
                    weak[kind].append((c["median"], pg, vp, b, c))

    def describe(rows):
        rows.sort(key=lambda w: (w[0], -w[4]["below_pct"]))
        seen, items = set(), []
        for med, pg, vp, b, c in rows:
            key = (b["text"][:40], vp)
            if key in seen:
                continue
            seen.add(key)
            items.append(f"“{b['text'][:50]}” on {pg['path']} ({vp}, {b['size']} px): {med:.2f}:1 typical, "
                         f"{c['p10']:.2f}:1 in the weakest tenth, {c['below_pct']:.0f}% of it below {c['need']:g}:1"
                         + ("; busy background" if c.get("busy", 0) >= 0.15 else "")
                         + ("; has a text shadow" if b.get("shadow") else ""))
        return items

    if weak["picture"]:
        items = describe(weak["picture"])
        med0, pg0, vp0, _, _ = weak["picture"][0]
        add("hero_text_over_image", "accessibility", "high" if med0 < 3 else "medium", "low",
            "Text over photos is hard to read",
            f"{_plural(len(items), 'text block')} over pictures lose contrast against the photo: " + "; ".join(items[:6]) + ".",
            "Text that blends into the photo behind it is skipped or misread, on phones in daylight especially; it also "
            "fails WCAG 1.4.3, which some clients and laws require.",
            ["Put a dark (or light) tint over the photo behind the text, e.g. black at 40–60% opacity.",
             "Or move the text off the photo into a solid band, or pick a calmer area of the picture.",
             "Re-check: aim for 4.5:1 (3:1 for large headings) across the whole text, not just on average."],
            sorted({w[1]["url"] for w in weak["picture"]}), _shot(name, pg0, vp0))
    if weak["plain"]:
        items = describe(weak["plain"])
        med0, pg0, vp0, _, _ = weak["plain"][0]
        add("header_text_low_contrast", "accessibility", "high" if med0 < 2 else "medium", "low",
            "Header text is hard to read",
            f"{_plural(len(items), 'text block')} in the header barely stand out from the background: " + "; ".join(items[:6]) + ".",
            "The header is read on every page; text that is nearly the colour of its background looks like a mistake "
            "and fails WCAG 1.4.3.",
            ["Change the text colour (or the bar behind it) so the pair reaches 4.5:1 — check it with any contrast checker.",
             "If the text is not needed (an old tagline), remove it."],
            sorted({w[1]["url"] for w in weak["plain"]}), _shot(name, pg0, vp0))

    # 5. Typefaces: more than 3 families in visible text looks inconsistent (most brands use 1-2).
    #    Families with under 15 characters of visible text are ignored (a stray label is not a design choice).
    typo = []
    for pg, v in desktop or mobile:
        fonts = v.get("fonts") or {}
        fams = {k: n for k, n in fonts.get("families", {}).items() if n >= 15}
        loaded = {f.lower() for f in fonts.get("loaded") or []}
        web = [k for k in sorted(fams, key=lambda k: -fams[k]) if k.lower() in loaded]
        system = [k for k in sorted(fams, key=lambda k: -fams[k]) if k.lower() not in loaded]
        heads = {f for tag in ("h1", "h2", "h3") for f in (fonts.get("headings", {}).get(tag) or {})}
        typo.append((len(fams), pg, web, system, heads))
    if typo:
        typo.sort(key=lambda t: -t[0])
        n, pg, web, system, heads = typo[0]
        all_heads = sorted({f for t in typo for f in t[4]})
        if n >= 4 or len(all_heads) >= 3:
            listed = (f"{_plural(len(web), 'web font')} ({', '.join(web)})" if web else "") + \
                ((", plus " if web else "") + f"{', '.join(system)} from the visitor's computer" if system else "")
            add("too_many_typefaces", "ux", "medium", "medium", "Too many typefaces",
                f"{pg['path']} shows {_plural(n, 'typeface')} in visible text: {listed}"
                + (f"; headings (H1–H3) across the captured pages use {len(all_heads)}: {', '.join(all_heads)}"
                   if len(all_heads) >= 2 else "") + ".",
                "Changing typefaces from section to section makes a site look assembled rather than designed, and each "
                "extra font slows the page.",
                ["Pick one typeface for headings and one for body text (two in total).",
                 "Set them once in the site styles and remove per-block font overrides.",
                 "Use weights (regular, bold) for emphasis instead of new typefaces."],
                [t[1]["url"] for t in typo if t[0] >= 4] or [pg["url"]], _shot(name, pg, "desktop" if desktop else "mobile", "full"))

    # 6. Font files: each is a download before text settles; more than 8 per page is heavy (2 families x 2-3 weights
    #    is 4-6 files).
    files = sorted((((v.get("font_files") or {}).get("count", 0), pg, v) for pg, v in desktop or mobile), key=lambda t: t[0])
    if files and files[-1][0] > 8:
        n, pg, v = files[-1]
        hosts = ", ".join(f"{c} from {h}" + (" (Adobe Fonts)" if "typekit" in h else " (Google Fonts)" if "gstatic" in h else "")
                          for h, c in v["font_files"]["hosts"].items())
        add("too_many_font_files", "performance", "medium" if n > 12 else "low", "medium", "Too many font files",
            f"{pg['path']} downloads {n} font files ({hosts}).",
            "Every font file is another download before the text looks right; on phones this delays the first screen and "
            "can make text jump as fonts swap in.",
            ["Cut the typefaces to two and the weights to the ones you use (often regular and bold).",
             "Remove unused fonts from the font kit (Adobe Fonts project or the site builder's font settings).",
             "Prefer one host (self-host or one provider) and preload the main text font."],
            [p["url"] for c, p, _ in files if c > 8], None)

    # 7/8. Forms: required questions (6+ is long for a first contact; 3-5 is typical) and a reply-time promise.
    #      A form repeated on several pages is one finding listing those pages.
    long_forms, silent = [], []
    for pg, v in desktop or mobile:
        for f in v.get("forms") or []:
            if f.get("questions", 0) >= 3 and (f.get("has_email") or f.get("has_tel") or f.get("has_textarea")):
                if f["required"] >= 6:
                    long_forms.append((pg, f))
                if not f.get("reply_promise"):
                    silent.append(pg)
    if long_forms:
        long_forms.sort(key=lambda x: -x[1]["required"])
        pg, f = long_forms[0]
        others = sorted({p["path"] for p, _ in long_forms} - {pg["path"]})
        add("long_form_required_fields", "conversion", "high" if f["required"] >= 8 else "medium", "low",
            "The enquiry form asks too much",
            f"The form on {pg['path']} has {_plural(f['questions'], 'question')}, {f['required']} of them required "
            f"({', '.join(_label(q['label']) for q in f['fields'] if q['required'] and _label(q['label']))[:400]})."
            + (f" Also long on: {', '.join(others)}." if others else ""),
            "Each required question costs enquiries; a first contact needs a name, a way to reply and what they want. "
            "Details can be asked at the appointment.",
            ["Keep 3–5 questions: name, email or phone, what they need, and preferred date if it is a booking.",
             "Make the rest optional or ask them in the confirmation email.",
             "Say on the button what happens next, e.g. “Request my fitting”."],
            list(dict.fromkeys(p["url"] for p, _ in long_forms)), _shot(name, pg, "desktop", "full"))
    if silent:
        paths = list(dict.fromkeys(p["path"] for p in silent))
        add("no_reply_time_promise", "conversion", "low", "low", "No promise of when you will reply",
            f"Nothing near the enquiry form on {', '.join(paths[:6])} says how soon you answer.",
            "People hesitate to send details into silence; a reply-time promise (“We reply within one working day”) "
            "lifts form completions and cuts duplicate enquiries.",
            ["Add one line by the submit button: “We reply within 1 working day.” (only a promise you keep).",
             "Repeat it in the thank-you message and the confirmation email."],
            list(dict.fromkeys(p["url"] for p in silent)), _shot(name, silent[0], "desktop", "full"))

    # 8b. Form fields: labels that are only placeholder text, email/phone fields without the matching type (wrong
    #     phone keyboard), and personal details without autocomplete (WCAG 1.3.5). One finding each, site-wide.
    field_issues: dict[str, list] = {"placeholder_only": [], "wrong_type": [], "no_autocomplete": []}
    for pg, v in mobile or desktop:
        for f in v.get("forms") or []:
            for q in f.get("fields") or []:
                for key in field_issues:
                    if q.get(key):
                        field_issues[key].append((pg, q))
    form_checks = {
        "placeholder_only": ("form_placeholder_labels", "accessibility", "Form fields labelled only by placeholder text",
                             "The hint inside the box disappears as soon as people type, so they forget what the field "
                             "was for, and some screen readers do not read it as the field's name.",
                             ["Give each field a visible <label> above it; keep the placeholder for an example only."]),
        "wrong_type": ("form_input_types", "conversion", "Email or phone fields show the wrong phone keyboard",
                       "Without type=\"email\" or type=\"tel\" a phone shows the letter keyboard for numbers and hides the "
                       "@ key, and the browser cannot check the address before sending.",
                       ["Use <input type=\"email\"> for email and <input type=\"tel\"> for phone numbers (form builders "
                        "have an Email and a Phone field for this)."]),
        "no_autocomplete": ("form_no_autocomplete", "accessibility", "Name, email or phone fields cannot be filled in automatically",
                            "Without autocomplete the phone cannot offer the visitor's saved name, email and number, so "
                            "every letter is typed by hand; WCAG 2.1 (1.3.5) asks for it on personal details.",
                            ["Add autocomplete=\"name\", \"email\" and \"tel\" to those fields (never autocomplete=\"off\")."]),
    }
    for key, (code, area, title, why, fix) in form_checks.items():
        hits = field_issues[key]
        if not hits:
            continue
        by_page: dict[str, list] = {}
        for pg, q in hits:
            by_page.setdefault(pg["path"], []).append(_label(q.get("label") or "") or q.get("kind") or "a field")
        found = "; ".join(f"{path}: {', '.join(dict.fromkeys(labels))[:160]}" for path, labels in list(by_page.items())[:5]) + "."
        add(code, area, "low", "low", title, found, why, fix,
            list(dict.fromkeys(pg["url"] for pg, _ in hits)), _shot(name, hits[0][0], "mobile", "full"))

    # 9/10. Main menu on desktop: more than 7 top-level items is hard to scan; the booking item should stand out.
    navs = [(v["nav"]["count"], pg, v["nav"]) for pg, v in desktop if (v.get("nav") or {}).get("count")]
    if navs:
        navs.sort(key=lambda n: -n[0])
        count, pg, nav = navs[0]
        if count > 7:
            add("menu_too_many_items", "ux", "medium" if count >= 10 else "low", "medium", "Main menu has too many items",
                f"The desktop menu shows {count} top-level items: {', '.join(nav['items'])}.",
                "Visitors scan a menu in a second or two; past about 7 items they miss the one that matters.",
                ["Group related pages under 4–6 headings.",
                 "Move secondary pages (blog, FAQ) to the footer.",
                 "Keep the booking link last, styled as a button."],
                [pg["url"]], _shot(name, pg, "desktop"))
        idx = nav.get("booking_index")
        # Past the 5th item and not the last one (the usual call-to-action spot), and not styled to stand out.
        if idx and 5 < idx < count and not nav.get("booking_button_like"):
            add("booking_link_buried", "conversion", "medium", "low", "The booking link is buried in the menu",
                f"“{nav['booking_text']}” is item {idx} of {count} in the desktop menu and looks like every other link.",
                "The one action that makes money should be the easiest thing to find in the header.",
                ["Style the booking link as a button (solid colour) at the right end of the header.",
                 "Show it on phones too, outside the collapsed menu."],
                [pg["url"]], _shot(name, pg, "desktop"))
        elif not idx and booking_site and count >= 3:
            add("booking_link_buried", "conversion", "medium", "low", "No booking link in the main menu",
                f"The desktop menu ({', '.join(nav['items'][:12])}) has no booking or appointment item.",
                "The one action that makes money should be the easiest thing to find in the header.",
                ["Add a “Book” item at the right end of the header, styled as a button."],
                [pg["url"]], _shot(name, pg, "desktop"))

    # 11. Picture-led pages (3+ large pictures) whose first picture is below the first phone screen.
    late = []
    for pg, v in mobile:
        if ARTICLE_PATH.search(pg["path"]):
            continue  # an article opens with its text, not a photo
        pics = v.get("pictures") or {}
        vh = v["viewport"][1]
        # What is left of the first screen above bottom layers (cookie banner, bars) that cover it.
        floor = min([o["rect"][1] for o in v.get("overlays") or []
                     if o["kind"] not in ("header",) and o["rect"][1] > vh * 0.4 and o["coverage_pct"] >= 3] + [vh])
        opens_with_form = any(f.get("in_first_screen") and f.get("questions", 0) >= 2 for f in v.get("forms") or [])
        if pics.get("count", 0) >= 3 and pics.get("first_y") is not None and floor - pics["first_y"] < 120                 and not opens_with_form:
            late.append((pg, pics["first_y"], vh, floor))
    if late:
        add("no_image_first_screen", "ux", "medium", "low", "First photo is below the first phone screen",
            "On " + "; ".join(f"{pg['path']} the first photo starts {y:,} px down ({y / vh:.1f} screens)"
                              + (f", under the banner that starts at {floor} px" if floor < vh and y < vh else "")
                              for pg, y, vh, floor in late[:8])
            + ". The first screen shows mostly text and dividers.",
            "On pages that sell something visual, the photo is the hook; a first screen of text looks like a "
            "document and makes people scroll or leave.",
            ["Move a strong photo of what you offer to the top of each of these pages, under a short headline.",
             "Remove spacer and divider blocks above it.",
             "Keep the main button within the same first screen."],
            [w[0]["url"] for w in late], _shot(name, late[0][0], "mobile"))

    # 12. Sideways scrolling on a phone: something is wider than the screen.
    def too_wide(o: dict) -> bool:
        return o.get("scroll_x", 0) > 0 or o.get("layout_width", 0) > (o.get("screen_width") or 10**6) + 2

    wide = [(pg, v["overflow"]) for pg, v in mobile if too_wide(v.get("overflow") or {})]
    if wide:
        def say(o: dict) -> str:
            how = (f"scrolls {o['scroll_x']} px sideways" if o.get("scroll_x") else
                   f"is laid out {o['layout_width']} px wide on a {o['screen_width']} px screen, so it shows zoomed out")
            return how + (" (" + ", ".join(o["offenders"][:3]) + ")" if o.get("offenders") else "")
        add("horizontal_scroll_mobile", "ux", "medium", "low", "Pages scroll sideways on phones",
            "; ".join(f"{pg['path']} {say(o)}" for pg, o in wide[:6]) + ".",
            "Sideways wobble makes a site feel broken on a phone and hides content off the edge.",
            ["Find the element wider than the screen (listed above) and limit it: max-width: 100% for images, tables "
             "and embeds.", "Check long words or URLs; allow them to wrap."],
            [pg["url"] for pg, _ in wide], _shot(name, wide[0][0], "mobile"))

    # 9. what crawlers that do not run JavaScript miss (most AI crawlers): text, links, head tags changed by scripts
    for f in js_findings(data, name):
        out.append(f)

    # 10. consent: tracking before the visitor agrees, and a banner without an equal "Reject"
    out += consent_findings(data, name)

    # 10b. mobile-first indexing: what the phone version lacks compared with the desktop version
    out += parity_findings(data, name)

    # 11. axe-core: WCAG 2.0-2.2 A/AA rules on the phone screen (codes Lighthouse already uses are merged later)
    have = {f["code"] for f in out}
    for f in axe_findings(data):
        if f["code"] not in have:
            shot = f.pop("screenshot", None)
            f["screenshot"] = str(site_dir(name, create=False) / shot) if shot else None
            out.append(f)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    out.sort(key=lambda f: (order[f["severity"]], f["code"]))
    return out


def summary(name: str) -> dict:
    """Short per-page facts for the dashboard and for reviewers."""
    data = facts(name) or {}
    rows = []
    for pg in data.get("pages") or []:
        row = {"url": pg["url"], "path": pg["path"], "screenshots": {}}
        for vp in ("mobile", "desktop"):
            v = (pg.get("viewports") or {}).get(vp) or {}
            if v.get("error"):
                row[vp] = {"error": v["error"]}
                continue
            row["screenshots"][vp] = v.get("screenshots")
            row[vp] = {
                "status": v.get("status"),
                "cta_first_screen": [c["text"] or c["href"] for c in v.get("ctas") or [] if not c.get("covered_by")][:3],
                "cta_covered": [c["text"] or c["href"] for c in v.get("ctas") or [] if c.get("covered_by")][:3],
                "first_cta_y": v.get("first_cta_y"),
                "layers": [{"kind": o["kind"], "coverage_pct": o["coverage_pct"], "height": o["rect"][3]}
                           for o in v.get("overlays") or [] if o["coverage_pct"] >= 1],
                "typefaces": sorted((v.get("fonts") or {}).get("families", {}), key=lambda k: -v["fonts"]["families"][k])[:8],
                "font_files": (v.get("font_files") or {}).get("count"),
                "menu_items": (v.get("nav") or {}).get("count"),
                "booking_menu_position": (v.get("nav") or {}).get("booking_index"),
                "forms": [{"questions": f["questions"], "required": f["required"], "reply_promise": bool(f.get("reply_promise"))}
                          for f in v.get("forms") or []],
                "first_picture_y": (v.get("pictures") or {}).get("first_y"),
                "text_over_picture": [{"text": b["text"][:60], "contrast": (b.get("contrast") or {}).get("median")}
                                      for b in v.get("over_image") or []][:5],
                "lcp": v.get("lcp"),
                "sideways_scroll_px": (v.get("overflow") or {}).get("scroll_x"),
            }
        rows.append(row)
    return {"captured_at": data.get("captured_at"), "pages": rows}


# --------------------------------------------------------------------------- expert (human or Claude) design findings

CHECKLIST = [
    "Hero: in 5 seconds, is it clear what is offered, for whom, where, and what to do next? Is the headline one clear "
    "message (not several slogans)?",
    "Does the design look as premium / trustworthy as what the business sells (photo quality, spacing, alignment)?",
    "Typography consistency: one heading face and one body face, used the same way section to section?",
    "Logo and header: is the logo legible over its background on phone and desktop? Any header text hard to read?",
    "Prices and packages: easy to scan (a table or cards, currency signs, what is included), or run-on centred lines?",
    "Trust: reviews, ratings, recognisable clients, guarantees, real team photos, address/phone visible?",
    "Calls to action: one obvious primary action per screen, consistent wording, looks like a button?",
    "Anything that looks broken, dated or cluttered on the phone screenshots (overlaps, cut-off text, tiny tap targets)?",
]
FORMAT = {"area": "ux | conversion | accessibility | performance", "severity": "critical | high | medium | low",
          "effort": "low | medium | high", "title": "short, plain English", "found": "what you saw, concrete: page path, "
          "screen (mobile/desktop), the exact text or element", "why": "why it costs visitors or trust",
          "fix_steps": ["concrete steps the owner can do"], "urls": ["page URLs"], "screenshot": "screenshot file name"}


def save_findings(name: str, items: list[dict]) -> None:
    """Replace the design findings, keeping the rest of expert.json (the design score sheet)."""
    path = _expert_path(name)
    data = _read(path, {}) or {}
    data.update(site=name, findings=items)
    _write(path, data)


def _expert_path(name: str) -> Path:
    return site_dir(name) / "expert.json"


def expert_findings(name: str) -> list[dict]:
    return (_read(site_dir(name, create=False) / "expert.json", {}) or {}).get("findings", [])


def add_expert_finding(name: str, *, area: str, severity: str, effort: str, title: str, found: str, why: str,
                       fix: list[str], urls: list[str] | None = None, screenshot: str | None = None,
                       recorded_by: str = "mcp") -> dict:
    """Store one design finding that needed judgement (not measurable automatically)."""
    if area not in AREAS:
        raise VisualError(f"area must be one of {', '.join(AREAS)}")
    if severity not in SEVERITIES:
        raise VisualError(f"severity must be one of {', '.join(SEVERITIES)}")
    if effort not in EFFORTS:
        raise VisualError(f"effort must be one of {', '.join(EFFORTS)}")
    title, found, why = (title or "").strip(), (found or "").strip(), (why or "").strip()
    fix = [s.strip()[:500] for s in (fix or []) if s and s.strip()][:10]
    if not title or not found or not fix:
        raise VisualError("A finding needs a title, what was found and at least one fix step.")
    shot = None
    if screenshot:
        fname = Path(str(screenshot)).name
        p = file_path(name, fname)
        if p is None:
            raise VisualError(f"No screenshot named {fname!r} for this site (use a file name from design_review_tasks).")
        shot = str(p)
    path = _expert_path(name)
    data = _read(path, {}) or {}
    items = data.get("findings", [])
    fid = max((f["id"] for f in items), default=0) + 1
    item = {"id": fid, "code": "expert_review", "area": area, "severity": severity, "effort": effort, "title": title[:200],
            "found": found[:3000], "why": why[:1500], "fix": fix, "urls": [str(u)[:500] for u in (urls or [])][:20],
            "screenshot": shot, "source": "expert", "recorded_by": recorded_by, "recorded_at": utcnow()}
    items.append(item)
    save_findings(name, items)
    return item


def remove_expert_finding(name: str, finding_id: int) -> bool:
    path = _expert_path(name)
    data = _read(path, {}) or {}
    items = data.get("findings", [])
    keep = [f for f in items if f["id"] != finding_id]
    if len(keep) == len(items):
        return False
    save_findings(name, keep)
    return True


def save_rubric(name: str, scores: dict, *, verdict: str = "", by: str = "mcp") -> dict:
    """The designer's score sheet (scc.scoring.RUBRIC: 8 points, 0-10 each, with what was seen), kept with the design
    findings in expert.json. A new sheet replaces the old one."""
    from .scoring import RUBRIC_KEYS

    clean = {}
    for k in RUBRIC_KEYS:
        v = scores.get(k)
        saw = ""
        if isinstance(v, dict):
            v, saw = v.get("score"), str(v.get("saw") or v.get("note") or "")
        if isinstance(v, (int, float)):
            clean[k] = {"score": max(0, min(10, round(float(v), 1))), "saw": saw.strip()[:300]}
    if len(clean) < 5:
        raise VisualError("A design score needs at least 5 of the 8 points (0-10 each).")
    path = _expert_path(name)
    data = _read(path, {}) or {}
    if (data.get("rubric") or {}).get("by") == "owner" and by != "owner":
        return data["rubric"]  # the auditor's own score stands until they clear it
    data.update(site=name, rubric={"scores": clean, "verdict": (verdict or "").strip()[:600], "by": by,
                                   "at": utcnow()})
    _write(path, data)
    return data["rubric"]


def set_owner_design_score(name: str, score: int | None, note: str = "") -> dict | None:
    """The auditor's own UI/UX design score (0-100), which overrides any AI score sheet and is not replaced by later
    reviews. None clears it (the next design review grades again)."""
    from .scoring import RUBRIC_KEYS

    path = _expert_path(name)
    data = _read(path, {}) or {}
    if score is None:
        if (data.get("rubric") or {}).get("by") == "owner":
            data.pop("rubric", None)
            _write(path, data)
        return None
    s = max(0, min(100, int(score)))
    data.update(site=name, rubric={"scores": {k: {"score": s / 10, "saw": ""} for k in RUBRIC_KEYS},
                                   "verdict": (note or "").strip()[:600], "by": "owner", "at": utcnow(),
                                   "owner_score": s})
    _write(path, data)
    return data["rubric"]


def rubric(name: str) -> dict | None:
    """The latest design score sheet, or None."""
    return (_read(site_dir(name, create=False) / "expert.json", {}) or {}).get("rubric")


def review_bundle(name: str, *, max_pages: int = 4) -> dict:
    """The first-screen screenshots (phone and desktop) of the key pages, with short facts, for a design review."""
    data = facts(name)
    if not data:
        raise VisualError(f"No screenshots yet for {name!r}. Run: seo visual capture {name}")
    shots, pages = [], []
    summ = {p["url"]: p for p in summary(name)["pages"]}
    for pg in (data.get("pages") or [])[:max_pages]:
        for vp in ("mobile", "desktop"):
            p = _shot(name, pg, vp)
            if p and Path(p).is_file():
                shots.append({"url": pg["url"], "path": pg["path"], "viewport": vp, "file": Path(p).name, "file_path": p})
        pages.append(summ.get(pg["url"]))
    return {"site": name, "captured_at": data.get("captured_at"), "screenshots": shots, "pages": pages,
            "automatic_findings": [{"code": f["code"], "title": f["title"]} for f in findings(None, name)],
            "checklist": CHECKLIST, "finding_format": FORMAT}
