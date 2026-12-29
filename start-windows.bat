@echo off
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel% equ 0 (
  py -3 print_helper.py
) else (
  python print_helper.py
)
if errorlevel 1 pause
