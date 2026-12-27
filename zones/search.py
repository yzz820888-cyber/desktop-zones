"""搜索浮窗：最上方居中的一片玻璃。

为什么是单独一片玻璃，而不是塞进某个分区：
- 分区是"贴边的抽屉"，鼠标扫到屏幕边缘才会出来；搜索是"随时叫出来"的东西，
  两者的出现条件正好相反。把搜索塞进分区，等于要先找到鼠标，再找输入框。
- 分区面板在不该点的时候是整窗穿透的，而搜索必须能拿键盘焦点、能打字。

多屏：跟着鼠标走，用户在哪块屏上按热键，就在哪块屏的最上方居中出现。
"只认主屏"是常见的多屏 bug —— 第二块屏上的用户按完热键什么也看不见，
会以为程序没反应。默认锚定主屏只是为了在没有鼠标位置时有个确定答案。
"""

from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QImage,
                           QLinearGradient, QPainter, QPalette, QPen, QRegion)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLineEdit, QMenu, QWidget

from . import theme as theme_mod
from . import motion, win32
from .genie import GENIE_STYLE, GenieMesh, smoothstep
from .glass import squircle_path
from .liquid import render_liquid, style_from_config
from .panel import (ICONS, PAD, SHADOW_PAD, Spring, cached_shadow, classify,
                    glass_front_path, grab_backdrop, register_exclusion,
                    unregister_exclusion)
from .seen import SEEN

# ------------------------------------------------------------------ 尺寸
PANEL_W = 640
FIELD_H = 48             # 输入框那一条的高度（含它的圆角底）
GAP = 8                  # 输入条与结果之间
ROW_H = 44               # 每条结果的高度
VISIBLE_ROWS = 7         # 一屏最多几条；多了就滚动
SCROLL_RESPONSE = 0.26   # 滚动弹簧的响应时间（秒）：跟手、又不至于抖
SCROLL_ROWS_PER_NOTCH = 3.0  # 滚轮一格走几行（触控板的细小增量按比例折成行）
HINT_H = 24              # 底部按键提示
PANEL_H = PAD * 2 + FIELD_H + GAP + VISIBLE_ROWS * ROW_H + HINT_H
SEARCH_GAP = 64          # 面板顶边离工作区顶边的距离
TRIGGER_H = 12           # 贴顶触发带的高度（鼠标扫到屏幕顶部正中就唤出）
# 进场/退场不再是"整体平移"，改成 macOS 神灯（genie）：整窗先拍成一张静态图，
# 沿 Y 轴切条压进下面这个"dock 图标"大小的目标矩形（算法见 zones/genie.py）。
#
# 目标必须留在窗口内部：窗口只有面板 + 四周 54px 的投影留白，把目标放到屏幕
# 最上沿（y=0）就出了窗口，网格画过去会被窗口自己的边裁掉。所以目标贴在玻璃
# 正上方那条留白里 —— 视觉上就是"玻璃被吸进顶边正中的一小块"，再 `hide()` 时
# 只剩那一小块消失，比整块 640×428 突然不见柔和得多。
GENIE_TARGET_W = 148
GENIE_TARGET_H = 30
ICON_PX = 26             # 结果行里的图标边长
MAX_RESULTS = 60         # 最多记多少条；再多用户也是在瞎打
LIVE_MS = 1000           # 背景刷新（和别的玻璃一样 1Hz + 指纹）

KIND_LABEL = {"apps": "应用", "docs": "文档", "folders": "文件夹"}

# ------------------------------------------------------------------ 拼音
# 拼音表是自己带的（`zones/pinyin.py`），不装第三方库：pypinyin 常驻 54MB，
# 而这里只需要知道"桌面上这些名字里的字念什么"（见 `zones/pinyin.py` 的说明）。
from . import pinyin as pinyin_mod

_PY_CACHE: dict[str, tuple[str, str]] = {}
_MAX_VARIANTS = 8        # 多音字展开的上限；再多名副其实也搜不动


def _clean(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _romanize(name: str) -> list[tuple[str, str]]:
    """名字 → 若干 (全拼, 首字母) 候选。

    多音字必须**全部展开**：「重庆」的「重」既念 zhong 也念 chong，只收
    第一个读音的话，用户按自己的念法打 chongqing 就搜不到 —— 这类"搜不到
    但明明在桌面上"的失败最难解释。

    但也不能做笛卡尔积：一句长名字里五六个多音字就是几十种组合，指数爆炸。
    做法是"基准串 + 每次只换一个字的别的读音"—— 用户一次只可能按一种念法
    打一个词，两处同时用生僻读音的可能性可以不管。这样候选数随字数线性增长，
    上限 `_MAX_VARIANTS` 条。
    """
    chars: list[list[str]] = []
    for ch in name:
        if ch.isascii() and ch.isalnum():
            chars.append([ch.lower()])
        else:
            chars.append([r for r in pinyin_mod.readings(ch) if r])
    # chars 里可能有空列表（标点、没收录的字）：跳过，不影响其余部分
    chars = [c for c in chars if c]
    if not chars:
        return [("", "")]

    base_full = "".join(c[0] for c in chars)
    out: list[tuple[str, str]] = [(base_full, "".join(c[0][0] for c in chars))]
    for i, alts in enumerate(chars):
        for r in alts[1:]:
            full = "".join((r if j == i else c[0]) for j, c in enumerate(chars))
            ini = "".join((r[0] if j == i else c[0][0]) for j, c in enumerate(chars))
            out.append((full, ini))
            if len(out) >= _MAX_VARIANTS:
                return out
    return out


def pinyin_keys(name: str) -> tuple[str, str]:
    """名字 → (全拼候选, 首字母候选)，多个读音用 `|` 分隔，都只留字母数字。

    没有可用拼音时返回两个空串：搜索退化成纯字面匹配，功能不会坏。
    结果缓存起来 —— 一次索引建 90 个名字要算 180 次，不缓存的话
    每次打开搜索都要多花几毫秒，而且名字是不变的。
    """
    hit = _PY_CACHE.get(name)
    if hit is not None:
        return hit
    try:
        pairs = _romanize(name)
        out = ("|".join(dict.fromkeys(_clean(f) for f, _ in pairs if _clean(f))),
               "|".join(dict.fromkeys(_clean(i) for _, i in pairs if _clean(i))))
    except Exception:                     # 拼音只是锦上添花，坏了不能拖垮搜索
        out = ("", "")
    if len(_PY_CACHE) > 512:
        _PY_CACHE.clear()
    _PY_CACHE[name] = out
    return out


def _any_start(field: str, tok: str) -> bool:
    return any(part.startswith(tok) for part in field.split("|") if part)


def _any_in(field: str, tok: str) -> bool:
    return any(tok in part for part in field.split("|") if part)


# ------------------------------------------------------------------ 条目
@dataclass
class Hit:
    """一条可搜索的东西。字段和分区面板的 IconEntry 保持同构，图标缓存能共用。"""

    name: str
    path: str
    is_dir: bool
    kind: str
    key: str = field(default="", init=False)      # 小写名字
    py: str = field(default="", init=False)       # 全拼
    ini: str = field(default="", init=False)      # 首字母
    words: tuple[str, ...] = field(default=(), init=False)

    def prepare(self) -> "Hit":
        self.key = self.name.lower()
        self.py, self.ini = pinyin_keys(self.name)
        self.words = tuple(w for w in re.split(r"[^0-9a-z]+", self.key) if w)
        return self

    @property
    def label(self) -> str:
        return KIND_LABEL.get(self.kind, "")


def build_index(extra_paths=()) -> list[Hit]:
    """桌面上的所有东西 + 置顶里那些不在桌面上的。

    只读：不移动、不复制、不删除任何文件。
    """
    out: list[Hit] = []
    seen: set[str] = set()

    def add(name: str, path: str, is_dir: bool) -> None:
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            return
        seen.add(key)
        out.append(Hit(name=name, path=path, is_dir=is_dir,
                       kind=classify(path, is_dir)).prepare())

    for item in win32.list_desktop_items():
        add(item.name, item.path, item.is_dir)
    for path in extra_paths or ():
        if not path:
            continue
        try:
            is_dir = os.path.isdir(path)
        except OSError:
            is_dir = False
        name = os.path.splitext(os.path.basename(os.path.normpath(path)))[0] or path
        add(name, path, is_dir)
    return out


def _token_score(tok: str, hit: Hit) -> int | None:
    """单个词的匹配分，越小越靠前；不匹配返回 None。

    顺序是有讲究的：先看名字，再看拼音。用户打 "wx" 想要「微信」，
    打 "wei" 也想要「微信」，但打 "steam" 时不能被某个拼音里恰好含
    "steam" 的中文名挤到前面去。
    """
    if hit.key == tok:
        return 0
    if hit.key.startswith(tok):
        return 1
    if any(w.startswith(tok) for w in hit.words):
        return 2
    if tok in hit.key:
        return 3
    if _any_start(hit.py, tok):
        return 4
    if _any_in(hit.py, tok):
        return 5
    if _any_start(hit.ini, tok):
        return 6
    if _any_in(hit.ini, tok):
        return 7
    return None


def match_entries(index: list[Hit], query: str, recent_limit: int = 8) -> list[Hit]:
    """按查询词过滤并排序。

    空查询不列全部条目：桌面上往往有几十上百项，一打开就糊一整屏反而
    更难找。只列"最近真正打开过的"几条，其余留白 —— 打开搜索框的第一秒
    应该是"我准备打字了"，不是"先读一遍清单"。
    """
    q = (query or "").strip().lower()
    if not q:
        recent: list[tuple[float, str, Hit]] = []
        for hit in index:
            stamp = SEEN.opened.get(os.path.normcase(os.path.abspath(hit.path)), 0.0)
            if stamp > 0:
                recent.append((-stamp, hit.key, hit))
        recent.sort(key=lambda row: (row[0], row[1]))
        return [row[2] for row in recent[:recent_limit]]

    tokens = [t for t in re.split(r"\s+", q) if t]
    scored: list[tuple[int, int, str, Hit]] = []
    for hit in index:
        total = 0
        ok = True
        for tok in tokens:
            s = _token_score(tok, hit)
            if s is None:
                ok = False
                break
            total += s
        if ok:
            scored.append((total, len(hit.name), hit.key, hit))
    scored.sort(key=lambda row: (row[0], row[1], row[2]))
    return [row[3] for row in scored[:MAX_RESULTS]]


# ------------------------------------------------------------------ 几何
def panel_geometry(work: QRect) -> QRect:
    """面板本身（不含投影留白）在给定工作区里的位置：顶部居中，夹在工作区内。

    居中不能用 `work.center().x() - PANEL_W // 2`：QRect 的 right/center 是含
    右端点的，宽 1920 时 center().x() = 959 而不是 960，减完会整体偏左 1–2px
    ——单看没感觉，但和屏幕正中对齐的分区一比就歪了。
    """
    x = work.left() + (work.width() - PANEL_W) // 2
    y = work.top() + SEARCH_GAP
    x = max(work.left() + 8, min(x, work.right() - PANEL_W - 7))
    y = max(work.top() + 8, min(y, work.bottom() - PANEL_H - 7))
    return QRect(x, y, PANEL_W, PANEL_H)


def screen_for_cursor():
    """光标所在那块屏；拿不到就用主屏。"""
    try:
        screen = QGuiApplication.screenAt(QCursor.pos())
    except Exception:
        screen = None
    return screen or QGuiApplication.primaryScreen()


def trigger_band(screen) -> QRect:
    """贴顶触发带：屏幕最上沿正中、和面板一样宽的一条窄带。

    为什么是"和面板一样宽"而不是整条上边缘：整条上边缘会把用户所有
    "把鼠标甩到顶部"的动作都算成叫搜索（比如想点浏览器的标签栏）。
    桌面上的上边缘没有别的东西可点，但窄一点总归更不容易误触。

    为什么用 availableGeometry 而不是整块屏：任务栏如果在顶部，最上面
    那一条是任务栏，鼠标压上去时门控本来就判定"不是桌面"。
    """
    work = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1040)
    x = work.left() + (work.width() - PANEL_W) // 2
    return QRect(max(work.left(), x), work.top(), PANEL_W, TRIGGER_H)


def trigger_at(pt: QPoint) -> bool:
    """某个点是不是压在"贴顶触发带"上（按该点所在的那块屏算）。"""
    try:
        screen = QGuiApplication.screenAt(pt) or QGuiApplication.primaryScreen()
    except Exception:
        screen = QGuiApplication.primaryScreen()
    return trigger_band(screen).contains(pt)


class HoverTimer:
    """贴顶悬停的时间判据：停留够久才开，离开够久才关。

    单独抽出来是因为这两个阈值最容易调错，而调错的表现又很难复现
    （"鼠标扫过去就弹"是 dwell 太短，"移开半天不收"是 grace 太长）。
    做成纯逻辑之后可以用假的 `now` 把边界一条条测出来。

    `step()` 每帧被调一次，返回：
    - `"open"`：该开了（调用方自己判断是不是已经开着）
    - `"close"`：该收了
    - `"wait"`：还不到时候
    """

    def __init__(self, dwell_s: float = 0.11, grace_s: float = 0.20) -> None:
        self.dwell_s = dwell_s
        self.grace_s = grace_s
        self.since = 0.0        # 进入触发带的时刻
        self.left_at = 0.0      # 离开的时刻
        self.blocked = False    # 刚被用户关掉：先离开触发带，才允许再自动开

    def step(self, now: float, inside: bool) -> str:
        if not inside:
            # 只要离开过，就解除"刚关掉"的封禁：下次再扫上来是一个新意图。
            self.blocked = False
        if inside:
            self.left_at = 0.0
            if self.blocked:
                return "wait"
            if self.since == 0.0:
                self.since = now
                return "wait"
            return "open" if now - self.since >= self.dwell_s else "wait"
        if self.left_at == 0.0:
            self.left_at = now
            return "wait"
        if now - self.left_at >= self.grace_s:
            # 真的收起来了，计时才清零。中途闪出去又回来（换词、看错地方）
            # 不该重新数 dwell —— 否则"开着的面板"每次回手都要再等一遍。
            self.since = 0.0
            self.left_at = 0.0
            return "close"
        return "wait"

    def block(self) -> None:
        """用户刚把面板关掉（Esc / 打开条目）：鼠标还压在触发带里的话，
        不要下一帧又把它开回来。要等鼠标离开一次，才算新的意图。"""
        self.since = 0.0
        self.left_at = 0.0
        self.blocked = True

    def reset(self) -> None:
        self.since = 0.0
        self.left_at = 0.0
        self.blocked = False






# ------------------------------------------------------------------ 输入框
class _SearchEdit(QLineEdit):
    """只为了一件事：知道输入法是不是正在拼字。

    用中文输入法打「微信」时，回车是"把候选词上屏"，不是"打开选中的结果"。
    不看 preedit 的话，用户拼到一半按回车会直接打开一条不相干的东西。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.preedit = ""

    def inputMethodEvent(self, ev):        # noqa: N802 - Qt 命名
        try:
            self.preedit = ev.preeditString() or ""
        except Exception:
            self.preedit = ""
        super().inputMethodEvent(ev)


# ------------------------------------------------------------------ 面板
class SearchPanel(QWidget):
    """最上方居中的搜索玻璃。按 Esc 关闭，回车打开选中的那条。"""

    picked = Signal(str)          # 用户选中并回车/点击的路径
    pin_requested = Signal(str)   # 右键「加入置顶专区」
    closed = Signal()

    def __init__(self, cfg=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool
                            | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        # 注意：故意不加 WindowDoesNotAcceptFocus —— 搜索框必须能拿到键盘。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setWindowTitle("搜索")

        self._index: list[Hit] = []
        self._hits: list[Hit] = []
        self._sel = 0
        # 滚动位置是浮点数：滚轮只改 target，画面按弹簧追过去。
        # 以前是整数 _top 直接跳 3 行，看起来就是一格一格地"蹦"。
        self._scroll = Spring(SCROLL_RESPONSE)
        self._top = 0                # 只作对外只读的整行号（测试/调试用）
        self._dark = True
        self._styled = False
        self._glass: QImage | None = None
        self._shadow: QImage | None = None
        self._backdrop: QImage | None = None
        self._live_thumb: bytes | None = None
        self._screen = None
        self._x = 0
        self._y = 0
        self._armed = False          # 刚 show 出来的头 120ms 不理会"失焦即关闭"
        self._menu_open = False
        self._hover_opened = False   # 这次是被"鼠标扫到顶部"叫出来的，热键叫出来的不是
        self._closing = False        # 正在播"收回屏幕外"的退场动画（播完才真正 hide）
        self._close_mode = "close"   # 退场结束后：close（发 closed、主程序删引用）还是 hide（留着复用）
        self._no_exit_anim = False   # 程序退出时直接关，不播退场
        self._paint_alpha = 1.0      # 上一帧算好的整体不透明度（paintEvent 用）
        # macOS 神灯：进场/退场把整窗拍成一张静态图，沿 Y 轴切条压进/绽开。
        # `_genie` 是按进度预烘焙好的变换表，`_genie_img` 是那张静态图。
        #
        # `_genie_p` 是"收拢程度"：0 = 完全展开（正常大小），1 = 全吸进顶边小口子。
        # 它是**状态**不是进度条 —— 每帧按 `dt / 时长` 朝 `_genie_goal` 挪，
        # 中途反向只是把 goal 改回另一端，位置从当前值接着走，连续、不跳帧
        # （ImGenie 的 mid-animation reversal 就是这个意思）。
        self._genie: GenieMesh | None = None
        self._genie_img: QImage | None = None
        self._genie_p = 0.0
        self._genie_goal = 0.0
        self._genie_style = "spring"
        self._anim = Spring(0.22)
        # 三档动画共用的"整体变换"（位移 + 缩放）。玻璃、输入条、结果、提示都走
        # 这一个变换；输入框是真正的子控件，不跟 QPainter 走，另由 `_sync_edit`
        # 按同一个支点、同一组缩放摆好。
        self._tf: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
        # 漾开档的形变按"从打开那一刻起过了多久"算，不是按弹簧行程：弹簧到位
        # 就不动了，而波还要再荡一会儿。0 表示"没有正在进行的入场"。
        self._anim_t0 = 0.0
        # 漾开档的内容淡入（`content_opacity`）是给"玻璃自己一点点长出来"准备的：
        # 前 0.30s 先不画内容，等容器晃稳了再淡进来。但神灯进场时内容是**跟着
        # 快照一起被网格倒出来的**，落定那帧整块内容本来就是满的 —— 这时若还按
        # `content_opacity` 只给 24%，画面会先暗一下再花 0.17s 淡回来（用户报的
        # "弹出后就暗一下，大概半秒左右后恢复"）。所以神灯一落定就把这个开关打开，
        # 之后内容一律按 100% 画。
        self._content_ready = False
        self._last = time.monotonic()

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._live = QTimer(self)
        self._live.setInterval(LIVE_MS)
        self._live.timeout.connect(self._refresh_live)

        self._edit = _SearchEdit(self)
        self._edit.setFrame(False)
        self._edit.setPlaceholderText("搜索")
        # 字号在这里定一次就够。以前写在 resizeEvent 里，窗口第一次 show 之前
        # 量到的其实是默认的 9pt，改了也不知道生效没有。
        self._edit.setFont(QFont("Microsoft YaHei UI", 12))
        self._edit.textChanged.connect(self._on_text)
        self._edit.installEventFilter(self)
        # 子控件不像玻璃那样受 `QPainter.setOpacity` 影响：入场时玻璃才是一条细线，
        # 输入框里的占位文字却已经整句浮在那儿。给它挂一个透明度效果，跟着一起淡入。
        self._edit_fx = QGraphicsOpacityEffect(self._edit)
        self._edit_fx.setOpacity(0.0)
        self._edit.setGraphicsEffect(self._edit_fx)

        self.resize(PANEL_W + SHADOW_PAD * 2, PANEL_H + SHADOW_PAD * 2)
        self._apply_theme()

    # ---------------------------------------------------------------- 打开
    def panel_global_rect(self) -> QRect:
        """面板本体（不含投影留白）在屏幕上的矩形，给主循环判断"鼠标还在不在上面"。"""
        return QRect(self._x, self._y, PANEL_W, PANEL_H)

    def hover_rect(self) -> QRect:
        """面板 + 它与屏幕顶边之间的那条通道。

        面板顶边离屏幕顶边有 64px，鼠标从触发带往下走到面板上要穿过这一段。
        只把面板本身算作"还在用"，手在通道里稍一停顿就会判成离开、面板缩回去
        —— 看起来像"够不着"。把这段并进来，整片玻璃就像挂在屏幕顶边上。
        """
        return self.panel_global_rect().adjusted(0, -(SEARCH_GAP + TRIGGER_H), 0, 0)

    def open_at_cursor(self, hover: bool = False) -> None:
        """在光标所在那块屏的最上方居中打开，并重建索引。

        `hover=True` 是"鼠标扫到屏幕顶部"那条路径。它和热键走的是同一段
        打开逻辑：门控已经保证鼠标底下是桌面（也就是没有任何窗口抢键盘），
        这时候把焦点交给输入框是安全的；反过来，如果鼠标底下是最大化的
        浏览器，门控根本不会让这里被调用。

        进场不再是"整块平移"，而是 macOS 神灯：先把画好的整窗拍成一张静态图，
        沿 Y 轴切成 `cells` 条，按 Compress 模式压进屏幕顶边正中那个 148×30 的
        小口子里 —— 看起来就是玻璃从顶边"倒"出来，收起时再被吸回去。
        三档的差别在弯曲程度、时长和收尾的波纹（见 `zones/genie.py`）。
        """
        self._hover_opened = hover
        self._closing = False
        self._close_mode = "close"
        self._screen = screen_for_cursor()
        work = self._screen.availableGeometry() if self._screen else QRect(0, 0, 1920, 1040)
        panel = panel_geometry(work)
        self._x, self._y = panel.x(), panel.y()
        self.setGeometry(self._x - SHADOW_PAD, self._y - SHADOW_PAD,
                         PANEL_W + SHADOW_PAD * 2, PANEL_H + SHADOW_PAD * 2)

        self._index = build_index(self._extra_paths())
        self._edit.blockSignals(True)
        self._edit.clear()
        self._edit.blockSignals(False)
        self._recompute("")

        # 神灯的素材必须在 show() 之前备好：变换的是"已经画完的一帧"，
        # 没有这张静态图就只能变形一个空窗口。
        anim = getattr(self.cfg, "animation", "spring") if self.cfg is not None else "spring"
        style = anim if anim in GENIE_STYLE else "spring"
        self._genie_style = style
        # 上一次退场可能还没播完就被重新打开：先把旧网格扔掉再拍快照，
        # 否则 `paintEvent` 会走神灯分支，把"吸了一半的旧图"再拍进新纹理。
        self._genie = None
        self._genie_img = None
        self._refetch_backdrop()
        self._rebuild()
        # 拍快照前先把"落定后的样子"摆好：变换归零、全不透明、完全展开。
        self._tf = (0.0, 0.0, 1.0, 1.0)
        self._paint_alpha = 1.0
        self._anim.value = 1.0
        self._anim.target = 1.0
        self._anim_t0 = 0.0
        self._content_ready = False   # 内容还没被神灯"倒"出来，见 __init__ 里的说明
        self._genie_img = self._snapshot()
        self._genie = GenieMesh(QRectF(0, 0, self.width(), self.height()),
                                self._genie_target(), style)
        # 进场：从"全收进顶边小口子"（p=1）走到"完全展开"（p=0）。
        # 时长按档位（0.29–0.37s），匀速推进 —— 缓动在绘制时套 smoothstep，
        # 这样中途反向只改 `_genie_goal` 就行，位置从当前值接着走，连续、不跳帧。
        self._genie_p = 1.0
        self._genie_goal = 0.0
        self._anim.value = 0.0
        self._anim.velocity = 0.0
        self._anim.target = 1.0
        self._anim_t0 = time.monotonic()
        self._edit.hide()            # 子控件不跟网格走，变形期间先藏起来
        self._sync_edit(0.0)

        self.show()
        self.raise_()
        self.activateWindow()
        self._edit.setFocus(Qt.OtherFocusReason)
        QTimer.singleShot(0, lambda: self._edit.setFocus(Qt.OtherFocusReason))

        self._armed = False
        QTimer.singleShot(120, self._arm)
        self._last = time.monotonic()
        self._timer.start()

    def _sync_edit(self, alpha: float = 1.0) -> None:
        """让输入框跟上玻璃的变换：几何按 `_tf` 摆，透明度跟着入场淡入。

        为什么要单独做：`QLineEdit` 是真正的子控件，`QPainter` 的 translate/scale
        对它无效。玻璃按 0.972 缩一下、输入框还留在原处，看起来就是文字浮在玻璃
        外面。这里把它的几何按同一个支点（面板顶边中点）、同一组缩放摆过去。
        神灯变形期间输入框直接藏起来（见 `_tick`）：网格形变没法用一个矩形几何
        描述，硬摆过去只会看到文字在玻璃外面乱跑。
        字号不跟着缩：三档的缩放都在 ±3% 以内，字一缩反而更容易看出抖。
        """
        dx, dy, sx, sy = self._tf
        g = self._editor_geometry()
        panel = self._panel_rect()
        px = float(panel.center().x())
        py = float(panel.top())              # 支点 = 屏幕顶边中点（和玻璃一致）
        x0 = px + dx + (g.x() - px) * sx
        y0 = py + dy + (g.y() - py) * sy
        rect = QRect(int(round(x0)), int(round(y0)),
                     max(24, int(round(g.width() * abs(sx)))),
                     max(12, int(round(g.height() * abs(sy)))))
        if rect != self._edit.geometry():
            self._edit.setGeometry(rect)
        self._edit_fx.setOpacity(max(0.0, min(1.0, alpha)))

    def _arm(self) -> None:
        self._armed = True

    def retract(self) -> None:
        """悬停唤出的面板，鼠标移开后顺着原路收回去（神灯倒放）。

        以前是直接 `hide()`：整块玻璃在一帧里消失，用户说"跟突然消失一样"。
        现在先播"被吸回屏幕顶边"的变形，播完才 `hide()` 并把三张大图还回去。

        用 `hide()` 而不是 `close()`：控件树留着，下次扫到屏幕顶部不用重新
        建一遍；但三张大图在动画结束时立刻还回去 —— 用户看不见它们，占着就是
        白占内存（这块玻璃约 1.1MB，加上投影和背景底图能到 3MB）。
        """
        if not self.isVisible():
            return
        if self._closing:
            return                    # 已经在收了，别把行程再重置一遍
        self._begin_exit("hide")

    def _begin_exit(self, mode: str) -> None:
        """开始播退场：`mode` 是 "hide"（悬停收回，控件留着）或 "close"（真关）。

        收起就是进场的倒放：把 `_genie_goal` 改成 1（吸回顶边），进度从当前值
        接着往那边走。中途反向靠的就是这一点 —— 进场还没播完就收起时，`_genie_p`
        已经在半路上，直接掉头，不会跳回 0 再从头开始（那才会看到"闪一下"）。
        """
        self._closing = True
        self._close_mode = mode
        style = self._genie_style if self._genie_style in GENIE_STYLE else "spring"
        # 已经展开到位时 `_genie` 早被扔掉了（省 1.6MB）；收起要重新拍一张。
        # 必须在"完全展开的样子"下拍 —— 那才是用户看到的画面。
        if self._genie is None or self._genie_img is None:
            self._anim.value = 1.0
            self._tf = (0.0, 0.0, 1.0, 1.0)
            self._paint_alpha = 1.0
            self._genie_img = self._snapshot()
            if self._genie_img is None:
                # 连玻璃都没有（理论上不该发生）：退回"直接消失"，别卡死在半路。
                self._finish_exit()
                return
            self._genie = GenieMesh(QRectF(0, 0, self.width(), self.height()),
                                    self._genie_target(), style)
            self._genie_p = 0.0
        self._edit.hide()            # 子控件不跟网格走
        self._genie_goal = 1.0       # 吸回顶边那个小口子
        self._anim.target = 0.0
        self._anim_t0 = 0.0
        if not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()

    def _finish_exit(self) -> None:
        """退场播完：要么真关（发 closed），要么只是藏起来（控件留着）。"""
        self._closing = False
        # 退场用的静态图和变换表用不着了：一张 748×536 的图约 1.6MB，
        # 下次打开会重新拍（见 `open_at_cursor`）。
        self._genie = None
        self._genie_img = None
        mode = self._close_mode
        if mode == "hide":
            self._timer.stop()
            self.hide()
            self.release_images()
        else:
            self._no_exit_anim = True         # 这一趟的 close 不要再排队播一次退场
            self.close()
            self._no_exit_anim = False

    def _extra_paths(self) -> list[str]:
        """置顶专区里那些不在桌面上的条目也要能搜到。"""
        cfg = self.cfg
        if cfg is None:
            return []
        try:
            zone = cfg.pinned_zone()
        except Exception:
            return []
        return list(getattr(zone, "paths", []) or []) if zone else []

    def sync_from_config(self, cfg) -> None:
        """外观参数改了（托盘预设/调节面板）之后跟着变，不重新打开面板。"""
        self.cfg = cfg
        if self.isVisible():
            self._refetch_backdrop()
            self._rebuild()

    # ---------------------------------------------------------------- 查询
    def _max_top(self) -> int:
        """能滚到的最下面一行（再往下就没有内容了）。"""
        return max(0, len(self._hits) - VISIBLE_ROWS)

    def _clamp_scroll(self, v: float) -> float:
        return max(0.0, min(float(v), float(self._max_top())))

    def _scroll_to(self, v: float) -> None:
        """把滚动位置交给弹簧：滚轮只指定目标，画面自己追过去。

        以前是整数 `_top` 直接跳 3 行，滚一次就"啪"地换一屏内容；现在是浮点
        位置 + 弹簧，滚轮连续输入时目标被不断改写，画面跟着速度走，看起来是
        连贯滚动而不是翻页。
        """
        target = self._clamp_scroll(v)
        if abs(target - self._scroll.target) < 1e-6:
            return
        self._scroll.target = target
        if self.isVisible() and not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()

    def _scroll_now(self, v: float) -> None:
        """立刻落到某个位置（换关键词、重新打开时用：那不该有滚动动画）。"""
        v = self._clamp_scroll(v)
        self._scroll.value = v
        self._scroll.velocity = 0.0
        self._scroll.target = v
        self._top = int(round(v))

    def _row_shift(self) -> tuple[int, float]:
        """返回（第一条要画的行号, 纵向偏移像素）。

        滚到 2.4 行时：从第 2 行开始画，整体上移 0.4 行 —— 这样画面是连续
        移动的，不会出现"两行内容之间突然换掉"的台阶。
        """
        v = self._clamp_scroll(self._scroll.value)
        first = int(math.floor(v))
        return first, (v - first) * ROW_H

    def _recompute(self, text: str) -> None:
        self._hits = match_entries(self._index, text)
        self._sel = 0
        self._scroll_now(0.0)
        self.update()

    def _on_text(self, text: str) -> None:
        # 打字不改变"悬停唤出"的属性：光标移出面板，照样由悬停逻辑收回。
        self._recompute(text)

    def _move(self, step: int) -> None:
        if not self._hits:
            return
        n = len(self._hits)
        self._sel = (self._sel + step) % n
        self._ensure_visible()
        self.update()

    def _ensure_visible(self) -> None:
        """键盘上下移动之后，把选中项滚回可见范围。

        这里用"立刻落位"而不是弹簧：方向键是一下一下按的，用户要的是
        按一下就走一格；弹簧留给滚轮那种连续输入。
        """
        top = self._clamp_scroll(self._scroll.value)
        if self._sel < top:
            top = self._sel
        elif self._sel >= top + VISIBLE_ROWS:
            top = self._sel - VISIBLE_ROWS + 1
        self._scroll_now(top)

    def _row_at(self, pos: QPoint) -> int:
        """本地坐标 → 结果序号；不在结果区返回 -1。

        用滚动位置的实际值算，不是整数 `_top`：弹簧还在走的时候，画面上
        那条已经移走了半行，按整数算会"点上面那条、选中的是下面那条"。
        """
        x0 = SHADOW_PAD + PAD
        y0 = SHADOW_PAD + PAD + FIELD_H + GAP
        if not (x0 <= pos.x() <= x0 + PANEL_W - 2 * PAD):
            return -1
        if not (y0 <= pos.y() < y0 + VISIBLE_ROWS * ROW_H):
            return -1
        row = (pos.y() - y0) / ROW_H
        idx = int(math.floor(self._clamp_scroll(self._scroll.value) + row))
        return idx if 0 <= idx < len(self._hits) else -1

    def _activate(self) -> None:
        if not self._hits:
            return
        hit = self._hits[max(0, min(self._sel, len(self._hits) - 1))]
        self.picked.emit(hit.path)
        self.close()

    # ---------------------------------------------------------------- 事件
    def eventFilter(self, obj, ev):          # noqa: N802 - Qt 命名
        if obj is self._edit and ev.type() == QEvent.KeyPress:
            key = ev.key()
            mods = ev.modifiers()
            if key == Qt.Key_Escape:
                self.close()
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter):
                if getattr(self._edit, "preedit", ""):
                    return False         # 输入法还在拼字：这个回车是上屏
                self._activate()
                return True
            if key == Qt.Key_Down:
                self._move(1 if not (mods & Qt.ControlModifier) else VISIBLE_ROWS)
                return True
            if key == Qt.Key_Up:
                self._move(-1 if not (mods & Qt.ControlModifier) else -VISIBLE_ROWS)
                return True
            if key in (Qt.Key_PageDown, Qt.Key_PageUp):
                self._move(VISIBLE_ROWS if key == Qt.Key_PageDown else -VISIBLE_ROWS)
                return True
        return super().eventFilter(obj, ev)

    def mouseMoveEvent(self, ev):            # noqa: N802 - Qt 命名
        idx = self._row_at(ev.position().toPoint())
        if idx >= 0 and idx != self._sel:
            self._sel = idx
            self.update()
        super().mouseMoveEvent(ev)

    def mousePressEvent(self, ev):           # noqa: N802 - Qt 命名
        if ev.button() == Qt.LeftButton:
            idx = self._row_at(ev.position().toPoint())
            if idx >= 0:
                self._sel = idx
                self._activate()
                return
        super().mousePressEvent(ev)

    def wheelEvent(self, ev):                # noqa: N802 - Qt 命名
        """滚轮：只改滚动目标，画面按弹簧连续追过去。

        逐格滚（鼠标滚轮）和连续滚（触控板）走同一条路：`angleDelta` 是 1/8
        度的整数，120 = 一格；触控板一次只给 10~30，按比例折成行（很小的一格
        就是不到一行），这样轻轻一划不会直接飞过半屏，慢慢推又确实是连续地动。
        """
        if len(self._hits) <= VISIBLE_ROWS:
            return
        delta = ev.angleDelta().y()
        if delta:
            self._scroll_to(self._scroll.target - (delta / 120.0) * SCROLL_ROWS_PER_NOTCH)
        else:
            # Qt6 触控板会给 pixelDelta（像素）；按行高折算
            pix = ev.pixelDelta().y()
            if not pix:
                return
            self._scroll_to(self._scroll.target - pix / max(1.0, ROW_H))
        # 滚动之后选中项可能被滚出屏幕：把它拽回可见范围，
        # 不然用户滚到第 20 条、按回车打开的却是第 1 条。
        first = int(math.floor(self._scroll.target))
        last = min(len(self._hits) - 1, first + VISIBLE_ROWS - 1)
        self._sel = max(first, min(self._sel, last))
        self.update()

    def contextMenuEvent(self, ev):          # noqa: N802 - Qt 命名
        idx = self._row_at(ev.pos())
        if idx < 0:
            return
        self._sel = idx
        self.update()
        hit = self._hits[idx]
        menu = QMenu(self)
        act_open = menu.addAction("打开")
        act_reveal = menu.addAction("在文件夹中显示")
        menu.addSeparator()
        act_pin = menu.addAction("加入置顶专区")
        self._menu_open = True
        try:
            chosen = menu.exec(ev.globalPos())
        finally:
            self._menu_open = False
        if chosen is act_open:
            self.picked.emit(hit.path)
            self.close()
        elif chosen is act_reveal:
            self.reveal(hit.path)
        elif chosen is act_pin:
            self.pin_requested.emit(hit.path)
            self.close()

    @staticmethod
    def reveal(path: str) -> None:
        # 走 ShellExecuteW 而不是 subprocess：子进程 explorer.exe 会继承我们的 PATH，
        # 可能加载错版本 DLL 并报 0xc0000142。
        win32.reveal_in_explorer(path)
        try:
            SEEN.mark_opened(path)
        except Exception:
            pass

    def changeEvent(self, ev):               # noqa: N802 - Qt 命名
        # 点到别处就收起。头 120ms 不理会：有些窗口管理器在 show 之后
        # 会先发一次 Deactivate 再激活，立刻关掉会让面板"闪一下就没"。
        if ev.type() == QEvent.WindowDeactivate and self.isVisible() and self._armed \
                and not self._menu_open:
            self.close()
        super().changeEvent(ev)

    # ---------------------------------------------------------------- 材质
    def _style(self):
        return style_from_config(getattr(self.cfg, "material", None))

    def _panel_rect(self) -> QRect:
        return QRect(SHADOW_PAD, SHADOW_PAD, PANEL_W, PANEL_H)

    def _genie_target(self) -> QRectF:
        """神灯收缩的目标：屏幕顶边正中一个 Dock 图标大小的口子（窗口坐标）。

        必须留在窗口内部 —— 窗口只有面板加四周 54px 的投影留白，把目标放到
        屏幕最上沿（y=0）就出了窗口，网格画过去会被窗口自己的边裁掉。
        所以贴在玻璃正上方那条留白里：视觉上就是"玻璃被吸进顶边正中的一小块"。
        """
        x = SHADOW_PAD + (PANEL_W - GENIE_TARGET_W) * 0.5
        y = 0.0
        return QRectF(x, max(0.0, y), GENIE_TARGET_W, GENIE_TARGET_H)

    def _snapshot(self) -> QImage | None:
        """把窗口当前这一帧画进一张静态图，给神灯网格当纹理。

        用 `render()` 而不是 `grab()`：`grab()` 抓的是屏幕上真实合成后的像素，
        窗口还没 show 时拿到的是一张空图。`render()` 直接走一遍 paintEvent，
        2ms 就能拿到，而且拿到的正是"落定后"该有的样子。

        子控件（输入框）不在这张图里 —— 它得先 hide()，因为它不跟网格走。
        """
        if self._glass is None:
            return None
        img = QImage(self.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        self.render(img)             # 默认 DrawWindowBackground|DrawChildren
        return img

    def _backdrop_rect(self) -> QRect:
        """抓屏范围 = 面板 + 四周 pad，按"落定后的位置"算。

        必须用 `_x/_y`（落点）而不是 `self.x()/self.y()`（当前窗口位置）：
        进场/退场时整个窗口在屏幕上下来回跑，用当前位置抓屏会抓到半截别的桌面，
        烘出来的玻璃背景就错了。玻璃永远描述的是它落定之后那一片桌面。
        """
        pad = int(round(self._style().pad))
        return self._panel_rect().translated(self._x, self._y).adjusted(-pad, -pad, pad, pad)

    def _refetch_backdrop(self) -> None:
        self._backdrop = grab_backdrop(self._backdrop_rect(), screen=self._screen)
        self._live_thumb = None

    def _rebuild(self, force_theme: bool = True) -> None:
        if self._backdrop is None:
            self._refetch_backdrop()
        style = self._style()
        theme = getattr(self.cfg, "theme", "auto") if self.cfg is not None else "auto"
        self._dark = theme_mod.resolve_theme(theme, force=force_theme,
                                             screen=getattr(self, "_screen", None))
        dpr = self.devicePixelRatioF() or 1.0
        self._glass = render_liquid(self._backdrop, QSize(PANEL_W, PANEL_H), self._dark,
                                    style, dpr)
        self._shadow = cached_shadow(QSize(PANEL_W, PANEL_H), int(round(style.radius)), dpr)
        if not self._styled:
            self._apply_theme()
            self._styled = True
        self.update()

    def release_images(self) -> None:
        """隐藏后把三张大图还回去（一块 640×428 的玻璃约 1.1MB）。"""
        self._glass = None
        self._shadow = None
        self._backdrop = None
        self._live_thumb = None

    def _refresh_live(self) -> None:
        if not self.isVisible() or self._glass is None:
            return
        img = grab_backdrop(self._backdrop_rect(), screen=self._screen)
        if img is None or img.isNull():
            return
        thumb = img.scaled(16, 16, Qt.IgnoreAspectRatio,
                           Qt.FastTransformation).convertToFormat(QImage.Format_Grayscale8)
        raw = bytes(thumb.constBits())
        prev = self._live_thumb
        self._live_thumb = raw
        if prev is not None:
            changed = sum(1 for a, b in zip(prev, raw) if abs(a - b) > 8)
            if changed <= len(raw) // 8:
                return                    # 背景没变，不重烘
        self._backdrop = img
        self._rebuild(force_theme=False)

    # ---------------------------------------------------------------- 绘制
    def _apply_theme(self) -> None:
        dark = self._dark
        self._fg = QColor(255, 255, 255, 236) if dark else QColor(18, 18, 22, 232)
        self._dim = QColor(255, 255, 255, 118) if dark else QColor(24, 24, 28, 112)
        self._pill = QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 14)
        self._sel_bg = QColor(255, 255, 255, 30) if dark else QColor(0, 0, 0, 16)
        sel = "rgba(120,170,255,0.35)" if dark else "rgba(30,110,240,0.20)"
        fg = "rgba(255,255,255,0.94)" if dark else "rgba(18,18,22,0.92)"
        self._edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; padding: 0; margin: 0;"
            f" color: {fg}; selection-background-color: {sel}; selection-color: {fg}; }}"
        )
        pal = self._edit.palette()
        pal.setColor(QPalette.PlaceholderText,
                     QColor(255, 255, 255, 112) if dark else QColor(18, 18, 22, 108))
        self._edit.setPalette(pal)

    def _editor_geometry(self) -> QRect:
        """输入框摆在输入条里，左边给放大镜图标留位置。"""
        x = SHADOW_PAD + PAD + 44
        y = SHADOW_PAD + PAD + (FIELD_H - 30) // 2
        w = PANEL_W - 2 * PAD - 44 - 18
        return QRect(x, y, w, 30)

    def resizeEvent(self, ev):               # noqa: N802 - Qt 命名
        self._edit.setGeometry(self._editor_geometry())
        super().resizeEvent(ev)

    def paintEvent(self, ev):                # noqa: N802 - Qt 命名
        if self._glass is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        panel = self._panel_rect()
        lw = panel.width()
        raw = self._anim.value
        anim = getattr(self.cfg, "animation", "spring") if self.cfg is not None else "spring"

        # 神灯变形在播：这一帧整块内容已经拍成静态图，只做网格映射。
        # 走这条分支就不再画任何"实时"的东西 —— 输入框、结果、提示全在快照里，
        # 再画一遍等于叠了两层。
        if self._genie is not None and self._genie_img is not None and self._genie_p > 0.0005:
            self._genie.paint(p, self._genie_img, smoothstep(self._genie_p))
            p.end()
            return

        # 不透明度用 `_tick` 算好的那份：进场是真的形变（窗口不移动），
        # 玻璃靠自己展开，不需要再靠透明度装一遍"淡入"。
        alpha = getattr(self, "_paint_alpha", 1.0)
        # 三档共用同一套变换：浮现是均匀放大 2.8%、凝珠是沿运动方向挤压-拉伸、
        # 漾开不缩放（轮廓交给网格）。支点取"面板顶边中点"——搜索是贴着屏幕
        # 顶上出来的，绕中心缩放会让它凭空往下浮一下。
        # 窗口本身全程不动：进场/退场由神灯网格把玻璃吸进顶边那个小口子，
        # 贴边那条边始终钉在原地，屏顶不会露缝。
        tdx, tdy, tsx, tsy = self._tf
        if (abs(tdx) > 1e-4 or abs(tdy) > 1e-4
                or abs(tsx - 1.0) > 1e-4 or abs(tsy - 1.0) > 1e-4):
            piv = motion.pivot(QRectF(panel), "top")
            p.translate(piv + QPointF(tdx, tdy))
            p.scale(tsx, tsy)
            p.translate(-piv)
        elapsed = 0.0
        if anim == "jelly" and self._anim_t0 > 0.0:
            elapsed = max(0.0, time.monotonic() - self._anim_t0)
        progress = max(0.0, min(1.0, 0.12 + 0.88 * max(0.0, min(1.0, raw))))
        jelly = anim == "jelly" and (progress < 0.999 or motion.jelly_active(elapsed)
                                     or self._closing)
        # 漾开时内容要跟着玻璃一起"长出来"：形变会把玻璃前沿推着往下走，
        # 这时先把输入条和结果画上去，它们会浮在还没长到的地方。
        #
        # 注意：内容淡入（co）只决定**内容**画不画，绝不能拿它去挡玻璃本身。
        # 以前这里 `if co <= 0.001: return`，而漾开的内容要等 0.30s 才开始淡入 ——
        # 于是前 5 帧整块玻璃都不画（屏幕上什么都没有），第 6 帧突然整块出现，
        # 用户看到的就是"闪一帧后突然出现"。
        # 神灯落定后内容已经满过一遍（快照里就是满的），这时再套 `content_opacity`
        # 会把它瞬间压到 24% 又淡回来 —— 那正是"弹出后暗一下"。所以只有还没被
        # 神灯揭示过时，才让漾开的淡入曲线管内容。
        jelly_fade = jelly and not self._content_ready
        co = motion.content_opacity(anim, raw, elapsed) if jelly_fade else 1.0
        if jelly_fade:
            co *= max(0.0, 1.0 - motion.genie_pinch(progress) / 0.12)

        if jelly:
            self._paint_glass_bands(p, panel, progress, elapsed,
                                    motion.genie_pinch(progress), alpha)
        else:
            p.save()
            p.setOpacity(alpha)
            if self._shadow is not None:
                p.drawImage(QRectF(panel.x() - SHADOW_PAD, panel.y() - SHADOW_PAD,
                                   self._shadow.width(), self._shadow.height()), self._shadow)
            p.drawImage(panel.topLeft(), self._glass)
            p.restore()

        if co <= 0.001:
            # 只是内容还没到时候；玻璃已经画上去了。
            p.end()
            return

        p.save()
        p.setOpacity(alpha * co)
        if jelly:
            # 内容也裁在"已经长到"的范围内，前沿之外的先不出现。
            grown = max(0.0, min(float(panel.height()),
                                 max(motion.jelly_lengths(
                                     elapsed, "top", float(panel.height()),
                                     motion.JELLY_BANDS, progress))))
            p.setClipRect(QRectF(panel.left(), panel.top(), panel.width(), grown))

        # 输入条：一层很薄的凹槽，把"可以打字的地方"和玻璃分开
        field = QRectF(panel.x() + PAD, panel.y() + PAD,
                       PANEL_W - 2 * PAD, FIELD_H)
        p.setOpacity(alpha * co)
        p.setPen(Qt.NoPen)
        p.setBrush(self._pill)
        p.drawRoundedRect(field, FIELD_H / 2, FIELD_H / 2)

        # 放大镜：一个圈加一条斜柄
        pen = QPen(self._dim, 1.7)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        cx, cy, r = field.x() + 24, field.y() + FIELD_H / 2 - 1.5, 6.2
        p.drawEllipse(QPointF(cx, cy), r, r)
        k = r * 0.7071
        p.drawLine(QPointF(cx + k, cy + k), QPointF(cx + r * 1.62, cy + r * 1.62))

        # 凝珠：同分区一样扫一道高光。缩放本身在 paintEvent 开头统一做了
        # （浮现是均匀放大、凝珠是挤压-拉伸），这里只补那道扫光。
        if anim == "liquid" and raw < 0.999:
            scx, sa = motion.sweep(raw)
            if sa > 0.001:
                band = lw * 0.42
                center = panel.left() + scx * lw
                grad = QLinearGradient(QPointF(center - band, panel.top()),
                                       QPointF(center + band, panel.bottom()))
                grad.setColorAt(0.0, QColor(255, 255, 255, 0))
                grad.setColorAt(0.5, QColor(255, 255, 255, int(255 * sa)))
                grad.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.save()
                p.setClipPath(squircle_path(QRectF(panel), 26))
                p.setPen(Qt.NoPen)
                p.setBrush(grad)
                p.drawRect(QRectF(panel))
                p.restore()
                p.setOpacity(alpha)

        self._paint_results(p, panel, alpha * co)
        self._paint_hint(p, panel, alpha * co)
        p.restore()
        p.end()

    def _paint_glass_bands(self, p: QPainter, panel: QRect, progress: float,
                           elapsed: float, pinch: float = 0.0,
                           alpha: float = 1.0) -> None:
        """漾开档：玻璃从屏幕顶那条边往下长，前沿是一道正在荡漾的曲线。

        搜索面板不能整体缩放（里面挂着真正的 `QLineEdit`），所以它的"液"只能
        靠轮廓本身。轮廓用 `glass_front_path` 一次算成一条闭合曲线，玻璃只 blit
        一次 —— 逐条矩形画会把纹理逐行剪歪，看起来像马赛克。

        `pinch>0` 时再叠一层 mac 神奇效果：中间先落、两边后落，所有起笔点连成
        漏斗那两条斜边 —— 玻璃朝着顶边中点被抽出来。

        `alpha` 是这一帧的整体不透明度（入场时从 0 抬起）。**玻璃本身一定要画**：
        以前这里被"内容还没到时候"的判据挡住，前几帧什么都不画，用户看到的是
        "闪一帧、然后整块突然出现"。
        """
        img = self._glass
        if img is None or img.isNull():
            return
        rect = QRectF(panel)
        path = glass_front_path(rect, "top", progress, elapsed, pinch)
        # 投影只画"最长那一段"的范围：整块的影子先躺着会提前露馅。
        reach = max(motion.jelly_front(elapsed, rect.height(), progress, i / 32.0)
                    for i in range(33))
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setOpacity(max(0.0, min(1.0, alpha)))
        if self._shadow is not None and reach > 0.5:
            p.save()
            # 顶边以上的那条投影带也要画：搜索面板距屏幕顶 64px，玻璃上方那圈
            # 影子在屏幕上是看得见的。原来 clip 从 `panel.y()` 起算，把它整条
            # 裁掉 —— 神灯落定（网格扔掉、切到这条分支）的瞬间影子就"少一条"，
            # 等余晃结束改走整块分支（`_shadow` 全图）时又突然长回来，用户看到
            # 的就是"到位没影子、过一会儿又冒出来"。从 `panel.y()-SHADOW_PAD`
            # 起算即与整块分支完全对齐；下边仍由 `reach` 收口，玻璃还没长到的
            # 地方不会提前露影。
            p.setClipRect(QRectF(panel.x() - SHADOW_PAD, panel.y() - SHADOW_PAD,
                                 panel.width() + SHADOW_PAD * 2,
                                 reach + SHADOW_PAD * 2))
            p.drawImage(QPointF(panel.x() - SHADOW_PAD, panel.y() - SHADOW_PAD), self._shadow)
            p.restore()
        p.setClipPath(path)
        p.drawImage(QPointF(panel.x(), panel.y()), img)
        p.restore()

    def _paint_results(self, p: QPainter, panel: QRect, alpha: float) -> None:
        x0 = panel.x() + PAD
        y0 = panel.y() + PAD + FIELD_H + GAP
        w = PANEL_W - 2 * PAD
        dpr = self.devicePixelRatioF() or 1.0

        if not self._hits:
            q = self._edit.text().strip()
            if q:
                msg = f"没有找到「{q}」"
            elif self._index:
                msg = "输入名字开始搜索　·　支持拼音首字母"
            else:
                msg = "桌面是空的"
            p.setOpacity(alpha)
            p.setPen(self._dim)
            p.setFont(QFont("Microsoft YaHei UI", 10))
            p.drawText(QRectF(x0, y0, w, VISIBLE_ROWS * ROW_H), Qt.AlignCenter, msg)
            return

        p.setFont(QFont("Microsoft YaHei UI", 10))
        fm = QFontMetrics(p.font())

        # 结果区裁剪：滚动位置是浮点数，最上面那条可能只露出一半，
        # 不裁的话它会画到输入条上去。
        p.save()
        p.setClipRect(QRectF(x0, y0, w, VISIBLE_ROWS * ROW_H))

        first, shift = self._row_shift()
        # 多画一条：滚动到半行时，屏幕上下各有一条只露一半
        for row in range(VISIBLE_ROWS + 1):
            idx = first + row
            if idx >= len(self._hits):
                break
            hit = self._hits[idx]
            rect = QRectF(x0, y0 + row * ROW_H - shift, w, ROW_H - 4)
            if idx == self._sel:
                p.setOpacity(alpha)
                p.setPen(Qt.NoPen)
                p.setBrush(self._sel_bg)
                p.drawRoundedRect(rect, 12, 12)

            px = int(round(ICON_PX * dpr))
            pm = ICONS.scaled(hit.path, px) if hit.path else None
            icon_x = rect.x() + 12
            if pm is not None and not pm.isNull():
                iw = pm.width() / dpr
                ih = pm.height() / dpr
                p.setOpacity(alpha)
                p.drawPixmap(QRectF(icon_x, rect.center().y() - ih / 2, iw, ih), pm,
                             QRectF(0, 0, pm.width(), pm.height()))
            tx = icon_x + ICON_PX + 12
            tw = rect.width() - (tx - rect.x()) - 84
            p.setOpacity(alpha)
            p.setPen(self._fg)
            name = fm.elidedText(hit.name, Qt.ElideMiddle, int(tw))
            p.drawText(QRectF(tx, rect.y(), tw, rect.height()),
                       Qt.AlignLeft | Qt.AlignVCenter, name)
            p.setPen(self._dim)
            p.setFont(QFont("Microsoft YaHei UI", 9))
            p.drawText(QRectF(rect.right() - 84, rect.y(), 72, rect.height()),
                       Qt.AlignRight | Qt.AlignVCenter, hit.label)
            p.setFont(QFont("Microsoft YaHei UI", 10))

        p.restore()

        if len(self._hits) > VISIBLE_ROWS:
            track = QRectF(x0 + w - 3, y0 + 2, 3,
                           VISIBLE_ROWS * ROW_H - 8)
            p.setOpacity(alpha)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 26) if self._dark else QColor(0, 0, 0, 18))
            p.drawRoundedRect(track, 1.5, 1.5)
            frac = VISIBLE_ROWS / len(self._hits)
            h = max(18.0, track.height() * frac)
            pos = (self._scroll.value / max(1, self._max_top())) * (track.height() - h)
            p.setBrush(QColor(255, 255, 255, 92) if self._dark else QColor(0, 0, 0, 72))
            p.drawRoundedRect(QRectF(track.x(), track.y() + pos, track.width(), h), 1.5, 1.5)

    def _paint_hint(self, p: QPainter, panel: QRect, alpha: float) -> None:
        y = panel.y() + PAD + FIELD_H + GAP + VISIBLE_ROWS * ROW_H
        p.setOpacity(alpha)
        p.setPen(self._dim)
        p.setFont(QFont("Microsoft YaHei UI", 9))
        text = "↑ ↓ 选择      Enter 打开      Esc 关闭"
        p.drawText(QRectF(panel.x() + PAD, y, PANEL_W - 2 * PAD, HINT_H),
                   Qt.AlignCenter, text)

    # ---------------------------------------------------------------- 动效
    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last))
        self._last = now
        moving = self._anim.update(dt)
        # 滚动弹簧：滚轮改目标，这里推进画面。和入场动画共用一个定时器，
        # 不论哪条还在动都不能停表（以前是"入场结束就 stop"，滚动会被冻住）。
        scrolling = self._scroll.update(dt)
        if not scrolling:
            # 停稳之后把位置归到整行：滚动途中是连续像素，停在 2.37 行的话
            # 整屏文字都落在半像素上，会一直发虚。这一步位移不到半行，
            # 看起来只是轻轻"咔"一下。
            snap = float(round(self._scroll.value))
            if abs(self._scroll.value - snap) > 0.02:
                self._scroll.target = self._clamp_scroll(snap)
                scrolling = True
        if scrolling:
            self._top = int(round(self._clamp_scroll(self._scroll.value)))
        a = max(0.0, min(1.0, self._anim.value))
        anim = getattr(self.cfg, "animation", "spring") if self.cfg is not None else "spring"
        if anim == "jelly" and not self._closing and self._anim_t0 > 0.0:
            # 漾开的形变按"打开后过了多久"算：弹簧到位后波还要再荡一会儿，
            # 这里不续上，16ms 定时器一停，玻璃就僵在歪着的形状上。
            if motion.jelly_active(now - self._anim_t0):
                moving = True
        # 神灯：整块玻璃被吸向顶边那个小口子 / 从那里倒出来。窗口本身不动，
        # 所以贴边那条边不会跟着挪、屏顶也不会露缝。`raw` 是"展开程度"。
        #
        # 变形期间输入框必须藏着（网格映射没法用一个矩形几何描述），
        # 展开到位才把它显出来 —— 就是这一下"文字出现"，比整块玻璃跳出来自然。
        if self._genie is not None:
            # 神灯进度**线性**推进：每帧按 `dt / 时长` 朝 goal 挪一格。
            # 不能用 `Spring` —— 它的 `response` 只是响应时间，实测收敛到
            # 99.95% 要 0.53–0.67s，比 ImGenie 的 0.4s 慢三到六成，最后 5%
            # 还要再磨 0.15–0.25s。缓动在绘制时套 `smoothstep`。
            step = dt / max(0.05, GENIE_STYLE[self._genie_style][1])
            if self._genie_goal > self._genie_p:
                self._genie_p = min(self._genie_goal, self._genie_p + step)
            elif self._genie_goal < self._genie_p:
                self._genie_p = max(self._genie_goal, self._genie_p - step)
            # 变形期间窗口必须真的在动，否则定时器会以为"我没动"提前停表。
            moving = self._genie_p != self._genie_goal
            a = 1.0 - self._genie_p
            if a >= 0.9995 and not self._closing:
                self._genie = None
                self._genie_img = None
                if not self._edit.isVisible():
                    self._edit.show()
                    self._sync_edit(1.0)
                # 神灯已经把整块内容"倒"到位了：往后的实时内容一律按满不透明画，
                # 别再让漾开的内容淡入把它再压暗一次（见 __init__ 里的说明）。
                self._content_ready = True
            elif self._closing and self._genie_p >= 0.9995:
                self.update()
                self._finish_exit()
                return
        # 缩放仍交给 `zones.motion`（凝珠的挤压-拉伸）。神灯在用网格自己变形时
        # 就不再叠一层缩放，否则两套形变会互相打架。
        if self._genie is None:
            tsx, tsy = motion.scales(anim, a, self._anim.velocity, "top")
            self._tf = (0.0, 0.0, tsx, tsy)
        else:
            self._tf = (0.0, 0.0, 1.0, 1.0)
        # 玻璃本身永远按 100% 画：神灯靠网格把整块玻璃"倒"出来，
        # 不需要再靠透明度"淡入"。内容的淡入另有 `co`（在 paintEvent 里算），
        # 千万别把 `content_opacity` 乘到这里 —— 漾开的内容要等 0.30s 才淡入，
        # 乘进来的话玻璃也会跟着透明，前 9 帧整块空白，用户看到的就是
        # "闪一帧后突然出现"。
        self._paint_alpha = 1.0
        # 输入框是独立子控件，得单独给它一个和内容同步的透明度。
        # 神灯变形期间它是藏着的（见上），展开到位由 `_tick` 自己显出来。
        edit_alpha = 1.0
        if anim == "jelly" and not self._closing and not self._content_ready:
            progress = max(0.0, min(1.0, 0.12 + 0.88 * a))
            edit_alpha = motion.content_opacity(anim, a, now - self._anim_t0)
            edit_alpha *= max(0.0, 1.0 - motion.genie_pinch(progress) / 0.12)
        if self._edit.isVisible():
            self._sync_edit(edit_alpha)
        if self._closing and not moving:
            # 已经收进顶边那个口子了，这才真正 hide/close。
            self.update()
            self._finish_exit()
            return
        if not moving and not scrolling:
            self._timer.stop()
        self.update()

    # ---------------------------------------------------------------- 生命周期
    def showEvent(self, ev):                 # noqa: N802 - Qt 命名
        register_exclusion(self)             # 别把自己的玻璃烘进别的玻璃里
        self._refetch_backdrop()
        self._rebuild()
        self._live.start()
        super().showEvent(ev)

    def hideEvent(self, ev):                 # noqa: N802 - Qt 命名
        self._live.stop()
        super().hideEvent(ev)

    def closeEvent(self, ev):                # noqa: N802 - Qt 命名
        # Esc / 回车打开 / 点到别处：先播退场，滑出屏幕之后才真的 close。
        # `_finish_exit()` 里会再调一次 `close()`，那时 `_no_exit_anim` 为真。
        if not self._no_exit_anim and not self._closing and self.isVisible():
            self._begin_exit("close")
            ev.ignore()
            return
        self._closing = False
        self._timer.stop()
        self._live.stop()
        unregister_exclusion(self)
        self.release_images()
        self.closed.emit()
        super().closeEvent(ev)
