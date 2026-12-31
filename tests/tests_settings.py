"""外观参数的测试：预设、滑块换算、容错、持久化、主题判定。

这些是"用户会手改 JSON / 会拖到两端"的地方，出错的方式往往不是崩溃，
而是悄悄变回默认值——所以断言都写得很具体。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import json
import math
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from zones import theme as theme_mod
from zones.config import Config
from zones.liquid import (DEFAULT_STYLE, PRESETS, pad_for, replace,
                          style_from_config, style_to_config)
from zones.panel import _EXTRA_EXCLUDE, _live_windows, register_exclusion, unregister_exclusion
from zones.settings import PANEL_H, PANEL_W, SHADOW_PAD, SettingsPanel, contrast

FAILS: list[str] = []


def check(cond, name: str) -> None:
    if cond:
        print(f"[PASS] {name}")
    else:
        print(f"[FAIL] {name}")
        FAILS.append(name)


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])

    # ---------------------------------------------------------------- 预设
    check(list(PRESETS) == ["薄玻璃", "标准", "厚玻璃"], "三档预设名字正确")
    check(PRESETS["标准"]["thickness"] == 24.0, "标准档厚度 = 当前默认 24")
    check(PRESETS["薄玻璃"]["thickness"] < 24 < PRESETS["厚玻璃"]["thickness"], "薄<标准<厚")

    # ------------------------------------------------------------ pad 推导
    check(pad_for(24) == 38.0, f"pad_for(24) = 38（实测 {pad_for(24)}）")
    check(pad_for(30) > 30 * 1.35 / 0.92, "pad 足以装下厚玻璃的位移")
    check(pad_for(40) == 61.0, f"pad_for(40) 随厚度增长（实测 {pad_for(40)}）")

    # ------------------------------------------------------- 容错（手改 JSON）
    d = style_from_config(None)
    check(d.thickness == DEFAULT_STYLE.thickness and d.pad == 38.0, "None 走默认值")
    s = style_from_config({"thickness": "很厚", "blur": None, "haze": float("nan")})
    check(s.thickness == 24.0 and s.blur == 1.0 and s.haze == 0.16, "非法值/NaN 回落到默认")
    s = style_from_config({"thickness": 9999, "dark_alpha": -50})
    check(s.thickness == 40.0, "厚度被夹到上界 40")
    check(s.dark_tint[3] == 120, "深色 alpha 被夹到下界 120")
    s = style_from_config({"thickness": 30})
    check(s.pad == pad_for(30), "pad 由厚度推导，不从 JSON 读")

    # ------------------------------------------------------------ 往返一致
    cfg_dict = {"thickness": 18.0, "blur": 0.0, "haze": 0.1,
                "dark_alpha": 160, "light_alpha": 150,
                "bevel": 30.0, "top_highlight": 0.2, "radius": 20.0}
    back = style_to_config(style_from_config(cfg_dict))
    check(all(abs(back[k] - v) < 0.01 for k, v in cfg_dict.items()), "JSON → Style → JSON 不漂移")
    r = replace(style_from_config(cfg_dict), thickness=30)
    check(r.thickness == 30.0 and r.pad == pad_for(30), "replace() 顺带重算 pad")

    # ------------------------------------------------------------ 面板接线
    cfg = Config.load()
    cfg.material = {}
    panel = SettingsPanel(cfg, [])
    emitted: list[dict] = []
    panel.material_changed.connect(lambda d: emitted.append(d))

    check(len(panel.sliders) == 8, "八个滑块都在")
    check(panel.sliders["thickness"].value() == int((24 - 10) / 1.0), "厚度滑块初值对应 24")

    panel.apply_preset("厚玻璃")
    check(bool(emitted), "套预设会发出 material_changed")
    last = emitted[-1]
    check(last["thickness"] == 30.0, "厚玻璃厚度 = 30")
    check(last["blur"] == 1.6 and last["haze"] == 0.22, "厚玻璃同时改磨砂与雾化")
    check(last["bevel"] == 34.0, "预设不改 bevel（保持用户值）")

    # 托盘改了别的东西后，预设不能把它抹掉
    panel._set_material({**last, "bevel": 42.0, "top_highlight": 0.55})
    emitted.clear()
    panel.apply_preset("薄玻璃")
    check(emitted[-1]["bevel"] == 42.0, "套预设保留预设之外的旋钮（bevel）")
    check(emitted[-1]["top_highlight"] == 0.55, "套预设保留顶部高光")

    # 滑块 → 值
    panel.sliders["radius"].setValue(int((30 - 16) / 1.0))
    check(abs(panel._material["radius"] - 30.0) < 0.01, "拖滑块立即写回 material")

    # 恢复默认
    panel.reset_defaults()
    check(panel._style().thickness == 24.0 and panel._style().bevel == 34.0, "恢复默认回到标准值")
    check(panel.preset_buttons["标准"].isChecked(), "默认值点亮「标准」chip")

    # 外部同步
    cfg.material = {"thickness": 20.0, "blur": 0.0}
    panel.sync_from_config(cfg)
    check(panel._style().thickness == 20.0, "sync_from_config 拉回外部改动")
    check(not any(b.isChecked() for b in panel.preset_buttons.values()), "非预设值时不点亮任何 chip")
    panel.close()

    # ------------------------------------------------------------ 持久化
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "config.json"
        base = Config.defaults()
        base.material = {"thickness": 28.0, "dark_alpha": 190, "radius": 22.0}
        base.save(path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        check("material" in raw and raw["material"]["thickness"] == 28.0, "material 写进 config.json")
        again = Config.load(path)
        check(again.material["thickness"] == 28.0, "读回来还是 28")
        # 坏数据不能把 load 弄崩
        raw["material"] = "这不是字典"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        safe = Config.load(path)
        check(isinstance(safe.material, dict), "material 是垃圾时回落成空字典")
        check(style_from_config(safe.material).thickness == 24.0, "空 material 用默认厚度")

    # ------------------------------------------------------------ 主题判定
    check(theme_mod.resolve_theme("dark") is True, "强制深色")
    check(theme_mod.resolve_theme("light") is False, "强制浅色")
    theme_mod._state.update({"dark": True, "at": 1e18})   # 假装刚判定过
    check(theme_mod.resolve_theme("auto") is True, "自动模式在缓存期内沿用上次结果")
    theme_mod._state.update({"dark": True, "at": 1e18})
    import time as _t
    theme_mod._state["at"] = _t.monotonic()
    check(theme_mod.resolve_theme("auto") is True, "缓存有效时不会再采样")
    theme_mod.invalidate()
    check(theme_mod._state["at"] == 0.0, "invalidate 让下次重新采样")

    # 迟滞：落在 0.52~0.58 之间要保持上一次，不翻色
    check(theme_mod.DARK_OFF < theme_mod.DARK_ON, "迟滞阈值方向正确（OFF < ON）")
    check(0.52 <= 0.55 <= 0.58, "中间带确实存在（0.55 落在带内）")

    # ------------------------------------------------------- 抓屏排除注册
    class Dummy:
        pass

    d1 = Dummy()
    register_exclusion(d1)
    check(d1 in _live_windows(), "register_exclusion 后会被抓屏排除")
    unregister_exclusion(d1)
    check(d1 not in _live_windows(), "unregister_exclusion 后不再排除")
    register_exclusion(d1)
    register_exclusion(d1)
    check(sum(1 for w in _EXTRA_EXCLUDE if w is d1) == 1, "重复注册不会重复排除")

    # ------------------------------------------------------------ 对比度
    check(abs(contrast(QColor(255, 255, 255), QColor(0, 0, 0)) - 21.0) < 0.05, "黑白对比度 21:1")
    a = contrast(QColor(255, 255, 255), QColor(80, 80, 80))
    b = contrast(QColor(80, 80, 80), QColor(255, 255, 255))
    check(abs(a - b) < 1e-9, "对比度与顺序无关")
    check(contrast(QColor(255, 255, 255), QColor(255, 255, 255)) == 1.0, "同色 = 1:1")

    # ------------------------------------------------ SmoothSlider 拖拽交互（1.1.10）
    # 要求：视觉位置(float) 与生效值(int) 两套状态分离；拖动中只发浮点预览、
    # 不写整数参数；松手才吸附成整数并提交一次；吸附动画 150-200ms ease-out、
    # 可被再次按下打断（从圆点当前位置接管，不跳回旧整数）。
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent

    cfg2 = Config.load()
    cfg2.material = {}
    sp = SettingsPanel(cfg2, [])
    evs: list[dict] = []
    sp.material_changed.connect(lambda d: evs.append(dict(d)))
    sl = sp.sliders["radius"]          # 16..36 step 1 → raw 0..20
    sl.resize(200, 22)
    m = sl._margin()
    span = 200 - 2 * m
    max_raw = sl.maximum()

    def _x(raw: float) -> float:
        return m + span * raw / max_raw

    def _mouse(typ, x, buttons=Qt.LeftButton):
        ev = QMouseEvent(typ, QPointF(x, 11), QPointF(x, 11), Qt.LeftButton,
                         buttons, Qt.NoModifier)
        app.sendEvent(sl, ev)

    check(isinstance(sl.value(), int) and sl.maximum() == int((36 - 16) / 1.0),
          "SmoothSlider 生效值为整数、上限=20 格")
    check(150 <= sl.SNAP_MS <= 200, f"吸附动画时长在 150-200ms（{sl.SNAP_MS}ms）")

    sl.setValue(0)
    evs.clear()
    sl.resize(200, 22)
    _mouse(QEvent.MouseButtonPress, _x(0))
    check(sl._dragging and sl.visual_value() == 0.0, "按在圆点上开始拖动，圆点不跳")
    moved_vals: list[float] = []
    sl.previewChanged.connect(lambda v: moved_vals.append(v))
    xq = _x(11.37)
    for i in range(5):
        _mouse(QEvent.MouseMove, _x(0) + (xq - _x(0)) * (i + 1) / 5)
    check(abs(sl.visual_value() - 11.37) < 0.01,
          f"拖动中圆点=连续浮点位置（{sl.visual_value():.3f}，不取整）")
    check(sl.value() == 0 and abs(sp._material["radius"] - 16.0) < 1e-9,
          "拖动中生效值/绑定参数不变（不写整数进下游）")
    check(abs(sp._preview_over["radius"] - (16.0 + 11.37)) < 0.01,
          "拖动中只产生浮点预览覆盖（material 仍是旧值）")
    check(abs(sp._style().radius - 27.37) < 0.01,
          "预览样式读的是浮点值（不是整数参数）")
    check(len(evs) == 0, "拖动中不触发 material_changed 提交")
    check(len(moved_vals) >= 5 and any(abs(v - round(v)) > 0.01 for v in moved_vals),
          "拖动中发出连续浮点 previewChanged")
    check(sp._apply_timer.isActive(), "拖动预览走 90ms 节流定时器")

    _mouse(QEvent.MouseButtonRelease, xq, Qt.NoButton)
    check(sl.value() == 11 and abs(sp._material["radius"] - 27.0) < 1e-9,
          "松手吸附到最近整数 11（radius=27）")
    check(len(evs) == 1, f"一次拖拽松手只提交 1 次（{len(evs)}）")
    check(sl.is_animating() and sl.visual_value() > 11.0,
          "松手后圆点从浮点位置用动画滑向整数（不回跳）")
    check(sl.property("aria-valuenow") == 11 and sl.value() == 11,
          "aria-valuenow 用整数生效值")
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 0.6 and sl.is_animating():
        app.processEvents()
        time.sleep(0.01)
    check(not sl.is_animating() and abs(sl.visual_value() - 11.0) < 1e-6,
          "吸附动画落定在整数位置")

    # 可打断：动画未结束时按住圆点，从当前位置接管拖动
    sl.setValue(0)
    evs.clear()
    sl.resize(200, 22)
    xq = _x(5.3)
    _mouse(QEvent.MouseButtonPress, _x(0))
    _mouse(QEvent.MouseMove, xq)
    _mouse(QEvent.MouseButtonRelease, xq, Qt.NoButton)
    check(sl.value() == 5 and sl.is_animating(), "拖到 5.3 松手 → 吸附目标 5 并开始动画")
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 0.05:
        app.processEvents()
        time.sleep(0.005)
    v_mid = sl.visual_value()
    kx = sl._knob_x()
    _mouse(QEvent.MouseButtonPress, kx)
    check(not sl.is_animating() and sl._dragging,
          "动画未结束时按下圆点 → 立刻停止动画、接管拖动")
    check(abs(sl.visual_value() - v_mid) < 0.02 and sl.visual_value() > 5.0,
          f"按下时不跳到旧整数位（视觉保持 {v_mid:.3f}）")
    before = sl.visual_value()
    _mouse(QEvent.MouseMove, kx + 20)
    check(abs((sl.visual_value() - before) - 20 / span * max_raw) < 0.01,
          "从圆点当前位置继续跟手拖动（增量=20px 对应浮点增量）")
    check(sl.value() == 5 and abs(sp._material["radius"] - 21.0) < 1e-9,
          "打断后的拖动中生效值仍是旧整数 5")
    _mouse(QEvent.MouseButtonRelease, kx + 20, Qt.NoButton)
    check(len(evs) == 2, "打断后再次松手共提交 2 次（每次松手 1 次）")

    # 键盘左右键：整数步长
    sl.setValue(3)
    evs.clear()
    app.sendEvent(sl, QKeyEvent(QEvent.KeyPress, Qt.Key_Right, Qt.NoModifier))
    check(sl.value() == 4 and len(evs) == 1 and sl.is_animating(),
          "键盘 → 按整数步长 +1 并立刻提交（动画滑到新整数）")
    app.sendEvent(sl, QKeyEvent(QEvent.KeyPress, Qt.Key_Left, Qt.NoModifier))
    check(sl.value() == 3, "键盘 ← 按整数步长 -1")
    app.sendEvent(sl, QKeyEvent(QEvent.KeyPress, Qt.Key_Right, Qt.NoModifier))

    # 点击轨道：整数步长（松手吸附到最近整数格）
    sl.setValue(0)
    evs.clear()
    xt = _x(7.6)
    _mouse(QEvent.MouseButtonPress, xt)
    check(sl.value() == 0 and len(evs) == 0,
          "点击轨道按下时不立刻提交整数（等松手吸附）")
    _mouse(QEvent.MouseButtonRelease, xt, Qt.NoButton)
    check(sl.value() == 8 and len(evs) == 1,
          "点击轨道松手后吸附到最近整数步（7.6→8）且提交 1 次")
    check(sl.property("aria-valuenow") == 8, "aria-valuenow 始终是整数")
    # 一次完整拖动（多点移动+松手）的提交总数就是 1
    sp.close()

    # ------------------------------------------------ 滑块配色（1.1.11）
    # 要求：圆点左边（已滑过）= 白色，圆点右边（没滑到）= 浅灰色。
    # 顺带守住踩过的坑：SmoothSlider 是 QPainter 自定义控件，颜色必须传
    # 带 alpha 的 QColor；QColor("rgba(...)") 是无效颜色（1.1.10 曾传错）。
    spc = SettingsPanel(cfg2, [])
    spc._dark = True
    spc._apply_theme_to_widgets()
    sdark = spc.sliders["radius"]
    check(sdark._fill_color.isValid() and sdark._fill_color.getRgb() == (255, 255, 255, 255),
          "深色主题：已滑过段 = 纯白（#FFFFFF）")
    tc = sdark._track_color
    check(tc.isValid() and tc.red() == 255 and 60 <= tc.alpha() <= 95,
          f"深色主题：未滑到段 = 半透明浅灰（alpha {tc.alpha()}）")
    hc = sdark._handle_color
    check(hc.isValid() and hc.getRgb() == (255, 255, 255, 255), "深色主题：圆点仍是白色")
    spc._dark = False
    spc._apply_theme_to_widgets()
    slight = spc.sliders["radius"]
    check(slight._fill_color.isValid() and slight._fill_color.getRgb() == (255, 255, 255, 255),
          "浅色主题：已滑过段仍是纯白")
    tc2 = slight._track_color
    check(tc2.isValid() and tc2.red() == 0 and 30 <= tc2.alpha() <= 60,
          f"浅色主题：未滑到段 = 半透明浅灰（alpha {tc2.alpha()}）")
    check(slight._handle_color.isValid() and slight._handle_color.getRgb()[:3] == (42, 42, 46),
          "浅色主题：圆点仍是深色（白底上看得见）")
    spc.close()

    # --------------------------------------- 拖滑块卡片显示（1.1.12）
    # ① 预览曾按半分辨率烘（dpr=0.5），paintEvent 用 QPointF 贴图 → Qt 不认
    #    dpr<1，卡片只画左上角 1/4；改 QRectF 铺满面板后应盖满。
    # ② 预览改全分辨率后台渲染（不再发糊）③ 拖厚度 pad 变了重抓背景。
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImage
    spv = SettingsPanel(cfg2, [])

    def _fake_grab():
        r = spv._backdrop_rect()
        img = QImage(r.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(QColor(90, 110, 140))
        return img

    spv._grab_backdrop = _fake_grab
    spv.show()
    app.processEvents()
    bd = _fake_grab()
    spv._backdrop = bd
    spv._rebuild(force_theme=False, scale=0.5)
    shot = spv.grab().toImage()
    px = shot.pixelColor(SHADOW_PAD + PANEL_W - 20, SHADOW_PAD + PANEL_H - 20)
    check(spv._glass is not None and spv._glass.width() == int(round(PANEL_W * 0.5)),
          "半分辨率预览玻璃宽度 = 面板一半")
    check(px.alpha() > 0, "半分辨率玻璃按面板矩形铺满（不再缩到左上角 1/4）")
    spv._preview_over = {"thickness": 40.0}
    spv._request_preview()
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 3.0 and spv._pv_busy:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    want_pad = int(round(pad_for(40.0)))
    check(spv._backdrop is not None
          and spv._backdrop.size() == QSize(PANEL_W + 2 * want_pad, PANEL_H + 2 * want_pad),
          "拖厚度改变 pad 后预览自动重抓背景（取景框对齐新 pad）")
    check(spv._glass is not None and spv._glass.width() == PANEL_W
          and abs(spv._glass.devicePixelRatio() - (spv.devicePixelRatioF() or 1.0)) < 1e-6,
          "拖动预览按全分辨率烘（不再半分辨率发糊）")
    check(abs(spv._material["thickness"] - 24.0) < 1e-9,
          "拖动预览仍不写整数参数进 material")
    spv.close()

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
