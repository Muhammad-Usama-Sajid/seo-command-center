"""Step 2 of the plan (2026-11-29): backlinks from Bing, broken-link building, and the negative SEO watch."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest

from scc import authority, bing, checks, jobs, linkfinder, notify, offpage, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import page

OWN = "https://tailor.test"


def _bing_api(req: httpx.Request) -> httpx.Response:
    assert req.url.host == "ssl.bing.com" and req.url.params["apikey"] == "k" * 20
    method, p = req.url.path.rsplit("/", 1)[-1], req.url.params
    if method == "GetLinkCounts":
        links = ([{"Url": f"{OWN}/", "Count": 2}] if p["page"] == "0" else [{"Url": f"{OWN}/wedding-suits", "Count": 1}])
        return httpx.Response(200, json={"d": {"Links": links, "TotalPages": 2}})
    if method == "GetUrlLinks":
        details = {f"{OWN}/": [{"AnchorText": "Tailor Lahore", "Url": "https://blog.test/best-tailors"},
                               {"AnchorText": "", "Url": "https://news.test/story"}],
                   f"{OWN}/wedding-suits": [{"AnchorText": "wedding suits", "Url": "https://blog.test/weddings"}]}
        return httpx.Response(200, json={"d": {"Details": details[p["link"]], "TotalPages": 1}})
    return httpx.Response(404)


def test_backlinks_come_from_bing_automatically(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sites.add_site(conn, "tailor", f"{OWN}/", "custom")
    site = sites.get_site(conn, "tailor")
    assert bing.due(site)
    res = bing.import_links(conn, site, apikey="k" * 20, transport=httpx.MockTransport(_bing_api))
    assert res["links"] == 3 and res["added"] == 3
    rows = conn.execute("SELECT source_url, target_url, anchor, origin FROM backlinks ORDER BY source_url").fetchall()
    assert [tuple(r) for r in rows][0] == ("https://blog.test/best-tailors", f"{OWN}/", "Tailor Lahore", "bing")
    assert not bing.due(sites.get_site(conn, "tailor"))                    # next time in a week
    again = bing.import_links(conn, site, apikey="k" * 20, transport=httpx.MockTransport(_bing_api))
    assert again["added"] == 0 and again["updated"] == 3


def test_bing_says_why_it_refused(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sites.add_site(conn, "tailor", f"{OWN}/", "custom")
    refuse = httpx.MockTransport(lambda r: httpx.Response(400, json={"ErrorCode": 3, "Message": "InvalidApiKey"}))
    with pytest.raises(bing.BingError, match="copy it again"):
        bing.import_links(conn, sites.get_site(conn, "tailor"), apikey="k" * 20, transport=refuse)
    monkeypatch.setattr(bing, "key", lambda: None)
    assert bing.nightly(conn, sites.get_site(conn, "tailor")) is None       # no key: nothing to do, no error


def _own_site(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    pages = {"/": page("Tailor in Lahore", '<h1>Tailor</h1><a href="/wedding-suits">Wedding</a>'),
             "/wedding-suits": page("Wedding suits made to measure | Tailor", "<h1>Wedding suits</h1>")}

    def handler(req):
        return httpx.Response(200, html=pages[req.url.path]) if req.url.path in pages else httpx.Response(404)
    sid = sites.add_site(conn, "tailor", f"{OWN}/", "custom")
    res = asyncio.run(Crawler(f"{OWN}/", delay=0, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, res, started_at="2026-11-29T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    return sites.get_site(conn, "tailor")


def _other_sites(req: httpx.Request) -> httpx.Response:
    if req.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")
    if req.url.host == "blog.test" and req.url.path == "/resources":
        return httpx.Response(200, html=page("Wedding planning resources", (
            '<a href="https://gone.test/wedding-suits-guide">Wedding suits guide</a>'
            '<a href="https://works.test/">Flowers</a>'
            '<a href="https://nodomain.test/x">Old caterer</a>'
            '<a href="https://firewalled.test/y">Venue</a>'
            '<a href="https://books.google.com/books?id=1">A book</a>'
            '<a href="https://tailor.test/">Already us</a>')))
    if req.url.host == "gone.test":
        return httpx.Response(404)
    if req.url.host == "dns.google":  # Google Public DNS: 3 = no such domain
        return httpx.Response(200, json={"Status": 3 if req.url.params["name"] == "nodomain.test" else 0})
    if req.url.host in ("nodomain.test", "firewalled.test"):  # the local lookup fails for both
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")
    if req.url.host == "books.google.com":
        return httpx.Response(404)
    return httpx.Response(200, html=page("ok", "ok"))


def test_broken_link_building_finds_dead_links_and_our_replacement(conn, tmp_path, monkeypatch):
    site = _own_site(conn, tmp_path, monkeypatch)
    mock = httpx.MockTransport(_other_sites)
    res = linkfinder.scan(conn, site, "https://blog.test/resources", transport=mock)
    assert res["checked"] == 5                                                 # our own link is not counted
    by = {d["dead_link"]: d for d in res["dead"]}
    # Not dead: a domain that exists but failed here (firewall), and a platform that hides pages from tools.
    assert set(by) == {"https://gone.test/wedding-suits-guide", "https://nodomain.test/x"}
    assert by["https://gone.test/wedding-suits-guide"]["our_page"] == f"{OWN}/wedding-suits"
    assert by["https://nodomain.test/x"]["why"] == "domain gone" and by["https://nodomain.test/x"]["our_page"] is None
    monkeypatch.setattr(offpage, "TRANSPORT", mock)                            # the prospect check reads the page
    (pid,) = linkfinder.add_prospects(conn, site, res)
    p = conn.execute("SELECT * FROM backlink_prospects WHERE id = ?", (pid,)).fetchone()
    assert p["tactic"] == "broken_link" and "offer https://tailor.test/wedding-suits" in p["notes"]
    assert linkfinder.add_prospects(conn, site, res) == []                     # once
    with pytest.raises(linkfinder.LinkFinderError):
        linkfinder.scan(conn, site, f"{OWN}/", transport=mock)


def test_broken_link_finder_respects_robots(conn, tmp_path, monkeypatch):
    site = _own_site(conn, tmp_path, monkeypatch)
    closed = httpx.MockTransport(lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /\n")
                                 if r.url.path == "/robots.txt" else httpx.Response(200, html=page("x", "x")))
    res = linkfinder.scan(conn, site, "https://blog.test/resources", transport=closed)
    assert "robots.txt" in res["skipped"] and res["dead"] == []


def _link(conn, site, src, anchor, days_ago):
    seen = (date.today() - timedelta(days=days_ago)).isoformat()
    with conn:
        conn.execute("""INSERT INTO backlinks (site_id, source_url, target_url, anchor, origin, first_seen, last_seen,
                        found_at) VALUES (?, ?, ?, ?, 'bing', ?, ?, ?)""",
                     (site["id"], src, f"{OWN}/", anchor, seen, seen, seen))


def test_negative_seo_watch(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sites.add_site(conn, "tailor", f"{OWN}/", "custom")
    site = sites.get_site(conn, "tailor")
    for i in range(3):
        _link(conn, site, f"https://friend{i}.test/a", "Tailor Lahore", 200)        # a normal year
    for i in range(25):                                                             # then a sudden flood
        _link(conn, site, f"https://spam{i}.xyz/p", "cheap viagra" if i % 2 else "click", 5)
    w = authority.spam_watch(conn, site)
    assert w["spike"] and w["new_30d"] == 25 and w["new_spam_30d"] == 25           # .xyz counts too
    assert not [s for s in w["spam_domains"] if s["domain"].startswith("friend")]
    (alert,) = authority.link_alerts(w)
    assert alert["kind"] == "spam_link_spike" and "possible negative SEO" in alert["message"]
    text = authority.disavow_file(w)
    assert "domain:spam1.xyz" in text and "friend0" not in text and text.startswith("# Disavow file")
    with conn:
        rid = conn.execute("INSERT INTO job_runs (kind, trigger, started_at, finished_at, status, summary) VALUES "
                           "('nightly', 'manual', '2026-11-29T00:00:00Z', '2026-11-29T01:00:00Z', 'ok', ?)",
                           (json.dumps({"sites": {"tailor": {"link_alerts": [alert]}}}),)).lastrowid
    assert "negative SEO" in notify.message_for_run(conn, rid)[1]


def test_nightly_backlinks_step(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    sites.add_site(conn, "tailor", f"{OWN}/", "custom")
    monkeypatch.setattr(bing, "key", lambda: "k" * 20)
    monkeypatch.setattr(bing, "TRANSPORT", httpx.MockTransport(_bing_api))
    out = jobs._backlinks(conn, sites.get_site(conn, "tailor"))
    assert out["bing"]["links"] == 3 and "link_alerts" not in out
    assert jobs._backlinks(conn, sites.get_site(conn, "tailor")) == {}              # Bing again only next week
