@echo off
rem Keeps the bot running; restarts it 10 seconds after it exits. Log: bot.log (docs/home-setup.md)
cd /d "%~dp0"
set PYTHONUTF8=1
:loop
".venv\Scripts\python.exe" bot.py >> bot.log 2>&1
ping -n 11 127.0.0.1 >nul
goto loop
