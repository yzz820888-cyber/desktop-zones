"""macOS 神灯（genie）：把画好的面板拍成静态图，沿一条轴切条，逐条压进目标矩形。

算法照 [ImGenie](https://github.com/aiekick/ImGenie) 的 Genie 过渡来：`cellsV=20`、
`cellsH=1`、**Compress 模式**——每条带把自己的纹理压进它那一格四边形里（不是让
纹理从格里滑过去），所以越靠近目标越窄，字和图一起被挤扁，这才是"倒进去"的观感。

为什么单独一个模块：

- **变换表按进度预烘焙**：41 张表 × 20 条，播放时只查表，一帧不算一次三角函数；
- **逐条贴图最容易踩的是"接缝"**：相邻两条必须严格共用同一对边界坐标，而且这
  一遍**不能开抗锯齿**——开了之后两边各画一半 alpha，接缝会显成一条暗线（实测
  210 → 157，一眼能看出横纹）；
- 但只"共用边界"还不够：压缩到目标口子时每条只剩 1–2px 高，边界落在整像素之间
  时，两边各自的裁剪多边形（关着抗锯齿）谁也盖不到中间那一整行，屏幕上就是一条
  **全透明的缝**（alpha=0），透出底下的桌面/壁纸，看着像一根白线在闪。所以每条
  的四边形上下各外扩 `GENIE_OVERLAP` 像素，用 `CompositionMode_Source` 画（重叠
  部分直接覆盖，不会把半透明的投影叠黑）；
- 形变是纯几何，跟 Qt 控件无关，可以脱离窗口单测（见 `tests_genie.py`）。

用法：`mesh = GenieMesh(图的大小, 目标矩形, style)`；播放时 `mesh.paint(painter,
image, p)`，`p` 从 0（完全展开）到 1（完全收进目标）。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPolygonF, QTransform

# 动画总时长（秒）。基准值，三档在 GENIE_STYLE 里各有自己的时长；0.4s 用户
# 反馈"有点慢"，整体压快约两成后这常量只作兜底默认。
GENIE_MS = 0.32
# 纵向切多少条（ImGenie 的 cellsV）。横向不切（cellsH=1）：漏斗的两条边是
# 逐条宽度不同拼出来的，横向再切只会多算，看不出差别。
GENIE_CELLS = 20
# 预烘焙多少张进度表。41 张 = 每 2.5% 一张，最窄那条带一跳也不到 0.5px。
GENIE_TABLE_STEPS = 41
# 每条带的目标四边形上下各外扩这么多像素（横向不动）。
#
# 为什么非要外扩：收进 148×30 的目标后每条只剩 1.5px 高，边界落在整像素之间，
# 而这一遍是**关着抗锯齿**画的（关掉才没有叠黑的横纹，见上），两边的裁剪多边形
# 谁都盖不到中间那一整行 —— 屏幕上就是一条 alpha=0、透出桌面的缝，看着像一根
# 白线在闪。外扩后相邻两条有重叠，缝被盖住。0.15 就已经补干净（dpr 1.0–2.0 实测
# 41 档进度下空行全为 0），这里给 0.25 留一倍余量：再多就会把落定尺寸撑到 31px。
GENIE_OVERLAP = 0.25

# 三档动画各自的"神灯"参数：(bend, 时长, 波纹幅度)
# - bend 是"自由端比锚点端晚落多少"：0 就是整体等比缩小（那是缩放，不是神灯），
#   越大漏斗越尖、越像被吸进去；
# - 波纹只给漾开：两条边在往下淌的时候带一点起伏，落下时收平。
# 时长是用户实测反馈"0.4s 有点慢"后整体压快 ~20%：0.40/0.36/0.46 → 0.32/0.29/0.37。
GENIE_STYLE = {
    "spring": (1.60, 0.32, 0.000),
    "liquid": (1.15, 0.29, 0.000),
    "jelly": (2.00, 0.37, 0.055),
}


def smoothstep(t: float) -> float:
    """0→1 的 S 形：两端速度都是 0，所以起手和落定都不会"一顿"。"""
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def smoothstep_inv(y: float) -> float:
    """`smoothstep` 的反函数。

    中途反向要用：收起播到一半改成展开（或者反过来）时，把"时间进度"翻到
    对称的那一点（`k → 1-k`）就能让画面位置**连续**地拐弯，不会跳一下。
    三次方程 `3k²-2k³ = y` 有闭式解，不用迭代。
    """
    y = max(0.0, min(1.0, y))
    return 0.5 - math.sin(math.asin(max(-1.0, min(1.0, 1.0 - 2.0 * y))) / 3.0)


class GenieMesh:
    """一块矩形 `rect`（在静态图坐标里）压缩进 `target`（在窗口坐标里）的网格。

    `rect` 和 `target` 用同一个坐标系即可（这里都在窗口坐标里，静态图就是整窗
    快照）。默认锚点是 `rect` 的上边——搜索浮窗从屏幕顶上被"倒"出来。

    分区面板贴在屏幕四角，用 `axis`/`flip` 改朝向：`axis="x"` 表示沿水平方向
    切条（左右贴边的面板，口子在左/右），`flip=True` 表示被吸住的是右边/下边。
    不管哪种朝向，`u=0` 永远是被吸住那条边上的位置，`u=1` 是自由端。
    """

    def __init__(self, rect: QRectF, target: QRectF, style: str = "spring",
                 cells: int = GENIE_CELLS, steps: int = GENIE_TABLE_STEPS,
                 origin: QPointF | None = None, axis: str = "y",
                 flip: bool = False) -> None:
        self.rect = QRectF(rect)
        self.target = QRectF(target)
        self.style = style if style in GENIE_STYLE else "spring"
        self.steps = max(2, int(steps))
        self.axis = "x" if str(axis).lower().startswith("x") else "y"
        self.flip = bool(flip)
        bend, self.duration, self.ripple = GENIE_STYLE[self.style]
        self.bend = bend
        # 沿轴向的长度（切条方向）、横截面宽度（每一格有多宽）
        self._len = max(1.0, self.rect.width() if self.axis == "x" else self.rect.height())
        self._full = max(1.0, self.rect.height() if self.axis == "x" else self.rect.width())
        self._cross_c = (self.rect.center().y() if self.axis == "x"
                         else self.rect.center().x())
        self._tcross = (self.target.height() if self.axis == "x"
                        else self.target.width())
        self._tcross_c = (self.target.center().y() if self.axis == "x"
                          else self.target.center().x())
        self._tlen = max(0.0, self.target.width() if self.axis == "x"
                         else self.target.height())
        # 被吸住那条边在窗口坐标里的位置，以及它朝自由端走的方向（±1）。
        self._dir = -1.0 if self.flip else 1.0
        if self.axis == "x":
            self._a0 = float(self.rect.right() if self.flip else self.rect.left())
            self._t0 = float(self.target.right() if self.flip else self.target.left())
        else:
            self._a0 = float(self.rect.bottom() if self.flip else self.rect.top())
            self._t0 = float(self.target.bottom() if self.flip else self.target.top())
        # 图片来源：图的 (0,0) 落在 rect 的哪个位置（窗口坐标）。整窗快照时是 (0,0)，
        # 只截了面板那一块时就是面板的左上角——贴图时源矩形要减掉这个偏移。
        self._ox = 0.0 if origin is None else float(origin.x())
        self._oy = 0.0 if origin is None else float(origin.y())
        # 目标很矮时不能硬切 20 条：36px 分成 20 条每条 1.8px，末尾几帧四舍五入
        # 到零宽会把整条丢掉（实测 band0/1/18/19 直接不画，收尾小一圈）。
        # 每条至少给它一个设备像素。
        self.cells = max(2, min(int(cells), max(2, int(round(self._tlen)))))
        # 预烘焙：这一步只在建立网格时做一次（实测 41 张表约 3ms）。
        self._tables: list[tuple[tuple[QPolygonF, QPolygonF, QTransform | None], ...]] = [
            self._bake(i / (self.steps - 1)) for i in range(self.steps)
        ]

    # ------------------------------------------------------------------ 几何
    def _collapse(self, u: float, p: float) -> float:
        """这一行被"吸进去"的比例：0 还在原位，1 完全贴到目标上。

        `p ** (1 + bend*u)` 的意思是：贴着目标那条边（u=0）跟着进度线性收，
        越远的地方越晚动（指数更高）—— 前沿才会是漏斗形，而不是整块等比缩小。
        """
        p = max(0.0, min(1.0, p))
        s = p ** (1.0 + self.bend * u)
        if self.ripple and 0.0 < p < 1.0:
            s *= 1.0 + self.ripple * math.sin(math.pi * p) * math.sin(
                2.0 * math.pi * 1.6 * u - 6.0 * p)
        return max(0.0, min(1.0, s))

    def _edge(self, u: float, p: float) -> tuple[float, float, float]:
        """归一化位置 `u` 那一行的 (横截面近端、横截面远端、沿轴位置)。

        `axis="y"` 时返回 (左、右、y)；`axis="x"` 时返回 (上、下、x)。
        """
        s = self._collapse(u, p)
        cw = self._full + (self._tcross - self._full) * s
        cc = self._cross_c + (self._tcross_c - self._cross_c) * s
        a0 = self._a0 + self._dir * u * self._len
        a = a0 + (self._t0 + self._dir * u * self._tlen - a0) * s
        return cc - cw * 0.5, cc + cw * 0.5, a

    def _bake(self, p: float):
        bands = []
        bl = self._len / self.cells
        # 源矩形要落在**图片自己的坐标**里：静态图的 (0,0) 对应 `origin`
        # （整窗快照是 (0,0)，只截了面板那一块就是面板左上角）。不减掉这个偏移，
        # 贴图会去图外采样，画出来是空白。
        c0s = self.rect.left() - self._ox
        c1s = self.rect.right() - self._ox
        r0s = self.rect.top() - self._oy
        r1s = self.rect.bottom() - self._oy
        for i in range(self.cells):
            u0 = i / self.cells
            u1 = (i + 1) / self.cells
            lt, rt, yt = self._edge(u0, p)
            lb, rb, yb = self._edge(u1, p)
            # 沿轴向那一段在图片里的范围：u=0 端是被吸住那条边
            a0 = self._a0 + self._dir * i * bl
            a1 = a0 + self._dir * bl
            # 顶点顺序必须跟 dst 一一对应（u0 端 → u1 端），不能按坐标大小重排：
            # 重排等于把图翻过来贴，右侧面板会上下颠倒。
            a0 = a0 - self._ox if self.axis == "x" else a0 - self._oy
            a1 = a1 - self._ox if self.axis == "x" else a1 - self._oy
            if self.axis == "x":
                src = QPolygonF([QPointF(a0, r0s), QPointF(a1, r0s),
                                 QPointF(a1, r1s), QPointF(a0, r1s)])
            else:
                src = QPolygonF([QPointF(c0s, a0), QPointF(c1s, a0),
                                 QPointF(c1s, a1), QPointF(c0s, a1)])
            if self.axis == "x":
                dst = QPolygonF([QPointF(yt, lt), QPointF(yb, lb),
                                 QPointF(yb, rb), QPointF(yt, rt)])
            else:
                dst = QPolygonF([QPointF(lt, yt), QPointF(rt, yt),
                                 QPointF(rb, yb), QPointF(lb, yb)])
            if abs(dst.boundingRect().height()) < 0.05 or abs(dst.boundingRect().width()) < 0.05:
                bands.append((src, dst, None))
                continue
            # 上下各外扩 GENIE_OVERLAP：相邻两条由此重叠，把"两边都盖不到"的那一整行
            # 补上。变换矩阵必须用**外扩后**的四边形重算——只把裁剪路径放大、矩阵还
            # 按原四边形算，贴图内容和裁剪对不上，缝照样在（实测过，白扩）。
            # 外扩方向按这一条自己的走向定（flip 之后 u=1 那边可能在左上侧），
            # 写死 +/- 会把重叠加回到自己身上，缝反而更大。
            sign = 1.0 if (yb - yt) >= 0.0 else -1.0
            if self.axis == "x":
                dp = QPolygonF([QPointF(yt - GENIE_OVERLAP * sign, lt), QPointF(yb + GENIE_OVERLAP * sign, lb),
                                QPointF(yb + GENIE_OVERLAP * sign, rb), QPointF(yt - GENIE_OVERLAP * sign, rt)])
            else:
                dp = QPolygonF([QPointF(lt, yt - GENIE_OVERLAP * sign), QPointF(rt, yt - GENIE_OVERLAP * sign),
                                QPointF(rb, yb + GENIE_OVERLAP * sign), QPointF(lb, yb + GENIE_OVERLAP * sign)])
            bands.append((src, dp, QTransform.quadToQuad(src, dp)))
        return tuple(bands)

    def map_point(self, x: float, y: float, p: float) -> QPointF:
        """把一个点按同一套几何映射过去（输入框要跟着走）。"""
        if self.axis == "x":
            # 沿轴是 x，横截面是 y；flip 时 u 从右边往左数
            u = max(0.0, min(1.0, (x - self._a0) * self._dir / self._len))
            v = max(0.0, min(1.0, (y - (self._cross_c - self._full * 0.5)) / self._full))
            top, bottom, xx = self._edge(u, p)
            return QPointF(xx, top + (bottom - top) * v)
        u = max(0.0, min(1.0, (y - self._a0) * self._dir / self._len))
        v = max(0.0, min(1.0, (x - (self._cross_c - self._full * 0.5)) / self._full))
        left, right, yy = self._edge(u, p)
        return QPointF(left + (right - left) * v, yy)

    def map_rect(self, rect: QRectF, p: float) -> QRectF:
        pts = [self.map_point(rect.left(), rect.top(), p),
               self.map_point(rect.right(), rect.top(), p),
               self.map_point(rect.right(), rect.bottom(), p),
               self.map_point(rect.left(), rect.bottom(), p)]
        xs = [q.x() for q in pts]
        ys = [q.y() for q in pts]
        return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    # ------------------------------------------------------------------ 绘制
    def paint(self, painter: QPainter, image: QImage, p: float) -> None:
        """按进度 `p` 把 `image` 贴着网格画出来。

        一帧 20 次 `drawImage`（实测 2.5ms / 748×536）。不是一次：网格形变本来
        就是逐格贴图，一次 drawImage 只能做仿射/透视，做不出漏斗的曲线边。
        能省的部分全省了——数学查表、不重抓屏、不重烘玻璃。
        """
        if image is None or image.isNull():
            return
        idx = int(round(max(0.0, min(1.0, p)) * (self.steps - 1)))
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        # 刻度线：这一遍必须关抗锯齿，否则相邻两条的公共边会各画一半 alpha，
        # 接缝显成一条横纹（实测 210 → 157）。关掉后同一列 alpha 恒定。
        painter.setRenderHint(QPainter.Antialiasing, False)
        # 相邻两条的外扩部分是重叠的，用 Source 直接覆盖：SourceOver 会把半透明
        # 投影在重叠带上叠两遍，接缝从"白线"变成"黑线"（实测叠层明显发暗）。
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        for src, dst, tf in self._tables[idx]:
            if tf is None:
                continue
            path = QPainterPath()
            path.addPolygon(dst)
            path.closeSubpath()
            painter.save()
            painter.setClipPath(path)
            painter.setTransform(tf)
            box = src.boundingRect()
            painter.drawImage(box, image, box)
            painter.restore()
        painter.restore()
