from __future__ import annotations

import sqlite3

import pytest

from scc import db, sites


def test_two_processes_migrating_at_once(tmp_path, monkeypatch):
    """The second opener read the old version before the first finished: it must not crash."""
    path = tmp_path / "race.db"
    old = sqlite3.connect(path)
    old.row_factory = sqlite3.Row
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:-1])
    db.migrate(old)                                   # an older install
    monkeypatch.undo()
    late = sqlite3.connect(path)
    late.row_factory = sqlite3.Row
    real_execute = late.execute

    class Racing:  # reports the old version once, as if read just before the other process committed
        def __init__(self):
            self.first = True

        def __getattr__(self, name):
            return getattr(late, name)

        def execute(self, sql, *a):
            if sql.startswith("PRAGMA user_version") and self.first:
                self.first = False
                db.migrate(old)                       # the other process wins the race
                return real_execute("SELECT ?", (len(db.MIGRATIONS) - 1,))
            return real_execute(sql, *a)

    assert db.migrate(Racing()) == len(db.MIGRATIONS)
    with pytest.raises(sqlite3.OperationalError):     # real errors still surface
        monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, "CREATE TABLE broken (;"])
        db.migrate(late)


def test_first_start_with_parallel_requests(tmp_path):
    """A new install: the dashboard's first requests open the not-yet-created database together."""
    import threading

    path = tmp_path / "new.db"
    errors, versions = [], []

    def open_it():
        try:
            c = db.connect(path)
            versions.append(c.execute("PRAGMA user_version").fetchone()[0])
            c.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=open_it) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and versions == [len(db.MIGRATIONS)] * 8


def test_migrations_are_idempotent(tmp_path):
    path = tmp_path / "x.db"
    c = db.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    c.close()
    c = db.connect(path)  # second open must not re-run v1
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    c.close()


def _proposal(conn) -> int:
    site_id = sites.add_site(conn, "s", "https://example.test", "custom")
    with conn:
        return conn.execute(
            "INSERT INTO proposals (site_id, kind, risk, status) VALUES (?, 'title', 'medium', 'pending')",
            (site_id,),
        ).lastrowid


@pytest.mark.parametrize("status", ["approved", "published"])
def test_no_approval_no_publish(conn, status):
    pid = _proposal(conn)
    with pytest.raises(sqlite3.IntegrityError, match="no human approval"):
        with conn:
            conn.execute("UPDATE proposals SET status = ? WHERE id = ?", (status, pid))


def test_rejection_does_not_unlock_publish(conn):
    pid = _proposal(conn)
    with conn:
        conn.execute("INSERT INTO approvals (proposal_id, decision, decided_by) VALUES (?, 'rejected', 'me')", (pid,))
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("UPDATE proposals SET status = 'approved' WHERE id = ?", (pid,))


def test_approval_unlocks(conn):
    pid = _proposal(conn)
    with conn:
        conn.execute("INSERT INTO approvals (proposal_id, decision, decided_by) VALUES (?, 'approved', 'me')", (pid,))
        conn.execute("UPDATE proposals SET status = 'approved' WHERE id = ?", (pid,))
    assert conn.execute("SELECT status FROM proposals WHERE id = ?", (pid,)).fetchone()[0] == "approved"


def test_site_kind_is_constrained(conn):
    with pytest.raises(sqlite3.IntegrityError):
        sites.add_site(conn, "shop", "https://shop.test", "shopify")
