@echo off
REM ===========================================================================
REM  ONE-TIME SETUP for MtnBot. Double-click this once on a new machine.
REM  Creates the venv, installs dependencies, and makes a .env to edit.
REM  After this, just double-click run_web.bat to start the app.
REM ===========================================================================
setlocal
cd /d "%~dp0"

echo.
echo ============================================================
echo   MtnBot - one-time setup
echo ============================================================
echo.

REM 1) Create the virtual environment (isolated from other apps on the server).
if exist ".venv\Scripts\python.exe" (
    echo [1/3] venv already exists - skipping.
) else (
    echo [1/3] Creating virtual environment .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo.
        echo  ERROR: could not create the venv. Is Python installed and on PATH?
        echo  Install Python 3.12+ ^(tick "Add Python to PATH"^) and run this again.
        pause
        exit /b 1
    )
)

REM 2) Install dependencies into the venv.
echo [2/3] Installing dependencies ^(this can take a few minutes^) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo  ERROR: pip install failed. Check your internet connection and retry.
    pause
    exit /b 1
)

REM 3) Make a .env to fill in (only if it doesn't exist yet).
if exist ".env" (
    echo [3/3] .env already exists - leaving it as is.
) else (
    echo [3/3] Creating .env from the template ...
    copy ".env.example" ".env" >nul
)

echo.
echo ============================================================
echo   DONE. Next steps:
echo   1) Edit  .env       (passwords, MTNBOT_LOCAL_API_KEY, SQL password)
echo   2) Edit  config.json (sources.provider = mssql, server, etc.)
echo   3) Double-click  run_sync.bat   (first data sync)
echo   4) Double-click  run_web.bat    (start the app)
echo ============================================================
echo.
pause
endlocal
