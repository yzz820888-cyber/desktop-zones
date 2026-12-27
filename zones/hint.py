"""首次运行的发现性引导：把每个分区"将来会出现的位置"呼吸一遍。

独立的全屏透明窗口，点击穿透、不接受焦点，约 5 秒后自动淡出。

存在的理由很朴素：桌面被清空的那一刻，用户看到的是"什么都没有"。
如果没有一次自我解释，第一反应不是"好干净"，而是"我桌面是不是坏了"。
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import win32
from .glass import squircle_path

FADE_IN = 0.35
HOLD = 4.0
FADE_OUT = 0.55
STAGGER = 0.14          # 四个角依次亮起，比同时闪更像"有人在指给你看"
TICK_MS = 16

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000


class HintOverlay(QWidget):
    """一次性引导层。可重复调用 show_hint()（托盘菜单里"再看一次引导"）。"""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool |
                            Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint |
                            Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setMouseTracking(False)

        self._items: list[tuple[str, QRect]] = []
        self._footer = ""
        self._t = 0.0
        self._last = 0.0
        self._total = FADE_IN + HOLD + FADE_OUT

        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------ 控制
    def show_hint(self, items, footer: str = "") -> None:
        self._items = [(str(t), QRect(r)) for t, r in items if r is not None]
        if not self._items:
            return
        self._footer = footer
        screen = QGuiApplication.primaryScreen()
        self.setGeometry(screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080))
        self._t = 0.0
        self._last = time.perf_counter()
        self._total = FADE_IN + HOLD + FADE_OUT + STAGGER * (len(self._items) - 1)
        self.show()
        self.raise_()
        self._apply_click_through()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def dismiss(self, instant: bool = False) -> None:
        """用户已经开始用了，别挡着。

        instant=True 直接撤掉：面板做背景抓屏时不能把这层框进玻璃里，
        否则"刚展开的一瞬间玻璃里有四个虚线框"会非常脏。
        """
        if not self.isVisible():
            return
        if instant:
            self._timer.stop()
            self.hide()
            return
        self._t = max(self._t, FADE_IN + HOLD)

    def _apply_click_through(self) -> None:
        try:
            hwnd = int(self.winId())
            u = win32.user32
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE,
                             style | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE)
        except Exception:
            pass

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, max(0.0, now - self._last))
        self._last = now
        self._t += dt
        self.update()
        if self._t > self._total + 0.25:
            self._timer.stop()
            self.hide()

    # ------------------------------------------------------------------ 绘制
    def _alpha(self, i: int) -> float:
        t = self._t - i * STAGGER
        if t <= 0:
            return 0.0
        if t < FADE_IN:
            return t / FADE_IN
        if t < FADE_IN + HOLD:
            return 1.0
        return max(0.0, 1.0 - (t - FADE_IN - HOLD) / FADE_OUT)

    def paintEvent(self, ev) -> None:
        if not self._items:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        origin = self.geometry().topLeft()

        for i, (title, grect) in enumerate(self._items):
            a = self._alpha(i)
            if a <= 0.004:
                continue
            # 呼吸：不是闪烁，是缓慢的明暗起伏
            pulse = 0.80 + 0.20 * math.sin((self._t - i * STAGGER) * 2.1)
            k = a * pulse
            r = QRectF(grect.translated(-origin))
            r = r.adjusted(0.5, 0.5, -0.5, -0.5)
            p.setPen(QPen(QColor(255, 255, 255, int(96 * k)), 1.2))
            p.setBrush(QColor(12, 12, 14, int(86 * k)))
            p.drawPath(squircle_path(r, 26))

            # 标题（左上角，和真实面板同一位置，让"等一下出现的就是它"成立）
            f = QFont("Microsoft YaHei UI", 11)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            p.setPen(QColor(255, 255, 255, int(240 * k)))
            p.drawText(QRectF(r.x() + 20, r.y() + 18, r.width() - 40, 24),
                       Qt.AlignLeft | Qt.AlignVCenter, title)

            # 副标题
            f2 = QFont("Microsoft YaHei UI", 9)
            p.setFont(f2)
            p.setPen(QColor(255, 255, 255, int(150 * k)))
            p.drawText(QRectF(r.x() + 20, r.y() + 46, r.width() - 40, 20),
                       Qt.AlignLeft | Qt.AlignVCenter, "鼠标移到这条屏幕边缘")

        # 底部一句话：把"怎么一次看全部"也一起交代掉
        if self._footer:
            fa = self._alpha(len(self._items) - 1)
            if fa > 0.004:
                f3 = QFont("Microsoft YaHei UI", 9)
                p.setFont(f3)
                fm = QFontMetrics(f3)
                w = fm.horizontalAdvance(self._footer) + 36
                h = 30
                r = QRectF((self.width() - w) / 2, self.height() - 78, w, h)
                p.setPen(QPen(QColor(255, 255, 255, int(60 * fa)), 1.0))
                p.setBrush(QColor(12, 12, 14, int(110 * fa)))
                p.drawPath(squircle_path(r, 15))
                p.setPen(QColor(255, 255, 255, int(220 * fa)))
                p.drawText(r, Qt.AlignCenter, self._footer)
        p.end()


def hint_items(windows) -> list[tuple[str, QRect]]:
    """从分区窗口取出 (标题, 面板矩形)。放在这里，主程序只管调用。"""
    out: list[tuple[str, QRect]] = []
    for w in windows:
        try:
            out.append((w.cfg.title, w.panel_global_rect()))
        except Exception:
            continue
    return out


__all__ = ["HintOverlay", "hint_items"]
