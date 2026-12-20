"""Page speed and Core Web Vitals.

Two sources, same report:
- local Lighthouse (free, no key, runs on this PC with Node + Chromium): lab metrics;
- Google PageSpeed Insights API (free key): the same lab run from Google's servers PLUS
  real-visitor data (CrUX p75 LCP / INP / CLS) when the page has enough traffic.

Thresholds are Google's: LCP good <= 2.5 s, poor > 4 s; CLS good <= 0.1, poor > 0.25;
INP good <= 200 ms, poor > 500 ms. Lab runs have no INP; Total Blocking Time stands in.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import audit, vault
from .config import RUNTIME, browsers_dir, utcnow

PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
PSI_KEY_REF = "psi:key"
CATEGORIES = ("performance", "accessibility", "best-practices", "seo")
TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock


class SpeedError(RuntimeError):
    pass


@dataclass
class SpeedResult:
    url: str
    device: str
    source: str
    scores: dict = dataclasses.field(default_factory=dict)       # performance, accessibility, best_practices, seo (0-100)
    lab: dict = dataclasses.field(default_factory=dict)          # lcp_ms, cls, tbt_ms, fcp_ms, si_ms, ttfb_ms, page_bytes
    field: dict | None = None                        # real visitors: lcp_ms, inp_ms, cls, category
    opportunities: list = dataclasses.field(default_factory=list)
    error: str | None = None
    audits: dict = dataclasses.field(default_factory=dict)       # failed accessibility audits, LCP element, JS cost


# --------------------------------------------------------------------------- tools on this PC

def lighthouse_cli() -> str | None:
    """Path of Lighthouse's CLI script (installed in the tool's runtime folder, or set SCC_LIGHTHOUSE)."""
    candidates = [os.environ.get("SCC_LIGHTHOUSE"),
                  str(RUNTIME / "lighthouse" / "node_modules" / "lighthouse" / "cli" / "index.js")]
    return next((c for c in candidates if c and Path(c).is_file()), None)


def chrome_path() -> str | None:
    """A Chromium for Lighthouse: CHROME_PATH, else the newest Playwright Chromium, else installed Chrome."""
    if os.environ.get("CHROME_PATH") and Path(os.environ["CHROME_PATH"]).is_file():
        return os.environ["CHROME_PATH"]
    base = browsers_dir()
    found = sorted(glob.glob(str(base / "chromium-*" / "chrome-win64" / "chrome.exe")), reverse=True)
    found += [p for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe") if Path(p).is_file()]
    return found[0] if found else None


def available() -> dict:
    return {"lighthouse": bool(lighthouse_cli() and shutil.which("node") and chrome_path()),
            "psi_key": bool(vault.get(PSI_KEY_REF))}


# --------------------------------------------------------------------------- parsing (shared)

def _num(audits: dict, key: str):
    v = (audits.get(key) or {}).get("numericValue")
    return round(v, 3) if isinstance(v, (int, float)) else None


def parse_lighthouse(lhr: dict, url: str, device: str, source: str) -> SpeedResult:
    if lhr.get("runtimeError") and lhr["runtimeError"].get("code") not in (None, "NO_ERROR"):
        return SpeedResult(url, device, source, error=f"{lhr['runtimeError'].get('code')}: "
                                                      f"{lhr['runtimeError'].get('message', '')[:200]}")
    cats = lhr.get("categories") or {}
    scores = {k.replace("-", "_"): (round(cats[k]["score"] * 100) if cats.get(k, {}).get("score") is not None else None)
              for k in CATEGORIES if k in cats}
    a = lhr.get("audits") or {}
    lab = {"lcp_ms": _num(a, "largest-contentful-paint"), "cls": _num(a, "cumulative-layout-shift"),
           "tbt_ms": _num(a, "total-blocking-time"), "fcp_ms": _num(a, "first-contentful-paint"),
           "si_ms": _num(a, "speed-index"), "ttfb_ms": _num(a, "server-response-time"),
           "page_bytes": int(_num(a, "total-byte-weight") or 0) or None}
    opps = opportunities(a)
    found = {"accessibility": accessibility_failures(lhr), **diagnostics(lhr)}
    return SpeedResult(url, device, source, scores, lab, None, opps[:8], audits=found)


# Lighthouse 13 replaced most "opportunity" audits with "insight" audits that report savings in metricSavings.
# When an insight is in the list, the older audits it replaced (Lighthouse 10-12 reports have both) are dropped.
REPLACED_BY = {
    "render-blocking-insight": ("render-blocking-resources",),
    "image-delivery-insight": ("uses-optimized-images", "modern-image-formats", "uses-responsive-images",
                               "efficient-animated-content"),
    "cache-insight": ("uses-long-cache-ttl",),
    "font-display-insight": ("font-display",),
    "legacy-javascript-insight": ("legacy-javascript",),
    "duplicated-javascript-insight": ("duplicated-javascript",),
    "modern-http-insight": ("uses-http2",),
    "document-latency-insight": ("server-response-time", "redirects", "uses-text-compression"),
}
# Diagnostics that repeat another fix ("Minimize main-thread work" contains "Reduce JavaScript execution time").
NOT_A_FIX = {"mainthread-work-breakdown", "long-tasks"}


def _savings_bytes(details: dict) -> int:
    by = details.get("overallSavingsBytes")
    if not by:
        by = (details.get("debugData") or {}).get("wastedBytes")
    if not by and "wastedBytes" not in (details.get("skipSumming") or []):
        by = sum(i.get("wastedBytes") or 0 for i in details.get("items") or [] if isinstance(i, dict)
                 and isinstance(i.get("wastedBytes"), (int, float)))
    return int(by or 0)


def _savings_ms(item: dict, details: dict) -> int:
    ms = details.get("overallSavingsMs")
    if not ms:
        saved = item.get("metricSavings") or {}
        ms = max([v for v in saved.values() if isinstance(v, (int, float))] or [0])
    if not ms:
        ms = (details.get("summary") or {}).get("wastedMs") or 0
    return round(ms)


def opportunities(audits: dict, limit: int = 8) -> list[dict]:
    """What to fix for speed, biggest saving first: Lighthouse 10-12 'opportunity' audits and Lighthouse 13
    insights (scoreDisplayMode 'metricSavings'). Each {id, title, savings_ms, savings_bytes}."""
    opps = []
    for key, item in audits.items():
        if not isinstance(item, dict) or key in NOT_A_FIX:
            continue
        details = item.get("details") or {}
        score = item.get("score")
        if score is None or score >= 0.9:
            continue
        if details.get("type") != "opportunity" and item.get("scoreDisplayMode") != "metricSavings":
            continue
        ms, by = _savings_ms(item, details), _savings_bytes(details)
        if ms < 50 and by < 10_000:
            continue
        opps.append({"id": key, "title": PLAIN_TITLES.get(key) or item.get("title", key), "savings_ms": ms,
                     "savings_bytes": by})
    present = {o["id"] for o in opps}
    replaced = {old for new, olds in REPLACED_BY.items() if new in present for old in olds}
    opps = [o for o in opps if o["id"] not in replaced]
    opps.sort(key=lambda o: (-o["savings_ms"], -o["savings_bytes"]))
    return opps[:limit]


# Lighthouse 13 insight titles in plain words (the older audit titles are already plain).
PLAIN_TITLES = {
    "render-blocking-insight": "Render-blocking CSS and scripts delay the first view",
    "image-delivery-insight": "Compress and resize images",
    "cache-insight": "Let browsers keep files longer (cache lifetimes)",
    "font-display-insight": "Show text while web fonts load (font-display: swap)",
    "legacy-javascript-insight": "Stop sending old-browser JavaScript to modern browsers",
    "duplicated-javascript-insight": "The same JavaScript is loaded more than once",
    "modern-http-insight": "Serve files over HTTP/2 or HTTP/3",
    "document-latency-insight": "Make the page itself arrive faster (server, redirects, compression)",
    "bootup-time": "Reduce JavaScript execution time",
}


def biggest_lcp_phase(phases: list[dict] | None) -> dict | None:
    """The part of the LCP wait worth fixing first: the longest, when it is at least 40% of the total."""
    phases = [x for x in phases or [] if isinstance(x, dict) and isinstance(x.get("ms"), (int, float))]
    total = sum(x["ms"] for x in phases)
    if not phases or total <= 0:
        return None
    top = max(phases, key=lambda x: x["ms"])
    return {**top, "share": round(top["ms"] / total * 100)} if top["ms"] / total >= 0.4 else None


LCP_PHASES = {"timeToFirstByte": "server response (time to first byte)",
              "resourceLoadDelay": "waiting before the main image starts downloading",
              "resourceLoadDuration": "downloading the main image",
              "elementRenderDelay": "drawing it on screen (scripts and styles in the way)"}


def lcp_phases(audits: dict) -> list[dict]:
    """Where the Largest Contentful Paint time goes (Lighthouse 13 lcp-breakdown-insight, or the older
    largest-contentful-paint-element table): [{phase, label, ms}], in page-load order."""
    for key in ("lcp-breakdown-insight", "largest-contentful-paint-element"):
        details = (audits.get(key) or {}).get("details") or {}
        tables = [details] + [i for i in details.get("items") or [] if isinstance(i, dict)]
        for t in tables:
            rows = [i for i in t.get("items") or [] if isinstance(i, dict) and i.get("phase") or
                    isinstance(i, dict) and i.get("subpart")]
            out = []
            for r in rows:
                name = r.get("subpart") or {"TTFB": "timeToFirstByte", "Load Delay": "resourceLoadDelay",
                                            "Load Time": "resourceLoadDuration",
                                            "Render Delay": "elementRenderDelay"}.get(r.get("phase"), r.get("phase"))
                ms = r.get("duration") if r.get("duration") is not None else r.get("timing")
                if name in LCP_PHASES and isinstance(ms, (int, float)):
                    out.append({"phase": name, "label": LCP_PHASES[name], "ms": round(ms)})
            if out:
                return out
    return []


def _node(node) -> dict | None:
    """What Lighthouse says about one page element: its label, HTML, CSS selector, and the numbers in the
    explanation (contrast ratio and colours, tap target size)."""
    if not isinstance(node, dict) or node.get("type") != "node":
        return None
    out = {k: node[k][:200] for k in ("nodeLabel", "snippet", "selector") if isinstance(node.get(k), str)}
    expl = node.get("explanation") if isinstance(node.get("explanation"), str) else ""
    m = re.search(r"contrast of ([\d.]+) \(foreground color: (#[0-9a-fA-F]{3,8}), background color: (#[0-9a-fA-F]{3,8})", expl)
    if m:
        out["contrast"] = {"ratio": float(m[1]), "foreground": m[2], "background": m[3]}
        need = re.search(r"Expected contrast ratio of ([\d.]+:1)", expl)
        if need:
            out["contrast"]["needed"] = need[1]
    m = re.search(r"insufficient size \((\d+)px by (\d+)px", expl)
    if m:
        out["size_px"] = f"{m[1]}x{m[2]}"
    return out or None


def _find_node(details, depth: int = 0) -> dict | None:
    if depth > 4:
        return None
    if isinstance(details, dict):
        found = _node(details) or _node(details.get("node"))
        if found:
            return found
        details = details.get("items")
    if isinstance(details, list):
        for item in details[:10]:
            found = _find_node(item, depth + 1)
            if found:
                return found
    return None


def accessibility_failures(lhr: dict) -> list[dict]:
    """Failed audits of the accessibility category, with how many elements fail and a few examples."""
    audits = lhr.get("audits") or {}
    refs = ((lhr.get("categories") or {}).get("accessibility") or {}).get("auditRefs") or []
    out = []
    for ref in refs:
        item = audits.get(ref.get("id")) or {}
        score = item.get("score")
        if item.get("scoreDisplayMode") not in ("binary", "numeric") or not isinstance(score, (int, float)) or score >= 0.9:
            continue
        items = (item.get("details") or {}).get("items") or []
        out.append({"id": ref["id"], "title": str(item.get("title") or ref["id"])[:200], "count": len(items),
                    "examples": [x for x in (_node(i.get("node")) for i in items[:3] if isinstance(i, dict)) if x]})
    return out


def diagnostics(lhr: dict) -> dict:
    """The LCP element, unused JavaScript bytes and the heaviest third parties (Lighthouse 10-13 audit names)."""
    audits = lhr.get("audits") or {}
    out: dict = {}
    for key in ("largest-contentful-paint-element", "lcp-breakdown-insight", "lcp-discovery-insight"):
        node = _find_node((audits.get(key) or {}).get("details"))
        if node:
            out["lcp_element"] = node
            break
    phases = lcp_phases(audits)
    if phases:
        out["lcp_phases"] = phases
    unused = ((audits.get("unused-javascript") or {}).get("details") or {}).get("overallSavingsBytes")
    if isinstance(unused, (int, float)) and unused > 0:
        out["unused_js_bytes"] = int(unused)
    for key in ("third-party-summary", "third-parties-insight"):
        items = ((audits.get(key) or {}).get("details") or {}).get("items") or []
        parties = []
        for it in items[:5]:
            if not isinstance(it, dict):
                continue
            ent = it.get("entity")
            ent = ent.get("text") if isinstance(ent, dict) else ent
            parties.append({"entity": str(ent or "?")[:80], "bytes": int(it.get("transferSize") or 0),
                            "main_thread_ms": round(it.get("mainThreadTime") or it.get("blockingTime") or 0)})
        if parties:
            out["third_parties"] = parties
            break
    return out


def parse_field(loading: dict | None) -> dict | None:
    """Real-visitor (CrUX) p75 values from a PageSpeed Insights response."""
    m = (loading or {}).get("metrics") or {}
    if not m:
        return None
    pct = lambda k: (m.get(k) or {}).get("percentile")  # noqa: E731
    cls = pct("CUMULATIVE_LAYOUT_SHIFT_SCORE")
    return {"lcp_ms": pct("LARGEST_CONTENTFUL_PAINT_MS"), "inp_ms": pct("INTERACTION_TO_NEXT_PAINT"),
            "cls": cls / 100 if isinstance(cls, (int, float)) else None,
            "category": (loading or {}).get("overall_category"),
            "scope": "page" if (loading or {}).get("id") else "origin"}


# --------------------------------------------------------------------------- runners

SLOW_PAGE_S = 8.0  # a page that takes this long to arrive explains a failed test by itself


def page_timing(url: str, timeout: float = 60, clock=time.perf_counter) -> dict:
    """How long the server takes to start answering and to send the whole page (one plain request).
    Returns {"status", "first_byte_s", "total_s"} or {"error": ...}."""
    t0 = clock()
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, transport=TRANSPORT) as c:
            with c.stream("GET", url) as r:
                first = None
                for _ in r.iter_bytes():
                    if first is None:
                        first = clock() - t0
                total = clock() - t0
                return {"status": r.status_code, "first_byte_s": round(first if first is not None else total, 1),
                        "total_s": round(total, 1)}
    except httpx.TimeoutException:
        return {"error": "timeout", "total_s": round(clock() - t0, 1)}
    except httpx.HTTPError as exc:
        return {"error": type(exc).__name__}


def _slow_page_message(t: dict) -> str | None:
    if t.get("error") == "timeout":
        return (f"The server had not finished sending the page after {t['total_s']:.0f} s, so nothing could be "
                "measured. Visitors see a blank screen too: check the hosting, page caching and slow "
                "server-side work.")
    if (t.get("total_s") or 0) >= SLOW_PAGE_S:
        return (f"The server took {t['total_s']:.0f} s to send this page (first byte after {t['first_byte_s']:.1f} s), "
                "so the test browser gave up before anything appeared. Visitors wait that long too: check the "
                "hosting, page caching and slow server-side work, then test again.")
    return None


# Lighthouse's codes for "Chrome could not open the page at all" (no such address, refused, certificate error)
NOT_LOADED = ("CHROME_INTERSTITIAL_ERROR", "DNS_FAILURE", "FAILED_DOCUMENT_REQUEST", "ERRORED_DOCUMENT_REQUEST",
              "INSECURE_DOCUMENT_REQUEST")


def _unreachable_message(url: str) -> str | None:
    """Why Chrome could not open the page, in plain words (checked with one plain request)."""
    host = urlsplit(url).hostname or url
    t = page_timing(url, timeout=20)
    err = t.get("error")
    if err == "ConnectError":
        return (f"{host} can't be reached: the name does not lead to a server yet, or the server refuses "
                "connections. If the site is not live yet, put it in Launch Mode with its preview address and "
                "test the preview; a local preview must be running (npm run dev or npm run preview).")
    if err and err != "timeout":
        return f"{host} did not answer ({err}). Check the address and that the site is online."
    if (t.get("status") or 0) >= 400:
        return f"The page answered with error {t['status']}, so there was nothing to measure."
    if not err:
        return (f"Chrome refused to open {url} (often a certificate problem: the https certificate is missing, "
                "expired or for another name). Open it in Chrome to see the warning.")
    return None


def _why_no_report(url: str, returncode: int) -> str:
    """Lighthouse said nothing: find out whether the page itself answers, so the message says what to fix."""
    t = page_timing(url)
    if t.get("error") and t["error"] != "timeout":
        return (f"The page did not load ({t['error']}). Is the site running? "
                "A local or practice site must be running while it is tested.")
    if (t.get("status") or 0) >= 400:
        return f"The page answered with error {t['status']}, so there was nothing to measure."
    return _slow_page_message(t) or (
        f"Lighthouse stopped without a report (exit code {returncode}). Try again; if it keeps failing, "
        "close other Chrome windows started by tests, or add a free PageSpeed key (Setup screen).")


def run_lighthouse(url: str, device: str = "mobile", timeout: int = 150) -> SpeedResult:
    cli, node, chrome = lighthouse_cli(), shutil.which("node"), chrome_path()
    if not (cli and node and chrome):
        raise SpeedError("Lighthouse is not set up: needs Node, Chromium and Lighthouse in "
                         f"{RUNTIME / 'lighthouse'} (double-click 'Install on this PC')")
    args = [node, cli, url, "--output=json", "--output-path=stdout", "--quiet",
            "--chrome-flags=--headless=new --no-first-run --disable-extensions",
            "--only-categories=" + ",".join(CATEGORIES)]
    if device == "desktop":
        args.append("--preset=desktop")
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env={**os.environ, "CHROME_PATH": chrome})
    except subprocess.TimeoutExpired:
        return SpeedResult(url, device, "lighthouse", error=f"Lighthouse took longer than {timeout} s")
    out = proc.stdout
    start = out.find("{")
    if start < 0:
        last = (proc.stderr.strip().splitlines() or [""])[-1][:300]
        return SpeedResult(url, device, "lighthouse", error=last or _why_no_report(url, proc.returncode))
    try:
        lhr = json.loads(out[start:])
    except ValueError:
        return SpeedResult(url, device, "lighthouse", error="Lighthouse report was not valid JSON")
    result = parse_lighthouse(lhr, url, device, "lighthouse")
    if result.error and result.error.startswith(("NO_FCP", "NO_LCP", "PAGE_HUNG")):
        why = _slow_page_message(page_timing(url))
        if why:
            result.error = why
    elif result.error and result.error.startswith(NOT_LOADED):
        result.error = _unreachable_message(url) or result.error
    return result


def run_psi(url: str, device: str, key: str) -> SpeedResult:
    params = [("url", url), ("strategy", device), ("key", key)] + [("category", c.upper().replace("-", "_"))
                                                                    for c in CATEGORIES]
    try:
        with httpx.Client(timeout=120, transport=TRANSPORT) as c:
            resp = c.get(PSI_ENDPOINT, params=params)
    except httpx.HTTPError as exc:
        return SpeedResult(url, device, "psi", error=f"PageSpeed API unreachable: {type(exc).__name__}")
    if resp.status_code != 200:
        try:
            msg = resp.json().get("error", {}).get("message", "")
        except ValueError:
            msg = resp.text[:200]
        return SpeedResult(url, device, "psi", error=f"PageSpeed API {resp.status_code}: {msg[:200]}")
    data = resp.json()
    result = parse_lighthouse(data.get("lighthouseResult") or {}, url, device, "psi")
    result.field = parse_field(data.get("loadingExperience")) or parse_field(data.get("originLoadingExperience"))
    return result


def _is_public(url: str) -> bool:
    from urllib.parse import urlsplit

    host = (urlsplit(url).hostname or "").lower()
    return not (host in ("localhost", "::1") or host.startswith("127.") or host.endswith(".local"))


def test_url(url: str, device: str = "mobile") -> SpeedResult:
    """Google's API when a key is set and the page is public (adds real-visitor data); else local Lighthouse."""
    key = vault.get(PSI_KEY_REF)
    if key and _is_public(url):
        r = run_psi(url, device, key)
        if not r.error:
            return r
    return run_lighthouse(url, device)


# --------------------------------------------------------------------------- storage

def save(conn: sqlite3.Connection, site_id: int, r: SpeedResult) -> int:
    s, lab = r.scores, r.lab
    with conn:
        return conn.execute(
            """INSERT INTO speed_tests (site_id, url, device, source, tested_at, performance, accessibility,
                   best_practices, seo, lcp_ms, cls, tbt_ms, fcp_ms, si_ms, ttfb_ms, page_bytes, field,
                   opportunities, error, audits) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (site_id, r.url, r.device, r.source, utcnow(), s.get("performance"), s.get("accessibility"),
             s.get("best_practices"), s.get("seo"), lab.get("lcp_ms"), lab.get("cls"), lab.get("tbt_ms"),
             lab.get("fcp_ms"), lab.get("si_ms"), lab.get("ttfb_ms"), lab.get("page_bytes"),
             json.dumps(r.field) if r.field else None, json.dumps(r.opportunities), r.error,
             json.dumps(r.audits) if r.audits else None)).lastrowid


def latest(conn: sqlite3.Connection, site_id: int, device: str = "mobile") -> list[dict]:
    rows = conn.execute(
        """SELECT * FROM speed_tests WHERE id IN (
               SELECT MAX(id) FROM speed_tests WHERE site_id = ? AND device = ? GROUP BY url)
           ORDER BY COALESCE(performance, -1), url""", (site_id, device)).fetchall()
    return [{**dict(r), "field": json.loads(r["field"]) if r["field"] else None,
             "opportunities": json.loads(r["opportunities"] or "[]"),
             "audits": json.loads(r["audits"]) if r["audits"] else {}} for r in rows]


# --------------------------------------------------------------------------- background runs (the dashboard)
# A test takes minutes. It runs in a thread so it carries on while the owner opens other screens; the Page speed
# screen asks for its progress whenever it is open.

def job(site_name: str) -> dict:
    from . import background

    return background.get("speed", site_name)


def start_in_background(site_name: str, *, urls: list[str] | None = None, limit: int = 5,
                        device: str = "mobile") -> dict:
    """Run test_site as a background job (scc.background). device "both" (the dashboard's default) tests every page on a
    phone and then on a desktop screen: Lighthouse emulates one screen per run, so these are two runs, one click.
    Raises background.JobRunning when one is already running."""
    from . import background, checks, db, sites

    devices = ["mobile", "desktop"] if device == "both" else ["desktop" if device == "desktop" else "mobile"]

    def work(progress) -> dict:
        conn = db.connect()
        try:
            site = sites.get_site(conn, site_name)
            pages = urls or pick_pages(conn, site, limit)
            results: list[SpeedResult] = []
            for k, dev in enumerate(devices):
                screen = "phone" if dev == "mobile" else "desktop"
                results += test_site(conn, site, urls=pages, device=dev, progress=lambda i, n, u, k=k, screen=screen:
                                     progress(f"{screen.capitalize()}, page {i} of {n}: {urlsplit(u).path or '/'}",
                                              k * n + i - 1, n * len(devices)))
            if checks.latest_crawl(conn, site["id"]):
                checks.run_audit(conn, site["id"])
            return {"device": device, "tested": len(results), "failed": sum(1 for r in results if r.error),
                    "errors": [r.error for r in results if r.error][:5]}
        finally:
            conn.close()

    what = {"both": "phone and desktop", "desktop": "desktop"}.get(device, "phone")
    return background.start("speed", site_name, work, site=site_name, label=f"Speed test ({what})")


def _on_preview(url: str, base_url: str, preview: str) -> str:
    """https://future.example/about -> http://localhost:4321/about (same path and query on the preview)."""
    parts, base = urlsplit(url), urlsplit(base_url)
    if (parts.hostname or "").lower() != (base.hostname or "").lower():
        return url
    pv = urlsplit(preview)
    return f"{pv.scheme}://{pv.netloc}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")


def pick_pages(conn: sqlite3.Connection, site: sqlite3.Row, limit: int = 10) -> list[str]:
    """The pages that matter most: homepage, then most Search Console clicks, then shallowest pages."""
    from .crawler import normalize_url

    picked = [normalize_url(site["base_url"])]
    for r in conn.execute("""SELECT page, SUM(clicks) c, SUM(impressions) i FROM gsc_metrics
                             WHERE site_id = ? AND query = '' GROUP BY page ORDER BY c DESC, i DESC LIMIT ?""",
                          (site["id"], limit)):
        picked.append(r["page"])
    crawl = conn.execute("SELECT id FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                         (site["id"],)).fetchone()
    if crawl:
        for r in conn.execute(
            """SELECT p.url FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
               WHERE s.crawl_id = ? AND s.status_code = 200 AND s.final_url = p.url
                 AND IFNULL(s.content_type, '') LIKE 'text/html%' AND IFNULL(s.meta_robots, '') NOT LIKE '%noindex%'
               ORDER BY COALESCE(s.depth, 99), p.url LIMIT ?""", (crawl["id"], limit * 2)):
            picked.append(r["url"])
    out: list[str] = []
    for u in picked:
        if u and u not in out:
            out.append(u)
    return out[:limit]


def test_site(conn: sqlite3.Connection, site: sqlite3.Row, *, urls: list[str] | None = None, limit: int = 10,
              device: str = "mobile", progress=None, runner=None) -> list[SpeedResult]:
    """Test the key pages. A site in Launch Mode is not live yet: its preview is tested instead (results are kept
    under the real addresses), and nothing runs while the preview is stopped."""
    from . import launch

    runner = runner or test_url
    urls = urls or pick_pages(conn, site, limit)
    preview = launch.preview_for(site)
    stopped = None
    if preview:
        chk = launch.check_preview(preview)
        stopped = None if chk["ok"] else chk["error"]
    results = []
    for i, u in enumerate(urls, 1):
        if progress:
            progress(i, len(urls), u)
        if stopped:
            r = SpeedResult(u, device, "lighthouse", error=f"Not tested: the site is in Launch Mode and its preview "
                                                           f"is not running. {stopped}")
        elif preview:
            r = runner(_on_preview(u, site["base_url"], preview), device)
            r.url = u  # stored under the real address, like the crawl
            r.source = "lighthouse (preview)" if r.source == "lighthouse" else r.source
        else:
            r = runner(u, device)
        save(conn, site["id"], r)
        results.append(r)
    audit.log(conn, "speed.test", site_id=site["id"],
              detail={"device": device, "pages": len(results), "errors": sum(1 for r in results if r.error)})
    return results
