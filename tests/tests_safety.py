"""安全层单元测试：崩溃标记、基线尊重、失败不丢欠账。

这些用例不打真实桌面，全部用假的 win32.set_desktop_icons_hidden 替身，
所以可以反复跑。真正"能不能隐藏图标"只能在用户自己双击运行时验证。
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from zones import app as app_mod
from zones import win32
from zones.app import STATE_PATH, Safety

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


class FakeShell:
    """模拟系统：hidden 是真实状态，calls 记录我们发出的每次请求。"""

    def __init__(self, initial: bool = False, fail: bool = False):
        self.hidden = initial
        self.fail = fail
        self.calls: list[bool] = []

    def set_hidden(self, hidden: bool) -> bool:
        # 与真实实现一致：状态已经符合预期就直接返回 True，不发命令
        if self.hidden == hidden:
            return True
        self.calls.append(hidden)
        if self.fail:
            return False
        self.hidden = hidden
        return True

    def read(self):
        return self.hidden


def install(shell: FakeShell) -> None:
    win32.set_desktop_icons_hidden = lambda h: shell.set_hidden(h)   # type: ignore[assignment]
    win32.refresh_desktop = lambda: None                             # type: ignore[assignment]
    win32.desktop_icons_hidden = shell.read                          # type: ignore[assignment]


def reset_state() -> None:
    if STATE_PATH.exists():
        STATE_PATH.unlink()


# ---------------------------------------------------------------- 1
reset_state()
shell = FakeShell(initial=False)
install(shell)
s = Safety()
check("隐藏成功", s.set_hidden(True) is True and shell.hidden is True)
check("标记已写入", STATE_PATH.exists() and json.loads(STATE_PATH.read_text("utf-8"))["hidden"] is True)
s.restore()
check("退出后恢复图标", shell.hidden is False)
check("退出后标记清除", not STATE_PATH.exists())

# ---------------------------------------------------------------- 2
# 用户本来就隐藏了图标：我们不能"帮"他显示出来
reset_state()
shell = FakeShell(initial=True)
install(shell)
s = Safety()
s.set_hidden(True)
check("用户已隐藏时不重复发命令", shell.calls == [], f"calls={shell.calls}")
s.restore()
check("退出时不动用户的隐藏状态", shell.hidden is True)
s = Safety()
s.baseline_hidden = True
s.hidden_by_us = True
s.restore()
check("基线为隐藏时 restore 不强行显示", shell.hidden is True)

# ---------------------------------------------------------------- 3
# 隐藏失败：不能把状态记成"已隐藏"，否则退出时会去"恢复"一个没做过的事
reset_state()
shell = FakeShell(initial=False, fail=True)
install(shell)
s = Safety()
ok = s.set_hidden(True)
check("隐藏失败返回 False", ok is False)
check("失败后不写标记", not STATE_PATH.exists())
check("失败后 hidden_by_us 仍为 False", s.hidden_by_us is False)

# ---------------------------------------------------------------- 4
# 恢复失败：标记必须留着，下次启动继续还这笔账
reset_state()
shell = FakeShell(initial=False)
install(shell)
s = Safety()
s.set_hidden(True)
shell.fail = True
ok = s.restore()
check("恢复失败返回 False", ok is False)
check("恢复失败时保留崩溃标记", STATE_PATH.exists())
check("恢复失败标记 restore_failed", s.restore_failed is True)
shell.fail = False
s2 = Safety()
restored = s2.recover_from_crash()
check("下次启动自动补还", restored is True and shell.hidden is False)
check("补还后标记清除", not STATE_PATH.exists())

# ---------------------------------------------------------------- 5
# 崩溃恢复失败也不能删标记
reset_state()
STATE_PATH.write_text(json.dumps({"hidden": True, "pid": 0}), encoding="utf-8")
shell = FakeShell(initial=True, fail=True)
install(shell)
s = Safety()
check("崩溃恢复失败返回 False", s.recover_from_crash() is False)
check("崩溃恢复失败仍保留标记", STATE_PATH.exists())

# ---------------------------------------------------------------- 6
# 没有标记时启动不应该做任何事
reset_state()
shell = FakeShell(initial=False)
install(shell)
s = Safety()
check("无标记时不做恢复动作", s.recover_from_crash() is False and shell.calls == [])

# ---------------------------------------------------------------- 7
# 上次被强杀、图标卡在隐藏：标记里的 baseline 是 False，这次即使读到"当前已隐藏"，
# 也必须当成欠账而不是用户选择，否则退出时永远不会把图标放回来。
reset_state()
STATE_PATH.write_text(json.dumps({"hidden": True, "pid": 0, "baseline": False}), encoding="utf-8")
shell = FakeShell(initial=True, fail=True)
install(shell)
s = Safety()
s.recover_from_crash()          # Low IL 下会失败：保留欠账
check("恢复失败时记下欠账", s.pending_restore is True)
s.set_hidden(True)
check("有欠账时不把当前隐藏当成用户选择", s.baseline_hidden is False, f"baseline={s.baseline_hidden}")
check("有欠账时写标记仍带 baseline", json.loads(STATE_PATH.read_text("utf-8")).get("baseline") is False)
shell.fail = False
ok = s.restore()
check("欠账在退出时补还", ok is True and shell.hidden is False)

# ---------------------------------------------------------------- 8
# 用户本来就隐藏：标记里记 baseline=True，崩溃恢复不该擅自显示
reset_state()
STATE_PATH.write_text(json.dumps({"hidden": True, "pid": 0, "baseline": True}), encoding="utf-8")
shell = FakeShell(initial=True)
install(shell)
s = Safety()
ok = s.recover_from_crash()
check("基线为隐藏时崩溃恢复不动它", ok is True and shell.hidden is True and shell.calls == [])
check("基线为隐藏时不欠账", s.pending_restore is False)

# ---------------------------------------------------------------- 9
# 用户本来就隐藏：我们"接管"一个已经空着的桌面，不能被记成我们的功劳
reset_state()
shell = FakeShell(initial=True)
install(shell)
s = Safety()
check("基线隐藏时 set_hidden 仍返回成功", s.set_hidden(True) is True)
check("基线隐藏时不写崩溃标记", not STATE_PATH.exists())
check("基线隐藏时不算我们隐藏的", s.hidden_by_us is False)

reset_state()
failed = [n for n, ok, _ in RESULTS if not ok]
print(f"\nRESULT: {'ALL PASS' if not failed else 'FAILED: ' + ', '.join(failed)}")
raise SystemExit(0 if not failed else 1)
