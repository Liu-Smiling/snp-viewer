"""统一的信息提示弹窗：与全局异常弹窗（errbox.ExceptionDialog）同风格——
无边框圆角矩形 + 上半部随机风景图，下半部为标题 + 消息文本 + 按钮行。

模块级便捷函数签名模仿 QMessageBox 静态方法，调用方可无缝替换：
    information / warning / critical(parent, title, text) -> QMessageBox.Ok
    question(parent, title, text, buttons=Yes|No, default=No) -> 与 QMessageBox
    兼容的标准按钮常量（Yes / No / ...），返回值判断逻辑无需改动。
"""
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import (QApplication, QDialog, QLabel, QMessageBox,
                             QPlainTextEdit, QPushButton)

from .splash import random_scenery

_WIDTH, _HEIGHT = 480, 400     # 比异常弹窗略小，视觉仍协调
_IMG_H = 180                   # 图片区高度
_RADIUS = 16

# 标准按钮的中文文字（按语义）
_LABELS = {
    QMessageBox.Ok: "确定",
    QMessageBox.Yes: "是",
    QMessageBox.No: "否",
    QMessageBox.Cancel: "取消",
    QMessageBox.Save: "保存",
    QMessageBox.Discard: "不保存",
    QMessageBox.Apply: "应用",
    QMessageBox.Close: "关闭",
    QMessageBox.Abort: "中止",
    QMessageBox.Retry: "重试",
    QMessageBox.Ignore: "忽略",
}

# 消息区可用行数（超出则改用可滚动文本区）
_MAX_LABEL_LINES = 5


class MessageDialog(QDialog):
    """单条提示弹窗：随机风景图 + 加粗标题 + 消息文本 + 按钮行。

    buttons 为 QMessageBox 标准按钮常量的组合（按位或），按从左到右排列；
    点击某按钮后以该常量作为结果关闭，result_button() 可取回。
    """

    def __init__(self, parent, title, text,
                 buttons=QMessageBox.Ok, default=QMessageBox.Ok):
        super().__init__(parent, Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(_WIDTH, _HEIGHT)
        self.setModal(True)
        self._pix = random_scenery()
        self._result = QMessageBox.NoButton

        lbl_title = QLabel(title, self)
        lbl_title.setGeometry(26, _IMG_H + 14, _WIDTH - 52, 28)
        f = QFont()
        f.setPixelSize(18)
        f.setBold(True)
        lbl_title.setFont(f)
        lbl_title.setStyleSheet("color: #1b1b1b;")

        text = str(text)
        top, bottom = _IMG_H + 52, _HEIGHT - 56
        if self._fits_label(text, _WIDTH - 52, bottom - top):
            lbl = QLabel(text, self)
            lbl.setGeometry(26, top, _WIDTH - 52, bottom - top)
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            f2 = QFont()
            f2.setPixelSize(13)
            lbl.setFont(f2)
            lbl.setStyleSheet("color: #5a5a5a;")
        else:                                   # 长文本：只读滚动区
            ed = QPlainTextEdit(self)
            ed.setGeometry(26, top, _WIDTH - 52, bottom - top)
            ed.setReadOnly(True)
            ed.setPlainText(text)
            ed.setFocusPolicy(Qt.NoFocus)
            ef = QFont()
            ef.setPixelSize(12)
            ed.setFont(ef)
            ed.setStyleSheet(
                "QPlainTextEdit { background: #fafafa;"
                " border: 1px solid #e5e5e5; border-radius: 8px;"
                " color: #5a5a5a; padding: 6px; }")

        # 按钮行：右下角，从左到右按标准按钮位序排列
        ordered = [b for b, _l in sorted(_LABELS.items())
                   if buttons & b] or [QMessageBox.Ok]
        x = _WIDTH - 26
        y = _HEIGHT - 44
        for b in reversed(ordered):             # 从右往左摆放
            btn = QPushButton(_LABELS[b], self)
            w = max(76, btn.fontMetrics().horizontalAdvance(
                btn.text()) + 32)
            x -= w
            btn.setGeometry(x, y, w, 32)
            btn.clicked.connect(lambda _c=False, b=b: self._finish(b))
            if b == default:
                btn.setDefault(True)
            x -= 12

        self._center_on(parent)

    @staticmethod
    def _fits_label(text, width, height):
        """短文本用 QLabel 更清爽；估算换行后是否放得下。"""
        fm = QApplication.fontMetrics()
        lines = 0
        for seg in text.splitlines() or [""]:
            lines += max(1, -(-fm.horizontalAdvance(seg) // max(width, 1)))
        return lines <= _MAX_LABEL_LINES and \
            lines * fm.lineSpacing() <= height

    def _center_on(self, parent):
        if parent is not None:
            geo = parent.window().frameGeometry()
            self.move(geo.center() - self.rect().center())
        else:
            scr = QApplication.primaryScreen().availableGeometry()
            self.move(scr.center() - self.rect().center())

    def _finish(self, button):
        self._result = button
        self.accept()

    def result_button(self):
        """本次点击的标准按钮常量；Esc 关窗时为 NoButton。"""
        return self._result

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # 圆角矩形白底 + 细边（与 errbox/splash 一致）
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, _WIDTH - 1, _HEIGHT - 1,
                            _RADIUS, _RADIUS)
        p.setClipPath(path)
        p.fillPath(path, QColor("#ffffff"))
        # 上半部风景图：按设备像素比缩放，居中裁剪到图片区
        p.setClipRect(0, 0, _WIDTH, _IMG_H, Qt.IntersectClip)
        dpr = self.devicePixelRatioF()
        img = self._pix.scaled(int(_WIDTH * dpr), int(_IMG_H * dpr),
                               Qt.KeepAspectRatioByExpanding,
                               Qt.SmoothTransformation)
        img.setDevicePixelRatio(dpr)
        x = (img.width() / dpr - _WIDTH) / 2
        y = (img.height() / dpr - _IMG_H) / 2
        p.drawPixmap(int(-x), int(-y), img)
        p.setClipping(False)
        p.setClipPath(path)
        # 图片与文字区之间的柔和过渡线
        p.setPen(QPen(QColor(0, 0, 0, 18), 1))
        p.drawLine(0, _IMG_H, _WIDTH, _IMG_H)
        p.setClipping(False)
        p.setPen(QPen(QColor(0, 0, 0, 30), 1))
        p.drawPath(path)


def _show(parent, title, text):
    dlg = MessageDialog(parent, title, text,
                        buttons=QMessageBox.Ok, default=QMessageBox.Ok)
    dlg.exec_()
    return QMessageBox.Ok


def information(parent, title, text):
    """信息提示（单“确定”按钮），模态等待后返回 QMessageBox.Ok。"""
    return _show(parent, title, text)


def warning(parent, title, text):
    """警告提示（单“确定”按钮），模态等待后返回 QMessageBox.Ok。"""
    return _show(parent, title, text)


def critical(parent, title, text):
    """错误提示（单“确定”按钮），模态等待后返回 QMessageBox.Ok。"""
    return _show(parent, title, text)


def question(parent, title, text,
             buttons=QMessageBox.Yes | QMessageBox.No,
             default=QMessageBox.No):
    """询问弹窗，返回值与 QMessageBox.question 兼容（Yes/No 等常量）。

    Esc 直接关窗时返回默认按钮（若默认按钮不在组合中则返回 NoButton），
    调用方 `== QMessageBox.Yes` 之类的判断不受影响。
    """
    dlg = MessageDialog(parent, title, text, buttons=buttons, default=default)
    dlg.exec_()
    r = dlg.result_button()
    if r == QMessageBox.NoButton:
        return default if buttons & default else QMessageBox.NoButton
    return r
