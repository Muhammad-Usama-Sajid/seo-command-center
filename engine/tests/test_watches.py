"""Step 1 of the technical-SEO plan (2026-11-29): Index watch, Hack watch and nightly links to orphan pages."""

from __future__ import annotations

import asyncio
import json

import httpx

from scc import checks, hackwatch, indexwatch, jobs, links, notify, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE, page

INDEXED = {"verdict": "PASS", "coverage": "Submitted and indexed"}
NOT_INDEXED = {"verdict": "NEUTRAL", "coverage": "Crawled - currently not indexed"}


def _site(conn, transport, tmp_path, monkeypatch, gsc="sc-domain:example.test"):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sid = sites.add_site(conn, "demo", BASE, "custom", gsc)
    res = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, res, started_at="2026-11-29T00:00:00Z", max_pages=50)
    with conn:  # pages known for a month: not "new" any more
        conn.execute("UPDATE pages SET first_seen = '2026-10-01T00:00:00Z' WHERE site_id = ?", (sid,))
    return sites.get_site(conn, "demo")


def _open(conn, site, code):
    return {r["url"] for r in conn.execute(
        """SELECT p.url FROM issues i LEFT JOIN pages p ON p.id = i.page_id
           WHERE i.site_id = ? AND i.code = ? AND i.resolved_at IS NULL""", (site["id"], code))}


def test_index_watch_reports_pages_google_has_not_indexed_and_drops(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch)
    pages = indexwatch.candidates(conn, site)
    assert pages[0] == f"{BASE}/" and f"{BASE}/deep/4" not in pages          # homepage first; noindex is skipped
    answers = {u: INDEXED for u in pages} | {f"{BASE}/new": NOT_INDEXED}
    res = indexwatch.run(conn, site, None, inspect=lambda u: answers[u], pause=0)
    assert res["checked"] == len(pages) and res["not_indexed"] == 1
    checks.run_audit(conn, site["id"])
    assert _open(conn, site, "not_in_google") == {f"{BASE}/new"}
    detail = json.loads(conn.execute("SELECT detail FROM issues WHERE code = 'not_in_google'").fetchone()[0])
    assert "decided not to show it" in detail["means"] and detail["what_to_do"]   # Google's reason, in plain words
    # A week later the About page is gone from Google: "dropped", not just "not indexed".
    with conn:
        conn.execute("UPDATE index_status SET checked_at = '2026-11-01T00:00:00Z' WHERE url != ?", (f"{BASE}/",))
        conn.execute("UPDATE index_status SET checked_at = datetime('now', '-8 days')")
    answers[f"{BASE}/about"] = NOT_INDEXED
    res = indexwatch.run(conn, site, None, inspect=lambda u: answers[u], pause=0)
    assert res["dropped"] == [f"{BASE}/about"]
    checks.run_audit(conn, site["id"])
    assert _open(conn, site, "dropped_from_google") == {f"{BASE}/about"}


def test_index_watch_rechecks_after_a_week_and_skips_new_pages(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch)
    indexwatch.run(conn, site, None, inspect=lambda u: NOT_INDEXED, pause=0)
    assert indexwatch.due(conn, site) == [f"{BASE}/"]                       # the rest waits a week
    with conn:
        conn.execute("UPDATE pages SET first_seen = datetime('now') WHERE url = ?", (f"{BASE}/new",))
    checks.run_audit(conn, site["id"])
    assert f"{BASE}/new" not in _open(conn, site, "not_in_google")          # Google needs time for a new page
    assert f"{BASE}/" in _open(conn, site, "not_in_google")


def test_index_watch_google_chose_another_address(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch)
    other = INDEXED | {"google_canonical": f"{BASE}/new", "user_canonical": f"{BASE}/about"}
    indexwatch.run(conn, site, None, inspect=lambda u: other if u.endswith("/about") else INDEXED, pause=0)
    checks.run_audit(conn, site["id"])
    assert _open(conn, site, "google_other_canonical") == {f"{BASE}/about"}


def test_index_watch_needs_search_console(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch, gsc=None)
    assert "skipped" in indexwatch.run(conn, site, object())


def _views(normal_html, *, google_html=None, bot_html=None, google_to=None, bot_status=200):
    def handler(req: httpx.Request) -> httpx.Response:
        ua, ref = req.headers.get("user-agent", ""), req.headers.get("referer", "")
        if req.url.host == "spam.example":
            return httpx.Response(200, html=page("Win big", "casino"))
        if "Googlebot" in ua:
            return httpx.Response(bot_status, html=bot_html or normal_html)
        if ref.startswith("https://www.google.com") and google_to:
            return httpx.Response(302, headers={"location": google_to})
        if ref.startswith("https://www.google.com"):
            return httpx.Response(200, html=google_html or normal_html)
        return httpx.Response(200, html=normal_html)
    return hackwatch.fetch_views(f"{BASE}/", transport=httpx.MockTransport(handler))


def test_hack_watch_sees_what_only_google_gets():
    clean = page("Tailor in Lahore", "<h1>Suits made to measure</h1>")
    assert hackwatch.compare(f"{BASE}/", BASE, _views(clean), set()) == []
    spam = page("Cheap viagra online", "<h1>Buy cialis</h1>")
    (p,) = hackwatch.compare(f"{BASE}/", BASE, _views(clean, bot_html=spam), set())
    assert p["kind"] == "cloaking" and p["view"] == "googlebot" and p["spam_words"] == ["cialis", "viagra"]
    japanese = page("激安ブランドバッグ通販", "x")
    (p,) = hackwatch.compare(f"{BASE}/", BASE, _views(clean, google_html=japanese), set())
    assert p["kind"] == "cloaking" and p["japanese_title"]
    (p,) = hackwatch.compare(f"{BASE}/", BASE, _views(clean, google_to="https://spam.example/"), set())
    assert p["kind"] == "hacked_redirect" and p["view"] == "from_google" and "spam.example" in p["goes_to"]
    # A firewall refusing a fake Googlebot is normal; a casino site's own word is not spam.
    assert hackwatch.compare(f"{BASE}/", BASE, _views(clean, bot_status=403), set()) == []
    casino = page("Casino reviews", "<h1>Best casino bonuses</h1>")
    assert hackwatch.compare(f"{BASE}/", BASE, _views(casino), hackwatch.allowed_words("Casino reviews")) == []


def test_hack_watch_findings_and_alerts(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch)

    def hacked(req: httpx.Request) -> httpx.Response:
        if req.headers.get("referer", "").startswith("https://www.google.com") and req.url.host == "example.test":
            return httpx.Response(302, headers={"location": "https://spam.example/"})
        if req.url.host == "spam.example":
            return httpx.Response(200, html=page("Win big", "x"))
        return transport.handle_request(req)
    res = hackwatch.run(conn, site, transport=httpx.MockTransport(hacked), limit=2)
    assert res["checked"] == 2 and {p["kind"] for p in res["problems"]} == {"hacked_redirect"}
    (alert, *_) = hackwatch.alerts(res)
    assert alert["severity"] == "high" and alert["message"].startswith("Possible hack.")
    checks.run_audit(conn, site["id"])
    assert f"{BASE}/" in _open(conn, site, "hacked_redirect")
    from scc import audit_report

    assert {"hacked_redirect", "cloaking", "spam_pages", "spam_links_out"} <= audit_report.CRITICAL_CODES


def test_spam_pages_and_spam_links_in_the_crawl(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    pages = {
        "/": page("Smith Plumbing", '<h1>Plumber in Leeds</h1><a href="/a">A</a><a href="/b">B</a><a href="/c">C</a>'),
        "/a": page("Cheap viagra no prescription", "<h1>Pills</h1>"),
        "/b": page("About us", '<h1>About</h1><a href="https://pills.example/">buy cialis online</a>'),
        "/c": page("激安ブランド時計", "<h1>x</h1>"),
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path in pages:
            return httpx.Response(200, html=pages[req.url.path])
        return httpx.Response(404, text="")
    sid = sites.add_site(conn, "plumb", "https://plumb.test/", "custom")
    res = asyncio.run(Crawler("https://plumb.test/", delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, res, started_at="2026-11-29T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    site = sites.get_site(conn, "plumb")
    assert _open(conn, site, "spam_pages") == {"https://plumb.test/a", "https://plumb.test/c"}
    assert _open(conn, site, "spam_links_out") == {"https://plumb.test/b"}


def test_nightly_links_orphan_pages(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch)
    checks.run_audit(conn, site["id"])
    assert f"{BASE}/orphan" in _open(conn, site, "orphan_page")
    asked = []

    def fake(conn_, site_, target, limit=10):
        asked.append(target)
        return [links.Suggestion(f"{BASE}/about", "lonely page", target, 0.9, "... our lonely page ...")]
    monkeypatch.setattr(links, "suggest_for_site", fake)
    made = links.propose_for_orphans(conn, site)
    assert len(made) == 1 and asked == [f"{BASE}/orphan"]
    p = conn.execute("SELECT * FROM proposals WHERE id = ?", (made[0],)).fetchone()
    assert p["status"] == "pending" and p["created_by"] == "rules" and p["kind"] == "internal_link"
    assert links.propose_for_orphans(conn, site) == []                      # already waiting: not proposed twice


def test_nightly_watches_and_notification(conn, transport, tmp_path, monkeypatch):
    site = _site(conn, transport, tmp_path, monkeypatch)
    monkeypatch.setattr(indexwatch, "run", lambda c, s, session: {"checked": 3, "not_indexed": 1,
                                                                   "dropped": [f"{BASE}/about"]})
    monkeypatch.setattr(hackwatch, "run", lambda c, s: {"checked": 1, "problems": [
        {"url": f"{BASE}/", "kind": "hacked_redirect", "view": "from_google", "goes_to": "https://spam.example/"}]})
    out = jobs._watches(conn, site, None)
    assert out["index"]["dropped"] and out["hack_alerts"][0]["message"].startswith("Possible hack.")
    with conn:
        rid = conn.execute("INSERT INTO job_runs (kind, trigger, started_at, finished_at, status, summary) VALUES "
                           "('nightly', 'manual', '2026-11-29T00:00:00Z', '2026-11-29T01:00:00Z', 'ok', ?)",
                           (json.dumps({"sites": {"demo": out}}),)).lastrowid
    title, body = notify.message_for_run(conn, rid)
    assert title == "Website problem: act now" and "Possible hack" in body and "dropped out of Google" in body


def test_a_whole_nightly_run_has_no_step_errors(conn, transport, tmp_path, monkeypatch):
    """Crawl, Index watch, Hack watch, audit, orphan links, backlinks and the spam watch in one real nightly run."""
    from scc import launch

    site = _site(conn, transport, tmp_path, monkeypatch)
    monkeypatch.setattr(launch, "make_crawler", lambda s, **kw: Crawler(s["base_url"], delay=0, transport=transport))
    monkeypatch.setattr(jobs, "_gsc_session", lambda: object())
    monkeypatch.setattr(indexwatch, "run", lambda c, s, session: {"checked": 1, "not_indexed": 0, "dropped": []})
    summary = jobs.nightly(conn, gsc_pull=False, speed_tests=False, log=lambda *a: None)
    s = summary["sites"]["demo"]
    assert "audit" in s and s["index"]["checked"] == 1 and "hack" in s
    assert not [k for k in s if k.endswith("_error")], s
    assert site["id"]
