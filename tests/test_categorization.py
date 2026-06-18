"""Tests for the local categorization engine (REQ-7..REQ-13).

No AI, no network. Falls back to difflib when rapidfuzz is absent.
"""
from __future__ import annotations

from src import categorization, db
from tests.conftest import add_upload


def _cat_id(conn, name: str) -> int:
    return db.query_one(conn, "SELECT id FROM categories WHERE name=?", (name,))["id"]


def test_exact_then_keyword_then_party_order(conn):
    payroll = _cat_id(conn, "Payroll")
    rent = _cat_id(conn, "Rent")

    categorization.add_rule(conn, "exact", "ACME PAYROLL RUN", payroll)
    categorization.add_rule(conn, "keyword", "rent", rent)

    m_exact = categorization.categorize(conn, "ACME PAYROLL RUN")
    assert m_exact.source == "exact" and m_exact.category_id == payroll

    m_kw = categorization.categorize(conn, "Monthly office RENT payment")
    assert m_kw.source == "keyword" and m_kw.category_id == rent


def test_unmatched_goes_to_review(conn):
    m = categorization.categorize(conn, "ZZZ totally unknown vendor 9981")
    assert m.category_id is None and m.source == "none"


def test_categorize_pending_updates_rows(conn):
    up = add_upload(conn, "bank")
    rent = _cat_id(conn, "Rent")
    categorization.add_rule(conn, "keyword", "rent", rent)
    for desc in ("RENT march", "RENT april", "mystery charge"):
        conn.execute(
            """INSERT INTO bank_transactions(upload_id, txn_date, description, amount, direction)
               VALUES (?, '2026-06-01', ?, -100, 'out')""",
            (up, desc),
        )
    conn.commit()

    counts = categorization.categorize_pending(conn, threshold=85)
    assert counts["auto"] == 2          # two RENT rows
    assert counts["review"] == 1        # the mystery charge

    queued = db.query(conn, "SELECT * FROM bank_transactions WHERE needs_review=1")
    assert len(queued) == 1
    assert queued[0]["description"] == "mystery charge"


def test_confirm_mapping_creates_reusable_rule(conn):
    up = add_upload(conn, "bank")
    other = _cat_id(conn, "Other Expense")
    cur = conn.execute(
        """INSERT INTO bank_transactions(upload_id, txn_date, description, amount, direction, needs_review)
           VALUES (?, '2026-06-01', 'SPECIAL ONE-OFF', -50, 'out', 1)""",
        (up,),
    )
    conn.commit()
    txn_id = cur.lastrowid

    categorization.confirm_mapping(conn, txn_id, other, save_rule=True)

    row = db.query_one(conn, "SELECT category_id, needs_review FROM bank_transactions WHERE id=?", (txn_id,))
    assert row["category_id"] == other and row["needs_review"] == 0

    # the saved rule auto-categorizes a future identical description (REQ-12)
    m = categorization.categorize(conn, "SPECIAL ONE-OFF")
    assert m.source == "exact" and m.category_id == other
