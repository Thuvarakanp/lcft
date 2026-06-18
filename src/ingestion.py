"""Local document ingestion: hashing, parsing, validation, persistence.

Everything runs on the local machine with local libraries only (REQ-3).
Nothing is sent to any external AI / OCR / processing service.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from . import audit, config, db

# Optional text-PDF parsing (REQ-1). Degrades gracefully if not installed.
try:
    import pdfplumber  # type: ignore
    _HAS_PDF = True
except Exception:  # pragma: no cover - optional dependency
    _HAS_PDF = False


# --- column synonyms so we can map messy real-world headers -----------------
COLUMN_SYNONYMS: dict[str, list[str]] = {
    "date": ["date", "txn date", "transaction date", "posting date", "value date"],
    "description": ["description", "details", "narrative", "particulars", "memo",
                    "transaction details", "narration"],
    # Reference is kept separate so it can be a fallback when Description is blank
    # (e.g. Xero exports put the narrative in Reference).
    "reference": ["reference", "payment reference", "transaction reference"],
    "amount": ["amount", "value", "transaction amount"],
    "debit": ["debit", "withdrawal", "money out", "paid out", "dr"],
    "credit": ["credit", "deposit", "money in", "paid in", "cr"],
    "balance": ["balance", "running balance", "closing balance"],
    "party": ["customer", "customer name", "supplier", "supplier name", "name", "account name", "party"],
    "invoice_ref": ["invoice", "invoice ref", "invoice number", "inv no", "ref", "document"],
    "invoice_date": ["invoice date", "doc date", "document date"],
    "due_date": ["due date", "due", "payment due"],
    "current": ["current", "not due", "0-30 not due"],
    "b30": ["30", "30 days", "1-30", "0-30", "30+"],
    "b60": ["60", "60 days", "31-60", "30-60"],
    "b90": ["90", "90 days", "90+", "61-90", "90 plus", "over 90", "120+"],
    "total": ["total", "balance", "outstanding", "amount"],
}

# Header keywords used to locate the real header row beneath title/metadata rows.
_HEADER_KEYWORDS = {
    "date", "description", "amount", "balance", "reference", "debit", "credit",
    "particulars", "details", "narrative", "withdrawal", "deposit", "customer",
    "supplier", "due date", "invoice",
}

# Structural / non-transaction rows seen in real bank exports (skipped silently).
_MARKER_RE = re.compile(
    r"^(opening balance|closing balance|statement lines?|balance (b/?f|c/?f)|"
    r"brought forward|carried forward|sub ?total|total|bank statement)\b",
    re.IGNORECASE,
)


@dataclass
class ParseResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)   # validation messages (REQ-5, REQ-49)
    period_start: str | None = None
    period_end: str | None = None

    @property
    def status(self) -> str:
        if not self.rows:
            return "error"
        return "partial" if self.issues else "parsed"


# --- helpers ----------------------------------------------------------------

def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s).strip().lower()).strip()


def _cell_str(value: Any) -> str:
    """Cell -> clean string; empty / NaN / 'nan' become ''."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    s = str(value).strip()
    return "" if s.lower() in ("nan", "nat", "none") else s


def _match_columns(df: pd.DataFrame) -> dict[str, str]:
    """Map our canonical field names -> actual DataFrame column names."""
    found: dict[str, str] = {}
    normed = {col: _norm(col) for col in df.columns}
    for canonical, synonyms in COLUMN_SYNONYMS.items():
        for col, n in normed.items():
            if n in synonyms or any(n == _norm(s) for s in synonyms):
                found.setdefault(canonical, col)
                break
    return found


def _to_amount(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")          # accounting negatives
    s = re.sub(r"[^0-9.\-]", "", s.replace(",", ""))
    if s in ("", "-", "."):
        return None
    try:
        amt = float(s)
    except ValueError:
        return None
    return -amt if neg else amt


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}")


def _to_iso_date(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        # ISO inputs are unambiguous; slashed/other formats are read day-first (UK).
        if _ISO_DATE_RE.match(s):
            ts = pd.to_datetime(s, errors="coerce")
        else:
            ts = pd.to_datetime(s, dayfirst=True, errors="coerce")
    except Exception:
        return None
    return None if pd.isna(ts) else ts.date().isoformat()


def _bucket_from_columns(row: pd.Series, cols: dict[str, str]) -> tuple[str | None, float]:
    """Pick the aging bucket with the largest outstanding amount."""
    candidates = [("current", "current"), ("30", "b30"), ("60", "b60"), ("90+", "b90")]
    best_bucket, best_amt = None, 0.0
    total = 0.0
    for bucket, key in candidates:
        if key in cols:
            amt = _to_amount(row.get(cols[key])) or 0.0
            total += amt
            if abs(amt) > abs(best_amt):
                best_bucket, best_amt = bucket, amt
    if best_bucket is None and "total" in cols:
        total = _to_amount(row.get(cols["total"])) or 0.0
        best_bucket = "current"
    return best_bucket, (total if total else best_amt)


def _find_header_row(raw: pd.DataFrame) -> int:
    """Locate the real header row beneath any title/metadata rows.

    Scores the first ~25 rows by how many cells look like column headers and
    returns the best one. Falls back to row 0 if nothing scores well.
    """
    best_i, best_score = 0, 0
    for i in range(min(len(raw), 25)):
        cells = [_norm(c) for c in raw.iloc[i].tolist()]
        score = sum(1 for c in cells if c in _HEADER_KEYWORDS)
        if score > best_score:
            best_i, best_score = i, score
    return best_i if best_score >= 2 else 0


def _dedupe_columns(cols: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for c in cols:
        name = (str(c).strip() or "col") if _cell_str(c) else "col"
        if name in seen:
            seen[name] += 1
            name = f"{name}.{seen[name]}"
        else:
            seen[name] = 0
        out.append(name)
    return out


def _read_dataframe(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _read_pdf(path)
    if suffix == ".csv":
        raw = pd.read_csv(path, dtype=str, header=None, keep_default_na=False)
    elif suffix in (".xlsx", ".xls"):
        raw = pd.read_excel(path, dtype=str, header=None)
    else:
        raise ValueError(f"Unsupported file type: {suffix}")

    raw = raw.dropna(axis=0, how="all").reset_index(drop=True)
    hdr = _find_header_row(raw)
    columns = _dedupe_columns([str(c) for c in raw.iloc[hdr].tolist()])
    df = raw.iloc[hdr + 1:].copy()
    df.columns = columns
    df = df.dropna(axis=1, how="all").dropna(axis=0, how="all").reset_index(drop=True)
    return df


def _read_pdf(path: Path) -> pd.DataFrame:
    if not _HAS_PDF:
        raise RuntimeError(
            "pdfplumber is not installed. Install it (pip install pdfplumber) "
            "to parse text-based PDFs locally, or convert the file to CSV/XLSX."
        )
    frames: list[pd.DataFrame] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables() or []:
                if len(table) >= 2:
                    frames.append(pd.DataFrame(table[1:], columns=table[0]))
    if not frames:
        raise RuntimeError("No tables found in PDF. A local OCR module may be required for scans.")
    return pd.concat(frames, ignore_index=True)


# --- parsers per document type ---------------------------------------------

def _is_marker_row(row: pd.Series) -> bool:
    """True for structural rows like 'Opening Balance' / 'Statement Lines'."""
    for cell in row.tolist():
        text = str(cell).strip()
        if text and _MARKER_RE.match(text):
            return True
    return False


def parse_bank(df: pd.DataFrame) -> ParseResult:
    res = ParseResult()
    cols = _match_columns(df)
    if "date" not in cols:
        res.issues.append("Could not find a Date column. Check the header row.")
        return res
    if "description" not in cols and "reference" not in cols:
        res.issues.append("Could not find a Description / Reference column. Check the header row.")
        return res
    has_signed = "amount" in cols
    has_dc = "debit" in cols or "credit" in cols
    if not has_signed and not has_dc:
        res.issues.append("Could not find an Amount column (or Debit/Credit columns).")
        return res

    dates: list[str] = []
    for i, row in df.iterrows():
        if _is_marker_row(row):
            continue  # skip Opening/Closing Balance, Statement Lines, totals
        d = _to_iso_date(row.get(cols["date"]))
        # Description, falling back to the Reference column when blank (Xero etc.).
        desc = _cell_str(row.get(cols["description"])) if "description" in cols else ""
        if not desc and "reference" in cols:
            desc = _cell_str(row.get(cols["reference"]))
        if has_signed:
            amt = _to_amount(row.get(cols["amount"]))
        else:
            debit = _to_amount(row.get(cols.get("debit"))) or 0.0
            credit = _to_amount(row.get(cols.get("credit"))) or 0.0
            amt = credit - debit
        # Drop structural / balance-anchor rows: no narrative and no real movement
        # (covers Xero opening/closing rows and blank spacers).
        if not desc and (amt is None or amt == 0):
            continue
        if not d:
            res.issues.append(f"Row {i + 2}: missing/invalid date — sent to review.")
        if amt is None:
            res.issues.append(f"Row {i + 2}: missing/invalid amount — sent to review.")
        if d:
            dates.append(d)
        res.rows.append({
            "txn_date": d,
            "description": desc or "(no description)",
            "amount": amt,
            "balance": _to_amount(row.get(cols["balance"])) if "balance" in cols else None,
            "needs_review": 1 if (not d or amt is None or not desc) else 0,
        })
    if dates:
        res.period_start, res.period_end = min(dates), max(dates)
    return res


def parse_aging(df: pd.DataFrame, party_field: str) -> ParseResult:
    """party_field is 'customer_name' (debtors) or 'supplier_name' (creditors)."""
    res = ParseResult()
    cols = _match_columns(df)
    if "party" not in cols:
        res.issues.append("Could not find a Customer/Supplier name column.")
        return res
    for i, row in df.iterrows():
        if _is_marker_row(row):
            continue  # skip Total / subtotal rows in aging reports
        party = _cell_str(row.get(cols["party"]))
        bucket, amount = _bucket_from_columns(row, cols)
        if not amount:
            continue  # skip empty/total spacer lines silently
        if not party:
            res.issues.append(f"Row {i + 2}: blank party name — sent to review.")
        res.rows.append({
            party_field: party or "(unknown)",
            "invoice_ref": _cell_str(row.get(cols["invoice_ref"])) or None if "invoice_ref" in cols else None,
            "invoice_date": _to_iso_date(row.get(cols["invoice_date"])) if "invoice_date" in cols else None,
            "due_date": _to_iso_date(row.get(cols["due_date"])) if "due_date" in cols else None,
            "amount": amount,
            "bucket": bucket,
        })
    return res


# --- persistence ------------------------------------------------------------

def _row_hash(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def is_duplicate_file(conn: sqlite3.Connection, digest: str) -> sqlite3.Row | None:
    return db.query_one(conn, "SELECT * FROM uploads WHERE file_hash=?", (digest,))


def save_upload(conn: sqlite3.Connection, src_path: Path, doc_type: str,
                result: ParseResult) -> int:
    """Persist a parsed file + its rows in ONE transaction (REQ-50). Returns upload_id."""
    digest = file_hash(src_path)
    stored = config.UPLOAD_DIR / f"{digest[:12]}_{src_path.name}"
    if not stored.exists():
        shutil.copy2(src_path, stored)                     # keep source locally (REQ-43)

    with db.tx(conn):
        cur = conn.execute(
            """INSERT INTO uploads(filename, doc_type, file_hash, local_path,
                                   detected_period_start, detected_period_end,
                                   row_count, parse_status)
               VALUES (?,?,?,?,?,?,?,?)""",
            (src_path.name, doc_type, digest, str(stored),
             result.period_start, result.period_end, len(result.rows), result.status),
        )
        upload_id = cur.lastrowid

        if doc_type == "bank":
            for r in result.rows:
                rh = _row_hash(r["txn_date"], r["description"], r["amount"])
                direction = "in" if (r["amount"] or 0) >= 0 else "out"
                conn.execute(
                    """INSERT INTO bank_transactions
                       (upload_id, txn_date, description, amount, balance,
                        direction, needs_review, row_hash)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (upload_id, r["txn_date"], r["description"], r["amount"],
                     r["balance"], direction, r["needs_review"], rh),
                )
            # capture last running balance as a verified closing balance (REQ-19, REQ-47)
            bals = [r for r in result.rows if r.get("balance") is not None and r.get("txn_date")]
            if bals:
                last = max(bals, key=lambda r: r["txn_date"])
                conn.execute(
                    """INSERT INTO bank_balances(upload_id, balance_date, closing_balance, verified)
                       VALUES (?,?,?,1)""",
                    (upload_id, last["txn_date"], last["balance"]),
                )
        elif doc_type == "debtors":
            for r in result.rows:
                conn.execute(
                    """INSERT INTO debtors_age
                       (upload_id, customer_name, invoice_ref, invoice_date, due_date,
                        amount, bucket, as_of_date)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (upload_id, r["customer_name"], r["invoice_ref"], r["invoice_date"],
                     r["due_date"], r["amount"], r["bucket"], result.period_end),
                )
        elif doc_type == "creditors":
            for r in result.rows:
                conn.execute(
                    """INSERT INTO creditors_age
                       (upload_id, supplier_name, invoice_ref, invoice_date, due_date,
                        amount, bucket, as_of_date)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (upload_id, r["supplier_name"], r["invoice_ref"], r["invoice_date"],
                     r["due_date"], r["amount"], r["bucket"], result.period_end),
                )

    audit.log(conn, "upload", "uploads", upload_id,
              f"{doc_type}: {src_path.name} ({len(result.rows)} rows, {result.status})")
    return upload_id


def ingest_file(conn: sqlite3.Connection, src_path: Path, doc_type: str) -> dict[str, Any]:
    """Top-level: read -> parse -> validate -> (caller decides whether to save)."""
    df = _read_dataframe(src_path)
    if doc_type == "bank":
        result = parse_bank(df)
    elif doc_type == "debtors":
        result = parse_aging(df, "customer_name")
    elif doc_type == "creditors":
        result = parse_aging(df, "supplier_name")
    else:
        raise ValueError(f"Unknown document type: {doc_type}")
    return {"result": result, "dataframe": df}
