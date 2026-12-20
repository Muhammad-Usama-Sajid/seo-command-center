@echo off
title SEO Command Center - install on this PC
echo Installing SEO Command Center. The first time this takes about 5 to 10 minutes.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1"
if errorlevel 1 (
  echo.
  echo Something went wrong: see the message above. Fix it, then double-click this file again.
)
echo.
pause
