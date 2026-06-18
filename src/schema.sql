-- LCFT - Local Cashflow Forecast Tool
-- SQLite schema. Maps to SRS section 6 (Data Model).
-- All relationships from the SRS are preserved. Field names are pragmatic.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Source files (REQ-30, REQ-31)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS uploads (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    filename            TEXT    NOT NULL,
    doc_type            TEXT    NOT NULL CHECK (doc_type IN ('bank','debtors','creditors')),
    file_hash           TEXT    NOT NULL,                 -- sha256 for duplicate detection
    local_path          TEXT    NOT NULL,                 -- where the file was stored
    detected_period_start TEXT,                           -- ISO date
    detected_period_end   TEXT,                           -- ISO date
    row_count           INTEGER DEFAULT 0,
    parse_status        TEXT    NOT NULL DEFAULT 'pending'
                                CHECK (parse_status IN ('pending','parsed','partial','error')),
    note                TEXT,
    uploaded_at         TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_uploads_hash ON uploads(file_hash);

-- ---------------------------------------------------------------------------
-- Standardized line items (REQ-7)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS categories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    kind        TEXT    NOT NULL CHECK (kind IN ('inflow','outflow')),
    is_active   INTEGER NOT NULL DEFAULT 1
);

-- ---------------------------------------------------------------------------
-- Local categorization rules (REQ-8..REQ-12)
-- rule_type: exact | keyword | party | fuzzy | recurring
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS category_rules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_type     TEXT    NOT NULL CHECK (rule_type IN ('exact','keyword','party','fuzzy','recurring')),
    pattern       TEXT    NOT NULL,                       -- description / phrase / party name
    category_id   INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    confidence    REAL    NOT NULL DEFAULT 1.0,           -- threshold or stored confidence
    enabled       INTEGER NOT NULL DEFAULT 1,
    hit_count     INTEGER NOT NULL DEFAULT 0,             -- how often the rule has matched
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_rules_type ON category_rules(rule_type, enabled);

-- ---------------------------------------------------------------------------
-- Normalized bank transactions (REQ-4)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank_transactions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id     INTEGER NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    account       TEXT,
    txn_date      TEXT    NOT NULL,                        -- ISO date
    description   TEXT    NOT NULL,
    amount        REAL    NOT NULL,                        -- signed: + inflow, - outflow
    balance       REAL,                                    -- running balance if present
    direction     TEXT    NOT NULL CHECK (direction IN ('in','out')),
    category_id   INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    match_source  TEXT,                                    -- which rule type categorized it
    match_conf    REAL,                                    -- categorization confidence
    needs_review  INTEGER NOT NULL DEFAULT 0,              -- REQ-6 review queue flag
    row_hash      TEXT,                                    -- for duplicate-row detection
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_txn_date     ON bank_transactions(txn_date);
CREATE INDEX IF NOT EXISTS ix_txn_review   ON bank_transactions(needs_review);
CREATE INDEX IF NOT EXISTS ix_txn_rowhash  ON bank_transactions(row_hash);

-- ---------------------------------------------------------------------------
-- Verified statement balances (REQ-19, REQ-47)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank_balances (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id       INTEGER REFERENCES uploads(id) ON DELETE CASCADE,
    account         TEXT,
    balance_date    TEXT    NOT NULL,                      -- ISO date the balance is as-of
    opening_balance REAL,
    closing_balance REAL,
    verified        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_balance_date ON bank_balances(balance_date);

-- ---------------------------------------------------------------------------
-- Debtors' Age Analysis (REQ-2, REQ-17)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS debtors_age (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id     INTEGER NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    customer_name TEXT    NOT NULL,
    invoice_ref   TEXT,
    invoice_date  TEXT,
    due_date      TEXT,
    amount        REAL    NOT NULL,
    bucket        TEXT    CHECK (bucket IN ('current','30','60','90+')),
    as_of_date    TEXT,                                    -- report date
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_debtors_bucket ON debtors_age(bucket);

-- ---------------------------------------------------------------------------
-- Creditors' Age Analysis (REQ-2, REQ-18)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS creditors_age (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id     INTEGER NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    supplier_name TEXT    NOT NULL,
    invoice_ref   TEXT,
    invoice_date  TEXT,
    due_date      TEXT,
    amount        REAL    NOT NULL,
    bucket        TEXT    CHECK (bucket IN ('current','30','60','90+')),
    priority_flag INTEGER NOT NULL DEFAULT 0,              -- critical supplier / payroll / tax (REQ-18)
    terms_days    INTEGER,                                 -- supplier payment terms
    as_of_date    TEXT,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_creditors_bucket ON creditors_age(bucket);

-- ---------------------------------------------------------------------------
-- Recurring inflows / outflows (REQ-20). User-entered or detected from history.
-- frequency: weekly | fortnightly | monthly
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS recurring_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    label         TEXT    NOT NULL,
    line_type     TEXT    NOT NULL CHECK (line_type IN ('inflow','outflow')),
    category_id   INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    amount        REAL    NOT NULL,                       -- positive magnitude
    frequency     TEXT    NOT NULL DEFAULT 'monthly'
                          CHECK (frequency IN ('weekly','fortnightly','monthly')),
    start_date    TEXT,                                   -- ISO; first occurrence (optional)
    day_of_month  INTEGER,                                -- 1-28 for monthly timing (optional)
    enabled       INTEGER NOT NULL DEFAULT 1,
    source        TEXT    NOT NULL DEFAULT 'manual',      -- manual | detected
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------------------
-- Forecast runs (REQ-21, REQ-22)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS forecast_runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date         TEXT    NOT NULL DEFAULT (datetime('now')),
    horizon_weeks    INTEGER NOT NULL,
    scenario         TEXT    NOT NULL DEFAULT 'base'
                              CHECK (scenario IN ('base','conservative','optimistic')),
    opening_balance  REAL    NOT NULL,
    opening_source   TEXT,                                 -- 'verified balance' | 'manual'
    status           TEXT    NOT NULL DEFAULT 'active',
    note             TEXT
);

-- ---------------------------------------------------------------------------
-- Generated weekly forecast lines (REQ-15, REQ-48)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS forecast_lines (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           INTEGER NOT NULL REFERENCES forecast_runs(id) ON DELETE CASCADE,
    week_index       INTEGER NOT NULL,                     -- 0-based week number
    week_start       TEXT    NOT NULL,                     -- Monday (ISO)
    week_end         TEXT    NOT NULL,                     -- Sunday (ISO)
    line_type        TEXT    NOT NULL CHECK (line_type IN ('inflow','outflow')),
    category_id      INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    label            TEXT    NOT NULL,
    source           TEXT,                                 -- bank history|debtor aging|creditor aging|recurring|manual
    generated_amount REAL    NOT NULL DEFAULT 0,
    basis            TEXT                                  -- human-readable explanation (REQ-48)
);
CREATE INDEX IF NOT EXISTS ix_lines_run  ON forecast_lines(run_id, week_index);

-- ---------------------------------------------------------------------------
-- Manual overrides (REQ-26, REQ-28)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS forecast_overrides (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            INTEGER NOT NULL REFERENCES forecast_runs(id) ON DELETE CASCADE,
    forecast_line_id  INTEGER NOT NULL REFERENCES forecast_lines(id) ON DELETE CASCADE,
    original_amount   REAL    NOT NULL,                    -- preserve generated value (REQ-28)
    adjusted_amount   REAL    NOT NULL,
    note              TEXT,
    action_user       TEXT    DEFAULT 'local',
    action_time       TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_override_line ON forecast_overrides(forecast_line_id);

-- ---------------------------------------------------------------------------
-- Audit log (REQ-32)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_time  TEXT    NOT NULL DEFAULT (datetime('now')),
    action      TEXT    NOT NULL,                          -- upload|parse|rule_change|forecast|override|export|backup|restore
    entity      TEXT,
    entity_id   INTEGER,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_time ON audit_log(event_time);
