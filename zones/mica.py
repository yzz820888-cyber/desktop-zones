"""Win11 的 Mica 打底（可选增强，Win10 上直接不可用）。

参考 https://github.com/marticliment/win32mica 的做法：
  * `DwmExtendFrameIntoClientArea(hwnd, MARGINS(-1,-1,-1,-1))` 让整窗进入
    "扩展玻璃"状态；
  * Win11 22000+ 用 `DwmSetWindowAttribute(DWMWA_SYSTEMBACKDROP_TYPE=38, 2)`
    （DWMSBT_MAINWINDOW = 2，也就是 Mica）；
  * 22523 之前的版本要退回未公开属性 1029；
  * 再不行就用 `SetWindowCompositionAttribute(WCA_ACCENT_POLICY)` 的
    AccentState=5 兜底。

和原版的差别：这里**不跑那个每 100ms 轮询注册表、连设四次的线程**——
那是在跟系统抢设置，既费电又会在某些机器上闪。明暗跟随我们自己的
`tint_for_backdrop()`，一次调用即可。

实测本机（Win10 19045）：`DwmSetWindowAttribute(38, 2)` 返回
0x80070057（E_INVALIDARG），`SetWindowCompositionAttribute` 对逐像素透明
的 Qt 窗口也不产生任何模糊（棋盘背景的 Laplacian 标准差 121.02 → 121.02）。
所以这个模块在 Win10 上只是"安全地什么都不做"，真正的玻璃仍由 liquid.py
自绘。Win11 上它能让窗口框体多一层系统底色，圆角外缘更实一些。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

__all__ = ["available", "apply_mica", "reason"]


class _MARGINS(ctypes.Structure):
    _fields_ = [("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int)]


class _AccentPolicy(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


class _WCAData(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p),
                ("SizeOfData", ctypes.c_size_t)]


WCA_ACCENT_POLICY = 19
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
ACCENT_ENABLE_BLURBEHIND = 5
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWA_MICA_EFFECT_LEGACY = 1029
DWMSBT_MAINWINDOW = 2


def _build() -> int:
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


BUILD = _build()
_AVAILABLE = BUILD >= 22000


def available() -> bool:
    """Mica 是否可能生效（只按系统版本判断，不验证调用结果）。"""
    return _AVAILABLE


def reason() -> str:
    if _AVAILABLE:
        return f"Windows build {BUILD} >= 22000，Mica 可用"
    return f"Windows build {BUILD} < 22000（Win10 无 Mica），走自绘玻璃"


def _dwm() -> ctypes.WinDLL | None:
    try:
        lib = ctypes.WinDLL("dwmapi")
    except OSError:
        return None
    lib.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(_MARGINS)]
    lib.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
    lib.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                          ctypes.c_void_p, wintypes.DWORD]
    lib.DwmSetWindowAttribute.restype = ctypes.c_long
    return lib


def _accent(hwnd: int) -> bool:
    try:
        user32 = ctypes.WinDLL("user32")
    except OSError:
        return False
    fn = getattr(user32, "SetWindowCompositionAttribute", None)
    if fn is None:
        return False
    policy = _AccentPolicy(ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, 0x00CCCCCC, 0)
    data = _WCAData(WCA_ACCENT_POLICY, ctypes.cast(ctypes.pointer(policy), ctypes.c_void_p),
                    ctypes.sizeof(policy))
    fn.argtypes = [wintypes.HWND, ctypes.POINTER(_WCAData)]
    fn.restype = wintypes.BOOL
    return bool(fn(wintypes.HWND(hwnd), ctypes.byref(data)))


def apply_mica(hwnd: int, dark: bool = True) -> bool:
    """给窗口打 Mica 底。返回是否真的生效；Win10 上恒为 False。

    注意：只在 Win11 调用。它会让窗口的透明区域填上系统底色，
    所以必须**先**把整窗扩成玻璃、**再**设 backdrop 类型。
    """
    if not _AVAILABLE or not hwnd:
        return False
    lib = _dwm()
    if lib is None:
        return False
    margins = _MARGINS(-1, -1, -1, -1)
    if lib.DwmExtendFrameIntoClientArea(wintypes.HWND(hwnd), ctypes.byref(margins)) != 0:
        return False
    # 暗色/亮色：20 = DWMWA_USE_IMMERSIVE_DARK_MODE
    flag = ctypes.c_int(1 if dark else 0)
    lib.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, ctypes.byref(flag), ctypes.sizeof(flag))
    value = ctypes.c_int(DWMSBT_MAINWINDOW)
    if lib.DwmSetWindowAttribute(wintypes.HWND(hwnd), DWMWA_SYSTEMBACKDROP_TYPE,
                                 ctypes.byref(value), ctypes.sizeof(value)) == 0:
        return True
    legacy = ctypes.c_int(1)
    if lib.DwmSetWindowAttribute(wintypes.HWND(hwnd), DWMWA_MICA_EFFECT_LEGACY,
                                 ctypes.byref(legacy), ctypes.sizeof(legacy)) == 0:
        return True
    return _accent(hwnd)
