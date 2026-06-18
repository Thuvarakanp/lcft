"""SQLite connection management, schema init, and small data-access helpers.

All persistence is local (REQ-3, REQ-36). Writes that span multiple rows use a
single transaction via the `tx()` context manager (REQ-50: data integrity).
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from . import config

SCHEMA_FILE = Path(__file__).resolve().parent / "schema.sql"

# Seed line items so the tool is usable immediately (REQ-7).
DEFAULT_CATEGORIES = [
    # inflows
    ("Customer Receipts", "inflow"),
    ("Other Income", "inflow"),
    ("Interest Received", "inflow"),
    ("Loan / Capital In", "inflow"),
    # outflows
    ("Supplier Payments", "outflow"),
    ("Payroll", "outflow"),
    ("Rent", "outflow"),
    ("Utilities", "outflow"),
    ("Tax", "outflow"),
    ("Bank Charges", "outflow"),
    ("Loan Repayment", "outflow"),
    ("Other Expense", "outflow"),
]


def connect() -> sqlite3.Connection:
    """Return a connection with foreign keys on and dict-like rows."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """Transaction scope: commit on success, rollback on error (REQ-50)."""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init_db() -> None:
    """Create tables (idempotent) and seed default categories."""
    ddl = SCHEMA_FILE.read_text(encoding="utf-8")
    conn = connect()
    try:
        with tx(conn):
            conn.executescript(ddl)
            existing = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
            if existing == 0:
                conn.executemany(
                    "INSERT INTO categories(name, kind) VALUES (?, ?)",
                    DEFAULT_CATEGORIES,
                )
    finally:
        conn.close()


# --- tiny query helpers -----------------------------------------------------

def query(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return conn.execute(sql, tuple(params)).fetchall()


def query_one(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
    return conn.execute(sql, tuple(params)).fetchone()


def execute(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> int:
    """Run a statement inside its own transaction; return lastrowid."""
    with tx(conn):
        cur = conn.execute(sql, tuple(params))
        return cur.lastrowid


def categories(conn: sqlite3.Connection, kind: str | None = None) -> list[sqlite3.Row]:
    if kind:
        return query(conn, "SELECT * FROM categories WHERE is_active=1 AND kind=? ORDER BY name", (kind,))
    return query(conn, "SELECT * FROM categories WHERE is_active=1 ORDER BY kind, name")
