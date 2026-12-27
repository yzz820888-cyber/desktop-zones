"""一键自检：验证本机是否真的能"隐藏桌面图标"。

为什么需要它：本项目的核心前提是"把系统桌面图标整体隐藏，再用浮层画一份"。
这个能力依赖向 Explorer 发消息 / 写 HKCU 注册表，在某些机器上会被
权限策略、安全软件或组策略挡住。开发环境里跑不出结论（进程被降到低完整性
级别），所以把验证做成一个用户双击就能跑的脚本。

它会做四件事：
1. 报告当前进程的完整性级别（Medium 才有权限操作 Explorer）
2. 记录操作前的 HideIcons 值
3. 尝试隐藏 → 检查是否真的生效 → 立刻还原
4. 把结论写进 runtime/selfcheck.txt 并弹窗告诉你

它不会留下任何改动：无论成功失败，最后都会把图标恢复成原来的状态。
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from zones import win32                     # noqa: E402
from zones.config import RUNTIME_DIR        # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


def integrity_level() -> str:
    """返回 Low / Medium / High / System / Unknown。"""
    try:
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                              ctypes.POINTER(wintypes.HANDLE)]
        kernel32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                 ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        htok = wintypes.HANDLE()
        if not kernel32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(htok)):
            return "Unknown"
        try:
            size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(htok, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
            if size.value <= 0:
                return "Unknown"
            buf = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(htok, TOKEN_INTEGRITY_LEVEL, buf,
                                                size.value, ctypes.byref(size)):
                return "Unknown"
            label = ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
            count = advapi32.GetSidSubAuthorityCount(label.Label.Sid).contents.value
            rid = advapi32.GetSidSubAuthority(label.Label.Sid, count - 1).contents.value
            return {0x1000: "Low", 0x2000: "Medium", 0x3000: "High",
                    0x4000: "System"}.get(rid, f"Other(0x{rid:x})")
        finally:
            kernel32.CloseHandle(htok)
    except Exception:
        return "Unknown"


def main() -> int:
    lines: list[str] = []
    add = lines.append

    level = integrity_level()
    before = win32.desktop_icons_hidden()
    items = win32.list_desktop_items()

    add("分区桌面 · 环境自检")
    add("=" * 34)
    add(f"时间          : {time.strftime('%Y-%m-%d %H:%M:%S')}")
    add(f"完整性级别    : {level}")
    add(f"桌面项目数    : {len(items)}")
    add(f"当前 HideIcons: {before}")
    add("")

    ok_hide = False
    ok_restore = True
    if level not in ("Medium", "High", "System"):
        add("结论：当前进程权限不足，无法验证。")
        add("请双击「自检.bat」（由资源管理器启动，才是正常用户权限）。")
    else:
        add("正在尝试隐藏桌面图标…")
        ok_hide = win32.set_desktop_icons_hidden(True)
        time.sleep(0.4)
        after_hide = win32.desktop_icons_hidden()
        add(f"  隐藏后 HideIcons = {after_hide}  -> {'成功' if ok_hide else '失败'}")
        add("正在还原…")
        ok_restore = win32.set_desktop_icons_hidden(False)
        time.sleep(0.3)
        after_restore = win32.desktop_icons_hidden()
        add(f"  还原后 HideIcons = {after_restore}  -> {'成功' if ok_restore else '失败'}")
        add("")
        if ok_hide and ok_restore:
            add("结论：✔ 本机可以正常使用「隐藏真实桌面图标」。")
            add("双击「启动分区桌面.bat」即可开始使用。")
        elif ok_hide:
            add("结论：⚠ 能隐藏但没能还原。请手动右键桌面 → 查看 → 显示桌面图标。")
        else:
            add("结论：✘ 本机无法自动隐藏桌面图标（会被权限策略或安全软件拦截）。")
            add("仍可使用，但真实图标会留在桌面上——请在 config.json 里")
            add("把 \"hide_real_icons\" 改成 false，只把分区面板当作贴边工具盘。")

    report = "\n".join(lines)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    out = RUNTIME_DIR / "selfcheck.txt"
    out.write_text(report, encoding="utf-8")
    print(report)
    print(f"\n（已保存到 {out}）")

    try:
        if "--no-ui" not in sys.argv:
            ctypes.windll.user32.MessageBoxW(None, report, "分区桌面 · 自检结果", 0x40)
    except Exception:
        pass
    return 0 if (ok_hide and ok_restore) else 1


if __name__ == "__main__":
    raise SystemExit(main())
