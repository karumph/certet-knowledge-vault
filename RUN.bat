@echo off
title Knowledge Vault
cd /d "%~dp0"
echo.
echo  Starting Knowledge Vault...
echo  The page opens at http://127.0.0.1:8765/
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\service.ps1" -Action start
if errorlevel 1 (
  echo.
  echo  The vault did not start. Read the message above, or run REPAIR.bat.
  pause
)
