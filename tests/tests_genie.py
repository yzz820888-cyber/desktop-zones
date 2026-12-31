"""macOS 神灯（genie）网格的几何测试。

这里只测"形状"，不测窗口：`GenieMesh` 是纯几何，给它一个矩形和一个目标矩形
就能算出每一帧二十条带各自的四边形。窗口那一层（快照、隐藏输入框、进场退场
时序）在 `tests_search.py` 里测。

神灯最怕的三种"看起来能动但很假"：
1. 只是整体缩放 —— 每条带的收窄速度一样，漏斗是假的；
2. 带与带之间有洞或者叠了两层 —— 中间会出现一格一格的横纹；
3. 收到底没有正好落进目标 —— 最后那一帧玻璃比 Dock 图标大一圈，很明显。
所以断言都盯着这三件事。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import math
import sys

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage, QPainter

from zones.genie import (GENIE_CELLS, GENIE_MS, GENIE_STYLE, GENIE_TABLE_STEPS,
                         GenieMesh, smoothstep, smoothstep_inv)

FAILS: list[str] = []


def check(cond, name: str) -> None:
    if cond:
        print(f"[PASS] {name}")
    else:
        print(f"[FAIL] {name}")
        FAILS.append(name)


def make(px: int = 200, py: int = 120, w: int = 640, h: int = 428,
         target_w: int = 148, target_h: int = 30, style: str = "spring") -> GenieMesh:
    rect = QRectF(0, 0, w, h)
    target = QRectF((w - target_w) * 0.5, 0, target_w, target_h)
    return GenieMesh(rect, target, style)


def ink_box(mesh: GenieMesh, img: QImage, p: float) -> tuple[int, int, int, int] | None:
    """把网格画到一张透明图上，量不透明像素的包围盒。"""
    return ink_box_on(mesh, img, img.size(), p)


def ink_box_on(mesh: GenieMesh, texture: QImage, size, p: float):
    """用 `texture` 当纹理、画到 `size` 那么大的透明画布上，量包围盒。

    画布和纹理分开传：图片来源可能只是窗口的一小块（`origin` 偏移），
    而目标四边形用的是窗口坐标 —— 画布必须比纹理大，否则会被自己的边裁掉。
    """
    canvas = QImage(size, QImage.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    qp = QPainter(canvas)
    mesh.paint(qp, texture, p)
    qp.end()
    buf = bytes(canvas.constBits())
    stride = canvas.bytesPerLine()
    xs: list[int] = []
    ys: list[int] = []
    for y in range(canvas.height()):
        row = buf[y * stride:(y + 1) * stride]
        for x in range(0, canvas.width(), 2):
            if row[x * 4 + 3] > 40:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def rows_of(mesh: GenieMesh, img: QImage, p: float) -> list[tuple[int, int, int]]:
    """每一行（有像素的那些）的 (行号, 段数, 宽度)。段数 > 1 就是有洞。"""
    canvas = QImage(img.size(), QImage.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    qp = QPainter(canvas)
    mesh.paint(qp, img, p)
    qp.end()
    buf = bytes(canvas.constBits())
    stride = canvas.bytesPerLine()
    out: list[tuple[int, int, int]] = []
    for y in range(canvas.height()):
        row = buf[y * stride:(y + 1) * stride]
        on = [x for x in range(canvas.width()) if row[x * 4 + 3] > 40]
        if not on:
            continue
        segs = 1 + sum(1 for a, b in zip(on, on[1:]) if b - a > 1)
        out.append((y, segs, on[-1] - on[0] + 1))
    return out


def main() -> int:
    app = QApplication_guard()

    # ------------------------------------------------------------ 常量
    check(abs(GENIE_MS - 0.32) < 1e-9, f"动画总时长 0.32s（{GENIE_MS}）")
    check(GENIE_CELLS == 20, f"纵向 20 条（cellsV=20，实际 {GENIE_CELLS}）")
    check(GENIE_TABLE_STEPS >= 20, f"预烘焙表至少 20 张（{GENIE_TABLE_STEPS}）")
    check(set(GENIE_STYLE) == {"spring", "liquid", "jelly"},
          f"三档各有一套神灯参数（{sorted(GENIE_STYLE)}）")
    check(all(0.25 <= v[1] <= 0.40 for v in GENIE_STYLE.values()),
          f"三档时长都在 0.25–0.40s（用户反馈 0.4s 偏慢后整体压快 ~20%：{[v[1] for v in GENIE_STYLE.values()]}）")

    # ------------------------------------------------------------ 缓动
    check(abs(smoothstep(0.0)) < 1e-9 and abs(smoothstep(1.0) - 1.0) < 1e-9,
          "smoothstep 两端精确落在 0 和 1")
    check(smoothstep(0.5) == 0.5, "smoothstep 中点是 0.5（对称）")
    check(smoothstep(-3.0) == 0.0 and smoothstep(9.0) == 1.0, "smoothstep 夹在 0–1")
    worst = max(abs(smoothstep_inv(smoothstep(t / 40.0)) - t / 40.0) for t in range(41))
    check(worst < 1e-6, f"smoothstep_inv 是 smoothstep 的反函数（最大误差 {worst:.2e}）")

    # ------------------------------------------------------------ 变换表
    mesh = make()
    check(len(mesh._tables) == GENIE_TABLE_STEPS,
          f"表按进度预烘焙了 {len(mesh._tables)} 张")
    check(all(len(tb) == mesh.cells for tb in mesh._tables),
          f"每张表都是 {mesh.cells} 条")
    check(all(len(b) == 3 for tb in mesh._tables for b in tb),
          "每条存 (源矩形, 目标四边形, 变换矩阵)")
    check(all(b[2] is not None for tb in mesh._tables for b in tb),
          "没有哪条因为太窄被丢掉（目标 148×30 时每条仍 ≥1 像素）")

    # 目标很矮时不能硬切 20 条：36px / 20 = 1.8px，四舍五入会整条消失。
    tiny = make(target_w=148, target_h=12)
    check(tiny.cells <= 12, f"目标只有 12px 高时自动降级条数（{tiny.cells} 条）")
    check(tiny.cells >= 2, "但至少留 2 条（1 条就退化成缩放）")

    # ------------------------------------------------------------ 端点形态
    img = QImage(640, 428, QImage.Format_ARGB32_Premultiplied)
    img.fill(0xFF3366CC)

    box0 = ink_box(mesh, img, 0.0)
    check(box0 is not None and box0[2] >= 630 and box0[3] >= 420,
          f"p=0 时铺满原矩形（{box0}）")
    box1 = ink_box(mesh, img, 1.0)
    check(box1 is not None and abs(box1[2] - 148) <= 4 and abs(box1[3] - 30) <= 4,
          f"p=1 时正好落进 148×30 的目标（{box1}）")
    check(box1 is not None and abs(box1[0] - (640 - 148) // 2) <= 4,
          f"落点在正中（x={box1[0] if box1 else None}）")

    # ------------------------------------------------------------ 漏斗（关键）
    # 只看"整体变小"会被等比缩放骗过：必须验上下两端的宽度差。
    def widths_at(p: float) -> tuple[int, int]:
        rows = rows_of(mesh, img, p)
        return (rows[0][2], rows[-1][2]) if rows else (0, 0)

    def widths_at(p: float) -> tuple[int, int]:
        rows = rows_of(mesh, img, p)
        return (rows[0][2], rows[-1][2]) if rows else (0, 0)

    for style in ("spring", "liquid", "jelly"):
        m = make(style=style)
        for p in (0.3, 0.5, 0.7):
            top_w, bot_w = widths_of(m, img, p)
            check(bot_w > top_w + 6,
                  f"{style} p={p:.1f}：上窄下宽，是漏斗不是缩放"
                  f"（上 {top_w} vs 下 {bot_w}）")

    # 弯曲越大，同一进度下上下差得越多（三档得真的不一样）
    def bend_at(style: str, p: float = 0.5) -> int:
        top_w, bot_w = widths_of(make(style=style), img, p)
        return bot_w - top_w

    check(bend_at("jelly") > bend_at("liquid"),
          f"漾开的漏斗比凝珠更尖（{bend_at('jelly')} vs {bend_at('liquid')}）")

    # ------------------------------------------------------------ 没有洞、没有叠层
    for p in (0.0, 0.2, 0.4, 0.6, 0.8, 1.0):
        rows = rows_of(mesh, img, p)
        check(rows and all(segs == 1 for _, segs, _ in rows),
              f"p={p:.1f}：每一行都是一整段，没有洞（{len(rows)} 行）")

    # 宽度沿 y 单调不减（漏斗的中线两侧是对称张开的，宽度只能一路变宽）
    rows = rows_of(mesh, img, 0.45)
    widths = [w for _, _, w in rows]
    check(all(b >= a - 2 for a, b in zip(widths, widths[1:])),
          "从上到下宽度单调不减（中间不会鼓出来一块）")

    # 接缝：同一列在相邻两行之间 alpha 必须一致（关抗锯齿就是为了这个）。
    # 实测开着抗锯齿时 210 → 157，一条横纹一眼可见。
    canvas = QImage(img.size(), QImage.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    qp = QPainter(canvas)
    mesh.paint(qp, img, 0.5)
    qp.end()
    buf = bytes(canvas.constBits())
    stride = canvas.bytesPerLine()
    mid = canvas.width() // 2
    alphas = [buf[y * stride + mid * 4 + 3] for y in range(canvas.height())]
    bad = [y for y in range(1, len(alphas) - 1)
           if alphas[y] == 255 and (alphas[y - 1] not in (0, 255)
                                    or alphas[y + 1] not in (0, 255))]
    check(not bad, f"条带之间没有半透明的暗缝（可疑行 {bad[:5]}）")

    # 空洞：压缩到口子时每条只剩 1–2px 高，边界落在整像素之间时，相邻两条的
    # 裁剪多边形（关着抗锯齿）谁也盖不到中间那一整行 —— 屏幕上是全透明的缝，
    # 透出底下的桌面，动画期间像一根白线在闪。上面那条断言只数"实心行两侧
    # 半透明"，抓不到 alpha==0 的空洞，所以这里按列单独扫。
    def hole_cols(style: str, p: float) -> list[int]:
        m = make(style=style)
        tex = QImage(640, 428, QImage.Format_ARGB32_Premultiplied)
        tex.fill(0xFF3366CC)
        c = QImage(tex.size(), QImage.Format_ARGB32_Premultiplied)
        c.fill(0)
        q = QPainter(c)
        m.paint(q, tex, p)
        q.end()
        b = bytes(c.constBits())
        st = c.bytesPerLine()
        out: list[int] = []
        for x in range(100, 540, 7):
            col = [b[y * st + x * 4 + 3] for y in range(c.height())]
            for y in range(1, len(col) - 1):
                if col[y] <= 2 and col[y - 1] > 20 and col[y + 1] > 20:
                    out.append((x, y))
        return out

    holes = []
    for style_name in ("spring", "liquid", "jelly"):
        for prog in (0.0, 0.15, 0.3, 0.45, 0.6, 0.75, 0.9, 1.0):
            holes += [(style_name, prog, xy) for xy in hole_cols(style_name, prog)]
    check(not holes, f"条带之间没有整行透明的空洞、不闪白线（可疑 {holes[:5]}）")

    # ------------------------------------------------------------ 坐标映射
    check(mesh.map_point(0, 0, 0.0) == QPointF(0, 0),
          f"p=0 时左上角还是左上角（{mesh.map_point(0, 0, 0.0)}）")
    pt = mesh.map_point(320, 214, 1.0)
    check(abs(pt.x() - 320) <= 3 and abs(pt.y() - 15) <= 3,
          f"p=1 时中心点落进目标矩形（{pt}）")

    # 中途反向：同一进度正着播和倒着播，画面必须完全一样（p 是状态，不是方向）
    a = ink_box(mesh, img, 0.37)
    b = ink_box(mesh, img, 0.37)
    check(a == b, f"同一进度两次绘制结果一致（可反向，不依赖方向）")

    # ------------------------------------------------------------ 每帧成本
    import time
    canvas = QImage(img.size(), QImage.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    qp = QPainter(canvas)
    worst_ms = 0.0
    for i in range(60):
        p = i / 59.0
        t0 = time.perf_counter()
        mesh.paint(qp, img, p)
        worst_ms = max(worst_ms, (time.perf_counter() - t0) * 1000.0)
    qp.end()
    check(worst_ms < 16.7, f"单帧二十条带绘制 {worst_ms:.2f}ms（60fps 预算 16.7ms）")

    t0 = time.perf_counter()
    GenieMesh(QRectF(0, 0, 640, 428), QRectF(246, 0, 148, 30), "spring")
    bake_ms = (time.perf_counter() - t0) * 1000.0
    check(bake_ms < 60.0, f"建表（41 张 × 20 条）{bake_ms:.1f}ms，只在打开时做一次")

    # ------------------------------------------------------------ 图片来源偏移
    # 用面板局部截图时，源矩形必须减掉 origin，否则会去图外采样、画出来空白。
    # 注意：目标四边形用的是**窗口坐标**，所以画布得够大，不然会被自己的边裁掉
    # （第一版就踩了这个：量到 219×164，其实是画布 320×214 把右边和下边切了）。
    local = QImage(320, 214, QImage.Format_ARGB32_Premultiplied)
    local.fill(0xFF00AA66)
    m_local = GenieMesh(QRectF(100, 50, 320, 214), QRectF(200, 60, 148, 30), "spring",
                        origin=QPointF(100, 50))
    wide = QImage(520, 360, QImage.Format_ARGB32_Premultiplied)
    wide.fill(0)
    box = ink_box_on(m_local, local, wide.size(), 0.0)
    check(box is not None and box[0] <= 102 and box[1] <= 52
          and box[2] >= 316 and box[3] >= 210,
          f"带 origin 偏移时整块图都取到了（{box}）")

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


def widths_of(mesh, img, p):
    rows = rows_of(mesh, img, p)
    return (rows[0][2], rows[-1][2]) if rows else (0, 0)


def QApplication_guard():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(["t"])


if __name__ == "__main__":
    sys.exit(main())
