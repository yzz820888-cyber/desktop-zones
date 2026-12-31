"""贴顶悬停：`zones/app.py` 里的接线（触发带 → 唤出 → 收回 → 让位）。

`tests_search.py` 只测 `zones/search.py` 自己的逻辑（触发带几何、HoverTimer 时序、
retract 释放图片）。这里测的是另一半：主循环怎么把这些拼起来 —— 什么时候真的
弹出来、什么时候不许弹、什么时候必须让位。跑法：

    .venv\\Scripts\\python.exe tests_hover.py
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtWidgets import QApplication

from zones import app as app_mod
from zones import search as search_mod
from zones import win32 as win32_mod

FAILS: list[str] = []


def check(cond: bool, name: str) -> None:
    if cond:
        print(f"[PASS] {name}")
    else:
        print(f"[FAIL] {name}")
        FAILS.append(name)


class Harness:
    """把主循环的时间/光标/门控都换成可控的假值。"""

    def __init__(self) -> None:
        self.app = QApplication.instance() or QApplication(["t"])
        self.zones = app_mod.ZonesApp(self.app, hide_icons=False, autostart_zones=False)
        for timer in (self.zones._poll, self.zones._watcher, self.zones._refresh_timer):
            timer.stop()
        for st in self.zones.states:
            st.win.hide()
        self.now = 100.0
        self.zones.clock = lambda: self.now
        self.pt = QPoint(300, 500)
        self.zones._cursor = lambda: self.pt
        self.desktop = True
        # 门控换成开关：真去问 Windows 的话，跑测试时前台是终端、光标底下是
        # 终端窗口，悬停永远不成立，测的就变成"终端算不算桌面"了。
        Harness._orig_desktop = app_mod.Gate.is_desktop_at
        app_mod.Gate.is_desktop_at = classmethod(lambda cls, x, y, own: self.desktop)
        # 同样的道理：真去问"前台是不是全屏"的话，测试时开着全屏程序会把主循环挂起。
        Harness._orig_covering = win32_mod.foreground_covers_screen
        win32_mod.foreground_covers_screen = lambda: False
        self.band = search_mod.trigger_band(QGuiApplication.primaryScreen())

    def tick(self, frames: int = 1, dt: float = 0.016) -> None:
        for _ in range(frames):
            self.now += dt
            self.zones._tick()

    def spin(self, frames: int = 120) -> None:
        """把搜索浮窗自己的动画帧跑完。

        真机上这是它自己的 16ms 定时器；这个文件只推主循环，没人转那个定时器，
        所以退场动画会一直挂在半路上（`_closing` 为真、窗口还在）。
        """
        panel = self.zones.search
        if panel is None:
            return
        clock = [self.now]
        real = search_mod.time.monotonic
        search_mod.time.monotonic = lambda: clock[0]
        try:
            panel._last = clock[0]
            for _ in range(frames):
                clock[0] += 1 / 60
                panel._tick()
        finally:
            search_mod.time.monotonic = real

    def close_search(self) -> None:
        """像用户按 Esc 那样关掉，并把退场动画跑完（播完才真正消失）。"""
        panel = self.zones.search
        if panel is not None:
            panel.close()
            self.spin(90)

    def visible(self) -> bool:
        panel = self.zones.search
        return panel is not None and panel.isVisible()

    def to_band(self) -> None:
        self.pt = QPoint(self.band.center().x(), self.band.top())

    def away(self) -> None:
        self.pt = QPoint(300, 500)

    def close(self) -> None:
        app_mod.Gate.is_desktop_at = Harness._orig_desktop
        win32_mod.foreground_covers_screen = Harness._orig_covering
        self.zones.shutdown()


def main() -> int:
    h = Harness()
    try:
        # 1) 扫到顶部 → 停留够久 → 出现，并标记为"悬停唤出"
        h.to_band()
        h.tick(6)
        check(not h.visible(), "刚进触发带还没到 dwell，不该立刻弹出来")
        h.tick(3)
        check(h.visible(), "在触发带里停够 dwell，应该弹出来")
        check(bool(getattr(h.zones.search, "_hover_opened", False)), "这次是悬停唤出")

        # 2) 鼠标移开 → grace 到点 → 开始收回 → 退场动画播完才真消失、还图
        h.away()
        h.tick(16)                      # grace 是 0.2s，按 16ms 一帧算要 13 帧以上
        check(getattr(h.zones.search, "_closing", False), "鼠标移开超过 grace，开始收回")
        h.spin(90)                      # 退场动画（约 0.34s）
        check(not h.visible(), "退场播完之后才真正消失")
        check(getattr(h.zones.search, "_glass", None) is None, "收回时把玻璃大图释放掉")

        # 3) 打字之后不再"钉住"：鼠标移开照样自动收回（用户 2026-12-21 要求）
        h.to_band()
        h.tick(9)
        check(h.visible(), "第二次扫到顶部还能再弹出来")
        h.zones.search._on_text("w")
        h.away()
        h.tick(16)                      # grace 0.2s
        check(getattr(h.zones.search, "_closing", False), "打了字再移开：照样开始收回")
        h.spin(90)
        check(not h.visible(), "打字后移开：退场播完就消失")

        # 3b) 点过面板里面（空白处，不是结果行）也不再钉住
        h.to_band()
        h.tick(9)
        check(h.visible(), "第三次扫到顶部还能再弹出来")
        p = h.zones.search
        local = QPointF(search_mod.SHADOW_PAD + search_mod.PAD + 10,
                        search_mod.SHADOW_PAD + search_mod.PAD + 10)
        p.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, local, local,
                                      Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        h.away()
        h.tick(16)
        check(getattr(h.zones.search, "_closing", False), "点了面板里面再移开：照样开始收回")
        h.spin(90)
        check(not h.visible(), "点击后移开：退场播完就消失")

        # 3c) 右键菜单开着不算"人走了"：光标要移到菜单上才能选
        h.to_band()
        h.tick(9)
        check(h.visible(), "第四次扫到顶部还能再弹出来")
        p = h.zones.search
        p._menu_open = True
        h.away()
        h.tick(30)
        check(h.visible() and not getattr(p, "_closing", False),
              "右键菜单开着：光标移出也先不收")
        p._menu_open = False
        h.tick(20)
        check(getattr(h.zones.search, "_closing", False), "菜单关了 → 按 grace 收回")
        h.spin(90)
        check(not h.visible(), "菜单关掉后照样收回")

        # 4) Esc 关掉后，鼠标还压在触发带里也不许马上叫回来
        h.close_search()
        h.to_band()
        h.tick(20)
        check(not h.visible(), "Esc 关掉后，鼠标没离开过触发带就不该被自动叫回")

        # 5) 离开一次再回来 → 又能开（block 只挡"没离开过"的那种）
        h.away()
        h.tick(2)
        h.to_band()
        h.tick(10)
        check(h.visible(), "离开触发带一次之后，再扫回来应该恢复正常")
        h.close_search()
        h.tick(2)

        # 6) 前台是别的程序（窗口化的 Chrome/IDE）、但光标底下是桌面 → 照样弹。
        #    早先这里还要求"前台必须是 Progman/WorkerW"，实测把用户挡在门外：
        #    浏览器停在下半屏、屏顶露着桌面时，用户扫上去什么都不出现。
        h.away()
        h.tick(2)                     # 先真的"离开"一次，解掉 Esc 之后的封禁
        h.to_band()
        h.tick(20)
        check(h.visible(), "前台是别的程序但光标底下是桌面时，仍然该弹")
        h.away()
        h.tick(20)
        if h.zones.search is not None:
            h.close_search()
            h.tick(2)

        # 7) 光标底下不是桌面（窗口盖住了触发带）→ 不弹
        h.desktop = False
        h.to_band()
        h.tick(20)
        check(not h.visible(), "光标底下不是桌面时不该弹")
        h.desktop = True
        h.away()
        h.tick(2)

        # 8) 分区在场时搜索让位
        # 场景：搜索是悬停叫出来的，用户把鼠标挪到左上角分区那条带上（不在
        # 搜索面板的通道里），分区开始出场 —— 这时候搜索必须让开，否则两片
        # 玻璃会叠在一起。直接调悬停那一段：走整条 `_tick` 的话，主循环会先把
        # 我们刚设好的 `zone.visible` 收回去（鼠标不在分区的触发带上）。
        h.to_band()
        h.tick(10)
        check(h.visible(), "先让搜索弹出来")
        zone = h.zones.states[0]
        zone.visible = True
        zone.inside = True
        h.pt = QPoint(50, 5)            # 左上角分区的贴边触发带，离搜索面板很远
        h.zones._tick_search_hover(h.now + 0.05, h.pt, set())
        check(getattr(h.zones.search, "_closing", False), "分区一出现，悬停叫出来的搜索开始让位")
        h.spin(90)
        check(not h.visible(), "让位收起也要等退场播完才消失")
        zone.visible = False
        zone.inside = False
        h.zones._search_hover.reset()
        h.away()
        h.tick(2)
        if h.zones.search is not None:
            h.close_search()
            h.tick(2)

        # 9) 热键打开的不会被悬停收走，也不会被标成"悬停唤出"
        h.away()
        h.zones._search_hover.reset()
        h.zones.open_search()
        check(h.visible() and not h.zones.search._hover_opened, "热键打开：标记不是悬停唤出")
        h.away()
        h.tick(20)
        check(h.visible(), "热键打开的面板，鼠标挪开也不该被悬停逻辑收走")
        h.close_search()
        h.tick(2)
    finally:
        h.close()

    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        for name in FAILS:
            print(f"  - {name}")
        return 1
    print("\nRESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
