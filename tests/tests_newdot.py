"""「新到小点」与「按时间 / 按名称排序」的验证。

用户要求（m05929）：
1. 还没打开过的新添加图标，右下角加个小点；打开过一次就取消。
2. 每个分区有"按时间排 / 按名称排"开关；按时间排时新添加的图标排在末尾。

为什么不用文件的 last access time：本机
`fsutil behavior query disablelastaccess` 返回 `2 (System Managed, Disabled)`，
Windows 根本不维护访问时间。所以 `zones/seen.py` 自己记一份 runtime/seen.json。

全部数值断言，不截图、不依赖真实桌面内容被改动：
- SeenStore 的判定（首次播种 / 新条目 / 打开后消失 / 文件被替换 / 落盘往返）
- read_entries_ex 里按时间排序是**升序**（新的在后面），按名称是字典序
- 小点只画在"新且存在"的条目上（用 _paint_page 的绘制调用记录验证）
- activate_index 打开成功后才 mark_opened；失败保留小点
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
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
app.setQuitOnLastWindowClosed(False)

from zones import panel as P
from zones.config import Config, ZoneConfig
from zones.panel import IconEntry, read_entries_ex
from zones.seen import SeenStore

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        FAILS.append(name)


def touch(folder: Path, name: str, mtime: float | None = None) -> str:
    p = folder / name
    p.write_text("x", encoding="utf-8")
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return str(p)


def make_zone(folder: Path, sort: str = "name") -> ZoneConfig:
    return ZoneConfig(id="t", title="T", source="folder", folder=str(folder),
                      sort=sort, columns=4, label_mode="always")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zones_newdot_"))
    atexit.register(shutil.rmtree, tmp, True)   # 跑完自己收拾，别在盘上留垃圾
    store_path = tmp / "seen.json"

    # ------------------------------------------------------------ 1. 播种
    print("[1] SeenStore：首次运行把已有条目登记成老")
    store = SeenStore(store_path)
    folder = tmp / "desk"
    folder.mkdir()
    old1 = touch(folder, "a.txt", mtime=time.time() - 86400)
    old2 = touch(folder, "b.txt", mtime=time.time() - 3600)
    check("未播种时 seeded=False", not store.seeded)
    check("未播种时 is_new 一律 False", store.is_new(old1) is False)
    # baseline 明确早于后面新建文件的时间，避免 Windows 上 time.time() 颗粒度
    # 让 seed 和首次 is_new 落在同一 tick 里，把新文件误当老条目。
    check("seed 返回 True（真的写了盘）", store.seed([old1, old2], now=time.time() - 5.0) is True)
    check("播种后 seeded=True", store.seeded)
    check("播种后旧条目不是新的", store.is_new(old1) is False and store.is_new(old2) is False)
    check("seen.json 已落盘", store_path.exists())
    check("再 seed 一次是空操作", store.seed([old1]) is False)

    # ------------------------------------------------------------ 2. 新条目
    print("\n[2] 新出现的东西 → 小点；打开一次 → 消失")
    fresh = touch(folder, "fresh.pdf", mtime=time.time())
    check("刚放进去的文件 is_new=True", store.is_new(fresh) is True)
    check("同一文件再问一次仍是新的（还没打开）", store.is_new(fresh) is True)
    store.mark_opened(fresh)
    check("打开过之后 is_new=False", store.is_new(fresh) is False)
    check("打开记录写进了 opened", str(Path(fresh).resolve()).lower().replace("/", "\\")
          in {k.replace("/", "\\") for k in store.opened} or bool(store.opened))

    print("\n[3] 文件被同名替换（mtime 变新）→ 小点重新出现")
    time.sleep(0.01)
    os.utime(fresh, (time.time() + 5, time.time() + 5))
    check("内容换了 → 又算新的", store.is_new(fresh) is True)

    print("\n[4] 存档往返：重新读盘后判定不变")
    store.flush()
    store2 = SeenStore(store_path)
    check("baseline 读回来一致", abs(store2.baseline - store.baseline) < 0.01)
    check("known 条数一致", len(store2.known) == len(store.known))
    check("opened 条数一致", len(store2.opened) == len(store.opened))

    print("\n[5] 坏文件不炸")
    bad = tmp / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    check("坏 JSON → 当成没播种", SeenStore(bad).seeded is False)
    weird = tmp / "weird.json"
    weird.write_text(json.dumps({"version": 1, "baseline": 5.0,
                                 "known": {"a": "oops", "b": 3}, "opened": [], "mtimes": 7}),
                     encoding="utf-8")
    s3 = SeenStore(weird)
    check("垃圾值逐项跳过、不抛异常", s3.baseline == 5.0 and isinstance(s3.known, dict))

    # ------------------------------------------------------------ 6. 排序
    print("\n[6] 按时间排 = 升序（新的在末尾）；按名称排 = 字典序")
    order_dir = tmp / "order"
    order_dir.mkdir()
    now = time.time()
    touch(order_dir, "zeta.txt", mtime=now - 3000)
    touch(order_dir, "alpha.txt", mtime=now - 2000)
    touch(order_dir, "mike.txt", mtime=now - 1000)

    # 换掉模块级的 SEEN（它读的是真实 runtime/seen.json，会随机器历史变化），
    # 用这一轮的临时存档，这样断言不依赖"这台机器之前跑过什么"。
    zone_seen = SeenStore(tmp / "zone_seen.json")
    zone_seen.seed([str(order_dir / n) for n in ("zeta.txt", "alpha.txt", "mike.txt")])
    real_seen = P.SEEN
    P.SEEN = zone_seen

    by_time, _ok, _t = read_entries_ex(make_zone(order_dir, "mtime"))
    names = [e.name for e in by_time]
    check("按时间：最老的在前", names[0] == "zeta.txt" and names[-1] == "mike.txt",
          " -> ".join(names))

    by_name, _ok, _t = read_entries_ex(make_zone(order_dir, "name"))
    n2 = [e.name for e in by_name]
    check("按名称：字典序", n2 == ["alpha.txt", "mike.txt", "zeta.txt"], " -> ".join(n2))

    # 新到的文件必须落在末尾，而不是插到最前面
    newest = touch(order_dir, "zzz_new.txt", mtime=now + 60)
    again, _ok, _t = read_entries_ex(make_zone(order_dir, "mtime"))
    check("按时间：新放进去的排在最后", [e.name for e in again][-1] == "zzz_new.txt",
          " -> ".join(e.name for e in again))
    tagged = {e.name: e.is_new for e in again}
    check("按时间：新到的那条被标成 is_new", tagged.pop("zzz_new.txt", None) is True)
    check("按时间：老条目都不是 is_new", not any(tagged.values()), str(tagged))
    P.SEEN = real_seen

    # ------------------------------------------------------------ 7. 绘制
    print("\n[7] 小点只画在 is_new 的格子上")
    cfg = Config.load()
    zc = [z for z in cfg.zones if z.id == "apps"][0]
    w = P.ZoneWindow(zc, cfg)
    w.entries = [
        IconEntry(name="new1", path="C:/x/new1.lnk", is_dir=False, is_new=True),
        IconEntry(name="old1", path="C:/x/old1.lnk", is_dir=False, is_new=False),
        IconEntry(name="gone", path="C:/x/gone.lnk", is_dir=False, exists=False, is_new=True),
    ]
    w.entries_total = 3
    w.dark = True
    w.spring.value = 1.0
    w.spring.target = 1.0
    w._compute_geometry()

    dots: list[tuple[float, float]] = []
    real_ellipse = QPainter.drawEllipse

    def spy(self, *args):
        # drawEllipse(QPointF, rx, ry)
        if len(args) == 3 and isinstance(args[0], QPointF):
            dots.append((args[0].x(), args[0].y()))
        return real_ellipse(self, *args)

    img = QImage(w.width(), w.height(), QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor(0, 0, 0, 0))
    QPainter.drawEllipse = spy
    try:
        p = QPainter(img)
        w._paint_content(p, QRectF(P.SHADOW_PAD, P.SHADOW_PAD,
                                   w._panel_rect.width(), w._panel_rect.height()), 1.0)
        p.end()
    finally:
        QPainter.drawEllipse = real_ellipse

    # 每个小点画两个椭圆（光晕 + 实心），所以 1 个"新"格子 = 2 次 drawEllipse
    check("3 格里只有 1 个新条目 → 2 个椭圆（光晕+实心）", len(dots) == 2, f"got {len(dots)}")
    if dots:
        cw, ch = w._cell_size()
        cx0 = P.SHADOW_PAD + P.PAD + cw / 2
        check("小点落在第一格（新条目）而不是第二格",
              abs(dots[0][0] - cx0) < cw / 2, f"x={dots[0][0]:.1f} vs {cx0:.1f}")

    # ------------------------------------------------------------ 8. 打开即消点
    print("\n[8] activate_index 成功后小点消失；失败则保留")
    calls: list[str] = []
    real_start = os.startfile

    def fake_start(path, *a, **k):
        calls.append(path)

    marked: list[str] = []
    real_mark = P.SEEN.mark_opened
    P.SEEN.mark_opened = lambda path, now=None: marked.append(path)
    os.startfile = fake_start
    try:
        w.activate_index(0)
        check("打开成功 → 记了 opened", marked == ["C:/x/new1.lnk"], str(marked))
        check("内存里的 is_new 被清掉", w.entries[0].is_new is False)

        marked.clear()

        def boom(path, *a, **k):
            raise OSError("nope")

        os.startfile = boom
        w.entries[1].is_new = True
        w.activate_index(1)
        check("打开失败 → 不记 opened（小点留着）", marked == [], str(marked))
        check("打开失败 → is_new 仍是 True", w.entries[1].is_new is True)
    finally:
        os.startfile = real_start
        P.SEEN.mark_opened = real_mark

    # ------------------------------------------- 8b. 排序开关的三条暗礁
    # 这三条都是"点了没反应 / 拖了没反应"的真实事故，单看代码都像是对的。
    print("\n[8b] 排序开关：换回按名称要清 order、置顶拖拽要转 manual")
    import zones.app as A

    so = tmp / "sort_order"
    so.mkdir()
    for i, nm in enumerate(("c.txt", "a.txt", "b.txt")):
        touch(so, nm, mtime=time.time() - 100 + i)
    zs = make_zone(so, "name")
    cfg3 = Config(zones=[zs])
    cfg3.save = lambda *a, **k: None
    ws = P.ZoneWindow(zs, cfg3)

    ws.cfg.order = [str(so / "b.txt"), str(so / "a.txt"), str(so / "c.txt")]
    holder = A.ZonesApp.__new__(A.ZonesApp)
    holder.cfg = cfg3
    holder._set_sort(ws, "name")
    check("点「按名称」时把手工 order 清掉", ws.cfg.order == [], str(ws.cfg.order))
    check("清掉之后真的按名字排了",
          [e.name for e in read_entries_ex(ws.cfg)[0]] == ["a.txt", "b.txt", "c.txt"])

    zp = ZoneConfig(id="p", title="P", source="pinned", kind="all",
                    paths=["C:/x/1.lnk", "C:/x/2.lnk"], sort="name", columns=2)
    wp = P.ZoneWindow(zp, cfg3)
    holder._reorder(wp, ["C:/x/2.lnk", "C:/x/1.lnk"])
    check("置顶区拖过之后 sort 变 manual", wp.cfg.sort == "manual", wp.cfg.sort)
    check("置顶区 paths 记下了拖拽顺序", wp.cfg.paths == ["C:/x/2.lnk", "C:/x/1.lnk"])

    # 菜单项：拖过的普通区也要有「我拖的顺序」可退回
    zs.order = ["C:/x/a.lnk"]
    labels = [k for k, _ in P.sort_options(zs)]
    check("普通区拖过之后菜单才出现「我拖的顺序」", "manual" in labels, str(labels))
    zs.order = []
    check("没拖过的普通区不给「我拖的顺序」", "manual" not in [k for k, _ in P.sort_options(zs)])
    check("置顶区永远有「我拖的顺序」",
          "manual" in [k for k, _ in P.sort_options(zp)])

    # ------------------------------------------------------------ 9. 配置
    print("\n[9] sort 字段读写与校验")
    z = make_zone(tmp, "mtime")
    cfg2 = Config(zones=[z])
    saved = tmp / "cfg.json"
    cfg2.save(saved)
    raw = json.loads(saved.read_text(encoding="utf-8"))
    check("sort=mtime 写进 config.json", raw["zones"][0]["sort"] == "mtime")
    back = Config.load(saved)
    check("读回来还是 mtime", back.zones[0].sort == "mtime")
    bad_cfg = tmp / "bad_cfg.json"
    bad_cfg.write_text(json.dumps({"version": 2, "zones": [
        {"id": "x", "title": "X", "sort": "nonsense"}]}), encoding="utf-8")
    check("非法 sort 回落到 name", Config.load(bad_cfg).zones[0].sort == "name")

    print()
    if FAILS:
        print("RESULT: FAILED", len(FAILS), "->", FAILS)
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
