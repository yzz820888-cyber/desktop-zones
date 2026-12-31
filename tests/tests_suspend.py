"""最大化时自动挂起（省内存）+ 托盘「禁用搜索区域」的回归。

两条需求都是"平时看不出来、关键时刻掉链子"的类型，所以分开测：

1. `foreground_covers_screen()` 的判据：桌面不算、最大化算、普通窗口不算、
   最小化不算 —— 这是挂起的唯一开关，判错就会在桌面上莫名其妙睡着。
2. `_suspend()` / `_resume()` 的副作用：三个轮询定时器停掉、哨兵起来、
   像素缓存与工作集都放掉；恢复时反过来，且不会把玻璃键留着。
3. 挂起期间 `_tick()` 什么都不做（不然它又开始抓屏、又把内存吃回去）。
4. 用户手动叫出来（托盘/热键/编辑器）之后先别自动挂起 —— 否则他刚点
   "显示全部区域"，下一拍就被收走，看着像开关坏了。
5. `search_enabled=False`：悬停不弹、热键不弹、已经开着的会被收起来。

跑法：

    .venv\\Scripts\\python.exe tests_suspend.py
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys

from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from zones import app as app_mod
from zones import panel as panel_mod
from zones import search as search_mod
from zones import win32

FAILS: list[str] = []


def check(cond: bool, name: str, extra: str = "") -> None:
    if cond:
        print(f"[PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        print(f"[FAIL] {name}" + (f"  {extra}" if extra else ""))
        FAILS.append(name)


class FakeUser32:
    """只实现 `foreground_covers_screen()` 会碰的那几个函数。"""

    def __init__(self, cls: str = "Chrome_WidgetWin_1", fg: int = 1234,
                 iconic: int = 0, zoomed: int = 0) -> None:
        self.cls = cls
        self.fg = fg
        self.iconic = iconic
        self.zoomed = zoomed

    def GetForegroundWindow(self):
        return self.fg

    def GetAncestor(self, hwnd, flag):
        return self.fg

    def GetClassNameW(self, hwnd, buf, size):
        buf.value = self.cls
        return len(self.cls)

    def IsIconic(self, hwnd):
        return self.iconic

    def IsZoomed(self, hwnd):
        return self.zoomed


def test_fullscreen_predicate() -> None:
    """三条判据 + 两个排除项。"""
    geo = QGuiApplication.primaryScreen().geometry()
    full = (geo.left(), geo.top(), geo.right(), geo.bottom())
    half = (geo.left(), geo.top(), geo.left() + geo.width() // 2, geo.top() + geo.height() // 2)

    real_user32 = win32.user32
    real_rect = win32.window_rect
    try:
        win32.user32 = FakeUser32(cls="Progman")
        win32.window_rect = lambda hwnd: full
        check(not win32.foreground_covers_screen(), "桌面（Progman）不算占满屏幕")

        win32.user32 = FakeUser32(cls="WorkerW")
        check(not win32.foreground_covers_screen(), "桌面（WorkerW）不算占满屏幕")

        win32.user32 = FakeUser32(cls="Notepad")
        check(win32.foreground_covers_screen(), "普通程序铺满整屏时判为占满")

        win32.user32 = FakeUser32(cls="Notepad", zoomed=1)
        win32.window_rect = lambda hwnd: half
        check(win32.foreground_covers_screen(), "最大化（IsZoomed）即使矩形不完整也算")

        win32.user32 = FakeUser32(cls="Notepad", iconic=1)
        win32.window_rect = lambda hwnd: full
        check(not win32.foreground_covers_screen(), "最小化的窗口不算")

        win32.user32 = FakeUser32(cls="Notepad")
        win32.window_rect = lambda hwnd: half
        check(not win32.foreground_covers_screen(), "只盖住半屏不算")

        win32.user32 = FakeUser32(cls="Notepad", fg=0)
        check(not win32.foreground_covers_screen(), "没有前台窗口时不算")

        win32.user32 = FakeUser32(cls="Game")
        win32.window_rect = lambda hwnd: (0, 0, geo.width() + 6, geo.height() + 6)
        check(win32.foreground_covers_screen(), "多出几个像素的全屏（无边框）也算")

        win32.user32 = FakeUser32(cls="Game")
        win32.window_rect = lambda hwnd: None
        check(not win32.foreground_covers_screen(), "拿不到窗口矩形时保守地不挂起")
    finally:
        win32.user32 = real_user32
        win32.window_rect = real_rect


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])
    app.setQuitOnLastWindowClosed(False)

    test_fullscreen_predicate()

    zones = app_mod.ZonesApp(app, hide_icons=False, autostart_zones=False)
    for timer in (zones._poll, zones._watcher, zones._refresh_timer):
        timer.stop()
    for st in zones.states:
        st.win.hide()

    now = [100.0]
    zones.clock = lambda: now[0]
    covering = [False]

    real_covering = win32.foreground_covers_screen
    real_release = app_mod.release_shared_caches
    real_trim = win32.trim_working_set
    released = [0]
    trimmed = [0]
    try:
        win32.foreground_covers_screen = lambda: covering[0]
        app_mod.release_shared_caches = lambda: released.__setitem__(0, released[0] + 1)
        win32.trim_working_set = lambda: trimmed.__setitem__(0, trimmed[0] + 1) or True

        # 2) 主循环发现"占满屏幕"→ 挂起，定时器与哨兵对调
        zones._poll.start()
        zones._watcher.start()
        zones._refresh_timer.start()
        covering[0] = True
        now[0] += 0.3                     # 跳过 250ms 节流
        zones._tick()
        check(zones._suspended, "前台占满屏幕时进入挂起")
        check(not zones._poll.isActive(), "挂起时停掉 16ms 悬停轮询")
        check(not zones._watcher.isActive(), "挂起时停掉桌面重扫")
        check(not zones._refresh_timer.isActive(), "挂起时停掉 10 分钟重烘")
        check(zones._sentinel.isActive(), "挂起时哨兵接管")
        check(released[0] == 1, "挂起时放掉共享像素缓存", f"{released[0]}")
        check(trimmed[0] == 1, "挂起时把工作集还给系统", f"{trimmed[0]}")

        # 已经挂起了，再进一次不重复干活
        zones._suspend()
        check(released[0] == 1 and trimmed[0] == 1, "重复挂起不会重复释放")

        # 3) 挂起期间主循环直接返回：连前景检测都不做
        before = zones._fg_checked
        now[0] += 5.0
        zones._tick()
        check(zones._fg_checked == before, "挂起期间 _tick 什么都不做")

        # 4) 程序退下去 → 哨兵恢复
        covering[0] = False
        zones._check_suspended()
        check(not zones._suspended, "前台不再占满时恢复")
        check(zones._poll.isActive() and zones._watcher.isActive()
              and zones._refresh_timer.isActive(), "恢复后三个定时器都回来")
        check(not zones._sentinel.isActive(), "恢复后哨兵停掉")

        # 5) 恢复后玻璃键必须清空，否则尺寸一变会拿旧键复用
        st0 = zones.states[0]
        st0.win._backdrop_key = ("stale",)
        zones._suspend()
        zones._resume()
        check(st0.win._backdrop_key is None, "恢复时清掉玻璃缓存键")

        # 6) 用户手动叫出来之后先别自动挂起
        covering[0] = True
        now[0] += 0.3
        zones._mute_suspend()
        zones._tick()
        check(not zones._suspended, "手动叫出来之后的静音期内不自动挂起")

        # 窗口退下去一次，静音作废，下一拍照常挂起
        covering[0] = False
        now[0] += 0.3
        zones._tick()
        check(not zones._suspend_muted, "占满屏幕的窗口退下去后解除静音")
        covering[0] = True
        now[0] += 0.3
        zones._tick()
        check(zones._suspended, "解除静音后又能自动挂起")

        # 7) 用户关掉「最大化时暂停」：当前这次挂起立刻结束
        zones._toggle_pause_on_maximized(False)
        check(not zones.cfg.pause_on_maximized, "关掉开关后配置为假")
        check(not zones._suspended, "关掉开关时把当前挂起直接结束")
        covering[0] = True
        now[0] += 0.3
        zones._tick()
        check(not zones._suspended, "开关关着时即使占满屏幕也不挂起")
        zones._toggle_pause_on_maximized(True)
    finally:
        win32.foreground_covers_screen = real_covering
        app_mod.release_shared_caches = real_release
        win32.trim_working_set = real_trim

    # 8) 托盘「禁用搜索区域」
    cfg = zones.cfg
    old = cfg.search_enabled
    band = search_mod.trigger_band(QGuiApplication.primaryScreen())
    pt = QPoint(band.center().x(), band.top())
    now[0] += 0.5
    zones._cursor = lambda: pt
    real_desktop = app_mod.Gate.is_desktop_at
    real_covering2 = win32.foreground_covers_screen
    try:
        app_mod.Gate.is_desktop_at = classmethod(lambda cls, x, y, own: True)
        # 这一段测的是悬停/搜索开关：桌面上前台窗口是不是全屏（比如正开着游戏）
        # 跟它无关，固定成 False 免得被别人的窗口带偏。
        win32.foreground_covers_screen = lambda: False

        cfg.search_enabled = True
        zones._search_hover.reset()
        for _ in range(12):
            now[0] += 0.016
            zones._tick()
        check(zones.search is not None and zones.search.isVisible(),
              "开关打开时悬停能弹出搜索")

        # 勾上「禁用搜索区域」：已经开着的收起来
        zones._toggle_search_enabled(True)
        check(not cfg.search_enabled, "勾上「禁用搜索区域」后配置为假")
        for _ in range(90):
            now[0] += 1 / 60
            if zones.search is not None:
                zones.search._tick()
            zones._tick()
            app.processEvents()
        gone = zones.search is None or not zones.search.isVisible()
        check(gone, "勾上之后正开着的搜索被收起")

        # 悬停不再弹
        zones._search_hover.reset()
        zones._cursor = lambda: QPoint(band.center().x(), band.top() + 2)
        for _ in range(30):
            now[0] += 0.016
            zones._tick()
        check(zones.search is None or not zones.search.isVisible(),
              "禁用之后扫到顶边也不弹")

        # 热键也不弹
        zones.open_search()
        check(zones.search is None or not zones.search.isVisible(),
              "禁用之后热键也不弹")

        # 取消勾选 → 恢复
        zones._toggle_search_enabled(False)
        check(cfg.search_enabled, "取消勾选后配置为真")
        zones._search_hover.reset()
        for _ in range(12):
            now[0] += 0.016
            zones._tick()
        check(zones.search is not None and zones.search.isVisible(),
              "取消勾选后悬停又能弹")
    finally:
        app_mod.Gate.is_desktop_at = real_desktop
        win32.foreground_covers_screen = real_covering2
        cfg.search_enabled = old
        if zones.search is not None:
            zones.search._no_exit_anim = True
            zones.search.close()
            zones.search = None

    # 9) 挂起时真的把图放掉了（不是只把引用置空而缓存还留着）
    panel_mod.ICONS.scaled("C:/Windows/notepad.exe", 52)      # 塞一条进去
    zones._suspend()
    check(not panel_mod.ICONS._scaled and not panel_mod.ICONS._raw,
          "挂起后图标缓存是空的")
    check(not panel_mod._SHADOW_CACHE, "挂起后投影缓存是空的")
    zones._resume()

    # 10) 预热收尾的那一次 EmptyWorkingSet（一次性、挂起时不做）
    wtrim = [0]
    real_trim2 = win32.trim_working_set
    try:
        win32.trim_working_set = lambda: wtrim.__setitem__(0, wtrim[0] + 1) or True
        zones._warm_trimmed = False
        zones._suspended = False
        zones._warmup_trim()
        check(wtrim[0] == 1, "预热收尾把工作集还给系统一次", f"{wtrim[0]}")
        zones._warmup_trim()
        check(wtrim[0] == 1, "预热 trim 只剪一次（重复调用不再剪）")
        zones._warm_trimmed = False
        zones._suspended = True
        zones._warmup_trim()
        check(wtrim[0] == 1, "挂起期间不做预热 trim")
        check(zones._warm_trimmed, "挂起期间也记下已做（恢复后不再补剪）")
        zones._suspended = False
        # _warmup_step 队列空时才会走到 _warmup_trim
        zones._warm_trimmed = False
        old_queue = getattr(zones, "_warm_queue", None)
        zones._warm_queue = []
        zones._warmup_step()
        check(wtrim[0] == 2, "_warmup_step 队列空了会调 _warmup_trim", f"{wtrim[0]}")
        if old_queue is not None:
            zones._warm_queue = old_queue
    finally:
        win32.trim_working_set = real_trim2

    zones.shutdown()

    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        for name in FAILS:
            print(f"  - {name}")
        return 1
    print("\nRESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
