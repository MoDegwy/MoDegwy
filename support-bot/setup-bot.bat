@echo off
REM Redo the setup: bot token and the two Telegram groups.
cd /d "%~dp0"
call "%~dp0start-bot.bat" --force
