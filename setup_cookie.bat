@echo off
rem Paste your bilibili cookie once. It is saved into config.json (locally only).
cd /d "%~dp0"
python setup_cookie.py
echo.
pause
