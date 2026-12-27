"""分区面板：材质 + 布局 + 动画。

一个 ZoneWindow 就是一个贴边的无边框窗口。隐藏时窗口直接 hide()，
不存在"透明但存在的全屏覆盖层"这种容易出事的东西。
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QActionGroup, QColor, QFont, QFontMetrics, QGuiApplication,
                           QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import QMenu, QWidget

from . import mica, motion, win32
from .capture import capture
from .config import ZoneConfig
from .genie import GENIE_STYLE, GenieMesh, smoothstep
from .ghost import DragGhost
from .glass import (GlassStyle, compose_glass, make_shadow, mean_luminance,
                    squircle_path, tint_for_backdrop)
from .liquid import DEFAULT_STYLE as LIQUID_STYLE
from .liquid import LiquidStyle, drop_kernel, render_liquid, style_from_config
from .seen import SEEN

# ------------------------------------------------------------------ 尺寸常量
SHADOW_PAD = 54          # 窗口比面板大出来的部分，用来放投影
PAD = 20                 # 面板内边距
TITLE_H = 22
TITLE_GAP = 8
CELL_W = 78              # 单元格宽
ICON = 52                # 图标显示边长
LABEL_H = 17
ICON_LABEL_GAP = 4
CELL_GAP = 4
ROW_GAP = 10
CORNER_R = 26
MAX_ROWS = 4             # 只是"尽量别太高"的目标，真正封顶看 _rows_cap()
MAX_COLS = 8

# 神灯吸口：漾开档的入场/退场把这个分区整块压进"贴着这个角"的 148×30 小口子。
# 和搜索浮窗同一套尺寸与手感（那边在屏幕顶边正中，这里在四个角）。
GENIE_TARGET_W = 148
GENIE_TARGET_H = 30

# 分页翻页的手感。用弹簧而不是固定时长：滚轮是连续输入，
# 用户一下一下地滚时目标页会被反复改写，弹簧能带着速度改向，
# 固定时长的补间则会每次都从静止重新起步，看起来一顿一顿。
PAGE_RESPONSE = 0.26
EDGE_NUDGE = 9.0         # 已经在第一/最后一页还继续滚时，往回弹这么多像素
EDGE_MS = 110
DOTS_MAX = 7             # 页数超过这个就不再画点，改画 "3/12"
DOT_GAP = 10.0
DOT_R = 2.4
MAX_PAGE_ROWS = 6        # 一页最多几行（再高就不像"贴边小抽屉"了）
PAGER_H = 20.0           # 底部页码条占的高度，只有多页时才留

# 拖动排序时"其余图标被挤走"的手感。松手前，被拖的那个图标跟着光标走，
# 它腾出来的格子变成空槽，后面的图标依次滑过去补位。
# 用弹簧而不是定时补间：落点在相邻两格之间来回晃时，目标会被反复改写，
# 弹簧能带着速度改向，看起来是"被推着走"，不是每次都从静止重新起步。
PUSH_RESPONSE = 0.26     # 与翻页同档：同一块面板里的位移应该是一个节奏
LIFT_SCALE = 1.06        # 被拎起来的那个图标放大一点点，暗示"它离开了格子"

# 拖拽心跳：鼠标在窗口外松开（拖到屏幕角落、Alt+Tab、锁屏）时 Qt 可能
# 永远收不到 MouseButtonRelease，图标会一直挂在光标上。开着它，拖拽期间
# 每帧问一次系统"左键还按着吗"，没按了就取消。
# 演示图与自动化测试用合成事件喂鼠标，系统那边根本没有按键，会被当场
# 取消掉——那些脚本把它设成 False 即可。
DRAG_HEARTBEAT = True

# 面板挂在屏幕上时，背景多久重抓一次。液态玻璃要"活"起来（背后放视频、
# 拖动窗口时边缘的折射跟着变），但每秒 60 次抓屏会白烧 CPU。
#
# 这里定 1Hz 而不是 4Hz：一次抓屏有 ~7ms 的固定开销（Magnifier 的读回
# 与色彩转换），跟面积几乎无关（640×480 和 1920×1080 都是 7–25ms），
# 所以"多抓几次"没法靠缩小矩形省下来。四个分区在 4Hz 下就是每秒 16 次
# 抓屏 ≈ 110–170ms/s 的纯开销，而静止壁纸根本不需要。1Hz 仍在用户要求
# 的 1–4Hz 区间内，看视频时也够"活"。
LIVE_MS = 1000

# 资源管理器拖文件时，系统会在光标底下挂一个"拖影"窗口：图标 + 一圈它自己
# 拍的桌面快照。它属于资源管理器的进程，拿不到 HWND 也就进不了抓屏排除表
# （Qt 自己的拖拽压根不建窗口，shell 那个窗口的类名也没公开文档），所以这里
# 按状态办事，不去认窗口：
#   · 拖拽期间一律不抓屏（refresh_live 停摆，缺背景就复用上一张干净的）；
#   · 松手后还要再等一会儿 —— 拖影是系统在 DoDragDrop 返回之后才销毁的，
#     松手那一帧抓屏照样能拍到它。
FILE_DRAG_SETTLE_MS = 320

# 悬停才显示名字的区（label_mode="hover"）：名字淡入/淡出时长。
# 比面板本身（340ms）短，因为这是"跟随光标"的反馈，慢了会觉得黏。
LABEL_IN = 0.14
LABEL_OUT = 0.09

# 进程内所有活着的分区窗口。抓屏时必须把它们排除掉，
# 否则玻璃会把自己（以及其他分区的玻璃）当成背景再折一遍。
_LIVE: list["ZoneWindow"] = []

# 除分区窗口外，还要从抓屏里排除的窗口（例如外观调节面板：它自己也是玻璃，
# 不排除的话就会把自己的玻璃当成"背景"再折一遍，越调越脏）。
_EXTRA_EXCLUDE: list = []


def register_exclusion(w) -> None:
    if w not in _EXTRA_EXCLUDE:
        _EXTRA_EXCLUDE.append(w)


def unregister_exclusion(w) -> None:
    try:
        _EXTRA_EXCLUDE.remove(w)
    except ValueError:
        pass


def _live_windows() -> list["ZoneWindow"]:
    return [w for w in _LIVE if w is not None] + list(_EXTRA_EXCLUDE)


# 层级纪元：任何分区窗口把自己提到最前（show_zone 的 raise_）都 +1。
# 拖动中的跟手小窗据此知道自己被压下去了，需要重新 raise 一次。
# 为什么需要：分区和跟手小窗都带 WindowStaysOnTopHint，同属"置顶"那一档，
# 谁后 raise 谁在上。从应用区拖到置顶区时，置顶区被悬停唤起、show_zone()
# 里 raise_() 一下，跟手小窗就沉到它下面去了 —— 用户看到的只是"图标不见了"。
_Z_EPOCH = 0


def bump_z_order() -> None:
    global _Z_EPOCH
    _Z_EPOCH += 1


# ------------------------------------------------------------------ 弹簧
class Spring:
    """临界阻尼弹簧。比固定时长动画更容易"接住"中途反向。"""

    def __init__(self, response: float = 0.34, damping: float = 1.0):
        self.response = response
        self.omega = 2.0 * math.pi / response
        self.zeta = damping
        self.value = 0.0
        self.velocity = 0.0
        self.target = 0.0

    def configure(self, response: float, damping: float | None = None) -> None:
        """改变响应时长（和可选的阻尼）而不打断当前运动。

        阻尼必须能单独改：临界阻尼（zeta=1）永远不会有回弹，而"凝珠"那档
        要的就是一次轻微过冲。只改 response 的话，两个档位的手感差别只剩快慢，
        弹不弹完全一样。
        """
        if abs(response - self.response) > 1e-6:
            self.response = response
            self.omega = 2.0 * math.pi / response
        if damping is not None:
            self.zeta = damping

    def update(self, dt: float) -> bool:
        """推进一帧，返回是否还在动。

        积分用固定小步长（≤1/480s）而不是直接拿帧间隔乘一次：显式欧拉在
        60fps 下步子太大，等于给弹簧额外加了一层数值阻尼 —— ζ=0.76 本该过冲
        2.5%，实际只冲到 0.6%，"凝珠"就变成了"慢慢贴上去"，回弹全被吃掉了。
        拆成几个 1/480 的小步之后实测过冲 2.3%，和解析解基本一致。
        """
        dt = min(dt, 1 / 30)
        steps = max(1, int(math.ceil(dt / (1 / 480.0))))
        h = dt / steps
        for _ in range(steps):
            accel = (-self.omega ** 2 * (self.value - self.target)
                     - 2.0 * self.zeta * self.omega * self.velocity)
            self.velocity += accel * h
            self.value += self.velocity * h
        if abs(self.value - self.target) < 0.0015 and abs(self.velocity) < 0.02:
            self.value = self.target
            self.velocity = 0.0
            return False
        return True


# ------------------------------------------------------------------ 图标项
@dataclass
class IconEntry:
    name: str
    path: str
    is_dir: bool
    exists: bool = True      # 置顶条目可能指向已删除/改名的文件，界面上要能看出来
    is_new: bool = False     # "新到、还没打开过"——右下角画个小点，打开一次就没了


# 有些图标（无畏契约、Aimlabs、Cloudflare WARP）本身只有 48px 这一档。
# Shell 收到"给我 128px"时并不会把小图放大，而是原样贴在 128 画布正中，
# 四周再补一层约 15% 的半透明底板（实测四角 alpha=38、实心核心 48×48）。
# 整张 128 等比缩到 52 之后，图案只剩 52×0.375≈19.5px，看着就像"图标缩小了一圈"。
# 这里按 alpha 找出真正的实心区域，把外围的透明边和底板裁掉再缩放；
# 本来就画满画布的图标（Steam 95%、Edge/微信/QQ 100%）一张都不会动。
ICON_TRIM_RATIO = 0.72   # 实心区域短于画布的 72% 才认为是"小图贴大画布"
_ALPHA_SOLID = 128       # alpha 达到这个值才算"看得见的实心部分"
_ALPHA_LUT = bytes(1 if i >= _ALPHA_SOLID else 0 for i in range(256))


def _content_rect(pm: QPixmap) -> QRect | None:
    """找出图标真正的实心区域；已经画满画布的返回 None（表示不用裁）。

    逐行用 bytes.translate 把 alpha 通道映射成 0/1 再 find/rfind，
    128 行的开销在 0.1ms 量级；比逐像素 pixelColor() 快两个数量级。
    """
    img = pm.toImage()
    if img.isNull():
        return None
    if img.format() != QImage.Format_ARGB32:
        img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    stride = img.bytesPerLine()
    data = bytes(img.constBits())
    top, bottom, left, right = h, -1, w, -1
    for y in range(h):
        row = data[y * stride:y * stride + w * 4]
        mask = row[3::4].translate(_ALPHA_LUT)
        x0 = mask.find(b"\x01")
        if x0 < 0:
            continue
        x1 = mask.rfind(b"\x01")
        top = min(top, y)
        bottom = y
        left = min(left, x0)
        right = max(right, x1)
    if bottom < 0:
        return None
    bw = right - left + 1
    bh = bottom - top + 1
    if max(bw, bh) >= w * ICON_TRIM_RATIO:
        return None
    return QRect(left, top, bw, bh)


# 有些快捷方式在 Shell 还没准备好的时候会返回一张"未知文件"的白色页面图标：
# 它长得像图，其实什么信息都没有。这种图一旦进了缓存就再也不会被换掉——
# 实测用户桌面上的两个 WorkBuddy 快捷方式就是这么一直显示成白块的。
# 判据有两条，任一条命中都算"没取到真图标"：
#   1) 尺寸不够。Shell 图像接口失手时 `icon_pixmap()` 会退回 Qt 的
#      `QFileIconProvider`，Qt 的图标库只有 32px 一档 —— 返回尺寸就是
#      "走了兜底"的铁证（实测坏路径正好返回 32×32）。
#   2) 整张近乎全白。白页实测近白占比 0.965；真图标里最白的夸克网盘 0.780、
#      DeepSeek Harness 0.758，阈值 0.92 很安全。
_PLACEHOLDER_WHITE = 200     # rgb 三个通道都不低于这个值才算"近白"
_PLACEHOLDER_RATIO = 0.92    # 近白占比超过它就判定是占位图
_PLACEHOLDER_FAST_TRIES = 8  # 前 8 次每轮都重问（2.5s × 8 = 20 秒）
_PLACEHOLDER_SLOW_S = 30.0   # 之后改成每 30 秒问一次，永远留着这条线索
_PLACEHOLDER_MIN = 96        # 要 128px 的图却只拿到 32px：说明走的是 Qt 兜底路径


def _is_placeholder(pm: QPixmap) -> bool:
    """这张位图是不是 Shell 的"未知文件"白页占位图。

    真图标也可能有大片白色（QQ、夸克网盘都有），所以不能只看白像素多少，
    要看"几乎整张都是白的"：先缩到 32×32 再数，一次 1024 个点，
    只在缓存未命中时跑，摊到每个图标 0.3ms 上下。

    注意 .txt 这类文件本来就用同一张白页图标——它们会被判成占位图是"故意的"：
    调用方只会因此多问几次 Shell（前 20 秒密集、之后每 30 秒一次），
    但永远不会把这张图从缓存里删掉，画出来还是正确的白页。
    """
    if pm.isNull():
        return True
    img = pm.toImage()
    if img.isNull():
        return True
    if img.format() != QImage.Format_ARGB32:
        img = img.convertToFormat(QImage.Format_ARGB32)
    small = img.scaled(32, 32, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    w, h = small.width(), small.height()
    stride = small.bytesPerLine()
    data = bytes(small.constBits())
    opaque = white = 0
    for y in range(h):
        row = data[y * stride:y * stride + w * 4]
        for x in range(w):
            i = x * 4
            b, g, r, a = row[i], row[i + 1], row[i + 2], row[i + 3]
            if a < 128:
                continue
            opaque += 1
            if (r >= _PLACEHOLDER_WHITE and g >= _PLACEHOLDER_WHITE
                    and b >= _PLACEHOLDER_WHITE):
                white += 1
    if opaque < 16:          # 几乎全透明：也算"没有图标"
        return True
    return white / opaque >= _PLACEHOLDER_RATIO


def _looks_bad(pm: QPixmap) -> bool:
    """这张图是不是"没取到真图标"：太小（走了 Qt 32px 兜底），或者近乎全白。

    只认白页会漏掉真正咬人的那个：32×32 的兜底白页近白占比只有 0.73
    （白页本身带折角和描边），按 0.92 判不出来，被当成真图标钉进缓存，
    于是永远显示白块。用户桌面上那两个 WorkBuddy 就是这么白的。
    """
    if pm.isNull():
        return True
    if pm.width() < _PLACEHOLDER_MIN or pm.height() < _PLACEHOLDER_MIN:
        return True
    return _is_placeholder(pm)


class IconCache:
    """按 (路径, 修改时间) 缓存原始图标与缩放后的位图。

    带 mtime 是必要的：快捷方式指向的目标换了图标、或文件被替换，
    path 不变但图标该变。没有 mtime 就会一直显示旧图标直到重启。

    另一件事：启动那几毫秒里 Shell 可能对某个 .lnk 返回"未知文件"的白页图标。
    白页照常缓存（.txt 这类文件本来就用这张图标），但会记进 `_retry`，
    由 `refresh_placeholders()` 重问 Shell —— 前 20 秒每 2.5 秒一次，
    之后每 30 秒一次，拿到真图标就换掉，且永不把坏图钉死。
    """

    def __init__(self):
        self._raw: dict[tuple[str, float], QPixmap] = {}
        self._scaled: dict[tuple[str, float, int], QPixmap] = {}
        self._trim: dict[tuple[str, float], QRect | None] = {}
        # 取到白页的路径 → 已经重试几次。键只按 path，不带 mtime：
        # 文件没改过，改的只是 Shell 这次有没有准备好。
        self._retry: dict[str, int] = {}
        # 上一轮重问的时刻（time.monotonic）。慢速阶段靠它做退避。
        self._last: dict[str, float] = {}

    @staticmethod
    def _stamp(path: str) -> float:
        try:
            return os.stat(path).st_mtime
        except OSError:
            return 0.0

    def _drop(self, path: str, key: tuple[str, float]) -> None:
        """把这个路径/这个版本的全部缓存扔掉，下次画的时候从头取一遍。"""
        self._raw.pop(key, None)
        self._trim.pop(key, None)
        for k in [k for k in self._scaled if k[0] == path and k[1] == key[1]]:
            self._scaled.pop(k, None)

    def raw(self, path: str) -> QPixmap:
        key = (path, self._stamp(path))
        pm = self._raw.get(key)
        if pm is None:
            pm = win32.icon_pixmap(path, 128)
            if _looks_bad(pm):
                # Shell 给的这张不能看：先别急着记重试，直接问快捷方式的目标
                # （.lnk/.url 才有），目标 exe 一般带着 256px 的大图标。
                # 这条是同步的，只在真正取坏了的时候跑一次，正常图标零开销。
                better = win32.icon_for_target(path, 128)
                if better is not None and not _looks_bad(better):
                    pm = better
            if len(self._raw) > 512:
                self._raw.clear()
                self._scaled.clear()
                self._trim.clear()
            self._raw[key] = pm
            if _looks_bad(pm):
                # 白页先照常缓存（.txt 这类文件本来就用这张图标，每帧重问要 8ms），
                # 但记一笔交给 refresh_placeholders() 重问。
                # 这里只登记、不计数：本次取图不算一次"重试"。以前这里 +1，
                # 3 次的上限实际只剩 2 次（2.5s × 2 ≈ 5 秒），启动那几秒
                # Shell 还没准备好的窗口刚好错过，白块就只能等重启。
                self._retry.setdefault(path, 0)
                self._last.setdefault(path, time.monotonic())
            else:
                self._retry.pop(path, None)
                self._last.pop(path, None)
        return pm

    def trimmed(self, path: str) -> QRect | None:
        """这个图标要裁掉多少外围留白；画满画布的返回 None。"""
        key = (path, self._stamp(path))
        if key not in self._trim:
            if len(self._trim) > 512:
                self._trim.clear()
            self._trim[key] = _content_rect(self.raw(path))
        return self._trim[key]

    def scaled(self, path: str, px: int) -> QPixmap:
        key = (path, self._stamp(path), px)
        pm = self._scaled.get(key)
        if pm is None:
            src = self.raw(path)
            crop = self.trimmed(path)
            if crop is not None and not src.isNull():
                # 把小图贴大画布留下的透明边裁掉，再按 px 等比放大。
                # 裁完可能是扁的（Cloudflare 是 48×24 的横条），KeepAspectRatio
                # 会把它放进 px×px 的内接框里，宽高比不变形。
                src = src.copy(crop)
            pm = src.scaled(px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            if len(self._scaled) > 512:
                self._scaled.clear()
            self._scaled[key] = pm
        return pm

    def invalidate(self) -> None:
        self._raw.clear()
        self._scaled.clear()
        self._trim.clear()
        self._retry.clear()
        self._last.clear()

    def heal(self, paths: list[str], limit: int = 3) -> list[str]:
        """面板要出现之前，把这一屏里"取坏了"的启动器图标当场再问一遍。

        为什么不能只靠后台那轮 2.5 秒的重问：用户鼠标停在边上、面板正在铺开，
        这一瞬间画的就是缓存里那张白页；等后台几秒后换掉，人已经看见了。
        这里在 `show_zone()` 里做一次有上限的同步补救：最多试 `limit` 个
        （只算真的去问过的，不管成没成），命中的是"确实取坏了"的那几个，
        正常情况一个都不会命中，开销是零。

        只问快捷方式的目标，不再回头问 Shell：白页通常正是 Shell 给的那张，
        再问一遍只是把同一张白页拿回来，白花 8ms。问不到就留给后台重问。
        """
        fixed: list[str] = []
        tried = 0
        for path in paths:
            if tried >= limit:
                break
            if not path.lower().endswith((".lnk", ".url", ".exe")):
                continue
            key = (path, self._stamp(path))
            pm = self._raw.get(key)
            if pm is None or not _looks_bad(pm):
                continue
            tried += 1
            better = win32.icon_for_target(path, 128)
            if better is None or _looks_bad(better):
                continue
            self._drop(path, key)
            self._raw[key] = better
            self._retry.pop(path, None)
            self._last.pop(path, None)
            fixed.append(path)
        return fixed

    def mark_due(self) -> None:
        """把待重试的图标都标成"可以马上再问一次"。

        面板每次弹出来时调一下：慢速阶段本来要等 30 秒，但用户正盯着这一屏看，
        这时候值得多问一次 Shell（每个坏图标 8ms，而且只问真正坏掉的那几个）。
        真正去问还是交给后台那轮 `refresh_placeholders()`，避免卡在出场动画上。

        只放行启动器：.txt/.docx 这些文档本来就用那张白页，每次弹面板都去问一遍
        纯属白烧（一个 8ms，攒起来就是出场那一帧的卡顿）。
        """
        for path in self._last:
            if path.lower().endswith((".lnk", ".url", ".exe")):
                self._last[path] = 0.0

    def refresh_placeholders(self) -> list[str]:
        """把还在显示白页的图标重问一遍；返回这次"换掉了"的路径。

        为什么需要它：白页是 Shell 在启动瞬间（盘符还没挂好、缩略图缓存没就绪）
        给的临时答案，缓存一钉就永远是白的。这个函数按 `_retry` 里记着的路径
        重新取图，拿到真图标就返回，主程序据此重绘那一格。
        节奏是两段：前 `_PLACEHOLDER_FAST_TRIES` 轮每 2.5 秒问一次（≈20 秒，
        足够盖住启动时 Shell 没准备好的窗口）；之后退到每 `_PLACEHOLDER_SLOW_S`
        秒问一次，但**永不彻底放弃**——真的坏掉的快捷方式成本只是 30 秒一次 8ms，
        而"放弃"以前等于把坏图钉死在缓存里，白块只能靠重启才能消失。
        """
        fixed: list[str] = []
        now = time.monotonic()
        for path in list(self._retry):
            tries = self._retry.get(path, 0)
            if tries >= _PLACEHOLDER_FAST_TRIES:
                # 慢速阶段：上一轮问过之后不到 30 秒就先跳过，别每 2.5s 空转。
                if now - self._last.get(path, 0.0) < _PLACEHOLDER_SLOW_S:
                    continue
            pm = win32.icon_pixmap(path, 128)
            if _looks_bad(pm):
                # 重问还是白页：改问快捷方式的目标（.lnk/.url 才有这条退路）。
                better = win32.icon_for_target(path, 128)
                if better is not None and not _looks_bad(better):
                    pm = better
            self._last[path] = now
            if _looks_bad(pm):
                self._retry[path] = tries + 1
                continue
            # 拿到真图了：三个缓存都作废，下次画的时候会重新裁边、重新缩放。
            self._retry.pop(path, None)
            self._last.pop(path, None)
            for key in [k for k in list(self._raw) if k[0] == path]:
                self._drop(path, key)
            for key in [k for k in list(self._trim) if k[0] == path]:
                self._trim.pop(key, None)
            self._raw[(path, self._stamp(path))] = pm
            fixed.append(path)
        return fixed


ICONS = IconCache()

# 投影只跟尺寸有关，与壁纸无关：按尺寸缓存，避免每次浮现都重算（40ms+）
_SHADOW_CACHE: dict[tuple[int, int, int, int, int], QImage] = {}


def cached_shadow(size: QSize, radius: int, dpr: float, spread: int = SHADOW_PAD) -> QImage:
    # spread 必须等于窗口给投影留的边（SHADOW_PAD），否则投影图里的面板矩形
    # 和真正的面板错位：图是按 size+2*spread 生成的，而绘制时按 SHADOW_PAD
    # 定位，两者不等就会有 (SHADOW_PAD-spread) 的偏移。原先写死 46、
    # SHADOW_PAD 是 54，投影整体偏左上 8px，左边那条明显更黑，看着像"外框"。
    key = (size.width(), size.height(), int(round(dpr * 100)), int(radius), int(spread))
    img = _SHADOW_CACHE.get(key)
    if img is None:
        img = make_shadow(size, radius, dpr=dpr, spread=spread)
        if len(_SHADOW_CACHE) > 16:
            _SHADOW_CACHE.clear()
        _SHADOW_CACHE[key] = img
    return img


def release_shared_caches() -> None:
    """放掉所有分区共享的像素缓存（图标位图 + 投影图）。

    图标缓存是最能吃内存的一块：一百多个条目 × 原始 128px + 放大后的 52px，
    打游戏时却完全用不上。唤醒后按需重建，代价只是第一次浮现多几十毫秒。
    """
    ICONS.invalidate()
    _SHADOW_CACHE.clear()


def glass_front_path(panel: QRectF, anchor: str, progress: float, elapsed: float,
                     pinch: float = 0.0, samples: int | None = None) -> QPainterPath:
    """漾开档的玻璃轮廓：一条连续的曲线，而不是一排首尾相接的矩形。

    为什么要有这个函数：以前把玻璃沿钉边切成一条条矩形分别 `drawImage`，每条都
    按自己的长度单独拉伸 —— 同一处纹理在不同高度会被拉到不同位置（实测竖直特征
    上下错位 12px、色差 13–21 级），看着就是一格一格的马赛克。把整条前沿连成
    一条路径、玻璃**只 blit 一次**，纹理不再被剪切。

    采 `samples` 个点之后，相邻两点的转角远小于一个像素，肉眼就是一条光滑曲线。

    坐标是面板的局部坐标（`panel` 与 painter 在同一坐标系里）。
    """
    n = max(8, int(samples if samples else motion.JELLY_BANDS))
    horiz = motion.jelly_axis(anchor) == "x"
    length = float(panel.width() if horiz else panel.height())
    flip = ("right" in anchor) if horiz else ("bottom" in anchor)
    if "left" in anchor:
        base = float(panel.left())
    elif "right" in anchor:
        base = float(panel.right())
    elif "top" in anchor:
        base = float(panel.top())
    else:
        base = float(panel.bottom())

    extent = motion.genie_extent(pinch)
    full = float(panel.height() if horiz else panel.width())
    cross = full * extent
    cross0 = (float(panel.top()) if horiz else float(panel.left())) + (full - cross) * 0.5

    fronts: list[float] = []
    backs: list[float] = []
    for i in range(n + 1):
        u = i / float(n)
        front = motion.jelly_front(elapsed, length, progress, u)
        back = min(motion.jelly_start(length, pinch, u), front)
        fronts.append(front)
        backs.append(back)

    path = QPainterPath()
    for i in range(n + 1):
        c = cross0 + cross * (i / float(n))
        d = fronts[i]
        x = base - d if flip else base + d
        pt = QPointF(x, c) if horiz else QPointF(c, x)
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    for i in range(n, -1, -1):
        c = cross0 + cross * (i / float(n))
        d = backs[i]
        x = base - d if flip else base + d
        path.lineTo(QPointF(x, c) if horiz else QPointF(c, x))
    path.closeSubpath()
    return path


# ------------------------------------------------------------------ 共享抓屏
# 四区同时可见时（比如"外观"面板把四区都钉住、或者快捷操作一次展开），
# 每区的 _live 定时器还是各自 1Hz 触发，但都会挤在同一个事件循环回合里。
# Magnifier 抓屏的 ~7–25ms 固定开销几乎与面积无关，所以与其抓 4 次小矩形，
# 不如把当前可见玻璃窗口的抓屏矩形并成一块抓一次，缓存 SHARE_GRAB_MS 内
# 切给后续请求（裁切是一块小图拷贝，不到 1ms）。
SHARE_GRAB_MS = 200.0

# {"at": float, "sg": QRect, "excl": tuple, "rect": QRect, "img": QImage}
_SHARE: dict | None = None


def _expire_shared_grab(at: float) -> None:
    global _SHARE
    cur = _SHARE
    if cur is not None and cur["at"] == at:
        _SHARE = None


def _share_union(vis: QRect, sg: QRect, live: list) -> QRect:
    """把当前可见玻璃窗口的抓屏矩形并进并集（只并带 _backdrop_rect 的）。"""
    union = QRect(vis)
    for w in live:
        try:
            if not w.isVisible():
                continue
            br = getattr(w, "_backdrop_rect", None)
            if br is None:
                continue
            r = br()
        except Exception:
            continue
        r = r.intersected(sg)
        if not r.isEmpty():
            union = union.united(r)
    return union


def _take_shared(vis: QRect, sg: QRect, excl: tuple, now: float) -> QImage | None:
    f = _SHARE
    if (f is not None and f["sg"] == sg and f["excl"] == excl
            and f["rect"].contains(vis)
            and now - f["at"] <= SHARE_GRAB_MS / 1000.0):
        return f["img"].copy(vis.x() - f["rect"].x(), vis.y() - f["rect"].y(),
                             vis.width(), vis.height())
    return None


def grab_backdrop(rect: QRect, screen=None) -> QImage:
    """抓面板四周（含 pad）的桌面画面。

    贴边面板的抓屏矩形会有一部分跑到屏幕外——那里没有像素可抓，
    直接抓会得到黑边，玻璃边缘就会镶一圈黑。所以在屏幕内抓完，
    再把越界的那几行/列用边缘像素拉伸补满（视觉上等价于壁纸延续）。

    `screen` 缺省用主屏；搜索浮窗会传"光标所在那块屏"。
    """
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    sg = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
    vis = rect.intersected(sg)
    if vis.isEmpty():
        vis = sg

    raw = None
    cap = capture()
    if cap.ok:
        # Magnifier：只抓这块矩形，且把所有分区窗口 + 引导层排除掉，
        # 避免面板可见时把自己烘进玻璃（"镜子照镜子"）。
        excl = tuple(int(w.winId()) for w in _live_windows())
        now = time.monotonic()
        raw = _take_shared(vis, sg, excl, now)
        if raw is None or raw.isNull():
            grab_rect = _share_union(vis, sg, _live_windows())
            img = cap.grab(grab_rect.x(), grab_rect.y(), grab_rect.width(),
                           grab_rect.height(), exclude=list(excl) or None)
            if img is not None and not img.isNull():
                global _SHARE
                _SHARE = {"at": now, "sg": sg, "excl": excl,
                          "rect": grab_rect, "img": img}
                try:
                    QTimer.singleShot(int(SHARE_GRAB_MS) + 80,
                                      lambda at=now: _expire_shared_grab(at))
                except Exception:
                    pass
                raw = img.copy(vis.x() - grab_rect.x(), vis.y() - grab_rect.y(),
                               vis.width(), vis.height())
    if raw is None or raw.isNull():
        if screen is None:
            raw = QImage(vis.size(), QImage.Format_RGB32)
            raw.fill(QColor(40, 40, 44))
        else:
            raw = screen.grabWindow(0, vis.x(), vis.y(), vis.width(), vis.height()).toImage()
    if raw.isNull():
        raw = QImage(vis.size(), QImage.Format_RGB32)
        raw.fill(QColor(40, 40, 44))

    if vis == rect:
        return raw

    canvas = QImage(rect.size(), QImage.Format_RGB32)
    p = QPainter(canvas)
    dx, dy = vis.x() - rect.x(), vis.y() - rect.y()
    p.drawImage(dx, dy, raw)
    iw, ih = raw.width(), raw.height()
    if dx > 0:                                     # 左边越界：拉伸最左一列
        p.drawImage(QRect(0, dy, dx, ih), raw, QRect(0, 0, 1, ih))
    if dx + iw < rect.width():                     # 右边越界
        p.drawImage(QRect(dx + iw, dy, rect.width() - dx - iw, ih), raw,
                    QRect(iw - 1, 0, 1, ih))
    p.end()
    # 上下越界要单独一步：不能拿 canvas 既当源又当目标（同块内存读写，
    # Qt 下结果未定义），先拷一行出来再拉伸。
    if dy > 0:
        row = canvas.copy(QRect(0, dy, rect.width(), 1))
        p = QPainter(canvas)
        p.drawImage(QRect(0, 0, rect.width(), dy), row, QRect(0, 0, rect.width(), 1))
        p.end()
    if dy + ih < rect.height():
        row = canvas.copy(QRect(0, dy + ih - 1, rect.width(), 1))
        p = QPainter(canvas)
        p.drawImage(QRect(0, dy + ih, rect.width(), rect.height() - dy - ih), row,
                    QRect(0, 0, rect.width(), 1))
        p.end()
    return canvas


def classify(path: str, is_dir: bool) -> str:
    """把桌面项归三类。"""
    if is_dir:
        return "folders"
    ext = os.path.splitext(path)[1].lower()
    if ext in (".lnk", ".url", ".exe", ".bat", ".cmd", ".msi"):
        return "apps"
    return "docs"


def _match(pattern: str, text: str) -> bool:
    import fnmatch
    return fnmatch.fnmatch(text.lower(), pattern.lower())


def read_entries_ex(cfg) -> tuple[list[IconEntry], bool, int]:
    """按分区配置取条目。返回 (条目, 数据源是否可用, 截断前总数)。

    从真实桌面读取时不会移动任何文件，只是筛选与排序。

    第三个返回值是"还没被 max_items 砍掉之前"有多少条。界面要拿它画
    "还有 N 项" —— 静默截断会让人以为文件丢了，这是比面板装不下更糟的错觉。
    """
    raw: list[IconEntry] = []

    if cfg.source == "pinned":
        # 置顶：只按 paths 的顺序展示，不扫描任何目录，也不复制文件。
        # 路径失效时保留占位（exists=False），这样用户能看见"它没了"而不是
        # 它悄悄消失造成困惑。
        for p in cfg.paths:
            try:
                st = os.stat(p)
                is_dir = bool(st.st_file_attributes & 0x10) if hasattr(st, "st_file_attributes") else os.path.isdir(p)
            except OSError:
                name = os.path.basename(os.path.normpath(p)) or p
                raw.append(IconEntry(name=name, path=p, is_dir=False, exists=False))
                continue
            name = os.path.basename(os.path.normpath(p))
            if not is_dir:
                name = win32._display_name(name)
            raw.append(IconEntry(name=name, path=p, is_dir=is_dir, exists=True))
        # 这里**不能**提前 return：置顶区也要标"新到"，也要能切按名称/按时间。
        # 它的手工顺序靠 paths 本身，下面的 sort=="manual" 分支会原样保留。
    elif cfg.source == "folder":
        folder = cfg.folder
        if not folder:
            return [], False, 0
        try:
            scanned = list(os.scandir(folder))
        except OSError:
            return [], False, 0
        for e in scanned:
            name = e.name
            if name.lower() == "desktop.ini" or name.startswith("."):
                continue
            try:
                if e.stat(follow_symlinks=False).st_file_attributes & 0x2:
                    continue
            except OSError:
                pass
            raw.append(IconEntry(name=name, path=e.path, is_dir=e.is_dir()))
    else:
        for it in win32.list_desktop_items():
            raw.append(IconEntry(name=it.name, path=it.path, is_dir=it.is_dir))
        if cfg.kind in ("apps", "docs", "folders"):
            raw = [x for x in raw if classify(x.path, x.is_dir) == cfg.kind]

    if cfg.include:
        raw = [x for x in raw if any(_match(p, x.name) for p in cfg.include)]
    if cfg.exclude:
        raw = [x for x in raw if not any(_match(p, x.name) for p in cfg.exclude)]

    if cfg.sort == "mtime":
        def key(x: IconEntry) -> float:
            # 升序：先按"放进来的先后"排，新到的永远在末尾。
            # （旧版是 -mtime，新到的挤在最前面，把用户排好的视线全打乱。）
            try:
                return os.path.getmtime(x.path)
            except OSError:
                return 0.0
    elif cfg.sort == "type":
        def key(x: IconEntry) -> tuple:
            return (not x.is_dir, os.path.splitext(x.path)[1].lower(), x.name.lower())
    elif cfg.sort == "manual":
        # 手工顺序：置顶区按 paths 的加入顺序原样保留，一个字都不许动。
        # 走到这里说明用户没切到按名称/按时间，raw 已经是正确顺序。
        key = None  # type: ignore[assignment]
    else:
        def key(x: IconEntry) -> str:
            return x.name.lower()

    if key is not None:
        raw.sort(key=key)

    # 手工拖拽过的顺序优先：不在 order 里的（新出现的文件）按原来的排序跟在后面，
    # 这样"新下载的文件"不会把用户排好的顺序打乱。
    order = [os.path.normcase(os.path.abspath(p)) for p in getattr(cfg, "order", []) or []]
    if order:
        rank = {p: i for i, p in enumerate(order)}
        raw.sort(key=lambda x: rank.get(os.path.normcase(os.path.abspath(x.path)), len(rank)))

    # 「新到、还没打开过」的小点。整批只写一次盘（save=False + flush），
    # 否则一次重扫里几十个新条目会变成几十次 I/O。
    for x in raw:
        if x.exists:
            x.is_new = SEEN.is_new(x.path, save=False)
    SEEN.flush()

    return raw[:cfg.max_items], True, len(raw)


def sort_options(cfg) -> list[tuple[str, str]]:
    """右键「排序」子菜单里该列出哪几项。

    置顶区的手工顺序就是 `paths` 本身；其它区拖过之后会写 `order`。
    两种情况都要给「我拖的顺序」这一项 —— 否则菜单指着一个没在生效的
    选项，用户点完只会觉得"没反应"。

    单独抽成函数是为了能测：菜单是 QMenu，测它要 exec() 弹出来，
    在无人值守的回归里那等于挂死。
    """
    options = [("name", "按名称"), ("mtime", "按时间（新的在后面）")]
    if getattr(cfg, "source", "") == "pinned" or getattr(cfg, "order", None):
        options.insert(0, ("manual", "我拖的顺序"))
    return options


def read_entries(cfg) -> tuple[list[IconEntry], bool]:
    """兼容旧签名：只要条目与数据源状态（第三个返回值是截断前总数）。"""
    items, ok, _total = read_entries_ex(cfg)
    return items, ok


# ------------------------------------------------------------------ 面板
class ZoneWindow(QWidget):
    request_show_all = Signal()
    request_settings = Signal()
    request_quit = Signal()
    request_pin = Signal(str)        # 把某个路径加入置顶
    request_unpin = Signal(str)      # 从置顶移除
    request_reorder = Signal(list)   # 拖拽后的新顺序（路径列表）
    request_sort = Signal(str)       # 换排序方式：name | mtime | manual
    request_drop = Signal(str, QPoint)   # 拖到面板外松手：(路径, 屏幕坐标)，由主程序判断落在哪个区
    request_hide = Signal()              # 键盘 Esc：请主程序把这区收起来（它才管 st.visible）
    request_files = Signal(list)         # 从资源管理器拖进来的本地路径

    def __init__(self, cfg: ZoneConfig, opts, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.opts = opts                     # 主程序的全局设置
        # 注意：这里**故意不加** WindowDoesNotAcceptFocus —— 分区要能用键盘
        # 操作（方向键选格、Enter 打开、Esc 收起），加了就永远拿不到焦点。
        # 弹出来本身仍然不抢焦点：WA_ShowWithoutActivating 管的是"显示时不激活"，
        # 用户在面板上按下鼠标才真正把焦点拿过来。
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool |
                            Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        # 从资源管理器拖文件进来：只做"复制到该区看得见的地方 / 加入置顶"，
        # 从不移动、从不覆盖（细节见主程序的 _files_dropped）。
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self.spring = Spring(response=0.34, damping=1.0)
        self.entries: list[IconEntry] = []
        self.entries_total = 0               # 截断前有多少条（画"还有 N 项"用）
        self.folder_ok = True
        self.hover_index = -1
        self.pressed_index = -1
        self.dark = True
        # 键盘选中 vs 鼠标悬停共用 hover_index（不另画一套标注）：用过方向键之后
        # 就不让 _tick 每帧用光标位置把它冲掉，等鼠标真的动一下再交还给鼠标。
        self._kb_nav = False

        # 分页。翻页位置本身也是一条弹簧：滚轮是"会被反复改写目标"的输入，
        # 连滚三下时如果每次都用固定时长补间，就会一顿一顿地重新起步；
        # 弹簧则带着当前速度改向，看起来是"滑过去的"。
        self.page = 0                        # 目标页
        self.page_spring = Spring(response=PAGE_RESPONSE, damping=1.0)
        self.page_spring.value = 0.0
        self.page_spring.target = 0.0
        self._edge_nudge = 0.0               # 到头还继续滚时的回弹量（px），按指数衰减
        self._wheel_acc = 0                  # 滚轮增量累积（触控板是小增量，攒够一格才翻页）

        # 悬停浮现标签：每一格各自一条 0→1 的进度，只有鼠标停着的那格会是 1。
        # 值 = [起始值, 已用时, 时长, 目标值]，用完即删（不在鼠标下的格子不占内存）。
        # 只在 label_mode="hover" 的区使用；always 的区不查这个表。
        self._labels: dict[int, list] = {}

        # 拖拽排序的临时状态。拖起来的那个图标贴着光标浮在玻璃上（见
        # _paint_dragged：只画图标本身，没有底板也没有名字），它腾出来的格子
        # 变成空槽，后面的图标依次滑过去补位
        # ——这就是"挤走"。补位用弹簧，因为落点在相邻两格之间来回晃时目标会
        # 被反复改写，弹簧能带着速度改向，定时补间会每次都从静止重新起步。
        self._drag_from = -1
        self._drag_to = -1
        self._drag_active = False
        self._press_pt = QPointF()
        # 拖着东西时最后一次鼠标位置：按住图标滚轮翻页后，画面停稳要按这个
        # 位置重新算落点（滑动途中算出来的格子会漂）。
        self._drag_pt = QPointF()
        # 拿起来时光标相对"图标中心"的偏移：不记这个，图标会在拖起的一瞬间
        # 跳到光标正中心（用户按住的是图标左上角，跳一下很像 bug）。
        self._grab_off = QPointF()
        # 每个条目一条位移弹簧（x/y 各一条），只在拖动期间存在。
        # key 是路径：路径比序号稳定，条目顺序一变序号就全错位了。
        self._push: dict[str, tuple[Spring, Spring]] = {}
        self._push_slot: dict[str, int] = {}   # 上一步每个条目被画在第几格
        # 拖起来那个图标的影子（按图标轮廓做的软影，不是一块底板）。键是 (路径, 边长, cacheKey)。
        self._shadow_icons: dict[tuple[str, int, int], QPixmap] = {}
        # 拖动时跟着光标的独立小窗。图标画在面板里会被圆角裁掉，出不了边界；
        # 小窗无边框、置顶、鼠标穿透，松手就藏。
        self._ghost = DragGhost()

        self._glass: QImage | None = None
        self._glass_soft: QImage | None = None
        self._shadow: QImage | None = None
        self._live_thumb: QImage | None = None
        self._mica_done = False
        self._backdrop_key: tuple | None = None
        self._last_backdrop: QImage | None = None
        self._last_backdrop_rect: QRect | None = None
        # 资源管理器拖文件进来的这段时间里，屏幕上挂着系统的拖影窗口（图标
        # 加一圈它自己拍的快照）。它是别人进程的窗，抓屏排除表管不到，所以
        # 拖拽期间不抓屏，松手后再冷静一会儿（见 FILE_DRAG_SETTLE_MS）。
        self._file_drag = False
        self._drag_settle_until = 0.0
        # 右键菜单开着的时候，光标多半在菜单上（面板外面、也不在感应带里）。
        # 主程序的悬停判定据此把"菜单"当成面板的一部分，别在这时把区收掉。
        self._menu_open = False
        # 跟手小窗最后一次被 raise 时的层级纪元（见 _Z_EPOCH）。别的分区
        # 一 raise 就不再相等，_sync_ghost 会把小窗重新提到最前。
        self._ghost_epoch = -1
        # 漾开档的神灯：把整块面板（含图标的快照）沿轴切成一条条，压进角上那个
        # 148×30 的小口子里。`_genie_p` 0=完全摊开、1=完全吸进口子（和
        # `GenieMesh.paint` 的进度同一个方向）；收回就是反过来走。
        self._genie: GenieMesh | None = None
        self._genie_img: QImage | None = None
        self._genie_p = 0.0
        self._genie_goal = 0.0
        self._genie_style = "jelly"
        self._genie_key: tuple | None = None
        # 拍快照时置位：paintEvent 看见它就走"落定画面"，否则 render() 会把当前
        # 正在播的网格又画一遍，快照本身就是歪的。
        self._genie_capture = False
        self._content_ready = False
        self._closing = False

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._last_t = 0.0
        # 漾开档的形变是按"从展开那一刻起过了多久"算的，不是按弹簧的行程：
        # 弹簧到 1.0 就不再动了，而波还要再晃一会儿。
        self._anim_t0 = 0.0

        # 背景重抓：只在面板"真的挂在屏幕上"时跑，2Hz。
        # 隐藏时完全停掉 —— 静止的桌面不需要每秒抓六十次。
        self._live = QTimer(self)
        self._live.setInterval(LIVE_MS)
        self._live.timeout.connect(self.refresh_live)

        self.reload_entries()
        self._compute_geometry()
        _LIVE.append(self)

    def closeEvent(self, ev) -> None:
        try:
            _LIVE.remove(self)
        except ValueError:
            pass
        self._hide_ghost()
        try:
            self._ghost.deleteLater()
        except RuntimeError:
            pass
        super().closeEvent(ev)

    # -------------------------------------------------------------- 布局
    def _rows_cap(self, cols: int = 0) -> int:
        """一页最多几行：由工作区高度反算，不让面板顶出屏幕。

        以前 MAX_ROWS=4 只是"尽量别太高"的目标，条目一多 rows 就无限长；
        80 项时面板 800px 高，在 1366×728 的机器上直接超出 84px 且没法滚动。
        这里按真实可用高度算上限，横向排不下就翻页。

        M5 之后如果这块分区被编辑器框过，上限改成"框的高度"：框是用户画的
        边界，玻璃再长也不该越过它。有框的时候页码条**只在真的会翻页时**才
        预留高度 —— 否则编辑器量出来的"贴合尺寸"永远比框矮一截（差的就是
        那 20px），用户看到的白框又会比实际区域多出一条。
        """
        box = self._box()
        ch = self._cell_size()[1]
        titles = TITLE_H + TITLE_GAP if self.opts.show_titles else 0
        if box is None:
            geo = self._work_area()
            avail = geo.height() - 2 * self.cfg.margin - PAD * 2 - titles
            avail -= int(PAGER_H)              # 无框的老分区：一直留着页码条的位置
            rows = int((avail + ROW_GAP) // (ch + ROW_GAP))
            return max(1, min(MAX_PAGE_ROWS, rows))

        avail = box.height() - PAD * 2 - titles
        rows = int((avail + ROW_GAP) // (ch + ROW_GAP))
        n = max(1, len(self.entries))
        if cols > 0 and n > cols * max(1, rows):
            avail -= int(PAGER_H)              # 这一屏装不下，页码条要占位
            rows = int((avail + ROW_GAP) // (ch + ROW_GAP))
        return max(1, min(MAX_PAGE_ROWS, max(1, rows)))

    def _grid(self) -> tuple[int, int]:
        """返回 (cols, rows)。rows 是"一页"的行数，已被 _rows_cap 封顶。

        有框时列数由框宽决定（一格 78px + 4px 缝，两边各留 PAD）：
        编辑器里把框拖宽就是在加列，拖窄就是减列 —— 一个动作只有一个含义，
        不会出现"框变宽了但格子还是原来那么多、右边空一大块"。
        """
        n = max(1, len(self.entries))
        box = self._box()
        if box is not None:
            cols = int((box.width() - PAD * 2 + CELL_GAP) // (CELL_W + CELL_GAP))
            cols = max(1, min(MAX_COLS, cols))
        else:
            cols = min(MAX_COLS, max(self.cfg.columns, math.ceil(n / MAX_ROWS)))
        rows = min(self._rows_cap(cols), max(1, math.ceil(n / cols)))
        return cols, rows

    def _page_capacity(self) -> int:
        cols, rows = self._grid()
        return max(1, cols * rows)

    def _page_count(self) -> int:
        n = len(self.entries)
        if n <= 0:
            return 1
        return max(1, math.ceil(n / self._page_capacity()))

    def _page_start(self) -> int:
        return self.page * self._page_capacity()

    def _page_items(self) -> list[tuple[int, IconEntry]]:
        """当前页的 (全局序号, 条目)。索引全程用全局序号，只有画的时候才换成本页坐标。"""
        start = self._page_start()
        cap = self._page_capacity()
        return list(enumerate(self.entries[start:start + cap], start))

    def _clamp_page(self) -> None:
        """条目数变了（文件被删/换分区）之后页号可能越界。"""
        last = self._page_count() - 1
        if self.page > last:
            self.page = last
        if self.page < 0:
            self.page = 0
        self.page_spring.value = float(self.page)
        self.page_spring.velocity = 0.0
        self.page_spring.target = float(self.page)

    def _cell_size(self) -> tuple[int, int]:
        """单元格尺寸。hover 模式的区不放常显标签，所以矮一截。

        留 12px 余量而不是 0：名字浮现时画在图标下方、可以溢出到 ROW_GAP 里，
        但不能压到下一行的图标。
        """
        if self.cfg.label_mode == "hover":
            return CELL_W, ICON + 12
        return CELL_W, ICON + ICON_LABEL_GAP + LABEL_H

    def _panel_size(self) -> QSize:
        cols, rows = self._grid()
        cw, ch = self._cell_size()
        inner_w = cols * cw + (cols - 1) * CELL_GAP
        h = PAD * 2 + (TITLE_H + TITLE_GAP if self.opts.show_titles else 0)
        h += rows * ch + (rows - 1) * ROW_GAP
        if self._page_count() > 1:
            h += int(PAGER_H)
        if not self.entries:
            h = max(h, 132)
            inner_w = max(inner_w, CELL_W * 3)
        return QSize(int(inner_w + PAD * 2), int(h))

    def _screen(self):
        """这块分区所在的屏。

        `cfg.screen` 存的是 `QScreen.name()`（如 `\\\\.\\DISPLAY2`）。插拔显示器、
        改缩放之后同名屏可能已经不在了 —— 那就回落到主屏，分区贴到主屏的对应
        角落，至少还看得见、还能改配置，不会整个消失到不存在的屏幕外。
        """
        name = (self.cfg.screen or "").strip()
        if name:
            for sc in QGuiApplication.screens():
                if sc.name() == name:
                    return sc
        return QGuiApplication.primaryScreen()

    def _work_area(self) -> QRect:
        """可用工作区（不含任务栏）。

        面板定位与触发带都以工作区为准，而不是物理屏幕：
        - 面板：用 geometry() 贴底边会被任务栏挡掉一截，下半部分看不见。
        - 触发带：任务栏上沿对鼠标来说就是"物理边缘"——鼠标甩到最下方会停在
          任务栏上沿（1040 的前一行），不会停到 1080。把带子放在工作区底边
          正好接住这个动作；放到 1080 反而落进任务栏，被门控判成非桌面。
        """
        screen = self._screen()
        if screen is None:
            return QRect(0, 0, 1920, 1080)
        return screen.availableGeometry()

    def _box(self) -> QRect | None:
        """编辑器给这块分区画的框（屏幕坐标），没框过就返回 None。

        框是**上限不是尺寸**：玻璃仍然按内容长（列数×行数×格子），只是不会
        超出这个框。所以框画得比内容大时，玻璃贴着框的锚定角/边，剩下的地方
        留空 —— 不会出现"空分区撑成一大块空玻璃"。
        """
        if self.cfg.box_w <= 0 or self.cfg.box_h <= 0:
            return None
        return QRect(int(self.cfg.box_x), int(self.cfg.box_y),
                     int(self.cfg.box_w), int(self.cfg.box_h))

    def _compute_geometry(self) -> None:
        screen = self._screen()
        if screen is None:
            return
        geo = self._work_area()
        panel = self._panel_size()
        m = self.cfg.margin
        a = self.cfg.anchor
        box = self._box()

        if box is not None:
            # 框过的分区：玻璃就长在框里，贴着框的锚点那一角 ——
            # 编辑器里画出来的框和真正的玻璃必须是同一个位置，否则"实时预览"
            # 就成了两张画（框在 x=200、玻璃却在 x=12，用户根本对不上自己拖的是哪块）。
            # 编辑器保证框本身贴着屏幕边（松手吸边），所以玻璃也就贴着屏幕边。
            # 框比玻璃大时，多出来的余量留在框里：玻璃只贴锚点那一侧，
            # 视觉上仍然像是从那条边长出来的。
            if "right" in a:
                x = box.right() - panel.width() + 1
            elif "center" in a:
                x = box.center().x() - panel.width() // 2
            else:
                x = box.left()
            y = box.bottom() - panel.height() + 1 if "bottom" in a else box.top()
        elif a == "top-left":
            x, y = geo.left() + m, geo.top() + m
        elif a == "top-right":
            x, y = geo.right() - panel.width() - m + 1, geo.top() + m
        elif a == "bottom-left":
            x, y = geo.left() + m, geo.bottom() - panel.height() - m + 1
        elif a == "bottom-right":
            x, y = geo.right() - panel.width() - m + 1, geo.bottom() - panel.height() - m + 1
        elif a == "top-center":
            x, y = geo.center().x() - panel.width() // 2, geo.top() + m
        else:  # bottom-center
            x, y = geo.center().x() - panel.width() // 2, geo.bottom() - panel.height() - m + 1

        # 框可能被拖到屏幕边上，玻璃比框宽时也不能跑到工作区外面去。
        x = max(geo.left(), min(x, geo.right() - panel.width() + 1))
        y = max(geo.top(), min(y, geo.bottom() - panel.height() + 1))

        self._panel_rect = QRect(x, y, panel.width(), panel.height())
        self.setGeometry(x - SHADOW_PAD, y - SHADOW_PAD,
                         panel.width() + SHADOW_PAD * 2, panel.height() + SHADOW_PAD * 2)

    def panel_global_rect(self) -> QRect:
        return self._panel_rect

    # -------------------------------------------------------------- 数据
    def reload_entries(self) -> None:
        self.entries, self.folder_ok, self.entries_total = read_entries_ex(self.cfg)
        self._clamp_page()
        if self._page_count() <= 1:
            self._wheel_acc = 0
        # 重新读盘后，旧的"第几格"可能对应到别的条目了，浮现进度必须整体作废；
        # 但鼠标可能还停在同一格上——那就按"当前可见度"接着走，
        # 既不闪回 0（每 2.5s 一次的后台重扫会闪），也不跳到 1。
        keep = self.hover_index if 0 <= self.hover_index < len(self.entries) else -1
        prev = self._labels.get(keep, [0.0])[0] if keep >= 0 else 0.0
        self._labels.clear()
        self.hover_index = keep
        if keep >= 0 and self.cfg.label_mode == "hover":
            self._labels[keep] = [prev, LABEL_IN, LABEL_IN, 1.0]

    def prefetch_icons(self) -> None:
        """预取图标，避免第一帧缺图标（取一个 128px 图标约 8ms）。"""
        px = int(round(ICON * (self.devicePixelRatioF() or 1.0)))
        for e in self.entries:
            ICONS.scaled(e.path, px)

    def trigger_rect(self) -> QRect:
        """兼容旧接口：所有触发带的包围盒（不再按面板外形外扩）。

        以前这里返回的是"面板外扩 trigger_pad、贴到屏幕边"的大矩形，跟真正的
        判定区（`trigger_bands`）早就不是一回事了 —— 居左分区那条 704px 宽的
        横带就是这么被误当成"感应区"的。现在直接取真实带子的并集。
        """
        bands = self.trigger_bands()
        if not bands:
            return QRect(self._panel_rect)
        r = QRect(bands[0])
        for b in bands[1:]:
            r = r.united(b)
        return r

    def trigger_bands(self) -> list[QRect]:
        """真正用来判定"鼠标是否进入分区"的区域：贴屏幕边缘的窄带。

        为什么不用整个面板大小的矩形：面板会随图标数量变宽变高，
        用面板面积当感应区等于"屏幕左上角四分之一都会弹出"，
        鼠标去点菜单、拖窗口时会被反复打断。窄带贴着屏幕物理边缘，
        命中难度反而更低（Fitts：边缘方向是无限深），误触也少得多。
        面板可见时，面板自身也算在感应区内（由 in_trigger 处理）。
        """
        g = self._work_area()
        band = max(2, self.cfg.trigger_pad)
        p = self._panel_rect
        a = self.cfg.anchor
        box = self._box()
        out: list[QRect] = []

        # 横向贴边带：居中锚点、以及 M5 的"整条上/下边"锚点。
        #
        # 居左/居右的分区不再往屏幕上下边缘铺横带：它们已经有一条纵向贴边带
        # （见下），而屏幕顶边现在是搜索浮窗的地盘 —— 左上角那 704px 横带会
        # 一路盖到屏幕正中，鼠标扫到"应用分区的上沿"就弹出图标，用户根本分不清
        # 自己碰的是上边还是左边。角落仍然好使：纵向带从屏幕顶一直铺到面板底，
        # (0,0) 和 (1919,0) 都落在带子里。
        top = a.startswith("top")
        if a.endswith("center") or a in ("top", "bottom"):
            y0 = g.top() if top else g.bottom() - band + 1
            if box is not None:
                # 整条边锚点：只认这条边和自己这段范围，不抢别的分区的边。
                x0 = max(g.left(), box.left())
                x1 = min(g.right(), box.right())
                out.append(QRect(x0, y0, max(1, x1 - x0 + 1), band))
            else:
                out.append(QRect(p.left(), y0, max(1, p.width()), band))

        # 纵向贴边带：左右锚点，从屏幕角落一路覆盖到面板底边；
        # M5 的"整条左/右边"锚点只覆盖自己框住的那一段。
        if a.endswith("left") or a == "left":
            if a == "left" and box is not None:
                y0 = max(g.top(), box.top())
                y1 = min(g.bottom(), box.bottom())
            else:
                y0 = g.top() if top else p.top()
                y1 = p.bottom() if top else g.bottom()
            out.append(QRect(g.left(), y0, band, max(1, y1 - y0 + 1)))
        elif a.endswith("right") or a == "right":
            if a == "right" and box is not None:
                y0 = max(g.top(), box.top())
                y1 = min(g.bottom(), box.bottom())
            else:
                y0 = g.top() if top else p.top()
                y1 = p.bottom() if top else g.bottom()
            out.append(QRect(g.right() - band + 1, y0, band, max(1, y1 - y0 + 1)))
        return out

    def in_trigger(self, pt: QPoint) -> bool:
        if self.isVisible() and self._panel_rect.contains(pt):
            return True
        return any(b.contains(pt) for b in self.trigger_bands())

    # -------------------------------------------------------------- 材质
    def style(self) -> LiquidStyle:
        """当前生效的液态玻璃参数。

        每次现读 `opts.material` 而不是缓存成字段：设置面板改完一个滑块就
        要立刻看见效果，缓存会让"改了没反应"变成一个必修的 bug。
        解析本身只是一次 dict 读取 + 十几个浮点，比起烘焙可以忽略。
        """
        return style_from_config(getattr(self.opts, "material", None))

    def _liquid_pad(self) -> int:
        return int(round(self.style().pad * (self.devicePixelRatioF() or 1.0)))

    def _backdrop_rect(self) -> QRect:
        """抓屏范围 = 面板 + 四周 pad。

        液态玻璃的弧面会**采样到面板外面**（把周围的桌面景色吸进边沿），
        所以抓屏必须比面板大一圈，否则边沿会采到黑边。
        """
        pad = self._liquid_pad()
        return self._panel_rect.adjusted(-pad, -pad, pad, pad)

    def _grab_backdrop(self) -> QImage:
        """抓面板四周（含 pad）的桌面画面（越界补边逻辑见 `grab_backdrop`）。"""
        return grab_backdrop(self._backdrop_rect(), screen=self._screen())

    def grabbing_unsafe(self) -> bool:
        """现在抓屏会不会拍到"本来不该在画面里"的东西。

        目前只有两个来源：资源管理器的文件拖影（见 FILE_DRAG_SETTLE_MS 的说明）、
        面板内部拖着图标排序（`_drag_active`）——后者虽是本进程的，但图标这时
        正是用 `_ghost` 小窗浮在面板上面，抓屏时它会被 Magnifier 排除掉，
        反而在背景里留下一块"没有图标"的洞。两条都按状态避开。
        判据里带上"左键还按着"是因为面板常常是在拖拽途中被悬停唤出的——
        那一刻 Qt 还没收到 dragEnter，`_file_drag` 仍是假，但画面上已经挂着
        拖影了。悬停正常弹出时没有按键按下，所以不会误伤。
        """
        if self._file_drag or self._drag_active or time.monotonic() < self._drag_settle_until:
            return True
        try:
            return bool(win32.user32.GetAsyncKeyState(0x01) & 0x8000)
        except Exception:
            return False

    def note_file_drag(self, active: bool) -> None:
        """拖文件进出面板时由拖放事件调用：这段时间的抓屏一律不可信。"""
        self._file_drag = active
        if not active:
            # 拖影不是松手瞬间就没的：DoDragDrop 返回之后系统才销毁它，
            # 所以再兜一段时间的冷静期，别在这几十毫秒里把拖影烘进玻璃。
            self._drag_settle_until = time.monotonic() + FILE_DRAG_SETTLE_MS / 1000.0
            QTimer.singleShot(FILE_DRAG_SETTLE_MS + 80, self._rebake_after_drag)

    def _rebake_after_drag(self) -> None:
        """拖影散尽之后补一次重烘，把这一程里攒下的变化补上。"""
        if not self.isVisible() or self._glass is None:
            return
        if self.grabbing_unsafe():
            return
        backdrop = self._grab_backdrop()
        if backdrop.isNull():
            return
        # 这张是干净的（抓屏时自己的窗口已经被 Magnifier 排除掉了），顺手存成
        # 底片：下次拖文件进来、面板正好在这时被悬停唤出，就有东西可复用，
        # 不必退到纯色。以前只在"显示之前"记底片，所以第一次弹出就赶上拖拽
        # 的那种情况会一路没有底片可用。
        self._last_backdrop = backdrop
        self._last_backdrop_rect = QRect(self._backdrop_rect())
        self._live_thumb = None             # 强制 refresh_live 认账
        self.prepare_material(backdrop, soft=False)
        self.update()

    def _safe_backdrop(self) -> QImage:
        """拖拽期间一张干净底片都没有时的兜底：铺一块纯色。

        现场抓屏会把拖影烘进去；而这时候连"上次显现前的背景"都还没有
        （多半是程序刚起来、第一次弹出就赶上拖文件）。用一块跟主题同色的
        平底顶上，玻璃看上去仍是"贴着桌面的一层"，只是没了细节；
        拖影散尽后 `_rebake_after_drag()` 会把它换回真背景。
        纯色是安全的：它不含任何屏幕像素，拖影再怎么样也进不来。
        """
        img = QImage(self._backdrop_rect().size(), QImage.Format_RGB32)
        img.fill(QColor(40, 40, 44) if self.dark else QColor(232, 232, 236))
        return img

    def _backdrop_image(self) -> QImage:
        """取面板背后的画面。

        面板可见时绝不能现场截屏——那会把玻璃自己截进去，得到"无限反射"的
        脏图（重扫/定时刷新时真的会发生）。可见时复用上次显现前的干净背景。
        Magnifier 的窗口排除能兜住这个场景，但复用更便宜也更稳。
        """
        if self.grabbing_unsafe():
            # 拖影/拖拽期间拿到的那张不能用：宁可拿旧的那张去缩放（玻璃本来就
            # 是模糊的折射，尺寸对不上也就是边上稍微糊一点），也不能把拖影
            # 连同它自带的一块桌面快照烘进去 —— 那会变成玻璃里的一小块"照片"。
            if self._last_backdrop is not None:
                return self._last_backdrop
            return self._safe_backdrop()
        if self.isVisible():
            if self._last_backdrop is not None and self._last_backdrop_rect == self._backdrop_rect():
                return self._last_backdrop
            return self._grab_backdrop()
        return self._grab_backdrop()

    def prepare_material(self, backdrop: QImage | None = None, soft: bool = True,
                         force: bool = True) -> None:
        """烘玻璃。

        `soft=False` 只烘清晰版——显示期间的 4Hz 刷新走这条路：入场那 0.2 秒
        才需要"更厚的那一层"，之后每次重烘都多算一遍等于白烧 30ms。

        `force=False` 表示"清晰版没坏就别重烘"：只补那层缺失的厚玻璃时用，
        否则为了 35ms 的厚玻璃要把 75ms 的清晰版再算一遍。
        """
        dpr = self.devicePixelRatioF() or 1.0
        size = self._panel_rect.size()
        fresh = True
        if backdrop is None:
            fresh = not self.grabbing_unsafe()
            backdrop = self._backdrop_image()
        if not self.isVisible() and fresh:
            # 只在"还没显示"时记录干净背景，供后续重扫时复用。
            # 拖拽期间拿到的那张不算数：它要么是复用的旧图（不是这块矩形），
            # 要么自带拖影，存下来就是把这几十毫秒的画面钉死一整轮。
            self._last_backdrop = backdrop
            self._last_backdrop_rect = QRect(self._backdrop_rect())
        theme = self.opts.theme
        style = self.style()
        # 主题判定统一走 theme.resolve_theme：全屏采样 + 迟滞 + 30 秒缓存，
        # 保证同一时刻所有分区深浅一致（以前每区按自己脚下亮度判，会一深一浅）。
        from . import theme as theme_mod
        self.dark = theme_mod.resolve_theme(theme, screen=self._screen())
        # 液态玻璃：预烘焙折射位移场，合成时只做一次 blit。
        if force or self._glass is None or self._backdrop_key != (size, dpr, style):
            self._glass = render_liquid(backdrop, size, self.dark, style, dpr)
            # 清晰版一换背景，那张"厚玻璃"就作废了：它是**上一块**背景烘出来的，
            # 而展开时前 45% 的行程画的就是它（见 paintEvent 里 soft→clear 的交叉
            # 淡入）。不扔的话，每次出现的第一帧都会闪一下旧桌面，然后才被清晰版
            # 盖过去 —— 用户看到的就是"一帧错误的背景一闪而过"。
            self._glass_soft = None
        if soft and self._glass_soft is None:
            # 入场时的"从糊到清"：多烘一份更厚的版本，交叉淡入。
            # 液态玻璃的"糊"不靠模糊（那会塑料），靠把厚度调大 + 边缘雾化加重。
            thick = LiquidStyle(**{**style.__dict__,
                                   "thickness": style.thickness * 1.35,
                                   "pad": max(style.pad, style.thickness * 1.35 / 0.92 + 2),
                                   "haze": min(0.32, style.haze * 2.0),
                                   "top_highlight": style.top_highlight * 1.15})
            self._glass_soft = render_liquid(backdrop, size, self.dark, thick, dpr)
            # 厚玻璃的内核只在"烘这张图"时用一次；留着它要占 3.9MB/区，
            # 四区加起来 15MB 白占。图留着，内核还回去。
            drop_kernel(size, thick, dpr)
        self._shadow = cached_shadow(size, int(round(style.radius)), dpr)
        self._backdrop_key = (size, dpr, style)
        self._material_at = time.perf_counter()

    def refresh_live(self) -> None:
        """面板显示期间的背景刷新（1Hz，内容没变就什么都不做）。

        只在面板真的可见时被调用：抓一次比面板大一圈的矩形 → 缩到 16×16
        灰度做指纹比对；和上次几乎一致（静止壁纸的常态）就直接返回，一次
        多余的重烘都不做。真的变了（视频、拖窗口、换壁纸）才重烘一次玻璃。

        判据是"有多少像素变了"，不是"最大差多大"：抓屏经过缩放/色彩转换
        会有几个色阶的抖动，只要有一个像素抖 2 就判变，会让静止壁纸也每秒
        重烘 4 次（每次 35ms ≈ 14% CPU）。实测静止桌面：变化像素 0/256；
        真的被窗口挡住时：255/256 像素差值 >8。所以取"超过 1/8 的像素变化
        才算变"，两端都留了很大余量。
        """
        if not self.isVisible() or self._glass is None:
            return
        if self.grabbing_unsafe():
            # 拖影挂在屏幕上：这一轮抓到的背景一定是脏的，跳过。
            # 松手后 `note_file_drag(False)` 会安排一次补烘。
            return
        backdrop = self._grab_backdrop()
        if backdrop.isNull():
            return
        # FastTransformation：指纹只判断"变没变"，最近邻足够；Smooth 缩
        # 800×464 要 15–25ms，而抓屏本身才 7ms。
        thumb = backdrop.scaled(16, 16, Qt.IgnoreAspectRatio,
                                Qt.FastTransformation).convertToFormat(QImage.Format_Grayscale8)
        raw = bytes(thumb.constBits())
        prev = self._live_thumb
        if prev is not None and len(prev) == len(raw):
            changed = sum(1 for a, b in zip(prev, raw) if abs(a - b) > 8)
            if changed <= len(raw) // 8:
                return
        self._live_thumb = raw
        self.prepare_material(backdrop, soft=False)
        self.update()

    def ensure_material(self, fresh_ms: int = 1500) -> None:
        """确保材质可用且不过期。

        每帧重烘没必要（桌面背后基本是静止的壁纸），但完全不重烘又会把
        "刚关掉的窗口"烙在玻璃里。折中：几何没变且 1.5 秒内烘过就直接用。
        """
        if self._glass is None or self._backdrop_key != (self._panel_rect.size(),
                                                        self.devicePixelRatioF() or 1.0,
                                                        self.style()):
            self.prepare_material()
        elif (time.perf_counter() - getattr(self, "_material_at", 0.0)) * 1000 > fresh_ms:
            self.prepare_material()

    def invalidate_material(self) -> None:
        self._glass = None
        self._glass_soft = None
        self._shadow = None
        self._backdrop_key = None
        self._live_thumb = None

    def release_images(self) -> None:
        """把所有"能省下来"的像素全部扔掉（最大化挂起时用）。

        和 `invalidate_material()` 的区别：那个只为"下次重烘"，玻璃以外的大块
        内存还留着。这里连神灯网格（41 张表 × 20 格）、图标位图和投影缓存一起
        放掉——打游戏时它们一分钱不值，回来重新烘一遍就行。

        底片（`_last_backdrop`）也一起扔掉：挂起期间屏幕早被别的程序占了，
        那张图已经不是"桌面的样子"，留着只会让唤醒后第一帧闪一张旧壁纸。
        """
        self.invalidate_material()
        self._last_backdrop = None
        self._last_backdrop_rect = None
        self._genie = None
        self._genie_img = None
        self._genie_p = 0.0
        self._genie_goal = 0.0
        self._genie_key = None
        self._content_ready = False
        self._closing = False
        self._shadow_icons.clear()

    # -------------------------------------------------------------- 神灯（漾开档）
    def _genie_orient(self) -> tuple[str, bool]:
        """漾开档沿哪根轴压进那个小口子、被吸住的是哪条边。

        左右贴边的分区是"从侧边抽出来"的，沿水平方向切条（`axis="x"`），
        吸口贴左右边；上下居中的分区和搜索浮窗一样沿竖直方向切（`axis="y"`）。
        `flip` 表示吸口在远端（右边/下边）。
        """
        a = self.cfg.anchor or ""
        if a.endswith("center") or a in ("top", "bottom"):
            return "y", a.startswith("bottom")
        return "x", a.endswith("right")

    def _genie_target(self, panel: QRectF) -> QRectF:
        """吸口：贴在分区所在那个角上的 148×30 小口子。

        原来漾开是从"贴边那条边的中点"往外铺，四个角是空的；改到角上之后
        玻璃从角落里被抽出来，视觉重心落到屏幕角，比一条边的中点更收得住。
        居中的锚点没有角，仍然留在贴上边那条边的中点（和搜索浮窗一样）。
        """
        w, h = float(GENIE_TARGET_W), float(GENIE_TARGET_H)
        a = self.cfg.anchor or ""
        if a.endswith("center") or a in ("top", "bottom"):
            x = panel.center().x() - w * 0.5
            y = panel.top() if a.startswith("top") else panel.bottom() - h
        elif a in ("left", "right"):
            # 整条边锚点：口子开在这条边的正中，从中间的缝里抽出来。
            x = panel.left() if a == "left" else panel.right() - w
            y = panel.center().y() - h * 0.5
        else:
            x = panel.left() if a.endswith("left") else panel.right() - w
            y = panel.top() if a.startswith("top") else panel.bottom() - h
        return QRectF(x, y, w, h)

    def _genie_snapshot(self, panel: QRectF) -> QImage:
        """把面板"落定后"的样子拍成一张静态图（神灯只用这一张变形）。

        用 `render()` 而不是 `grab()`：grab 抓的是屏幕合成后的像素，窗口还没
        show 的时候只会得到一张空图；render 会老实走一遍 paintEvent。拍完只
        留面板那一块 —— 窗口四周的投影留白对分区面板是空的（漾开档不画投影），
        带上只会让玻璃在口子里缩一圈、还偏个位。
        """
        full = QImage(self.size(), QImage.Format_ARGB32_Premultiplied)
        full.fill(Qt.transparent)
        self._genie_capture = True
        try:
            self.render(full)
        finally:
            self._genie_capture = False
        rect = QRect(int(round(panel.x())), int(round(panel.y())),
                     int(round(panel.width())), int(round(panel.height())))
        return full.copy(rect.intersected(full.rect()))

    def _ensure_genie(self, panel: QRectF) -> None:
        """按当前几何取一张网格（尺寸没变就复用上一次烘焙好的）。

        41 张表 × 20 条要 17ms，而分区面板的尺寸在几次悬停之间基本不变 ——
        每次展开都重烘等于把"该出现"的那一帧拖慢半拍。
        """
        anim = getattr(self.opts, "animation", "spring")
        style = anim if anim in GENIE_STYLE else "jelly"
        axis, flip = self._genie_orient()
        target = self._genie_target(panel)
        key = (self.width(), self.height(),
               round(target.x(), 1), round(target.y(), 1),
               round(target.width(), 1), round(target.height(), 1), style, axis, flip)
        if self._genie is None or self._genie_key != key:
            self._genie = GenieMesh(QRectF(panel), target, style, axis=axis, flip=flip,
                                    origin=QPointF(panel.x(), panel.y()))
            self._genie_key = key
        self._genie_style = style

    def _genie_panel(self) -> QRectF:
        return QRectF(SHADOW_PAD, SHADOW_PAD,
                      self._panel_rect.width(), self._panel_rect.height())

    def _start_genie_in(self) -> None:
        panel = self._genie_panel()
        # 先把弹簧摆到落定态再拍快照：paintEvent 里玻璃的交叉淡入是按 `t` 算的，
        # 从 0 起拍会得到一张透明图（快照=空，整段动画什么都看不见）。
        self.spring.value = 1.0
        self.spring.velocity = 0.0
        self.spring.target = 1.0
        self._anim_t0 = 0.0
        self._content_ready = True
        self._genie_img = self._genie_snapshot(panel)
        self._ensure_genie(panel)
        self._genie_p = 1.0        # 1=整块摊开，0=完全吸进口子
        self._genie_goal = 0.0
        self._closing = False
        # 玻璃由网格"倒"出来，弹簧这边直接摆到落定态：网格一收完，实时画面
        # 就是落定画面，不会再多晃一下（不然会看到"到位之后又抖一下"）。
        self._content_ready = False

    def _start_genie_out(self) -> None:
        panel = self._genie_panel()
        # 入场还没走完就收回：素材是现成的（快照拍的就是落定后的整块面板），
        # 直接从当前进度往回走。要是这里把 `_genie_p` 重置成 0，面板会先"啪"
        # 一下跳回满尺寸再重新收，等于把已经吸进去的那段又放一遍。
        if self._genie is None or self._genie_img is None:
            self._genie_img = self._genie_snapshot(panel)
            self._ensure_genie(panel)
            self._genie_p = 0.0
        if self._genie_p >= 1.0 - 1e-9:
            # 还没铺开就被收回：进度已经在终点，再往前走没有一帧可放 —— 直接收掉。
            # （鼠标"碰一下就划走"时就是这一路：入场刚起步、`_genie_p` 还停在 1.0，
            #  以前这里会把 goal 也设成 1.0，`_tick` 里 p == goal 不进推进段，
            #  定时器下一帧就停，窗口会一直挂在屏幕上，看得见一层透明玻璃。）
            self.update()
            self._finish_genie_out()
            return
        self._genie_goal = 1.0
        self._closing = True
        self.spring.value = 1.0
        self.spring.velocity = 0.0
        self.spring.target = 1.0
        self._anim_t0 = 0.0
        self._start_anim()

    def _reset_genie(self) -> None:
        # 网格本身留着（尺寸没变就不用重烘），只把这一程的状态清掉
        self._genie_img = None
        self._genie_p = 0.0
        self._genie_goal = 0.0
        self._closing = False
        self._content_ready = False

    def _finish_genie_out(self) -> None:
        self._genie_img = None
        self._genie_p = 0.0
        self._genie_goal = 0.0
        self._closing = False
        self._content_ready = False
        self.spring.value = 0.0
        self.spring.velocity = 0.0
        self.spring.target = 0.0
        self._live.stop()
        self.hide()
        self._drop_soft_glass()

    def settled(self) -> bool:
        """面板是不是"已经落定、可以接鼠标"。

        漾开档走神灯网格：弹簧一上来就摆在 1.0（玻璃由网格"倒"出来，不再靠
        透明度淡入），真正的进度在 `_genie_p` / `_genie_img` 上。只看
        `spring.value` 会让面板在展开途中就被点中（快照刚摊开一半时误触）。
        """
        if self.spring.value < 0.9:
            return False
        return self._genie_img is None

    # -------------------------------------------------------------- 显示控制
    def show_zone(self) -> None:
        if self.isVisible():
            # 正在收回去又被叫出来：把神灯掉头，别让窗口在眼前消失
            if self._closing:
                self._closing = False
                self._genie_goal = 0.0
                self.spring.target = 1.0
                self._start_anim()
            self.spring.target = 1.0
            return
        self._compute_geometry()
        # 面板要出来了：先把这一屏里取坏的启动器图标当场补一次（有上限，
        # 正常零开销），剩下的交给后台那轮重问。
        ICONS.heal([e.path for e in self.entries])
        ICONS.mark_due()
        self.ensure_material()               # 预热过就直接复用，省掉一次烘焙
        # 厚玻璃缺失时不要在这里补：一次 100ms，正好卡在"鼠标已经停够、该出现"的
        # 那一帧上，用户会觉得面板变迟钝。缺就缺这一次 —— paintEvent 会直接画清晰
        # 版（不做交叉淡入），等下一次 ensure_material 判定过期时连它一起重烘。
        anim = getattr(self.opts, "animation", "spring")
        if anim == "jelly" and self._glass is not None:
            # 漾开档的入场就是搜索浮窗那套神灯：整块面板压进角上的小口子再铺开
            self._start_genie_in()
        else:
            resp, zeta = motion.response_for(anim, entering=True)
            self.spring.configure(resp, zeta)
            # 起点不从 0 开始：0 会让前两帧几乎看不见，像"闪"进来的。
            # 凝珠的起点略低一点（0.06），因为它的形变本身已经提供了"从无到有"的过程。
            # 漾开必须真从 0 起：它是"从贴边那条缝里往外铺"，从 0.06 起会先冒出一小块
            # 完整的圆角矩形，再长成整块 —— 那一小块正是"浮现"的味道。
            self.spring.value = {"liquid": 0.06, "jelly": 0.0}.get(anim, 0.12)
            self.spring.velocity = 0.0
            self.spring.target = 1.0
            self._anim_t0 = time.perf_counter()
        self.show()
        self.raise_()
        bump_z_order()          # 跟手小窗据此重新浮到最前（拖拽中不该被盖住）
        if not self._mica_done:
            self._mica_done = True
            try:
                mica.apply_mica(int(self.winId()), self.dark)
            except Exception:
                pass
        self._live_thumb = None
        if not self._live.isActive():
            self._live.start()
        self._start_anim()

    def hide_zone(self, instant: bool = False) -> None:
        # 名字不能"留在半空中"：收起时清空所有浮现进度，下次展开干净重现
        self._labels.clear()
        # 收起后鼠标必然不在任何格子上；不重置的话下次展开 reload 会把
        # 旧格子的名字直接"点亮"（用户明明还没移上去）。
        self.hover_index = -1
        # 键盘选中的"接管权"也跟着收掉：否则下次弹出时鼠标停在哪一格都不会亮，
        # 得先晃一下鼠标才恢复（_kb_nav 只该在这一次展开里有效）。
        self._kb_nav = False
        if instant:
            self._reset_genie()
            self.spring.value = 0.0
            self.spring.target = 0.0
            self._live.stop()
            self.hide()
            self._drop_soft_glass()
            return
        if not self.isVisible():
            return
        anim = getattr(self.opts, "animation", "spring")
        if anim == "jelly" and self._glass is not None:
            # 收回也走神灯：整块面板压回角上的口子，收完再 hide
            self._start_genie_out()
            return
        resp, zeta = motion.response_for(anim, entering=False)
        self.spring.configure(resp, zeta)     # 出：比进快，符合"消失不应被注意到"
        self.spring.target = 0.0
        self._start_anim()

    def _drop_soft_glass(self) -> None:
        """收起后把「厚玻璃」还回去（1.1.8 内存回收）。

        `_glass_soft` 是入场所需的磨砂厚版（约 2MB/区，只在 `_paint_glass`
        的 `focus < 1` 即前 55% 行程里用）。面板一真正收起来它就是一张废图：
        丢了不花时间，下次展开若背景已过期，`ensure_material()` 会在 110ms
        停留窗口里连它一起重烘；若还新鲜就缺这一次交叉淡入，直接画清晰版
        （`_paint_glass` 里 `_glass_soft is None` → `focus = 1.0`）。
        """
        self._glass_soft = None

    def _start_anim(self) -> None:
        import time
        # 只在定时器还没跑起来时校准基准时间。已经跑着的时候如果重置，
        # 下一帧的 dt 会接近 0，动画看起来像卡了一拍（悬停时 set_hover
        # 每 16ms 都会被调用，这个坑很容易踩到）。
        if not self._timer.isActive():
            self._last_t = time.perf_counter()
            self._timer.start()

    def _tick(self, dt: float | None = None) -> None:
        import time
        now = time.perf_counter()
        if dt is None:
            dt = now - self._last_t
        self._last_t = now
        moving = self.spring.update(dt)
        # 漾开：神灯网格每帧按固定时长线性推进，中途掉头只改 goal（和搜索浮窗一致）。
        # 它自己就是"还在动"的唯一判据 —— 网格没走完，定时器绝不能停。
        if self._genie is not None and self._genie_img is not None \
                and self._genie_p != self._genie_goal:
            step = dt / max(0.05, GENIE_STYLE.get(self._genie_style, (0, 0.32, 0))[1])
            if self._genie_goal > self._genie_p:
                self._genie_p = min(self._genie_goal, self._genie_p + step)
                if self._closing and self._genie_p >= 0.9995:
                    self.update()
                    self._finish_genie_out()
                    return
            else:
                self._genie_p = max(self._genie_goal, self._genie_p - step)
                if self._genie_p <= 0.0005:
                    # 收进来了：弃掉快照与网格这一程的素材，回到实时画面
                    self._genie_img = None
                    self._genie_p = 0.0
                    self._genie_goal = 0.0
                    self._content_ready = True
            moving = True
        # 漾开：形变全部交给神灯网格，弹簧一到 1.0 也没有"余波"要等 ——
        # 定时器会不会停只看上面那段 `_genie_p` 有没有走到 goal。
        # （这里以前还有一段"等波晃完"的保活：那时玻璃是曲线自己长出来的，
        #  弹簧收敛后波形还在；现在波形由网格的 `_collapse` 吃掉了。）
        # 翻页弹簧：滚轮连滚时目标页被反复改写，弹簧会带着速度改向
        if abs(self.page_spring.value - self.page_spring.target) > 1e-6 or abs(self.page_spring.velocity) > 1e-3:
            if self.page_spring.update(dt):
                moving = True
        # 拖着图标翻页：等页面停稳再按"末尾鼠标位置 + 新页"重算落点。
        # 滑动途中算出来的格子会漂，所以这一步只能在收敛后做。
        # 注意这里不在上面那个 if 里：滚轮滚完、弹簧停了之后还得再对齐一次。
        if self._drag_active and abs(self.page_spring.value - self.page) <= 0.02:
            target = self._drop_index(self._drag_pt)
            if target >= 0 and target != self._drag_to:
                self._drag_to = target
                self._sync_push()      # 落点定了，挤走要重排
                moving = True
        # 到头回弹：指数衰减，约 110ms 后看不见（EDGE_MS 的意义就在这里）
        if abs(self._edge_nudge) > 0.01:
            self._edge_nudge *= math.exp(-dt / (EDGE_MS / 1000.0 / 3.0))
            moving = True
        elif self._edge_nudge:
            self._edge_nudge = 0.0
        # 挤走：被推到新格子的条目自己滑回去。必须参与 moving，
        # 否则最后一格会僵在半路（弹簧还没到 0 定时器就停了）。
        if self._push and self._advance_push(dt):
            moving = True
        # 拖拽期间必须持续重绘：落点判定与挤走动画都靠它。图标本身已经
        # 交给跟手小窗，这里每帧顺手把它的位置也推一下。
        if self._drag_active:
            moving = True
            self._sync_ghost()
            # 心跳：鼠标如果在窗口外松开（拖到屏幕角落、Alt+Tab、锁屏），
            # Qt 可能永远收不到 MouseButtonRelease，图标就会一直挂在光标上。
            # 每帧问一次系统"左键还按着吗"，没按了就地取消。
            # 演示图与单测用合成事件，系统那边没有按键，所以 DRAG_HEARTBEAT=False。
            if DRAG_HEARTBEAT and self.isVisible() and not (
                    win32.user32.GetAsyncKeyState(0x01) & 0x8000):
                self._cancel_drag()
        # 标签的浮现/消失：每格一条定时长补间（进 140ms / 出 90ms），出比进快。
        # 必须让 timer 保持活着，否则鼠标停住不动时字会卡在半透明。
        if self._labels:
            done = []
            for i, rec in list(self._labels.items()):
                start, elapsed, dur, goal = rec
                # 已经停在终点的记录不要再驱动重绘：否则名字显示期间
                # 16ms 定时器会一直空转，白白占用 60fps 的重绘预算。
                if abs(goal - rec[0]) < 1e-6 and elapsed >= dur:
                    continue
                elapsed += dt
                pr = min(1.0, elapsed / max(1e-6, dur))
                eased = 1.0 - (1.0 - pr) * (1.0 - pr)      # ease-out
                self._labels[i][1] = elapsed
                self._labels[i][0] = start + (goal - start) * eased
                if pr >= 1.0:
                    self._labels[i][0] = goal
                    done.append(i)
                moving = True
            for i in done:
                if self._labels[i][0] <= 1e-6:
                    del self._labels[i]                    # 已经完全隐去，不再占位
        self.update()
        if not moving:
            self._timer.stop()
            if self.spring.value <= 0.011:
                self._live.stop()
                self.hide()
                self._drop_soft_glass()

    # -------------------------------------------------------------- 渲染
    def paintEvent(self, ev) -> None:
        if self._glass is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        t = max(0.0, min(1.0, self.spring.value))
        panel = QRectF(SHADOW_PAD, SHADOW_PAD, self._panel_rect.width(), self._panel_rect.height())
        anim = getattr(self.opts, "animation", "spring")

        # 神灯：漾开档的入场/退场整块交给网格。这一程里**不画任何实时内容**——
        # 快照里已经是"落定后的样子"，再叠一层实时图标就会重影。
        if (self._genie is not None and self._genie_img is not None
                and self._genie_p > 0.0005 and not self._genie_capture):
            self._genie.paint(p, self._genie_img, smoothstep(self._genie_p))
            p.end()
            return

        # 位移：从贴边方向推入。两档共用，只是幅度不同。
        dx, dy = motion.slide(anim, self.cfg.anchor, t)

        # 缩放。浮现是均匀放大；凝珠是"挤压-拉伸"——冲得快时纵向拉长、
        # 横向收窄，落定时反向回弹一次。支点贴在屏幕边上，不是面板中心。
        # 漾开不在这里缩放：它的轮廓由神灯网格自己算（见 _genie 那一组方法），
        # 再整体缩一次会把网格的起伏盖掉，又变回"整体放大"。
        sx, sy = motion.scales(anim, t, self.spring.velocity, self.cfg.anchor)
        p.setOpacity(motion.opacity(anim, t, entering=self.spring.target > 0.5))
        piv = motion.pivot(panel, self.cfg.anchor) if anim in ("liquid", "jelly") else panel.center()
        p.translate(piv + QPointF(dx, dy))
        p.scale(sx, sy)
        p.translate(-piv)

        # 投影（跟着一起缩放）。漾开档在入场那 0.4 秒里画的是快照，影子已经烘在
        # 图里；落定之后这里不画 —— 分区面板的漾开档整档不画投影（整块圆角投影
        # 没法按网格曲线裁，画了也是"露一下就没了"）。
        if self._shadow is not None and anim != "jelly":
            p.drawImage(QPointF(panel.x() - SHADOW_PAD, panel.y() - SHADOW_PAD + 6 * t), self._shadow)

        # 玻璃本体：前 55% 的行程从"磨砂"交叉淡到"清晰"，之后完全是清晰版
        elapsed = 0.0
        if anim == "jelly" and self._anim_t0 > 0.0:
            elapsed = max(0.0, time.perf_counter() - self._anim_t0)
        progress = max(0.0, min(1.0, 0.12 + 0.88 * t))
        self._paint_glass(p, panel, anim, t, progress, elapsed)

        # 凝珠：一道高光从左扫到右。液态玻璃的"液"有一半来自这个——
        # 表面在动的时候，反光会跟着走；静止的玻璃只会有一个固定的亮边。
        if anim == "liquid" and t < 0.999:
            cx, sa = motion.sweep(t)
            if sa > 0.001:
                band = panel.width() * 0.42
                center = panel.left() + cx * panel.width()
                grad = QLinearGradient(QPointF(center - band, panel.top()),
                                       QPointF(center + band, panel.bottom()))
                white = 255 if self.dark else 255
                grad.setColorAt(0.0, QColor(white, white, white, 0))
                grad.setColorAt(0.5, QColor(white, white, white, int(255 * sa)))
                grad.setColorAt(1.0, QColor(white, white, white, 0))
                p.save()
                p.setClipPath(squircle_path(QRectF(panel), self.style().radius))
                p.setPen(Qt.NoPen)
                p.setBrush(grad)
                p.drawRect(QRectF(panel))
                p.restore()

        # 内容
        local = QRectF(panel)
        p.setClipPath(squircle_path(local, self.style().radius))
        if anim == "jelly" and not self._content_ready and not self._genie_capture:
            # 神灯还在播（这一帧不该走到这儿，保险），内容一律先按住
            p.end()
            return
        self._paint_content(p, local, t)
        p.end()

    def _paint_glass(self, p: QPainter, panel: QRectF, anim: str, t: float,
                     progress: float, elapsed: float) -> None:
        """画玻璃本体（三档共用）。

        浮现/凝珠：前 55% 的行程从"磨砂"交叉淡到"清晰"，之后完全是清晰版。
        漾开：神灯那 0.4 秒画的是快照（在 paintEvent 最前面就早退了），落定
        之后这里只画一次整块清晰玻璃，不做曲线裁剪 —— 曲线是入场时的事。
        """
        if anim == "jelly" and not self._content_ready and not self._genie_capture:
            # 神灯还没结束，这一帧不该画实时玻璃
            return
        # 厚玻璃可能刚被作废（背景变了、或正在 1Hz 刷新）：没有它就别做交叉
        # 淡入，直接按清晰版画满 —— 否则 focus 还停在 0 附近，整块面板会突然
        # 变透明一帧，那是比"闪旧背景"更糟的事。
        if self._glass_soft is None:
            focus = 1.0
        else:
            focus = max(0.0, min(1.0, (t - 0.45) / 0.55))
        if self._glass_soft is not None and focus < 0.999:
            p.save()
            p.setOpacity(p.opacity() * (1.0 - focus))
            p.drawImage(panel.topLeft(), self._glass_soft)
            p.restore()
        if focus > 0.001:
            p.save()
            p.setOpacity(p.opacity() * focus)
            p.drawImage(panel.topLeft(), self._glass)
            p.restore()

    def _paint_content(self, p: QPainter, panel: QRectF, t: float) -> None:
        fg = QColor(255, 255, 255, 234) if self.dark else QColor(18, 18, 20, 226)
        fg_dim = QColor(255, 255, 255, 140) if self.dark else QColor(30, 30, 34, 128)

        x = panel.x() + PAD
        y = panel.y() + PAD

        last_page = self._page_count()
        if self.opts.show_titles:
            f = QFont("Microsoft YaHei UI", 10)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            p.setPen(fg)
            count_w = 64.0 if (last_page > 1 or self.entries_total > len(self.entries)) else 40.0
            p.drawText(QRectF(x, y, panel.width() - PAD * 2 - count_w, TITLE_H),
                       Qt.AlignLeft | Qt.AlignVCenter, self.cfg.title)
            if self.entries:
                f2 = QFont("Microsoft YaHei UI", 9)
                p.setFont(f2)
                p.setPen(fg_dim)
                # 被 max_items 砍过就写 "31/80"：静默截断会让人以为文件丢了
                if self.entries_total > len(self.entries):
                    label = f"{len(self.entries)}/{self.entries_total}"
                else:
                    label = str(len(self.entries))
                p.drawText(QRectF(panel.right() - PAD - count_w, y, count_w, TITLE_H),
                           Qt.AlignRight | Qt.AlignVCenter, label)
            y += TITLE_H + TITLE_GAP

        if not self.entries:
            self._paint_empty(p, panel, fg, fg_dim)
            return

        cw, ch = self._cell_size()
        cols, rows = self._grid()

        pv = self.page_spring.value
        base = int(math.floor(pv + 1e-6))
        frac = pv - base
        if frac < 1e-4:
            frac = 0.0
        slide_w = panel.width() - PAD * 2

        # 翻页：两页并排，一页滑出、下一页滑入，都裁在玻璃圆角里。
        # 只用水平位移（transform），不重排、不重建 QImage —— 60fps 无压力。
        if frac <= 1e-4:
            self._paint_page(p, x, y, cw, ch, cols, rows, t, base, 0.0, 1.0, fg, fg_dim)
        else:
            self._paint_page(p, x, y, cw, ch, cols, rows, t, base, -frac * slide_w, 1.0, fg, fg_dim)
            self._paint_page(p, x, y, cw, ch, cols, rows, t, base + 1,
                             (1.0 - frac) * slide_w, 1.0, fg, fg_dim)

        if last_page > 1:
            self._paint_pager(p, panel, fg_dim, pv)

        # 被拎起来的那个图标不画在面板里：它已经交给跟手小窗（`_ghost`）了。
        # 画在这儿会被圆角裁剪，拖到面板边缘就停在边上。

    # -------------------------------------------------------------- 挤走
    def _cancel_drag(self) -> None:
        """就地取消拖拽：不重排、不发信号，把状态和弹簧都收干净。

        什么时候会用到：鼠标在窗口外松开（Qt 收不到 release）、Alt+Tab 切走、
        锁屏。没有这个兜底，图标会一直挂在光标上，而且下次点任何地方都还在拖。
        """
        if not self._drag_active:
            return
        self._drag_active = False
        self._drag_from = -1
        self._drag_to = -1
        self._push.clear()
        self._push_slot.clear()
        self._hide_ghost()
        self.update()

    def _preview_list(self) -> list[IconEntry]:
        """拖动中的预览顺序：把被拖的那条摘下来，插到落点。

        画格子时按这份顺序画，于是"插到哪"这件事自己就长成了
        "原来的位置空出来、后面的图标依次滑过去"——不需要单独维护
        一份"每个格子该显示谁"的映射。
        """
        if not self._drag_active or self._drag_from < 0 or self._drag_to < 0:
            return self.entries
        n = len(self.entries)
        if not (0 <= self._drag_from < n):
            return self.entries
        src = self._drag_from
        dst = max(0, min(n, self._drag_to))
        if src == dst:
            # 落点就是它自己的格子：什么都不用挪
            return self.entries
        out = list(self.entries)
        out.insert(dst, out.pop(src))
        return out

    def _drag_target_slot(self) -> int:
        """被拿起来那条在"预览顺序"里的下标 —— 也就是那格空槽。

        不能用 self._drag_to 直接当格子用：_drag_to 是插入位，取值 0…n，
        当它等于 n（插到队尾）时，条目实际落在 n-1 号格。
        """
        if not self._drag_active or self._drag_from < 0 or self._drag_from >= len(self.entries):
            return -1
        entry = self.entries[self._drag_from]
        for i, e in enumerate(self._preview_list()):
            if e is entry:
                return i
        return -1

    def _slot_rect_global(self, g: int) -> QRectF:
        """全局序号 g 对应的格子在屏幕上的矩形（用于落点滞回判断）。"""
        cap = max(1, self._page_capacity())
        cols, _rows = self._grid()
        cw, ch = self._cell_size()
        slot = g % cap
        r, c = divmod(slot, cols)
        x = self._panel_rect.x() + PAD + c * (cw + CELL_GAP)
        y0 = self._panel_rect.y() + PAD + (TITLE_H + TITLE_GAP if self.opts.show_titles else 0)
        return QRectF(x, y0 + r * (ch + ROW_GAP), cw, ch)

    def _paint_dragged(self, p: QPainter, panel: QRectF, t: float, fg: QColor) -> None:
        """（已废弃）被拎起来的图标以前画在面板里。

        现在改由 `_sync_ghost()` 驱动独立的跟手小窗 `_ghost`：面板是圆角裁剪的，
        画在这里拖到边缘就停在边上。这个方法保留为空壳，避免外部调用报错。
        """
        return

    def _sync_ghost(self) -> None:
        """把跟手小窗摆到光标下面，并喂它图标与影子。

        图标中心 = 光标 − `_grab_off`（按住图标中心以外的地方时，图标不会
        在拖起瞬间跳到光标正中心）。影子用 `_drag_shadow` 的剪影，和面板里
        那版一致，所以从"面板里拎起来"到"小窗接管"看不出换手。
        """
        if not self._drag_active or self._drag_from < 0 or self._drag_from >= len(self.entries):
            self._hide_ghost()
            return
        entry = self.entries[self._drag_from]
        dpr = self.devicePixelRatioF() or 1.0
        px = int(round(ICON * dpr))
        pm = ICONS.scaled(entry.path, px)
        if pm.isNull():
            self._hide_ghost()
            return
        shadow = self._drag_shadow(entry.path, pm)
        self._ghost.set_item(pm, shadow, self.dark, dpr)
        center = QPointF(self._drag_pt) - self._grab_off
        self._ghost.move_center(center)
        if not self._ghost.isVisible():
            self._ghost.show()
            self._ghost.raise_()
            self._ghost_epoch = _Z_EPOCH
            # 跟手小窗也是"本程序的一块玻璃"：它压在面板上时，别的分区若
            # 恰好要抓背景，会把图标连它下面那块面板一起烘进去。登记进
            # 排除表，Magnifier 抓屏时直接跳过它（和搜索浮窗一个待遇）。
            register_exclusion(self._ghost)
        elif getattr(self, "_ghost_epoch", -1) != _Z_EPOCH:
            # 有别的分区（比如把图标拖过去的那个置顶区）刚 show_zone 过、
            # 把自己 raise 到了最前，把跟手小窗压下去了。重新提回来，
            # 图标才能压在目标面板上面 —— 但它只是屏幕上的一个小窗，
            # 抓屏时被 Magnifier 排除，不会跟壁纸一起被烘进玻璃。
            self._ghost.raise_()
            self._ghost_epoch = _Z_EPOCH

    def _hide_ghost(self) -> None:
        ghost = getattr(self, "_ghost", None)
        if ghost is None:
            return
        if ghost.isVisible():
            ghost.hide()
        unregister_exclusion(ghost)         # 收起来了就不用再让抓屏绕开它
        self._ghost_epoch = -1

    def _drag_shadow(self, path: str, pm: QPixmap) -> QPixmap | None:
        """把图标剪影成一张半透明的软影，当"浮起来"的影子用。

        做法：先用图标自己的 alpha 当蒙版铺一层黑，再缩小到三分之一、又拉回原尺寸
        （两次平滑缩放），边缘就糊开了——比真的做一遍高斯便宜得多。
        影子必须是软的：硬边的黑色剪影看起来就是"图标下面垫了一块深色板"，
        和直接画圆角底板没什么区别。

        每帧现做一张 52×52 的图并不贵，但拖动是 60fps、同一张图会在很多帧里
        重复用，所以缓存一份。键里带 cacheKey：同一个路径的图标被换了之后
        （快捷方式指向的目标改了图标），宽度可能一样，只有 cacheKey 能区分。
        """
        if not pm.width() or not pm.height():
            return None
        key = (path, pm.width(), pm.cacheKey())
        cached = self._shadow_icons.get(key)
        if cached is not None:
            return cached
        w, h = pm.width(), pm.height()
        sil = QPixmap(pm.size())
        sil.fill(Qt.transparent)
        sp = QPainter(sil)
        sp.drawPixmap(0, 0, pm)
        sp.setCompositionMode(QPainter.CompositionMode_SourceIn)
        sp.fillRect(sil.rect(), QColor(0, 0, 0, 160))
        sp.end()
        small = sil.scaled(max(1, w // 3), max(1, h // 3),
                           Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        shadow = small.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if len(self._shadow_icons) > 64:
            self._shadow_icons.clear()
        self._shadow_icons[key] = shadow
        return shadow

    def _cell_origin_global(self, g: int) -> QPointF:
        """第 g 个条目所在格子的左上角（屏幕坐标）。"""
        cap = max(1, self._page_capacity())
        cols, _rows = self._grid()
        cw, ch = self._cell_size()
        slot = g % cap
        r, c = divmod(slot, cols)
        x = self._panel_rect.x() + PAD + c * (cw + CELL_GAP)
        y0 = self._panel_rect.y() + PAD + (TITLE_H + TITLE_GAP if self.opts.show_titles else 0)
        return QPointF(x, y0 + r * (ch + ROW_GAP))

    def _sync_push(self) -> None:
        """按新的预览顺序，给每个"换了格子"的条目种一条位移弹簧。

        做法是 FLIP：条目换格子时，先把它画在"它上一步在的那个位置"
        （offset = 旧位置 - 新位置），再把 offset 的目标设成 0，
        弹簧自己把它送回新格子。这样连续拖动时看起来是"被推着走"，
        而不是每帧瞬移。
        """
        if not self._drag_active:
            self._push.clear()
            self._push_slot.clear()
            return
        order = self._preview_list()
        cap = max(1, self._page_capacity())
        cols, _rows = self._grid()
        cw, ch = self._cell_size()
        new_slot: dict[str, int] = {}
        for i, e in enumerate(order):
            new_slot[e.path] = i
        held = ""
        if 0 <= self._drag_from < len(self.entries):
            held = self.entries[self._drag_from].path
        # 掉队的条目（被删/被重排出去的）把弹簧一起清掉，别留着长草
        for path in [k for k in self._push if k not in new_slot]:
            self._push.pop(path, None)
            self._push_slot.pop(path, None)

        for path, new in new_slot.items():
            if path not in self._push:
                self._push[path] = (Spring(response=PUSH_RESPONSE),
                                    Spring(response=PUSH_RESPONSE))
            px, py = self._push[path]
            if path == held:
                # 被拎起来那条不在格子里画（它跟着光标），它的位移必须归零：
                # 空槽是按"格子坐标 + 位移"画的，留个旧位移会把槽也一起拖走。
                px.value = py.value = 0.0
                px.velocity = py.velocity = 0.0
                px.target = py.target = 0.0
                continue
            old = self._push_slot.get(path)
            if old is not None and old != new and (old // cap) == (new // cap):
                # 同一页内换了格子：把"上一步的位置"折算成像素偏移。
                # 注意要**累加**到弹簧当前值上，不能直接覆盖：连续拖动时
                # 落点会被连续改写，每次只覆盖的话前几格攒下的位移就丢了，
                # 条目会从中间某个位置突然跳回新格（看着像"闪一下"）。
                cw2 = cw + CELL_GAP
                ch2 = ch + ROW_GAP
                ox, oy = old % cap, new % cap
                dr0, dc0 = divmod(ox, cols)
                dr1, dc1 = divmod(oy, cols)
                dx = (dc0 - dc1) * cw2
                dy = (dr0 - dr1) * ch2
                if abs(dx) > 0.01 or abs(dy) > 0.01:
                    px.value += dx
                    py.value += dy
                    px.velocity = py.velocity = 0.0
            elif old is None:
                px.value = py.value = 0.0
            px.target = py.target = 0.0
        self._push_slot = new_slot

    def _advance_push(self, dt: float) -> bool:
        """推进所有位移弹簧，返回是否还有在动的。"""
        moving = False
        for px, py in self._push.values():
            if abs(px.value) > 1e-4 or abs(px.velocity) > 1e-3:
                if px.update(dt):
                    moving = True
            if abs(py.value) > 1e-4 or abs(py.velocity) > 1e-3:
                if py.update(dt):
                    moving = True
        return moving

    def _push_offset(self, path: str) -> tuple[float, float]:
        pair = self._push.get(path)
        if pair is None:
            return 0.0, 0.0
        return pair[0].value, pair[1].value

    def _paint_page(self, p: QPainter, x: float, y: float, cw: float, ch: float,
                    cols: int, rows: int, t: float, page: int, dx: float,
                    layer_alpha: float, fg: QColor, fg_dim: QColor) -> None:
        """画第 page 页的全部格子，整体平移 dx。"""
        if page < 0 or page >= self._page_count():
            return
        cap = self._page_capacity()
        start = page * cap
        items = self._preview_list()[start:start + cap]
        if not items:
            return
        px = int(round(ICON * self.devicePixelRatioF()))
        p.save()
        p.setOpacity(p.opacity() * layer_alpha)
        p.translate(dx + self._edge_nudge, 0.0)
        for slot, entry in enumerate(items):
            g = start + slot                       # 全局序号：悬停/标签/拖拽都用它
            r = slot // cols
            c = slot % cols
            cx = x + c * (cw + CELL_GAP)
            cy = y + r * (ch + ROW_GAP)
            cell = QRectF(cx, cy, cw, ch)

            # 挤走：上一步在这一格、这一步被推到那一格的条目，先画在旧位置，
            # 再由弹簧送回新格子。位移只作用在本格，不影响邻居的排版。
            off_x, off_y = self._push_offset(entry.path)
            if abs(off_x) > 0.01 or abs(off_y) > 0.01:
                cell.translate(off_x, off_y)

            # 错峰：同一页里越靠后越晚出现，但总时长封顶
            delay = min(0.55, c * 0.020 + r * 0.012)
            k = 0.0 if t <= 0 else max(0.0, min(1.0, (t - delay) / max(0.001, 1 - delay)))
            if k <= 0.001:
                continue

            p.save()
            p.setOpacity(p.opacity() * k)
            if not entry.exists:
                # 置顶条目指向的文件被删/改名：画成半透明，避免"点了没反应"的困惑
                p.setOpacity(p.opacity() * 0.42)

            # 被拎起来那个图标不在这里画：它浮在跟手小窗里（_sync_ghost）。
            # 这里只留一个凹槽，告诉人"松手会落在这"，也让后面的图标有个
            # 明确的终点可以滑过去。
            if self._drag_active and g == self._drag_target_slot():
                hole = QRectF(cell.x() + 3, cell.y() + 3, cell.width() - 6, cell.height() - 6)
                p.setPen(QPen(QColor(255, 255, 255, 46) if self.dark else QColor(0, 0, 0, 34), 1.2,
                              Qt.DashLine))
                p.setBrush(QColor(255, 255, 255, 12) if self.dark else QColor(0, 0, 0, 8))
                p.drawPath(squircle_path(hole, 13))
                p.restore()
                continue

            # 悬停胶囊（拖动期间不画：光标在图标上，底下的格子不该亮）
            if not self._drag_active and g == self.hover_index:
                hl = QRectF(cell.x() + 2, cell.y() + 1, cell.width() - 4, cell.height() - 2)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 28) if self.dark else QColor(0, 0, 0, 16))
                p.drawPath(squircle_path(hl, 14))
            if not self._drag_active and g == self.pressed_index:
                p.setBrush(QColor(255, 255, 255, 16) if self.dark else QColor(0, 0, 0, 10))
                p.setPen(Qt.NoPen)
                p.drawPath(squircle_path(
                    QRectF(cell.x() + 2, cell.y() + 1, cell.width() - 4, cell.height() - 2), 14))

            # 图标
            pm = ICONS.scaled(entry.path, px)
            iw = pm.width() / self.devicePixelRatioF()
            ih = pm.height() / self.devicePixelRatioF()
            target = ICON
            sw = iw if iw else target
            sh = ih if ih else target
            ix = cell.center().x() - sw / 2
            hover_mode = self.cfg.label_mode == "hover"
            if hover_mode:
                # 图标贴格子上沿，把格子下沿留给"浮现时临时占用"的名字。
                # 若让图标在 64px 的格子里居中，图标底边会压到名字的第一行。
                iy = cell.y() + 1
            else:
                iy = cell.y() + (ICON - sh) / 2 + 1
            p.drawPixmap(QPointF(ix, iy), pm)

            # "新到、还没打开过"的小点。画在图标右下角的圆角底座上，
            # 而不是格子右下角：图标是 52px 的方块，四周常留白，画在格角
            # 会飘在半空、看着像脏点。打开一次（activate_index）就没了。
            if entry.is_new and entry.exists:
                # 已经不存在的条目（置顶里删掉的快捷方式）不画点：它连图标都是
                # 半透明的占位，再加个"新"的蓝点会让人以为点开还能用。
                lw = max(1.0, 1.4 / (self.devicePixelRatioF() or 1.0))
                r = 3.4
                # 注意别用 dx/dy：那是本页的平移量，重名会让人以为点也跟着滑
                dot_x = ix + sw - r - 1.0
                dot_y = iy + sh - r - 1.0
                p.setPen(Qt.NoPen)
                # 深色主题用浅蓝，浅色主题用蓝：都要能从背后的玻璃里跳出来
                dot = QColor(90, 170, 255) if not self.dark else QColor(120, 190, 255)
                # 先垫一圈同色底，让小点从图标本身的深浅色块里"断开"，
                # 否则叠在白色图标上会看不见
                halo = QColor(20, 22, 28, 150) if self.dark else QColor(250, 250, 252, 190)
                p.setBrush(halo)
                p.drawEllipse(QPointF(dot_x, dot_y), r + lw * 1.6, r + lw * 1.6)
                p.setBrush(dot)
                p.drawEllipse(QPointF(dot_x, dot_y), r, r)

            # 标签
            f = QFont("Microsoft YaHei UI", 8)
            p.setFont(f)
            fm = QFontMetrics(f)
            label = entry.name
            elided = fm.elidedText(label, Qt.ElideMiddle, int(cw) - 6)
            if hover_mode:
                # 只在鼠标停在这一格时浮现：淡入 + 向上 3px 的位移，
                # 让名字像从图标底下"升"出来，而不是啪一下出现。
                a = self.label_alpha(g)
                if a > 0.01:
                    p.save()
                    p.setOpacity(p.opacity() * a)
                    p.setPen(fg)
                    p.translate(0, -3.0 * (1.0 - a))
                    p.drawText(QRectF(cell.x(), cell.y() + ICON + 2, cw, LABEL_H),
                               Qt.AlignHCenter | Qt.AlignTop, elided)
                    p.restore()
            else:
                p.setPen(fg if g == self.hover_index else QColor(fg.red(), fg.green(), fg.blue(), 205))
                p.drawText(QRectF(cell.x(), cell.y() + ICON + ICON_LABEL_GAP, cw, LABEL_H),
                           Qt.AlignHCenter | Qt.AlignTop, elided)
            p.restore()
        p.restore()

    def _paint_pager(self, p: QPainter, panel: QRectF, fg_dim: QColor, pv: float) -> None:
        """底部页码点。超过 DOTS_MAX 页就换成 "3/12" 文本。

        点的位置跟着弹簧走（pager 也是一个连续量），所以连滚时点是"滑"过去的，
        不会一格一格跳。
        """
        n = self._page_count()
        cy = panel.bottom() - PAD - PAGER_H / 2 + 2
        cx = panel.center().x()
        p.setPen(Qt.NoPen)
        if n <= DOTS_MAX:
            total_w = (n - 1) * DOT_GAP
            x0 = cx - total_w / 2
            for i in range(n):
                d = abs(pv - i)
                a = max(0.0, 1.0 - min(1.0, d))         # 离得越近越亮
                r = DOT_R * (0.82 + 0.30 * a)
                col = QColor(fg_dim)
                col.setAlpha(int(70 + 150 * a))
                p.setBrush(col)
                p.drawEllipse(QPointF(x0 + i * DOT_GAP, cy), r, r)
        else:
            f = QFont("Microsoft YaHei UI", 8)
            p.setFont(f)
            col = QColor(fg_dim)
            col.setAlpha(190)
            p.setPen(col)
            p.drawText(QRectF(panel.x() + PAD, cy - 8, panel.width() - PAD * 2, 16),
                       Qt.AlignCenter, f"{int(round(pv)) + 1}/{n}")
            p.setPen(Qt.NoPen)

    def empty_message(self) -> str:
        """空分区时说什么。抽成函数，测试可以直接断言文案（不用 OCR）。"""
        if not self.folder_ok:
            return "文件夹不存在"
        if self.cfg.source == "pinned":
            return "还没有置顶项\n右键任意图标 →「加入置顶专区」"
        if self.cfg.source == "folder":
            return "这个文件夹是空的"
        if self.cfg.kind == "apps":
            return "这里还没有应用\n把快捷方式放到桌面，它会自动出现在这"
        if self.cfg.kind == "docs":
            return "这里还没有文档"
        return "这个分区还是空的"

    def _paint_empty(self, p: QPainter, panel: QRectF, fg: QColor, fg_dim: QColor) -> None:
        box = QRectF(panel.x() + PAD, panel.y() + PAD + (TITLE_H + TITLE_GAP if self.opts.show_titles else 0),
                     panel.width() - PAD * 2, panel.height() - PAD * 2 - TITLE_H - TITLE_GAP)
        p.setPen(QPen(QColor(255, 255, 255, 26) if self.dark else QColor(0, 0, 0, 22), 1.4, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawPath(squircle_path(box.adjusted(0, 0, 0, -2), 16))

        f = QFont("Microsoft YaHei UI", 9)
        p.setFont(f)
        p.setPen(fg_dim)
        p.drawText(box, Qt.AlignCenter, self.empty_message())

    # -------------------------------------------------------------- 分页
    def go_page(self, page: int, animate: bool = True) -> None:
        """翻到第 page 页（越界时弹一下再回来，而不是无声无息）。"""
        last = self._page_count() - 1
        if page < 0 or page > last:
            # 往"上一页"方向滚（page<0）要往右挤，往"下一页"方向滚要往左挤
            self._nudge(1.0 if page < 0 else -1.0)
            return
        if page == self.page:
            return
        self.page = page
        self.page_spring.target = float(page)
        if not animate:
            self.page_spring.value = float(page)
            self.page_spring.velocity = 0.0
        # 翻页后原来那格的悬停失效了，否则名字会停在半空
        self.hover_index = -1
        self._labels.clear()
        # 正在拖着图标翻页时，拖拽状态必须留着 —— 否则"按住图标滚滚轮"
        # 会把拖拽当场作废，松手变成一次无效单击，看起来就是"拖不过去"。
        if not self._drag_active:
            self.pressed_index = -1
            self._drag_from = -1
            self._drag_to = -1
        self._live_thumb = None
        self._start_anim()
        self.update()

    def _nudge(self, direction: float) -> None:
        """已经在第一/最后一页还继续滚：整片内容朝该方向挤一下再弹回。

        这是"到头了"的反馈，不是动画本身 —— 110ms 内指数回位，比画一行
        "已经是最后一页"的字更不打扰。用指数衰减而不是定时器：
        连滚时每次都是"再推一下"，重设幅度而不叠加，所以不会越推越远。
        """
        self._edge_nudge = EDGE_NUDGE * direction
        self._start_anim()
        self.update()

    def wheelEvent(self, ev) -> None:
        if not self.settled():
            return
        if self._page_count() <= 1:
            ev.ignore()
            return
        # 一格滚轮 = 一页。触控板的小增量会被累积，避免轻轻一划跳三页。
        delta = ev.angleDelta().y()
        if delta == 0:
            ev.ignore()
            return
        self._wheel_acc = getattr(self, "_wheel_acc", 0) + delta
        step = 120
        while self._wheel_acc >= step:
            self._wheel_acc -= step
            self.go_page(self.page - 1)
        while self._wheel_acc <= -step:
            self._wheel_acc += step
            self.go_page(self.page + 1)
        ev.accept()

    # -------------------------------------------------------------- 命中
    def cell_at(self, global_pos: QPoint) -> int:
        """命中的全局条目序号。翻页后按当前页映射回全局。"""
        if not self._panel_rect.contains(global_pos):
            return -1
        # 翻页动画进行中，屏幕上那半格既不是上一页也不是下一页：这时候
        # 报"光标在某格上"会让名字浮现在一个正在滑走的位置上。宁可不命中。
        if abs(self.page_spring.value - self.page) > 0.02:
            return -1
        local = QPoint(global_pos.x() - self._panel_rect.x(), global_pos.y() - self._panel_rect.y())
        cx0, cy0 = PAD, PAD + (TITLE_H + TITLE_GAP if self.opts.show_titles else 0)
        cw, ch = self._cell_size()
        cols, _rows = self._grid()
        col = int((local.x() - cx0) // (cw + CELL_GAP))
        row = int((local.y() - cy0) // (ch + ROW_GAP))
        if col < 0 or col >= cols or row < 0:
            return -1
        idx = row * cols + col
        if idx >= self._page_capacity():
            return -1
        # 判断是否落在单元格内（避免 gap 也算命中）
        cxx = cx0 + col * (cw + CELL_GAP)
        cyy = cy0 + row * (ch + ROW_GAP)
        if not QRect(int(cxx), int(cyy), int(cw), int(ch)).contains(local):
            return -1
        g = self._page_start() + idx
        if g >= len(self.entries):
            return -1
        return g

    def _drop_index(self, global_pos: QPoint, page: int | None = None) -> int:
        """拖拽落点：夹到网格范围内，不像 cell_at 那样在缝隙里返回 -1。

        拖拽时需要"离哪格最近就插到哪格"，手指/鼠标停在两格之间是常态。

        page 指定"按哪一页的格子算落点"。翻页动画期间画面上的位置和
        self.page 对不上，所以算落点必须等停稳之后按新页重算一次，
        不能沿用滑动途中算出来的旧值。

        返回值是"插入位"：0…len(entries) 都合法。最后一个位置 n 表示
        "插到所有条目后面"——挤走要靠它，否则永远插不到队尾。
        """
        if not self._panel_rect.contains(global_pos) or not self.entries:
            return -1
        pg = self.page if page is None else page
        local = QPoint(global_pos.x() - self._panel_rect.x(),
                       global_pos.y() - self._panel_rect.y())
        cx0, cy0 = PAD, PAD + (TITLE_H + TITLE_GAP if self.opts.show_titles else 0)
        cw, ch = self._cell_size()
        cols, _rows = self._grid()
        col = int((local.x() - cx0) // (cw + CELL_GAP))
        row = int((local.y() - cy0) // (ch + ROW_GAP))
        col = max(0, min(cols - 1, col))
        row = max(0, row)
        slot = min(self._page_capacity() - 1, row * cols + col)
        g = pg * self._page_capacity() + slot
        return min(len(self.entries), g)

    def label_alpha(self, idx: int) -> float:
        """某一格名字当前的可见度（0..1）。always 的区恒为 1。"""
        if self.cfg.label_mode != "hover":
            return 1.0
        cur = self._labels.get(idx)
        return float(cur[0]) if cur else 0.0

    def set_hover(self, idx: int) -> None:
        """鼠标现在停在第 idx 格（-1 = 不在任何格子上）。

        这里刻意不做 "idx == self.hover_index 就返回" 的增量短路：那样一旦
        hover_index 被别处重置成 -1（重扫 reload_entries、置顶刷新、拖拽重排都会），
        先前那格的记录就永远停在 goal=1.0，名字再也不消失 —— 用户报告的
        "移走鼠标后名字有时不消失，要重新移上去再移走" 就是这个。
        所以每次都把"该亮的那格"和"该灭的格子"对齐一遍，成本只是一两个字典项。
        """
        changed = idx != self.hover_index
        self.hover_index = idx
        if self.cfg.label_mode == "hover":
            # 1) 光标下的那格必须有一条 goal=1 的记录（没有就补，正在淡出就掉头）
            if idx >= 0:
                cur = self._labels.get(idx)
                if cur is None:
                    self._labels[idx] = [0.0, 0.0, LABEL_IN, 1.0]
                    changed = True
                elif cur[3] < 1.0:
                    cur[2] = LABEL_IN      # 时长换成进场
                    cur[3] = 1.0           # 目标改回显示
                    cur[1] = 0.0           # 从当前值接着走，不跳
                    changed = True
            # 2) 其余所有记录安排淡出（不能只处理 hover_index 那一格）
            for i, rec in self._labels.items():
                if i == idx:
                    continue
                if rec[3] != 0.0:
                    rec[2] = LABEL_OUT
                    rec[3] = 0.0
                    rec[1] = 0.0
                    changed = True
            if changed:
                self._start_anim()   # 鼠标停住不动也要继续推进标签动画
        if changed:
            self.update()

    def set_hover_mouse(self, idx: int) -> None:
        """鼠标悬停（主程序每帧喂进来）。

        键盘选过格之后就把光标位置暂时按住：否则 _tick 每 16ms 用鼠标坐标
        算一次，方向键刚移动的那格立刻被打回光标下那格，键盘等于没用。
        鼠标真的动一下（mouseMoveEvent）才把控制权交还。
        """
        if self._kb_nav:
            return
        self.set_hover(idx)

    def _kb_current(self) -> int:
        """键盘操作从哪一格开始：已经选着就用它，否则用本页第一格。"""
        start = self._page_start()
        cap = self._page_capacity()
        n = len(self.entries)
        cur = self.hover_index
        if start <= cur < min(start + cap, n):
            return cur
        return start if n > start else -1

    def _kb_select(self, idx: int) -> None:
        """把键盘选中挪到全局序号 idx（越界就夹到本页内）。"""
        n = len(self.entries)
        if n <= 0:
            return
        start = self._page_start()
        cap = self._page_capacity()
        last = min(start + cap, n) - 1
        idx = max(start, min(last, idx))
        self._kb_nav = True
        self.set_hover(idx)
        self._start_anim()

    def keyPressEvent(self, ev) -> None:
        """键盘操作：方向键选格、Enter 打开、Esc 收起。

        这里刻意不画额外的东西（不描焦点框、不加提示条）：选中态复用鼠标悬停
        的那圈胶囊和浮现的名字，看起来和用鼠标指着一样。
        """
        if not self.settled():
            return
        key = ev.key()
        cols, _rows = self._grid()
        n = len(self.entries)
        cur = self._kb_current()

        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            if cur < 0:
                return
            # 还没选过任何一格：第一次按键就选中本页第一格，
            # 而不是"从第一格再往右挪一格"（那会跳过第 0 格）。
            start0 = self._page_start()
            if not (start0 <= self.hover_index < min(start0 + self._page_capacity(), n)):
                self._kb_select(start0)
                ev.accept()
                return
            if key == Qt.Key_Left:
                nxt = cur - 1
            elif key == Qt.Key_Right:
                nxt = cur + 1
            elif key == Qt.Key_Up:
                nxt = cur - cols
            else:
                nxt = cur + cols
            # 跨页：走到本页边界外就翻一页，并落到新页的第一格/最后一格
            start = self._page_start()
            cap = self._page_capacity()
            last = min(start + cap, len(self.entries)) - 1
            if nxt < start or nxt > last:
                page = self.page + (-1 if nxt < start else 1)
                last_page = self._page_count() - 1
                if page < 0 or page > last_page:
                    self._nudge(1.0 if page < 0 else -1.0)
                    return
                self.go_page(page, animate=False)
                # 往后翻落到新页第一格，往前翻落到新页最后一格
                new_start = self._page_start()
                self._kb_select(new_start if nxt > last else
                                min(new_start + self._page_capacity(), n) - 1)
                return
            self._kb_select(nxt)
            ev.accept()
            return

        if key in (Qt.Key_PageUp, Qt.Key_PageDown):
            page = self.page + (-1 if key == Qt.Key_PageUp else 1)
            if 0 <= page <= self._page_count() - 1:
                self.go_page(page, animate=False)
                self._kb_select(self._page_start())
            ev.accept()
            return

        if key == Qt.Key_Home:
            self._kb_select(self._page_start())
            ev.accept()
            return
        if key == Qt.Key_End:
            self._kb_select(min(self._page_start() + self._page_capacity(),
                                len(self.entries)) - 1)
            ev.accept()
            return

        if key in (Qt.Key_Return, Qt.Key_Enter):
            if cur >= 0:
                self.activate_index(cur)
            ev.accept()
            return

        if key == Qt.Key_Escape:
            self.request_hide.emit()
            ev.accept()
            return

        # 其它键交给默认处理（Tab 之类的系统行为别吞掉）
        super().keyPressEvent(ev)

    # ------------------------------------------------------- 资源管理器拖入
    def _dropped_paths(self, ev) -> list[str]:
        md = ev.mimeData()
        if md is None or not md.hasUrls():
            return []
        out: list[str] = []
        for u in md.urls():
            if u.isLocalFile():
                p = u.toLocalFile()
                if p:
                    out.append(p)
        return out

    def dragEnterEvent(self, ev) -> None:
        if not self.settled():
            ev.ignore()
            return
        if self._dropped_paths(ev):
            # 从这一刻起画面上有系统的拖影窗口了（图标 + 一圈它自己拍的桌面
            # 快照），抓屏一律不许做，否则那块"照片"会被烘进玻璃。
            self.note_file_drag(True)
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev) -> None:
        if self._dropped_paths(ev):
            self.note_file_drag(True)       # 有的来源不发 enter，直接来 move
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
        else:
            ev.ignore()

    def dragLeaveEvent(self, ev) -> None:
        # 拖到别处去了（最后没落在本区）：拖影还在，冷静期一样要开。
        self.note_file_drag(False)
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev) -> None:
        paths = self._dropped_paths(ev)
        if not paths:
            ev.ignore()
            return
        self.note_file_drag(False)          # 松手：拖影马上要销毁了，开冷静期
        # 只上报，不在这里动文件：往哪儿放、放不放，由主程序按分区类型决定。
        self.request_files.emit(paths)
        ev.setDropAction(Qt.CopyAction)
        ev.accept()

    def set_click_through(self, through: bool) -> None:
        """切换窗口是否接受鼠标事件。

        用 WS_EX_TRANSPARENT 动态开关：面板可见但鼠标还没进来时，
        鼠标必须能"穿过"它落到桌面上，否则感应区会被自己的窗口吃掉。
        """
        hwnd = int(self.winId())
        if getattr(self, "_click_through", None) == through:
            return
        self._click_through = through
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_LAYERED = 0x00080000
        try:
            u = win32.user32        # 复用已声明过签名的 user32，别每次重建 WinDLL
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if through:
                style |= WS_EX_TRANSPARENT | WS_EX_LAYERED
            else:
                style &= ~WS_EX_TRANSPARENT
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        except Exception:
            pass

    # -------------------------------------------------------------- 交互
    def _exec_menu(self, menu: QMenu, pos) -> None:
        """弹出右键菜单，并在菜单开着期间挂上 `_menu_open`。

        菜单是独立的弹出窗，光标一旦移上去就既不在面板矩形里、也不在感应带里，
        主程序的悬停判定会判成"用户走开了"，grace 到点就把整区收掉 —— 菜单
        跟着一起消失，用户根本点不到。这个标记让 `_tick` 在这段时间把它当面板。
        """
        self._menu_open = True
        # 菜单也是本程序的窗口：不排除的话，1Hz 的背景刷新会把它烘进玻璃，
        # 菜单关了玻璃里还留着一块。
        register_exclusion(menu)
        try:
            menu.exec(pos)
        finally:
            self._menu_open = False
            unregister_exclusion(menu)

    def contextMenuEvent(self, ev) -> None:
        if not self.settled():
            return
        idx = self.cell_at(ev.globalPos())
        menu = QMenu(self)
        if idx >= 0:
            entry = self.entries[idx]
            act_open = menu.addAction("打开")
            act_open.setEnabled(entry.exists)
            act_open.triggered.connect(lambda: self.activate_index(idx))
            act_loc = menu.addAction("打开所在位置")
            act_loc.setEnabled(entry.exists)
            act_loc.triggered.connect(lambda: self.reveal_index(idx))
            menu.addSeparator()
            if self.cfg.source == "pinned":
                act_unpin = menu.addAction("从置顶移除")
                act_unpin.triggered.connect(lambda: self.request_unpin.emit(entry.path))
            else:
                act_pin = menu.addAction("加入置顶专区")
                act_pin.triggered.connect(lambda: self.request_pin.emit(entry.path))
            act_copy = menu.addAction("复制路径")
            act_copy.triggered.connect(lambda: QGuiApplication.clipboard().setText(entry.path))
            self._exec_menu(menu, ev.globalPos())
            return

        act_all = menu.addAction("显示所有分区")
        act_all.triggered.connect(self.request_show_all.emit)

        # 排序开关：每区各自记，改完立即重排（不搬文件，只改显示顺序）。
        sort_menu = menu.addMenu("排序")
        group = QActionGroup(sort_menu)
        group.setExclusive(True)
        cur = getattr(self.cfg, "sort", "name")
        for key, label in sort_options(self.cfg):
            act = sort_menu.addAction(label)
            act.setCheckable(True)
            # 必须显式加进 QActionGroup：addAction(label) 造出来的 QAction
            # 不会自动归属任何组，不 add 的话三个选项能同时打勾。
            group.addAction(act)
            act.setChecked(cur == key or (cur not in ("name", "mtime", "manual") and key == "name"))
            act.triggered.connect(lambda _=False, k=key: self.request_sort.emit(k))

        menu.addSeparator()
        act_set = menu.addAction("设置…")
        act_set.triggered.connect(self.request_settings.emit)
        menu.addSeparator()
        act_quit = menu.addAction("恢复桌面图标并退出")
        act_quit.triggered.connect(self.request_quit.emit)
        self._exec_menu(menu, ev.globalPos())

    def reveal_index(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.entries):
            return
        # 不用 subprocess 起 explorer：子进程继承我们的 PATH，会先加载到本目录里的
        # VCRUNTIME140.dll，弹出"应用程序无法正常启动（0xc0000142）"。
        win32.reveal_in_explorer(self.entries[idx].path)

    def mousePressEvent(self, ev) -> None:
        if not self.settled():
            return
        if ev.button() == Qt.LeftButton:
            self._kb_nav = False
            self.pressed_index = self.cell_at(ev.globalPosition().toPoint())
            self._press_pt = ev.globalPosition()
            self._drag_pt = ev.globalPosition().toPoint()
            self._drag_from = -1
            self._drag_to = -1
            self._drag_active = False
            self._push.clear()
            # 按下时先记一份"每个条目现在画在第几格"的基线：不记的话
            # 第一次移动没有旧位置可比，那一格会瞬移（后面的都有动画，
            # 只有第一格跳，看起来最像 bug）。
            self._push_slot = {e.path: i for i, e in enumerate(self.entries)}
            # 记住"按住的是图标中心的哪个方位"：不记的话图标会在拖起瞬间
            # 跳到光标正中心，看着像自己蹦了一下。
            if self.pressed_index >= 0:
                pt = QPointF(ev.globalPosition())
                self._grab_off = pt - self._slot_rect_global(self.pressed_index).center()
            else:
                self._grab_off = QPointF()
            self.update()

    def mouseMoveEvent(self, ev) -> None:
        # 鼠标一动就把选中权交还给它（键盘选过的格子不再钉住）
        self._kb_nav = False
        if not (ev.buttons() & Qt.LeftButton) or self.pressed_index < 0:
            return
        self._drag_pt = ev.globalPosition().toPoint()
        moved = ev.globalPosition() - self._press_pt
        if not self._drag_active and abs(moved.x()) + abs(moved.y()) < 8:
            return                      # 手抖不算拖拽，否则单击会变成"排序"
        self._drag_active = True
        self._drag_from = self.pressed_index
        self._sync_ghost()              # 图标交给跟手小窗，跟出面板也不被裁
        if abs(self.page_spring.value - self.page) > 0.02:
            # 翻页动画中落点会漂，等停稳再由 _tick 重算。
            # 但挤走要先把当前位置摆好，否则刚拎起来那一下没有空槽。
            self._sync_push()
            self._start_anim()
            return
        target = self._drop_index(self._drag_pt)
        if target >= 0 and target != self._drag_to:
            self._drag_to = target
            self._sync_push()          # 落点变了 → 后面那些图标该挪位置了
            self._start_anim()
        self._sync_ghost()
        self.update()

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() != Qt.LeftButton:
            return
        was_drag = self._drag_active
        src = self._drag_from
        # 落点在松手这一刻按"松手位置 + 当前页"重算：拖着图标滚滚轮翻页后，
        # 滑动途中算出的 _drag_to 属于旧页，不能直接拿来用。
        # 松手点若已经跑到面板外（拖到屏幕边上），退回用最后一次移动的位置。
        pt = ev.globalPosition().toPoint()
        dst = -1
        if was_drag:
            dst = self._drop_index(pt)
            if dst < 0:
                dst = self._drop_index(self._drag_pt)
        self._drag_active = False
        self._drag_from = -1
        self._drag_to = -1
        # 拖拽结束：空槽和位移弹簧都该收掉，否则松手后还会有几帧"幽灵位移"
        self._push.clear()
        self._push_slot.clear()
        self._hide_ghost()

        idx = self.cell_at(ev.globalPosition().toPoint())
        was = self.pressed_index
        self.pressed_index = -1
        self.update()

        if was_drag:
            # dst 是插入位：0…n 都合法（n = 插到队尾），所以这里不能写成 < len
            n = len(self.entries)
            if 0 <= src < n and 0 <= dst <= n and src != dst:
                paths = [e.path for e in self.entries]
                item = paths.pop(src)
                paths.insert(dst, item)
                self.request_reorder.emit(paths)
            elif 0 <= src < n and dst < 0:
                # 松手点不在本面板里：可能落在别的分区上，交给主程序判断
                self.request_drop.emit(self.entries[src].path, pt)
            return
        if idx < 0 or idx != was:
            return
        if self.opts.open_on == "single":
            self.activate_index(idx)

    def mouseDoubleClickEvent(self, ev) -> None:
        idx = self.cell_at(ev.globalPosition().toPoint())
        if idx >= 0:
            self.activate_index(idx)

    def activate_index(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.entries):
            return
        entry = self.entries[idx]
        try:
            os.startfile(entry.path)
        except OSError:
            return                       # 打不开就别把"已看过"记上去，小点该留着
        # 打开过一次 → 小点消失。只记时间戳，不动文件。
        if entry.is_new:
            SEEN.mark_opened(entry.path)
            entry.is_new = False
            self.update()
