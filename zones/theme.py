"""主题判定：深色 / 浅色 / 自动。

以前是"每个分区拿自己脚下那块背景算亮度"——壁纸左深右亮时，应用区会变
深色、资料区变浅色，同一套桌面出现两种玻璃，很像没做完。而且 4Hz 刷新
期间亮度在阈值附近抖，颜色会闪。

现在改成：按**那块屏**采一次样（32×32）判断明暗，加迟滞阈值
（>0.58 才算深、<0.52 才算浅，中间保持上一次），并且每 30 秒才重判一次。
同一块屏上的所有分区永远一致；不同屏各用各的，因为它们的壁纸本来就不同
（副屏放一张亮图、主屏是暗的，硬要统一只会让一边看不清）。
换壁纸那一刻最多慢半分钟，但永远不会出现"两块玻璃不一样"。
"""

from __future__ import annotations

import time

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage

from .glass import mean_luminance

STICKY_SECONDS = 30.0
DARK_ON = 0.58          # 高于这个亮度 → 深色玻璃
DARK_OFF = 0.52         # 低于这个亮度 → 浅色玻璃

# 主屏的缓存仍然放在 `_state` 里（测试和旧代码都直接读它）；
# 其它屏按 QScreen.name() 各存一份。插拔显示器后旧键会留着，
# 同名屏插回来还能直接命中上次的结果。
_state: dict[str, object] = {"dark": None, "at": 0.0, "sig": None}
_screens: dict[str, dict[str, object]] = {}


def _cache(screen=None) -> dict[str, object]:
    """取某块屏的主题缓存。不传 / 传主屏 = `_state`。"""
    if screen is None:
        return _state
    try:
        primary = QGuiApplication.primaryScreen()
        if primary is None or screen is primary or screen.name() == primary.name():
            return _state
        name = screen.name() or ""
    except Exception:
        return _state
    if not name:
        return _state
    return _screens.setdefault(name, {"dark": None, "at": 0.0, "sig": None})


def desktop_sample(screen=None) -> QImage | None:
    """某块屏的缩略图（32×32）。用 Magnifier 抓，避免把分区自己拍进去。

    注意用 `thumb()` 而不是 `grab()`：放大镜的共享表面按"抓过的最大矩形"
    常驻内存（一次 1920×1080 = 33MB 且永不归还），而这里最终只要 32×32。
    直接让放大镜输出 1/8 画面，常驻内存从 33MB 降到 ~1MB。
    """
    try:
        from .capture import capture
        from .panel import _live_windows
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return None
        g = screen.geometry()
        cap = capture()
        img = None
        if cap.ok:
            excl = [int(w.winId()) for w in _live_windows()]
            img = cap.thumb(g.x(), g.y(), g.width(), g.height(), 0.125,
                            exclude=excl or None)
        if img is None or img.isNull():
            img = screen.grabWindow(0, g.x(), g.y(), g.width(), g.height()).toImage()
        if img is None or img.isNull():
            return None
        return img.scaled(32, 32, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    except Exception:
        return None


def _signature(thumb: QImage) -> bytes:
    return bytes(thumb.convertToFormat(QImage.Format_Grayscale8).constBits())


def resolve_theme(theme: str, force: bool = False, screen=None) -> bool:
    """返回 True = 用深色玻璃。

    - theme 是 "dark"/"light"：直接返回，不采样。
    - theme 是 "auto"：按 `screen`（默认主屏）采样 + 迟滞。
      同一块屏 30 秒内不重复采。
    """
    cache = _cache(screen)
    if theme == "dark":
        cache["dark"] = True
        cache["at"] = time.monotonic()
        return True
    if theme == "light":
        cache["dark"] = False
        cache["at"] = time.monotonic()
        return False

    now = time.monotonic()
    prev = cache["dark"]
    fresh = (now - float(cache["at"])) < STICKY_SECONDS
    if prev is not None and fresh and not force:
        return bool(prev)

    thumb = desktop_sample(screen)
    if thumb is None:
        return bool(prev) if prev is not None else True

    lum = mean_luminance(thumb)
    if prev is None:
        dark = lum > 0.55
    elif lum > DARK_ON:
        dark = True
    elif lum < DARK_OFF:
        dark = False
    else:
        dark = bool(prev)          # 落在迟滞带里：保持不动，宁可不翻色
    cache["dark"] = dark
    cache["at"] = now
    cache["sig"] = _signature(thumb)
    return dark


def invalidate() -> None:
    """壁纸换了 / 用户手动切主题时调用，让下一次判定重新采样（所有屏）。"""
    _state["at"] = 0.0
    for cache in _screens.values():
        cache["at"] = 0.0


def last_dark() -> bool | None:
    return _state["dark"]  # type: ignore[return-value]


__all__ = ["resolve_theme", "invalidate", "last_dark", "desktop_sample"]

