"""Central configuration: local paths and tunable defaults (REQ-40)."""
from __future__ import annotations

from pathlib import Path

# Project root = parent of the src/ package
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
EXPORT_DIR = DATA_DIR / "exports"
BACKUP_DIR = DATA_DIR / "backups"
DB_PATH = DATA_DIR / "lcft.sqlite"

# Local web server defaults (REQ-41: loopback only)
APP_HOST = "127.0.0.1"
APP_PORT = 8501

# Categorization (REQ-9, REQ-11)
FUZZY_THRESHOLD = 85          # 0-100; rapidfuzz similarity score to auto-accept a fuzzy match

# Forecast assumptions: debtor aging bucket -> (min_days, max_days) expected receipt window.
# Mirrors SRS section 5.2. Editable from the Assumptions screen.
DEBTOR_BUCKET_DAYS = {
    "current": (0, 14),
    "30": (14, 28),
    "60": (28, 42),
    "90+": (60, 90),        # excluded from base scenario by default (see forecast.py)
}

# Scenario multipliers applied to debtor receipt probability / timing shift.
SCENARIOS = ("base", "conservative", "optimistic")

# Ensure local folders exist on import (no network, no external storage).
for _d in (DATA_DIR, UPLOAD_DIR, EXPORT_DIR, BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)
