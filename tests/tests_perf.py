"""空闲开销实测：程序空转 8 秒，量 CPU 时间与内存。

硬指标（PLAN.md §4）：空闲 CPU < 0.5%，内存 < 150MB。

注意：本脚本在"没有任何面板展开"的状态下测，代表日常最大占比的场景
（桌面被窗口盖住、鼠标在浏览器里）。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import ctypes
import sys
import time
from ctypes import wintypes

sys.path.insert(0, ".")

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication

from zones.app import ZonesApp

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010


class _PMC(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class _FT(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]


def cpu_seconds() -> float:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, _pid())
    if not h:
        return 0.0
    try:
        times = [_FT() for _ in range(4)]
        ok = kernel32.GetProcessTimes(h, *(ctypes.byref(t) for t in times))
        if not ok:
            return 0.0
        return ((times[0].hi << 32) | times[0].lo) / 1e7 + ((times[1].hi << 32) | times[1].lo) / 1e7
    finally:
        kernel32.CloseHandle(h)


def mem_mb() -> float:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, _pid())
    if not h:
        return 0.0
    try:
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        ok = psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        return pmc.WorkingSetSize / (1024 * 1024) if ok else 0.0
    finally:
        kernel32.CloseHandle(h)


def _pid() -> int:
    return kernel32.GetCurrentProcessId()


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    z = ZonesApp(app, hide_icons=False)
    z._poll.stop()                 # 自己控制节拍，模拟"按真实间隔空转"
    QTimer.singleShot(200, lambda: None)

    # 预热（预热阶段不该计入空闲）
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.004)

    t0, c0 = time.monotonic(), cpu_seconds()
    m0 = mem_mb()
    ticks = 0
    # 按真实的 16ms 节拍手动 tick（等价于 QTimer 在跑）
    while time.monotonic() - t0 < 8.0:
        start = time.monotonic()
        z._tick()
        app.processEvents()
        ticks += 1
        rest = 0.016 - (time.monotonic() - start)
        if rest > 0:
            time.sleep(rest)

    dt = time.monotonic() - t0
    cpu = (cpu_seconds() - c0) / dt * 100.0
    mem = mem_mb()
    print(f"idle {dt:.1f}s ticks={ticks} ({ticks/dt:.0f}/s)")
    print(f"CPU {cpu:.2f}%  (hard limit 0.50%)")
    print(f"MEM {mem:.1f} MB (start {m0:.1f} MB, hard limit 150 MB)")
    print("RESULT:", "PASS" if cpu < 0.5 and mem < 150 else "FAIL")
    z.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
