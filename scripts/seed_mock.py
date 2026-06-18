"""Seed the local database with mock data so the app opens already populated.

Idempotent: if any uploads already exist it does nothing, so re-running
`npm start` will not duplicate data. Local-only — no network, no AI (REQ-13).

Run via:  npm run seed   (or)   python scripts/seed_mock.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
MOCK_DIR = ROOT / "mock"

from src import categorization, db, forecast, ingestion, settings  # noqa: E402

MOCK_FILES = [
    ("bank_statement.csv", "bank"),
    ("debtors_age.csv", "debtors"),
    ("creditors_age.csv", "creditors"),
]
SEED_RULES = [("rent", "Rent"), ("payroll", "Payroll"),
              ("utilities", "Utilities"), ("vat", "Tax"), ("interest", "Interest Received")]


def main() -> None:
    db.init_db()
    conn = db.connect()
    try:
        existing = db.query_one(conn, "SELECT COUNT(*) c FROM uploads")["c"]
        if existing:
            print(f"Mock seed skipped: database already has {existing} upload(s).")
            print("Open the app at http://127.0.0.1:8501")
            return

        print("Seeding mock data into the local database...")
        for fname, dtype in MOCK_FILES:
            path = MOCK_DIR / fname
            if not path.exists():
                print(f"  ! missing mock file: {path}")
                continue
            res = ingestion.ingest_file(conn, path, dtype)["result"]
            uid = ingestion.save_upload(conn, path, dtype, res)
            print(f"  loaded {dtype:9s} {fname} -> upload #{uid} "
                  f"({len(res.rows)} rows, status={res.status})")

        for keyword, cat_name in SEED_RULES:
            row = db.query_one(conn, "SELECT id FROM categories WHERE name=?", (cat_name,))
            if row:
                categorization.add_rule(conn, "keyword", keyword, row["id"])

        counts = categorization.categorize_pending(conn, settings.get("fuzzy_threshold"))
        print(f"  categorized {counts['auto']} auto, {counts['review']} queued for review")

        forecast.add_recurring(conn, "Office rent", "outflow", 2400.0,
                               frequency="monthly", day_of_month=5)
        run_id = forecast.generate_forecast(conn, horizon=13, scenario="base")
        print(f"  generated forecast run #{run_id} (13 weeks, base scenario)")
        print("\nMock data ready. Open http://127.0.0.1:8501")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
