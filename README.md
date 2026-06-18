# LCFT — Local Cashflow Forecast Tool

A self-hosted desktop tool that turns bank statements and debtor/creditor age
analyses into a rolling **Monday-to-Sunday weekly cashflow forecast**.

**100% local. No AI API tokens. No cloud. Works offline.**
Every file you upload, every balance, forecast, override, export and log stays
in a local folder and a local SQLite database on your machine. The tool never
calls Claude, OpenAI, any hosted LLM, or any cloud OCR/analysis service
(SRS REQ-13, REQ-36, REQ-37, REQ-45).

---

## Quick start

### Windows
```bat
run.bat
```

### macOS / Linux
```bash
chmod +x run.sh
./run.sh
```

The launcher creates a local virtual environment, installs dependencies from
`requirements.txt`, and opens the app at **http://127.0.0.1:8501** (loopback
only — not exposed to your network, REQ-41).

### Manual start
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

### Try it with sample data
The `examples/` folder has synthetic CSVs (no real data):
`bank_statement_sample.csv`, `debtors_age_sample.csv`, `creditors_age_sample.csv`.
Upload each on the **Upload & Parse** screen, then generate a forecast.

---

## What it does

| Screen | Purpose |
|---|---|
| **Dashboard** | Latest cash position, low-balance warnings, upload status, key weeks |
| **Upload & Parse** | Drag-and-drop `.csv` / `.xlsx` / text `.pdf`; local parse + validation preview |
| **Mapping Review** | Confirm categories for low-confidence rows; save choices as reusable rules |
| **Assumptions** | Forecast defaults, aging-bucket windows, recurring items, supplier terms |
| **Forecast Grid** | Weekly opening/inflows/outflows/net/closing; editable override cells |
| **Basis Panel** | Local rule-based explanation of the forecast and risk weeks |
| **Exports** | Export forecast + basis + overrides to CSV / Excel |
| **Settings** | Data folders, matching threshold, port, local passcode, backup & restore |
| **Audit Log** | Local record of uploads, rule changes, forecasts, overrides, exports |

### How the forecast is built (all local, deterministic)
- **Categorization** follows a transparent order (SRS 5.1): exact → keyword →
  party → fuzzy (rapidfuzz, with a difflib fallback) → recurring → manual review.
- **Debtor timing** (SRS 5.2): invoice due date, else aging-bucket assumption;
  90+ day balances are excluded from the base scenario (configurable recovery %).
- **Creditor timing** (SRS 5.3): due date, supplier terms, then bucket assumption.
- **Math rule** (REQ-16): `Closing = Opening + Inflows − Outflows`, computed in
  Python and cascaded to later weeks. Overrides preserve the original generated
  value (REQ-28).

---

## Data & privacy

All data lives under `./data/` (created on first run):

```
data/
├── uploads/      original source files (kept locally, REQ-43)
├── exports/      generated CSV/XLSX/PDF
├── backups/      timestamped backups (Settings → Create backup)
└── lcft.sqlite   the local database
```

- The `data/` folder is git-ignored — financial data never goes into version control.
- No telemetry, analytics, or crash reporting is sent anywhere (REQ-45).
- An optional local passcode can gate the app (Settings → Local passcode, REQ-42).
- Exported files contain sensitive figures — store them securely (REQ-44).

---

## Requirements

- **Python 3.10+**
- Dependencies (installed by the launcher): `streamlit`, `pandas`, `openpyxl`,
  `python-dateutil`, `rapidfuzz`, `pdfplumber`.
- `rapidfuzz` and `pdfplumber` are optional — the app degrades gracefully
  (difflib fuzzy matching; PDF parsing disabled) if they are absent.
- Scanned (image) PDFs need an optional local OCR module you install yourself;
  no hosted OCR is ever used (REQ-1, REQ-3).

---

## Project layout

```
app.py                Streamlit UI (all screens)
run.bat / run.sh      local launchers
requirements.txt
src/
├── config.py         local paths & defaults
├── settings.py       user settings (threshold, port, passcode) -> data/settings.json
├── db.py             SQLite connection, schema init, helpers
├── schema.sql        data model (SRS section 6)
├── ingestion.py      local parsing, validation, persistence
├── categorization.py local rule/fuzzy categorization engine
├── forecast.py       deterministic weekly forecast + overrides + basis
├── exporting.py      CSV/Excel export, backup & restore
└── audit.py          append-only audit log
tests/                pytest suite for the forecast & categorization engines
examples/             synthetic sample CSVs
```

## Running the tests
```bash
pip install pytest
python -m pytest
```
The engine tests use an isolated temporary database and need only the standard
library — they will not touch your `data/` folder.
