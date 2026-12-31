"""置顶专区的测试：配置读写 + 条目解析 + 失效路径处理。

不碰真实 config.json（用临时文件），也不碰任何桌面文件。
"""
from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

from zones.config import Config, ZoneConfig
from zones.panel import read_entries

app = QApplication.instance() or QApplication([])

FAILS = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_pin_"))
    atexit.register(shutil.rmtree, tmp, True)   # 跑完自己收拾，别在盘上留垃圾
    cfg_path = tmp / "config.json"

    # 1. 默认配置里有置顶区，锚在右上角，source=pinned
    cfg = Config.load(cfg_path)
    check("默认含 pinned 区", any(z.source == "pinned" for z in cfg.zones))
    pz = cfg.pinned_zone()
    check("pinned 在右上角", pz is not None and pz.anchor == "top-right",
          f"anchor={pz.anchor if pz else None}")
    check("四区不重叠锚点", [z.anchor for z in cfg.zones].count("top-right") == 1)

    # 2. 加入 / 去重 / 顺序
    a = str(tmp / "A.lnk")
    b = str(tmp / "B.exe")
    check("加入 A", cfg.add_to_pinned(a) is True)
    check("重复加入 A 返回 False", cfg.add_to_pinned(a) is False,
          "（大小写/斜杠不同也应视为同一个）")
    check("大小写变体视为重复", cfg.add_to_pinned(a.upper()) is False)
    check("加入 B", cfg.add_to_pinned(b) is True)
    check("顺序按加入先后", cfg.pinned_zone().paths == [a, b],
          f"paths={cfg.pinned_zone().paths}")
    check("没有复制任何文件", list(tmp.glob("*.lnk")) == [] and list(tmp.glob("*.exe")) == [])

    # 3. 存盘再读回
    cfg.save(cfg_path)
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    pinned_raw = [z for z in raw["zones"] if z["source"] == "pinned"]
    check("存盘写了 paths", len(pinned_raw) == 1 and len(pinned_raw[0]["paths"]) == 2)
    cfg2 = Config.load(cfg_path)
    check("读回后置顶项一致", cfg2.pinned_zone().paths == [a, b])

    # 4. 移除
    check("移除 A", cfg2.remove_from_pinned(a) is True)
    check("移除不存在的返回 False", cfg2.remove_from_pinned(a) is False)
    check("移除后只剩 B", cfg2.pinned_zone().paths == [b])

    # 5. read_entries：真文件 + 失效路径
    real_dir = tmp / "real_folder"
    real_dir.mkdir()
    real_file = tmp / "real.txt"
    real_file.write_text("x", encoding="utf-8")
    missing = str(tmp / "gone.lnk")
    cfg2.pinned_zone().paths = [str(real_dir), str(real_file), missing]
    entries, ok = read_entries(cfg2.pinned_zone())
    check("pinned 数据源可用", ok is True)
    check("三条都返回（失效项也有占位）", len(entries) == 3, f"n={len(entries)}")
    check("顺序保持 paths 顺序",
          [e.path for e in entries] == [str(real_dir), str(real_file), missing])
    check("目录被识别为 is_dir", entries[0].is_dir is True)
    check("文件不是目录", entries[1].is_dir is False)
    check("扩展名保留（非快捷方式）", entries[1].name == "real.txt", entries[1].name)
    check("失效项 exists=False", entries[2].exists is False)
    check("存活项 exists=True", entries[0].exists is True and entries[1].exists is True)

    # 6. 老配置（只有 3 个自动区）升级后自动补置顶，且不动原有区
    old = {
        "version": 2, "theme": "auto", "dwell_ms": 110, "grace_ms": 200,
        "open_on": "double", "hide_real_icons": True, "show_titles": True,
        "start_with_windows": False,
        "zones": [
            {"id": "apps", "title": "应用", "source": "desktop", "kind": "apps",
             "anchor": "top-left", "columns": 5, "margin": 12},
            {"id": "docs", "title": "资料", "source": "desktop", "kind": "docs",
             "anchor": "bottom-right", "columns": 4, "margin": 12},
        ],
    }
    old_path = tmp / "old.json"
    old_path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    cfg3 = Config.load(old_path)
    ids = [z.id for z in cfg3.zones]
    check("老配置补了 pinned", "pinned" in ids, f"ids={ids}")
    check("原有区顺序不变", ids[:1] == ["apps"] and ids[-1] == "docs", f"ids={ids}")
    check("补的 pinned 为空且不破坏配置", cfg3.pinned_zone().paths == [])

    # 7. 空 pinned 的 read_entries
    entries_empty, ok_empty = read_entries(ZoneConfig(id="p", title="置顶", source="pinned"))
    check("空置顶返回空列表且可用", entries_empty == [] and ok_empty is True)

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} -> {FAILS}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
