"""出现 / 收起的手感：把"动画风格"从绘制代码里拆出来。

三档：

- **浮现**（`spring`）：最早的做法。整体淡入、放大 2.8%、从贴边方向推进 10px。
  干净、克制，但确实不像"液体"——它是一块玻璃在"出现"，不是一滴液体在"落定"。
- **凝珠**（`liquid`）：像一滴液体落到玻璃上。沿运动方向先被拉长、横向收窄，
  落定时反向回弹一次（约 2.8% 过冲），同时一道高光从左扫到右。
- **漾开**（`jelly`）：整块玻璃像一片**果冻**。贴边的那条边钉在屏幕边上不动，
  越远的地方晃得越厉害；一道形变波从贴边端顺着面板传到远端，落定时整块再弹两下。
  它不是"整体放大"——每一片横向缩放都不一样，轮廓本身在起伏（网格形变）。
  出现时再叠一层 **macOS 神奇效果**：玻璃朝着贴边那条边的中点被"抽"出来，
  横向呈漏斗状收拢（`genie_pinch`/`genie_scale`），收起时又顺着同一个口吸回去。

为什么单独一个模块：三种手感要在四个分区和搜索浮窗上用同一套参数；而"挤压-拉伸"
最容易写错的地方（幅度上限、静止时必须精确回到 1.0、过冲不能叠加到形变上）
只有把数学抽成纯函数才测得准。这里没有任何 Qt 依赖，除了取锚点用的 QRectF。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF

# 配置里 animation 的合法取值，以及给用户看的名字
ANIMATIONS = ("spring", "liquid", "jelly")
ANIM_LABELS = {"spring": "浮现", "liquid": "凝珠", "jelly": "漾开"}
DEFAULT_ANIMATION = "liquid"

# 凝珠的弹簧：ζ<1 才有回弹。0.76 → 一次过冲 exp(-πζ/√(1-ζ²)) ≈ 2.8%，
# 正好落在"轻微"那一档（用户选的 2–3%），再多就会像果冻抖个不停。
LIQUID_RESPONSE_IN = 0.40
LIQUID_RESPONSE_OUT = 0.26
LIQUID_DAMPING_IN = 0.76
LIQUID_DAMPING_OUT = 1.0          # 收回不许回弹：弹回来等于"关不掉"

# 挤压-拉伸：速度归一化到这个量级就是满幅形变。
# 弹簧 ω=2π/0.40≈15.7，满行程 0.88，峰值速度约 0.5×0.88×15.7≈6.9 —— 取 7 刚好。
LIQUID_VEL_REF = 7.0
LIQUID_DEFORM = 0.022             # 最大 ±2.2%，和 2.8% 过冲加起来视觉上约 5%
LIQUID_SLIDE = 8.0                # 从贴边方向推入的像素（比浮现的 10 略小，形变已经占了戏）
LIQUID_SWEEP_ALPHA = 0.16         # 高光扫过的峰值不透明度

# ---------------------------------------------------------------- 漾开（果冻）
#
# 它不是"整体放大"：贴边那条边钉在屏幕边上不动，越远的地方晃得越厉害，
# 一道形变波从贴边端顺着面板传到远端。绘制时按 `JELLY_BANDS` 个采样点连出轮廓，
# 每条按 `jelly_map()` 算出来的位置各自伸缩 —— 轮廓本身在起伏。
#
# 幅度用"面板宽度的百分比"表示：692px 的面板 × 5% ≈ 35px，肉眼明确看得到，
# 又不至于像被拧了一把。这个数是从实测里挑的：3% 时前沿起伏只有 29px、
# 边缘那几条纹几乎看不出在动；5% 时 46px，一眼就是"果冻"。
JELLY_RESPONSE_IN = 0.46
JELLY_RESPONSE_OUT = 0.28
JELLY_DAMPING_IN = 0.72           # 过冲 ≈3.9%：比凝珠多一点"弹"，但仍是一次就停
JELLY_DAMPING_OUT = 1.0           # 收回同样不许回弹

JELLY_AMP = 0.050                 # 前沿最大起伏（占面板宽/高的比例）
JELLY_WAVES = 1.35                # 面板里容纳多少个波长：>1 才有"波"的感觉
JELLY_POWER = 1.3                 # 幅度沿板的增长指数：贴边端 0，远端最大
JELLY_PERIOD = 0.34               # 波峰走完一个波长的周期（秒）
# 衰减时间常数。用户体验反馈"波动时间太久"：原来 0.32s，晃到 0.75s 还有 3px 的
# 余韵，一块玻璃在屏幕上抖了大半秒，看久了烦躁。现在 0.18s —— 0.4s 时只剩 5%
# （约 3px），0.6s 基本看不出，从"果冻余韵"收成"按下弹一下"。
JELLY_TAU = 0.18                  # 指数衰减时间常数（约 0.6s 静下来）
JELLY_RISE = 0.05                 # 起步 50ms 内把幅度拉满，避免第一帧硬台阶
JELLY_LIFE = 0.62                 # 超过这个时间就不再需要逐帧重绘
# 切多少条。**这一个数直接决定前沿是"曲线"还是"马赛克"**：每条都是一个矩形，
# 相邻两条长度不同，前沿就是一串台阶。28 条时每条高 20px（578 高的面板），
# 相邻两条能差 7px —— 看起来是一排 20px 高的锯齿，用户说"跟马赛克一样"。
# 160 条时每条只有 3.6px 高、相邻差 1–2px，1:1 像素下已经看不出折线。
# 代价实测很小：28 条 0.35ms → 160 条 0.85ms（整帧 14–15ms，涨不到 5%）。
JELLY_BANDS = 160                 # 前沿采样点数（越大越顺滑；已不再逐条绘制）


def response_for(animation: str, entering: bool) -> tuple[float, float]:
    """返回 (response, damping)。非 `liquid` / `jelly` 一律用浮现那套临界阻尼。"""
    if animation == "liquid":
        return ((LIQUID_RESPONSE_IN, LIQUID_DAMPING_IN) if entering
                else (LIQUID_RESPONSE_OUT, LIQUID_DAMPING_OUT))
    if animation == "jelly":
        return ((JELLY_RESPONSE_IN, JELLY_DAMPING_IN) if entering
                else (JELLY_RESPONSE_OUT, JELLY_DAMPING_OUT))
    return ((0.34, 1.0) if entering else (0.22, 1.0))


def scales(animation: str, value: float, velocity: float, anchor: str = "") -> tuple[float, float]:
    """返回 (横向缩放, 纵向缩放)。

    `liquid` 用速度驱动，而且**沿运动方向拉长**：从上边落下来的拉长纵向，
    从左边滑进来的拉长横向。这一点很关键——水滴落下时是顺着重力方向变长的，
    不分方向的均匀放大看起来只是"变大"，不像液体。

    `jelly` 返回 (1,1)：它的形变是**逐条网格**做的（见 `jelly_offsets`），
    不是整体缩放。这里再缩一次会把网格算好的轮廓盖掉。

    静止（velocity=0）时必须精确返回 (1.0, 1.0)——否则玻璃会永远歪着一点点，
    而肉眼对这种"差 0.2%"的歪斜极其敏感。
    """
    if animation == "jelly":
        return 1.0, 1.0
    if animation != "liquid":
        t = max(0.0, min(1.0, value))
        s = 0.972 + 0.028 * t
        return s, s
    k = max(-1.0, min(1.0, velocity / LIQUID_VEL_REF)) * LIQUID_DEFORM
    a = anchor or ""
    vertical = ("top" in a) or ("bottom" in a) or not a
    if vertical:
        return 1.0 - k, 1.0 + k
    return 1.0 + k, 1.0 - k


def slide(animation: str, anchor: str, value: float) -> tuple[float, float]:
    """从贴边方向推入的偏移（px）。各档共用，只是幅度不同。"""
    t = max(0.0, min(1.0, value))
    if animation == "jelly":
        d = (1.0 - t) * 5.0
    else:
        d = (1.0 - t) * (LIQUID_SLIDE if animation == "liquid" else 10.0)
    dx = dy = 0.0
    a = anchor or ""
    if "left" in a:
        dx = -d
    if "right" in a:
        dx = d
    if "top" in a:
        dy = -d
    if "bottom" in a:
        dy = d
    return dx, dy


def pivot(rect: QRectF, anchor: str) -> QPointF:
    """缩放的支点。

    凝珠要"从边上长出来"，所以支点落在贴着屏幕的那条边上：左锚点用左边中点，
    上锚点用上边中点。绕中心缩放会让贴边的面板在离屏幕边 5px 的地方凭空
    浮一下，像贴纸被掀起来。
    """
    a = anchor or ""
    x = rect.center().x()
    y = rect.center().y()
    if "left" in a:
        x = rect.left()
    elif "right" in a:
        x = rect.right()
    if "top" in a:
        y = rect.top()
    elif "bottom" in a:
        y = rect.bottom()
    return QPointF(x, y)


def opacity(animation: str, value: float, entering: bool = True) -> float:
    """不透明度。

    凝珠档**出现**时单独抬一档：形变由速度驱动，而速度峰值就在开头那几帧——
    如果不透明度还按弹簧慢慢升，最该被看见的"挤压"正好发生在几乎透明的时候，
    等看清了它已经回正了，白做。所以前 1/3 行程就把不透明度推到 1。

    漾开同理但要更早：它的"汲入漏斗"全在 `t<0.5` 这一段（`pinch` 随铺开程度
    衰减得很快），按 `t` 线性淡入的话最像"从缝里抽出来"的那几帧几乎看不见，
    等看清时漏斗已经散了。所以抬到 `t*3.0`（1/3 行程就满）。

    收回时不抬：那会把"缩回去"变成"先亮着、最后一瞬间啪地消失"。
    """
    t = max(0.0, min(1.0, value))
    if not entering:
        return t
    if animation == "liquid":
        return min(1.0, t * 2.6)
    if animation == "jelly":
        return min(1.0, t * 3.0)
    return t


def sweep(value: float) -> tuple[float, float]:
    """高光扫过的位置（0…1 相对面板宽度）与不透明度。

    只在"出现"这一程里画：value 从 0 走到 1，光带从左外侧扫到右外侧，
    中间最亮、两端为 0（所以不会在开头/结尾看到一条突兀的白边）。
    """
    t = max(0.0, min(1.0, value))
    center = -0.18 + 1.36 * t
    alpha = LIQUID_SWEEP_ALPHA * (t * (1.0 - t) * 4.0) ** 0.75
    return center, alpha


# ---------------------------------------------------------------- 漾开（网格形变）
def jelly_axis(anchor: str) -> str:
    """形变沿哪根轴传播。

    贴左边的面板，浪从左边（钉住的那条边）往右边跑 —— 传播方向是横向 `x`；
    贴上边的面板则是纵向 `y`。绘制时沿传播方向把玻璃切成一条条，每条各自
    伸缩+错位，所以轮廓会起伏，而不是整体变大。
    """
    a = anchor or ""
    if "left" in a or "right" in a:
        return "x"
    return "y"


def jelly_amplitude(elapsed: float) -> float:
    """变形幅度的包络（相对 `JELLY_AMP`，0…1）。

    两头都要为 0：`elapsed=0` 时不能有台阶（否则第一帧整块玻璃"跳"一下），
    一秒之后必须完全回正（否则它会一直微微抽搐）。中间包一个起振斜坡和一个
    指数衰减，衰减时间常数 0.30s —— 晃两下就停，不会像果冻抖个不停。
    """
    if elapsed <= 0.0:
        return 0.0
    rise = min(1.0, elapsed / JELLY_RISE) if JELLY_RISE > 1e-6 else 1.0
    return rise * math.exp(-elapsed / JELLY_TAU)


def jelly_active(elapsed: float) -> bool:
    """还在晃吗？超过 `JELLY_LIFE` 就不必再逐帧重绘了。"""
    return 0.0 < elapsed < JELLY_LIFE and jelly_amplitude(elapsed) > 0.01


def jelly_lengths(elapsed: float, anchor: str, length: float,
                  bands: int = JELLY_BANDS, progress: float = 1.0) -> list[float]:
    """沿"钉住的那条边"把面板切成 `bands` 条，返回每条应该有多长（px）。

    为什么沿"钉住的那条边"切、而不是沿"往外长的方向"切：如果沿生长方向切成
    竖条，每条都通高、前沿是同一根竖线，看起来只有宽度在变 —— 那还是缩放的
    味道。沿钉边切成横条之后，每条长度各不相同，**前沿本身成为一条起伏的
    曲线**，轮廓才真的在变。

    - `progress`：整片玻璃铺开了多少（0…1）。0.3 时只有三成长度，贴着屏幕
      那条边像水从缝里渗出来一样往外铺；没有它，玻璃一上来就占满整块，只剩
      边缘在抖，那还是"浮现"。
    - 波：`sin(2π(waves·u - t/period))`，波峰沿钉边向前跑。
    - 包络：`sin(π·u)`，两端收成 0 —— 面板的两个角落不会滑出屏幕，也不会在
      贴边那一条上留下一条凸出来的边。
    - `amplitude=0` 且 `progress=1` 时，每条都精确等于 `length`（恒等，退回整块
      绘制）。
    """
    amp = jelly_amplitude(elapsed) * JELLY_AMP
    phase = elapsed / JELLY_PERIOD if JELLY_PERIOD > 1e-6 else 0.0
    base = max(0.0, min(1.0, progress))
    out: list[float] = []
    for i in range(bands):
        u = (i + 0.5) / float(bands)
        envelope = math.sin(math.pi * u)
        wave = math.sin(2.0 * math.pi * (JELLY_WAVES * u - phase))
        out.append(length * max(0.0, base + amp * envelope * wave))
    return out


def jelly_front(elapsed: float, length: float, progress: float, u: float) -> float:
    """前沿在归一化位置 `u`（0…1，沿钉住的那条边）处伸出去多长（px）。

    把 `jelly_lengths` 的公式抽成连续函数：绘制时按若干点采样成一条平滑曲线
    路径，而不是把玻璃切成一条条矩形 —— 矩形的前沿是一串平行竖边，相邻两条
    差 1–2px，看起来就是"锯齿 / 马赛克"。
    """
    amp = jelly_amplitude(elapsed) * JELLY_AMP
    phase = elapsed / JELLY_PERIOD if JELLY_PERIOD > 1e-6 else 0.0
    base = max(0.0, min(1.0, progress))
    u = max(0.0, min(1.0, u))
    envelope = math.sin(math.pi * u)
    wave = math.sin(2.0 * math.pi * (JELLY_WAVES * u - phase))
    return length * max(0.0, base + amp * envelope * wave)


def jelly_start(length: float, pinch: float, u: float) -> float:
    """汲入阶段：这条"带子"从离屏幕边多远的地方才开始有玻璃（px）。"""
    return genie_front_offset(u * 2.0 - 1.0, pinch) * length


def jelly_cross(u: float, extent: float) -> float:
    """横截面上的归一化位置：`extent=1` 时就是 u；<1 时整块往中线收。"""
    return 0.5 + (u - 0.5) * max(0.0, min(1.0, extent))


def content_opacity(animation: str, value: float, elapsed: float = 0.0) -> float:
    """内容（图标、文字、输入框）的不透明度。

    漾开档在抖的时候先不画内容：网格形变会把图标和文字一起拧歪，而"整体缩放"
    那套又追不上逐条的偏移，两种做法都会露馅。等它基本稳住再淡进来 ——
    容器先晃、内容随后出现，这也是 iOS 那种"果冻"的节奏。
    """
    if animation != "jelly":
        return 1.0
    k = max(0.0, min(1.0, (elapsed - 0.30) / 0.26))
    return k * k * (3.0 - 2.0 * k)


# ---------------------------------------------------------------- 汲入（神奇效果）
#
# macOS 的"神奇效果"（genie）不是缩放，是**把一个面朝一个点抽走**：靠吸口越近，
# 横向收得越狠；越远的地方还保持着原来的宽度。轮廓于是成了一道漏斗。
#
# 这里把它叠在漾开的网格上：漾开负责"波"（每条长度不同），汲入负责"漏斗"
# （每条在长度方向上从哪个位置才开始有）。两者乘在一起，就是一片果冻被吸进缝里。
#
# 漏斗的半宽 profile：从吸口的 `pinch` 宽，到远端的 1 宽，中间按 `s**curve` 张开。
# 指数 <1 让它在吸口附近张得快、远端慢 —— 这是 genie 那道弧的关键；取 1 就是
# 一条直边，看着像被斜着切了一刀。
GENIE_CURVE = 0.55


def genie_pinch(progress: float) -> float:
    """漏斗的收拢程度：0 = 完全铺开，1 = 完全收进吸入口。

    只用"铺开程度"这一个变量，不另开一个时间轴：进场时 `progress` 0.12→1，
    漏斗从 0.75 收到 0；退场时它原路倒着走，于是**同一个口子把它吸回去**，
    不会出现"进去时是漏斗、出来时是缩放"的割裂。

    指数 1.6：`progress=0.5` 时还剩 0.33、0.7 时 0.15、0.9 时 0.03、1.0 时 0。
    取 2.2 时 0.5 只剩 0.22 —— 而 `opacity` 在 `t≈0.45`（`progress≈0.52`）就已经
    完全不透明了，漏斗那时只剩两成宽，肉眼看就是"一块矩形在淡入"。
    取 1.0 又太黏：`progress=0.9` 时还有 10% 没收口，四个角拖到最后才贴边。
    """
    p = max(0.0, min(1.0, progress))
    return (1.0 - p) ** 1.6


def genie_extent(pinch: float) -> float:
    """漏斗在**垂直于钉边**那个方向上的张度（0…1）。

    只收长度方向（每条晚一点起笔）是不够的：那样所有横条都还铺满整条钉边，
    收口是一条**线段**，看起来像被斜着切掉一角，而不是"被吸进一个点"。
    真正的神奇效果，吸口处是收成一点的 —— 所以垂直方向也要一起收。

    `pinch=0` 时是 1（不动），`pinch=1` 时是 0（收成一点）。这里保留 15%，
    因为 `pinch` 最大只到 0.75，收得太狠会在第一帧只剩一个点、看不出是玻璃。
    """
    p = max(0.0, min(1.0, pinch))
    return max(0.0, 1.0 - p * 0.85)


def genie_scale(s: float, pinch: float) -> float:
    """长度位置 s（0 = 吸口，1 = 远端）处的**半宽**（0…1）。

    式子 `w(s) = 1 - pinch·(1 - s**GENIE_CURVE)`：远端永远是满宽，吸口收窄
    `pinch`，中间按 `GENIE_CURVE` 张开。

    关键是 `pinch` 必须**是"收窄量"而不是"吸口剩余宽度"**：写成后者
    （`p + (1-p)·s^c`）的话，只要 `p>0`，最外侧那条就永远只在最远端才有玻璃，
    漏斗的形状一直挂在那儿、`p` 再小也散不掉 —— 面板落定后四个角会残留一圈
    "没贴到边"的斜边。写成前者时 `pinch→0` 整块趋于矩形，漏斗才能真正消失。
    """
    p = max(0.0, min(1.0, pinch))
    s = max(0.0, min(1.0, s))
    return max(0.0, min(1.0, 1.0 - p * (1.0 - s ** GENIE_CURVE)))


def genie_front_offset(v: float, pinch: float) -> float:
    """横向位置 `v`（-1…1，0 = 吸口所在的中线）上，玻璃从多远处才开始有。

    返回 0…1（相对面板长度）：0 = 贴着吸口就有，1 = 一直退到远端才有。

    这是把"漏斗"画成横条的关键：横条不能整条从吸口铺到远端，否则轮廓还是
    一个矩形；每条要按自己的横向位置**晚一点起笔**，所有起笔点连起来就是
    漏斗的那两条斜边。解 `genie_scale(s, pinch) = |v|` 就得到起笔位置：

        s = (1 - (1-|v|)/pinch) ** (1/GENIE_CURVE)

    `1-|v| >= pinch` 时（收窄还没轮到这一条）直接返回 0，整条从吸口铺起。
    """
    a = min(1.0, abs(float(v)))
    p = max(0.0, min(1.0, pinch))
    if p <= 1e-6 or a >= 1.0:
        return 0.0 if p <= 1e-6 else 1.0
    gap = 1.0 - a
    if gap >= p:
        return 0.0
    s = (1.0 - gap / p) ** (1.0 / GENIE_CURVE)
    return max(0.0, min(1.0, s))
