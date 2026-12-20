"""Prospect Snapshot: a prospect's website in, a one-page health report and an honest email sequence out.

A lead generator for the agency. Rules adapted from public agency skills (manifold marketing-skills,
agency-mcp-plugin, Anthropic's small-business plugin):
- every finding is something the prospect can check in a minute (the exact page and what to look at);
- what the tool cannot see is written as "I could not check", never as "missing";
- no traffic guesses, no overall score: three fixes ranked by impact and effort, the rest in an appendix;
- findings for services the agency does not sell are left out;
- the first email is a short question with no link and no compliment; the report goes only to people who
  say yes; every email has an opt-out line. Nothing is ever sent by the tool.

The prospect's site is crawled politely (robots.txt obeyed, 30 pages, a pause between requests) into a
throwaway in-memory database, so it never mixes with the owner's own sites.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from . import audit
from .config import data_dir, utcnow
from .crawler import Crawler, normalize_url

STATUSES = ("new", "emailed", "replied", "call", "won", "lost")
SERVICES = ("web_design", "seo", "speed", "tracking")
MAX_PAGES = 30
EU_TLDS = {"uk", "eu", "de", "fr", "es", "it", "nl", "be", "at", "ie", "se", "dk", "fi", "pl", "pt", "cz", "gr",
           "hu", "ro", "bg", "hr", "si", "sk", "lt", "lv", "ee", "lu", "mt", "cy"}

# code -> (title, why it matters, how to check (uses {page}), impact, effort, service, section)
FIXES: dict[str, tuple[str, str, str, str, str, str, str]] = {
    "https_missing": ("The site is not secure (no https)", "Browsers show “Not secure” next to the address, and "
                      "Google prefers secure sites.", "Open {page} in Chrome and look left of the address.", "high", "small",
                      "web_design", "basics"),
    "http_not_redirected": ("The http:// version of the site does not forward to https://", "Visitors and Google can land "
                            "on the insecure copy.", "Type the address with http:// in front and see if it stays on http.",
                            "medium", "small", "web_design", "basics"),
    "missing_viewport": ("The site is not set up for phones", "On a phone the page shows tiny desktop text; most local "
                         "searches happen on phones.", "Open {page} on your phone.", "high", "small", "web_design", "basics"),
    "noindex_homepage": ("The homepage tells Google not to list it", "A setting (noindex) keeps the homepage out of Google.",
                         "Search Google for site:{domain}.", "high", "small", "seo", "google"),
    "robots_blocks_site": ("robots.txt blocks Google from the whole site", "Google is told not to read any page.",
                           "Open {origin}/robots.txt and look for “Disallow: /”.", "high", "small", "seo", "google"),
    "no_cta": ("No clear way to book, call or ask for a quote on {where}", "Visitors who are ready to buy have to hunt "
               "for the next step.", "Open {page} and look for a button or phone link in the page itself (not the menu).",
               "high", "small", "web_design", "customers"),
    "no_contact_details": ("No phone number or email on the homepage", "People who want to call right away can't.",
                           "Open {page} and look for a phone number or email.", "medium", "small", "web_design", "customers"),
    "no_social_proof": ("No reviews or testimonials on {where}", "People often look for reviews before contacting a "
                        "business; the site shows none.", "Open {page} and look for reviews or client quotes.",
                        "medium", "small", "web_design", "customers"),
    "insecure_form": ("A form sends details over an insecure connection", "Names and emails travel unencrypted.",
                      "Fill in the form on {page}: the browser warns before sending.", "high", "small", "web_design", "customers"),
    "broken_page": ("{n} link(s) on the site lead to missing pages", "Visitors hit an error page and leave.",
                    "Open {page}.", "medium", "small", "web_design", "basics"),
    "broken_internal_link": ("Links inside the site point to missing pages", "Visitors hit dead ends.",
                             "Click the links on {page}.", "medium", "small", "web_design", "basics"),
    "server_error": ("Some pages fail with a server error", "The page shows an error instead of content.",
                     "Open {page}.", "high", "medium", "web_design", "basics"),
    "missing_title": ("Pages without a title", "Google shows something generic instead of the business name and service.",
                      "Search Google for site:{domain} and read the blue links.", "medium", "small", "seo", "google"),
    "duplicate_title": ("Several pages share the same title", "Google can't tell the pages apart in search results.",
                        "Search Google for site:{domain} and compare the blue links.", "medium", "small", "seo", "google"),
    "missing_meta_description": ("Pages without a description", "Google writes its own snippet, often from menu text.",
                                 "Search Google for site:{domain} and read the text under each link.", "low", "small", "seo",
                                 "google"),
    "sitemap_missing": ("No sitemap", "Google finds new pages more slowly.", "Open {origin}/sitemap.xml.", "low", "small",
                        "seo", "google"),
    "homepage_no_entity_schema": ("Google gets no business details from the homepage", "Name, address, hours and phone are "
                                  "not marked up for Google and AI assistants.", "Paste {page} into Google's Rich Results "
                                  "Test (search.google.com/test/rich-results).", "low", "small", "seo", "google"),
    "no_about_page": ("No About page", "People want to know who they would be hiring.", "Look for an About link on {page}.",
                      "low", "small", "web_design", "trust"),
    "no_contact_page": ("No Contact page", "There is no single place to get in touch.", "Look for a Contact link on {page}.",
                        "medium", "small", "web_design", "trust"),
    "no_privacy_page": ("No privacy policy", "Required in many countries when a site has a contact form or analytics.",
                        "Look for a Privacy link in the footer of {page}.", "low", "small", "web_design", "trust"),
    "outdated_copyright": ("The footer shows an old year", "Visitors read it as a site nobody looks after.",
                           "Scroll to the bottom of {page}.", "low", "small", "web_design", "trust"),
    "lorem_ipsum": ("Placeholder text (lorem ipsum) left on a page", "It looks unfinished to every visitor.",
                    "Open {page}.", "high", "small", "web_design", "basics"),
    "ai_search_bot_blocked": ("AI assistants are blocked from reading the site", "ChatGPT, Perplexity and others can't "
                              "recommend what they can't read.", "Open {origin}/robots.txt.", "medium", "small", "seo", "ai"),
    "ai_bot_firewall_blocked": ("The site's firewall blocks AI assistants", "AI search can't read or cite the site.",
                                "Ask the web host about bot rules.", "medium", "medium", "seo", "ai"),
}
SECTIONS = [("basics", "Website basics"), ("speed", "Speed on a phone"), ("google", "Found in Google"),
            ("customers", "Turning visitors into customers"), ("trust", "Trust"), ("tracking", "Tracking"),
            ("ai", "AI search")]
NOT_CHECKED = [
    "Google Business Profile (claimed, categories, photos, hours): needs a Google Places key or a look by hand.",
    "Reviews compared with the top 3 nearby competitors: same.",
    "Position on Google Maps for “service + city”: same.",
    "Real visitor numbers: only the owner's Search Console or analytics show those; this report never guesses them.",
]
IMPACT = {"high": 3, "medium": 2, "low": 1}
EFFORT = {"small": 0, "medium": 1, "large": 2}


class ProspectError(ValueError):
    pass


# --------------------------------------------------------------------------- the agency (sender) profile

def _settings_path() -> Path:
    return data_dir() / "settings.json"


def agency() -> dict:
    try:
        s = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    a = s.get("agency") or {}
    return {"name": a.get("name", ""), "sender": a.get("sender", ""), "email": a.get("email", ""),
            "website": a.get("website", ""), "phone": a.get("phone", ""), "address": a.get("address", ""),
            "services": a.get("services") or list(SERVICES)}


def set_agency(**fields) -> dict:
    try:
        s = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    cur = s.get("agency") or {}
    for k, v in fields.items():
        if v is None:
            continue
        if k == "services":
            bad = [x for x in v if x not in SERVICES]
            if bad:
                raise ProspectError(f"Unknown service(s) {bad}; choose from {', '.join(SERVICES)}")
        cur[k] = v
    s["agency"] = cur
    _settings_path().parent.mkdir(parents=True, exist_ok=True)
    _settings_path().write_text(json.dumps(s, indent=2), encoding="utf-8")
    return agency()


# --------------------------------------------------------------------------- the check

def _root(url: str) -> str:
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    u = normalize_url(url)
    host = urlsplit(u or "").hostname or ""
    if not u or "." not in host:
        raise ProspectError(f"{url!r} does not look like a website address.")
    p = urlsplit(u)
    return normalize_url(f"{p.scheme}://{p.netloc}/")


def _crawl(target: str, *, transport=None, delay: float = 0.5) -> tuple[sqlite3.Connection, sqlite3.Row, object]:
    import asyncio

    from . import db, sites
    from .store import save_crawl

    mem = db.connect(":memory:")
    sites.add_site(mem, "prospect", target, "custom")
    site = sites.get_site(mem, "prospect")
    result = asyncio.run(Crawler(target, max_pages=MAX_PAGES, delay=delay, transport=transport).run())
    save_crawl(mem, site["id"], result, started_at=utcnow(), max_pages=MAX_PAGES)
    return mem, site, result


def _status(levels: list[str]) -> str:
    return "critical" if "critical" in levels else "warning" if "warning" in levels else "ok"


def check(url: str, *, name: str = "", city: str = "", speed_test: bool = True, transport=None,
          delay: float = 0.5) -> dict:
    """Crawl the prospect's site, grade each area and pick the three fixes worth mentioning."""
    from . import checks

    target = _root(url)
    mem, site, result = _crawl(target, transport=transport, delay=delay)
    try:
        crawl = checks.latest_crawl(mem, site["id"])
        findings = checks.evaluate(mem, crawl)
        home = result.pages.get(target)
        home_final = (home.final_url if home else None) or target
        if not home or home.error or (home.status or 0) >= 400:
            raise ProspectError(f"{target} could not be opened ({home.error if home and home.error else home.status if home else 'no answer'}). "
                                "Check the address.")
        home_page = result.pages.get(home_final) or home
        facts = home_page.facts or {}
        robots_blocked = len(result.robots_blocked)
    finally:
        mem.close()
    domain = (urlsplit(home_final).hostname or "").removeprefix("www.")
    hp = urlsplit(home_final)
    origin = f"{hp.scheme}://{hp.netloc}"
    profile = agency()
    services = set(profile["services"])

    by_code: dict[str, list] = {}
    for f in findings:
        by_code.setdefault(f.code, []).append(f)
    items = []
    for code, fs in by_code.items():
        if code not in FIXES:
            continue
        title, why, how, impact, effort, service, section = FIXES[code]
        if service not in services:
            continue
        urls = [f.url for f in fs if f.url]
        if code == "no_cta":
            home_hit = home_final in urls
            where = "the homepage" if home_hit else "the service pages"
            impact = "high" if home_hit else "medium"
            page = home_final if home_hit else urls[0]
        else:
            where = "the homepage" if home_final in urls else "some pages"
            page = home_final if (home_final in urls or not urls) else urls[0]
        if code == "no_social_proof" and home_final not in urls:
            impact = "low"
        level = "critical" if impact == "high" else "warning"
        items.append({"code": code, "title": title.format(n=len(urls) or 1, where=where), "why": why,
                      "check": how.format(page=page, domain=domain, origin=origin), "page": page, "pages": len(urls),
                      "impact": impact, "effort": effort, "service": service, "section": section, "level": level})

    speed = {"state": "skipped"}
    if speed_test and "speed" in services:
        from . import speed as sp

        try:
            r = sp.test_url(home_final, "mobile")
            if r.error:
                speed = {"state": "unverified", "note": f"The speed test did not finish: {r.error}"}
            else:
                score, lcp = r.scores.get("performance"), (r.field or {}).get("lcp_ms") or r.lab.get("lcp_ms")
                speed = {"state": "ok", "score": score, "lcp_ms": lcp, "source": r.source}
                if (score is not None and score < 50) or (lcp and lcp > 4000):
                    items.append({"code": "speed_low", "title": f"The homepage takes {lcp / 1000:.1f} s to show on a phone"
                                  if lcp else f"The homepage scores {score}/100 for speed on a phone",
                                  "why": "Google counts anything over 2.5 seconds as slow, and people on phones give up on slow pages.",
                                  "check": f"Run {home_final} through pagespeed.web.dev (mobile).", "page": home_final,
                                  "pages": 1, "impact": "high", "effort": "medium", "service": "speed", "section": "speed",
                                  "level": "critical"})
                elif (score is not None and score < 90) or (lcp and lcp > 2500):
                    items.append({"code": "speed_slow", "title": f"The homepage is slow on a phone ({lcp / 1000:.1f} s)"
                                  if lcp else f"The homepage scores {score}/100 for speed on a phone",
                                  "why": "Faster pages keep more visitors and rank a little better.",
                                  "check": f"Run {home_final} through pagespeed.web.dev (mobile).", "page": home_final,
                                  "pages": 1, "impact": "medium", "effort": "medium", "service": "speed",
                                  "section": "speed", "level": "warning"})
        except Exception as exc:  # noqa: BLE001  (a missing Lighthouse must not stop the snapshot)
            speed = {"state": "unverified", "note": f"The speed test could not run: {exc}"}

    tracking = facts.get("tracking")
    tracking_state = ("ok" if tracking else "unverified") if tracking is not None else "unverified"

    sections = []
    for key, label in SECTIONS:
        levels = [i["level"] for i in items if i["section"] == key]
        if key == "speed" and speed["state"] in ("unverified", "skipped"):
            st, note = "unverified", speed.get("note", "Not tested.")
        elif key == "tracking":
            st = "ok" if tracking else "unverified"
            note = (f"Found: {', '.join(tracking)}." if tracking else
                    "I could not find analytics on the homepage. It may load only after cookie consent; worth asking.")
        else:
            st = _status(levels)
            note = f"{len(levels)} thing(s) to fix." if levels else "Nothing found to fix."
        if key == "tracking" and "tracking" not in services:
            continue
        sections.append({"key": key, "label": label, "status": st, "note": note,
                         "items": [i for i in items if i["section"] == key]})
    # Ties: site-wide breakage first (the order of FIXES), speed right after the "can't use it on a phone" items.
    rank = {code: n for n, code in enumerate(FIXES)} | {"speed_low": 4.5, "speed_slow": 30}
    items.sort(key=lambda i: (-IMPACT[i["impact"]], EFFORT[i["effort"]], rank.get(i["code"], 99)))
    out = {"url": target, "home": home_final, "domain": domain, "name": name.strip(), "city": city.strip(),
           "checked_at": utcnow(), "checked_on": date.today().isoformat(), "pages_checked": len(result.pages), "robots_blocked": robots_blocked,
           "sections": sections, "top": items[:3], "more": items[3:11], "speed": speed, "tracking": tracking or [],
           "not_checked": NOT_CHECKED, "agency": profile}
    out["emails"] = emails(out)
    return out


# --------------------------------------------------------------------------- the emails

SHORT = {  # the hook, in a few words a person would say
    "no_cta": "there's no button to book or call on {where}",
    "speed_low": "the homepage takes a while to load on a phone",
    "speed_slow": "the homepage is a bit slow on a phone",
    "missing_viewport": "the site shows the desktop layout on phones",
    "https_missing": "the browser marks the site “Not secure”",
    "noindex_homepage": "the homepage is set so Google won't list it",
    "robots_blocks_site": "the site tells Google not to read it",
    "no_contact_details": "there's no phone number on the homepage",
    "no_social_proof": "the site doesn't show any reviews",
    "broken_page": "a few links on the site lead to error pages",
    "lorem_ipsum": "one page still has placeholder text on it",
}


def _words(s: str) -> int:
    return len(re.findall(r"\b\w+\b", s))


def emails(snap: dict) -> dict:
    a = snap["agency"]
    sender = a.get("sender") or "[your name]"
    org = a.get("name") or "[your business]"
    greet = f"Hi {snap['name'].split()[0]}" if snap.get("name") else "Hi there"
    top = snap["top"]
    if top:
        first = top[0]
        hook = SHORT.get(first["code"], first["title"][0].lower() + first["title"][1:]).format(
            where="the homepage" if first["page"] == snap["home"] else "your service pages")
        evidence = f" (I was looking at {first['page']})" if first["page"] != snap["home"] else ""
        e1 = (f"{greet},\n\nI was looking at {snap['domain']} and noticed {hook}{evidence}.\n\n"
              f"Is that something you already know about? If it's useful, I can send you a one-page summary of what I "
              f"found: three things, each quick to check yourself.\n\n{sender}\n{org}\n\n"
              "If this isn't relevant, just reply “no” and I won't write again.")
    else:
        hook = ""
        e1 = (f"{greet},\n\nI build and look after websites for small businesses{(' in ' + snap['city']) if snap.get('city') else ''}. "
              f"I had a look at {snap['domain']} and it's in good shape; I didn't find anything urgent.\n\n"
              f"If you ever want a second pair of eyes on it, I'm happy to help.\n\n{sender}\n{org}\n\n"
              "If this isn't relevant, just reply “no” and I won't write again.")
    lines = "\n".join(f"{i + 1}. {t['title']}. {t['why']} How to check: {t['check']}" for i, t in enumerate(top))
    e2 = (f"{greet},\n\nThanks for getting back to me. Here's the summary for {snap['domain']} (attached). "
          f"The three things worth fixing first:\n\n{lines or '- Nothing urgent.'}\n\n"
          "I can fix these for you, or walk you through doing it yourself. Would a 15-minute call this week work?\n\n"
          f"{sender}\n{org}" + (f"\n{a['phone']}" if a.get("phone") else "")
          + (f"\n{a['address']}" if a.get("address") else ""))
    phone = (f"Hi, this is {sender} from {org}. I was looking at {snap['domain']} and noticed {hook}. "
             "Have you got a minute?" if hook else f"Hi, this is {sender} from {org}. I had a look at {snap['domain']}...")
    tld = snap["domain"].rsplit(".", 1)[-1].lower()
    if tld in EU_TLDS:
        legal = ("UK/EU: only write to a business address, include the opt-out line, and keep a note of why you "
                 "contacted them. In the UK, sole traders and partnerships count as individuals and need consent "
                 "before a marketing email; a phone call or a letter may suit them better. Not legal advice.")
    else:
        legal = ("Include your real business address and the opt-out line (the US CAN-SPAM rule asks for both), "
                 "and stop at the first “no”. Not legal advice.")
    checks = []
    if _words(e1) > 120:
        checks.append(f"The first email is {_words(e1)} words: cut it under 120.")
    if snap["domain"] not in e1:
        checks.append("The first email doesn't name their site: it could go to anyone.")
    if re.match(r"\s*(hi[^,]*,\s*)?(i love|great site|what a|congrat|your (site|website) (looks|is) (great|amazing|beautiful))",
                e1, re.I):
        checks.append("Don't open with a compliment: start with what you noticed.")
    if "[your" in e1:
        checks.append("Fill in your name and business: seo prospect agency --name ... --sender ... (or the Prospects screen).")
    return {"first": {"subject": f"Question about {snap['domain']}", "body": e1, "words": _words(e1)},
            "follow_up": {"subject": f"Your website summary: {snap['domain']}", "body": e2},
            "phone": phone, "legal": legal, "checks": checks,
            "note": "Nothing is sent by the tool. Send the first email yourself; send the summary only to people who reply."}


# --------------------------------------------------------------------------- the report

def e(v) -> str:
    return html.escape(str(v if v is not None else ""))


def render(snap: dict) -> str:
    a = snap["agency"]
    color = {"ok": "#0a7d33", "warning": "#8a5a00", "critical": "#b42318", "unverified": "#6b675f"}
    label = {"ok": "OK", "warning": "Worth fixing", "critical": "Fix first", "unverified": "Could not check"}
    rows = "".join(f"<tr><td>{e(s['label'])}</td><td><span class='chip' style='color:{color[s['status']]};border-color:{color[s['status']]}'>"
                   f"{label[s['status']]}</span></td><td>{e(s['note'])}</td></tr>" for s in snap["sections"])
    top = "".join(f"<li><strong>{e(t['title'])}</strong><br>{e(t['why'])}<br><span class='muted'>How to check: {e(t['check'])}</span></li>"
                  for t in snap["top"]) or "<li>Nothing urgent found.</li>"
    more = "".join(f"<li>{e(t['title'])} <span class='muted'>({e(t['impact'])} impact, {e(t['effort'])} effort)</span></li>"
                   for t in snap["more"])
    nc = "".join(f"<li>{e(x)}</li>" for x in snap["not_checked"])
    by = " · ".join(x for x in (a.get("name"), a.get("website"), a.get("email"), a.get("phone")) if x)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Website check: {e(snap['domain'])}</title>
<style>
body{{font:15px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;color:#1b1a18;background:#fff;margin:0}}
main{{max-width:760px;margin:0 auto;padding:32px 24px}}h1{{font-size:26px;margin:0 0 4px}}h2{{font-size:18px;margin:28px 0 8px}}
.muted{{color:#6b675f}}table{{width:100%;border-collapse:collapse}}td{{padding:8px 6px;border-top:1px solid #e4e0d8;vertical-align:top}}
.chip{{display:inline-block;border:1px solid;border-radius:99px;padding:0 8px;font-size:13px;font-weight:600;white-space:nowrap}}
ol li,ul li{{margin-bottom:10px}}footer{{margin-top:32px;font-size:13px;color:#6b675f;border-top:1px solid #e4e0d8;padding-top:12px}}
</style></head><body><main>
<p class="muted">{e(a.get('name') or 'Website check')}</p>
<h1>{e(snap['name'] or snap['domain'])}: website check</h1>
<p class="muted">{e(snap['home'])} · checked {e(snap.get('checked_on') or snap['checked_at'][:10])} · {snap['pages_checked']} pages read</p>
<h2>The three things worth fixing first</h2><ol>{top}</ol>
<h2>Area by area</h2><table>{rows}</table>
{f'<h2>Also found</h2><ul>{more}</ul>' if more else ''}
<h2>What this check could not see</h2><ul>{nc}</ul>
<footer>Read from the public pages of the site, politely (robots.txt respected, {MAX_PAGES} pages at most). No visitor numbers
are guessed. {e(by)}</footer>
</main></body></html>"""


# --------------------------------------------------------------------------- saving and the pipeline

def save(conn: sqlite3.Connection, snap: dict, *, pdf: bool = True) -> dict:
    from .client_report import to_pdf

    folder = data_dir() / "prospects"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{re.sub(r'[^a-z0-9.-]+', '-', snap['domain'].lower())}-{date.today().isoformat()}"
    text = render(snap)
    html_path = folder / f"{stem}.html"
    html_path.write_text(text, encoding="utf-8")
    pdf_path, pdf_error = None, None
    if pdf:
        pdf_error = to_pdf(text, folder / f"{stem}.pdf")
        pdf_path = None if pdf_error else str(folder / f"{stem}.pdf")
    with conn:
        pid = conn.execute(
            """INSERT INTO prospects (url, domain, name, city, status, snapshot, report_path, pdf_path, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'new', ?, ?, ?, ?, ?)""",
            (snap["url"], snap["domain"], snap["name"], snap["city"], json.dumps(snap), str(html_path), pdf_path,
             utcnow(), utcnow())).lastrowid
    audit.log(conn, "prospect.snapshot", detail={"prospect_id": pid, "domain": snap["domain"], "fixes": len(snap["top"])})
    return {"id": pid, "status": "new", "notes": None, "report_path": str(html_path), "pdf_path": pdf_path,
            "pdf_error": pdf_error, **snap}


def list_(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM prospects ORDER BY id DESC"):
        s = json.loads(r["snapshot"] or "{}")
        out.append({"id": r["id"], "domain": r["domain"], "name": r["name"], "city": r["city"], "status": r["status"],
                    "notes": r["notes"], "created_at": r["created_at"], "updated_at": r["updated_at"],
                    "report_path": r["report_path"], "pdf_path": r["pdf_path"],
                    "top": [t["title"] for t in s.get("top", [])]})
    return out


def get(conn: sqlite3.Connection, pid: int) -> dict:
    r = conn.execute("SELECT * FROM prospects WHERE id = ?", (pid,)).fetchone()
    if r is None:
        raise ProspectError(f"No prospect #{pid}.")
    return {"id": r["id"], "status": r["status"], "notes": r["notes"], "report_path": r["report_path"],
            "pdf_path": r["pdf_path"], **json.loads(r["snapshot"] or "{}")}


def set_status(conn: sqlite3.Connection, pid: int, status: str, notes: str | None = None) -> None:
    if status not in STATUSES:
        raise ProspectError(f"Status must be one of {', '.join(STATUSES)}.")
    get(conn, pid)
    with conn:
        conn.execute("UPDATE prospects SET status = ?, notes = COALESCE(?, notes), updated_at = ? WHERE id = ?",
                     (status, notes, utcnow(), pid))
    audit.log(conn, "prospect.status", detail={"prospect_id": pid, "status": status})
