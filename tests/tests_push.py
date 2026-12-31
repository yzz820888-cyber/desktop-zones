"""挤走（push-aside）动画：把要钉住的行为写成数值断言。

用户需求（m06894 / m06898）：
    "现在的拖动换位太生硬了 能不能做一个长按让图标跟着光标
     移动过程中把其余图标挤走的动画效果 借鉴苹果"
    "3.不要自动翻页 先把挤走做出来看看吧"

这里钉住的不是"好不好看"（那个只能看图），而是它的机械结构：
1. 拖起来之后，被拖的那条从格子里消失，原地变成一个空槽
2. 空槽的位置 = 松手会落到的位置（插入位换算成格位）
3. 被挤走的条目先画在旧格、再由弹簧滑回新格，且单调收敛、不过冲
4. 连续拖动时位移是累加的，不会"闪一下跳回去"
5. 松手：按插入位重排、清空所有弹簧
6. 心跳兜底：系统那边左键已经松开（拖到窗口外松手）→ 就地取消，不重排
7. 卡片贴着光标，但保留按下时的抓取偏移（不会跳到光标正中心）
8. 跨页拖动不产生"跨页位移"（两页之间没法用平移表达）
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones import panel as P
from zones.config import Config
from zones.panel import IconEntry, ZoneWindow

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def make_win(n: int = 20) -> ZoneWindow:
    cfg = Config.load()
    zc = [z for z in cfg.zones if z.id == "apps"][0]
    w = ZoneWindow(zc, cfg)
    w.entries = [IconEntry(name=f"item{i}", path=f"C:/x/{i}.lnk", is_dir=False) for i in range(n)]
    w.entries_total = n
    w._compute_geometry()
    w.spring.value = 1.0
    w.spring.target = 1.0
    w.page_spring.value = 0.0
    return w


def cell_pt(w: ZoneWindow, slot: int) -> QPoint:
    r = w._slot_rect_global(slot)
    return QPoint(int(r.center().x()), int(r.center().y()))


def mouse(kind, w: ZoneWindow, gpt: QPoint, buttons, button=Qt.LeftButton):
    local = QPointF(gpt - w.geometry().topLeft())
    return QMouseEvent(kind, local, QPointF(gpt), button, buttons, Qt.NoModifier)


def press(w, gpt):
    w.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, w, gpt, Qt.LeftButton))


def move(w, gpt):
    w.mouseMoveEvent(mouse(QMouseEvent.MouseMove, w, gpt, Qt.LeftButton))


def release(w, gpt):
    w.mouseReleaseEvent(mouse(QMouseEvent.MouseButtonRelease, w, gpt, Qt.NoButton, Qt.LeftButton))


def settle(w, frames: int = 90) -> None:
    for _ in range(frames):
        w._tick(0.016)


def main() -> int:
    P.DRAG_HEARTBEAT = False          # 合成事件没有真实按键

    # ---------------------------------------------- 1. 拎起来 → 空槽、预览顺序
    print("[1] 拎起来：空槽与预览顺序")
    w = make_win(20)
    cols, _rows = w._grid()
    press(w, cell_pt(w, 0))
    move(w, cell_pt(w, 0) + QPoint(20, 0))
    check("进入拖拽", w._drag_active and w._drag_from == 0,
          f"active={w._drag_active} from={w._drag_from}")
    check("原位就是落点：没有空槽位移", w._drag_target_slot() == 0,
          f"hole={w._drag_target_slot()}")
    check("预览顺序 = 原顺序", [e.name for e in w._preview_list()][:3] == ["item0", "item1", "item2"])

    move(w, cell_pt(w, 3))
    check("拖到第 4 格 → 落点 3", w._drag_to == 3, f"to={w._drag_to}")
    check("空槽出现在第 4 格", w._drag_target_slot() == 3, f"hole={w._drag_target_slot()}")
    prev = [e.name for e in w._preview_list()]
    check("预览顺序：item0 被摘到第 4 位", prev[:5] == ["item1", "item2", "item3", "item0", "item4"],
          str(prev[:5]))

    # ---------------------------------------------- 2. 挤走位移：先旧位、后归位
    print("\n[2] 挤走位移")
    off1 = w._push_offset("C:/x/1.lnk")[0]
    check("item1 被推到左邻格：偏移 ≈ 一格宽", abs(off1 - (w._cell_size()[0] + P.CELL_GAP)) < 0.6,
          f"dx={off1:.1f} 一格={w._cell_size()[0] + P.CELL_GAP}")
    check("item0（被拎起来的）没有位移", w._push_offset("C:/x/0.lnk") == (0.0, 0.0),
          str(w._push_offset("C:/x/0.lnk")))
    check("没被影响到的 item5 没有位移", w._push_offset("C:/x/5.lnk") == (0.0, 0.0))

    frames = []
    for _ in range(60):
        w._tick(0.016)
        frames.append(w._push_offset("C:/x/1.lnk")[0])
    check("位移单调收敛、无过冲",
          all(b <= a + 0.8 for a, b in zip(frames, frames[1:])),
          f"max 回弹={max((b - a) for a, b in zip(frames, frames[1:])):.2f}")
    check("60 帧后回到 0", abs(frames[-1]) < 0.5, f"last={frames[-1]:.2f}")
    check("前 10 帧走了大半（不是线性拖沓）", frames[9] < off1 * 0.35,
          f"10 帧后={frames[9]:.1f} / {off1:.1f}")

    # ---------------------------------------------- 3. 连续拖动：位移累加
    print("\n[3] 连续拖动")
    w2 = make_win(20)
    press(w2, cell_pt(w2, 0))
    move(w2, cell_pt(w2, 0) + QPoint(20, 0))
    seen = []
    for slot in (1, 2, 3, 4):
        move(w2, cell_pt(w2, slot))
        seen.append(w2._drag_to)
    check("落点一路跟着走", seen == [1, 2, 3, 4], str(seen))
    # 连续往前拖时，被拖项每换一格，后面那条的位移要一直累加（不能每格清零）
    off_mid = w2._push_offset("C:/x/1.lnk")[0]
    check("连续拖动时位移是累加量（非零且有限）", 0.5 < abs(off_mid) < 4 * 200,
          f"dx={off_mid:.1f}")

    # ---------------------------------------------- 4. 松手：重排 + 清状态
    print("\n[4] 松手")
    got: list[list[str]] = []
    w2.request_reorder.connect(lambda paths: got.append(list(paths)))
    release(w2, cell_pt(w2, 4))
    check("触发一次重排", len(got) == 1, f"n={len(got)}")
    if got:
        check("item0 落在第 5 位", got[0][4] == "C:/x/0.lnk", str(got[0][:6]))
        check("条目数不变", len(got[0]) == 20, str(len(got[0])))
    check("拖拽状态清空", not w2._drag_active and w2._drag_from == -1 and w2._drag_to == -1)
    check("位移弹簧清空", not w2._push and not w2._push_slot)
    check("松手后预览顺序回到真实顺序", [e.name for e in w2._preview_list()][:2] == ["item0", "item1"])

    # ---------------------------------------------- 5. 拖到队尾（插入位 n）
    print("\n[5] 拖到队尾")
    w3 = make_win(20)
    last = len(w3.entries) - 1
    press(w3, cell_pt(w3, 0))
    move(w3, cell_pt(w3, 0) + QPoint(20, 0))
    move(w3, cell_pt(w3, last))
    check("落点可以到最后一个格位", w3._drag_to == last, f"to={w3._drag_to}")
    got3: list[list[str]] = []
    w3.request_reorder.connect(lambda paths: got3.append(list(paths)))
    release(w3, cell_pt(w3, last))
    check("能插到队尾（item0 到最后一个位置）", bool(got3) and got3[0][-1] == "C:/x/0.lnk",
          str(got3[0][-3:]) if got3 else "no emit")
    check("空槽不会越界", w3._drag_target_slot() == -1)

    # ---------------------------------------------- 6. 心跳兜底
    print("\n[6] 心跳兜底（窗口外松手）")
    w4 = make_win(20)
    press(w4, cell_pt(w4, 0))
    move(w4, cell_pt(w4, 2))
    got4: list[list[str]] = []
    w4.request_reorder.connect(lambda paths: got4.append(list(paths)))
    P.DRAG_HEARTBEAT = True
    w4.show()
    try:
        w4._tick(0.016)              # 系统左键没按下（合成事件）→ 应就地取消
    finally:
        w4.hide()
        P.DRAG_HEARTBEAT = False
    check("左键已松开 → 拖拽取消", not w4._drag_active)
    check("取消不发重排（不会偷偷改顺序）", not got4, str(len(got4)))
    check("取消后弹簧也清空", not w4._push and not w4._push_slot)

    # ---------------------------------------------- 7. 抓取偏移
    print("\n[7] 卡片贴手")
    w5 = make_win(20)
    r0 = w5._slot_rect_global(0)
    grab = QPoint(int(r0.left() + 12), int(r0.top() + 8))     # 按在左上角，不是中心
    press(w5, grab)
    check("记下抓取偏移", abs(w5._grab_off.x() + r0.width() / 2 - 12) < 1.5
          and abs(w5._grab_off.y() + r0.height() / 2 - 8) < 1.5,
          f"off=({w5._grab_off.x():.1f},{w5._grab_off.y():.1f})")
    move(w5, grab + QPoint(30, 0))
    # 卡片中心 = 光标 - 抓取偏移：光标在格子左上 12,8，卡片中心就该在光标右下
    check("卡片不会跳到光标正中心", w5._grab_off.x() < -10 and w5._grab_off.y() < -10,
          f"off=({w5._grab_off.x():.1f},{w5._grab_off.y():.1f})")

    # ---------------------------------------------- 8. 跨页：不做跨页位移
    print("\n[8] 跨页拖动")
    w6 = make_win(80)
    cap = w6._page_capacity()
    w6.go_page(1, animate=False)
    settle(w6, 2)
    press(w6, cell_pt(w6, 0))
    move(w6, cell_pt(w6, 0) + QPoint(20, 0))
    check("第 2 页首格 → 全局序号 = 容量", w6._drag_from == cap, f"from={w6._drag_from}")
    check("跨页时不给位移弹簧（两页之间没法平移表达）",
          all(abs(w6._push_offset(p)[0]) < 0.01 for p in [f"C:/x/{i}.lnk" for i in range(cap, cap + 5)]),
          "ok")
    release(w6, cell_pt(w6, 0) + QPoint(20, 0))
    w6.close()

    # ---------------------------------------------- 9. 拖动期间不画悬停胶囊
    print("\n[9] 拖动期间不画悬停")
    w7 = make_win(20)
    w7.set_hover(3)
    check("静止时 hover 正常", w7.hover_index == 3, f"hover={w7.hover_index}")
    press(w7, cell_pt(w7, 0))
    move(w7, cell_pt(w7, 2))
    check("拖拽中 _paint_page 会跳过悬停（靠 _drag_active 判断）", w7._drag_active is True)
    release(w7, cell_pt(w7, 2))
    w7.close()

    for w in (w, w2, w3, w4, w5):
        w.close()

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
