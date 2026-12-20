from __future__ import annotations

import os
from http.cookiejar import CookieJar, DefaultCookiePolicy
from datetime import datetime, timezone
from pathlib import Path

APP_NAME = "SEOCommandCenter"
USER_AGENT = "SEOCommandCenterBot/0.1 (+self-audit)"

# Everything the tool keeps lives in its own folder (owner, 15 Dec 2026: "Everything must be on D for now and for
# future"): data/ holds the database, reports and screenshots; runtime/ holds Python, the screenshot browser,
# Lighthouse and temporary files. Nothing goes to C:\Users\...\AppData any more.
ROOT = Path(__file__).resolve().parents[2]
TOOL_FOLDER = (ROOT / "engine" / "scc").is_dir()   # False only if the package was installed somewhere else
RUNTIME = ROOT / "runtime"
OLD_DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")) / APP_NAME


def default_data_dir() -> Path:
    return ROOT / "data" if TOOL_FOLDER else OLD_DATA_DIR


def data_dir() -> Path:
    """Where the local database lives: the tool's own data folder. Override with SCC_DATA_DIR."""
    override = os.environ.get("SCC_DATA_DIR")
    base = Path(override) if override else default_data_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base


def browsers_dir() -> Path:
    """Where Playwright keeps its browsers (screenshots, PDFs, and the Chrome that Lighthouse uses)."""
    return Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or RUNTIME / "ms-playwright")


def _keep_files_in_tool_folder() -> None:
    """Point the browser download and temporary files at runtime/, for this process and the programs it starts."""
    if not TOOL_FOLDER:
        return
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(RUNTIME / "ms-playwright"))
    if os.environ.get("SCC_KEEP_TEMP"):  # opt out: use Windows' own temp folder
        return
    tmp = RUNTIME / "tmp"
    try:
        tmp.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    for name in ("TEMP", "TMP"):
        os.environ[name] = str(tmp)
    import tempfile
    tempfile.tempdir = str(tmp)


_keep_files_in_tool_folder()


def _has_console() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    except Exception:  # noqa: BLE001
        return True


def _hide_helper_windows() -> None:
    """The app and the nightly run have no console (pythonw.exe). Without this, every helper program they start
    (git, Node/Lighthouse, PowerShell, Claude Code, schtasks) opens its own black console window for a moment.
    Children get CREATE_NO_WINDOW unless the caller chose other flags. In a terminal (`seo ...`) nothing changes:
    the helpers share that terminal as before."""
    import subprocess
    import sys

    if sys.platform != "win32" or getattr(subprocess.Popen, "_scc_hides_windows", False) or _has_console():
        return
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        if not kwargs.get("creationflags"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__
    subprocess.Popen._scc_hides_windows = True


_hide_helper_windows()


def db_path() -> Path:
    return data_dir() / "scc.db"


class _RefuseAll(DefaultCookiePolicy):
    def set_ok(self, cookie, request) -> bool:  # noqa: ARG002
        return False


def no_cookies() -> CookieJar:
    """A cookie jar that keeps nothing. Search engines crawl without cookies, so the crawler must too: otherwise
    one visited page (a language switch, a consent choice) changes what every later page shows."""
    return CookieJar(policy=_RefuseAll())


def http_problem(exc: BaseException) -> str:
    """A network error in plain words (the technical name stays in brackets for support)."""
    name = type(exc).__name__
    text = str(exc)
    low = text.lower()
    if "getaddrinfo" in low or "11001" in low or "name or service not known" in low or "nodename nor servname" in low:
        why = "the address does not exist (the domain was not found: check the spelling, or the domain is not set up yet)"
    elif "certificate" in low or "ssl" in low or "tls" in low:
        why = "the site's security certificate is not valid (https is broken on that site)"
    elif "10061" in low or "connection refused" in low or "actively refused" in low:
        why = "nothing answers at that address (the site or the local preview is not running, or the port is wrong)"
    elif "timeout" in name.lower() or "timed out" in low:
        why = "the site took too long to answer"
    elif name == "TooManyRedirects":
        why = "the page redirects in a loop"
    elif name in ("RemoteProtocolError", "ReadError", "WriteError") or "10054" in low:
        why = "the connection broke off (the server closed it)"
    elif name == "ConnectError":
        why = "could not connect (no internet, a firewall, or the site is down)"
    else:
        return f"{name}: {text}"[:300]
    return f"{why} ({name})"


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
