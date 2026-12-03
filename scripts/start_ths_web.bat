@echo off
cd /d "%~dp0.."
py -3 --version >nul 2>nul
if %errorlevel%==0 (
  py -3 scripts\ths_web.py
) else (
  python scripts\ths_web.py
)
if errorlevel 1 pause
