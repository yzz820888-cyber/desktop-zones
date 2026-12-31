"""几何与材质自检：不依赖 GUI 交互，纯像素断言。"""
import sys as _sys_move
from pathlib import Path as _Path_move
_sys_move.path.insert(0, str(_Path_move(__file__).resolve().parent.parent))
import sys
sys.path.insert(0, ".")
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

from zones.glass import GlassStyle, compose_glass, make_shadow, squircle_path

img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
p.fillPath(squircle_path(QRectF(0, 0, 200, 200), 40), QColor(255, 255, 255))
p.end()

covered = sum(1 for y in range(200) for x in range(200) if img.pixelColor(x, y).alpha() > 128)
print("covered ratio %.4f (squircle expect ~0.96)" % (covered / 40000))
for name, (x, y) in {"corner_tl": (1, 1), "corner_tr": (198, 1), "edge_top": (100, 1),
                     "edge_left": (1, 100), "center": (100, 100), "in_tl": (12, 12)}.items():
    print(" ", name, img.pixelColor(x, y).alpha())

# 玻璃：四角必须透明（圆角生效），中心必须不透明
back = QImage(QSize(520, 300), QImage.Format_RGB32)
back.fill(QColor(120, 90, 60))
glass = compose_glass(back, QSize(520, 300), dark=True)
print("glass size", glass.width(), glass.height(), "dpr", glass.devicePixelRatio())
for name, (x, y) in {"corner(0,0)": (0, 0), "corner(519,0)": (519, 0),
                     "center": (260, 150), "edge_mid_top": (260, 0)}.items():
    print(" ", name, glass.pixelColor(x, y).getRgb())

sh = make_shadow(QSize(520, 300))
print("shadow size", sh.width(), sh.height(), "alpha at center", sh.pixelColor(sh.width() // 2, sh.height() // 2).alpha())
print("shadow alpha at corner", sh.pixelColor(2, 2).alpha())
