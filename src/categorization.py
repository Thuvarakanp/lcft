"""Local, deterministic categorization engine. No AI, no network (REQ-13).

Matching order follows SRS section 5.1:
  1. exact confirmed mapping
  2. keyword rule
  3. supplier / customer (party) match
  4. fuzzy match above threshold
  5. recurring pattern (handled during forecast/detection)
  6. otherwise -> manual review queue
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import audit, config, db

# Prefer rapidfuzz (REQ-9); fall back to stdlib difflib so the app still runs.
try:
    from rapidfuzz import fuzz  # type: ignore

    def _similarity(a: str, b: str) -> float:
        return float(fuzz.token_sort_ratio(a, b))
except Exception:  # pragma: no cover - optional dependency
    from difflib import SequenceMatcher

    def _similarity(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0


@dataclass
class Match:
    category_id: int | None
    confidence: float
    source: str   # exact | keyword | party | fuzzy | none


def _clean(s: str) -> str:
    return " ".join((s or "").lower().split())


def categorize(conn: sqlite3.Connection, description: str,
               threshold: float | None = None) -> Match:
    """Return the best category for a transaction description using local rules only."""
    threshold = config.FUZZY_THRESHOLD if threshold is None else threshold
    desc = _clean(description)
    if not desc:
        return Match(None, 0.0, "none")

    rules = db.query(conn, "SELECT * FROM category_rules WHERE enabled=1")

    # 1. exact confirmed mapping
    for r in rules:
        if r["rule_type"] == "exact" and _clean(r["pattern"]) == desc:
            return Match(r["category_id"], 100.0, "exact")

    # 2. keyword rule (phrase contained in description)
    for r in rules:
        if r["rule_type"] == "keyword" and _clean(r["pattern"]) in desc:
            return Match(r["category_id"], 95.0, "keyword")

    # 3. party match (known supplier/customer name appears in description)
    for r in rules:
        if r["rule_type"] == "party" and _clean(r["pattern"]) in desc:
            return Match(r["category_id"], 90.0, "party")

    # 4. fuzzy match against stored patterns above the threshold
    best: Match = Match(None, 0.0, "none")
    for r in rules:
        if r["rule_type"] in ("exact", "keyword", "fuzzy"):
            score = _similarity(desc, _clean(r["pattern"]))
            if score > best.confidence:
                best = Match(r["category_id"], score, "fuzzy")
    if best.confidence >= threshold:
        return best

    # 6. nothing confident -> review queue
    return Match(None, best.confidence, "none")


def categorize_pending(conn: sqlite3.Connection, threshold: float | None = None) -> dict[str, int]:
    """Categorize all uncategorized bank rows. Returns counts (auto vs review)."""
    rows = db.query(
        conn,
        "SELECT id, description FROM bank_transactions WHERE category_id IS NULL",
    )
    auto = review = 0
    with db.tx(conn):
        for row in rows:
            m = categorize(conn, row["description"], threshold)
            if m.category_id is not None:
                conn.execute(
                    """UPDATE bank_transactions
                       SET category_id=?, match_source=?, match_conf=?, needs_review=0
                       WHERE id=?""",
                    (m.category_id, m.source, m.confidence, row["id"]),
                )
                auto += 1
            else:
                conn.execute(
                    "UPDATE bank_transactions SET needs_review=1 WHERE id=?",
                    (row["id"],),
                )
                review += 1
    audit.log(conn, "parse", "bank_transactions", None,
              f"auto-categorized {auto}, queued {review} for review")
    return {"auto": auto, "review": review}


def confirm_mapping(conn: sqlite3.Connection, txn_id: int, category_id: int,
                    save_rule: bool = True) -> None:
    """User confirms a category (REQ-11). Optionally persist it as a reusable rule (REQ-12)."""
    row = db.query_one(conn, "SELECT description FROM bank_transactions WHERE id=?", (txn_id,))
    with db.tx(conn):
        conn.execute(
            """UPDATE bank_transactions
               SET category_id=?, match_source='manual', match_conf=100, needs_review=0
               WHERE id=?""",
            (category_id, txn_id),
        )
        if save_rule and row:
            exists = conn.execute(
                "SELECT 1 FROM category_rules WHERE rule_type='exact' AND pattern=?",
                (row["description"],),
            ).fetchone()
            if not exists:
                conn.execute(
                    """INSERT INTO category_rules(rule_type, pattern, category_id, confidence)
                       VALUES ('exact', ?, ?, 100)""",
                    (row["description"], category_id),
                )
    audit.log(conn, "rule_change", "bank_transactions", txn_id,
              f"manual category {category_id} (save_rule={save_rule})")


def add_rule(conn: sqlite3.Connection, rule_type: str, pattern: str, category_id: int,
             confidence: float = 100.0) -> int:
    rid = db.execute(
        conn,
        "INSERT INTO category_rules(rule_type, pattern, category_id, confidence) VALUES (?,?,?,?)",
        (rule_type, pattern, category_id, confidence),
    )
    audit.log(conn, "rule_change", "category_rules", rid, f"add {rule_type}: {pattern}")
    return rid
