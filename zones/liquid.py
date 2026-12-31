"""液态玻璃（Liquid Glass）材质：预烘焙折射位移场 + 单次像素搬运。

和原来 `compose_glass()` 的区别：

- 旧版 = 抓屏 → 高斯模糊 40px → 半透明色浆 → 看起来像"磨砂塑料板"
- 新版 = 抓屏 → **按物理折射把边缘像素弯折进来** → 只在边缘产生
  "厚度、弧面、色散、掠射反光"，中间几乎透明。

物理模型（来自 pyglass 的 GlassKernel，这里是 numpy 重写）：

面板是一块边缘被磨圆（bevel）的玻璃。面板中部是完全平的 —— 光线垂直
穿过，背景 1:1 透过来；只有靠边的一圈是弧面，法线从"朝上"逐渐倾斜到
接近水平。光线在弧面上按 Snell 折射，于是**面板外一圈的背景被压进边沿**，
形成 Apple 那种"边缘把周围景色吸进来"的观感；掠射角的 Fresnel 反射让边沿
发亮；R/G/B 用略微不同的折射率采样，于是边沿有一圈很细的色散彩边。

性能设计（这是本模块存在的理由）：

1. **位移场预烘焙**：所有和画面无关的量（SDF、法线、每通道采样坐标、
   Fresnel 权重、反射环境色）在 `GlassKernel.__init__` 里算一次。
2. **合成只做一次搬运**：`apply()` 里对每个像素就是一次双线性取样；
   中部平面区直接 memcpy，不参与折射计算（省掉 70% 的像素）。
3. 结果是一张 QImage，绘制时 `drawImage()` 一次 blit。
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import (QBrush, QColor, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen)

from .glass import squircle_path


# ------------------------------------------------------------------ 参数
@dataclass(frozen=True)
class LiquidStyle:
    """液态玻璃的全部数值旋钮。改风格只需要改这里。

    thickness / bevel / max_tan 控制"玻璃有多厚、边缘多陡"，
    ior / chroma 控制折射强度与彩边，blur 控制"通透"还是"磨砂"。
    """

    radius: float = 26.0
    bevel: float = 34.0        # 弧面带宽（CSS px）；35ms 时边缘折射的过渡更绵
    pad: float = 38.0          # 抓屏外扩（必须 >= 最大位移；软玻璃 32.5px 也够）
    thickness: float = 24.0    # 有效厚度 → 位移放大倍数
    ior: float = 1.52
    chroma: float = 0.012      # 每通道 IOR 偏移比例（彩边强度）
    max_tan: float = 1.55      # 边缘最大斜率（≈57°；再大就会把画面扯碎）
    slope_power: float = 1.8   # 斜率沿弧面的增长指数（越大越集中在最外圈）
    blur: float = 1.0          # 磨砂强度（σ，CSS px）：0=完全通透，1=轻微磨砂，3+=毛玻璃
    haze: float = 0.16         # 边缘雾化（越靠边越蒙）

    dark_tint: tuple = (14, 14, 16, 176)
    light_tint: tuple = (250, 250, 252, 172)
    top_highlight: float = 0.30
    # 高光只贴顶上一条窄光，不再往下铺半个面板。
    # 原来是 0.5：白色渐变一直铺到面板中线，深色壁纸上整块上半区被
    # 提亮 20 多级，看起来像"框里面比框外面白"。实测收到 0.10 后，
    # 上 1/3 与壁纸基本齐平（+23.8 → −2.9 级），顶边仍留一道光。
    highlight_height: float = 0.10
    # 0.20 时那圈白描边在纯灰底下比内侧亮 24 级，像给面板套了个白框；
    # 0.14 仍是深色玻璃的掠射高光（tests_liquid_look 的 rim>inner*1.02
    # 实测 1.073，还有余量），但边界柔和得多。
    border_light: float = 0.14
    border_dark: float = 0.16
    light_mode_border: float = 0.12

    # 反射环境：地平线色 / 天顶色 / 两盏灯
    env_horizon: tuple = (0.78, 0.80, 0.84)
    env_zenith: tuple = (0.30, 0.32, 0.38)
    warm_light: tuple = (1.00, 0.93, 0.82)
    cool_light: tuple = (0.62, 0.78, 1.00)


DEFAULT_STYLE = LiquidStyle()


# ------------------------------------------------------------------ 可调参数
# 对外暴露的旋钮（其余参数留在 JSON 里，不放进设置面板）。
TUNABLE_KEYS = ("thickness", "blur", "haze", "dark_alpha", "light_alpha",
                "bevel", "top_highlight", "radius")

# 三档预设。名字就是用户在托盘里看到的名字。数值都落在滑块的合法区间内。
PRESETS: dict[str, dict] = {
    "薄玻璃": {"thickness": 18.0, "blur": 0.0, "haze": 0.10,
               "dark_alpha": 160, "light_alpha": 150},
    "标准": {"thickness": 24.0, "blur": 1.0, "haze": 0.16,
             "dark_alpha": 176, "light_alpha": 172},
    "厚玻璃": {"thickness": 30.0, "blur": 1.6, "haze": 0.22,
               "dark_alpha": 192, "light_alpha": 186},
}


def pad_for(thickness: float) -> float:
    """按厚度推导抓屏外扩，而不是让用户自己调。

    弧面最大位移实测≈thickness（thickness=24 时 max_disp≈24.1px）；入场那层
    "厚玻璃"用的是 thickness×1.35。限幅是 `pad*0.92`，所以 pad 必须
    ≥ thickness*1.35/0.92 ≈ 1.47×thickness，否则边缘会采到抓屏范围之外，
    看起来像"糊了一块假像素"。系数取 1.47 再加 2px 余量：thickness=24 时
    正好是 38，与既有观感一致。
    """
    t = max(0.0, float(thickness))
    return float(int(math.ceil(t * 1.47)) + 2)


def style_from_config(data: dict | None) -> LiquidStyle:
    """把 config.json 里的 material 段解析成 LiquidStyle。

    任何缺项 / 非法值 / NaN 都回落到 DEFAULT_STYLE 的同名字段——这个函数会被
    手改 JSON 的用户直接触发，不能因为一个字符串就把整个程序带崩。
    """
    base = DEFAULT_STYLE
    d = data if isinstance(data, dict) else {}

    def num(key: str, lo: float, hi: float, default: float) -> float:
        try:
            v = float(d.get(key, default))
        except (TypeError, ValueError):
            return default
        if not math.isfinite(v):
            return default
        return max(lo, min(hi, v))

    thickness = num("thickness", 10.0, 40.0, base.thickness)
    return LiquidStyle(
        radius=num("radius", 16.0, 36.0, base.radius),
        bevel=num("bevel", 20.0, 50.0, base.bevel),
        pad=pad_for(thickness),
        thickness=thickness,
        blur=num("blur", 0.0, 3.0, base.blur),
        haze=num("haze", 0.0, 0.30, base.haze),
        dark_tint=(*base.dark_tint[:3], int(num("dark_alpha", 120, 210, base.dark_tint[3]))),
        light_tint=(*base.light_tint[:3], int(num("light_alpha", 120, 210, base.light_tint[3]))),
        top_highlight=num("top_highlight", 0.0, 0.60, base.top_highlight),
    )


def style_to_config(style: LiquidStyle) -> dict:
    """LiquidStyle -> config.json 的 material 段（只写可调项，不写推导项）。"""
    return {
        "thickness": round(style.thickness, 2),
        "blur": round(style.blur, 2),
        "haze": round(style.haze, 3),
        "dark_alpha": int(style.dark_tint[3]),
        "light_alpha": int(style.light_tint[3]),
        "bevel": round(style.bevel, 2),
        "top_highlight": round(style.top_highlight, 3),
        "radius": round(style.radius, 2),
    }


def replace(style: LiquidStyle, **kw) -> LiquidStyle:
    """复制一份风格并改若干字段（顺带按厚度重算 pad）。"""
    data = style_to_config(style)
    data.update(kw)
    return style_from_config(data)


# ------------------------------------------------------------------ 图像互转
def qimage_to_rgba(img: QImage) -> np.ndarray:
    """QImage -> (h, w, 4) uint8 的 RGBA 数组。

    必须走 `.tobytes()` 拷一份真实内存：PySide6 的 `constBits()` 返回的
    memoryview 生命周期跟着 QImage 走，直接 np.frombuffer 会在 QImage
    被回收后读到已释放内存（实测表现为 `Windows fatal exception:
    access violation`）。一次 700x390 的拷贝约 0.3ms，可接受。
    """
    img = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    raw = img.constBits().tobytes()
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, img.bytesPerLine() // 4, 4)[:, :w, :]
    return np.ascontiguousarray(arr)


def rgba_to_qimage(arr: np.ndarray) -> QImage:
    arr = np.ascontiguousarray(arr, dtype=np.uint8)
    h, w = arr.shape[:2]
    return QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()


# ------------------------------------------------------------------ 几何
def _rounded_rect_sdf(xs: np.ndarray, ys: np.ndarray, w: float, h: float,
                      r: float) -> np.ndarray:
    """圆角矩形有符号距离：内部为负，外部为正。"""
    cx, cy = w / 2.0, h / 2.0
    hx, hy = w / 2.0, h / 2.0
    qx = np.abs(xs - cx) - (hx - r)
    qy = np.abs(ys - cy) - (hy - r)
    outside = np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2)
    inside = np.minimum(np.maximum(qx, qy), 0.0)
    return outside + inside - r


def _sdf_normal(xs: np.ndarray, ys: np.ndarray, sdf: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """SDF 梯度 → 单位外法线（2D）。"""
    gy, gx = np.gradient(sdf)
    n = np.sqrt(gx * gx + gy * gy)
    n[n == 0] = 1.0
    return gx / n, gy / n


def _normalize3(x: np.ndarray, y: np.ndarray, z: np.ndarray):
    n = np.sqrt(x * x + y * y + z * z)
    n[n == 0] = 1.0
    return x / n, y / n, z / n


def _environment(rx: np.ndarray, ry: np.ndarray, rz: np.ndarray,
                 style: LiquidStyle) -> np.ndarray:
    """程序化反射环境：地平线渐变 + 一盏暖光 + 一盏冷光。返回 (N,3) in 0..1。"""
    up = np.clip(rz, -1.0, 1.0)
    t = np.clip(up * 0.5 + 0.5, 0.0, 1.0)[:, None]
    horizon = np.array(style.env_horizon, dtype=np.float32)
    zenith = np.array(style.env_zenith, dtype=np.float32)
    base = horizon * (1.0 - t) + zenith * t

    warm = np.array(style.warm_light, dtype=np.float32)
    cool = np.array(style.cool_light, dtype=np.float32)
    # 主光：右上方（玻璃边缘常见的一条高光带）
    l1 = np.array([0.35, -0.55, 0.76], dtype=np.float32)
    l1 /= np.linalg.norm(l1)
    # 补光：左下方，冷色
    l2 = np.array([-0.60, 0.45, 0.66], dtype=np.float32)
    l2 /= np.linalg.norm(l2)
    d1 = np.clip(rx * l1[0] + ry * l1[1] + rz * l1[2], 0.0, 1.0) ** 55
    d2 = np.clip(rx * l2[0] + ry * l2[1] + rz * l2[2], 0.0, 1.0) ** 22
    out = base + d1[:, None] * warm * 1.15 + d2[:, None] * cool * 0.55
    return np.clip(out, 0.0, 1.0)


# ------------------------------------------------------------------ 内核
class GlassKernel:
    """预烘焙的折射位移场。构造一次，之后 `apply()` 只做取样。"""

    def __init__(self, size: QSize, style: LiquidStyle = DEFAULT_STYLE,
                 dpr: float = 1.0) -> None:
        self.style = style
        self.dpr = dpr
        self.w = max(1, int(round(size.width() * dpr)))
        self.h = max(1, int(round(size.height() * dpr)))
        self.pad = max(2, int(round(style.pad * dpr)))
        self.bevel = max(2.0, style.bevel * dpr)
        radius = style.radius * dpr

        W, H, P = self.w, self.h, self.pad

        ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
        xs += 0.5
        ys += 0.5
        sdf = _rounded_rect_sdf(xs, ys, float(W), float(H), radius)

        # 覆盖率：内部 1、外部 0，边缘 1px 抗锯齿。
        # 直接存 uint8：整幅 W*H 的 float32 一张就是 1.4MB（692x524），
        # 四块面板加起来能省出十几 MB，而 8 位对"圆角边缘 1px"完全够用。
        self.alpha = (np.clip(0.5 - sdf, 0.0, 1.0) * 255.0).astype(np.uint8)

        nx2, ny2 = _sdf_normal(xs, ys, sdf)

        # 需要折射的只有弧面带；中部平面区直接拷贝
        band = sdf > -self.bevel
        self.band_mask = band
        # int32 够装下 1080p 的像素下标（最大 2 百万），比 int64 省一半。
        bi = np.nonzero(band.ravel())[0].astype(np.int32)
        self.band_idx = bi

        bx = xs.ravel()[bi]
        by = ys.ravel()[bi]
        bnx = nx2.ravel()[bi]
        bny = ny2.ravel()[bi]
        bd = sdf.ravel()[bi]

        u = np.clip((bd + self.bevel) / self.bevel, 0.0, 1.0).astype(np.float32)
        # 雾化权重要用的就是这条 u，先按带内像素存下来（band 只有 7.8 万个点，
        # 约 0.3MB）；否则得把整幅 W*H 的 sdf 常驻（1.4MB × 4 块面板）。
        self.band_u = u
        # 倒角剖面：u=0 在弧带内缘（与平面相切，斜率 0），u=1 在面板物理边缘
        # （竖直，斜率 ∞）。斜率 = u/sqrt(1-u²)，再乘一个幂指数把"陡"集中在
        # 最外圈——否则整条 30px 边带都在剧烈位移，看起来会像被抹糊了一圈。
        tp = np.clip(u, 0.0, 1.0) ** style.slope_power
        denom = np.sqrt(np.maximum(1e-4, 1.0 - tp * tp))
        slope = np.minimum(tp / denom, style.max_tan)

        z = np.ones_like(slope)
        # 注意符号：sdf 梯度指向**外侧**，弧面法线朝外倾斜，
        # 所以水平分量取 +slope*bnx（取负号会让折射"向内吸"，看不出来）。
        nx3, ny3, nz3 = _normalize3(slope * bnx, slope * bny, z)

        # 每通道折射（色散）：R 折得最少、B 最多
        self.samples: list[tuple[np.ndarray, np.ndarray]] = []
        self.fresnel = None
        self.env = None

        cos1 = np.clip(nz3, 1e-4, 1.0)
        fres = 0.04 + 0.96 * np.power(1.0 - cos1, 5.0)
        self.fresnel = fres.astype(np.float32)

        # 反射方向 R = 2(N·V)N - V，V = (0,0,1)
        rx = 2.0 * nz3 * nx3
        ry = 2.0 * nz3 * ny3
        rz = 2.0 * nz3 * nz3 - 1.0
        self.env = _environment(rx, ry, rz, style).astype(np.float32)

        thickness = style.thickness * dpr
        for c in range(3):
            spread = (c - 1) * style.chroma          # -1, 0, +1
            ior = style.ior * (1.0 + spread)
            eta = 1.0 / ior
            k = 1.0 - eta * eta * (1.0 - cos1 * cos1)
            cos2 = np.sqrt(np.maximum(0.0, k))
            coef = cos2 - eta * cos1
            tx = coef * nx3
            ty = coef * ny3
            tz = -eta + coef * nz3
            tz = np.where(np.abs(tz) < 1e-4, -1e-4, tz)
            ox = tx / np.abs(tz) * thickness
            oy = ty / np.abs(tz) * thickness
            # 限制最大位移，避免采到 padded 区域之外
            max_d = self.pad * 0.92
            mag = np.sqrt(ox * ox + oy * oy)
            scale = np.where(mag > max_d, max_d / np.maximum(mag, 1e-6), 1.0)
            # 采样坐标 = 本像素位置 + 位移，再平移进抓屏图（四周各多出 pad）
            ox = ox * scale + bx + P
            oy = oy * scale + by + P
            self.samples.append((ox.astype(np.float32), oy.astype(np.float32)))

        # 记录真实最大位移（供测试断言与 pad 合理性检查）
        dx = self.samples[1][0] - (bx + P)
        dy = self.samples[1][1] - (by + P)
        self._max_disp = float(np.sqrt(dx * dx + dy * dy).max())

        # 预计算采样表（1.1.10 性能）：每个通道把双线性取样所需的「一维平坦
        # 下标 + 四个权重」都烘出来，apply() 里只剩一次 gather + 乘加。
        # 权重和 Fresnel/env/haze 系数也提前合成成每带点一个乘加。
        Wp, Hp = W + 2 * P, H + 2 * P
        self._taps = []
        for ox, oy in self.samples:
            x0f = np.floor(ox).astype(np.int32)
            y0f = np.floor(oy).astype(np.int32)
            fx = (ox - x0f).astype(np.float32)
            fy = (oy - y0f).astype(np.float32)
            x0 = np.clip(x0f, 0, Wp - 2).astype(np.int32)
            y0 = np.clip(y0f, 0, Hp - 2).astype(np.int32)
            idx = (y0 * Wp + x0).astype(np.int32)
            omx, omy = 1.0 - fx, 1.0 - fy
            self._taps.append((
                idx,
                (omx * omy).astype(np.float32),
                (fx * omy).astype(np.float32),
                (omx * fy).astype(np.float32),
                (fx * fy).astype(np.float32),
            ))
        fres_col = self.fresnel[:, None].astype(np.float32)
        self._omf = (1.0 - fres_col).astype(np.float32)
        self._env_fres = (self.env * 255.0 * fres_col).astype(np.float32)
        a = (self.band_u ** 2 * style.haze).astype(np.float32)[:, None]
        self._haze_hk = (1.0 - 0.6 * a).astype(np.float32)
        self._haze_ha = (141.6 * a).astype(np.float32)

    # -------------------------------------------------------------- 应用
    def apply(self, bg: np.ndarray) -> np.ndarray:
        """bg 是 (H+2P, W+2P, 4) RGBA uint8/float；返回 (H, W, 4) RGBA uint8。"""
        P, W, H = self.pad, self.w, self.h
        expect = (H + 2 * P, W + 2 * P, 4)
        if bg.shape != expect:
            raise ValueError(f"backdrop shape {bg.shape} != {expect}")

        # 1. 中部平面：直接拷贝（1:1 透过，物理上正确）
        out = np.array(bg[P:P + H, P:P + W], dtype=np.uint8, copy=True)
        Wp = W + 2 * P

        # 2. 弧面带：预计算表 → 一维 gather + 4 项乘加（三通道）
        n = self.band_idx.size
        band = np.empty((n, 3), dtype=np.float32)
        for c, (idx, w00, w10, w01, w11) in enumerate(self._taps):
            ch = bg[:, :, c].ravel()
            acc = ch[idx].astype(np.float32)
            acc *= w00
            acc += ch[idx + 1] * w10
            acc += ch[idx + Wp] * w01
            acc += ch[idx + Wp + 1] * w11
            band[:, c] = acc

        # 3. Fresnel 反射 + 边缘雾化：权重烘焙时已合成，一步到位
        rgb = band * self._omf + self._env_fres
        if self.style.haze > 0:
            rgb = rgb * self._haze_hk + self._haze_ha
        rgb8 = np.clip(rgb, 0.0, 255.0).astype(np.uint8)

        flat = out.reshape(-1, 4)
        flat[self.band_idx, :3] = rgb8

        # 4. alpha：圆角外全透明（内核里已是 0-255 的 uint8）
        out[:, :, 3] = self.alpha
        return out


def _bilinear(channel: np.ndarray, cx: np.ndarray, cy: np.ndarray) -> np.ndarray:
    x0 = np.floor(cx).astype(np.int32)
    y0 = np.floor(cy).astype(np.int32)
    fx = (cx - x0).astype(np.float32)
    fy = (cy - y0).astype(np.float32)
    h, w = channel.shape
    x1 = np.clip(x0 + 1, 0, w - 1)
    y1 = np.clip(y0 + 1, 0, h - 1)
    x0 = np.clip(x0, 0, w - 1)
    y0 = np.clip(y0, 0, h - 1)
    p00 = channel[y0, x0].astype(np.float32)
    p10 = channel[y0, x1].astype(np.float32)
    p01 = channel[y1, x0].astype(np.float32)
    p11 = channel[y1, x1].astype(np.float32)
    top = p00 + (p10 - p00) * fx
    bot = p01 + (p11 - p01) * fx
    return top + (bot - top) * fy


# ------------------------------------------------------------------ 渲染
_KERNEL_CACHE: dict[tuple, GlassKernel] = {}
# 设置面板拖动预览在后台线程里烘玻璃（1.1.12），主线程 1Hz 刷新也会查/清
# 同一个内核缓存，所以这里用锁保护一下字典操作；内核本身构建放锁外（约 30ms），
# 免得后台预览一建内核就把主线程卡住。
_KERNEL_LOCK = threading.Lock()


def kernel_for(size: QSize, style: LiquidStyle, dpr: float) -> GlassKernel:
    key = (size.width(), size.height(), round(dpr, 3), style)
    with _KERNEL_LOCK:
        k = _KERNEL_CACHE.get(key)
    if k is not None:
        return k
    built = GlassKernel(size, style, dpr)
    with _KERNEL_LOCK:
        if len(_KERNEL_CACHE) > 8:
            _KERNEL_CACHE.clear()
        _KERNEL_CACHE[key] = built
    return built


def drop_kernel(size: QSize, style: LiquidStyle, dpr: float) -> None:
    """丢掉某个尺寸/风格的内核。

    入场用的"厚玻璃"内核只在显示动画那 0.3 秒里需要，动画结束后就该还回去：
    一块 692x392 的内核常驻约 3.9MB，四块面板各两份就是 16MB 级别的白占。
    """
    with _KERNEL_LOCK:
        _KERNEL_CACHE.pop((size.width(), size.height(), round(dpr, 3), style), None)


def render_liquid(backdrop: QImage, size: QSize, dark: bool,
                  style: LiquidStyle = DEFAULT_STYLE, dpr: float = 1.0) -> QImage:
    """把"面板背后的画面"变成一张液态玻璃图。一次调用 = 一次烘焙。

    backdrop 必须比面板大 `style.pad`（四周各一份），因为弧面会采样到面板外。
    """
    kernel = kernel_for(size, style, dpr)
    pad = kernel.pad

    # 注意：内核是按**设备像素**建的（round(size*dpr)），所以采样源也必须
    # 按设备像素算。原来写成 size.width() + pad*2 只在 dpr==1.0 时碰巧对，
    # 高 DPI 屏或"拖动时降分辨率预览"（dpr 乘 0.6）都会让形状对不上。
    pw = int(round(size.width() * dpr)) + pad * 2
    ph = int(round(size.height() * dpr)) + pad * 2
    bg = backdrop.scaled(pw, ph, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    arr = qimage_to_rgba(bg)

    if style.blur > 0.05:
        from PIL import Image, ImageFilter
        pil = Image.fromarray(arr[:, :, :3], "RGB")
        sigma = style.blur * dpr
        if sigma <= 2.0:
            # 小半径走全分辨率：一次 768x468 约 13ms，但"模糊一点点"必须是
            # 真的只有一点点。降采样路径会把 0.6 变成观感上的 ~1.5，
            # 用户要的"轻微磨砂"会一下子变成"毛玻璃"。
            pil = pil.filter(ImageFilter.GaussianBlur(sigma))
        else:
            # 大半径才降采样：模糊本身是低通，降到 1/3 再放大几乎无损，耗时降到 1/6
            k = max(2, int(round(sigma)))
            small = pil.resize((max(1, pw // k), max(1, ph // k)), Image.BILINEAR)
            small = small.filter(ImageFilter.GaussianBlur(sigma / k))
            pil = small.resize((pw, ph), Image.BILINEAR)
        arr = arr.copy()
        arr[:, :, :3] = np.asarray(pil, dtype=np.uint8)

    rgba = kernel.apply(arr)
    img = rgba_to_qimage(rgba)

    # 色调 + 顶部高光 + 描边（用 QPainter 画，避免 numpy 里再算一遍渐变）
    out = QImage(img.width(), img.height(), QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)

    rect = QRectF(0, 0, size.width(), size.height())
    path = squircle_path(rect, style.radius)

    # 1. 玻璃本体（唯一一次 blit）
    p.drawImage(0, 0, img)

    # 2. tint（在 clip 内叠）
    p.save()
    p.setClipPath(path)
    tint = style.dark_tint if dark else style.light_tint
    p.fillRect(rect, QColor(*tint))

    # 顶部高光：只画贴着顶边的那一条（高度 = highlight_height × 面板高）。
    # 曲线收得快（到 35% 处就只剩 45%），否则窄带里也能看出"上面白一截"。
    hi = QLinearGradient(0, 0, 0, size.height() * style.highlight_height)
    hi.setColorAt(0.0, QColor(255, 255, 255, int(255 * style.top_highlight)))
    hi.setColorAt(0.35, QColor(255, 255, 255, int(255 * style.top_highlight * 0.45)))
    hi.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(0, 0, size.width(), size.height() * style.highlight_height), QBrush(hi))
    p.restore()

    # 3. 描边
    if dark:
        # 深色玻璃：白色外描边已经是"高光"，不需要再补
        pen = QPen(QColor(255, 255, 255, int(255 * style.border_light)), 1.0)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
    else:
        # 浅色玻璃：白 tint 会把 Fresnel 的掠射反光压平（实测 rim 185.9 vs
        # inner 186.4，等于没有边）。所以额外画一圈**向内 1px 的白高光**，
        # 这才是 Apple 浅色玻璃"边缘有一道亮线"的来源；外侧仍保留一道
        # 中性暗线把玻璃和亮壁纸分开。
        rim = squircle_path(rect.adjusted(1.2, 1.2, -1.2, -1.2), max(4.0, style.radius - 1.2))
        p.setPen(QPen(QColor(255, 255, 255, int(255 * 0.55)), 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawPath(rim)
        p.setPen(QPen(QColor(60, 60, 66, int(255 * style.light_mode_border)), 1.0))
        p.drawPath(path)

    edge = QLinearGradient(0, size.height() * 0.45, 0, size.height())
    edge.setColorAt(0.0, QColor(0, 0, 0, 0))
    edge.setColorAt(1.0, QColor(0, 0, 0, int(255 * style.border_dark * 0.5)))
    p.setPen(QPen(QBrush(edge), 1.0))
    p.drawPath(path)

    p.end()
    out.setDevicePixelRatio(dpr)
    return out
