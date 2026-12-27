"""Windows 桌面读取与图标显隐。

只使用只读 Shell API 与注册表，不修改、不移动任何桌面文件。
图标显隐使用与桌面右键菜单"显示桌面图标"相同的实现路径。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import POINTER, byref, c_int, c_void_p, wintypes
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QImage, QPixmap

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)

# 显式声明签名。不声明时 ctypes 会把所有整数按 32 位 c_int 传递，
# 64 位进程里 HWND 一旦超过 2^32 就会被截断成无效句柄（表现为"偶发找不到窗口"）。
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                       POINTER(ctypes.c_size_t)]
user32.SendMessageTimeoutW.restype = wintypes.LPARAM
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetWindowLongW.argtypes = [wintypes.HWND, c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = [wintypes.HWND, c_int, wintypes.LONG]
user32.SetWindowLongW.restype = wintypes.LONG
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = wintypes.LPARAM
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, c_int]
user32.GetClassNameW.restype = c_int
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
# 拖拽心跳：鼠标在窗口外松开、Alt+Tab、锁屏时，Qt 可能永远收不到
# MouseButtonRelease，拖拽状态就会永远停在"正拖着"。定时问一句左键还在不在。
user32.GetAsyncKeyState.argtypes = [c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
# 最大化/全屏检测：用来判断"别的程序占满了屏幕"，此时把分区挂起省内存。
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.IsZoomed.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

# ---------------------------------------------------------------- Shell 常量
CSIDL_DESKTOP = 0
CSIDL_DESKTOPDIRECTORY = 0x0010
CSIDL_COMMON_DESKTOPDIRECTORY = 0x0019

SHCONTF_FOLDERS = 0x20
SHCONTF_NONFOLDERS = 0x40
SHCONTF_INCLUDEHIDDEN = 0x80

SIGDN_NORMALDISPLAY = 0
SIGDN_DESKTOPABSOLUTEPARSING = 0x80028000
SIGDN_FILESYSPATH = 0x80058000

SHGFI_ICON = 0x100
SHGFI_LARGEICON = 0x0

WM_COMMAND = 0x0111
CMD_TOGGLE_DESKTOP_ICONS = 0x7402

HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class IShellItemImageFactory(ctypes.Structure):
    pass


IShellItemImageFactory._fields_ = [("lpVtbl", POINTER(c_void_p))]


@dataclass
class DesktopItem:
    name: str
    path: str          # 文件系统路径
    is_dir: bool
    origin: str        # "user" | "public"


# ---------------------------------------------------------------- 枚举桌面
def _desktop_dirs() -> list[tuple[str, str]]:
    buf = ctypes.create_unicode_buffer(260)
    dirs: list[tuple[str, str]] = []
    for csidl, origin in ((CSIDL_DESKTOPDIRECTORY, "user"), (CSIDL_COMMON_DESKTOPDIRECTORY, "public")):
        if shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
            dirs.append((buf.value, origin))
    return dirs


def list_desktop_items() -> list[DesktopItem]:
    """枚举真实桌面上的可执行项（用户桌面 + 公共桌面，同名去重）。

    隐藏文件与 desktop.ini 会被跳过，模拟资源管理器默认视图。
    """
    items: list[DesktopItem] = []
    seen: set[str] = set()
    for directory, origin in _desktop_dirs():
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name.lower())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if name.lower().startswith("desktop.ini") or name.startswith("."):
                continue
            try:
                attrs = entry.stat(follow_symlinks=False).st_file_attributes
                if attrs & 0x2:            # FILE_ATTRIBUTE_HIDDEN
                    continue
            except OSError:
                pass
            try:
                is_dir = entry.is_dir()
            except OSError:
                is_dir = False
            key = name.lower()
            if key in seen:                # 同名时用户桌面优先
                continue
            seen.add(key)
            display = name if is_dir else _display_name(name)
            items.append(DesktopItem(name=display, path=entry.path,
                                     is_dir=is_dir, origin=origin))
    return items


def _display_name(filename: str) -> str:
    """快捷方式去掉 .lnk/.url，其他文件保留扩展名（和资源管理器一致）。"""
    lower = filename.lower()
    if lower.endswith(".lnk") or lower.endswith(".url"):
        return os.path.splitext(filename)[0]
    return filename


# ---------------------------------------------------------------- 高质量图标
class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class GUID_(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


IID_IShellItem = GUID_(0x43826D1E, 0xE718, 0x42EE,
                       (ctypes.c_ubyte * 8)(0xBC, 0x55, 0xA1, 0xE2, 0x61, 0xC3, 0x7B, 0xFE))
IID_IShellItemImageFactory = GUID_(0xBCC18B79, 0xBA16, 0x442F,
                                   (ctypes.c_ubyte * 8)(0x80, 0xC4, 0x8A, 0x59, 0xC3, 0x0C, 0x46, 0x3B))

shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
shell32.SHCreateItemFromParsingName.argtypes = [
    ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(GUID_), ctypes.POINTER(ctypes.c_void_p)]


def _vtable_call(ptr, index, restype, argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtbl[index])


def _release(ptr) -> None:
    try:
        _vtable_call(ptr, 2, ctypes.c_ulong, [])(ptr)
    except Exception:
        pass


# ---------------------------------------------------------------- 快捷方式解析
# 为什么要自己解析 .lnk：Shell 的图像接口偶尔会失手（目标盘还没就绪、缩略图
# 服务没起来），这时它会退化成"未知文件"的白页图标。拿到真实目标路径就能
# 直接从目标 exe 取图标，绕开那次失败。
CLSID_ShellLink = GUID_(0x00021401, 0x0000, 0x0000,
                        (ctypes.c_ubyte * 8)(0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46))
IID_IShellLinkW = GUID_(0x000214F9, 0x0000, 0x0000,
                        (ctypes.c_ubyte * 8)(0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46))
IID_IPersistFile = GUID_(0x0000010B, 0x0000, 0x0000,
                         (ctypes.c_ubyte * 8)(0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46))

ole32.CoInitialize.argtypes = [ctypes.c_void_p]
ole32.CoInitialize.restype = ctypes.c_long
ole32.CoCreateInstance.argtypes = [POINTER(GUID_), ctypes.c_void_p, wintypes.DWORD,
                                   POINTER(GUID_), POINTER(ctypes.c_void_p)]
ole32.CoCreateInstance.restype = ctypes.c_long


def resolve_shortcut(path: str) -> str:
    """把 .lnk / .url 解析成它指向的路径；解析不出来（或目标不存在）返回 ""。"""
    low = path.lower()
    if low.endswith(".url"):
        try:
            with open(path, "r", encoding="utf-8-sig", errors="ignore") as fh:
                for line in fh:
                    if line.lower().startswith("url="):
                        target = line[4:].strip()
                        if target.lower().startswith("file:///"):
                            target = target[8:].replace("/", "\\")
                        return target if os.path.exists(target) else ""
        except OSError:
            pass
        return ""
    if not low.endswith(".lnk"):
        return ""
    link = ctypes.c_void_p()
    try:
        ole32.CoInitialize(None)
        hr = ole32.CoCreateInstance(byref(CLSID_ShellLink), None, 1,
                                    byref(IID_IShellLinkW), byref(link))
        if hr != 0 or not link:
            return ""
        pf = ctypes.c_void_p()
        try:
            qi = _vtable_call(link, 0, ctypes.c_long,
                              [POINTER(GUID_), POINTER(ctypes.c_void_p)])
            if qi(link, byref(IID_IPersistFile), byref(pf)) != 0 or not pf:
                return ""
            load = _vtable_call(pf, 5, ctypes.c_long, [wintypes.LPCWSTR, wintypes.DWORD])
            if load(pf, path, 0) != 0:
                return ""
            buf = ctypes.create_unicode_buffer(1024)
            get_path = _vtable_call(link, 3, ctypes.c_long,
                                    [wintypes.LPWSTR, c_int, ctypes.c_void_p, wintypes.DWORD])
            if get_path(link, buf, 1024, None, 0) != 0:
                return ""
            return buf.value
        finally:
            if pf:
                _release(pf)
    except Exception:
        return ""
    finally:
        if link:
            _release(link)


def icon_pixmap(path: str, size: int = 128, _depth: int = 0) -> QPixmap:
    """取文件/文件夹图标，优先 128px Shell 图像（Qt 内置只有 32px，放大必糊）。"""
    from PySide6.QtCore import QFileInfo
    from PySide6.QtWidgets import QFileIconProvider

    item = ctypes.c_void_p()
    try:
        hr = shell32.SHCreateItemFromParsingName(
            path, None, byref(IID_IShellItem), byref(item))
        if hr == 0 and item:
            factory = ctypes.c_void_p()
            qi = _vtable_call(item, 0, ctypes.c_long,
                              [ctypes.POINTER(GUID_), ctypes.POINTER(ctypes.c_void_p)])
            hr = qi(item, byref(IID_IShellItemImageFactory), byref(factory))
            if hr == 0 and factory:
                try:
                    get_image = _vtable_call(factory, 3, ctypes.c_long,
                                             [SIZE, ctypes.c_int, ctypes.POINTER(wintypes.HBITMAP)])
                    hbmp = wintypes.HBITMAP()
                    SIIGBF_ICONONLY = 0x04
                    SIIGBF_BIGGERSIZEOK = 0x01
                    hr = get_image(factory, SIZE(size, size),
                                   SIIGBF_ICONONLY | SIIGBF_BIGGERSIZEOK, byref(hbmp))
                    if hr == 0 and hbmp:
                        img = _hbmp_to_qimage(hbmp)
                        if img is not None and not img.isNull():
                            return QPixmap.fromImage(img)
                finally:
                    _release(factory)
    except Exception:
        pass
    finally:
        if item:
            _release(item)

    provider = QFileIconProvider()
    icon = provider.icon(QFileInfo(path))
    pm = icon.pixmap(QSize(size, size))
    # Qt 自带的图标库最大只有 32px：要是兜底路径真的被走到，返回的就是一张
    # 32×32 的小图，放大到 52 会糊，而且它往往就是"未知文件"那张白页。
    # 这时解析快捷方式的目标、直接从目标取图（exe 一般带 256px 大图标）。
    if _depth == 0 and not pm.isNull() and pm.width() < size * 0.75:
        target = resolve_shortcut(path)
        # UWP/商店应用的快捷方式目标是 explorer.exe，拿它的图标只会画出个
        # 资源管理器文件夹，比白页还离谱 —— 这种情况宁可用兜底图。
        if target and os.path.basename(target).lower() not in ("explorer.exe", "rundll32.exe") \
                and os.path.exists(target):
            better = icon_pixmap(target, size, _depth + 1)
            if (not better.isNull()
                    and better.width() >= pm.width()
                    and better.height() >= pm.height()):
                return better
    return pm


def icon_for_target(path: str, size: int = 128) -> QPixmap | None:
    """快捷方式取不到自己的图标时，改问它的目标。

    为什么需要它：Shell 有时对 .lnk 直接返回一张 128×128 的"未知文件"白页
    （尺寸是对的，内容全是白的），`icon_pixmap()` 里"只有走了 32px 兜底才去问
    目标"的那条退路就绕过去了 —— 用户桌面上的 WorkBuddy 两个快捷方式就是这样
    白了整整一个会话。这里不看来源，只看结果：目标存在、不是 explorer，
    取到的图不比原来的小，就当它更可信。

    返回 None 表示"没有更好的图"，调用方保持原样。
    """
    if not path.lower().endswith((".lnk", ".url")):
        return None
    target = resolve_shortcut(path)
    if not target or not os.path.exists(target):
        return None
    # UWP/商店应用的快捷方式目标是 explorer.exe，拿它的图标只会画出个资源
    # 管理器文件夹，比白页还离谱 —— 这种情况宁可用兜底图。
    if os.path.basename(target).lower() in ("explorer.exe", "rundll32.exe"):
        return None
    try:
        pm = icon_pixmap(target, size, 1)
    except Exception:
        return None
    return None if pm.isNull() else pm


def _hbmp_to_qimage(hbmp) -> QImage | None:
    """把 32 位 HBITMAP 转成 QImage（BGRA → RGBA）。"""
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    # 句柄是 64 位的，不声明 argtypes 会被按 c_int 截断 → OverflowError。
    # 这些 HBITMAP 既可能来自 IShellItemImageFactory，也可能来自 HICON，
    # 值大于 2^31 时必然踩到，所以一律显式声明。
    gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetObjectW.restype = ctypes.c_int
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int

    class BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", ctypes.c_long), ("bmWidth", ctypes.c_long),
            ("bmHeight", ctypes.c_long), ("bmWidthBytes", ctypes.c_long),
            ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
            ("bmBits", c_void_p),
        ]

    bm = BITMAP()
    if gdi32.GetObjectW(hbmp, ctypes.sizeof(BITMAP), byref(bm)) == 0:
        return None
    width, height = bm.bmWidth, abs(bm.bmHeight)
    if width <= 0 or height <= 0:
        return None
    buf = ctypes.create_string_buffer(width * height * 4)
    hdc = user32.GetDC(None)
    memdc = gdi32.CreateCompatibleDC(hdc)
    old = gdi32.SelectObject(memdc, hbmp)
    gdi32.BitBlt(memdc, 0, 0, width, height, None, 0, 0, 0x00CC0020)
    gdi32.SelectObject(memdc, old)
    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(None, hdc)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
        ]

    hdr = BITMAPINFOHEADER()
    hdr.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    hdr.biWidth = width
    hdr.biHeight = -height          # top-down
    hdr.biPlanes = 1
    hdr.biBitCount = 32
    hdr.biCompression = 0
    hdc2 = user32.GetDC(None)
    got = gdi32.GetDIBits(hdc2, hbmp, 0, height, buf, byref(hdr), 0)
    user32.ReleaseDC(None, hdc2)
    if got == 0:
        return None
    data = bytearray(buf.raw)
    data[0::4], data[2::4] = data[2::4], data[0::4]      # BGRA → RGBA
    img = QImage(bytes(data), width, height, width * 4, QImage.Format_RGBA8888).copy()
    return img


# ---------------------------------------------------------------- 图标显隐
def desktop_icons_hidden() -> bool | None:
    """读注册表判断桌面图标是否隐藏。返回 None 表示读不到（权限/策略限制）。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced") as key:
            value, _ = winreg.QueryValueEx(key, "HideIcons")
            return bool(value)
    except OSError:
        return None


def _write_hideicons(hidden: bool) -> bool:
    """直接写 HideIcons（右键菜单"显示桌面图标"改的就是这个值）。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced",
                            0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "HideIcons", 0, winreg.REG_DWORD, 1 if hidden else 0)
        return True
    except OSError:
        return False


def _find_defview() -> tuple[int, int]:
    """返回 (宿主窗口, SHELLDLL_DefView)。图标列表可能是 Progman 的子窗口，
    也可能挂在某个 WorkerW 下（Win10 的两种布局都真实存在）。"""
    progman = user32.FindWindowW("Progman", None)
    view = user32.FindWindowExW(progman, None, "SHELLDLL_DefView", None)
    if view:
        return progman, view
    worker = None
    while True:
        worker = user32.FindWindowExW(None, worker, "WorkerW", None)
        if not worker:
            return progman, 0
        candidate = user32.FindWindowExW(worker, None, "SHELLDLL_DefView", None)
        if candidate:
            return worker, candidate


def set_desktop_icons_hidden(hidden: bool) -> bool:
    """切换桌面图标显隐。返回 True 表示状态已符合预期。

    三条路径依次尝试，每条都回读验证，全失败才返回 False：
      1. 向 SHELLDLL_DefView 发 WM_COMMAND 0x7402 —— 与桌面右键菜单同一路径
      2. 向宿主窗口（Progman/WorkerW）发同一条命令 —— 某些布局下命令挂在这里
      3. 直接写 HideIcons + 广播刷新 —— 前两条被 UIPI 拒绝时的兜底
    """
    import time as _time

    if desktop_icons_hidden() == hidden:
        return True

    cmd = CMD_TOGGLE_DESKTOP_ICONS
    host, view = _find_defview()
    for target in (view, host):
        if not target:
            continue
        # 必须用带超时的版本：SendMessageW 在 Explorer 卡住时会永久阻塞，
        # 而这条路径正好在启动/退出时执行 —— 一卡就是"桌面变砖 + 点不了退出"。
        user32.SendMessageTimeoutW(wintypes.HWND(target), WM_COMMAND, cmd, 0,
                                   0x0002, 1500, None)
        for _ in range(6):
            _time.sleep(0.03)
            if desktop_icons_hidden() == hidden:
                return True

    if _write_hideicons(hidden):
        refresh_desktop()
        for _ in range(10):
            _time.sleep(0.03)
            if desktop_icons_hidden() == hidden:
                return True
    return False



# ---------------------------------------------------------------- 打开所在位置
# 用 subprocess 起 explorer.exe，子进程继承这条 PATH，会先加载到我们目录里的
# VCRUNTIME140.dll / python311.dll，于是弹"应用程序无法正常启动（0xc0000142）"。
# ShellExecuteW 由 shell 自己启动 explorer，不带我们的环境，稳定。
shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                  wintypes.LPCWSTR, wintypes.LPCWSTR, c_int]
shell32.ShellExecuteW.restype = wintypes.HINSTANCE


def reveal_in_explorer(path: str) -> bool:
    """在资源管理器里定位这个文件（选中它）；目录则直接打开。

    路径已经不存在时一律返回 False、不启动任何东西 —— 快捷方式指向的目标
    被搬走是很常见的情况，弹一个空的资源管理器比什么都不做更让人困惑。
    """
    path = os.path.normpath(path)
    if not os.path.exists(path):
        return False
    try:
        if os.path.isdir(path):
            ret = shell32.ShellExecuteW(None, "open", path, None, None, 1)
        else:
            ret = shell32.ShellExecuteW(None, "open", "explorer.exe",
                                        f'/select,"{path}"', None, 1)
        return int(ret or 0) > 32
    except Exception:
        return False


def refresh_desktop() -> None:
    """通知 Explorer 刷新（用于图标显隐后重绘）。"""
    # 注意：SendMessageTimeoutW 已声明 argtypes，lParam 必须传整数地址，
    # 直接塞 c_wchar_p 会抛 TypeError（而且是在还原路径上，绝不能失败）。
    ptr = ctypes.cast(ctypes.c_wchar_p("ShellState"), ctypes.c_void_p).value or 0
    user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, ptr,
                               0x0002, 1000, None)


# ---------------------------------------------------------------- 完整性级别
_LEVEL_NAMES = {0x1000: "LOW", 0x2000: "MEDIUM", 0x3000: "HIGH", 0x4000: "SYSTEM"}


def integrity_level() -> str:
    """本进程的完整性级别：`"LOW"` / `"MEDIUM"` / `"HIGH"` / `"SYSTEM"`；读不到返回 `""`。

    为什么值得暴露出来：从 Vista 起每个进程都带一个完整性级别，内核用它做
    "强制完整性控制（MIC）"——低完整性进程读不了带 MSIX 包身份 ACL 的安装目录
    （典型就是商店/MSIX 安装的 Electron 应用，比如 WorkBuddy）。那些目录里的
    exe 读不到，Shell 取 `.lnk` 图标时只能给一张"未知文件"白页，于是分区里
    就出现白块。

    关键规则：**进程级别 = min(父进程令牌级别, 本 exe 文件自身的标签级别)**。
    所以把 exe 构建在一个被标了 LOW 的文件夹里，哪怕用户是双击（explorer 是
    MEDIUM）启动，进程也会被压成 LOW —— 这是一个只在"某些目录"里构建才会踩到
    的坑，光看代码是看不出来的。
    """
    try:
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE)]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        adv.GetTokenInformation.restype = wintypes.BOOL
        adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        adv.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        token = wintypes.HANDLE()
        # TOKEN_QUERY = 0x0008
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return ""
        try:
            # TOKEN_MANDATORY_LABEL = { SID_AND_ATTRIBUTES Label; }，开头就是一个 PSID
            buf = ctypes.create_string_buffer(64)
            size = wintypes.DWORD()
            # TokenIntegrityLevel = 25
            if not adv.GetTokenInformation(token, 25, buf, 64, ctypes.byref(size)):
                return ""
            sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            if not sid:
                return ""
            count = adv.GetSidSubAuthorityCount(sid)[0]
            if count < 1:
                return ""
            rid = int(adv.GetSidSubAuthority(sid, count - 1)[0])
        finally:
            k32.CloseHandle(token)
        return _LEVEL_NAMES.get(rid, "")
    except Exception:
        return ""


# ---------------------------------------------------------------- 全屏检测
def trim_working_set() -> bool:
    """把本进程的工作集还给系统（`EmptyWorkingSet`）。

    光把 QImage 引用放掉是不够的：Qt 的内存还留在分配器的空闲链表里，
    任务管理器上的"内存"几乎不动。打完这一枪，那些页会被挪到待机列表，
    数字立刻掉下来（下次用到时再从磁盘/待机页取回，代价是一次软缺页）。

    挂起时调用 —— 那时候用户正在打游戏，宁可我们下次浮现慢半毫秒。
    """
    try:
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        return bool(psapi.EmptyWorkingSet(kernel32.GetCurrentProcess()))
    except Exception:
        return False


SPI_GETCLIENTAREAANIMATION = 0x1042


def animations_enabled() -> bool:
    """系统是否开着窗口动画（「显示 Windows 动画」开关）。

    SPI_GETCLIENTAREAANIMATION 是 Windows 给客户端区域动画用的那个总开关；
    读取失败时按"开着"处理（只影响一个 180ms 的淡入，不影响功能）。
    """
    try:
        flag = wintypes.BOOL(1)
        ok = user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0,
                                          byref(flag), 0)
        if not ok:
            return True
        return bool(flag.value)
    except Exception:
        return True


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """窗口在屏幕上的矩形（含边框）。拿不到返回 None。"""
    rect = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def foreground_covers_screen(slack: int = 4) -> bool:
    """前台窗口是不是"占满整块屏幕"（最大化 / 全屏游戏 / 全屏视频）。

    三种判据任一成立就算：
      1. `IsZoomed` 为真（标准最大化）；
      2. 窗口矩形覆盖所在显示器的全部像素（无边框全屏、独占全屏游戏）；
      3. 窗口矩形至少盖住 96% 的宽和高（有些游戏差几个像素不到边）。

    桌面本身（Progman/WorkerW）不算：那是我们该工作的场合。
    """
    try:
        hwnd = int(user32.GetForegroundWindow())
    except Exception:
        return False
    if not hwnd:
        return False
    try:
        # 桌面自己当然"占满整块屏幕"，但那是我们该工作的场合。
        # 必须排在最前面：桌面在 Win10 上是 Progman 或某个 WorkerW，
        # 它既不是最大化也不小化，光看矩形一定会被判成"全屏程序"。
        buf = ctypes.create_unicode_buffer(128)
        root = int(user32.GetAncestor(wintypes.HWND(hwnd), 2)) or hwnd   # GA_ROOT
        user32.GetClassNameW(wintypes.HWND(root), buf, 128)
        if buf.value in ("Progman", "WorkerW"):
            return False
        if user32.IsIconic(wintypes.HWND(hwnd)):
            return False
        if user32.IsZoomed(wintypes.HWND(hwnd)):
            return True
        rect = window_rect(hwnd)
        if rect is None:
            return False
        left, top, right, bottom = rect
        # 用 Qt 侧的屏幕信息判断这块窗口盖的是哪块显示器
        from PySide6.QtGui import QGuiApplication
        screens = QGuiApplication.screens()
        if not screens:
            return False
        cx = (left + right) // 2
        cy = (top + bottom) // 2
        target = None
        for sc in screens:
            g = sc.geometry()
            if g.left() <= cx <= g.right() and g.top() <= cy <= g.bottom():
                target = g
                break
        if target is None:
            target = screens[0].geometry()
        w = max(1, right - left)
        h = max(1, bottom - top)
        gw = max(1, target.width())
        gh = max(1, target.height())
        return (w >= gw - slack and h >= gh - slack) or (w >= gw * 0.96 and h >= gh * 0.96)
    except Exception:
        return False
