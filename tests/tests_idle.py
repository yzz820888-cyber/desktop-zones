"""1.1.8 闲时回收的回归：5 分钟没人用 → 各区放图 + 剪一次工作集。

规则（见 zones/app.py `_tick_idle`）：
1. 真正没人用（没有面板可见 / 没有区悬停中 / 没钉住）满 `IDLE_RELEASE_S`
   秒，对每个区 `release_images()` 一次，再 `trim_working_set()` 一次；
2. 有人在用就不收，并把计时起点拨到当下；
3. 同一段空闲里只做一次，等下一次「有人在用」才重新武装；
4. 暂停悬停感应（`_paused`，编辑器开着）时也照样走这条计时。

跑法：

    .venv\\Scripts\\python.exe tests_idle.py
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from zones import app as app_mod
from zones import win32

FAILS: list[str] = []


def check(cond: bool, name: str, extra: str = "") -> None:
    if cond:
        print(f"[PASS] {name}" + (f"  {extra}" if extra else ""))
    else:
        print(f"[FAIL] {name}" + (f"  {extra}" if extra else ""))
        FAILS.append(name)


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])
    app.setQuitOnLastWindowClosed(False)

    zones = app_mod.ZonesApp(app, hide_icons=False, autostart_zones=False)
    for timer in (zones._poll, zones._watcher, zones._refresh_timer):
        timer.stop()
    for st in zones.states:
        st.win.hide()
        st.visible = False
        st.inside = False
        st.since = 0.0
        st.left_at = 0.0

    now = [1000.0]
    zones.clock = lambda: now[0]
    zones._last_active = now[0]
    zones._idle_released = False
    zones._paused = False
    zones.pinned = False

    real_trim = win32.trim_working_set
    real_covering = win32.foreground_covers_screen
    real_desktop = app_mod.Gate.is_desktop_at
    trimmed = [0]
    released: list[object] = []
    try:
        win32.trim_working_set = lambda: trimmed.__setitem__(0, trimmed[0] + 1) or True
        win32.foreground_covers_screen = lambda: False
        app_mod.Gate.is_desktop_at = classmethod(lambda cls, x, y, own: False)

        orig_release = {}
        for st in zones.states:
            orig_release[st] = st.win.release_images

            def wrap(st=st):
                released.append(st)
                orig_release[st]()

            st.win.release_images = wrap

        n = len(zones.states)
        check(n > 0, "有区可测", f"{n}")

        # 299 秒：还不到线
        zones._tick_idle(now[0] + app_mod.IDLE_RELEASE_S - 1.0)
        check(not released and trimmed[0] == 0, "闲了 299 秒还没有回收")

        # 有人在用（悬停中）：不收，计时起点拨到当下
        busy_at = now[0] + app_mod.IDLE_RELEASE_S + 100.0
        zones.states[0].inside = True
        zones._tick_idle(busy_at)
        check(not released and trimmed[0] == 0, "有人悬停时不回收")
        check(zones._last_active == busy_at, "有人用的时候计时起点拨到当下")
        zones.states[0].inside = False

        # 从「有人用的那一刻」重新数：差 1 秒也不收
        zones._tick_idle(busy_at + app_mod.IDLE_RELEASE_S - 1.0)
        check(not released and trimmed[0] == 0, "从有人用的那一刻重新数 5 分钟")

        # 满 5 分钟：走 _paused 下的 _tick() 也能触发（编辑器开着时的路径）
        now[0] = busy_at + app_mod.IDLE_RELEASE_S
        zones._paused = True
        zones._tick()
        check(len(released) == n, "满 5 分钟后每个区都放图", f"{len(released)}/{n}")
        check(trimmed[0] == 1, "放完图再剪一次工作集", f"{trimmed[0]}")
        check(zones._idle_released, "回收完记上：同一段空闲只做一次")

        # 同一段空闲里再闲 10 分钟也不重复
        now[0] += 600.0
        zones._tick()
        check(len(released) == n and trimmed[0] == 1, "同一段空闲里不重复回收")

        # 有人在用（面板开着）→ 重新武装
        zones.states[0].visible = True
        zones._tick_idle(now[0])
        check(not zones._idle_released, "面板开着 = 有人在用，重新武装计时")
        zones._paused = False
        zones.states[0].visible = False

        now[0] += app_mod.IDLE_RELEASE_S - 1.0
        zones._cursor = lambda: QPoint(-9000, -9000)
        zones._tick()
        check(len(released) == n, "重新武装后不到 5 分钟不回收")
        now[0] += 1.0
        zones._tick()
        check(len(released) == 2 * n, "第二次满 5 分钟再回收一遍", f"{len(released)}/{2 * n}")
        check(trimmed[0] == 2, "每次回收剪一次工作集", f"{trimmed[0]}")

        # 钉住（编辑器 / 设置开着）也是「有人在用」
        zones.pinned = True
        now[0] += 400.0
        zones._tick_idle(now[0])
        check(len(released) == 2 * n and trimmed[0] == 2, "钉住时（编辑器开着）不回收")
        check(not zones._idle_released and zones._last_active == now[0],
              "钉住期间计时起点一直拨到当下")
        zones.pinned = False

        # 挂起 → 恢复：挂起期间不计闲时，回来后重新数
        zones._idle_released = True
        zones._suspend()
        zones._resume()
        check(not zones._idle_released and zones._last_active == now[0],
              "挂起恢复后重新计 5 分钟闲时")

        # 解除「暂停悬停感应」时也重新计
        zones._idle_released = True
        zones._toggle_pause(True)
        zones._toggle_pause(False)
        check(not zones._idle_released and zones._last_active == now[0],
              "解除「暂停悬停感应」后重新计闲时")
    finally:
        win32.trim_working_set = real_trim
        win32.foreground_covers_screen = real_covering
        app_mod.Gate.is_desktop_at = real_desktop
        for st, fn in orig_release.items():
            st.win.release_images = fn

    zones.shutdown()

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED")
        for f in FAILS:
            print("  - " + f)
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
