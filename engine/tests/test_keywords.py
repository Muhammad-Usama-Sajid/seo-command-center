from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from scc import api, db, gsc, keywords as K, sites

BASE = "https://example.test"
END = date(2026, 11, 9)


def seed(conn, sid):
    rows = []
    for i in range(56):
        d = (END - timedelta(days=i)).isoformat()
        recent = i < 28
        week = i < 7
        rows += [
            (sid, d, f"{BASE}/services", "web design services", 2, 50, 0.04, 6.0 if week else 9.0 if recent else 12.0),
            (sid, d, f"{BASE}/services", "web design service prices", 1, 20, 0.05, 8.0),
            (sid, d, f"{BASE}/blog/web-design-services", "web design services cost", 0, 30, 0.0, 15.0),
            (sid, d, f"{BASE}/blog/speed", "how to speed up a website", 1, 40, 0.02, 14.0),
            (sid, d, f"{BASE}/blog/speed", "website loading slow", 0, 25, 0.0, 18.0),
            (sid, d, f"{BASE}/", "acme", 9, 30, 0.3, 1.1),
        ]
    with conn:
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        gsc.store_dims(conn, sid, "country", [{"keys": [(END - timedelta(days=i)).isoformat(), c], "clicks": n,
                                                "impressions": n * 10, "position": p}
                                               for i in range(56) for c, n, p in (("USA", 5, 7.0), ("pak", 2, 4.0))])
    gsc.store_dims(conn, sid, "device", [{"keys": [END.isoformat(), "mobile"], "clicks": 3, "impressions": 30, "position": 9.0},
                                         {"keys": [END.isoformat(), "DESKTOP"], "clicks": 1, "impressions": 20, "position": 5.0}])


def test_countries_and_devices(conn):
    sid = sites.add_site(conn, "s", BASE, "custom")
    seed(conn, sid)
    c = K.breakdown(conn, sid, "country")
    assert [x["name"] for x in c] == ["United States", "Pakistan"]
    assert c[0]["clicks"] == 140 and c[0]["share"] == round(140 / 196, 4) and c[0]["clicks_change"] == 0
    d = K.breakdown(conn, sid, "device")
    assert d[0] == {**d[0], "value": "MOBILE", "name": "Mobile", "position": 9.0}


def test_rank_tracker(conn):
    sid = sites.add_site(conn, "s", BASE, "custom")
    seed(conn, sid)
    K.track(conn, sid, "  Web Design   Services ", f"{BASE}/landing", actor="t")
    K.track(conn, sid, "not ranking yet", None, actor="t")
    data = K.rank_tracker(conn, sid)
    by = {k["query"]: k for k in data["keywords"]}
    w = by["web design services"]
    assert w["position"] == 6.0 and w["change_7d"] == 3.0 and w["change_28d"] == 3.8 and w["best"] == 6.0
    assert w["ranking_url"] == f"{BASE}/services" and w["wrong_page"]
    assert len(w["series"]) == 56 and by["not ranking yet"]["position"] is None
    sugg = {s["query"] for s in K.suggestions(conn, sid)}
    assert "web design services" not in sugg and "how to speed up a website" in sugg and "acme" not in sugg
    assert K.untrack(conn, sid, "WEB design services", actor="t") and not K.untrack(conn, sid, "nope", actor="t")


def test_groups(conn):
    sid = sites.add_site(conn, "s", BASE, "custom")
    seed(conn, sid)
    gs = K.groups(conn, sid)
    web = next(g for g in gs if "web design services" in g["keywords"])
    assert set(web["keywords"]) == {"web design services", "web design service prices", "web design services cost"}
    assert web["split"] and "Several pages compete" in web["opportunity"]
    speed = next(g for g in gs if "how to speed up a website" in g["keywords"])
    assert set(speed["keywords"]) == {"how to speed up a website", "website loading slow"}  # same page + shared word
    assert any(g["keywords"] == ["acme"] for g in gs)


def test_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sid = sites.add_site(conn, "demo", BASE, "custom")
    seed(conn, sid)
    conn.close()
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    assert c.post("/api/sites/demo/rank-tracker", json={"query": "acme"}).json()["query"] == "acme"
    assert c.post("/api/sites/demo/rank-tracker", json={"query": "  "}).status_code == 422
    r = c.get("/api/sites/demo/rank-tracker").json()
    assert r["keywords"][0]["query"] == "acme" and r["suggestions"]
    assert c.request("DELETE", "/api/sites/demo/rank-tracker", params={"query": "acme"}).json() == {"removed": True}
    b = c.get("/api/sites/demo/search-breakdown").json()
    assert b["countries"][0]["value"] == "usa" and len(b["devices"]) == 2
    assert c.get("/api/sites/demo/keyword-groups").json()["groups"]
