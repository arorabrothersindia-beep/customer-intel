@echo off
rem Start Culet: every service it needs, then the sign-in page. Safe to run again.
title Starting Culet
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 (
  echo.
  echo Culet did not start. Read the message above, fix it, then run start.bat again.
)
echo.
pause
