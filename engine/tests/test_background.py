"""Long tasks run as background jobs: they survive changing screens and every screen can see them."""

from __future__ import annotations

import threading
import time

import pytest

from scc import background as jobs


def wait(kind, key, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = jobs.get(kind, key)
        if not j.get("running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_job_runs_reports_progress_and_keeps_its_result():
    gate = threading.Event()

    def work(progress):
        progress("Page 1 of 2", 0, 2)
        gate.wait(5)
        return {"tested": 2}
    j = jobs.start("speed", "t-site", work, site="t-site")
    assert j["running"] and j["label"] == "Speed test"
    time.sleep(0.1)
    listed = [x for x in jobs.all_jobs() if x["id"] == "speed:t-site"][0]
    assert listed["running"] and listed["step"] == "Page 1 of 2" and listed["total"] == 2
    with pytest.raises(jobs.JobRunning, match="already running for t-site"):
        jobs.start("speed", "t-site", work, site="t-site")
    gate.set()
    done = wait("speed", "t-site")
    assert done["result"] == {"tested": 2} and done["error"] is None and done["finished_at"]


def test_failed_job_keeps_the_reason():
    def work(progress):
        raise RuntimeError("Lighthouse is not set up")
    jobs.start("speed", "t-fail", work)
    assert wait("speed", "t-fail")["error"] == "Lighthouse is not set up"


def test_crawl_runs_in_the_background_and_shows_in_jobs(tmp_path, monkeypatch, transport):
    from fastapi.testclient import TestClient

    from scc import api, db, launch, sites
    from scc.crawler import Crawler

    from .conftest import BASE

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SCC_NO_VISUAL", "1")
    conn = db.connect()
    sites.add_site(conn, "demo", BASE, "custom")
    conn.close()
    monkeypatch.setattr(launch, "make_crawler", lambda site, **kw: Crawler(BASE, delay=0, transport=transport, **kw))
    c = TestClient(api.create_app("t"), base_url="http://127.0.0.1:8765")
    c.headers["X-SCC-Token"] = "t"
    r = c.post("/api/sites/demo/crawl", json={"background": True, "max_pages": 20}).json()
    assert r["started"] and r["job"]["kind"] == "crawl"
    done = wait("crawl", "demo")
    assert done["error"] is None and done["result"]["urls"] > 0
    listed = c.get("/api/jobs").json()["jobs"]
    assert any(j["id"] == "crawl:demo" and not j["running"] for j in listed)
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM crawl_runs").fetchone()[0] == 1
