"""Local exports (REQ-29) and backup / restore (REQ-33, REQ-34). All on-disk."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import audit, config, db, forecast


def forecast_dataframe(conn: sqlite3.Connection, run_id: int) -> pd.DataFrame:
    weeks = forecast.compute_weeks(conn, run_id)
    return pd.DataFrame([{
        "Week": w.week_index + 1,
        "Week Starting": w.week_start,
        "Week Ending": w.week_end,
        "Opening Balance": round(w.opening, 2),
        "Total Inflows": round(w.inflows, 2),
        "Total Outflows": round(w.outflows, 2),
        "Net Movement": round(w.net, 2),
        "Closing Balance": round(w.closing, 2),
    } for w in weeks])


def export_csv(conn: sqlite3.Connection, run_id: int) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = config.EXPORT_DIR / f"forecast_run{run_id}_{ts}.csv"
    forecast_dataframe(conn, run_id).to_csv(out, index=False)
    audit.log(conn, "export", "forecast_runs", run_id, f"CSV -> {out.name}")
    return out


def export_excel(conn: sqlite3.Connection, run_id: int) -> Path:
    """Multi-sheet workbook: forecast, basis notes, and overrides (REQ-29)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = config.EXPORT_DIR / f"forecast_run{run_id}_{ts}.xlsx"
    with pd.ExcelWriter(out, engine="openpyxl") as xl:
        forecast_dataframe(conn, run_id).to_excel(xl, sheet_name="Forecast", index=False)
        pd.DataFrame({"Basis / Observations": forecast.basis_notes(conn, run_id)}) \
            .to_excel(xl, sheet_name="Basis", index=False)
        ov = pd.read_sql_query(
            """SELECT forecast_line_id AS line_id, original_amount, adjusted_amount,
                      note, action_time
               FROM forecast_overrides WHERE run_id=?""",
            conn, params=(run_id,),
        )
        ov.to_excel(xl, sheet_name="Overrides", index=False)
    audit.log(conn, "export", "forecast_runs", run_id, f"Excel -> {out.name}")
    return out


def backup() -> Path:
    """Copy the SQLite DB + uploaded source files into a timestamped folder (REQ-33)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = config.BACKUP_DIR / f"backup_{ts}"
    dest.mkdir(parents=True, exist_ok=True)
    if config.DB_PATH.exists():
        shutil.copy2(config.DB_PATH, dest / config.DB_PATH.name)
    if config.UPLOAD_DIR.exists():
        shutil.copytree(config.UPLOAD_DIR, dest / "uploads", dirs_exist_ok=True)
    return dest


def restore(backup_folder: str | Path) -> None:
    """Restore DB + uploads from a backup folder (REQ-34). Caller must confirm first."""
    src = Path(backup_folder)
    db_file = src / config.DB_PATH.name
    if not db_file.exists():
        raise FileNotFoundError(f"No database found in {src}")
    shutil.copy2(db_file, config.DB_PATH)
    up = src / "uploads"
    if up.exists():
        shutil.copytree(up, config.UPLOAD_DIR, dirs_exist_ok=True)
    conn = db.connect()
    try:
        audit.log(conn, "restore", None, None, f"restored from {src.name}")
    finally:
        conn.close()
