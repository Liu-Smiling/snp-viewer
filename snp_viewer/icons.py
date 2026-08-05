"""Fluent / WinUI3 风格图标 —— 全部用 QPainter 绘制，无外部资源文件。"""
from PyQt5.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt5.QtGui import (QBrush, QColor, QIcon, QPainter, QPainterPath, QPen,
                         QPixmap)

_FG = QColor("#3b3b3b")      # 前景灰
_AC = QColor("#0067c0")      # 主题蓝
_OR = QColor("#d83b01")
_GN = QColor("#107c10")


def _stroke(p, color=_FG, w=1.6):
    p.setPen(QPen(color, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)


# 高分屏（4K / 150% / 200% 缩放）下保持清晰：
# 按 4 倍超采样绘制并声明 devicePixelRatio，QPainter 会自动按 DPR 变换，
# 绘制坐标仍用逻辑像素；配合 main.py 的 AA_UseHighDpiPixmaps 生效。
_SS = 4


def _icon(draw, size=20):
    pm = QPixmap(size * _SS, size * _SS)
    pm.setDevicePixelRatio(_SS)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    draw(p, size)
    p.end()
    return QIcon(pm)


def _d_folder(p, s):
    _stroke(p)
    tab = QPainterPath(QPointF(3, 7))
    tab.lineTo(3, 5)
    tab.lineTo(7.5, 5)
    tab.lineTo(9.5, 7)
    tab.closeSubpath()
    p.drawPath(tab)
    p.drawRoundedRect(QRectF(2.5, 7, 15, 10.5), 2, 2)


def _d_project(p, s):
    _stroke(p)
    tab = QPainterPath(QPointF(3, 7))
    tab.lineTo(3, 5)
    tab.lineTo(7.5, 5)
    tab.lineTo(9.5, 7)
    tab.closeSubpath()
    p.drawPath(tab)
    p.drawRoundedRect(QRectF(2.5, 7, 15, 10.5), 2, 2)
    _stroke(p, _AC, 1.6)
    p.drawLine(QLineF(6, 11, 14, 11))
    p.drawLine(QLineF(6, 14, 12, 14))


def _d_save(p, s):
    _stroke(p)
    p.drawRoundedRect(QRectF(3, 3, 14, 14), 2, 2)
    p.drawRect(QRectF(6, 3, 8, 5))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_AC))
    p.drawRoundedRect(QRectF(6.5, 11, 7, 6), 1, 1)


def _d_plus(p, s):
    _stroke(p, _AC, 2.2)
    p.drawLine(QLineF(10, 4, 10, 16))
    p.drawLine(QLineF(4, 10, 16, 10))


def _d_new_tab(p, s):
    _stroke(p)
    p.drawRoundedRect(QRectF(2.5, 4, 11, 12), 2, 2)
    p.drawLine(QLineF(2.5, 7.5, 13.5, 7.5))
    _stroke(p, _AC, 2.0)
    p.drawLine(QLineF(15.5, 10.5, 15.5, 17.5))
    p.drawLine(QLineF(12, 14, 19, 14))


def _d_marker(p, s):
    _stroke(p, _AC, 1.7)
    p.drawEllipse(QPointF(10, 7.5), 3.6, 3.6)
    path = QPainterPath(QPointF(6.9, 9.8))
    path.lineTo(10, 16.8)
    path.lineTo(13.1, 9.8)
    p.drawPath(path)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_AC))
    p.drawEllipse(QPointF(10, 7.5), 1.3, 1.3)


def _d_legend(p, s):
    for i, c in enumerate((_AC, _OR, _GN)):
        y = 5 + i * 5.2
        p.setPen(QPen(c, 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QLineF(2.5, y, 8, y))
        p.setPen(QPen(QColor("#a0a0a0"), 1.6, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QLineF(10, y, 17.5, y))


def _d_reset(p, s):
    _stroke(p, _FG, 1.7)
    path = QPainterPath(QPointF(3.5, 11))
    path.lineTo(10, 4.5)
    path.lineTo(16.5, 11)
    p.drawPath(path)
    p.drawRoundedRect(QRectF(5.5, 10.5, 9, 6), 1.2, 1.2)


def _d_trash(p, s):
    _stroke(p)
    p.drawLine(QLineF(5.5, 5, 14.5, 5))
    p.drawLine(QLineF(8.5, 3.5, 11.5, 3.5))
    path = QPainterPath(QPointF(6.5, 5))
    path.lineTo(7.2, 16.5)
    path.lineTo(12.8, 16.5)
    path.lineTo(13.5, 5)
    p.drawPath(path)
    p.drawLine(QLineF(9, 8, 9.2, 14))
    p.drawLine(QLineF(11, 8, 10.8, 14))


def _d_palette(p, s):
    _stroke(p)
    p.drawEllipse(QPointF(10, 10), 7, 7)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_AC))
    for x, y in ((7.3, 7.8), (12.7, 7.8), (10, 12.6)):
        p.drawEllipse(QPointF(x, y), 1.4, 1.4)


def _d_eye(p, s):
    _stroke(p)
    p.drawEllipse(QPointF(10, 10), 7.5, 4.6)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_AC))
    p.drawEllipse(QPointF(10, 10), 2.0, 2.0)


def _d_random(p, s):
    _stroke(p)
    p.drawRoundedRect(QRectF(3.5, 3.5, 13, 13), 3, 3)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_AC))
    for x, y in ((7, 7), (13, 7), (10, 10), (7, 13), (13, 13)):
        p.drawEllipse(QPointF(x, y), 1.1, 1.1)


def _d_chart(p, s):
    _stroke(p, QColor("#888888"), 1.6)
    p.drawLine(QLineF(3.5, 3.5, 3.5, 16.5))
    p.drawLine(QLineF(3.5, 16.5, 16.5, 16.5))
    _stroke(p, _AC, 2.0)
    path = QPainterPath(QPointF(5, 13))
    path.lineTo(8.5, 8)
    path.lineTo(11.5, 11.5)
    path.lineTo(15.5, 5.5)
    p.drawPath(path)


def _d_line_h(p, s):
    _stroke(p, _OR, 2.0)
    p.drawLine(QLineF(3, 10, 17, 10))
    _stroke(p, QColor("#aaaaaa"), 1.4)
    p.drawLine(QLineF(3, 5, 17, 5))
    p.drawLine(QLineF(3, 15, 17, 15))


def _d_line_v(p, s):
    _stroke(p, _OR, 2.0)
    p.drawLine(QLineF(10, 3, 10, 17))
    _stroke(p, QColor("#aaaaaa"), 1.4)
    p.drawLine(QLineF(5, 3, 5, 17))
    p.drawLine(QLineF(15, 3, 15, 17))


def _d_close(p, s):
    _stroke(p, _FG, 1.8)
    p.drawLine(QLineF(6, 6, 14, 14))
    p.drawLine(QLineF(14, 6, 6, 14))


def _d_zoom(p, s):
    _stroke(p, _FG, 1.7)
    p.drawEllipse(QPointF(8.5, 8.5), 5, 5)
    _stroke(p, _AC, 2.0)
    p.drawLine(QLineF(12.5, 12.5, 17, 17))
    _stroke(p, _FG, 1.4)
    p.drawLine(QLineF(6.5, 8.5, 10.5, 8.5))
    p.drawLine(QLineF(8.5, 6.5, 8.5, 10.5))


def _d_edit(p, s):
    _stroke(p, _FG, 1.6)
    path = QPainterPath(QPointF(4, 16))
    path.lineTo(4, 12.5)
    path.lineTo(12.5, 4)
    path.lineTo(16, 7.5)
    path.lineTo(7.5, 16)
    path.closeSubpath()
    p.drawPath(path)
    _stroke(p, _AC, 1.6)
    p.drawLine(QLineF(10.8, 5.7, 14.3, 9.2))


def _d_image(p, s):
    _stroke(p, _FG, 1.6)
    p.drawRoundedRect(QRectF(2.5, 4, 15, 12), 2, 2)
    _stroke(p, _AC, 1.6)
    path = QPainterPath(QPointF(4, 14))
    path.lineTo(8, 9.5)
    path.lineTo(11, 12.5)
    path.lineTo(13.5, 10)
    path.lineTo(16, 13)
    p.drawPath(path)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(_OR))
    p.drawEllipse(QPointF(13.2, 7.2), 1.2, 1.2)


def _d_wafer(p, s):
    # 晶圆：圆形 + 内部 die 网格 + 底部定位平边
    rect = QRectF(2.5, 2.0, 15, 15)
    clip = QPainterPath()
    clip.addEllipse(rect)
    _stroke(p, _FG, 1.2)
    p.save()
    p.setClipPath(clip)
    for x in (7.0, 12.0):
        p.drawLine(QLineF(x, 2.0, x, 17.0))
    for y in (7.0, 12.0):
        p.drawLine(QLineF(2.5, y, 17.5, y))
    p.restore()
    _stroke(p, _FG, 1.7)
    p.drawEllipse(rect)
    _stroke(p, _AC, 1.7)
    p.drawLine(QLineF(6.2, 16.4, 13.8, 16.4))   # wafer flat


def _d_umap(p, s):
    # Umap 色阶图：晶圆内部填充不同颜色的 die 格子（色阶分布感）
    rect = QRectF(2.5, 2.0, 15, 15)
    clip = QPainterPath()
    clip.addEllipse(rect)
    colors = (_AC, _OR, _GN, QColor("#e8a33d"), _GN, _AC,
              QColor("#e8a33d"), _AC, _OR)
    p.save()
    p.setClipPath(clip)
    p.setPen(Qt.NoPen)
    for i, c in enumerate(colors):              # 3×3 die 格子铺色
        p.setBrush(QBrush(c))
        p.drawRect(QRectF(2.5 + (i % 3) * 5, 2.0 + (i // 3) * 5, 5, 5))
    # 淡网格线分隔 die
    p.setPen(QPen(QColor(255, 255, 255, 170), 0.9))
    p.setBrush(Qt.NoBrush)
    for x in (7.5, 12.5):
        p.drawLine(QLineF(x, 2.0, x, 17.0))
    for y in (7.0, 12.0):
        p.drawLine(QLineF(2.5, y, 17.5, y))
    p.restore()
    _stroke(p, _FG, 1.7)
    p.drawEllipse(rect)
    _stroke(p, _FG, 1.7)
    p.drawLine(QLineF(6.2, 16.4, 13.8, 16.4))   # wafer flat


def _d_wrench(p, s):
    # 扳手：开口月牙头 + 手柄，整体旋转 45°
    p.save()
    p.translate(10, 10.5)
    p.rotate(45)
    _stroke(p, _FG, 1.8)
    path = QPainterPath()
    path.arcMoveTo(QRectF(-4.4, -8.8, 8.8, 8.8), 55)
    path.arcTo(QRectF(-4.4, -8.8, 8.8, 8.8), 55, 250)   # 大缺口朝开口方向
    p.drawPath(path)
    p.drawLine(QLineF(0, -0.5, 0, 8.8))                 # 手柄
    p.restore()


def _d_gear(p, s):
    # 齿轮：8 齿 + 外圈 + 中心孔
    _stroke(p, _FG, 1.6)
    for i in range(8):
        p.save()
        p.translate(10, 10)
        p.rotate(i * 45)
        p.drawRoundedRect(QRectF(-1.5, -8.8, 3.0, 3.4), 0.9, 0.9)   # 齿
        p.restore()
    p.drawEllipse(QPointF(10, 10), 5.4, 5.4)                        # 外圈
    p.drawEllipse(QPointF(10, 10), 2.1, 2.1)                        # 中心孔


def _d_calcmp(p, s):
    # 校准比对：红/蓝两条曲线交叉对比
    blue = QPainterPath(QPointF(2.5, 13.5))
    blue.cubicTo(QPointF(7, 13.5), QPointF(8.5, 5.5), QPointF(13, 5.5))
    blue.cubicTo(QPointF(15.5, 5.5), QPointF(16.5, 8.5), QPointF(17.5, 8.5))
    p.setPen(QPen(_AC, 1.9, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    p.drawPath(blue)
    red = QPainterPath(QPointF(2.5, 8.0))
    red.cubicTo(QPointF(7, 8.0), QPointF(8.5, 14.5), QPointF(13, 14.5))
    red.cubicTo(QPointF(15.5, 14.5), QPointF(16.5, 11.5), QPointF(17.5, 11.5))
    p.setPen(QPen(QColor("#e81123"), 1.9, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(red)


_DRAWERS = {
    "folder": _d_folder,
    "project": _d_project,
    "save": _d_save,
    "plus": _d_plus,
    "new_tab": _d_new_tab,
    "marker": _d_marker,
    "legend": _d_legend,
    "reset": _d_reset,
    "trash": _d_trash,
    "palette": _d_palette,
    "eye": _d_eye,
    "random": _d_random,
    "chart": _d_chart,
    "line_h": _d_line_h,
    "line_v": _d_line_v,
    "close": _d_close,
    "zoom": _d_zoom,
    "edit": _d_edit,
    "image": _d_image,
    "wafer": _d_wafer,
    "umap": _d_umap,
    "wrench": _d_wrench,
    "gear": _d_gear,
    "calcmp": _d_calcmp,
}

_cache = {}


def get_icon(name):
    if name not in _cache:
        _cache[name] = _icon(_DRAWERS[name])
    return _cache[name]


def color_icon(hex_color, size=14):
    """曲线列表用的颜色方块图标。"""
    pm = QPixmap(size * _SS, size * _SS)
    pm.setDevicePixelRatio(_SS)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(0, 0, 0, 60), 1))
    p.setBrush(QBrush(QColor(hex_color)))
    p.drawRoundedRect(QRectF(1, 1, size - 2, size - 2), 3, 3)
    p.end()
    return QIcon(pm)
