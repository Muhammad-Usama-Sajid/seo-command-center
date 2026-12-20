"""The installer must rebuild a Python environment that was copied from another PC.

Found on 2026-12-14: after the move to the new PC, engine\\.venv still pointed to the old PC's Python
(C:\\Users\\olduser\\...). The old installer only made a .venv when the folder was missing, so it kept the broken one
and the desktop shortcut did nothing.
"""
from __future__ import annotations

from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "scripts" / "install.ps1"


def _text() -> str:
    return INSTALL.read_text(encoding="utf-8")


def test_installer_checks_that_an_existing_venv_runs():
    text = _text()
    # It runs the venv's own Python before trusting it.
    assert '& $venvPy -c "import sys"' in text
    # A venv that does not run is removed, so a fresh one is made.
    assert "Remove-Item -Recurse -Force $venvDir" in text
    check = text.index('& $venvPy -c "import sys"')
    make = text.index("-m venv $venvDir")
    assert check < make


def test_installer_keeps_windows_line_endings():
    raw = INSTALL.read_bytes()
    assert b"\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")
