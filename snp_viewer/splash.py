"""启动欢迎窗：无边框圆角矩形，上半部随机风景图，下半部提示语。"""
import os
import random

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import (QColor, QFont, QPainter, QPainterPath, QPen, QPixmap)
from PyQt5.QtWidgets import QApplication, QLabel, QWidget

_WIDTH, _HEIGHT = 560, 545
_RADIUS = 16
_IMG_H = 315            # 上半部图片区高度（560×315 = 16:9，与 1080p 照片一致，不裁切）
AUTO_CLOSE_MS = 8000    # 自动关闭时间

_TIPS = [
    "小技巧：在画布上点击后按 Ctrl+C，图像直接进剪贴板，粘贴到 PPT 很方便。",
    "小技巧：拖动 .s2p 文件或整个文件夹到窗口即可导入。",
    "小技巧：Ctrl+F 打开文件查找，可在 zip / 7z / rar 里深度检索 SNP。",
    "小技巧：Ctrl+G 打开 Bin Map，晶圆测试结果一目了然。",
    "温柔的提示：标记模式下点击曲线即可添加 Marker。",
    "别忘了保存项目（文件 → 保存项目），下次打开一切如昨。",
    "愿你今天测的每一条曲线，都平滑得像理想低通。",
    "慢慢来，好的测量和好的生活一样，都需要耐心校准。",
    "愿所有的驻波都归于 1，愿所有的努力都有回响。",
    "山一程，水一程，愿你今天的数据处处是通带。",
    "别急，波形会稳的，日子也会。",
    "每一次测量，都是和世界的一次认真对话。",
    "允许一切发生，包括偶尔会有的杂波。",
    "你专注的样子，比任何曲线都好看。",
    "今天也要记得：先校准仪器，再校准心情。",
    "峰回路转处，往往藏着最好的匹配点。",
    "数据不会骗人，温柔也不会。",
    "愿你的损耗都 negligible，愿你的增益都 flat。",
    "生活如扫频，起起落落，终会看到全貌。",
    "累了就停下来看看窗外，带宽之外还有天地。",
    "微小的进步乘以 365，就是惊人的滚降。",
    "别怕底噪，它只是提醒你：信号还存在。",
    "愿你被这个世界温柔以待，如 50 Ω 般妥帖匹配。",
    "今天的烦恼，傅里叶变换之后，不过是频域里的一点毛刺。",
    "保持好奇，保持热爱，保持史密斯圆心般稳定的心态。",
    "慢慢来，谁的人生不是一边调试一边前行。",
    "愿你的每一天，群延时都很小，幸福感都很高。",
    "即使是最暗的曲线，也藏着值得放大看的细节。",
    "你已经做得很好了，剩下的交给时间去收敛。",
    "愿所有的反射都被吸收，愿所有的美好都能直通。",
    "人生没有完全平坦的通带，但你一直在自己的带宽里发光。",
    "别急着重来，有些误差，本就是系统的一部分。",
    "Hey Love You "
]


def _assets_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "assets", "splash")


def random_scenery():
    """随机一张欢迎页风景照片；无图片资源时生成柔和的渐变色块兜底。"""
    try:
        files = [f for f in os.listdir(_assets_dir())
                 if f.lower().endswith((".jpg", ".jpeg", ".png"))]
        if files:
            pm = QPixmap(os.path.join(_assets_dir(), random.choice(files)))
            if not pm.isNull():
                return pm
    except OSError:
        pass
    pm = QPixmap(1920, 1080)
    from PyQt5.QtGui import QLinearGradient
    g = QLinearGradient(0, 0, 1920, 1080)
    g.setColorAt(0, QColor("#7fb3d5"))
    g.setColorAt(1, QColor("#d6eaf8"))
    p = QPainter(pm)
    p.fillRect(pm.rect(), g)
    p.end()
    return pm


class SplashWindow(QWidget):
    """启动时弹出的无边框欢迎窗；点击任意处或超时关闭。"""

    sig_closed = pyqtSignal()

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.SplashScreen)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setFixedSize(_WIDTH, _HEIGHT)

        self._pix = self._pick_image()

        self.lbl_title = QLabel("SNP Viewer", self)
        self.lbl_title.setGeometry(30, _IMG_H + 22, _WIDTH - 60, 32)
        f = QFont()
        f.setPixelSize(24)
        f.setBold(True)
        self.lbl_title.setFont(f)
        self.lbl_title.setStyleSheet("color: #1b1b1b;")

        lbl_by = QLabel("Designed by Smiling", self)
        lbl_by.setGeometry(30, _IMG_H + 56, _WIDTH - 60, 20)
        bf = QFont()
        bf.setPixelSize(12)
        lbl_by.setFont(bf)
        lbl_by.setStyleSheet("color: #9a9a9a;")

        self.lbl_tip = QLabel(random.choice(_TIPS), self)
        self.lbl_tip.setGeometry(30, _IMG_H + 86, _WIDTH - 60, 74)
        self.lbl_tip.setWordWrap(True)
        tf = QFont()
        tf.setPixelSize(13)
        self.lbl_tip.setFont(tf)
        self.lbl_tip.setStyleSheet("color: #5a5a5a;")
        self.lbl_tip.setAlignment(Qt.AlignTop | Qt.AlignLeft)

        hint = QLabel("点击任意处继续", self)
        hint.setGeometry(0, _HEIGHT - 52, _WIDTH - 30, 24)
        hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        hint.setStyleSheet("color: #b0b0b0; font-size: 11px;")

        scr = QApplication.primaryScreen().availableGeometry()
        self.move(scr.center() - self.rect().center())
        QTimer.singleShot(AUTO_CLOSE_MS, self.close)

    def _pick_image(self):
        return random_scenery()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # 圆角矩形白底 + 细边
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, _WIDTH - 1, _HEIGHT - 1,
                            _RADIUS, _RADIUS)
        p.setClipPath(path)
        p.fillPath(path, QColor("#ffffff"))
        # 上半部风景图：按设备像素比缩放（4K/高缩放屏上不降清晰度）
        dpr = self.devicePixelRatioF()
        img = self._pix.scaled(int(_WIDTH * dpr), int(_IMG_H * dpr),
                               Qt.KeepAspectRatioByExpanding,
                               Qt.SmoothTransformation)
        img.setDevicePixelRatio(dpr)
        x = (img.width() / dpr - _WIDTH) / 2
        y = (img.height() / dpr - _IMG_H) / 2
        p.drawPixmap(int(-x), int(-y), img)
        # 图片与文字区之间的柔和过渡线
        p.setPen(QPen(QColor(0, 0, 0, 18), 1))
        p.drawLine(0, _IMG_H, _WIDTH, _IMG_H)
        p.setClipping(False)
        p.setPen(QPen(QColor(0, 0, 0, 30), 1))
        p.drawPath(path)

    def mousePressEvent(self, _e):
        self.close()

    def closeEvent(self, e):
        self.sig_closed.emit()
        super().closeEvent(e)
