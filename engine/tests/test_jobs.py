from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from scc import checks, cli, jobs, proposals as P, sites
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE
from .test_proposals import repo  # noqa: F401  (fixture)


@pytest.fixture
def site(conn, transport, repo):  # noqa: F811
    sid = sites.add_site(conn, "demo", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, result, started_at="2026-11-12T00:00:00Z", max_pages=500)
    checks.run_audit(conn, sid)
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main", "live_from_repo": True,
                                    "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}]})
    return sites.get_site(conn, "demo")


def test_parse_when():
    assert jobs.parse_when("2026-11-20T09:30+00:00") == "2026-11-20T09:30:00Z"
    assert jobs.parse_when("2026-11-20").endswith("Z")
    with pytest.raises(ValueError):
        jobs.parse_when("next tuesday")


def test_only_approved_can_be_scheduled_and_due_ones_publish(conn, site):
    pid = P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="", created_by="t")
    with pytest.raises(ValueError, match="only approved"):
        jobs.schedule(conn, pid, "2026-11-20T00:00:00Z", actor="me")
    P.approve(conn, pid, decided_by="me")
    jobs.schedule(conn, pid, "2026-11-20T00:00:00Z", actor="me")

    assert jobs.run_due(conn, now=datetime(2026, 11, 19, tzinfo=timezone.utc)) == []
    assert P._get(conn, pid)["status"] == "approved"
    assert jobs.run_due(conn, now=datetime(2026, 11, 20, 1, tzinfo=timezone.utc)) == [{"id": pid, "ok": True}]
    row = P._get(conn, pid)
    assert row["status"] == "published" and row["published_at"]
    assert P.history(conn, pid)["publish_events"][0]["ok"] == 1


def test_scheduler_never_publishes_unapproved(conn, site):
    pid = P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="", created_by="t")
    with conn:  # even if a schedule somehow got onto a pending proposal
        conn.execute("UPDATE proposals SET scheduled_at = '2000-01-01T00:00:00Z' WHERE id = ?", (pid,))
    assert jobs.run_due(conn) == []
    assert P._get(conn, pid)["status"] == "pending"


def test_measure_windows(conn, site):
    pid = P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    P.publish(conn, pid, actor="me")
    pub = date(2026, 8, 1)
    with conn:
        conn.execute("UPDATE proposals SET published_at = ? WHERE id = ?", (f"{pub}T10:00:00Z", pid))
        rows = []
        for i in range(-90, 90):
            d = pub + timedelta(days=i)
            clicks, imp, pos = (1, 50, 14.0) if i < 0 else (3, 80, 9.0)
            rows.append((site["id"], d.isoformat(), f"{BASE}/about", "", clicks, imp, clicks / imp, pos))
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)

    # 20 days after publishing: only the 14-day window is complete (3-day GSC lag).
    done = jobs.measure(conn, today=pub + timedelta(days=20))
    assert [d["window"] for d in done] == [14]
    res = json.loads(P._get(conn, pid)["results"])["14"]
    assert res["before"]["clicks"] == 14 and res["after"]["clicks"] == 42
    assert res["delta"]["avg_position"] == -5.0 and res["enough_data"]
    assert P._get(conn, pid)["status"] == "published"

    assert jobs.measure(conn, today=pub + timedelta(days=20)) == []  # idempotent
    jobs.measure(conn, today=pub + timedelta(days=100))
    row = P._get(conn, pid)
    assert row["status"] == "measured" and set(json.loads(row["results"])) == {"14", "30", "90"}


def test_measure_against_untouched_pages(conn, site):
    """The whole site doubled (season, Google update): the changed page doubling too is no effect."""
    pid = P.create(conn, site, f"{BASE}/about", "title", "About Example Co", reason="", created_by="t")
    P.approve(conn, pid, decided_by="me")
    P.publish(conn, pid, actor="me")
    pub = date(2026, 8, 1)
    with conn:
        conn.execute("UPDATE proposals SET published_at = ? WHERE id = ?", (f"{pub}T10:00:00Z", pid))
        rows = []
        for i in range(-14, 14):
            d = (pub + timedelta(days=i)).isoformat()
            f = 2 if i >= 0 else 1
            rows += [(site["id"], d, f"{BASE}/about", "", 5 * f, 100, 0.05, 5.0),
                     (site["id"], d, f"{BASE}/new", "", 10 * f, 200, 0.05, 5.0)]
        conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    jobs.measure(conn, today=pub + timedelta(days=20))
    res = json.loads(P._get(conn, pid)["results"])["14"]
    assert res["delta"]["clicks"] == 70  # raw: looks like a win
    assert res["control"]["growth"] == 2.0 and res["uplift_clicks"] == 0.0
    assert res["verdict"] == "no clear effect"


def test_jobs_install_only_prints_without_yes(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    import subprocess

    def boom(*a, **k):
        raise AssertionError("schtasks must not run without --yes")

    monkeypatch.setattr(subprocess, "run", boom)
    out = CliRunner().invoke(cli.app, ["jobs", "install", "--at", "03:00"])
    assert out.exit_code == 0 and "schtasks" in out.output and "--yes" in out.output
    assert CliRunner().invoke(cli.app, ["jobs", "install", "--at", "25:00"]).exit_code == 1
