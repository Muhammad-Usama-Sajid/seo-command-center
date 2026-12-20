from __future__ import annotations

import base64

import httpx
import pytest
from fastapi.testclient import TestClient

from scc import api, authority, db, offpage, sites

BASE = "https://acme-studio.test"

AHREFS_CSV = (
    "Referring page title,Referring page URL,Domain rating,UR,External links,Target URL,Anchor,Type,Nofollow,UGC,Sponsored,First seen,Last seen\n"
    f"Best studios,https://www.bigblog.example/best-studios,71,30,120,{BASE}/,Acme Studio,href,false,false,false,2026-10-20T10:00:00Z,2026-11-10\n"
    f"Forum post,https://forum.example/t/123,45,10,300,{BASE}/services,cheap web design,href,false,true,false,2026-03-01T00:00:00Z,2026-11-10\n"
    f"Ad,https://ads.example/x,20,5,50,{BASE}/,click here,href,true,false,true,2025-12-01T00:00:00Z,2026-11-10\n"
    f"Roundup,https://bigblog.example/roundup,71,25,80,{BASE}/services,{BASE}/services,href,false,false,false,2026-11-01T00:00:00Z,2026-11-10\n"
)


@pytest.fixture
def site(conn):
    sites.add_site(conn, "acme", BASE, "custom")
    return sites.get_site(conn, "acme")


def test_ahrefs_export_fields_and_domains(conn, site, tmp_path):
    f = tmp_path / "ahrefs.csv"
    f.write_text(AHREFS_CSV, encoding="utf-8")
    s = offpage.import_backlinks(conn, site, f)
    assert s["added"] == 4 and s["columns"]["domain_rating"] == "Domain rating"
    row = conn.execute("SELECT * FROM backlinks WHERE source_url LIKE '%forum%'").fetchone()
    assert row["origin"] == "ahrefs" and row["source_rating"] == 45 and row["link_attrs"] == "ugc"
    assert row["found_at"] == "2026-03-01" and row["source_title"] == "Forum post"
    doms = {d["domain"]: d for d in authority.referring_domains(conn, site["id"])}
    assert set(doms) == {"bigblog.example", "forum.example", "ads.example"}  # www. folded into one domain
    assert doms["bigblog.example"]["links"] == 2 and doms["bigblog.example"]["domain_rating"] == 71
    assert doms["ads.example"]["followed"] is False and doms["forum.example"]["followed"] is False
    assert doms["bigblog.example"]["first_seen"] == "2026-10-20"
    assert authority.history(conn, site["id"])[-1]["referring_domains"] == 3  # import records a history point


def test_anchor_kinds(site):
    brand, dom = authority._brand_words(site), "acme-studio.test"
    assert authority.anchor_kind("Acme Studio", brand, dom) == "brand"
    assert authority.anchor_kind("https://acme-studio.test/x", brand, dom) == "url"
    assert authority.anchor_kind("Click here", brand, dom) == "generic"
    assert authority.anchor_kind("cheap web design", brand, dom) == "keyword"
    assert authority.anchor_kind("", brand, dom) == "empty"


def test_open_pagerank_fetch_and_cache(conn, monkeypatch):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        assert req.headers["API-OPR"] == "k"
        doms = req.url.params.get_list("domains[]")
        return httpx.Response(200, json={"status_code": 200, "response": [
            {"status_code": 200 if d != "new.example" else 404, "domain": d,
             "page_rank_decimal": 4.5 if d != "new.example" else "", "rank": "12345" if d != "new.example" else None}
            for d in doms]})
    monkeypatch.setattr(authority, "TRANSPORT", httpx.MockTransport(handler))
    r = authority.page_rank(conn, ["a.example", "new.example", "a.example"], key="k")
    assert r["fetched"] == 2 and r["scores"]["a.example"] == {"score": 4.5, "global_rank": 12345}
    assert r["scores"]["new.example"]["score"] is None
    again = authority.page_rank(conn, ["a.example", "new.example"], key="k")
    assert len(calls) == 1 and again["cached"] == 2  # 30-day cache
    monkeypatch.setattr(authority, "TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(401)))
    with pytest.raises(authority.AuthorityError, match="refused the key"):
        authority.page_rank(conn, ["b.example"], key="bad")
    monkeypatch.setattr(authority.vault, "get", lambda ref: None)
    with pytest.raises(authority.AuthorityError, match="No Open PageRank key"):
        authority.page_rank(conn, ["b.example"])


def test_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sites.add_site(conn, "acme", BASE, "custom")
    conn.close()
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    up = c.post("/api/sites/acme/backlinks/import",
                json={"filename": "ahrefs.csv", "content_b64": base64.b64encode(AHREFS_CSV.encode()).decode()})
    assert up.status_code == 200 and up.json()["added"] == 4
    assert c.post("/api/sites/acme/backlinks/import", json={"filename": "x", "content_b64": "%%%"}).status_code == 422
    s = c.get("/api/sites/acme/backlinks").json()
    assert s["totals"]["referring_domains"] == 3 and s["totals"]["followed_domains"] == 1
    assert s["anchors"]["kinds"] == {"brand": 1, "keyword": 1, "generic": 1, "url": 1}
    assert s["top_pages"][0]["domains"] == 2 and s["history"]
