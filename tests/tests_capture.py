"""验证 zones.capture：能抓、只抓指定矩形、能把自己排除出去。"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import sys
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from zones.capture import capture, _is_blank


class Blob(QWidget):
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(255, 0, 0))
        p.end()


FAILS: list[str] = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}  {detail}", flush=True)
    if not cond:
        FAILS.append(name)


def mean_rgb(img, box):
    """QImage 的 Format_RGB32 在内存里是 BGRA，用 RGBA8888 转换后再读才不乱序。"""
    from PySide6.QtGui import QImage
    import numpy as np
    img = img.convertToFormat(QImage.Format_RGBA8888)
    arr = np.frombuffer(img.constBits().tobytes(), np.uint8).reshape(
        img.height(), img.bytesPerLine() // 4, 4)[:, : img.width(), :3]
    x0, y0, x1, y1 = box
    crop = arr[y0:y1, x0:x1].astype(float)
    return crop.reshape(-1, 3).mean(axis=0)


def main() -> int:
    app = QApplication(sys.argv)
    cap = capture()
    check("Magnifier 初始化成功", cap.ok, f"host={cap.host} mag={cap.mag}")
    if not cap.ok:
        print("RESULT: FAILED 1", flush=True)
        return 1

    w = Blob()
    w.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
    w.setGeometry(500, 400, 220, 180)
    w.show()
    for _ in range(5):
        app.processEvents()
        time.sleep(0.02)

    hwnd = int(w.winId())

    # 1. 不排除时应该抓到红色
    #    显示器休眠/锁屏时 Magnifier 会交回全零帧，_is_blank 让它返回 None。
    #    那是环境状态不是代码问题（产品此时会退回 grabWindow），所以先重试，
    #    仍然拿不到画面就明确跳过，不要伪装成"抓到一张 0x0 的图"。
    img = None
    for _ in range(6):
        img = cap.grab(470, 370, 280, 240)
        if img is not None:
            break
        time.sleep(0.25)
    if img is None:
        w.close()
        cap.close()
        print("RESULT: SKIPPED（显示器休眠/锁屏：Magnifier 无画面，grab 按设计返回 None）",
              flush=True)
        return 0
    check("grab 返回图像", img is not None and not img.isNull(),
          f"size={img.width()}x{img.height()}")
    m = mean_rgb(img, (60, 60, 160, 140))
    check("不排除时抓到窗口本身（红色）", m[0] > 200 and m[1] < 60, f"rgb={m.round(0)}")

    # 2. 排除后应该抓到窗口背后
    img2 = cap.grab(470, 370, 280, 240, exclude=[hwnd])
    m2 = mean_rgb(img2, (60, 60, 160, 140))
    check("排除自己后抓到的是背后的画面（不再红）", not (m2[0] > 200 and m2[1] < 60),
          f"rgb={m2.round(0)}")

    # 3. 只抓指定矩形：窗口外的一块必须和"只抓那块"结果一致
    a = cap.grab(0, 0, 120, 60)
    b = cap.grab(1000, 700, 120, 60)
    check("不同源矩形返回不同内容", a is not None and b is not None
          and mean_rgb(a, (0, 0, 120, 60)).tolist() != mean_rgb(b, (0, 0, 120, 60)).tolist(),
          f"a={mean_rgb(a, (0,0,120,60)).round(0)} b={mean_rgb(b, (0,0,120,60)).round(0)}")

    # 4. 连续 20 次抓取的耗时（降频到 1-4Hz 后这点开销可忽略，但要知道上限）
    t0 = time.perf_counter()
    for _ in range(20):
        cap.grab(300, 300, 700, 400, exclude=[hwnd])
    dt = (time.perf_counter() - t0) / 20 * 1000
    check("单次 700x400 抓取 < 25ms", dt < 25.0, f"{dt:.1f} ms")

    # 5. 反复抓不会把自己叠进去（第二次和第一次结果接近）
    i1 = cap.grab(470, 370, 280, 240, exclude=[hwnd])
    i2 = cap.grab(470, 370, 280, 240, exclude=[hwnd])
    d = abs(mean_rgb(i1, (0, 0, 280, 240)) - mean_rgb(i2, (0, 0, 280, 240))).mean()
    check("重复抓取结果稳定（没有自我反射累积）", d < 3.0, f"delta={d:.2f}")

    # 6. thumb()：同样的源矩形，输出尺寸按 scale 缩小，内容与全尺寸一致
    #    这条是内存优化的护栏——主题判定只需要 32×32，不能让放大镜按
    #    1920×1080 分配共享表面（一次 33MB，且永不归还）。
    full = cap.grab(400, 300, 800, 600, exclude=[hwnd])
    small = cap.thumb(400, 300, 800, 600, 0.125, exclude=[hwnd])
    check("thumb 按 scale 缩小输出", small is not None
          and small.width() == 100 and small.height() == 75,
          f"{small.width() if small else 0}x{small.height() if small else 0}")
    if full is not None and small is not None:
        mf = mean_rgb(full, (0, 0, 800, 600))
        ms = mean_rgb(small, (0, 0, 100, 75))
        check("thumb 内容与全尺寸一致（均值差 < 12）",
              abs(mf - ms).mean() < 12.0,
              f"full={mf.round(0)} thumb={ms.round(0)}")

    # 7. thumb() 之后必须能退回 1:1，否则后续抓屏会被悄悄缩小
    after = cap.grab(400, 300, 800, 600, exclude=[hwnd])
    check("thumb 之后 grab 仍按原始尺寸返回",
          after is not None and after.width() == 800 and after.height() == 600,
          f"{after.width() if after else 0}x{after.height() if after else 0}")

    # 8. 全零帧判据：显示器休眠/锁屏时放大镜交上来的就是这种帧
    w8, h8, st8 = 8, 4, 8 * 4
    check("全零帧被判为空白（要退回 grabWindow）",
          _is_blank(bytes(st8 * h8), w8, h8, st8) is True)
    solid = bytearray(st8 * h8)
    for i in range(0, len(solid), 4):
        solid[i:i + 4] = bytes((18, 18, 20, 255))
    check("正常画面不被误判为空白", _is_blank(bytes(solid), w8, h8, st8) is False)
    one = bytearray(len(solid))
    one[:] = solid
    one[(3 * st8) + 4 * 5 + 1] = 200          # 只有右下角一个绿点
    check("只有一个非黑像素也不判空白", _is_blank(bytes(one), w8, h8, st8) is False)

    # 9. 交回全零帧之后要冷静几秒：这段时间别再问放大镜，直接失败让调用方走 GDI
    #    （全屏独占/休眠时每次问它都要先陪它等 200ms，而 GDI 16ms 就有画面）
    from zones.capture import BLANK_COOLDOWN
    saved = cap._blank_at
    try:
        cap._blank_at = time.monotonic()
        t0 = time.perf_counter()
        g = cap.grab(0, 0, 400, 300)
        dt_grab = (time.perf_counter() - t0) * 1000
        check("冷却期内 grab 立刻返回 None（不再等放大镜）",
              g is None and dt_grab < 5.0, f"{dt_grab:.1f} ms")
        t0 = time.perf_counter()
        th = cap.thumb(0, 0, 400, 300, 0.125)
        dt_thumb = (time.perf_counter() - t0) * 1000
        check("冷却期内 thumb 同样立刻返回 None",
              th is None and dt_thumb < 5.0, f"{dt_thumb:.1f} ms")
        cap._blank_at = time.monotonic() - BLANK_COOLDOWN - 0.1
        check("冷却期过了就不再短路", cap._cooling() is False,
              f"cooldown={BLANK_COOLDOWN}s")
    finally:
        cap._blank_at = saved

    w.close()
    cap.close()
    print("RESULT:", "ALL PASS" if not FAILS else f"FAILED {len(FAILS)} -> {FAILS}", flush=True)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
