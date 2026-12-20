"""Moving to another PC: one zip with the code, data and keys; restore puts them in place and removes the keys file.
The real Windows Credential Manager is never touched here (a dict stands in for it)."""

from __future__ import annotations

import json
import sqlite3
import zipfile

import pytest

from scc import db, move, sites, vault


@pytest.fixture
def fake_vault(monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(vault, "get", lambda ref: store.get(ref))
    monkeypatch.setattr(vault, "put", lambda ref, value: store.__setitem__(ref, value))
    monkeypatch.setattr(move, "saved_keys", lambda: dict(store))
    return store


def test_pack_and_restore_on_another_pc(tmp_path, monkeypatch, fake_vault):
    old = tmp_path / "old-pc"
    monkeypatch.setenv("SCC_DATA_DIR", str(old))
    conn = db.connect()
    sites.add_site(conn, "mine", "https://mine.test/", "custom")
    sites.set_config(conn, "mine", {"adapter": "git", "repo_path": str(tmp_path / "gone-repo")})
    (old / "reports").mkdir(parents=True)
    (old / "reports" / "mine-website-audit.pdf").write_bytes(b"%PDF fake")
    (old / "settings.json").write_text('{"agency": {"name": "Studio"}}', encoding="utf-8")
    fake_vault["gsc:client"] = '{"installed": {}}'

    out = move.pack(tmp_path / "out", keys=True, conn=conn)
    conn.close()
    z = zipfile.ZipFile(out["path"])
    names = set(z.namelist())
    root = move.ROOT_NAME
    assert f"{root}/Install on this PC.cmd" in names and f"{root}/scripts/install.ps1" in names
    assert f"{root}/engine/scc/move.py" in names and f"{root}/.git/HEAD" in names
    assert not any("/.venv/" in n or "/node_modules/" in n or "/.git/worktrees/" in n for n in names)
    assert f"{root}/_move/data/scc.db" in names and f"{root}/_move/data/reports/mine-website-audit.pdf" in names
    assert json.loads(z.read(f"{root}/_move/keys.json")) == {"gsc:client": '{"installed": {}}'}
    assert out["sites"] == ["mine"] and out["keys"] == ["gsc:client"]

    # without keys
    out2 = move.pack(tmp_path / "out2", keys=False, conn=db.connect(old / "scc.db"))
    assert f"{root}/_move/keys.json" not in zipfile.ZipFile(out2["path"]).namelist()

    # the new PC: unzip, restore
    new = tmp_path / "new-pc"
    monkeypatch.setenv("SCC_DATA_DIR", str(new))
    fake_vault.clear()
    z.extractall(tmp_path / "unzipped")
    move_dir = tmp_path / "unzipped" / root / "_move"
    res = move.restore(move_dir)
    assert res["sites"] == ["mine"] and res["keys"] == ["gsc:client"] and fake_vault["gsc:client"]
    assert not move_dir.exists()                                     # the keys file is gone with it
    assert (new / "reports" / "mine-website-audit.pdf").read_bytes() == b"%PDF fake"
    assert json.loads((new / "settings.json").read_text(encoding="utf-8"))["agency"]["name"] == "Studio"
    assert "connect it again in Setup" in res["attention"][0]
    c = sqlite3.connect(new / "scc.db")
    assert c.execute("SELECT name FROM sites").fetchall() == [("mine",)]
    c.close()


def test_restore_never_overwrites_sites_silently(tmp_path, monkeypatch, fake_vault):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path / "pc"))
    conn = db.connect()
    sites.add_site(conn, "a", "https://a.test/", "custom")
    out = move.pack(tmp_path / "out", keys=False, conn=conn)
    conn.close()
    zipfile.ZipFile(out["path"]).extractall(tmp_path / "u")
    move_dir = tmp_path / "u" / move.ROOT_NAME / "_move"
    with pytest.raises(move.MoveError, match="already holds sites"):
        move.restore(move_dir)
    assert move_dir.exists()                                         # nothing was changed or deleted
    res = move.restore(move_dir, replace=True)
    assert res["sites"] == ["a"] and list((tmp_path / "pc" / "backups").glob("before-move-*.db"))
