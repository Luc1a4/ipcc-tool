@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: installing dependencies...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" -Yes
  if errorlevel 1 ( pause & exit /b 1 )
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0ipcc_gui.py"
