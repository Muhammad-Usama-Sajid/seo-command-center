"""Everything the tool keeps lives in its own folder on D (owner, 15 Dec 2026: "Everything must be on D for now and
for future"). Before, data went to %LOCALAPPDATA%\\SEOCommandCenter, the browser to %LOCALAPPDATA%\\ms-playwright,
Lighthouse to C:\\Users\\<you>\\tools\\lighthouse and Python to C:\\Users\\<you>\\AppData\\Local\\Programs."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from scc import config, speed

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "scripts" / "install.ps1"


def test_data_lives_in_the_tool_folder_by_default(monkeypatch):
    monkeypatch.delenv("SCC_DATA_DIR", raising=False)
    assert config.data_dir() == ROOT / "data"
    assert "AppData" not in str(config.data_dir())


def test_scc_data_dir_still_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    assert config.data_dir() == tmp_path


def test_browser_and_temp_files_stay_in_the_tool_folder():
    assert Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]) == ROOT / "runtime" / "ms-playwright"
    assert config.browsers_dir() == ROOT / "runtime" / "ms-playwright"
    assert Path(tempfile.gettempdir()) == ROOT / "runtime" / "tmp"
    assert Path(os.environ["TEMP"]) == ROOT / "runtime" / "tmp"


def test_lighthouse_is_looked_for_in_the_tool_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("SCC_LIGHTHOUSE", raising=False)
    monkeypatch.setattr(speed, "RUNTIME", tmp_path)
    assert speed.lighthouse_cli() is None  # the old C:\Users\<you>\tools\lighthouse is not used
    cli = tmp_path / "lighthouse" / "node_modules" / "lighthouse" / "cli" / "index.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("//", encoding="utf-8")
    assert speed.lighthouse_cli() == str(cli)


def test_chrome_for_lighthouse_comes_from_the_tool_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    exe = tmp_path / "chromium-1259" / "chrome-win64" / "chrome.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert speed.chrome_path() == str(exe)


def test_installer_puts_everything_in_the_tool_folder():
    text = INSTALL.read_text(encoding="utf-8")
    assert '$toolPython = Join-Path $runtime "python\\python.exe"' in text
    assert "if (Test-Path $toolPython) { return $toolPython }" in text  # its own Python first
    assert '$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $runtime "ms-playwright"' in text
    assert '$env:PIP_CACHE_DIR = Join-Path $runtime "cache\\pip"' in text
    assert '$lh = Join-Path $runtime "lighthouse"' in text
    assert 'Join-Path $HOME "tools\\lighthouse"' not in text
    # a .venv built on a Python outside runtime\python is rebuilt; old data is moved, never copied twice
    assert "$onToolPython" in text and "Rebuilding it on $runtime\\python" in text
    assert "robocopy $oldDataDir $dataDir /E /MOVE" in text
