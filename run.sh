#!/usr/bin/env bash
# LCFT - Local Cashflow Forecast Tool (macOS/Linux launcher, REQ-35/39)
# Creates a local virtual environment, installs local-only dependencies,
# and starts the Streamlit app bound to loopback (REQ-41). No AI tokens.
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
    echo "Creating local virtual environment..."
    python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "Installing local dependencies (first run only)..."
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt

# Default loopback host/port; the Settings screen can change these.
LCFT_HOST="${LCFT_HOST:-127.0.0.1}"
LCFT_PORT="${LCFT_PORT:-8501}"

echo "Starting LCFT at http://${LCFT_HOST}:${LCFT_PORT}"
exec python -m streamlit run app.py \
    --server.address "${LCFT_HOST}" \
    --server.port "${LCFT_PORT}" \
    --browser.gatherUsageStats false
