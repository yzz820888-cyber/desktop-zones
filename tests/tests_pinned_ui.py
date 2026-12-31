"""置顶专区的端到端测试：右键「加入置顶专区」背后的整条链路。

不用真实 config.json（会写到临时目录），也不动任何桌面文件。
验证：加入 -> 配置落盘 -> 面板条目刷新 -> 从置顶移除 -> 再次刷新。
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones import win32
from zones.app import ZonesApp
from zones.config import Config

FAILS = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_pinui_"))
    atexit.register(shutil.rmtree, tmp, True)   # 跑完自己收拾，别在盘上留垃圾
    cfg_path = tmp / "config.json"

    z = ZonesApp(app, hide_icons=False)
    z._poll.stop()
    z._watcher.stop()
    z._refresh_timer.stop()

    # 换成临时配置，避免污染真实 config.json
    z.cfg = Config.load(cfg_path)
    # 窗口对象持有的是旧 Config 里的 ZoneConfig 实例，换配置后必须重新指向，
    # 否则 _pin_path 写进新 Config、面板却还在读旧对象（真实运行里两者同源，不会分叉）。
    by_id = {zc.id: zc for zc in z.cfg.zones}
    for st in z.states:
        st.win.cfg = by_id.get(st.win.cfg.id, st.win.cfg)
        st.win.reload_entries()      # 构造时读的是真实配置，换配置后必须重读
    written = []
    z.cfg.save = lambda p=cfg_path: (Config.save(z.cfg, p), written.append(p))[0]

    # 真实桌面上取一个应用项来"置顶"（只读取路径，不复制）
    items = win32.list_desktop_items()
    apps = [i for i in items if not i.is_dir]
    if not apps:
        print("  skip  桌面没有可测条目")
        return 0
    target = apps[0].path

    pinned_wins = [s.win for s in z.states if s.win.cfg.source == "pinned"]
    check("启动时存在置顶窗口", len(pinned_wins) == 1, f"n={len(pinned_wins)}")
    pw = pinned_wins[0]
    check("置顶初始为空", pw.entries == [])

    # 1. 加入
    z._pin_path(target)
    check("置顶后有条目", len(pw.entries) == 1, f"n={len(pw.entries)}")
    check("条目路径正确", pw.entries and pw.entries[0].path == target)
    check("配置已落盘", len(written) == 1, f"writes={len(written)}")
    import json
    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    saved_paths = [p for zc in saved["zones"] if zc.get("source") == "pinned"
                   for p in zc.get("paths", [])]
    check("落盘内容含该路径", target in saved_paths, str(saved_paths))
    check("文件仍是原文件（没被移动/复制）", os.path.exists(target))
    check("镜像数没增加", len(win32.list_desktop_items()) == len(items),
          f"{len(items)} -> {len(win32.list_desktop_items())}")

    # 2. 重复加入
    z._pin_path(target)
    check("重复加入不新增", len(pw.entries) == 1, f"n={len(pw.entries)}")

    # 3. 再次加入第二个
    if len(apps) > 1:
        second = apps[1].path
        z._pin_path(second)
        check("第二个加在末尾", [e.path for e in pw.entries] == [target, second],
              str([e.path for e in pw.entries]))
    else:
        second = None

    # 4. 移除
    z._unpin_path(target)
    paths = [e.path for e in pw.entries]
    check("移除后不再包含", target not in paths, str(paths))
    if second:
        check("其它置顶项保留", second in paths, str(paths))

    # 5. 面板几何随条目数变化后仍然有效
    pw._compute_geometry()
    r = pw.panel_global_rect()
    check("几何在屏幕内", r.width() > 0 and r.height() > 0 and r.x() >= 0 and r.y() >= 0,
          f"{r.x()},{r.y()} {r.width()}x{r.height()}")
    check("置顶区锚在右上角", pw.cfg.anchor == "top-right")

    z.shutdown()
    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
