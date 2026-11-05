@echo off
rem Run one like pass right now.
cd /d "%~dp0"
if not exist config.json (
    echo [ERROR] config.json not found.
    echo Copy config.example.json to config.json, fill in your cookie and room ids.
    echo.
    pause
    exit /b 1
)
python bili_live_like.py --once
echo.
echo Log file: bili_like.log
pause
