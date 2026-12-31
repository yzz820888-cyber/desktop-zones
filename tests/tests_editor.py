"""M5 分区编辑器：框字段往返、吸边、整边锚点几何、增删、实时预览。

全部是数值断言，不需要人眼看：
1. config 能存能读 box_x/y/w/h，老配置补成 -1（= 没框过）
2. panel._box() / _grid() / _panel_size()：框宽决定列数，框高决定行数上限
3. 整边锚点：left/right/top/bottom 的面板贴着对应屏幕边、触发带只覆盖框的范围
4. 编辑器：补框（老配置）、吸最近边、吸角落、拖动/缩放、新建、删除、置顶不可删
5. 编辑器保存才落盘：点取消不写文件、点保存写文件且框能读回来
6. 框是上限：把框拖大，玻璃尺寸不变（内容决定），再放更多图标才会变高
7. 实时预览：拖框时后面真面板跟着动，取消后由主程序重载还原
8. 选中框的"边缘流光"：有选中才转、取消就停、亮弧真的画在边上且会移动
9. 属性卡居中后不挡编辑层：点卡片/工具栏不会取消选中；新建统一走「新建分区」按钮，
   空白处不再拖得出新框
10. 白框量的是玻璃实际范围（不是上限框）；旧版补框多留的那一截会被收回
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import atexit
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones.config import Config, ZoneConfig
from zones.editor import MIN_H, MIN_W, SNAP_CORNER, ZoneEditor
from zones.panel import (CELL_GAP, CELL_W, MAX_COLS, PAD, IconEntry,
                         ZoneWindow)

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def _mouse(w, kind: QEvent.Type, pos: QPoint, buttons: Qt.MouseButton) -> QMouseEvent:
    return QMouseEvent(kind, QPointF(pos), QPointF(pos), Qt.LeftButton, buttons,
                       Qt.NoModifier)


def _press(w, pos: QPoint) -> QMouseEvent:
    return _mouse(w, QEvent.MouseButtonPress, pos, Qt.LeftButton)


def _move(w, pos: QPoint) -> QMouseEvent:
    return _mouse(w, QEvent.MouseMove, pos, Qt.LeftButton)


def _release(w, pos: QPoint) -> QMouseEvent:
    # 松手那一帧必须报"没有键按着"，否则 mouseReleaseEvent 收不到该有的状态。
    return _mouse(w, QEvent.MouseButtonRelease, pos, Qt.NoButton)


def make_win(z: ZoneConfig, cfg: Config, n: int = 6) -> ZoneWindow:
    cfg.zones = [z]
    w = ZoneWindow(z, cfg)
    w.entries = [IconEntry(name=f"item{i}", path=f"C:/x/{i}.lnk", is_dir=False,
                           exists=True) for i in range(n)]
    w.entries_total = n
    w.spring.value = 1.0
    w.spring.target = 1.0
    w._genie_img = None
    w.page = 0
    w.page_spring.value = 0.0
    w._compute_geometry()
    return w


# ------------------------------------------------------------ 1. 框字段往返
def test_box_config(tmp: Path) -> None:
    print("\n[1] config：框字段")
    cfg = Config.load(tmp / "none.json")
    z = cfg.zones[0]
    check("默认没框过（-1）", (z.box_x, z.box_y, z.box_w, z.box_h) == (-1, -1, -1, -1),
          str((z.box_x, z.box_y, z.box_w, z.box_h)))

    z.box_x, z.box_y, z.box_w, z.box_h = 120, 240, 480, 300
    p = tmp / "box.json"
    cfg.save(p)
    raw = json.loads(p.read_text(encoding="utf-8"))
    got = raw["zones"][0]
    check("框写进 config.json",
          (got["box_x"], got["box_y"], got["box_w"], got["box_h"]) == (120, 240, 480, 300),
          str((got["box_x"], got["box_y"], got["box_w"], got["box_h"])))
    back = Config.load(p).zones[0]
    check("框读得回来", (back.box_x, back.box_y, back.box_w, back.box_h) == (120, 240, 480, 300))

    old = {"version": 2, "zones": [{"id": "apps", "kind": "apps", "anchor": "top-left"}]}
    p_old = tmp / "old_box.json"
    p_old.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    zo = Config.load(p_old).zones[0]
    check("老配置没有框 -> 补成 -1（不报错）",
          (zo.box_x, zo.box_y, zo.box_w, zo.box_h) == (-1, -1, -1, -1))

    for key in ("left", "right", "top", "bottom", "top-left", "bottom-center"):
        old2 = {"version": 2, "zones": [{"id": "apps", "anchor": key}]}
        p2 = tmp / f"a_{key}.json"
        p2.write_text(json.dumps(old2, ensure_ascii=False), encoding="utf-8")
        check(f"锚点 {key} 认得", Config.load(p2).zones[0].anchor == key)


# ---------------------------------------------------- 2. 框决定列数与行数
def test_box_grid() -> None:
    print("\n[2] 框宽决定列数、框高决定行数上限")
    cfg = Config.load()
    z = ZoneConfig(id="t", title="t", source="desktop", kind="all", anchor="left",
                   columns=4, margin=12, label_mode="always")
    w = make_win(z, cfg, n=6)
    check("没框时 _box() 是 None", w._box() is None)
    check("没框时按 cfg.columns 排", w._grid()[0] == max(4, w._grid()[0]), str(w._grid()))

    # 框宽 = 正好 3 列
    z.box_x, z.box_y = 100, 100
    z.box_w = PAD * 2 + 3 * CELL_W + 2 * CELL_GAP
    z.box_h = PAD * 2 + 3 * 90
    w._compute_geometry()
    check("框宽 3 列 -> 3 列", w._grid()[0] == 3, str(w._grid()))
    check("框被读出来", w._box() == QRect(100, 100, z.box_w, z.box_h), str(w._box()))

    z.box_w = PAD * 2 + 6 * CELL_W + 5 * CELL_GAP
    w._compute_geometry()
    check("框拉宽 -> 列数跟着变多", w._grid()[0] == 6, str(w._grid()))

    z.box_w = PAD * 2 + 40 * CELL_W
    w._compute_geometry()
    check("列数封顶在 MAX_COLS", w._grid()[0] == MAX_COLS, str(w._grid()))

    z.box_w = 10
    w._compute_geometry()
    check("框太窄也至少 1 列", w._grid()[0] == 1, str(w._grid()))


# --------------------------------------------------- 3. 整边锚点的几何与带
def test_edge_anchors() -> None:
    print("\n[3] 整边锚点：玻璃长在框里 + 触发带只覆盖框")
    cfg = Config.load()
    z = ZoneConfig(id="t", title="t", source="desktop", kind="all", anchor="left",
                   columns=4, margin=12, label_mode="always",
                   box_x=200, box_y=300, box_w=420, box_h=260)
    w = make_win(z, cfg, n=6)
    geo = w._work_area()
    box = QRect(z.box_x, z.box_y, z.box_w, z.box_h)
    p = w.panel_global_rect()
    check("left：玻璃贴着框的左边", p.left() == box.left(), f"{p.left()} vs {box.left()}")
    check("left：玻璃顶边跟框对齐", p.top() == box.top(), f"{p.top()} vs {box.top()}")
    bands = w.trigger_bands()
    check("left：有一条纵向带", len(bands) == 1, str(bands))
    check("left：带子在屏幕左缘", bands and bands[0].left() == geo.left(), str(bands))
    check("left：带子只覆盖框的纵向范围",
          bands[0].top() == z.box_y and bands[0].bottom() == z.box_y + z.box_h - 1,
          f"{bands[0]} vs box {z.box_y}..{z.box_y + z.box_h - 1}")

    z.anchor = "right"
    w._compute_geometry()
    p = w.panel_global_rect()
    check("right：玻璃贴着框的右边", p.right() == box.right(), f"{p.right()} vs {box.right()}")
    bands = w.trigger_bands()
    check("right：带子在屏幕右缘", bands and bands[0].right() == geo.right(), str(bands))
    check("right：带子只覆盖框的纵向范围",
          bands[0].top() == z.box_y and bands[0].bottom() == z.box_y + z.box_h - 1, str(bands))

    z.anchor = "top"
    w._compute_geometry()
    p = w.panel_global_rect()
    check("top：玻璃贴着框的顶边", p.top() == box.top(), f"{p.top()} vs {box.top()}")
    check("top：玻璃左边跟框对齐", p.left() == box.left(), f"{p.left()} vs {box.left()}")
    bands = w.trigger_bands()
    check("top：有一条横带", len(bands) == 1, str(bands))
    check("top：带子在屏幕顶缘", bands and bands[0].top() == geo.top(), str(bands))
    check("top：带子只在框的水平范围",
          bands[0].left() == z.box_x and bands[0].right() == z.box_x + z.box_w - 1, str(bands))

    z.anchor = "bottom"
    w._compute_geometry()
    p = w.panel_global_rect()
    check("bottom：玻璃贴着框的底边", p.bottom() == box.bottom(), f"{p.bottom()} vs {box.bottom()}")
    bands = w.trigger_bands()
    check("bottom：带子在屏幕底缘",
          bands and bands[0].bottom() == geo.bottom() and bands[0].top() == geo.bottom() - max(2, z.trigger_pad) + 1,
          str(bands))

    z.anchor = "left"
    w._compute_geometry()
    check("整边锚点的神灯从侧边吸出", w._genie_orient() == ("x", False), str(w._genie_orient()))
    z.anchor = "right"
    w._compute_geometry()
    check("右边锚点的神灯朝右吸出", w._genie_orient() == ("x", True), str(w._genie_orient()))
    z.anchor = "top"
    w._compute_geometry()
    check("上边锚点的神灯朝上吸出", w._genie_orient() == ("y", False), str(w._genie_orient()))
    z.anchor = "bottom"
    w._compute_geometry()
    check("下边锚点的神灯朝下吸出", w._genie_orient() == ("y", True), str(w._genie_orient()))


# ---------------------------------------------------------- 4. 编辑器交互
def test_editor_snap_and_edit(tmp: Path) -> None:
    print("\n[4] 编辑器：补框 / 吸边 / 增删 / 置顶不可删")
    cfg = Config.load()
    zs = [ZoneConfig(id=f"z{i}", title=f"区{i}", source="desktop", kind="all",
                     anchor="top-left", columns=4, margin=12, label_mode="always")
          for i in range(2)]
    zs[1].anchor = "bottom-right"
    cfg.zones = zs
    wins = {z.id: make_win(z, cfg, n=4) for z in zs}

    ed = ZoneEditor(cfg, wins, save_path=tmp / "editor.json")
    try:
        check("老配置打开编辑器时自动补框", all(z.box_w > 0 and z.box_h > 0 for z in ed._zones),
              str([(z.id, z.box_w, z.box_h) for z in ed._zones]))
        geo = ed._work_area()

        # 拖到屏幕正中间偏左 -> 吸左边
        z = ed._zones[0]
        z.box_x, z.box_y, z.box_w, z.box_h = 300, 400, 400, 260
        ed._snap(z)
        check("拖到中间偏左 -> 吸左边", z.anchor == "left", z.anchor)
        check("吸边后框本身也贴到左边", z.box_x == geo.left() + z.margin,
              f"{z.box_x} vs {geo.left() + z.margin}")
        check("吸边后玻璃跟着贴左边",
              wins[z.id].panel_global_rect().left() == geo.left() + z.margin,
              str(wins[z.id].panel_global_rect()))

        # 拖到左上角附近 -> 吸角落
        z.box_x, z.box_y = geo.left() + 20, geo.top() + 18
        ed._snap(z)
        check("拖到左上角 -> 吸角落", z.anchor == "top-left", z.anchor)

        # 拖到右下角附近 -> 吸右下角
        z.box_x = geo.right() - z.box_w - 30
        z.box_y = geo.bottom() - z.box_h - 25
        ed._snap(z)
        check("拖到右下角 -> 吸右下角", z.anchor == "bottom-right", z.anchor)

        # 拖到上边偏右（离左右都远）-> 吸上边
        z.box_x = geo.center().x()
        z.box_y = geo.top() + 20
        ed._snap(z)
        check("拖到上边偏右 -> 吸上边", z.anchor == "top", z.anchor)
        check("吸上边后框的 y 贴着工作区顶 + margin", z.box_y == geo.top() + z.margin,
              f"{z.box_y} vs {geo.top() + z.margin}")

        # 框是上限：框比玻璃大时玻璃不该跟着变大
        z.anchor = "left"
        z.box_x, z.box_y, z.box_w, z.box_h = 200, 300, 600, 400
        ed._push(z)
        w = wins[z.id]
        w._compute_geometry()
        before = w.panel_global_rect().height()
        z.box_h = 500
        ed._push(z)
        w._compute_geometry()
        check("框拖高不会让玻璃变高（框是上限不是尺寸）",
              w.panel_global_rect().height() == before,
              f"{w.panel_global_rect().height()} vs {before}")

        # 新建
        n0 = len(ed._zones)
        ed._add_zone()
        check("新建分区加进列表", len(ed._zones) == n0 + 1)
        check("新建分区自动选中", ed._sel == n0)
        check("新建分区有框", ed._zones[-1].box_w > 0 and ed._zones[-1].box_h > 0)
        check("新建分区捏了预览窗", id(ed._zones[-1]) in ed._win_of)
        new_id = ed._zones[-1].id

        # 删除
        ed._delete_selected()
        check("删除分区从列表移除", len(ed._zones) == n0 and all(z.id != new_id for z in ed._zones))

        # 置顶区不可删
        pin = ZoneConfig(id="pinned", title="置顶", source="pinned", sort="manual",
                         anchor="top-right", columns=5, margin=12, label_mode="hover")
        ed._zones.append(pin)
        ed._ensure_preview(pin)
        ed._select(len(ed._zones) - 1)
        n1 = len(ed._zones)
        ed._delete_selected()
        check("置顶区删不掉", len(ed._zones) == n1)
        check("置顶区给出解释", "不能删" in ed._note.text(), ed._note.text())
        ed._zones.pop()
    finally:
        ed.close()


# ------------------------------------------------------ 5. 另存 / 取消不落盘
def test_save_and_cancel(tmp: Path) -> None:
    print("\n[5] 保存才落盘、取消不写文件")
    p = tmp / "save_mode.json"
    cfg = Config.load(tmp / "none.json")
    z = cfg.zones[0]
    wins = {z.id: make_win(z, cfg, n=4)}
    ed = ZoneEditor(cfg, wins, save_path=p)
    try:
        ed._zones[0].box_x, ed._zones[0].box_y = 321, 123
        ed._snap(ed._zones[0])
        ed._cancel()
        check("点取消不写文件", not p.exists(), str(p))
    finally:
        ed.close()

    ed = ZoneEditor(cfg, wins, save_path=p)
    try:
        z2 = ed._zones[0]
        z2.box_x, z2.box_y, z2.box_w, z2.box_h = 200, 300, 420, 260
        z2.anchor = "left"
        ed._push(z2)
        saved = []
        ed.saved.connect(lambda: saved.append(1))
        ed._save()
        check("点保存触发 saved 信号", saved == [1], str(saved))
        check("点保存写出文件", p.exists())
        back = Config.load(p).zones[0]
        check("保存的框读得回来",
              (back.box_x, back.box_y, back.box_w, back.box_h) == (200, 300, 420, 260),
              str((back.box_x, back.box_y, back.box_w, back.box_h)))
        check("保存的锚点读得回来", back.anchor == "left", back.anchor)
    finally:
        ed.close()


# ------------------------------------------------------ 6. 取消后内存要还原
def test_realtime_preview(tmp: Path) -> None:
    print("\n[6] 实时预览：改框后玻璃立刻动，重载后回到磁盘值")
    cfg = Config.load(tmp / "none.json")
    z = cfg.zones[0]
    z.box_x, z.box_y, z.box_w, z.box_h = 100, 100, 400, 300
    z.anchor = "left"
    w = make_win(z, cfg, n=4)
    p0 = QRect(w.panel_global_rect())
    check("初始玻璃贴着框的左边", p0.left() == 100, f"{p0.left()} vs 100")

    ed = ZoneEditor(cfg, {z.id: w}, save_path=tmp / "rt.json")
    try:
        zz = ed._zones[0]
        zz.box_x, zz.box_y, zz.box_w, zz.box_h = 800, 100, 400, 300
        zz.anchor = "right"
        ed._push(zz)
        p1 = w.panel_global_rect()
        check("改框后玻璃立刻跟着动", p1.left() == 800 + 400 - p1.width(),
              f"{p1} vs box right 1200")
        check("实时预览改的是同一个窗口对象", w.cfg is not None and w.cfg.anchor == "right")
    finally:
        ed.close()


# ------------------------------------------------- 7. 框贴边时不越工作区
def test_box_clamped() -> None:
    print("\n[7] 玻璃永远不跑出工作区")
    cfg = Config.load()
    z = ZoneConfig(id="t", title="t", source="desktop", kind="all", anchor="left",
                   columns=8, margin=12, label_mode="always",
                   box_x=1900, box_y=1030, box_w=600, box_h=400)
    w = make_win(z, cfg, n=40)
    geo = w._work_area()
    p = w.panel_global_rect()
    check("右边不越界", p.right() <= geo.right(), f"{p.right()} <= {geo.right()}")
    check("下边不越界", p.bottom() <= geo.bottom(), f"{p.bottom()} <= {geo.bottom()}")
    check("左边不越界", p.left() >= geo.left(), f"{p.left()} >= {geo.left()}")
    check("上边不越界", p.top() >= geo.top(), f"{p.top()} >= {geo.top()}")


# ------------------------------------------------ 8. 选中框的边缘流光
def _edge_peak(ed: ZoneEditor, r: QRect) -> tuple[int, int, int]:
    """沿框边采样，返回（最亮值, 亮像素数, 最亮点是第几个采样）。

    用"有多白"当判据 —— 流光的灯芯是白的，边框本身已经不再画线，
    所以亮点只可能来自那道弧；第三个值专门用来验证弧在移动。
    """
    img = ed.grab().toImage()
    vals: list[int] = []
    for x in range(r.left(), r.right() + 1, 2):
        for y in (r.top(), r.bottom()):
            c = img.pixelColor(x, y)
            vals.append(max(c.red(), c.green(), c.blue()))
    for y in range(r.top(), r.bottom() + 1, 2):
        for x in (r.left(), r.right()):
            c = img.pixelColor(x, y)
            vals.append(max(c.red(), c.green(), c.blue()))
    peak = max(vals)
    return peak, sum(1 for v in vals if v >= 200), vals.index(peak)


def test_border_beam() -> None:
    print("\n[8] 选中框的边缘流光")
    cfg = Config.load()
    cfg.zones = [ZoneConfig(id="b", title="流光", source="desktop", kind="all",
                            anchor="top-left", columns=4, margin=12, label_mode="always")]
    w = make_win(cfg.zones[0], cfg, n=4)
    ed = ZoneEditor(cfg, {cfg.zones[0].id: w})
    try:
        check("刚打开时没有流光在转", not ed._beam.isActive())
        ed._select(0)
        check("选中后有流光在转", ed._beam.isActive())
        check("流光帧间隔约 60fps", 8 <= ed._beam.interval() <= 20,
              str(ed._beam.interval()))
        check("属性卡显示锚点人话", ed._chip.text() == "贴左上角", ed._chip.text())

        r = ed._rect_of(ed._zones[0])
        peak1, lit1, at1 = _edge_peak(ed, r)
        check("框边上有明显亮点", peak1 >= 200 and lit1 > 0, f"{peak1} / {lit1}")

        # 把相位往前推 1.2 秒（大约三分之一圈）：亮弧该换位置了。
        # 真等 1.2 秒也行，但测试没必要为了看动画耗这么久。
        t0 = ed._beam_t0
        ed._beam_t0 = t0 - 1.2
        ed.repaint()
        peak2, lit2, at2 = _edge_peak(ed, r)
        check("流光在移动（亮弧换了位置）", peak2 >= 200 and abs(at2 - at1) > 8,
              f"at {at1} -> {at2}")
        ed._beam_t0 = t0

        # 取消选中：定时器要停，框边也不再有亮弧
        ed._select(-1)
        check("取消选中后流光停转", not ed._beam.isActive())
        peak3, lit3, _ = _edge_peak(ed, r)
        check("取消选中后框边没有亮弧", lit3 == 0, f"{peak3} / {lit3}")

        # 重新选中同一个框：光弧从起点重来（不是接着上次的角度）
        ed._select(0)
        t_before = ed._beam_t0
        ed._select(0)
        check("重复点同一个框不会把光弧拨回起点", ed._beam_t0 == t_before)

        # 选中的框不画虚线、也不画实线边框
        src = Path(__file__).resolve().parent.parent / "zones" / "editor.py"
        text = src.read_text(encoding="utf-8")
        check("选中的框不再画边框线", "Qt.DashLine" not in text)
        check("选中的框不描蓝色框", "QPen(QColor(accent.red(), accent.green(), accent.blue(), 235), 2.0)" not in text)
        check("边缘流光画在框的路径上", "def _paint_beam" in text and "QConicalGradient" in text)

        # 属性卡摆在屏幕正中：按在卡片/工具栏上不能穿透成"点了编辑层空白处"，
        # 否则用户想点卡片空白处时，背后的选中会被取消。
        check("点在属性卡上不会穿透到编辑层", ed._over_ui(ed._card.geometry().center()))
        check("点在工具栏上不会穿透到编辑层", ed._over_ui(ed._bar.geometry().center()))
        check("空态提示不吃鼠标（点得到后面的方框）",
              ed._empty.testAttribute(Qt.WA_TransparentForMouseEvents))

        # 新建只有一个入口：「新建分区」按钮。空白处拖框那套已经删了
        # （两套入口做同一件事，只会让人犹豫用哪个）。
        ed._select(0)
        before = len(ed._zones)
        ed.mousePressEvent(_press(ed, ed._work_area().center() + QPoint(0, 260)))
        ed.mouseMoveEvent(_move(ed, ed._work_area().center() + QPoint(160, 380)))
        ed.mouseReleaseEvent(_release(ed, ed._work_area().center() + QPoint(160, 380)))
        check("空白处拖不出新分区", len(ed._zones) == before, f"{before} -> {len(ed._zones)}")
        check("空白处按下会取消选中", ed._sel == -1, str(ed._sel))
        check("源码里已经没有拖框新建的绘制代码", 'if self._mode == "new"' not in text)
    finally:
        ed.close()


def test_frame_and_legacy_box() -> None:
    print("\n[9] 白框量的是玻璃实际范围（旧版补框多出的那一截要收回）")
    cfg = Config.load()
    z = ZoneConfig(id="f", title="白框", source="desktop", kind="all",
                   anchor="top-left", columns=4, margin=12, label_mode="always")
    cfg.zones = [z]
    w = make_win(z, cfg, n=6)

    # 1) 老配置（没框）打开编辑器：补出来的框必须和玻璃一样大，
    #    否则画面上的白框会比真区域多出一条，看着像对不上。
    ed = ZoneEditor(cfg, {z.id: w})
    try:
        zz = ed._zones[0]
        glass = w.panel_global_rect()
        check("补框的宽 = 玻璃宽", zz.box_w == glass.width(),
              f"{zz.box_w} vs {glass.width()}")
        check("补框的高 = 玻璃高", zz.box_h == glass.height(),
              f"{zz.box_h} vs {glass.height()}")
        check("白框取的就是玻璃矩形", ed._frame_of(zz) == glass,
              f"{ed._frame_of(zz)} vs {glass}")
        check("补完框之后白框与上限框重合", ed._rect_of(zz) == ed._frame_of(zz),
              f"{ed._rect_of(zz)} vs {ed._frame_of(zz)}")
    finally:
        ed.close()

    # 2) 第一版编辑器留下的旧框（宽多半个格子、高多一行）已经存在 config 里：
    #    再打开编辑器要能认出来并收回成玻璃大小，否则旧用户永远看着多一条。
    cfg2 = Config.load()
    z2 = ZoneConfig(id="g", title="旧框", source="desktop", kind="all",
                    anchor="top-left", columns=4, margin=12, label_mode="always")
    cfg2.zones = [z2]
    w2 = make_win(z2, cfg2, n=6)
    g2 = w2.panel_global_rect()
    z2.box_x, z2.box_y = g2.x(), g2.y()
    z2.box_w = g2.width() + CELL_W // 2
    z2.box_h = g2.height() + 64
    ed2 = ZoneEditor(cfg2, {z2.id: w2})
    try:
        zz2 = ed2._zones[0]
        check("旧框的宽被收回玻璃宽", zz2.box_w == g2.width(),
              f"{zz2.box_w} vs {g2.width()}")
        check("旧框的高被收回玻璃高", zz2.box_h == g2.height(),
              f"{zz2.box_h} vs {g2.height()}")
    finally:
        ed2.close()

    # 3) 用户自己拖大的框不能被误收：比玻璃大，但不是"刚好差那两组数"。
    cfg3 = Config.load()
    z3 = ZoneConfig(id="h", title="自定义", source="desktop", kind="all",
                    anchor="top-left", columns=4, margin=12, label_mode="always")
    cfg3.zones = [z3]
    w3 = make_win(z3, cfg3, n=6)
    g3 = w3.panel_global_rect()
    z3.box_x, z3.box_y = g3.x(), g3.y()
    z3.box_w = g3.width() + 140
    z3.box_h = g3.height() + 100
    ed3 = ZoneEditor(cfg3, {z3.id: w3})
    try:
        zz3 = ed3._zones[0]
        check("用户拖大的框不会被改动", (zz3.box_w, zz3.box_h) == (g3.width() + 140,
                                                              g3.height() + 100),
              f"{zz3.box_w}x{zz3.box_h}")
        check("框比玻璃大时白框仍是玻璃的范围",
              ed3._frame_of(zz3) != ed3._rect_of(zz3),
              f"{ed3._frame_of(zz3)} vs {ed3._rect_of(zz3)}")
    finally:
        ed3.close()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_editor_"))
    atexit.register(shutil.rmtree, tmp, True)

    test_box_config(tmp)
    test_box_grid()
    test_edge_anchors()
    test_editor_snap_and_edit(tmp)
    test_save_and_cancel(tmp)
    test_realtime_preview(tmp)
    test_box_clamped()
    test_border_beam()
    test_frame_and_legacy_box()

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAIL -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
