"""Link-building outreach: prospects, scoring, email drafts, live-link tracking.

Rules from the master plan: no bought links, no automated posting, no mass email. The tool
scores prospects, keeps drafts (written by Claude via MCP or from a template) and tracks
results. The user approves each email and sends it from their own inbox.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter

from . import audit, offpage
from .blog import tokens
from .config import utcnow
from .crawler import normalize_url, site_key

TACTICS = {
    "broken_link": "their page links to a dead page; suggest ours as the replacement",
    "unlinked_mention": "they mention the brand without linking",
    "resource_page": "a resources/links page where ours genuinely fits",
    "guest_post": "pitch an article they would publish",
    "digital_pr": "answer a journalist/expert request",
    "partner": "partner, client or supplier with a natural reason to link",
    "other": "anything else (explain in notes)",
}
OUTREACH_STATUSES = ("draft", "approved", "sent", "replied", "live", "lost")
RISKY_TLDS = {"xyz", "top", "click", "loan", "work", "gq", "cf", "tk", "ml", "ga", "buzz", "rest", "icu", "cam",
              "bid", "win", "men", "date", "racing", "download", "stream"}
SPAM_WORDS = re.compile(r"\b(casino|betting|poker|viagra|cialis|payday loans?|essay writing service|"
                        r"crypto signals|escort|replica watches)\b", re.I)
PAID_WORDS = re.compile(r"\b(sponsored posts? (price|rate)|paid guest posts?|buy (a )?(back)?links?|link insertions?|"
                        r"dofollow links? for sale|guest post (price|rate)s?)\b", re.I)


class OutreachError(ValueError):
    pass


def _site_topic_tokens(conn: sqlite3.Connection, site: sqlite3.Row, top: int = 40) -> list[str]:
    from .blog import _own_pages

    counts: Counter[str] = Counter()
    for p in _own_pages(conn, site["id"]):
        counts.update(tokens(" ".join(filter(None, [p["title"], p["h1"], p["meta_description"]]))))
    cfg = json.loads(site["config"] or "{}")
    for s in cfg.get("services") or []:
        counts.update({t: 3 for t in tokens(s)})
    return [t for t, _ in counts.most_common(top)]


def assess(conn: sqlite3.Connection, site: sqlite3.Row, prospect_id: int) -> dict:
    """Fetch the prospect page once; score relevance (0-1) and spam risk (0-1) with reasons."""
    row = conn.execute("SELECT * FROM backlink_prospects WHERE id = ? AND site_id = ?",
                       (prospect_id, site["id"])).fetchone()
    if row is None:
        raise OutreachError(f"no prospect #{prospect_id}")
    signals: list[str] = []
    risk = 0.0
    tld = row["domain"].rsplit(".", 1)[-1]
    if tld in RISKY_TLDS:
        risk += 0.2
        signals.append(f".{tld} domain (often spammy)")
    title = None
    relevance = None
    if row["url"]:
        import httpx
        from bs4 import BeautifulSoup

        from .config import USER_AGENT

        try:
            with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True,
                              transport=offpage.TRANSPORT) as c:
                resp = c.get(row["url"])
            soup = BeautifulSoup(resp.content[:3_000_000], "html.parser")
            title = soup.title.get_text(" ", strip=True)[:200] if soup.title else None
            robots = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
            if robots and "noindex" in (robots.get("content") or "").lower():
                risk += 0.15
                signals.append("page is noindex (a link there passes little value)")
            ext = {site_key(normalize_url(a["href"], str(resp.url)) or "") for a in soup.find_all("a", href=True)}
            ext.discard(site_key(str(resp.url)))
            ext.discard("")
            if len(ext) > 100:
                risk += 0.2
                signals.append(f"links out to {len(ext)} domains (link-farm pattern)")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            text = soup.get_text(" ")
            if SPAM_WORDS.search(text):
                risk += 0.4
                signals.append(f"spam topic words ({SPAM_WORDS.search(text).group(0)!r})")
            if PAID_WORDS.search(text):
                risk += 0.3
                signals.append(f"sells links ({PAID_WORDS.search(text).group(0)!r}): against Google's spam policies")
            if resp.status_code >= 400:
                risk += 0.2
                signals.append(f"page returns {resp.status_code}")
            topic = _site_topic_tokens(conn, site)
            if topic:
                page_tokens = tokens(f"{title or ''} {text[:20000]}")
                hits = [t for t in topic if t in page_tokens]
                relevance = round(len(hits) / min(len(topic), 20), 2) if topic else None
                relevance = min(1.0, relevance) if relevance is not None else None
                signals.append(f"shares topic words: {', '.join(hits[:8]) or 'none'}")
        except httpx.HTTPError as exc:
            risk += 0.2
            signals.append(f"could not fetch page ({type(exc).__name__})")
    risk = round(min(1.0, risk), 2)
    with conn:
        conn.execute("UPDATE backlink_prospects SET relevance = ?, spam_risk = ?, page_title = ?, signals = ?, "
                     "updated_at = ? WHERE id = ?",
                     (relevance, risk, title, json.dumps(signals), utcnow(), prospect_id))
    return {"id": prospect_id, "relevance": relevance, "spam_risk": risk, "title": title, "signals": signals}


def add_prospect(conn: sqlite3.Connection, site: sqlite3.Row, url: str, tactic: str, *, notes: str = "",
                 contact: str | None = None, do_assess: bool = True, created_by: str = "user") -> dict:
    if tactic not in TACTICS:
        raise OutreachError(f"tactic must be one of {sorted(TACTICS)}")
    norm = normalize_url(url)
    if not norm:
        raise OutreachError(f"not a URL: {url!r}")
    if site_key(norm) == site_key(site["base_url"]):
        raise OutreachError("that is our own site")
    try:
        with conn:
            pid = conn.execute(
                """INSERT INTO backlink_prospects (site_id, domain, url, tactic, status, notes, contact, updated_at)
                   VALUES (?, ?, ?, ?, 'new', ?, ?, ?)""",
                (site["id"], site_key(norm), norm, tactic, notes or None, contact, utcnow())).lastrowid
    except sqlite3.IntegrityError:
        raise OutreachError(f"{norm} is already a {tactic} prospect") from None
    audit.log(conn, "outreach.prospect", site_id=site["id"], actor=created_by,
              detail={"prospect_id": pid, "url": norm, "tactic": tactic})
    return assess(conn, site, pid) if do_assess else {"id": pid}


def list_prospects(conn: sqlite3.Connection, site_id: int) -> list[dict]:
    out = []
    for r in conn.execute(
        """SELECT p.*, o.id AS outreach_id, o.status AS outreach_status, o.subject
           FROM backlink_prospects p LEFT JOIN outreach o ON o.id = (
               SELECT id FROM outreach WHERE prospect_id = p.id ORDER BY id DESC LIMIT 1)
           WHERE p.site_id = ? ORDER BY COALESCE(p.spam_risk, 0) < 0.5 DESC, COALESCE(p.relevance, 0) DESC, p.id""",
            (site_id,)):
        d = dict(r)
        d["signals"] = json.loads(r["signals"] or "[]")
        out.append(d)
    return out


# --------------------------------------------------------------------------- drafts

def check_email(subject: str, body: str, prospect: sqlite3.Row, site: sqlite3.Row) -> list[str]:
    """Problems that make an outreach email look like spam or careless (all are warnings)."""
    problems = []
    words = len(body.split())
    if not 40 <= words <= 220:
        problems.append(f"{words} words; aim for 50-200")
    if not subject.strip() or len(subject) > 90:
        problems.append("subject missing or longer than 90 characters")
    if re.search(r"\{\{|\}\}|\[(name|first name|website)\]|<[A-Z_ ]+>", subject + body, re.I):
        problems.append("template placeholder left in")
    if re.search(r"dear (sir|madam|webmaster)|to whom it may concern|valued (partner|customer)", body, re.I):
        problems.append("generic greeting; address the person or the site by name")
    personal = [x for x in (prospect["domain"], prospect["page_title"]) if x]
    if personal and not any(p.lower()[:40] in (subject + body).lower() for p in personal):
        problems.append("does not mention their site or page: say why you are writing to *them*")
    urls = re.findall(r"https?://\S+", body)
    if not any(site_key(u) == site_key(site["base_url"]) for u in urls):
        problems.append("does not include the page of ours you are suggesting")
    if len(urls) > 3:
        problems.append(f"{len(urls)} links; keep it to one or two")
    if re.search(r"\b(dofollow|link juice|DA|domain authority|pay you|\$\d+)\b", body):
        problems.append("talks about link value or payment: that is a paid-link request")
    return problems


def save_draft(conn: sqlite3.Connection, site: sqlite3.Row, prospect_id: int, subject: str, body: str, *,
               created_by: str = "user") -> dict:
    p = conn.execute("SELECT * FROM backlink_prospects WHERE id = ? AND site_id = ?",
                     (prospect_id, site["id"])).fetchone()
    if p is None:
        raise OutreachError(f"no prospect #{prospect_id}")
    if (p["spam_risk"] or 0) >= 0.6:
        raise OutreachError(f"prospect #{prospect_id} looks spammy (risk {p['spam_risk']}); "
                            "a link from it could hurt. Not drafting.")
    warnings = check_email(subject, body, p, site)
    now = utcnow()
    with conn:
        oid = conn.execute(
            "INSERT INTO outreach (prospect_id, draft_email, status, subject, created_by, updated_at) "
            "VALUES (?, ?, 'draft', ?, ?, ?)", (prospect_id, body.strip(), subject.strip(), created_by, now)).lastrowid
        conn.execute("UPDATE backlink_prospects SET status = 'drafted', updated_at = ? WHERE id = ?", (now, prospect_id))
    audit.log(conn, "outreach.draft", site_id=site["id"], actor=created_by,
              detail={"outreach_id": oid, "prospect_id": prospect_id, "warnings": len(warnings)})
    return {"outreach_id": oid, "warnings": warnings,
            "next": "the user reviews it, sends it from their own inbox, then marks it sent"}


def template_draft(conn: sqlite3.Connection, site: sqlite3.Row, prospect_id: int, our_url: str,
                   *, sender: str = "", detail: str = "") -> tuple[str, str]:
    """A plain starting point without AI. The user should still personalise it."""
    p = conn.execute("SELECT * FROM backlink_prospects WHERE id = ?", (prospect_id,)).fetchone()
    if p is None:
        raise OutreachError(f"no prospect #{prospect_id}")
    where = f'"{p["page_title"]}"' if p["page_title"] else p["domain"]
    sign = f"\n\nThanks,\n{sender}" if sender else "\n\nThanks,"
    if p["tactic"] == "broken_link":
        subject = f"A broken link on {p['domain']}"
        body = (f"Hi,\n\nI was reading {where} ({p['url']}) and noticed that the link to {detail or 'one resource'} "
                f"no longer works; it returns an error page now. If it helps, our page covers the same topic and "
                f"is kept up to date: {our_url}\n\nEither way, I thought you would want to know about the dead "
                "link, since readers who click it end up nowhere.")
    elif p["tactic"] == "unlinked_mention":
        subject = f"Thanks for mentioning us on {p['domain']}"
        body = (f"Hi,\n\nThank you for mentioning us in {where} ({p['url']}). It was a nice surprise to come "
                f"across it. Would you consider linking the mention to {our_url} so readers who want to know more "
                "can find us easily?\n\nNo problem at all if not, and thanks again for the mention.")
    elif p["tactic"] == "resource_page":
        subject = f"A resource for {where}"
        body = (f"Hi,\n\nYour page {where} ({p['url']}) is a useful list, and I came across it while looking "
                f"for good material on this topic. {detail or 'Our page'} might fit it: {our_url}\n\nIt is free "
                "to read, with no sign-up. If it does not fit, no problem at all, and thanks for keeping the list "
                "up to date.")
    else:
        subject = f"An idea for {p['domain']}"
        body = (f"Hi,\n\nI enjoy {where} ({p['url']}) and wanted to get in touch. "
                f"{detail or 'I would like to suggest something that could be useful for your readers.'} "
                f"You can see more about who we are and what we do here: {our_url}\n\nIf this is not a fit, "
                "no problem at all; thanks for reading.")
    return subject, body + sign


def set_status(conn: sqlite3.Connection, outreach_id: int, status: str, *, actor: str, link_url: str | None = None) -> None:
    if status not in OUTREACH_STATUSES:
        raise OutreachError(f"status must be one of {OUTREACH_STATUSES}")
    row = conn.execute("SELECT o.*, p.site_id FROM outreach o JOIN backlink_prospects p ON p.id = o.prospect_id "
                       "WHERE o.id = ?", (outreach_id,)).fetchone()
    if row is None:
        raise OutreachError(f"no outreach #{outreach_id}")
    now = utcnow()
    with conn:
        conn.execute("UPDATE outreach SET status = ?, updated_at = ?, sent_at = COALESCE(sent_at, ?), "
                     "link_url = COALESCE(?, link_url) WHERE id = ?",
                     (status, now, now if status == "sent" else None, link_url, outreach_id))
        conn.execute("UPDATE backlink_prospects SET status = ?, updated_at = ? WHERE id = ?",
                     (status, now, row["prospect_id"]))
    audit.log(conn, "outreach.status", site_id=row["site_id"], actor=actor,
              detail={"outreach_id": outreach_id, "status": status})


def check_live(conn: sqlite3.Connection, site: sqlite3.Row, outreach_id: int) -> dict:
    """Did the link go live (and is it still live)? Updates the outreach status and backlinks."""
    row = conn.execute("SELECT o.*, p.url AS prospect_url FROM outreach o JOIN backlink_prospects p "
                       "ON p.id = o.prospect_id WHERE o.id = ? AND p.site_id = ?", (outreach_id, site["id"])).fetchone()
    if row is None:
        raise OutreachError(f"no outreach #{outreach_id} for this site")
    page = row["link_url"] or row["prospect_url"]
    chk = offpage.check_page(page, site)
    offpage.record_link_check(conn, site, chk)
    if chk.error is None:
        if chk.live:
            new = "live"
        elif row["status"] == "live":
            new = "lost"
        else:
            new = row["status"]
        if new != row["status"]:
            set_status(conn, outreach_id, new, actor="link-check", link_url=page)
        with conn:
            conn.execute("UPDATE outreach SET last_checked = ? WHERE id = ?", (utcnow(), outreach_id))
    return {"outreach_id": outreach_id, "page": page, "live": chk.live, "links": chk.links_to_us, "error": chk.error}
