"""图标提取自检：把桌面所有图标排成一张图，检查分辨率和是否糊。"""
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))
import sys
from pathlib import Path
sys.path.insert(0, ".")
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)
from zones import win32

items = win32.list_desktop_items()
print("items:", len(items))

cols, cell = 8, 140
rows = (len(items) + cols - 1) // cols
sheet = QImage(cols * cell, rows * cell, QImage.Format_ARGB32_Premultiplied)
sheet.fill(QColor(58, 58, 64))

p = QPainter(sheet)
p.setRenderHint(QPainter.SmoothPixmapTransform)
stats = []
for i, it in enumerate(items):
    pm = win32.icon_pixmap(it.path, 128)
    stats.append((pm.width(), pm.height(), pm.isNull()))
    x = (i % cols) * cell
    y = (i // cols) * cell
    p.drawPixmap(x + 22, y + 14, pm.scaled(96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation))
p.end()

sizes = sorted({(w, h) for w, h, n in stats})
print("icon px sizes returned:", sizes[:8], "nulls:", sum(1 for *_, n in stats if n))
out_dir = Path(__file__).resolve().parent.parent / "runtime"
out_dir.mkdir(exist_ok=True)
out_path = out_dir / "icon_sheet.png"
sheet.save(str(out_path))
print("saved", out_path, sheet.width(), sheet.height())

# ---- 小图贴大画布的图标：实心部分不能小得离谱 ------------------------------
# 无畏契约/Aimlabs/Cloudflare 的原生图只有 48px 一档，Shell 会把它贴在 128 画布
# 正中再补一圈淡边框；直接整张等比缩到 52 时图案只剩 ~19px。这里检查裁边之后
# 每个"启动器"图标在格子里都接近满格。文档/文件夹图标天生带纸边留白，不在此列。
from zones.panel import ICONS

SIDE = 52
LAUNCHER = (".lnk", ".url", ".exe")


def _span(img, thr):
    """alpha >= thr 的像素外接框的长边占整张图的比例（0~1）。"""
    w, h = img.width(), img.height()
    xs, ys = [], []
    for y in range(h):
        for x in range(w):
            if img.pixelColor(x, y).alpha() >= thr:
                xs.append(x)
                ys.append(y)
    if not xs:
        return 0.0
    # 取长边：图标可以是扁的（Cloudflare 52×23）、也可以是竖的（WorkBuddy
    # 39×52），长边撑满格子就算"没被裁小"。只量宽度会把竖图标冤枉成 0.75。
    return max(max(xs) - min(xs) + 1, max(ys) - min(ys) + 1) / max(w, h)


bad = []
for it in items:
    if not it.path.lower().endswith(LAUNCHER):
        continue
    img = ICONS.scaled(it.path, SIDE).toImage().convertToFormat(QImage.Format_ARGB32)
    visible = _span(img, 16)   # 看得见的范围（含半透明羽边）
    solid = _span(img, 128)    # 实心核
    # 只量 alpha>=128 的"实心框"会冤枉羽化图标：Codex (Prism) 的月亮 logo 边缘
    # 一路渐隐，实心核 0.788 看着像"小"，可见范围其实 0.865 铺满格子 —— 这是
    # 作者画的软边，不是我们的裁边没干活。所以量两把尺：
    #   visible < 0.85          → 整体确实被缩小了；
    #   solid < 0.8 * visible   → 靠一圈淡边框撑数（48px 贴进 128 画布没裁时
    #                             visible≈1.0、solid 只有 0.38，照样抓得住）。
    if visible < 0.85 or solid < 0.8 * visible:
        bad.append((it.name, round(visible, 3), round(solid, 3), ICONS.trimmed(it.path)))
print(f"icon fill @{SIDE}px: 不达标 {len(bad)} 个 {bad[:6]}  (阈值 可见>=0.85 且 实心>=0.8*可见，只查启动器)")

# ---- 白页占位图：不能进缓存，拿到真图之后要能自愈 --------------------------
# 启动那几毫秒里 Shell 可能对某个 .lnk 返回"未知文件"的白页图标；一旦被缓存住，
# 这张白块就会一直显示到下次重启（用户桌面上的 WorkBuddy 就是这么白了一整天）。
# 这里检查：白页能认出来、真图标不会误判、缓存不钉死白页、重问之后能换成真图。
import tempfile
from pathlib import Path

from PySide6.QtGui import QPixmap

from zones import panel as panel_mod

fails = []
tmp = Path(tempfile.mkdtemp(prefix="zones_icons_"))
try:
    unknown = tmp / "sample.zzz"
    unknown.write_bytes(b"not a real file")
    ph = win32.icon_pixmap(str(unknown), 128)
    if not panel_mod._is_placeholder(ph):
        fails.append("白页没被认出来")

    launchers = [it for it in items if it.path.lower().endswith(LAUNCHER)]

    def _target_readable(path: str) -> bool:
        """快捷方式的目标 exe 读得到吗？

        本机的 .venv python 跑在 LOW 完整性级别，读不了 MSIX 包保护的安装目录
        （WorkBuddy 就在这种目录里）。那种情况下 Shell 只能给白页，**这不是
        误判**，所以这类条目要排除在"真图标不该被判白"的断言之外。
        """
        target = win32.resolve_shortcut(path)
        if not target:
            return True  # 解析不出目标就不是这里要管的情况
        try:
            return Path(target).exists()
        except OSError:
            return False

    wrong = [
        it.name
        for it in launchers
        if panel_mod._is_placeholder(win32.icon_pixmap(it.path, 128)) and _target_readable(it.path)
    ]
    if wrong:
        fails.append(f"真图标被误判成白页: {wrong[:3]}")
    skipped = [it.name for it in launchers if not _target_readable(it.path)]
    if skipped:
        print(f"       (跳过 {len(skipped)} 个目标读不到的快捷方式: {skipped[:3]})")

    # 第一次问 Shell 给白页、第二次给真图：缓存不能把白页钉死。
    real = win32.icon_pixmap(launchers[0].path, 128)
    calls = {"n": 0}

    def flaky(path, size=128):
        calls["n"] += 1
        return ph if calls["n"] <= 2 else real

    orig = panel_mod.win32.icon_pixmap
    panel_mod.win32.icon_pixmap = flaky
    try:
        cache = panel_mod.IconCache()
        cache.scaled("FAKE", SIDE)
        if not cache._retry:
            fails.append("白页路径没记下来，之后没人会重问")
        fixed = []
        for _ in range(4):
            fixed = cache.refresh_placeholders()
            if fixed:
                break
        if not fixed:
            fails.append("重问之后没换到真图标")
        if cache._retry:
            fails.append("换到真图之后还留着待重试记录")
        healed = cache.scaled("FAKE", SIDE)
        if healed.toImage() == ph.scaled(SIDE, SIDE, Qt.KeepAspectRatio,
                                         Qt.SmoothTransformation).toImage():
            fails.append("换到真图之后画出来还是白页")
    finally:
        panel_mod.win32.icon_pixmap = orig

    # 一直是白页（.txt 这类文件本来就该是白页）：先密集问 8 次，再退到 30 秒一次，
    # 关键是**不能把坏图钉死在缓存里**——以前的实现问 3 次就把 _retry 摘掉，
    # 坏图却留在 _raw 里，于是白块一直显示到重启（用户就是这样白了一整天）。
    calls2 = {"n": 0}

    def always_white(path, size=128):
        calls2["n"] += 1
        return ph

    orig = panel_mod.win32.icon_pixmap
    panel_mod.win32.icon_pixmap = always_white
    try:
        stuck = panel_mod.IconCache()
        stuck.scaled("ALWAYS_WHITE.lnk", SIDE)
        before = calls2["n"]
        for _ in range(9):
            stuck.refresh_placeholders()
        fast = calls2["n"] - before
        if fast < 8:
            fails.append(f"密集重问不足 8 次（{fast} 次）")
        if "ALWAYS_WHITE.lnk" not in stuck._retry:
            fails.append("一直拿不到真图就放弃了，坏图会钉死在缓存里")
        # 慢速阶段：刚问过，30 秒内不该再烧一次 8ms。
        frozen = calls2["n"]
        for _ in range(5):
            stuck.refresh_placeholders()
        if calls2["n"] != frozen:
            fails.append(f"退避没生效，30 秒内又问 {calls2['n'] - frozen} 次")
        # 面板重新弹出来时应该立刻再给一次机会（mark_due 把时间戳清零）。
        stuck.mark_due()
        stuck.refresh_placeholders()
        if calls2["n"] <= frozen:
            fails.append("mark_due() 之后没有立刻重问")
        if panel_mod._looks_bad(stuck.raw("ALWAYS_WHITE.lnk")) is False:
            fails.append("白页居然被当成好图了")
    finally:
        panel_mod.win32.icon_pixmap = orig
finally:
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

print("placeholder: 白页识别 / 真图标不误判 / 缓存不钉死 / 重问能自愈 ->",
      "OK" if not fails else fails)

# ---- 32px 兜底图：尺寸就是判据 -------------------------------------------
# COM 取图失败时 icon_pixmap 会退回 QFileIconProvider，而 Qt 的内置图标库
# 最大只有 32px。这张 32px 白页的近白占比只有 0.73，0.92 那条阈值抓不到，
# 一旦进缓存就永远显示白块（WorkBuddy 就是这样）。
from PySide6.QtGui import QPixmap as _QPixmap

fails2 = []
tiny = _QPixmap(32, 32)
tiny.fill(QColor(250, 250, 251))
if not panel_mod._looks_bad(tiny):
    fails2.append("32px 兜底图没被判成坏图标")
real_128 = win32.icon_pixmap(items[0].path, 128) if items else None
if real_128 is not None and not real_128.isNull() and real_128.width() >= 96:
    if panel_mod._looks_bad(real_128) and not panel_mod._is_placeholder(real_128):
        fails2.append("128px 的正常图被尺寸判据误伤了")

# ---- 快捷方式解析 / 打开所在位置 -----------------------------------------
from pathlib import Path as _Path

shortcuts = [it.path for it in items if it.path.lower().endswith((".lnk", ".url"))]
resolved = [(p, win32.resolve_shortcut(p)) for p in shortcuts]
def _exists(p: str) -> bool:
    try:
        return _Path(p).exists()
    except OSError:
        return False


ok_hits = [(p, t) for p, t in resolved if t and _exists(t)]
print(f"resolve_shortcut: {len(ok_hits)}/{len(shortcuts)} 个快捷方式解析到存在的目标",
      [(_Path(p).name, _Path(t).name) for p, t in ok_hits[:4]])
if shortcuts and not ok_hits:
    fails2.append("所有快捷方式都解析不出目标，resolve_shortcut 可能坏了")
if not hasattr(win32, "reveal_in_explorer"):
    fails2.append("win32 里没有 reveal_in_explorer")
else:
    # 不真的弹窗口：只确认对不存在的路径不抛异常、如实返回 False
    if win32.reveal_in_explorer(str(tmp / "no_such_dir" / "no_such.exe")):
        fails2.append("对不存在的路径 reveal_in_explorer 返回了 True")
    src = open("zones/panel.py", encoding="utf-8").read()
    src2 = open("zones/search.py", encoding="utf-8").read()
    if "subprocess.Popen" in src or "subprocess.Popen" in src2:
        fails2.append("还有地方在用 subprocess.Popen 起 explorer（子进程会加载错版本 DLL）")

print("fallback: 32px 兜底可判 / 快捷方式可解析 / 不再用 Popen 起 explorer ->",
      "OK" if not fails2 else fails2)

# ---- 白页时改问快捷方式的目标 ---------------------------------------------
# Shell 有时对 .lnk 直接返回一张"未知文件"白页（尺寸可能是 128，也可能缩成
# 32），内容全是白的。这时不该记一笔重试就完事，而应该马上去问快捷方式指向
# 的 exe —— 用户桌面上的 WorkBuddy 就是这么白了整整一个会话。
fails3 = []
def _usable_target(p):
    t = win32.resolve_shortcut(p)
    return bool(t) and _Path(t).exists() and _Path(t).name.lower() not in ("explorer.exe", "rundll32.exe")

lnk = next((it for it in launchers if it.path.lower().endswith(".lnk") and _usable_target(it.path)), None)
if lnk is None:
    fails3.append("桌面上没有能解析目标的 .lnk，测不了目标兜底")
else:
    tgt = win32.icon_for_target(lnk.path, 128)
    if tgt is None or tgt.isNull():
        fails3.append("icon_for_target 没给出目标图标")
    if win32.icon_for_target(str(tmp / "sample.zzz"), 128) is not None:
        fails3.append("非快捷方式也走了目标兜底")

    orig_ip = panel_mod.win32.icon_pixmap

    def only_this_white(path, size=128, _depth=0):
        if path == lnk.path:
            return ph
        return orig_ip(path, size, _depth)

    panel_mod.win32.icon_pixmap = only_this_white
    try:
        rescued = panel_mod.IconCache()
        got = rescued.raw(lnk.path)
        if panel_mod._looks_bad(got):
            fails3.append("目标兜底没生效，.lnk 的白页被留下来了")
        if lnk.path in rescued._retry:
            fails3.append("目标兜底成功之后还记着重试")
    finally:
        panel_mod.win32.icon_pixmap = orig_ip

print("target: 白页改问快捷方式目标 ->", "OK" if not fails3 else fails3)

# ---- 面板弹出来之前：把这一屏取坏的启动器图标当场补一次 --------------------
fails4 = []
if lnk is None:
    fails4.append("没有可用快捷方式，测不了 heal")
else:
    heal_cache = panel_mod.IconCache()
    key = (lnk.path, heal_cache._stamp(lnk.path))
    heal_cache._raw[key] = ph
    heal_cache._retry[lnk.path] = 3
    got = heal_cache.heal([lnk.path])
    if got != [lnk.path]:
        fails4.append(f"heal 没补上（{got}）")
    if panel_mod._looks_bad(heal_cache.raw(lnk.path)):
        fails4.append("heal 之后画出来还是坏图")
    if lnk.path in heal_cache._retry:
        fails4.append("heal 之后还留着待重试记录")
    # 正常图不该被碰（也就不会白花一次取图）
    good_cache = panel_mod.IconCache()
    good_cache._raw[(lnk.path, good_cache._stamp(lnk.path))] = tgt
    if good_cache.heal([lnk.path]):
        fails4.append("好图也被 heal 动过了")
    # 非启动器一律跳过
    doc_cache = panel_mod.IconCache()
    doc_cache._raw[("x.txt", 0.0)] = ph
    if doc_cache.heal(["x.txt"]):
        fails4.append("heal 动了非启动器")

print("heal: 弹面板前补坏图标 ->", "OK" if not fails4 else fails4)
print("RESULT:", "ALL PASS" if not bad and not fails and not fails2 and not fails3 and not fails4 else f"{len(bad) + len(fails) + len(fails2) + len(fails3) + len(fails4)} FAILED")
