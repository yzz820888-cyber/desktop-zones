@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ================================================
echo   分区桌面 Desktop Zones - 安装依赖
echo ================================================
echo.

rem ---- 查找 Python 3.11+ ----
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [!] 未找到 Python。请安装 Python 3.11 或更新版本，安装时勾选 "Add python.exe to PATH"。
  echo     下载地址：https://www.python.org/downloads/
  if "%~1"=="" pause
  exit /b 1
)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [!] 需要 Python 3.11 或更新版本，当前版本：
  %PY% --version
  if "%~1"=="" pause
  exit /b 1
)

if not exist "requirements.txt" (
  echo [!] 找不到 requirements.txt。请确认 setup.bat 位于项目根目录。
  if "%~1"=="" pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 创建虚拟环境 .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [!] 虚拟环境创建失败。
    if "%~1"=="" pause
    exit /b 1
  )
) else (
  echo [1/3] 已存在 .venv，跳过创建。
)

echo [2/3] 从 requirements.txt 安装依赖（PyPI 官方 HTTPS 源）...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --index-url https://pypi.org/simple -r requirements.txt
if errorlevel 1 (
  echo [!] 依赖安装失败。请检查网络后重试；如果 .venv 来自旧环境，删除 .venv 文件夹后重新运行本脚本。
  if "%~1"=="" pause
  exit /b 1
)

echo [3/3] 验证导入 ...
".venv\Scripts\python.exe" -c "import PySide6, PIL, numpy; from PySide6 import QtCore; print('PySide6', QtCore.qVersion(), '| Pillow', PIL.__version__, '| numpy', numpy.__version__)"
if errorlevel 1 (
  echo [!] 导入验证失败。请删除 .venv 文件夹后重新运行本脚本。
  if "%~1"=="" pause
  exit /b 1
)

echo.
echo 安装完成。下一步：双击 自检.bat，再双击 启动分区桌面.bat。
echo.
if "%~1"=="" pause
exit /b 0
