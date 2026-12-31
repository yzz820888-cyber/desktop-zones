"""凝珠档"出现时一帧错误背景"的回归测试。

bug 的形状：厚玻璃（`_glass_soft`）是上一块背景烘出来的。面板可见期间背景变了，
1Hz 刷新只重烘清晰版、把厚玻璃留着；下一次展开时 `focus` 还在 0 附近，前两帧
**整块画的就是那张旧厚玻璃**（t=0.37 时 opacity 已经到 0.96），于是"一帧错误的
背景一闪而过"，随后被清晰版盖回去。

修法：清晰版一换背景，厚玻璃立刻作废；缺了就这一次不做交叉淡入，直接画清晰版。
这里用红/蓝两块纯色假背景把这条路径钉住，量的是烘出来的图本身 —— 比量窗口截图
稳，不受 grab 时机与 DWM 合成影响。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
import time

import numpy as np
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from zones.config import Config, ZoneConfig
from zones.panel import ZoneWindow

FAILS: list[str] = []
RED = (220, 40, 40)
BLUE = (30, 60, 220)


def check(cond: bool, name: str) -> None:
    print(("[PASS] " if cond else "[FAIL] ") + name)
    if not cond:
        FAILS.append(name)


def solid(rgb) -> QImage:
    img = QImage(400, 300, QImage.Format_RGB32)
    img.fill(QColor(*rgb))
    return img


def image_rgb(img: QImage | None) -> tuple[float, float, float] | None:
    """图的中段平均色（避开四周描边与透明边）。"""
    if img is None or img.isNull():
        return None
    rgba = img.convertToFormat(QImage.Format_RGBA8888)
    raw = np.frombuffer(rgba.constBits(), dtype=np.uint8).reshape(rgba.height(), rgba.width(), 4)
    h, w = raw.shape[:2]
    crop = raw[h // 4:h - h // 4, w // 4:w - w // 4].astype(np.float32)
    alpha = crop[:, :, 3:4] / 255.0
    total = max(float(alpha.sum()), 1e-6)
    return tuple(round(float((crop[:, :, :3] * alpha)[:, :, i].sum() / total), 1)
                 for i in range(3))


def is_blue(rgb) -> bool:
    # 玻璃会压暗、加 tint，但蓝底出来的图 B 通道一定压过 R；红底反过来。
    return rgb[2] > rgb[0] + 6.0


def centre_alpha(w: ZoneWindow) -> int:
    """面板正中那个像素的 alpha（用来判断"这一帧画没画东西"）。"""
    img = w.grab()
    if img.isNull():
        return -1
    rgba = img.toImage().convertToFormat(QImage.Format_RGBA8888)
    raw = np.frombuffer(rgba.constBits(), dtype=np.uint8).reshape(rgba.height(), rgba.width(), 4)
    p = w._panel_rect
    return int(raw[p.y() + p.height() // 2, p.x() + p.width() // 2, 3])


def main() -> int:
    QApplication.instance() or QApplication(["t"])

    zc = ZoneConfig(id="t", title="测试", source="desktop", kind="apps",
                    anchor="top-left", columns=4, margin=12)
    cfg = Config.defaults()
    cfg.zones = [zc]
    cfg.animation = "liquid"

    w = ZoneWindow(zc, cfg)
    w.reload_entries()
    w._compute_geometry()

    red, blue = solid(RED), solid(BLUE)

    # ------------------------------------------------------------ 1 根因
    w.prepare_material(red, soft=True, force=True)
    soft_rgb = image_rgb(w._glass_soft)
    check(soft_rgb is not None and soft_rgb[0] > soft_rgb[2] + 6.0,
          f"红背景烘出来的厚玻璃，量出来确实是红的：RGB={soft_rgb}")

    # 1Hz 刷新：背景换成蓝的，只重烘清晰版
    w.prepare_material(blue, soft=False, force=True)
    check(w._glass_soft is None, "清晰版换背景后，上一块背景的厚玻璃立刻作废（不再闪旧桌面）")
    glass_rgb = image_rgb(w._glass)
    check(glass_rgb is not None and is_blue(glass_rgb),
          f"刷新后的清晰版是新的蓝背景：RGB={glass_rgb}")

    # ------------------------------------------------------------ 2 过期重烘
    # 最常见的那条路径：隔一会儿再展开 → ensure_material 判定过期 → 重烘。
    # 重烘必须把厚玻璃一起换掉，否则前 70ms 画的还是旧桌面。
    w._material_at = 0.0                          # 早就过期了
    w._backdrop_image = lambda: blue              # 别去截真实桌面
    w.ensure_material(fresh_ms=1200)
    soft_rgb = image_rgb(w._glass_soft)
    check(soft_rgb is not None and is_blue(soft_rgb),
          f"过期重烘时连厚玻璃一起换了：RGB={soft_rgb}")
    glass_rgb = image_rgb(w._glass)
    check(glass_rgb is not None and is_blue(glass_rgb),
          f"过期重烘的清晰版也是新背景：RGB={glass_rgb}")

    # ------------------------------------------------------------ 2b 入场不卡
    w._material_at = time.perf_counter()          # 落在 1.2s 新鲜期内
    t0 = time.perf_counter()
    w.show_zone()
    cost = (time.perf_counter() - t0) * 1000
    check(cost < 60, f"show_zone 不会在「该出现」的那一帧上补烘（{cost:.1f} ms）")

    # ------------------------------------------------------------ 3 兜底
    # 没有厚玻璃时必须直接画清晰版，不能按 focus=0 画一帧全透明。
    w.spring.value = 0.10                         # 还在"糊→清"的区间里
    w.spring.velocity = 0.0
    w.spring.target = 1.0
    without_soft = centre_alpha(w)
    w._glass_soft = None
    same = centre_alpha(w)
    check(without_soft > 0 and same == without_soft,
          f"厚玻璃缺失时画的仍是清晰玻璃，不是一帧透明（{without_soft} vs {same}）")
    w.hide_zone(instant=True)

    # ------------------------------------------------------------ 4 不回归
    w.prepare_material(blue, soft=True, force=True)
    check(w._glass_soft is not None, "正常路径（force 重烘）仍然会同时长出厚玻璃")
    soft_rgb = image_rgb(w._glass_soft)
    check(soft_rgb is not None and is_blue(soft_rgb),
          f"厚玻璃用的是当前这块背景：RGB={soft_rgb}")
    w._glass_soft = None
    w.prepare_material(blue, soft=True, force=False)
    check(w._glass_soft is not None, "只补厚玻璃、不动清晰版时，厚玻璃会被补回来")

    # 同一块背景反复展开：厚玻璃一直在，不该每次都被扔掉
    w.hide_zone(instant=True)
    w.prepare_material(blue, soft=True, force=False)
    kept = w._glass_soft
    w._material_at = time.perf_counter()
    w.show_zone()
    check(w._glass_soft is kept, "背景没变时，展开不会白扔厚玻璃（交叉淡入仍然在）")
    w.hide_zone(instant=True)

    # ------------------------------------------------------------ 5 收起回收厚玻璃
    # 1.1.8 内存回收：面板真正收起来就把厚玻璃还回去（~2MB/区），清晰版留着。
    w.prepare_material(blue, soft=True, force=True)
    w.show_zone()
    kept_glass = w._glass
    w.hide_zone(instant=True)
    check(w._glass_soft is None, "instant 收起后厚玻璃被放掉（省 ~2MB/区）")
    check(w._glass is kept_glass,
          "收起只丢厚玻璃，清晰版留着（背景新鲜时下次展开不用整块重烘）")

    # 普通弹簧收起（_tick 收尾）也走同一条路
    w.prepare_material(blue, soft=True, force=True)
    check(w._glass_soft is not None, "展开前厚玻璃在位")
    w.show_zone()
    w.hide_zone(instant=False)
    for _ in range(200):
        w._tick(0.016)
        if not w.isVisible():
            break
    check(not w.isVisible(), "弹簧收起能走完")
    check(w._glass_soft is None, "弹簧收起（_tick 收尾）同样放掉厚玻璃")

    w.deleteLater()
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
