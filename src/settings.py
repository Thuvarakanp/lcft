"""Local app settings persisted to a JSON file (REQ-40, REQ-42).

Stores user-configurable values for the Settings screen: matching threshold,
app host/port, and an optional local passcode (stored only as a salted hash,
never in plaintext). The file lives in the local data folder and never leaves
the device (REQ-36, REQ-45).
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from . import config

SETTINGS_PATH = config.DATA_DIR / "settings.json"

DEFAULTS: dict[str, Any] = {
    "fuzzy_threshold": config.FUZZY_THRESHOLD,   # 0-100 auto-accept score (REQ-9)
    "app_host": config.APP_HOST,                 # 127.0.0.1 loopback only (REQ-41)
    "app_port": config.APP_PORT,
    "passcode_hash": None,                       # sha256(salt + passcode) or None (REQ-42)
    "passcode_salt": None,
    "default_horizon": 13,                       # weeks (REQ-21)
    "default_scenario": "base",                  # base|conservative|optimistic (REQ-22)
    "ninety_plus_recovery_pct": 0,               # conservative recovery of 90+ debt (section 5.2)
    # Debtor aging bucket -> [min_days, max_days] expected receipt window (section 5.2).
    # Configurable from the Assumptions screen. JSON-friendly lists, not tuples.
    "debtor_bucket_days": {k: list(v) for k, v in config.DEBTOR_BUCKET_DAYS.items()},
}


def load() -> dict[str, Any]:
    """Return settings merged over defaults. Missing/corrupt file -> defaults."""
    data = dict(DEFAULTS)
    if SETTINGS_PATH.exists():
        try:
            data.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass  # fall back to defaults if the file is unreadable
    return data


def save(values: dict[str, Any]) -> None:
    """Persist a full settings dict locally."""
    merged = load()
    merged.update(values)
    SETTINGS_PATH.write_text(json.dumps(merged, indent=2), encoding="utf-8")


def get(key: str, default: Any = None) -> Any:
    return load().get(key, default if default is not None else DEFAULTS.get(key))


# --- local passcode (REQ-42) ------------------------------------------------

def _hash(passcode: str, salt: str) -> str:
    return hashlib.sha256((salt + passcode).encode("utf-8")).hexdigest()


def set_passcode(passcode: str | None) -> None:
    """Set or clear the optional local passcode. Empty/None clears protection."""
    if not passcode:
        save({"passcode_hash": None, "passcode_salt": None})
        return
    salt = os.urandom(16).hex()
    save({"passcode_hash": _hash(passcode, salt), "passcode_salt": salt})


def has_passcode() -> bool:
    s = load()
    return bool(s.get("passcode_hash") and s.get("passcode_salt"))


def check_passcode(passcode: str) -> bool:
    s = load()
    if not s.get("passcode_hash") or not s.get("passcode_salt"):
        return True  # no protection configured
    return _hash(passcode, s["passcode_salt"]) == s["passcode_hash"]
