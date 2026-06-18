"""Pytest fixtures: each test gets an isolated temp DB and settings file.

These tests exercise the deterministic engine (forecast, categorization) and need
only the standard library — no pandas / streamlit / rapidfuzz required.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Make the project root importable so `import src...` works under pytest.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config, db, settings  # noqa: E402


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.sqlite")
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    db.init_db()
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def add_upload(conn, doc_type: str = "bank") -> int:
    """Insert a minimal uploads row so child rows satisfy the foreign key."""
    cur = conn.execute(
        """INSERT INTO uploads(filename, doc_type, file_hash, local_path, parse_status)
           VALUES (?,?,?,?, 'parsed')""",
        (f"{doc_type}.csv", doc_type, f"hash-{doc_type}", f"/local/{doc_type}.csv"),
    )
    conn.commit()
    return cur.lastrowid
