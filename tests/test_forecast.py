"""Tests for the deterministic forecast engine (REQ-14..REQ-28)."""
from __future__ import annotations

from datetime import date

from src import db, forecast
from tests.conftest import add_upload

MONDAY = date(2026, 6, 15)  # a known Monday


def _seed_balance(conn, amount: float, on: str = "2026-06-14") -> None:
    conn.execute(
        """INSERT INTO bank_balances(balance_date, closing_balance, verified)
           VALUES (?,?,1)""",
        (on, amount),
    )
    conn.commit()


def _seed_debtor(conn, amount: float, due: str, bucket: str = "current") -> None:
    up = add_upload(conn, "debtors")
    conn.execute(
        """INSERT INTO debtors_age(upload_id, customer_name, due_date, amount, bucket, as_of_date)
           VALUES (?,?,?,?,?,?)""",
        (up, "ACME Ltd", due, amount, bucket, "2026-06-14"),
    )
    conn.commit()


def _seed_creditor(conn, amount: float, due: str, bucket: str = "current") -> None:
    up = add_upload(conn, "creditors")
    conn.execute(
        """INSERT INTO creditors_age(upload_id, supplier_name, due_date, amount, bucket, as_of_date)
           VALUES (?,?,?,?,?,?)""",
        (up, "Globex", due, amount, bucket, "2026-06-14"),
    )
    conn.commit()


def test_week_helpers():
    assert forecast.week_monday(date(2026, 6, 18)) == MONDAY      # Thursday -> Monday
    weeks = forecast.build_weeks(MONDAY, 4)
    assert len(weeks) == 4
    assert weeks[0] == (0, MONDAY, date(2026, 6, 21))             # Mon..Sun


def test_default_categories_seeded(conn):
    names = {r["name"] for r in db.categories(conn)}
    assert "Customer Receipts" in names
    assert "Supplier Payments" in names


def test_math_rule_and_cascade(conn):
    """Closing = Opening + Inflows - Outflows, cascading to later weeks (REQ-16/27)."""
    _seed_balance(conn, 500.0)
    _seed_debtor(conn, 1000.0, due="2026-06-17")     # lands in week 0
    _seed_creditor(conn, 400.0, due="2026-06-18")    # lands in week 0

    run_id = forecast.generate_forecast(conn, horizon=4, scenario="base", start=MONDAY)
    weeks = forecast.compute_weeks(conn, run_id)

    assert weeks[0].opening == 500.0
    assert weeks[0].inflows == 1000.0
    assert weeks[0].outflows == 400.0
    assert weeks[0].closing == 1100.0                # 500 + 1000 - 400
    # math rule holds for every week, and opening cascades from prior closing
    for i, w in enumerate(weeks):
        assert abs(w.closing - (w.opening + w.inflows - w.outflows)) < 1e-9
        if i > 0:
            assert abs(w.opening - weeks[i - 1].closing) < 1e-9


def test_override_preserves_generated_and_recascades(conn):
    """Overrides keep the generated value and recompute later weeks (REQ-26/27/28)."""
    _seed_balance(conn, 500.0)
    _seed_debtor(conn, 1000.0, due="2026-06-17")
    _seed_creditor(conn, 400.0, due="2026-06-18")
    run_id = forecast.generate_forecast(conn, horizon=4, scenario="base", start=MONDAY)

    inflow_line = db.query_one(
        conn, "SELECT * FROM forecast_lines WHERE run_id=? AND line_type='inflow'", (run_id,))
    forecast.apply_override(conn, inflow_line["id"], 0.0, note="receipt slipped")

    # generated value is untouched
    still = db.query_one(conn, "SELECT generated_amount FROM forecast_lines WHERE id=?",
                         (inflow_line["id"],))
    assert still["generated_amount"] == 1000.0
    # override row preserves the original
    ov = db.query_one(conn, "SELECT * FROM forecast_overrides WHERE forecast_line_id=?",
                      (inflow_line["id"],))
    assert ov["original_amount"] == 1000.0 and ov["adjusted_amount"] == 0.0

    weeks = forecast.compute_weeks(conn, run_id)
    assert weeks[0].inflows == 0.0
    assert weeks[0].closing == 100.0                 # 500 + 0 - 400
    assert weeks[3].closing == 100.0                 # cascade holds


def test_ninety_plus_excluded_from_base(conn):
    _seed_balance(conn, 0.0)
    _seed_debtor(conn, 5000.0, due="2026-06-17", bucket="90+")
    run_id = forecast.generate_forecast(conn, horizon=4, scenario="base", start=MONDAY)
    weeks = forecast.compute_weeks(conn, run_id)
    assert sum(w.inflows for w in weeks) == 0.0      # 90+ excluded from base


def test_recurring_item_expands_into_lines(conn):
    _seed_balance(conn, 1000.0)
    forecast.add_recurring(conn, "Office rent", "outflow", 800.0, frequency="monthly",
                           day_of_month=1)
    run_id = forecast.generate_forecast(conn, horizon=8, scenario="base", start=MONDAY)
    recurring = db.query(
        conn, "SELECT * FROM forecast_lines WHERE run_id=? AND source='recurring'", (run_id,))
    assert len(recurring) >= 1
    assert all(r["line_type"] == "outflow" and r["generated_amount"] == 800.0 for r in recurring)


def test_opening_balance_resolution(conn):
    bal, src = forecast.resolve_opening_balance(conn)
    assert bal == 0.0 and "default" in src
    _seed_balance(conn, 1234.56)
    bal, src = forecast.resolve_opening_balance(conn)
    assert bal == 1234.56 and "verified" in src
