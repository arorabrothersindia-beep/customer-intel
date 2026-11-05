@echo off
rem Stop Culet: the web app, the research worker and its Docker services.
title Stopping Culet
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop.ps1" %*
echo.
pause
