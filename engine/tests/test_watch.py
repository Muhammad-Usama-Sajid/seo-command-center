from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from scc import api, db, jobs, sites, watch


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    conn = db.connect()
    sites.add_site(conn, "s", "https://example.test", "custom")
    yield conn
    conn.close()


def fake_nightly(errors=False):
    def nightly(conn, log=print, **kw):
        s = {"audit": {"open": 1}}
        if errors:
            s["gsc_error"] = "RefreshError: ('invalid_grant: Token has been expired or revoked.')"
        return {"sites": {"s": s}, "published": [], "measured": []}
    return nightly


def test_run_records_backs_up_and_locks(env, monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "nightly", fake_nightly())
    r = watch.run_nightly(env, trigger="schedule")
    assert r["status"] == "ok" and r["backup"].endswith(".db")
    copy = sqlite3.connect(r["backup"])
    assert copy.execute("SELECT name FROM sites").fetchone()[0] == "s"  # a real, consistent copy
    copy.close()
    run = env.execute("SELECT * FROM job_runs").fetchone()
    assert run["status"] == "ok" and run["trigger"] == "schedule" and run["finished_at"]
    assert not watch.running()  # lock released
    watch._acquire()
    assert watch.run_nightly(env)["skipped"]  # no overlapping runs
    watch._release()


def test_errors_failures_and_health_warnings(env, monkeypatch):
    monkeypatch.setattr(jobs, "nightly", fake_nightly(errors=True))
    assert watch.run_nightly(env)["status"] == "partial"
    h = watch.health(env, check_task=False)
    assert h["runs"][0]["errors"] == {"s": {"gsc_error": "RefreshError: ('invalid_grant: Token has been expired or revoked.')"}}
    assert any("reconnecting" in w for w in h["warnings"])

    def boom(conn, log=print, **kw):
        raise RuntimeError("disk full")
    monkeypatch.setattr(jobs, "nightly", boom)
    with pytest.raises(RuntimeError):
        watch.run_nightly(env)
    h = watch.health(env, check_task=False)
    assert h["runs"][0]["status"] == "failed" and any("disk full" in w for w in h["warnings"])
    assert not watch.running()


def test_practice_mode_skips_search_console(env, monkeypatch):
    seen = {}

    def nightly(conn, log=print, **kw):
        seen.update(kw)
        return {"sites": {}, "published": [], "measured": []}
    monkeypatch.setattr(jobs, "nightly", nightly)
    monkeypatch.setattr("scc.demo.info", lambda: {"site_url": "http://127.0.0.1:4400"})
    watch.run_nightly(env)
    assert seen["gsc_pull"] is False


def test_not_connected_is_not_called_expired(env, monkeypatch):
    def nightly(conn, log=print, **kw):
        return {"sites": {"s": {"gsc_error": "NotAuthorized: Search Console is not connected. Run: seo gsc auth"}},
                "published": [], "measured": []}
    monkeypatch.setattr(jobs, "nightly", nightly)
    watch.run_nightly(env)
    w = " ".join(watch.health(env, check_task=False)["warnings"])
    assert "not connected yet" in w and "expired" not in w


def test_due_and_catch_up(env, monkeypatch):
    assert watch.due(env)  # never ran
    monkeypatch.setattr(jobs, "nightly", fake_nightly())
    watch.run_nightly(env)
    assert not watch.due(env)
    assert watch.due(env, now=datetime.now(timezone.utc) + timedelta(hours=23))
    assert watch.catch_up_in_background(delay=0) is None  # not due: nothing started
    with env:
        env.execute("UPDATE job_runs SET started_at = '2026-01-01T00:00:00Z'")
    t = watch.catch_up_in_background(delay=0)
    t.join(timeout=10)
    assert env.execute("SELECT trigger FROM job_runs ORDER BY id DESC").fetchone()[0] == "catch_up"


def test_backups_are_pruned(env, tmp_path):
    folder = tmp_path / "b"
    folder.mkdir()
    for i in range(20):
        (folder / f"scc-2026-01-{i + 1:02d}-0300.db").write_bytes(b"x")
    watch.backup(env, folder)
    files = sorted(p.name for p in folder.glob("scc-*.db"))
    assert len(files) == watch.KEEP_BACKUPS and files[0] == "scc-2026-01-08-0300.db"


def test_endpoints(env, monkeypatch):
    monkeypatch.setattr(watch, "scheduled_task", lambda: {"installed": False})
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    h = c.get("/api/system").json()
    assert h["due"] and any("never run" in w for w in h["warnings"])
    assert c.post("/api/system/backup").json()["file"].endswith(".db")
    watch._acquire()
    assert c.post("/api/system/run").status_code == 409
    watch._release()
