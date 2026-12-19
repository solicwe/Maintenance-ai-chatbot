@echo off
REM ===========================================================================
REM  Start the MtnBot web app (Maintenance AI). Just double-click this.
REM  - Shows the live log right here in this window (like: python run_web.py).
REM  - First run on a new machine auto-creates the venv + installs deps.
REM  - For an always-on background service, point NSSM at:
REM        .venv\Scripts\python.exe   (argument: run_web.py)   - see DEPLOY.md
REM ===========================================================================
setlocal
cd /d "%~dp0"

REM First time here? Bootstrap the venv + dependencies automatically.
if not exist ".venv\Scripts\python.exe" (
    echo First run - setting up the environment, please wait...
    python -m venv .venv
    if errorlevel 1 (
        echo ERROR: Python not found. Install Python 3.12+ ^(Add to PATH^) and retry.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

echo.
echo ============================================================
echo   Starting Maintenance AI ...
echo   Open in a browser:   http://localhost:8777/
echo   (from another PC:    http://THIS-PC-IP:8777/ )
echo   Press CTRL+C in this window to stop.
echo ============================================================
echo.

".venv\Scripts\python.exe" run_web.py

echo.
echo Server stopped.
pause
endlocal
