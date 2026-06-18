"""LCFT - Local Cashflow Forecast Tool : Streamlit UI (Application Option A).

Runs entirely on the local machine. No AI API tokens, no external services
(REQ-13, REQ-37, REQ-45). Launch with:  streamlit run app.py

Covers the eight screens in SRS section 7: Dashboard, Upload, Mapping Review,
Assumptions, Forecast Grid, Basis Panel, Exports, Settings (+ an Audit Log view).
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from src import audit, categorization, config, db, exporting, forecast, ingestion, settings

STAGING_DIR = config.UPLOAD_DIR / "_staging"
STAGING_DIR.mkdir(parents=True, exist_ok=True)

st.set_page_config(page_title="LCFT - Local Cashflow Forecast", page_icon="💧", layout="wide")


# --- small helpers ----------------------------------------------------------

def conn_ctx():
    """Open a fresh local SQLite connection (safe across Streamlit reruns)."""
    return closing(db.connect())


def category_options(conn, kind: str | None = None) -> dict[str, int]:
    return {r["name"]: r["id"] for r in db.categories(conn, kind)}


def latest_run_id(conn) -> int | None:
    row = db.query_one(conn, "SELECT id FROM forecast_runs ORDER BY id DESC LIMIT 1")
    return row["id"] if row else None


def money(x: float | None) -> str:
    return "-" if x is None else f"{x:,.2f}"


# --- design system (inline CSS, system fonts only -> works offline, REQ-38) --

_DESIGN_CSS = """
<style>
:root {
  --lcft-primary: #2563eb;
  --lcft-ink: #0f172a;
  --lcft-muted: #64748b;
  --lcft-border: #e2e8f0;
  --lcft-ok: #16a34a;
  --lcft-warn: #d97706;
  --lcft-bad: #dc2626;
  --lcft-shadow: 0 1px 2px rgba(15,23,42,.04), 0 8px 24px rgba(15,23,42,.06);
  --lcft-font: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
}
html, body, [class*="css"] { font-family: var(--lcft-font); }
.block-container { padding-top: 2.4rem; padding-bottom: 3rem; max-width: 1200px; }

/* Hero header per screen */
.lcft-hero {
  background: linear-gradient(135deg, #2563eb 0%, #1e40af 100%);
  color: #fff; border-radius: 16px; padding: 20px 24px; margin-bottom: 18px;
  box-shadow: var(--lcft-shadow);
}
.lcft-hero-title { font-size: 1.5rem; font-weight: 700; letter-spacing: -.01em; }
.lcft-hero-sub { font-size: .92rem; opacity: .92; margin-top: 4px; }

/* Metric cards */
[data-testid="stMetric"] {
  background: #fff; border: 1px solid var(--lcft-border); border-radius: 14px;
  padding: 16px 18px; box-shadow: var(--lcft-shadow);
}
[data-testid="stMetricLabel"] p { color: var(--lcft-muted); font-weight: 600; font-size: .8rem; }
[data-testid="stMetricValue"] { font-weight: 700; letter-spacing: -.01em; }

/* Buttons */
.stButton > button, .stDownloadButton > button {
  border-radius: 10px; font-weight: 600; padding: .5rem 1.05rem;
  border: 1px solid var(--lcft-border); transition: transform .04s ease, box-shadow .15s ease;
}
.stButton > button:hover, .stDownloadButton > button:hover { box-shadow: var(--lcft-shadow); }
.stButton > button:active { transform: translateY(1px); }
.stButton > button[kind="primary"] { box-shadow: 0 6px 16px rgba(37,99,235,.28); }

/* Sidebar */
section[data-testid="stSidebar"] { border-right: 1px solid var(--lcft-border); }
section[data-testid="stSidebar"] .stRadio label { font-weight: 600; }
.lcft-brand { display:flex; align-items:center; gap:10px; margin: 2px 0 2px 0; }
.lcft-brand-logo {
  width: 34px; height: 34px; border-radius: 10px; flex: 0 0 auto;
  background: linear-gradient(135deg,#2563eb,#1e40af); color:#fff; font-size: 18px;
  display:flex; align-items:center; justify-content:center; box-shadow: var(--lcft-shadow);
}
.lcft-brand-name { font-weight: 800; font-size: 1.15rem; color: var(--lcft-ink); line-height: 1; }
.lcft-brand-tag { font-size: .72rem; color: var(--lcft-muted); }

/* Status pills */
.lcft-badge { display:inline-block; padding: 3px 10px; border-radius: 999px;
  font-size: .78rem; font-weight: 700; }
.lcft-ok  { background:#dcfce7; color:#166534; }
.lcft-warn{ background:#fef3c7; color:#92400e; }
.lcft-bad { background:#fee2e2; color:#991b1b; }
.lcft-info{ background:#dbeafe; color:#1e40af; }

/* Headings + tables + expanders */
h1,h2,h3 { letter-spacing: -.01em; }
[data-testid="stDataFrame"] { border:1px solid var(--lcft-border); border-radius: 12px; }
[data-testid="stExpander"] { border:1px solid var(--lcft-border); border-radius: 12px; box-shadow: var(--lcft-shadow); }
[data-testid="stMetricDelta"] { font-weight: 600; }

/* Privacy chip in sidebar */
.lcft-privacy { margin-top: 8px; padding: 8px 10px; border-radius: 10px;
  background:#f0fdf4; border:1px solid #bbf7d0; color:#166534; font-size:.74rem; font-weight:600; }
</style>
"""


def inject_theme() -> None:
    st.markdown(_DESIGN_CSS, unsafe_allow_html=True)


def page_header(title: str, subtitle: str = "", icon: str = "") -> None:
    st.markdown(
        f'<div class="lcft-hero"><div class="lcft-hero-title">{icon} {title}</div>'
        f'<div class="lcft-hero-sub">{subtitle}</div></div>',
        unsafe_allow_html=True,
    )


def badge(text: str, kind: str = "info") -> str:
    return f'<span class="lcft-badge lcft-{kind}">{text}</span>'


# --- one-time setup ---------------------------------------------------------

if "initialized" not in st.session_state:
    db.init_db()
    st.session_state.initialized = True


# --- optional local passcode gate (REQ-42) ----------------------------------

def passcode_gate() -> bool:
    if not settings.has_passcode():
        return True
    if st.session_state.get("authed"):
        return True
    st.title("🔒 LCFT - Locked")
    st.caption("This local instance is protected by a passcode.")
    code = st.text_input("Passcode", type="password")
    if st.button("Unlock"):
        if settings.check_passcode(code):
            st.session_state.authed = True
            st.rerun()
        else:
            st.error("Incorrect passcode.")
    return False


# ============================================================================
# Screens
# ============================================================================

def screen_dashboard():
    page_header("Dashboard", "Your latest cash position and forecast health at a glance.", "📊")
    with conn_ctx() as conn:
        bal = db.query_one(
            conn,
            """SELECT balance_date, closing_balance FROM bank_balances
               WHERE verified=1 AND closing_balance IS NOT NULL
               ORDER BY balance_date DESC, id DESC LIMIT 1""",
        )
        n_txn = db.query_one(conn, "SELECT COUNT(*) c FROM bank_transactions")["c"]
        n_review = db.query_one(
            conn, "SELECT COUNT(*) c FROM bank_transactions WHERE needs_review=1 OR category_id IS NULL"
        )["c"]
        n_uploads = db.query_one(conn, "SELECT COUNT(*) c FROM uploads")["c"]
        run_id = latest_run_id(conn)

        # Friendly empty state with a 3-step getting-started checklist.
        if not n_uploads:
            st.markdown("#### 👋 Welcome to LCFT")
            st.write("Turn bank statements and aging reports into a weekly cashflow forecast — "
                     "all on your machine, no AI tokens, fully offline.")
            a, b, c = st.columns(3)
            with a.container(border=True):
                st.markdown("**1 · Upload** ⬆")
                st.caption("Add a bank statement and your debtor / creditor aging files.")
            with b.container(border=True):
                st.markdown("**2 · Review** 🏷")
                st.caption("Confirm any low-confidence categories in Mapping Review.")
            with c.container(border=True):
                st.markdown("**3 · Forecast** 📅")
                st.caption("Generate a Monday-to-Sunday forecast and export it.")
            st.info("Tip: sample files are in the **mock/** and **examples/** folders.")
            return

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Latest verified balance",
                  money(bal["closing_balance"]) if bal else "—",
                  help=f"as of {bal['balance_date']}" if bal else "Upload a bank statement")
        c2.metric("Bank transactions", n_txn)
        c3.metric("Rows needing review", n_review,
                  delta="action needed" if n_review else "all clear",
                  delta_color="inverse" if n_review else "normal")
        c4.metric("Files uploaded", n_uploads)

        if n_review:
            st.warning(f"⚠ {n_review} transaction(s) need categorization — open **Mapping Review**.")

        st.divider()
        if not run_id:
            st.info("No forecast yet. Open **Forecast Grid** to generate one.")
            return

        run = db.query_one(conn, "SELECT * FROM forecast_runs WHERE id=?", (run_id,))
        weeks = forecast.compute_weeks(conn, run_id)

        # Cash-health banner (color-coded).
        low = [w for w in weeks if w.closing < 0]
        h1, h2 = st.columns([3, 1])
        with h1:
            st.markdown(f"#### Latest forecast &nbsp; {badge('run #' + str(run_id), 'info')}",
                        unsafe_allow_html=True)
            st.caption(f"Scenario '{run['scenario']}' · {run['horizon_weeks']} weeks · "
                       f"opening {money(run['opening_balance'])} from {run['opening_source']}.")
        with h2:
            if low:
                st.markdown(badge("⚠ Cash shortfall", "bad"), unsafe_allow_html=True)
            else:
                st.markdown(badge("✓ Healthy", "ok"), unsafe_allow_html=True)

        if low:
            f = low[0]
            st.error(f"Closing balance goes negative in **week {f.week_index + 1}** "
                     f"(w/c {f.week_start}): {money(f.closing)}. Consider deferring payments "
                     f"or chasing receipts in earlier weeks.")
        else:
            st.success("Closing balance stays non-negative across the whole horizon. 🎉")

        if weeks:
            lowest = min(weeks, key=lambda w: w.closing)
            top_in = max(weeks, key=lambda w: w.inflows)
            top_out = max(weeks, key=lambda w: w.outflows)
            m1, m2, m3 = st.columns(3)
            m1.metric("Lowest closing week", f"W{lowest.week_index + 1}", money(lowest.closing))
            m2.metric("Largest receipts", f"W{top_in.week_index + 1}", money(top_in.inflows))
            m3.metric("Largest payments", f"W{top_out.week_index + 1}", money(top_out.outflows))

        st.markdown("##### Projected closing balance")
        st.area_chart(
            pd.DataFrame({"Closing balance": [w.closing for w in weeks]},
                         index=[f"W{w.week_index + 1}" for w in weeks]),
            color="#2563eb", width="stretch",
        )


def screen_upload():
    page_header("Upload & Parse",
                "Drop a file — it's parsed locally and stored only in your data folder.", "⬆")

    doc_type_label = st.selectbox(
        "Document type",
        ["Bank Statement", "Debtors' Age Analysis", "Creditors' Age Analysis"],
    )
    doc_type = {"Bank Statement": "bank",
                "Debtors' Age Analysis": "debtors",
                "Creditors' Age Analysis": "creditors"}[doc_type_label]

    uploaded = st.file_uploader("Drag & drop a file", type=["csv", "xlsx", "xls", "pdf"])
    if not uploaded:
        return

    # Stage the bytes inside the local data folder (never an external temp).
    staged = STAGING_DIR / uploaded.name
    staged.write_bytes(uploaded.getbuffer())

    try:
        with conn_ctx() as conn:
            digest = ingestion.file_hash(staged)
            dup = db.query_one(conn, "SELECT * FROM uploads WHERE file_hash=?", (digest,))
            if dup:
                st.warning(f"This exact file was already uploaded on {dup['uploaded_at']} "
                           f"(upload #{dup['id']}). Committing again will be blocked (REQ-31).")
            parsed = ingestion.ingest_file(conn, staged, doc_type)
        result = parsed["result"]
        st.subheader("Parse preview")
        st.dataframe(pd.DataFrame(result.rows).head(100), width="stretch")
        st.caption(f"Detected {len(result.rows)} row(s). "
                   f"Period: {result.period_start or '?'} → {result.period_end or '?'}. "
                   f"Status: **{result.status}**.")

        if result.issues:
            with st.expander(f"⚠ {len(result.issues)} validation message(s)", expanded=True):
                for msg in result.issues[:200]:
                    st.write("• " + msg)

        disabled = bool(dup) or not result.rows
        if st.button("✅ Commit to database", type="primary", disabled=disabled):
            with conn_ctx() as conn:
                upload_id = ingestion.save_upload(conn, staged, doc_type, result)
                msg = f"Saved upload #{upload_id} ({len(result.rows)} rows)."
                if doc_type == "bank":
                    counts = categorization.categorize_pending(
                        conn, settings.get("fuzzy_threshold"))
                    msg += f" Auto-categorized {counts['auto']}, {counts['review']} queued for review."
            st.success(msg)
            staged.unlink(missing_ok=True)
    except Exception as exc:  # surface a clear, non-technical message (REQ-49)
        st.error(f"Could not parse this file: {exc}")


def screen_mapping():
    page_header("Mapping Review",
                "Confirm categories for low-confidence rows. Saved choices become reusable rules.", "🏷")
    with conn_ctx() as conn:
        rows = db.query(
            conn,
            """SELECT id, txn_date, description, amount, match_source, match_conf
               FROM bank_transactions
               WHERE needs_review=1 OR category_id IS NULL
               ORDER BY txn_date LIMIT 300""",
        )
        cats = category_options(conn)
        cat_names = ["— choose —"] + list(cats.keys())

        if not rows:
            st.success("Nothing to review. All transactions are categorized. ✅")
            return

        df = pd.DataFrame([{
            "id": r["id"],
            "Date": r["txn_date"],
            "Description": r["description"],
            "Amount": r["amount"],
            "Confidence": round(r["match_conf"], 1) if r["match_conf"] is not None else None,
            "Category": "— choose —",
            "Save as rule": True,
        } for r in rows])

        edited = st.data_editor(
            df,
            hide_index=True,
            width="stretch",
            disabled=["id", "Date", "Description", "Amount", "Confidence"],
            column_config={
                "id": None,
                "Category": st.column_config.SelectboxColumn("Category", options=cat_names),
                "Save as rule": st.column_config.CheckboxColumn("Save as rule"),
            },
            key="mapping_editor",
        )

        if st.button("Apply confirmations", type="primary"):
            applied = 0
            for _, row in edited.iterrows():
                choice = row["Category"]
                if choice and choice != "— choose —" and choice in cats:
                    with conn_ctx() as c2:
                        categorization.confirm_mapping(
                            c2, int(row["id"]), cats[choice], bool(row["Save as rule"]))
                    applied += 1
            st.success(f"Confirmed {applied} mapping(s).")
            if applied:
                st.rerun()


def screen_assumptions():
    page_header("Assumptions",
                "Tune forecast defaults, aging windows, recurring items and supplier terms.", "⚙")
    s = settings.load()

    st.subheader("Forecast defaults (REQ-21, REQ-22)")
    c1, c2, c3 = st.columns(3)
    horizon = c1.selectbox("Default horizon (weeks)", [4, 8, 13, 26],
                           index=[4, 8, 13, 26].index(s.get("default_horizon", 13)))
    scenario = c2.selectbox("Default scenario", list(config.SCENARIOS),
                            index=list(config.SCENARIOS).index(s.get("default_scenario", "base")))
    recovery = c3.slider("90+ day recovery % (non-base)", 0, 100,
                         int(s.get("ninety_plus_recovery_pct", 0)),
                         help="Portion of 90+ debt assumed recoverable outside the base scenario.")

    st.subheader("Debtor aging bucket windows (days) — section 5.2")
    bdays = s.get("debtor_bucket_days", {})
    bdf = pd.DataFrame([
        {"Bucket": k, "Min days": int(bdays.get(k, config.DEBTOR_BUCKET_DAYS[k])[0]),
         "Max days": int(bdays.get(k, config.DEBTOR_BUCKET_DAYS[k])[1])}
        for k in config.DEBTOR_BUCKET_DAYS
    ])
    bedit = st.data_editor(bdf, hide_index=True, disabled=["Bucket"],
                           width="stretch", key="bucket_editor")

    if st.button("💾 Save assumptions", type="primary"):
        new_buckets = {row["Bucket"]: [int(row["Min days"]), int(row["Max days"])]
                       for _, row in bedit.iterrows()}
        settings.save({
            "default_horizon": int(horizon),
            "default_scenario": scenario,
            "ninety_plus_recovery_pct": int(recovery),
            "debtor_bucket_days": new_buckets,
        })
        st.success("Assumptions saved.")

    st.divider()
    st.subheader("Recurring items (REQ-20)")
    with conn_ctx() as conn:
        cats = category_options(conn)
        with st.form("add_recurring", clear_on_submit=True):
            st.write("Add a recurring inflow or outflow")
            a, b, c, d = st.columns(4)
            label = a.text_input("Label")
            line_type = b.selectbox("Type", ["outflow", "inflow"])
            amount = c.number_input("Amount", min_value=0.0, step=100.0)
            frequency = d.selectbox("Frequency", ["monthly", "fortnightly", "weekly"])
            e, f = st.columns(2)
            cat_name = e.selectbox("Category (optional)", ["—"] + list(cats.keys()))
            dom = f.number_input("Day of month (monthly)", min_value=1, max_value=28, value=1)
            if st.form_submit_button("Add recurring item") and label and amount > 0:
                with conn_ctx() as c2:
                    forecast.add_recurring(
                        c2, label, line_type, amount, frequency,
                        cats.get(cat_name) if cat_name != "—" else None,
                        day_of_month=int(dom))
                st.success(f"Added recurring {line_type}: {label}")
                st.rerun()

        items = forecast.list_recurring(conn)
        if items:
            st.dataframe(pd.DataFrame([{
                "id": r["id"], "Label": r["label"], "Type": r["line_type"],
                "Amount": r["amount"], "Frequency": r["frequency"],
                "Enabled": bool(r["enabled"]), "Source": r["source"],
            } for r in items]), hide_index=True, width="stretch")
            del_id = st.number_input("Delete recurring item id", min_value=0, step=1, value=0)
            if st.button("Delete") and del_id:
                with conn_ctx() as c2:
                    forecast.delete_recurring(c2, int(del_id))
                st.rerun()
        else:
            st.caption("No recurring items yet.")

    st.divider()
    st.subheader("Supplier terms & priority (REQ-18)")
    with conn_ctx() as conn:
        sup = db.query(
            conn,
            """SELECT id, supplier_name, bucket, amount, due_date, terms_days, priority_flag
               FROM creditors_age ORDER BY supplier_name LIMIT 300""",
        )
        if not sup:
            st.caption("Upload a Creditors' Age Analysis to configure supplier terms.")
        else:
            sdf = pd.DataFrame([{
                "id": r["id"], "Supplier": r["supplier_name"], "Bucket": r["bucket"],
                "Amount": r["amount"], "Due date": r["due_date"],
                "Terms (days)": r["terms_days"] or 0, "Priority": bool(r["priority_flag"]),
            } for r in sup])
            sedit = st.data_editor(
                sdf, hide_index=True, width="stretch",
                disabled=["id", "Supplier", "Bucket", "Amount", "Due date"],
                column_config={"id": None}, key="supplier_editor")
            if st.button("Save supplier terms"):
                with conn_ctx() as c2, db.tx(c2):
                    for _, row in sedit.iterrows():
                        c2.execute(
                            "UPDATE creditors_age SET terms_days=?, priority_flag=? WHERE id=?",
                            (int(row["Terms (days)"]) or None, 1 if row["Priority"] else 0,
                             int(row["id"])),
                        )
                st.success("Supplier terms updated.")


def screen_forecast():
    page_header("Forecast Grid",
                "Generate a weekly forecast, then edit any future cell — later weeks recalculate live.", "📅")
    s = settings.load()
    with conn_ctx() as conn:
        opening_guess, src = forecast.resolve_opening_balance(conn)

    st.subheader("Generate a new forecast run")
    c1, c2, c3, c4 = st.columns(4)
    horizon = c1.selectbox("Horizon (weeks)", [4, 8, 13, 26],
                           index=[4, 8, 13, 26].index(s.get("default_horizon", 13)))
    scenario = c2.selectbox("Scenario", list(config.SCENARIOS),
                            index=list(config.SCENARIOS).index(s.get("default_scenario", "base")))
    use_manual = c3.checkbox("Manual opening balance")
    opening = c4.number_input("Opening balance", value=float(opening_guess),
                              disabled=not use_manual,
                              help=f"Auto: {money(opening_guess)} from {src}")

    if st.button("▶ Generate forecast", type="primary"):
        with conn_ctx() as conn:
            run_id = forecast.generate_forecast(
                conn, horizon=int(horizon), scenario=scenario,
                opening_balance=float(opening) if use_manual else None)
        st.session_state.run_id = run_id
        st.success(f"Generated forecast run #{run_id}.")

    with conn_ctx() as conn:
        run_id = st.session_state.get("run_id") or latest_run_id(conn)
        if not run_id:
            st.info("No forecast runs yet. Generate one above.")
            return

        runs = db.query(conn, "SELECT id, run_date, scenario, horizon_weeks FROM forecast_runs ORDER BY id DESC")
        labels = {f"#{r['id']} · {r['scenario']} · {r['horizon_weeks']}w · {r['run_date']}": r["id"]
                  for r in runs}
        chosen = st.selectbox("View run", list(labels.keys()),
                              index=list(labels.values()).index(run_id) if run_id in labels.values() else 0)
        run_id = labels[chosen]
        st.session_state.run_id = run_id

        weeks = forecast.compute_weeks(conn, run_id)
        wdf = pd.DataFrame([{
            "Week": w.week_index + 1, "Starting": w.week_start, "Ending": w.week_end,
            "Opening": round(w.opening, 2), "Inflows": round(w.inflows, 2),
            "Outflows": round(w.outflows, 2), "Net": round(w.net, 2),
            "Closing": round(w.closing, 2),
        } for w in weeks])
        st.subheader("Weekly cash position (calculated in code — REQ-16)")
        st.dataframe(
            wdf.style.map(lambda v: "color: #c0392b" if isinstance(v, (int, float)) and v < 0 else "",
                          subset=["Closing", "Net"]),
            hide_index=True, width="stretch",
        )

        st.subheader("Editable forecast lines (overrides preserve generated values — REQ-26/28)")
        lines = db.query(conn, "SELECT * FROM forecast_lines WHERE run_id=? ORDER BY week_index, line_type", (run_id,))
        ov = {r["forecast_line_id"]: r["adjusted_amount"] for r in db.query(
            conn, "SELECT forecast_line_id, adjusted_amount FROM forecast_overrides WHERE run_id=? ORDER BY action_time", (run_id,))}
        if not lines:
            st.caption("This run has no inflow/outflow lines (no aging or recurring data fed it).")
            return
        ldf = pd.DataFrame([{
            "id": ln["id"], "Week": ln["week_index"] + 1, "Type": ln["line_type"],
            "Label": ln["label"], "Source": ln["source"],
            "Generated": round(ln["generated_amount"], 2),
            "Adjusted": round(ov.get(ln["id"], ln["generated_amount"]), 2),
        } for ln in lines])
        ledit = st.data_editor(
            ldf, hide_index=True, width="stretch",
            disabled=["id", "Week", "Type", "Label", "Source", "Generated"],
            column_config={"id": None}, key=f"lines_editor_{run_id}")
        note = st.text_input("Override note (optional)", key=f"ov_note_{run_id}")
        if st.button("Apply overrides", type="primary"):
            applied = 0
            for _, row in ledit.iterrows():
                cur = ov.get(int(row["id"]), float(row["Generated"]))
                if abs(float(row["Adjusted"]) - cur) > 1e-9:
                    with conn_ctx() as c2:
                        forecast.apply_override(c2, int(row["id"]), float(row["Adjusted"]), note)
                    applied += 1
            st.success(f"Applied {applied} override(s); later weeks recalculated.")
            if applied:
                st.rerun()


def screen_basis():
    page_header("Basis Panel",
                "A plain-language, rule-based explanation of how the forecast was built. No AI.", "🧾")
    with conn_ctx() as conn:
        run_id = st.session_state.get("run_id") or latest_run_id(conn)
        if not run_id:
            st.info("Generate a forecast first.")
            return
        for note in forecast.basis_notes(conn, run_id):
            st.write("• " + note)

        st.divider()
        st.subheader("Forecast line sources")
        lines = db.query(
            conn,
            """SELECT week_index, line_type, label, source, generated_amount, basis
               FROM forecast_lines WHERE run_id=? ORDER BY week_index, line_type""",
            (run_id,),
        )
        if lines:
            st.dataframe(pd.DataFrame([{
                "Week": l["week_index"] + 1, "Type": l["line_type"], "Label": l["label"],
                "Source": l["source"], "Amount": round(l["generated_amount"], 2),
                "Basis": l["basis"],
            } for l in lines]), hide_index=True, width="stretch")


def screen_exports():
    page_header("Exports", "Save your forecast, basis notes and overrides to CSV or Excel.", "💾")
    st.warning("⚠ Exported files contain sensitive financial data. Store them securely (REQ-44).")
    with conn_ctx() as conn:
        run_id = st.session_state.get("run_id") or latest_run_id(conn)
        if not run_id:
            st.info("Generate a forecast first.")
            return
        st.caption(f"Exporting forecast run #{run_id} to your local exports folder.")
        c1, c2 = st.columns(2)
        if c1.button("⬇ Export CSV"):
            with conn_ctx() as c2c:
                path = exporting.export_csv(c2c, run_id)
            st.success(f"Saved {path}")
            st.download_button("Download CSV", Path(path).read_bytes(), file_name=Path(path).name)
        if c2.button("⬇ Export Excel (.xlsx)"):
            with conn_ctx() as c2c:
                path = exporting.export_excel(c2c, run_id)
            st.success(f"Saved {path}")
            st.download_button("Download Excel", Path(path).read_bytes(), file_name=Path(path).name)


def screen_settings():
    page_header("Settings", "Data folders, matching, local passcode, and backup / restore.", "🔧")
    s = settings.load()

    st.subheader("Local data folders (REQ-40)")
    st.code(f"Uploads : {config.UPLOAD_DIR}\nExports : {config.EXPORT_DIR}\n"
            f"Backups : {config.BACKUP_DIR}\nDatabase: {config.DB_PATH}")

    st.subheader("Matching & server")
    c1, c2, c3 = st.columns(3)
    threshold = c1.slider("Fuzzy match threshold", 50, 100, int(s.get("fuzzy_threshold", 85)),
                          help="Auto-accept a fuzzy match at/above this score (REQ-9).")
    host = c2.text_input("App host", s.get("app_host", "127.0.0.1"),
                         help="Keep 127.0.0.1 to stay loopback-only (REQ-41).")
    port = c3.number_input("App port", min_value=1024, max_value=65535,
                           value=int(s.get("app_port", 8501)))
    if st.button("💾 Save settings", type="primary"):
        settings.save({"fuzzy_threshold": int(threshold), "app_host": host, "app_port": int(port)})
        st.success("Settings saved. Host/port apply next launch.")
        if host != "127.0.0.1":
            st.warning("You changed host away from 127.0.0.1 — the app may be reachable on your network.")

    st.subheader("Local passcode (REQ-42)")
    pc = st.text_input("Set / change passcode (leave blank to clear)", type="password")
    cc1, cc2 = st.columns(2)
    if cc1.button("Update passcode"):
        settings.set_passcode(pc or None)
        st.success("Passcode updated." if pc else "Passcode cleared.")
    cc2.caption("Status: " + ("🔒 set" if settings.has_passcode() else "unset"))

    st.divider()
    st.subheader("Backup & Restore (REQ-33, REQ-34)")
    b1, b2 = st.columns(2)
    if b1.button("📦 Create backup now"):
        dest = exporting.backup()
        with conn_ctx() as conn:
            audit.log(conn, "backup", None, None, f"backup -> {dest.name}")
        st.success(f"Backup created: {dest}")
    backups = sorted([p.name for p in config.BACKUP_DIR.glob("backup_*")], reverse=True)
    pick = b2.selectbox("Restore from backup", ["—"] + backups)
    confirm = st.checkbox("I understand restoring replaces active data.")
    if st.button("♻ Restore selected", disabled=(pick == "—" or not confirm)):
        exporting.restore(config.BACKUP_DIR / pick)
        st.success(f"Restored from {pick}. Reload the app.")


def screen_audit():
    page_header("Audit Log",
                "Every upload, rule change, forecast, override, export, backup and restore — logged locally.", "📜")
    with conn_ctx() as conn:
        rows = audit.recent(conn, 500)
    if rows:
        st.dataframe(pd.DataFrame([{
            "Time": r["event_time"], "Action": r["action"], "Entity": r["entity"],
            "Entity id": r["entity_id"], "Detail": r["detail"],
        } for r in rows]), hide_index=True, width="stretch")
    else:
        st.caption("No events logged yet.")


# ============================================================================
# Router
# ============================================================================

SCREENS = {
    "📊 Dashboard": screen_dashboard,
    "⬆ Upload & Parse": screen_upload,
    "🏷 Mapping Review": screen_mapping,
    "⚙ Assumptions": screen_assumptions,
    "📅 Forecast Grid": screen_forecast,
    "🧾 Basis Panel": screen_basis,
    "💾 Exports": screen_exports,
    "🔧 Settings": screen_settings,
    "📜 Audit Log": screen_audit,
}


def main():
    inject_theme()
    if not passcode_gate():
        return
    st.sidebar.markdown(
        '<div class="lcft-brand"><div class="lcft-brand-logo">💧</div>'
        '<div><div class="lcft-brand-name">LCFT</div>'
        '<div class="lcft-brand-tag">Local Cashflow Forecast</div></div></div>',
        unsafe_allow_html=True,
    )
    st.sidebar.write("")
    choice = st.sidebar.radio("Navigate", list(SCREENS.keys()), label_visibility="collapsed")
    st.sidebar.divider()
    st.sidebar.markdown(
        '<div class="lcft-privacy">🔒 100% local · no AI tokens · offline-capable<br>'
        'All data stays in your local /data folder.</div>',
        unsafe_allow_html=True,
    )
    SCREENS[choice]()


main()
