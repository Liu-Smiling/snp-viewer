"""全局异常弹窗：风格与启动欢迎页一致（无边框圆角 + 上半部随机风景图），
下半部为只读滚动文本区，错误信息较多时滚动显示；支持一键复制。

install() 安装 sys / threading 两个 excepthook：任何未处理异常都经
QueuedConnection 信号汇总到 GUI 线程弹窗，而不是直接闪退；
同一时刻只保留一个弹窗，连续异常追加到同一文本区。
"""
import sys
import threading
import traceback

from PyQt5.QtCore import Qt, QObject, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import (QApplication, QDialog, QLabel, QPlainTextEdit,
                             QPushButton)

from .splash import random_scenery

_WIDTH, _HEIGHT = 560, 545      # 与 splash 同尺寸，视觉一致
_IMG_H = 240                    # 图片区比 splash 矮些，给错误文本留空间
_RADIUS = 16


class ExceptionDialog(QDialog):
    """单个异常弹窗：随机风景图 + 摘要 + 完整 traceback（可滚动/复制）。"""

    def __init__(self, text):
        super().__init__(None, Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(_WIDTH, _HEIGHT)
        self._pix = random_scenery()

        lbl_title = QLabel("哎呀，程序出了点小问题", self)
        lbl_title.setGeometry(30, _IMG_H + 14, _WIDTH - 60, 30)
        f = QFont()
        f.setPixelSize(20)
        f.setBold(True)
        lbl_title.setFont(f)
        lbl_title.setStyleSheet("color: #1b1b1b;")

        lines = text.strip().splitlines()
        summary = lines[-1] if lines else "未知错误"   # 异常类型: 信息
        lbl_sum = QLabel(summary, self)
        lbl_sum.setGeometry(30, _IMG_H + 46, _WIDTH - 60, 22)
        f2 = QFont()
        f2.setPixelSize(12)
        lbl_sum.setFont(f2)
        lbl_sum.setStyleSheet("color: #9a9a9a;")

        self.ed = QPlainTextEdit(self)
        self.ed.setGeometry(30, _IMG_H + 76, _WIDTH - 60,
                            _HEIGHT - _IMG_H - 76 - 64)
        self.ed.setReadOnly(True)
        self.ed.setPlainText(text)
        ef = QFont("Consolas")
        ef.setStyleHint(QFont.TypeWriter)
        ef.setPixelSize(12)
        self.ed.setFont(ef)
        self.ed.setStyleSheet(
            "QPlainTextEdit { background: #fafafa; border: 1px solid #e5e5e5;"
            " border-radius: 8px; color: #5a5a5a; padding: 6px; }")

        y = _HEIGHT - 48
        self.btn_copy = QPushButton("复制错误信息", self)
        self.btn_copy.setGeometry(30, y, 130, 32)
        self.btn_copy.clicked.connect(self._copy)
        btn_close = QPushButton("关闭", self)
        btn_close.setGeometry(_WIDTH - 120, y, 90, 32)
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.close)

        scr = QApplication.primaryScreen().availableGeometry()
        self.move(scr.center() - self.rect().center())

    def _copy(self):
        QApplication.clipboard().setText(self.ed.toPlainText())
        self.btn_copy.setText("已复制 ✓")

    def append_text(self, text):
        """连续异常追加显示（自动滚到底部）。"""
        self.ed.appendPlainText("\n-------- 又捕获到一处异常 --------\n" + text)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # 圆角矩形白底 + 细边（与 splash 一致）
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, _WIDTH - 1, _HEIGHT - 1,
                            _RADIUS, _RADIUS)
        p.setClipPath(path)
        p.fillPath(path, QColor("#ffffff"))
        # 上半部风景图：按设备像素比缩放，高分屏不降清晰度；
        # 裁到图片区范围内（照片宽高比与图片区不同时不外溢到文字区）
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

    # 不像 splash 点击即关：用户可能要滚动查看 / 复制错误信息


class _Relay(QObject):
    """把任意线程的异常文本安全地送进 GUI 线程。"""
    sig_text = pyqtSignal(str)


_relay = None
_dialog = None


def _on_destroyed(*_a):
    global _dialog
    _dialog = None


def _show(text):
    global _dialog
    if _dialog is None:
        _dialog = ExceptionDialog(text)
        _dialog.setAttribute(Qt.WA_DeleteOnClose)
        # finished 在 close 时同步触发；destroyed 要等延迟删除，复位不可靠
        _dialog.finished.connect(_on_destroyed)
        _dialog.show()
    else:                                   # 连续异常：复用同一弹窗追加
        _dialog.append_text(text)
        _dialog.raise_()
        _dialog.activateWindow()


def _format(etype, value, tb):
    return "".join(traceback.format_exception(etype, value, tb))


def install():
    """安装全局异常钩子（sys + threading）：未处理异常弹窗而非闪退。"""
    global _relay
    if _relay is not None:
        return
    _relay = _Relay()
    _relay.sig_text.connect(_show, Qt.QueuedConnection)

    def sys_hook(etype, value, tb):
        text = _format(etype, value, tb)
        sys.stderr.write(text + "\n")       # 弹窗未弹时也保留诊断输出
        _relay.sig_text.emit(text)

    def thread_hook(args):
        text = _format(args.exc_type, args.exc_value, args.exc_traceback)
        sys.stderr.write(text + "\n")
        _relay.sig_text.emit(text)

    sys.excepthook = sys_hook
    threading.excepthook = thread_hook


def show_exception_modal(text):
    """启动阶段（事件循环尚未运行）的致命错误：模态弹窗，关窗即退出。"""
    sys.stderr.write(text + "\n")
    dlg = ExceptionDialog(text)
    dlg.exec_()
