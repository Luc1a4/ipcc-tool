@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" -Yes
  if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" "%~dp0ipcc_cli.py" %*
exit /b %errorlevel%
