"""分页（面板装不下时翻页）的验证。

用户要求（m05279）：面板条目变多时不要顶出屏幕，翻页动画要"丝滑自然"。

全部数值断言，不依赖 OCR / 截图：
- 高度封顶：任何条目数下，面板都落在工作区内
- 页数换算：容量、页首、页内条目、全局序号
- 命中换算：第 N 页的第一格 = 全局第 start 格
- 滚轮：一格 = 一页；连滚不跳页；到头回弹后归零
- 翻页中不接命中/拖拽（落点会漂）
- 只有多页时才留页码条高度
- 截断要显式（31/80），不能静默丢
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones.config import Config
from zones.panel import (EDGE_NUDGE, MAX_PAGE_ROWS, PAGER_H, PAD, TITLE_GAP,
                         TITLE_H, IconEntry, ZoneWindow)

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def make_win(n: int, zone_id: str = "apps") -> ZoneWindow:
    cfg = Config.load()
    zc = [z for z in cfg.zones if z.id == zone_id][0]
    w = ZoneWindow(zc, cfg)
    w.entries = [IconEntry(name=f"item{i}", path=f"C:/x/{i}.lnk", is_dir=False) for i in range(n)]
    w.entries_total = n
    w._compute_geometry()
    w.spring.value = 1.0
    w.spring.target = 1.0
    return w


def wheel(w: ZoneWindow, dy: int) -> None:
    ev = QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(0, 0), QPoint(0, dy),
                     Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    w.wheelEvent(ev)


def main() -> int:
    geo = make_win(1)._work_area()
    print(f"工作区 {geo.width()}x{geo.height()}\n")

    # ---------------------------------------------------------- 1. 高度封顶
    for n in (5, 31, 48, 60, 80, 160):
        w = make_win(n)
        sz = w._panel_size()
        bottom = w._panel_rect.top() + sz.height()
        fits = sz.height() <= geo.height() and bottom <= geo.bottom() + 1
        check(f"{n} 项时面板不出屏（{sz.width()}x{sz.height()}）", fits,
              f"页数={w._page_count()} 容量={w._page_capacity()}")
        w.close()

    # 单页时不留页码条高度，多页才留
    w1 = make_win(5)
    h1 = w1._panel_size().height()
    w1.close()
    w2 = make_win(80)
    check("多页时底部多出页码条高度",
          w2._panel_size().height() - w1._panel_size().height() >= int(PAGER_H) - 1,
          f"5项={h1} 80项={w2._panel_size().height()}")

    # ---------------------------------------------------------- 2. 页数换算
    n = 80
    w = w2
    cap = w._page_capacity()
    cols, rows = w._grid()
    check("每页容量 = 列×行", cap == cols * rows, f"{cols}x{rows}={cap}")
    check("行数不超过 MAX_PAGE_ROWS", rows <= MAX_PAGE_ROWS, str(rows))
    check("页数 = ceil(条目/容量)", w._page_count() == math.ceil(n / cap),
          f"{w._page_count()} vs {math.ceil(n / cap)}")
    w.go_page(0, animate=False)
    ids0 = [g for g, _e in w._page_items()]
    check("第 0 页从 0 开始且整页满", ids0[0] == 0 and len(ids0) == cap, f"{len(ids0)}")
    w.go_page(w._page_count() - 1, animate=False)
    ids_last = [g for g, _e in w._page_items()]
    check("最后一页接着上一页、且不越界",
          ids_last[0] == cap * (w._page_count() - 1) and ids_last[-1] == n - 1,
          f"{ids_last[0]}..{ids_last[-1]}")

    # ---------------------------------------------------------- 3. 命中换算
    w.go_page(1, animate=False)
    pr = w._panel_rect
    cx0 = pr.x() + PAD + 6
    cy0 = pr.y() + PAD + (TITLE_H + TITLE_GAP if w.opts.show_titles else 0) + 6
    got = w.cell_at(QPoint(cx0, cy0))
    check("第 1 页第一格 → 全局第 cap 格", got == cap, f"got={got} 期望={cap}")
    w.go_page(0, animate=False)
    check("第 0 页同一位置 → 全局第 0 格", w.cell_at(QPoint(cx0, cy0)) == 0)

    # 页码条那一行不算命中（不然会误点到最后一行图标）
    bar_y = pr.bottom() - int(PAGER_H) // 2
    check("页码条位置不命中任何格", w.cell_at(QPoint(pr.center().x(), bar_y)) == -1)

    # ---------------------------------------------------------- 4. 滚轮
    w.go_page(0, animate=False)
    wheel(w, -120)
    check("滚轮向下 1 格 = 翻 1 页", w.page == 1, f"page={w.page}")
    wheel(w, 120)
    check("滚轮向上 1 格 = 回 1 页", w.page == 0, f"page={w.page}")
    wheel(w, -360)
    check("一次 -360 连翻 3 格但只在有页数范围内", w.page == 1, f"page={w.page}（共 {w._page_count()} 页）")
    check("越界后回弹量不为 0", abs(w._edge_nudge) > 0.5, f"nudge={w._edge_nudge:.2f}")
    for _ in range(30):
        w._tick(0.016)
    check("回弹 ~110ms 内归零", abs(w._edge_nudge) < 0.05, f"nudge={w._edge_nudge:.3f}")

    # 触控板小增量要累积，不能一划跳好几页
    w.go_page(0, animate=False)
    w._wheel_acc = 0
    for _ in range(3):
        wheel(w, -40)
    check("触控板小增量累积成一页（40×3 → 1 页）", w.page == 1, f"page={w.page}")

    # 单页时不响应滚轮（现在也不该有页码条可翻）
    w1 = make_win(5)
    wheel(w1, -120)
    check("只有一页时滚轮不翻页", w1.page == 0)
    w1.close()

    # ---------------------------------------------------------- 5. 翻页中
    w.go_page(0, animate=False)
    w.go_page(1)                       # 开动画
    w._tick(0.016)
    mid = w.page_spring.value
    check("翻页动画确实在中间态", 0.0 < mid < 1.0, f"spring={mid:.2f}")
    check("翻页中不报命中（否则名字会浮在滑走的格子上）",
          w.cell_at(QPoint(cx0, cy0)) == -1)
    for _ in range(40):
        w._tick(0.016)
    check("翻页结束后命中恢复正常", w.cell_at(QPoint(cx0, cy0)) == w._page_capacity())

    # ---------------------------------------------------------- 6. 截断显式
    total = getattr(w, "entries_total", 0)
    check("entries_total 记录截断前总数（画 31/80）", total == n, str(total))
    w.close()

    # ---------------------------------------------------------- 7. 页号越界自动夹回
    w = make_win(80)
    w.go_page(1, animate=False)
    w.entries = w.entries[:10]           # 文件被删到只剩 10 条
    w.entries_total = 10
    w._clamp_page()
    check("条目变少后页号被夹回 0", w.page == 0 and w.page_spring.value == 0.0,
          f"page={w.page}")
    w.close()

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
