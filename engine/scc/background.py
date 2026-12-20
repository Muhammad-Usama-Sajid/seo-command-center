"""Background jobs for the dashboard: a long task keeps running while the owner opens other screens.

Every button that takes more than a few seconds (crawl, speed test, website audit, report, prospect check) starts a
job here instead of working inside the click. The sidebar's Activity panel and each screen read the jobs back with
all_jobs(), so a running task stays visible everywhere and its screen picks it up again when reopened.

Jobs live in memory: they belong to this app window and end with it. The older job registries (screenshots,
client audits, fixes, lost addresses, setup, nightly run) are merged into all_jobs() so the panel shows them too.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from .config import utcnow

KEEP_FINISHED_S = 15 * 60   # finished jobs stay listed this long (so a screen opened later still sees the result)

_jobs: dict[tuple[str, str], dict] = {}
_lock = threading.Lock()

LABELS = {"crawl": "Crawl", "speed": "Speed test", "audit_report": "Website audit", "report": "Report",
          "prospect": "Prospect check", "visual": "Screenshots", "client_audit": "Client audit", "fix": "Fix",
          "lost_urls": "Old addresses", "setup": "Setup", "nightly": "Nightly check", "marketing": "Marketing",
          "index_check": "Google index check", "hack_check": "Hack check", "bing": "Backlinks from Bing",
          "broken_links": "Broken-link finder", "business_profile": "Google Business Profile"}


class JobRunning(RuntimeError):
    pass


def start(kind: str, key: str, work: Callable[[Callable[..., None]], dict | None], *, label: str | None = None,
          site: str | None = None) -> dict:
    """Run work(progress) in a thread. progress(step, done=None, total=None) updates what the screens show; the
    dict work returns is kept as the job's result. Raises JobRunning when the same job is already running."""
    with _lock:
        old = _jobs.get((kind, key))
        if old and old.get("running"):
            raise JobRunning(f"{LABELS.get(kind, kind)} is already running{f' for {site}' if site else ''}.")
        job = {"id": f"{kind}:{key}", "kind": kind, "key": key, "site": site, "label": label or LABELS.get(kind, kind),
               "running": True, "started_at": utcnow(), "step": "Starting", "done": None, "total": None}
        _jobs[(kind, key)] = job

    def progress(step: str, done: int | None = None, total: int | None = None) -> None:
        with _lock:
            job.update(step=step, done=done, total=total)

    def run() -> None:
        try:
            result = work(progress)
            with _lock:
                job.update(running=False, finished_at=utcnow(), result=result or {}, error=None, step="Done")
        except Exception as exc:  # noqa: BLE001  (shown on the screen and in the Activity panel)
            msg = str(exc).strip() or type(exc).__name__
            with _lock:
                job.update(running=False, finished_at=utcnow(), result=None, error=msg[:400], step="Stopped")

    threading.Thread(target=run, name=f"scc-job-{kind}-{key}", daemon=True).start()
    return dict(job)


def get(kind: str, key: str) -> dict:
    with _lock:
        return dict(_jobs.get((kind, key)) or {"running": False})


def _light(job: dict) -> dict:
    """A job without bulky result fields (a report's HTML): the list is read every few seconds."""
    out = dict(job)
    if isinstance(out.get("result"), dict):
        out["result"] = {k: v for k, v in out["result"].items() if k != "html"}
    return out


def _expired(job: dict, now: float) -> bool:
    if job.get("running") or not job.get("finished_at"):
        return False
    try:
        t = time.mktime(time.strptime(job["finished_at"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
    except ValueError:
        return False
    return now - t > KEEP_FINISHED_S


def _others() -> list[dict]:
    """The older registries, in the same shape (best effort: one failing never hides the rest)."""
    out: list[dict] = []

    def add(kind: str, key: str, st: dict, step: str | None = None, site: str | None = None) -> None:
        if not st or (not st.get("running") and not st.get("finished_at")):
            return
        out.append({"id": f"{kind}:{key}", "kind": kind, "key": key, "site": site if site is not None else key,
                    "label": LABELS.get(kind, kind), "running": bool(st.get("running")),
                    "started_at": st.get("started_at"), "finished_at": st.get("finished_at"),
                    "step": step or st.get("step") or st.get("current") or ("Working" if st.get("running") else "Done"),
                    "done": st.get("done"), "total": st.get("total"), "error": st.get("error")})

    try:
        from . import visual
        with visual._jobs_lock:
            items = [(k, dict(v)) for k, v in visual._jobs.items()]
        for k, v in items:
            add("visual", k, v, step=(f"Page {min((v.get('done') or 0) + 1, v.get('total') or 1)} of {v.get('total')}"
                                      if v.get("running") and v.get("total") else None))
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import clientaudit
        with clientaudit._lock:
            items = [(k, dict(v)) for k, v in clientaudit._jobs.items()]
        for k, v in items:
            add("client_audit", k, v)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import fixer
        with fixer._lock:
            items = [(k, dict(v)) for k, v in fixer._jobs.items()]
        for k, v in items:
            add("fix", k, v)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import watch
        if watch.running():
            add("nightly", "all", {"running": True}, step="Crawling and checking every site", site="")
    except Exception:  # noqa: BLE001
        pass
    return out


def all_jobs() -> list[dict]:
    """Running jobs first, then the recently finished ones, newest first."""
    now = time.time()
    with _lock:
        for k in [k for k, j in _jobs.items() if _expired(j, now)]:
            _jobs.pop(k, None)
        mine = [_light(j) for j in _jobs.values()]
    items = mine + [j for j in _others() if not _expired(j, now)]
    items.sort(key=lambda j: str(j.get("finished_at") or j.get("started_at") or ""), reverse=True)  # newest first
    items.sort(key=lambda j: not j["running"])  # stable: running ones on top
    return items[:30]
