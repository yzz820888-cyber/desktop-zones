"""M2 客观验证：不依赖肉眼，用像素统计检查面板是否真的画出来了。

检查项：
1. 面板区域不透明度覆盖（四角透明、中心实心）
2. 面板与背景的亮度差（说明玻璃层存在）
3. 面板内部方差（说明图标和文字画上去了）
4. 面板下方是否有更暗的投影带
5. 点击穿透开关是否真的改到 WS_EX_TRANSPARENT，且 WindowFromPoint 语义正确
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import ctypes
import sys
from ctypes import wintypes

sys.path.insert(0, ".")

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

from zones.config import Config
from zones.panel import ZoneWindow
from zones.app import Gate

user32 = ctypes.WinDLL("user32", use_last_error=True)
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20


class Opts:
    theme = "auto"
    show_titles = True
    open_on = "double"


def stats(img, rect):
    """返回 (平均亮度, 亮度标准差)。"""
    total = 0.0
    sq = 0.0
    n = 0
    for y in range(rect.y(), rect.y() + rect.height(), 3):
        for x in range(rect.x(), rect.x() + rect.width(), 3):
            c = img.pixelColor(x, y)
            lum = 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
            total += lum
            sq += lum * lum
            n += 1
    if not n:
        return 0.0, 0.0
    mean = total / n
    var = max(0.0, sq / n - mean * mean)
    return mean, var ** 0.5


def main() -> int:
    cfg = Config.load()
    zone = cfg.zones[0]
    win = ZoneWindow(zone, Opts())
    win.show_zone()

    # 等动画稳定（弹簧 response 0.34s）
    for _ in range(60):
        app.processEvents()
        win._tick()
        if win.spring.value > 0.999 and not win._timer.isActive():
            break
        import time
        time.sleep(0.016)
    app.processEvents()
    print(f"spring settled at {win.spring.value:.3f}, visible={win.isVisible()}")

    screen = QGuiApplication.primaryScreen()
    shot = screen.grabWindow(0).toImage()

    panel = win._panel_rect
    inner = panel.adjusted(20, 20, -20, -20)
    outside = panel.adjusted(0, 0, 0, 0)
    # 面板外侧 6px 一圈（投影带）
    # 取样区域必须避开面板本身
    right = type(panel)(panel.right() + 80, panel.top() + 40, 240, 200)
    below = type(panel)(panel.x() + 20, panel.bottom() + 6, panel.width() - 40, 8)

    m_in, sd_in = stats(shot, inner)
    m_out, sd_out = stats(shot, right)
    m_below, _ = stats(shot, below)
    print(f"panel inner mean={m_in:.1f} sd={sd_in:.1f}")
    print(f"screen far  mean={m_out:.1f} sd={sd_out:.1f}  (取样于面板右侧，避免重叠)")
    print(f"shadow band mean={m_below:.1f} (应低于 far)")

    # 角落像素：应该是背景而不是玻璃（alpha 圆角）
    corner = shot.pixelColor(panel.x() + 1, panel.y() + 1)
    center = shot.pixelColor(panel.center().x(), panel.y() + 26)
    print("corner px:", corner.red(), corner.green(), corner.blue())
    print("top-center px:", center.red(), center.green(), center.blue())

    # 点击穿透
    win.set_click_through(True)
    app.processEvents()
    style = user32.GetWindowLongW(int(win.winId()), GWL_EXSTYLE)
    hwnd_pt = user32.WindowFromPoint(wintypes.POINT(panel.center().x(), panel.center().y()))
    print("through=True  WS_EX_TRANSPARENT:", bool(style & WS_EX_TRANSPARENT),
          "| WindowFromPoint returns own window:", hwnd_pt == int(win.winId()),
          "| class:", Gate.root_class(hwnd_pt))

    win.set_click_through(False)
    app.processEvents()
    style = user32.GetWindowLongW(int(win.winId()), GWL_EXSTYLE)
    hwnd_pt = user32.WindowFromPoint(wintypes.POINT(panel.center().x(), panel.center().y()))
    print("through=False WS_EX_TRANSPARENT:", bool(style & WS_EX_TRANSPARENT),
          "| WindowFromPoint returns own window:", hwnd_pt == int(win.winId()),
          "| class:", Gate.root_class(hwnd_pt))

    # 动画：收起并确认窗口真的 hide()
    win.hide_zone()
    for _ in range(120):
        app.processEvents()
        win._tick()
        import time
        time.sleep(0.005)
        if not win.isVisible():
            break
    print("after hide: visible=", win.isVisible(), f"spring={win.spring.value:.3f}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
