"""分区桌面入口。

用法：
    .venv\\Scripts\\python.exe main.py            # 正常启动（会自动隐藏真实图标）
    .venv\\Scripts\\python.exe main.py --no-hide  # 不碰真实图标，只显示浮层（安全预览）
    .venv\\Scripts\\python.exe main.py --dry      # 只打印将要做什么，不启动
    .venv\\Scripts\\python.exe main.py --version  # 只打印版本号，不启动
"""

from __future__ import annotations

import ctypes
import os
import sys
import traceback

# 高 DPI：交给 Qt 自己设置（默认即 Per-Monitor V2），手动设会与 Qt 冲突。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox


def main() -> int:
    args = set(sys.argv[1:])
    dry = "--dry" in args
    no_hide = "--no-hide" in args

    from zones.version import APP_VERSION

    if "--version" in args:
        print(APP_VERSION)
        return 0

    if sys.platform != "win32":
        print("仅支持 Windows")
        return 2

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("分区桌面")
    from zones.config import APP_ICON_ICO
    _icon = QIcon(str(APP_ICON_ICO))
    if not _icon.isNull():
        app.setWindowIcon(_icon)

    if dry:
        from zones.config import Config
        from zones import win32
        cfg = Config.load()
        print("zones:")
        for z in cfg.zones:
            print(f"  {z.id:10s} {z.anchor:14s} source={z.source} kind={z.kind}")
        print("desktop items:", len(win32.list_desktop_items()))
        print("icons currently hidden:", win32.desktop_icons_hidden())
        return 0

    from zones.app import ZonesApp, acquire_single_instance

    if not acquire_single_instance():
        QMessageBox.information(None, "分区桌面", "已经有一个实例在运行了。\n请从托盘图标操作。")
        return 0

    def excepthook(exc_type, exc, tb):
        from zones.app import log
        log("UNCAUGHT:\n" + "".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = excepthook

    zones = ZonesApp(app, hide_icons=not no_hide)
    code = app.exec()
    zones.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
