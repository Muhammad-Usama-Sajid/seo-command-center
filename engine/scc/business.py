"""Business profile: what each website sells, to whom, where, and what a visitor should do next.

One profile per site (own sites and client audits), read by everything that writes or judges: the audit checks
(a publisher is not told to add a booking button), the design reviews, and Claude through MCP before it writes
copy, emails or proposals.

Two parts:
- a few short fields the checks need (kind of business, the main action, the offer in one line, the area served);
- the profile document in the "Product Marketing Context" format of the tool's marketing skills
  (scc/marketing_skills, from coreyhaines31/marketingskills, MIT), so those skills read it instead of asking again.

Stored in the site's config (fields) and in <data>/business/<site>.md (document). Nothing here touches a website.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from . import audit, sites
from .config import data_dir, utcnow

# kind of business -> what it is, and the main action a visitor should take
KINDS = {
    "local_service": "Local service business (appointments, visits or quotes)",
    "booking": "Bookings or reservations (salon, clinic, restaurant, hotel, classes)",
    "shop": "Online shop",
    "saas": "Software or app (sign-ups, trials, subscriptions)",
    "agency": "Agency, consultant or freelancer (enquiries)",
    "publisher": "Publisher, blog or information site (readers)",
    "nonprofit": "Charity, school or public body",
    "other": "Something else",
}
ACTIONS = {"book": "Book", "call": "Call", "quote": "Ask for a quote", "enquire": "Send an enquiry", "buy": "Buy",
           "signup": "Sign up or start a trial", "subscribe": "Subscribe", "read": "Read", "donate": "Donate",
           "visit": "Visit in person"}
# the main actions for which "no booking / contact / call button" is a real problem
ENQUIRY_ACTIONS = {"book", "call", "quote", "enquire", "visit"}
FIELDS = ("kind", "main_action", "one_liner", "area", "customers", "prices", "proof", "voice", "competitors")
MAX_DOC = 60_000

SECTIONS = ["Product Overview", "Target Audience", "Personas", "Problems & Pain Points", "Competitive Landscape",
            "Differentiation", "Objections", "Switching Dynamics", "Customer Language", "Brand Voice", "Proof Points",
            "Goals", "Learnings"]


class BusinessError(ValueError):
    pass


def _path(name: str) -> Path:
    safe = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-") or "site"
    return data_dir() / "business" / f"{safe}.md"


def get(conn: sqlite3.Connection, name: str) -> dict:
    """The profile: {"fields", "document", "updated_at", "enquiry_site"} (document None when not written yet)."""
    site = sites.get_site(conn, name)
    cfg = json.loads(site["config"] or "{}").get("business") or {}
    fields = {k: cfg.get(k) for k in FIELDS}
    p = _path(name)
    doc = p.read_text(encoding="utf-8") if p.is_file() else None
    return {"site": name, "base_url": site["base_url"], "fields": fields, "document": doc,
            "updated_at": cfg.get("updated_at"), "enquiry_site": enquiry_site(fields),
            "kinds": KINDS, "actions": ACTIONS}


def fields_for(site) -> dict:
    """The short fields from a site row (no file read): what the checks need."""
    cfg = json.loads(site["config"] or "{}").get("business") or {}
    return {k: cfg.get(k) for k in FIELDS}


def enquiry_site(fields: dict) -> bool | None:
    """True when visitors should book, call or enquire; False when the profile says otherwise; None = unknown
    (the checks then guess from the pages, as before)."""
    action = fields.get("main_action")
    if action:
        return action in ENQUIRY_ACTIONS
    kind = fields.get("kind")
    if kind in ("local_service", "booking", "agency"):
        return True
    if kind in ("publisher", "shop", "saas"):
        return False
    return None


def save(conn: sqlite3.Connection, name: str, *, fields: dict | None = None, document: str | None = None,
         actor: str = "owner") -> dict:
    """Update the fields given (others stay) and/or replace the document."""
    site = sites.get_site(conn, name)
    cfg = json.loads(site["config"] or "{}").get("business") or {}
    for k, v in (fields or {}).items():
        if k not in FIELDS:
            raise BusinessError(f"unknown field {k!r} (use: {', '.join(FIELDS)})")
        if k == "kind" and v and v not in KINDS:
            raise BusinessError(f"kind must be one of: {', '.join(KINDS)}")
        if k == "main_action" and v and v not in ACTIONS:
            raise BusinessError(f"main_action must be one of: {', '.join(ACTIONS)}")
        cfg[k] = (str(v).strip()[:2000] or None) if v is not None else None
    if document is not None:
        doc = document.strip()
        if len(doc) > MAX_DOC:
            raise BusinessError(f"the profile document is too long ({len(doc):,} characters; at most {MAX_DOC:,})")
        p = _path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if doc:
            p.write_text(doc + "\n", encoding="utf-8")
        elif p.exists():
            p.unlink()
    cfg["updated_at"] = utcnow()
    sites.update_config(conn, name, business=cfg)
    audit.log(conn, "business.save", site_id=site["id"], actor=actor,
              detail={"fields": sorted((fields or {}).keys()), "document": document is not None})
    return get(conn, name)


# --------------------------------------------------------------------------- a first draft from the website

def draft(conn: sqlite3.Connection, name: str) -> str:
    """A starting document in the marketing skills' format, filled only with what the crawl actually found
    (homepage title, description and heading, the business's own structured data, key pages). Everything else is
    left as a question for the owner: nothing is guessed."""
    site = sites.get_site(conn, name)
    crawl = conn.execute("SELECT id FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                         (site["id"],)).fetchone()
    home = None
    paths: list[str] = []
    entity: dict = {}
    if crawl:
        rows = conn.execute(
            """SELECT p.url, s.title, s.meta_description, s.h1, s.facts FROM crawl_snapshots s JOIN pages p
               ON p.id = s.page_id WHERE s.crawl_id = ? AND s.status_code = 200 ORDER BY COALESCE(s.depth, 99), p.url""",
            (crawl["id"],)).fetchall()
        for r in rows:
            path = re.sub(r"^https?://[^/]+", "", r["url"]) or "/"
            if home is None and path == "/":
                home = r
            if len(paths) < 25:
                paths.append(path)
            if not entity:
                try:
                    f = json.loads(r["facts"] or "{}")
                except ValueError:
                    f = {}
                for e in f.get("businesses") or []:
                    if isinstance(e, dict) and e.get("name"):
                        entity = e
                        break
    fl = fields_for(site)
    ask = "_(to fill in)_"

    def line(label: str, value) -> str:
        return f"**{label}:** {value if value else ask}"

    h1 = None
    if home is not None:
        try:
            h1 = (json.loads(home["h1"]) if str(home["h1"] or "").startswith("[") else home["h1"])
            h1 = h1[0] if isinstance(h1, list) and h1 else h1
        except ValueError:
            h1 = home["h1"]
    parts = [
        "# Product Marketing Context", "",
        "**Document version:** v1",
        f"**Last updated:** {date.today().isoformat()}",
        f"**Website:** {site['base_url']}", "",
        "_First draft from SEO Command Center: only what the website itself says. Fill in or correct the rest._", "",
        "## Product Overview",
        line("One-liner", fl.get("one_liner") or (home["meta_description"] if home is not None else None)),
        line("What it does", h1),
        line("Product category", KINDS.get(fl.get("kind") or "", None)),
        line("Main action for a visitor", ACTIONS.get(fl.get("main_action") or "", None)),
        line("Area served", fl.get("area") or entity.get("street")),
        "",
        "## Target Audience", line("Who buys", fl.get("customers")), line("Jobs to be done", None), "",
        "## Problems & Pain Points", line("Core problem", None), line("Why alternatives fall short", None), "",
        "## Competitive Landscape", line("Competitors", fl.get("competitors")), "",
        "## Differentiation", line("Why customers choose us", None), "",
        "## Objections", line("Common objections and answers", None), "",
        "## Customer Language", line("Words customers use", None), "",
        "## Brand Voice", line("Tone", fl.get("voice")), "",
        "## Proof Points", line("Reviews, results, clients", fl.get("proof")), line("Prices", fl.get("prices")), "",
        "## Goals", line("Main goal this quarter", None), "",
        "## Website facts (from the crawl)",
        f"- Homepage title: {home['title'] if home is not None and home['title'] else 'not found'}",
        f"- Business name in structured data: {entity.get('name') or 'not found'}",
        f"- Phone in structured data: {entity.get('phone') or 'not found'}",
        "- Key pages: " + (", ".join(paths) if paths else "not crawled yet"), "",
        "## Learnings", "_(what worked, what did not)_",
    ]
    return "\n".join(str(p) for p in parts)
