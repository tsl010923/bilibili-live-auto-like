@echo off
rem Register a daily Windows scheduled task for bili_live_like.py
cd /d "%~dp0"
echo Register daily like task. Default time: 09:30
echo Change time: install_task.bat -Time 20:30
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_task.ps1" %*
echo.
pause
