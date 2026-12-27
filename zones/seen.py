"""记住"哪些图标是新出现的、哪些已经打开过"。

为什么必须自己记：Windows 默认不维护 last access time
（`fsutil behavior query disablelastaccess` 返回 `2 (System Managed, Disabled)`），
所以"这个文件打开过没有"从文件系统里读不到，只能自己存一份。

为什么存在 runtime/seen.json 而不是 config.json：
它每出现一个新文件就会变一次，是运行时状态；config.json 是给人手改的，
混在一起会让"配置被我改乱了"这类问题变得难查。

第一版（第一次运行、文件还不存在）会把当时已有的条目全部记为"老"。
否则一启动满屏小点，"新到"就失去意义了——用户要的是"我新放的东西"。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .config import RUNTIME_DIR

SEEN_PATH = RUNTIME_DIR / "seen.json"


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


class SeenStore:
    """`known` = 第一次看见这条路径的时间，`opened` = 最后一次打开的时间。

    判定"新到"：`known > baseline`（是程序跑起来之后才出现的）且
    `opened < known`（出现之后还没被打开过）。打开一次就把 opened 推到当下，
    小点自然消失；文件被替换（mtime 变新）会重新记一次 known，小点会再出现。
    """

    def __init__(self, path: Path = SEEN_PATH):
        self.path = Path(path)
        self.baseline = 0.0          # 首次运行的时间戳；known <= baseline 的都是"老"条目
        self.known: dict[str, float] = {}
        self.opened: dict[str, float] = {}
        self.mtimes: dict[str, float] = {}
        self._dirty = False
        self.load()

    # ---------------------------------------------------------------- 读写
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if not isinstance(raw, dict) or raw.get("version") != 1:
            self.baseline = 0.0
            self.known, self.opened, self.mtimes = {}, {}, {}
            return

        def floats(value) -> dict[str, float]:
            if not isinstance(value, dict):
                return {}
            out: dict[str, float] = {}
            for k, v in value.items():
                try:
                    out[str(k)] = float(v)
                except (TypeError, ValueError):
                    continue
            return out

        self.baseline = float(raw.get("baseline") or 0.0)
        self.known = floats(raw.get("known"))
        self.opened = floats(raw.get("opened"))
        self.mtimes = floats(raw.get("mtimes"))

    def save(self) -> None:
        data = {
            "version": 1,
            "baseline": round(self.baseline, 3),
            "known": {k: round(v, 3) for k, v in self.known.items()},
            "opened": {k: round(v, 3) for k, v in self.opened.items()},
            "mtimes": {k: round(v, 3) for k, v in self.mtimes.items()},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            self._dirty = False
        except OSError:
            pass              # 记不下来就退化成"没有小点"，绝不能因此让面板起不来

    # ---------------------------------------------------------------- 对外
    @property
    def seeded(self) -> bool:
        return self.baseline > 0.0

    def seed(self, paths, now: float | None = None) -> bool:
        """第一次运行时把现有条目登记成"老"。返回是否真的写了盘。

        只在没有 baseline 时生效；之后调用是空操作，不会把新文件刷成"老"。
        """
        if self.seeded:
            return False
        now = time.time() if now is None else float(now)
        self.baseline = now
        for p in paths:
            key = _key(p)
            self.known.setdefault(key, now)
            self.mtimes.setdefault(key, self._mtime(p))
        self._dirty = True
        self.save()
        return True

    def is_new(self, path: str, save: bool = True) -> bool:
        """该图标是不是"新到、还没打开过"。未播种时一律返回 False。

        `save=False` 给批量扫描用：一次列表里有几十个新条目时，
        逐个写盘会把一次重扫拖成几十次 I/O，攒到最后写一次就够了。
        """
        if not self.seeded:
            return False
        key = _key(path)
        mtime = self._mtime(path)
        now = time.time()
        known = self.known.get(key)
        if known is None:
            self.known[key] = now
            self.mtimes[key] = mtime
            self._dirty = True
            if save:
                self.save()
            return True
        # 同名同路径但内容换了（mtime 变新）：当成又新到了一回
        if mtime > self.mtimes.get(key, 0.0) + 1.0:
            self.known[key] = now
            self.mtimes[key] = mtime
            self._dirty = True
            if save:
                self.save()
            return self.opened.get(key, 0.0) < now
        if known <= self.baseline + 1e-6:
            return False                     # 开天辟地就在的老条目
        return self.opened.get(key, 0.0) < known

    def flush(self) -> None:
        """把攒下的改动写一次盘（配合 is_new(save=False)）。"""
        if self._dirty:
            self.save()

    def mark_opened(self, path: str, now: float | None = None) -> None:
        key = _key(path)
        self.opened[key] = time.time() if now is None else float(now)
        self.known.setdefault(key, self.opened[key])
        self.mtimes.setdefault(key, self._mtime(path))
        self._dirty = True
        self.save()

    def reset(self) -> None:
        """清空（测试用，也让"想重新看一遍小点"变成一次可解释的操作）。"""
        self.baseline = 0.0
        self.known, self.opened, self.mtimes = {}, {}, {}
        self._dirty = True

    @staticmethod
    def _mtime(path: str) -> float:
        try:
            return os.stat(path).st_mtime
        except OSError:
            return 0.0


SEEN = SeenStore()
