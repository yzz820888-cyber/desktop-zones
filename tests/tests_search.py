"""搜索浮窗的测试：拼音、匹配排序、几何、键盘行为、材质接线。

搜索最容易坏的地方不是崩溃，而是"看起来能用但排得不对"——
打 wx 找不到微信、打 steam 被某个中文名挤到第二页、回车被输入法吃掉。
所以断言都盯着具体结果，不写"返回了非空列表"这种糊弄话。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import os
import sys

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from zones import search as S
from zones.config import Config
from zones.panel import _live_windows, register_exclusion
from zones.search import (FIELD_H, GAP, HINT_H, PANEL_H, PANEL_W, ROW_H, PAD,
                          SHADOW_PAD, TRIGGER_H, VISIBLE_ROWS, Hit, HoverTimer,
                          SearchPanel, build_index, match_entries, panel_geometry,
                          pinyin_keys, trigger_at, trigger_band)

FAILS: list[str] = []


def check(cond, name: str) -> None:
    if cond:
        print(f"[PASS] {name}")
    else:
        print(f"[FAIL] {name}")
        FAILS.append(name)


def hit(name: str, path: str = "", is_dir: bool = False) -> Hit:
    return Hit(name=name, path=path or f"C:/x/{name}.lnk", is_dir=is_dir,
               kind="folders" if is_dir else "apps").prepare()


def key(panel: SearchPanel, k: int, mods=Qt.NoModifier) -> bool:
    ev = QKeyEvent(QKeyEvent.KeyPress, k, mods)
    return panel.eventFilter(panel._edit, ev)


def run_frames(w: SearchPanel, frames: int, start: float = 3000.0,
               clock: list[float] | None = None,
               record_y: bool = False) -> list:
    """用假时钟推进 `frames` 帧，返回每帧的 `_tf`（`record_y` 时返回 (tf, 窗口 y)）。

    用假时钟而不是 `time.sleep`：真等 90 帧要 1.5 秒，一套测试跑下来就没法
    反复跑了；而且真时钟下机器一忙，帧数就对不上，断言会假失败。
    """
    clock = clock if clock is not None else [start]
    real = S.time.monotonic
    S.time.monotonic = lambda: clock[0]
    out: list[tuple] = []
    ys: list[int] = []
    try:
        w._last = clock[0]
        # 必须覆盖成假时钟：`open_at_cursor()` 用的是真 `time.monotonic()`，
        # 不覆盖的话 `now - _anim_t0` 会算成负数，漾开的内容淡入永远停在 0。
        w._anim_t0 = clock[0]
        for _ in range(frames):
            clock[0] += 1 / 60
            w._tick()
            out.append(w._tf)
            ys.append(w.y())
    finally:
        S.time.monotonic = real
    if record_y:
        return out, ys
    return out


def run_genie(w: SearchPanel, frames: int) -> list[float]:
    """推进 `frames` 帧，返回每帧的神灯进度 p（1 = 全吸进顶边，0 = 完全展开）。"""
    out: list[float] = []
    clock = [3000.0]
    real = S.time.monotonic
    S.time.monotonic = lambda: clock[0]
    try:
        w._last = clock[0]
        w._anim_t0 = clock[0]
        for _ in range(frames):
            clock[0] += 1 / 60
            w._tick()
            out.append(w._genie_p)
    finally:
        S.time.monotonic = real
    return out


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])

    # ------------------------------------------------------------ 拼音
    full, ini = pinyin_keys("微信")
    check(full.split("|")[0] == "weixin" and ini.split("|")[0] == "wx",
          f"微信 → weixin/wx（实测 {full}/{ini}）")
    full, ini = pinyin_keys("百度一下，你就知道")
    check(full.startswith("baiduyixia") and ini.startswith("bdyx"),
          f"长中文名取拼音，标点被丢掉（实测 {full[:12]}/{ini[:8]}）")
    full, ini = pinyin_keys("Steam")
    check(full == "steam" and ini == "steam", "英文名原样小写，不当拼音处理")
    # 多音字要全部收进来：只收第一个读音的话，用户按自己的念法就搜不到
    full, ini = pinyin_keys("重庆")
    check("chongqing" in full.split("|") and "zhongqing" in full.split("|"),
          f"多音字两个读音都收（实测 {full}）")
    # 表里没有的字（生僻字/扩展区）不能抛，只是没有拼音
    check(pinyin_keys("𠀀") == ("", ""), "表外的字返回空串而不是崩")

    # ------------------------------------------------------------ 单词语义
    h = hit("微信")
    check(S._token_score("微信", h) == 0, "整个名字相同 → 0 分")
    check(S._token_score("微", h) == 1, "名字前缀 → 1 分")
    check(S._token_score("weixin", h) == 4, "全拼前缀 → 4 分")
    check(S._token_score("eixin", h) == 5, "全拼中段 → 5 分")
    check(S._token_score("wx", h) == 6, "首字母前缀 → 6 分")
    check(S._token_score("zzz", h) is None, "不匹配 → None")
    e = hit("Steam")
    check(S._token_score("steam", e) == 0, "英文名精确匹配 0 分")

    # ------------------------------------------------------------ 排序
    index = [hit("微信读书"), hit("微信"), hit("微店"), hit("Steam"), hit("计算器")]
    names = [x.name for x in match_entries(index, "微信")]
    check(names[0] == "微信", f"精确同名排第一（实测 {names[:2]}）")
    check(names[1] == "微信读书", f"名字前缀排第二（实测 {names[:2]}）")
    check([x.name for x in match_entries(index, "wx")][:2] == ["微信读书", "微信"]
          or [x.name for x in match_entries(index, "wx")][0] == "微信",
          "wx 能命中中文名的首字母")
    check([x.name for x in match_entries(index, "steam")][0] == "Steam",
          "打 steam 不会被拼音里含 steam 的中文名挤下去")
    check(match_entries(index, "根本没有这个") == [], "搜不到就是空列表")

    # 多词：每个词都得命中，顺序无关
    two = [hit("Steam 游戏"), hit("Steam 音乐"), hit("Steam")]
    got = [x.name for x in match_entries(two, "steam 音乐")]
    check(got == ["Steam 音乐"], f"空格分词后要全部命中（实测 {got}）")

    # 空查询只给最近打开过的，不糊一屏
    check(len(match_entries(build_index(), "")) <= 8, "空查询最多 8 条")

    # ------------------------------------------------------------ 索引
    idx = build_index()
    check(len(idx) > 0, f"桌面索引不是空的（{len(idx)} 条）")
    check(all(x.key for x in idx), "每条都算过小写 key")
    # 置顶里已经在桌面上的路径不能重复出现
    if idx:
        same = build_index([idx[0].path])
        check(len(same) == len(idx), "重复路径被去重（置顶项本来就在桌面）")

    # ------------------------------------------------------------ 几何
    check(PANEL_H == PAD * 2 + FIELD_H + GAP + VISIBLE_ROWS * ROW_H + HINT_H,
          f"面板高度由各行拼出来（{PANEL_H}）")
    g = panel_geometry(QRect(0, 0, 1920, 1040))
    check(g.width() == PANEL_W and g.height() == PANEL_H, "面板尺寸不变")
    # QRect 的 right 是含端点的，所以左右留白要相等而不是 center().x() 等于 960
    check(g.left() - 0 == 1919 - g.right(),
          f"左右留白相等（左 {g.left() - 0} / 右 {1919 - g.right()}）")
    check(g.left() == 640, f"1920 宽的工作区里左边留 640（实测 {g.left()}）")
    check(g.top() == 64, f"距工作区顶边 64（实测 {g.top()}）")
    g2 = panel_geometry(QRect(1920, 0, 1600, 900))
    check(g2.left() - 1920 == 3519 - g2.right(),
          f"第二块屏相对它自己居中（左 {g2.left() - 1920} / 右 {3519 - g2.right()}）")
    check(g2.left() == 1920 + 480, f"第二块屏起点按它自己的宽度算（实测 {g2.left()}）")
    small = panel_geometry(QRect(0, 0, 500, 300))
    check(small.left() >= 0 and small.top() >= 0, "工作区比面板还小时不会跑到负坐标")

    # ------------------------------------------------------------ 贴顶触发带
    scr = S.QGuiApplication.primaryScreen()
    band = trigger_band(scr)
    work = scr.availableGeometry()
    check(band.width() == PANEL_W and band.height() == TRIGGER_H,
          f"触发带和面板一样宽、只有 {TRIGGER_H}px 高（实测 {band.width()}x{band.height()}）")
    check(band.top() == work.top(), f"贴在工作区最上沿（{band.top()} vs {work.top()}）")
    check(band.left() - work.left() == work.right() - band.right(),
          f"左右留白相等（左 {band.left() - work.left()} / 右 {work.right() - band.right()}）")
    # 高度窄是关键：太厚的话最大化窗口的标题栏也会被算进来
    check(TRIGGER_H <= 16, f"触发带不超过 16px（{TRIGGER_H}），免得误触标题栏")

    mid = band.center().x()
    check(trigger_at(QPoint(mid, band.top())), "带上沿正中 → 命中")
    check(trigger_at(QPoint(mid, band.bottom())), "带下沿正中 → 命中（含端点）")
    check(not trigger_at(QPoint(mid, band.bottom() + 1)), "带子下面 1px → 不命中")
    check(not trigger_at(QPoint(band.left() - 1, band.top())), "左边外面 1px → 不命中")
    check(not trigger_at(QPoint(band.right() + 1, band.top())), "右边外面 1px → 不命中")
    check(not trigger_at(QPoint(mid, 400)), "屏幕中间 → 不命中")

    # HoverTimer：六种时序
    ht = HoverTimer(dwell_s=0.11, grace_s=0.20)
    check(ht.step(1.0, True) == "wait", "刚进触发带：先等，不立刻开")
    check(ht.step(1.05, True) == "wait", "停留未满 dwell：继续等")
    check(ht.step(1.12, True) == "open", "停留满 dwell：该开了")
    check(ht.step(1.20, False) == "wait", "刚离开：先等 grace")
    check(ht.step(1.30, False) == "wait", "离开未满 grace：还不收")
    check(ht.step(1.45, False) == "close", "离开满 grace：该收了")
    ht.reset()
    check(ht.step(3.0, True) == "wait" and ht.step(3.5, True) == "open",
          "reset 之后重新计时")
    # 半路折返：离开不足 grace 又回来，不该被收
    ht.reset()
    ht.step(5.0, True)
    ht.step(5.2, True)
    check(ht.step(5.3, False) == "wait", "离开")
    check(ht.step(5.35, True) == "open", "半路折返：回来时 dwell 已满，立刻开而不是重新计时")
    # 用户刚关掉：鼠标还压在带子里也不能马上又开
    ht2 = HoverTimer(dwell_s=0.11, grace_s=0.20)
    ht2.step(1.0, True)
    ht2.step(1.2, True)
    ht2.block()
    check(ht2.step(1.3, True) == "wait", "刚关掉又压在带子里：不许立刻重开")
    check(ht2.step(1.6, True) == "wait", "再过一会儿也还是压着：仍不许开")
    check(ht2.step(1.7, False) == "wait", "离开一次")
    check(ht2.step(1.8, True) == "wait", "重新进来：从头计时")
    check(ht2.step(1.95, True) == "open", "停留够了才开")

    # ------------------------------------------------------------ 面板本体
    cfg = Config.load()
    panel = SearchPanel(cfg)
    check(not (panel.windowFlags() & Qt.WindowDoesNotAcceptFocus),
          "搜索面板故意允许拿焦点（要能打字）")
    check(panel.windowFlags() & Qt.FramelessWindowHint, "无边框")
    check(panel.windowFlags() & Qt.WindowStaysOnTopHint, "置顶")
    check(panel.width() == PANEL_W + SHADOW_PAD * 2, "窗口比面板四周各大一圈放投影")
    check(panel._panel_rect() == QRect(SHADOW_PAD, SHADOW_PAD, PANEL_W, PANEL_H),
          "面板矩形从投影留白里开始")

    ed = panel._editor_geometry()
    field_x0, field_y0 = SHADOW_PAD + PAD, SHADOW_PAD + PAD
    check(ed.left() > field_x0 + 30, "输入框给放大镜留了位置")
    check(ed.right() <= field_x0 + PANEL_W - PAD, "输入框不越出输入条右边")
    check(field_y0 <= ed.top() and ed.bottom() <= field_y0 + FIELD_H, "输入框竖着居中在输入条内")

    # ------------------------------------------------------------ 键盘
    panel._index = [hit("微信"), hit("微信读书"), hit("Steam")]
    panel._recompute("微信")
    check(panel._sel == 0 and len(panel._hits) == 2, "输入后选中项回到第一条")
    key(panel, Qt.Key_Down)
    check(panel._sel == 1, "↓ 往下选")
    key(panel, Qt.Key_Down)
    check(panel._sel == 0, "选到底再往下绕回第一条")
    key(panel, Qt.Key_Up)
    check(panel._sel == 1, "↑ 往上选")

    got: list[str] = []
    panel.picked.connect(got.append)
    key(panel, Qt.Key_Escape)
    check(got == [], "Esc 只关闭，不打开任何东西")

    panel._sel = 1
    panel._edit.preedit = "weix"          # 输入法正在拼字
    blocked = key(panel, Qt.Key_Return)
    check(blocked is False and got == [], "输入法拼字时空格/回车交给输入法，不打开条目")

    panel._edit.preedit = ""
    key(panel, Qt.Key_Return)
    check(got == [panel._hits[1].path], f"回车打开选中项（{got}）")

    # 鼠标落点 → 行号
    panel._hits = [hit(f"项{i}") for i in range(10)]
    panel._scroll_now(0.0)
    panel._sel = 0
    x0 = SHADOW_PAD + PAD + 20
    y_of = lambda row: SHADOW_PAD + PAD + FIELD_H + GAP + row * ROW_H + ROW_H // 2
    check(panel._row_at(QPoint(x0, y_of(0))) == 0, "点在第一条上 → 0")
    check(panel._row_at(QPoint(x0, y_of(6))) == 6, "点在第七条上 → 6")
    check(panel._row_at(QPoint(x0, SHADOW_PAD + PAD + 5)) == -1, "点在输入条上不算行")
    check(panel._row_at(QPoint(2, y_of(0))) == -1, "点在投影留白上不算行")
    panel._scroll_now(3.0)
    check(panel._row_at(QPoint(x0, y_of(0))) == 3, "滚过之后行号加上滚动位置")
    panel._scroll_now(2.5)          # 卡在两行中间：上半像素处是第 2 条
    check(panel._row_at(QPoint(x0, int(y_of(0) - ROW_H * 0.5))) == 2,
          "滚动到半行时按实际位置算落点（不是整数行号）")
    panel._scroll_now(0.0)

    # 滚轮：改成连续滚动（滚轮只改目标，画面按弹簧追）
    panel._scroll_now(0.0)
    panel._sel = 0
    panel.wheelEvent(QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(0, 0),
                                 QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                                 Qt.ScrollUpdate, False))
    check(panel._scroll.target == 3.0, f"滚一格 = 目标下移 3 行（{panel._scroll.target}）")
    check(panel._scroll.value == 0.0, "目标改了但画面还没跳（弹簧从当前位置开始追）")
    # 弹簧推进：位置连续变化，且不会一步跨到终点
    seen: list[float] = []
    for _ in range(30):
        panel._scroll.update(1 / 60)
        seen.append(panel._scroll.value)
    check(0.0 < seen[0] < 0.6, f"第一帧只走一点点（{seen[0]:.3f} 行）")
    check(all(b >= a - 1e-9 for a, b in zip(seen, seen[1:])), "滚动过程中不倒退")
    check(abs(seen[-1] - 3.0) < 0.02, f"半秒内追到目标（{seen[-1]:.3f}）")
    check(len({round(v, 2) for v in seen}) > 8, "经过多个中间位置（不是一跳到位）")
    # 到头夹住
    for _ in range(20):
        panel.wheelEvent(QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(0, 0),
                                     QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                                     Qt.ScrollUpdate, False))
    check(panel._scroll.target == float(len(panel._hits) - VISIBLE_ROWS),
          f"滚到底停在最后一行（{panel._scroll.target}）")
    check(panel._scroll.target >= 0.0, "不会滚成负数")

    # 停手之后吸附到整行：滚动途中是连续像素，停在 2.37 行的话整屏文字
    # 一直落在半像素上会发虚。这里用假时钟跑真正的 _tick（吸附逻辑在它里面）。
    panel._scroll_now(0.0)
    panel._anim.value = 1.0
    panel._anim.target = 1.0
    panel.wheelEvent(QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(0, -30),
                                 QPoint(0, 0), Qt.NoButton, Qt.NoModifier,
                                 Qt.ScrollUpdate, False))
    check(abs(panel._scroll.target - 30.0 / ROW_H) < 1e-6,
          f"触控板 30px = 0.68 行，不按整格算（{panel._scroll.target:.3f}）")
    clock = [1000.0]
    real_monotonic = S.time.monotonic
    S.time.monotonic = lambda: clock[0]
    try:
        panel._last = clock[0]
        for _ in range(120):
            clock[0] += 1 / 60
            panel._tick()
    finally:
        S.time.monotonic = real_monotonic
    check(abs(panel._scroll.value - round(panel._scroll.value)) < 1e-6,
          f"停手后吸附到整行（{panel._scroll.value:.4f}）")
    check(panel._top == round(panel._scroll.value),
          f"_top 跟着吸到同一行（{panel._top}）")

    # ------------------------------------------------------------ 打开与关闭
    panel.open_at_cursor()
    viewport = S.screen_for_cursor().availableGeometry()
    want = panel_geometry(viewport)
    check(not panel.isVisible() or panel.x() == want.x() - SHADOW_PAD,
          f"窗口 x = 面板 x - 留白（{panel.x()} vs {want.x() - SHADOW_PAD}）")
    check(panel in _live_windows(), "显示时登记抓屏排除（否则自己的玻璃被烘进背景）")
    check(len(panel._index) > 0, "打开时重建索引")

    # 动画停稳后窗口正好落在面板位置
    panel._anim.value, panel._anim.velocity, panel._anim.target = 1.0, 0.0, 1.0
    panel._tick()
    check(panel.y() == want.y() - SHADOW_PAD, f"停稳后 y 对齐（{panel.y()}）")
    before = panel.pos()
    panel._tick()
    check(panel.pos() == before, "停稳后不再抖动")

    closed: list[int] = []
    panel.closed.connect(lambda: closed.append(1))
    panel._no_exit_anim = True          # 这一条只验"关掉之后的状态"，退场另有专测
    panel.close()
    check(not panel.isVisible(), "关闭后不可见")
    check(panel not in _live_windows(), "关闭后撤销抓屏排除")
    check(closed == [1], "closeEvent 发出 closed（主程序靠它清引用）")
    check(panel._glass is None and panel._shadow is None, "关闭时把大图还给系统")

    # ------------------------------------------------------------ 悬停唤出的收回
    p2 = SearchPanel(cfg)
    p2.open_at_cursor(hover=True)
    check(p2._hover_opened, "悬停打开：标记成'悬停唤出'")
    check(p2.panel_global_rect() == QRect(p2._x, p2._y, PANEL_W, PANEL_H),
          "面板矩形（不含投影留白）就是给主程序判'鼠标还在不在上面'的那个")
    p2._on_text("w")
    check(not hasattr(p2, "_sticky"),
          "打字不再'钉住'面板（_sticky 已删）：光标移出去，悬停逻辑照样能收回")
    run_frames(p2, 90)                  # 先把入场播完，再验退场
    p2.retract()
    check(p2._closing and p2.isVisible(),
          "retract 先播退场（不再是直接 hide：一帧里消失用户说'跟突然消失一样'）")
    exit_p = run_genie(p2, 60)
    check(exit_p[-1] > 0.99 and exit_p[0] > 0.0,
          f"退场时玻璃真的被吸回顶边（p {exit_p[0]:.2f} -> {exit_p[-1]:.2f}）")
    check(all(b >= a - 1e-6 for a, b in zip(exit_p, exit_p[1:])),
          "退场时进度只朝一个方向走，不来回抖")
    check(not p2.isVisible(), "退场播完之后才不可见")
    check(p2._glass is None and p2._shadow is None and p2._backdrop is None,
          "退场结束后把三张大图还给系统（悬停会反复开合，不能靠 close 才回收）")
    p2.deleteLater()

    p3 = SearchPanel(cfg)
    p3.open_at_cursor()
    check(not p3._hover_opened, "热键打开：不是'悬停唤出'，不该被鼠标挪开带走")
    p3._no_exit_anim = True
    p3.close()

    # ------------------------------------------------------------ 三档动画也带搜索浮窗
    # 进场/退场不再是"整窗平移"，而是 macOS 神灯：整窗先拍成静态图，沿 Y 轴
    # 切成 20 条，按 Compress 模式压进屏幕顶边正中那个 148×30 的小口子里。
    # 所以这里量的是"神灯进度"和"画面真的在收窄"，而不是窗口 y 变了多少。
    for name in ("spring", "liquid", "jelly"):
        cfg_a = Config.load()
        cfg_a.animation = name
        wa = SearchPanel(cfg_a)
        wa.open_at_cursor()
        check(wa._genie is not None and wa._genie_img is not None,
              f"{name}：打开时先拍好静态图、建好变换表")
        check(abs(wa._genie_p - 1.0) < 1e-6,
              f"{name}：第一帧是'全收进顶边'（p={wa._genie_p:.2f}）")
        check(not wa._edit.isVisible(), f"{name}：变形期间输入框先藏起来")
        frames_p = run_genie(wa, 90)
        check(frames_p[0] < 1.0 and abs(frames_p[-1]) < 1e-6,
              f"{name}：进度从收拢走到完全展开（{frames_p[0]:.2f} -> {frames_p[-1]:.2f}）")
        check(all(b <= a + 1e-6 for a, b in zip(frames_p, frames_p[1:])),
              f"{name}：进场进度单调，不来回抖")
        if name != "jelly":                 # 漾开的收尾波还没停，别拿它当典型
            check(abs(frames_p[-1]) < 1e-6, f"{name}：最后停在完全展开")
        check(wa._genie is None and wa._genie_img is None,
              f"{name}：展开到位后扔掉静态图（一张 1.6MB）")
        check(wa._edit.isVisible(), f"{name}：展开到位才把输入框显出来")
        check(wa._edit.geometry() == wa._editor_geometry(),
              f"{name}：停稳后输入框精确回原位（{wa._edit.geometry()}）")
        check(abs(wa._edit_fx.opacity() - 1.0) < 1e-6,
              f"{name}：停稳后输入框完全不透明（{wa._edit_fx.opacity():.2f}）")
        check(wa.pos().y() == wa._y - SHADOW_PAD,
              f"{name}：窗口全程没动过（{wa.pos().y()} vs {wa._y - SHADOW_PAD}）")
        wa._no_exit_anim = True
        wa.close()
        wa.deleteLater()

    # 神灯是网格变形，不能只是"整体缩放"：收拢到一半时画面必须明显变窄变矮，
    # 而且窄的幅度要大于矮的幅度（漏斗：上窄下宽、整块往顶边收）。
    cfg_g = Config.load()
    cfg_g.animation = "spring"
    wg = SearchPanel(cfg_g)
    wg.open_at_cursor()

    def ink_box(w) -> tuple[int, int]:
        from PySide6.QtGui import QImage
        # 用 `render()` 而不是 `grab()`：`grab()` 抓的是屏幕上"上一次合成过"的
        # 那一帧，改完 `_genie_p` 再抓会拿到旧图（这里踩过一次，三次量出来同一组数）。
        img = QImage(w.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        w.render(img)
        img = img.convertToFormat(QImage.Format_ARGB32)
        buf = bytes(img.constBits())
        step, stride = 4, img.bytesPerLine()
        xs: list[int] = []
        ys: list[int] = []
        for y in range(img.height()):
            row = buf[y * stride:(y + 1) * stride]
            for x in range(0, img.width(), 2):
                if row[x * step + 3] > 40:
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return (0, 0)
        return (max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)

    wg._genie_p = 0.0
    full_w, full_h = ink_box(wg)
    wg._genie_p = 0.5
    half_w, half_h = ink_box(wg)
    check(half_w < full_w * 0.90 and half_h < full_h * 0.90,
          f"神灯：收拢到一半时画面明显变小（{full_w}x{full_h} -> {half_w}x{half_h}）")
    check(half_w / full_w < half_h / full_h,
          f"神灯：宽度收得比高度更狠，是漏斗不是等比缩放"
          f"（{half_w / full_w:.2f} vs {half_h / full_h:.2f}）")
    wg._genie_p = 0.999
    tip_w, tip_h = ink_box(wg)
    check(tip_w <= S.GENIE_TARGET_W + 8 and tip_h <= S.GENIE_TARGET_H + 8,
          f"神灯：收到底正好落进 {S.GENIE_TARGET_W}×{S.GENIE_TARGET_H} 那个小口子"
          f"（{tip_w}x{tip_h}）")
    wg._no_exit_anim = True
    wg.close()
    wg.deleteLater()

    # 漾开档：神灯落定那一刻影子不能"少一条"。神灯期间影子烘焙在快照里，落定后
    # 改由 `_paint_glass_bands` 现画；这条分支的 clip 曾经从面板顶边起算，把
    # 玻璃上方那条投影带整条裁掉（搜索面板距屏顶 64px，那条带屏幕上是看得见的），
    # 于是落定瞬间影子消失，等余晃结束改用整块分支才又冒回来。
    # 这里直接量像素：落定帧与停稳帧的「顶带」必须一致，而且不能是 0。
    cfg_j = Config.load()
    cfg_j.animation = "jelly"
    wj = SearchPanel(cfg_j)
    wj.open_at_cursor()

    def top_band(w) -> float:
        from PySide6.QtGui import QImage
        img = QImage(w.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        w.render(img)
        img = img.convertToFormat(QImage.Format_ARGB32)
        buf = bytes(img.constBits())
        stride = img.bytesPerLine()
        tot = n = 0
        # 面板顶边以上、紧贴玻璃的那条（避开神灯吸口的 x 区间）
        for y in range(40, SHADOW_PAD):
            row = buf[y * stride:(y + 1) * stride]
            for x in range(60, 688, 2):
                tot += row[x * 4 + 3]
                n += 1
        return tot / max(1, n)

    def result_mean(w) -> float:
        """结果区的平均亮度（只看有内容的不透明像素）。"""
        from PySide6.QtGui import QImage
        img = QImage(w.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        w.render(img)
        img = img.convertToFormat(QImage.Format_ARGB32)
        buf = bytes(img.constBits())
        stride = img.bytesPerLine()
        tot = n = 0
        y0 = SHADOW_PAD + PAD + FIELD_H + GAP + 10
        y1 = SHADOW_PAD + PANEL_H - 40
        for y in range(y0, y1, 2):
            row = buf[y * stride:(y + 1) * stride]
            for x in range(SHADOW_PAD + 40, SHADOW_PAD + PANEL_W - 40, 2):
                i = x * 4
                if row[i + 3] == 0:
                    continue
                tot += (0.114 * row[i] + 0.587 * row[i + 1] + 0.299 * row[i + 2])
                n += 1
        return tot / max(1, n)

    settle_clock = [5000.0]
    real_clock = S.time.monotonic
    S.time.monotonic = lambda: settle_clock[0]
    try:
        wj._last = settle_clock[0]
        wj._anim_t0 = settle_clock[0]
        guard = 0
        while wj._genie is not None and guard < 120:   # 推进到神灯落定
            settle_clock[0] += 1 / 60
            wj._tick()
            guard += 1
        settle_alpha = top_band(wj)              # 落定帧：漾开分支现画
        # 落定帧的内容亮度：神灯把快照里的内容"倒"到位时本来就是满的，落定后若还按
        # `content_opacity` 再淡入一次，这一帧会明显发暗、再花 0.17s 亮回来
        # （用户报的"弹出后会暗一下，大概半秒左右后恢复"）。
        settle_mean = result_mean(wj)
        while settle_clock[0] - 5000.0 < 0.75:   # 余晃结束，改走整块分支
            settle_clock[0] += 1 / 60
            wj._tick()
        rest_alpha = top_band(wj)                # 停稳帧：整块分支
        rest_mean = result_mean(wj)
    finally:
        S.time.monotonic = real_clock
    check(settle_alpha > 10.0,
          f"漾开：神灯落定时顶边的影子还在（落定帧顶带 alpha {settle_alpha:.1f}，不能是 0）")
    check(abs(settle_alpha - rest_alpha) < 1.0,
          f"漾开：落定帧与停稳帧的顶带影子一致、切换不闪"
          f"（{settle_alpha:.1f} vs {rest_alpha:.1f}）")
    check(wj._content_ready is True,
          "漾开：神灯落定后内容算作已揭示，不再走二次淡入")
    check(abs(settle_mean - rest_mean) < 1.5,
          f"漾开：落定帧的内容不暗一下（结果区亮度 {settle_mean:.1f} vs 停稳 {rest_mean:.1f}）")
    wj._no_exit_anim = True
    wj.close()
    wj.deleteLater()

    # 凝珠在神灯变形期间不叠自己的挤压-拉伸（两套形变会打架）；
    # 网格收拢本身就是"挤压"，这里只确认 `_tf` 保持单位阵、单帧不抖。
    # 三档的形变强度另有 `tests_genie.py` 盯着（网格几何层面，不靠像素）。
    cfg_l = Config.load()
    cfg_l.animation = "liquid"
    wl = SearchPanel(cfg_l)
    wl.open_at_cursor()
    run_frames(wl, 9)
    check(wl._tf == (0.0, 0.0, 1.0, 1.0),
          f"凝珠：神灯变形期间不叠加二次缩放（{wl._tf}）")
    # 入场第一帧输入框还看不见（玻璃还没成形，字先出来会像浮在外面）
    wl._tf = motion_slide_check = (0.0, -6.0, 0.99, 0.99)
    wl._sync_edit(0.2)
    check(abs(wl._edit_fx.opacity() - 0.2) < 1e-6, "入场时输入框跟着淡入（不是一上来就全亮）")
    check(wl._edit.geometry().y() < wl._editor_geometry().y(),
          f"输入框跟着玻璃一起往上挪（{wl._edit.geometry().y()} < {wl._editor_geometry().y()}）")
    wl._no_exit_anim = True
    wl.close()
    wl.deleteLater()

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
