@echo off
rem Remove the "downloaded from the internet" mark so SmartScreen stops blocking.
rem Right-click this file -> Run as administrator is NOT needed.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem -LiteralPath '%~dp0' -Recurse -File -ErrorAction SilentlyContinue | Unblock-File"
echo Done. Now start BiliLiveLike.exe again.
pause
