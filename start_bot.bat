@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"
title TG Autopost Bot

if not exist ".venv\Scripts\activate.bat" (
    echo [ERROR] Virtual environment not found: .venv\Scripts\activate.bat
    echo Install project dependencies before starting the bot.
    pause
    exit /b 1
)

if not exist "bot.py" (
    echo [ERROR] bot.py not found next to this bat file.
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1

echo Starting bot...
echo To stop it, press Ctrl+C and confirm with Y.
echo.

python bot.py

echo.
echo Bot stopped or exited with an error.
pause
