"""版本号与分发链路的检查。

为什么值得单开一套：程序是要发给别人的，出了问题第一句总是"你装的是哪一版"。
版本号散成两处就会对不上（`--version` 说 1.1.0、exe 属性说 1.0.9），
所以这里盯死"唯一来源"这条约定。

覆盖：
1. `zones/version.py` 里的 `APP_VERSION` 形如 1.2.3，且 `APP_NAME` / `APP_ID` 有值
2. `main.py --version` 打印的正是它，且只打印这一行（不启动界面）
3. `README.md` 提到 `zones/version.py` 这个唯一来源
4. 托盘提示的文案里带版本号（`_update_tray_tip` 的拼法）
5. 升级时自动接管旧配置的链路（`test_adopt_previous_config`）
"""

from __future__ import annotations
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))

import re
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"  ok   {name}" + (f"   [{extra}]" if extra else ""))
    else:
        print(f"  FAIL {name}" + (f"   [{extra}]" if extra else ""))
        FAILS.append(name)


def test_adopt_previous_config() -> None:
    """升级到新文件夹时，新版应该自己把旧版的 config.json 捡回来。

    用户原话（m07213）："对方不能直接把旧的删掉 还要找到个东西手动放到新文件夹里？
    不懂电脑的人怎么办" —— 所以这条链路必须是自动的，测试就盯这一件事。
    """
    import json
    import shutil
    import tempfile
    from pathlib import Path

    from zones import config as config_mod

    root = Path(tempfile.mkdtemp(prefix="zones_adopt_"))
    try:
        # ---- 假的两代安装：parent/旧版/config.json、parent/新版/（空的）
        old = root / "分区桌面_旧"
        new = root / "分区桌面_新"
        old.mkdir()
        new.mkdir()
        old_cfg = old / "config.json"
        payload = {
            "version": 2,
            "theme": "dark",
            "zones": [{"id": "apps", "title": "我的应用", "source": "desktop",
                       "kind": "apps", "anchor": "left", "columns": 6,
                       "box_x": 10, "box_y": 20, "box_w": 300, "box_h": 400}],
        }
        old_cfg.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        # 旧版的"哪些图标点过"也该跟着过来，但日志不该
        (old / "runtime").mkdir()
        (old / "runtime" / "seen.json").write_text('{"version": 1}', encoding="utf-8")
        (old / "runtime" / "app.log").write_text("old log", encoding="utf-8")

        # 源码态不该乱捡（旁边可能是别的工程）：直接调接管函数，确认它不动手
        config_mod.ADOPTED_FROM = None
        config_mod._adopt_previous_config(new / "config.json")
        check("源码态不去旁边捡配置", not (new / "config.json").exists())
        check("源码态不记来源", config_mod.ADOPTED_FROM is None)

        # 打包态（sys.frozen）才真的接管
        had_frozen = hasattr(sys, "frozen")
        sys.frozen = True          # type: ignore[attr-defined]
        try:
            cfg = config_mod.Config.load(new / "config.json")
            check("新版第一次启动就捡到了旧配置", (new / "config.json").is_file())
            check("捡到的是那一份", config_mod.ADOPTED_FROM == old_cfg,
                  str(config_mod.ADOPTED_FROM))
            check("分区跟过来了（置顶区会按老规矩自动补一个）", len(cfg.zones) == 2,
                  str([z.id for z in cfg.zones]))
            check("分区名字跟过来了", cfg.zones[0].title == "我的应用", cfg.zones[0].title)
            check("拖动后的列数跟过来了", cfg.zones[0].columns == 6, str(cfg.zones[0].columns))
            check("编辑器画的框跟过来了",
                  (cfg.zones[0].box_x, cfg.zones[0].box_y, cfg.zones[0].box_w, cfg.zones[0].box_h)
                  == (10, 20, 300, 400))
            check("「哪些图标点过」也跟过来了", (new / "runtime" / "seen.json").is_file())
            check("旧日志不跟着搬", not (new / "runtime" / "app.log").exists())
        finally:
            if not had_frozen:
                try:
                    del sys.frozen      # type: ignore[attr-defined]
                except AttributeError:
                    pass

        # ---- 已经有配置时绝不覆盖（第二次启动、或用户自己拷了一份）
        config_mod.ADOPTED_FROM = None
        mine = {"version": 2, "theme": "light", "zones": [{"id": "only", "title": "我自己"}]}
        (new / "config.json").write_text(json.dumps(mine, ensure_ascii=False), encoding="utf-8")
        had_frozen = hasattr(sys, "frozen")
        sys.frozen = True          # type: ignore[attr-defined]
        try:
            cfg2 = config_mod.Config.load(new / "config.json")
        finally:
            if not had_frozen:
                try:
                    del sys.frozen      # type: ignore[attr-defined]
                except AttributeError:
                    pass
        check("已有配置时不去捡旧的", config_mod.ADOPTED_FROM is None)
        check("已有配置原样读回", cfg2.zones and cfg2.zones[0].title == "我自己")

        # ---- 兄弟文件夹里最新写的那份优先（用户真正在用的是它）
        mid = root / "分区桌面_中间版"
        mid.mkdir()
        import os as _os
        import time as _time
        newer = {"version": 2, "zones": [{"id": "x", "title": "更新的"}]}
        (mid / "config.json").write_text(json.dumps(newer, ensure_ascii=False), encoding="utf-8")
        stamp = _time.time() + 60
        _os.utime(mid / "config.json", (stamp, stamp))
        third = root / "分区桌面_第三份"
        third.mkdir()
        picked = config_mod.find_previous_config(third / "config.json")
        check("挑修改时间最新的那份", picked == mid / "config.json", str(picked))

        # ---- 不相干的 config.json（没有 zones）不认
        junk = root / "别的程序"
        junk.mkdir()
        (junk / "config.json").write_text('{"name": "not ours"}', encoding="utf-8")
        fourth = root / "分区桌面_第四份"
        fourth.mkdir()
        picked2 = config_mod.find_previous_config(fourth / "config.json")
        check("不捡没有 zones 的 config.json", picked2 == mid / "config.json", str(picked2))
    finally:
        config_mod.ADOPTED_FROM = None
        shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    from zones.version import APP_ID, APP_NAME, APP_VERSION

    print("[1] 版本号本身")
    check("版本号形如 1.2.3", bool(re.fullmatch(r"\d+\.\d+\.\d+", APP_VERSION)), APP_VERSION)
    check("程序名非空", bool(APP_NAME.strip()), APP_NAME)
    check("单实例 ID 非空", bool(APP_ID.strip()), APP_ID)

    print("[2] main.py --version")
    out = subprocess.run(
        [sys.executable, str(APP / "main.py"), "--version"],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    lines = [ln for ln in out.stdout.splitlines() if ln.strip()]
    check("退出码为 0", out.returncode == 0, str(out.returncode))
    check("打印的就是那个版本号", lines == [APP_VERSION], repr(lines))

    print("[3] README 提到版本号唯一来源")
    readme = APP / "README.md"
    body = readme.read_text(encoding="utf-8-sig") if readme.is_file() else ""
    check("README 提到 zones/version.py 这个唯一来源", "zones/version.py" in body)

    print("[4] 托盘提示")
    app_src = (APP / "zones" / "app.py").read_text(encoding="utf-8")
    check("托盘提示里拼了版本号", 'tip = f"分区桌面 {APP_VERSION}"' in app_src)
    check("托盘菜单有「关于」", "关于　" in app_src and "_show_about" in app_src)

    print("[5] 升级时自动接管旧配置")
    test_adopt_previous_config()

    print()
    if FAILS:
        print(f"RESULT: {len(FAILS)} FAILED -> {FAILS}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
