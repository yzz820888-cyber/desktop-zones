"""开机自启：只在 HKCU 的 Run 键里写一个值，不动任何系统设置。

选择 Run 键而不是"启动"文件夹快捷方式，理由：
- 纯注册表读写，不需要 COM/Shell 链接创建；
- 卸载时删一个值就干净；
- 用户可以在任务管理器"启动"页看到并禁用，符合系统习惯。

注意：本模块只写 HKCU，不需要管理员权限；如果被策略拒绝，返回 False
由调用方提示用户手动处理，绝不静默失败。
"""

from __future__ import annotations

import sys
import winreg
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "DesktopZones"


def command() -> str:
    """开机要执行的命令行。

    源码跑（`启动分区桌面.bat`）：优先用同目录的 pythonw.exe，避免每次开机弹黑框，
    再把 main.py 作为参数传进去。
    """
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    if pyw.exists():
        exe = pyw
    return f'"{exe}" "{APP_DIR / "main.py"}"'


def is_enabled(key_path: str = RUN_KEY, name: str = VALUE_NAME) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            value, _kind = winreg.QueryValueEx(k, name)
            return bool(value)
    except OSError:
        return False


def set_enabled(on: bool, key_path: str = RUN_KEY, name: str = VALUE_NAME) -> bool:
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            if on:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, command())
            else:
                try:
                    winreg.DeleteValue(k, name)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def current_command(key_path: str = RUN_KEY, name: str = VALUE_NAME) -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            value, _kind = winreg.QueryValueEx(k, name)
            return str(value)
    except OSError:
        return ""
