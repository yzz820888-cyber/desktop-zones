@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo [!] 找不到虚拟环境 .venv，请先运行 setup.bat
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "main.py"
exit /b 0
