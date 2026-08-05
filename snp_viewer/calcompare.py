"""校准比对：多文件夹校准件（Short / Open / Load / Thru）S 参数对比与 Gap 分析。

- 文件夹列表（按钮/拖入）深度扫描其中 SnP 文件（复用 finder 的 scandir
  深度遍历，后台线程扫描不卡界面），第一个添加的文件夹默认为基准
  （baseline，★ 标识 + 底色），可选中文件夹后点「设为基准」切换；
- 对比项目：Short / Open（史密斯圆图，画对角反射 S11、S22…）与
  Load / Thru{mn}（dB-频率曲线）；Thru 选项按扫描到的最大端口数生成
  所有 m<n 组合（端口数取 Touchstone 扩展名 .sNp 中的 N，与 skrf 读出
  的一致，省去逐文件解析）；每个项目的参与文件 = 文件名匹配串命中
  （多个子串用空格/逗号分隔，命中其一即 OR，不区分大小写，
  留空=不命中）∪ 「选择文件…」手动勾选集合；
- Gap 分析（Load / Thru 标签页）：baseline 文件夹参与文件的均值曲线为
  基准，其他每个文件夹的均值曲线插值到基准频率网格（取公共频段）相减
  得 Gap 序列，取所有频点 Gap 的中位值；项目可设 spec（dB，留空=无），
  |Gap 中位值| ≤ spec 判 Pass 否则 Fail，无 spec 不判定；
- 项目设置（勾选/匹配串/spec）可命名保存到 app_dir()/calcompare_configs.json
  复用（同名覆盖、异名新增，下拉列表 + 搜索过滤）；
- 窗口状态（文件夹列表 / 基准 / 项目设置）关闭时保存到
  app_dir()/.calcompare_state.json，再次打开自动恢复；「重置窗口」清空
  文件夹/项目设置/结果（配置库不动）。
"""
import json
import os
import re
import time

import numpy as np
import matplotlib

# 中文坐标轴标签字体（与 plot_canvas 一致：微软雅黑优先）
matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "Segoe UI",
                                          "SimHei", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False
import skrf as rf
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from PyQt5.QtCore import Qt, QSize, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QCursor
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QColorDialog,
                             QDialog,
                             QFileDialog, QHBoxLayout, QHeaderView,
                             QInputDialog, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMessageBox, QPlainTextEdit,
                             QProgressBar, QPushButton, QScrollArea,
                             QSplitter, QTabBar, QTabWidget,
                             QTableWidget, QTableWidgetItem, QToolButton,
                             QToolTip,
                             QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

from . import app_dir, finder, msgbox
from .icons import color_icon, get_icon
from .panels import DropListWidget, attach_delete_menu

# 固定对比项目（Thru{mn} 按端口数动态生成，见 thru_keys）
FIXED_PROJECTS = ["Short", "Open", "Load"]

# 非基准文件夹的配色（基准固定黑色粗线，醒目）
FOLDER_PALETTE = ("#0067c0", "#d83b01", "#107c10", "#5c2e91",
                  "#038387", "#ca5010", "#986f0b", "#c239b3")
BASELINE_COLOR = "#1b1b1b"
BASELINE_BG = QColor("#fff4ce")     # 基准文件夹在列表中的底色

# Touchstone 扩展名 .sNp -> 端口数 N（与 skrf 解析结果一致，免读文件）
_PORT_RE = re.compile(r"\.s(\d+)p$", re.IGNORECASE)


# ---------------- 纯计算（供界面与冒烟测试共用） ----------------

def thru_keys(nports):
    """n 端口生成的 Thru 项目键：所有 m<n 的组合（不含反向项）。"""
    return [f"Thru{m}{n}" for m in range(1, nports)
            for n in range(m + 1, nports + 1)]


def thru_ports(key):
    """Thru{mn} -> (m, n)（1 基端口）。"""
    return int(key[4]), int(key[5])


def file_nports(path):
    """由 Touchstone 扩展名取端口数；无法识别时返回 0。"""
    m = _PORT_RE.search(path)
    return int(m.group(1)) if m else 0


def match_files(paths, pattern):
    """文件名（不含路径）包含任一匹配子串（不区分大小写）的 SnP 路径列表。

    多个子串用空格/逗号/分号分隔，OR 语义：如 "thru load" 命中文件名
    含 thru 或 load 的文件。留空 = 不参与（避免空串意外匹配全部文件）。"""
    pats = [t.casefold()
            for t in re.split(r"[\s,，;；]+", pattern.strip()) if t]
    if not pats:
        return []
    return [p for p in paths
            if any(t in os.path.basename(p).casefold() for t in pats)]


def param_curves(nets, m, n):
    """取各网络 S{mn} 的幅度 dB 曲线：[(频率 Hz 数组, dB 数组), ...]。

    端口数不足的网络自动跳过。dB 下限 -300 dB 防止 log10(0)。"""
    out = []
    for nt in nets:
        if nt is None or nt.nports < max(m, n):
            continue
        mag = np.abs(nt.s[:, m - 1, n - 1])
        out.append((nt.f, 20 * np.log10(np.maximum(mag, 1e-15))))
    return out


def mean_on_grid(curves, grid):
    """把多条 (频率, dB) 曲线插值到 grid 后逐点取均值，返回均值数组。"""
    return np.mean([np.interp(grid, f, v) for f, v in curves], axis=0)


def gap_to_baseline(base_curves, other_curves):
    """其他文件夹曲线组相对 baseline 曲线组的 Gap 中位值（dB）。

    口径：以 baseline 第一条曲线的频率网格为公共网格（限制在所有曲线
    的公共频段内），各曲线插值到该网格后文件夹内取均值，两组均值相减
    得 Gap 序列，取所有频点的中位值。
    返回 (gap_median, 频点数)；任一侧无曲线或公共频段不足 2 点返回 None。"""
    if not base_curves or not other_curves:
        return None
    grid = base_curves[0][0]
    lo = max(c[0][0] for c in base_curves + other_curves)
    hi = min(c[0][-1] for c in base_curves + other_curves)
    mask = (grid >= lo) & (grid <= hi)
    if int(mask.sum()) < 2:
        return None
    g = grid[mask]
    gap = mean_on_grid(other_curves, g) - mean_on_grid(base_curves, g)
    return float(np.median(gap)), int(mask.sum())


def parse_spec(text):
    """spec 输入框 -> float 或 None（留空/非法 = 无 spec，不判定）。"""
    try:
        return float(text.strip())
    except (ValueError, AttributeError):
        return None


def clean_files(val):
    """手动选择集合 {文件夹: [完整路径]} 的校验清洗；非法输入返回 {}。"""
    out = {}
    if isinstance(val, dict):
        for f, ps in val.items():
            if isinstance(f, str) and isinstance(ps, list):
                out[f] = [str(p) for p in ps]
    return out


# ---------------- 配置 / 状态持久化（只写 app_dir()） ----------------

def configs_path():
    return os.path.join(app_dir(), "calcompare_configs.json")


def state_path():
    return os.path.join(app_dir(), ".calcompare_state.json")


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=1)


# ---------------- 史密斯圆图 ----------------

def draw_smith_grid(ax):
    """画史密斯圆图底格：单位圆 + 实轴 + 等电阻圆 / 等电抗弧（浅色）。"""
    t = np.linspace(0, 2 * np.pi, 361)
    ax.plot(np.cos(t), np.sin(t), color="#888888", lw=1.0)
    ax.axhline(0, color="#bbbbbb", lw=0.6)
    for r in (0.33, 1.0, 3.0):            # 等电阻圆：圆心 (r/(r+1),0)
        c, rad = r / (r + 1), 1 / (r + 1)
        ax.plot(c + rad * np.cos(t), rad * np.sin(t),
                color="#dddddd", lw=0.5, zorder=0)
    for x in (-2.0, -1.0, -0.5, 0.5, 1.0, 2.0):
        # 等电抗弧：圆心 (1, 1/x)，半径 1/|x|，只保留单位圆内的部分
        cx, cy, rad = 1.0, 1.0 / x, 1.0 / abs(x)
        xs = cx + rad * np.cos(t)
        ys = cy + rad * np.sin(t)
        inside = xs ** 2 + ys ** 2 <= 1.0 + 1e-9
        ax.plot(np.ma.masked_where(~inside, xs),
                np.ma.masked_where(~inside, ys),
                color="#dddddd", lw=0.5, zorder=0)
    ax.set_aspect("equal")
    ax.set_xlim(-1.18, 1.18)
    ax.set_ylim(-1.18, 1.18)
    ax.set_xticks([])
    ax.set_yticks([])


SMITH_HELP = {
    "Short": (
        "史密斯圆图看法（Short 短路件）：\n\n"
        "正常形态：各频点沿圆图最外圈（|Γ|≈1）分布，并集中在最左端\n"
        "理想短路点 Γ=-1（图上 ★ 标注）附近，频点沿外圈缓慢移动。\n\n"
        "异常形态：\n"
        "· 轨迹钻进圆内（|Γ| 明显小于 1）——校准件有损耗或接触不良；\n"
        "· 频点明显偏离最外圈、成片向圆心收缩；\n"
        "· 相对 baseline（黑色粗线）整体偏移或离散跳动异常。\n\n"
        "对照图上 ★ 标注的理想点与外圈观察即可。"),
    "Open": (
        "史密斯圆图看法（Open 开路件）：\n\n"
        "正常形态：各频点沿圆图最外圈（|Γ|≈1）分布，并集中在最右端\n"
        "理想开路点 Γ=+1（图上 ★ 标注）附近；实际开路件常有少量\n"
        "边缘电容，频点会沿外圈从右端向下方缓慢爬升，属正常。\n\n"
        "异常形态：\n"
        "· 轨迹钻进圆内（|Γ| 明显小于 1）——有损耗或接触不良；\n"
        "· 频点明显偏离最外圈；\n"
        "· 相对 baseline（黑色粗线）整体偏移或离散跳动异常。\n\n"
        "对照图上 ★ 标注的理想点与外圈观察即可。"),
}


# ---------------- 标签页交互画布 ----------------

def _seg_nearest(px, mx, my):
    """点 (mx,my) 到折线 px (n,2 像素坐标) 各相邻线段的最短距离。

    向量化计算投影参数 t（裁剪到 [0,1]）后取投影点距离。
    返回 (距离², 线段起点序号, t)；n==0 返回 None，n==1 退化为到该点。"""
    n = len(px)
    if n == 0:
        return None
    if n == 1:
        return (float((px[0, 0] - mx) ** 2 + (px[0, 1] - my) ** 2), 0, 0.0)
    ax_, ay_ = px[:-1, 0], px[:-1, 1]
    vx, vy = px[1:, 0] - ax_, px[1:, 1] - ay_
    wx, wy = mx - ax_, my - ay_
    denom = vx * vx + vy * vy
    # 零长线段（重复点）投影参数取 0，即距离端点
    t = np.where(denom > 0,
                 (wx * vx + wy * vy) / np.where(denom > 0, denom, 1.0), 0.0)
    np.clip(t, 0.0, 1.0, out=t)
    d2 = (ax_ + t * vx - mx) ** 2 + (ay_ + t * vy - my) ** 2
    d2 = np.where(np.isfinite(d2), d2, np.inf)      # NaN 段不参与
    j = int(np.argmin(d2))
    if not np.isfinite(d2[j]):
        return None
    return (float(d2[j]), j, float(t[j]))


def _lerp_pts(a, j, t):
    """折线第 j 条线段的起点在数组 a 中按 t 插值（n==1 退化为该点）。"""
    if len(a) == 1:
        return float(a[0])
    return float(a[j]) + t * (float(a[j + 1]) - float(a[j]))


class _InteractiveCanvas(FigureCanvas):
    """比对标签页画布：右键框选放大（blitting）、双击/按钮复位、悬停拾取。

    自包含实现（思路借鉴 plot_canvas 的框选/悬停方案，不 import 其私有
    函数）：右键按下时 copy_from_bbox 快照背景，拖动中 restore_region +
    只画矩形 + blit，避免每次鼠标移动都全量重绘；快照失败（画布未渲染
    过/后端不支持）回退 draw_idle。悬停拾取按 HOVER_MIN_INTERVAL 节流，
    节流吞掉的最后一次事件到期补评估，避免鼠标快速移开时 tooltip 残留。"""

    PICK_TOL_PX = 15            # 悬停拾取容差（像素）
    HOVER_MIN_INTERVAL = 0.04   # 悬停拾取最小间隔（秒）

    def __init__(self, fig, kind="db"):
        super().__init__(fig)
        self.ax = fig.axes[0]
        self.kind = kind            # "db" / "smith"：悬停坐标格式
        self._hover_lines = []      # [(Line2D, 显示名, 颜色)]
        self._home = None           # (xlim, ylim)：首次绘制后的初始范围
        self._zoom_start = None     # (x, y, xdata, ydata)
        self._zoom_rect = None
        self._zoom_bg = None        # 框选 blitting 背景快照（None=回退全量重绘）
        self._press_px = (0, 0)
        self._last_hover_ts = 0.0   # 上次悬停拾取时间（节流用）
        self._hover_pending = None  # 被节流吞掉的最后一次悬停事件
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._eval_pending_hover)
        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("button_release_event", self._on_release)

    # ---- 视图复位 ----
    def save_home(self):
        """记录初始坐标范围（首次绘制完成后调用，供复位用）。"""
        self._home = (self.ax.get_xlim(), self.ax.get_ylim())

    def reset_view(self):
        if self._home is None:
            return
        (x0, x1), (y0, y1) = self._home
        self.ax.set_xlim(x0, x1)
        self.ax.set_ylim(y0, y1)
        self.draw_idle()

    # ---- 悬停曲线注册 / 拾取 ----
    def add_hover_line(self, line, text):
        """注册一条可悬停拾取的曲线；text 为 tooltip 中的曲线名。"""
        self._hover_lines.append((line, text, line.get_color()))

    def _nearest_hover_line(self, event):
        """鼠标到已注册曲线（线段投影）最近位置。

        -> (距离² px, 显示名, 颜色, x, y)，x/y 为线段投影点的数据坐标；
        全部 numpy 向量化。"""
        best = None
        for line, text, color in self._hover_lines:
            xd, yd = line.get_data()
            if not len(xd):
                continue
            px = line.get_transform().transform(np.column_stack(
                (np.asarray(xd, dtype=float), np.asarray(yd, dtype=float))))
            res = _seg_nearest(px, event.x, event.y)
            if res is None:
                continue
            d2, j, t = res
            if best is None or d2 < best[0]:
                best = (d2, text, color,
                        _lerp_pts(xd, j, t), _lerp_pts(yd, j, t))
        return best

    def _fmt_coords(self, x, y):
        """悬停坐标格式化：smith 显示 Γ/|Γ|/角度，dB 图显示频率/幅度。"""
        if self.kind == "smith":
            g = complex(x, y)
            return (f"Γ = {x:+.3f}{'+' if y >= 0 else '-'}j{abs(y):.3f}",
                    f"|Γ| = {abs(g):.3f}    ∠ = {np.degrees(np.angle(g)):.1f}°")
        return (f"频率 = {x:.3f} GHz", f"幅度 = {y:+.2f} dB")

    def _show_hover_tip(self, event):
        """鼠标靠近曲线时显示曲线信息（色块 + 图例名 + 坐标）；重查找按
        HOVER_MIN_INTERVAL 节流。"""
        from html import escape
        now = time.monotonic()
        if now - self._last_hover_ts < self.HOVER_MIN_INTERVAL:
            # 节流窗口内只保留最后一次事件，到期补评估：否则鼠标快速
            # 移开曲线停下时，最后的「已离开」事件被丢弃，tooltip 残留
            self._hover_pending = event
            if not self._hover_timer.isActive():
                self._hover_timer.start(int(self.HOVER_MIN_INTERVAL * 1000))
            return
        self._last_hover_ts = now
        best = self._nearest_hover_line(event)
        if best is None or best[0] ** 0.5 > self.PICK_TOL_PX:
            QToolTip.hideText()
            return
        _d2, text, color, x, y = best
        lines = [f'<span style="color:{color};">■</span> {escape(text)}']
        lines += [escape(s) for s in self._fmt_coords(x, y)]
        QToolTip.showText(QCursor.pos(), "<br>".join(lines), self)

    def _eval_pending_hover(self):
        """节流期结束后补评估最后一次悬停事件（见 _show_hover_tip）。"""
        event, self._hover_pending = self._hover_pending, None
        if event is not None:
            self._last_hover_ts = 0.0     # 绕过节流直接评估
            self._show_hover_tip(event)

    # ---- 框选放大 ----
    def _on_press(self, event):
        if getattr(event, "dblclick", False) and event.button == 1:
            self.reset_view()               # 双击复位视图
            return
        if event.inaxes is not self.ax or event.button != 3:
            return
        QToolTip.hideText()
        self._zoom_start = (event.x, event.y, event.xdata, event.ydata)
        self._press_px = (event.x, event.y)
        # blitting：先截取不含矩形的背景快照，motion 中只恢复背景 +
        # 重画矩形 + blit，避免每次鼠标移动都全量 draw_idle
        try:
            self._zoom_bg = self.copy_from_bbox(self.ax.bbox)
        except Exception:  # noqa: BLE001 - 后端不支持 blitting 时回退
            self._zoom_bg = None
        self._zoom_rect = Rectangle(
            (event.xdata, event.ydata), 0, 0,
            fc="#0067c0", ec="#0067c0", lw=1.0, alpha=0.15, zorder=8,
            animated=self._zoom_bg is not None)
        self.ax.add_patch(self._zoom_rect)

    def _blit_zoom_rect(self):
        """框选矩形快速重绘：blitting 可用时只重画矩形区域。"""
        rect = self._zoom_rect
        if self._zoom_bg is None:
            self.draw_idle()                # 回退：全量重绘
            return
        try:
            self.restore_region(self._zoom_bg)
            self.ax.draw_artist(rect)
            self.blit(self.ax.bbox)
        except Exception:  # noqa: BLE001 - 背景失效（如拖拽中 resize）
            self._zoom_bg = None
            rect.set_animated(False)
            self.draw_idle()

    def _on_motion(self, event):
        if self._zoom_start is not None and self._zoom_rect is not None:
            if event.inaxes is self.ax and event.xdata is not None:
                _, _, x0, y0 = self._zoom_start
                self._zoom_rect.set_bounds(
                    min(x0, event.xdata), min(y0, event.ydata),
                    abs(event.xdata - x0), abs(event.ydata - y0))
                self._blit_zoom_rect()
            return
        if event.inaxes is not self.ax or event.xdata is None:
            QToolTip.hideText()
            return
        self._show_hover_tip(event)

    def _on_release(self, event):
        if self._zoom_start is None:
            return
        _, _, x0, y0 = self._zoom_start
        self._zoom_start = None
        self._zoom_bg = None
        if self._zoom_rect is not None:
            self._zoom_rect.remove()
            self._zoom_rect = None
        if (event.inaxes is self.ax and event.xdata is not None
                and abs(event.x - self._press_px[0]) > 6
                and abs(event.y - self._press_px[1]) > 6):
            x1, y1 = event.xdata, event.ydata
            if x0 != x1 and y0 != y1:       # 拖拽超过 6px 才视为框选
                self.ax.set_xlim(sorted((x0, x1)))
                self.ax.set_ylim(sorted((y0, y1)))
        self.draw_idle()


# ---------------- 后台扫描 ----------------

class FolderScanWorker(QThread):
    """后台线程深度扫描文件夹中的 SnP 文件（复用 finder.iter_folder）。"""

    sig_folder = pyqtSignal(str, list)   # 文件夹路径, [(snp 路径, 端口数)]
    sig_progress = pyqtSignal(int, int)  # 已完成文件夹数, 总数
    sig_done = pyqtSignal()

    def __init__(self, folders, parent=None):
        super().__init__(parent)
        self._folders = list(folders)
        self._abort = False

    def abort(self):
        self._abort = True

    def run(self):
        total = len(self._folders)
        for i, d in enumerate(self._folders):
            if self._abort:
                break
            files = []
            try:
                for h in finder.iter_folder(d):
                    p = h.fs_path()
                    files.append((p, file_nports(p)))
            except Exception as e:      # noqa: BLE001 - 单个文件夹失败不拖垮整体
                print(f"扫描文件夹失败 {d}: {e}")
            files.sort()
            self.sig_folder.emit(d, files)
            self.sig_progress.emit(i + 1, total)
        self.sig_done.emit()


# ---------------- 主窗口 ----------------

class CalCompareDialog(QDialog):
    """校准比对主窗口：文件夹 + 对比项目设置 + 配置复用 + 结果标签页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("校准比对")
        self.setWindowFlags(self.windowFlags() |
                            Qt.WindowMinMaxButtonsHint |
                            Qt.WindowCloseButtonHint)
        self.resize(1440, 900)
        self.setMinimumSize(1120, 700)

        self.folders = []               # 文件夹路径（按添加顺序）
        self.baseline = None            # 基准文件夹路径（默认第一个）
        self.folder_files = {}          # 文件夹 -> [snp 路径]
        self._folder_colors = {}        # 文件夹 -> 自定义颜色（hex，优先于调色板）
        self._nports = {}               # snp 路径 -> 端口数（扩展名解析缓存）
        self._ntwk_cache = {}           # snp 路径 -> ((mtime, size), skrf.Network)
        self._proj = {}                 # 项目键 -> {"checked","match","spec","files"}
        self._row_keys = []             # 项目表格当前行对应的项目键
        self._worker = None             # 后台扫描线程
        self._pending_scan = []         # 扫描中又有新文件夹加入时的排队
        self._popouts = {}              # 弹出中的分区 -> (弹窗, 原容器, 原索引, 分栏尺寸)

        root = QSplitter(Qt.Horizontal, self)
        root.setChildrenCollapsible(False)
        root.addWidget(self._build_left())
        root.addWidget(self._build_right())
        # 左右 1:2 按比例分配：初始尺寸成比例，窗口缩放时按 stretch 同步自适应
        root.setStretchFactor(0, 1)
        root.setStretchFactor(1, 2)
        root.setSizes([480, 960])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addWidget(root)

        self._rebuild_project_rows()
        self._refresh_config_list()
        self._restore_state()

    # ---------------- 界面构建 ----------------
    def _build_left(self):
        side = QWidget()
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(6)

        # ---- 文件夹列表区 ----
        lb = QLabel("<b>对比文件夹</b>（第一个默认为基准 ★；可拖入多个文件夹，"
                    "Ctrl/Shift 多选后右键/Del 删除）")
        lb.setWordWrap(True)
        v.addWidget(lb)
        row = QHBoxLayout()
        self.btn_add_dir = QPushButton("添加文件夹…")
        self.btn_add_dir.clicked.connect(self._add_dir)
        self.btn_set_base = QPushButton("设为基准")
        self.btn_set_base.setToolTip("把选中的文件夹设为基准（baseline）")
        self.btn_set_base.clicked.connect(self._set_baseline)
        self.btn_color = QPushButton("颜色…")
        self.btn_color.setToolTip("自定义选中文件夹的曲线颜色（双击列表项同效）")
        self.btn_color.clicked.connect(lambda: self._pick_folder_color())
        self.btn_reset = QPushButton("重置窗口")
        self.btn_reset.setToolTip("清空文件夹/项目设置/结果（配置库不动）")
        self.btn_reset.clicked.connect(self.reset_window)
        row.addWidget(self.btn_add_dir)
        row.addWidget(self.btn_set_base)
        row.addWidget(self.btn_color)
        row.addWidget(self.btn_reset)
        row.addStretch(1)
        v.addLayout(row)
        self.folder_list = DropListWidget(os.path.isdir, self.add_folders)
        self.folder_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.folder_list.setMaximumHeight(110)
        self.folder_list.itemDoubleClicked.connect(self._pick_folder_color)
        self._sc_del_folder = attach_delete_menu(
            self.folder_list, self._del_folders)
        v.addWidget(self.folder_list)
        # 扫描结果：按文件夹分组（可折叠）展示识别出的 SnP 文件
        self.file_tree = QTreeWidget()
        self.file_tree.setHeaderLabels(["扫描到的 SnP 文件（按文件夹分组）"])
        self.file_tree.setMaximumHeight(170)
        v.addWidget(self.file_tree)
        self.progress = QProgressBar()
        self.progress.setFormat("扫描中 %p%")
        self.progress.hide()
        v.addWidget(self.progress)
        self.lbl_scan = QLabel("尚未添加文件夹")
        self.lbl_scan.setObjectName("hint")
        v.addWidget(self.lbl_scan)

        # ---- 对比项目区（可弹出编辑） ----
        self._sec_projects = QWidget()
        sv = QVBoxLayout(self._sec_projects)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(6)
        hdr = QHBoxLayout()
        lb = QLabel("<b>对比项目</b>（勾选参与比对的项目；"
                    "参与文件 = 匹配串命中（多个子串用空格/逗号分隔，"
                    "命中其一即可）∪ 「选择文件…」手动勾选；"
                    "spec 仅 Load/Thru 判定用，留空=不判定）")
        lb.setWordWrap(True)        # 不换行会撑宽滚动区内容、右側被裁切
        hdr.addWidget(lb, 1)
        hdr.addWidget(self._popout_btn(self._sec_projects, "对比项目"))
        sv.addLayout(hdr)
        self.proj_table = QTableWidget(0, 4)
        self.proj_table.setHorizontalHeaderLabels(
            ["选", "项目", "文件名匹配", "spec (dB)"])
        hh = self.proj_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        self.proj_table.setColumnWidth(0, 30)
        self.proj_table.setColumnWidth(1, 64)
        self.proj_table.setColumnWidth(3, 70)
        self.proj_table.verticalHeader().setVisible(False)
        self.proj_table.verticalHeader().setDefaultSectionSize(36)
        self.proj_table.setMaximumHeight(300)
        self.proj_table.itemChanged.connect(self._on_proj_item)
        self.proj_table.itemSelectionChanged.connect(self._refresh_match_view)
        sv.addWidget(self.proj_table)
        row = QHBoxLayout()
        self.btn_pick_files = QPushButton("选择文件…")
        self.btn_pick_files.setToolTip(
            "手动勾选当前选中项目的参与文件（与匹配串命中取并集）")
        self.btn_pick_files.clicked.connect(self._pick_files)
        self.lbl_pick = QLabel("")
        self.lbl_pick.setObjectName("hint")
        row.addWidget(self.btn_pick_files)
        row.addWidget(self.lbl_pick, 1)
        sv.addLayout(row)
        self.match_view = QPlainTextEdit()
        self.match_view.setReadOnly(True)
        self.match_view.setPlaceholderText("选中一个项目行，这里实时列出"
                                           "各文件夹匹配到哪些文件")
        self.match_view.setMaximumHeight(120)
        sv.addWidget(self.match_view)
        v.addWidget(self._sec_projects)

        # ---- 配置区 ----
        lb = QLabel("<b>比对配置</b>（保存当前项目勾选/匹配串/spec，"
                    "选中即应用；同名覆盖）")
        lb.setWordWrap(True)
        v.addWidget(lb)
        self.ed_cfg_search = QLineEdit()
        self.ed_cfg_search.setPlaceholderText("搜索配置名…")
        self.ed_cfg_search.textChanged.connect(self._refresh_config_list)
        v.addWidget(self.ed_cfg_search)
        self.cfg_list = QListWidget()
        self.cfg_list.setMaximumHeight(110)
        self.cfg_list.itemClicked.connect(self._apply_config_item)
        v.addWidget(self.cfg_list)
        row = QHBoxLayout()
        self.btn_cfg_save = QPushButton("保存配置…")
        self.btn_cfg_save.clicked.connect(self._save_config)
        self.btn_cfg_del = QPushButton("删除配置")
        self.btn_cfg_del.clicked.connect(self._delete_config)
        row.addWidget(self.btn_cfg_save)
        row.addWidget(self.btn_cfg_del)
        row.addStretch(1)
        v.addLayout(row)

        self.btn_run = QPushButton("执行比对")
        self.btn_run.setStyleSheet("font-weight: bold;")
        self.btn_run.clicked.connect(self.run_compare)
        v.addWidget(self.btn_run)
        v.addStretch(1)
        # 左栏内容多，包一层滚动区：窗口不够高时各分区保持自然高度
        # 滚动查看，不再被垂直压缩到看不清
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        # 内容宽度跟随视口，只允许垂直滚动（竖滚动条占位会顶出横向条）
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(side)
        scroll.setMinimumWidth(360)
        return scroll

    def _build_right(self):
        w = QWidget()
        self._sec_results = w               # 整个右侧作为可弹出分区
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 0, 0, 0)
        hdr = QHBoxLayout()
        lb = QLabel("<b>比对结果</b>（每个勾选一个标签页；"
                    "baseline 为黑色粗线，其余文件夹按配色区分；"
                    "右键框选放大，双击复位，悬停查看曲线）")
        hdr.addWidget(lb, 1)
        hdr.addWidget(self._popout_btn(w, "比对结果"))
        v.addLayout(hdr)
        self.tabs = QTabWidget()
        bar = self.tabs.tabBar()            # 标签宽度按内容，不省略
        bar.setExpanding(False)
        bar.setElideMode(Qt.ElideNone)
        bar.setUsesScrollButtons(True)
        # 单独加大内边距：长标签名 + 自定义关闭按钮都有足够空间
        bar.setStyleSheet("QTabBar::tab { padding: 8px 18px; }")
        v.addWidget(self.tabs, 1)
        return w

    # ---------------- 分区弹出 / 嵌回 ----------------
    def _popout_btn(self, section, title):
        b = QPushButton("弹出")
        b.setToolTip(f"把「{title}」弹出为独立窗口查看/编辑，关闭后自动回到原位")
        b.clicked.connect(lambda: self._popout(section, title))
        return b

    def _popout(self, section, title):
        """把分区从原容器移入非模态独立窗口；关闭弹窗自动嵌回原位。

        移动的是分区本体而非副本，因此弹窗里的编辑/图表交互直接生效。
        （思路照抄 finder._popout，容器兼容 QVBoxLayout 与 QSplitter。）"""
        pair = self._popouts.get(section)
        if pair:
            pair[0].raise_()
            pair[0].activateWindow()
            return
        container = section.parentWidget()
        if isinstance(container, QSplitter):
            idx = container.indexOf(section)
            sizes = container.sizes()
        else:
            lay = container.layout()
            idx = lay.indexOf(section)
            sizes = None
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setWindowFlags(Qt.Window |
                           Qt.WindowMinMaxButtonsHint |
                           Qt.WindowCloseButtonHint)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(8, 8, 8, 8)
        v.addWidget(section)
        dlg.resize(1000, 700)
        if section is self._sec_projects:
            self.proj_table.setMaximumHeight(16777215)  # 弹窗里表格不限高
        section.show()
        self._popouts[section] = (dlg, container, idx, sizes)
        dlg.finished.connect(lambda _r, s=section: self._dock_back(s))
        dlg.show()          # 非模态：主窗口与弹窗可同时操作

    def _dock_back(self, section):
        pair = self._popouts.pop(section, None)
        if not pair:
            return
        _dlg, container, idx, sizes = pair
        if isinstance(container, QSplitter):
            container.insertWidget(idx, section)
            if sizes:
                container.setSizes(sizes)   # 恢复弹出前的左右比例
        else:
            container.layout().insertWidget(idx, section)
        if section is self._sec_projects:
            self.proj_table.setMaximumHeight(300)
        section.show()

    # ---------------- 标签页自定义关闭按钮 ----------------
    def _make_tab_close_btn(self, tab):
        """标签关闭按钮：get_icon("close") 为 4 倍超采样图标（4K 清晰，
        Qt 默认关闭图标是低分辨率位图）；无边框透明底、hover 显底色。"""
        btn = QToolButton(self.tabs.tabBar())
        btn.setAutoRaise(True)
        btn.setFixedSize(16, 16)
        btn.setIcon(get_icon("close"))
        btn.setIconSize(QSize(12, 12))
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip("关闭此标签页")
        btn.setStyleSheet(
            # 全局 QToolButton 样式带 padding: 6px 10px，16px 小按钮的内容区
            # 会被挤成负数导致图标完全不绘制，必须显式清零
            "QToolButton { border: none; background: transparent;"
            "              padding: 0px; margin: 0px; }"
            "QToolButton:hover { background: #d0d0d0; border-radius: 4px; }")
        btn.clicked.connect(lambda _c=False, t=tab: self._close_tab(t))
        return btn

    def _close_tab(self, tab):
        idx = self.tabs.indexOf(tab)
        if idx >= 0:
            self.tabs.removeTab(idx)

    # ---------------- 文件夹列表 ----------------
    def _add_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择对比文件夹")
        if d:
            self.add_folders([d])

    def add_folders(self, paths):
        """添加文件夹（去重）并开始后台扫描；拖入和按钮都走这里。"""
        new = []
        for p in paths:
            p = os.path.normpath(p)
            if os.path.isdir(p) and p not in self.folders:
                self.folders.append(p)
                new.append(p)
        if not new:
            return
        if self.baseline is None:
            self.baseline = self.folders[0]     # 默认第一个是基准
        self._refresh_folder_list()
        self._start_scan(new)

    def _del_folders(self):
        sel = {it.data(Qt.UserRole) for it in self.folder_list.selectedItems()}
        if not sel:
            return
        self.folders = [f for f in self.folders if f not in sel]
        for f in sel:
            self.folder_files.pop(f, None)
            self._folder_colors.pop(f, None)
            for st in self._proj.values():      # 清掉引用该文件夹的手动选择
                if isinstance(st.get("files"), dict):
                    st["files"].pop(f, None)
        if self.baseline in sel:
            # 基准被删：顺延第一个文件夹
            self.baseline = self.folders[0] if self.folders else None
        self._refresh_folder_list()
        self._rebuild_project_rows()
        self._refresh_match_view()

    def _pick_folder_color(self, item=None):
        """自定义文件夹曲线颜色（QColorDialog）；双击列表项或点按钮进入。"""
        if item is None:
            items = self.folder_list.selectedItems()
            if not items:
                self.lbl_scan.setText("请先在文件夹列表中选中要改色的文件夹")
                return
            item = items[0]
        f = item.data(Qt.UserRole)
        if f not in self.folders:
            return
        cur = QColor(self._folder_color(self.folders.index(f), f))
        c = QColorDialog.getColor(
            cur, self, f"文件夹颜色 — {os.path.basename(f) or f}")
        if c.isValid():
            self._folder_colors[f] = c.name()
            self._refresh_folder_list()

    def _set_baseline(self):
        items = self.folder_list.selectedItems()
        if not items:
            self.lbl_scan.setText("请先在文件夹列表中选中要设为基准的文件夹")
            return
        self.baseline = items[0].data(Qt.UserRole)
        self._refresh_folder_list()

    def _refresh_folder_list(self):
        """重建文件夹列表项（★ + 底色标识基准）与扫描结果分组树。"""
        self.folder_list.blockSignals(True)
        self.folder_list.clear()
        for idx, f in enumerate(self.folders):
            mark = "★ " if f == self.baseline else ""
            it = QListWidgetItem(mark + f)
            it.setData(Qt.UserRole, f)
            # 色块图标显示当前曲线颜色（自定义色优先，双击可改）
            it.setIcon(color_icon(self._folder_color(idx, f), 14))
            if f == self.baseline:
                it.setBackground(BASELINE_BG)
                it.setToolTip("基准（baseline）文件夹")
            self.folder_list.addItem(it)
        self.folder_list.blockSignals(False)

        self.file_tree.clear()
        total = 0
        for f in self.folders:
            files = self.folder_files.get(f)
            mark = "★ " if f == self.baseline else ""
            if files is None:
                top = QTreeWidgetItem([f"{mark}{f}（扫描中…）"])
            else:
                top = QTreeWidgetItem(
                    [f"{mark}{f}（{len(files)} 个 SnP）"])
                total += len(files)
                for p in files:
                    QTreeWidgetItem(top, [os.path.basename(p)])
            top.setExpanded(True)
            self.file_tree.addTopLevelItem(top)
        n = len(self.folders)
        self.lbl_scan.setText(
            f"{n} 个文件夹，共识别 {total} 个 SnP 文件" if n
            else "尚未添加文件夹")
        self._refresh_match_view()

    # ---------------- 后台扫描 ----------------
    def _start_scan(self, folders):
        if self._worker is not None:            # 扫描中：排队，完成后接着扫
            self._pending_scan.extend(folders)
            return
        self.progress.setRange(0, len(folders))
        self.progress.setValue(0)
        self.progress.show()
        self._worker = FolderScanWorker(folders, self)
        self._worker.sig_folder.connect(self._on_folder_scanned)
        self._worker.sig_progress.connect(
            lambda d, t: self.progress.setValue(d))
        self._worker.sig_done.connect(self._on_scan_done)
        self._worker.start()

    def _on_folder_scanned(self, folder, files):
        if folder not in self.folders:      # 扫描期间被删除/重置，丢弃
            return
        self.folder_files[folder] = [p for p, _np in files]
        for p, np_ in files:
            self._nports[p] = np_
        self._refresh_folder_list()

    def _on_scan_done(self):
        self._worker = None
        self.progress.hide()
        # Thru 选项依赖端口数，扫描完成后重建项目表格（保留已填设置）
        self._rebuild_project_rows()
        if self._pending_scan:                  # 扫描期间又加了文件夹
            todo, self._pending_scan = self._pending_scan, []
            self._start_scan(todo)

    def _max_nports(self):
        """已扫描文件的最大端口数（Thru 选项依此生成）。"""
        vals = [self._nports.get(p, 0)
                for files in self.folder_files.values() for p in files]
        return max(vals, default=0)

    # ---------------- 对比项目表格 ----------------
    def _rebuild_project_rows(self):
        """按当前最大端口数重建项目行；已填写的勾选/匹配串/spec 按键保留。"""
        keys = FIXED_PROJECTS + thru_keys(self._max_nports())
        self._row_keys = keys
        self.proj_table.blockSignals(True)
        # 先销毁旧的编辑框：setCellWidget 覆盖 / removeCellWidget 都不会
        # 真正删除旧 widget（PyQt5 实测仍挂在视口子控件里），不删会堆在
        # 视口 (0,0) 处变成显示 placeholder 的幽灵控件
        for r in range(self.proj_table.rowCount()):
            for c in (2, 3):
                w = self.proj_table.cellWidget(r, c)
                if w is not None:
                    self.proj_table.removeCellWidget(r, c)
                    w.hide()
                    w.deleteLater()
        self.proj_table.setRowCount(len(keys))
        for r, key in enumerate(keys):
            st = self._proj.setdefault(
                key, {"checked": False, "match": "", "spec": "", "files": {}})
            it = QTableWidgetItem()
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable |
                        Qt.ItemIsSelectable)
            it.setCheckState(Qt.Checked if st["checked"] else Qt.Unchecked)
            self.proj_table.setItem(r, 0, it)
            name = QTableWidgetItem(key)
            name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.proj_table.setItem(r, 1, name)
            ed = QLineEdit(st["match"])
            ed.setPlaceholderText("如 THRU 12")
            ed.setToolTip("文件名包含该串即命中（不区分大小写）；\n"
                          "多个子串用空格/逗号分隔，命中其一即可（OR），\n"
                          "如 \"THRU LOAD\" 匹配文件名含 THRU 或 LOAD 的文件")
            ed.textChanged.connect(
                lambda t, k=key: self._on_match_changed(k, t))
            self.proj_table.setCellWidget(r, 2, ed)
            sp = QLineEdit(st["spec"])
            sp.setPlaceholderText("留空")
            sp.textChanged.connect(
                lambda t, k=key: self._proj[k].__setitem__("spec", t))
            self.proj_table.setCellWidget(r, 3, sp)
        self.proj_table.blockSignals(False)
        self._refresh_match_view()

    def _on_proj_item(self, item):
        if item.column() == 0 and 0 <= item.row() < len(self._row_keys):
            key = self._row_keys[item.row()]
            self._proj[key]["checked"] = item.checkState() == Qt.Checked

    def _on_match_changed(self, key, text):
        self._proj[key]["match"] = text
        row = self.proj_table.currentRow()
        if 0 <= row < len(self._row_keys) and self._row_keys[row] == key:
            self._refresh_match_view()          # 当前行匹配串：实时刷新

    def _refresh_match_view(self):
        row = self.proj_table.currentRow()
        if not (0 <= row < len(self._row_keys)):
            self.match_view.setPlainText("")
            self.lbl_pick.setText("")
            return
        key = self._row_keys[row]
        st = self._proj.get(key, {})
        match = st.get("match", "")
        manual_all = st.get("files", {})
        self.lbl_pick.setText(
            f"已手动选择 {sum(len(v) for v in manual_all.values())} 个文件")
        lines = [f"项目 {key}（匹配串 \"{match}\"）各文件夹参与文件"
                 "（匹配命中 n 个 + 手动选择 m 个）："]
        for f in self.folders:
            mark = "★ " if f == self.baseline else ""
            files = self.folder_files.get(f, [])
            hits = match_files(files, match)
            known = set(files)
            hitset = set(hits)
            extra = [p for p in manual_all.get(f, [])
                     if p in known and p not in hitset]
            names = "、".join(os.path.basename(p)
                              for p in hits + extra) or "（无参与文件）"
            lines.append(f"{mark}{f}（匹配 {len(hits)} 个 + 手动 "
                         f"{len(extra)} 个）: {names}")
        self.match_view.setPlainText("\n".join(lines))

    def _proj_files(self, key, folder):
        """项目 key 在某文件夹的参与文件：匹配串命中 ∪ 手动选择。

        手动选择按已扫描文件列表过滤（文件夹重扫/换机后失效项自动丢弃）。"""
        st = self._proj.get(key, {})
        files = self.folder_files.get(folder, [])
        out = match_files(files, st.get("match", ""))
        seen = set(out)
        known = set(files)
        for p in st.get("files", {}).get(folder, []):
            if p in known and p not in seen:
                seen.add(p)
                out.append(p)
        return out

    def _pick_files(self):
        """手动选择参与文件：按文件夹分组的勾选树，存为该项目手动选择集合。"""
        row = self.proj_table.currentRow()
        if not (0 <= row < len(self._row_keys)):
            self.lbl_scan.setText("请先在项目表格中选中一行，再点「选择文件…」")
            return
        key = self._row_keys[row]
        if not self.folders:
            self.lbl_scan.setText("请先添加对比文件夹")
            return
        st = self._proj.setdefault(
            key, {"checked": False, "match": "", "spec": "", "files": {}})
        # 勾选初始状态 = 当前参与文件（匹配串命中 ∪ 已手动选择）
        cur = set()
        for f in self.folders:
            cur.update(self._proj_files(key, f))
        dlg = QDialog(self)
        dlg.setWindowTitle(f"选择参与文件 — {key}")
        dlg.resize(560, 480)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel("勾选参与该项目比对的文件（按文件夹分组；"
                           "最终参与 = 匹配串命中 ∪ 此处勾选）："))
        tree = QTreeWidget()
        tree.setHeaderLabels(["文件"])
        for f in self.folders:
            mark = "★ " if f == self.baseline else ""
            files = self.folder_files.get(f, [])
            top = QTreeWidgetItem(
                [f"{mark}{os.path.basename(f) or f}（{len(files)} 个）"])
            top.setFlags(top.flags() | Qt.ItemIsUserCheckable |
                         Qt.ItemIsAutoTristate)
            top.setCheckState(0, Qt.Unchecked)
            top.setData(0, Qt.UserRole, f)
            top.setToolTip(0, f)
            for p in files:
                it = QTreeWidgetItem(top, [os.path.basename(p)])
                it.setFlags((it.flags() | Qt.ItemIsUserCheckable) &
                            ~Qt.ItemIsAutoTristate)
                it.setCheckState(
                    0, Qt.Checked if p in cur else Qt.Unchecked)
                it.setData(0, Qt.UserRole, p)
                it.setToolTip(0, p)
            tree.addTopLevelItem(top)
            top.setExpanded(True)
        v.addWidget(tree, 1)
        row2 = QHBoxLayout()
        b_all = QPushButton("全选")
        b_all.clicked.connect(
            lambda: self._set_tree_checks(tree, Qt.Checked))
        b_none = QPushButton("清空")
        b_none.clicked.connect(
            lambda: self._set_tree_checks(tree, Qt.Unchecked))
        b_ok = QPushButton("确定")
        b_ok.setDefault(True)
        b_ok.clicked.connect(dlg.accept)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        row2.addWidget(b_all)
        row2.addWidget(b_none)
        row2.addStretch(1)
        row2.addWidget(b_ok)
        row2.addWidget(b_cancel)
        v.addLayout(row2)
        if dlg.exec_() != QDialog.Accepted:
            return
        sel = {}
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            f = top.data(0, Qt.UserRole)
            paths = [top.child(j).data(0, Qt.UserRole)
                     for j in range(top.childCount())
                     if top.child(j).checkState(0) == Qt.Checked]
            if paths:
                sel[f] = paths
        st["files"] = sel
        self._refresh_match_view()

    @staticmethod
    def _set_tree_checks(tree, state):
        for i in range(tree.topLevelItemCount()):
            tree.topLevelItem(i).setCheckState(0, state)

    # ---------------- 网络加载（带缓存） ----------------
    def load_network(self, path):
        """skrf 读取 SnP；按 (mtime, size) 戳缓存，文件变动自动重读。"""
        try:
            st = os.stat(path)
            stamp = (st.st_mtime, st.st_size)
        except OSError:
            stamp = None
        ent = self._ntwk_cache.get(path)
        if ent is not None and ent[0] == stamp:
            return ent[1]
        nt = rf.Network(path)
        self._ntwk_cache[path] = (stamp, nt)
        return nt

    # ---------------- 执行比对 ----------------
    def checked_projects(self):
        return [k for k in self._row_keys if self._proj[k]["checked"]]

    def run_compare(self):
        """按勾选的项目生成标签页：绘图 + Gap 分析结果。"""
        if not self.folders:
            msgbox.information(self, "校准比对", "请先添加对比文件夹")
            return
        keys = [k for k in self.checked_projects()
                if self._proj[k]["match"].strip() or
                any(self._proj[k].get("files", {}).values())]
        if not keys:
            msgbox.information(
                self, "校准比对",
                "请至少勾选一个对比项目，并填写匹配串或用「选择文件…」"
                "手动选择参与文件")
            return
        # 收集各项目各文件夹的参与文件（匹配串命中 ∪ 手动选择），
        # 并统计需要加载的文件全集
        per_key = {}
        all_files = set()
        for k in keys:
            pf = {f: self._proj_files(k, f) for f in self.folders}
            per_key[k] = pf
            for v in pf.values():
                all_files.update(v)
        # 加载网络（带进度；已缓存的几乎瞬时）
        nets = {}
        self.progress.setRange(0, max(1, len(all_files)))
        self.progress.setFormat("读取 SnP %p%")
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        failed = []
        try:
            for i, p in enumerate(sorted(all_files)):
                try:
                    nets[p] = self.load_network(p)
                except Exception as e:  # noqa: BLE001 - 单个文件失败跳过
                    failed.append(f"{os.path.basename(p)}: {e}")
                self.progress.setValue(i + 1)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        if failed:
            msgbox.warning(self, "部分文件读取失败", "\n".join(failed))
        self.tabs.clear()
        for k in keys:
            self._build_tab(k, per_key[k], nets)
        if self.tabs.count():
            self.tabs.setCurrentIndex(0)

    def _folder_color(self, idx, folder):
        """文件夹曲线颜色：自定义色优先，否则基准黑色/调色板轮转。"""
        c = self._folder_colors.get(folder)
        if c:
            return c
        return BASELINE_COLOR if folder == self.baseline else \
            FOLDER_PALETTE[idx % len(FOLDER_PALETTE)]

    def _folder_label(self, folder):
        """图例标签：★? + 文件夹名 + 修改时间（读取失败则不加时间）。"""
        name = os.path.basename(folder) or folder
        try:
            mt = os.path.getmtime(folder)
        except OSError:
            mt = None
        if mt is not None:
            name += time.strftime(" (%m-%d %H:%M)", time.localtime(mt))
        return ("★ " if folder == self.baseline else "") + name

    def _build_tab(self, key, per_folder, nets):
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)               # 画布与 Gap 表格间留空隙
        # constrained_layout：给坐标轴标题预留空间，不被底部 Gap 表格遮挡
        fig = Figure(figsize=(6.4, 5.2), dpi=100, layout="constrained")
        ax = fig.add_subplot(111)
        kind = "smith" if key in ("Short", "Open") else "db"
        canvas = _InteractiveCanvas(fig, kind=kind)
        row = QHBoxLayout()
        if kind == "smith":
            b = QPushButton("如何看史密斯圆")
            b.setToolTip("正常/异常形态说明（配合图上 ★ 理想点标注查看）")
            b.clicked.connect(lambda _c=False, k=key: self._smith_help(k))
            row.addWidget(b)
        b2 = QPushButton("复位视图")
        b2.setToolTip("恢复初始坐标范围（双击图面同效）")
        b2.clicked.connect(canvas.reset_view)
        row.addWidget(b2)
        row.addStretch(1)
        hint = QLabel("右键框选放大 · 双击复位 · 悬停查看曲线")
        hint.setObjectName("hint")
        row.addWidget(hint)
        lay.addLayout(row)
        if kind == "smith":
            self._plot_smith(ax, key, per_folder, nets, canvas)
            lay.addWidget(canvas, 1)
        else:
            gap_curves = self._plot_db(ax, key, per_folder, nets, canvas)
            lay.addWidget(canvas, 1)
            table = QTableWidget(0, 4)
            table.setHorizontalHeaderLabels(
                ["文件夹", "参数", "Gap 中位值 (dB)", "判定"])
            table.horizontalHeader().setSectionResizeMode(
                QHeaderView.Interactive)
            table.horizontalHeader().setStretchLastSection(True)
            table.setEditTriggers(QTableWidget.NoEditTriggers)
            table.verticalHeader().setVisible(False)
            table.setMaximumHeight(220)
            self._fill_gap_table(table, key, gap_curves)
            # 列宽按内容自适应，最后一列拉伸填充剩余宽度
            table.resizeColumnsToContents()
            lay.addWidget(table)
            tab._gap_table = table      # 供测试取回结果
        canvas.draw()
        canvas.save_home()              # 记录初始范围供复位
        self.tabs.addTab(tab, key)
        self.tabs.tabBar().setTabButton(
            self.tabs.indexOf(tab), QTabBar.RightSide,
            self._make_tab_close_btn(tab))
        tab._ax = ax                    # 供测试检查绘图数据
        tab._canvas = canvas            # 供测试模拟交互

    def _plot_smith(self, ax, key, per_folder, nets, canvas=None):
        """Short/Open：史密斯圆图上画各参与文件的对角反射 S11、S22…。"""
        draw_smith_grid(ax)
        ideal = -1.0 if key == "Short" else 1.0
        ax.plot([ideal], [0], marker="*", color="#d13438", markersize=14,
                ls="none", zorder=10)
        ax.annotate(f"理想 {key} (Γ={ideal:+.0f})", (ideal, 0),
                    textcoords="offset points", xytext=(0, -16 if ideal < 0
                                                        else 10),
                    ha="center", color="#d13438", fontsize=9)
        for idx, f in enumerate(self.folders):
            paths = [p for p in per_folder.get(f, []) if p in nets]
            if not paths:
                continue
            is_base = f == self.baseline
            color = self._folder_color(idx, f)
            label = self._folder_label(f)
            first = True
            for p in paths:
                nt = nets[p]
                for i in range(nt.nports):
                    g = nt.s[:, i, i]
                    ln, = ax.plot(g.real, g.imag, color=color,
                                  lw=2.0 if is_base else 1.0,
                                  alpha=0.95 if is_base else 0.7,
                                  zorder=5 if is_base else 3,
                                  label=label if first else None)
                    if canvas is not None:      # 悬停拾取注册
                        canvas.add_hover_line(
                            ln, f"{label} · {os.path.basename(p)} "
                                f"· S{i + 1}{i + 1}")
                    first = False
        ax.set_title(f"{key} — 对角反射 S11…Snn（{len(self.folders)} 个文件夹）")
        ax.legend(fontsize=8, loc="upper right")

    def _plot_db(self, ax, key, per_folder, nets, canvas=None):
        """Load/Thru：幅度 dB-频率曲线；返回 {文件夹: {参数: [(f,db)]}}。

        细线为单个文件，粗线为文件夹均值（Gap 分析用的就是这组曲线）。"""
        folder_curves = {}
        for idx, f in enumerate(self.folders):
            nts = [nets[p] for p in per_folder.get(f, []) if p in nets]
            if key == "Load":
                nmax = max((nt.nports for nt in nts), default=0)
                params = [(i, i) for i in range(1, nmax + 1)]
            else:
                params = [thru_ports(key)]
            is_base = f == self.baseline
            color = self._folder_color(idx, f)
            label = self._folder_label(f)
            cdict = {}
            for (m, n) in params:
                curves = param_curves(nts, m, n)
                if not curves:
                    continue
                pname = f"S{m}{n}"
                cdict[pname] = curves
                for fq, db in curves:               # 单文件细线
                    ln, = ax.plot(fq / 1e9, db, color=color, lw=0.8,
                                  alpha=0.30 if not is_base else 0.45,
                                  zorder=2)
                    if canvas is not None:
                        canvas.add_hover_line(ln, f"{label} · {pname} · 单文件")
                grid = curves[0][0]                 # 文件夹均值粗线
                mean_db = mean_on_grid(curves, grid)
                mean_text = (f"{label} {pname} 均值 (n={len(curves)})")
                ln, = ax.plot(grid / 1e9, mean_db, color=color,
                              lw=2.2 if is_base else 1.6,
                              zorder=5 if is_base else 4,
                              label=mean_text)
                if canvas is not None:
                    canvas.add_hover_line(ln, mean_text)
            folder_curves[f] = cdict
        ax.set_xlabel("频率 (GHz)")
        ax.set_ylabel("幅度 (dB)")
        ax.set_title(f"{key} — 幅度 dB（粗线=文件夹均值，细线=单个文件）")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
        return folder_curves

    def _fill_gap_table(self, table, key, folder_curves):
        """Gap 分析：各文件夹均值曲线相对 baseline 均值的 Gap 中位值。"""
        base = folder_curves.get(self.baseline, {})
        spec = parse_spec(self._proj[key]["spec"])
        for f in self.folders:
            if f == self.baseline:
                continue
            for pname in sorted(base):
                res = gap_to_baseline(base[pname],
                                      folder_curves.get(f, {}).get(pname, []))
                if res is None:
                    continue
                gap, _npts = res
                judge = "—" if spec is None else \
                    ("Pass" if abs(gap) <= spec else "Fail")
                r = table.rowCount()
                table.insertRow(r)
                table.setItem(r, 0, QTableWidgetItem(os.path.basename(f)))
                table.setItem(r, 1, QTableWidgetItem(pname))
                table.setItem(r, 2, QTableWidgetItem(f"{gap:+.2f}"))
                it = QTableWidgetItem(judge)
                if judge == "Pass":
                    it.setForeground(QColor("#107c10"))
                elif judge == "Fail":
                    it.setForeground(QColor("#d13438"))
                table.setItem(r, 3, it)
                tip = (f"Gap 中位值 {gap:+.2f} dB（较 baseline "
                       f"{'偏高' if gap > 0 else '偏低' if gap < 0 else '持平'}"
                       f"{'' if spec is None else f'，spec ±{spec:g} dB'}）")
                for c in range(4):
                    table.item(r, c).setToolTip(tip)
        if table.rowCount() == 0:
            table.insertRow(0)
            table.setSpan(0, 0, 1, 4)
            table.setItem(0, 0, QTableWidgetItem(
                "无 Gap 结果（baseline 或其他文件夹没有匹配到文件）"))

    def _smith_help(self, key):
        msgbox.information(self, f"如何看史密斯圆 — {key}", SMITH_HELP[key])

    # ---------------- 配置保存 / 复用 ----------------
    def _load_configs(self):
        d = load_json(configs_path(), {})
        return d if isinstance(d, dict) else {}

    def current_config_data(self):
        """当前项目设置（勾选/匹配串/spec）打包为可保存的配置数据。"""
        return {"projects": {k: dict(self._proj[k]) for k in self._row_keys}}

    def _refresh_config_list(self):
        flt = self.ed_cfg_search.text().strip().casefold()
        self.cfg_list.clear()
        for name in sorted(self._load_configs()):
            if flt and flt not in name.casefold():
                continue
            QListWidgetItem(name, self.cfg_list)

    def _save_config(self):
        name, ok = QInputDialog.getText(self, "保存配置", "配置名称：")
        name = name.strip()
        if not ok or not name:
            return
        configs = self._load_configs()
        if name in configs and msgbox.question(
                self, "覆盖确认",
                f"配置「{name}」已存在，是否覆盖？") != QMessageBox.Yes:
            return
        configs[name] = self.current_config_data()
        save_json(configs_path(), configs)
        self._refresh_config_list()

    def _delete_config(self):
        it = self.cfg_list.currentItem()
        if it is None:
            self.lbl_scan.setText("请先在配置列表中选中要删除的配置")
            return
        name = it.text()
        if msgbox.question(self, "删除确认",
                           f"确定删除配置「{name}」？") != QMessageBox.Yes:
            return
        configs = self._load_configs()
        configs.pop(name, None)
        save_json(configs_path(), configs)
        self._refresh_config_list()

    def _apply_config_item(self, item):
        self.apply_config(item.text())

    def apply_config(self, name):
        """应用配置：把保存的勾选/匹配串/spec/手动选择落到当前项目设置上。"""
        data = self._load_configs().get(name)
        if not data:
            return False
        for key, st in data.get("projects", {}).items():
            if key in self._row_keys and isinstance(st, dict):
                self._proj.setdefault(
                    key, {"checked": False, "match": "", "spec": "",
                          "files": {}})
                self._proj[key].update(
                    {k: st.get(k, self._proj[key][k])
                     for k in ("checked", "match", "spec")})
                if "files" in st:       # 旧格式配置无此键：保持现状
                    self._proj[key]["files"] = clean_files(st["files"])
        self._rebuild_project_rows()
        return True

    # ---------------- 状态持久化 / 重置 ----------------
    def _save_state(self):
        save_json(state_path(), {
            "folders": self.folders,
            "baseline": self.baseline,
            "projects": self._proj,
            "folder_colors": self._folder_colors,
        })

    def _restore_state(self):
        data = load_json(state_path(), {})
        if not isinstance(data, dict):
            return
        projs = data.get("projects")
        if isinstance(projs, dict):
            for k, st in projs.items():
                if isinstance(st, dict):
                    self._proj[k] = {"checked": bool(st.get("checked")),
                                     "match": str(st.get("match", "")),
                                     "spec": str(st.get("spec", "")),
                                     "files": clean_files(st.get("files"))}
        colors = data.get("folder_colors")      # 旧格式状态无此键
        if isinstance(colors, dict):
            self._folder_colors = {str(f): str(c) for f, c in colors.items()
                                   if isinstance(c, str)}
        folders = [f for f in data.get("folders", []) if os.path.isdir(f)]
        base = data.get("baseline")
        if folders:
            self.add_folders(folders)           # 自动重新扫描
            if base in self.folders:
                self.baseline = base
                self._refresh_folder_list()
        self._rebuild_project_rows()

    def reset_window(self):
        """清空文件夹/项目设置/结果；配置库（calcompare_configs.json）不动。"""
        if self._worker is not None:
            self._worker.abort()
            self._worker = None
            self.progress.hide()
        self._pending_scan = []
        self.folders = []
        self.baseline = None
        self.folder_files = {}
        self._folder_colors = {}
        self._proj = {}
        self.tabs.clear()
        self._refresh_folder_list()
        self._rebuild_project_rows()
        self.lbl_scan.setText("已重置：文件夹/项目设置/结果已清空（配置库未动）")

    # ---------------- 关闭 ----------------
    def closeEvent(self, e):
        # 分区弹出状态下直接关主窗口：先关弹窗（finished 信号自动嵌回，
        # 避免弹窗持有已拆分的分区）
        for _section, pair in list(self._popouts.items()):
            pair[0].close()
        # 关闭时保存窗口状态（文件夹/基准/项目设置），再次打开自动恢复
        if self._worker is not None:
            self._worker.abort()
            self._worker.wait(2000)
            self._worker = None
        try:
            self._save_state()
        except OSError as ex:
            print(f"校准比对状态保存失败: {ex}")
        super().closeEvent(e)
