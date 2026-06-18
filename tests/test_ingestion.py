"""Tests for real-world statement parsing (header detection, reference
fallback, marker skipping). Requires pandas; skipped if it is unavailable.
"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pandas")
from src import ingestion  # noqa: E402

# A Xero-style export: title/metadata rows above the header, the narrative in a
# "Reference" column (no Description), and Opening/Closing/Total marker rows.
XERO_CSV = """\
Bank Statement,,,
SMARTZI LIMITED,,,
For the period 1 June 2026 to 15 June 2026,,,
,,,
Date,Reference,Amount,Balance
Opening Balance,,,
2026-06-01,SLC DISBURSEMENTS CR,1200.00,1200.00
2026-06-02,INV PMT 077 SMARTZI INDIA PRIV,-300.00,900.00
Statement Lines,,,
2026-06-05,DRIVER PMT 31052026,-150.00,750.00
Closing Balance,,,
Total,,,
"""


def test_header_detection_reference_fallback_and_markers(tmp_path):
    p = tmp_path / "xero.csv"
    p.write_text(XERO_CSV, encoding="utf-8")

    df = ingestion._read_dataframe(p)
    cols = ingestion._match_columns(df)
    assert cols.get("date") == "Date"
    assert cols.get("reference") == "Reference"   # narrative column found
    assert "description" not in cols              # there is no Description column

    res = ingestion.parse_bank(df)
    assert res.status == "parsed"
    assert len(res.rows) == 3                     # 3 transactions; markers skipped
    assert res.issues == []
    # description comes from the Reference column
    assert res.rows[0]["description"] == "SLC DISBURSEMENTS CR"
    assert res.rows[1]["amount"] == -300.0
    assert res.period_start == "2026-06-01" and res.period_end == "2026-06-05"
    # no 'Opening Balance' / 'Total' rows leaked through
    assert all("balance" not in r["description"].lower() for r in res.rows)


def test_blank_and_zero_structural_rows_are_dropped(tmp_path):
    csv = ("Date,Description,Amount\n"
           "2026-06-01,REAL PAYMENT,-100\n"
           "2026-06-02,,0\n"           # zero + no narrative -> structural, dropped
           ",,\n"                      # fully blank -> dropped
           "2026-06-03,ANOTHER,250\n")
    p = tmp_path / "b.csv"
    p.write_text(csv, encoding="utf-8")
    res = ingestion.parse_bank(ingestion._read_dataframe(p))
    assert len(res.rows) == 2
    assert {r["description"] for r in res.rows} == {"REAL PAYMENT", "ANOTHER"}


def test_real_smartzi_template_if_present():
    sample = Path(__file__).resolve().parent.parent / "mock" / "SMARTZI_LIMITE.xlsx"
    if not sample.exists():
        pytest.skip("sample template not present")
    pytest.importorskip("openpyxl")
    res = ingestion.parse_bank(ingestion._read_dataframe(sample))
    assert res.status == "parsed"
    assert len(res.rows) >= 1
    assert res.issues == []
    assert any("DISBURSEMENTS" in r["description"].upper() for r in res.rows)
