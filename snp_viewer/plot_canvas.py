"""绘图画布：幅度/相位/群延时/SWR/实虚部/TDR/TDT/史密斯圆图，
以及标记(Marker)、常数线及交点拟合计算、缩放/平移交互。"""
import time

import numpy as np
import matplotlib

matplotlib.use("Qt5Agg")
# 中文坐标轴标签字体（Windows 自带微软雅黑，兜底 Segoe UI/无衬线）
matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "Segoe UI",
                                          "SimHei", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.collections import LineCollection
from matplotlib.figure import Figure
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QCursor, QImage, QKeySequence
from PyQt5.QtWidgets import QApplication, QShortcut, QToolTip

from .models import Trace, parse_param, eng

PLOT_TYPES = [
    ("mag", "幅度 (dB)"),
    ("phase", "相位 (°)"),
    ("gd", "群延时 (ns)"),
    ("swr", "驻波比 (SWR)"),
    ("real", "实部"),
    ("imag", "虚部"),
    ("tdr", "TDR 阻抗"),
    ("tdt", "TDT 传输"),
    ("smith", "史密斯圆图"),
]
PLOT_LABELS = dict(PLOT_TYPES)
CARTESIAN = {k for k, _ in PLOT_TYPES} - {"smith"}

_YLABEL = {
    "mag": "幅度 (dB)", "phase": "相位 (°)", "gd": "群延时 (ns)",
    "swr": "SWR", "real": "实部", "imag": "虚部", "tdr": "阻抗 (Ω)",
    "tdt": "传输系数",
}

# TDR/TDT 时域重采样网格点数上限：个别异常密集点（ percentile(5) 仍可能
# 很小）不能把网格撑爆；skrf 内部 pad=4*n，8192 -> 32k 点 FFT 无压力
_TD_MAX_N = 8192

# X 轴为时间的图表类型（秒 -> 纳秒显示）
_TIME_TYPES = ("tdr", "tdt")

# Trace.style（matplotlib 线型记号）-> LineCollection 的线型名
_LC_LINESTYLES = {"-": "solid", "--": "dashed", ":": "dotted",
                  "-.": "dashdot"}


def _uniform_freq_grid(ntwk):
    """step_response 前置处理：非等距频点重采样到等距网格。

    step_response 要求频点等距（sweep_type=='lin'）：严重不等距时
    skrf 抛 NotImplementedError，轻微不等距（rtol 容差内）不报错但按
    固定 df 计算时间轴、结果是错的。这里先自行检测等距性（阈值比 skrf
    严格得多），不等距时线性插值重采样到等距网格（避免 cubic 过冲）。

    目标间隔取较细一侧而非平均值：df_target = max(percentile(df, 5),
    span/(_TD_MAX_N-1))。按平均间隔重采样会抽稀「前段 10MHz、中段
    0.2MHz、后段 1MHz」这类文件里的密集段，时间窗 T=1/df 也被平均
    间隔决定，丢掉密集段本可提供的长时间窗（远端反射看不到）。
    用 percentile(5) 而不是 min，避免单对异常近的点触发点数上限。
    等距时原样返回。"""
    f = ntwk.f
    df = np.diff(f)
    if len(df) == 0 or np.ptp(df) <= 1e-3 * abs(df.mean()):
        return ntwk
    span = f[-1] - f[0]
    df_target = max(np.percentile(df, 5), span / (_TD_MAX_N - 1))
    n = int(round(span / df_target)) + 1
    return ntwk.interpolate(np.linspace(f[0], f[-1], n))


def tdr_impedance(ntwk, m, n):
    """用 scikit-rf 的 step_response 计算 TDR 阶跃响应阻抗。

    加窗 -> IFFT -> 阶跃反射系数 rho(t) -> z = z0*(1+rho)/(1-rho)。
    返回 (t, z)，时间轴只保留上升沿之后部分。

    非等距频点先经 _uniform_freq_grid 重采样（目标间隔取较细一侧，
    上限 _TD_MAX_N 点）。"""
    import warnings

    import skrf as rf

    s = ntwk.s[:, m, n]
    if len(s) < 4:
        return None
    z0 = float(np.real(ntwk.z0[0, m]))
    ntwk = _uniform_freq_grid(ntwk)
    s = ntwk.s[:, m, n]
    sub = rf.Network(frequency=ntwk.frequency, s=s.reshape(-1, 1, 1), z0=z0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # 频率不从 0 开始的提示，DC 由 skrf 外推
        t, rho = sub.step_response(window="hamming", pad=4 * len(s))
    with np.errstate(divide="ignore", invalid="ignore"):
        z = z0 * (1.0 + rho) / (1.0 - rho)
    # rho 接近/越过 1 时阻抗发散，裁剪到常规 TDR 显示范围
    z = np.clip(np.real(z), 0.0, 10.0 * z0)
    keep = t >= -0.02 * (t[-1] - t[0])
    return t[keep], z[keep]


def tdt_response(ntwk, m, n):
    """用 scikit-rf 的 step_response 计算 TDT 时域阶跃传输响应。

    加窗 -> IFFT -> 阶跃传输系数 y(t)，取实部返回 (t, y)。
    一般用于传输参数（如 S21），但不限制 m/n 组合（用户自选参数）。
    传输值正常在 -1~1 附近，不做裁剪；时间轴截取策略同 TDR。

    非等距频点先经 _uniform_freq_grid 重采样（与 TDR 共用）。"""
    import warnings

    import skrf as rf

    s = ntwk.s[:, m, n]
    if len(s) < 4:
        return None
    z0 = float(np.real(ntwk.z0[0, n]))
    ntwk = _uniform_freq_grid(ntwk)
    s = ntwk.s[:, m, n]
    sub = rf.Network(frequency=ntwk.frequency, s=s.reshape(-1, 1, 1), z0=z0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # 频率不从 0 开始的提示，DC 由 skrf 外推
        t, y = sub.step_response(window="hamming", pad=4 * len(s))
    keep = t >= -0.02 * (t[-1] - t[0])
    return t[keep], np.real(y)[keep]


def _lttb(x, y, threshold):
    """LTTB（最大三角三桶）降采样：在保持曲线视觉形状的前提下抽稀点数。

    首尾点必定保留；threshold < 3 或点数不足时原样返回。"""
    n = len(x)
    if n <= threshold or threshold < 3:
        return x, y
    bucket = (n - 2) / (threshold - 2)
    idx = [0]
    a = 0                       # 上一个被选中的点
    for i in range(threshold - 2):
        start = int(np.floor((i + 1) * bucket)) + 1
        end = min(int(np.floor((i + 2) * bucket)) + 1, n)
        # 下一个桶的均值点
        nstart = int(np.floor((i + 2) * bucket)) + 1
        nend = min(int(np.floor((i + 3) * bucket)) + 1, n)
        if nend > nstart:
            ax, ay = x[nstart:nend].mean(), y[nstart:nend].mean()
        else:
            ax, ay = x[-1], y[-1]
        xs, ys = x[start:end], y[start:end]
        area = np.abs((x[a] - ax) * (ys - y[a])
                      - (x[a] - xs) * (ay - y[a]))
        a = start + int(np.argmax(area))
        idx.append(a)
    idx.append(n - 1)
    sel = np.asarray(idx)
    return x[sel], y[sel]


def _seg_nearest(px, mx, my, valid=None):
    """点 (mx,my) 到折线 px (n,2 像素坐标) 各相邻线段的最短距离。

    向量化计算投影参数 t（裁剪到 [0,1]）后取投影点距离。
    valid（长度 n-1 的 bool 数组）可屏蔽跨曲线边界的伪线段
    （LineCollection 拼接数组用）。返回 (距离², 线段起点序号, t)，
    n==0 返回 None，n==1 退化为到该点的距离（t=0）。"""
    n = len(px)
    if n == 0:
        return None
    if n == 1:
        d2 = float((px[0, 0] - mx) ** 2 + (px[0, 1] - my) ** 2)
        return (d2, 0, 0.0)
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
    if valid is not None:
        d2 = np.where(valid, d2, np.inf)
    j = int(np.argmin(d2))
    if not np.isfinite(d2[j]):
        return None
    return (float(d2[j]), j, float(t[j]))


def _lerp_pts(arr, j, t):
    """按投影参数 t 在相邻显示点 arr[j] / arr[j+1] 间线性插值；
    端点缺失或结果非有限值时回退到 arr[j]。"""
    a = float(arr[j])
    b = float(arr[j + 1]) if j + 1 < len(arr) else a
    v = a + t * (b - a)
    return v if np.isfinite(v) else a


def trace_xy(ntwk, param, ptype):
    """从 skrf.Network 中取某条曲线在指定图表类型下的 (x, y) 数据。"""
    m, n = parse_param(param)
    s = ntwk.s[:, m, n]
    f = ntwk.f
    if ptype == "mag":
        return f, 20.0 * np.log10(np.abs(s) + 1e-15)
    if ptype == "phase":
        return f, np.degrees(np.unwrap(np.angle(s)))
    if ptype == "gd":
        return f, -np.gradient(np.unwrap(np.angle(s)), 2 * np.pi * f) * 1e9
    if ptype == "swr":
        g = np.clip(np.abs(s), 0.0, 0.99999)
        return f, (1.0 + g) / (1.0 - g)
    if ptype == "real":
        return f, s.real
    if ptype == "imag":
        return f, s.imag
    if ptype == "tdr":
        return tdr_impedance(ntwk, m, n)
    if ptype == "tdt":
        return tdt_response(ntwk, m, n)
    raise ValueError(f"trace_xy 不支持类型 {ptype}")


def draw_smith_grid(ax):
    """绘制归一化史密斯圆图网格。"""
    t = np.linspace(0, 2 * np.pi, 720)
    grid_c, lw = "#c8c8c8", 0.6
    ax.plot(np.cos(t), np.sin(t), color="#9a9a9a", lw=0.9, zorder=1)  # 单位圆
    for r in (0.2, 0.5, 1.0, 2.0, 5.0):  # 等电阻圆
        c, rad = r / (1 + r), 1 / (1 + r)
        ax.plot(c + rad * np.cos(t), rad * np.sin(t), color=grid_c, lw=lw, zorder=1)
    ax.plot([-1, 1], [0, 0], color=grid_c, lw=lw, zorder=1)  # 实轴
    for x in (0.2, 0.5, 1.0, 2.0, 5.0):  # 等电抗弧（裁剪到单位圆内）
        cen, rad = 1.0, 1.0 / x
        xs = cen + rad * np.cos(t)
        for sign in (1, -1):
            ys = sign * rad * np.sin(t)
            mask = np.where(xs ** 2 + ys ** 2 <= 1.0001, 1.0, np.nan)
            ax.plot(xs * mask, ys * mask, color=grid_c, lw=lw, zorder=1)
    ax.set_aspect("equal")
    ax.set_xlim(-1.08, 1.08)
    ax.set_ylim(-1.08, 1.08)
    ax.axis("off")


class PlotCanvas(FigureCanvasQTAgg):
    """单个标签页中的图绘画布。"""

    sig_coords = pyqtSignal(str)          # 状态栏坐标显示
    sig_content_changed = pyqtSignal()    # 曲线/标记/常数线变化

    PICK_TOL_PX = 15
    DECIMATE_N = 2000        # 降采样目标点数（开启后每条曲线显示点数上限）
    POINTS_BUDGET = 120000   # 全部可见曲线的显示点数总预算（曲线多时自动摊薄）
    LEGEND_BEST_MAX = 25     # 曲线数超过此值时图例不再用 loc="best"（很慢）
    TDR_PROGRESS_MIN = 2     # TDR/TDT 曲线达到该数量时显示计算进度条
    LC_MIN_LINES = 60        # 可见曲线超过此值改用 LineCollection 批量渲染
    HOVER_MIN_INTERVAL = 0.04   # 悬停拾取最小间隔（秒），大量曲线时节流
    # 悬停“最近线段”精确模式的总显示点数上限：超出则回退到数据点 argmin
    # （旧行为），避免海量点下每次鼠标移动都做全量线段投影运算
    HOVER_SEG_MAX_PTS = 500000
    # 悬停小圆点指示的总显示点数上限：圆点跟随要 draw_idle 全量重绘，
    # 点太多时重绘本身已很慢，只保留 tooltip 不再画圆点
    HOVER_DOT_MAX_PTS = 250000
    PAN_DRAW_INTERVAL_MS = 33   # 中键平移重绘限频（~30fps）

    def __init__(self, parent=None):
        self.figure = Figure(tight_layout=True, facecolor="white")
        super().__init__(self.figure)
        self.setParent(parent)
        self.ax = self.figure.add_subplot(111)

        self.networks = {}          # path -> skrf.Network（由主窗口共享）
        self.traces = []            # list[Trace]
        self.plot_type = "mag"
        self.legend_on = True
        self.marker_mode = False
        self.zoom_mode = False
        self.scatter = False        # 散点图模式
        self.decimate = False       # 显示数据降采样（LTTB，仅影响显示）
        self._tdr_cache = {}        # (类型, file, param) -> (t, y)，TDR/TDT 计算结果缓存
        # 显示数据缓存：(file, param, plot_type, 降采样点数, 频率单位) -> (x, y)。
        # 缩放/平移/显隐切换只改坐标变换不改数据，命中缓存可跳过
        # log10/梯度/TDR/TDT/LTTB 等全部重算，多曲线重绘提速一个数量级
        self._disp_cache = {}
        self._dec_n_current = 0     # 当前生效的单曲线降采样点数（0 = 不抽稀）
        self.progress_host = None   # 提供 progress_begin/step/end 的对象（主窗口）
        self.markers = []           # dict(trace=int, x=float, y=float)
        self.const_lines = []       # dict(axis='x'|'y', value=float)
        self.custom_title = ""      # 自定义标题/轴名，空为默认
        self.custom_xlabel = ""
        self.custom_ylabel = ""
        self.freq_unit = "GHz"      # 频率类图表的 X 轴单位: GHz / MHz
        self.grid_step_x = None     # 网格间隔（显示单位），None 为自动
        self.grid_step_y = None

        self._line_artists = []     # [(trace_index, Line2D)]
        self._has_tooltips = False  # 是否有曲线带悬浮提示（Wafer Bin 描述等）
        self._px_cache = None       # 悬停拾取：Line2D 像素坐标缓存（视口相关）
        self._lc = None             # 多曲线快速渲染的 LineCollection（None 为 Line2D 模式）
        self._lc_traces = []        # 段序号 -> trace 索引
        self._lc_xy = []            # 段序号 -> (x, y) 显示坐标数组
        self._lc_pos = {}           # trace 索引 -> 段序号
        self._px_lc = None          # LineCollection 模式的拼接像素坐标缓存（视口相关）
        self._last_hover_ts = 0.0   # 上次悬停拾取时间（节流用）
        # 被节流吞掉的最后一次悬停事件：到期补评估一次，避免快速移开
        # 鼠标时 tooltip/圆点残留（最后那次"已离开"事件被节流丢弃）
        self._hover_pending = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._eval_pending_hover)
        self._hover_dot = None    # 悬停位置指示小圆点（Line2D，redraw 时重建）
        self._display_pts = 0     # 当前全部可见曲线的显示点总数（性能阈值用）
        self._panning = False
        self._zoom_start = None     # (x, y, xdata, ydata)
        self._zoom_rect = None
        self._zoom_bg = None      # 框选 blitting 的背景快照（press 时截取）
        self._press_px = (0, 0)
        # 中键平移重绘限频：motion 里 drag_pan 只改坐标范围，重绘按
        # PAN_DRAW_INTERVAL_MS 合并，避免每次 motion 都全量 draw_idle
        self._pan_pending = False
        self._pan_timer = QTimer(self)
        self._pan_timer.setSingleShot(True)
        self._pan_timer.setInterval(self.PAN_DRAW_INTERVAL_MS)
        self._pan_timer.timeout.connect(self._pan_redraw)

        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("button_release_event", self._on_release)
        self.mpl_connect("scroll_event", self._on_scroll)
        self.mpl_connect("resize_event", lambda _e: self._invalidate_px())

        # 点击画布后即可用 Ctrl+C 将图像复制到剪贴板（方便粘贴到 PPT）
        self.setFocusPolicy(Qt.ClickFocus)
        QShortcut(QKeySequence.Copy, self, context=Qt.WidgetShortcut,
                  activated=self.copy_to_clipboard)

    def copy_to_clipboard(self):
        """把当前图像以 PNG 渲染到剪贴板（150 dpi，白底）。"""
        import io
        buf = io.BytesIO()
        self.figure.savefig(buf, format="png", dpi=150, bbox_inches="tight",
                            facecolor="white")
        img = QImage.fromData(buf.getvalue())
        if img.isNull():
            return
        QApplication.clipboard().setImage(img)
        win = self.window()
        status = getattr(win, "statusBar", None)
        if callable(status):
            win.statusBar().showMessage("图像已复制到剪贴板", 2000)

    # ---------------- 数据管理 ----------------
    def has_trace(self, file_path, param):
        import os
        key = (os.path.abspath(file_path), param.upper())
        return any(t.key() == key for t in self.traces)

    def visible_indices(self):
        return [i for i, t in enumerate(self.traces)
                if t.visible and t.file in self.networks]

    def set_plot_type(self, ptype):
        if ptype == self.plot_type:
            return
        self.plot_type = ptype
        # 不同坐标系下旧的标记/常数线不再有意义
        self.markers.clear()
        self.const_lines.clear()
        if ptype == "smith" and self.zoom_mode:
            self.set_zoom_mode(False)
        self.redraw()

    def set_marker_mode(self, on):
        self.marker_mode = on
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)

    def set_zoom_mode(self, on):
        self.zoom_mode = on
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)

    def save_figure(self, path):
        self.figure.savefig(path, dpi=200, bbox_inches="tight",
                            facecolor="white")

    def set_texts(self, title=None, xlabel=None, ylabel=None):
        """由主窗口的文本编辑对话框调用；None 表示不修改，'' 表示恢复默认。"""
        if title is not None:
            self.custom_title = title
        if xlabel is not None:
            self.custom_xlabel = xlabel
        if ylabel is not None:
            self.custom_ylabel = ylabel
        self.redraw()

    def set_grid_steps(self, step_x=None, step_y=None):
        """设置网格间隔（显示单位），None 表示自动。"""
        self.grid_step_x = step_x
        self.grid_step_y = step_y
        self.redraw()

    def set_freq_unit(self, unit):
        """切换频率单位 GHz/MHz；已有标记/常数线/网格值按物理量换算。"""
        if unit == self.freq_unit:
            return
        old = self._x_factor()
        self.freq_unit = unit
        r = old / self._x_factor()   # 新显示值 = 旧显示值 * r
        for mk in self.markers:
            mk["x"] *= r
        for ln in self.const_lines:
            if ln["axis"] == "x":
                ln["value"] *= r
        if self.grid_step_x is not None:
            self.grid_step_x *= r
        self.redraw()

    _FREQ_FACTOR = {"GHz": 1e9, "MHz": 1e6}

    def _x_factor(self):
        """原始 X 数据( Hz / s ) -> 显示单位 的除数。"""
        if self.plot_type in _TIME_TYPES:
            return 1e-9              # 秒 -> 纳秒（x 除以该因子，即乘 1e9）
        return self._FREQ_FACTOR.get(self.freq_unit, 1e9)

    def _x_unit_str(self):
        return "ns" if self.plot_type in _TIME_TYPES else self.freq_unit

    def _default_xlabel(self):
        if self.plot_type in _TIME_TYPES:
            return "时间 (ns)"
        return f"频率 ({self.freq_unit})"

    def _eff_decimate_n(self, n_visible):
        """当前生效的单曲线降采样点数：曲线少时保持高分辨率，
        曲线多（>20）时按总点数预算摊薄，保证缩放/平移流畅。
        返回 0 表示不抽稀。"""
        if not self.decimate:
            return 0
        if n_visible <= 20:
            return self.DECIMATE_N
        return max(600, self.POINTS_BUDGET // n_visible)

    def _display_data(self, ntwk, param, file=None, dec_n=None):
        """trace_xy + X 轴换算到显示单位；失败或不可用返回 None。

        结果按 (file, param, 图表类型, 降采样点数, 频率单位) 缓存：
        缩放/平移/重绘时直接复用，不重复计算。
        file 用于 TDR/TDT 结果缓存（同一文件同一参数同一类型只算一次）。"""
        if dec_n is None:
            dec_n = self._dec_n_current
        key = (file, param, self.plot_type, dec_n, self.freq_unit)
        hit = self._disp_cache.get(key, 0)
        if hit != 0:
            return hit
        try:
            if self.plot_type in _TIME_TYPES and file is not None:
                tkey = (self.plot_type, file, param)  # 类型入键，tdr/tdt 不串味
                data = self._tdr_cache.get(tkey)
                if data is None:
                    func = (tdr_impedance if self.plot_type == "tdr"
                            else tdt_response)
                    data = func(ntwk, *parse_param(param))
                    if data is not None:
                        self._tdr_cache[tkey] = data
            else:
                data = trace_xy(ntwk, param, self.plot_type)
        except (ValueError, IndexError, NotImplementedError, RuntimeError):
            # 单条曲线数据不可用（含 skrf 时域变换失败）只跳过该曲线，
            # 不能让异常穿透 redraw 崩掉整个绘图
            data = None
        if data is not None:
            x, y = data
            x = x / self._x_factor()
            if dec_n and len(x) > dec_n:
                x, y = _lttb(x, y, dec_n)       # 仅抽稀显示，不改原始数据
            data = (x, y)
        self._disp_cache[key] = data
        return data

    # ---------------- 重绘 ----------------
    def redraw(self):
        self.ax.clear()
        self._line_artists = []
        self._lc = None
        self._lc_traces = []
        self._lc_xy = []
        self._lc_pos = {}
        self._hover_dot = None
        self._display_pts = 0
        self._invalidate_px()
        if self.plot_type == "smith":
            self._dec_n_current = 0
            draw_smith_grid(self.ax)
            datas = []          # (trace 索引, Trace, γ.real, γ.imag)
            for i in self.visible_indices():
                tr = self.traces[i]
                try:
                    m, n = parse_param(tr.param)
                    g = self.networks[tr.file].s[:, m, n]
                except (ValueError, IndexError):
                    continue
                # 史密斯圆图：网格与曲线都在 γ(反射系数) 平面
                datas.append((i, tr, g.real, g.imag))
            if len(datas) > self.LC_MIN_LINES:
                self._add_line_collection(datas, lw=1.7)
            else:
                for i, tr, xr, yi in datas:
                    line, = self.ax.plot(xr, yi, color=tr.color, lw=1.7,
                                         ls=tr.style,
                                         label=tr.label, zorder=3)
                    self._line_artists.append((i, line))
            self.ax.set_title(self.custom_title or "史密斯圆图 (归一化阻抗)",
                              fontsize=10)
        else:
            # ax.clear() 不会重置 aspect（matplotlib 的已知行为），
            # 从史密斯圆(equal)切回时必须显式恢复，否则坐标轴被压扁不可见
            self.ax.set_aspect("auto")
            self.ax.set_axis_on()
            vis = self.visible_indices()
            self._dec_n_current = self._eff_decimate_n(len(vis))
            host = self.progress_host
            use_prog = (self.plot_type in _TIME_TYPES and host is not None
                        and len(vis) >= self.TDR_PROGRESS_MIN)
            if use_prog:
                host.progress_begin(
                    len(vis), f"正在计算 {PLOT_LABELS[self.plot_type]} 曲线…")
            datas = []          # (trace 索引, Trace, x, y)
            try:
                for k, i in enumerate(vis):
                    tr = self.traces[i]
                    data = self._display_data(self.networks[tr.file],
                                              tr.param, file=tr.file)
                    if data is None:
                        continue
                    x, y = data
                    datas.append((i, tr, x, y))
                    if use_prog:
                        host.progress_step(k + 1)
            finally:
                if use_prog:
                    host.progress_end()
            # 曲线多（且非散点）时合并为 LineCollection 一次画完；
            # 散点/曲线少时保持逐条 Line2D（完整交互能力）
            if not self.scatter and len(datas) > self.LC_MIN_LINES:
                self._add_line_collection(datas, lw=1.5)
            else:
                for i, tr, x, y in datas:
                    if self.scatter:
                        line, = self.ax.plot(x, y, "o", ms=2.8, color=tr.color,
                                             alpha=0.75, label=tr.label,
                                             zorder=3)
                    else:
                        line, = self.ax.plot(x, y, color=tr.color, lw=1.5,
                                             ls=tr.style,
                                             label=tr.label, zorder=3)
                    self._line_artists.append((i, line))
            self.ax.grid(True, color="#e0e0e0", lw=0.7, alpha=0.9, zorder=0)
            self.ax.set_xlabel(self.custom_xlabel or self._default_xlabel())
            self.ax.set_ylabel(self.custom_ylabel or
                               _YLABEL.get(self.plot_type, ""))
            if self.custom_title:
                self.ax.set_title(self.custom_title, fontsize=10)
            self.ax.tick_params(labelsize=9)
            self._setup_axis_scales()

        # 两种分支的 datas 第 3 项都是 X/实部数组，长度即显示点数
        self._display_pts = sum(len(d[2]) for d in datas)
        # 悬停位置指示小圆点：复用同一 artist，set_data/set_color 更新
        self._hover_dot, = self.ax.plot([], [], "o", ms=6.5, mec="white",
                                        mew=1.0, alpha=0.95, zorder=9)

        if self.legend_on and (self._line_artists or self._lc is not None):
            self._draw_legend()

        self._draw_const_lines()
        self._draw_markers()
        pick_idx = (self._lc_traces if self._lc is not None
                    else [i for i, _ln in self._line_artists])
        self._has_tooltips = any(
            self.traces[i].tooltip for i in pick_idx if i < len(self.traces))
        self.draw_idle()
        self.sig_content_changed.emit()

    def _add_line_collection(self, datas, lw):
        """可见曲线多时的快速渲染：全部段合并为一个 LineCollection，
        一次绘制调用完成，避免成百上千个 Line2D 各自的渲染开销。"""
        segs, colors, styles = [], [], []
        for i, tr, x, y in datas:
            segs.append(np.column_stack((x, y)))
            colors.append(tr.color)
            styles.append(_LC_LINESTYLES.get(tr.style, "solid"))
            self._lc_traces.append(i)
            self._lc_xy.append((x, y))
        self._lc = LineCollection(segs, colors=colors, linewidths=lw,
                                  linestyles=styles, zorder=3)
        self.ax.add_collection(self._lc)
        # collection 不触发 plot 的自动定标，手动纳入数据范围
        self.ax.update_datalim(self._lc.get_datalim(self.ax.transData))
        self.ax.autoscale_view()
        self._lc_pos = {ti: p for p, ti in enumerate(self._lc_traces)}

    def _draw_legend(self):
        """图例统一用代理句柄（LineCollection 模式下曲线没有独立 Line2D）。
        曲线多时 loc="best" 要逐位置比对所有曲线包围盒，非常慢，且上百条
        图例会撑爆布局、遮盖图形：超过上限只显示前若干条。"""
        from matplotlib.lines import Line2D
        if self._lc is not None:
            entries = [(self.traces[i].color, self.traces[i].style,
                        self.traces[i].label)
                       for i in self._lc_traces if i < len(self.traces)]
        else:
            entries = [(ln.get_color(), ln.get_linestyle(), ln.get_label())
                       for _i, ln in self._line_artists]
        if not entries:
            return
        loc = "best"
        if len(entries) > self.LEGEND_BEST_MAX:
            total = len(entries)
            entries = entries[:self.LEGEND_BEST_MAX] + [
                ("none", "-", f"… 共 {total} 条曲线")]
            loc = "upper right"
        handles = [Line2D([0], [0], color=c, lw=1.5, ls=s, label=l)
                   for c, s, l in entries]
        leg = self.ax.legend(handles=handles, fontsize=8, loc=loc,
                             framealpha=0.9, edgecolor="#d0d0d0")
        leg.set_zorder(5)

    def _setup_axis_scales(self):
        """X 轴刻度只显示数值（单位在轴标题里）；网格间隔可自定义。"""
        from matplotlib.ticker import (AutoLocator, MultipleLocator,
                                       ScalarFormatter)
        fmt = ScalarFormatter()
        fmt.set_scientific(False)      # 不用科学计数/偏移量，只显示数值
        self.ax.xaxis.set_major_formatter(fmt)
        self.ax.yaxis.set_major_formatter(ScalarFormatter())
        if self.grid_step_x:
            self.ax.xaxis.set_major_locator(MultipleLocator(self.grid_step_x))
        else:
            self.ax.xaxis.set_major_locator(AutoLocator())
        if self.grid_step_y:
            self.ax.yaxis.set_major_locator(MultipleLocator(self.grid_step_y))
        else:
            self.ax.yaxis.set_major_locator(AutoLocator())

    def _draw_const_lines(self):
        if self.plot_type not in CARTESIAN:
            return
        for ln in self.const_lines:
            if ln["axis"] == "y":
                self.ax.axhline(ln["value"], color="#d83b01", ls="--",
                                lw=1.2, alpha=0.85, zorder=2)
            else:
                self.ax.axvline(ln["value"], color="#d83b01", ls="--",
                                lw=1.2, alpha=0.85, zorder=2)

    def _draw_markers(self):
        for mk in self.markers:
            if mk["trace"] >= len(self.traces):
                continue
            color = self.traces[mk["trace"]].color
            self.ax.plot([mk["x"]], [mk["y"]], "o", ms=8, mfc="none",
                         mec=color, mew=1.8, zorder=6)
            self.ax.annotate(self._marker_text(mk), (mk["x"], mk["y"]),
                             textcoords="offset points", xytext=(10, 10),
                             fontsize=8, color=color, zorder=7,
                             bbox=dict(boxstyle="round,pad=0.25", fc="white",
                                       ec=color, lw=0.7, alpha=0.9))

    # ---------------- 格式化 ----------------
    def format_x(self, v):
        if self.plot_type == "smith":
            return f"{v:.4g}"
        return f"{v:g} {self._x_unit_str()}"

    def format_y(self, v):
        fmt = {"mag": lambda y: f"{y:.3f} dB",
               "phase": lambda y: f"{y:.2f} °",
               "gd": lambda y: f"{y:.3f} ns",
               "tdr": lambda y: f"{y:.2f} Ω"}
        f = fmt.get(self.plot_type)
        return f(v) if f else eng(v)

    def _marker_text(self, mk):
        if self.plot_type == "smith":
            g = complex(mk["x"], mk["y"])
            z = (1 + g) / (1 - g) if abs(1 - g) > 1e-12 else complex("inf")
            return f"z = {z.real:.3f}{'+' if z.imag >= 0 else '-'}j{abs(z.imag):.3f}"
        return f"{self.format_x(mk['x'])}, {self.format_y(mk['y'])}"

    def _invalidate_px(self):
        self._px_cache = None
        self._px_lc = None

    def _line_pixels(self, line):
        """Line2D 数据点的显示像素坐标（带缓存）。

        视口（坐标范围/画布尺寸）不变时直接复用；redraw/缩放/平移/resize
        时由 _invalidate_px 清空重建。悬停拾取每条曲线都要做一次坐标变换，
        缓存后百条曲线的悬停查找从几十毫秒降到几毫秒。"""
        if self._px_cache is None:
            self._px_cache = {}
        key = id(line)
        xy = self._px_cache.get(key)
        if xy is None:
            xd, yd = line.get_data()
            if len(xd) == 0:
                xy = np.empty((0, 2))
            else:
                xy = self.ax.transData.transform(np.column_stack([xd, yd]))
            self._px_cache[key] = xy
        return xy

    def _nearest_line(self, event):
        """距光标最近的曲线数据点 -> (距离² px, trace_index, 点序号, Line2D)。

        LineCollection 模式下最后一项为 None（无独立 Line2D），
        数据坐标经 _point_data 获取。"""
        if self._lc is not None:
            return self._nearest_lc(event)
        best = None
        for idx, line in self._line_artists:
            if idx >= len(self.traces):
                continue
            xy = self._line_pixels(line)
            if len(xy) == 0:
                continue
            d2 = ((xy[:, 0] - event.x) ** 2 + (xy[:, 1] - event.y) ** 2)
            j = int(np.argmin(d2))
            if best is None or d2[j] < best[0]:
                best = (float(d2[j]), idx, j, line)
        return best

    def _lc_px(self):
        """LineCollection 模式的拼接像素坐标缓存（视口相关）。

        所有段拼接成一个大数组，返回 (像素坐标, 段序号 owner, 段内点序号)，
        供最近点/最近线段查找共用；缓存随视口失效（_invalidate_px）。"""
        cache = self._px_lc
        if cache is None:
            if not self._lc_xy:
                cache = (np.empty((0, 2)), np.empty(0, int), np.empty(0, int))
            else:
                lens = np.fromiter((len(x) for x, _y in self._lc_xy), int,
                                   len(self._lc_xy))
                total = int(lens.sum())
                pts = np.empty((total, 2))
                off = 0
                for (x, y), n in zip(self._lc_xy, lens):
                    pts[off:off + n, 0] = x
                    pts[off:off + n, 1] = y
                    off += n
                owner = np.repeat(np.arange(len(lens)), lens)
                ptidx = (np.concatenate([np.arange(n) for n in lens])
                         if total else np.empty(0, int))
                px = self.ax.transData.transform(pts)
                cache = (px, owner, ptidx)
            self._px_lc = cache
        return cache

    def _nearest_lc(self, event):
        """LineCollection 模式的向量化最近点查找：一次 argmin 定位
        （逐段循环在千条曲线时每次鼠标移动都要重复上千次小运算，明显卡顿）。"""
        px, owner, ptidx = self._lc_px()
        if len(px) == 0:
            return None
        d2 = ((px[:, 0] - event.x) ** 2 + (px[:, 1] - event.y) ** 2)
        j = int(np.argmin(d2))
        seg = int(owner[j])
        return (float(d2[j]), self._lc_traces[seg], int(ptidx[j]), None)

    def _nearest_lc_seg(self, event):
        """LineCollection 模式的向量化最近线段查找（悬停用）。

        在拼接像素数组上一次性计算所有线段的投影距离；跨段边界的伪线段
        （上一条曲线末点 -> 下一条曲线首点，实际并不绘制）用 owner 屏蔽。"""
        px, owner, ptidx = self._lc_px()
        if len(px) < 2:
            return self._nearest_lc(event)
        res = _seg_nearest(px, event.x, event.y, valid=owner[:-1] == owner[1:])
        if res is None:
            return None
        d2, j, t = res
        seg = int(owner[j])
        x_arr, y_arr = self._lc_xy[seg]
        k = int(ptidx[j])       # 线段起点在段内的序号
        return (d2, self._lc_traces[seg],
                _lerp_pts(x_arr, k, t), _lerp_pts(y_arr, k, t))

    def _nearest_curve(self, event):
        """鼠标到曲线（线段投影）最近位置 -> (距离² px, trace 索引, x, y)。

        与 _nearest_line（数据点 argmin，供点击加标记，须落在真实采样点上）
        不同，这里计算鼠标到相邻显示点连线段的最短距离：鼠标靠近线即命中，
        返回坐标为线段上的投影点（按 t 在两端点间线性插值，x/y 均为显示
        单位，与屏幕上看到的线一致）。全部 numpy 向量化；
        总显示点数超过 HOVER_SEG_MAX_PTS 或散点模式（无线段可言）时
        回退到数据点 argmin（旧行为）。"""
        if self.scatter or self._display_pts > self.HOVER_SEG_MAX_PTS:
            best = self._nearest_line(event)
            if best is None:
                return None
            d2, idx, j, line = best
            x, y = self._point_data(idx, j, line)
            return (d2, idx, x, y)
        if self._lc is not None:
            return self._nearest_lc_seg(event)
        best = None
        for idx, line in self._line_artists:
            if idx >= len(self.traces):
                continue
            res = _seg_nearest(self._line_pixels(line), event.x, event.y)
            if res is None:
                continue
            d2, j, t = res
            if best is None or d2 < best[0]:
                xd, yd = line.get_data()
                best = (d2, idx, _lerp_pts(xd, j, t), _lerp_pts(yd, j, t))
        return best

    def _point_data(self, idx, j, line):
        """最近点查找结果 -> 数据坐标（两种渲染模式通用）。"""
        if line is not None:
            xd, yd = line.get_data()
            return float(xd[j]), float(yd[j])
        x, y = self._lc_xy[self._lc_pos[idx]]
        return float(x[j]), float(y[j])

    # ---------------- 标记 ----------------
    def add_marker(self, trace_idx, x, y):
        self.markers.append({"trace": trace_idx, "x": float(x), "y": float(y)})
        self.redraw()

    def remove_markers(self, indices):
        for i in sorted(indices, reverse=True):
            if 0 <= i < len(self.markers):
                del self.markers[i]
        self.redraw()

    def _add_marker_near(self, event):
        best = self._nearest_line(event)
        if best and best[0] ** 0.5 <= self.PICK_TOL_PX:
            _d2, idx, j, line = best
            x, y = self._point_data(idx, j, line)
            self.add_marker(idx, x, y)

    # ---------------- 常数线 / 交点 ----------------
    def add_const_line(self, axis, value):
        self.const_lines.append({"axis": axis, "value": float(value)})
        self.redraw()

    def remove_const_lines(self, indices):
        for i in sorted(indices, reverse=True):
            if 0 <= i < len(self.const_lines):
                del self.const_lines[i]
        self.redraw()

    def const_line_name(self, ln):
        if ln["axis"] == "y":
            return f"Y = {self.format_y(ln['value'])}"
        return f"X = {self.format_x(ln['value'])}"

    def intersections(self):
        """计算常数线与各可见曲线的交点（相邻采样点线性插值拟合）。"""
        rows = []
        if self.plot_type not in CARTESIAN:
            return rows
        for ln in self.const_lines:
            name = self.const_line_name(ln)
            c = ln["value"]
            for i in self.visible_indices():
                tr = self.traces[i]
                data = self._display_data(self.networks[tr.file], tr.param,
                                          file=tr.file)
                if data is None:
                    continue
                x, y = np.asarray(data[0]), np.asarray(data[1])
                ok = np.isfinite(y)
                x, y = x[ok], y[ok]
                if len(x) < 2:
                    continue
                if ln["axis"] == "x":  # 垂直线：插值求 y
                    lo, hi = (x[0], x[-1]) if x[0] < x[-1] else (x[-1], x[0])
                    if lo <= c <= hi:
                        rows.append({"line": name, "trace": tr.label,
                                     "x": c, "y": float(np.interp(c, x, y))})
                else:  # 水平线：符号变化处线性插值求 x（向量化扫描）
                    d = y - c
                    cross = np.nonzero((d[:-1] == 0) | (d[:-1] * d[1:] < 0))[0]
                    for k in cross:
                        dy = y[k + 1] - y[k]
                        t = 0.0 if dy == 0 else (c - y[k]) / dy
                        rows.append({"line": name, "trace": tr.label,
                                     "x": float(x[k] + t * (x[k + 1] - x[k])),
                                     "y": c})
        return rows

    # ---------------- 交互 ----------------
    def _edit_text_at(self, event):
        """双击标题/坐标轴标签时弹出编辑框；命中返回 True。"""
        from PyQt5.QtWidgets import QInputDialog
        targets = ((self.ax.title, "custom_title", "图表标题"),
                   (self.ax.xaxis.label, "custom_xlabel", "X 轴名称"),
                   (self.ax.yaxis.label, "custom_ylabel", "Y 轴名称"))
        for artist, attr, name in targets:
            try:
                hit = artist.contains(event)[0]
            except Exception:  # noqa: BLE001 - matplotlib contains 偶发异常
                hit = False
            if hit:
                current = getattr(self, attr) or artist.get_text()
                text, ok = QInputDialog.getText(
                    self, f"编辑{name}", f"{name}（留空恢复默认）:",
                    text=current)
                if ok:
                    setattr(self, attr, text.strip())
                    self.redraw()
                return True
        return False

    def _on_press(self, event):
        if getattr(event, "dblclick", False) and event.button == 1:
            if self._edit_text_at(event):
                return
        if event.inaxes is not self.ax:
            return
        if event.button == 2 and self.plot_type in CARTESIAN:
            # 按住鼠标中键拖动平移；matplotlib 的平移算法只认按键 1，
            # 这里物理按键是中键，但按 1 传给 matplotlib
            self.ax.start_pan(event.x, event.y, 1)
            self._panning = True
            QToolTip.hideText()
            self._move_hover_dot(None)
        elif event.button == 3 and self.plot_type in CARTESIAN:
            # 按住鼠标右键框选放大（无需开启框选模式）
            QToolTip.hideText()
            self._move_hover_dot(None)
            self._start_zoom_rect(event)
        elif event.button == 1 and self.marker_mode:
            self._add_marker_near(event)
        elif (event.button == 1 and self.zoom_mode
                and self.plot_type in CARTESIAN):
            QToolTip.hideText()
            self._move_hover_dot(None)
            self._start_zoom_rect(event)

    def _start_zoom_rect(self, event):
        from matplotlib.patches import Rectangle
        self._zoom_start = (event.x, event.y, event.xdata, event.ydata)
        self._press_px = (event.x, event.y)
        # blitting：先截取不含矩形的背景快照，motion 中只恢复背景 +
        # 重画矩形 + blit，避免每次鼠标移动都全量 draw_idle。
        # 画布尚未渲染过时（offscreen/未显示）快照失败，回退全量重绘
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
            self.draw_idle()        # 回退：全量重绘
            return
        try:
            self.restore_region(self._zoom_bg)
            self.ax.draw_artist(rect)
            self.blit(self.ax.bbox)
        except Exception:  # noqa: BLE001 - 背景失效（如拖拽中 resize）
            self._zoom_bg = None
            rect.set_animated(False)
            self.draw_idle()

    def _on_release(self, event):
        if self._panning:
            self.ax.end_pan()
            self._panning = False
            self._pan_timer.stop()
            self._pan_pending = False
            self._invalidate_px()
            self.draw_idle()        # 限频可能吞掉最后一次 motion，补齐终态
        if self._zoom_start is not None:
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
                if x0 != x1 and y0 != y1:
                    self.ax.set_xlim(sorted((x0, x1)))
                    self.ax.set_ylim(sorted((y0, y1)))
                    self._invalidate_px()
            self.draw_idle()

    def _pan_redraw(self):
        """平移限频定时器到期：有积攒的 motion 才补一次重绘。"""
        if self._pan_pending:
            self._pan_pending = False
            self.draw_idle()
        if self._panning:
            self._pan_timer.start()

    def _on_motion(self, event):
        if self._panning and event.inaxes is self.ax:
            self.ax.drag_pan(1, None, event.x, event.y)   # 见 _on_press 注释
            if self._pan_timer.isActive():
                self._pan_pending = True      # 限频窗口内：只记待重绘
            else:
                self.draw_idle()
                self._pan_timer.start()
            return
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
            self._move_hover_dot(None)
            self.sig_coords.emit("")
            return
        self._show_hover_tip(event)
        x, y = event.xdata, event.ydata
        if self.plot_type == "smith":
            g = complex(x, y)
            z = (1 + g) / (1 - g) if abs(1 - g) > 1e-12 else complex("inf")
            self.sig_coords.emit(
                f"Γ = {x:.3f}{'+' if y >= 0 else '-'}j{abs(y):.3f}    "
                f"z = {z.real:.3f}{'+' if z.imag >= 0 else '-'}j{abs(z.imag):.3f}")
        else:
            self.sig_coords.emit(f"x: {self.format_x(x)}    y: {self.format_y(y)}")

    def _move_hover_dot(self, pos):
        """更新悬停位置指示小圆点；pos=None 或点数过多时隐藏。

        圆点复用 redraw 创建的同一 Line2D（set_data/set_color），
        配合 draw_idle 全量重绘；显示点数超过 HOVER_DOT_MAX_PTS 时
        重绘本身已很慢，只保留 tooltip 不再画圆点。"""
        dot = self._hover_dot
        if dot is None:
            return
        if pos is None or self._display_pts > self.HOVER_DOT_MAX_PTS:
            if len(dot.get_xdata()):
                dot.set_data([], [])
                self.draw_idle()
            return
        x, y, color = pos
        dot.set_data([x], [y])
        dot.set_color(color)
        self.draw_idle()

    def _show_hover_tip(self, event):
        """鼠标靠近曲线时显示该曲线的信息（颜色块 + 图例名 + 曲线上
        最近位置坐标 + 曲线自带提示如 Wafer Bin 描述），并在曲线上该
        位置画小圆点指示。大量曲线时最近线段查找较重，按
        HOVER_MIN_INTERVAL 节流。"""
        from html import escape
        now = time.monotonic()
        if now - self._last_hover_ts < self.HOVER_MIN_INTERVAL:
            # 节流窗口内只保留最后一次事件，到期补评估：否则鼠标快速
            # 移开曲线并停下时，最后的"已离开"事件被丢弃，tooltip 和
            # 圆点会残留到下一次移动
            self._hover_pending = event
            if not self._hover_timer.isActive():
                self._hover_timer.start(int(self.HOVER_MIN_INTERVAL * 1000))
            return
        self._last_hover_ts = now
        best = self._nearest_curve(event)
        if best is None or best[0] ** 0.5 > self.PICK_TOL_PX:
            QToolTip.hideText()
            self._move_hover_dot(None)
            return
        _d2, idx, x, y = best
        tr = self.traces[idx]
        # 富文本 tooltip：曲线颜色小色块（■ 字符着色，深浅主题下均可读，
        # 背景沿用 style.py 的 QToolTip 浅色样式）
        color = tr.color
        lines = [f'<span style="color:{color};">■</span> {escape(tr.label)}',
                 f"x: {escape(self.format_x(x))}",
                 f"y: {escape(self.format_y(y))}"]
        if tr.tooltip:
            lines.append(escape(tr.tooltip))
        QToolTip.showText(QCursor.pos(), "<br>".join(lines), self)
        self._move_hover_dot((x, y, color))

    def _eval_pending_hover(self):
        """节流期结束后补评估最后一次悬停事件（见 _show_hover_tip）。"""
        event, self._hover_pending = self._hover_pending, None
        if event is not None:
            self._last_hover_ts = 0.0         # 绕过节流直接评估
            self._show_hover_tip(event)

    def _on_scroll(self, event):
        if event.inaxes is not self.ax or self.plot_type not in CARTESIAN:
            return
        scale = 0.85 if event.button == "up" else 1.0 / 0.85
        for lim, set_lim, c in ((self.ax.get_xlim, self.ax.set_xlim, event.xdata),
                                (self.ax.get_ylim, self.ax.set_ylim, event.ydata)):
            lo, hi = lim()
            set_lim([c - (c - lo) * scale, c + (hi - c) * scale])
        self._invalidate_px()
        self.draw_idle()

    def reset_view(self):
        self.redraw()

    # ---------------- 项目序列化 ----------------
    def to_dict(self):
        return {"plot_type": self.plot_type,
                "legend_on": self.legend_on,
                "scatter": self.scatter,
                "decimate": self.decimate,
                "custom_title": self.custom_title,
                "custom_xlabel": self.custom_xlabel,
                "custom_ylabel": self.custom_ylabel,
                "freq_unit": self.freq_unit,
                "grid_step_x": self.grid_step_x,
                "grid_step_y": self.grid_step_y,
                "traces": [t.to_dict() for t in self.traces],
                "markers": [dict(m) for m in self.markers],
                "const_lines": [dict(l) for l in self.const_lines]}

    def from_dict(self, d):
        self.plot_type = d.get("plot_type", "mag")
        self.legend_on = d.get("legend_on", True)
        self.scatter = d.get("scatter", False)
        self.decimate = d.get("decimate", False)
        self.custom_title = d.get("custom_title", "")
        self.custom_xlabel = d.get("custom_xlabel", "")
        self.custom_ylabel = d.get("custom_ylabel", "")
        self.freq_unit = d.get("freq_unit", "GHz")
        self.grid_step_x = d.get("grid_step_x")
        self.grid_step_y = d.get("grid_step_y")
        self.traces = [Trace.from_dict(t) for t in d.get("traces", [])]
        self.markers = [dict(m) for m in d.get("markers", [])]
        self.const_lines = [dict(l) for l in d.get("const_lines", [])]
        self.redraw()
