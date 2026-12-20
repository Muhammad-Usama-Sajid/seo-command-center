from __future__ import annotations

import asyncio
import base64
import gzip

import pytest
from fastapi.testclient import TestClient

from scc import api, checks, db, logs, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE

UA = {
    "google": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "gpt": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)",
    "oai": "Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)",
    "claude": "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)",
    "human": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0",
}


def line(ip, day, path, status, ua):
    return f'{ip} - - [{day}/Nov/2026:10:00:00 +0000] "GET {path} HTTP/1.1" {status} 512 "-" "{ua}"'


LOG = "\n".join([
    line("1.2.3.4", "10", "/", 200, UA["google"]),
    line("1.2.3.4", "10", "/about", 200, UA["google"]),
    line("1.2.3.4", "11", "/", 200, UA["google"]),
    line("5.6.7.8", "10", "/blog/post?utm=x", 200, UA["gpt"]),
    line("5.6.7.8", "11", "/blog/post", 200, UA["oai"]),
    line("9.9.9.9", "11", "/missing", 404, UA["claude"]),
    line("9.9.9.9", "11", "/style.css", 200, UA["claude"]),
    line("8.8.8.8", "11", "/", 200, UA["human"]),
    "garbage line",
]) + "\n"


def test_parse_and_bots():
    assert logs.bot_of(UA["oai"]) == "OAI-SearchBot" and logs.bot_of(UA["gpt"]) == "GPTBot"
    assert logs.bot_of(UA["human"]) is None
    p = logs.parse(LOG.encode())
    assert p["lines"] == 9 and p["parsed"] == 8 and p["bot_requests"] == 6  # human and .css dropped
    assert p["agg"][("2026-11-10", "Googlebot", "/", 200)] == 1
    assert p["agg"][("2026-11-10", "GPTBot", "/blog/post", 200)] == 1  # query string dropped
    assert logs.parse(gzip.compress(LOG.encode()))["bot_requests"] == 6
    with pytest.raises(logs.LogError):
        logs.parse(b"not a log\nat all\n")


def test_report_and_no_personal_data(conn, transport):
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    s = logs.import_log(conn, sid, LOG.encode(), name="access.log", actor="t")
    assert s["from"] == "2026-11-10" and s["to"] == "2026-11-11" and "ClaudeBot" in s["bots"]
    logs.import_log(conn, sid, LOG.encode(), name="access.log", actor="t")  # re-import does not double count
    r = logs.report(conn, sid)
    g = next(b for b in r["bots"] if b["bot"] == "Googlebot")
    assert g["hits"] == 3 and g["pages"] == 2 and g["kind"] == "search"
    assert r["top_ai_pages"][0] == {"path": "/blog/post", "hits": 2}
    assert r["errors"] == [{"path": "/missing", "status": 404, "hits": 1}]
    assert f"{BASE}/new" in r["not_crawled"] and f"{BASE}/" not in r["not_crawled"]
    stored = " ".join(str(tuple(x)) for x in conn.execute("SELECT * FROM bot_hits"))
    assert "1.2.3.4" not in stored and "Chrome" not in stored  # no IPs, no visitor rows


def test_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sites.add_site(conn, "demo", BASE, "custom")
    conn.close()
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    up = c.post("/api/sites/demo/logs/import", json={"filename": "a.log.gz",
                                                       "content_b64": base64.b64encode(gzip.compress(LOG.encode())).decode()})
    assert up.status_code == 200 and up.json()["bot_requests"] == 6
    assert c.post("/api/sites/demo/logs/import", json={"filename": "x", "content_b64": base64.b64encode(b"nope\n").decode()}).status_code == 422
    assert c.get("/api/sites/demo/logs").json()["bots"][0]["bot"] == "Googlebot"
