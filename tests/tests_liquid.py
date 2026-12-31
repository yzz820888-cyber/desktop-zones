"""液态玻璃的数值验收：折射是否真的发生、中心是否 1:1 透过、耗时多少。

模型不能看图，所以"像不像液态玻璃"必须拆成可断言的物理性质，而不是
"边缘比中心亮"这种依赖壁纸的猜测（亮壁纸上边缘反而会更暗）。

七条性质：

1. **中心 1:1**：平面区像素与背景**逐像素完全相等**（折射只发生在边带）。
2. **边带确实位移**：把 `thickness=0` 的平坦内核当参照，中心必须与它
   一模一样，边带必须显著不同。
3. **位移方向朝外**：右边缘采样点的 x 必须大于该像素自身的 x（把面板
   外面的景色吸进来），左边缘相反。取反符号会让边带"向内吸"，肉眼
   几乎看不出来，但这就是液态玻璃和普通模糊的分界。
4. **色散**：R 与 B 通道的采样偏移必须不同（≥1.5px），这是彩边的来源。
5. **边缘反光**：纯黑背景下，最外圈必须比中心亮（Fresnel 反射 + 雾化），
   这一条与壁纸无关，是物理必然。
6. **圆角/alpha**：角落 alpha=0、中心 alpha=255。
7. **性能**：内核烘焙一次、单帧 apply、完整渲染、缓存命中。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
import time
from pathlib import Path

import numpy as np
from dataclasses import replace
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from zones.liquid import (DEFAULT_STYLE, GlassKernel, qimage_to_rgba,
                          render_liquid, rgba_to_qimage)

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {name}" + (f"  {detail}" if detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def make_backdrop(w: int, h: int) -> QImage:
    """强横向结构的"假壁纸"：彩色竖条纹 + 一个亮斑。"""
    img = QImage(w, h, QImage.Format_RGB32)
    p = QPainter(img)
    for x in range(0, w, 24):
        v = 40 + (x * 7) % 180
        p.fillRect(x, 0, 12, h, QColor(v, int(v * 0.75) % 255, 200 - v // 2))
    p.end()
    arr = qimage_to_rgba(img).astype(np.float32)
    yy, xx = np.mgrid[0:h, 0:w]
    glow = np.exp(-(((xx - w * 0.72) ** 2 + (yy - h * 0.28) ** 2) / (2 * (h * 0.22) ** 2)))
    arr[:, :, :3] = np.clip(arr[:, :, :3] * (0.5 + 0.8 * glow[:, :, None]) + 30, 0, 255)
    return rgba_to_qimage(arr.astype(np.uint8))


def solid(w: int, h: int, rgb: tuple[int, int, int]) -> QImage:
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(*rgb))
    return img


def main() -> int:
    app = QApplication(sys.argv)
    style = DEFAULT_STYLE
    W, H = 692, 392
    size = QSize(W, H)
    pad = int(style.pad)
    PW, PH = W + pad * 2, H + pad * 2

    big = make_backdrop(PW, PH)
    big_arr = qimage_to_rgba(big).astype(np.float32)

    # ---------------- 性能
    t0 = time.perf_counter()
    kernel = GlassKernel(size, style, 1.0)
    t_kernel = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    out = kernel.apply(big_arr.copy())
    t_apply = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    img = render_liquid(big, size, dark=True, style=style, dpr=1.0)
    t_render = (time.perf_counter() - t0) * 1000

    print(f"\nkernel bake = {t_kernel:.1f} ms | apply = {t_apply:.1f} ms"
          f" | render = {t_render:.1f} ms", flush=True)
    print(f"band px = {kernel.band_idx.size} / {W * H}"
          f" ({kernel.band_idx.size / (W * H) * 100:.1f}% refracted)", flush=True)
    print(f"max displacement = {kernel._max_disp:.1f} px, pad = {kernel.pad}", flush=True)

    # ---------------- 1. 中心逐像素 1:1
    inner = 40
    center_ref = big_arr[pad + inner:pad + H - inner, pad + inner:pad + W - inner, :3]
    center_out = out[inner:H - inner, inner:W - inner, :3].astype(np.float32)
    dmax = float(np.abs(center_out - center_ref).max())
    check("中心平面区与背景逐像素完全一致（1:1 透过）", dmax == 0.0, f"maxdiff={dmax}")

    # ---------------- 2. 边带确实位移（对照平坦内核）
    flat_style = replace(style, thickness=0.0)
    flat = GlassKernel(size, flat_style, 1.0)
    out_flat = flat.apply(big_arr.copy())

    inner_diff = float(np.abs(out[inner:H - inner, inner:W - inner, :3].astype(np.int16)
                              - out_flat[inner:H - inner, inner:W - inner, :3].astype(np.int16)).mean())
    # 边带差异只在左右两条竖边上量（背景是竖条纹，横向位移才看得出来）
    side = slice(H // 3, H * 2 // 3)
    edge_diff = float(np.abs(out[side, :24, :3].astype(np.int16)
                             - out_flat[side, :24, :3].astype(np.int16)).mean())
    check("中心与平坦玻璃完全相同（折射没有溢出到平面区）", inner_diff < 0.01,
          f"inner_diff={inner_diff:.3f}")
    check("边带与平坦玻璃显著不同（折射真的发生了）", edge_diff > 6.0,
          f"edge_diff={edge_diff:.1f}")

    # ---------------- 3. 位移方向朝外
    row = H // 2
    xs = np.arange(W)
    right = kernel.band_mask[row] & (xs > W - 10)
    left = kernel.band_mask[row] & (xs < 10)
    ox = kernel.samples[0][0]
    # band 索引是扁平索引，逐点查表；像素中心在 x+0.5，位移要减掉它
    def offset_at(y: int, x: int, arr: np.ndarray) -> float:
        flat_i = y * W + x
        j = np.searchsorted(kernel.band_idx, flat_i)
        assert kernel.band_idx[j] == flat_i
        return float(arr[j]) - pad - (x + 0.5)

    right_off = [offset_at(row, int(x), ox) for x in xs[right]]
    left_off = [offset_at(row, int(x), ox) for x in xs[left]]
    check("右边缘的采样点落在面板外（把外面的景色吸进来）",
          len(right_off) > 0 and min(right_off) > 0.5,
          f"right_offsets={np.round(right_off, 1)}")
    check("左边缘的采样点落在面板外（方向相反）",
          len(left_off) > 0 and max(left_off) < -0.5,
          f"left_offsets={np.round(left_off, 1)}")

    # ---------------- 4. 色散
    oxr, _ = kernel.samples[0]
    oxb, _ = kernel.samples[2]
    disp = np.abs(oxr - oxb)
    check("R / B 通道采样位置不同（色散彩边的来源）", float(disp.max()) > 1.5,
          f"max_chroma={float(disp.max()):.2f}px mean={float(disp.mean()):.2f}px")

    # ---------------- 5. 纯黑背景下的边缘反光
    black_arr = qimage_to_rgba(solid(PW, PH, (0, 0, 0))).astype(np.float32)
    blk = kernel.apply(black_arr)[:, :, :3].astype(np.float32).mean(axis=2)
    rim = float(blk[2:H - 2, 2:6].mean())
    mid = float(blk[inner:H - inner, W // 2 - 3:W // 2 + 3].mean())
    check("纯黑背景上最外圈被照亮（Fresnel 反射 + 边缘雾化）", rim > mid + 4.0,
          f"rim={rim:.1f} mid={mid:.1f}")

    # ---------------- 6. 圆角 / alpha
    rgba = qimage_to_rgba(img)
    alpha = rgba[:, :, 3]
    check("四角透明",
          int(alpha[0, 0]) == 0 and int(alpha[0, W - 1]) == 0
          and int(alpha[H - 1, 0]) == 0 and int(alpha[H - 1, W - 1]) == 0,
          f"corners={alpha[0,0]},{alpha[0,W-1]},{alpha[H-1,0]},{alpha[H-1,W-1]}")
    check("面板中心不透明", int(alpha[H // 2, W // 2]) == 255,
          f"center_alpha={alpha[H//2, W//2]}")

    # 中心仍然看得出背景结构（tint 之后不是一块死板）
    res = rgba[:, :, :3].astype(np.float32)
    g_patch = res[inner:H - inner, W // 2 - 80:W // 2 + 80, 0]
    b_patch = big_arr[pad + inner:pad + H - inner, pad + W // 2 - 80:pad + W // 2 + 80, 0]
    std_ratio = float(g_patch.std() / max(b_patch.std(), 1e-6))
    corr = float(np.corrcoef(g_patch.ravel(), b_patch.ravel())[0, 1])
    # 判据改成"相关系数 + 幅度下限"：
    # 以前只看 std_ratio > 0.30，但那个数会被顶部的白色渐变**抬高**——
    # 高光本身在取样带里制造了一条亮度斜坡，std 变大，看起来"结构更清楚"，
    # 其实是错觉。实测旧参数 std_ratio=0.364 但相关系数只有 0.788；
    # 把高光收窄成贴顶一条后 std_ratio=0.290、相关系数 0.978（结构反而更真）。
    # 纯 tint 的理论透射率是 (255-176)/255 = 0.310，实测斜率 0.283，够接近。
    check("tint 之后中心仍保留背景的明暗结构（不是一块死板）",
          corr > 0.95 and std_ratio > 0.25,
          f"corr={corr:.3f} std_ratio={std_ratio:.2f}")

    # ---------------- 7. 缓存
    # 判据改成"同一个内核对象"，而不是"总渲染时间 < 首次的 75%"：
    # 一次 render 里还有模糊、逐像素 apply、tint、描边，内核烘焙只占一部分，
    # 拿总时间做比值会随机器负载漂（曾出现 89.9 / 67.8 刚好卡在 0.75 边缘的假失败）。
    from zones.liquid import kernel_for
    k1 = kernel_for(size, style, 1.0)
    k2 = kernel_for(size, style, 1.0)
    check("同尺寸第二次取内核命中缓存（同一对象）", k1 is k2)

    t0 = time.perf_counter()
    for _ in range(3):
        render_liquid(big, size, dark=True, style=style, dpr=1.0)
    t_cached = (time.perf_counter() - t0) * 1000 / 3
    check("命中缓存后单次渲染快于首次（含模糊与合成）", t_cached < t_render,
          f"first={t_render:.1f}ms cached_avg={t_cached:.1f}ms")

    out_dir = Path(__file__).resolve().parent.parent / "runtime"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / "liquid_panel.png"
    img.save(str(out_path))
    print(f"\nsaved {out_path} ({img.width()}x{img.height()})", flush=True)
    print("RESULT:", "ALL PASS" if not FAILS else f"FAILED {len(FAILS)} -> {FAILS}", flush=True)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
