"""WinUI 3 (Fluent Design) 风格样式表 + 可切换的液态玻璃主题。"""
import os
import tempfile

from PyQt5.QtCore import QSettings

ACCENT = "#0067c0"
ACCENT_HOVER = "#1975c5"
ACCENT_PRESSED = "#005a9e"

THEMES = ("fluent", "glass")


def _check_png_path():
    """生成白色对勾 PNG（复选框选中样式用），返回正斜杠路径。

    按 4 倍分辨率生成：QSS 的 image 会缩放到指示器大小，
    高分辨率源图在 4K / 高缩放屏幕上依然清晰。
    """
    path = os.path.join(tempfile.gettempdir(), "snp_viewer_check_4x.png")
    if not os.path.exists(path):
        from PyQt5.QtCore import QLineF, Qt
        from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap
        k = 4   # 相对 16px 指示器的超采样倍数
        pm = QPixmap(16 * k, 16 * k)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#ffffff"), 2.2 * k, Qt.SolidLine,
                      Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QLineF(3.5 * k, 8.5 * k, 6.8 * k, 12.0 * k))
        p.drawLine(QLineF(6.8 * k, 12.0 * k, 12.8 * k, 4.5 * k))
        p.end()
        pm.save(path)
    return path.replace("\\", "/")

QSS = """
* {
    font-family: "Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif;
    font-size: 13px;
    color: #1b1b1b;
    outline: none;
}

QMainWindow, QDialog { background: #f3f3f3; }

/* ---------- 工具栏（命令栏） ---------- */
QToolBar {
    background: #f9f9f9;
    border: none;
    spacing: 4px;
    padding: 6px 10px;
}
QToolBar::separator {
    background: #e0e0e0;
    width: 1px;
    margin: 6px 6px;
}
QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 10px;
    margin: 0 1px;
}
QToolButton:hover { background: #e9e9e9; }
QToolButton:pressed { background: #e0e0e0; }
QToolButton:checked {
    background: #d6e8f8;
    border: 1px solid #b3d4f0;
}
QToolButton:disabled { color: #a0a0a0; }

/* ---------- 按钮 ---------- */
QPushButton {
    background: #ffffff;
    border: 1px solid #d0d0d0;
    border-bottom-color: #bcbcbc;
    border-radius: 6px;
    padding: 6px 14px;
}
QPushButton:hover { background: #f6f6f6; }
QPushButton:pressed { background: #efefef; }
QPushButton:disabled { color: #a5a5a5; background: #f5f5f5; border-color: #e2e2e2; }
QPushButton[class="accent"] {
    background: #0067c0;
    color: #ffffff;
    border: 1px solid #0067c0;
    font-weight: 600;
}
QPushButton[class="accent"]:hover { background: #1975c5; border-color: #1975c5; }
QPushButton[class="accent"]:pressed { background: #005a9e; border-color: #005a9e; }

/* ---------- 输入控件 ---------- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #ffffff;
    border: 1px solid #d0d0d0;
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: #0067c0;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #0067c0;
    border-bottom: 2px solid #0067c0;
}
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow {
    image: none;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #555555;
    margin-right: 8px;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #e0e0e0;
    border-radius: 6px;
    padding: 4px;
    selection-background-color: #d6e8f8;
    selection-color: #1b1b1b;
}

QCheckBox { spacing: 6px; }
QCheckBox::indicator {
    width: 16px; height: 16px;
    border: 1px solid #8a8a8a;
    border-radius: 4px;
    background: #ffffff;
}
QCheckBox::indicator:hover { border-color: #0067c0; }
QCheckBox::indicator:checked {
    background: #0067c0;
    border-color: #0067c0;
    image: url(__CHECK__);
}

/* 列表/表格项的选中指示器：蓝底 + 白色对勾 */
QListWidget::indicator, QTableWidget::indicator {
    width: 16px; height: 16px;
    border: 1px solid #8a8a8a;
    border-radius: 4px;
    background: #ffffff;
}
QListWidget::indicator:hover, QTableWidget::indicator:hover {
    border-color: #0067c0;
}
QListWidget::indicator:checked, QTableWidget::indicator:checked {
    background: #0067c0;
    border-color: #0067c0;
    image: url(__CHECK__);
}

/* ---------- 列表 / 表格 ---------- */
QListWidget, QTableWidget, QTreeWidget {
    background: #ffffff;
    border: 1px solid #e5e5e5;
    border-radius: 8px;
    padding: 4px;
    alternate-background-color: #fafafa;
}
QListWidget::item, QTreeWidget::item {
    border-radius: 5px;
    padding: 5px 8px;
    margin: 1px 2px;
}
QListWidget::item:hover, QTreeWidget::item:hover { background: #f0f0f0; }
QListWidget::item:selected, QTreeWidget::item:selected {
    background: #d6e8f8;
    color: #1b1b1b;
}
QTableWidget::item { padding: 4px 6px; border: none; }
QTableWidget::item:selected { background: #d6e8f8; color: #1b1b1b; }
QHeaderView::section {
    background: #f7f7f7;
    border: none;
    border-bottom: 1px solid #e5e5e5;
    padding: 6px 8px;
    font-weight: 600;
}
QTableCornerButton::section { background: #f7f7f7; border: none; }

/* ---------- 标签页 ---------- */
QTabWidget::pane {
    background: #ffffff;
    border: 1px solid #e5e5e5;
    border-top: none;   /* 去掉标签栏与绘图区之间的细线 */
    border-radius: 8px;
    top: -1px;
}
QTabBar::tab {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 7px 16px;
    margin: 3px 2px;
}
QTabBar::tab:hover { background: #ececec; }
QTabBar::tab:selected {
    background: #ffffff;
    border: 1px solid #e0e0e0;
    font-weight: 600;
}
QTabBar QToolButton {
    border-radius: 6px;
}

/* ---------- 滚动条 ---------- */
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #c5c5c5;
    border-radius: 5px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover { background: #a8a8a8; }
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #c5c5c5;
    border-radius: 5px;
    min-width: 30px;
}
QScrollBar::handle:horizontal:hover { background: #a8a8a8; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

/* ---------- 其它 ---------- */
QSplitter::handle { background: transparent; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
QSplitter::handle:hover { background: #d0d0d0; }

QStatusBar {
    background: #f9f9f9;
    border-top: 1px solid #e5e5e5;
}
QStatusBar::item { border: none; }

QLabel#sectionTitle {
    font-weight: 600;
    font-size: 13px;
    padding: 2px 0;
}
QLabel#hint { color: #7a7a7a; font-size: 12px; }

QToolTip {
    background: #ffffff;
    border: 1px solid #d0d0d0;
    border-radius: 6px;
    padding: 5px 8px;
    color: #1b1b1b;
}

QMenu {
    background: #ffffff;
    border: 1px solid #e0e0e0;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item { border-radius: 5px; padding: 6px 24px 6px 12px; }
QMenu::item:selected { background: #e9e9e9; }

/* ---------- 进度条（WinUI3 配色，状态栏百分比显示） ---------- */
QProgressBar {
    background: #e6e6e6;
    border: 1px solid #d8d8d8;
    border-radius: 4px;
    min-height: 14px;
    max-height: 14px;
    font-size: 10px;
    color: #1b1b1b;
    text-align: center;
}
QProgressBar::chunk {
    background: #0067c0;
    border-radius: 3px;
}
"""

# 液态玻璃主题：在 Fluent 基础上叠加的浅玻璃色调（QSS 后写优先）。
# 窗口边框沿用系统原生样式，玻璃感体现在更通透的浅色面板与控件上。
QSS_GLASS = """
QMainWindow, QDialog { background: #eef3f8; }
QStatusBar { background: #e8eff6; }
QToolBar { background: #f4f8fc; }
QMenu { background: rgba(252, 253, 255, 245); }
QToolTip { background: rgba(255, 255, 255, 245); }
QListWidget, QTableWidget, QTreeWidget { background: #f7fafd; }
QTabWidget::pane { background: #f7fafd; }
QTabBar::tab:selected { background: #ffffff; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: #ffffff; }
QPushButton { background: #ffffff; }
QPushButton:hover { background: #f0f6fb; }
"""


def current_theme():
    """当前界面风格：fluent（默认）/ glass（液态玻璃）。"""
    name = QSettings("SNP-Viewer", "General").value("ui/theme", "fluent")
    return name if name in THEMES else "fluent"


def set_theme(name):
    if name in THEMES:
        QSettings("SNP-Viewer", "General").setValue("ui/theme", name)


def apply_style(app, theme=None):
    theme = theme or current_theme()
    qss = QSS + (QSS_GLASS if theme == "glass" else "")
    app.setStyleSheet(qss.replace("__CHECK__", _check_png_path()))
