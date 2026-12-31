"""「关于」面板的测试：图标、联系作者、诊断文本、点一下复制、开合动画、Esc 关闭、材质释放。

它是"用户来报问题时会打开的那一页"，所以断言集中在两件事上：
**该有的信息一个都不能少**、**点了就得有用**。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
import time
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from zones import win32
from zones.about import (ABOUT_BLUR, AboutCard, PANEL_H, PANEL_W, REPO_URL,
                         about_style, diagnostics_text, logo_pixmap, program_location)
from zones.config import CONFIG_PATH, RUNTIME_DIR, Config
from zones.panel import SHADOW_PAD, _live_windows

FAILS: list[str] = []


def check(cond, name: str) -> None:
    if cond:
        print(f"[PASS] {name}")
    else:
        print(f"[FAIL] {name}")
        FAILS.append(name)


def pump(app, ms: int = 200) -> None:
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def wait_until(app, cond, ms: int = 2000) -> bool:
    """轮询到一个条件成立（最多等 ms 毫秒），避免机器卡顿时固定 sleep 误报。"""
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return bool(cond())


def main() -> int:
    app = QApplication.instance() or QApplication(["t"])

    # ------------------------------------------------------------------ 图标
    from zones.config import APP_ICON_ICO, APP_ICON_PNG
    check(APP_ICON_PNG.is_file(), "关于/托盘图标用的 PNG 资产存在")
    check(APP_ICON_ICO.is_file(), "窗口/任务栏图标用的 ICO 资产存在")
    pm = logo_pixmap(92, 1.0)
    check(not pm.isNull(), "logo_pixmap 读出了图标")
    check(pm.width() == 92 and pm.height() == 92, "logo 逻辑尺寸按请求给（92×92）")
    img = pm.toImage().convertToFormat(QImage.Format_RGBA8888)
    check(img.pixelColor(0, 0).alpha() == 0, "图标四角透明（黑底已抠掉）")
    center = img.pixelColor(46, 46)
    check(center.alpha() > 200, "logo 中心不透明")
    check(abs(pm.devicePixelRatio() - 1.0) < 1e-6, "dpr 按传参设置")
    pm2 = logo_pixmap(92, 2.0)
    check(pm2.width() == 184 and pm2.height() == 184
          and abs(pm2.devicePixelRatio() - 2.0) < 1e-6,
          "dpr=2 时按 184 物理像素缩放并标好 dpr（逻辑仍 92×92）")

    # ------------------------------------------------------------ 程序位置
    loc = program_location()
    check(bool(loc) and isinstance(loc, str), "程序位置非空")
    check(loc.lower().endswith((".exe", ".py")), "程序位置指向 exe 或 main.py")

    # ------------------------------------------------------------ 诊断文本
    cfg = Config.load(CONFIG_PATH)
    txt = diagnostics_text(cfg, {"显示 / 隐藏": "Ctrl+Alt+D", "搜索": "Ctrl+Alt+K"})
    check(isinstance(txt, str) and len(txt) > 120, "诊断文本有实质内容")
    for key in ("运行方式", "程序位置", "配置文件", "系统", "运行时",
                "进程完整性", "屏幕", "主题", "动画", "感应", "分区"):
        check(key in txt, f"诊断文本包含「{key}」")
    check("Ctrl+Alt+D" in txt and "Ctrl+Alt+K" in txt, "诊断文本带上了热键")
    check(REPO_URL in txt, "诊断文本带上了仓库地址")
    check(txt.count("\n") >= 8, "诊断文本是分行的")
    lvl = win32.integrity_level()
    check(lvl in ("LOW", "MEDIUM", "HIGH", "SYSTEM", "") or "进程完整性" in txt,
          "进程完整性字段没有把异常漏出去")
    # 传 None / 空配置也不能炸
    check(isinstance(diagnostics_text(cfg, None), str), "hotkeys=None 也能生成")
    check("运行方式" in diagnostics_text(cfg), "少传参数时也能生成")
    check("源码运行" in txt and "打包" not in txt, "诊断文本运行方式只写源码运行")

    # ------------------------------------------------------------ 面板构造
    card = AboutCard(cfg, {"显示 / 隐藏": "Ctrl+Alt+D"})
    card.show()
    pump(app, 300)

    check(card.width() == PANEL_W + 2 * 54 and card.height() == PANEL_H + 2 * 54,
          "窗口尺寸 = 面板 + 两侧投影留白")
    check(card._panel_rect().width() == PANEL_W, "面板宽度常量生效")
    check(card._glass is not None and card._glass.width() == PANEL_W,
          "玻璃按面板尺寸烘出来了")
    check(card in _live_windows(), "打开时登记进抓屏排除表（不然会拍到镜子）")
    check(card.lbl_name.text(), "名称标签有字")
    check(card.lbl_name.objectName() == "name", "名称用大字号样式（objectName=name）")
    check(card.lbl_version.text().startswith("版本 "), "版本胶囊有版本号")
    check(card.row_place.value() == program_location(), "「程序位置」显示的是全文")
    check(card.row_config.value() == str(CONFIG_PATH), "「配置文件」显示的是全文")
    check(card.row_mode.value() == "源码运行（python）", "「运行方式」显示源码运行")
    check(card.row_repo.value() == REPO_URL, "「仓库地址」显示的是完整链接")
    check(REPO_URL == "https://github.com/yzz820888-cyber/desktop-zones",
          "仓库地址指向项目 GitHub 仓库")
    check(card.row_repo.toolTip() != "", "仓库地址行可复制、有提示语")
    check(card.row_place.toolTip() != "", "可复制的行有提示语")

    # ---------------------------------------------------------- 联系作者
    contact_labs = [w.text() for w in card.findChildren(type(card.lbl_name))
                    if hasattr(w, "text") and w.text() == "联系作者"]
    check(len(contact_labs) == 1, "「联系作者」只写一遍")
    check(tuple(card.row_contact.emails()) == ("yzz820888@gmail.com", "J1Yan2e@163.com"),
          "两行邮箱地址齐全")
    check(card.row_contact.links[0].text() == "yzz820888@gmail.com"
          and card.row_contact.links[1].text() == "J1Yan2e@163.com", "两行邮箱文字正确")
    lx0 = card.row_contact.links[0].mapTo(card, QPoint(0, 0)).x()
    lx1 = card.row_contact.links[1].mapTo(card, QPoint(0, 0)).x()
    check(lx0 == lx1, "两行邮箱左侧对齐")
    check(card.row_contact.height() >= 20
          and card.row_contact.links[0].height() > 0
          and card.row_contact.links[1].height() > 0,
          "联系作者整块与两行邮箱都有正高度（不被布局压成 0 高）")
    check(wait_until(app, lambda: abs(card.windowOpacity() - 1.0) < 0.01), "打开动画落定后不透明度为 1")
    check(isinstance(win32.animations_enabled(), bool), "系统动画开关可读")

    # BUG note: 版权/许可/检查更新：用户明确说不要
    all_text = " ".join(w.text() for w in card.findChildren(type(card.lbl_name))
                        if hasattr(w, "text"))
    for bad in ("版权", "Copyright", "©", "许可", "检查更新"):
        check(bad not in all_text, f"面板上没有「{bad}」")

    # ------------------------------------------- 「关于」自己的模糊（不动别处）
    blurcfg = Config.load(CONFIG_PATH)
    old_material = dict(blurcfg.material)
    blurcfg.material = dict(old_material, blur=0.0)
    check(about_style(blurcfg).blur == ABOUT_BLUR,
          "material.blur=0 时「关于」的样式被抬到 ABOUT_BLUR")
    check(blurcfg.material.get("blur") == 0.0, "抬 blur 不写回 config（分区材质不受影响）")
    blurcfg.material = dict(old_material, blur=3.0)
    check(about_style(blurcfg).blur == 3.0, "用户 blur 更高时不再往下压")
    blurcfg.material = {}
    check(about_style(blurcfg).blur >= ABOUT_BLUR, "空 material 也保住 ABOUT_BLUR")
    blurcfg.material = old_material

    # 「关于」重烘那一刻用的必须是抬过 blur 的样式（不是原来的 material）
    import zones.liquid as liquid_mod
    rec = {}
    _real_render = liquid_mod.render_liquid

    def _rec_render(backdrop, size, dark, style=None, dpr=1.0):
        rec["blur"] = getattr(style, "blur", None)
        return _real_render(backdrop, size, dark, style, dpr)

    liquid_mod.render_liquid = _rec_render
    try:
        card._rebuild(force_theme=False)
        check(rec.get("blur") == ABOUT_BLUR, "「关于」重烘时用的是抬过 blur 的样式")
    finally:
        liquid_mod.render_liquid = _real_render

    # ---------------------------------------------------------- 点一下复制
    app.clipboard().clear()
    card.row_place.mousePressEvent(_press(card.row_place))
    check(app.clipboard().text() == program_location(), "点「程序位置」把全文复制进剪贴板")
    check(card.btn_copy.text() == "已复制", "复制后按钮给了反馈")

    app.clipboard().clear()
    card.row_repo.mousePressEvent(_press(card.row_repo))
    check(app.clipboard().text() == REPO_URL, "点「仓库地址」把链接复制进剪贴板")
    check(card.btn_copy.text() == "已复制", "复制链接后按钮给了反馈")

    app.clipboard().clear()
    card.row_contact.links[0].mousePressEvent(_press(card.row_contact.links[0]))
    check(app.clipboard().text() == "yzz820888@gmail.com", "点第一行邮箱只复制它自己")
    check(card.btn_copy.text() == "已复制", "复制邮箱后按钮给了反馈")
    app.clipboard().clear()
    card.row_contact.links[1].mousePressEvent(_press(card.row_contact.links[1]))
    check(app.clipboard().text() == "J1Yan2e@163.com", "点第二行邮箱只复制它自己")

    app.clipboard().clear()
    card.copy_diagnostics()
    got = app.clipboard().text()
    check(len(got) > 120 and got.startswith("分区桌面"), "「复制诊断信息」把诊断文本放进剪贴板")
    check(card.btn_copy.text() == "已复制诊断信息", "诊断按钮的反馈文案正确")

    # -------------------------------------------------------------- Esc 关闭
    closed = {"n": 0}
    card.closed.connect(lambda: closed.__setitem__("n", closed["n"] + 1))
    card.keyPressEvent(_key(Qt.Key_Escape))
    pump(app, 400)
    check(closed["n"] == 1, "Esc 关闭并发出 closed 信号")
    check(card not in _live_windows(), "关闭后从抓屏排除表里注销")
    check(card._glass is None and card._shadow is None and card._backdrop is None,
          "关闭后三张大图都放掉")

    # ------------------------------------------------------- 长路径不截断
    from PySide6.QtCore import QRect, Qt as _Qt
    from zones.about import _Row
    long = "D:\\" + "\\".join(f"very-long-folder-name-{i:02d}" for i in range(8)) + "\\main.py"
    row = _Row("程序位置", long, "点一下复制路径")
    row.resize(324, 40)
    row.show()
    pump(app, 100)
    need = row.val.fontMetrics().boundingRect(
        QRect(0, 0, row.val.width(), 4000), _Qt.TextWordWrap, long).height()
    check(need <= row.val.height(), "几层深的长路径能完整换行显示（不被裁掉）")
    check(row.height() >= 28, "长路径那一行确实长高了")
    row.close()

    # ------------------------------------------------------------ 点外关掉
    card2 = AboutCard(cfg)
    card2.show()
    pump(app, 300)
    inside = QPoint(PANEL_H // 2 + 54, PANEL_W // 2 + 54)
    card2.mousePressEvent(_mouse(inside))
    check(card2.isVisible(), "点面板内部不会关")
    card2.mousePressEvent(_mouse(QPoint(4, 4)))
    pump(app, 400)
    check(not card2.isVisible(), "点投影留白区（面板外）就收起")

    # -------------------------------------------------- 拖动（无边框名片）
    from PySide6.QtCore import QEvent as _QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    def _drag_ev(widget, kind, local, global_pt, buttons):
        return QMouseEvent(kind, QPointF(local), QPointF(global_pt),
                           Qt.LeftButton, buttons, Qt.NoModifier)

    card3 = AboutCard(cfg)
    card3.show()
    pump(app, 300)
    start = card3.pos()
    grab = QPoint(SHADOW_PAD + 200, SHADOW_PAD + 200)
    g0 = card3.mapToGlobal(grab)
    card3.mousePressEvent(_drag_ev(card3, _QEvent.MouseButtonPress, grab, g0, Qt.LeftButton))
    check(card3._drag_offset is not None, "面板里按下左键就抓起了名片（可拖）")
    g1 = QPoint(g0.x() + 60, g0.y() + 40)
    card3.mouseMoveEvent(_drag_ev(card3, _QEvent.MouseMove, grab, g1, Qt.LeftButton))
    check(card3.pos() == start + QPoint(60, 40), "拖动时窗口跟着光标走")
    card3.mouseReleaseEvent(_drag_ev(card3, _QEvent.MouseButtonRelease, grab, g1, Qt.NoButton))
    check(card3._drag_offset is None, "松手后结束拖动")
    check(card3.isVisible(), "拖完窗还开着")
    # 只按不动（一次普通点击）不能把窗挪走
    g2 = card3.mapToGlobal(grab)
    card3.mousePressEvent(_drag_ev(card3, _QEvent.MouseButtonPress, grab, g2, Qt.LeftButton))
    card3.mouseReleaseEvent(_drag_ev(card3, _QEvent.MouseButtonRelease, grab, g2, Qt.NoButton))
    check(card3.pos() == start + QPoint(60, 40), "只按不动不会挪窗")

    # ------------------------------------------------------------ 右上角 ×
    check(card3.btn_close.text() == "✕", "右上角有 × 按钮")
    check(card3.btn_close.objectName() == "close", "× 走 #close 的样式（QSS 里有）")
    check("#close" in card3.styleSheet(), "样式表里给 #close 备了皮肤")
    check(card3._panel_rect().contains(card3.btn_close.geometry()),
          "× 落在面板里（不是悬在投影留白上）")
    check(card3.btn_close.isVisible(), "× 跟着窗口一起显示")
    closed3 = {"n": 0}
    card3.closed.connect(lambda: closed3.__setitem__("n", closed3["n"] + 1))
    card3.btn_close.click()
    pump(app, 400)
    check(closed3["n"] == 1, "点 × 关掉窗口并发出 closed 信号")
    check(not card3.isVisible(), "点 × 之后窗口不见了")
    check(card3 not in _live_windows(), "点 × 关闭后也注销抓屏排除")

    # ---------------------------------------------------- 开合动画（淡入淡出）
    import zones.about as about_mod
    real_sys_on = about_mod._system_animations_on
    try:
        about_mod._system_animations_on = lambda: True
        ac = AboutCard(cfg)
        ac.show()
        seen_open_mid = False
        for _ in range(40):
            pump(app, 5)
            if 0.0 <= ac.windowOpacity() < 1.0:
                seen_open_mid = True
                break
        check(seen_open_mid, "打开时先淡入（中途不透明度还没到 1）")
        check(wait_until(app, lambda: abs(ac.windowOpacity() - 1.0) < 0.01), "淡入到底后不透明度为 1")
        closed_anim = {"n": 0}
        ac.closed.connect(lambda: closed_anim.__setitem__("n", closed_anim["n"] + 1))
        ac.keyPressEvent(_key(Qt.Key_Escape))
        check(ac._closing and ac._fade is not None, "Esc 后进入淡出（不立刻关闭）")
        seen_close_mid = False
        for _ in range(40):
            pump(app, 5)
            if not ac.isVisible():
                break
            if 0.0 <= ac.windowOpacity() < 1.0:
                seen_close_mid = True
                break
        check(seen_close_mid, "关闭时先淡出（还没立刻消失）")
        wait_until(app, lambda: closed_anim["n"] == 1 and not ac.isVisible())
        check(closed_anim["n"] == 1 and not ac.isVisible(), "淡出结束后才真正关闭")

        about_mod._system_animations_on = lambda: False
        ao = AboutCard(cfg)
        ao.show()
        pump(app, 30)
        check(abs(ao.windowOpacity() - 1.0) < 0.01, "系统关掉动画时直接显示")
        closed_off = {"n": 0}
        ao.closed.connect(lambda: closed_off.__setitem__("n", closed_off["n"] + 1))
        ao.close()
        pump(app, 30)
        check(closed_off["n"] == 1 and not ao.isVisible(), "系统关掉动画时直接关闭")

        about_mod._system_animations_on = lambda: True
        af = AboutCard(cfg)
        af.show()
        wait_until(app, lambda: abs(af.windowOpacity() - 1.0) < 0.01)
        closed_force = {"n": 0}
        af.closed.connect(lambda: closed_force.__setitem__("n", closed_force["n"] + 1))
        af._no_exit_anim = True
        af.close()
        pump(app, 30)
        check(closed_force["n"] == 1 and not af.isVisible(),
              "退出程序（_no_exit_anim）不播关闭动画，立即关闭")
    finally:
        about_mod._system_animations_on = real_sys_on

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


def _press(widget):
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, QPointF
    pos = QPointF(widget.rect().center())
    return QMouseEvent(QEvent.MouseButtonPress, pos,
                       widget.mapToGlobal(widget.rect().center()),
                       Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)


def _key(key):
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtCore import QEvent
    return QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier)


def _mouse(pt):
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, QPointF
    p = QPointF(pt)
    return QMouseEvent(QEvent.MouseButtonPress, p, p,
                       Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)


if __name__ == "__main__":
    sys.exit(main())
