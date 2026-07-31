@echo off
REM ===========================================================================
REM  Pull data from SQL into local files (READ-ONLY - SELECT only, never writes).
REM  Double-click to run once and see the result here.
REM  For the DAILY automatic job, schedule the venv python directly so it can log
REM  without a "press any key" prompt (see DEPLOY.md):
REM    .venv\Scripts\python.exe  sync_sources.py   >> logs\sync.log  2>&1
REM ===========================================================================
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Setting up the environment first, please wait...
    python -m venv .venv
    if errorlevel 1 (
        echo ERROR: Python not found. Install Python 3.12+ ^(Add to PATH^) and retry.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

echo Pulling data from SQL (read-only)...
echo.
".venv\Scripts\python.exe" sync_sources.py

echo.
echo (this window closes in 15s)
timeout /t 15 >nul 2>&1
endlocal
