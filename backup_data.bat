@echo off
REM backup_data.bat — Task Scheduler entry point for the daily data backup.
REM Runs backup_data.ps1 from this folder. Schedule it once a day (see DEPLOY.md).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0backup_data.ps1"
