"""量化"液态玻璃"的关键视觉特征，全部用数字说话（模型看不到图）。

用户要的是"苹果液态玻璃"，不是"更透的毛玻璃"。两者的差别可以用三个量区分：

1. 边缘透镜效应：背景条纹经过玻璃边缘时会被压扁/弯折 —— 条纹周期在边带
   内明显小于面板外（普通模糊只会让条纹变淡，周期不变）。
2. 边缘高光：掠射角处 Fresnel 反射让最外圈比紧邻的内侧亮（这是"玻璃有厚度"
   的直接证据）。
3. 色散：R/B 两个通道的位移量略有差别，边带内 R 与 B 的相关性低于中心。

外加一条"不该有的"：面板中心必须和背景逐像素一致（玻璃中段是平的，不该
有任何模糊或位移），否则就是又退回毛玻璃了。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication

from zones.liquid import DEFAULT_STYLE, GlassKernel, render_liquid  # noqa: F401

W, H = 692, 392
PAD = int(DEFAULT_STYLE.pad)
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}  {detail}", flush=True)
    if not cond:
        FAILS.append(name)


def stripes(w: int, h: int, period: int = 24) -> QImage:
    img = QImage(w, h, QImage.Format_RGB32)
    p = QPainter(img)
    p.fillRect(0, 0, w, h, QColor(30, 34, 42))
    p.setPen(QPen(QColor(240, 240, 245), 6))
    for x in range(0, w, period):
        p.drawLine(x, 0, x, h)
    p.end()
    return img


def to_arr(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGB32)
    buf = bytes(img.constBits())
    a = np.frombuffer(buf, np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)
    return a[:, : img.width(), :3].astype(np.float32)


def period_in(arr: np.ndarray, x0: int, x1: int, y0: int, y1: int) -> float:
    """用自相关估条纹周期（像素）。"""
    strip = arr[y0:y1, x0:x1].mean(axis=(0, 2))
    strip = strip - strip.mean()
    if strip.std() < 1e-6:
        return 0.0
    ac = np.correlate(strip, strip, mode="full")[len(strip) - 1:]
    ac /= ac[0]
    # 找第一个谷之后的峰
    i = 1
    while i < len(ac) - 1 and ac[i] > ac[i + 1]:
        i += 1
    j = int(np.argmax(ac[i:])) + i
    return float(j)


def main() -> int:
    app = QApplication(sys.argv)
    pw, ph = W + 2 * PAD, H + 2 * PAD
    bd = stripes(pw, ph)

    for dark in (True, False):
        tag = "dark" if dark else "light"
        out = to_arr(render_liquid(bd, QSize(W, H), dark, DEFAULT_STYLE, 1.0))
        bg = to_arr(bd)

        # 面板在输出图里的位置（render_liquid 输出的是面板大小）
        # 边带宽度 = bevel
        bev = int(DEFAULT_STYLE.bevel)

        # 1) 中心必须保持背景的清晰结构：tint 会整体压暗，但结构不能被糊掉。
        #    所以看相关系数与梯度强度比，而不是绝对像素相等。
        #    注意梯度的绝对值会按 tint 的余量等比缩（alpha≈0.6 → 只剩 0.4），
        #    这是叠了一层色片的正常物理结果，不是模糊；模糊的特征是相关性垮掉。
        centre_out = out[120:272, 120:572].mean(axis=2)
        centre_bg = bg[PAD + 120:PAD + 272, PAD + 120:PAD + 572].mean(axis=2)
        corr = float(np.corrcoef(centre_out.ravel(), centre_bg.ravel())[0, 1])
        g_out = float(np.abs(np.diff(centre_out, axis=1)).mean())
        g_bg = float(np.abs(np.diff(centre_bg, axis=1)).mean())
        # 阈值 0.90：用户明确要"模糊一点点"（σ=1.0），中心相关系数实测 0.95；
        # 旧毛玻璃同口径是 0.00（结构完全糊平）。只要还 >0.90 就仍是"透"的，
        # 不能按 blur=0 时代的 0.99 卡——那是"完全没磨砂"的另一端。
        check(f"[{tag}] 中心保清晰（不是被糊掉的毛玻璃）",
              corr > 0.90 and g_out > g_bg * 0.25,
              f"corr={corr:.4f} grad={g_out:.2f} vs bg={g_bg:.2f}")

        # 2) 条纹周期：面板外 vs 边带内
        #    面板外的取样带固定在面板左外侧（不能写 PAD-40，PAD 一旦 ≥40 就变成
        #    `bg[-160:0]` 这种空切片——负起点配 0 终点永远是空的）。
        #    边带窗口从 x=2 起：最外 1–2 列是**画上去的描边**（1px 白线），
        #    它是一条贴着边缘的亮线，会和自相关抢峰，把周期估成 27（假数据）。
        #    折射发生在 bevel 带内部，跳过描边才是量透镜效应。
        x0 = max(0, PAD - 200)
        p_out = period_in(bg, x0, PAD - 2, 100, 300)
        p_band = period_in(out, 2, bev, 100, 300)
        check(f"[{tag}] 边带内条纹周期被压缩（透镜效应的直接证据）",
              p_band < p_out * 0.9, f"band={p_band:.0f}px < outer={p_out:.0f}px")

        # 3) 边缘高光：最外 2px 比内侧 6..12px 亮
        rim = out[100:300, 0:2].mean()
        inner = out[100:300, 6:12].mean()
        check(f"[{tag}] 最外圈比内侧亮（Fresnel 掠射反射）",
              rim > inner * 1.02, f"rim={rim:.1f} inner={inner:.1f}")

        # 4) 色散：边带内 R/B 相关性低于中心
        band = out[100:300, 0:bev]
        corr_band = float(np.corrcoef(band[:, :, 0].ravel(), band[:, :, 2].ravel())[0, 1])
        centre = out[150:250, 200:500]
        corr_centre = float(np.corrcoef(centre[:, :, 0].ravel(), centre[:, :, 2].ravel())[0, 1])
        check(f"[{tag}] 边带 R/B 相关性低于中心（色散）",
              corr_band < corr_centre - 0.02,
              f"band={corr_band:.4f} centre={corr_centre:.4f}")

    print("RESULT:", "ALL PASS" if not FAILS else f"FAILED {len(FAILS)} -> {FAILS}", flush=True)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
