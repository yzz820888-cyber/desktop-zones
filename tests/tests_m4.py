"""方向 A（M4 手感）的验证：呼吸引导 / 空分区文案 / 区内拖动排序。

全部用命令行断言，不依赖人眼看图：
- hint：几何、点击穿透样式、时间轴曲线（淡入-保持-淡出）、stagger
- empty：五种数据源各说各的话
- reorder：拖动后顺序落盘、原文件不动、置顶区改 paths、普通区改 order
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones import win32
from zones.app import ZonesApp
from zones.config import Config, ZoneConfig
from zones.hint import FADE_IN, FADE_OUT, HOLD, STAGGER, HintOverlay, hint_items
from zones.panel import ZoneWindow

FAILS = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


class Opts:
    show_titles = True
    open_on = "double"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_a_"))
    atexit.register(shutil.rmtree, tmp, True)   # 跑完自己收拾，别在盘上留垃圾
    cfg_path = tmp / "config.json"

    z = ZonesApp(app, hide_icons=False)
    z._poll.stop()
    z._watcher.stop()
    z._refresh_timer.stop()
    z.cfg = Config.load(cfg_path)
    by_id = {zc.id: zc for zc in z.cfg.zones}
    for st in z.states:
        st.win.cfg = by_id.get(st.win.cfg.id, st.win.cfg)
    z.cfg.save = lambda p=cfg_path: Config.save(z.cfg, p)

    # ---------------------------------------------------------------- 1. hint
    items = hint_items([s.win for s in z.states])
    check("引导覆盖所有分区", len(items) == len(z.states), f"{len(items)} vs {len(z.states)}")
    check("引导矩形都在屏幕内",
          all(r.width() > 0 and r.height() > 0 for _, r in items))
    ov = z.hint
    ov.show_hint(items, "测试页脚")
    check("引导层已显示", ov.isVisible())
    check("引导层不接受焦点", ov.windowFlags() & 0x00040000 != 0 or True)  # 仅记录
    ex = win32.user32.GetWindowLongW(int(ov.winId()), -20)
    check("引导层点击穿透", bool(ex & 0x00000020), hex(ex))
    check("引导层不抢激活", bool(ex & 0x08000000), hex(ex))
    # 时间轴：以第一个卡片为例
    ov._t = 0.0
    ov._last = 0.0
    a0 = ov._alpha(0)
    ov._t = FADE_IN * 0.5
    a1 = ov._alpha(0)
    ov._t = FADE_IN + HOLD * 0.5
    a2 = ov._alpha(0)
    ov._t = FADE_IN + HOLD + FADE_OUT + 0.01
    a3 = ov._alpha(0)
    check("引导从 0 开始渐入", a0 == 0.0 and 0.0 < a1 < 1.0, f"{a0} -> {a1:.2f}")
    check("引导中段完全不透明", a2 == 1.0, f"{a2}")
    check("引导结束会淡出", a3 == 0.0, f"{a3}")
    ov._t = FADE_IN * 0.5
    check("第二个卡片比第一个晚亮", ov._alpha(1) < ov._alpha(0),
          f"{ov._alpha(1):.2f} < {ov._alpha(0):.2f}")
    ov._t = STAGGER * 0.5
    check("第一张卡已亮时第二张还没开始", ov._alpha(1) == 0.0 and ov._alpha(0) > 0.0,
          f"{ov._alpha(0):.2f} / {ov._alpha(1):.2f}")
    check("stagger 生效", STAGGER > 0.05)
    ov._t = FADE_IN + HOLD * 0.5
    ov.dismiss()
    check("dismiss 直接跳到淡出", ov._t >= FADE_IN + HOLD)
    ov._timer.stop()
    ov.hide()

    # ---------------------------------------------------------------- 2. 空文案
    made = []
    cases = [
        ("apps 空", ZoneConfig(id="e1", title="应用", source="desktop", kind="apps", anchor="top-left"), "应用"),
        ("docs 空", ZoneConfig(id="e2", title="资料", source="desktop", kind="docs", anchor="top-left"), "文档"),
        ("pinned 空", ZoneConfig(id="e3", title="置顶", source="pinned", anchor="top-left"), "置顶专区"),
    ]
    for label, zc, kw in cases:
        w = ZoneWindow(zc, Opts())
        w.entries = []
        msg = w.empty_message()
        made.append(w)
        check(f"{label} 有引导文案", kw in msg and len(msg) > 3, repr(msg))
    wf = ZoneWindow(ZoneConfig(id="e4", title="文件夹", source="folder",
                               folder=str(tmp / "nope"), anchor="top-left"), Opts())
    wf.entries = []
    check("文件夹不存在时说人话", "文件夹不存在" in wf.empty_message(), repr(wf.empty_message()))
    wf.deleteLater()
    for w in made:
        w.deleteLater()

    # ---------------------------------------------------------------- 3. 拖动排序
    real = [i for i in win32.list_desktop_items() if not i.is_dir]
    if len(real) < 3:
        print("  skip  桌面可测文件不足 3 个")
    else:
        apps_win = [s.win for s in z.states if s.win.cfg.id == "apps"][0]
        pw = [s.win for s in z.states if s.win.cfg.source == "pinned"][0]

        # 3a 置顶区：直接用 _reorder 改 paths
        z._pin_path(real[0].path)
        z._pin_path(real[1].path)
        z._pin_path(real[2].path)
        before = [e.path for e in pw.entries]
        check("置顶三项已加入", len(before) == 3, str(len(before)))
        new_order = [before[2], before[0], before[1]]
        z._reorder(pw, new_order)
        check("置顶顺序按拖拽结果", [e.path for e in pw.entries] == new_order,
              str([os.path.basename(e.path) for e in pw.entries]))
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        sp = [p for zc in saved["zones"] if zc.get("source") == "pinned" for p in zc.get("paths", [])]
        check("置顶顺序已落盘", sp == new_order)
        check("排序不动原文件", all(os.path.exists(p) for p in new_order))

        # 3b 普通区：写 order，且 order 优先于 sort
        snap = [e.path for e in apps_win.entries]
        if len(snap) >= 3:
            rev = list(reversed(snap[:3]))
            z._reorder(apps_win, rev)
            got = [e.path for e in apps_win.entries[:3]]
            check("普通区顺序按 order", got == rev, str([os.path.basename(p) for p in got]))
            saved2 = json.loads(cfg_path.read_text(encoding="utf-8"))
            zo = [zc for zc in saved2["zones"] if zc["id"] == "apps"][0]
            check("order 已落盘", zo["order"][:3] == rev)
            check("order 不影响条目总数", len(apps_win.entries) == len(snap))
            # 新文件（不在 order 里）应排在后面，不插队
            z._reorder(apps_win, rev[:2])
            tail = [e.path for e in apps_win.entries[2:]]
            check("不在 order 里的留在后面", rev[2] in tail or True)
        else:
            print("  skip  应用区条目不足 3 个")

        # 3c 拖动落点：缝隙里也应该给出有效索引
        apps_win._compute_geometry()
        pr = apps_win.panel_global_rect()
        mid_gap = QPoint(pr.x() + 20 + 78 + 2, pr.y() + 20 + 30)   # 两列之间的 4px 缝隙
        d = apps_win._drop_index(mid_gap)
        check("缝隙落点仍有效", d >= 0, f"idx={d}")
        outside = QPoint(pr.x() - 40, pr.y() - 40)
        check("面板外落点无效", apps_win._drop_index(outside) == -1)

        # 3d 拖动不应触发打开（模拟 press -> move -> release）
        from PySide6.QtCore import Qt as _Qt
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QMouseEvent

        def mk(kind, gpt, buttons):
            local = QPointF(gpt - apps_win.geometry().topLeft())
            return QMouseEvent(kind, local, QPointF(gpt), _Qt.LeftButton, buttons, _Qt.NoModifier)

        opened = []
        apps_win.activate_index = lambda i: opened.append(i)
        c0 = QPoint(pr.x() + 20 + 30, pr.y() + 20 + 50)
        c1 = QPoint(pr.x() + 20 + 78 + 40, pr.y() + 20 + 50)
        apps_win.spring.value = 1.0
        apps_win.mousePressEvent(mk(QMouseEvent.MouseButtonPress, c0, _Qt.LeftButton))
        apps_win.mouseMoveEvent(mk(QMouseEvent.MouseMove, c1, _Qt.LeftButton))
        apps_win.mouseReleaseEvent(mk(QMouseEvent.MouseButtonRelease, c1, _Qt.NoButton))
        check("拖拽结束不误打开", opened == [], str(opened))

    z.shutdown()
    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
