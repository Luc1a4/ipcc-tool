@echo off
setlocal DisableDelayedExpansion
rem IPCC TOOL - Install First (Python venv, pymobiledevice3, ipccx helper, Apple driver check, desktop shortcut)
cd /d "%~dp0" || exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" -Yes %*
if errorlevel 1 (
  echo.
  echo [X] Install failed. See messages above.
  pause
  exit /b 1
)
exit /b 0
