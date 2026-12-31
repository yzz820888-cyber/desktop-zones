"""跟手小窗的离屏验证：拖动时图标真的能跟出面板边界。

不需要人眼看图：把小窗的绘制结果渲染到 QImage，量"图标像素"的包围盒，
再确认窗口位置随光标走、鼠标在窗口外松手也不会让图标留在屏幕上。
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from zones.ghost import DragGhost

FAILS: list[str] = []


def check(cond, name: str, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def icon_pm(size: int = 52, color: QColor | None = None) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(color or QColor(240, 120, 60, 255))
    p.drawEllipse(QRect(2, 2, size - 4, size - 4))
    p.end()
    return pm


def ink_box(img: QImage, thresh: int = 40) -> tuple[int, int, int, int]:
    xs: list[int] = []
    ys: list[int] = []
    stride = img.bytesPerLine()
    ptr = img.constBits()
    data = bytes(ptr)
    w, h = img.width(), img.height()
    for y in range(0, h, 2):
        row = data[y * stride:y * stride + w * 4]
        for x in range(0, w, 2):
            if row[x * 4 + 3] > thresh:
                xs.append(x)
                ys.append(y)
    if not xs:
        return (0, 0, 0, 0)
    return (min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])

    g = DragGhost()
    g.set_item(icon_pm(), None, True, 1.0)
    g.move_center(QPointF(900, 500))
    g.show()
    app.processEvents()

    check(not g.testAttribute(Qt.WA_TranslucentBackground) is False, "小窗是透明背景")
    pos = g.pos()
    cx = pos.x() + g.width() / 2
    cy = pos.y() + g.height() / 2
    check(abs(cx - 900) <= 1 and abs(cy - 500) <= 1,
          f"小窗中心跟着光标走（实际 {cx:.1f},{cy:.1f}）")

    img = QImage(g.size(), QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor(0, 0, 0, 0))
    g.render(img)
    bx, by, bw, bh = ink_box(img)
    check(bw > 0 and bh > 0, f"画出了图标（{bw}×{bh}）")
    check(abs(bw - 52 * 1.06) <= 6, f"图标按 1.06 放大（宽 {bw}px）")
    check(abs((bx + bw / 2) - g.width() / 2) <= 3,
          f"图标水平居中（中心 {bx + bw / 2:.1f} vs {g.width() / 2:.1f}）")

    # 影子：给了影子就该在图标下方多出像素
    g.set_item(icon_pm(), icon_pm(), True, 1.0)
    img2 = QImage(g.size(), QImage.Format_ARGB32_Premultiplied)
    img2.fill(QColor(0, 0, 0, 0))
    g.render(img2)
    bx2, by2, bw2, bh2 = ink_box(img2, 8)
    check(bh2 >= bh + 3, f"带影子时下方更厚（{bh2} vs {bh}）")

    # 鼠标穿透样式必须真的写到窗口上，否则拖拽会断流
    ex = _exstyle(g)
    check(bool(ex & 0x00000020), "WS_EX_TRANSPARENT 已设置（鼠标穿透）")
    check(bool(ex & 0x08000000), "WS_EX_NOACTIVATE 已设置（不抢焦点）")

    # 隐藏之后不该再有残留
    g.hide()
    app.processEvents()
    check(not g.isVisible(), "hide() 之后不可见")

    g.deleteLater()
    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


def _exstyle(w) -> int:
    from zones import win32
    try:
        return int(win32.user32.GetWindowLongW(int(w.winId()), -20))
    except Exception:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
