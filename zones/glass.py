"""材质渲染：连续圆角（squircle）+ 毛玻璃 + 内高光 + 投影。

设计基准来自 Apple 的材质语言：
- 连续曲率圆角，不是普通圆角（普通圆角在直线与圆弧接缝处有明显"折点"）
- 玻璃由「背后内容的模糊 + 色调层 + 顶部内高光 + 细描边」四层组成
- 阴影分两层：近距离接触阴影（定义边缘）+ 远距离环境阴影（定义悬浮高度）
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QBrush, QColor, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)
from PIL import Image, ImageFilter

# ------------------------------------------------------------------ 圆角
SQUIRCLE_N = 5.0          # 超椭圆指数：5 接近 Apple 的连续曲率
CORNER_STEPS = 22         # 每个角的采样点数


def squircle_path(rect: QRectF, radius: float, n: float = SQUIRCLE_N) -> QPainterPath:
    """构造连续曲率圆角矩形路径。

    每个角用超椭圆 |u|^n + |v|^n = 1 的四分之一段，直线段与圆弧段
    在切点处曲率为零，因此衔接处没有可见折点。
    """
    r = min(radius, rect.width() / 2, rect.height() / 2)
    x0, y0 = rect.left(), rect.top()
    x1, y1 = rect.right(), rect.bottom()
    path = QPainterPath()
    if r <= 0.01:
        path.addRect(rect)
        return path

    def corner(ax: float, ay: float, d1: tuple[float, float], d2: tuple[float, float]) -> list[QPointF]:
        """从 d1 方向的切点走到 d2 方向的切点，圆心在 (ax, ay)。"""
        pts = []
        for i in range(CORNER_STEPS + 1):
            t = (math.pi / 2) * i / CORNER_STEPS
            u = math.cos(t) ** (2.0 / n)     # 1 → 0
            v = math.sin(t) ** (2.0 / n)     # 0 → 1
            pts.append(QPointF(ax + r * (u * d1[0] + v * d2[0]),
                               ay + r * (u * d1[1] + v * d2[1])))
        return pts

    # 从顶部左切点开始，顺时针走一圈
    path.moveTo(x0 + r, y0)
    path.lineTo(x1 - r, y0)
    for p in corner(x1 - r, y0 + r, (0, -1), (1, 0)):       # 右上
        path.lineTo(p)
    path.lineTo(x1, y1 - r)
    for p in corner(x1 - r, y1 - r, (1, 0), (0, 1)):        # 右下
        path.lineTo(p)
    path.lineTo(x0 + r, y1)
    for p in corner(x0 + r, y1 - r, (0, 1), (-1, 0)):       # 左下
        path.lineTo(p)
    path.lineTo(x0, y0 + r)
    for p in corner(x0 + r, y0 + r, (-1, 0), (0, -1)):      # 左上
        path.lineTo(p)
    path.closeSubpath()
    return path


# ------------------------------------------------------------------ 工具
def _qimage_to_pil(img: QImage) -> Image.Image:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    buf = img.constBits().tobytes()
    return Image.frombytes("RGBA", (w, h), buf)


def _pil_to_qimage(im: Image.Image) -> QImage:
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    data = im.tobytes("raw", "RGBA")
    return QImage(data, im.width, im.height, im.width * 4, QImage.Format_RGBA8888).copy()


def mean_luminance(img: QImage) -> float:
    """0..1 的平均亮度，用于自动选择深/浅色材质。"""
    small = img.scaled(32, 32, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    small = small.convertToFormat(QImage.Format_RGB32)
    total, count = 0, 0
    for y in range(small.height()):
        for x in range(small.width()):
            c = small.pixelColor(x, y)
            total += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
            count += 1
    return (total / count / 255.0) if count else 0.5


def _blur_px(radius: float, dpr: float) -> float:
    return max(1.0, radius * dpr)


# ------------------------------------------------------------------ 玻璃
class GlassStyle:
    """一套材质的全部数值。改风格只需要改这里。"""

    radius = 28.0
    blur = 40.0
    saturation = 1.18
    brightness = 0.97

    dark_tint = (16, 16, 18, 150)      # rgba：白字要压得住，150 时对比度约 5.3:1
    light_tint = (250, 250, 252, 168)  # 浅色：暗字需要更实的底色，否则在亮壁纸上发灰

    top_highlight = 0.42               # 顶部内高光强度
    highlight_height = 0.55            # 高光覆盖的比例高度
    border_light = 0.16                # 描边（深色模式：白线定义边缘）
    border_dark = 0.20                 # 底部压暗
    light_mode_border = 0.14           # 浅色模式：白线在亮壁纸上会消失，改用暗线


def compose_glass(backdrop: QImage, size: QSize, dark: bool,
                  style: type[GlassStyle] = GlassStyle, dpr: float = 1.0,
                  blur_scale: float = 1.0, tint_scale: float = 1.0) -> QImage:
    """把背后画面烘焙成玻璃材质。

    backdrop 应当已经是对应屏幕区域的截图；返回带 alpha 的 QImage。
    只在面板出现时计算一次——桌面背后是静态的，不需要逐帧模糊。

    blur_scale / tint_scale > 1 时得到"更糊更厚"的版本，用于入场时
    从磨砂状态快速变清晰（材质聚焦，而不是简单淡入）。

    性能：40px 的高斯模糊在 1:1 尺寸下要 60~90ms。先降到 1/3 分辨率再模糊
    再放大——模糊本身就是低通滤波，降采样几乎不损失观感，耗时降到 1/6。
    """
    w, h = size.width(), size.height()
    pw, ph = max(1, int(round(w * dpr))), max(1, int(round(h * dpr)))
    k = max(1, int(round(dpr * 2)))       # 降采样倍率（Retina 下自动加大）

    base = backdrop.scaled(pw, ph, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    small = base.scaled(max(1, pw // k), max(1, ph // k),
                        Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    pil = _qimage_to_pil(small).convert("RGB")
    pil = pil.filter(ImageFilter.GaussianBlur(_blur_px(style.blur * blur_scale, dpr) / k))

    if abs(style.saturation - 1.0) > 0.01 or abs(style.brightness - 1.0) > 0.01:
        from PIL import ImageEnhance
        pil = ImageEnhance.Color(pil).enhance(style.saturation)
        pil = ImageEnhance.Brightness(pil).enhance(style.brightness)

    canvas = _pil_to_qimage(pil.convert("RGBA"))

    out = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.scale(dpr, dpr)

    rect = QRectF(0, 0, w, h)
    shape = squircle_path(rect, style.radius)
    p.setClipPath(shape)

    # 1. 模糊后的背景
    p.drawImage(QRectF(0, 0, w, h), canvas)

    # 2. 色调层
    tint = style.dark_tint if dark else style.light_tint
    if tint_scale > 1.0:
        tint = (tint[0], tint[1], tint[2], min(255, int(round(tint[3] * tint_scale))))
    p.fillRect(rect, QColor(*tint))

    # 3. 顶部内高光（光线打在材质上表面）
    hi = QLinearGradient(0, 0, 0, h * style.highlight_height)
    hi.setColorAt(0.0, QColor(255, 255, 255, int(255 * style.top_highlight)))
    hi.setColorAt(0.55, QColor(255, 255, 255, int(255 * style.top_highlight * 0.18)))
    hi.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(0, 0, w, h * style.highlight_height), QBrush(hi))

    p.setClipping(False)

    # 4. 描边：上亮下暗，模拟材质受光
    if dark:
        pen = QPen(QColor(255, 255, 255, int(255 * style.border_light)), 1.0)
    else:
        # 浅色玻璃放在亮壁纸上，白边等于没有边——换成中性暗边才立得住
        pen = QPen(QColor(60, 60, 66, int(255 * style.light_mode_border)), 1.0)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(shape)

    edge = QLinearGradient(0, h * 0.5, 0, h)
    edge.setColorAt(0.0, QColor(0, 0, 0, 0))
    edge.setColorAt(1.0, QColor(0, 0, 0, int(255 * style.border_dark * 0.5)))
    p.setPen(QPen(QBrush(edge), 1.0))
    p.drawPath(shape)

    p.end()
    out.setDevicePixelRatio(dpr)
    return out


def make_shadow(size: QSize, radius: float = GlassStyle.radius,
                dpr: float = 1.0, spread: int = 46) -> QImage:
    """预烘焙双层投影。返回比本体大 spread 像素的图，锚点为左上。"""
    pw = max(1, int(round((size.width() + spread * 2) * dpr)))
    ph = max(1, int(round((size.height() + spread * 2) * dpr)))

    # 用 PIL 画一个实心圆角矩形再模糊，得到高质量软阴影
    ss = 2  # 超采样
    mask = Image.new("L", (pw * ss, ph * ss), 0)
    from PIL import ImageDraw
    d = ImageDraw.Draw(mask)
    r = radius * dpr * ss
    x0, y0 = spread * dpr * ss, spread * dpr * ss
    x1, y1 = x0 + size.width() * dpr * ss, y0 + size.height() * dpr * ss
    d.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=255)
    mask = mask.resize((pw, ph), Image.LANCZOS)

    # 近阴影：小偏移、高不透明度；远阴影：大偏移、低不透明度
    near = mask.filter(ImageFilter.GaussianBlur(6 * dpr))
    far = mask.filter(ImageFilter.GaussianBlur(22 * dpr))
    far = far.transform(far.size, Image.AFFINE, (1, 0, 0, 0, 1, -10 * dpr), resample=Image.BILINEAR)

    out = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    out = Image.composite(Image.new("RGBA", (pw, ph), (0, 0, 0, 165)), out, near)
    far_layer = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    far_layer = Image.composite(Image.new("RGBA", (pw, ph), (0, 0, 0, 78)), far_layer, far)
    out = Image.alpha_composite(out, far_layer)

    img = _pil_to_qimage(out)
    img.setDevicePixelRatio(dpr)
    return img


def tint_for_backdrop(backdrop: QImage) -> bool:
    """根据背后亮度决定用深色还是浅色材质。返回 True 表示深色。"""
    return mean_luminance(backdrop) > 0.58
