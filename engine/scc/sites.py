from __future__ import annotations

import sqlite3

from . import audit
from .crawler import normalize_url


class SiteNotFound(LookupError):
    pass


def add_site(conn: sqlite3.Connection, name: str, base_url: str, kind: str,
             gsc_property: str | None = None) -> int:
    url = normalize_url(base_url)
    if not url:
        raise ValueError(f"Not an http(s) URL: {base_url!r}")
    with conn:
        cur = conn.execute(
            "INSERT INTO sites (name, base_url, kind, gsc_property) VALUES (?, ?, ?, ?)",
            (name, url, kind, gsc_property),
        )
    audit.log(conn, "site.add", site_id=cur.lastrowid,
              detail={"name": name, "base_url": url, "kind": kind, "gsc_property": gsc_property})
    return cur.lastrowid


def get_site(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sites WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise SiteNotFound(name)
    return row


def remove_site(conn: sqlite3.Connection, name: str) -> dict:
    """Remove a site and everything stored for it (crawls, issues, proposals, data). The audit log keeps its entries."""
    site = get_site(conn, name)
    sid = site["id"]
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT IN "
                                         "('sites', 'audit_log') AND name NOT LIKE 'sqlite_%'")]
    removed = 0
    with conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for t in tables:
            cols = {c[1] for c in conn.execute(f'PRAGMA table_info("{t}")')}
            if "site_id" in cols:
                removed += conn.execute(f'DELETE FROM "{t}" WHERE site_id = ?', (sid,)).rowcount
        conn.execute("UPDATE audit_log SET site_id = NULL WHERE site_id = ?", (sid,))
        conn.execute("DELETE FROM sites WHERE id = ?", (sid,))
    audit.log(conn, "site.remove", detail={"name": name, "base_url": site["base_url"], "rows": removed})
    return {"removed": name, "rows": removed}


# Client audits (scc.clientaudit) are sites too, but only for a one-time audit: they stay out of the site picker,
# Setup, the nightly jobs and site watch. Their config has "client_audit": true.
NOT_CLIENT = ("(config IS NULL OR NOT json_valid(config) "
              "OR COALESCE(json_extract(config, '$.client_audit'), 0) = 0)")


def list_sites(conn: sqlite3.Connection, *, clients: bool = False) -> list[sqlite3.Row]:
    """The owner's websites. clients=True also returns client audits (for name and address clashes)."""
    where = "" if clients else f" WHERE {NOT_CLIENT}"
    return conn.execute(f"SELECT * FROM sites{where} ORDER BY name").fetchall()


def exists(conn: sqlite3.Connection, site_id: int) -> bool:
    """Still there? A long crawl checks this before saving, in case the site was removed meanwhile."""
    return conn.execute("SELECT 1 FROM sites WHERE id = ?", (site_id,)).fetchone() is not None


def is_client_audit(site) -> bool:
    import json

    return bool(json.loads(site["config"] or "{}").get("client_audit"))


def set_gsc_property(conn: sqlite3.Connection, name: str, prop: str) -> None:
    site = get_site(conn, name)
    with conn:
        conn.execute("UPDATE sites SET gsc_property = ? WHERE id = ?", (prop, site["id"]))
    audit.log(conn, "site.set_gsc_property", site_id=site["id"], detail={"gsc_property": prop})


def set_config(conn: sqlite3.Connection, name: str, config: dict) -> None:
    """Non-secret publishing config (adapter, repo path, routes). Secrets go to the vault."""
    import json

    site = get_site(conn, name)
    with conn:
        conn.execute("UPDATE sites SET config = ? WHERE id = ?", (json.dumps(config), site["id"]))
    audit.log(conn, "site.set_config", site_id=site["id"], detail=config)


def update_config(conn: sqlite3.Connection, name: str, **changes) -> dict:
    """Merge keys into the site config (None removes a key); returns the new config."""
    import json

    site = get_site(conn, name)
    config = json.loads(site["config"] or "{}")
    for k, v in changes.items():
        if v is None:
            config.pop(k, None)
        else:
            config[k] = v
    set_config(conn, name, config)
    return config
