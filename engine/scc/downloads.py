"""Saving downloads from the desktop window with the right file type.

pywebview's own download handler always shows a Save dialog with only "All files (*.*)", so a PDF report did
not look like a PDF. In the desktop window the dashboard calls save_download() instead: the file is fetched from
the local API and saved through a Save dialog that offers the file's real type first.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

# Extension -> Save dialog filter (pywebview format: "Description (*.ext)"; the description may hold only
# letters, digits and spaces).
FILE_TYPES = {
    ".pdf": "PDF document (*.pdf)",
    ".html": "Web page (*.html)",
    ".zip": "ZIP archive (*.zip)",
    ".csv": "CSV file (*.csv)",
    ".json": "JSON file (*.json)",
    ".md": "Markdown text (*.md)",
}
ALL_FILES = "All files (*.*)"


def file_types(filename: str) -> tuple[str, ...]:
    """The Save dialog's type list: the file's own type first, then All files."""
    own = FILE_TYPES.get(Path(filename).suffix.lower())
    return (own, ALL_FILES) if own else (ALL_FILES,)


def with_extension(target: str, filename: str) -> str:
    """Add the download's extension when the person typed a name without it."""
    ext = Path(filename).suffix
    return target if not ext or target.lower().endswith(ext.lower()) else target + ext


def safe_filename(filename: str) -> str:
    """Only a plain file name may be suggested (no folders, no path tricks)."""
    name = Path(str(filename).replace("\\", "/")).name.strip()
    return name or "download"


class Saver:
    """Fetches a file from the local API (with the session token) and saves it where the person chooses."""

    def __init__(self, port: int, token: str, ask_path: Callable[[str, tuple[str, ...]], str | None],
                 downloads_dir: Path | None = None, opener: Callable = urllib.request.urlopen):
        self.port, self.token, self.ask_path, self.opener = port, token, ask_path, opener
        self.downloads_dir = downloads_dir or Path.home() / "Downloads"

    def save_download(self, path: str, filename: str) -> dict:
        """Called from the dashboard: {"saved": True, "path": ...}, {"saved": False, "cancelled": True} or
        {"saved": False, "error": ...}."""
        path = str(path)
        if not path.startswith("/") or path.startswith("//") or "\\" in path:
            return {"saved": False, "error": "not a dashboard file"}
        name = safe_filename(filename)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api{path}", headers={"X-SCC-Token": self.token})
        try:
            with self.opener(req, timeout=300) as res:
                data = res.read()
        except urllib.error.HTTPError as exc:
            detail = exc.reason
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("detail") or detail
            except Exception:
                pass
            return {"saved": False, "error": str(detail)}
        except OSError as exc:
            return {"saved": False, "error": f"could not read the file: {exc}"}
        target = self.ask_path(name, file_types(name))
        if not target:
            return {"saved": False, "cancelled": True}
        target = with_extension(target, name)
        try:
            Path(target).write_bytes(data)
        except OSError as exc:
            return {"saved": False, "error": f"could not save: {exc}"}
        return {"saved": True, "path": target}


def window_asker(window, directory: Path) -> Callable[[str, tuple[str, ...]], str | None]:
    """A Save dialog on the pywebview window."""

    def ask(name: str, types: tuple[str, ...]) -> str | None:
        import webview

        result = window.create_file_dialog(webview.FileDialog.SAVE, directory=str(directory),
                                           save_filename=name, file_types=types)
        if not result:
            return None
        return result if isinstance(result, str) else result[0]

    return ask
