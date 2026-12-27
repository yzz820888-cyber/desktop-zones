"""主程序：光标轮询 → 停留判定 → 分区浮现。

安全设计（这是整个项目最重要的部分）：
1. 启动时如果发现上次异常退出留下的标记，先把真实桌面图标恢复回来，再继续。
2. 托盘常驻"恢复桌面图标并退出"；退出、异常、Ctrl+C 都会走同一个恢复路径。
3. 全局热键 Ctrl+Alt+Shift+D 强制恢复（不依赖本进程还能响应）。
4. 启动时按 config.json 的 hide_real_icons 决定是否隐藏系统图标（默认隐藏）；
   --no-hide 或托盘开关可以关掉。任何情况下退出都会还原，且尊重用户原本就隐藏的状态。
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import time
import traceback
from ctypes import wintypes
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (QAbstractNativeEventFilter, QObject, QPoint, QRect, QSize,
                            Qt, QTimer)
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from . import autostart, motion, win32
from .about import AboutCard
from . import config as config_mod
from .config import CONFIG_PATH, RUNTIME_DIR, Config, desktop_dir
from .hint import HintOverlay, hint_items
from .liquid import PRESETS, style_from_config, style_to_config
from .motion import ANIMATIONS
from .panel import (ICONS, SHADOW_PAD, ZoneWindow, classify, release_shared_caches,
                    squircle_path)  # noqa: F401
from .search import HoverTimer, SearchPanel, trigger_at
from .seen import SEEN
from .settings import SettingsPanel
from .version import APP_NAME, APP_VERSION

if TYPE_CHECKING:  # 只为类型标注，避免启动时多 import 一个全屏模块
    from .editor import ZoneEditor

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 显式声明签名：不声明时 HWND 返回值会被当成 32 位 c_int，64 位进程里高位一旦
# 非零就会拿到被截断的假句柄，表现为"门控偶发失效/热键偶发失灵"这类难查的问题。
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT

WM_HOTKEY = 0x0312
WM_QUERYENDSESSION = 0x0011
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_D = 0x44
VK_K = 0x4B
VK_Z = 0x5A
VK_F9 = 0x78
VK_F12 = 0x7B

# 主热键候选。真实机器上 Ctrl+Alt+D 很可能被截图/翻译/输入法工具占用，
# 所以不能只注册一个然后静默失败——必须挨个试，并把最终生效的组合显示给用户。
TOGGLE_COMBOS = [
    ("Ctrl+Alt+D", MOD_CONTROL | MOD_ALT, VK_D),
    ("Ctrl+Shift+D", MOD_CONTROL | MOD_SHIFT, VK_D),
    ("Ctrl+Alt+Z", MOD_CONTROL | MOD_ALT, VK_Z),
    ("Ctrl+Alt+F9", MOD_CONTROL | MOD_ALT, VK_F9),
]
RESTORE_COMBOS = [
    ("Ctrl+Alt+Shift+D", MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_D),
    ("Ctrl+Shift+F9", MOD_CONTROL | MOD_SHIFT, VK_F9),
]
# 搜索。用一个"平时不会碰"的组合：单键 F12 会和浏览器/调试器抢，
# Ctrl+空格 会被输入法吃掉（中文用户几乎必然中招），Ctrl+Alt+空格 同理。
SEARCH_COMBOS = [
    ("Ctrl+Alt+K", MOD_CONTROL | MOD_ALT, VK_K),
    ("Ctrl+Shift+K", MOD_CONTROL | MOD_SHIFT, VK_K),
    ("Ctrl+Alt+F12", MOD_CONTROL | MOD_ALT, VK_F12),
]

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080

STATE_PATH = RUNTIME_DIR / "state.json"
LOG_PATH = RUNTIME_DIR / "app.log"
LOCK_NAME = "Global\\DesktopZones.SingleInstance"

# Explorer 崩溃重启后会广播这个消息，托盘图标必须重新添加，
# 真实桌面图标也会被重建（显隐状态丢失），需要重新应用一次。
WM_TASKBARCREATED = user32.RegisterWindowMessageW("TaskbarCreated")

POLL_MS = 16
# 最大化哨兵的轮询间隔。挂起期间 16ms 的悬停轮询是停掉的，只剩这一个：
# 160ms 一次 IsZoomed，CPU 占比可以忽略，切回桌面时最多多等 160ms。
SENTINEL_MS = 160
# 闲时回收：5 分钟没有任何悬停 / 面板开着，就把各区的像素图全放掉，
# 并把工作集还给系统一次（见 _tick_idle）。
IDLE_RELEASE_S = 300.0


# ------------------------------------------------------------------ 日志
LOG_MAX_BYTES = 512 * 1024


def log(msg: str) -> None:
    try:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        # 只留一份上一代日志：跑上几个月也不会长成几十兆。
        # replace 是原子的，改名失败（被杀软占着）就算了，继续往后追加。
        try:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                LOG_PATH.replace(LOG_PATH.with_name(LOG_PATH.name + ".1"))
        except OSError:
            pass
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass


# ------------------------------------------------------------------ 单实例
_MUTEX_HANDLE = None


def acquire_single_instance() -> bool:
    """命名互斥体。必须把句柄留着——句柄被回收，互斥体就没了。"""
    global _MUTEX_HANDLE
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, LOCK_NAME)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


# ------------------------------------------------------------------ 安全状态
class Safety:
    """记录"我们此刻是否隐藏了真实图标"，用来保证任何退出路径都能还原。

    两条铁律（都是会真出事的）：
    1. 只有"我们真的改过"才负责还原。用户自己隐藏了图标，退出时不许强行显示。
    2. 还原失败时绝不能删掉崩溃标记——否则下次启动不再尝试，桌面就永远空着。
    """

    def __init__(self) -> None:
        self.hidden_by_us = False
        self.baseline_hidden: bool | None = None   # 启动时系统原本的状态
        self.restore_failed = False
        # 上次崩溃留下的欠账：图标仍然是隐藏的，而那次隐藏是我们干的。
        # 有这笔账时，即使 baseline 也是"隐藏"，也不能当成用户自己的选择。
        self.pending_restore = False

    # ---- 崩溃标记 -------------------------------------------------
    def write_marker(self, hidden: bool) -> None:
        try:
            RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
            if hidden:
                # baseline 必须一起记下来：如果用户本来就是隐藏状态，我们只是
                # "接管"了一个已经空着的桌面，崩溃后绝不能替他显示出来。
                STATE_PATH.write_text(
                    json.dumps({"hidden": True, "pid": os.getpid(), "baseline": self.baseline_hidden}),
                    encoding="utf-8",
                )
            elif STATE_PATH.exists():
                STATE_PATH.unlink()
        except OSError:
            pass

    def recover_from_crash(self) -> bool:
        if not STATE_PATH.exists():
            return False
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {"hidden": True}
        restored = False
        if raw.get("hidden"):
            if raw.get("baseline") is True:
                # 那次是我们隐藏的没错，但用户原本就隐藏着：不还原才是对的。
                log("crash marker: baseline was hidden by user -> nothing to restore")
                restored = True
            else:
                try:
                    ok = win32.set_desktop_icons_hidden(False)
                    log(f"crash marker found -> restore icons ok={ok}")
                    restored = ok
                except Exception:
                    log("crash recovery failed:\n" + traceback.format_exc())
            if not restored:
                # 保留标记，下次启动继续尝试；宁可不删也不能丢掉"欠用户一次还原"。
                self.pending_restore = True
                return False
        try:
            STATE_PATH.unlink()
        except OSError:
            pass
        return restored

    # ---- 显隐 ------------------------------------------------------
    def set_hidden(self, hidden: bool) -> bool:
        if hidden == self.hidden_by_us:
            return True
        if self.baseline_hidden is None:
            # 有崩溃欠账时，"现在是隐藏的"是我们上次留下的，不能当成用户的选择；
            # 否则 restore() 会以为自己不该动它，图标就永远回不来了。
            self.baseline_hidden = False if self.pending_restore else win32.desktop_icons_hidden()
            log(f"baseline HideIcons={self.baseline_hidden} (pending_restore={self.pending_restore})")
        ok = win32.set_desktop_icons_hidden(hidden)
        log(f"set_desktop_icons_hidden({hidden}) -> {ok}")
        if ok and hidden and self.baseline_hidden is True and not self.pending_restore:
            # 桌面本来就是隐藏的：我们什么都没改成，别把功劳记在自己头上，
            # 更不能写崩溃标记——否则下次启动会误以为"该还原"，把用户自己
            # 藏起来的图标强行显示出来。
            log("already hidden by user -> not taking ownership")
            return True
        if ok:
            self.hidden_by_us = hidden
            self.write_marker(hidden)
            win32.refresh_desktop()
        return ok

    def restore(self) -> bool:
        """退出前还原，返回是否处于安全状态（已还原或本来就无需还原）。"""
        if not self.hidden_by_us:
            if self.pending_restore:
                # 这次没接管（比如用户关了隐藏开关），但上次的欠账还没还：顺手还掉。
                ok = win32.set_desktop_icons_hidden(False)
                log(f"pending restore on exit -> {ok}")
                if ok:
                    self.pending_restore = False
                    self.write_marker(False)
                    return True
                self.write_marker(True)
                return False
            self.write_marker(False)
            return True
        if self.baseline_hidden:
            # 用户自己就是隐藏状态，我们不该把它变成"显示"。
            log("baseline was hidden by user -> leave untouched")
            self.hidden_by_us = False
            self.write_marker(False)
            return True
        ok = False
        try:
            ok = win32.set_desktop_icons_hidden(False)
        except Exception:
            log("restore failed:\n" + traceback.format_exc())
        log(f"restore on exit -> {ok}")
        if ok:
            self.hidden_by_us = False
            self.write_marker(False)
        else:
            self.restore_failed = True
            self.write_marker(True)      # 欠账留着，下次启动继续还
        return ok


# ------------------------------------------------------------------ 门控
class Gate:
    """判断鼠标下方到底是不是"桌面"。

    这是防止面板浮在最大化窗口/游戏上出现图标鬼影的关键。
    WindowFromPoint 会忽略隐藏窗口和 WS_EX_TRANSPARENT 窗口，正好是本工程需要的语义。
    """

    _class_cache: dict[int, str] = {}

    @classmethod
    def root_class(cls, hwnd: int) -> str:
        if not hwnd:
            return ""
        cached = cls._class_cache.get(hwnd)
        if cached is not None:
            return cached
        root = user32.GetAncestor(hwnd, 2) or hwnd      # GA_ROOT
        buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(root, buf, 128)
        name = buf.value
        if len(cls._class_cache) > 256:
            cls._class_cache.clear()
        cls._class_cache[hwnd] = name
        return name

    @classmethod
    def is_desktop_at(cls, x: int, y: int, own: set[int]) -> bool:
        pt = wintypes.POINT(x, y)
        hwnd = user32.WindowFromPoint(pt)
        if not hwnd:
            return False
        if hwnd in own:
            return True
        return cls.root_class(hwnd) in ("Progman", "WorkerW")


# ------------------------------------------------------------------ 原生消息
class NativeFilter(QAbstractNativeEventFilter):
    """接住两件必须在原生层处理的事：

    - WM_HOTKEY：全局热键
    - WM_TASKBARCREATED：Explorer 重启（崩溃/更新）后托盘图标会消失，
      必须重新 add 一次；同时真实桌面图标会被重建，显隐状态也丢了。
    """

    def __init__(self, on_hotkey, on_taskbar_created=None) -> None:
        super().__init__()
        self.on_hotkey = on_hotkey
        self.on_taskbar_created = on_taskbar_created

    def nativeEventFilter(self, event_type, message):      # type: ignore[override]
        try:
            if event_type == b"windows_generic_MSG":
                msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
                if msg.message == WM_HOTKEY:
                    self.on_hotkey(int(msg.wParam))
                elif WM_TASKBARCREATED and msg.message == WM_TASKBARCREATED:
                    if self.on_taskbar_created:
                        self.on_taskbar_created()
        except Exception:
            pass
        return False, 0


# ------------------------------------------------------------------ 分区状态
class ZoneState:
    def __init__(self, win: ZoneWindow) -> None:
        self.win = win
        self.visible = False
        self.since = 0.0            # 鼠标进入感应区的时刻
        self.left_at = 0.0          # 离开感应区的时刻
        self.inside = False
        # 键盘 Esc 收起的标记：光标还压在感应带里的时候不能马上又弹回来，
        # 得等它先离开一次（见 _tick 里的 over_trigger 分支）。
        self.blocked = False


# ------------------------------------------------------------------ 应用
class ZonesApp(QObject):
    def __init__(self, app: QApplication, hide_icons: bool = True, autostart_zones: bool = True):
        super().__init__()
        self.app = app
        self.cfg = Config.load()
        # 升级到新文件夹时，配置是从旁边那个旧文件夹里自动捡回来的。
        # 记一笔，方便用户事后确认"我的分区布局跟过来了"。
        adopted = config_mod.ADOPTED_FROM
        if adopted is not None:
            log(f"adopted config from previous install: {adopted}")
        self.safety = Safety()
        self.hide_icons = hide_icons
        self.pinned = False
        self.states: list[ZoneState] = []
        self.own_hwnds: set[int] = set()
        self.tray: QSystemTrayIcon | None = None
        self._paused = False
        # 最大化挂起：别的程序占满屏幕时（游戏、全屏视频）把定时器和像素缓存
        # 全部放掉，只留一个 160ms 的哨兵看它什么时候退下去。
        self._suspended = False
        # 上次查"前台是不是占满屏幕"的时刻。250ms 查一次就够了，
        # 每 16ms 都去碰 Win32 是白烧 CPU。
        self._fg_checked = 0.0
        # 用户手动叫我们出来（托盘 / 热键 / 编辑器）之后先别再自动挂起：
        # 不然他刚点"显示全部区域"，250ms 后又被收走，看着像开关坏了。
        # 等前台那个最大化窗口退下去一次，这个静音才解除。
        self._suspend_muted = False
        # 预热收尾时有一次 EmptyWorkingSet（见 _warmup_trim）；一个进程只剪一次。
        self._warm_trimmed = False
        self.hint_disabled = False
        self.settings: "SettingsPanel | None" = None
        self.about: "AboutCard | None" = None
        self.editor: "ZoneEditor | None" = None
        self.search: "SearchPanel | None" = None
        self._search_hover = HoverTimer(self.cfg.dwell_ms / 1000.0,
                                        self.cfg.grace_ms / 1000.0)
        self.clock = time.monotonic          # 可注入，便于测试
        # 闲时回收（_tick_idle）的计时起点：最后一次「有人在用」的时刻。
        self._last_active = self.clock()
        self._idle_released = False

        self.safety.recover_from_crash()

        for z in self.cfg.zones:
            if not z.enabled:
                continue
            w = ZoneWindow(z, self.cfg)
            self._wire(w)
            self.states.append(ZoneState(w))

        # 第一次运行：把"现在已有的东西"全部登记成老条目。
        # 否则一启动满屏小点，"新到"就没意义了——用户要的是"我自己刚放的东西"。
        # 只在没有 baseline 时生效，之后是空操作。
        #
        # 注意不能只拿各区 entries：那已经过 kind 过滤和 max_items 截断，
        # 被过滤掉的条目没登记，等哪天进了某个区就会凭空变成"新到的"。
        if not SEEN.seeded:
            seen_paths: list[str] = []
            try:
                seen_paths.extend(it.path for it in win32.list_desktop_items())
            except OSError:
                log("seed: list_desktop_items failed\n" + traceback.format_exc())
            for zc in self.cfg.zones:
                if zc.source == "pinned":
                    seen_paths.extend(zc.paths)
                elif zc.source == "folder" and zc.folder:
                    try:
                        with os.scandir(zc.folder) as it:
                            seen_paths.extend(e.path for e in it)
                    except OSError:
                        pass
            if SEEN.seed(seen_paths):
                log(f"seen baseline seeded: {len(seen_paths)} items")

        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._tick)

        self._watcher = QTimer(self)          # 桌面内容变化时重新扫描
        self._watcher.setInterval(2500)
        self._watcher.timeout.connect(self._rescan)

        self._refresh_timer = QTimer(self)    # 刷新壁纸/玻璃
        self._refresh_timer.setInterval(10 * 60 * 1000)
        self._refresh_timer.timeout.connect(self._refresh_material)

        # 最大化哨兵：只在挂起时跑。160ms 一次 IsZoomed/GetWindowRect，
        # 比 16ms 的悬停轮询便宜三个数量级，用户从游戏切回来也感觉不到延迟。
        self._sentinel = QTimer(self)
        self._sentinel.setInterval(SENTINEL_MS)
        self._sentinel.timeout.connect(self._check_suspended)

        self._install_hotkeys()
        self._build_tray()
        self._start_warmup()
        self._watch_screens()
        self.hint = HintOverlay()

        # 开机自启以注册表为准：配置里写了 true 就补写一次（换机器/换路径后
        # 旧值会指向不存在的路径，所以启动时顺带校正）。
        if self.cfg.start_with_windows:
            if not autostart.is_enabled() or autostart.current_command() != autostart.command():
                if autostart.set_enabled(True):
                    log("autostart entry refreshed")
                else:
                    log("autostart entry refresh failed")

        QGuiApplication.instance().aboutToQuit.connect(self.shutdown)

        self._poll.start()
        self._watcher.start()
        self._refresh_timer.start()

        if hide_icons and self.cfg.hide_real_icons:
            ok = self.safety.set_hidden(True)
            log(f"initial hide real icons -> {ok}")
            self._update_tray_tip()
            if not ok:
                # 系统拒绝改 Explorer 的图标显示：此时真实图标仍在，浮层会和它重叠。
                # 不用模态弹窗（会挡住开机流程），走托盘气泡提示一次。
                log("initial hide failed -> real icons still visible")
                self._initial_hide_failed = True
                if self.tray:
                    self.tray.showMessage(
                        "分区桌面",
                        "没能隐藏系统桌面图标，浮现的分区会和真实图标重叠。\n"
                        "可以先双击「自检.bat」看原因；或右键托盘 → 取消勾选"
                        "「隐藏真实桌面图标」，只把分区当贴边工具盘用。",
                        QSystemTrayIcon.Warning, 10000)

        log("started, zones=" + ",".join(s.win.cfg.id for s in self.states))

        # 低完整性进程读不了 MSIX 包保护的安装目录（见 win32.integrity_level），
        # 那类应用的快捷方式会退回"未知文件"白页。这是环境问题，代码补救不了，
        # 只能明确告诉用户怎么绕开，别让人以为程序坏了。
        self._check_integrity()

        # 首次运行（没有任何历史标记）给一次发现性提示：否则用户看到的是
        # "桌面空了、什么都没有"，这正是最容易让人以为程序坏了的一刻。
        self._maybe_first_run_hint()

    def _check_integrity(self) -> None:
        """自己跑在低完整性级别时提示一次（只影响图标，功能都正常）。"""
        level = win32.integrity_level()
        log(f"integrity: {level or 'unknown'}")
        if level != "LOW":
            return
        if not self.tray:
            return
        self._integrity_warned = True
        self.tray.showMessage(
            "分区桌面",
            "程序所在文件夹被 Windows 标成了「低完整性」，商店类应用（如 WorkBuddy）"
            "的图标可能显示成空白纸。\n"
            "把整个文件夹复制或解压到普通位置（例如 D:\\\\分区桌面）再双击运行即可。",
            QSystemTrayIcon.Warning, 15000)

    def _maybe_first_run_hint(self) -> None:
        hint_path = RUNTIME_DIR / "first_run_done"
        if hint_path.exists() or not self.tray:
            return
        if getattr(self, "_initial_hide_failed", False):
            return   # 已经弹过"隐藏失败"，别再叠一条，两个气泡会互相盖掉
        if getattr(self, "_integrity_warned", False):
            return   # 同上：低完整性那条更重要，别把它顶掉
        self.tray.showMessage(
            "分区桌面已启动",
            "桌面图标藏起来了。把鼠标移到屏幕边缘停一下，分区就会浮现：\n"
            "左上角 = 应用　右上角 = 置顶　右下角 = 资料　左下角 = 文件夹\n"
            f"想一次看全部：{self.hotkey_label}，或单击托盘图标。",
            QSystemTrayIcon.Information, 12000)
        # 气泡容易被系统折叠成"一条通知"，所以真正的引导是屏幕上那圈呼吸框：
        # 它直接长在"以后会长出面板的位置"，看一眼就知道往哪儿放鼠标。
        QTimer.singleShot(900, self.show_hint)

    def show_hint(self, force: bool = False) -> None:
        """把每个分区将来的位置呼吸一遍。托盘里可以随时重播（force=True）。"""
        if getattr(self, "hint_disabled", False):
            return          # 测试与截图脚本里关掉，避免引导层混进画面
        if any(s.visible for s in self.states):
            return          # 用户已经摸到面板了，别在他眼前弹引导
        cur = self._cursor()
        if not force and not Gate.is_desktop_at(cur.x(), cur.y(), self._own_hwnd_set()):
            # 桌面被窗口挡着时画一圈"将来这里会有东西"的框只会显得莫名其妙。
            # 等一会儿再试（最多约 30 秒），用户切回桌面就会看到。
            tries = getattr(self, "_hint_tries", 0)
            if tries < 6:
                self._hint_tries = tries + 1
                QTimer.singleShot(5000, self.show_hint)
            else:
                log("hint skipped: desktop not visible")
                self._hint_tries = 0
            return
        self._hint_tries = 0
        items = hint_items([s.win for s in self.states])
        if not items:
            return
        footer = f"想一次看全部：{self.hotkey_label}　·　单击托盘图标也行"
        try:
            self.hint.show_hint(items, footer)
        except Exception:
            log("show hint failed:\n" + traceback.format_exc())
            return
        # 只有真的演示过才算"看过"：否则气泡被系统吞掉、引导又没显示，
        # 用户就永远等不到这唯一一次的自我解释了。
        try:
            (RUNTIME_DIR / "first_run_done").write_text("1", encoding="utf-8")
        except OSError:
            pass

    # -------------------------------------------------------------- 热键
    def _install_hotkeys(self) -> None:
        self._hotkeys: dict[int, str] = {}
        self.hotkey_label = "（无可用热键）"
        self.restore_hotkey_label = "（无可用热键）"
        self.search_hotkey_label = "（无可用热键）"
        hid = 1
        for label, mods, vk in TOGGLE_COMBOS:
            if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                self._hotkeys[hid] = "toggle-all"
                self.hotkey_label = label
                log(f"RegisterHotKey toggle-all {label} -> ok")
                hid += 1
                break
            log(f"RegisterHotKey toggle-all {label} -> busy")
        for label, mods, vk in RESTORE_COMBOS:
            if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                self._hotkeys[hid] = "restore-exit"
                self.restore_hotkey_label = label
                log(f"RegisterHotKey restore-exit {label} -> ok")
                hid += 1
                break
            log(f"RegisterHotKey restore-exit {label} -> busy")
        for label, mods, vk in SEARCH_COMBOS:
            if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                self._hotkeys[hid] = "search"
                self.search_hotkey_label = label
                log(f"RegisterHotKey search {label} -> ok")
                break
            log(f"RegisterHotKey search {label} -> busy")
        self._filter = NativeFilter(self._on_hotkey, self._on_taskbar_created)
        QApplication.instance().installNativeEventFilter(self._filter)

    def _on_taskbar_created(self) -> None:
        """Explorer 重启：托盘要重新挂上，真实图标显隐要重新施加。"""
        log("TaskbarCreated received (explorer restarted)")
        if self.tray is not None:
            try:
                self.tray.hide()
                self.tray.show()
            except Exception:
                log("tray re-add failed:\n" + traceback.format_exc())
        if self.safety.hidden_by_us:
            try:
                ok = win32.set_desktop_icons_hidden(True)
                log(f"re-apply hidden icons after explorer restart -> {ok}")
            except Exception:
                log("re-apply failed:\n" + traceback.format_exc())
        for st in self.states:
            st.win.invalidate_material()

    def _on_hotkey(self, hid: int) -> None:
        name = self._hotkeys.get(hid)
        log(f"hotkey {name}")
        if name == "toggle-all":
            self.toggle_all()
        elif name == "restore-exit":
            self.emergency_restore()
        elif name == "search":
            self.open_search()

    def toggle_all(self) -> None:
        self._mute_suspend()
        self.pinned = not self.pinned
        if self.pinned:
            self.show_all()
        else:
            for st in self.states:
                self._hide(st)

    def show_all(self) -> None:
        """全部展开并钉住（演示 / 找东西 / 陌生人用你电脑时）。"""
        self._mute_suspend()
        self.pinned = True
        for st in self.states:
            self._show(st)

    def emergency_restore(self) -> None:
        ok = self.safety.restore()
        if not ok:
            log("emergency restore FAILED - staying alive")
            QMessageBox.critical(
                None, "分区桌面",
                "自动恢复桌面图标失败。\n\n请手动操作：右键桌面 → 查看 → 显示桌面图标。\n"
                "程序会继续运行，方便你再试一次。")
            return
        self.app.quit()

    def _show_about(self) -> None:
        """托盘「关于」：一张玻璃名片。

        别人反馈问题的时候，第一件事往往是问"你装的是哪一版、装在哪个目录"；
        点一下「关于」就能读到，路径还能直接点着复制，比让他右键 exe →
        属性 → 详细信息快得多。面板每次新建、关掉即销毁 —— 和「外观」一样，
        玻璃和投影用完就还给系统。
        """
        if self.about is not None:
            self.about.show()
            self.about.raise_()
            self.about.activateWindow()
            return
        self._mute_suspend()
        hotkeys = {
            "显示 / 隐藏": self.hotkey_label,
            "恢复并退出": self.restore_hotkey_label,
            "搜索": self.search_hotkey_label,
        }
        card = AboutCard(self.cfg, hotkeys)
        card.closed.connect(self._on_about_closed)
        self.about = card
        card.show()
        card.raise_()
        card.activateWindow()
        log("about opened")

    def _on_about_closed(self) -> None:
        card = self.about
        self.about = None
        # 每次都是新建的：不留引用，才能真正把它的玻璃/投影还给系统
        if card is not None:
            card.deleteLater()

    # -------------------------------------------------------------- 托盘
    def _build_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log("no system tray")
            return
        self.tray = QSystemTrayIcon(_tray_icon(), self.app)
        self.tray.setToolTip("分区桌面")
        menu = QMenu()

        act_toggle = QAction(f"显示 / 隐藏全部区域\t{self.hotkey_label}", menu)
        act_toggle.triggered.connect(self.toggle_all)
        menu.addAction(act_toggle)

        act_search = QAction(f"搜索桌面…\t{self.search_hotkey_label}", menu)
        act_search.triggered.connect(self.open_search)
        menu.addAction(act_search)

        # 勾上 = 顶边那条带子彻底不响应（悬停不弹、热键也不弹）。
        # 打游戏、看视频时鼠标经常甩到屏幕顶上，弹出搜索浮窗很碍事。
        self.act_search_enabled = QAction("禁用搜索区域", menu)
        self.act_search_enabled.setCheckable(True)
        self.act_search_enabled.setChecked(not self.cfg.search_enabled)
        self.act_search_enabled.triggered.connect(self._toggle_search_enabled)
        menu.addAction(self.act_search_enabled)

        self.act_icons = QAction("隐藏真实桌面图标", menu)
        self.act_icons.setCheckable(True)
        self.act_icons.setChecked(self.safety.hidden_by_us)
        self.act_icons.triggered.connect(self._toggle_real_icons)
        menu.addAction(self.act_icons)

        self.act_pause = QAction("暂停悬停感应", menu)
        self.act_pause.setCheckable(True)
        self.act_pause.setChecked(self._paused)
        self.act_pause.triggered.connect(self._toggle_pause)
        menu.addAction(self.act_pause)

        self.act_boot = QAction("开机自动启动", menu)
        self.act_boot.setCheckable(True)
        self.act_boot.setChecked(autostart.is_enabled())
        self.act_boot.triggered.connect(self._toggle_autostart)
        menu.addAction(self.act_boot)

        # 打游戏时最在意内存和帧数：别的程序最大化就自动挂起。
        # 默认开——它只在"全屏程序在前台"时生效，对日常使用零影响。
        self.act_suspend = QAction("最大化时暂停", menu)
        self.act_suspend.setCheckable(True)
        self.act_suspend.setChecked(self.cfg.pause_on_maximized)
        self.act_suspend.triggered.connect(self._toggle_pause_on_maximized)
        menu.addAction(self.act_suspend)

        menu.addSeparator()
        act_edit = QAction("编辑分区…", menu)
        act_edit.triggered.connect(self.open_editor)
        menu.addAction(act_edit)

        act_reload = QAction("重新载入配置", menu)
        act_reload.triggered.connect(self._reload)
        menu.addAction(act_reload)

        act_open = QAction("打开配置文件夹", menu)
        act_open.triggered.connect(lambda: os.startfile(str(CONFIG_PATH.parent)))
        menu.addAction(act_open)

        act_hint = QAction("再看一次引导", menu)
        act_hint.triggered.connect(lambda: self.show_hint(force=True))
        menu.addAction(act_hint)

        # ---- 外观 ----
        menu.addSeparator()
        self.appearance_menu = menu.addMenu("外观")
        self._build_appearance_menu(self.appearance_menu)

        # ---- 动画 ----
        self.animation_menu = menu.addMenu("动画")
        self._build_animation_menu(self.animation_menu)

        menu.addSeparator()
        act_version = QAction(f"关于　{APP_NAME} {APP_VERSION}", menu)
        act_version.triggered.connect(self._show_about)
        menu.addAction(act_version)

        menu.addSeparator()
        act_restore = QAction(f"恢复桌面图标并退出\t{self.restore_hotkey_label}", menu)
        act_restore.triggered.connect(self.emergency_restore)
        menu.addAction(act_restore)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

        if self.hotkey_label.startswith("（"):
            log("WARNING: 没有可用的全展开热键，请只用托盘菜单")

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.toggle_all()

    # -------------------------------------------------------------- 外观
    def _build_appearance_menu(self, menu: QMenu) -> None:
        """托盘里的外观子菜单：三档预设 + 深/浅/自动 + 调节面板。

        预设是离散的、可以一键切的，放托盘；连续旋钮放"第五片玻璃"。
        托盘菜单一打开鼠标就离开分区，所以这里绝不能放滑块。
        """
        self.preset_actions: dict[str, QAction] = {}
        for name in PRESETS:
            act = QAction(name, menu)
            act.triggered.connect(lambda _=False, n=name: self.apply_preset(n))
            menu.addAction(act)
            self.preset_actions[name] = act

        menu.addSeparator()
        self.theme_actions: dict[str, QAction] = {}
        group = QActionGroup(menu)
        group.setExclusive(True)
        for key, label in (("dark", "深色"), ("light", "浅色"), ("auto", "跟随壁纸")):
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(self.cfg.theme == key)
            act.triggered.connect(lambda _=False, k=key: self.set_theme(k))
            group.addAction(act)
            menu.addAction(act)
            self.theme_actions[key] = act
        menu.addSeparator()
        act_panel = QAction("调节外观…", menu)
        act_panel.triggered.connect(self.open_settings)
        menu.addAction(act_panel)

    # -------------------------------------------------------------- 动画
    def _build_animation_menu(self, menu: QMenu) -> None:
        """托盘里的「动画」子菜单：单选，点一下立刻换手感并写盘。

        做成菜单而不是拖滑块：这是"整段手感"的开关，不是连续参数，
        用户只会在"这个弹得难受"的时候切一次，不会天天微调。
        """
        self.animation_actions: dict[str, QAction] = {}
        group = QActionGroup(menu)
        group.setExclusive(True)
        for key in ANIMATIONS:
            act = QAction(motion.ANIM_LABELS.get(key, key), menu)
            act.setCheckable(True)
            act.setChecked(getattr(self.cfg, "animation", "liquid") == key)
            act.triggered.connect(lambda _=False, k=key: self.set_animation(k))
            group.addAction(act)
            menu.addAction(act)
            self.animation_actions[key] = act

    def set_animation(self, key: str) -> None:
        """切一档动画。已经开着的面板不会突然改手感（下次展开才生效）。"""
        if key not in ANIMATIONS:
            return
        if getattr(self.cfg, "animation", "liquid") == key:
            return
        self.cfg.animation = key
        try:
            self.cfg.save()
        except OSError:
            log("save failed: animation")
        for k, act in getattr(self, "animation_actions", {}).items():
            act.setChecked(k == key)
        log(f"animation: {key}")

    def apply_preset(self, name: str) -> None:
        """套用一档预设。只改预设里有的五个旋钮，其余保持用户调过的值。"""
        preset = PRESETS.get(name)
        if not preset:
            return
        data = style_to_config(style_from_config(self.cfg.material))
        data.update(preset)
        self._set_material(data, log_name=f"preset {name}")

    def _set_material(self, data: dict, log_name: str = "material",
                      source: str = "") -> None:
        """材质变了：写盘 + 让所有分区重烘。

        source="settings" 表示这次改动本来就来自调节面板——它自己已经烘过了，
        再回灌一次 sync_from_config 就是把同一档参数烘第二遍（实测多付 127ms）。
        """
        style = style_from_config(data)
        self.cfg.material = style_to_config(style)
        try:
            self.cfg.save()
        except OSError:
            log("save material failed:\n" + traceback.format_exc())
        self._refresh_all_material()
        if self.settings is not None and source != "settings":
            self.settings.sync_from_config(self.cfg, rebuild=False)
        if self.search is not None and self.search.isVisible():
            self.search.sync_from_config(self.cfg)
        log(f"{log_name}: " + ", ".join(f"{k}={v}" for k, v in self.cfg.material.items()))

    def set_theme(self, key: str) -> None:
        if key not in ("dark", "light", "auto"):
            return
        self.cfg.theme = key
        try:
            self.cfg.save()
        except OSError:
            log("save theme failed:\n" + traceback.format_exc())
        from . import theme as theme_mod
        theme_mod.invalidate()
        for k, act in getattr(self, "theme_actions", {}).items():
            act.setChecked(k == key)
        self._refresh_all_material()
        if self.settings is not None:
            self.settings.sync_from_config(self.cfg)
        if self.search is not None and self.search.isVisible():
            self.search.sync_from_config(self.cfg)
        log(f"theme -> {key}")

    def _refresh_all_material(self) -> None:
        """外观改了：所有分区重烘。

        不能一个 for 循环当场烘完——四区合计 240ms，松手那一刻会明显顿一下。
        这里先全部标脏，再按 16ms 一拍的链式定时器逐块补烘，让事件循环喘气
        （用户拖滑块时最怕的就是"一松手卡半秒"）。
        """
        self._refill_queue = []
        for st in self.states:
            st.win.invalidate_material()
            if st.win.isVisible():
                self._refill_queue.append(st.win)
        if self._refill_queue:
            # 连第一块也推到下一拍：松手那一刻正在收尾"调节片自己的重烘"，
            # 在这里同步烘一块会让整个提交多出 60ms 的顿挫。
            QTimer.singleShot(0, self._refill_step)

    def _refill_step(self) -> None:
        queue = getattr(self, "_refill_queue", None)
        if not queue:
            return
        w = queue.pop(0)
        try:
            if w.isVisible():
                w.prepare_material()
                w.update()
        except Exception:
            log("rebuild material failed:\n" + traceback.format_exc())
        if queue:
            QTimer.singleShot(16, self._refill_step)

    def open_search(self, hover: bool = False) -> None:
        """打开（或收起）最上方居中的搜索浮窗。

        热键做成开关而不是"只开"：按了发现开错、或者想换个关键词，
        同一只手会再按一次，这时应该收起来，而不是把面板又抬一遍。

        `hover=True` 是"鼠标扫到屏幕最顶部"那条路径：此时不当作开关用，
        面板已经开着就什么也不做（否则鼠标在触发带里抖一下就会把面板
        收了又开）。真正决定"该不该开"的是 `_tick` 里的悬停计时。
        """
        panel = self.search
        if panel is not None:
            try:
                if panel.isVisible():
                    if hover:
                        return
                    panel.close()
                    return
            except RuntimeError:              # 底层 C++ 对象已销毁
                self.search = None
                panel = None
        if not self.cfg.search_enabled:
            # 托盘里勾了「禁用搜索区域」：热键也不该把它叫出来。
            # 热键是"开关"，所以先看面板在不在上面（在的话照常允许关掉）。
            return
        self._mute_suspend()      # 用户主动按热键要搜索：别让自动挂起把它收走
        if panel is None:
            panel = SearchPanel(self.cfg)
            panel.picked.connect(self._on_search_picked)
            panel.pin_requested.connect(self._on_search_pin)
            panel.closed.connect(self._on_search_closed)
            self.search = panel
        panel.open_at_cursor(hover=hover)
        log("search opened" + (" (hover)" if hover else ""))

    def _on_search_picked(self, path: str) -> None:
        """搜索里回车/点击：和分区里双击是同一件事（包括"打开过就消蓝点"）。"""
        try:
            if os.path.isdir(path):
                os.startfile(path)
            else:
                os.startfile(path)            # noqa: S606 - 用户自己选的文件
            SEEN.mark_opened(path)
        except OSError:
            log(f"search open failed: {path}")

    def _on_search_pin(self, path: str) -> None:
        if self.cfg.add_to_pinned(path):
            try:
                self.cfg.save()
            except OSError:
                log("save pinned failed:\n" + traceback.format_exc())
            for st in self.states:
                if st.win.cfg.source == "pinned":
                    st.win.reload_entries()
                    st.win.prepare_material(force=True)
                    st.win.update()
            log(f"pinned via search: {path}")

    def _on_search_closed(self) -> None:
        panel = self.search
        self.search = None
        if panel is not None:
            panel.deleteLater()
        # 用户自己关的（Esc / 回车打开 / 点到别处）：鼠标可能还压在触发带上，
        # 不封一下的话下一帧又会被悬停叫回来，看起来像"关不掉"。
        self._search_hover.block()
        log("search closed")

    def open_settings(self) -> None:
        """打开"第五片玻璃"调节面板。

        打开期间把四个分区钉住（pinned=True）：否则鼠标一进调节面板，门控
        判定"不在触发带"就把分区收起来了，调参数时看不到效果。
        """
        if self.settings is not None:
            self.settings.show()
            self.settings.raise_()
            self.settings.activateWindow()
            return
        self.pinned = True
        self._mute_suspend()      # 用户主动打开调节面板：别让自动挂起把它收走
        for st in self.states:
            self._show(st)
        panel = SettingsPanel(self.cfg, [st.win for st in self.states])
        panel.material_changed.connect(
            lambda data: self._set_material(data, "settings drag", source="settings"))
        panel.theme_changed.connect(self.set_theme)
        panel.closed.connect(self._on_settings_closed)
        self.settings = panel
        panel.show()
        panel.raise_()
        panel.activateWindow()
        log("settings opened")

    def _on_settings_closed(self) -> None:
        panel = self.settings
        self.settings = None
        # 关掉调节面板后取消钉住：分区回到"悬停才出现"的常态
        self.pinned = False
        for st in self.states:
            self._hide(st)
        # 面板每次都是新建的：不留引用，才能真正把它的玻璃/投影还给系统
        if panel is not None:
            panel.deleteLater()
        log("settings closed")

    # -------------------------------------------------------------- 分区编辑器
    def open_editor(self) -> None:
        """打开 M5 的可视化分区编辑器：壁纸底图上拖框建区。

        打开期间钉住所有分区（`pinned=True`）：编辑器要拿它们当"实时预览"的
        底子，鼠标离开触发带也不能被收起来。编辑器只改内存里的副本，点保存
        才写盘 —— 所以这里不用先把配置备份一份。
        """
        if self.editor is not None:
            self.editor.show()
            self.editor.raise_()
            self.editor.activateWindow()
            return
        from .editor import ZoneEditor

        self.pinned = True
        self._mute_suspend()      # 用户主动打开编辑器：别让自动挂起把它收走
        for st in self.states:
            self._show(st)
        # 松开悬停：编辑器的全屏透明层会挡住鼠标，悬停感应再跑也没意义，
        # 而且它的点击会被分区面板抢走。
        self._paused = True
        panel = ZoneEditor(self.cfg, {st.win.cfg.id: st.win for st in self.states})
        panel.saved.connect(self._on_editor_saved)
        panel.cancelled.connect(self._on_editor_closed)
        self.editor = panel
        panel.show()
        panel.raise_()
        panel.activateWindow()
        log("editor opened")

    def _on_editor_saved(self) -> None:
        self._close_editor()
        self._reload()
        log("editor saved")

    def _on_editor_closed(self) -> None:
        self._close_editor()
        # 取消：把内存里被实时预览改过的几何全部丢掉，重新按磁盘上的配置建回来。
        # 不重载的话，这次拖框会一直留在内存里，直到下次重启才"自己变回去"。
        self._reload()
        log("editor closed")

    def _close_editor(self) -> None:
        panel = self.editor
        self.editor = None
        self.pinned = False
        self._paused = False
        for st in self.states:
            self._hide(st)
        if panel is not None:
            panel.deleteLater()

    def _toggle_real_icons(self, checked: bool) -> None:
        ok = self.safety.set_hidden(checked)
        if not ok:
            self.act_icons.setChecked(self.safety.hidden_by_us)
            QMessageBox.warning(
                None, "分区桌面",
                "没能切换系统桌面图标显示状态。\n\n"
                "常见原因：系统权限策略限制，或资源管理器未响应。\n"
                "可以手动右键桌面 → 查看 → 显示桌面图标。")
        self.act_icons.setChecked(self.safety.hidden_by_us)
        self._update_tray_tip()

    def _toggle_pause(self, checked: bool) -> None:
        """暂停悬停感应：收起所有分区、连搜索浮窗也不再自动弹。

        拖拽/调试别的窗口时很有用——鼠标扫到屏幕边不会突然冒出一片玻璃。
        恢复时把每个分区的悬停计时清掉，否则可能"一解除就立刻弹出"。
        """
        self._paused = bool(checked)
        self._search_hover.reset()
        if self._paused:
            for st in self.states:
                self._hide(st)
                st.inside = False
                st.since = 0.0
                st.left_at = 0.0
            if self.search is not None and self.search.isVisible():
                try:
                    self.search.retract()
                except RuntimeError:
                    self.search = None
        else:
            for st in self.states:
                st.inside = False
                st.since = 0.0
                st.left_at = 0.0
                st.blocked = False
            # 暂停期间不计闲时：解除暂停后重新开始数 5 分钟
            self._last_active = self.clock()
            self._idle_released = False
        log(f"paused -> {self._paused}")

    # ------------------------------------------------------ 最大化挂起（省内存）
    def _mute_suspend(self) -> None:
        """用户主动叫我们出来时，先把自动挂起静音。

        场景：游戏窗口化占着前台、用户从托盘点了「显示 / 隐藏全部区域」或者
        打开编辑器。这时候按"前台占满屏幕"的标准它确实该挂起，但用户的
        意思明显是"我现在要用它"。静音一直保持到那个窗口退下去为止。
        """
        self._suspend_muted = True

    def _check_suspended(self) -> None:
        """哨兵：挂起期间只看一件事——占满屏幕的那个程序还在不在。"""
        if not self._suspended:
            return
        if win32.foreground_covers_screen():
            return
        self._resume()

    def _suspend(self) -> None:
        """别的程序最大化：停掉轮询、把能省的内存全放掉。

        为什么值得单独做一套：空闲时 16ms 的悬停轮询 + 四块玻璃的位图 + 上百个
        图标的原始位图加起来是一百多兆工作集。打游戏时这些一个都用不上，而
        16ms 的定时器还会把 CPU 从 C 状态里拽出来，直接吃帧数。
        挂起之后只剩一个 160ms 的哨兵，内存掉到十几兆。
        """
        if self._suspended:
            return
        self._suspended = True
        for st in self.states:
            self._hide(st)
            st.inside = False
            st.since = 0.0
            st.left_at = 0.0
        if self.search is not None:
            try:
                if self.search.isVisible():
                    self.search.retract()
            except RuntimeError:
                self.search = None
        for st in self.states:
            try:
                st.win.release_images()
            except Exception:
                log("release images failed:\n" + traceback.format_exc())
        try:
            release_shared_caches()
        except Exception:
            log("release caches failed:\n" + traceback.format_exc())
        # 光把 QImage 引用放掉不够：Qt 的内存还在分配器的空闲链表里，
        # 任务管理器上的数字几乎不动。这一枪把工作集还给系统。
        try:
            win32.trim_working_set()
        except Exception:
            pass
        self._search_hover.reset()
        self._poll.stop()
        self._watcher.stop()
        self._refresh_timer.stop()
        self._sentinel.start()
        log("suspended: foreground maximized")

    def _resume(self) -> None:
        """那个程序退下去了：把定时器接回来，材质留给下一次悬停按需重烘。"""
        if not self._suspended:
            return
        self._suspended = False
        self._sentinel.stop()
        self._fg_checked = 0.0
        # 挂起期间不计闲时：回来之后重新开始数 5 分钟
        self._last_active = self.clock()
        self._idle_released = False
        for st in self.states:
            st.inside = False
            st.since = 0.0
            st.left_at = 0.0
            st.blocked = False
            # 玻璃已经在 release_images() 里扔了，这里只是保证尺寸变了也不会
            # 拿着一张旧键去复用。
            st.win.invalidate_material()
        self._poll.start()
        self._watcher.start()
        self._refresh_timer.start()
        log("resumed from suspend")

    def _toggle_pause_on_maximized(self, checked: bool) -> None:
        self.cfg.pause_on_maximized = bool(checked)
        try:
            self.cfg.save()
        except OSError:
            log("save pause_on_maximized failed:\n" + traceback.format_exc())
        if not checked and self._suspended:
            self._resume()
        log(f"pause_on_maximized -> {checked}")

    def _toggle_search_enabled(self, checked: bool) -> None:
        """托盘「禁用搜索区域」：勾上 = 顶边那条带子彻底不响应。

        checked 是"禁用"，配置里存的是正向的 `search_enabled`，
        这样默认值（True）不需要额外解释。
        """
        self.cfg.search_enabled = not bool(checked)
        try:
            self.cfg.save()
        except OSError:
            log("save search_enabled failed:\n" + traceback.format_exc())
        self._search_hover.reset()
        if checked and self.search is not None:
            try:
                if self.search.isVisible():
                    self.search.retract()
            except RuntimeError:
                self.search = None
        log(f"search_enabled -> {self.cfg.search_enabled}")

    def _toggle_autostart(self, checked: bool) -> None:
        ok = autostart.set_enabled(checked)
        if not ok:
            self.act_boot.setChecked(autostart.is_enabled())
            QMessageBox.warning(
                None, "分区桌面",
                "没能修改开机自启设置。\n\n"
                "可以手动把程序快捷方式放进 shell:startup 文件夹。")
            return
        self.cfg.start_with_windows = autostart.is_enabled()
        try:
            self.cfg.save()
        except OSError:
            log("save start_with_windows failed")
        log(f"autostart -> {checked}")

    def _update_tray_tip(self) -> None:
        if not self.tray:
            return
        # 版本号放最前面：对方说"有问题"时，让他把鼠标停在托盘图标上读一下就知道了。
        tip = f"分区桌面 {APP_VERSION}"
        if self.safety.hidden_by_us:
            tip += "　真实图标已隐藏"
        else:
            # 不是我们隐藏的、但系统当前就是隐藏状态：多半是上次被强杀留下的。
            # 不擅自改动，只在提示里说清楚，省得用户以为桌面图标"丢了"。
            try:
                if win32.desktop_icons_hidden():
                    tip += "　系统图标当前是隐藏的（不是本程序隐藏；要显示请双击「恢复桌面图标.bat」）"
            except Exception:
                pass
        self.tray.setToolTip(tip)

    def _reload(self) -> None:
        for st in self.states:
            st.win.close()
            st.win.deleteLater()
        self.states = []
        self.cfg = Config.load()
        # 停留/离开的阈值可能被用户改过，悬停计时器跟着换（它是在 __init__ 里
        # 按当时的配置造的，不更新的话重载后还是按老阈值走）。
        self._search_hover.dwell_s = self.cfg.dwell_ms / 1000.0
        self._search_hover.grace_s = self.cfg.grace_ms / 1000.0
        self._search_hover.reset()
        # 搜索浮窗手里还拿着旧 cfg（外观/置顶路径都从它读），重载后要么
        # 换掉要么关掉；换掉更顺手——用户改完配置按重载，搜索还能接着用。
        if self.search is not None:
            try:
                self.search.sync_from_config(self.cfg)
            except Exception:
                self.search = None
        for z in self.cfg.zones:
            if not z.enabled:
                continue
            w = ZoneWindow(z, self.cfg)
            self._wire(w)
            self.states.append(ZoneState(w))
        # 这两项在 config.json 里也能手改，托盘勾选要跟着走，
        # 否则菜单上勾着的和实际行为对不上，用户会以为开关坏了。
        if getattr(self, "act_search_enabled", None) is not None:
            self.act_search_enabled.setChecked(not self.cfg.search_enabled)
        if getattr(self, "act_suspend", None) is not None:
            self.act_suspend.setChecked(self.cfg.pause_on_maximized)
        if self._suspended and not self.cfg.pause_on_maximized:
            self._resume()
        log("config reloaded")

    def _wire(self, w) -> None:
        """把所有分区的信号接到主程序。新建/重载配置都要走这里，避免漏连。"""
        w.request_show_all.connect(self.show_all)
        w.request_settings.connect(lambda: os.startfile(str(CONFIG_PATH)))
        w.request_quit.connect(self.emergency_restore)
        w.request_pin.connect(self._pin_path)
        w.request_unpin.connect(self._unpin_path)
        w.request_reorder.connect(lambda paths, w=w: self._reorder(w, paths))
        w.request_sort.connect(lambda key, w=w: self._set_sort(w, key))
        w.request_drop.connect(self._cross_drop)
        w.request_hide.connect(lambda w=w: self._hide_by_keyboard(w))
        w.request_files.connect(lambda paths, w=w: self._files_dropped(w, paths))

    def _hide_by_keyboard(self, win) -> None:
        """Esc：把这区收起来（键盘走这条路，_hide 才能照常维护 st.visible）。"""
        for st in self.states:
            if st.win is win:
                self._hide(st)
                st.inside = False
                st.since = 0.0
                st.left_at = 0.0
                # 光标多半还压在感应带/面板里。不锁住的话 110ms 停留一到就原地复活。
                st.blocked = True
                return

    def _files_dropped(self, win, paths: list[str]) -> None:
        """从资源管理器拖文件进来。

        原则跟别处一致：**不移动、不覆盖**任何用户文件。
        - 拖到置顶区：只把路径记进置顶列表，文件原地不动。
        - 拖到文件夹区：复制一份进那个文件夹（同名已存在就跳过）。
        - 拖到其它区：复制到桌面（它们本来就是从桌面读的），
          类型不匹配当前区（比如把 .txt 拖进"应用"）就跳过并记日志。
        """
        if not paths:
            return
        zc = win.cfg
        if zc.source == "pinned":
            added = 0
            for p in paths:
                try:
                    if self.cfg.add_to_pinned(p):
                        added += 1
                except Exception:
                    log("pin on drop failed: " + traceback.format_exc())
            if added:
                try:
                    self.cfg.save()
                except OSError:
                    log("save pinned list failed: " + traceback.format_exc())
                if not any(s.win.cfg.source == "pinned" for s in self.states):
                    self._reload()
                else:
                    self._refresh_pinned()
            log(f"drop->pinned {added}/{len(paths)}")
            return

        if zc.source == "folder" and zc.folder:
            target_dir = Path(zc.folder)
        else:
            target_dir = desktop_dir()
        if not target_dir.is_dir():
            log(f"drop ignored (no such folder): {target_dir}")
            return

        copied = 0
        for p in paths:
            src = Path(p)
            try:
                if not src.exists():
                    continue
                is_dir = src.is_dir()
            except OSError:
                continue
            if zc.source != "folder" and zc.kind in ("apps", "docs", "folders"):
                if classify(p, is_dir) != zc.kind:
                    log(f"drop skipped (not {zc.kind}): {p}")
                    continue
            dst = target_dir / src.name
            if dst.exists():
                log(f"drop skipped (exists): {dst}")
                continue
            try:
                if is_dir:
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
                copied += 1
            except OSError:
                log("copy on drop failed: " + traceback.format_exc())
        if copied:
            self._rescan()
            win.reload_entries()
            win._compute_geometry()
            win.invalidate_material()
            if win.isVisible():
                win.prepare_material()
            win.update()
        log(f"drop->{zc.id} {copied}/{len(paths)} -> {target_dir}")

    def _cross_drop(self, path: str, pt: QPoint) -> None:
        """把一条拖到面板外松手 —— 落在哪个分区上，就把它加进/移出置顶。

        只做"置顶 ↔ 其它区"这一件事：拖到置顶区 = 加入置顶，从置顶区拖到别处 =
        从置顶移除。别的区之间拖不做任何事 —— 工程的原则是**只记录，不搬文件**，
        而"应用区拖到资料区"在用户眼里等于"把文件挪个地方"，真做就是替人动桌面。
        """
        target = next((st.win for st in self.states
                       if st.win.panel_global_rect().contains(pt)), None)
        if target is None or target is self.sender():
            return
        from_pinned = False
        for st in self.states:
            if st.win.cfg.source == "pinned" and any(e.path == path for e in st.win.entries):
                from_pinned = True
                break
        if target.cfg.source == "pinned":
            if not from_pinned:
                self._pin_path(path)
        elif from_pinned:
            self._unpin_path(path)

    def _set_sort(self, win, key: str) -> None:
        """换排序方式：只改显示顺序，不搬文件。

        切到"按时间"时把手工顺序清掉 —— 两种排序是互斥的，
        留着 order 会让 mtime 排序看起来没生效（order 优先级更高）。
        """
        zc = win.cfg
        if key not in ("name", "mtime", "manual"):
            return
        # 已经是这个排序、而且没有残留的手工顺序 → 真的没事可做。
        # 但 sort 相同、order 非空时不能直接返回：order 的优先级高于 sort，
        # 用户点"按名称"就是想让名字顺序生效，而眼前还是拖拽顺序 ——
        # 这正是他抱怨"点了没反应"的场景（拖过一次之后必然出现）。
        if key == zc.sort and (key == "manual" or not zc.order):
            return
        zc.sort = key
        if key != "manual":
            zc.order = []
        try:
            self.cfg.save()
        except OSError:
            log("save sort failed:\n" + traceback.format_exc())
        win.reload_entries()
        win.invalidate_material()
        if win.isVisible():
            win.prepare_material()
        win.update()
        log(f"sort {zc.id}: {key}")

    def _reorder(self, win, paths: list[str]) -> None:
        """区内拖动排序：只改显示顺序，不搬文件。

        - 置顶区：顺序就是 cfg.paths 本身，重排后立即刷新该区。
        - 其它区：写 cfg.order 作为"手工顺序"，之后新文件仍按原规则排在后面。
        """
        zc = win.cfg
        if zc.source == "pinned":
            zc.paths = list(paths)
            # 置顶区的顺序就是 paths 本身，但显示还要再过一道 sort：
            # 如果此时是"按名称"，拖完一刷新又会被名字排回去 —— 看起来像没拖动。
            # 用户亲手拖过，意思就是"我要这个顺序"，所以顺手切回 manual。
            zc.sort = "manual"
        else:
            zc.order = list(paths)
        try:
            self.cfg.save()
        except OSError:
            log("save order failed:\n" + traceback.format_exc())
        win.reload_entries()
        win.invalidate_material()
        if win.isVisible():
            win.prepare_material()
        win.update()
        log(f"reorder {zc.id}: " + ", ".join(os.path.basename(p) for p in paths[:4])
            + (" ..." if len(paths) > 4 else ""))

    def _pin_path(self, path: str) -> None:
        """加入置顶专区：只记路径，不复制、不移动文件。"""
        if not self.cfg.add_to_pinned(path):
            log(f"pin skipped (already pinned): {path}")
            return
        try:
            self.cfg.save()
        except OSError:
            log("save pinned list failed:\n" + traceback.format_exc())
        if not any(s.win.cfg.source == "pinned" for s in self.states):
            # 配置里原本没有置顶区（例如用户删掉了）：重建一次窗口树。
            self._reload()
        self._refresh_pinned()
        log(f"pinned: {path}")

    def _unpin_path(self, path: str) -> None:
        if not self.cfg.remove_from_pinned(path):
            return
        try:
            self.cfg.save()
        except OSError:
            log("save pinned list failed:\n" + traceback.format_exc())
        self._refresh_pinned()
        log(f"unpinned: {path}")

    def _refresh_pinned(self) -> None:
        """置顶列表变了：只刷新那个分区，不动其它窗口（否则会闪一下）。"""
        for st in self.states:
            if st.win.cfg.source == "pinned":
                st.win.reload_entries()
                st.win._compute_geometry()
                st.win.invalidate_material()
                if st.win.isVisible():
                    st.win.prepare_material()
                    st.win.update()

    def _refresh_material(self) -> None:
        for st in self.states:
            if st.visible:
                st.win.invalidate_material()
                st.win.prepare_material()
                st.win.update()

    def _start_warmup(self) -> None:
        """空闲时提前烘焙材质与图标，让第一次悬停不卡。

        贴边悬停本身就比点击慢，如果第一次还带 70ms 烘焙 + 100ms 取图标，
        手感会碎掉。这里用 0ms 单次定时器把预热排到事件循环启动之后。
        """
        QTimer.singleShot(0, self._warmup_step)

    def _warmup_step(self) -> None:
        if not hasattr(self, "_warm_queue"):
            self._warm_queue = [st for st in self.states if st.win.entries]
        if not self._warm_queue:
            log("warmup done")
            self._warmup_trim()
            return
        st = self._warm_queue.pop(0)
        try:
            st.win.reload_entries()
            st.win._compute_geometry()
            st.win.prepare_material()
            st.win.prefetch_icons()
        except Exception:
            log("warmup failed:\n" + traceback.format_exc())
        QTimer.singleShot(120, self._warmup_step)

    def _warmup_trim(self) -> None:
        """预热一做完，把工作集还给系统一次（EmptyWorkingSet）。

        预热把四块玻璃和图标位图都烘进内存（实测 ~146MB），可用户可能好一阵
        都不悬停 —— 这段时间它们只是白占着。剪一次能把工作集压到个位数 MB
        （实测 145.9 → 4.4MB）；代价是第一次悬停要重新缺页（~120ms，之后回到
        ~18ms，已实测接受）。只剪一次：此后用户正在用，不能再把玻璃剪走。
        """
        if self._warm_trimmed:
            return
        self._warm_trimmed = True
        if self._suspended:
            return
        try:
            ok = win32.trim_working_set()
        except Exception:
            log("warmup trim failed:\n" + traceback.format_exc())
            return
        log(f"warmup trim -> {ok}")

    def _watch_screens(self) -> None:
        """监听显示器插拔/分辨率/缩放变化，重算几何与材质。

        没有这一步，副屏拔掉后分区还停在"已经不存在的坐标"上：看不见、
        鼠标也扫不到，用户只能去改配置。`logicalDotsPerInchChanged` 单独
        接一次是因为跨屏拖窗时 Qt 会改窗口的 dpr，玻璃图是按 dpr 烘的。
        """
        app = QGuiApplication.instance()
        if app is None:
            return
        self._screen_debounce = QTimer(self)
        self._screen_debounce.setSingleShot(True)
        self._screen_debounce.setInterval(250)      # 一次插拔会连着来好几个信号
        self._screen_debounce.timeout.connect(self._on_screens_changed)
        for sig in (app.screenAdded, app.screenRemoved):
            sig.connect(self._schedule_screen_relayout)
        for sc in app.screens():
            self._hook_screen(sc)
        app.screenAdded.connect(self._hook_screen)

    def _hook_screen(self, screen) -> None:
        """新插上的屏也要挂上几何/DPI 变化的监听。"""
        if screen is None:
            return
        for name in ("geometryChanged", "logicalDotsPerInchChanged",
                     "availableGeometryChanged"):
            sig = getattr(screen, name, None)
            if sig is None:
                continue
            try:
                sig.connect(self._schedule_screen_relayout)
            except (RuntimeError, TypeError):
                pass

    def _schedule_screen_relayout(self, *_args) -> None:
        timer = getattr(self, "_screen_debounce", None)
        if timer is not None and not timer.isActive():
            timer.start()

    def _on_screens_changed(self) -> None:
        """真正重排：几何、材质、搜索浮窗的位置一起更新。"""
        log("screens changed -> relayout")
        for st in self.states:
            try:
                st.win.invalidate_material()
                st.win._compute_geometry()
                if st.visible:
                    st.win.prepare_material()
                st.win.update()
            except Exception:
                log("relayout failed:\n" + traceback.format_exc())
        panel = self.search
        if panel is not None:
            try:
                if panel.isVisible():
                    panel.retract()
            except Exception:
                self.search = None

    def _rescan(self) -> None:
        # 先把还显示成"未知文件"白页的图标重问一遍 Shell。启动那几毫秒里
        # Shell 可能还没准备好，白页被画到屏幕上；这里每 2.5s 给它们一次机会，
        # 换到了就重绘那一格（不用重启，也不用手动刷新）。
        fixed = ICONS.refresh_placeholders()
        if fixed:
            for st in self.states:
                if any(e.path in fixed for e in st.win.entries):
                    st.win.update()
            log(f"icons refreshed: {len(fixed)}")
        for st in self.states:
            pinned = st.win.cfg.source == "pinned"
            if not (st.visible or pinned):
                continue
            before = [(e.path, e.name, e.exists) for e in st.win.entries]
            st.win.reload_entries()
            after = [(e.path, e.name, e.exists) for e in st.win.entries]
            # 内容没变就不要重烘材质：置顶区每 2.5s 都会走到这里，
            # 无脑 invalidate 会让每次悬停都多付一次 20ms 的烘焙。
            # 可见时也算：条目/名字/存在性全一样，几何与玻璃参数都没变，
            # 重烘纯属白烧（实测四区可见时空转 1.6 次重烘/秒 ≈ 12% CPU）。
            if before == after:
                continue
            st.win.invalidate_material()
            st.win._compute_geometry()
            if st.visible:
                st.win.prepare_material()
            st.win.update()

    # -------------------------------------------------------------- 主循环
    def _cursor(self) -> QPoint:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return QPoint(pt.x, pt.y)

    def _tick(self) -> None:
        if self._suspended:
            return
        now = self.clock()
        if self._paused:
            # 暂停悬停感应时还在轮询：闲时回收照样计时（编辑器开着时 pinned
            # 会挡住回收，见 _tick_idle 的 busy 判定）。
            self._tick_idle(now)
            return
        # 别的程序占满屏幕（游戏、全屏视频）：挂起省内存，这一拍就不再算悬停。
        # 判断放在这里而不是单开一个定时器——反正 16ms 本来就要跑一趟；
        # 但不能每拍都问：查窗口矩形要碰 Win32 + 屏幕列表，250ms 一次足够，
        # 用户从游戏切回来最多多等四分之一秒，察觉不到。
        if now - self._fg_checked >= 0.25:
            self._fg_checked = now
            covering = win32.foreground_covers_screen()
            if not covering:
                # 那个最大化窗口已经退下去了，静音作废，之后照常自动挂起。
                self._suspend_muted = False
            elif self.cfg.pause_on_maximized and not self._suspend_muted:
                self._suspend()
                return
        cur = self._cursor()
        own = self._own_hwnd_set()
        # 门控：desktop 模式下只有鼠标下面是桌面才展开；always 模式绕过
        desktop_here = (self.cfg.gate_mode == "always"
                        or Gate.is_desktop_at(cur.x(), cur.y(), own))

        for st in self.states:
            panel = st.win.panel_global_rect()
            # 正在拖着图标：光标可能已经跑出面板（Qt 的隐式鼠标抓取还在，
            # 事件仍然送到这个窗口），这时候不能把窗口判成"鼠标不在上面"，
            # 否则下面会切 WS_EX_TRANSPARENT、或者在 grace 到点后把窗口收起，
            # 拖拽当场断流，卡片就卡在半空了。
            dragging = bool(getattr(st.win, "_drag_active", False))
            # 右键菜单开着：光标多半已经移到菜单上（面板外、也不在感应带里），
            # 这时候必须把这一区当成"仍在用"，否则 grace 到点就收掉，
            # 菜单跟着消失，用户压根点不到菜单项。
            menu_open = bool(getattr(st.win, "_menu_open", False))
            # 只有"真正在展示"的面板才算可交互区域。淡出中的窗口虽然
            # isVisible() 仍为真，但必须当作不存在，否则它会绕过门控自我复活。
            over_panel = st.win.isVisible() and (panel.contains(cur) or dragging or menu_open)
            over_trigger = st.win.in_trigger(cur)

            # 门控：面板可见时，若鼠标压在窗口上（而不是桌面）就收起
            if st.visible and not self.pinned:
                if not over_panel and not desktop_here:
                    self._hide(st)
                    st.inside = False
                    continue

            if over_trigger and not self.pinned:
                # 刚用 Esc 收起，而光标还压在感应带里：先别急着弹回来。
                # 用户按 Esc 之后就站在那儿不动，110ms 后原样复活等于按了个寂寞；
                # 必须等他真的离开一次（下面的 else 分支）才解锁。
                if st.blocked:
                    continue
                if not desktop_here and not over_panel:
                    if st.visible:
                        self._hide(st)
                    st.inside = False
                    st.since = 0.0
                    continue
                if not st.inside:
                    st.inside = True
                    st.since = now
                    # 引导层必须先撤掉：它是置顶的透明窗，会被截进玻璃底图里。
                    if getattr(self, "hint", None) is not None:
                        self.hint.dismiss(instant=True)
                    # 在 110ms 的停留窗口里把材质烘好，动画一启动就是满帧。
                    # 窗口此时还没显示，截到的是干净的桌面背景。
                    try:
                        st.win.ensure_material(fresh_ms=1200)
                    except Exception:
                        log("prepare on hover failed:\n" + traceback.format_exc())
                st.left_at = 0.0
                if not st.visible and now - st.since >= self.cfg.dwell_ms / 1000.0:
                    self._show(st)
            else:
                if st.inside:
                    st.inside = False
                    st.left_at = now
                st.blocked = False          # 离开感应区一次，Esc 的锁就解开
                if st.visible and not self.pinned:
                    if menu_open:
                        # 光标在右键菜单上：算"人还在这儿"，别开始计离开时间
                        st.left_at = 0.0
                    elif st.left_at == 0.0:
                        st.left_at = now
                    elif (now - st.left_at) * 1000.0 >= self.cfg.grace_ms:
                        self._hide(st)

            # 点击穿透：不在面板上就让鼠标事件落到桌面。
            # 拖拽期间必须保持可点击（否则窗口变透明、Qt 收不到后续事件，
            # 松手事件永远不会来，卡片会一直挂在光标上）。
            if st.visible:
                clickable = dragging or (over_panel and st.win.settled())
                st.win.set_click_through(not clickable)
                if not menu_open:
                    # 菜单开着时不要按光标位置改悬停：光标在菜单上，cell_at
                    # 一定是 -1，会把刚右键的那一格连名字一起熄掉，看着像"选没了"。
                    st.win.set_hover_mouse(
                        st.win.cell_at(cur) if (clickable and not dragging) else -1)

        # 多区互斥：同一时刻只留一个（除非 pin）。
        # 正在拖图标的那个区不能被收掉：拖到隔壁区的触发带上时，
        # 互斥逻辑会挑"更早进入"的那个留下，被收掉的可能正是拖着的那个。
        if not self.pinned:
            vis = [s for s in self.states if s.visible]
            if len(vis) > 1:
                keep = min(vis, key=lambda s: abs(s.since - now))
                for s in vis:
                    if s is keep or getattr(s.win, "_drag_active", False):
                        continue
                    if getattr(s.win, "_menu_open", False):
                        continue        # 菜单开着，收掉它等于把菜单一起关掉
                    self._hide(s)

        self._tick_search_hover(now, cur, own)
        self._tick_idle(now)

    def _tick_idle(self, now: float) -> None:
        """闲时回收：5 分钟没有任何悬停 / 面板开着，就把大图全放下再剪工作集。

        预热后的 `_warmup_trim()` 只剪了工作集，玻璃、投影、底片这些 QImage
        还挂在对象上（实测逛过四区后工作集 ~64MB 且闲着不还）。这里在真正
        没人用的时候对每个区 `release_images()`，再 `trim_working_set()` 一次
        （实测可回到个位数 MB）。下一次悬停按需求重新烘（在 110ms 停留窗口
        里补），用户感觉不到。只做一次：之后等下一次「有人在用」才重新武装。
        """
        busy = self.pinned or any(st.visible or st.inside for st in self.states)
        if not busy:
            for name in ("search", "settings", "about", "editor"):
                panel = getattr(self, name, None)
                if panel is None:
                    continue
                try:
                    if panel.isVisible():
                        busy = True
                        break
                except RuntimeError:
                    setattr(self, name, None)
        if busy:
            self._last_active = now
            self._idle_released = False
            return
        if self._idle_released:
            return
        if now - self._last_active < IDLE_RELEASE_S:
            return
        self._idle_released = True
        for st in self.states:
            try:
                st.win.release_images()
            except Exception:
                log("idle release failed:\n" + traceback.format_exc())
        try:
            win32.trim_working_set()
        except Exception:
            pass
        log(f"idle reclaim after {now - self._last_active:.0f}s")

    def _tick_search_hover(self, now: float, cur: QPoint, own: set[int]) -> None:
        """贴顶悬停：鼠标扫到屏幕最上沿正中，把搜索浮窗叫出来／收回去。

        唯一的门禁是"光标底下真的是桌面"（`desktop_here`）：最大化窗口 /
        全屏游戏会把顶边整条盖住，那时 `WindowFromPoint` 返回的是那个窗口，
        不会误弹；反过来，窗口化程序停在下半屏、顶边露着桌面时，用户把鼠标
        甩上去本来就该能看到东西。

        早先这里还要求"前台窗口必须是 Progman/WorkerW"，实测是错的代理指标：
        前台是窗口化的浏览器、鼠标停在裸露桌面上时它会把用户挡在门外，
        用户看到的是桌面却怎么扫都不弹。

        悬停唤出的面板不再"钉住"：打过字、点过里面也一样，光标一离开面板
        （and 触发带）就按 grace 收回。唯一例外是右键菜单正开着 —— 光标
        必须移到菜单上才能选，那会儿不能算"人走了"。
        """
        if self.pinned:
            # 调节外观时四个分区是钉住的，这时候再让搜索浮出来会盖住面板。
            self._search_hover.reset()
            return
        if not self.cfg.search_enabled:
            # 托盘里勾了「禁用搜索区域」：顶边那条带子不再响应。
            # 面板要是正好开着（刚勾上），顺手收掉，别留一片玻璃挂在屏幕上。
            self._search_hover.reset()
            panel = self.search
            if panel is not None:
                try:
                    if panel.isVisible():
                        panel.retract()
                except RuntimeError:
                    self.search = None
            return
        panel = self.search
        visible = False
        over_panel = False
        if panel is not None:
            try:
                visible = panel.isVisible()
                if visible:
                    over_panel = panel.hover_rect().contains(cur)
            except RuntimeError:
                self.search = None
                panel = None
                visible = False
        # 鼠标压在面板上也算法"还在用"：从屏幕顶部移到面板上有 50 多像素的
        # 落差，只认触发带的话，手一往下走就判成离开，面板会在半路上缩回去。
        # 右键菜单开着也一样：光标得移到菜单上去选，菜单常常在面板外。
        desktop_here = Gate.is_desktop_at(cur.x(), cur.y(), own)
        menu_open = bool(getattr(panel, "_menu_open", False)) if panel is not None else False
        inside = over_panel or menu_open or (trigger_at(cur) and desktop_here)

        # 同一时刻只让一片玻璃在场：分区已经出来（或鼠标正压在它那条带上）时，
        # 搜索让位并清零计时。否则从右上角置顶区一路扫到屏幕正中，会在半路
        # 又弹出一片搜索玻璃，把刚要看的图标盖住。
        zone_busy = any(getattr(st, "visible", False) or getattr(st, "inside", False)
                        for st in self.states)
        if zone_busy and not over_panel and not menu_open:
            if visible and panel is not None and getattr(panel, "_hover_opened", False):
                try:
                    panel.retract()
                except Exception:
                    self.search = None
            self._search_hover.reset()
            return

        act = self._search_hover.step(now, inside)
        if act == "open":
            if not visible:
                self.open_search(hover=True)
            return
        # 只有"悬停叫出来的"面板才由悬停收回；热键叫出来的不许被鼠标挪开带走。
        # 悬停唤出的一律照收 —— 不管用户有没有打过字、点过里面（那个"钉住"
        # 的老逻辑已删：用户说「点击区域内之后 移走光标后就不会自动收回了」）。
        if act == "close" and visible and panel is not None:
            if getattr(panel, "_hover_opened", False):
                try:
                    panel.retract()
                except Exception:
                    self.search = None


    def _own_hwnd_set(self) -> set[int]:
        own = set()
        for st in self.states:
            try:
                own.add(int(st.win.winId()))
            except Exception:
                pass
        hint = getattr(self, "hint", None)
        if hint is not None and hint.isVisible():
            try:
                own.add(int(hint.winId()))
            except Exception:
                pass
        panel = self.settings
        if panel is not None and panel.isVisible():
            try:
                own.add(int(panel.winId()))
            except Exception:
                pass
        panel = self.search
        if panel is not None and panel.isVisible():
            try:
                own.add(int(panel.winId()))
            except Exception:
                pass
        return own

    def _show(self, st: ZoneState) -> None:
        if st.visible:
            return
        st.win.reload_entries()
        st.win._compute_geometry()
        st.win.show_zone()
        st.visible = True
        if getattr(self, "hint", None) is not None:
            self.hint.dismiss(instant=True)   # 用户已经摸到这里了，别再挡着（也别被拍进玻璃里）
        self._claim_keys_if_desktop(st)
        log(f"show {st.win.cfg.id}")

    def _claim_keys_if_desktop(self, st: ZoneState) -> None:
        """前台本来就是桌面时，顺手把键盘接过来。

        不这么做的话，"悬停弹出 → 直接按方向键"是空的：前台还停在 Progman 上，
        按键根本到不了分区窗口里，用户得先在面板空白处点一下才行，很别扭。
        只在**前台是桌面**时才接手——桌面上没有人正在打字，接过来不打扰谁；
        前台是浏览器/编辑器时一声不响（`WA_ShowWithoutActivating` 保证不抢焦点），
        真要键盘操作，鼠标点一下面板即可。
        """
        # 必须等这一轮事件走完再激活：刚 show() 的窗口还没真正映射到屏幕上，
        # 此刻 activateWindow() 是空操作（实测前台纹丝不动）。
        def _fire() -> None:
            try:
                self._claim_keys_now(st)
            except RuntimeError:
                pass                    # 这 0ms 里程序已经退出了，窗口对象没了

        QTimer.singleShot(0, _fire)

    def _claim_keys_now(self, st: ZoneState) -> None:
        if not st.visible:
            return                      # 这 0ms 里已经被收掉了，别再把键盘抢过去
        # 钉住状态（托盘「显示所有分区」/ 设置面板）不是"悬停弹出"，
        # 这时候抢键盘会把焦点从设置面板手里夺走，直接不接。
        if self.pinned:
            return
        # 拖拽途中绝对不能再切前台：鼠标正被源分区抓着，激活别的窗口会把
        # 隐式鼠标抓取打断，卡片当场卡在半空。
        if any(getattr(s.win, "_drag_active", False) for s in self.states):
            return
        try:
            fg = int(user32.GetForegroundWindow())
        except Exception:
            return
        if not fg:
            return
        if Gate.root_class(fg) not in ("Progman", "WorkerW"):
            return
        try:
            st.win.activateWindow()
            st.win.setFocus(Qt.OtherFocusReason)
        except Exception:
            log("claim keys failed:\n" + traceback.format_exc())

    def _hide(self, st: ZoneState) -> None:
        if not st.visible:
            return
        st.win.hide_zone()
        st.visible = False
        log(f"hide {st.win.cfg.id}")

    # -------------------------------------------------------------- 退出
    def shutdown(self) -> None:
        self._poll.stop()
        try:
            self._sentinel.stop()
        except Exception:
            pass
        if getattr(self, "hint", None) is not None:
            try:
                self.hint._timer.stop()
                self.hint.hide()
            except Exception:
                pass
        for name in ("search", "settings", "about"):
            panel = getattr(self, name, None)
            if panel is not None:
                try:
                    # 退出程序时不播"收回屏幕外"的退场：那要等 0.3 秒才真关，
                    # 而这里下一行就要恢复桌面图标了。
                    panel._no_exit_anim = True
                    panel.close()
                except Exception:
                    pass
        self.safety.restore()
        for hid in list(self._hotkeys):
            user32.UnregisterHotKey(None, hid)
        log("shutdown clean")


# ------------------------------------------------------------------ 托盘图标
def _tray_icon() -> QIcon:
    """托盘图标：和关于页、任务栏同一张（assets 下的程序图标）。"""
    for path in (config_mod.APP_ICON_ICO, config_mod.APP_ICON_PNG):
        icon = QIcon(str(path))
        if not icon.isNull():
            return icon
    return QIcon()
