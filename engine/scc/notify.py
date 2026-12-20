"""Desktop notifications after unattended runs.

The plan: "the owner gets a notification, reads a preview, and taps Approve".
After each nightly run this sends one Windows notification, and only when
something new needs the owner: changes waiting for approval that arrived in
this run, new high-severity issues, approved changes that went live, or a step
that failed. Quiet nights stay quiet.

Windows' own notification system (WinRT through PowerShell, no extra library).
The app registers a per-user AppUserModelID under HKCU so notifications carry
the app's name; ``unregister`` removes it. Elsewhere, sending is a no-op.
Turn it off with ``seo notify off`` or the System screen.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from xml.sax.saxutils import escape

from .config import data_dir

APP_ID = "SEOCommandCenter.App"
APP_NAME = "SEO Command Center"
REG_KEY = rf"Software\Classes\AppUserModelId\{APP_ID}"

# Tests (and anything else that must stay silent) replace this: (title, body) -> sent?
SENDER: Callable[[str, str], bool] | None = None


# --------------------------------------------------------------------------- setting

def _settings_path() -> Path:
    return data_dir() / "settings.json"


def _settings() -> dict:
    try:
        return json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def enabled() -> bool:
    if os.environ.get("SCC_NO_NOTIFY"):
        return False
    return bool(_settings().get("notifications", True))


def set_enabled(on: bool) -> None:
    s = _settings()
    s["notifications"] = bool(on)
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- what to say

def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def message_for_run(conn: sqlite3.Connection, run_id: int) -> tuple[str, str] | None:
    """(title, body) for a finished nightly run, or None when nothing needs the owner."""
    run = conn.execute("SELECT * FROM job_runs WHERE id = ?", (run_id,)).fetchone()
    if run is None or run["status"] == "running":
        return None
    summary = json.loads(run["summary"] or "{}")
    since = run["started_at"]
    if run["status"] == "failed":
        return ("Nightly SEO run failed",
                f"{(summary.get('error') or 'Unknown error')[:160]}. Open SEO Command Center → System for details.")
    new_pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending' AND created_at >= ?",
                               (since,)).fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0]
    new_high = conn.execute("""SELECT COUNT(*) FROM issues WHERE severity = 'high' AND resolved_at IS NULL
                               AND first_seen >= ?""", (since,)).fetchone()[0]
    # Good news counts too: issues this run's audit no longer found (fixed on the site, or the page is gone).
    fixed = {r["severity"]: r["n"] for r in conn.execute(
        """SELECT severity, COUNT(*) n FROM issues WHERE resolved_at >= ? GROUP BY severity""", (since,))}
    fixed_all, fixed_high = sum(fixed.values()), fixed.get("high", 0)
    published = sum(1 for x in summary.get("published", []) if x.get("ok"))
    failed_publish = sum(1 for x in summary.get("published", []) if not x.get("ok"))
    step_errors = [k for s in (summary.get("sites") or {}).values() for k in s if k.endswith("_error")]
    site_alerts = [(name, a) for name, s in (summary.get("sites") or {}).items()
                   for a in (s.get("hack_alerts") or []) + (s.get("site_alerts") or [])]  # a possible hack first
    dropped = [(name, u) for name, s in (summary.get("sites") or {}).items() for u in (s.get("index") or {}).get("dropped") or []]
    changed = [(name, s["page_changes"]) for name, s in (summary.get("sites") or {}).items() if s.get("page_changes")]
    not_live = sum(1 for v in summary.get("verified") or [] if v.get("state") == "missing" and v.get("overdue"))
    traffic = [(name, a) for name, s in (summary.get("sites") or {}).items() for a in s.get("alerts") or []
               if a.get("severity") == "high"]

    parts = []
    for name, a in site_alerts[:2]:
        parts.append(a["message"])
    if traffic:
        name, first = traffic[0]
        parts.append(f"{name}: {first['message']}" + (f" (+{len(traffic) - 1} more)" if len(traffic) > 1 else ""))
    if changed:
        name, ch = changed[0]
        ex = ch["examples"][0]
        parts.append(f"{name}: {_plural(ch['red'], 'page')} changed unexpectedly, e.g. {ex['url']}: {ex['why']}")
    links = [(name, a) for name, s in (summary.get("sites") or {}).items()
             for a in (s.get("review_alerts") or []) + (s.get("link_alerts") or [])]
    if links:
        name, a = links[0]
        parts.append(f"{name}: {a['message']}")
    if dropped:
        name, url = dropped[0]
        parts.append(f"{name}: {_plural(len(dropped), 'page')} dropped out of Google, e.g. {url}")
    if not_live:
        parts.append(f"{_plural(not_live, 'published change')} not found on the live page (History)")
    if new_pending:
        parts.append(f"{_plural(new_pending, 'new change')} waiting for your approval"
                     + (f" ({pending} in total)" if pending > new_pending else ""))
    if new_high:
        parts.append(f"{_plural(new_high, 'new serious issue')} found")
    if published:
        parts.append(f"{_plural(published, 'approved change')} published")
    if fixed_all and (parts or fixed_high):
        parts.append(f"{_plural(fixed_all, 'issue')} fixed since the last check"
                     + (f" ({fixed_high} serious)" if fixed_high else ""))
    if failed_publish:
        parts.append(f"{_plural(failed_publish, 'scheduled publish', 'scheduled publishes')} failed")
    if step_errors:
        parts.append(f"{_plural(len(step_errors), 'step')} had problems")
    if not parts:
        return None
    title = ("Website problem: act now" if any(a["severity"] == "high" for _, a in site_alerts) else
             "Website reminder" if site_alerts else
             "Google traffic dropped" if traffic else
             "Pages dropped out of Google" if dropped else
             "Pages changed unexpectedly" if changed else
             "A published change is not live" if not_live else
             "Changes waiting for your approval" if new_pending else
             "New serious SEO issues" if new_high else
             "Nightly SEO run: needs a look" if (failed_publish or step_errors) else
             "Good news: serious SEO issues fixed" if fixed_high and len(parts) == 1 else "Nightly SEO run finished")
    return title, "; ".join(parts) + "."


# --------------------------------------------------------------------------- sending (Windows)

def register(icon: Path | None = None) -> None:
    """Give notifications the app's name and icon (per user, HKCU only)."""
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        if icon is not None and icon.exists():
            winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, str(icon))


def unregister() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REG_KEY)
        return True
    except OSError:
        return False


def _icon_png() -> Path | None:
    try:
        from . import app

        p = app.ICON.with_suffix(".png")
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(app._icon_png(256))
        return p
    except Exception:  # an icon is nice to have, never a reason not to notify
        return None


TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{xml}'))
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}').Show(
  (New-Object Windows.UI.Notifications.ToastNotification $doc))
"""


def _windows_toast(title: str, body: str) -> bool:
    try:
        register(_icon_png())
    except OSError:
        pass
    xml = (f'<toast><visual><binding template="ToastGeneric"><text>{escape(title[:120])}</text>'
           f"<text>{escape(body[:400])}</text></binding></visual></toast>")
    script = TOAST_PS.replace("{xml}", base64.b64encode(xml.encode()).decode()).replace("{app_id}", APP_ID)
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
                           capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0


def send(title: str, body: str, *, force: bool = False) -> bool:
    """Show a notification. Returns whether it was shown (False when turned off or unsupported)."""
    if not force and not enabled():
        return False
    if SENDER is not None:
        return SENDER(title, body)
    if os.environ.get("SCC_NO_NOTIFY") or sys.platform != "win32":
        return False
    return _windows_toast(title, body)


def after_run(conn: sqlite3.Connection, run_id: int) -> bool:
    msg = message_for_run(conn, run_id)
    return send(*msg) if msg else False
