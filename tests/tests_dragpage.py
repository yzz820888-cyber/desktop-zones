"""跨页拖拽：按住图标滚滚轮翻页，再松手，图标要落到另一页。

用户报告（m06585）：
    "第二页的图标没办法拖动到第一页 长按之后加滚轮没办法拖到第一页"

根因有三处，本文件逐条钉住：
1. go_page() 无条件清空拖拽状态 → 滚轮一响，拖拽作废，松手变成无效单击
2. 翻页途中落点用 self.page 反算，但画面还在滑 → 落点会跳到新页的槽位
3. 松手时用的是滑动途中算出的旧 _drag_to，不是"鼠标最后停的那格"

全部数值断言，不依赖截图。
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones.config import Config
from zones.panel import (PAD, TITLE_GAP, TITLE_H, IconEntry, ZoneWindow)

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def make_win(n: int = 80) -> ZoneWindow:
    cfg = Config.load()
    zc = [z for z in cfg.zones if z.id == "apps"][0]
    # 用户配置里如果有编辑器画的框，列数/行数会被框带走；测试要确定布局。
    zc.box_x = zc.box_y = zc.box_w = zc.box_h = -1
    w = ZoneWindow(zc, cfg)
    w.entries = [IconEntry(name=f"item{i}", path=f"C:/x/{i}.lnk", is_dir=False) for i in range(n)]
    w.entries_total = n
    w._compute_geometry()
    w.spring.value = 1.0
    w.spring.target = 1.0
    return w


def cell_pt(w: ZoneWindow, slot: int) -> QPoint:
    """某页内第 slot 格的中心（全局坐标）。"""
    pr = w._panel_rect
    cw, ch = w._cell_size()
    cols, _rows = w._grid()
    cx0 = pr.x() + PAD
    cy0 = pr.y() + PAD + (TITLE_H + TITLE_GAP if w.opts.show_titles else 0)
    c = slot % cols
    r = slot // cols
    return QPoint(int(cx0 + c * (cw + 4) + cw / 2), int(cy0 + r * (ch + 10) + ch / 2))


def mouse(kind, w: ZoneWindow, gpt: QPoint, buttons, button=Qt.LeftButton):
    local = QPointF(gpt - w.geometry().topLeft())
    return QMouseEvent(kind, local, QPointF(gpt), button, buttons, Qt.NoModifier)


def wheel(w: ZoneWindow, dy: int) -> None:
    ev = QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(0, 0), QPoint(0, dy),
                     Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    w.wheelEvent(ev)


def settle(w: ZoneWindow, frames: int = 60) -> None:
    for _ in range(frames):
        w._tick(0.016)


def main() -> int:
    # ---------------------------------------------------- 1. 拖拽状态不被翻页清掉
    w = make_win(80)
    cap = w._page_capacity()
    pages = w._page_count()
    print(f"容量 {cap}/页，共 {pages} 页\n")

    w.go_page(1, animate=False)
    settle(w, 2)
    p1 = cell_pt(w, 0)
    w.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, w, p1, Qt.LeftButton))
    check("在第 2 页按下第一格 → 全局序号 = 容量", w.pressed_index == cap,
          f"pressed={w.pressed_index}")

    w.mouseMoveEvent(mouse(QMouseEvent.MouseMove, w, p1 + QPoint(14, 0), Qt.LeftButton))
    check("移动超过 8px 后进入拖拽", w._drag_active and w._drag_from == cap,
          f"active={w._drag_active} from={w._drag_from}")

    wheel(w, 120)                      # 滚轮上滚：回第 1 页
    check("滚轮确实翻到了第 1 页", w.page == 0, f"page={w.page}")
    check("翻页没有清掉拖拽（关键修复）",
          w._drag_active and w._drag_from == cap,
          f"active={w._drag_active} from={w._drag_from}")

    # ---------------------------------------------------- 2. 翻页途中落点不漂
    w._tick(0.016)
    mid = w.page_spring.value
    during = w._drop_index(p1, page=0)
    check("翻页动画确实在中间态", 0.0 < mid < 1.0, f"spring={mid:.2f}")
    check("途中按新页算落点 = 第 0 页同槽位", during == 0, f"got={during}")

    # ---------------------------------------------------- 3. 松手落到新页对应格
    settle(w)                          # 等画面停稳（_tick 里会重算 _drag_to）
    check("停稳后 _drag_to 已被重算成第 0 页的格子",
          w._drag_to == 0, f"drag_to={w._drag_to}")

    got: list[list[str]] = []
    w.request_reorder.connect(lambda paths: got.append(list(paths)))
    w.mouseReleaseEvent(mouse(QMouseEvent.MouseButtonRelease, w, p1, Qt.NoButton, Qt.LeftButton))
    check("松手触发一次重排", len(got) == 1, f"n={len(got)}")
    if got:
        paths = got[0]
        check("条目数不变", len(paths) == 80, str(len(paths)))
        check("第 2 页那个图标被插到第 1 格", paths[0] == "C:/x/48.lnk",
              f"head={paths[:3]}")
        check("原来的第 1 格顺延到第 2 格", paths[1] == "C:/x/0.lnk",
              f"head={paths[:3]}")
    w.close()

    # ---------------------------------------------------- 4. 第 1 页拖到第 2 页
    w = make_win(80)
    w.go_page(0, animate=False)
    settle(w, 2)
    p0 = cell_pt(w, 0)
    w.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, w, p0, Qt.LeftButton))
    w.mouseMoveEvent(mouse(QMouseEvent.MouseMove, w, p0 + QPoint(14, 0), Qt.LeftButton))
    wheel(w, -120)                     # 滚轮下滚：去第 2 页
    check("滚轮翻到第 2 页", w.page == 1, f"page={w.page}")
    settle(w)
    got2: list[list[str]] = []
    w.request_reorder.connect(lambda paths: got2.append(list(paths)))
    p1b = cell_pt(w, 1)                # 第 2 页第 2 格
    w.mouseReleaseEvent(mouse(QMouseEvent.MouseButtonRelease, w, p1b, Qt.NoButton, Qt.LeftButton))
    check("反方向也触发重排", len(got2) == 1, f"n={len(got2)}")
    if got2:
        check("第 1 页首格被插到第 2 页第 2 格", got2[0][cap + 1] == "C:/x/0.lnk",
              f"tail={got2[0][cap:cap + 3]}")
    w.close()

    # ---------------------------------------------------- 5. 越界滚动不影响拖拽
    w = make_win(80)
    w.go_page(1, animate=False)
    settle(w, 2)
    w.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, w, cell_pt(w, 0), Qt.LeftButton))
    w.mouseMoveEvent(mouse(QMouseEvent.MouseMove, w, cell_pt(w, 0) + QPoint(14, 0), Qt.LeftButton))
    nudge_before = w._edge_nudge
    wheel(w, -120)                     # 已在最后一页，只回弹不翻页
    check("末页继续滚只回弹", w.page == 1 and abs(w._edge_nudge) > nudge_before,
          f"page={w.page} nudge={w._edge_nudge:.1f}")
    check("回弹不影响拖拽", w._drag_active and w._drag_from == w._page_capacity())
    w.close()

    # ---------------------------------------------------- 6. 同页拖拽没被改坏
    w = make_win(80)
    w.go_page(0, animate=False)
    settle(w, 2)
    a, b = cell_pt(w, 0), cell_pt(w, 3)
    w.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, w, a, Qt.LeftButton))
    w.mouseMoveEvent(mouse(QMouseEvent.MouseMove, w, b, Qt.LeftButton))
    got3: list[list[str]] = []
    w.request_reorder.connect(lambda paths: got3.append(list(paths)))
    w.mouseReleaseEvent(mouse(QMouseEvent.MouseButtonRelease, w, b, Qt.NoButton, Qt.LeftButton))
    check("同页拖拽仍然有效", len(got3) == 1 and got3[0][3] == "C:/x/0.lnk",
          f"{got3[0][:5] if got3 else None}")
    w.close()

    # ---------------------------------------------------- 7. 单击不算拖拽
    w = make_win(80)
    w.go_page(0, animate=False)
    settle(w, 2)
    pt = cell_pt(w, 0)
    opened: list[int] = []
    w.activate_index = lambda i: opened.append(i)
    w.opts.open_on = "single"   # 全局设置挂在 opts 上，不在 ZoneConfig 里
    w.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, w, pt, Qt.LeftButton))
    w.mouseReleaseEvent(mouse(QMouseEvent.MouseButtonRelease, w, pt, Qt.NoButton, Qt.LeftButton))
    check("不移动的按下-松开 = 单击打开", opened == [0], str(opened))
    w.close()

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
