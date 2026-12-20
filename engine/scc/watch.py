"""Night Watch: the unattended side of the app.

- Runs the nightly job (crawl + audit, Search Console pull, weekly speed tests, scheduled publishes,
  results measuring) and records every run.
- Catch-up: when the app opens and the last good run is over a day old (the PC was off at 3 am),
  it runs in the background. A lock file stops two runs overlapping (app + scheduled task).
- Backs the database up after each run (keeps the last 14) with SQLite's online backup.
- Health: last runs, per-site errors, backups, Search Console connection problems, scheduled task.
Nothing here approves anything: scheduled publishing only runs changes a person already approved.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db
from . import sites as sites_mod
from .config import data_dir, db_path, utcnow

KEEP_BACKUPS = 14
DUE_AFTER_HOURS = 22
LOCK_STALE_HOURS = 6
TASK_NAME = "SEO Command Center nightly"
UNATTENDED = ("schedule", "catch_up")


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# --------------------------------------------------------------------------- lock

def _lock_path() -> Path:
    p = data_dir() / "locks"
    p.mkdir(parents=True, exist_ok=True)
    return p / "nightly.lock"


def _acquire() -> bool:
    lock = _lock_path()
    if lock.exists() and time.time() - lock.stat().st_mtime > LOCK_STALE_HOURS * 3600:
        lock.unlink(missing_ok=True)  # a run that crashed hours ago must not block forever
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        f.write(f"{os.getpid()} {utcnow()}")
    return True


def _release() -> None:
    _lock_path().unlink(missing_ok=True)


def running() -> bool:
    lock = _lock_path()
    return lock.exists() and time.time() - lock.stat().st_mtime <= LOCK_STALE_HOURS * 3600


# --------------------------------------------------------------------------- backups

def backup(conn: sqlite3.Connection, folder: Path | None = None) -> Path:
    """A consistent copy of the database (safe while the app is running)."""
    folder = folder or data_dir() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"scc-{datetime.now().strftime('%Y-%m-%d-%H%M')}.db"
    dest = sqlite3.connect(target)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    for old in sorted(folder.glob("scc-*.db"))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    return target


def backups(folder: Path | None = None) -> list[dict]:
    folder = folder or data_dir() / "backups"
    if not folder.exists():
        return []
    return [{"file": str(p), "size": p.stat().st_size,
             "at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for p in sorted(folder.glob("scc-*.db"), reverse=True)]


# --------------------------------------------------------------------------- runs

def run_nightly(conn: sqlite3.Connection, *, trigger: str = "manual", log=print, **kw) -> dict:
    """The nightly job with a run record, a lock and a backup. Returns {'skipped': ...} if another run is going."""
    from . import jobs

    from . import demo

    if not _acquire():
        return {"skipped": "another run is in progress"}
    if demo.info() is not None:
        kw["gsc_pull"] = False  # practice mode: its Search Console numbers are invented, there is nothing to pull
    with conn:
        cur = conn.execute("INSERT INTO job_runs (kind, trigger, started_at, status) VALUES ('nightly', ?, ?, 'running')",
                           (trigger, utcnow()))
    run_id = cur.lastrowid
    summary: dict = {}
    status = "failed"
    try:
        summary = jobs.nightly(conn, log=log, **kw)
        errors = [f"{site}: {k}" for site, s in summary.get("sites", {}).items() for k in s if k.endswith("_error")]
        errors += [f"publish #{x['id']}" for x in summary.get("published", []) if not x.get("ok")]
        status = "partial" if errors else "ok"
        try:
            summary["backup"] = str(backup(conn))
        except (OSError, sqlite3.Error) as exc:
            summary["backup_error"] = f"{type(exc).__name__}: {exc}"
            status = "partial"
        return {"run_id": run_id, "status": status, **summary}
    except Exception as exc:
        summary = {"error": f"{type(exc).__name__}: {exc}"}
        raise
    finally:
        with conn:
            conn.execute("UPDATE job_runs SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
                         (utcnow(), status, json.dumps(summary, default=str)[:200_000], run_id))
        _release()
        if trigger in UNATTENDED:  # someone who clicked "Run now" is already looking at the result
            try:
                from . import notify

                notify.after_run(conn, run_id)
            except Exception:  # a notification must never break the run
                pass


def last_good(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("""SELECT * FROM job_runs WHERE kind = 'nightly' AND status IN ('ok', 'partial')
                           ORDER BY id DESC LIMIT 1""").fetchone()


def due(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    last = last_good(conn)
    if last is None:
        return True
    return (now or datetime.now(timezone.utc)) - _parse(last["started_at"]) > timedelta(hours=DUE_AFTER_HOURS)


def catch_up_in_background(*, delay: float = 20.0, path: Path | None = None) -> threading.Thread | None:
    """Start the nightly job in a background thread if it is due. The delay lets the window open first."""
    conn = db.connect(path)
    try:
        is_due = due(conn)
        has_sites = bool(sites_mod.list_sites(conn))
    finally:
        conn.close()
    if not (is_due and has_sites) or running():
        return None

    def work() -> None:
        time.sleep(delay)
        c = db.connect(path)
        try:
            run_nightly(c, trigger="catch_up", log=lambda m: None)
        except Exception:  # recorded in job_runs; never crash the app
            pass
        finally:
            c.close()

    t = threading.Thread(target=work, name="scc-catch-up", daemon=True)
    t.start()
    return t


# --------------------------------------------------------------------------- health

GSC_RECONNECT_HINTS = ("invalid_grant", "expired", "revoked", "unauthorized", "401")


def task_command(at: str = "03:00") -> list[str]:
    import re

    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise ValueError("time must be HH:MM (24h)")
    # pythonw.exe has no console, so the nightly run never opens a black window (seo.exe did, every night).
    exe = Path(sys.executable).with_name("pythonw.exe")
    return ["schtasks", "/Create", "/F", "/SC", "DAILY", "/ST", at, "/TN", TASK_NAME,
            "/TR", f'"{exe}" -m scc.cli jobs run --trigger schedule']


def install_task(at: str = "03:00") -> str:
    """Register the nightly job with Windows Task Scheduler (this user, no admin rights)."""
    if sys.platform != "win32":
        raise RuntimeError("the nightly task is installed with Windows Task Scheduler; on this system use cron")
    p = subprocess.run(task_command(at), capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip() or "Task Scheduler refused the task")
    return p.stdout.strip()


def scheduled_task() -> dict:
    """Is the Windows Task Scheduler task installed? (Only checked on Windows.)"""
    if sys.platform != "win32":
        return {"installed": None, "note": "not Windows"}
    try:
        p = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {"installed": None, "note": "could not ask Task Scheduler"}
    if p.returncode != 0:
        return {"installed": False}
    info = {}
    for line in p.stdout.splitlines():
        k, _, v = line.partition(":")
        if k.strip() in ("Next Run Time", "Status"):
            info[k.strip().lower().replace(" ", "_")] = v.strip()
    return {"installed": True, **info}


def health(conn: sqlite3.Connection, *, check_task: bool = True) -> dict:
    runs = []
    for r in conn.execute("SELECT * FROM job_runs WHERE kind = 'nightly' ORDER BY id DESC LIMIT 10"):
        s = json.loads(r["summary"] or "{}")
        errors = {site: {k: v for k, v in x.items() if k.endswith("_error")}
                  for site, x in (s.get("sites") or {}).items() if any(k.endswith("_error") for k in x)}
        runs.append({"id": r["id"], "trigger": r["trigger"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                     "status": r["status"], "errors": errors, "error": s.get("error"),
                     "published": sum(1 for x in s.get("published", []) if x.get("ok")),
                     "measured": len(s.get("measured", []))})
    sites = []
    for site in sites_mod.list_sites(conn):  # not client audits: they are one-time audits
        last_crawl = conn.execute("SELECT MAX(finished_at) FROM crawl_runs WHERE site_id = ? AND status = 'done'",
                                  (site["id"],)).fetchone()[0]
        last_gsc = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site["id"],)).fetchone()[0]
        sw = json.loads(site["config"] or "{}").get("watch") or {}
        sites.append({"name": site["name"], "last_crawl": last_crawl, "gsc_property": site["gsc_property"],
                      "gsc_data_until": last_gsc,
                      "site_watch": {"checked_at": sw.get("checked_at"), "homepage": sw.get("homepage"),
                                     "certificate": sw.get("certificate"), "domain": sw.get("domain")} if sw else None})
    gsc_conn = conn.execute("SELECT created_at FROM connections WHERE provider = 'google'").fetchone()
    latest_gsc_error = next((err for run in runs for e in run["errors"].values() for k, err in e.items() if k == "gsc_error"), None)
    warnings = []
    if latest_gsc_error and "not connected" in latest_gsc_error.lower():
        warnings.append("A site is linked to a Search Console property, but Search Console is not connected yet. "
                        "Run: seo gsc auth --client-secrets <file>")
    elif latest_gsc_error and any(h in latest_gsc_error.lower() for h in GSC_RECONNECT_HINTS):
        warnings.append("Search Console needs reconnecting (its sign-in expired). Run: seo gsc auth --client-secrets <file>. "
                        "Tip: publish the Google Cloud app (Audience → Publish) so sign-ins stop expiring after 7 days.")
    elif gsc_conn and any(s["gsc_property"] for s in sites) and runs and not any(s["gsc_data_until"] for s in sites):
        warnings.append("Search Console is connected but no data has arrived yet.")
    last = last_good(conn)
    if last is None and any(True for _ in sites):
        warnings.append("The nightly job has never run. It runs when the app is open, or install it: seo jobs install --yes")
    elif last is not None and due(conn):
        warnings.append(f"The last nightly run was {last['started_at'][:16].replace('T', ' ')} UTC (over a day ago).")
    if runs and runs[0]["status"] == "failed":
        warnings.append(f"The last run failed: {runs[0]['error'] or 'see the run list'}")
    return {"runs": runs, "sites": sites, "backups": backups()[:KEEP_BACKUPS], "running": running(), "due": due(conn),
            "gsc_connected": bool(gsc_conn), "gsc_connected_at": gsc_conn["created_at"] if gsc_conn else None,
            "task": scheduled_task() if check_task else {"installed": None}, "warnings": warnings,
            "database": str(db_path())}
