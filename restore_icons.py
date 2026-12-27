"""把系统桌面图标恢复成"显示"。

为什么单独有这个脚本：开发/自动化环境里的进程是 Low 完整性级别，
向 Explorer 发消息、写注册表都会被系统拒绝（ACCESS_DENIED）。
只有你**双击运行**的时候，进程才是正常权限，才能真正把图标放回来。

用法：双击 恢复桌面图标.bat，或在 cmd 里跑：
    .venv\\Scripts\\python.exe restore_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from zones import win32
from zones.config import RUNTIME_DIR


def main() -> int:
    before = win32.desktop_icons_hidden()
    print(f"当前 HideIcons = {before}")

    ok = win32.set_desktop_icons_hidden(False)
    win32.refresh_desktop()
    after = win32.desktop_icons_hidden()

    print(f"尝试恢复 -> {ok}")
    print(f"现在 HideIcons = {after}")

    if after is False:
        # 正常路径：图标应该已经回来了
        try:
            RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
            state = RUNTIME_DIR / "state.json"
            if state.exists():
                state.unlink()
        except OSError:
            pass
        print("OK：桌面图标已恢复显示。")
        print("（顺手清掉了残留的崩溃标记，下次启动不会再尝试还原。）")
        return 0

    print()
    print("自动恢复没成功。请手动操作，两步就好：")
    print("  1. 在桌面空白处点右键")
    print("  2. 选「查看」→ 勾上「显示桌面图标」")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
