"""分区编辑器（M5）：在壁纸底图上拖框调区。

为什么是盖满整块屏幕的一层，而不是设置面板里的几个数字输入框：
分区的位置、大小、列数三件事本来就是"眼睛一看就知道对不对"的东西，
让人去填 x/y/宽/高，等于把布局从视觉问题降级成算术题。这里直接拖框，
松手自动吸到最近那条屏幕边，拖宽一格就是在加列。要加新的一区就点
工具栏上的「新建分区」，先放一个四列的空区再拖到想要的位置。

三个约定（都是和用户确认过的）：

1. **框是上限，不是尺寸**。玻璃永远按内容自适应（列 × 行 × 格子），
   只是不再超出框。所以空的分区不会撑成一大块空玻璃，框画大了也只是
   让这块分区"有地方可以长"。
2. **松手吸边**。离哪条屏幕边最近就吸哪条；离两条都近（角落）就吸角落，
   这样漾开档的吸口还能落在角上，和以前一样好看。
3. **编辑期间实时预览，点保存才落盘**。拖框的时候后面的分区跟着动，
   点取消全部还原 —— 不留半截配置给下一次启动踩。

置顶区可以移动、可以改列数，但不能删：它不是一个普通分区，是"拖进来就
收藏"的落点，删掉之后 `add_to_pinned` 会临时捏一个出来，反而更乱。
"""

from __future__ import annotations

import copy
import time

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .config import Config, ZoneConfig
from .panel import CELL_GAP, CELL_W, PAD, ZoneWindow

# 四角小方块的半边长：10 表示手柄是 20×20，比鼠标指针大一圈，好抓。
HANDLE = 10
# 离两条屏幕边的距离都小于这个值，就当成"角落"，吸到角落锚点。
SNAP_CORNER = 56
# 框的最小尺寸：一列 × 一行，再小就摆不下一个图标。
MIN_W = PAD * 2 + CELL_W
MIN_H = PAD * 2 + 70
# 旧版（M5 第一版）给老配置补框时，高度上多给了一行余量，数值就是这个。
# 现在补框改成"和玻璃一样大"了，这个常量只在打开编辑器时用来认领并清掉
# 那些旧值 —— 不然用户会一直看到白框比真区域高出一条。
LEGACY_AUTOFILL_H = 64

TOOLBAR_H = 60
# 属性卡从右上角挪到屏幕正中：宽一点装得下「贴左上角」这种标签和更舒展的
# 行距，也让人一眼落在画面中央、而不是被屏幕边缘切掉一角。
CARD_W = 352
CARD_H = 464
# 没选中任何方框时，屏幕正中那块提示卡的尺寸。
EMPTY_W = 392
EMPTY_H = 116

_CONTENT_CHOICES = [
    ("desktop-all", "桌面上的全部"),
    ("desktop-apps", "桌面上的应用"),
    ("desktop-docs", "桌面上的文档"),
    ("desktop-folders", "桌面上的文件夹"),
    ("folder", "指定文件夹…"),
]
_SORT_CHOICES = [("name", "按名称"), ("mtime", "按时间"), ("type", "按类型"), ("manual", "手动（拖拽）")]
_LABEL_CHOICES = [("always", "名字常显"), ("hover", "悬停才显示")]

# 锚点 → 人话。属性卡右上角那枚小标签就显示这个，让人知道
# "我把它拖到这儿，它到底吸在哪条边上"。
_ANCHOR_NAMES = {
    "top-left": "贴左上角",
    "top-center": "贴顶边居中",
    "top-right": "贴右上角",
    "bottom-left": "贴左下角",
    "bottom-center": "贴底边居中",
    "bottom-right": "贴右下角",
    "left": "贴左边",
    "right": "贴右边",
    "top": "贴顶边",
    "bottom": "贴底边",
}

# 选中框的"边缘流光"：一道亮弧沿框的四边绕圈跑。
# 帧间隔按 60fps 给，绕一圈 3.4 秒 —— 太快像加载动画，太慢又看不出在动。
BEAM_MS = 16
BEAM_PERIOD = 3.4
# 亮弧占整圈的比例。0.22 大约是"一眼能看到一段光"，又不至于半个框都在发光。
BEAM_SPAN = 0.22


class ZoneEditor(QWidget):
    """全屏拖框编辑器。信号只有两个：保存了、取消了。"""

    saved = Signal()
    cancelled = Signal()

    def __init__(self, cfg: Config, windows: dict[str, ZoneWindow] | None = None,
                 parent=None, save_path=None):
        super().__init__(parent)
        self._cfg = cfg
        # 保存到哪儿：正常情况就是 config.json；测试会传一个临时路径，
        # 免得"测一下保存"把用户真正的分区布局覆盖掉。
        self._save_path = save_path
        # 编辑的是一份深拷贝：点取消时把手里的扔掉就行，不用回滚磁盘。
        self._zones: list[ZoneConfig] = [copy.deepcopy(z) for z in cfg.zones]
        self._win_of: dict[int, ZoneWindow] = {}
        self._own_wins: list[ZoneWindow] = []
        self._sel = -1
        self._mode = ""
        self._grab = QPoint()
        self._orig = QRect()
        self._handle = -1
        # 边缘流光：选中框那圈光弧靠一个 60fps 的定时器转角度，
        # 只在有选中项时才跑（没选中就没有流光要看，白烧 CPU）。
        self._beam_t0 = time.perf_counter()
        self._beam = QTimer(self)
        self._beam.setInterval(BEAM_MS)
        self._beam.timeout.connect(self._tick_beam)

        for z in self._zones:
            w = (windows or {}).get(z.id)
            if w is not None:
                self._win_of[id(z)] = w

        # 老配置里没有框：第一次打开编辑器时按"现在长什么样"给每块分区补一个框。
        # 不补的话它们会全叠在左上角（都没框、又没窗口可问），根本没法拖。
        # 补出来的框**和玻璃一样大**：编辑层画的框就是"这块分区实际占多大地儿"，
        # 一进来就多出一截空边会让人以为框是写死的余量（以前多给一行，看着像 bug）。
        # 想给以后留位置，直接拖大就行 —— 框是上限，那是用户自己说了算的事。
        for z in self._zones:
            if z.box_w > 0 and z.box_h > 0:
                continue
            w = self._win_of.get(id(z))
            r = QRect(w.panel_global_rect()) if w is not None else self._default_rect(z)
            bw = max(MIN_W, r.width())
            bh = max(MIN_H, r.height())
            # 往屏幕里面夹，不往外面长：贴右/贴底的分区如果直接把宽高加上去，
            # 框会伸到屏幕外，右边的角拖不到（抓不住手柄），截图里也是被切掉一块。
            x = r.right() - bw + 1 if "right" in z.anchor else r.x()
            y = r.bottom() - bh + 1 if "bottom" in z.anchor else r.y()
            geo = w._work_area() if w is not None else self._work_area()
            x = max(geo.left(), min(x, geo.right() - bw + 1))
            y = max(geo.top(), min(y, geo.bottom() - bh + 1))
            z.box_x, z.box_y, z.box_w, z.box_h = x, y, bw, bh

        # 第一版编辑器给老配置补框时多留了一截（宽多半个格子、高多一行），
        # 那批框已经存进 config.json 了。这里认领并收回成玻璃实际大小 ——
        # 判据是"正好比玻璃多出那两组数字"，用户自己拖出来的框几乎不可能
        # 同时撞上；只撞一个方向也只收回那一个方向。
        for z in self._zones:
            self._heal_legacy_box(z)

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool |
                            Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setWindowTitle("编辑分区")
        geo = self._work_area()
        self.setGeometry(geo)

        self._dark = True
        self._build_ui()
        self._sync_ui()

    # ---------------------------------------------------------------- 屏幕
    def _work_area(self) -> QRect:
        scr = self.screen()
        if scr is None:
            from PySide6.QtGui import QGuiApplication
            scr = QGuiApplication.primaryScreen()
        if scr is None:
            return QRect(0, 0, 1920, 1080)
        return scr.availableGeometry()

    # ---------------------------------------------------------------- 界面
    def _build_ui(self) -> None:
        self._bar = QFrame(self)
        self._bar.setObjectName("bar")
        lay = QHBoxLayout(self._bar)
        lay.setContentsMargins(18, 0, 14, 0)
        lay.setSpacing(10)

        t = QLabel("编辑分区", self._bar)
        f = QFont("Microsoft YaHei UI", 13)
        f.setWeight(QFont.DemiBold)
        t.setFont(f)
        lay.addWidget(t)

        hint = QLabel("拖动方框移动 · 拖四角缩放 · Esc 取消", self._bar)
        hint.setObjectName("hint")
        hint.setFont(QFont("Microsoft YaHei UI", 9))
        lay.addWidget(hint)
        lay.addStretch(1)

        self._btn_add = QPushButton("新建分区", self._bar)
        self._btn_del = QPushButton("删除", self._bar)
        self._btn_cancel = QPushButton("取消", self._bar)
        self._btn_save = QPushButton("保存", self._bar)
        self._btn_save.setObjectName("primary")
        for b in (self._btn_add, self._btn_del, self._btn_cancel, self._btn_save):
            b.setFont(QFont("Microsoft YaHei UI", 9))
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(32)
            lay.addWidget(b)

        self._btn_add.clicked.connect(self._add_zone)
        self._btn_del.clicked.connect(self._delete_selected)
        self._btn_cancel.clicked.connect(self._cancel)
        self._btn_save.clicked.connect(self._save)

        self._card = QFrame(self)
        self._card.setObjectName("card")
        cl = QVBoxLayout(self._card)
        cl.setContentsMargins(22, 20, 22, 20)
        cl.setSpacing(12)

        # 头部：标题 + 右上角那枚"贴左上角"的小标签。标签让人一眼知道
        # 这块分区松手会吸到哪条边，不用去猜 anchor 这个英文键。
        head = QWidget(self._card)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        self._card_title = QLabel("分区属性", head)
        f2 = QFont("Microsoft YaHei UI", 12)
        f2.setWeight(QFont.DemiBold)
        self._card_title.setFont(f2)
        hl.addWidget(self._card_title)
        hl.addStretch(1)
        self._chip = QLabel("", head)
        self._chip.setObjectName("chip")
        self._chip.setFont(QFont("Microsoft YaHei UI", 8))
        hl.addWidget(self._chip)
        cl.addWidget(head)

        sep = QFrame(self._card)
        sep.setObjectName("sep")
        sep.setFixedHeight(1)
        cl.addWidget(sep)

        self._name = QLineEdit(self._card)
        self._name.setPlaceholderText("名字，比如「常用应用」")
        self._name.textEdited.connect(self._on_name)
        cl.addWidget(self._labeled("名称", self._name))

        self._content = QComboBox(self._card)
        for key, label in _CONTENT_CHOICES:
            self._content.addItem(label, key)
        self._content.currentIndexChanged.connect(self._on_content)
        cl.addWidget(self._labeled("显示什么", self._content))

        self._folder_row = QWidget(self._card)
        fr = QHBoxLayout(self._folder_row)
        fr.setContentsMargins(0, 0, 0, 0)
        fr.setSpacing(6)
        self._folder = QLineEdit(self._folder_row)
        self._folder.setPlaceholderText("选一个文件夹")
        self._folder.textEdited.connect(self._on_folder_text)
        self._folder_btn = QPushButton("选择…", self._folder_row)
        self._folder_btn.setObjectName("mini")
        self._folder_btn.setCursor(Qt.PointingHandCursor)
        self._folder_btn.clicked.connect(self._pick_folder)
        fr.addWidget(self._folder, 1)
        fr.addWidget(self._folder_btn, 0)
        cl.addWidget(self._labeled("文件夹", self._folder_row))

        self._cols = QSpinBox(self._card)
        self._cols.setRange(1, 8)
        self._cols.valueChanged.connect(self._on_cols)
        cl.addWidget(self._labeled("列数", self._cols))

        self._sort = QComboBox(self._card)
        for key, label in _SORT_CHOICES:
            self._sort.addItem(label, key)
        self._sort.currentIndexChanged.connect(self._on_sort)
        cl.addWidget(self._labeled("排序", self._sort))

        self._label_mode = QComboBox(self._card)
        for key, label in _LABEL_CHOICES:
            self._label_mode.addItem(label, key)
        self._label_mode.currentIndexChanged.connect(self._on_label_mode)
        cl.addWidget(self._labeled("名字", self._label_mode))

        self._note = QLabel("", self._card)
        self._note.setWordWrap(True)
        self._note.setObjectName("note")
        self._note.setFont(QFont("Microsoft YaHei UI", 9))
        cl.addWidget(self._note)
        cl.addStretch(1)

        # 空态：屏幕正中一块同理的小卡，不用一整行白字压在桌面上。
        self._empty = QFrame(self)
        self._empty.setObjectName("empty")
        el = QVBoxLayout(self._empty)
        el.setContentsMargins(26, 24, 26, 24)
        el.setSpacing(8)
        e1 = QLabel("还没有选中分区", self._empty)
        e1.setObjectName("emptyTitle")
        e1.setAlignment(Qt.AlignCenter)
        e1.setFont(QFont("Microsoft YaHei UI", 12))
        e2 = QLabel("点一个方框看它的设置\n想加一个就点上面的「新建分区」", self._empty)
        e2.setObjectName("emptyHint")
        e2.setAlignment(Qt.AlignCenter)
        e2.setFont(QFont("Microsoft YaHei UI", 9))
        el.addStretch(1)
        el.addWidget(e1)
        el.addWidget(e2)
        el.addStretch(1)
        # 空态只是"告诉你在哪儿点"，不是一块要接鼠标的板子：
        # 压上去的点击要能穿到编辑层，照样能选中它后面的方框。
        self._empty.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        for child in self._empty.findChildren(QWidget):
            child.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self._apply_theme()

    def _labeled(self, text: str, w: QWidget) -> QWidget:
        box = QWidget(self._card)
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        lab = QLabel(text, box)
        lab.setObjectName("field")
        lab.setFont(QFont("Microsoft YaHei UI", 8))
        v.addWidget(lab)
        v.addWidget(w)
        return box

    def _apply_theme(self) -> None:
        dark = self._dark
        bg = "rgba(24,25,30,242)" if dark else "rgba(252,252,254,246)"
        bg2 = "rgba(38,40,47,242)" if dark else "rgba(255,255,255,250)"
        fg = "#f3f4f7" if dark else "#17181c"
        dim = "rgba(233,235,241,148)" if dark else "rgba(38,39,44,132)"
        faint = "rgba(233,235,241,96)" if dark else "rgba(38,39,44,88)"
        line = "rgba(255,255,255,34)" if dark else "rgba(0,0,0,22)"
        field = "rgba(255,255,255,16)" if dark else "rgba(255,255,255,214)"
        field_hover = "rgba(255,255,255,26)" if dark else "rgba(255,255,255,240)"
        btn = "rgba(255,255,255,20)" if dark else "rgba(255,255,255,214)"
        btn_hover = "rgba(255,255,255,36)" if dark else "rgba(0,0,0,14)"
        self.setStyleSheet(f"""
            QFrame#bar, QFrame#card {{
                background: {bg};
                border: 1px solid {line};
                border-radius: 18px;
            }}
            QFrame#empty {{
                background: {bg};
                border: 1px dashed {"rgba(255,255,255,56)" if dark else "rgba(0,0,0,40)"};
                border-radius: 18px;
            }}
            QLabel {{ color: {fg}; background: transparent; }}
            QLabel#hint {{ color: {faint}; }}
            QLabel#field {{ color: {dim}; }}
            QLabel#note {{ color: {faint}; }}
            QLabel#emptyTitle {{ color: {fg}; }}
            QLabel#emptyHint {{ color: {dim}; }}
            QLabel#chip {{
                color: {"rgba(150,196,255,235)" if dark else "rgba(38,96,190,235)"};
                background: {"rgba(96,156,255,34)" if dark else "rgba(78,136,232,26)"};
                border: none;
                border-radius: 8px;
                padding: 3px 9px;
            }}
            QFrame#sep {{ background: {line}; border: none; }}
            QLineEdit, QComboBox, QSpinBox {{
                background: {field};
                color: {fg};
                border: 1px solid {line};
                border-radius: 9px;
                padding: 6px 9px;
                min-height: 21px;
                selection-background-color: #3f7ff0;
            }}
            QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{ background: {field_hover}; }}
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
                border: 1px solid {"rgba(120,168,255,190)" if dark else "rgba(63,127,240,170)"};
                background: {field_hover};
            }}
            QComboBox::drop-down {{ border: none; width: 22px; }}
            QComboBox QAbstractItemView {{
                background: {bg2};
                color: {fg};
                border: 1px solid {line};
                border-radius: 10px;
                padding: 4px;
                selection-background-color: #3f7ff0;
                outline: none;
            }}
            QSpinBox::up-button, QSpinBox::down-button {{
                width: 16px; border: none; background: transparent;
            }}
            QPushButton {{
                background: {btn};
                color: {fg};
                border: 1px solid {line};
                border-radius: 10px;
                padding: 6px 16px;
                min-height: 20px;
            }}
            QPushButton:hover {{ background: {btn_hover}; }}
            QPushButton:pressed {{ background: {"rgba(255,255,255,14)" if dark else "rgba(0,0,0,24)"}; }}
            QPushButton#primary {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                            stop:0 #5b95f6, stop:1 #3b74e6);
                color: #ffffff;
                border: 1px solid {"rgba(255,255,255,52)" if dark else "rgba(0,0,0,18)"};
            }}
            QPushButton#primary:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                            stop:0 #6ba1fb, stop:1 #4a80ec);
            }}
            QPushButton#primary:pressed {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                            stop:0 #4a80ec, stop:1 #3568d4);
            }}
            QPushButton#mini {{ padding: 6px 12px; }}
            QPushButton:disabled {{ color: {faint}; background: transparent; }}
        """)
        self.update()

    def resizeEvent(self, ev) -> None:  # noqa: N802
        w, h = self.width(), self.height()
        self._bar.setGeometry(16, 16, max(320, w - 32), TOOLBAR_H)
        # 属性卡摆在屏幕正中。原来贴右上角，右边被屏幕边缘切掉一角、
        # 视觉重心也偏；居中之后眼睛落在画面中央，拖框时不用来回扭头。
        self._card.setGeometry(max(16, (w - CARD_W) // 2), max(16, (h - CARD_H) // 2),
                               CARD_W, CARD_H)
        self._empty.setGeometry(max(0, (w - EMPTY_W) // 2), max(0, (h - EMPTY_H) // 2 - 20),
                                EMPTY_W, EMPTY_H)
        super().resizeEvent(ev)

    # ---------------------------------------------------------------- 几何
    def _default_rect(self, z: ZoneConfig) -> QRect:
        """没有窗口可问时，按锚点估一个框（只有离屏测试会走到）。"""
        geo = self._work_area()
        cols = max(1, min(8, z.columns))
        w = PAD * 2 + cols * CELL_W + (cols - 1) * CELL_GAP
        h = PAD * 2 + 70 * 2 + 10 + 30
        if z.anchor.endswith("right"):
            x = geo.right() - w + 1
        elif z.anchor.endswith("center"):
            x = geo.center().x() - w // 2
        else:
            x = geo.left()
        y = geo.bottom() - h + 1 if z.anchor.startswith("bottom") else geo.top()
        return QRect(x, y, w, h)

    def _rect_of(self, z: ZoneConfig) -> QRect:
        """这块分区被允许长到多大（用户画的框）。

        注意它不等于"玻璃现在多大"：框是上限，内容少的时候玻璃会短一截。
        画面上那条白框量的是**玻璃的实际范围**（`_frame_of`），框多出来的
        那部分只用一条很淡的细线示意 —— 否则一打开编辑器，白框比桌面上的
        分区大出一条，看着就像对不上。
        """
        if z.box_w > 0 and z.box_h > 0:
            return QRect(int(z.box_x), int(z.box_y), int(z.box_w), int(z.box_h))
        w = self._win_of.get(id(z))
        if w is not None:
            return QRect(w.panel_global_rect())
        return QRect(0, 0, MIN_W, MIN_H)

    def _frame_of(self, z: ZoneConfig) -> QRect:
        """玻璃**现在**的实际范围（屏幕上看得见的那块）。

        有真窗口就问它 —— 这才是用户在外面对着的那块区域，白框必须和它重合。
        没有窗口（离屏测试 / 刚捏出来还没算几何）就退回框。
        """
        w = self._win_of.get(id(z))
        if w is not None:
            r = QRect(w.panel_global_rect())
            if r.width() > 0 and r.height() > 0:
                return r
        return self._rect_of(z)

    def _heal_legacy_box(self, z: ZoneConfig) -> None:
        """收回旧版补框多留的那一截。

        第一版编辑器给老配置补框时，宽多给半个格子、高多给一行；那批框已经
        随保存写进 config.json 了，光改补框逻辑救不回来 —— 用户会一直看到
        白框比真区域高出一条。

        判据是"正好比玻璃多出那两组数字"。用户自己拖出来的框极少同时撞上，
        而且只撞一个方向就只收回那一个方向，宁可漏判也不乱改。
        """
        w = self._win_of.get(id(z))
        if w is None:
            return
        r = QRect(w.panel_global_rect())
        if r.width() <= 0 or r.height() <= 0:
            return
        gw, gh = r.width(), r.height()
        changed = False
        if z.box_w == gw + CELL_W // 2:
            right = z.box_x + z.box_w - 1 if "right" in z.anchor else None
            z.box_w = gw
            if right is not None:
                z.box_x = right - gw + 1
            changed = True
        if z.box_h == gh + LEGACY_AUTOFILL_H:
            bottom = z.box_y + z.box_h - 1 if "bottom" in z.anchor else None
            z.box_h = gh
            if bottom is not None:
                z.box_y = bottom - gh + 1
            changed = True
        if changed:
            self._push(z)

    def _push(self, z: ZoneConfig) -> None:
        """把框写回配置对象，并让背后的真分区立刻跟着动（实时预览）。"""
        w = self._win_of.get(id(z))
        if w is None:
            return
        c = w.cfg
        c.anchor = z.anchor
        c.box_x, c.box_y = int(z.box_x), int(z.box_y)
        c.box_w, c.box_h = int(z.box_w), int(z.box_h)
        c.columns = int(z.columns)
        w._compute_geometry()

    def _snap(self, z: ZoneConfig) -> None:
        """松手吸边：离哪条近吸哪条，两条都近就吸角落。"""
        geo = self._work_area()
        m = max(0, int(z.margin))
        r = QRect(int(z.box_x), int(z.box_y), max(MIN_W, int(z.box_w)), max(MIN_H, int(z.box_h)))
        r.moveLeft(max(geo.left() + m, min(r.left(), geo.right() - m - r.width() + 1)))
        r.moveTop(max(geo.top() + m, min(r.top(), geo.bottom() - m - r.height() + 1)))

        # 距"工作区边缘 + margin"有多远：margin 是老模型就有的，玻璃不贴死屏幕边。
        dl = r.left() - (geo.left() + m)
        dr = (geo.right() - m) - r.right()
        dt = r.top() - (geo.top() + m)
        db = (geo.bottom() - m) - r.bottom()
        near_v, near_h = min(dl, dr) <= SNAP_CORNER, min(dt, db) <= SNAP_CORNER
        v = "left" if dl <= dr else "right"
        h = "top" if dt <= db else "bottom"
        if near_v and near_h:
            z.anchor = f"{h}-{v}"
        elif min(dl, dr) <= min(dt, db):
            z.anchor = v
        else:
            z.anchor = h

        # 框本身也贴到吸住的那条边上：编辑器画出来的框和真正长出来的玻璃
        # 必须是同一个位置。只改 anchor 不改框的话，会出现"框停在屏幕中间、
        # 玻璃却贴在屏幕边上"的错位，用户根本对不上自己拖的是哪块。
        if "left" in z.anchor:
            r.moveLeft(geo.left() + m)
        elif "right" in z.anchor:
            r.moveRight(geo.right() - m)
        if "top" in z.anchor:
            r.moveTop(geo.top() + m)
        elif "bottom" in z.anchor:
            r.moveBottom(geo.bottom() - m)

        z.box_x, z.box_y, z.box_w, z.box_h = r.x(), r.y(), r.width(), r.height()
        # 注意：这里**不能**把框改成玻璃的实际大小。框是"上限"，用户拖多大就留多大——
        # 拖大是为了以后多了图标还放得下。把框缩到玻璃大小等于把这份余量删掉，
        # 下次多出两个图标立刻就得再进来拖一次。
        self._push(z)

    # ---------------------------------------------------------------- 交互
    def _hit_box(self, pos: QPoint) -> int:
        for i in range(len(self._zones) - 1, -1, -1):
            if self._rect_of(self._zones[i]).contains(pos):
                return i
        return -1

    def _hit_handle(self, pos: QPoint) -> int:
        if not (0 <= self._sel < len(self._zones)):
            return -1
        r = self._rect_of(self._zones[self._sel])
        pts = [r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()]
        for i, pt in enumerate(pts):
            if abs(pos.x() - pt.x()) <= HANDLE and abs(pos.y() - pt.y()) <= HANDLE:
                return i
        return -1

    def _over_ui(self, pos: QPoint) -> bool:
        """落点是否压在工具栏 / 属性卡上。

        这两块是浮在编辑层上面的普通控件，鼠标按在它们身上时事件会冒泡到
        编辑器自己（QFrame 默认不接鼠标），于是"点属性卡的空白处"会被当成
        "点了编辑层的空白处"（那会取消选中，看着像卡片把选中弄丢了）。
        属性卡现在摆在屏幕正中，这坑踩到的人会很多。

        中间那句空态提示不算：它只是一行字，压上去照样能点到后面的方框（见
        `_build_ui()` 里给它设的 WA_TransparentForMouseEvents）。
        """
        for w in (self._bar, self._card):
            if w is not None and w.isVisibleTo(self) and w.geometry().contains(pos):
                return True
        return False

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() != Qt.LeftButton:
            return
        pos = ev.position().toPoint()
        if self._over_ui(pos):
            self._mode = ""
            return
        if self._sel >= 0:
            h = self._hit_handle(pos)
            if h >= 0:
                self._mode = "size"
                self._handle = h
                self._grab = pos
                self._orig = QRect(self._rect_of(self._zones[self._sel]))
                return
        i = self._hit_box(pos)
        if i >= 0:
            self._select(i)
            self._mode = "move"
            self._grab = pos
            self._orig = QRect(self._rect_of(self._zones[i]))
            return
        # 点空白处只是取消选中。以前这里还能按住拖出一个新分区，
        # 但"拖出一个框"和点「新建分区」做的是同一件事，两套入口反而让人
        # 犹豫该用哪个（何况拖出来的框还得再调一次位置）。新建统一走按钮。
        self._select(-1)
        self._mode = ""

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        pos = ev.position().toPoint()
        if self._mode == "move" and 0 <= self._sel < len(self._zones):
            z = self._zones[self._sel]
            r = QRect(self._orig).translated(pos - self._grab)
            z.box_x, z.box_y = r.x(), r.y()
            z.box_w, z.box_h = r.width(), r.height()
            self._push(z)
            self.update()
            return
        if self._mode == "size" and 0 <= self._sel < len(self._zones):
            z = self._zones[self._sel]
            r = QRect(self._orig)
            dx, dy = pos.x() - self._grab.x(), pos.y() - self._grab.y()
            if self._handle in (0, 2):          # 左边
                r.setLeft(min(r.left() + dx, r.right() - MIN_W))
            if self._handle in (1, 3):          # 右边
                r.setRight(max(r.right() + dx, r.left() + MIN_W))
            if self._handle in (0, 1):          # 上边
                r.setTop(min(r.top() + dy, r.bottom() - MIN_H))
            if self._handle in (2, 3):          # 下边
                r.setBottom(max(r.bottom() + dy, r.top() + MIN_H))
            z.box_x, z.box_y, z.box_w, z.box_h = r.x(), r.y(), r.width(), r.height()
            self._push(z)
            self.update()
            return
        # 悬停在手柄上时换个指针，让人知道这里能拉
        if self._hit_handle(pos) >= 0:
            self.setCursor(Qt.SizeFDiagCursor)
        elif self._hit_box(pos) >= 0:
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if ev.button() != Qt.LeftButton:
            return
        mode = self._mode
        self._mode = ""
        if mode in ("move", "size") and 0 <= self._sel < len(self._zones):
            self._snap(self._zones[self._sel])
            self._sync_ui()
            self.update()
            return

    def keyPressEvent(self, ev) -> None:  # noqa: N802
        if ev.key() == Qt.Key_Escape:
            self._cancel()
            return
        if ev.key() == Qt.Key_Delete and self._sel >= 0:
            self._delete_selected()
            return
        if ev.key() == Qt.Key_S and ev.modifiers() & Qt.ControlModifier:
            self._save()
            return
        super().keyPressEvent(ev)

    # ---------------------------------------------------------------- 动作
    def _new_id(self) -> str:
        used = {z.id for z in self._zones}
        i = 1
        while f"zone{i}" in used:
            i += 1
        return f"zone{i}"

    def _ensure_preview(self, z: ZoneConfig) -> None:
        """给新分区捏一块真玻璃，让它立刻有预览（保存后由主程序正式重建）。"""
        if id(z) in self._win_of:
            return
        w = ZoneWindow(z, self._cfg)
        w.set_click_through(True)
        w.show_zone()
        self._win_of[id(z)] = w
        self._own_wins.append(w)
        self.raise_()

    def _add_zone(self) -> None:
        geo = self._work_area()
        cw, ch = CELL_W, 70
        r = QRect(0, 0, PAD * 2 + cw * 4 + CELL_GAP * 3, PAD * 2 + ch * 2 + 10 + 30)
        r.moveCenter(geo.center())
        z = ZoneConfig(id=self._new_id(), title="新分区", source="desktop", kind="all",
                       anchor="left", columns=4, margin=12, label_mode="always")
        z.box_x, z.box_y, z.box_w, z.box_h = r.x(), r.y(), r.width(), r.height()
        self._zones.append(z)
        self._ensure_preview(z)
        self._snap(z)
        self._select(len(self._zones) - 1)

    def _delete_selected(self) -> None:
        if not (0 <= self._sel < len(self._zones)):
            return
        z = self._zones[self._sel]
        if z.source == "pinned":
            self._note.setText("置顶区是「拖进来就收藏」的落点，不能删。可以移动、可以改列数。")
            return
        w = self._win_of.pop(id(z), None)
        if w is not None:
            try:
                w.close()
            except RuntimeError:
                pass
        self._zones.pop(self._sel)
        self._sel = -1
        self._sync_ui()
        self._beam_reset()
        self.update()

    def _select(self, i: int) -> None:
        # 只在"选中项真的换了"的时候让流光从头跑。否则每次点同一个框
        # （拖拽按下也算一次）光弧都会跳回起点，看着像卡了一下。
        changed = i != self._sel
        self._sel = i
        self._sync_ui()
        if changed:
            self._beam_reset()
        self.update()

    # ------------------------------------------------------------ 边缘流光
    def _beam_reset(self) -> None:
        """选中变了就把光弧从头跑；没选中就让定时器停下。"""
        self._beam_t0 = time.perf_counter()
        if 0 <= self._sel < len(self._zones):
            if not self._beam.isActive():
                self._beam.start()
        else:
            self._beam.stop()

    def _tick_beam(self) -> None:
        if not self.isVisible() or not (0 <= self._sel < len(self._zones)):
            self._beam.stop()
            return
        # 只重画选中框那一圈（外扩 20px 给流光和手柄留位置）。
        # 全屏重绘一帧要 9~12ms，只刷这一块只要 1ms 出头 —— 这是个
        # 60fps 的常驻动画，省下来的每一毫秒都是电池。
        r = QRect(self._rect_of(self._zones[self._sel]))
        self.update(r.adjusted(-20, -20, 20, 20))

    def _beam_phase(self) -> float:
        return ((time.perf_counter() - self._beam_t0) / BEAM_PERIOD) % 1.0

    def _paint_beam(self, p: QPainter, r: QRectF, accent: QColor) -> None:
        """沿框边跑的一道亮弧（Border Beam）。

        做法：把框当成一条圆角矩形路径，用一支"圆锥渐变画笔"描它 ——
        渐变的颜色排布让整圈里只有一小段是亮的，然后把这支画笔慢慢转，
        亮的那段就顺着边跑。比起"按周长算位置再逐段画弧"，这样在圆角处
        天然连续，不用拼接也不会在拐角露出接头。
        """
        ang = -self._beam_phase() * 360.0
        cx, cy = r.center().x(), r.center().y()
        head = 1.0 - BEAM_SPAN

        def make(peak: int) -> QConicalGradient:
            g = QConicalGradient(cx, cy, ang)
            g.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
            g.setColorAt(head, QColor(accent.red(), accent.green(), accent.blue(), 0))
            g.setColorAt(head + BEAM_SPAN * 0.45,
                         QColor(accent.red(), accent.green(), accent.blue(), int(peak * 0.35)))
            g.setColorAt(head + BEAM_SPAN * 0.82,
                         QColor(255, 255, 255, int(peak * 0.85)))
            g.setColorAt(min(0.999, head + BEAM_SPAN * 0.95),
                         QColor(255, 255, 255, peak))
            g.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
            return g

        path = QPainterPath()
        path.addRoundedRect(r, 18, 18)
        p.setBrush(Qt.NoBrush)
        # 外面一圈宽的当柔光，里面一道窄的当"灯芯"，两笔叠起来才有光的样子。
        p.setPen(QPen(QBrush(make(56)), 9.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        p.setPen(QPen(QBrush(make(255)), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)

    def _save(self) -> None:
        out = copy.deepcopy(self._cfg)
        out.zones = [copy.deepcopy(z) for z in self._zones]
        if self._save_path is not None:
            out.save(self._save_path)
        else:
            out.save()
        self.saved.emit()
        self.close()

    def _cancel(self) -> None:
        self.cancelled.emit()
        self.close()

    # ---------------------------------------------------------------- 属性
    def _cur(self) -> ZoneConfig | None:
        if 0 <= self._sel < len(self._zones):
            return self._zones[self._sel]
        return None

    def _sync_ui(self) -> None:
        z = self._cur()
        has = z is not None
        self._card.setVisible(has)
        self._empty.setVisible(not has)
        self._btn_del.setEnabled(has and z.source != "pinned")
        if not has:
            return
        self._chip.setText(_ANCHOR_NAMES.get(z.anchor, z.anchor))
        self._name.blockSignals(True)
        self._name.setText(z.title)
        self._name.blockSignals(False)

        key = "folder" if z.source == "folder" else f"desktop-{z.kind}"
        idx = max(0, [k for k, _ in _CONTENT_CHOICES].index(key) if key in [k for k, _ in _CONTENT_CHOICES] else 0)
        self._content.blockSignals(True)
        self._content.setCurrentIndex(idx)
        self._content.blockSignals(False)
        self._folder_row.setVisible(z.source == "folder")
        self._folder.blockSignals(True)
        self._folder.setText(z.folder or "")
        self._folder.blockSignals(False)

        self._cols.blockSignals(True)
        self._cols.setValue(max(1, min(8, self._cols_for(z))))
        self._cols.blockSignals(False)
        sm = [k for k, _ in _SORT_CHOICES]
        self._sort.blockSignals(True)
        self._sort.setCurrentIndex(sm.index(z.sort) if z.sort in sm else 0)
        self._sort.blockSignals(False)
        lm = [k for k, _ in _LABEL_CHOICES]
        self._label_mode.blockSignals(True)
        self._label_mode.setCurrentIndex(lm.index(z.label_mode) if z.label_mode in lm else 0)
        self._label_mode.blockSignals(False)
        self._note.setText("置顶区不能删，但可以移动、改列数。" if z.source == "pinned" else "")

    def _cols_for(self, z: ZoneConfig) -> int:
        w = self._win_of.get(id(z))
        if w is not None:
            return w._grid()[0]
        if z.box_w > 0:
            return max(1, min(8, int((z.box_w - PAD * 2 + CELL_GAP) // (CELL_W + CELL_GAP))))
        return max(1, min(8, z.columns))

    def _on_name(self, text: str) -> None:
        z = self._cur()
        if z is None:
            return
        z.title = text.strip() or "分区"
        self.update()

    def _on_content(self, _idx: int) -> None:
        z = self._cur()
        if z is None:
            return
        key = self._content.currentData()
        if key == "folder":
            z.source = "folder"
            z.folder = z.folder or ""
        else:
            z.source = "desktop"
            z.kind = key.split("-", 1)[1]
        self._folder_row.setVisible(z.source == "folder")
        w = self._win_of.get(id(z))
        if w is not None:
            w.cfg.source = z.source
            w.cfg.kind = z.kind
            w.cfg.folder = z.folder
            w.reload_entries()
            w._compute_geometry()
        self._sync_ui()
        self.update()

    def _on_folder_text(self, text: str) -> None:
        z = self._cur()
        if z is None:
            return
        z.folder = text.strip()
        w = self._win_of.get(id(z))
        if w is not None:
            w.cfg.folder = z.folder
        self._sync_ui()

    def _pick_folder(self) -> None:
        z = self._cur()
        if z is None:
            return
        d = QFileDialog.getExistingDirectory(self, "选择要显示的文件夹", z.folder or "")
        if d:
            z.folder = d
            z.source = "folder"
            w = self._win_of.get(id(z))
            if w is not None:
                w.cfg.folder = d
                w.cfg.source = "folder"
                w.reload_entries()
                w._compute_geometry()
            self._sync_ui()
            self.update()

    def _on_cols(self, n: int) -> None:
        z = self._cur()
        if z is None:
            return
        z.columns = int(n)
        # 列数是"框有多宽"的另一种说法：改列数就把框宽拉到刚好放得下这么多列。
        # 框高不动 —— 高度留着余量，以后多一行图标不用再进来拖。
        z.box_w = int(PAD * 2 + n * CELL_W + (n - 1) * CELL_GAP)
        self._push(z)
        self.update()

    def _on_sort(self, _i: int) -> None:
        z = self._cur()
        if z is None:
            return
        z.sort = self._sort.currentData()
        w = self._win_of.get(id(z))
        if w is not None:
            w.cfg.sort = z.sort
            w.reload_entries()
            w._compute_geometry()

    def _on_label_mode(self, _i: int) -> None:
        z = self._cur()
        if z is None:
            return
        z.label_mode = self._label_mode.currentData()
        w = self._win_of.get(id(z))
        if w is not None:
            w.cfg.label_mode = z.label_mode
            w._compute_geometry()

    # ---------------------------------------------------------------- 绘制
    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        w, h = self.width(), self.height()

        # 整屏压一层暗色（浅色主题压一层奶白）：既把桌面推远、让方框读得清，
        # 又顺便把四周压得更暗一点（vignette），视线自然收到中间来。
        scrim = QColor(8, 9, 12, 96) if self._dark else QColor(250, 250, 252, 118)
        p.fillRect(self.rect(), scrim)
        vig = QLinearGradient(QPointF(0, 0), QPointF(0, h))
        if self._dark:
            vig.setColorAt(0.0, QColor(0, 0, 0, 76))
            vig.setColorAt(0.42, QColor(0, 0, 0, 0))
            vig.setColorAt(1.0, QColor(0, 0, 0, 62))
        else:
            vig.setColorAt(0.0, QColor(255, 255, 255, 54))
            vig.setColorAt(0.42, QColor(255, 255, 255, 0))
            vig.setColorAt(1.0, QColor(120, 124, 136, 40))
        p.fillRect(self.rect(), vig)

        accent = QColor(96, 158, 255)
        for i, z in enumerate(self._zones):
            # 白框量的是**玻璃现在的实际范围**（桌面上看得见的那块），不是"上限"框。
            # 两者经常不一样：内容少的时候玻璃比框短一截。以前直接画上限，框就比
            # 真区域多出一条空边，看着像对不上（用户就是这么发现的）。
            frame = QRect(self._frame_of(z))
            limit = QRect(self._rect_of(z))
            r = QRectF(frame).adjusted(0.5, 0.5, -0.5, -0.5)
            sel = i == self._sel
            if limit != frame:
                # 剩下的余量用一条很淡的细线示意："还能长这么大"，但不去和白框抢。
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(255, 255, 255, 74 if sel else 40) if self._dark
                              else QColor(0, 0, 0, 58 if sel else 30), 1.0))
                p.drawRoundedRect(QRectF(limit).adjusted(0.5, 0.5, -0.5, -0.5), 18, 18)
            if sel:
                # 选中的框**不描边**：既不是虚线也不是蓝框，只留和别的框一样的
                # 一层极淡底色，边框完全交给下面那道绕圈的光弧去"照亮"。
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 20) if self._dark else QColor(255, 255, 255, 124))
            else:
                # 没选中的框只是一条很轻的实线，别用虚线 —— 一屏虚线像
                # 设计稿的占位框，看着毛躁。
                p.setBrush(QColor(255, 255, 255, 14) if self._dark else QColor(255, 255, 255, 118))
                p.setPen(QPen(QColor(255, 255, 255, 74) if self._dark else QColor(0, 0, 0, 58),
                              1.0, Qt.SolidLine))
            p.drawRoundedRect(r, 18, 18)
            if sel:
                self._paint_beam(p, r, accent)

            # 标题小牌子：圆角胶囊 + 一点描边，标题长了自动省略。
            p.setFont(QFont("Microsoft YaHei UI", 9))
            fm = p.fontMetrics()
            label = z.title or z.id
            tw = max(28, min(int(r.width()) - 20, fm.horizontalAdvance(label) + 20))
            chip = QRectF(r.left() + 10, r.top() + 10, tw, 24)
            p.setPen(QPen(QColor(255, 255, 255, 30) if self._dark else QColor(0, 0, 0, 20), 1.0))
            p.setBrush(QColor(18, 20, 26, 214) if self._dark else QColor(252, 252, 254, 232))
            p.drawRoundedRect(chip, 9, 9)
            p.setPen(QColor(246, 247, 250) if self._dark else QColor(22, 23, 27))
            p.drawText(chip.adjusted(10, 0, -10, 0), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(label, Qt.ElideRight, int(chip.width()) - 20))

            if sel:
                # 四角手柄画成小圆点：白心 + 一圈深色细边，随便压在什么壁纸上
                # 都看得见，但不去和那道流光抢视觉。
                # 手柄跟着**上限框**走（拖它改的是上限），玻璃比框短的时候中间
                # 那条淡细线就是手柄此刻的边界，不会让人误以为拖的是白框。
                lr = QRectF(limit).adjusted(0.5, 0.5, -0.5, -0.5)
                for pt in (lr.topLeft(), lr.topRight(), lr.bottomLeft(), lr.bottomRight()):
                    c = QPointF(pt)
                    p.setPen(QPen(QColor(12, 14, 20, 150), 1.0))
                    p.setBrush(QColor(255, 255, 255, 246))
                    p.drawEllipse(c, HANDLE * 0.62, HANDLE * 0.62)

        p.end()

    def showEvent(self, ev) -> None:  # noqa: N802
        super().showEvent(ev)
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.OtherFocusReason)
        self._beam_reset()

    def hideEvent(self, ev) -> None:  # noqa: N802
        # 藏起来就别再每 16ms 叫醒一次；重新显示时 showEvent 会把它接着跑起来。
        self._beam.stop()
        super().hideEvent(ev)

    def closeEvent(self, ev) -> None:  # noqa: N802
        self._beam.stop()
        for w in list(self._own_wins):
            try:
                w.close()
            except RuntimeError:
                pass
        self._own_wins.clear()
        self._win_of.clear()
        super().closeEvent(ev)
