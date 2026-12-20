"""The app never opens black command windows (owner, 15 Dec 2026: "It always opening CMDs why cant it work
professionally"). Before: the nightly task ran seo.exe (a console program) and every helper the app started
(git, Node/Lighthouse, PowerShell, Claude Code) flashed its own console window."""
from __future__ import annotations

import subprocess

from scc import config, watch


def test_nightly_task_runs_without_a_window():
    cmd = watch.task_command("03:00")
    tr = cmd[cmd.index("/TR") + 1]
    assert "pythonw.exe" in tr and "-m scc.cli jobs run --trigger schedule" in tr
    assert "seo.exe" not in tr


def test_helpers_get_no_window_when_the_app_has_no_console(monkeypatch):
    seen = {}

    def fake_init(self, *args, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", fake_init)
    monkeypatch.setattr(subprocess.Popen, "_scc_hides_windows", False, raising=False)
    monkeypatch.setattr(config, "_has_console", lambda: False)
    config._hide_helper_windows()
    subprocess.Popen(["git", "--version"])
    assert seen["creationflags"] == subprocess.CREATE_NO_WINDOW
    seen.clear()
    subprocess.Popen(["x"], creationflags=subprocess.DETACHED_PROCESS)  # a caller's own choice is kept
    assert seen["creationflags"] == subprocess.DETACHED_PROCESS


def test_in_a_terminal_helpers_share_the_terminal(monkeypatch):
    seen = {}

    def fake_init(self, *args, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", fake_init)
    monkeypatch.setattr(subprocess.Popen, "_scc_hides_windows", False, raising=False)
    monkeypatch.setattr(config, "_has_console", lambda: True)
    config._hide_helper_windows()
    subprocess.Popen(["git", "--version"])
    assert "creationflags" not in seen