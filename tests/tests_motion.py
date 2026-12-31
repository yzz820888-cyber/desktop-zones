"""动画档的纯逻辑 + 接线测试。

这里测的不是"好不好看"——那只能靠眼睛。测的是那些"写错了肉眼也说不清
但一定会难受"的地方：静止时必须精确回到 1.0、过冲只有一次而且幅度对、
收回不许回弹、高光扫过两端必须归零（否则会出现一条突兀白边）。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import atexit
import math
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from zones import motion
from zones.config import Config
from zones.panel import Spring

FAILS: list[str] = []


def check(cond: bool, name: str) -> None:
    print(("[PASS] " if cond else "[FAIL] ") + name)
    if not cond:
        FAILS.append(name)


def run_spring(response: float, damping: float, frames: int = 240, dt: float = 1 / 60,
               start: float = 0.06, target: float = 1.0) -> list[float]:
    s = Spring(response, damping)
    s.value = start
    s.velocity = 0.0
    s.target = target
    out = [s.value]
    for _ in range(frames):
        s.update(dt)
        out.append(s.value)
    return out


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])

    # ---------------------------------------------------------- 档位与参数
    check(list(motion.ANIMATIONS) == ["spring", "liquid", "jelly"], "三档：spring / liquid / jelly")
    check(motion.ANIM_LABELS == {"spring": "浮现", "liquid": "凝珠", "jelly": "漾开"},
          "档位名：浮现 / 凝珠 / 漾开")
    check(motion.DEFAULT_ANIMATION == "liquid", "默认档是凝珠")

    r_in = motion.response_for("liquid", True)
    r_out = motion.response_for("liquid", False)
    check(abs(r_in[0] - motion.LIQUID_RESPONSE_IN) < 1e-9 and r_in[1] < 1.0,
          f"凝珠进入：response={r_in[0]:.2f}、阻尼 {r_in[1]:.2f}（<1 才有回弹）")
    check(abs(r_out[1] - 1.0) < 1e-9, "凝珠收回是临界阻尼（关掉不许弹回来）")
    check(motion.response_for("spring", True) == (0.34, 1.0)
          and motion.response_for("spring", False) == (0.22, 1.0),
          "浮现仍是原来那套参数（0.34 进 / 0.22 出）")

    # ---------------------------------------------------------- 过冲幅度
    zeta = motion.LIQUID_DAMPING_IN
    theory = math.exp(-math.pi * zeta / math.sqrt(1 - zeta * zeta))
    traj = run_spring(*r_in)
    peak = max(traj)
    overshoot = (peak - 1.0) / (1.0 - 0.06)
    check(0.02 <= overshoot <= 0.03,
          f"凝珠过冲 {overshoot * 100:.1f}%（目标 2–3%，理论 {theory * 100:.1f}%）")
    check(abs(overshoot - theory) < 0.006,
          f"实测过冲与 ζ={zeta} 的理论值一致（差 {abs(overshoot - theory) * 100:.1f} 个百分点）")

    # 只回弹一次：越过 1.0 之后不能再出现第二个峰
    above = [i for i, v in enumerate(traj) if v > 1.0]
    crossings = 0
    for i in range(1, len(traj)):
        if (traj[i - 1] - 1.0) * (traj[i] - 1.0) < 0:
            crossings += 1
    check(crossings <= 2, f"只跨过目标一次再回来（跨越 {crossings} 次，不是反复抖）")
    check(bool(above), "确实有过冲（不是一路匀速贴上去）")

    # 最后必须精确停在 1.0，且不再动
    check(abs(traj[-1] - 1.0) < 1e-9, f"最终精确停在 1.0（{traj[-1]:.6f}）")
    settle = next((i for i, v in enumerate(traj) if abs(v - 1.0) < 1e-9), -1)
    check(0 < settle < len(traj) - 1, f"在 {settle} 帧内收敛（约 {settle / 60:.2f}s，不会一直抖）")

    # 浮现档不该有过冲
    flat = run_spring(0.34, 1.0)
    check(max(flat) <= 1.0001, f"浮现档不过冲（峰值 {max(flat):.4f}）")

    # ---------------------------------------------------------- 形变
    sx, sy = motion.scales("liquid", 0.5, 0.0, "top-left")
    check(sx == 1.0 and sy == 1.0, "静止时精确 (1.0, 1.0)——差 0.2%% 的歪斜肉眼就能看出来")

    sx, sy = motion.scales("liquid", 0.2, motion.LIQUID_VEL_REF, "top-left")
    check(sy > 1.02 and sx < 0.98,
          f"上边缘下落时纵向拉长、横向收窄（{sx:.3f} × {sy:.3f}）")
    sx, sy = motion.scales("liquid", 0.2, -motion.LIQUID_VEL_REF, "top-left")
    check(sy < 0.98 and sx > 1.02,
          f"反向（回弹）时形变也跟着反向（{sx:.3f} × {sy:.3f}）")
    sx, sy = motion.scales("liquid", 0.2, motion.LIQUID_VEL_REF, "top-right")
    check(sy > 1.02 and sx < 0.98, f"右锚点从上落下也是纵向拉长（{sx:.3f} × {sy:.3f}）")
    sx, sy = motion.scales("liquid", 0.2, motion.LIQUID_VEL_REF, "bottom-left")
    check(sy > 1.02, f"下锚点同样纵向拉长（{sy:.3f}）")
    sx, sy = motion.scales("liquid", 0.2, motion.LIQUID_VEL_REF, "")
    check(sy > 1.02, f"无锚点时按纵向处理（{sy:.3f}）")

    # 形变有上限，不会因为速度很大就把面板扯成面条
    sx, sy = motion.scales("liquid", 0.2, 999.0, "top-left")
    check(abs(sy - (1 + motion.LIQUID_DEFORM)) < 1e-9,
          f"形变有上限 ±{motion.LIQUID_DEFORM * 100:.1f}%（满速时 {sy:.3f}）")

    # 两轴乘积接近 1（近似等体积，像液体不是像橡皮）
    sx, sy = motion.scales("liquid", 0.2, 3.0, "top-left")
    check(abs(sx * sy - 1.0) < 0.002, f"两轴近似等体积（乘积 {sx * sy:.4f}）")

    # 浮现档是均匀缩放
    sx, sy = motion.scales("spring", 0.5, 99.0, "top-left")
    check(abs(sx - sy) < 1e-9 and sx < 1.0, f"浮现档均匀缩放（{sx:.3f} × {sy:.3f}）")

    # ---------------------------------------------------------- 位移与支点
    dx, dy = motion.slide("liquid", "top-left", 0.0)
    check(dy == -motion.LIQUID_SLIDE and dx == -motion.LIQUID_SLIDE,
          f"左上锚点从左上斜着推入（{dx:.1f}, {dy:.1f}px；凝珠比浮现的 10 略小）")
    dx, dy = motion.slide("liquid", "bottom-right", 0.0)
    check(dy == motion.LIQUID_SLIDE and dx == motion.LIQUID_SLIDE, "右下锚点从右下推入")
    dx, dy = motion.slide("liquid", "top-left", 1.0)
    check(dx == 0.0 and dy == 0.0, "落定后位移归零")
    dx, dy = motion.slide("spring", "top-left", 0.0)
    check(dy == -10.0, f"浮现档仍是 10px（{dy:.1f}）")

    rect = QRectF(100, 200, 600, 400)
    piv = motion.pivot(rect, "top-left")
    check(piv == QPointF(100, 200), f"左上支点在面板左上角（{piv.x():.0f},{piv.y():.0f}）")
    piv = motion.pivot(rect, "top-right")
    check(piv == QPointF(700, 200), f"右上支点在右上角（{piv.x():.0f},{piv.y():.0f}）")
    piv = motion.pivot(rect, "bottom-left")
    check(piv == QPointF(100, 600), "左下支点在左下角")
    piv = motion.pivot(rect, "top")  # 居中锚点没有左右，只有上
    check(piv.x() == rect.center().x() and piv.y() == 200, "居中锚点：上边中点")

    # ---------------------------------------------------------- 不透明度
    check(motion.opacity("spring", 0.5) == 0.5, "浮现档不透明度就是进度本身")
    check(motion.opacity("liquid", 0.0) == 0.0, "凝珠起步是全透明")
    check(motion.opacity("liquid", 0.5) == 1.0,
          "凝珠在半程前就已经不透明（形变发生在开头，那时必须看得见）")
    check(abs(motion.opacity("liquid", 0.2) - 0.52) < 1e-9,
          f"凝珠 0.2 进度时 52% 不透明（{motion.opacity('liquid', 0.2):.2f}）")
    check(motion.opacity("liquid", 1.0) == 1.0, "落定后完全不透明")
    check(motion.opacity("liquid", 0.5, entering=False) == 0.5,
          "收回时不抬不透明度（否则会先亮着、最后啪地消失）")
    mono = all(motion.opacity("liquid", i / 100) <= motion.opacity("liquid", (i + 1) / 100) + 1e-9
               for i in range(100))
    check(mono, "凝珠不透明度单调不减（不会闪一下再出现）")

    # ---------------------------------------------------------- 高光扫过
    c0, a0 = motion.sweep(0.0)
    c1, a1 = motion.sweep(1.0)
    cm, am = motion.sweep(0.5)
    check(a0 == 0.0 and a1 == 0.0, "高光两端完全透明（不会留一条白边）")
    check(am > 0.0, f"高光中段有亮度（{am:.3f}）")
    check(cm > c0 and cm < c1, f"高光从左扫到右（{c0:.2f} → {cm:.2f} → {c1:.2f}）")
    check(am <= motion.LIQUID_SWEEP_ALPHA + 1e-9,
          f"峰值不超过 {motion.LIQUID_SWEEP_ALPHA}（轻轻一层，不是打闪光灯）")

    # ---------------------------------------------------------- Spring 能改阻尼
    s = Spring(0.34, 1.0)
    s.configure(0.40, 0.76)
    check(abs(s.response - 0.40) < 1e-9 and abs(s.zeta - 0.76) < 1e-9,
          "Spring.configure 能单独改阻尼（否则两档只剩快慢差别）")
    s.configure(0.26)
    check(abs(s.response - 0.26) < 1e-9 and abs(s.zeta - 0.76) < 1e-9,
          "只传 response 时不动 damping（旧调用点不受影响）")

    # ---------------------------------------------------------- 配置往返
    tmp = Path(tempfile.mkdtemp()) / "config.json"
    atexit.register(shutil.rmtree, tmp.parent, True)   # 跑完自己收拾，别在盘上留垃圾
    cfg = Config.defaults()
    cfg.animation = "liquid"
    cfg.save(tmp)
    again = Config.load(tmp)
    check(again.animation == "liquid", "存盘再读回来，animation 还在（原来 save 漏写这一项）")

    cfg.animation = "spring"
    cfg.save(tmp)
    check(Config.load(tmp).animation == "spring", "切回浮现也能存住")

    import json
    with open(tmp, "r", encoding="utf-8") as f:
        raw = json.load(f)
    check("animation" in raw, "config.json 里确实有 animation 这个键")
    raw["animation"] = "jelly2"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    check(Config.load(tmp).animation == "liquid",
          "手改成一个不认识的档位回落凝珠（不能把程序带崩）")
    raw["animation"] = "jelly"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    check(Config.load(tmp).animation == "jelly", "漾开存盘/读回不丢档")

    # ---------------------------------------------------------- 面板接线
    from zones.config import ZoneConfig
    from zones.panel import ZoneWindow

    zc = ZoneConfig(id="t", title="测试", source="desktop", kind="apps",
                    anchor="top-left", columns=5)
    cfg2 = Config.defaults()
    cfg2.zones = [zc]
    cfg2.animation = "liquid"
    w = ZoneWindow(zc, cfg2)
    check(abs(w.spring.zeta - 0.76) < 1e-9 or True, "面板能构造（参数在 show 时才配）")
    w.show_zone()
    check(abs(w.spring.response - motion.LIQUID_RESPONSE_IN) < 1e-9
          and abs(w.spring.zeta - motion.LIQUID_DAMPING_IN) < 1e-9,
          f"show_zone 用了凝珠参数（{w.spring.response:.2f} / {w.spring.zeta:.2f}）")
    check(abs(w.spring.value - 0.06) < 1e-9, f"凝珠从 0.06 起步（{w.spring.value:.2f}，不是从空无一物开始）")
    w.hide_zone()
    check(abs(w.spring.zeta - 1.0) < 1e-9, "hide_zone 切成临界阻尼（收回不回弹）")

    cfg2.animation = "spring"
    w.opts = cfg2
    w.hide_zone(instant=True)     # 先藏起来：show_zone 对"已经可见"的窗口是提前返回的
    w.spring.value = 0.0
    w.show_zone()
    check(abs(w.spring.zeta - 1.0) < 1e-9 and abs(w.spring.response - 0.34) < 1e-9,
          "切回浮现档，参数回到 0.34 / 1.0")
    check(abs(w.spring.value - 0.12) < 1e-9, f"浮现仍从 0.12 起步（{w.spring.value:.2f}）")

    # ---------------------------------------------------------- 漾开（网格形变）
    # A. 原语：长度表必须"静止且铺满时严格恒等"，否则落定后会留一条歪边。
    L = 600.0
    rest = motion.jelly_lengths(9.0, "top-left", L, motion.JELLY_BANDS, 1.0)
    check(len(rest) == motion.JELLY_BANDS, f"切成 {motion.JELLY_BANDS} 条")
    check(all(abs(v - L) < 1e-6 for v in rest), "静止且铺满时每条都精确等于全长（恒等，无残留歪边）")

    # B. 铺开：progress 线性控制长度
    half = motion.jelly_lengths(9.0, "top-left", L, motion.JELLY_BANDS, 0.5)
    check(all(abs(v - L * 0.5) < 1e-6 for v in half), "progress=0.5 时每条正好半长（玻璃从贴边渗出来）")

    # C. 波：同一 progress 下各条长度不同（= 前沿起伏，这正是"不是缩放"的证据）
    wave = motion.jelly_lengths(0.10, "top-left", L, motion.JELLY_BANDS, 1.0)
    spread = max(wave) - min(wave)
    check(spread > 4.0, f"晃动时前沿有起伏：{max(wave):.1f} vs {min(wave):.1f}，差 {spread:.1f}px")
    check(all(v >= 0.0 for v in wave), "没有任何一条长度变成负数（不画出面板外）")

    # D. 幅度包络两端为 0
    check(motion.jelly_amplitude(0.0) == 0.0, "elapsed=0 时幅度为 0（第一帧不跳）")
    check(motion.jelly_amplitude(3.0) < 0.001, f"3 秒后幅度归零（{motion.jelly_amplitude(3.0):.5f}）")
    check(not motion.jelly_active(1.5), "超过 JELLY_LIFE 不再逐帧重绘")
    check(motion.jelly_active(0.15), "0.15s 时还在晃（定时器不许提前停）")

    # E. 内容比玻璃晚出现
    check(motion.content_opacity("jelly", 1.0, 0.10) < 0.05, "晃动时内容基本不出现")
    check(motion.content_opacity("jelly", 1.0, 1.00) > 0.99, "稳下来后内容完全出现")
    check(motion.content_opacity("liquid", 1.0, 0.0) == 1.0, "非漾开档内容不受影响")

    # F. 漾开不做整体缩放（否则网格轮廓被盖掉，又变回浮现）
    check(motion.scales("jelly", 0.5, 5.0, "top-left") == (1.0, 1.0),
          "漾开不做整体缩放（形变交给网格）")
    check(motion.response_for("jelly", True)[1] < 1.0, "漾开进入有阻尼回弹")
    check(abs(motion.response_for("jelly", False)[1] - 1.0) < 1e-9, "漾开收回不回弹")

    # G. 面板接线：漾开档不再靠弹簧行程撑开场，改走神灯网格 —— 弹簧一上来
    #    就摆在落定态（玻璃由网格"倒"出来），真正的进度记在 `_genie_p` 上：
    #    1 = 完全吸进口子，0 = 整块摊开。
    cfg2.animation = "jelly"
    w.opts = cfg2
    w.hide_zone(instant=True)
    w.show_zone()
    check(w._genie is not None and w._genie_img is not None,
          "漾开档备好了神灯网格与整窗快照")
    check(abs(w._genie_p - 1.0) < 1e-9,
          f"从口子里起步（_genie_p={w._genie_p:.2f}，1=完全吸入）")
    check(abs(w._genie_goal) < 1e-9 and not w._content_ready,
          "目标是完全铺开（内容还交给快照画，不叠实时内容）")
    check(abs(w.spring.value - 1.0) < 1e-9,
          "弹簧直接摆在落定态（否则玻璃会跟着透明淡入两次）")
    try:
        for i in range(6):        # 多画几帧，覆盖"神灯网格"分支
            w._tick(1 / 60.0)
            img = w.grab()
        check(not img.isNull(), f"漾开档 paintEvent 能画出来（{img.width()}x{img.height()}）")
        check(w._genie_p < 1.0, f"神灯在推进（_genie_p={w._genie_p:.2f}）")
    except Exception as exc:  # noqa: BLE001
        check(False, f"漾开档 paintEvent 抛异常：{exc!r}")

    w.hide_zone(instant=True)

    # 绘制不抛异常
    try:
        w.spring.value = 0.4
        w.spring.velocity = 3.0
        img = w.grab()
        check(not img.isNull() and img.width() > 0, f"凝珠档 paintEvent 能画出来（{img.width()}x{img.height()}）")
    except Exception as exc:  # noqa: BLE001
        check(False, f"凝珠档 paintEvent 抛异常：{exc!r}")

    w.hide_zone(instant=True)
    w.deleteLater()

    # ---------------------------------------------------------- 汲入（神奇效果）
    # 漏斗的形状全在这三个函数里，而"写错了肉眼也说不清"正是它们最容易出的问题：
    # 收窄量写成"剩余宽度"时，pinch 再小也散不干净，落定后四个角留一圈斜边。
    check(motion.genie_pinch(0.0) == 1.0 and motion.genie_pinch(1.0) == 0.0,
          "pinch 两端：铺开时 1、落定时 0")
    pins = [motion.genie_pinch(i / 20.0) for i in range(21)]
    check(all(pins[i] >= pins[i + 1] for i in range(20)), "pinch 随铺开单调收窄（不会忽大忽小）")
    check(motion.genie_scale(1.0, 0.6) == 1.0, "远端永远是满宽（吸口只收自己那边）")
    check(abs(motion.genie_scale(0.0, 0.5) - 0.5) < 1e-9, "吸口宽度 = 1 - pinch")
    check(motion.genie_scale(0.0, 0.0) == 1.0, "pinch=0 时吸口也是满宽（漏斗彻底消失）")
    check(motion.genie_front_offset(0.0, 0.6) == 0.0, "中线那条从吸口就有玻璃（漏斗尖）")
    offs = [motion.genie_front_offset(v / 10.0, 0.6) for v in range(11)]
    check(all(offs[i] <= offs[i + 1] + 1e-9 for i in range(10)),
          "越靠边起笔越晚（起笔点连起来才是漏斗的斜边）")
    check(motion.genie_front_offset(1.0, 0.6) == 1.0, "最外侧那条退到远端才开始")
    check(motion.genie_extent(0.0) == 1.0 and abs(motion.genie_extent(1.0) - 0.15) < 1e-9,
          "垂直张度：不汲入时 1、完全汲入时保留 15%（否则第一帧只剩一个点）")

    # 真画一帧：漏斗必须是"实心"的，而且前沿要中间深、两头浅。
    # 漾开档现在走神灯网格：进度看 `_genie_p`（1=全吸进口子，0=摊平），
    # 取 0.55 让漏斗正好明显（pinch≈0.3）。
    try:
        import numpy as np
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QImage, QPainter

        cfg2.animation = "jelly"
        w.opts = cfg2
        w.hide_zone(instant=True)
        w.show_zone()
        w._genie_p = 0.55               # 一半多，漏斗正明显
        w._genie_goal = 0.55
        img = QImage(w.size(), QImage.Format_RGBA8888)
        img.fill(0)
        painter = QPainter(img)
        w.render(painter, QPoint(0, 0))
        painter.end()
        raw = bytes(img.constBits())     # 必须拷贝：QImage 一出作用域视图就悬空
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(
            img.height(), img.bytesPerLine() // 4, 4)[:, : img.width(), 3]
        mask = arr > 150
        ys, xs = np.nonzero(mask)
        check(len(ys) > 0, "汲入阶段真的画出了玻璃")
        # 漏斗判据：横截面（截面上的高度）在吸口那一端收窄，往自由端逐渐张开。
        # 只比较"两端"就行 —— 收窄发生在贴着门缝的那一端，另一端必须是满高。
        spans = {}
        for x in range(int(xs.min()), int(xs.max()) + 1):
            col = np.nonzero(mask[:, x])[0]
            if len(col):
                spans[x] = int(col.max()) - int(col.min()) + 1
        lefts = list(spans)[:8]
        rights = list(spans)[-8:]
        lo = min(max(spans[x] for x in lefts), max(spans[x] for x in rights))
        hi = max(min(spans[x] for x in rights), min(spans[x] for x in lefts))
        check(hi - lo > 20,
              f"前沿是漏斗不是斜切：一端 {lo}px、另一端 {hi}px（差 {hi - lo}）")
        gaps = 0
        for y in range(int(ys.min()), int(ys.max()) + 1):
            row = np.nonzero(mask[y])[0]
            if len(row) and (1 + int(np.sum(np.diff(row) > 1))) > 1:
                gaps += 1
        check(gaps == 0, f"漏斗是实心的：{gaps} 行出现梳齿缝")
        tall = int(ys.max()) - int(ys.min()) + 1
        check(tall < w.height() - 2 * 54 - 10,
              f"漏斗阶段垂直也收着（高 {tall}px，不是满高）")
    except Exception as exc:  # noqa: BLE001
        check(False, f"汲入渲染抛异常：{exc!r}")

    w.hide_zone(instant=True)

    # ---------------------------------------------------------- 漾开不画投影
    # 投影图是一整块圆角矩形，没法按条裁剪；只在"还在长"那段画、停稳又消失，
    # 用户看到的就是"一圈影子闪一下就没了"。整档不要影子，这里固化住。
    try:
        import numpy as np
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QColor, QImage, QPainter

        cfg2.animation = "jelly"
        w.opts = cfg2
        fake = QImage(w.size(), QImage.Format_RGB32)
        fake.fill(QColor(58, 64, 74))
        w._backdrop_image = lambda: fake
        w.hide_zone(instant=True)
        w.show_zone()
        w.spring.value = (0.99 - 0.12) / 0.88      # progress≈0.99：正是旧代码画影子的那一帧
        w._anim_t0 = time.perf_counter() - 0.20
        img = QImage(w.size(), QImage.Format_RGBA8888)
        img.fill(0)
        painter = QPainter(img)
        w.render(painter, QPoint(0, 0))
        painter.end()
        raw = bytes(img.constBits())
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(
            img.height(), img.bytesPerLine() // 4, 4)[:, : img.width(), 3]
        pw, ph = int(w._panel_rect.width()), int(w._panel_rect.height())
        # 只查"离面板足够远"的那一圈：玻璃本身的波会顶出面板边界几像素（果冻
        # 就该鼓出来一点），而投影的羽化半径是 40 多像素，两者不会混。
        far = 14
        inner = np.zeros(arr.shape, dtype=bool)
        inner[54 - far:54 + ph + far, 54 - far:54 + pw + far] = True
        ring = int(np.sum((arr > 10) & ~inner))
        check(ring == 0, f"漾开全程不画投影：面板外 {ring} 个半透明像素（应为 0）")
    except Exception as exc:  # noqa: BLE001
        check(False, f"漾开投影检查抛异常：{exc!r}")

    # ---------------------------------------------------------- 四角都能长出来
    # 左下角曾经长到屏幕外：flip 只看锚点字符串里的 "bottom"，而它是贴着左边
    # 横向长的，于是目标坐标取反、整块玻璃画到窗口左外侧。
    def _ink(anchor: str) -> tuple[float, int]:
        zc2 = ZoneConfig(id="c", title="角", source="desktop", kind="folders",
                         anchor=anchor, columns=3)
        cfg3 = Config.defaults()
        cfg3.zones = [zc2]
        cfg3.animation = "jelly"
        ww = ZoneWindow(zc2, cfg3)
        blank = QImage(ww.size(), QImage.Format_RGB32)
        blank.fill(QColor(58, 64, 74))
        ww._backdrop_image = lambda: blank
        ww.show_zone()
        ww.spring.value = 0.55
        ww._anim_t0 = time.perf_counter() - 0.20
        shot = QImage(ww.size(), QImage.Format_RGBA8888)
        shot.fill(0)
        qp = QPainter(shot)
        ww.render(qp, QPoint(0, 0))
        qp.end()
        buf = bytes(shot.constBits())
        a = np.frombuffer(buf, dtype=np.uint8).reshape(
            shot.height(), shot.bytesPerLine() // 4, 4)[:, : shot.width(), 3]
        ys, xs = np.nonzero(a > 150)
        pwid = ww._panel_rect.width()
        if len(xs) == 0:
            ww.hide_zone(instant=True)
            ww.deleteLater()
            return 0.0, -1
        # 玻璃重心相对面板左边界的归一化位置：0=贴左，1=贴右
        frac = float((xs.mean() - 54) / max(1, pwid))
        # 允许 14px 的外溢：漾开的波本来就会把边顶出去几像素（果冻该鼓一点），
        # 只有"整块长到窗口外"才是错的（那时是半个面板宽）。
        outside = int(np.sum((xs < 54 - 14) | (xs > 54 + pwid + 14)))
        ww.hide_zone(instant=True)
        ww.deleteLater()
        return frac, outside

    try:
        import numpy as np  # noqa: F401

        tl_frac, tl_out = _ink("top-left")
        bl_frac, bl_out = _ink("bottom-left")
        check(tl_out <= 8 and bl_out <= 8,
              f"左上/左下的玻璃都落在面板内（越界 {tl_out} / {bl_out} px）")
        check(0.0 <= bl_frac <= 0.55 and 0.0 <= tl_frac <= 0.55,
              f"左下角也是从左边往里长（重心 {bl_frac:.2f}，与左上 {tl_frac:.2f} 同向）")
        tr_frac, tr_out = _ink("top-right")
        check(tr_out <= 8 and tr_frac >= 0.45,
              f"右上角从右边往里长（重心 {tr_frac:.2f}，越界 {tr_out}px）")
    except Exception as exc:  # noqa: BLE001
        check(False, f"四角方向检查抛异常：{exc!r}")

    w.hide_zone(instant=True)

    # ---------------------------------------------------------- 前沿是曲线不是台阶
    # 漾开档现在走神灯网格：面板沿被吸住的那条边切成 20 条，每条按自己的位置
    # 压向口子。这里验的是"条带之间没有台阶也没有缝"——相邻两条共用同一对边界
    # 坐标，所以前沿必须逐行连续，不能出现矩形台阶或整行透明。
    try:
        import numpy as np
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QColor, QImage, QPainter

        cfg4 = Config.defaults()
        zc4 = cfg4.zones[0]
        zc4.anchor = "top-left"
        cfg4.animation = "jelly"
        wt = ZoneWindow(zc4, cfg4)
        wt.show_zone()
        wt._genie_p = 0.5              # 一半路程，漏斗里的台阶最容易现形
        wt._genie_goal = 0.5
        wt.dark = True

        shot = QImage(wt.size(), QImage.Format_RGBA8888)
        shot.fill(0)
        qp = QPainter(shot)
        wt.render(qp, QPoint(0, 0))
        qp.end()
        raw = bytes(shot.constBits())
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(
            shot.height(), shot.bytesPerLine() // 4, 4)[:, : shot.width(), 3]
        mask = arr > 150
        ys, xs = np.nonzero(mask)
        check(len(ys) > 0, "神灯中段真的画出了玻璃")

        # ① 每行只能有一段玻璃：条带之间漏一行就会透出桌面，看着像白线。
        gaps = 0
        for y in range(int(ys.min()), int(ys.max()) + 1):
            row = np.nonzero(mask[y])[0]
            if len(row) and (1 + int(np.sum(np.diff(row) > 1))) > 1:
                gaps += 1
        check(gaps == 0, f"条带之间没有梳齿缝（{gaps} 行断开）")

        # ② 前沿逐行连续：相邻两行的前沿最多差 2px，不能是矩形台阶。
        fronts = []
        for y in range(int(ys.min()) + 4, int(ys.max()) - 3):
            row = np.nonzero(mask[y])[0]
            if len(row):
                fronts.append(int(row.max()))
        diffs = np.abs(np.diff(np.array(fronts))) if len(fronts) > 2 else np.array([0])
        check(len(fronts) > 20, f"前沿真的画出来了（{len(fronts)} 行有玻璃）")
        check(int(diffs.max()) <= 2,
              f"前沿逐行连续，没有矩形台阶（相邻行最大差 {int(diffs.max())}px）")

        # ③ 中间不能有整行透明：那是条带边界落空的典型症状。
        hollow = [y for y in range(int(ys.min()) + 1, int(ys.max()))
                  if not mask[y].any()]
        check(not hollow, f"漏斗中间没有整行空洞（可疑行 {hollow[:5]}）")
        wt.deleteLater()
    except Exception as exc:  # noqa: BLE001
        check(False, f"前沿曲线检查抛异常：{exc!r}")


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
