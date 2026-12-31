"""M2 状态机验证：用虚拟时钟 + 注入光标位置驱动主循环，完全不依赖真实时序。

覆盖：
1. 停留不足 dwell_ms 不展开
2. 停留达标后展开
3. 移开后 grace_ms 内不收起，超过才收起
4. 斜穿（掠过两个区）不残留
5. 门控：光标压在普通窗口上时不出面板
6. 多区互斥：同一时刻只有一个区可见
7. 面板展开中（opacity<0.9）不接收点击
8. 触发带几何：贴边窄带命中、面板包围盒中部不命中（防误触）
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
import time

sys.path.insert(0, ".")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)
app.setQuitOnLastWindowClosed(False)

from zones.app import Gate, ZonesApp
from zones import win32 as win32_mod

FAKE = {"pt": QPoint(0, 0), "desktop": True, "now": 1000.0}


class TestZones(ZonesApp):
    def _cursor(self) -> QPoint:
        return FAKE["pt"]


def pump(ms: int = 0) -> None:
    end = time.monotonic() + ms / 1000.0
    app.processEvents()
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)


def tick(dt_ms: float = 16.0) -> None:
    FAKE["now"] += dt_ms / 1000.0
    z._tick()
    pump()


def settle(seconds: float = 0.45) -> None:
    """推进虚拟时间并驱动窗口动画，等弹簧收敛。

    按"虚拟帧数"而不是"墙上时间"循环：液态玻璃每帧要画一张 700×400 的
    折射图，墙上时间模式下同样的 0.45 秒只能跑到十几帧，弹簧还没收敛就
    断言"已 hide"，会假失败。
    """
    frames = int(round(seconds / 0.016))
    for _ in range(frames):
        FAKE["now"] += 0.016
        z._tick()
        for st in z.states:
            st.win._tick(0.016)
        app.processEvents()
        time.sleep(0.001)


def trigger_point(st) -> QPoint:
    """取该分区第一个触发带的中心点（真正会被判为"进入分区"的位置）。"""
    bands = st.win.trigger_bands()
    return bands[0].center() if bands else st.win.trigger_rect().center()


def main() -> int:
    global z
    Gate.is_desktop_at = classmethod(lambda cls, x, y, own: FAKE["desktop"])  # type: ignore[assignment]
    # 主循环每 250ms 会问一次前台窗口是不是全屏并自动挂起；测试里跑的是假钟，
    # 真机上如果正开着全屏程序（游戏/视频），挂起会把悬停测全带偏，所以钉死。
    win32_mod.foreground_covers_screen = lambda: False

    z = TestZones(app, hide_icons=False)
    z._poll.stop()
    z.clock = lambda: FAKE["now"]

    ok = True

    def check(label: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        ok = ok and cond
        print(("[PASS] " if cond else "[FAIL] ") + label + (f"  {extra}" if extra else ""))

    print("zones:", [s.win.cfg.id for s in z.states])
    st0 = z.states[0]
    print("zone0 bands:", [(b.x(), b.y(), b.width(), b.height()) for b in st0.win.trigger_bands()])

    # 0. 触发带几何：贴着屏幕边缘命中，面板本体中部不命中
    a = trigger_point(st0)
    box = st0.win.panel_global_rect()
    mid = QPoint(box.center().x(), box.center().y())
    check("贴边窄带内命中", st0.win.in_trigger(a), f"pt={a.x()},{a.y()}")
    check("面板本体中部不命中（不误触）", not st0.win.in_trigger(mid), f"pt={mid.x()},{mid.y()}")

    # 0b. 居左/居右的分区只认自己那条边，不再顺着屏幕上下沿横铺出去。
    #     早先 top-left 的横带从屏幕左端一直铺到面板右边（704px），鼠标扫到
    #     "应用分区的上沿"就会弹图标 —— 用户分不清自己碰的是上边还是左边，
    #     而且那条带子正好压在搜索浮窗的贴顶带上。
    work = z.states[0].win._work_area()
    g = work
    top_y = g.top() + 2
    corner = QPoint(g.left(), g.top())
    check("左上角角落仍命中（甩角落是最顺手的动作）", st0.win.in_trigger(corner),
          f"pt={corner.x()},{corner.y()}")
    span = QPoint(g.left() + 400, top_y)
    check("左上角分区的上沿中部不命中（只认左侧那条边）", not st0.win.in_trigger(span),
          f"pt={span.x()},{span.y()}")
    # 选在左侧条带自己的中间：CI 上桌面内容少、面板短，写死 300px 会超出带子。
    left_band = next((b for b in st0.win.trigger_bands() if b.width() < b.height()), None)
    if left_band is None:
        left_band = st0.win.trigger_rect()
    left_edge = left_band.center()
    check("左上角分区的左侧边缘命中", st0.win.in_trigger(left_edge),
          f"pt={left_edge.x()},{left_edge.y()}")
    pinned = next((s for s in z.states if s.win.cfg.id == "pinned"), None)
    if pinned is not None:
        r_corner = QPoint(g.right(), g.top())
        r_span = QPoint(g.right() - 400, top_y)
        check("右上角角落仍命中", pinned.win.in_trigger(r_corner),
              f"pt={r_corner.x()},{r_corner.y()}")
        check("右上角分区的上沿中部不命中", not pinned.win.in_trigger(r_span),
              f"pt={r_span.x()},{r_span.y()}")

    # 1. 停留不足
    FAKE["pt"] = a
    tick()                      # 进入
    tick(40)                    # 只过了 56ms
    check("停留 56ms 不展开", not st0.visible)

    # 2. 停留达标（since 在第一次 tick 建立，所以这里需要从那时起 >=110ms）
    tick(80)                    # 累计 136ms > 110ms
    check("停留 136ms 后展开", st0.visible)

    # 3. 宽限期内不收起
    FAKE["pt"] = QPoint(960, 540)
    tick()
    tick(150)
    check("离开 150ms 仍在（grace 200ms）", st0.visible)
    tick(80)                    # 累计 230ms
    check("离开 230ms 后开始收起", not st0.visible)
    settle()
    check("收起后窗口已 hide（不留透明层）", not st0.win.isVisible())

    # 4. 斜穿：每 16ms 移动一次，跨越两个区
    z2 = z.states[1]
    a2 = trigger_point(z2)
    for k in range(0, 41):
        x = a.x() + (a2.x() - a.x()) * k / 40
        y = a.y() + (a2.y() - a.y()) * k / 40
        FAKE["pt"] = QPoint(int(x), int(y))
        tick(16)
    settle()
    vis = [s.win.cfg.id for s in z.states if s.visible]
    check(f"斜穿后最多一个面板残留 (visible={vis})", len(vis) <= 1)

    # 5. 门控
    for s in list(z.states):
        if s.visible:
            z._hide(s)
    settle()
    FAKE["desktop"] = False
    FAKE["pt"] = a
    for _ in range(40):
        tick(16)
    check("门控：压在普通窗口上不展开", not st0.visible)
    FAKE["desktop"] = True

    # 6. 同时只有一个
    FAKE["pt"] = a
    for _ in range(20):
        tick(16)
    vis = [s.win.cfg.id for s in z.states if s.visible]
    check(f"同时只展开一个 (visible={vis})", len(vis) <= 1)

    # 7. 展开中不可点击
    #    漾开档的进度在神灯网格上（`_genie_p`），弹簧一上来就是 1.0，
    #    所以判"落定"要看 `settled()`，不能只看 spring.value。
    st = next((s for s in z.states if s.visible), None)
    if st:
        # 重放一次入场并只推 2 帧（32ms 虚拟时间），保证此刻确实还在展开途
        # 中：只靠 settle(0.08) 的话，窗口自己的 16ms 定时器会按墙钟时间把
        # 弹簧提前推到终点，机器慢一点就变成"已经落定"的假失败。
        st.win._timer.stop()
        st.win.hide_zone(instant=True)
        st.win.show_zone()
        for _ in range(2):
            st.win._tick(0.016)
        partial = st.win.spring.value
        ready = st.win.settled()
        st.win.set_click_through(not ready)
        check(f"展开中 spring={partial:.2f}、settled={ready} 时不可点击", not ready)
    else:
        check("展开中不可点击（无可见面板，跳过）", True)

    # 7b. 动画走完之后必须能点（否则面板永远点不动，比误触更糟）
    settle(0.9)
    st = next((s for s in z.states if s.visible), st)
    if st is not None:
        check(f"落定后可以点击（settled={st.win.settled()}）", st.win.settled())
    else:
        check("落定后可以点击（无可见面板，跳过）", True)

    z.shutdown()

    # 9. 暂停悬停感应：勾上之后无论怎么扫都不再弹，取消后恢复正常
    z2 = TestZones(app, hide_icons=False)
    z2._poll.stop()
    z2.clock = lambda: FAKE["now"]
    FAKE["pt"] = QPoint(0, 0)
    FAKE["desktop"] = True

    def tick2(frames: int = 30) -> None:
        for _ in range(frames):
            FAKE["now"] += 0.016
            z2._tick()
            for st in z2.states:
                st.win._tick(0.016)
            app.processEvents()

    a2 = trigger_point(z2.states[0])
    z2._toggle_pause(True)
    check("暂停后 _paused 为真", z2._paused)
    FAKE["pt"] = a2
    tick2()
    check("暂停中鼠标扫过触发带也不弹",
          not any(s.visible for s in z2.states))
    z2._toggle_pause(False)
    check("取消暂停后 _paused 为假", not z2._paused)
    FAKE["pt"] = a2
    tick2()
    check("取消暂停后能正常展开",
          any(s.visible for s in z2.states))

    # 10. Esc 收起后不许原地复活：光标还压在感应带里时必须先离开一次
    #    （真机冒烟里抓到的 bug：收起后 110ms 停留一到又弹回来，等于按了个寂寞）
    shown = next(s for s in z2.states if s.visible)
    FAKE["pt"] = shown.win.panel_global_rect().center()
    tick2(3)
    shown.win.request_hide.emit()
    check("Esc 收起后 st.visible 为假", not shown.visible)
    check("Esc 收起后 blocked 置位", shown.blocked)
    tick2(30)                                # 光标原地不动 0.48s，早过 dwell_ms
    check("光标不动时不会原地复活", not shown.visible)
    FAKE["pt"] = QPoint(960, 700)            # 屏幕正中，离所有感应带都远
    tick2(5)
    check("离开感应区后解锁", not shown.blocked)
    FAKE["pt"] = trigger_point(shown)
    tick2(30)
    check("解锁后能正常再展开", shown.visible)

    # 11. 右键菜单开着的时候不许把分区收掉
    #    （真机症状：右键图标 -> 光标移到菜单上，菜单在面板外、也不在感应带里，
    #     主循环判成"人走了"，grace 到点收面板，菜单跟着一起消失，点不到任何一项）
    shown = next(s for s in z2.states if s.visible)
    slot = shown.win._slot_rect_global(2).center()
    FAKE["pt"] = QPoint(int(slot.x()), int(slot.y()))   # 第 3 格正中
    tick2(3)
    hover_before = shown.win.hover_index
    check("右键前光标确实停在第 3 格", hover_before == 2, str(hover_before))
    shown.win._menu_open = True              # 冒充 menu.exec() 正在进行
    try:
        # 光标移到菜单上：面板外、离所有感应带都远
        FAKE["pt"] = QPoint(960, 700)
        tick2(40)                            # 0.64s，早过 grace_ms=200
        check("菜单开着时不收起分区", shown.visible)
        check("菜单开着时也不熄掉刚右键那格",
              shown.win.hover_index == hover_before,
              f"{shown.win.hover_index} vs {hover_before}")
    finally:
        shown.win._menu_open = False

    # 菜单关掉、光标仍在外面：这时候才该收
    tick2(40)
    check("菜单关掉后光标还在外面就正常收起", not shown.visible)

    # 12. 多区互斥不能收掉菜单开着的那个区（收掉等于把菜单一起关掉）
    FAKE["pt"] = trigger_point(shown)
    tick2(30)
    check("重新展开用于互斥检查", shown.visible)
    other = next((s for s in z2.states if s is not shown), None)
    if other is not None:
        shown.win._menu_open = True
        other.since = shown.since - 1.0      # 让 other 看起来"更早进入"，互斥会挑它留
        other.win.show_zone()
        other.visible = True
        try:
            z2._tick()
            check("互斥时跳过多区互斥里菜单开着的那个", shown.visible)
        finally:
            shown.win._menu_open = False
            z2._hide(other)
            tick2(5)

    z2.shutdown()

    print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
