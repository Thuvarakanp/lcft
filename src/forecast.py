"""Deterministic local cashflow forecast engine.

Implements: weekly Mon-Sun cycle (REQ-14), core metrics + math rule (REQ-15/16),
debtor & creditor timing (REQ-17/18, sections 5.2/5.3), opening balance (REQ-19),
horizons & scenarios (REQ-21/22), override cascade (REQ-27/28), and a local
template-based basis generator (REQ-23/24/48). No AI is involved.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import audit, config, db, settings


# --- week helpers (REQ-14) --------------------------------------------------

def week_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def build_weeks(start_monday: date, horizon: int) -> list[tuple[int, date, date]]:
    """Return [(index, monday, sunday)] for `horizon` weeks."""
    weeks = []
    for i in range(horizon):
        mon = start_monday + timedelta(weeks=i)
        weeks.append((i, mon, mon + timedelta(days=6)))
    return weeks


def _parse(d: str | None) -> date | None:
    if not d:
        return None
    try:
        return datetime.fromisoformat(d).date()
    except ValueError:
        return None


def _next_working_day(d: date) -> date:
    """Move Sat/Sun forward to Monday (section 5.2 step 4)."""
    if d.weekday() == 5:
        return d + timedelta(days=2)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


# --- timing rules -----------------------------------------------------------

def bucket_days() -> dict[str, tuple[int, int]]:
    """Aging-bucket day windows from settings, falling back to config defaults."""
    cfg = settings.get("debtor_bucket_days", config.DEBTOR_BUCKET_DAYS) or {}
    out: dict[str, tuple[int, int]] = {}
    for k, v in config.DEBTOR_BUCKET_DAYS.items():
        win = cfg.get(k, v)
        out[k] = (int(win[0]), int(win[1]))
    return out


def expected_receipt_date(row: sqlite3.Row, as_of: date, scenario: str) -> date:
    """Debtor receipt date using due date, then aging-bucket assumption (section 5.2)."""
    due = _parse(row["due_date"])
    if due is not None:
        base = max(due, as_of)
    else:
        lo, hi = bucket_days().get(row["bucket"] or "current", (0, 14))
        # base scenario = midpoint; conservative = later; optimistic = earlier
        days = {"base": (lo + hi) / 2, "conservative": hi, "optimistic": lo}[scenario]
        base = as_of + timedelta(days=round(days))
    return _next_working_day(base)


def expected_payment_date(row: sqlite3.Row, as_of: date, scenario: str) -> date:
    """Creditor payment date using due date / terms (section 5.3)."""
    due = _parse(row["due_date"])
    if due is not None:
        base = max(due, as_of)
    elif row["terms_days"]:
        base = as_of + timedelta(days=int(row["terms_days"]))
    else:
        lo, hi = bucket_days().get(row["bucket"] or "current", (0, 14))
        # we pay LATER when conservative (preserve cash), earlier when optimistic about liquidity
        days = {"base": (lo + hi) / 2, "conservative": lo, "optimistic": hi}[scenario]
        base = as_of + timedelta(days=round(days))
    return _next_working_day(base)


def _week_index(d: date, start_monday: date, horizon: int) -> int | None:
    if d < start_monday:
        return 0  # overdue / already-due lands in week 1
    idx = (week_monday(d) - start_monday).days // 7
    return idx if 0 <= idx < horizon else None


# --- recurring items (REQ-20) ----------------------------------------------

def recurring_week_indices(item: sqlite3.Row, start_monday: date, horizon: int) -> list[int]:
    """Week indices (within the horizon) where a recurring item occurs."""
    end = start_monday + timedelta(weeks=horizon)            # exclusive
    freq = item["frequency"]
    start = _parse(item["start_date"]) or start_monday
    out: list[int] = []

    if freq in ("weekly", "fortnightly"):
        step = 1 if freq == "weekly" else 2
        cur = start
        if cur < start_monday:                               # fast-forward into the window
            weeks_diff = (start_monday - cur).days // 7
            bump = ((weeks_diff + step - 1) // step) * step
            cur = cur + timedelta(weeks=bump)
        while cur < end:
            idx = (week_monday(cur) - start_monday).days // 7
            if 0 <= idx < horizon:
                out.append(idx)
            cur = cur + timedelta(weeks=step)
    else:  # monthly
        dom = item["day_of_month"] or (start.day if item["start_date"] else 1)
        dom = max(1, min(28, int(dom)))
        y, m = start_monday.year, start_monday.month
        for _ in range(horizon // 4 + 3):                    # enough months to cover horizon
            occ = _next_working_day(date(y, m, dom))
            if start_monday <= occ < end:
                idx = (week_monday(occ) - start_monday).days // 7
                if 0 <= idx < horizon:
                    out.append(idx)
            m += 1
            if m > 12:
                m, y = 1, y + 1
    return out


def list_recurring(conn: sqlite3.Connection, only_enabled: bool = False) -> list[sqlite3.Row]:
    sql = "SELECT * FROM recurring_items"
    if only_enabled:
        sql += " WHERE enabled=1"
    return db.query(conn, sql + " ORDER BY line_type, label")


def add_recurring(conn: sqlite3.Connection, label: str, line_type: str, amount: float,
                  frequency: str = "monthly", category_id: int | None = None,
                  start_date: str | None = None, day_of_month: int | None = None) -> int:
    rid = db.execute(
        conn,
        """INSERT INTO recurring_items
           (label, line_type, category_id, amount, frequency, start_date, day_of_month)
           VALUES (?,?,?,?,?,?,?)""",
        (label, line_type, category_id, abs(amount), frequency, start_date, day_of_month),
    )
    audit.log(conn, "rule_change", "recurring_items", rid,
              f"add recurring {line_type} '{label}' {amount} {frequency}")
    return rid


def delete_recurring(conn: sqlite3.Connection, item_id: int) -> None:
    db.execute(conn, "DELETE FROM recurring_items WHERE id=?", (item_id,))
    audit.log(conn, "rule_change", "recurring_items", item_id, "delete recurring item")


# --- generation -------------------------------------------------------------

def resolve_opening_balance(conn: sqlite3.Connection) -> tuple[float, str]:
    """Latest verified closing balance, else 0 (REQ-19)."""
    row = db.query_one(
        conn,
        """SELECT closing_balance FROM bank_balances
           WHERE verified=1 AND closing_balance IS NOT NULL
           ORDER BY balance_date DESC, id DESC LIMIT 1""",
    )
    if row and row["closing_balance"] is not None:
        return float(row["closing_balance"]), "verified bank balance"
    return 0.0, "default (no verified balance found)"


def generate_forecast(conn: sqlite3.Connection, horizon: int = 13,
                      scenario: str = "base", opening_balance: float | None = None,
                      start: date | None = None) -> int:
    """Create a forecast run with generated weekly lines. Returns run_id."""
    if start is None:
        start = date.today()
    start_monday = week_monday(start)
    weeks = build_weeks(start_monday, horizon)

    if opening_balance is None:
        opening_balance, source = resolve_opening_balance(conn)
    else:
        source = "manual"

    # Default category ids for aging-driven lines.
    cust_cat = db.query_one(conn, "SELECT id FROM categories WHERE name='Customer Receipts'")
    supp_cat = db.query_one(conn, "SELECT id FROM categories WHERE name='Supplier Payments'")
    cust_cat_id = cust_cat["id"] if cust_cat else None
    supp_cat_id = supp_cat["id"] if supp_cat else None

    # Aggregate inflows from debtors, outflows from creditors, into week buckets.
    inflow: dict[int, float] = defaultdict(float)
    outflow: dict[int, float] = defaultdict(float)
    inflow_basis: dict[int, list[str]] = defaultdict(list)
    outflow_basis: dict[int, list[str]] = defaultdict(list)

    # 90+ debt: excluded from base; included at a configurable recovery % otherwise
    # (section 5.2). 0% recovery effectively excludes it everywhere.
    recovery = max(0.0, min(100.0, float(settings.get("ninety_plus_recovery_pct", 0)))) / 100.0
    for r in db.query(conn, "SELECT * FROM debtors_age"):
        amt = float(r["amount"])
        if r["bucket"] == "90+":
            if scenario == "base" or recovery == 0.0:
                continue
            amt *= recovery
        as_of = _parse(r["as_of_date"]) or start
        d = expected_receipt_date(r, as_of, scenario)
        idx = _week_index(d, start_monday, horizon)
        if idx is not None:
            inflow[idx] += amt
            inflow_basis[idx].append(f"{r['customer_name']} ({r['bucket']}) {amt:.0f}")

    for r in db.query(conn, "SELECT * FROM creditors_age"):
        as_of = _parse(r["as_of_date"]) or start
        d = expected_payment_date(r, as_of, scenario)
        idx = _week_index(d, start_monday, horizon)
        if idx is not None:
            outflow[idx] += r["amount"]
            outflow_basis[idx].append(f"{r['supplier_name']} ({r['bucket']}) {r['amount']:.0f}")

    # Expand recurring inflows / outflows across the horizon (REQ-20).
    recurring_lines: list[tuple] = []  # (week_index, mon, sun, line_type, category_id, label, amount, basis)
    for item in list_recurring(conn, only_enabled=True):
        for idx in recurring_week_indices(item, start_monday, horizon):
            mon = start_monday + timedelta(weeks=idx)
            recurring_lines.append((
                idx, mon, mon + timedelta(days=6), item["line_type"], item["category_id"],
                item["label"], float(item["amount"]),
                f"Recurring {item['frequency']} {item['line_type']}: {item['label']}",
            ))

    # Persist run + lines in one transaction (REQ-50).
    with db.tx(conn):
        cur = conn.execute(
            """INSERT INTO forecast_runs(horizon_weeks, scenario, opening_balance, opening_source)
               VALUES (?,?,?,?)""",
            (horizon, scenario, opening_balance, source),
        )
        run_id = cur.lastrowid
        for idx, mon, sun in weeks:
            if inflow.get(idx):
                conn.execute(
                    """INSERT INTO forecast_lines
                       (run_id, week_index, week_start, week_end, line_type, category_id,
                        label, source, generated_amount, basis)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (run_id, idx, mon.isoformat(), sun.isoformat(), "inflow", cust_cat_id,
                     "Expected customer receipts", "debtor aging", inflow[idx],
                     "; ".join(inflow_basis[idx][:8])),
                )
            if outflow.get(idx):
                conn.execute(
                    """INSERT INTO forecast_lines
                       (run_id, week_index, week_start, week_end, line_type, category_id,
                        label, source, generated_amount, basis)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (run_id, idx, mon.isoformat(), sun.isoformat(), "outflow", supp_cat_id,
                     "Expected supplier payments", "creditor aging", outflow[idx],
                     "; ".join(outflow_basis[idx][:8])),
                )
        for idx, mon, sun, line_type, cat_id, label, amount, rbasis in recurring_lines:
            conn.execute(
                """INSERT INTO forecast_lines
                   (run_id, week_index, week_start, week_end, line_type, category_id,
                    label, source, generated_amount, basis)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (run_id, idx, mon.isoformat(), sun.isoformat(), line_type, cat_id,
                 label, "recurring", amount, rbasis),
            )
    audit.log(conn, "forecast", "forecast_runs", run_id,
              f"horizon={horizon}, scenario={scenario}, opening={opening_balance:.2f}")
    return run_id


# --- read / recompute with overrides (REQ-16, REQ-27, REQ-28) ---------------

@dataclass
class WeekRow:
    week_index: int
    week_start: str
    week_end: str
    opening: float
    inflows: float
    outflows: float
    net: float
    closing: float


def _effective(line: sqlite3.Row, overrides: dict[int, float]) -> float:
    """Override value if present, else the generated value (both are preserved)."""
    return overrides.get(line["id"], line["generated_amount"])


def compute_weeks(conn: sqlite3.Connection, run_id: int) -> list[WeekRow]:
    """Recalculate opening/closing for every week in code (never from text)."""
    run = db.query_one(conn, "SELECT * FROM forecast_runs WHERE id=?", (run_id,))
    if not run:
        return []
    lines = db.query(conn, "SELECT * FROM forecast_lines WHERE run_id=? ORDER BY week_index", (run_id,))
    ov_rows = db.query(
        conn,
        """SELECT forecast_line_id, adjusted_amount FROM forecast_overrides
           WHERE run_id=? ORDER BY action_time""",
        (run_id,),
    )
    overrides = {r["forecast_line_id"]: r["adjusted_amount"] for r in ov_rows}

    by_week_in: dict[int, float] = defaultdict(float)
    by_week_out: dict[int, float] = defaultdict(float)
    meta: dict[int, tuple[str, str]] = {}
    for ln in lines:
        meta[ln["week_index"]] = (ln["week_start"], ln["week_end"])
        amt = _effective(ln, overrides)
        if ln["line_type"] == "inflow":
            by_week_in[ln["week_index"]] += amt
        else:
            by_week_out[ln["week_index"]] += amt

    weeks: list[WeekRow] = []
    opening = float(run["opening_balance"])
    for i in range(run["horizon_weeks"]):
        start, end = meta.get(i, ("", ""))
        if not start:
            mon = week_monday(date.today()) + timedelta(weeks=i)
            start, end = mon.isoformat(), (mon + timedelta(days=6)).isoformat()
        inflows = by_week_in.get(i, 0.0)
        outflows = by_week_out.get(i, 0.0)
        net = inflows - outflows
        closing = opening + net                      # REQ-16 math rule
        weeks.append(WeekRow(i, start, end, opening, inflows, outflows, net, closing))
        opening = closing                            # cascade (REQ-27)
    return weeks


def apply_override(conn: sqlite3.Connection, line_id: int, adjusted: float,
                   note: str = "") -> None:
    """Store an override, preserving the generated value (REQ-26, REQ-28)."""
    line = db.query_one(conn, "SELECT * FROM forecast_lines WHERE id=?", (line_id,))
    if not line:
        raise ValueError(f"forecast line {line_id} not found")
    db.execute(
        conn,
        """INSERT INTO forecast_overrides(run_id, forecast_line_id, original_amount,
                                          adjusted_amount, note)
           VALUES (?,?,?,?,?)""",
        (line["run_id"], line_id, line["generated_amount"], adjusted, note),
    )
    audit.log(conn, "override", "forecast_lines", line_id,
              f"{line['generated_amount']:.2f} -> {adjusted:.2f} ({note})")


# --- local basis / observation generator (REQ-23, REQ-24, REQ-48) -----------

def basis_notes(conn: sqlite3.Connection, run_id: int) -> list[str]:
    run = db.query_one(conn, "SELECT * FROM forecast_runs WHERE id=?", (run_id,))
    if not run:
        return []
    weeks = compute_weeks(conn, run_id)
    notes: list[str] = [
        f"Scenario '{run['scenario']}' over {run['horizon_weeks']} weeks; "
        f"opening balance {run['opening_balance']:,.2f} from {run['opening_source']}.",
    ]
    # low / negative closing weeks
    low = [w for w in weeks if w.closing < 0]
    if low:
        first = low[0]
        notes.append(f"⚠ Closing balance goes negative in week {first.week_index + 1} "
                     f"(w/c {first.week_start}): {first.closing:,.2f}.")
    # largest expected receipt / payment
    if weeks:
        top_in = max(weeks, key=lambda w: w.inflows)
        top_out = max(weeks, key=lambda w: w.outflows)
        if top_in.inflows:
            notes.append(f"Largest expected receipts in week {top_in.week_index + 1} "
                         f"({top_in.inflows:,.2f}).")
        if top_out.outflows:
            notes.append(f"Largest expected payments in week {top_out.week_index + 1} "
                         f"({top_out.outflows:,.2f}).")
    # overdue / high-risk debtor exposure (90+)
    aged = db.query_one(conn, "SELECT COALESCE(SUM(amount),0) s FROM debtors_age WHERE bucket='90+'")
    if aged and aged["s"]:
        notes.append(f"High-risk debtor exposure (90+ days): {aged['s']:,.2f} "
                     f"(excluded from base scenario).")
    # weeks affected by overrides
    ov = db.query_one(conn, "SELECT COUNT(*) c FROM forecast_overrides WHERE run_id=?", (run_id,))
    if ov and ov["c"]:
        notes.append(f"{ov['c']} manual override(s) applied to this run.")
    return notes
