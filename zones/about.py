"""关于：一张玻璃名片。

为什么不用 QMessageBox：这个程序的全部界面就是"桌上几块玻璃"，一个带标题栏的
系统对话框插进来，等于在苹果店里摆一台打印机。所以「关于」也做成一片玻璃，
用同一套 `render_liquid` 渲染，和「外观」面板同族。

内容只放"别人问起来时需要报得出"的东西：名字、版本、运行方式、程序在哪、配置在哪。
路径一律显示全文（长就换行，不缩成省略号），点一下复制到剪贴板 —— 反馈问题时
最常要的就是它。底部「复制诊断信息」把这些连同系统 / Qt / 屏幕 / 完整性 / 分区
抄成一段纯文本，一次贴给别人。
"""

from __future__ import annotations

import platform
import sys
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QCursor, QFont, QGuiApplication, QImage,
                           QLinearGradient, QPainter, QPen, QPixmap)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from .glass import squircle_path
from .liquid import style_from_config
from .panel import (SHADOW_PAD, _live_windows, cached_shadow, grab_backdrop,
                    register_exclusion, unregister_exclusion)
from .version import APP_ID, APP_NAME, APP_VERSION

PANEL_W = 384
PANEL_H = 514
LOGO = 92
FLASH_MS = 1400
# 打开 / 关闭的淡入淡出时长（ms）。Windows 的窗口动效是快进慢出的一小段淡变，
# 这里跟它保持同一个观感；系统关掉动画时整个跳过。
OPEN_MS = 180
CLOSE_MS = 140
# 联系作者的邮箱：左边只写一遍「联系作者」，两行邮箱各自左对齐、各点各复制。
CONTACT_EMAILS = ("yzz820888@gmail.com", "J1Yan2e@163.com")
# 源码仓库地址：关于面板里显示一行，点一下复制链接。
REPO_URL = "https://github.com/yzz820888-cyber/desktop-zones"

# 「关于」自己的磨砂下限（σ，CSS px）。用户的 material.blur 是给四个分区调的
# （很多人的档位是 0 = 完全通透）——分区里是大图标，透一点没事；这张卡全是
# 11–12px 小字，底下一花就认不出字。所以只给「关于」这一张的样式副本抬到
# 这个值，不写回 config，别的分区一点不受影响。
ABOUT_BLUR = 2.4
# 拖动时重抓背景的间隔（ms）。60ms≈16 帧/秒：够跟手，又不至于每个移动
# 事件都截屏 + 烘一帧。
DRAG_REFRESH_MS = 60


def _system_animations_on() -> bool:
    """系统动画开关（读不到就当开着）。"""
    try:
        from . import win32
        return win32.animations_enabled()
    except Exception:
        return True


def about_style(cfg):
    """「关于」用的 LiquidStyle：在用户当前材质上，把 blur 至少抬到 ABOUT_BLUR。

    用 dataclasses.replace 只改一个字段 —— 不能走 liquid.replace / style_to_config
    （那条路只认 8 个可调项，往返一趟会把非可调字段全洗回默认）。
    """
    style = style_from_config(getattr(cfg, "material", None))
    if style.blur < ABOUT_BLUR:
        style = replace(style, blur=ABOUT_BLUR)
    return style

# 和「外观」面板同一套深浅色板。两处各留一份而不是抽公共模块：
# 它们是两个独立窗口，将来谁调色都不该牵动另一个。
_DARK = {
    "fg": "rgba(255,255,255,0.94)",
    "dim": "rgba(255,255,255,0.52)",
    "chip": "rgba(255,255,255,0.10)",
    "chip_hover": "rgba(255,255,255,0.16)",
    "border": "rgba(255,255,255,0.16)",
    "accent": "rgba(255,255,255,0.26)",
    "line": "rgba(255,255,255,0.12)",
}
_LIGHT = {
    "fg": "rgba(18,18,22,0.92)",
    "dim": "rgba(18,18,22,0.55)",
    "chip": "rgba(0,0,0,0.055)",
    "chip_hover": "rgba(0,0,0,0.09)",
    "border": "rgba(60,60,66,0.14)",
    "accent": "rgba(0,0,0,0.16)",
    "line": "rgba(0,0,0,0.10)",
}


def logo_pixmap(px: int = LOGO, dpr: float = 1.0) -> QPixmap:
    """程序图标：读 `assets/app_icon.png`（透明底的圆角玻璃卡），按逻辑尺寸缩放。

    以前这里手绘；现在三处（窗口/托盘/关于）共用同一张资产图。
    px 是逻辑像素，实际取 pm 的物理尺寸 = px * dpr，并标好 devicePixelRatio，
    高分屏下拿到的是源图的细节而不是放大的糊图。
    """
    from .config import APP_ICON_PNG
    src = QPixmap(str(APP_ICON_PNG))
    size = max(8, int(round(px * max(0.1, float(dpr)))))
    if src.isNull():
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        pm.setDevicePixelRatio(dpr)
        return pm
    pm = src.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    pm.setDevicePixelRatio(dpr)
    return pm


def program_location() -> str:
    """程序入口：仓库根目录下的 main.py。"""
    return str(Path(__file__).resolve().parent.parent / "main.py")


def diagnostics_text(cfg, hotkeys: dict | None = None) -> str:
    """拼一段贴给别人的纯文本。

    任何一项取不到就写"未知"，绝不抛异常 —— 这个按钮存在的唯一意义是
    "出问题时能拿到信息"，它自己先崩了就没意义了。
    """
    from . import win32
    from .config import CONFIG_PATH

    def safe(fn, default="未知"):
        try:
            value = fn()
            return default if value in (None, "") else value
        except Exception:
            return default

    lines: list[str] = [
        f"{APP_NAME} {APP_VERSION}  ({APP_ID})",
        "运行方式: 源码运行（python）",
        f"程序位置: {program_location()}",
        f"配置文件: {CONFIG_PATH}",
        f"仓库地址: {REPO_URL}",
    ]

    def _os() -> str:
        v = sys.getwindowsversion()
        return f"Windows {v.major}.{v.minor}.{v.build}  {platform.machine()}"

    def _qt() -> str:
        from PySide6 import __version__ as pyside_ver
        from PySide6.QtCore import qVersion
        return f"PySide6 {pyside_ver}  Qt {qVersion()}"

    def _screens() -> str:
        app = QGuiApplication.instance()
        parts = []
        for sc in app.screens():
            g = sc.geometry()
            parts.append(f"{sc.name()} {g.width()}x{g.height()} @{sc.devicePixelRatio():.2f}")
        return " / ".join(parts)

    lines.append(f"系统: {safe(_os)}")
    lines.append(f"运行时: {safe(_qt)}")
    lines.append(f"进程完整性: {safe(win32.integrity_level)}")
    lines.append(f"屏幕: {safe(_screens)}")

    try:
        lines.append(f"主题: {cfg.theme}   动画: {cfg.animation}   感应: {cfg.gate_mode}")
        lines.append(f"分区: {len(cfg.zones)} 个")
        for z in cfg.zones:
            state = "开" if z.enabled else "关"
            lines.append(f"  - {z.id}({z.kind}) {state} {z.anchor} "
                         f"{z.columns}列 {z.screen or '主屏'}")
    except Exception:
        lines.append("分区: 未知")

    if hotkeys:
        for name, value in hotkeys.items():
            lines.append(f"{name}: {value}")
    return "\n".join(lines)


class _Row(QWidget):
    """一行"标签 + 值"。值显示全文（长就换行），点一下复制。"""

    def __init__(self, name: str, value: str, copy_hint: str = "", parent=None):
        super().__init__(parent)
        self._value = value
        self._hint = copy_hint
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.lab = QLabel(name)
        self.lab.setObjectName("dim")
        self.lab.setFixedWidth(56)
        self.lab.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        self.val = QLabel(value)
        self.val.setObjectName("value")
        self.val.setWordWrap(True)
        self.val.setTextInteractionFlags(Qt.NoTextInteraction)
        lay.addWidget(self.lab, 0, Qt.AlignTop)
        lay.addWidget(self.val, 1)

        if copy_hint:
            for w in (self, self.val):
                w.setCursor(Qt.PointingHandCursor)
            self.setToolTip(copy_hint)
            self.val.setToolTip(copy_hint)

        # 路径可能很长（比如解压到几层深目录里）：让这一行按实际宽度自己长高，
        # 不能靠固定行高 —— 压扁之后后半截会被裁掉，而那半截恰好是 exe 文件名。
        pol = self.sizePolicy()
        pol.setHeightForWidth(True)
        pol.setVerticalPolicy(QSizePolicy.Minimum)
        self.setSizePolicy(pol)
        self.val.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        inner = max(40, w - self.lab.width() - 12)
        return max(self.val.heightForWidth(inner), self.lab.sizeHint().height())

    def value(self) -> str:
        return self._value

    def mousePressEvent(self, ev) -> None:
        if self._hint and ev.button() == Qt.LeftButton:
            QGuiApplication.clipboard().setText(self._value)
            parent = self.parent()
            while parent is not None and not hasattr(parent, "flash"):
                parent = parent.parent()
            if parent is not None:
                parent.flash("已复制")
            ev.accept()
            return
        super().mousePressEvent(ev)


class _MailLabel(QLabel):
    """一行可点的邮箱地址：点一下只复制它自己。"""

    def __init__(self, value: str, parent=None):
        super().__init__(value, parent)
        self._value = value
        self.setObjectName("value")
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点一下复制邮箱")
        self.setTextInteractionFlags(Qt.NoTextInteraction)

    def value(self) -> str:
        return self._value

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            QGuiApplication.clipboard().setText(self._value)
            parent = self.parent()
            while parent is not None and not hasattr(parent, "flash"):
                parent = parent.parent()
            if parent is not None:
                parent.flash("已复制")
            ev.accept()
            return
        super().mousePressEvent(ev)


class _Contact(QWidget):
    """「联系作者」一块：左边的标签只写一次，右边两行邮箱各自左对齐、各点各复制。"""

    def __init__(self, name: str, emails, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.lab = QLabel(name)
        self.lab.setObjectName("dim")
        self.lab.setFixedWidth(56)
        self.lab.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        self.links = [_MailLabel(e) for e in emails]
        for lab in self.links:
            box.addWidget(lab, 0, Qt.AlignLeft)

        lay.addWidget(self.lab, 0, Qt.AlignTop)
        lay.addLayout(box, 1)

        pol = self.sizePolicy()
        pol.setVerticalPolicy(QSizePolicy.Minimum)
        self.setSizePolicy(pol)

    def emails(self) -> list[str]:
        return [lab.value() for lab in self.links]


class AboutCard(QWidget):
    """「关于」玻璃名片。"""

    closed = Signal()

    def __init__(self, cfg, hotkeys: dict | None = None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.hotkeys = dict(hotkeys or {})
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool |
                            Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle(f"关于 {APP_NAME}")
        self.setFocusPolicy(Qt.StrongFocus)
        self._fade: QPropertyAnimation | None = None
        self._closing = False
        self._allow_close = False
        self._no_exit_anim = False
        self.setWindowOpacity(0.0)

        self._dark = True
        self._glass: QImage | None = None
        self._shadow: QImage | None = None
        self._backdrop: QImage | None = None
        self._live_thumb: bytes | None = None
        self._styled = False

        # 拖动：按下时记下"光标离窗口左上角多远"，移动时 window.pos = 光标 - 这个向量。
        # None = 没在拖。_drag_refresh_at 是拖拽中重抓背景的节流时刻。
        self._drag_offset: QPoint | None = None
        self._drag_moved = False
        self._drag_refresh_at = 0.0

        self._live = QTimer(self)
        self._live.setInterval(1000)
        self._live.timeout.connect(self._refresh_live)

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(FLASH_MS)
        self._flash_timer.timeout.connect(self._end_flash)
        self._flash_keep = ""

        self._build_ui()
        self._apply_theme_to_widgets()
        self.resize(PANEL_W + 2 * SHADOW_PAD, PANEL_H + 2 * SHADOW_PAD)
        self._center()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SHADOW_PAD + 30, SHADOW_PAD + 24,
                               SHADOW_PAD + 30, SHADOW_PAD + 26)
        lay.setSpacing(0)

        self.lbl_logo = QLabel()
        self.lbl_logo.setAlignment(Qt.AlignHCenter)
        self.lbl_logo.setPixmap(logo_pixmap(LOGO, self.devicePixelRatioF() or 1.0))
        lay.addWidget(self.lbl_logo)
        lay.addSpacing(16)

        self.lbl_name = QLabel(APP_NAME)
        self.lbl_name.setObjectName("name")
        self.lbl_name.setAlignment(Qt.AlignHCenter)
        lay.addWidget(self.lbl_name)
        lay.addSpacing(8)

        self.lbl_version = QLabel(f"版本 {APP_VERSION}")
        self.lbl_version.setObjectName("pill")
        self.lbl_version.setAlignment(Qt.AlignCenter)
        self.lbl_version.setFixedHeight(22)
        self.lbl_version.adjustSize()
        pill_row = QHBoxLayout()
        pill_row.setContentsMargins(0, 0, 0, 0)
        pill_row.addStretch(1)
        pill_row.addWidget(self.lbl_version, 0)
        pill_row.addStretch(1)
        lay.addLayout(pill_row)
        lay.addSpacing(18)

        self.rule_top = QFrame()
        self.rule_top.setObjectName("rule")
        self.rule_top.setFixedHeight(1)
        lay.addWidget(self.rule_top)
        lay.addSpacing(14)

        self.row_mode = _Row("运行方式", "源码运行（python）")
        self.row_place = _Row("程序位置", program_location(), "点一下复制路径")
        from .config import CONFIG_PATH
        self.row_config = _Row("配置文件", str(CONFIG_PATH), "点一下复制路径")
        self.row_repo = _Row("仓库地址", REPO_URL, "点一下复制链接")
        for w in (self.row_mode, self.row_place, self.row_config, self.row_repo):
            lay.addWidget(w)
            lay.addSpacing(10)

        self.row_contact = _Contact("联系作者", CONTACT_EMAILS)
        lay.addWidget(self.row_contact)
        lay.addSpacing(10)

        lay.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(8)
        self.btn_copy = QPushButton("复制诊断信息")
        self.btn_copy.setObjectName("primary")
        self.btn_copy.setCursor(Qt.PointingHandCursor)
        self.btn_copy.clicked.connect(self.copy_diagnostics)
        self.btn_open = QPushButton("打开配置文件夹")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.clicked.connect(self.open_config_folder)
        bottom.addWidget(self.btn_copy, 1)
        bottom.addWidget(self.btn_open, 0)
        lay.addLayout(bottom)

        self.btn_copy._normal = "复制诊断信息"

        # 右上角「×」：无边框窗没有系统标题栏，没有它只能靠 Esc / 点外面关。
        # 不放进 layout（要贴右上角，且覆盖在内容之上），用 raise_() 保持在最上面。
        self.btn_close = QPushButton("✕", self)
        self.btn_close.setObjectName("close")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setToolTip("关闭（Esc）")
        self.btn_close.setFocusPolicy(Qt.NoFocus)
        self.btn_close.clicked.connect(self.close)
        self._place_close()

    def _place_close(self) -> None:
        """把 × 放到面板右上角（距面板边 12px，全部落在面板内）。"""
        self.btn_close.move(SHADOW_PAD + PANEL_W - self.btn_close.width() - 12,
                            SHADOW_PAD + 12)
        self.btn_close.raise_()

    def _center(self) -> None:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        g = screen.availableGeometry()
        self.move(g.center().x() - self.width() // 2,
                  g.center().y() - self.height() // 2)

    # ------------------------------------------------------------------ 动作
    def copy_diagnostics(self) -> None:
        text = diagnostics_text(self.cfg, self.hotkeys)
        QGuiApplication.clipboard().setText(text)
        self.flash("已复制诊断信息")

    def open_config_folder(self) -> None:
        from .config import CONFIG_PATH
        import os
        try:
            os.startfile(str(CONFIG_PATH.parent))
        except OSError:
            pass

    def flash(self, text: str) -> None:
        """按钮上闪一句"已复制"，1.4 秒后自己变回去。"""
        if self._flash_timer.isActive():
            self._flash_timer.stop()
        if not self._flash_keep:
            self._flash_keep = self.btn_copy.text()
        self.btn_copy.setText(text)
        self._flash_timer.start()

    def _end_flash(self) -> None:
        self.btn_copy.setText(self._flash_keep or "复制诊断信息")
        self._flash_keep = ""

    # ------------------------------------------------------------------ 材质
    def _panel_rect(self) -> QRect:
        return QRect(SHADOW_PAD, SHADOW_PAD, PANEL_W, PANEL_H)

    def _backdrop_rect(self) -> QRect:
        style = about_style(self.cfg)
        pad = int(round(style.pad))
        return self._panel_rect().translated(self.x(), self.y()).adjusted(-pad, -pad, pad, pad)

    def _grab_backdrop(self) -> QImage | None:
        # 统一的共享抓屏（见 panel.grab_backdrop）。
        return grab_backdrop(self._backdrop_rect(), screen=QGuiApplication.primaryScreen())

    def _refetch_backdrop(self) -> None:
        self._backdrop = self._grab_backdrop()
        self._live_thumb = None

    def _rebuild(self, force_theme: bool = True) -> None:
        if self._backdrop is None:
            self._refetch_backdrop()
        backdrop = self._backdrop
        if backdrop is None:
            return
        style = about_style(self.cfg)
        from . import theme as theme_mod
        dark = theme_mod.resolve_theme(getattr(self.cfg, "theme", "auto"), force=force_theme)
        changed = dark != self._dark or not self._styled
        self._dark = dark
        dpr = self.devicePixelRatioF() or 1.0
        from .liquid import render_liquid
        self._glass = render_liquid(backdrop, self._panel_rect().size(), dark, style, dpr)
        self._shadow = cached_shadow(self._panel_rect().size(),
                                     int(round(style.radius)), dpr)
        if changed:
            self._apply_theme_to_widgets()
            self._styled = True
        self.update()

    def _refresh_live(self) -> None:
        if not self.isVisible() or self._glass is None:
            return
        img = self._grab_backdrop()
        if img is None or img.isNull():
            return
        thumb = img.scaled(16, 16, Qt.IgnoreAspectRatio,
                           Qt.FastTransformation).convertToFormat(QImage.Format_Grayscale8)
        raw = bytes(thumb.constBits())
        prev = self._live_thumb
        if prev is not None and len(prev) == len(raw):
            changed = sum(1 for a, b in zip(prev, raw) if abs(a - b) > 8)
            if changed <= len(raw) // 8:
                return
        self._live_thumb = raw
        self._backdrop = img
        self._rebuild()

    # ------------------------------------------------------------------ 主题
    def _apply_theme_to_widgets(self) -> None:
        c = _DARK if self._dark else _LIGHT
        self.setStyleSheet(f"""
            QLabel {{ color: {c['fg']}; font-family: "Microsoft YaHei UI"; font-size: 12px; }}
            QLabel#name {{ font-size: 22px; font-weight: 600; }}
            QLabel#dim {{ color: {c['dim']}; font-size: 11px; }}
            QLabel#value {{ color: {c['fg']}; font-size: 11px; }}
            QLabel#pill {{
                color: {c['dim']}; background: {c['chip']};
                border: 1px solid {c['border']}; border-radius: 11px;
                padding: 0 10px; font-size: 11px;
            }}
            QFrame#rule {{ background: {c['line']}; border: none; }}
            QPushButton {{
                color: {c['fg']}; background: {c['chip']}; border: 1px solid {c['border']};
                border-radius: 8px; padding: 7px 14px; font-size: 12px;
            }}
            QPushButton:hover {{ background: {c['chip_hover']}; }}
            QPushButton#primary {{ background: {c['accent']}; }}
            QPushButton#close {{
                color: {c['dim']}; background: transparent; border: none;
                border-radius: 14px; padding: 0; font-size: 13px;
            }}
            QPushButton#close:hover {{ color: {c['fg']}; background: {c['chip_hover']}; }}
        """)

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, ev) -> None:
        if self._glass is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        panel = QRectF(self._panel_rect())
        if self._shadow is not None:
            p.drawImage(QRectF(panel.x() - SHADOW_PAD, panel.y() - SHADOW_PAD,
                               self._shadow.width(), self._shadow.height()),
                        self._shadow)
        p.drawImage(panel.topLeft(), self._glass)
        p.end()

    # ------------------------------------------------------------------ 事件
    def _stop_fade(self) -> None:
        if self._fade is not None:
            try:
                self._fade.stop()
            except RuntimeError:
                pass
            self._fade = None

    def _fade_to(self, start: float, end: float, ms: int, done=None) -> None:
        """windowOpacity 淡入/淡出：无边框半透明窗上唯一能生效的那条路。"""
        self._stop_fade()
        self.setWindowOpacity(start)
        if ms <= 0:
            self.setWindowOpacity(end)
            if done is not None:
                done()
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(ms)
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.setEasingCurve(QEasingCurve.OutCubic if end >= start else QEasingCurve.InCubic)
        if done is not None:
            anim.finished.connect(done)
        self._fade = anim
        anim.start()

    def _start_open_anim(self) -> None:
        if _system_animations_on():
            self._fade_to(0.0, 1.0, OPEN_MS)
        else:
            self._stop_fade()
            self.setWindowOpacity(1.0)

    def _finish_close(self) -> None:
        self._closing = False
        self._allow_close = True
        try:
            self.close()
        finally:
            self._allow_close = False

    def showEvent(self, ev) -> None:
        register_exclusion(self)
        self._refetch_backdrop()
        self._rebuild()
        if not self._live.isActive():
            self._live.start()
        super().showEvent(ev)
        if not self._closing:
            self._start_open_anim()

    def hideEvent(self, ev) -> None:
        self._live.stop()
        super().hideEvent(ev)

    def release_images(self) -> None:
        """玻璃 / 投影 / 背景三张大图，关掉就还掉（每张约 1MB）。"""
        self._glass = None
        self._shadow = None
        self._backdrop = None
        self._live_thumb = None

    def closeEvent(self, ev) -> None:
        if (not self._allow_close and self.isVisible()
                and not self._no_exit_anim and _system_animations_on()):
            ev.ignore()
            if not self._closing:
                self._closing = True
                self._live.stop()
                self._fade_to(max(0.0, min(1.0, self.windowOpacity())), 0.0,
                              CLOSE_MS, self._finish_close)
            return
        self._closing = False
        self._stop_fade()
        self._live.stop()
        self._flash_timer.stop()
        unregister_exclusion(self)
        self.release_images()
        self.closed.emit()
        super().closeEvent(ev)

    def mousePressEvent(self, ev) -> None:
        """左键：面板外→收起；面板内→记下抓点，准备拖动。

        面板内按下也走拖动 —— 窗是无边框的，没有标题栏可抓，整张名片都是
        把手。带 copy_hint 的行和按钮自己会把事件吃掉（点一下复制 / 点击），
        剩下的空白、标签、无提示的行都冒泡到这里。拖没拖由 mouseMoveEvent
        决定：只按不动就是普通的一次点击。
        """
        if ev.button() == Qt.LeftButton:
            r = self.rect().adjusted(SHADOW_PAD, SHADOW_PAD, -SHADOW_PAD, -SHADOW_PAD)
            p = ev.position().toPoint()
            if not r.contains(p):
                self.close()
                return
            self._drag_offset = ev.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_moved = False
            self._drag_refresh_at = 0.0
            self.setCursor(Qt.ClosedHandCursor)
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        if self._drag_offset is not None and ev.buttons() & Qt.LeftButton:
            gp = ev.globalPosition().toPoint()
            self.move(gp - self._drag_offset)
            self._drag_moved = True
            # 拖动中脚下的背景早就换了：按节流重新抓一块、重新烘玻璃。
            # 不节流的话每个移动事件都截屏 + 烘一帧，拖起来会掉帧。
            now = time.monotonic()
            if now >= self._drag_refresh_at:
                self._drag_refresh_at = now + DRAG_REFRESH_MS / 1000.0
                self._refetch_backdrop()
                self._rebuild(force_theme=False)
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.unsetCursor()
            if self._drag_moved:
                self._drag_moved = False
                self._refetch_backdrop()
                self._rebuild(force_theme=False)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)


__all__ = ["AboutCard", "PANEL_H", "PANEL_W", "REPO_URL", "diagnostics_text",
           "logo_pixmap", "program_location"]
