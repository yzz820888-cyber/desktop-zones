"""标签模式（label_mode）的验证。

用户要求：应用区和置顶区平时只显示图标，鼠标停在某个图标上才浮现名字，
而且要"浮现"这个过渡；资料区和文件夹区必须常显名字（图标长得都一样）。

这里全部用数值断言，不依赖 OCR：
- 配置：默认值与老配置迁移
- 布局：hover 模式的单元格必须比 always 矮（否则下面留一条空带）
- 动画：hover 时 0 → 1 淡入、移开后 1 → 0 淡出，且能被 _tick 推进
- 隔离：always 区无论怎么悬停，进度恒为 1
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

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones.config import Config, ZoneConfig
from zones.panel import LABEL_IN, LABEL_OUT, ZoneWindow

FAILS = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


class Opts:
    show_titles = True
    open_on = "double"
    theme = "auto"


def tick(w: ZoneWindow, seconds: float) -> None:
    """按固定 16ms 步长推进窗口动画（与真实定时器频率一致）。"""
    frames = int(round(seconds / 0.016))
    for _ in range(max(1, frames)):
        w._tick(0.016)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_lab_"))
    atexit.register(shutil.rmtree, tmp, True)   # 跑完自己收拾，别在盘上留垃圾

    # ---------------------------------------------------------- 1. 默认值
    cfg = Config.load(tmp / "config.json")
    by_id = {z.id: z for z in cfg.zones}
    check("应用区默认 hover", by_id["apps"].label_mode == "hover", by_id["apps"].label_mode)
    check("置顶区默认 hover", by_id["pinned"].label_mode == "hover", by_id["pinned"].label_mode)
    check("资料区默认 always", by_id["docs"].label_mode == "always", by_id["docs"].label_mode)
    check("文件夹区默认 always", by_id["folders"].label_mode == "always", by_id["folders"].label_mode)

    # 存盘再读回：字段不能丢
    # 注意：必须显式传 tmp 路径。`cfg.save()` 的默认参数是真实的 CONFIG_PATH，
    # 这里图省事就会把用户的 config.json 覆盖成一份空置顶的默认配置。
    cfg.save(tmp / "config.json")
    raw = json.loads((tmp / "config.json").read_text(encoding="utf-8"))
    modes = {z["id"]: z["label_mode"] for z in raw["zones"]}
    check("label_mode 已写进 config.json", modes["apps"] == "hover" and modes["docs"] == "always",
          str(modes))

    # ------------------------------------------------ 2. 老配置没有该字段
    old = {
        "version": 2,
        "zones": [
            {"id": "apps", "title": "应用", "kind": "apps", "anchor": "top-left"},
            {"id": "docs", "title": "资料", "kind": "docs", "anchor": "bottom-right"},
            {"id": "pin", "title": "置顶", "source": "pinned", "anchor": "top-right"},
            {"id": "folders", "title": "文件夹", "kind": "folders", "anchor": "bottom-left"},
        ],
    }
    p_old = tmp / "old.json"
    p_old.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    old_cfg = Config.load(p_old)
    got = {z.id: z.label_mode for z in old_cfg.zones}
    check("老配置：应用区补成 hover", got["apps"] == "hover", got["apps"])
    check("老配置：置顶区补成 hover", got["pin"] == "hover", got["pin"])
    check("老配置：资料区补成 always", got["docs"] == "always", got["docs"])
    check("老配置：文件夹区补成 always", got["folders"] == "always", got["folders"])

    # 显式写了 always 的应用区必须尊重用户，不被迁移覆盖
    p_keep = tmp / "keep.json"
    p_keep.write_text(json.dumps({"version": 2, "zones": [
        {"id": "apps", "kind": "apps", "anchor": "top-left", "label_mode": "always"},
    ]}, ensure_ascii=False), encoding="utf-8")
    keep = Config.load(p_keep)
    check("用户手写 always 不会被迁移覆盖", keep.zones[0].label_mode == "always",
          keep.zones[0].label_mode)

    # 非法值回落到默认
    p_bad = tmp / "bad.json"
    p_bad.write_text(json.dumps({"version": 2, "zones": [
        {"id": "apps", "kind": "apps", "anchor": "top-left", "label_mode": "sometimes"},
    ]}, ensure_ascii=False), encoding="utf-8")
    check("非法 label_mode 回落到该区默认",
          Config.load(p_bad).zones[0].label_mode == "hover")

    # ------------------------------------------------------- 3. 布局变矮
    hover_win = ZoneWindow(by_id["apps"], Opts())
    always_win = ZoneWindow(by_id["docs"], Opts())
    _, ch_hover = hover_win._cell_size()
    _, ch_always = always_win._cell_size()
    check("hover 单元格比 always 矮", ch_hover < ch_always, f"{ch_hover} vs {ch_always}")
    check("hover 单元格只留图标 + 小余量", ch_hover == 52 + 12, str(ch_hover))
    check("always 单元格保留整条标签高度", ch_always == 52 + 4 + 17, str(ch_always))

    # 面板整体也要跟着矮：同样的条目数、同样列数，只差 label_mode
    twin_cfg = ZoneConfig(id="apps_twin", title="应用", source="desktop", kind="apps",
                          anchor="top-left", columns=by_id["apps"].columns,
                          label_mode="always")
    twin = ZoneWindow(twin_cfg, Opts())
    twin.entries = list(hover_win.entries)      # 喂同一批条目，排除"条目数不同"的干扰
    h_hover = hover_win._panel_size().height()
    h_always = twin._panel_size().height()
    check("同条目数下 hover 面板更矮", h_hover < h_always,
          f"hover {h_hover} < always {h_always}（条目 {len(twin.entries)}）")

    # ------------------------------------------------ 4. 标签浮现动画
    # 每格各自一条进度：只有"鼠标停着的那格"淡入，别的格不受影响。
    check("hover 区初始没有任何一格显示名字",
          all(hover_win.label_alpha(i) == 0.0 for i in range(len(hover_win.entries))),
          str({i: hover_win.label_alpha(i) for i in range(3)}))

    hover_win.set_hover(0)
    tick(hover_win, 0.016)
    early = hover_win.label_alpha(0)
    check("悬停后第 0 格开始浮现（很小但非零）", 0.0 < early < 0.6, f"{early:.3f}")
    tick(hover_win, LABEL_IN * 0.5)
    mid = hover_win.label_alpha(0)
    check("半程时名字正在淡入（0 < a < 1）", 0.0 < mid < 1.0, f"{mid:.3f}")
    tick(hover_win, LABEL_IN)
    full = hover_win.label_alpha(0)
    check("足够时间后完全显示", abs(full - 1.0) < 1e-6, f"{full:.3f}")
    check("没被悬停的格子仍不显示", hover_win.label_alpha(1) == 0.0,
          str(hover_win.label_alpha(1)))

    # 换到另一格：旧的淡出、新的淡入，互不干扰
    hover_win.set_hover(4)
    tick(hover_win, LABEL_OUT * 0.5)
    check("移开后原格子正在淡出（0 < a < 1）", 0.0 < hover_win.label_alpha(0) < 1.0,
          f"{hover_win.label_alpha(0):.3f}")
    check("新格子同时在淡入", 0.0 < hover_win.label_alpha(4) < 1.0,
          f"{hover_win.label_alpha(4):.3f}")
    tick(hover_win, LABEL_IN + LABEL_OUT * 2)
    check("原格子最终完全隐去", hover_win.label_alpha(0) == 0.0,
          str(hover_win.label_alpha(0)))
    check("新格子最终完全显示", abs(hover_win.label_alpha(4) - 1.0) < 1e-6,
          f"{hover_win.label_alpha(4):.3f}")

    # 完全隐去的那格要从字典里删掉，否则每 hover 一次就多留一条记录
    check("完全隐去的格子不再占位", 0 not in hover_win._labels, str(list(hover_win._labels)))

    # 从一半的位置反向：要接着当前值走，不能跳回 0 也不能跳回 1
    hover_win.set_hover(2)
    tick(hover_win, LABEL_IN * 0.5)
    a1 = hover_win.label_alpha(2)
    hover_win.set_hover(-1)
    tick(hover_win, 0.016)
    a2 = hover_win.label_alpha(2)
    check("反向时从当前值继续（不回跳）", a2 <= a1 + 1e-9, f"{a1:.3f} -> {a2:.3f}")

    # 收起面板必须把进度清空，否则下次展开会"字先出来"
    hover_win.set_hover(0)
    tick(hover_win, LABEL_IN)
    hover_win.hide_zone(instant=True)
    check("收起后浮现进度清空", not hover_win._labels, str(hover_win._labels))
    check("收起后不再记得悬停格", hover_win.hover_index == -1, str(hover_win.hover_index))

    # ------------------------- 6. 重扫/刷新打断悬停：名字必须还会消失（用户报的 bug）
    # 真实现场：鼠标停着不动，_rescan() 每 2.5s 跑一次 reload_entries()，
    # _refresh_pinned() / _reorder() 也会调。旧实现把 hover_index 重置成 -1
    # 却留下 goal=1 的记录，之后 set_hover(-1) 因为"值没变"直接返回，
    # 那一格的名字就永远挂在屏幕上。
    hover_win.show_zone()
    tick(hover_win, 0.4)
    hover_win.set_hover(1)
    tick(hover_win, LABEL_IN * 2)
    check("（前置）悬停格名字已完全显示", abs(hover_win.label_alpha(1) - 1.0) < 1e-6,
          f"{hover_win.label_alpha(1):.3f}")

    hover_win.reload_entries()
    check("重扫后仍记得鼠标停在原来的格子", hover_win.hover_index == 1,
          str(hover_win.hover_index))
    check("重扫后名字没有闪回 0（仍算显示中）",
          abs(hover_win.label_alpha(1) - 1.0) < 1e-6, f"{hover_win.label_alpha(1):.3f}")

    hover_win.set_hover(-1)
    tick(hover_win, LABEL_OUT * 3)
    check("重扫之后移开鼠标，名字仍能消失", hover_win.label_alpha(1) == 0.0,
          f"{hover_win.label_alpha(1):.3f}")
    check("消失后不再占位", not hover_win._labels, str(list(hover_win._labels)))

    # 多次 reload 叠加也必须能收干净（真机上重扫是持续发生的）
    hover_win.set_hover(2)
    tick(hover_win, LABEL_IN * 2)
    for _ in range(3):
        hover_win.reload_entries()
    hover_win.set_hover(-1)
    tick(hover_win, LABEL_OUT * 3)
    check("连续多次重扫后名字也能消失",
          all(hover_win.label_alpha(i) == 0.0 for i in range(len(hover_win.entries))),
          str({i: round(hover_win.label_alpha(i), 3)
               for i in range(min(5, len(hover_win.entries)))}))
    check("连续多次重扫后没有残留记录", not hover_win._labels, str(list(hover_win._labels)))

    # 重复调用同一个 -1 也要幂等（主循环每 16ms 都会调一次）
    for _ in range(5):
        hover_win.set_hover(-1)
    tick(hover_win, 0.05)
    check("重复 set_hover(-1) 不会复活名字", not hover_win._labels, str(list(hover_win._labels)))

    # 条目变少后，越界的 hover_index 必须被丢掉（否则会点亮不存在的格子）
    # 用置顶区模拟最真实的场景：用户右键"从置顶移除"后 reload_entries() 返回更少的条目。
    from zones import win32
    real = [it.path for it in win32.list_desktop_items()][:3]
    if len(real) >= 3:
        pin_cfg = ZoneConfig(id="pin_test", title="置顶", source="pinned",
                             anchor="top-right", label_mode="hover", paths=list(real))
        pin_win = ZoneWindow(pin_cfg, Opts())
        check("（前置）置顶区读到 3 项", len(pin_win.entries) == 3, str(len(pin_win.entries)))
        pin_win.show_zone()
        tick(pin_win, 0.4)
        pin_win.set_hover(2)
        tick(pin_win, LABEL_IN * 2)
        check("（前置）第 3 格名字已显示", abs(pin_win.label_alpha(2) - 1.0) < 1e-6,
              f"{pin_win.label_alpha(2):.3f}")
        pin_cfg.paths = list(real[:1])          # 用户移除了两项
        pin_win.reload_entries()
        check("条目变少后不会记录越界格子",
              pin_win.hover_index == -1 and not pin_win._labels,
              f"hover={pin_win.hover_index} labels={list(pin_win._labels)}")
        pin_win.hide_zone(instant=True)
        pin_win.close()
    else:
        print("  skip  置顶区越界用例（桌面项不足 3 个）")

    # ------------------------------------------------ 5. always 区不受影响
    check("always 区始终认为名字可见",
          all(always_win.label_alpha(i) == 1.0 for i in range(3)))
    always_win.set_hover(0)
    tick(always_win, 0.2)
    check("always 区悬停后仍是 1", always_win.label_alpha(0) == 1.0,
          str(always_win.label_alpha(0)))
    always_win.set_hover(-1)
    tick(always_win, 0.2)
    check("always 区移开后仍是 1", always_win.label_alpha(0) == 1.0,
          str(always_win.label_alpha(0)))
    check("always 区不建浮现表", not always_win._labels, str(always_win._labels))
    always_win.hide_zone(instant=True)
    check("always 区收起后名字仍算在场", always_win.label_alpha(0) == 1.0)

    # ------------------------------------------------ 6. 命中不因变矮而错位
    if hover_win.entries:
        rect = hover_win.panel_global_rect()
        cw, ch = hover_win._cell_size()
        first_center = rect.topLeft() + __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(
            int(20 + cw / 2), int(20 + 22 + 8 + ch / 2))
        check("hover 区第一格仍能命中", hover_win.cell_at(first_center) == 0,
              str(hover_win.cell_at(first_center)))

    # ------------------------------------- 7. 像素级：名字确实只在悬停时出现
    # 直接渲染同一个窗口两次（同一几何、同一背景），只改 _label_anim，
    # 这样 diff 出来的差异只可能来自标签本身——不受抓屏噪声/面板位移影响。
    def render(w: ZoneWindow):
        w._compute_geometry()
        w.spring.value = 1.0
        w.spring.target = 1.0
        w.hover_index = -1          # 不画悬停胶囊，只留标签
        w.show()
        app.processEvents()
        if w._glass is None:        # 没有烘焙材质时 paintEvent 会直接 return
            w.prepare_material()
        w.update()
        app.processEvents()
        img = w.grab().toImage().convertToFormat(__import__(
            "PySide6.QtGui", fromlist=["QImage"]).QImage.Format_RGBA8888)
        w.hide()
        return img

    def diff_pixels(a, b, x0: int, y0: int, x1: int, y1: int, thr: int = 12) -> int:
        n = 0
        for y in range(y0, y1):
            for x in range(x0, x1):
                ca = a.pixel(x, y)
                cb = b.pixel(x, y)
                if (abs(((ca >> 16) & 255) - ((cb >> 16) & 255)) > thr
                        or abs(((ca >> 8) & 255) - ((cb >> 8) & 255)) > thr
                        or abs((ca & 255) - (cb & 255)) > thr):
                    n += 1
        return n

    if hover_win.entries:
        from zones.panel import (CELL_GAP, CELL_W, ICON, LABEL_H, PAD,
                                  ROW_GAP, SHADOW_PAD, TITLE_GAP, TITLE_H)
        hover_win._labels.clear()
        img0 = render(hover_win)
        hover_win._labels[0] = [1.0, LABEL_IN, LABEL_IN, 1.0]
        img1 = render(hover_win)

        cw, ch = hover_win._cell_size()
        # 第 0 格（第一行第一列）的标签带，坐标用窗口内部坐标。
        # hover 模式下图标贴格子上沿，名字画在图标底边下面 2px。
        lx = SHADOW_PAD + PAD + 2
        ly = SHADOW_PAD + PAD + TITLE_H + TITLE_GAP + ICON + 2
        band_in = diff_pixels(img0, img1, lx, ly, lx + cw - 4, ly + LABEL_H)
        check("标签带有文字出现（逐像素差异）", band_in > 40, f"{band_in} px")

        # 同一张图里，标签带外面（第一行图标区域）不应有任何差异
        icon_y0 = SHADOW_PAD + PAD + TITLE_H + TITLE_GAP + 2
        outside = diff_pixels(img0, img1, lx, icon_y0, lx + cw - 4, icon_y0 + ICON - 4)
        check("图标区域完全不受标签动画影响", outside == 0, f"{outside} px")

        # always 区：同一套渲染，动画值本来就是 1，两帧必须完全一致
        d0 = render(always_win)
        d1 = render(always_win)
        all_zero = diff_pixels(d0, d1, 0, 0, d0.width(), d0.height())
        check("always 区两帧完全一致（名字始终在场）", all_zero == 0, f"{all_zero} px")

        # ------------------- 6b. 画面级验证：重扫打断 + 移开之后，像素里不能再有字
        # 这是用户报的那个 bug 的最终判据：不只是状态对，屏幕上也不能留下残影。
        hover_win._labels.clear()
        hover_win.hover_index = -1
        base = render(hover_win)
        hover_win.show_zone()
        tick(hover_win, 0.4)
        hover_win.set_hover(1)
        tick(hover_win, LABEL_IN * 2)
        with_text = render(hover_win)
        lx1 = SHADOW_PAD + PAD + (CELL_W + CELL_GAP) + 2
        ink_before = diff_pixels(base, with_text, lx1, ly, lx1 + cw - 4, ly + LABEL_H)
        check("（前置）第 2 格确实画出了名字", ink_before > 40, f"{ink_before} px")

        hover_win.reload_entries()      # 模拟 2.5s 后台重扫正好发生在悬停时
        hover_win.set_hover(-1)
        tick(hover_win, LABEL_OUT * 3)
        after = render(hover_win)
        ink_after = diff_pixels(base, after, lx1, ly, lx1 + cw - 4, ly + LABEL_H)
        check("重扫打断后移开鼠标，画面里不留残影", ink_after == 0, f"{ink_after} px")
        hover_win.hide_zone(instant=True)

    print()
    print("RESULT:", "ALL PASS" if not FAILS else f"FAILED: {len(FAILS)} -> {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
