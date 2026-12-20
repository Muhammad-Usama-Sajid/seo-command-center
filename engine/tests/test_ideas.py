from __future__ import annotations

import json

import httpx
import pytest

from scc import ideas, sites

BASE = "https://example.test"


def fake_google(calls):
    def handler(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        calls.append(q)
        assert req.url.params["hl"] == "en" and req.url.params["gl"] == "gb"
        table = {
            "web design": ["web design", "web design agency", "web design cost uk", "web design courses"],
            "how web design": ["how much does web design cost", "how to learn web design"],
            "web design vs": ["web design vs web development", "web design vs graphic design"],
            "web design near me": ["web design near me", "web design agency near me"],
        }
        return httpx.Response(200, content=json.dumps([q, table.get(q, [])]).encode("latin-1"),
                              headers={"content-type": "text/javascript; charset=ISO-8859-1"})
    return handler


def test_ideas_from_suggestions_and_search_console(conn, monkeypatch):
    calls = []
    monkeypatch.setattr(ideas, "TRANSPORT", httpx.MockTransport(fake_google(calls)))
    sid = sites.add_site(conn, "s", BASE, "custom")
    with conn:
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            (sid, "2026-11-01", f"{BASE}/services", "web design agency", 1, 40, 0.02, 14.0),
            (sid, "2026-11-01", f"{BASE}/services", "affordable web design london", 0, 10, 0.0, 30.0),
            (sid, "2026-11-01", f"{BASE}/", "unrelated brand", 5, 10, 0.5, 1.0),
        ])
    pauses = []
    r = ideas.ideas(conn, sid, "Web  Design", lang="en", country="gb", sleep=pauses.append)
    kw = {i["keyword"]: i for i in r["ideas"]}
    assert "web design" not in kw and "unrelated brand" not in kw
    assert kw["web design agency"]["sources"] == ["google", "search_console"] and kw["web design agency"]["your_position"] == 14.0
    assert kw["affordable web design london"]["sources"] == ["search_console"]
    assert kw["how much does web design cost"]["intent"] == "question"
    assert kw["web design vs web development"]["intent"] == "comparison"
    assert kw["web design agency near me"]["intent"] == "local"
    assert kw["web design cost uk"]["intent"] == "buying"
    assert "how to learn web design" in r["questions"]
    assert r["requests"] == len(calls) == len(ideas.expansions("web design", False)) and len(pauses) == r["requests"] - 1
    assert any("web design agency" in g["keywords"] and "web design agency near me" in g["keywords"] for g in r["groups"])

    # Second run: everything comes from the 7-day cache, no requests.
    calls.clear()
    again = ideas.ideas(conn, sid, "web design", lang="en", country="gb", sleep=pauses.append)
    assert calls == [] and again["requests"] == 0 and len(again["ideas"]) == len(r["ideas"])


def test_stops_politely_when_refused(conn, monkeypatch):
    seen = []

    def handler(req):
        seen.append(1)
        return httpx.Response(429) if len(seen) > 2 else httpx.Response(200, content=b'["x", ["x one", "x two"]]')
    monkeypatch.setattr(ideas, "TRANSPORT", httpx.MockTransport(handler))
    r = ideas.ideas(conn, None, "x", lang="en", country="us", sleep=lambda s: None)
    assert len(seen) == 3 and "rate-limiting" in r["note"] and {i["keyword"] for i in r["ideas"]} == {"x one", "x two"}
    with pytest.raises(ideas.IdeasError):
        ideas.ideas(conn, None, "   ", sleep=lambda s: None)


def test_request_cap(conn, monkeypatch):
    monkeypatch.setattr(ideas, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, content=b'["q", []]')))
    r = ideas.ideas(conn, None, "seo", deep=True, max_requests=5, sleep=lambda s: None)
    assert r["requests"] == 5 and "cap" in r["note"]
