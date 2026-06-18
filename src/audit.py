"""Append-only local audit log (REQ-32)."""
from __future__ import annotations

import sqlite3

from . import db


def log(conn: sqlite3.Connection, action: str, entity: str | None = None,
        entity_id: int | None = None, detail: str | None = None) -> None:
    """Record a user action / system event. Best-effort; never raises into callers."""
    try:
        db.execute(
            conn,
            "INSERT INTO audit_log(action, entity, entity_id, detail) VALUES (?,?,?,?)",
            (action, entity, entity_id, detail),
        )
    except sqlite3.Error:
        # Auditing must not break the primary operation.
        pass


def recent(conn: sqlite3.Connection, limit: int = 200):
    return db.query(conn, "SELECT * FROM audit_log ORDER BY event_time DESC, id DESC LIMIT ?", (limit,))
