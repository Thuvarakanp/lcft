@echo off
REM LCFT - Local Cashflow Forecast Tool (Windows launcher, REQ-35/39)
REM Creates a local virtual environment, installs local-only dependencies,
REM and starts the Streamlit app bound to loopback (REQ-41). No AI tokens.

setlocal
cd /d "%~dp0"

if not exist ".venv" (
    echo Creating local virtual environment...
    python -m venv .venv
)

call ".venv\Scripts\activate.bat"

echo Installing local dependencies (first run only)...
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt

REM Default loopback host/port; the Settings screen can change these.
set LCFT_HOST=127.0.0.1
set LCFT_PORT=8501

echo Starting LCFT at http://%LCFT_HOST%:%LCFT_PORT%
python -m streamlit run app.py --server.address %LCFT_HOST% --server.port %LCFT_PORT% --browser.gatherUsageStats false

endlocal
