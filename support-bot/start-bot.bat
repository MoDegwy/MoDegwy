@echo off
REM Double-click this file to install, set up and start the support bot.
chcp 65001 >nul
cd /d "%~dp0"
title Support Bot

where python >nul 2>nul
if errorlevel 1 (
  echo [!] Python is not installed.
  echo     Install it from https://www.python.org/downloads/
  echo     and tick "Add python.exe to PATH" during installation.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/4] Preparing - first time only...
  python -m venv .venv
  if errorlevel 1 goto fail
)
set "PY=.venv\Scripts\python.exe"

if not exist ".venv\installed.flag" (
  echo [2/4] Installing components - first time only, a few minutes...
  "%PY%" -m pip install --upgrade pip
  "%PY%" -m pip install -e .
  if errorlevel 1 goto fail
  echo ok> ".venv\installed.flag"
)

echo [3/4] Checking settings...
"%PY%" -m app.setup_wizard %*
if errorlevel 1 goto fail

echo [4/4] Reading the council documents (only new files)...
"%PY%" -m app.kb.ingest
if errorlevel 1 echo [!] Some documents could not be read. The bot will still start.

echo.
echo ============================================================
echo   The bot is RUNNING. Keep this window open.
echo   Closing this window stops the bot.
echo ============================================================
echo.
"%PY%" -m app.main
echo.
echo The bot stopped.
pause
exit /b 0

:fail
echo.
echo [!] Something went wrong. Take a screenshot of this window
echo     (make sure the token is not visible) and send it.
pause
exit /b 1
