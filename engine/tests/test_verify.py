"""Proof Trail: published changes are checked on the live page."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from scc import proposals as P, sites, verify

BASE = "https://live.example"
PAGE = """<html><head><title>{title}</title><meta name="description" content="Fast sites for shops">
<link rel="canonical" href="https://live.example/about"></head>
<body><h1>About us</h1><a href="/services">our services</a></body></html>"""


def make(conn, kind, value, url=f"{BASE}/about", published_days_ago=1):
    sid = sites.add_site(conn, "live", BASE, "custom") if not conn.execute("SELECT 1 FROM sites").fetchone() else 1
    site = sites.get_site(conn, "live")
    with conn:
        conn.execute("INSERT OR IGNORE INTO pages (site_id, url, first_seen, last_seen) VALUES (?, ?, 'x', 'x')", (sid, url))
    pid = P.create(conn, site, url, kind, value, reason="", created_by="t")
    P.approve(conn, pid, decided_by="me", typed_confirmation=P.confirmation_phrase(P._get(conn, pid)))
    when = (datetime.now(timezone.utc) - timedelta(days=published_days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with conn:
        conn.execute("UPDATE proposals SET status = 'published', published_at = ?, evidence = ? WHERE id = ?",
                     (when, json.dumps({"live": True}), pid))
    return pid


def transport(title="About Northwind Studio", redirect_to=None):
    def handler(req):
        if redirect_to and req.url.path == "/old":
            return httpx.Response(301, headers={"location": redirect_to})
        return httpx.Response(200, text=PAGE.format(title=title), headers={"content-type": "text/html"})
    return httpx.MockTransport(handler)


def test_confirmed_and_missing(conn):
    pid = make(conn, "title", "About Northwind Studio")
    res = verify.run(conn, transport=transport())
    assert res == [{"proposal_id": pid, "state": "confirmed", "overdue": False}]
    steps = verify.receipt(P._get(conn, pid))
    assert steps[1]["done"] and steps[1]["at"]
    # Confirmed once: not fetched again by the nightly run.
    assert verify.run(conn, transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError))) == [
        {"proposal_id": pid, "state": "confirmed", "overdue": False}]

    pid2 = make(conn, "meta_description", "A different description", published_days_ago=3)
    res = {r["proposal_id"]: r for r in verify.run(conn, transport=transport())}
    assert res[pid2]["state"] == "missing" and res[pid2]["overdue"]
    note = verify.receipt(P._get(conn, pid2))[1]["note"]
    assert "A different description" in note and "Fast sites for shops" in note


def test_other_kinds(conn):
    assert verify.check_live({"kind": "h1", "url": f"{BASE}/about", "after_value": "About us"}, transport=transport())["state"] == "confirmed"
    assert verify.check_live({"kind": "canonical", "url": f"{BASE}/about", "after_value": f"{BASE}/about"},
                             transport=transport())["state"] == "confirmed"
    link = json.dumps({"anchor": "our services", "target": f"{BASE}/services"})
    assert verify.check_live({"kind": "internal_link", "url": f"{BASE}/about", "after_value": link}, transport=transport())["state"] == "confirmed"
    rd = json.dumps({"to": f"{BASE}/new", "status": 301})
    assert verify.check_live({"kind": "redirect", "url": f"{BASE}/old", "after_value": rd},
                             transport=transport(redirect_to=f"{BASE}/new"))["state"] == "confirmed"
    assert verify.check_live({"kind": "redirect", "url": f"{BASE}/old", "after_value": rd},
                             transport=transport())["state"] == "missing"


def test_not_live_changes_are_skipped(conn):
    pid = make(conn, "title", "About Northwind Studio")
    with conn:
        conn.execute("UPDATE proposals SET evidence = ? WHERE id = ?", (json.dumps({"live": False, "live_note": "local commit"}), pid))
    assert verify.run(conn, transport=transport()) == []


def test_google_crawl_step(conn):
    pid = make(conn, "title", "About Northwind Studio")
    with conn:
        conn.execute("UPDATE sites SET gsc_property = 'sc-domain:live.example'")

    class Session:
        def post(self, url, json, timeout):
            assert json["inspectionUrl"] == f"{BASE}/about"
            return httpx.Response(200, json={"inspectionResult": {"indexStatusResult": {
                "verdict": "PASS", "coverageState": "Submitted and indexed", "lastCrawlTime": "2999-01-01T00:00:00Z"}}})

    verify.run(conn, transport=transport(), session=Session())
    steps = verify.receipt(P._get(conn, pid))
    assert steps[2]["done"] and steps[2]["at"] == "2999-01-01T00:00:00Z"
