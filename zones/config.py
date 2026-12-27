"""配置读写。

设计原则：分区只描述"显示哪些东西"，绝不存储图标位置，也绝不移动用户的文件。
- source="desktop"：直接读真实桌面，按 kind 自动分类（应用 / 资料 / 文件夹 / 全部）
- source="folder"：读指定文件夹
- source="pinned"：只显示 paths 里列出的路径（置顶专区），顺序即显示顺序
- order：手工拖拽后的顺序覆盖（空表示按 sort 自动排序）

置顶只是"记住一个路径列表"，不会复制、移动或链接任何文件；原文件还在原处。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

def _app_dir() -> Path:
    """程序自己的目录：配置、日志、seen.json 都放这儿。

    源码态是仓库根目录；冻结态用 `sys.executable` 所在目录，这样"整个文件夹拷走就能用"。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_DIR = _app_dir()
CONFIG_PATH = APP_DIR / "config.json"
RUNTIME_DIR = APP_DIR / "runtime"
ASSETS_DIR = APP_DIR / "assets"
APP_ICON_PNG = ASSETS_DIR / "app_icon.png"
APP_ICON_ICO = ASSETS_DIR / "app.ico"

# 升级时自动接管旧配置：新版解压到旁边的新文件夹之后，用户不该被要求
# "去旧文件夹里把 config.json 拷过来"。这里只在本地还没有 config.json
# （也就是这一份程序第一次启动）时找一次，成功后记下是从哪儿捡的，由主程序写日志。
ADOPTED_FROM: Path | None = None


def _looks_like_config(path: Path) -> bool:
    """能不能解析成我们自己的配置（带 zones 列表的 JSON）。

    同一层目录里可能有十几个不相干的程序，光看文件名会把别人的 config.json 捡回来。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(raw, dict) and isinstance(raw.get("zones"), list)


def find_previous_config(here: Path) -> Path | None:
    """在 `here` 旁边的文件夹里找上一版留下的 config.json。

    换到新文件夹运行时，旧配置就留在旧文件夹里 —— 让程序自己去找，比让
    不懂电脑的人手动拷文件靠谱得多。

    只找两层：`<父目录>/*/config.json` 和 `<父目录>/*/*/config.json`
    （后者照顾"解压到 下载/新版/分区桌面/"这种多套了一层的）。
    取修改时间最新的那份 —— 用户真正在用的那份一直在写，时间最近。

    `here` 是**配置文件**的路径（`<本文件夹>/config.json`）。新旧两版摆在一起
    有两种常见摆法，两种都得认：
      · `下载/分区桌面_旧/config.json` 与 `下载/分区桌面_新/config.json`
        —— 程序目录是「分区桌面_新」，兄弟在它的父目录下；
      · `下载/分区桌面_旧/分区桌面/config.json` 与 `下载/分区桌面_新/分区桌面/config.json`
        —— zip 里自带一层「分区桌面」，所以兄弟在祖父目录下。
    因此两个层级都翻一遍。
    """
    home = here.parent                       # 程序自己的文件夹
    roots = []
    for root in (home.parent, home.parent.parent):
        try:
            if root == home or root.parent == root:   # 到了盘符根就停
                continue
            roots.append(root)
        except OSError:
            continue

    candidates: list[Path] = []
    for root in roots:
        try:
            children = [c for c in root.iterdir() if c.is_dir()]
        except OSError:
            continue
        for child in children:
            try:
                if child.resolve() == home.resolve():
                    continue
            except OSError:
                continue
            direct = child / "config.json"
            if direct.is_file():
                candidates.append(direct)
            try:
                for grand in child.iterdir():
                    if grand.is_dir():
                        deep = grand / "config.json"
                        if deep.is_file():
                            candidates.append(deep)
            except OSError:
                continue

    best: Path | None = None
    best_at = -1.0
    for cand in candidates:
        try:
            if cand.resolve() == here.resolve():
                continue
            at = cand.stat().st_mtime
        except OSError:
            continue
        if at <= best_at or not _looks_like_config(cand):
            continue
        best, best_at = cand, at
    return best


def _adopt_previous_config(path: Path) -> None:
    global ADOPTED_FROM
    # 只在冻结态做这件事：源码目录旁边常常还有别的工程，
    # 顺手捡一个不相干的 config.json 回来，排查起来比重装还麻烦。
    if not getattr(sys, "frozen", False):
        return
    src = find_previous_config(path)
    if src is None:
        return
    try:
        shutil.copy2(src, path)
    except OSError:
        return
    ADOPTED_FROM = src
    # 顺手把"哪些图标点过"也带过来（runtime/seen.json）。
    # 只带这一份：日志没必要，state.json 是崩溃还原标记，越过版本带过来反而危险。
    seen_src = src.parent / "runtime" / "seen.json"
    seen_dst = path.parent / "runtime" / "seen.json"
    try:
        if seen_src.is_file() and not seen_dst.exists():
            seen_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(seen_src, seen_dst)
    except OSError:
        pass

# 六个"角落/居中"锚点是老模型：位置完全由 margin 决定，只能贴角或贴中。
# 后四个"整条边"锚点是 M5 编辑器加的：松手吸到最近那条边之后，沿边方向的位置
# 由 box_x / box_y 记住，所以能停在左边中段、上边偏右这种地方。
ANCHORS = ("top-left", "top-center", "top-right",
           "bottom-left", "bottom-center", "bottom-right",
           "left", "right", "top", "bottom")
KINDS = ("all", "apps", "docs", "folders")


def _default_label_mode(source: str, kind: str) -> str:
    """老配置没有 label_mode 时按区类型补一个合理默认。

    应用/置顶的图标自带辨识度（看图标就知道是什么），名字只在悬停时浮现；
    资料/文件夹的图标长得几乎一样，必须常显名字才能区分。
    这条规则同时被 load() 的迁移和 defaults() 使用，避免两处漂移。
    """
    if source == "pinned" or kind == "apps":
        return "hover"
    return "always"


@dataclass
class ZoneConfig:
    id: str
    title: str
    source: str = "desktop"      # desktop | folder | pinned
    kind: str = "all"            # desktop 源时的分类
    folder: str = ""             # folder 源时的目录
    paths: list[str] = field(default_factory=list)   # pinned 源时的路径列表（顺序即显示顺序）
    order: list[str] = field(default_factory=list)   # 手工拖拽后的顺序（空=按 sort 自动排序）
    anchor: str = "top-left"
    # 这块分区贴在哪块屏上：空 = 主屏（老配置都是空，行为不变）；
    # 否则存 QScreen.name()，插拔显示器后找不到就回落到主屏。
    screen: str = ""
    # M5 编辑器拖出来的框：屏幕坐标（逻辑像素），-1 表示"没框过，按锚点走"。
    # 框是**上限**不是尺寸：玻璃永远按内容自适应（列数×行数×格子），
    # 只是不再超出这个框 —— 所以空的分区不会撑成一大块空玻璃。
    box_x: int = -1
    box_y: int = -1
    box_w: int = -1
    box_h: int = -1
    columns: int = 4
    margin: int = 14
    trigger_pad: int = 16
    sort: str = "name"           # name | mtime | type | manual（pinned 默认 manual）
    # always：名字常显；hover：平时只有图标，鼠标停在图标上才淡入名字。
    # 应用/置顶这类"图标一看就知道是什么"的区用 hover；文件夹/资料长得都差不多，
    # 必须常显名字才能分辨。
    label_mode: str = "always"
    max_items: int = 80
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    enabled: bool = True


@dataclass
class Config:
    zones: list[ZoneConfig] = field(default_factory=list)
    theme: str = "auto"
    dwell_ms: int = 110
    grace_ms: int = 200
    open_on: str = "double"
    hide_real_icons: bool = True
    show_titles: bool = True
    start_with_windows: bool = False
    # 别的程序最大化（游戏、全屏视频）时自动挂起：停掉 16ms 轮询、把玻璃/投影/
    # 图标位图全部扔掉，只留一个 160ms 的哨兵看它什么时候退下去。
    # 打游戏时本来也用不到桌面分区，占着几百兆工作集只是拖累帧数。
    pause_on_maximized: bool = True
    # 顶边那条搜索区域。False = 悬停不弹、热键也不弹（托盘「禁用搜索区域」）。
    search_enabled: bool = True
    # 出现/收起的手感。这里只放"档位名"，具体参数在 zones/motion.py：
    # spring = 浮现（老做法），liquid = 凝珠（挤压-拉伸 + 一次回弹 + 高光扫过）
    animation: str = "liquid"
    # desktop：只在鼠标下面是桌面时展开（默认，绝不打扰最大化窗口）
    # always：任何窗口上都展开，当作贴边 HUD 用（用户显式开启）
    gate_mode: str = "desktop"
    # 液态玻璃的可调参数（厚度/磨砂/不透明度……）。留空 = 用 LiquidStyle 的默认值。
    # 只存用户改过的旋钮；缺项按默认值补，所以手改坏一个字段不会把别的也带偏。
    material: dict = field(default_factory=dict)

    # ---------------------------------------------------------------- 读写
    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        if not path.exists():
            # 第一次启动（多半是刚升级到新文件夹）：先看看旧版还留在旁边吗。
            _adopt_previous_config(path)
        if not path.exists():
            cfg = cls.defaults()
            cfg.save(path)
            return cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cfg = cls.defaults()
            cfg.save(path)
            return cfg

        zones: list[ZoneConfig] = []
        for z in raw.get("zones", []):
            if not isinstance(z, dict) or "id" not in z:
                continue
            zones.append(ZoneConfig(
                id=str(z["id"]),
                title=str(z.get("title", z["id"])),
                source=z.get("source", "desktop") if z.get("source") in ("desktop", "folder", "pinned") else "desktop",
                kind=z.get("kind", "all") if z.get("kind") in KINDS else "all",
                folder=str(z.get("folder", "")),
                paths=[str(x) for x in z.get("paths", [])],
                order=[str(x) for x in z.get("order", [])],
                anchor=z.get("anchor", "top-left") if z.get("anchor") in ANCHORS else "top-left",
                screen=str(z.get("screen", "")),
                box_x=int(z.get("box_x", -1) or -1),
                box_y=int(z.get("box_y", -1) or -1),
                box_w=int(z.get("box_w", -1) or -1),
                box_h=int(z.get("box_h", -1) or -1),
                columns=max(1, int(z.get("columns", 4))),
                margin=int(z.get("margin", 14)),
                trigger_pad=int(z.get("trigger_pad", 16)),
                sort=(z.get("sort") if z.get("sort") in ("name", "mtime", "type", "manual") else "name"),
                label_mode=(z.get("label_mode") if z.get("label_mode") in ("always", "hover")
                            else _default_label_mode(z.get("source", "desktop"), z.get("kind", "all"))),
                max_items=int(z.get("max_items", 80)),
                include=[str(x) for x in z.get("include", [])],
                exclude=[str(x) for x in z.get("exclude", [])],
                enabled=bool(z.get("enabled", True)),
            ))
        if not zones:
            zones = cls.defaults().zones
        elif not any(z.source == "pinned" for z in zones):
            # 老配置（v2 之前只有 3 个自动分类区）升级时补一个空的置顶区，
            # 放在"应用"之后，右上角。老用户不会突然失去任何东西。
            zones.insert(1, ZoneConfig(id="pinned", title="置顶", source="pinned",
                                       sort="manual", anchor="top-right",
                                       columns=5, margin=12))

        return cls(
            zones=zones,
            theme=raw.get("theme", "auto") if raw.get("theme") in ("auto", "dark", "light") else "auto",
            dwell_ms=int(raw.get("dwell_ms", 110)),
            grace_ms=int(raw.get("grace_ms", 200)),
            open_on=raw.get("open_on", "double") if raw.get("open_on") in ("double", "single") else "double",
            hide_real_icons=bool(raw.get("hide_real_icons", True)),
            show_titles=bool(raw.get("show_titles", True)),
            start_with_windows=bool(raw.get("start_with_windows", False)),
            pause_on_maximized=bool(raw.get("pause_on_maximized", True)),
            search_enabled=bool(raw.get("search_enabled", True)),
            animation=raw.get("animation") if raw.get("animation") in ("spring", "liquid", "jelly") else "liquid",
            gate_mode=raw.get("gate_mode", "desktop") if raw.get("gate_mode") in ("desktop", "always") else "desktop",
            material=(raw.get("material") if isinstance(raw.get("material"), dict) else {}),
        )

    def save(self, path: Path = CONFIG_PATH) -> None:
        data = {
            "version": 2,
            "theme": self.theme,
            "dwell_ms": self.dwell_ms,
            "grace_ms": self.grace_ms,
            "open_on": self.open_on,
            "hide_real_icons": self.hide_real_icons,
            "show_titles": self.show_titles,
            "start_with_windows": self.start_with_windows,
            "pause_on_maximized": self.pause_on_maximized,
            "search_enabled": self.search_enabled,
            "animation": self.animation,
            "gate_mode": self.gate_mode,
            "material": dict(self.material),
            "zones": [
                {
                    "id": z.id, "title": z.title, "source": z.source, "kind": z.kind,
                    "folder": z.folder, "paths": z.paths, "order": z.order,
                    "anchor": z.anchor, "screen": z.screen,
                    "box_x": z.box_x, "box_y": z.box_y,
                    "box_w": z.box_w, "box_h": z.box_h,
                    "columns": z.columns, "margin": z.margin, "trigger_pad": z.trigger_pad,
                    "sort": z.sort, "max_items": z.max_items,
                    "label_mode": z.label_mode,
                    "include": z.include, "exclude": z.exclude, "enabled": z.enabled,
                }
                for z in self.zones
            ],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        # 覆盖前留一份上一次的配置。手改坏了、或者哪个脚本误写，都还能捞回来。
        try:
            if path.exists():
                path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
        except OSError:
            pass
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------------------------------------------------------------- 默认
    @classmethod
    def defaults(cls) -> "Config":
        return cls(zones=[
            # 应用和置顶：图标本身就是"脸"，名字只在悬停时浮现
            ZoneConfig(id="apps", title="应用", source="desktop", kind="apps",
                       anchor="top-left", columns=5, margin=12, label_mode="hover"),
            ZoneConfig(id="pinned", title="置顶", source="pinned", sort="manual",
                       anchor="top-right", columns=5, margin=12, label_mode="hover"),
            # 资料和文件夹：图标长得一模一样，名字必须常显
            ZoneConfig(id="docs", title="资料", source="desktop", kind="docs",
                       anchor="bottom-right", columns=4, margin=12, label_mode="always"),
            ZoneConfig(id="folders", title="文件夹", source="desktop", kind="folders",
                       anchor="bottom-left", columns=3, margin=12, label_mode="always"),
        ])

    # ---------------------------------------------------------------- 置顶
    def pinned_zone(self) -> "ZoneConfig | None":
        for z in self.zones:
            if z.source == "pinned":
                return z
        return None

    def add_to_pinned(self, path: str) -> bool:
        """把一条路径加进置顶专区。返回 False 表示已经在里面。

        不复制也不移动文件：只记一个绝对路径，原文件仍在原处。
        路径失效（文件被删/改名）时，面板显示为不可用而不是崩掉。
        """
        z = self.pinned_zone()
        if z is None:
            z = ZoneConfig(id="pinned", title="置顶", source="pinned", sort="manual",
                           anchor="top-right", columns=5, margin=12)
            self.zones.insert(0, z)
        key = os.path.normcase(os.path.abspath(path))
        for p in z.paths:
            if os.path.normcase(os.path.abspath(p)) == key:
                return False
        z.paths.append(path)
        return True

    def remove_from_pinned(self, path: str) -> bool:
        z = self.pinned_zone()
        if z is None:
            return False
        key = os.path.normcase(os.path.abspath(path))
        before = len(z.paths)
        z.paths = [p for p in z.paths
                   if os.path.normcase(os.path.abspath(p)) != key]
        return len(z.paths) != before


def desktop_dir() -> Path:
    if sys.platform != "win32":
        return Path.home() / "Desktop"
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return Path(os.path.expanduser("~")) / "Desktop"
