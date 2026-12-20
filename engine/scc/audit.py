from __future__ import annotations

import json
import sqlite3
from typing import Any


def log(conn: sqlite3.Connection, action: str, *, site_id: int | None = None,
        detail: dict[str, Any] | None = None, actor: str = "cli") -> None:
    with conn:
        conn.execute(
            "INSERT INTO audit_log (actor, action, site_id, detail) VALUES (?, ?, ?, ?)",
            (actor, action, site_id, json.dumps(detail) if detail else None),
        )
