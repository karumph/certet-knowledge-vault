@echo off
cd /d "%~dp0"
set "VAULT=E:\KnowledgeVault"
if exist "%~dp0config.json" set "ROOT=%~dp0"
if not exist "%VAULT%\app\.venv\Scripts\python.exe" set "VAULT=%~dp0"
if exist "%VAULT%\logs\acquire.pause" del "%VAULT%\logs\acquire.pause"
echo Resuming downloads. Completed files are skipped.
"%VAULT%\app\.venv\Scripts\python.exe" "%VAULT%\scripts\continue_setup.py"
if errorlevel 1 pause
