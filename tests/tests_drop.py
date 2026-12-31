"""M5 产品缺口验证：多屏字段、键盘操作、拖文件进分区、跨区拖拽。

全部数值/状态断言，不依赖人眼：
1. config 的 screen 字段能存能读，老配置补成空串（= 主屏），未知屏回落主屏
2. theme 的分屏缓存：不同 QScreen 各记各的，invalidate() 一起清
3. 键盘：方向键选格、翻页、Home/End、Enter 打开、Esc 收起，且不画额外东西
4. 拖入：dragEnter/dropEvent 只上报路径，不动文件；落盘规则是"复制、不覆盖"
5. 跨区拖拽：拖进置顶区加入置顶，拖出置顶区移除
6. 拖影：拖文件期间背景冻结（不抓屏，也不把这一程的脏图记成"干净底片"）
7. 跟手小窗：被别的分区 raise 盖住之后要重新浮到最前，同时登记进抓屏排除表
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import atexit
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QUrl, Qt
from PySide6.QtGui import (QDragEnterEvent, QDragLeaveEvent, QDropEvent, QGuiApplication,
                           QImage, QKeyEvent)
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones import theme as theme_mod
from zones.config import Config, ZoneConfig
from zones.panel import IconEntry, ZoneWindow

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def key(w: ZoneWindow, code: int, mods=Qt.NoModifier) -> None:
    w.keyPressEvent(QKeyEvent(QEvent.KeyPress, code, mods))


def make_win(n: int, zone_id: str = "apps", **kw) -> ZoneWindow:
    cfg = Config.load()
    zc = [z for z in cfg.zones if z.id == zone_id][0]
    # 用户的 config.json 里可能已经有编辑器画的框（框宽决定列数）、
    # 列数也被编辑器按框宽改过。测试要的是确定布局，统一按老默认值算。
    zc.box_x = zc.box_y = zc.box_w = zc.box_h = -1
    zc.columns = 5
    for k, v in kw.items():
        setattr(zc, k, v)
    w = ZoneWindow(zc, cfg)
    w.entries = [IconEntry(name=f"item{i}", path=f"C:/x/{i}.lnk", is_dir=False,
                           exists=True) for i in range(n)]
    w.entries_total = n
    w._compute_geometry()
    w.spring.value = 1.0
    w.spring.target = 1.0
    w._genie_img = None
    w.page = 0
    w.page_spring.value = 0.0
    return w


# ------------------------------------------------------------------ 1. 多屏
def test_screen_config(tmp: Path) -> None:
    print("\n[1] 多屏：screen 字段")
    cfg = Config.load(tmp / "none.json")
    check("默认 screen 是空串（= 主屏）", all(z.screen == "" for z in cfg.zones),
          str([z.screen for z in cfg.zones]))

    cfg.zones[0].screen = "DELL U2720Q"
    p = tmp / "screen.json"
    cfg.save(p)
    raw = json.loads(p.read_text(encoding="utf-8"))
    check("screen 写进 config.json", raw["zones"][0]["screen"] == "DELL U2720Q",
          str(raw["zones"][0].get("screen")))
    check("screen 读得回来", Config.load(p).zones[0].screen == "DELL U2720Q")

    old = {"version": 2, "zones": [{"id": "apps", "kind": "apps", "anchor": "top-left"}]}
    p_old = tmp / "old_screen.json"
    p_old.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    check("老配置没有 screen -> 补成空串（不报错）",
          Config.load(p_old).zones[0].screen == "")

    # 找一块不存在的屏：必须回落主屏，而不是把窗口丢到屏幕外
    w = make_win(3)
    w.cfg.screen = "不存在的显示器"
    prim = QGuiApplication.primaryScreen()
    check("未知屏回落主屏", w._screen() is prim, str(w._screen().name() if w._screen() else None))
    w.cfg.screen = ""
    check("空屏名 = 主屏", w._screen() is prim)
    real = prim.name()
    w.cfg.screen = real
    check("按名字找到同一块屏", w._screen() is prim, real)
    check("按屏算的工作区就是主屏工作区",
          w._work_area() == prim.availableGeometry(), str(w._work_area()))
    w.close()

    print("\n[2] 多屏：主题按屏各记各的")
    theme_mod.invalidate()
    primary = QGuiApplication.primaryScreen()
    other = None
    for sc in QGuiApplication.screens():
        if sc is not primary:
            other = sc
            break
    if other is None:
        # 单屏机器：用假的 name 走一遍分屏分支，确认它和主屏不是同一份缓存
        class Fake:
            def name(self):
                return "__fake_screen__"

        fake = Fake()
        a = theme_mod._cache(primary)
        b = theme_mod._cache(fake)
        check("非主屏有独立缓存", a is not b)
        b["dark"] = True
        b["at"] = 123.0
        theme_mod.invalidate()
        check("invalidate 清掉分屏缓存的 at", b["at"] == 0.0, str(b["at"]))
        check("主屏缓存仍是同一份", theme_mod._cache(primary) is a)
    else:
        check(f"第二块屏 {other.name()} 有独立缓存",
              theme_mod._cache(other) is not theme_mod._cache(primary))
    theme_mod.invalidate()


# ------------------------------------------------------------------ 3. 键盘
def test_keyboard() -> None:
    print("\n[3] 分区键盘操作")
    w = make_win(6)
    check("分区窗口不再拒绝焦点",
          not (w.windowFlags() & Qt.WindowDoesNotAcceptFocus),
          str(w.windowFlags()))
    check("分区窗口接受拖放", w.acceptDrops())
    check("弹出时仍不抢焦点", w.testAttribute(Qt.WA_ShowWithoutActivating))

    w.set_hover(-1)
    key(w, Qt.Key_Right)
    check("Right：从当前页第一格开始选中", w.hover_index == 0, str(w.hover_index))
    key(w, Qt.Key_Right)
    key(w, Qt.Key_Right)
    check("Right x2 走到第 2 格", w.hover_index == 2, str(w.hover_index))
    key(w, Qt.Key_Left)
    check("Left 退回第 1 格", w.hover_index == 1, str(w.hover_index))

    cols, rows = w._grid()
    check("6 项排成两行", rows == 2, f"cols={cols} rows={rows}")
    key(w, Qt.Key_Home)
    key(w, Qt.Key_Down)
    check("Down 从第一行走到第二行同列", w.hover_index == cols,
          f"{w.hover_index} vs {cols}")
    key(w, Qt.Key_Up)
    check("Up 退回第一行同列", w.hover_index == 0, str(w.hover_index))
    key(w, Qt.Key_Down)
    key(w, Qt.Key_Down)   # 已经在最后一行：不再往下，也不翻出页
    check("最后一行再 Down 不越界", w.hover_index == cols and w.page == 0,
          f"idx={w.hover_index} page={w.page}")

    key(w, Qt.Key_Home)
    check("Home -> 本页第一格", w.hover_index == 0, str(w.hover_index))
    key(w, Qt.Key_End)
    check("End -> 本页最后一格", w.hover_index == 5, str(w.hover_index))

    # 键盘选过之后，鼠标没动时不能把选中打回光标下那格
    w.set_hover_mouse(3)
    check("键盘选过之后鼠标悬停不抢", w.hover_index == 5, str(w.hover_index))
    w._kb_nav = False
    w.set_hover_mouse(3)
    check("鼠标真动了才交还控制权", w.hover_index == 3, str(w.hover_index))

    # Enter 打开当前格（不真的启动程序）
    opened: list[int] = []
    w.activate_index = lambda i: opened.append(i)      # type: ignore[assignment]
    w.set_hover(2)
    w._kb_nav = True
    key(w, Qt.Key_Return)
    check("Enter 打开当前选中", opened == [2], str(opened))

    # Esc 请求收起（窗口自己不 hide：st.visible 在主程序那边）
    hits: list[bool] = []
    w.request_hide.connect(lambda: hits.append(True))
    key(w, Qt.Key_Escape)
    check("Esc 发出收起请求", hits == [True], str(hits))

    w.close()

    # 多页：右移越界要翻页，落到新页第一格
    w2 = make_win(60)
    cap = w2._page_capacity()
    check("60 项确实分成多页", w2._page_count() >= 2,
          f"页数={w2._page_count()} 容量={cap}")
    w2.set_hover(cap - 1)
    w2._kb_nav = True
    key(w2, Qt.Key_Right)
    check("末格再右移 -> 翻到下一页", w2.page == 1, f"page={w2.page}")
    check("落到新页第一格", w2.hover_index == w2._page_start(), str(w2.hover_index))
    key(w2, Qt.Key_PageUp)
    check("PgUp 回到上一页", w2.page == 0, f"page={w2.page}")
    check("PgUp 落在该页第一格", w2.hover_index == 0, str(w2.hover_index))
    key(w2, Qt.Key_Home)
    key(w2, Qt.Key_Left)
    check("第一页第一格再左移不越界", w2.page == 0 and w2.hover_index == 0,
          f"page={w2.page} idx={w2.hover_index}")
    w2.close()

    # 选中态只复用鼠标悬停的胶囊：不新增任何"键盘专属"绘制入口
    src = Path("zones/panel.py").read_text(encoding="utf-8")
    check("没有键盘专属的绘制代码",
          "kb_focus" not in src and "focus_rect" not in src and "_paint_kb" not in src)

    # 键盘接管权只在这一次展开里有效：收起时必须清掉，否则下次弹出
    # 鼠标停在哪一格都不亮，得先晃一下鼠标才恢复。
    w3 = make_win(6)
    w3.set_hover(2)
    w3._kb_nav = True
    w3.show_zone()
    w3.hide_zone(instant=True)
    check("收起后清掉键盘接管权", w3._kb_nav is False)
    check("收起后没有选中格", w3.hover_index == -1, str(w3.hover_index))
    w3.close()

    # 前台是桌面时自动接管键盘：只在"悬停弹出"且前台是 Progman/WorkerW 时做
    from zones import app as app_mod
    claims: list[str] = []

    class _Win:
        def __init__(self) -> None:
            self.id = "apps"

        def activateWindow(self) -> None:
            claims.append("activate")

        def setFocus(self, _reason) -> None:
            claims.append("focus")

    class _St:
        def __init__(self, visible: bool = True) -> None:
            self.visible = visible
            self.win = _Win()

    class _App:
        pinned = False
        states: list = []

        def __init__(self) -> None:
            pass

    fake_app = _App()
    fake_app._claim_keys_now = app_mod.ZonesApp._claim_keys_now.__get__(fake_app)

    orig_fg = app_mod.user32.GetForegroundWindow
    orig_root = app_mod.Gate.root_class
    try:
        app_mod.Gate.root_class = classmethod(lambda cls, h: "Progman")
        app_mod.user32.GetForegroundWindow = lambda: 12345
        fake_app._claim_keys_now(_St(visible=False))
        check("已收起时不抢键盘", claims == [], str(claims))
        fake_app._claim_keys_now(_St(visible=True))
        check("前台是桌面 -> 接管键盘", claims == ["activate", "focus"], str(claims))

        claims.clear()
        fake_app.pinned = True
        fake_app._claim_keys_now(_St(visible=True))
        check("钉住展示（托盘/设置）不抢键盘", claims == [], str(claims))
        fake_app.pinned = False

        claims.clear()
        app_mod.Gate.root_class = classmethod(lambda cls, h: "Chrome_WidgetWin_1")
        fake_app._claim_keys_now(_St(visible=True))
        check("前台是别的程序 -> 不动焦点", claims == [], str(claims))

        # 拖拽途中切前台会打断隐式鼠标抓取，卡片会卡在半空
        claims.clear()
        app_mod.Gate.root_class = classmethod(lambda cls, h: "Progman")
        drag_st = _St(visible=True)
        drag_st.win._drag_active = True
        fake_app.states = [drag_st]
        fake_app._claim_keys_now(_St(visible=True))
        check("拖拽途中不切前台", claims == [], str(claims))
        fake_app.states = []
    finally:
        app_mod.user32.GetForegroundWindow = orig_fg
        app_mod.Gate.root_class = orig_root


# ------------------------------------------------------------------ 4. 拖入
def _drop(w: ZoneWindow, paths: list[str]) -> QDropEvent:
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    ev = QDropEvent(QPointF(10, 10), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)
    w.dragEnterEvent(ev)
    w.dropEvent(ev)
    return ev


def test_drop_events() -> None:
    print("\n[4] 资源管理器拖入：事件层")
    w = make_win(4)
    got: list[list[str]] = []
    w.request_files.connect(lambda paths: got.append(list(paths)))
    ev = _drop(w, [r"C:\tmp\a.txt", r"C:\tmp\b.pdf"])
    check("drop 只上报路径（两条）", got and len(got[0]) == 2, str(got))
    check("事件被接受，拖放动作是复制", ev.isAccepted() and ev.dropAction() == Qt.CopyAction,
          f"accepted={ev.isAccepted()} action={ev.dropAction()}")

    # 非本地文件（网页拖图）不该被当成路径收下
    md = QMimeData()
    md.setUrls([QUrl("https://example.com/a.png")])
    ev2 = QDropEvent(QPointF(10, 10), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)
    got.clear()
    w.dragEnterEvent(ev2)
    w.dropEvent(ev2)
    check("网页 URL 不会被当成文件路径", got == [], str(got))
    check("网页 URL 的拖放被拒绝", not ev2.isAccepted())
    w.close()


# ------------------------------------------------------------------ 5. 落盘规则
class StubCfg:
    def __init__(self) -> None:
        self.pinned: list[str] = []
        self.saved = 0

    def add_to_pinned(self, p: str) -> bool:
        if p in self.pinned:
            return False
        self.pinned.append(p)
        return True

    def save(self, *a, **kw) -> None:
        self.saved += 1


class StubState:
    def __init__(self, win) -> None:
        self.win = win


class StubWin:
    def __init__(self, zc: ZoneConfig) -> None:
        self.cfg = zc
        self.entries: list = []
        self.reloaded = 0
        self.geom = 0
        self.invalidated = 0
        self.prepared = 0
        self.updated = 0
        self._visible = True

    def isVisible(self) -> bool:
        return self._visible

    def reload_entries(self) -> None:
        self.reloaded += 1

    def _compute_geometry(self) -> None:
        self.geom += 1

    def invalidate_material(self) -> None:
        self.invalidated += 1

    def prepare_material(self, *a, **kw) -> None:
        self.prepared += 1

    def update(self) -> None:
        self.updated += 1

    def panel_global_rect(self):
        from PySide6.QtCore import QRect

        return QRect(0, 0, 10, 10)


class StubApp:
    """只借 ZonesApp._files_dropped / _cross_drop 的骨架，不建真窗口。"""

    def __init__(self, states, cfg=None) -> None:
        self.states = [StubState(w) for w in states]
        self.cfg = cfg or StubCfg()
        self.rescanned = 0
        self.pin_calls: list[str] = []
        self.unpin_calls: list[str] = []

    def _rescan(self) -> None:
        self.rescanned += 1

    def _refresh_pinned(self) -> None:
        pass

    def _reload(self) -> None:
        pass

    def _pin_path(self, p: str) -> None:
        self.pin_calls.append(p)

    def _unpin_path(self, p: str) -> None:
        self.unpin_calls.append(p)

    def sender(self):
        return None


def test_drop_rules(tmp: Path) -> None:
    print("\n[5] 拖入的落盘规则：复制、不覆盖、不移动")
    from zones.app import ZonesApp

    zc = ZoneConfig(id="docs", title="资料", source="desktop", kind="docs",
                    anchor="bottom-right")
    win = StubWin(zc)
    stub = StubApp([win])

    src_dir = tmp / "incoming"
    src_dir.mkdir()
    a = src_dir / "note.txt"
    a.write_text("hello", encoding="utf-8")
    target = tmp / "desk"
    target.mkdir()
    # 桌面目录用假的，别往真实桌面写测试文件
    import zones.app as app_mod

    old_desktop = app_mod.desktop_dir
    app_mod.desktop_dir = lambda: target
    try:
        ZonesApp._files_dropped(stub, win, [str(a)])
        copied = target / "note.txt"
        check("文档拖进文档区：复制到桌面", copied.exists())
        check("原件还在原处", a.exists())
        check("内容一致", copied.read_text(encoding="utf-8") == "hello")
        check("复制成功后重扫 + 重排 + 重烘",
              stub.rescanned == 1 and win.reloaded == 1 and win.invalidated == 1,
              f"rescan={stub.rescanned} reload={win.reloaded} inv={win.invalidated}")

        # 同名已存在：跳过，不覆盖
        copied.write_text("旧内容", encoding="utf-8")
        stub.rescanned = 0
        win.reloaded = 0
        ZonesApp._files_dropped(stub, win, [str(a)])
        check("同名文件不覆盖", copied.read_text(encoding="utf-8") == "旧内容")
        check("没复制就不重扫", stub.rescanned == 0, str(stub.rescanned))

        # 类型不匹配：.txt 拖进"应用"区 -> 跳过
        target2 = tmp / "desk2"
        target2.mkdir()
        app_mod.desktop_dir = lambda: target2
        zc_apps = ZoneConfig(id="apps", title="应用", source="desktop", kind="apps",
                             anchor="top-left")
        win_apps = StubWin(zc_apps)
        stub2 = StubApp([win_apps])
        ZonesApp._files_dropped(stub2, win_apps, [str(a)])
        check("类型不匹配（txt -> 应用区）不复制",
              not (target2 / "note.txt").exists())
        check("类型不匹配不触发重扫", stub2.rescanned == 0, str(stub2.rescanned))
        app_mod.desktop_dir = lambda: target

        # 文件夹源：复制进那个文件夹
        folder_zone = tmp / "收纳"
        folder_zone.mkdir()
        zc_fold = ZoneConfig(id="fold", title="文件夹", source="folder", kind="folders",
                             folder=str(folder_zone), anchor="bottom-left")
        win_fold = StubWin(zc_fold)
        stub3 = StubApp([win_fold])
        ZonesApp._files_dropped(stub3, win_fold, [str(a)])
        check("文件夹区：复制进该文件夹", (folder_zone / "note.txt").exists())
    finally:
        app_mod.desktop_dir = old_desktop

    # 置顶区：只记路径，不搬文件
    zc_pin = ZoneConfig(id="pinned", title="置顶", source="pinned", anchor="top-right")
    win_pin = StubWin(zc_pin)
    stub4 = StubApp([win_pin])
    ZonesApp._files_dropped(stub4, win_pin, [str(a), str(a)])
    check("置顶区：去重后只记一条", stub4.cfg.pinned == [str(a)], str(stub4.cfg.pinned))
    check("置顶区：写了配置", stub4.cfg.saved == 1, str(stub4.cfg.saved))
    check("置顶区：文件原地不动", a.exists())


# ------------------------------------------------------------------ 6. 拖影
def test_drag_shadow(tmp: Path) -> None:
    print("\n[6] 拖影：拖文件期间背景冻结")
    from zones import panel as panel_mod

    src = tmp / "dragged.txt"
    src.write_text("x", encoding="utf-8")

    w = make_win(4)
    grabs: list[int] = []
    real_grab = w._grab_backdrop
    w._grab_backdrop = lambda: (grabs.append(1), real_grab())[1]      # type: ignore[assignment]

    # 左键状态交给测试控制，别让外面真按着鼠标影响判据
    orig_key = panel_mod.win32.user32.GetAsyncKeyState
    panel_mod.win32.user32.GetAsyncKeyState = lambda vk: 0
    try:
        check("静止时允许抓屏", not w.grabbing_unsafe())

        # 没有拖拽时确实会去抓（给下面的"没抓"留对照）
        w._last_backdrop = None
        w.prepare_material(soft=False)
        check("没有拖拽时会正常抓背景", len(grabs) == 1, str(len(grabs)))

        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(str(src))])
        enter = QDragEnterEvent(QPoint(10, 10), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)
        grabs.clear()
        w._last_backdrop = None
        w.dragEnterEvent(enter)
        check("拖入时置上拖拽标记", w._file_drag)
        check("拖入期间判为不可抓屏", w.grabbing_unsafe())

        w.prepare_material(soft=False)
        check("拖拽期间一次屏都不抓", grabs == [], str(len(grabs)))
        check("拖拽期间不把这张记成干净底片", w._last_backdrop is None)

        safe = w._backdrop_image()
        check("没有干净底片时退成纯色兜底",
              safe.width() == w._backdrop_rect().width()
              and safe.height() == w._backdrop_rect().height()
              and len({safe.pixel(x, 0) for x in range(safe.width())}) == 1,
              f"{safe.width()}x{safe.height()}")

        # 可见 + 已有干净底片：宁可复用旧的也不抓
        old = QImage(w._backdrop_rect().size(), QImage.Format_RGB32)
        old.fill(0xFF2040A0)
        w._last_backdrop = old
        w.isVisible = lambda: True                                    # type: ignore[assignment]
        w._glass = old
        grabs.clear()
        check("拖拽期间复用旧底片", w._backdrop_image() is old)
        w.refresh_live()
        check("拖拽期间实时刷新不抓屏", grabs == [], str(len(grabs)))

        # 拖到别处（没落在本区）：拖影还在，冷静期一样要开
        w.dragLeaveEvent(QDragLeaveEvent())
        check("离开时清掉拖拽标记", not w._file_drag)
        check("离开后进入冷静期", w.grabbing_unsafe())

        # 冷静期内仍然不抓；冷静期过后才恢复
        w._last_backdrop = None
        grabs.clear()
        w.prepare_material(soft=False)
        check("冷静期内不抓屏", grabs == [], str(len(grabs)))
        w._drag_settle_until = 0.0
        check("冷静期过后判为可抓屏", not w.grabbing_unsafe())
        w.prepare_material(soft=False)
        check("冷静期过后恢复抓屏", len(grabs) == 1, str(len(grabs)))

        # 松手：同样要开冷静期（拖影是 DoDragDrop 返回之后才销毁的）
        w._drag_settle_until = 0.0
        w.dragEnterEvent(enter)
        w.dropEvent(_drop_event(md))
        check("松手后清掉拖拽标记", not w._file_drag)
        check("松手后进入冷静期", w.grabbing_unsafe())

        # 冷静期过后自动补烘：这次抓到的干净图要存成底片，下次拖拽才有东西可复用
        w._drag_settle_until = 0.0
        w._last_backdrop = None
        w._glass = QImage(w._panel_rect.size(), QImage.Format_ARGB32_Premultiplied)
        rebaked: list[int] = []
        w.prepare_material = lambda *a, **k: rebaked.append(1)      # type: ignore[assignment]
        w._rebake_after_drag()
        check("冷静期后补烘一次", len(rebaked) == 1, str(len(rebaked)))
        check("补烘时把干净的这张记成底片",
              w._last_backdrop is not None
              and w._last_backdrop_rect == w._backdrop_rect(),
              "None" if w._last_backdrop is None else "ok")

        # 还在拖（或冷静期里）就不该补烘
        w._file_drag = True
        rebaked.clear()
        w._rebake_after_drag()
        check("拖拽未结束时不补烘", rebaked == [], str(len(rebaked)))
    finally:
        panel_mod.win32.user32.GetAsyncKeyState = orig_key
        w.close()


def _drop_event(md: QMimeData) -> QDropEvent:
    return QDropEvent(QPointF(10, 10), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)


def test_ghost_zorder() -> None:
    """跟手小窗被别的分区 raise 盖住之后要重新浮回最前。

    真机症状：从应用区把图标拖到置顶区，置顶区被悬停唤起、`show_zone()`
    里 `raise_()` 一下，跟手小窗就沉到它下面 —— 图标"看不见了"。修法是
    一个层级纪元：任何分区 raise 都 `bump_z_order()`，小窗每次同步时发现
    纪元变了就再 raise 一次。同时它必须登记进抓屏排除表，否则会跟壁纸
    一起被烘进玻璃（那就是上一个 bug）。
    """
    print("\n[7] 跟手小窗：层级重提 + 抓屏排除")
    from zones import panel as panel_mod
    from PySide6.QtGui import QPixmap

    w = make_win(4)
    pm = QPixmap(52, 52)
    pm.fill(0xFF3080FF)

    orig_scaled = panel_mod.ICONS.scaled
    panel_mod.ICONS.scaled = lambda path, px: pm        # type: ignore[assignment]
    try:
        w._drag_active = True
        w._drag_from = 0
        w._drag_pt = QPointF(300, 200)
        w._grab_off = QPointF()
        w._sync_ghost()
        check("拖拽中跟手小窗显示出来", w._ghost.isVisible())
        check("小窗记下当前层级纪元",
              w._ghost_epoch == panel_mod._Z_EPOCH,
              f"{w._ghost_epoch} vs {panel_mod._Z_EPOCH}")
        check("小窗登记进抓屏排除表", w._ghost in panel_mod._live_windows())

        # 别的分区 show_zone() -> 纪元 +1，把小窗压下去
        panel_mod.bump_z_order()
        before = w._ghost_epoch
        raised: list[int] = []
        real_raise = w._ghost.raise_
        w._ghost.raise_ = lambda: (raised.append(1), real_raise())[1]   # type: ignore[assignment]
        try:
            w._sync_ghost()
        finally:
            w._ghost.raise_ = real_raise                                # type: ignore[assignment]
        check("纪元变了就把小窗重新提到最前", len(raised) == 1, str(len(raised)))
        check("重提后跟上新纪元",
              w._ghost_epoch == panel_mod._Z_EPOCH and w._ghost_epoch != before)

        # 纪元没变就不要每帧都 raise（浪费，也会闪）
        raised.clear()
        w._sync_ghost()
        check("纪元没变时不重复 raise", raised == [], str(len(raised)))

        # 收起：隐藏 + 撤出排除表（否则以后每次抓屏都白绕一个死窗口）
        w._hide_ghost()
        check("收起后小窗不可见", not w._ghost.isVisible())
        check("收起后撤出抓屏排除表", w._ghost not in panel_mod._live_windows())
        check("收起后层级纪元归零", w._ghost_epoch == -1)

        # 拖拽结束后 sync 也不该把小窗留在屏幕上
        w._drag_active = False
        w._sync_ghost()
        check("不在拖拽时 sync 不弹出小窗", not w._ghost.isVisible())
    finally:
        panel_mod.ICONS.scaled = orig_scaled                             # type: ignore[assignment]
        w.close()


def test_cross_drop(tmp: Path) -> None:
    print("\n[8] 跨区拖拽：置顶 <-> 其它区")
    from zones.app import ZonesApp

    zc_pin = ZoneConfig(id="pinned", title="置顶", source="pinned", anchor="top-right")
    zc_apps = ZoneConfig(id="apps", title="应用", source="desktop", kind="apps",
                         anchor="top-left")
    win_pin, win_apps = StubWin(zc_pin), StubWin(zc_apps)
    from PySide6.QtCore import QRect

    win_pin.panel_global_rect = lambda: QRect(1000, 0, 100, 100)   # type: ignore[assignment]
    win_apps.panel_global_rect = lambda: QRect(0, 0, 100, 100)     # type: ignore[assignment]
    stub = StubApp([win_pin, win_apps])

    ZonesApp._cross_drop(stub, r"C:\x\steam.lnk", QPoint(1050, 50))
    check("拖进置顶区 -> 加入置顶", stub.pin_calls == [r"C:\x\steam.lnk"], str(stub.pin_calls))

    zc_pin.paths = [r"C:\x\steam.lnk"]
    win_pin.entries = [IconEntry(name="steam", path=r"C:\x\steam.lnk",
                                 is_dir=False, exists=True)]
    stub.pin_calls.clear()
    stub.unpin_calls.clear()
    ZonesApp._cross_drop(stub, r"C:\x\steam.lnk", QPoint(50, 50))
    check("从置顶区拖出去 -> 移除置顶", stub.unpin_calls == [r"C:\x\steam.lnk"],
          str(stub.unpin_calls))

    stub.pin_calls.clear()
    stub.unpin_calls.clear()
    ZonesApp._cross_drop(stub, r"C:\x\steam.lnk", QPoint(5000, 5000))
    check("松手处没有分区 -> 什么都不做",
          not stub.pin_calls and not stub.unpin_calls)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_drop_"))
    atexit.register(shutil.rmtree, tmp, True)

    test_screen_config(tmp)
    test_keyboard()
    test_drop_events()
    test_drop_rules(tmp)
    test_drag_shadow(tmp)
    test_ghost_zorder()
    test_cross_drop(tmp)

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAIL -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
