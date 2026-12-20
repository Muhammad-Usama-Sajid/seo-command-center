"""Move to another PC: one zip with the code, the data and (optionally) the saved keys; one double-click to install.

pack() writes  <folder>/SEO-Command-Center-<date>.zip  containing

    SEO-Command-Center/                 the code (every file Git tracks or would track, plus .git: the history and
      Install on this PC.cmd            the not-yet-committed work), and the one-click installer
      _move/                            consumed (and deleted) by the installer:
        data/scc.db, reports/, visual/, prospects/, settings.json
        keys.json                       saved keys from Windows Credential Manager (only with keys=True)
        manifest.json

On the new PC the installer (scripts/install.ps1) sets up Python, the browser, Lighthouse and the shortcuts, then calls
`seo move restore <folder>/_move`, which puts the data and keys in place and deletes the _move folder.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import zipfile
from datetime import date
from pathlib import Path

from . import __version__, vault
from .config import data_dir, utcnow

ROOT_NAME = "SEO-Command-Center"
DATA_FOLDERS = ("reports", "visual", "prospects")       # backups, demo, locks and worktrees are made again
DATA_FILES = ("settings.json",)


class MoveError(RuntimeError):
    pass


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _code_files(root: Path) -> list[str]:
    """Every file Git tracks, plus new files it would track (not ignored ones: no .venv, node_modules, builds)."""
    proc = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                          capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise MoveError(f"could not list the code files: {proc.stderr.strip()[:200]}")
    return [f for f in proc.stdout.split("\0") if f and (root / f).is_file()]


def saved_keys() -> dict[str, str]:
    """Every key this tool saved in Windows Credential Manager (names and values)."""
    names: set[str] = set()
    try:
        from win32ctypes.pywin32 import win32cred

        for c in win32cred.CredEnumerate(None, 0) or []:
            target = str(c.get("TargetName") or "")
            if target == vault.SERVICE:
                names.add(str(c.get("UserName") or ""))
            elif target.endswith("@" + vault.SERVICE):
                names.add(target[: -len(vault.SERVICE) - 1])
    except Exception:  # noqa: BLE001  (not Windows, or no credentials at all)
        return {}
    out = {}
    for n in sorted(x for x in names if x):
        v = vault.get(n)
        if v is not None:
            out[n] = v
    return out


def pack(folder: Path | None = None, *, keys: bool = True, conn: sqlite3.Connection | None = None) -> dict:
    """Write the move package; returns {"path", "bytes", "sites", "keys", "files"}."""
    from . import db, sites

    folder = Path(folder or (Path.home() / "Desktop" if (Path.home() / "Desktop").is_dir() else Path.home()))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{ROOT_NAME}-{date.today().isoformat()}.zip"
    root = repo_root()
    files = _code_files(root)
    own = conn is None
    conn = conn or db.connect()
    try:
        site_names = [s["name"] for s in sites.list_sites(conn, clients=True)]
        tmp_db = target.with_suffix(".db.tmp")
        dest = sqlite3.connect(tmp_db)
        try:
            conn.backup(dest)  # a consistent copy, even while the app is running
        finally:
            dest.close()
    finally:
        if own:
            conn.close()
    secrets = saved_keys() if keys else {}
    manifest = {"made_at": utcnow(), "version": __version__, "from_data_dir": str(data_dir()), "sites": site_names,
                "keys": sorted(secrets), "code_files": len(files)}
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for f in files:
                z.write(root / f, f"{ROOT_NAME}/{f}")
            for p in (root / ".git").rglob("*"):
                rel = p.relative_to(root / ".git").parts
                if p.is_file() and not p.name.endswith(".lock") and rel[0] != "worktrees":  # worktrees: paths on this PC
                    z.write(p, f"{ROOT_NAME}/{p.relative_to(root).as_posix()}")
            m = f"{ROOT_NAME}/_move"
            z.write(tmp_db, f"{m}/data/scc.db")
            base = data_dir()
            for name in DATA_FOLDERS:
                for p in (base / name).rglob("*") if (base / name).is_dir() else []:
                    if p.is_file():
                        z.write(p, f"{m}/data/{p.relative_to(base).as_posix()}")
            for name in DATA_FILES:
                if (base / name).is_file():
                    z.write(base / name, f"{m}/data/{name}")
            if secrets:
                z.writestr(f"{m}/keys.json", json.dumps(secrets, indent=1))
            z.writestr(f"{m}/manifest.json", json.dumps(manifest, indent=1))
    finally:
        tmp_db.unlink(missing_ok=True)
    return {"path": str(target), "bytes": target.stat().st_size, "sites": site_names, "keys": sorted(secrets),
            "files": len(files)}


def restore(move_dir: Path, *, replace: bool = False) -> dict:
    """Put the moved data and keys in place on this PC, then delete move_dir (it may hold keys).
    Refuses to overwrite a data folder that already has sites, unless replace=True (it is backed up first)."""
    move_dir = Path(move_dir)
    src = move_dir / "data"
    if not (src / "scc.db").is_file():
        raise MoveError(f"{move_dir} is not a move folder (no data/scc.db)")
    base = data_dir()
    base.mkdir(parents=True, exist_ok=True)
    current = base / "scc.db"
    if current.is_file():
        has_sites = False
        try:
            c = sqlite3.connect(current)
            has_sites = bool(c.execute("SELECT 1 FROM sites LIMIT 1").fetchone())
            c.close()
        except sqlite3.Error:
            pass
        if has_sites and not replace:
            raise MoveError(f"{base} already holds sites; restore with replace=True to overwrite (it is backed up first)")
        backup = base / "backups" / f"before-move-{date.today().isoformat()}.db"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(current, backup)
        for extra in ("scc.db-wal", "scc.db-shm"):
            (base / extra).unlink(missing_ok=True)
    shutil.copy2(src / "scc.db", current)
    for name in DATA_FOLDERS:
        if (src / name).is_dir():
            shutil.copytree(src / name, base / name, dirs_exist_ok=True)
    for name in DATA_FILES:
        if (src / name).is_file():
            shutil.copy2(src / name, base / name)
    keys = {}
    kf = move_dir / "keys.json"
    if kf.is_file():
        keys = json.loads(kf.read_text(encoding="utf-8"))
        for k, v in keys.items():
            vault.put(k, v)
    manifest = json.loads((move_dir / "manifest.json").read_text(encoding="utf-8")) if (move_dir / "manifest.json").is_file() else {}
    attention = _attention(base)
    shutil.rmtree(move_dir, ignore_errors=True)
    return {"data_dir": str(base), "sites": manifest.get("sites") or [], "keys": sorted(keys), "attention": attention}


def _attention(base: Path) -> list[str]:
    """What the owner must redo on this PC: code folders that are elsewhere now."""
    out = []
    try:
        c = sqlite3.connect(base / "scc.db")
        c.row_factory = sqlite3.Row
        for s in c.execute("SELECT name, config FROM sites"):
            cfg = json.loads(s["config"] or "{}")
            if cfg.get("repo_path") and not Path(cfg["repo_path"]).exists():
                out.append(f"{s['name']}: its code folder {cfg['repo_path']} is not on this PC; connect it again in Setup.")
        c.close()
    except sqlite3.Error:
        pass
    return out
