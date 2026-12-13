@echo off
setlocal
cd /d "%~dp0"
title FAISAL SP - bot

where python >nul 2>&1
if errorlevel 1 (
    echo [!] Python is not installed or not on PATH.
    echo     Install it from python.org and tick "Add python.exe to PATH".
    pause
    exit /b 1
)

echo [*] installing requirements...
python -m pip install --quiet --disable-pip-version-check -r requirements.txt

:loop
echo.
echo [*] running bot...  (close this window to stop)
python bot.py
if errorlevel 1 (
    echo.
    echo [!] The bot stopped because of a settings problem - see the message above.
    echo     Fix bot_config.json, then run this file again.
    pause
    exit /b 1
)
echo.
echo [!] bot exited. restarting in 5 seconds...  (Ctrl+C to quit)
timeout /t 5 /nobreak >nul
goto loop
