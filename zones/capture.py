"""只抓"玻璃所在的那块矩形"，并且把自己排除在外。

为什么不用 `QScreen.grabWindow(0, ...)`：

- 它抓的是**整个屏幕再裁**，一次 700×400 的抓取要 10–25ms，而且抓到的是
  合成后的画面——面板自己已经画上去了，于是"玻璃里映着玻璃"，越刷新越脏。
- 它没法排除指定窗口。桌面壳里这个毛病很致命：面板可见时刷新材质，
  就会把自己的半透明玻璃当成背景再折一次。

`Windows Magnification API` 正好解决这两点：它按"源矩形"抓，抓多少算多少；
`MagSetWindowFilterList(..., MW_FILTERMODE_EXCLUDE, ...)` 可以让某个窗口
从**这个放大镜视图**里消失，而不影响系统截屏、录屏和截图工具。

实测（本机 Win10 22H2 / Qt 6.12 / 普通用户进程）：能初始化、能抓、能排除。
两个必须照抄的坑：

1. `DefWindowProcW` 必须声明 `restype=c_longlong`，否则 64 位下大 LPARAM
   指针会被截断成 int 然后崩。
2. `MagSetWindowFilterList` 必须在**每次 grab 之前**重设。只在初始化时设一
   次，后续 `MagSetWindowSource` 会把它冲掉，玻璃就开始照镜子。
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _GUID(ctypes.Structure):
    _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD),
                ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]


class _MAGIMAGEHEADER(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint), ("height", ctypes.c_uint),
                ("format", _GUID), ("stride", ctypes.c_uint),
                ("offset", ctypes.c_uint), ("cbSize", ctypes.c_size_t)]


class _MAGTRANSFORM(ctypes.Structure):
    _fields_ = [("m", (ctypes.c_float * 3) * 3)]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wintypes.HWND, wintypes.UINT,
                              wintypes.WPARAM, wintypes.LPARAM)
_SCALECB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.c_void_p,
                              _MAGIMAGEHEADER, ctypes.c_void_p, _MAGIMAGEHEADER,
                              _RECT, _RECT, wintypes.HRGN)


class _WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", _WNDPROC),
                ("ce", ctypes.c_int), ("we", ctypes.c_int),
                ("hInst", wintypes.HINSTANCE), ("icon", wintypes.HICON),
                ("cur", wintypes.HANDLE), ("bg", wintypes.HBRUSH),
                ("menu", wintypes.LPCWSTR), ("cls", wintypes.LPCWSTR)]


WS_POPUP, WS_CHILD, WS_VISIBLE = 0x80000000, 0x40000000, 0x10000000
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = 0x80000, 0x20, 0x80
MW_FILTERMODE_EXCLUDE = 0
LWA_ALPHA = 0x2

# 交回全零帧之后，先别急着再问放大镜：显示器休眠、独占全屏游戏、远程会话
# 都会让它一路"成功"但给不出画面，而每次尝试要 200ms 上下（UpdateWindow 在
# 那种状态下是同步等合成的）。这段时间直接走 GDI 回退，16ms 就能拿到正确画面。
BLANK_COOLDOWN = 5.0

_CLASS_NAME = "DesktopZonesMagHost"


def _is_blank(buf: bytes, w: int, h: int, stride: int) -> bool:
    """这一帧是不是"什么都没有"（RGB 三通道全 0）。

    为什么要这个判断：显示器休眠、锁屏、远程会话里，`MagSetWindowSource`
    会一路返回成功、回调也照常被调用，但交上来的像素全是 0。那不是"背景
    是黑的"，而是"放大镜没画面"——把它当合法背景，玻璃会变成一块黑板，
    主题判定也会把亮度算成 0（判成深色）。这种情况必须失败，让调用方退回
    `QScreen.grabWindow`（GDI 那条路在休眠时仍然能拿到正确画面）。

    只抽样 64×64 个点：真画面不可能在所有采样点上全黑，而全黑帧每个点都是
    0，判据足够。误判的代价只是多走一次 grabWindow，画面不会错。
    注意不能直接看"整块字节全 0"——alpha 通道恒为 255。
    """
    try:
        import numpy as np
    except Exception:                                  # noqa: BLE001
        return False
    arr = np.frombuffer(buf, dtype=np.uint8)
    need = stride * h
    if arr.size < need or w <= 0 or h <= 0:
        return False
    px = arr[:need].reshape(h, stride)[:, : w * 4].reshape(h, w, 4)
    step_y = max(1, h // 64)
    step_x = max(1, w // 64)
    return not bool(px[::step_y, ::step_x, :3].any())


class MagnifierCapture:
    """一块共享的放大镜抓取器。整个进程只需要一个。

    用法：`grab(x, y, w, h, exclude=[hwnd, ...])` → QImage(RGB32)。
    任何一步失败都返回 None，调用方回退到 `QScreen.grabWindow`。
    """

    _instance: "MagnifierCapture | None" = None

    def __init__(self) -> None:
        self.ok = False
        self.host = 0
        self.mag = 0
        self._frame: tuple[bytes, int, int, int] | None = None
        self._cb = None
        self._proc = None
        self._last_size: QSize | None = None
        self._scale = 1.0
        self._blank_at = 0.0            # 上次交回全零帧的时刻（见 BLANK_COOLDOWN）
        try:
            self._setup()
            self.ok = True
        except Exception as exc:                       # noqa: BLE001
            print(f"[capture] magnifier unavailable: {exc}", file=sys.stderr)
            self.ok = False

    # ------------------------------------------------------------ 初始化
    def _setup(self) -> None:
        try:
            self.mag_dll = ctypes.WinDLL("magnification", use_last_error=True)
        except OSError as exc:
            raise RuntimeError(f"magnification.dll 不可用: {exc}") from exc

        user32.DefWindowProcW.restype = ctypes.c_longlong
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                          wintypes.WPARAM, wintypes.LPARAM]
        self.mag_dll.MagInitialize.restype = wintypes.BOOL
        if not self.mag_dll.MagInitialize():
            raise RuntimeError("MagInitialize 失败")

        hinst = kernel32.GetModuleHandleW(None)
        self._proc = _WNDPROC(lambda h, m, wp, lp: user32.DefWindowProcW(h, m, wp, lp))
        wc = _WNDCLASS()
        wc.proc = self._proc
        wc.hInst = hinst
        wc.cls = _CLASS_NAME
        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            if err not in (0, 1410):                   # 1410 = 类已存在
                raise RuntimeError(f"RegisterClassW 失败 err={err}")

        # 宿主窗口几乎不可见（alpha=1）且点击穿透，只为给 Magnifier 控件当爹。
        # 它铺满主屏，但从不参与绘制；窗口类名加到 Gate 的 own 集合里避免干扰门控。
        self.host = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
            _CLASS_NAME, "dz-mag-host", WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        if not self.host:
            raise RuntimeError(f"宿主窗口创建失败 err={ctypes.get_last_error()}")
        user32.SetLayeredWindowAttributes(wintypes.HWND(self.host), 0, 1, LWA_ALPHA)

        self.mag = user32.CreateWindowExW(
            0, "Magnifier", "dz-mag", WS_CHILD | WS_VISIBLE, 0, 0, 1, 1,
            wintypes.HWND(self.host), None, hinst, None)
        if not self.mag:
            raise RuntimeError(f"Magnifier 控件创建失败 err={ctypes.get_last_error()}")

        self.mag_dll.MagSetWindowFilterList.restype = wintypes.BOOL
        self.mag_dll.MagSetWindowFilterList.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_int, ctypes.POINTER(wintypes.HWND)]
        self.mag_dll.MagSetWindowSource.restype = wintypes.BOOL
        self.mag_dll.MagSetWindowSource.argtypes = [wintypes.HWND, _RECT]
        self.mag_dll.MagSetImageScalingCallback.restype = wintypes.BOOL
        self.mag_dll.MagSetImageScalingCallback.argtypes = [wintypes.HWND, _SCALECB]
        self.mag_dll.MagSetWindowTransform.restype = wintypes.BOOL
        self.mag_dll.MagSetWindowTransform.argtypes = [
            wintypes.HWND, ctypes.POINTER(_MAGTRANSFORM)]

        def on_scale(hw, srcdata, srch, dstdata, dsth, unclip, clip, dirty):
            try:
                h, stride = int(srch.height), int(srch.stride)
                if srcdata and h > 0 and stride > 0:
                    self._frame = (ctypes.string_at(srcdata, stride * h),
                                   int(srch.width), h, stride)
            except Exception:                          # noqa: BLE001
                self._frame = None
            return True

        self._cb = _SCALECB(on_scale)
        if not self.mag_dll.MagSetImageScalingCallback(
                wintypes.HWND(self.mag), self._cb):
            raise RuntimeError("MagSetImageScalingCallback 失败")

        user32.ShowWindow(wintypes.HWND(self.host), 0)  # SW_HIDE：不占屏幕

    # ------------------------------------------------------------ 抓取
    def _cooling(self) -> bool:
        """刚交过全零帧、还在冷却期里吗。

        冷却期内直接返回失败：这不是"抓不到"，而是"这段时间问它也没用，
        每次都要先陪它等 200ms"。调用方回退到 GDI 只要 16ms。
        """
        return time.monotonic() - self._blank_at < BLANK_COOLDOWN

    def grab(self, x: int, y: int, w: int, h: int,
             exclude: list[int] | None = None) -> QImage | None:
        if not self.ok or w <= 0 or h <= 0:
            return None
        if self._cooling():
            return None
        self._frame = None

        # 宿主/控件尺寸必须 >= 抓取尺寸，否则子窗口被裁剪
        if self._last_size != (w, h):
            user32.MoveWindow(wintypes.HWND(self.host), 0, 0, w, h, False)
            user32.MoveWindow(wintypes.HWND(self.mag), 0, 0, w, h, False)
            self._last_size = QSize(w, h)
        # thumb() 会留下一个缩小变换，这里必须复位回 1:1
        if abs(self._scale - 1.0) > 1e-6:
            tr = _MAGTRANSFORM()
            tr.m = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
            if self.mag_dll.MagSetWindowTransform(wintypes.HWND(self.mag),
                                                  ctypes.byref(tr)):
                self._scale = 1.0

        # 每次抓取前重设排除列表（否则会把自己照进玻璃里，越刷越脏）
        arr = (wintypes.HWND * max(1, len(exclude or [])))(*(exclude or [0]))
        if exclude:
            self.mag_dll.MagSetWindowFilterList(
                wintypes.HWND(self.mag), MW_FILTERMODE_EXCLUDE, len(exclude), arr)

        self.mag_dll.MagSetWindowSource(
            wintypes.HWND(self.mag), _RECT(int(x), int(y), int(x + w), int(y + h)))
        user32.InvalidateRect(wintypes.HWND(self.mag), None, True)
        user32.UpdateWindow(wintypes.HWND(self.mag))

        frame = self._frame
        if not frame:
            return None
        buf, fw, fh, stride = frame
        if fw <= 0 or fh <= 0:
            return None
        if _is_blank(buf, fw, fh, stride):
            self._blank_at = time.monotonic()
            return None
        # Magnifier 给 BGRA，QImage 要 RGB32（本质也是 BGRA 打包），直接换格式
        img = QImage(buf, fw, fh, stride, QImage.Format_RGB32)
        return img.copy()

    def thumb(self, x: int, y: int, w: int, h: int, scale: float = 0.125,
              exclude: list[int] | None = None) -> QImage | None:
        """抓一块区域并**直接缩到 scale 倍**（默认 1/8）。

        为什么单独一个方法：抓屏的常驻内存由"抓过的最大矩形"决定，一次
        1920x1080 就是 33MB 且永不归还（放大镜的共享表面只涨不缩）。主题判定
        只需要 32x32 的缩略图，实在没必要为此付一张全屏的账。`MagSetWindowTransform`
        让放大镜自己输出缩小后的画面，240x135 只需 8ms（全屏 31.7ms）。
        """
        if not self.ok or w <= 0 or h <= 0:
            return None
        if self._cooling():
            return None
        scale = max(0.01, min(1.0, float(scale)))
        tw, th = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        self._frame = None

        if self._last_size != (tw, th) or abs(self._scale - scale) > 1e-6:
            user32.MoveWindow(wintypes.HWND(self.host), 0, 0, tw, th, False)
            user32.MoveWindow(wintypes.HWND(self.mag), 0, 0, tw, th, False)
            self._last_size = QSize(tw, th)
            self._scale = scale

        tr = _MAGTRANSFORM()
        tr.m = ((scale, 0.0, 0.0), (0.0, scale, 0.0), (0.0, 0.0, 1.0))
        if not self.mag_dll.MagSetWindowTransform(wintypes.HWND(self.mag),
                                                  ctypes.byref(tr)):
            return None

        arr = (wintypes.HWND * max(1, len(exclude or [])))(*(exclude or [0]))
        if exclude:
            self.mag_dll.MagSetWindowFilterList(
                wintypes.HWND(self.mag), MW_FILTERMODE_EXCLUDE, len(exclude), arr)

        self.mag_dll.MagSetWindowSource(
            wintypes.HWND(self.mag), _RECT(int(x), int(y), int(x + w), int(y + h)))
        user32.InvalidateRect(wintypes.HWND(self.mag), None, True)
        user32.UpdateWindow(wintypes.HWND(self.mag))

        frame = self._frame
        if not frame:
            return None
        buf, fw, fh, stride = frame
        if fw <= 0 or fh <= 0:
            return None
        if _is_blank(buf, fw, fh, stride):
            self._blank_at = time.monotonic()
            return None
        return QImage(buf, fw, fh, stride, QImage.Format_RGB32).copy()

    def close(self) -> None:
        if self.host:
            user32.DestroyWindow(wintypes.HWND(self.host))
            self.host = 0
        if self.ok:
            try:
                self.mag_dll.MagUninitialize()
            except Exception:                          # noqa: BLE001
                pass
        self.ok = False


def capture() -> MagnifierCapture:
    """进程级单例；第一次调用失败后不再重试（避免每次都付初始化开销）。"""
    if MagnifierCapture._instance is None:
        MagnifierCapture._instance = MagnifierCapture()
    return MagnifierCapture._instance
