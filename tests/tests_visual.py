"""视觉审计：不是"看图"，而是把"好不好看"拆成可测的数字。

检查四件事：
1. 文字对比度（标签压在玻璃上是否够清楚）
2. 标签是否被截断（多少条目名字放不下）
3. 内容边距是否均匀（Apple 的版面靠留白，不靠线）
4. 深/浅两种模式下，面板与壁纸的分离度（边界能不能立住）

输出可直接对照 PLAN.md 的规格。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from zones.config import Config
from zones.panel import ICON, ICON_LABEL_GAP, LABEL_H, PAD, TITLE_GAP, TITLE_H, ZoneWindow


def rel_lum(c: QColor) -> float:
    def ch(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = rel_lum(a), rel_lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def sample_mean(img, rect: QRectF) -> QColor:
    """取一块区域的平均色（用来估标签背后的实际底色）。"""
    r = rect.toRect().intersected(img.rect())
    if r.isEmpty():
        return QColor(0, 0, 0)
    sr, sg, sb, n = 0, 0, 0, 0
    for y in range(r.top(), r.bottom() + 1, max(1, r.height() // 8)):
        for x in range(r.left(), r.right() + 1, max(1, r.width() // 12)):
            c = img.pixelColor(x, y)
            sr += c.red(); sg += c.green(); sb += c.blue(); n += 1
    return QColor(sr // max(1, n), sg // max(1, n), sb // max(1, n))


def audit(zone_index: int, force_dark: bool | None) -> None:
    cfg = Config.load()
    if force_dark is not None:
        cfg.theme = "dark" if force_dark else "light"
    z = cfg.zones[zone_index]
    w = ZoneWindow(z, cfg)
    w.ensure_material()
    img = w._glass
    panel_w, panel_h = w._panel_rect.width(), w._panel_rect.height()

    # 1) 标签对比度：用玻璃在该单元格处的平均色作为底色
    fg = QColor(255, 255, 255, 234) if w.dark else QColor(18, 18, 20, 226)
    cell = QRectF(panel_w * 0.1, panel_h * 0.55, panel_w * 0.12, 18)
    bg = sample_mean(img, cell)
    cr = contrast(fg, bg)

    # 2) 标签截断比例
    fm = QFontMetrics(QFont("Microsoft YaHei UI", 8))
    cw = 76
    truncated = [e.name for e in w.entries if fm.horizontalAdvance(e.name) > cw - 6]

    # 3) 边距对称性（glass 图的实体范围 vs 面板尺寸）
    left = right = top = bottom = None
    for x in range(panel_w):
        if img.pixelColor(x, panel_h // 2).alpha() > 8:
            left = x
            break
    for x in range(panel_w - 1, -1, -1):
        if img.pixelColor(x, panel_h // 2).alpha() > 8:
            right = panel_w - 1 - x
            break
    for y in range(panel_h):
        if img.pixelColor(panel_w // 2, y).alpha() > 8:
            top = y
            break
    for y in range(panel_h - 1, -1, -1):
        if img.pixelColor(panel_w // 2, y).alpha() > 8:
            bottom = panel_h - 1 - y
            break

    print(f"--- {z.id} ({'dark' if w.dark else 'light'}) {panel_w}x{panel_h}, {len(w.entries)} 项")
    print(f"  标签前景 vs 玻璃底色 {fg.getRgb()[:3]} vs {bg.getRgb()[:3]} → 对比度 {cr:.2f}:1 "
          f"({'AA 正文达标' if cr >= 4.5 else 'AA 大字达标' if cr >= 3.0 else '偏低'})")
    print(f"  标签放不下（会省略）: {len(truncated)}/{len(w.entries)}"
          + (f"  例: {truncated[:3]}" if truncated else ""))
    print(f"  glass 覆盖率边距 左{left} 右{right} 上{top} 下{bottom}（应均为 0 或 1）")
    print(f"  内容左/上内边距 {PAD}/{PAD}，标题高 {TITLE_H}+{TITLE_GAP}，图标 {ICON}，标签 {LABEL_H}")


audit(0, None)
audit(0, True)
audit(1, False)
print("\n参考：macOS 系统界面正文对比度约 7:1（白字压深玻璃），标签 11px。")
