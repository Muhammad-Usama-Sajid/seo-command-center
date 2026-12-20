"""The fix list for whoever builds the website: another AI website builder, a developer or the owner.

SEO Command Center finds and proves the problems; the builder makes the changes. The list is the audit's own
findings (same refs as the PDF and the dashboard: SEO-01, PERF-02 ...) with every affected page and the crawler's
detail for it, written as Markdown that a person or an AI builder can work through, plus the same data as JSON.
After the builder is done, a new crawl shows which findings are gone: the refs and checks stay the same.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import data_dir

RULES = [
    "Work through the findings in order: the most serious first. A finding marked site-wide sits in a shared "
    "template, layout or theme section, so one change there fixes every page.",
    "Never invent facts: no made-up addresses, phone numbers, prices, opening hours, reviews, awards, statistics, "
    "materials or claims. When a fix needs a fact or a business decision you do not have, ask the owner.",
    "Titles: about 50-60 characters, unique per page, page topic first, brand at the end. Meta descriptions: about "
    "140-155 characters, specific to the page. One H1 per page. Alt text describes the picture in plain words. "
    "Keep the language of the site.",
    "Do not add trackers, external scripts or new services, and do not delete pages or content sections, unless "
    "a finding asks for it.",
    "When you change a page address, add a permanent redirect from the old one.",
]

# the tool's own to-dos, not the builder's
NOT_FOR_BUILDER = {"speed_not_tested"}

REPORT_BACK = {"fixed": [{"ref": "SEO-01", "what": "one plain sentence"}],
               "needs_owner": [{"ref": "SEO-04", "why": "what you need from the owner"}]}


def build(conn: sqlite3.Connection, site, refs: list[str] | None = None) -> dict:
    """Every main finding (and the smaller ones) as a task for the builder."""
    from . import audit_report, checks, fixer

    crawl = checks.latest_crawl(conn, site["id"])
    if crawl is None:
        raise ValueError(f"{site['name']} has not been crawled yet: crawl it first.")
    items = [t for t in fixer.tasks(conn, site, refs, limit=None, all_minor=True)
             if t.get("code") not in NOT_FOR_BUILDER]
    for t in items:
        t["more_pages"] = max(0, int(t.get("pages") or 0) - len(t["urls"])) if t["urls"] else 0
    return {"site": site["name"], "url": site["base_url"],
            "platform": (platform := audit_report.detect_platform(conn, site, crawl)),
            "platform_label": audit_report.PLATFORMS.get(platform, platform),
            "crawled_at": crawl["finished_at"] or crawl["started_at"],
            "made_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rules": RULES, "report_back": REPORT_BACK, "findings": items}


def _detail(detail) -> str:
    if detail in (None, "", {}, []):
        return ""
    if isinstance(detail, dict):
        parts = []
        for k, v in detail.items():
            if v in (None, "", [], {}):
                continue
            v = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            parts.append(f"{k.replace('_', ' ')}: {v[:300]}")
        return "; ".join(parts)
    return str(detail)[:400]


def render_markdown(d: dict) -> str:
    when = str(d["crawled_at"] or "")[:10]
    main = [t for t in d["findings"] if t.get("severity") in ("critical", "high", "medium")]
    rest = [t for t in d["findings"] if t not in main]
    lines = [f"# Fix list for {d['url']}", "",
             f"From SEO Command Center, crawl of {when}. Built on {d['platform_label']}. {len(d['findings'])} findings, "
             "most serious first. Each one has a ref (SEO-01, PERF-02 ...) that stays the same in the next audit.",
             "", "## How to work", ""]
    lines += [f"- {r}" for r in d["rules"]]
    lines += ["", "When you are done, list what you changed per ref, and what you need from the owner, for example:",
              "", "```json", json.dumps(d["report_back"], ensure_ascii=False), "```", "",
              "Then the owner re-crawls the site in SEO Command Center: a fixed finding is gone from the next audit.",
              ""]

    def task(t: dict) -> list[str]:
        out = [f"### {t['ref']} · {t['severity']} · {t['title']}", ""]
        if t.get("site_wide"):
            out += ["Site-wide: it comes from a shared template or theme section.", ""]
        if t.get("found"):
            out += [f"**Found:** {t['found']}", ""]
        if t.get("why"):
            out += [f"**Why it matters:** {t['why']}", ""]
        if t.get("fix"):
            out += ["**How to fix:**", ""] + [f"- {x}" for x in t["fix"]] + [""]
        if t["urls"]:
            out += ["**Pages:**", ""]
            for u in t["urls"]:
                extra = _detail(u.get("detail"))
                out.append(f"- {u['url']}" + (f" ({extra})" if extra else ""))
            if t.get("more_pages"):
                out.append(f"- ... and {t['more_pages']} more pages with the same problem")
            out.append("")
        return out

    if main:
        lines += ["## Fix these first", ""]
        for t in main:
            lines += task(t)
    if rest:
        lines += ["## Smaller items", ""]
        for t in rest:
            lines += task(t)
    return "\n".join(lines).rstrip() + "\n"


def folder() -> Path:
    return data_dir() / "handoff"


def save(conn: sqlite3.Connection, site, refs: list[str] | None = None) -> dict:
    """Write <site>-fix-list-<date>.md and .json; returns their paths and the number of findings."""
    d = build(conn, site, refs)
    out = folder()
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{re.sub(r'[^A-Za-z0-9_-]+', '-', site['name'])}-fix-list-{d['made_at'][:10]}"
    md, js = out / f"{stem}.md", out / f"{stem}.json"
    md.write_text(render_markdown(d), encoding="utf-8")
    js.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"md": str(md), "json": str(js), "findings": len(d["findings"])}


def latest(site) -> dict:
    """The newest saved fix list of a site: {"md": path|None, "json": path|None}."""
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", site["name"]) + "-fix-list-"
    found = {}
    for ext in ("md", "json"):
        files = sorted(folder().glob(f"{stem}*.{ext}")) if folder().exists() else []
        found[ext] = str(files[-1]) if files else None
    return found
