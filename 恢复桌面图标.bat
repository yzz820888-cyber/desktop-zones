@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Missing .venv - run setup.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" restore_icons.py
pause
