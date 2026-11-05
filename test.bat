@echo off
rem Check cookie / room config. Does NOT send any like request.
cd /d "%~dp0"
if not exist config.json (
    echo [ERROR] config.json not found.
    echo Copy config.example.json to config.json, fill in your cookie and room ids.
    echo.
    pause
    exit /b 1
)
python bili_live_like.py --check
echo.
pause
