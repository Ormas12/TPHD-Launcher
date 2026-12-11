@echo off
rem TPHD-Launcher entry point: bootstraps the portable runtime, then opens the UI.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Launch-TPHD.ps1" %*
if errorlevel 1 (
  echo.
  echo TPHD Launcher exited with an error - see the messages above.
  pause
)
