"""拖动时跟着光标跑的"图标小窗"。

分区面板是一整块 640×428 的圆角玻璃，图标画在它里面就会被圆角路径裁掉——
拖到面板边缘图标就停在边上，看着像"卡住了"。所以拖拽期间把图标交给这个
独立小窗：无边框、置顶、不抢焦点、鼠标穿透，只画影子 + 图标，位置直接跟光标。

为什么不干脆把面板窗口放大到全屏：面板窗口 = 面板 + 四周 54px 阴影留白，
把它铺满屏幕会让玻璃抓屏矩形、圆角裁剪、命中测试全部对不上，代价远大于收益。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from . import win32

GHOST_MARGIN = 22          # 影子外扩留白，够放错开 6px 的两层影
LIFT_SCALE = 1.06          # 和面板里"拎起来"的放大倍数保持一致


class DragGhost(QWidget):
    """跟着光标走的小窗，内容是"影子 + 图标"。

    `set_item()` 里传进来的是**设备像素**的图标和剪影影，小窗按 dpr 自己摆；
    位置用 `move_center()` 给"图标中心应该在屏幕上的哪一点"。
    """

    def __init__(self) -> None:
        super().__init__(None,
                         Qt.FramelessWindowHint | Qt.Tool
                         | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus
                         | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self._pm: QPixmap | None = None
        self._shadow: QPixmap | None = None
        self._dark = True
        self._dpr = 1.0
        self._through = False

    # ------------------------------------------------------------- 内容
    def set_item(self, pm: QPixmap, shadow: QPixmap | None, dark: bool,
                 dpr: float = 1.0) -> None:
        self._pm = pm
        self._shadow = shadow
        self._dark = bool(dark)
        self._dpr = dpr or 1.0
        iw = (pm.width() / self._dpr) if pm.width() else 52.0
        ih = (pm.height() / self._dpr) if pm.height() else 52.0
        side = int(round(max(iw, ih) * LIFT_SCALE)) + GHOST_MARGIN * 2
        self.resize(side, side)
        self.update()

    def move_center(self, pt: QPointF) -> None:
        """把图标中心摆到屏幕坐标 pt 上（窗口自己算左上角）。"""
        self.move(int(round(pt.x() - self.width() / 2.0)),
                  int(round(pt.y() - self.height() / 2.0)))

    # ------------------------------------------------------------- 绘制
    def paintEvent(self, ev) -> None:      # noqa: N802 - Qt 命名
        if self._pm is None or self._pm.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.Antialiasing, True)

        iw = self._pm.width() / self._dpr
        ih = self._pm.height() / self._dpr
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        ix = cx - iw / 2.0
        iy = cy - ih / 2.0

        # 放大围绕中心做，和面板里那一版同一个支点，拎起来时不会"往上跳一下"
        p.translate(cx, cy)
        p.scale(LIFT_SCALE, LIFT_SCALE)
        p.translate(-cx, -cy)

        if self._shadow is not None and not self._shadow.isNull():
            p.setOpacity(0.42 if self._dark else 0.28)
            p.drawPixmap(QPointF(ix, iy + 3.0 / LIFT_SCALE), self._shadow)
            p.setOpacity(0.26 if self._dark else 0.16)
            p.drawPixmap(QPointF(ix, iy + 6.0 / LIFT_SCALE), self._shadow)
            p.setOpacity(1.0)

        p.drawPixmap(QPointF(ix, iy), self._pm)
        p.end()

    # ------------------------------------------------------------- 穿透
    def showEvent(self, ev) -> None:       # noqa: N802 - Qt 命名
        super().showEvent(ev)
        self._make_click_through()

    def _make_click_through(self) -> None:
        """鼠标穿透 + 不激活：拖拽期间的点击必须继续落到分区窗口上。

        用原生扩展样式而不是 `WA_TransparentForMouseEvents`：后者只影响 Qt
        自己的命中测试，Windows 仍会把窗口当成目标，拖到小窗上就断流了。
        """
        if self._through:
            return
        self._through = True
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        try:
            u = win32.user32
            hwnd = int(self.winId())
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE,
                             style | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE)
        except Exception:
            pass
