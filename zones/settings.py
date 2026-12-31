"""第五片玻璃：外观调节面板。

为什么不是普通设置窗口：这个程序的全部界面就是"桌上几块玻璃"。弹一个
带标题栏的系统对话框，等于在苹果店里塞一台打印机。所以调节面板自己也
是一片液态玻璃——用同一套 `render_liquid` 渲染，参数一改，它自己先变。

为什么不是托盘滑块：托盘菜单一打开，鼠标就离开了分区，200ms 后面板就
收起来了，调滑块时根本看不见效果。托盘只留三个离散预设和"调节外观…"。

它必须能拿到键盘焦点（Esc 关闭、方向键调滑块），所以不能沿用分区那种
`WindowDoesNotAcceptFocus`。同时它要注册进抓屏排除表，否则它自己的玻璃
会被当成"背景"再折射一遍，越调越脏。
"""

from __future__ import annotations

import threading

from PySide6.QtCore import (QEasingCurve, QPointF, Property, QPropertyAnimation,
                            QRect, QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QPainter,
                           QPen)
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from .glass import make_shadow, squircle_path
from .liquid import (PRESETS, LiquidStyle, style_from_config, style_to_config)
from .panel import (SHADOW_PAD, cached_shadow, grab_backdrop,
                    register_exclusion, unregister_exclusion, _live_windows)

# (key, 中文名, 滑块最小值, 最大值, 每格代表的真实值, 显示格式)
# 滑块只用整数，乘 step 换成真实值：Qt 的 QSlider 是整数控件，
# 直接用浮点会到处四舍五入，反而不如显式给一个换算表。
SPECS = [
    ("thickness", "厚度", 10, 40, 1.0, "{:.0f}"),
    ("blur", "磨砂", 0, 30, 0.1, "{:.1f}"),
    ("haze", "雾化", 0, 30, 0.01, "{:.2f}"),
    ("dark_alpha", "深色不透明度", 120, 210, 1.0, "{:.0f}"),
    ("light_alpha", "浅色不透明度", 120, 210, 1.0, "{:.0f}"),
    ("bevel", "边缘倒角", 20, 50, 1.0, "{:.0f}"),
    ("top_highlight", "顶部高光", 0, 60, 0.01, "{:.2f}"),
    ("radius", "圆角", 16, 36, 1.0, "{:.0f}"),
]

PANEL_W = 470
PANEL_H = 566
LIVE_MS = 1000          # 背景刷新 1Hz。抓屏有 ~7ms 地板价，4Hz×多区就是白烧 CPU
APPLY_MS = 90           # 拖动滑块时的"预览"节流：只烘自己这一片


def rel_lum(c: QColor) -> float:
    """WCAG 相对亮度。和 tests_visual.py 用的是同一套公式。"""
    def ch(v: int) -> float:
        x = v / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = rel_lum(a), rel_lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


class SmoothSlider(QWidget):
    """连续视觉位置 / 整数生效值 分离的滑块。

    为什么不用 QSlider：QSlider 的 value 只有整数，拖动时每一格都会触发
    valueChanged → 下游立刻拿整数去重烘整块玻璃；而且 QT 的 handle 只能
    停在整数格上，物理上就"跟不了手"。这里把状态拆开成两套：

      * `_visual`（float，0..maximum）：圆点位置，按 min–max 线性映射，
        拖动过程中直接等于指针位置（减去按下时的相对偏移），不取整、
        不加任何过渡动画 —— 完全是"手指/光标在哪，圆点就在哪"；
      * `_value`（int）：生效值。拖动过程**不写它**，也不发任何整数信号；
        松手那一刻才 `round(_visual)` 成最近整数，emit `valueCommitted`，
        同时圆点用 170ms ease-out 动画滑到整数位置。

    吸附动画可被打断：动画没结束时按住圆点，`mousePressEvent` 先
    `_stop_anim()` 停在当前 `_visual` 上，再以这个位置为基准接管拖动，
    不会先跳回旧整数位。
    键盘 ←/→/↑/↓、Home/End、PageUp/PageDown、滚轮、点击轨道都按整数
    步长走（一步 = 1 格）。可访问性：`value()` 返回整数生效值，
    `aria-valuenow/valuemin/valuemax` 动态属性同步成整数并设好
    accessibleName/Description。
    """

    previewChanged = Signal(float)     # 拖动中：连续 raw 浮点（不取整）
    valueCommitted = Signal(int)       # 松手吸附 / 键盘 / 轨道 / setValue：整数 raw

    SNAP_MS = 170

    def __init__(self, maximum: int, parent=None):
        super().__init__(parent)
        self._max = max(1, int(maximum))
        self._value = 0
        self._visual = 0.0
        self._dragging = False
        self._grab_dx = 0.0
        self._hover = False
        self._track_color = QColor(255, 255, 255, 40)
        self._fill_color = QColor(255, 255, 255, 184)
        self._handle_color = QColor(255, 255, 255)
        self._focus_color = QColor(255, 255, 255, 110)
        self.setFixedHeight(22)
        self.setMinimumWidth(100)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setProperty("aria-valuemin", 0)
        self.setProperty("aria-valuemax", self._max)
        self.setProperty("aria-valuenow", 0)
        self._anim = QPropertyAnimation(self, b"visualPos", self)
        self._anim.setDuration(self.SNAP_MS)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)

    # ---------------- Qt 属性：动画用
    def _get_visual(self) -> float:
        return self._visual

    def _set_visual(self, v) -> None:
        try:
            f = float(v)
        except Exception:
            return
        self._visual = max(0.0, min(float(self._max), f))
        self.update()

    visualPos = Property(float, _get_visual, _set_visual)

    # ---------------- 几何
    def _margin(self) -> float:
        return 8.0

    def _knob_x(self, raw: float | None = None) -> float:
        v = self._visual if raw is None else float(raw)
        m = self._margin()
        span = max(1.0, self.width() - 2 * m)
        return m + (v / self._max) * span

    def _raw_at(self, knob_x: float) -> float:
        m = self._margin()
        span = max(1.0, self.width() - 2 * m)
        return max(0.0, min(1.0, (knob_x - m) / span)) * self._max

    # ---------------- 公共 API
    def value(self) -> int:
        """生效值（整数，0..maximum）。对应 aria-valuenow 的桌面版。"""
        return int(self._value)

    def visual_value(self) -> float:
        """当前圆点的连续位置（raw 单位，便于测试/调试）。"""
        return float(self._visual)

    def is_animating(self) -> bool:
        return self._anim.state() == QPropertyAnimation.Running

    def maximum(self) -> int:
        return int(self._max)

    def set_colors(self, track, fill, handle, focus=None) -> None:
        self._track_color = QColor(track)
        self._fill_color = QColor(fill)
        self._handle_color = QColor(handle)
        if focus is not None:
            self._focus_color = QColor(focus)
        self.update()

    def setValue(self, v: int) -> None:
        """程序化设置（外部同步 / 测试）：整数直接生效，不播吸附动画。"""
        target = max(0, min(self._max, int(v)))
        self._stop_anim()
        self._commit_target(target, animate=False)

    # ---------------- 内部
    def _stop_anim(self) -> None:
        if self._anim.state() != QPropertyAnimation.Stopped:
            self._anim.stop()

    def _sync_accessible(self) -> None:
        self.setProperty("aria-valuenow", int(self._value))
        name = self.accessibleName() or ""
        self.setAccessibleDescription(f"{name} {self._value}".strip())

    def _animate_to(self, target: float) -> None:
        self._stop_anim()
        if abs(self._visual - target) < 1e-4:
            self._set_visual(target)
            return
        self._anim.setStartValue(float(self._visual))
        self._anim.setEndValue(float(target))
        self._anim.start()

    def _commit_target(self, target: int, animate: bool = True) -> None:
        target = max(0, min(self._max, int(target)))
        self._value = target
        self._sync_accessible()
        if animate:
            self._animate_to(float(target))
        else:
            self._set_visual(float(target))
        if not self.signalsBlocked():
            self.valueCommitted.emit(target)

    def _set_visual_from_px(self, px: float) -> None:
        self._set_visual(self._raw_at(px - self._grab_dx))
        if not self.signalsBlocked():
            self.previewChanged.emit(float(self._visual))

    # ---------------- 事件
    def mousePressEvent(self, ev) -> None:
        if ev.button() != Qt.LeftButton:
            super().mousePressEvent(ev)
            return
        self.setFocus(Qt.MouseFocusReason)
        self._stop_anim()                 # 打断吸附：停在当前视觉位置
        x = ev.position().x()
        kx = self._knob_x()
        if abs(x - kx) <= 11.0:
            # 按在圆点上：记录相对偏移，绝不先跳到旧整数值
            self._grab_dx = x - kx
        else:
            # 按在轨道上：圆点跟到指针（连续起点），松手才吸附成整数步
            self._grab_dx = 0.0
            self._set_visual(self._raw_at(x))
            if not self.signalsBlocked():
                self.previewChanged.emit(float(self._visual))
        self._dragging = True
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:
        if self._dragging:
            self._set_visual_from_px(ev.position().x())
            ev.accept()
            return
        hov = self.rect().contains(ev.position().toPoint())
        if hov != self._hover:
            self._hover = hov
            self.update()
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self._commit_target(int(round(self._visual)))
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def leaveEvent(self, ev) -> None:
        if self._hover:
            self._hover = False
            self.update()
        super().leaveEvent(ev)

    def _key_commit(self, target: int) -> None:
        target = max(0, min(self._max, int(target)))
        self._stop_anim()
        self._commit_target(target)

    def keyPressEvent(self, ev) -> None:
        k = ev.key()
        if k in (Qt.Key_Left, Qt.Key_Down):
            t = self._value - 1
        elif k in (Qt.Key_Right, Qt.Key_Up):
            t = self._value + 1
        elif k == Qt.Key_Home:
            t = 0
        elif k == Qt.Key_End:
            t = self._max
        elif k == Qt.Key_PageUp:
            t = self._value + max(1, self._max // 10)
        elif k == Qt.Key_PageDown:
            t = self._value - max(1, self._max // 10)
        else:
            super().keyPressEvent(ev)
            return
        if t != self._value:
            self._key_commit(t)
        ev.accept()

    def wheelEvent(self, ev) -> None:
        d = ev.angleDelta().y()
        if d == 0:
            return
        t = self._value + (1 if d > 0 else -1)
        if t != self._value:
            self._key_commit(t)
        ev.accept()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        y = self.height() / 2.0
        m = self._margin()
        span = max(1.0, self.width() - 2 * m)
        kx = self._knob_x()
        p.setPen(Qt.NoPen)
        p.setBrush(self._track_color)
        p.drawRoundedRect(QRectF(m, y - 2, span, 4), 2, 2)
        p.setBrush(self._fill_color)
        p.drawRoundedRect(QRectF(m, y - 2, max(0.0, kx - m), 4), 2, 2)
        p.setBrush(self._handle_color)
        r = 7.0 if not self._hover and not self._dragging else 7.5
        p.drawEllipse(QPointF(kx, y), r, r)
        if self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(self._focus_color, 1.5))
            p.drawEllipse(QPointF(kx, y), 9.5, 9.5)
        p.end()


class SettingsPanel(QWidget):
    """一片居中的液态玻璃，八个旋钮 + 三档预设 + 深/浅/自动。"""

    material_changed = Signal(dict)
    theme_changed = Signal(str)
    closed = Signal()
    # 后台线程烘完一帧预览后在主线程换图：(seq, glass, shadow_or_None, shadow_radius)
    _preview_ready = Signal(int, object, object, int)

    def __init__(self, cfg, windows=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.windows = list(windows or [])
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool |
                            Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setWindowTitle("外观")

        self._material: dict = style_to_config(style_from_config(getattr(cfg, "material", None)))
        # 拖动中的"浮点预览覆盖"：key -> real float。只用于烘自己这一片预览，
        # 不进 _material、不发 material_changed；松手吸附成整数后才写回。
        self._preview_over: dict[str, float] = {}
        self._dark = True
        self._glass: QImage | None = None
        self._shadow: QImage | None = None
        self._backdrop: QImage | None = None
        self._live_thumb: bytes | None = None
        self._dirty = False
        self._styled = False
        # 1.1.12 拖动预览：后台线程全分辨率重烘，主线程只收结果换图。
        # _pv_seq 在提交/换肤/同步/关闭时 +1，后台迟到的结果直接丢弃。
        self._pv_seq = 0
        self._pv_busy = False
        self._pv_pending = None
        self._shadow_radius = -1
        self._preview_ready.connect(self._on_preview_ready)
        # 滑块换算表：{key: (最小值, 每格步长, 显示格式)}。放在实例上而不是
        # 类属性上，避免同一进程里开第二个面板时互相污染。
        self._spec: dict[str, tuple[float, float, str]] = {}

        # 两条节流，分工必须分清，否则一次拖动会把四个分区烘十几遍：
        #   _apply_timer  —— 拖动中的"预览"：只重烘自己这一片玻璃，不通知任何人。
        #   _commit_timer —— 停手后 420ms：才把参数发给分区、写盘、同步托盘。
        # 早先只用一个定时器，回调里既 emit 又 rebuild，结果 1 次拖动 =
        # 16 次分区重烘（实测 1.1s），拖起来像在拖水泥。
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(APPLY_MS)
        self._apply_timer.timeout.connect(self._preview)

        self._live = QTimer(self)
        self._live.setInterval(LIVE_MS)
        self._live.timeout.connect(self._refresh_live)

        self._build_ui()
        self._apply_theme_to_widgets()
        self.resize(PANEL_W + 2 * SHADOW_PAD, PANEL_H + 2 * SHADOW_PAD)
        self._center()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SHADOW_PAD + 24, SHADOW_PAD + 20,
                               SHADOW_PAD + 24, SHADOW_PAD + 20)
        lay.setSpacing(10)

        title = QLabel("外观")
        f = QFont("Microsoft YaHei UI", 13)
        f.setWeight(QFont.DemiBold)
        title.setFont(f)
        self.lbl_title = title
        lay.addWidget(title)

        # 预设：三个 chip，互斥
        self.preset_row = QHBoxLayout()
        self.preset_row.setSpacing(8)
        self.preset_group = QButtonGroup(self)
        self.preset_group.setExclusive(True)
        self.preset_buttons: dict[str, QPushButton] = {}
        for name in PRESETS:
            b = QPushButton(name)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=name: self.apply_preset(n))
            self.preset_group.addButton(b)
            self.preset_buttons[name] = b
            self.preset_row.addWidget(b)
        self.preset_row.addStretch(1)
        lay.addLayout(self.preset_row)

        # 主题：深色 / 浅色 / 自动
        self.theme_row = QHBoxLayout()
        self.theme_row.setSpacing(8)
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_buttons: dict[str, QPushButton] = {}
        for key, label in (("dark", "深色"), ("light", "浅色"), ("auto", "自动")):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._pick_theme(k))
            self.theme_group.addButton(b)
            self.theme_buttons[key] = b
            self.theme_row.addWidget(b)
        self.theme_row.addStretch(1)
        lay.addLayout(self.theme_row)

        # 八个滑块（SmoothSlider：视觉位置 float / 生效值 int 双状态）
        self.sliders: dict[str, SmoothSlider] = {}
        self.value_labels: dict[str, QLabel] = {}
        style = style_from_config(self._material)
        values = style_to_config(style)
        for key, label, lo, hi, step, fmt in SPECS:
            row = QHBoxLayout()
            row.setSpacing(10)
            lab = QLabel(label)
            lab.setFixedWidth(104)
            self.value_labels[key] = QLabel("")
            self.value_labels[key].setFixedWidth(46)
            self.value_labels[key].setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            s = SmoothSlider(int(round((hi - lo) / step)))
            s.setAccessibleName(label)
            real = float(values.get(key, lo))
            s.setValue(int(round((real - lo) / step)))   # 初始化：先设值再接信号
            s.previewChanged.connect(lambda v, k=key: self._on_slider_preview(k, v))
            s.valueCommitted.connect(lambda v, k=key: self._on_slider_commit(k, v))
            self.sliders[key] = s
            self._spec[key] = (lo, step, fmt)
            row.addWidget(lab)
            row.addWidget(s, 1)
            row.addWidget(self.value_labels[key])
            lay.addLayout(row)
            self._refresh_value_label(key)

        # 对比度读数
        self.lbl_contrast = QLabel("")
        self.lbl_contrast.setFont(QFont("Microsoft YaHei UI", 9))
        lay.addWidget(self.lbl_contrast)

        lay.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_reset = QPushButton("恢复默认")
        self.btn_reset.setCursor(Qt.PointingHandCursor)
        self.btn_reset.clicked.connect(self.reset_defaults)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_reset)
        bottom.addWidget(self.btn_close)
        lay.addLayout(bottom)

        # 同步预设/主题按钮的选中态
        self._sync_preset_buttons()
        theme = getattr(self.cfg, "theme", "auto")
        if theme in self.theme_buttons:
            self.theme_buttons[theme].setChecked(True)

    def _center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        g = screen.availableGeometry()
        self.move(g.center().x() - self.width() // 2,
                  g.center().y() - self.height() // 2)

    # ------------------------------------------------------------- 数值换算
    def _real(self, key: str, raw: int) -> float:
        lo, step, _fmt = self._spec[key]
        return lo + raw * step

    def _preview_material(self) -> dict:
        """用于预览渲染的材质：committed 值 + 拖动中的浮点覆盖。"""
        if not self._preview_over:
            return self._material
        d = dict(self._material)
        d.update(self._preview_over)
        return d

    def _on_slider_preview(self, key: str, raw: float) -> None:
        """拖动中：只记浮点覆盖，不写 _material、不发任何信号、不落盘。
        90ms 节流预览只重烘自己这一片（依赖浮点值，不是整数参数）。"""
        lo, step, _fmt = self._spec[key]
        self._preview_over[key] = lo + float(raw) * step
        self._dirty = True
        self._refresh_value_label(key)
        if not self._apply_timer.isActive():
            self._apply_timer.start()

    def _on_slider_commit(self, key: str, raw: int) -> None:
        """松手吸附（或键盘/轨道步进/程序 setValue）：这时才把整数写进参数。"""
        lo, step, _fmt = self._spec[key]
        self._preview_over.pop(key, None)
        self._material[key] = lo + int(raw) * step
        self._refresh_value_label(key)
        self._sync_preset_buttons()
        self._dirty = bool(self._preview_over)
        self._apply_timer.stop()
        self._commit()

    def _refresh_value_label(self, key: str) -> None:
        _lo, _step, fmt = self._spec[key]
        v = self._preview_over.get(key, self._material.get(key, 0.0))
        self.value_labels[key].setText(fmt.format(v))
        self._update_contrast()

    def _sync_preset_buttons(self) -> None:
        """当前值恰好等于某一档预设时，把那个 chip 点亮；否则全灭。

        注意：QButtonGroup 在 exclusive 状态下不允许"把所有按钮都置空"——
        对已选中的按钮 setChecked(False) 会被忽略。所以先把互斥关掉，
        逐个设好再打开，否则会出现"明明不是任何预设，却有一个 chip 亮着"，
        用户点它反倒没反应（因为值本来就变过）。
        """
        hit = None
        for name, preset in PRESETS.items():
            if all(abs(float(self._material.get(k, -1)) - float(v)) < 0.051
                   for k, v in preset.items()):
                hit = name
                break
        self.preset_group.setExclusive(False)
        for name, btn in self.preset_buttons.items():
            btn.setChecked(name == hit)
        self.preset_group.setExclusive(True)

    def apply_preset(self, name: str) -> None:
        preset = PRESETS.get(name)
        if not preset:
            return
        data = dict(self._material)
        data.update(preset)
        self._set_material(data)

    def reset_defaults(self) -> None:
        default = style_to_config(style_from_config(None))
        # 预设里没有的三个旋钮也回默认，才算真的"恢复默认"
        self._set_material(default)

    def _set_material(self, data: dict) -> None:
        """离散操作（点预设、恢复默认）：直接生效并立刻提交。"""
        self._cancel_preview()
        self._material = style_to_config(style_from_config(data))
        self._preview_over.clear()
        self._sync_sliders()
        self._apply_timer.stop()
        self._commit()

    def _sync_sliders(self) -> None:
        self._preview_over.clear()
        for key, (_lo, _step, _fmt) in self._spec.items():
            raw = int(round((float(self._material[key]) - _lo) / _step))
            s = self.sliders[key]
            s.blockSignals(True)
            s.setValue(raw)
            s.blockSignals(False)
            self._refresh_value_label(key)
        self._sync_preset_buttons()

    def _preview(self) -> None:
        """拖动中的实时预览（90ms 节流）：后台线程按全分辨率重烘自己这一片。

        以前这里用 scale=0.5 半分辨率烘，拖动时整块卡片发糊（1.1.10–1.1.11
        还因为 Qt 不认 <1 的 DPR，卡片缩到左上角四分之一）。现在改成全分辨率
        后台渲染，主线程只收结果换图：不糊、不卡、不发信号、不落盘。
        """
        if not self.isVisible() or self._glass is None or not self._preview_over:
            return
        self._request_preview()

    def _request_preview(self) -> None:
        """攒一个预览任务：后台线程同一时间只跑一个，多的只留最新一个。"""
        style = self._style()
        pad = int(round(style.pad))
        want = QSize(PANEL_W + 2 * pad, PANEL_H + 2 * pad)
        if self._backdrop is None or self._backdrop.size() != want:
            # 拖「厚度」时 pad 会变，旧背景的取景框对不上新玻璃，要重抓。
            self._refetch_backdrop()
        backdrop = self._backdrop
        if backdrop is None:
            return
        theme = getattr(self.cfg, "theme", "auto")
        from . import theme as theme_mod
        dark = theme_mod.resolve_theme(theme, force=False)
        dpr = self.devicePixelRatioF() or 1.0
        self._pv_seq += 1
        job = (self._pv_seq, backdrop, style, dark, dpr)
        if self._pv_busy:
            self._pv_pending = job
            return
        self._start_preview_job(job)

    def _start_preview_job(self, job) -> None:
        seq, backdrop, style, dark, dpr = job
        self._pv_busy = True
        size = self._panel_rect().size()
        radius = int(round(style.radius))
        need_shadow = radius != self._shadow_radius
        threading.Thread(
            target=self._pv_work,
            args=(seq, backdrop, size, dark, style, dpr, radius, need_shadow),
            daemon=True,
            name="settings-preview",
        ).start()

    def _pv_work(self, seq, backdrop, size, dark, style, dpr, radius, need_shadow) -> None:
        """后台线程：只做纯计算，算完用信号把图交回主线程。"""
        glass = None
        shadow = None
        try:
            from .liquid import render_liquid
            glass = render_liquid(backdrop, size, dark, style, dpr)
            if need_shadow:
                shadow = make_shadow(size, radius, dpr=dpr, spread=SHADOW_PAD)
        except Exception:
            glass = None
            shadow = None
        try:
            self._preview_ready.emit(seq, glass, shadow, radius)
        except RuntimeError:
            pass

    def _on_preview_ready(self, seq: int, glass, shadow, radius: int) -> None:
        self._pv_busy = False
        if (seq == self._pv_seq and glass is not None
                and self.isVisible() and self._preview_over):
            self._glass = glass
            if shadow is not None:
                self._shadow = shadow
                self._shadow_radius = radius
            self.update()
        if self._pv_pending is not None:
            job = self._pv_pending
            self._pv_pending = None
            if job[0] == self._pv_seq:
                self._start_preview_job(job)

    def _cancel_preview(self) -> None:
        """作废所有在途预览结果（提交/预设/同步/关闭时用）。"""
        self._pv_seq += 1
        self._pv_pending = None

    def _commit(self) -> None:
        """松手吸附后真正生效：通知外面改分区 + 写盘，然后补一次全质量重烘。

        force_theme=True 只在这里用：拖动过程中反复全屏采样（每次 25-47ms）
        纯属浪费，松手时判一次就够了。
        """
        self._cancel_preview()
        self._dirty = False
        self.material_changed.emit(dict(self._material))
        # 拖动期间为了不卡，背景是按旧 pad 抓的（厚度变了，需要的外扩边也变）。
        # 提交时重抓一次，'厚玻璃'的边缘才不会用拉伸过的旧背景。
        self._refetch_backdrop()
        self._rebuild(force_theme=True)

    def flush(self) -> None:
        """把拖动中的浮点预览丢掉、按已提交的整数值收尾（关面板/退出前）。"""
        if getattr(self, "_dirty", False):
            self._apply_timer.stop()
            self._preview_over.clear()
            self._commit()

    def sync_from_config(self, cfg, rebuild: bool = True) -> None:
        """外部改了材质（托盘预设、手改 JSON 后重载）时，把面板拉回同一状态。

        不重新 emit：这样调用方不会被自己的改动再回调一次，形成环。
        rebuild=False 用于"外面已经烘过了、面板只需要把滑块挪到正确位置"，
        避免一次托盘点击把同一片玻璃烘两遍。
        """
        self.cfg = cfg
        self._cancel_preview()
        self._material = style_to_config(style_from_config(getattr(cfg, "material", None)))
        self._sync_sliders()
        theme = getattr(cfg, "theme", "auto")
        if theme in self.theme_buttons:
            self.theme_buttons[theme].setChecked(True)
        if not rebuild:
            return
        self._refetch_backdrop()
        self._rebuild()

    def _pick_theme(self, key: str) -> None:
        self.cfg.theme = key
        self.theme_changed.emit(key)
        self._refetch_backdrop()
        self._rebuild(force_theme=True)

    # ------------------------------------------------------------------ 材质
    def _style(self) -> LiquidStyle:
        return style_from_config(self._preview_material())

    def _panel_rect(self) -> QRect:
        return QRect(SHADOW_PAD, SHADOW_PAD, PANEL_W, PANEL_H)

    def _backdrop_rect(self) -> QRect:
        pad = int(round(self._style().pad))
        return self._panel_rect().translated(self.x(), self.y()).adjusted(-pad, -pad, pad, pad)

    def _grab_backdrop(self) -> QImage | None:
        # 走统一的共享抓屏：外观面板钉住四区时，四区与本面板的 1Hz 刷新
        # 如果在同一时间窗内，只抓一次并集（见 panel.grab_backdrop）。
        return grab_backdrop(self._backdrop_rect(), screen=QGuiApplication.primaryScreen())

    def _refetch_backdrop(self) -> None:
        self._backdrop = self._grab_backdrop()
        self._live_thumb = None

    def _rebuild(self, force_theme: bool = True, scale: float = 1.0) -> None:
        style = self._style()
        pad = int(round(style.pad))
        want = QSize(PANEL_W + 2 * pad, PANEL_H + 2 * pad)
        if self._backdrop is None or self._backdrop.size() != want:
            # 厚度变了 pad 就变（外扩边不同），旧背景取景框对不上新玻璃。
            self._refetch_backdrop()
        backdrop = self._backdrop
        if backdrop is None:
            return
        theme = getattr(self.cfg, "theme", "auto")
        from . import theme as theme_mod
        dark = theme_mod.resolve_theme(theme, force=force_theme)
        changed_theme = dark != self._dark
        self._dark = dark
        size = self._panel_rect().size()
        dpr = (self.devicePixelRatioF() or 1.0) * max(0.3, min(1.0, scale))
        self._glass = self._render(backdrop, size, dark, style, dpr)
        self._shadow_radius = int(round(style.radius))
        self._shadow = cached_shadow(size, self._shadow_radius, dpr)
        # 换肤要重设整棵控件树的样式表（8-12ms，还会触发一次 repolish）。
        # 拖动滑块只改玻璃参数，深浅没变时完全没必要付这笔钱。
        if changed_theme or getattr(self, "_styled", False) is False:
            self._apply_theme_to_widgets()
            self._styled = True
        self._update_contrast()
        self.update()

    def _render(self, backdrop, size, dark, style, dpr):
        from .liquid import render_liquid
        return render_liquid(backdrop, size, dark, style, dpr)

    def _refresh_live(self) -> None:
        if not self.isVisible() or self._glass is None:
            return
        if self._dirty:
            # 正在拖滑块：马上要重烘，这时候再抓一次背景纯属抢帧。
            return
        img = self._grab_backdrop()
        if img is None or img.isNull():
            return
        # FastTransformation（最近邻）：指纹只需要"大致有没有变"，不需要
        # 抗锯齿。Smooth 缩一张 586×682 要 ~60ms，Fast 只要 2–3ms。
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
        dark = self._dark
        fg = "rgba(255,255,255,0.94)" if dark else "rgba(18,18,22,0.92)"
        dim = "rgba(255,255,255,0.52)" if dark else "rgba(18,18,22,0.55)"
        chip = "rgba(255,255,255,0.10)" if dark else "rgba(0,0,0,0.055)"
        chip_hover = "rgba(255,255,255,0.16)" if dark else "rgba(0,0,0,0.09)"
        border = "rgba(255,255,255,0.16)" if dark else "rgba(60,60,66,0.14)"
        accent = "rgba(255,255,255,0.26)" if dark else "rgba(0,0,0,0.16)"
        # SmoothSlider 是 QPainter 画的自定义控件，不能用 QSS 的 rgba() 字符串：
        # QColor("rgba(...)") 在 PySide6 里是无效颜色。直接给带 alpha 的 QColor。
        track_q = QColor(255, 255, 255, 77) if dark else QColor(0, 0, 0, 46)
        fill_q = QColor(255, 255, 255, 255)
        handle_q = QColor(255, 255, 255) if dark else QColor(42, 42, 46)
        focus_q = QColor(255, 255, 255, 66) if dark else QColor(0, 0, 0, 41)

        self.setStyleSheet(f"""
            QLabel {{ color: {fg}; font-family: "Microsoft YaHei UI"; font-size: 12px; }}
            QPushButton {{
                color: {fg}; background: {chip}; border: 1px solid {border};
                border-radius: 8px; padding: 5px 14px; font-size: 12px;
            }}
            QPushButton:hover {{ background: {chip_hover}; }}
            QPushButton:checked {{ background: {accent}; border-color: {border}; }}
        """)
        self.lbl_contrast.setStyleSheet(f"color: {dim}; font-size: 9pt;")
        for slider in getattr(self, "sliders", {}).values():
            if isinstance(slider, SmoothSlider):
                slider.set_colors(track_q, fill_q, handle_q, focus_q)

    def _update_contrast(self) -> None:
        """实时算深/浅两套文字对比度。

        用配方而不是真渲染：色调只是把文字底下的亮度按 alpha 混一层，
        中心区的均值足够代表，渲染一次反而多 30ms。低于 4.5:1 变黄提醒
        ——那已经低于 WCAG AA 正文门槛。
        """
        backdrop = self._backdrop
        if backdrop is None:
            return
        img = backdrop.scaled(32, 32, Qt.IgnoreAspectRatio,
                              Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB32)
        tot = [0, 0, 0]
        n = 0
        for y in range(8, 24):
            for x in range(8, 24):
                c = QColor(img.pixel(x, y))
                tot[0] += c.red()
                tot[1] += c.green()
                tot[2] += c.blue()
                n += 1
        base = QColor(tot[0] // n, tot[1] // n, tot[2] // n)

        def mix(tint: tuple, alpha: float) -> QColor:
            a = alpha / 255.0
            return QColor(int(tint[0] * a + base.red() * (1 - a)),
                          int(tint[1] * a + base.green() * (1 - a)),
                          int(tint[2] * a + base.blue() * (1 - a)))

        style = self._style()
        c_dark = contrast(QColor(255, 255, 255), mix(style.dark_tint[:3], style.dark_tint[3]))
        c_light = contrast(QColor(18, 18, 20), mix(style.light_tint[:3], style.light_tint[3]))

        def fmt(v: float) -> str:
            return f"{v:.1f}:1" + ("（偏低）" if v < 4.5 else "")

        self.lbl_contrast.setText(f"文字对比度　深色 {fmt(c_dark)}　浅色 {fmt(c_light)}")
        warn = c_dark < 4.5 or c_light < 4.5
        self.lbl_contrast.setStyleSheet(
            "color:%s; font-size:9pt;" % ("#F2C14E" if warn else
                                          ("rgba(255,255,255,0.52)" if self._dark
                                           else "rgba(18,18,22,0.55)")))

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, ev) -> None:
        if self._glass is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        panel = QRectF(self._panel_rect())
        if self._shadow is not None:
            # 按目标矩形画，别用 QPointF：QImage 的 DPR < 1 时 QPainter 不会
            # 自动放大，直接按物理像素贴左上角会缩成四分之一（1.1.10–1.1.11
            # 拖滑块的半分辨率预览就踩了这个坑）。
            p.drawImage(QRectF(0, 0, self.width(), self.height()), self._shadow)
        p.drawImage(panel, self._glass)
        p.end()

    # ------------------------------------------------------------------ 事件
    def showEvent(self, ev) -> None:
        register_exclusion(self)
        self._refetch_backdrop()
        self._rebuild()
        if not self._live.isActive():
            self._live.start()
        super().showEvent(ev)

    def hideEvent(self, ev) -> None:
        self._live.stop()
        super().hideEvent(ev)

    def release_images(self) -> None:
        """把三张大图还掉（玻璃、投影、背景）。

        每份都是 470×566 上下的 32 位图（约 1MB，投影按 578×674 算更大），
        面板关掉后不再需要。分区是"每次展开重烘"，这里同理。
        """
        self._glass = None
        self._shadow = None
        self._backdrop = None
        self._live_thumb = None
        self._shadow_radius = -1

    def closeEvent(self, ev) -> None:
        self._cancel_preview()
        self._live.stop()
        self._apply_timer.stop()
        self.flush()
        unregister_exclusion(self)
        self.release_images()
        self.closed.emit()
        super().closeEvent(ev)

    def keyPressEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)


__all__ = ["SettingsPanel", "contrast", "rel_lum"]
