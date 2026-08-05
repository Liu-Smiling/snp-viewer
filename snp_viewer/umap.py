"""Umap：晶圆数据分布色阶图。

参考 Wafer Bin Map 的基础设置与交互（见 wafermap），把 Bin 离散索引
栅格换成用户多选数值参数列的连续值栅格：

- Excel 读取复用 excel_io 的 fastexcel + 多进程并行与整表缓存；
  角色列为 LOT/WAFER/DIE X/DIE Y 4 个（无 BIN），参数列多选，
  单元格转 float，非数值为 NaN；
- 每个 (LOT, WAFER) 分组一张 Umap（imshow 连续栅格 + colorbar），
  参数列下拉框可在多选的几个参数间快速切换；
- 颜色范围：自动 = 当前参数全部 die 的 min/max；中位值±Nσ = 以中位值
  为中心 ±N 倍标准差；手动 = vmin/vmax，超范围值截断到端点颜色；
  色阶数 ≥2 时把范围均分为 N 个离散色带（BoundaryNorm），0 为连续；
  主窗口「统一范围…」为所有 Map 设同一套范围/色阶，单张 Map 取消
  「统一范围」勾选后可单独调整；选点表格可弹出为独立窗口；
- 选 die 抓 SNP 的链路与 Bin Map 一致：点选/框选 -> 连接符拼查找串
  -> finder 深度检索（文件夹 + zip/7z/rar）与重复匹配策略 -> 导入绘图；
- 角色列默认值保存在 QSettings；主窗口复用本窗口实例，关闭后重开数据不丢。
"""
import os

import matplotlib as mpl
import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from PyQt5.QtCore import Qt, QSettings, QTimer, pyqtSignal
from PyQt5.QtGui import QCursor, QGuiApplication, QKeySequence
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                             QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem,
                             QProgressBar, QPushButton, QScrollArea,
                             QShortcut, QSpinBox, QSplitter, QTableWidget,
                             QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)

from . import finder
from . import msgbox
from .excel_io import cell_float as _cell_float
from .excel_io import df_umap_rows as _df_umap_rows
from .excel_io import parallel_map as _parallel_map
from .excel_io import umap_pair_rows as _umap_pair_rows
from .excel_io import wafer_pair_sheet as _wafer_pair_sheet
from .icons import get_icon
from .models import parse_param
from .panels import DropListWidget, attach_delete_menu
from .wafermap import EXCEL_FILTER, RolePicker, _cache_lookup

ROLES = ["LOT ID", "WAFER ID", "DIE X", "DIE Y"]
# 色图下拉选项（连续色阶）
CMAPS = ["viridis", "plasma", "inferno", "coolwarm", "jet"]


def read_umap_data(paths, sheets, role_map, param_cols,
                   progress_cb=None, cache=None):
    """按角色列 + 参数列读取 Excel 数据，跨文件/Sheet 纵向拼接。

    role_map: {角色: 列名}（4 个角色）；param_cols: 多选的数值参数列名。
    cache: 可选的整表缓存（见 wafermap._cache_lookup），命中直接取列。
    返回 (rows, skipped)：
    rows = [dict(lot, wafer, x, y, params={列名: float})]，
    skipped = [跳过的 "文件 / sheet" 描述]。
    角色列不全的 sheet 跳过；个别参数列缺失不跳过（该列全部 NaN）。
    """
    rows, skipped = [], []
    pairs = [(p, s) for p in paths for s in sheets]
    total = max(len(pairs), 1)
    cols = [role_map[r] for r in ROLES]

    # 先查缓存：命中的直接取列，未命中的收集起来交给多进程
    cached, todo = {}, []
    for i, (p, sheet) in enumerate(pairs):
        df = _cache_lookup(cache, p, sheet)
        if df is not None:
            cached[i] = df
        else:
            todo.append(i)

    done = [len(cached)]
    results = {}
    if todo:
        args = [(pairs[i][0], pairs[i][1], cols, param_cols) for i in todo]

        def tick(d, t):
            if progress_cb:
                progress_cb(done[0] + d, total)

        for i, res in zip(todo, _parallel_map(
                _umap_pair_rows, args, progress_cb=tick)):
            results[i] = res

    for i, (p, sheet) in enumerate(pairs):
        base = os.path.basename(p)
        if i in cached:                     # 命中整表缓存：校验角色列后取列
            df = cached[i]
            if not all(c in df.columns for c in cols):
                skipped.append(f"{base} / {sheet}（角色列不全）")
                continue
            rows.extend(_df_umap_rows(df, cols, param_cols))
        else:
            r, skip = results[i]
            if skip:
                skipped.append(f"{base} / {sheet}（{skip}）")
            else:
                rows.extend(r)
    return rows, skipped


def _looks_numeric(df, col, limit=200):
    """列是否像数值列：前若干非空值中能转 float 即视为数值列。"""
    if col not in df.columns:
        return False
    for v in df[col].to_list()[:limit]:
        if v is None or (isinstance(v, float) and v != v):
            continue
        if _cell_float(v) == _cell_float(v):    # 能转成非 NaN 的 float
            return True
    return False


class RangeBar(QWidget):
    """颜色范围设置条：自动 / 中位值±Nσ / 手动 vmin/vmax + 色阶数。

    模式与色阶数变化立即发 applied 信号；Nσ 与 vmin/vmax 输入框改动
    按「应用」生效，避免边输入边刷新。spec 为 dict：
    mode: "auto"/"sigma"/"manual"；nsigma；vmin/vmax；
    levels（0/1 = 连续渐变，≥2 = 离散色带数）。"""

    applied = pyqtSignal()

    MODES = ("auto", "sigma", "manual")

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(QLabel("范围:"))
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItems(["自动", "中位值±Nσ", "手动范围"])
        self.cmb_mode.setToolTip(
            "自动 = 当前参数全部 die 的 min/max；\n"
            "中位值±Nσ = 以中位值为中心、±N 倍标准差为上下限；\n"
            "手动范围 = 按 vmin/vmax 着色，超范围值截断到端点颜色")
        lay.addWidget(self.cmb_mode)
        self.spin_nsig = QDoubleSpinBox()
        self.spin_nsig.setRange(0.1, 99.0)
        self.spin_nsig.setSingleStep(0.5)
        self.spin_nsig.setValue(3.0)
        self.spin_nsig.setPrefix("±")
        self.spin_nsig.setSuffix(" σ")
        self.spin_nsig.setMaximumWidth(90)
        lay.addWidget(self.spin_nsig)
        self.spin_vmin = QDoubleSpinBox()
        self.spin_vmax = QDoubleSpinBox()
        for sp in (self.spin_vmin, self.spin_vmax):
            sp.setRange(-1e12, 1e12)
            sp.setDecimals(6)
            sp.setMaximumWidth(110)
        self.spin_vmin.setPrefix("vmin ")
        self.spin_vmax.setPrefix("vmax ")
        lay.addWidget(self.spin_vmin)
        lay.addWidget(self.spin_vmax)
        lay.addWidget(QLabel("色阶:"))
        self.spin_levels = QSpinBox()
        self.spin_levels.setRange(0, 64)
        self.spin_levels.setSpecialValueText("连续")
        self.spin_levels.setToolTip(
            "0 = 连续渐变；≥2 = 把 vmin~vmax 均分为 N 个离散色带")
        self.spin_levels.setMaximumWidth(70)
        lay.addWidget(self.spin_levels)
        self.btn_apply = QPushButton("应用")
        self.btn_apply.setToolTip("应用 ±σ / vmin / vmax 输入框的值")
        lay.addWidget(self.btn_apply)
        self.cmb_mode.currentIndexChanged.connect(self._on_mode)
        self.spin_levels.valueChanged.connect(lambda _v: self.applied.emit())
        self.btn_apply.clicked.connect(lambda: self.applied.emit())
        self._on_mode(0)

    def _on_mode(self, idx):
        mode = self.MODES[idx]
        self.spin_nsig.setEnabled(mode == "sigma")
        self.spin_vmin.setEnabled(mode == "manual")
        self.spin_vmax.setEnabled(mode == "manual")
        self.applied.emit()

    def spec(self):
        return {"mode": self.MODES[self.cmb_mode.currentIndex()],
                "nsigma": self.spin_nsig.value(),
                "vmin": self.spin_vmin.value(),
                "vmax": self.spin_vmax.value(),
                "levels": self.spin_levels.value()}

    def set_spec(self, spec):
        mode = spec.get("mode", "auto")
        self.cmb_mode.setCurrentIndex(
            self.MODES.index(mode) if mode in self.MODES else 0)
        self.spin_nsig.setValue(float(spec.get("nsigma", 3.0)))
        self.spin_vmin.setValue(float(spec.get("vmin", 0.0)))
        self.spin_vmax.setValue(float(spec.get("vmax", 1.0)))
        self.spin_levels.setValue(int(spec.get("levels", 0)))


class UmapWindow(QDialog):
    """Umap 主窗口：检索位置 + Excel/Sheet + 角色列 + 参数列多选 + 分组。"""

    sig_import = pyqtSignal(list, str)   # ([entry...], S 参数名)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Umap 色阶图")
        self.setWindowFlags(self.windowFlags() |
                            Qt.WindowMinMaxButtonsHint |
                            Qt.WindowCloseButtonHint)
        self.resize(1020, 800)
        self.extractor = finder.Extractor()
        self.settings = QSettings("SNP-Viewer", "Umap")
        self.rows = []               # read_umap_data 的全部行
        self.groups = {}             # (lot, wafer) -> [row...]
        self.param_cols = []         # 读取数据时勾选的参数列（有序）
        self._maps = {}              # (lot, wafer) -> UmapDialog
        self._popouts = {}           # section widget -> (弹窗, 原位置)
        self._sheet_cache = {}       # (path, sheet) -> (mtime, 整表 DataFrame)
        # 统一颜色范围（所有勾选「统一范围」的 Map 共用，见 RangeBar.spec）
        self.range_spec = {"mode": "auto", "nsigma": 3.0,
                           "vmin": 0.0, "vmax": 1.0, "levels": 0}

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(10, 10, 10, 10)

        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        self._split = split

        # ---- 模块 1：SNP 检索位置 ----
        sec_loc = QWidget()
        l1 = QVBoxLayout(sec_loc)
        l1.setContentsMargins(0, 0, 0, 0)
        l1.addWidget(QLabel("SNP 检索位置（文件夹或 zip / 7z / rar，深度检索；"
                            "可直接拖入；右键或 Del 移除选中）："))
        row = QHBoxLayout()
        self.btn_add_dir = QPushButton(get_icon("folder"), " 添加文件夹…")
        self.btn_add_arc = QPushButton("添加压缩包…")
        self.btn_add_dir.clicked.connect(self._add_dir)
        self.btn_add_arc.clicked.connect(self._add_archive)
        for b in (self.btn_add_dir, self.btn_add_arc):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self._popout_btn(sec_loc, "SNP 检索位置"))
        l1.addLayout(row)
        self.loc_list = DropListWidget(finder.is_location, self.add_locations)
        # Ctrl/Shift 多选 + 框选，配合右键/Del 批量移除选中项
        self.loc_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._sc_del_loc = attach_delete_menu(self.loc_list, self._del_loc)
        l1.addWidget(self.loc_list)
        sec_loc.setMinimumHeight(120)
        split.addWidget(sec_loc)

        # ---- 模块 2：Excel 文件与 Sheet 选择 ----
        sec_xls = QWidget()
        l2 = QVBoxLayout(sec_xls)
        l2.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Excel 文件与 Sheet（同名 Sheet/列自动合并；"
                             "可拖入 Excel 文件；右键或 Del 移除选中文件）："))
        row.addStretch(1)
        self.btn_add_xls = QPushButton("添加 Excel…")
        self.btn_read_sheets = QPushButton("读取 Sheet")
        self.btn_add_xls.clicked.connect(self._add_excel)
        self.btn_read_sheets.clicked.connect(self._read_sheets)
        for b in (self.btn_add_xls, self.btn_read_sheets):
            row.addWidget(b)
        row.addWidget(self._popout_btn(sec_xls, "Excel 文件与 Sheet"))
        l2.addLayout(row)
        mid = QHBoxLayout()
        self.xls_list = DropListWidget(finder.is_excel_name, self.add_excel_files)
        # Ctrl/Shift 多选 + 框选，配合右键/Del 批量移除选中项
        self.xls_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._sc_del_xls = attach_delete_menu(self.xls_list, self._del_excel)
        mid.addWidget(self.xls_list, 3)
        right = QVBoxLayout()
        rrow = QHBoxLayout()
        self.ed_sheet = QLineEdit()
        self.ed_sheet.setPlaceholderText("搜索 Sheet…")
        self.ed_sheet.textChanged.connect(self._filter_sheets)
        rrow.addWidget(self.ed_sheet, 1)
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_all.clicked.connect(lambda: self._check_sheets(True))
        b_none.clicked.connect(lambda: self._check_sheets(False))
        rrow.addWidget(b_all)
        rrow.addWidget(b_none)
        right.addLayout(rrow)
        self.sheet_list = QListWidget()
        right.addWidget(self.sheet_list)
        mid.addLayout(right, 2)
        l2.addLayout(mid)
        sec_xls.setMinimumHeight(170)
        split.addWidget(sec_xls)

        # ---- 模块 3：角色列选择 + 参数列多选 + 读取数据 ----
        sec_role = QWidget()
        l3 = QVBoxLayout(sec_role)
        l3.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("角色列（各选一列，可搜索；缺失列的 Sheet 自动跳过）："))
        row.addStretch(1)
        self.btn_read_cols = QPushButton("读取列名")
        self.btn_def = QPushButton(get_icon("save"), " 保存为默认")
        self.btn_def.setToolTip("记住当前 4 个角色列选择，下次读取列名后自动选中")
        self.btn_read_cols.clicked.connect(self._read_columns)
        self.btn_def.clicked.connect(self._save_defaults)
        row.addWidget(self.btn_read_cols)
        row.addWidget(self.btn_def)
        row.addWidget(self._popout_btn(sec_role, "角色列与参数列"))
        l3.addLayout(row)
        prow = QHBoxLayout()
        prow.setSpacing(8)
        self.pickers = {}
        for role in ROLES:
            pk = RolePicker(role)
            self.pickers[role] = pk
            prow.addWidget(pk)
        # 参数列多选：列出 Excel 中除角色列外的数值列
        pbox = QWidget()
        pv = QVBoxLayout(pbox)
        pv.setContentsMargins(2, 0, 2, 0)
        pv.setSpacing(4)
        pv.addWidget(QLabel("<b>参数列（多选）</b>"))
        prow_btn = QHBoxLayout()
        b_pall = QPushButton("全选")
        b_pnone = QPushButton("全不选")
        b_pall.clicked.connect(lambda: self._check_params(True))
        b_pnone.clicked.connect(lambda: self._check_params(False))
        prow_btn.addWidget(b_pall)
        prow_btn.addWidget(b_pnone)
        prow_btn.addStretch(1)
        pv.addLayout(prow_btn)
        self.ed_param = QLineEdit()
        self.ed_param.setPlaceholderText("搜索参数列…")
        self.ed_param.textChanged.connect(self._filter_params)
        pv.addWidget(self.ed_param)
        self.param_list = QListWidget()
        self.param_list.setMinimumHeight(110)
        pv.addWidget(self.param_list)
        pbox.setMinimumWidth(160)
        prow.addWidget(pbox)
        l3.addLayout(prow)
        row = QHBoxLayout()
        self.btn_read_data = QPushButton(get_icon("chart"), " 读取数据并分组")
        self.btn_read_data.clicked.connect(self._read_data)
        row.addWidget(self.btn_read_data)
        self.lbl_data = QLabel("")
        self.lbl_data.setObjectName("hint")
        row.addWidget(self.lbl_data, 1)
        l3.addLayout(row)
        sec_role.setMinimumHeight(230)
        split.addWidget(sec_role)

        # ---- 模块 4：分组列表 ----
        sec_grp = QWidget()
        l4 = QVBoxLayout(sec_grp)
        l4.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("分组（双击打开 Umap）："))
        row.addStretch(1)
        row.addWidget(self._popout_btn(sec_grp, "分组"))
        l4.addLayout(row)
        self.group_list = QListWidget()
        self.group_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.group_list.itemDoubleClicked.connect(self._open_map_item)
        l4.addWidget(self.group_list)
        row = QHBoxLayout()
        self.btn_open_map = QPushButton("打开选中 Map")
        self.btn_open_map.setToolTip("可多选分组，批量打开")
        self.btn_open_map.clicked.connect(self._open_map_selected)
        row.addWidget(self.btn_open_map)
        self.btn_range = QPushButton("统一范围…")
        self.btn_range.setToolTip(
            "为所有 Map 设置统一的颜色范围与色阶：\n"
            "自动 / 中位值±Nσ / 手动 vmin/vmax，色阶数 ≥2 为离散色带；\n"
            "单张 Map 取消「统一范围」勾选后可单独调整自己的范围")
        self.btn_range.clicked.connect(self._edit_unified_range)
        row.addWidget(self.btn_range)
        row.addStretch(1)
        row.addWidget(QLabel("X 方向:"))
        self.cmb_x = QComboBox()
        self.cmb_x.addItems(["递增 →", "递增 ←"])
        row.addWidget(self.cmb_x)
        row.addWidget(QLabel("Y 方向:"))
        self.cmb_y = QComboBox()
        self.cmb_y.addItems(["递增 ↑", "递增 ↓"])
        self.cmb_y.setCurrentIndex(1)       # 默认 Y 轴向下递增（晶圆图惯例）
        row.addWidget(self.cmb_y)
        self.cmb_x.currentIndexChanged.connect(self._refresh_maps)
        self.cmb_y.currentIndexChanged.connect(self._refresh_maps)
        l4.addLayout(row)
        sec_grp.setMinimumHeight(150)
        split.addWidget(sec_grp)

        split.setSizes([140, 200, 250, 180])
        lay.addWidget(split, 1)

        self.progress = QProgressBar()
        self.progress.setFormat("%p%")
        self.progress.hide()
        lay.addWidget(self.progress)

        row = QHBoxLayout()
        row.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        row.addWidget(b_close)
        lay.addLayout(row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    # ---------------- 模块弹出 ----------------
    def _popout_btn(self, section, title):
        b = QPushButton("弹出")
        b.setToolTip(f"把“{title}”弹出为独立窗口查看/编辑，关闭后自动回到原位")
        b.clicked.connect(lambda: self._popout(section, title))
        return b

    def _popout(self, section, title):
        """把某个模块从分栏移入独立窗口；关闭弹窗后自动放回原位。

        移动的是模块本体而非副本，因此在弹窗中的编辑直接生效。"""
        pair = self._popouts.get(section)
        if pair:
            pair[0].raise_()
            pair[0].activateWindow()
            return
        idx = self._split.indexOf(section)
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setWindowFlags(Qt.Window |
                           Qt.WindowMinMaxButtonsHint |
                           Qt.WindowCloseButtonHint)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(section)
        dlg.resize(max(self.width() - 60, 700), 480)
        section.show()
        self._popouts[section] = (dlg, idx)
        dlg.finished.connect(lambda _r, s=section: self._dock_back(s))
        dlg.show()          # 非模态：主窗口与弹窗可同时操作

    def _dock_back(self, section):
        pair = self._popouts.pop(section, None)
        if not pair:
            return
        _dlg, idx = pair
        self._split.insertWidget(idx, section)
        section.show()

    # ---------------- 检索位置 ----------------
    def _add_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择检索文件夹")
        if d:
            self.add_locations([d])

    def _add_archive(self):
        # DontUseNativeDialog：Windows 原生对话框选中大压缩包时，系统 shell
        # 扩展（zip 文件夹集成、WinRAR/7-Zip 扩展等）会同步扫描压缩包生成
        # 详情/图标，把应用挂死；Qt 自带对话框不经 shell 扩展，避免卡死。
        ps, _ = QFileDialog.getOpenFileNames(
            self, "选择压缩包", "", "压缩包 (*.zip *.7z *.rar);;所有文件 (*)",
            options=QFileDialog.DontUseNativeDialog)
        self.add_locations(ps)

    def add_locations(self, paths):
        """添加检索位置（去重）；拖入和按钮都走这里。

        统一 normpath：拖入的路径是 '/' 分隔，文件对话框是 '\' 分隔。"""
        existing = {os.path.normpath(p) for p in self.locations()}
        for p in paths:
            p = os.path.normpath(p)
            if finder.is_location(p) and p not in existing:
                self.loc_list.addItem(p)
                existing.add(p)

    def _del_loc(self):
        for it in self.loc_list.selectedItems():
            self.loc_list.takeItem(self.loc_list.row(it))

    def locations(self):
        return [self.loc_list.item(i).text()
                for i in range(self.loc_list.count())]

    # ---------------- Excel / Sheet ----------------
    def _add_excel(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "选择 Excel 文件", "",
                                             EXCEL_FILTER)
        self.add_excel_files(ps)

    def add_excel_files(self, paths):
        """添加 Excel 文件（去重）；拖入和按钮都走这里。

        统一 normpath：拖入的路径是 '/' 分隔，文件对话框是 '\' 分隔。"""
        for p in paths:
            p = os.path.normpath(p)
            if not finder.is_excel_name(p):
                continue
            if self.xls_list.findItems(p, Qt.MatchExactly):
                continue
            self.xls_list.addItem(p)

    def _del_excel(self):
        for it in self.xls_list.selectedItems():
            self.xls_list.takeItem(self.xls_list.row(it))

    def excel_files(self):
        return [self.xls_list.item(i).text()
                for i in range(self.xls_list.count())]

    def _filter_sheets(self, text):
        t = text.strip().casefold()
        for i in range(self.sheet_list.count()):
            it = self.sheet_list.item(i)
            it.setHidden(bool(t) and t not in it.text().casefold())

    def _check_sheets(self, on):
        state = Qt.Checked if on else Qt.Unchecked
        for i in range(self.sheet_list.count()):
            it = self.sheet_list.item(i)
            if not it.isHidden():
                it.setCheckState(state)

    def checked_sheets(self):
        return [self.sheet_list.item(i).text()
                for i in range(self.sheet_list.count())
                if self.sheet_list.item(i).checkState() == Qt.Checked]

    def _read_sheets(self):
        files = self.excel_files()
        if not files:
            self.lbl_data.setText("请先添加 Excel 文件")
            return
        names = []
        self.progress.setRange(0, len(files))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for i, p in enumerate(files):
                try:
                    for s in finder.excel_sheet_names(p):
                        if s not in names:
                            names.append(s)
                except Exception as e:  # noqa: BLE001
                    print(f"读取 Sheet 失败 {p}: {e}")
                self.progress.setValue(i + 1)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        self.sheet_list.clear()
        for s in names:
            it = QListWidgetItem(s)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.sheet_list.addItem(it)
        self.lbl_data.setText(f"共 {len(names)} 个 Sheet")

    # ---------------- 角色列 / 参数列 ----------------
    def _read_columns(self):
        files, sheets = self.excel_files(), self.checked_sheets()
        if not files or not sheets:
            self.lbl_data.setText("请先添加 Excel 并勾选 Sheet")
            return
        cols = []
        numeric = set()             # 看起来是数值列的列名（参数列候选）
        pairs = [(p, s) for p in files for s in sheets]
        self.progress.setRange(0, len(pairs))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            # fastexcel 解析 sheet 时整表已加载：多进程并行读取并缓存，
            # 供“读取数据并分组”直接取列，同一 sheet 不解析两遍
            results = _parallel_map(
                _wafer_pair_sheet, pairs,
                progress_cb=lambda d, t: (self.progress.setValue(d),
                                          QApplication.processEvents()))
            for (p, s), (df, err) in zip(pairs, results):
                if err:
                    print(f"读取列名失败 {p}/{s}: {err}")
                    continue
                if df is None:
                    continue            # 无此 Sheet
                try:
                    mt = os.path.getmtime(p)
                except OSError:
                    mt = None
                self._sheet_cache[(p, s)] = (mt, df)
                for c in df.columns:
                    if not c:
                        continue
                    if c not in cols:
                        cols.append(c)
                    if _looks_numeric(df, c):
                        numeric.add(c)
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        for role in ROLES:
            self.pickers[role].set_columns(
                cols, self.settings.value(f"role/{role}", "", type=str))
        # 参数列候选 = 数值列；与角色列的冲突在读取数据时排除
        self.param_list.clear()
        role_cols = set(self.role_map().values())
        for c in cols:
            if c not in numeric or c in role_cols:
                continue
            it = QListWidgetItem(c)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.param_list.addItem(it)
        self.lbl_data.setText(f"共 {len(cols)} 个列名，"
                              f"其中数值参数列 {self.param_list.count()} 个")

    def _save_defaults(self):
        for role in ROLES:
            self.settings.setValue(f"role/{role}", self.pickers[role].selected())
        self.lbl_data.setText("已保存默认角色列")

    def role_map(self):
        return {r: self.pickers[r].selected() for r in ROLES}

    def _filter_params(self, text):
        """参数列搜索过滤：只隐藏不匹配的行，勾选状态不受影响。"""
        t = text.strip().casefold()
        for i in range(self.param_list.count()):
            it = self.param_list.item(i)
            it.setHidden(bool(t) and t not in it.text().casefold())

    def _check_params(self, on):
        state = Qt.Checked if on else Qt.Unchecked
        for i in range(self.param_list.count()):
            it = self.param_list.item(i)
            # 只作用于当前可见（未被搜索过滤掉）的项，与 Sheet 区一致
            if not it.isHidden() and it.flags() & Qt.ItemIsEnabled:
                it.setCheckState(state)

    def checked_params(self):
        """勾选的参数列（排除与角色列同名的，保持列表顺序）。"""
        role_cols = set(self.role_map().values())
        return [self.param_list.item(i).text()
                for i in range(self.param_list.count())
                if self.param_list.item(i).checkState() == Qt.Checked
                and self.param_list.item(i).text() not in role_cols]

    # ---------------- 数据读取与分组 ----------------
    def _read_data(self):
        files, sheets = self.excel_files(), self.checked_sheets()
        rmap = self.role_map()
        params = self.checked_params()
        if not files or not sheets:
            self.lbl_data.setText("请先添加 Excel 并勾选 Sheet")
            return
        if not all(rmap.values()):
            self.lbl_data.setText("请为 4 个角色各选一列")
            return
        if not params:
            self.lbl_data.setText("请至少勾选一个参数列")
            return
        self.progress.setRange(0, len(files) * len(sheets))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            rows, skipped = read_umap_data(
                files, sheets, rmap, params,
                progress_cb=lambda d, t: (self.progress.setValue(d),
                                          QApplication.processEvents()),
                cache=self._sheet_cache)
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        self.rows = rows
        self.param_cols = params
        self._close_maps()                  # 旧 Map 数据已失效
        self.groups = {}
        for r in rows:
            self.groups.setdefault((r["lot"], r["wafer"]), []).append(r)
        self._refresh_groups()
        # 全部行都是非数值/缺失的参数列：禁用勾选并提示
        has_val = {c: False for c in params}
        for r in rows:
            for c, v in r["params"].items():
                if v == v:                  # 非 NaN
                    has_val[c] = True
        for i in range(self.param_list.count()):
            it = self.param_list.item(i)
            if it.text() in has_val and not has_val[it.text()]:
                it.setFlags(it.flags() & ~Qt.ItemIsEnabled)
                it.setCheckState(Qt.Unchecked)
                it.setToolTip("该列全部行为非数值或缺失，无法绘制色阶")
        msg = f"共 {len(rows)} 个 Die，{len(self.groups)} 个分组"
        if skipped:
            msg += f"；跳过 {len(skipped)} 个 Sheet（角色列不全或无此 Sheet）"
        self.lbl_data.setText(msg)

    def _refresh_groups(self):
        self.group_list.clear()
        for (lot, waf), rs in sorted(self.groups.items()):
            it = QListWidgetItem(f"LOT {lot} / Wafer {waf} — {len(rs)} die")
            it.setData(Qt.UserRole, (lot, waf))
            self.group_list.addItem(it)

    # ---------------- Map 窗口 ----------------
    def _open_map_item(self, item):
        self.open_map(*item.data(Qt.UserRole))

    def _open_map_selected(self):
        items = self.group_list.selectedItems()
        if not items:
            self.lbl_data.setText("请先选中一个或多个分组")
            return
        for it in items:                    # 批量打开
            self.open_map(*it.data(Qt.UserRole))

    def open_map(self, lot, wafer):
        key = (lot, wafer)
        dlg = self._maps.get(key)
        if dlg is None:
            dlg = UmapDialog(self, lot, wafer, self.groups[key])
            self._maps[key] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _refresh_maps(self):
        for dlg in self._maps.values():
            dlg.refresh_plot()

    def _edit_unified_range(self):
        """统一范围设置：应用到所有勾选「统一范围」的 Map（含之后打开的）。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("统一颜色范围（所有 Map）")
        lay = QVBoxLayout(dlg)
        hint = QLabel("勾选「统一范围」的 Map 使用此设置；"
                      "单张 Map 取消勾选后可单独调整。")
        hint.setObjectName("hint")
        lay.addWidget(hint)
        bar = RangeBar(dlg)
        bar.set_spec(self.range_spec)
        lay.addWidget(bar)
        row = QHBoxLayout()
        row.addStretch(1)
        b_ok = QPushButton("应用")
        b_ok.setDefault(True)
        b_cancel = QPushButton("取消")
        row.addWidget(b_ok)
        row.addWidget(b_cancel)
        lay.addLayout(row)
        b_cancel.clicked.connect(dlg.reject)

        def apply():
            self.range_spec = bar.spec()
            dlg.accept()
            self._refresh_maps()            # 跟随统一的 Map 立即重绘

        b_ok.clicked.connect(apply)
        dlg.exec_()

    def _close_maps(self):
        """数据重新读取后，旧 Map 引用的行数据已失效，销毁重建。"""
        for dlg in self._maps.values():
            dlg.stop_worker()
            dlg.deleteLater()
        self._maps.clear()

    def emit_import(self, entries, param):
        self.sig_import.emit(entries, param)


class UmapDialog(QDialog):
    """单个 (LOT, WAFER) 的 Umap：连续值 imshow 栅格 + colorbar +
    参数切换 + 自动/手动颜色范围 + 点选/框选 + 查找导入。

    与 WaferMapDialog 的差异：栅格值是参数的连续浮点值（NaN 为空位），
    用连续色图着色；无 Bin/复测概念。选 die 抓 SNP 的链路一致。"""

    MAX_GRID_CELLS = 4_000_000  # 留空布局的栅格上限，超出退回紧凑布局

    def __init__(self, win, lot, wafer, rows):
        super().__init__(win)
        self.win = win
        self.lot, self.wafer = lot, wafer
        self.rows = rows
        self.die_at = {}                # (x,y) -> 行（同坐标取第一次出现）
        for r in rows:
            self.die_at.setdefault((r["x"], r["y"]), r)
        self.selected = set()               # {(x, y)}
        self._worker = None                 # 后台查找线程（finder.ScanWorker）
        self._str2die = {}                  # 查找串 -> die 行（查找时用）
        self._param = ""
        self._cbar = None                   # colorbar（refresh 时重建）
        self._press = None          # 左键按下（点选/框选）
        self._rect = None
        self._zpress = None         # 右键按下（框选放大）
        self._zrect = None
        self._sel_artist = None

        self.setWindowTitle(f"Umap — LOT {lot} / Wafer {wafer}")
        self.setWindowFlags(self.windowFlags() |
                            Qt.WindowMinMaxButtonsHint |
                            Qt.WindowCloseButtonHint)
        self.resize(960, 680)

        lay = QVBoxLayout(self)
        # 工具栏第一行：显示相关（参数/色图/颜色范围/晶格线/Die 反比/复位）
        row = QHBoxLayout()
        row.addWidget(QLabel("参数:"))
        self.cmb_pcol = QComboBox()
        self.cmb_pcol.addItems(win.param_cols)
        self.cmb_pcol.currentIndexChanged.connect(
            lambda _i: self.refresh_plot())
        row.addWidget(self.cmb_pcol)
        row.addWidget(QLabel("色图:"))
        self.cmb_cmap = QComboBox()
        self.cmb_cmap.addItems(CMAPS)
        self.cmb_cmap.currentIndexChanged.connect(
            lambda _i: self.refresh_plot())
        row.addWidget(self.cmb_cmap)
        self.chk_grid = QCheckBox("晶格线")
        self.chk_grid.setToolTip("显示/隐藏 die 之间的晶格分割线")
        self.chk_grid.toggled.connect(lambda _on: self.refresh_plot())
        row.addWidget(self.chk_grid)
        self.chk_daspect = QCheckBox("Die 按 X/Y 反比")
        self.chk_daspect.setToolTip(
            "开启后 die 格子的宽:高 = Y 方向数量:X 方向数量（反比），\n"
            "die 越多的一边格子越窄；关闭为等比正方形（晶圆不变形）")
        self.chk_daspect.toggled.connect(lambda _on: self.refresh_plot())
        row.addWidget(self.chk_daspect)
        self.btn_reset = QPushButton(get_icon("reset"), " 复位视图")
        self.btn_reset.setToolTip("恢复完整 Map 视图，已选中的 Die 保持不变")
        self.btn_reset.clicked.connect(self.refresh_plot)
        row.addWidget(self.btn_reset)
        row.addStretch(1)
        lay.addLayout(row)

        # 颜色范围行：默认跟随主窗口「统一范围…」；取消勾选后本张单独调整
        row = QHBoxLayout()
        self.chk_follow = QCheckBox("统一范围")
        self.chk_follow.setChecked(True)
        self.chk_follow.setToolTip(
            "勾选 = 跟随主窗口「统一范围…」设置，所有 Map 显示一致；\n"
            "取消勾选 = 本张 Map 用右侧设置单独调整")
        row.addWidget(self.chk_follow)
        self.range_bar = RangeBar()
        self.range_bar.set_spec(win.range_spec)     # 单独调整时的初始值
        self.range_bar.setEnabled(False)
        self.range_bar.applied.connect(self.refresh_plot)
        row.addWidget(self.range_bar)
        row.addStretch(1)
        lay.addLayout(row)
        self.chk_follow.toggled.connect(self._on_follow_changed)

        # 工具栏第二行：查找导入相关（与 Bin Map 基础设置一致）
        row = QHBoxLayout()
        row.addWidget(QLabel("连接符:"))
        self.ed_conn = QLineEdit("_")
        self.ed_conn.setMaximumWidth(60)
        row.addWidget(self.ed_conn)
        self.chk_wpad = QCheckBox("Wafer ID 补齐")
        self.chk_wpad.setToolTip(
            "开启后匹配串中的 WAFER 按位左补零再参与拼接，\n"
            "如 Wafer 2 补 2 位 -> 02（LOT_02_X_Y）")
        row.addWidget(self.chk_wpad)
        self.spin_wpad = QSpinBox()
        self.spin_wpad.setRange(1, 6)
        self.spin_wpad.setValue(2)              # 默认补成 2 位
        self.spin_wpad.setSuffix(" 位")
        self.spin_wpad.setEnabled(False)        # 勾选补齐后可用
        row.addWidget(self.spin_wpad)
        self.chk_wpad.toggled.connect(self._on_wpad_changed)
        self.spin_wpad.valueChanged.connect(
            lambda _v: self._refresh_sel_table())
        self.ed_conn.textChanged.connect(
            lambda _t: self._refresh_sel_table())
        row.addWidget(QLabel("S 参数:"))
        self.cmb_param = QComboBox()
        self.cmb_param.setEditable(True)
        self.cmb_param.addItems(["S21", "S11", "S12", "S22"])
        row.addWidget(self.cmb_param)
        row.addWidget(QLabel("重复匹配:"))
        self.cmb_policy = QComboBox()
        for key, label in finder.POLICIES:
            self.cmb_policy.addItem(label, key)
        row.addWidget(self.cmb_policy)
        self.btn_import = QPushButton(get_icon("zoom"), " 查找并导入 SNP")
        self.btn_import.clicked.connect(self._do_import)
        row.addWidget(self.btn_import)
        self.btn_clear = QPushButton("清除选择")
        self.btn_clear.setToolTip("清除所有已选中的 Die 标记")
        self.btn_clear.clicked.connect(self.clear_selection)
        row.addWidget(self.btn_clear)
        row.addStretch(1)
        self.lbl_sel = QLabel("已选 0")
        row.addWidget(self.lbl_sel)
        lay.addLayout(row)

        # Map 画布（连续值栅格 + colorbar）
        self.fig = Figure(figsize=(6, 5.6), dpi=100)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        lay.addWidget(self.canvas, 1)

        # 选点表格：选中 Die 的坐标/当前参数值与程序合成的匹配串；
        # 包一层容器，可弹出为独立窗口（关闭后自动嵌回原位）
        self._tbl_pop = None                # (弹窗, 主布局原位置)
        self._tbl_sec = QWidget()
        tlay = QVBoxLayout(self._tbl_sec)
        tlay.setContentsMargins(0, 0, 0, 0)
        tlay.setSpacing(2)
        trow = QHBoxLayout()
        trow.addStretch(1)
        self.btn_tbl_pop = QPushButton("弹出表格")
        self.btn_tbl_pop.setToolTip(
            "把选点表格弹出为独立窗口查看，关闭后自动回到原位")
        self.btn_tbl_pop.clicked.connect(self._popout_table)
        trow.addWidget(self.btn_tbl_pop)
        tlay.addLayout(trow)
        self.sel_table = QTableWidget(0, 5)
        self.sel_table.setHorizontalHeaderLabels(
            ["X", "Y", "参数", "值", "匹配串"])
        self.sel_table.verticalHeader().setVisible(False)
        self.sel_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.sel_table.setMaximumHeight(130)
        hh = self.sel_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)   # 匹配串列自适应
        self.sel_table.setColumnWidth(0, 50)
        self.sel_table.setColumnWidth(1, 50)
        self.sel_table.setColumnWidth(2, 90)
        self.sel_table.setColumnWidth(3, 90)
        self.cmb_pcol.currentIndexChanged.connect(
            lambda _i: self._refresh_sel_table())
        tlay.addWidget(self.sel_table)
        lay.addWidget(self._tbl_sec)

        self.progress = QProgressBar()
        self.progress.setFormat("%p%")
        self.progress.hide()
        lay.addWidget(self.progress)
        self.lbl_info = QLabel("左键点选 Die，左键拖动框选（累加选择），"
                               "右键拖动框选放大；悬浮显示参数值；查找串 = "
                               "LOT + 连接符 + WAFER + 连接符 + X + 连接符 + Y"
                               "（勾选 Wafer ID 补齐后按位补零）；"
                               "下方表格列出选中 Die 与合成的匹配串；"
                               "Ctrl+C 复制 Map 图像到剪贴板")
        self.lbl_info.setObjectName("hint")
        lay.addWidget(self.lbl_info)

        self.canvas.mpl_connect("button_press_event", self._on_press)
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("button_release_event", self._on_release)

        # 画布尺寸变化后重新排版居中（防抖：拖动窗口期间不反复重排）
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(80)
        self._resize_timer.timeout.connect(self._relayout_draw)
        self.canvas.mpl_connect("resize_event", self._on_fig_resize)

        # Ctrl+C 复制 Map 图像到剪贴板（焦点在文本输入框时仍复制文本）
        sc = QShortcut(QKeySequence("Ctrl+C"), self)
        sc.setContext(Qt.WindowShortcut)
        sc.activated.connect(self._copy_image)

        # 默认开启 Wafer ID 补齐；必须在 sel_table 等控件建好后勾选，
        # 因为 toggled 会同步触发 _refresh_sel_table
        self.chk_wpad.setChecked(True)
        self.refresh_plot()

    def _copy_image(self):
        """Ctrl+C：把 Map 画布图像复制到剪贴板；
        焦点在文本输入框（连接符/S 参数）时让位给文本复制。"""
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):
            fw.copy()
            return
        QGuiApplication.clipboard().setPixmap(self.canvas.grab())
        self.lbl_info.setText("Map 图像已复制到剪贴板")

    # ---------------- 绘制 ----------------
    def cur_param(self):
        return self.cmb_pcol.currentText()

    def _on_follow_changed(self, on):
        self.range_bar.setEnabled(not on)
        if not on:
            # 预填统一设置当前解析出的数值范围，方便在其基础上单独微调
            spec = dict(self.win.range_spec)
            spec["vmin"], spec["vmax"] = self._eval_spec(spec)
            self.range_bar.set_spec(spec)
        self.refresh_plot()

    def _auto_range(self):
        """当前参数全部 die 的 min/max（忽略 NaN）；无数值时给 0/1。"""
        c = self.cur_param()
        vals = [r["params"].get(c, float("nan")) for r in self.rows]
        vals = np.asarray(vals, dtype=float)
        vals = vals[~np.isnan(vals)]
        if vals.size == 0:
            return 0.0, 1.0
        lo, hi = float(vals.min()), float(vals.max())
        if lo == hi:                        # 全同值：撑开一点避免除零警告
            hi = lo + 1.0
        return lo, hi

    def _sigma_range(self, nsigma):
        """当前参数全部 die 的中位值 ± nsigma 倍标准差（忽略 NaN）。"""
        c = self.cur_param()
        vals = [r["params"].get(c, float("nan")) for r in self.rows]
        vals = np.asarray(vals, dtype=float)
        vals = vals[~np.isnan(vals)]
        if vals.size == 0:
            return 0.0, 1.0
        med, sd = float(np.median(vals)), float(vals.std())
        lo, hi = med - nsigma * sd, med + nsigma * sd
        if lo == hi:                        # 全同值：撑开一点避免除零警告
            hi = lo + 1.0
        return lo, hi

    def _eval_spec(self, spec):
        """把范围 spec 解析为数值 (vmin, vmax)（按当前参数的数据）。"""
        mode = spec["mode"]
        if mode == "sigma":
            return self._sigma_range(spec["nsigma"])
        if mode == "manual":
            vmin, vmax = spec["vmin"], spec["vmax"]
            if vmin == vmax:
                vmax = vmin + 1.0
            elif vmin > vmax:
                vmin, vmax = vmax, vmin
            return vmin, vmax
        return self._auto_range()

    def _resolve_range(self):
        """当前生效的 (vmin, vmax, 色阶数)：勾选「统一范围」用主窗口
        设置，否则用本张 Map 范围条的值。"""
        spec = (self.win.range_spec if self.chk_follow.isChecked()
                else self.range_bar.spec())
        vmin, vmax = self._eval_spec(spec)
        return vmin, vmax, max(int(spec["levels"]), 0)

    def refresh_plot(self):
        if self._cbar is not None:          # 旧 colorbar 连同其轴一起移除
            self._cbar.remove()
            self._cbar = None
        self.ax.clear()
        if not self.rows or not self.cur_param():
            self.canvas.draw_idle()
            return
        xs = sorted({r["x"] for r in self.rows})
        ys = sorted({r["y"] for r in self.rows})
        # 整列/整行坐标缺失时留空：栅格覆盖完整整数区间，不挤压在一起；
        # 坐标区间过大（稀疏坐标）时退回紧凑布局，防止栅格占用过多内存
        x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
        if (x1 - x0 + 1) * (y1 - y0 + 1) <= self.MAX_GRID_CELLS:
            xs_u, ys_u = range(x0, x1 + 1), range(y0, y1 + 1)
        else:
            xs_u, ys_u = xs, ys
        xi = {x: i for i, x in enumerate(xs_u)}
        yi = {y: i for i, y in enumerate(ys_u)}
        c = self.cur_param()
        grid = np.full((len(ys_u), len(xs_u)), np.nan)
        for r in self.rows:
            grid[yi[r["y"]], xi[r["x"]]] = r["params"].get(c, float("nan"))
        # 颜色范围与色阶：自动 / 中位值±Nσ / 手动 vmin/vmax；
        # 色阶数 ≥2 时把范围均分为 N 个离散色带（BoundaryNorm）
        vmin, vmax, levels = self._resolve_range()
        if levels >= 2:
            cmap = mpl.colormaps[self.cmb_cmap.currentText()].resampled(levels)
            norm = mpl.colors.BoundaryNorm(
                np.linspace(vmin, vmax, levels + 1), cmap.N)
        else:
            cmap = mpl.colormaps[self.cmb_cmap.currentText()].copy()
            norm = mpl.colors.Normalize(vmin, vmax)
        cmap.set_bad("#f3f3f3")             # 无 die / 非数值的空位
        ext = [xs_u[0] - 0.5, xs_u[-1] + 0.5, ys_u[0] - 0.5, ys_u[-1] + 0.5]
        # 默认 aspect="equal"：X/Y 等比例，晶圆不因两边长度不同而变形（保持圆形）；
        # 勾选「Die 按 X/Y 反比」后格子宽:高 = Y 数:X 数（die 越多的一边越窄）
        nx, ny = len(xs_u), len(ys_u)
        aspect = (nx / ny) if self.chk_daspect.isChecked() else "equal"
        im = self.ax.imshow(np.ma.masked_invalid(grid), cmap=cmap, norm=norm,
                            extent=ext, origin="lower", aspect=aspect,
                            interpolation="nearest", zorder=1)
        self._cbar = self.fig.colorbar(im, ax=self.ax,
                                       fraction=0.046, pad=0.04)
        self._cbar.set_label(c)
        # 轴增长方向由主窗口组合框决定（Y 默认向下递增）
        if self.win.cmb_x.currentIndex() == 1:
            self.ax.set_xlim(ext[1], ext[0])
        else:
            self.ax.set_xlim(ext[0], ext[1])
        if self.win.cmb_y.currentIndex() == 1:
            self.ax.set_ylim(ext[3], ext[2])
        else:
            self.ax.set_ylim(ext[2], ext[3])
        if self.chk_grid.isChecked():       # 晶格线：die 边界的细白线
            self.ax.set_xticks([x - 0.5 for x in xs_u] + [xs_u[-1] + 0.5],
                               minor=True)
            self.ax.set_yticks([y - 0.5 for y in ys_u] + [ys_u[-1] + 0.5],
                               minor=True)
            self.ax.grid(which="minor", color="#ffffff", lw=0.5, zorder=2)
            self.ax.tick_params(which="minor", length=0)
        self.ax.set_xlabel("DIE X")
        self.ax.set_ylabel("DIE Y")
        self.ax.tick_params(labelsize=8)
        self._sel_artist = self.ax.scatter(
            [], [], s=140, marker="s", facecolors="none",
            edgecolors="#e81123", linewidths=1.6, zorder=3)
        self._update_sel_overlay()
        self._layout_axes()
        self.canvas.draw_idle()

    def _layout_axes(self):
        """tight_layout 排版后把 Map + colorbar 整体平移到画布正中。

        tight_layout 的留边与等比收缩都依赖 figure 当前尺寸，且等比收缩
        只在绘制时才落定到 ax 位置上：先排版并真正绘制一次，量出 Map
        实际边框后与 colorbar 一起平移，使整体在画布正中。"""
        self.fig.tight_layout()
        if self._cbar is None:
            return
        self.canvas.draw()
        pos = self.ax.get_position()
        cpos = self._cbar.ax.get_position()
        dx = 0.5 - (pos.x0 + cpos.x1) / 2
        dy = 0.5 - (min(pos.y0, cpos.y0) + max(pos.y1, cpos.y1)) / 2
        if abs(dx) > 1e-3 or abs(dy) > 1e-3:
            self.ax.set_position([pos.x0 + dx, pos.y0 + dy,
                                  pos.width, pos.height])
            self._cbar.ax.set_position([cpos.x0 + dx, cpos.y0 + dy,
                                        cpos.width, cpos.height])

    def _on_fig_resize(self, _event):
        """画布尺寸变化（窗口最大化/拖分栏）：figure 变了，按旧尺寸算的
        留边不再居中；防抖后重新排版，拖动期间不反复重排。"""
        if not self.rows or self._cbar is None:
            return
        self._resize_timer.start()

    def _relayout_draw(self):
        self._layout_axes()
        self.canvas.draw_idle()

    def _update_sel_overlay(self):
        if self._sel_artist is None:
            return
        pts = list(self.selected)
        self._sel_artist.set_offsets(pts if pts else np.empty((0, 2)))
        self.lbl_sel.setText(f"已选 {len(pts)}")
        self._refresh_sel_table()

    # 选中极多时表格只显示前若干行，避免数十万单元格卡界面
    SEL_TABLE_CAP = 2000

    def _fmt_val(self, r):
        """当前参数在该 die 的显示值；NaN 显示为 '-'。"""
        v = r["params"].get(self.cur_param(), float("nan"))
        return f"{v:.6g}" if v == v else "-"

    def _refresh_sel_table(self):
        """选点表格：选中 Die 的 X/Y/参数值 + 程序合成的匹配串。

        连接符、Wafer ID 补齐、参数列切换时同步刷新。"""
        tbl = self.sel_table
        keys = sorted(self.selected)[:self.SEL_TABLE_CAP]
        tbl.setUpdatesEnabled(False)
        tbl.setRowCount(len(keys))
        for i, k in enumerate(keys):
            r = self.die_at[k]
            for j, v in enumerate((str(k[0]), str(k[1]), self.cur_param(),
                                   self._fmt_val(r), self._match_str(k))):
                tbl.setItem(i, j, QTableWidgetItem(v))
        tbl.setUpdatesEnabled(True)

    def _on_wpad_changed(self, on):
        self.spin_wpad.setEnabled(on)
        self._refresh_sel_table()

    # ---------------- 选点表格弹出 ----------------
    def _popout_table(self):
        """把选点表格移入独立窗口；关闭弹窗后自动嵌回原位。

        移动的是表格本体而非副本，弹出期间点选/框选仍实时刷新。"""
        if self._tbl_pop is not None:
            self._tbl_pop[0].raise_()
            self._tbl_pop[0].activateWindow()
            return
        idx = self.layout().indexOf(self._tbl_sec)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"选点表格 — LOT {self.lot} / Wafer {self.wafer}")
        dlg.setWindowFlags(Qt.Window |
                           Qt.WindowMinMaxButtonsHint |
                           Qt.WindowCloseButtonHint)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(8, 8, 8, 8)
        v.addWidget(self._tbl_sec)
        dlg.resize(760, 420)
        self.sel_table.setMaximumHeight(16777215)   # 弹窗中表格占满
        self._tbl_sec.show()
        self._tbl_pop = (dlg, idx)
        dlg.finished.connect(self._dock_table)
        dlg.show()              # 非模态：Map 与表格弹窗可同时操作

    def _dock_table(self, _r=0):
        pair, self._tbl_pop = self._tbl_pop, None
        if pair is None:
            return
        _dlg, idx = pair
        self.layout().insertWidget(idx, self._tbl_sec)
        self.sel_table.setMaximumHeight(130)
        self._tbl_sec.show()

    # ---------------- 交互 ----------------
    def _die_near(self, x, y):
        if x is None or y is None:
            return None
        key = (int(round(x)), int(round(y)))
        if key in self.die_at and abs(x - key[0]) <= 0.6 and abs(y - key[1]) <= 0.6:
            return key
        return None

    def _on_press(self, event):
        if event.inaxes is not self.ax:
            return
        if event.button == 1:
            self._press = (event.x, event.y, event.xdata, event.ydata)
        elif event.button == 3:
            self._zpress = (event.x, event.y, event.xdata, event.ydata)

    def _on_motion(self, event):
        if event.inaxes is not self.ax or event.xdata is None:
            QToolTip.hideText()
            return
        if self._press is not None:         # 左键拖动 -> 框选（并集）
            dx = abs(event.x - self._press[0])
            dy = abs(event.y - self._press[1])
            if dx > 6 or dy > 6:
                x0, y0 = self._press[2], self._press[3]
                if self._rect is not None:
                    self._rect.remove()
                self._rect = Rectangle(
                    (min(x0, event.xdata), min(y0, event.ydata)),
                    abs(event.xdata - x0), abs(event.ydata - y0),
                    fc="#0067c0", ec="#0067c0", lw=1.0, alpha=0.15, zorder=2)
                self.ax.add_patch(self._rect)
                self.canvas.draw_idle()
            return
        if self._zpress is not None:        # 右键拖动 -> 框选放大
            dx = abs(event.x - self._zpress[0])
            dy = abs(event.y - self._zpress[1])
            if dx > 6 or dy > 6:
                x0, y0 = self._zpress[2], self._zpress[3]
                if self._zrect is not None:
                    self._zrect.remove()
                self._zrect = Rectangle(
                    (min(x0, event.xdata), min(y0, event.ydata)),
                    abs(event.xdata - x0), abs(event.ydata - y0),
                    fc="#107c10", ec="#107c10", lw=1.0, alpha=0.12, zorder=2)
                self.ax.add_patch(self._zrect)
                self.canvas.draw_idle()
            return
        # 悬浮显示 die 信息（光标旁 QToolTip + 底部栏）
        key = self._die_near(event.xdata, event.ydata)
        if key:
            tip = self._tip_for(key)
            self.lbl_info.setText(tip)
            QToolTip.showText(QCursor.pos(), tip, self.canvas)
        else:
            QToolTip.hideText()

    def _tip_for(self, key):
        """悬浮提示：该坐标的全部参数值（当前参数在前）。"""
        r = self.die_at.get(key)
        if r is None:
            return ""
        x, y = key
        parts = []
        cur = self.cur_param()
        for c in ([cur] + [c for c in self.win.param_cols if c != cur]):
            v = r["params"].get(c, float("nan"))
            parts.append(f"{c}={v:.6g}" if v == v else f"{c}=-")
        return f"({x}, {y})  " + "  ".join(parts)

    def _on_release(self, event):
        if event.button == 3 and self._zpress is not None:
            _, _, x0, y0 = self._zpress
            self._zpress = None
            if self._zrect is not None:     # 框选放大
                rect, self._zrect = self._zrect, None
                rect.remove()
                if event.xdata is not None:
                    x1, y1 = event.xdata, event.ydata
                    if x0 != x1 and y0 != y1:
                        lo_x, hi_x = sorted((x0, x1))
                        lo_y, hi_y = sorted((y0, y1))
                        # 保持当前轴增长方向（支持递增 ←/↓ 模式）
                        if self.ax.get_xlim()[0] > self.ax.get_xlim()[1]:
                            self.ax.set_xlim(hi_x, lo_x)
                        else:
                            self.ax.set_xlim(lo_x, hi_x)
                        if self.ax.get_ylim()[0] > self.ax.get_ylim()[1]:
                            self.ax.set_ylim(hi_y, lo_y)
                        else:
                            self.ax.set_ylim(lo_y, hi_y)
                self.canvas.draw_idle()
            return
        if self._press is None or event.button != 1:
            return
        px, py, x0, y0 = self._press
        self._press = None
        if self._rect is not None:          # 框选：并集（保留之前点选）
            rect, self._rect = self._rect, None
            rect.remove()
            if event.xdata is not None:
                x1, y1 = event.xdata, event.ydata
                lo_x, hi_x = sorted((x0, x1))
                lo_y, hi_y = sorted((y0, y1))
                self.selected |= {k for k in self.die_at
                                  if lo_x <= k[0] <= hi_x
                                  and lo_y <= k[1] <= hi_y}
        elif event.inaxes is self.ax:       # 点选：切换单个
            key = self._die_near(event.xdata, event.ydata)
            if key:
                self.selected.symmetric_difference_update({key})
        self._update_sel_overlay()
        self.canvas.draw_idle()

    def clear_selection(self):
        self.selected.clear()
        self._update_sel_overlay()
        self.canvas.draw_idle()

    # ---------------- 查找导入 ----------------
    def _wafer_str(self, r):
        """匹配串中的 WAFER 部分：开启长度补齐时按位左补零
        （如 Wafer 2 补 2 位 -> 02）；非数字 Wafer 长度已达位宽则不变。"""
        w = r["wafer"]
        if self.chk_wpad.isChecked():
            w = w.zfill(self.spin_wpad.value())
        return w

    def _match_str(self, k):
        """程序合成的 die 匹配串：LOT + 连接符 + WAFER + 连接符 + X + 连接符 + Y。"""
        c = self.ed_conn.text() or "_"
        r = self.die_at[k]
        return f"{r['lot']}{c}{self._wafer_str(r)}{c}{k[0]}{c}{k[1]}"

    def selected_strings(self):
        """选中 Die 的查找串（去重，保持顺序）。"""
        keys = sorted(self.selected)
        return finder.dedupe([self._match_str(k) for k in keys])

    def _do_import(self):
        if self._worker is not None and self._worker.isRunning():
            return                                  # 上一次查找还在进行
        if not self.selected:
            msgbox.information(self, "未选择 Die",
                                    "请先点选或框选要导入的 Die")
            return
        locs = self.win.locations()
        if not locs:
            msgbox.information(self, "无检索位置",
                                    "请先在主窗口添加 SNP 检索位置")
            return
        param = self.cmb_param.currentText().strip().upper().replace(" ", "")
        try:
            parse_param(param)
        except ValueError as e:
            msgbox.warning(self, "S 参数无效", str(e))
            return
        strings = self.selected_strings()
        self._param = param
        self._str2die = {self._match_str(k): self.die_at[k]
                         for k in sorted(self.selected)}
        self.btn_import.setEnabled(False)
        self.progress.setRange(0, len(locs))
        self.progress.setValue(0)
        self.progress.show()
        # 后台线程扫描：大压缩包/大量文件时界面不卡死
        self._worker = finder.ScanWorker(locs, strings, parent=self)
        self._worker.sig_progress.connect(
            lambda done, _total: self.progress.setValue(done))
        self._worker.sig_done.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, groups):
        self.btn_import.setEnabled(True)
        if groups is None:
            self.progress.hide()
            if self._worker and self._worker.error:
                msgbox.warning(self, "查找失败", self._worker.error)
            return
        pairs = finder.apply_policy(groups, self.cmb_policy.currentData())
        entries, failed = [], []
        self.progress.setRange(0, max(len(pairs), 1))
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for i, (key, hit) in enumerate(pairs):
                die = self._str2die.get(key)
                if die is None:
                    continue
                try:
                    path = finder.hit_to_path(hit, self.win.extractor)
                    # Umap 无 Bin 概念：参数名/值进 bin_desc（悬浮提示），
                    # bin_num=0 表示非 Bin Map 来源（import_wafer_files 容忍）
                    entries.append(dict(
                        path=path, bin_num=0,
                        bin_desc=f"{self.cur_param()}={self._fmt_val(die)}",
                        is_pass=False))
                except Exception as e:      # noqa: BLE001
                    failed.append(f"{hit.name}: {e}")
                self.progress.setValue(i + 1)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        missed = len(self.selected) - len(entries) - len(failed)
        msg = f"匹配 {len(entries)} 个文件"
        if missed > 0:
            msg += f"，{missed} 个 Die 未匹配到文件"
        if failed:
            msgbox.warning(self, "部分文件解压失败", "\n".join(failed))
        self.lbl_info.setText(msg)
        if entries:
            self.win.emit_import(entries, self._param)

    def stop_worker(self):
        """取消后台查找并等其退出（重新读取数据/关闭窗口前调用）。"""
        if self._worker is not None and self._worker.isRunning():
            self._worker.abort()
            self._worker.wait(10000)

    def closeEvent(self, event):
        # 关闭只是隐藏：实例由主窗口 _maps 保留，再次打开时选中标记、
        # 缩放状态都在（重新读取数据时才会销毁重建）
        self.stop_worker()
        event.ignore()
        self.hide()
