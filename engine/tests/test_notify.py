from __future__ import annotations

import json

from fastapi.testclient import TestClient

from scc import api, db, notify, sites, watch

T0 = "2026-11-12T03:00:00Z"


def run_row(conn, status="ok", summary=None, started=T0):
    with conn:
        cur = conn.execute("INSERT INTO job_runs (kind, trigger, started_at, finished_at, status, summary) "
                           "VALUES ('nightly', 'schedule', ?, ?, ?, ?)", (started, started, status, json.dumps(summary or {})))
    return cur.lastrowid


def test_messages(conn):
    sid = sites.add_site(conn, "demo", "https://example.test", "custom")
    quiet = run_row(conn)
    assert notify.message_for_run(conn, quiet) is None  # nothing new: stay quiet
    with conn:
        conn.execute("INSERT INTO proposals (site_id, kind, risk, status, created_at) VALUES (?, 'title', 'low', 'pending', ?)",
                     (sid, "2026-11-11T10:00:00Z"))  # older, still waiting
        for _ in range(2):
            conn.execute("INSERT INTO proposals (site_id, kind, risk, status, created_at) VALUES (?, 'meta', 'low', 'pending', ?)",
                         (sid, "2026-11-12T03:05:00Z"))
        conn.execute("INSERT INTO issues (site_id, discipline, code, severity, first_seen) VALUES (?, 'technical', 'x', 'high', ?)",
                     (sid, "2026-11-12T03:04:00Z"))
    busy = run_row(conn, summary={"published": [{"id": 1, "ok": True}, {"id": 2, "ok": False}],
                                  "sites": {"demo": {"gsc_error": "expired"}}})
    title, body = notify.message_for_run(conn, busy)
    assert title == "Changes waiting for your approval"
    assert body == ("2 new changes waiting for your approval (3 in total); 1 new serious issue found; "
                    "1 approved change published; 1 scheduled publish failed; 1 step had problems.")
    with conn:
        conn.execute("INSERT INTO issues (site_id, discipline, code, severity, first_seen, resolved_at) "
                     "VALUES (?, 'technical', 'y', 'low', ?, ?)", (sid, "2026-11-01T00:00:00Z", "2026-11-13T03:04:00Z"))
    small_fix = run_row(conn, started="2026-11-13T03:00:00Z")
    assert notify.message_for_run(conn, small_fix) is None  # a small fix alone is not worth a notification
    with conn:
        conn.execute("INSERT INTO issues (site_id, discipline, code, severity, first_seen, resolved_at) "
                     "VALUES (?, 'technical', 'z', 'high', ?, ?)", (sid, "2026-11-01T00:00:00Z", "2026-11-13T03:05:00Z"))
    title, body = notify.message_for_run(conn, small_fix)
    assert title == "Good news: serious SEO issues fixed"
    assert body == "2 issues fixed since the last check (1 serious)."
    failed = run_row(conn, status="failed", summary={"error": "OSError: disk full"})
    assert notify.message_for_run(conn, failed)[0] == "Nightly SEO run failed"


def test_setting_and_sender(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SCC_NO_NOTIFY")
    sent = []
    monkeypatch.setattr(notify, "SENDER", lambda t, b: sent.append((t, b)) or True)
    assert notify.enabled()  # on by default
    assert notify.send("a", "b") and sent == [("a", "b")]
    notify.set_enabled(False)
    assert not notify.enabled() and not notify.send("a", "b") and len(sent) == 1
    assert notify.send("test", "x", force=True) and len(sent) == 2  # the explicit test button still works
    monkeypatch.setenv("SCC_NO_NOTIFY", "1")
    notify.set_enabled(True)
    assert not notify.enabled()


def test_only_unattended_runs_notify(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(notify, "after_run", lambda conn, run_id: calls.append(run_id) or True)
    conn = db.connect()
    try:
        watch.run_nightly(conn, trigger="manual", log=lambda m: None)
        assert calls == []
        r = watch.run_nightly(conn, trigger="schedule", log=lambda m: None)
        assert calls == [r["run_id"]]
    finally:
        conn.close()


def test_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SCC_NO_NOTIFY")
    monkeypatch.setattr(notify, "SENDER", lambda t, b: True)
    monkeypatch.setattr(watch, "scheduled_task", lambda: {"installed": None})
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    assert c.get("/api/system").json()["notifications"] is True
    assert c.post("/api/system/notifications", json={"on": False}).json() == {"notifications": False}
    assert c.get("/api/system").json()["notifications"] is False
    assert c.post("/api/system/notifications/test").json() == {"sent": True}
