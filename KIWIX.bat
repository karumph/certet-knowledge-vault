@echo off
set "VAULT=E:\KnowledgeVault"
set "EXE="
for /f "delims=" %%F in ('dir /b /s "%VAULT%\dependencies\kiwix-desktop\*kiwix-desktop.exe" 2^>nul') do set "EXE=%%F"
if not defined EXE (
  echo Kiwix Desktop is not extracted yet.
  pause
  exit /b 1
)
start "" "%EXE%"
