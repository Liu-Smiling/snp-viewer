"""主窗口：工具栏、多标签页、项目管理、各面板联动。"""
import io
import json
import os
import random
import shutil

import skrf as rf
from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (QAction, QActionGroup, QApplication, QCheckBox,
                             QColorDialog,
                             QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                             QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                             QLineEdit, QMainWindow, QMenu,
                             QProgressBar, QPushButton, QShortcut, QSplitter,
                             QTabBar, QTabWidget, QToolBar, QToolButton,
                             QVBoxLayout, QWidget)

from . import msgbox
from .dialogs import FileManagerDialog
from .excel_io import parallel_map as _parallel_map
from .icons import color_icon, get_icon
from .models import (DEFAULT_COLORS, Trace, canon_path, is_sim_path,
                     is_virtual_path, load_sim_networks, network_from_arrays,
                     parse_param, path_exists, snp_to_arrays,
                     split_virtual_path)
from .panels import (CollapsibleSidebar, LeftPanel, RightPanel,
                     attach_delete_menu)
from .plot_canvas import CARTESIAN, PLOT_TYPES, PlotCanvas
from .style import apply_style, current_theme, set_theme

PROJECT_FILTER = "SNP 项目 (*.snpproj)"
_TS_EXTS = ("*.s1p *.s2p *.s3p *.s4p *.s5p *.s6p *.s7p "
            "*.s8p *.ts *.S1P *.S2P *.S3P *.S4P")
FILE_FILTER = ("所有支持的格式 (" + _TS_EXTS + " *.cti *.citi *.mdf);;"
               "Touchstone 文件 (" + _TS_EXTS + ");;"
               "CITIfile 文件 (*.cti *.citi);;MDIF 文件 (*.mdf);;"
               "所有文件 (*)")

# 标签页随机配色：取自 Fluent / WinUI3 强调色板，与界面主题和谐
TAB_PALETTE = ("#0067c0", "#107c10", "#d83b01", "#5c2e91", "#038387",
               "#ca5010", "#986f0b", "#c239b3", "#4f6bed", "#00b7c3",
               "#8764b8", "#d13438")


def load_network(path):
    """加载 SNP 文件为 skrf.Network。

    支持“压缩包::成员”虚拟路径（finder 检索/拖入 zip、rar 时产生）：
    直接读包内成员字节流交给 skrf 解析，不解压到临时目录。"""
    if is_virtual_path(path):
        from . import finder as finder_mod   # 惰性导入，加快启动
        container, member = split_virtual_path(path)
        buf = io.StringIO(finder_mod.read_member_text(container, member))
        # skrf 依据 .name 的扩展名识别 Touchstone 格式
        buf.name = member.replace("\\", "/").rsplit("/", 1)[-1]
        return rf.Network(buf)
    return rf.Network(path)


class PlotTab(QWidget):
    """一个标签页：图表类型/散点选择条 + 画布。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title_override = None      # 自定义标签页标题（如按 S 参数命名）
        self.color = None               # 标签页标记色（TAB_PALETTE 中的值）
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("图表类型:"))
        self.combo = QComboBox()
        for key, label in PLOT_TYPES:
            self.combo.addItem(label, key)
        bar.addWidget(self.combo)
        self.chk_scatter = QCheckBox("散点图")
        self.chk_scatter.toggled.connect(self._on_scatter)
        bar.addWidget(self.chk_scatter)
        self.chk_decimate = QCheckBox("降采样")
        self.chk_decimate.setToolTip(
            "显示数据降采样（LTTB）：曲线多时自动降低单条曲线显示点数，\n"
            "大文件或多曲线时显著提升缩放/平移流畅度；\n"
            "只影响显示，不修改原始数据")
        self.chk_decimate.setChecked(True)   # 默认开启（多曲线流畅）
        self.chk_decimate.toggled.connect(self._on_decimate)
        bar.addWidget(self.chk_decimate)
        bar.addStretch(1)
        self.btn_texts = QPushButton(get_icon("edit"), " 设置")
        self.btn_texts.setToolTip("图表设置：标题 / 轴名 / 频率单位 / 网格间隔"
                                  "（标题和轴名也可双击图中的文字直接改）")
        bar.addWidget(self.btn_texts)
        self.count_label = QLabel("0 条曲线")
        self.count_label.setObjectName("hint")
        bar.addWidget(self.count_label)
        lay.addLayout(bar)
        self.canvas = PlotCanvas(self)
        # 与 chk_decimate 默认勾选保持一致（setChecked 初始不触发 toggled）
        self.canvas.decimate = self.chk_decimate.isChecked()
        lay.addWidget(self.canvas, 1)

    def _on_scatter(self, on):
        self.canvas.scatter = on
        self.canvas.redraw()

    def _on_decimate(self, on):
        self.canvas.decimate = on
        self.canvas.redraw()

    @property
    def plot_type(self):
        return self.combo.currentData()

    def set_plot_type(self, ptype):
        idx = self.combo.findData(ptype)
        if idx >= 0:
            self.combo.setCurrentIndex(idx)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SNP 曲线分析工具")
        self.resize(1480, 920)

        self.networks = {}          # abspath -> skrf.Network
        self.aliases = {}           # abspath -> 显示名称（文件管理窗口中改名）
        self._finder_dlg = None     # 文件查找窗口（复用实例，关闭后内容保留）
        self._wafer_win = None      # Wafer Bin Map 窗口（复用实例，数据不丢）
        self._umap_win = None       # Umap 色阶图窗口（复用实例，数据不丢）
        self._cal_dlg = None        # 校准对话框（复用实例，校准对象缓存其中）
        self._vf_dlg = None         # 等效电路提取对话框（复用实例）
        self._theory_dlg = None     # 理论元件对比对话框（复用实例）
        self._help_dlg = None       # 使用说明对话框（复用实例）
        self._calcmp_win = None     # 校准比对窗口（复用实例，状态自动持久化）
        self._drop_extractor = None  # 拖入压缩包时的解压器（惰性创建）
        self._color_cycle = 0
        self._refreshing = False
        self._saved_split_sizes = None

        self._build_toolbar()

        self.left = LeftPanel()
        self.right = RightPanel()
        self.sidebar = CollapsibleSidebar(self.right)   # 右侧可折叠侧栏
        self.sidebar.toggled.connect(self._on_sidebar_toggled)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(False)   # 使用自定义关闭按钮（标签页右侧 × 图标）
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.addWidget(self.left)
        self.splitter.addWidget(self.tabs)
        self.splitter.addWidget(self.sidebar)
        self.splitter.setSizes([280, 880, 320])
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setCollapsible(2, False)   # 收起只通过侧栏按钮
        self.setCentralWidget(self.splitter)

        self.coord_label = QLabel("")
        self.statusBar().addPermanentWidget(self.coord_label)
        # 耗时操作进度条：状态栏右侧，WinUI3 配色（样式见 style.py），显示百分比
        self.progress = QProgressBar()
        self.progress.setObjectName("statusProgress")
        self.progress.setFormat("%p%")
        self.progress.setFixedWidth(220)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().showMessage("就绪")

        self.setAcceptDrops(True)   # 支持直接拖入 SNP 文件
        self._connect_signals()
        self.new_tab()

        # 快捷键：Tab 新建标签页、Ctrl+S 保存图像（焦点在标签页/绘图区域时）
        self._sc_tab = QShortcut(QKeySequence(Qt.Key_Tab), self.tabs)
        self._sc_tab.setContext(Qt.WidgetWithChildrenShortcut)
        self._sc_tab.activated.connect(self.new_tab)
        self._sc_img = QShortcut(QKeySequence("Ctrl+S"), self.tabs)
        self._sc_img.setContext(Qt.WidgetWithChildrenShortcut)
        self._sc_img.activated.connect(self.save_image)

    # ---------------- 进度条（耗时操作统一入口） ----------------
    def progress_begin(self, maximum, text="处理中…"):
        self.progress.setRange(0, max(1, maximum))
        self.progress.setValue(0)
        self.progress.show()
        self.statusBar().showMessage(text)
        QApplication.processEvents()

    def progress_step(self, value, text=None):
        self.progress.setValue(value)
        if text:
            self.statusBar().showMessage(text)
        QApplication.processEvents()

    def progress_end(self, text=None):
        self.progress.hide()
        if text:
            self.statusBar().showMessage(text)
        else:
            self.statusBar().clearMessage()   # 清掉“正在…”提示

    # ---------------- 拖放打开文件 ----------------
    def _classify_drops(self, mime):
        """把拖入的本地路径分类为 (SNP 文件, 文件夹, 压缩包)。

        toLocalFile() 正确处理中文等非 ASCII 路径。"""
        from . import finder as finder_mod   # 惰性导入，加快启动
        snp, folders, archives = [], [], []
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            p = url.toLocalFile()
            if os.path.isfile(p) and finder_mod.is_snp_name(p):
                snp.append(p)
            elif os.path.isdir(p):
                folders.append(p)
            elif os.path.isfile(p) and finder_mod.is_archive_name(p):
                archives.append(p)
        return snp, folders, archives

    def dragEnterEvent(self, event):
        if any(self._classify_drops(event.mimeData())):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        snp, folders, archives = self._classify_drops(event.mimeData())
        if not (snp or folders or archives):
            event.ignore()
            return
        event.acceptProposedAction()
        self.import_dropped(snp, folders, archives)

    def import_dropped(self, snp, folders, archives):
        """拖入导入：SNP 文件直接加载；文件夹/压缩包深度检索其中
        所有 SNP 文件（含任意深层子路径）；zip/rar 成员免解压直读。"""
        from . import finder as finder_mod   # 惰性导入，加快启动
        paths = list(snp)
        failed = []
        steps = len(folders) + len(archives)
        if steps:
            self.progress_begin(steps, "正在深度检索拖入的文件夹/压缩包…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for i, d in enumerate(folders):
                paths.extend(h.fs_path() for h in finder_mod.iter_folder(d))
                self.progress_step(i + 1, f"正在扫描 {d}")
            for j, a in enumerate(archives):
                try:
                    hits = list(finder_mod.iter_archive(a))
                except Exception as e:      # noqa: BLE001
                    failed.append(f"{os.path.basename(a)}: {e}")
                    hits = []
                # zip/rar 免解压直读；只有 7z 需要解压器（惰性创建临时目录）
                if (self._drop_extractor is None
                        and a.lower().endswith(".7z")):
                    self._drop_extractor = finder_mod.Extractor()
                for hit in hits:
                    try:
                        paths.append(finder_mod.hit_to_path(
                            hit, self._drop_extractor))
                    except Exception as e:  # noqa: BLE001
                        failed.append(f"{hit.name}: {e}")
                self.progress_step(len(folders) + j + 1,
                                   f"正在读取 {os.path.basename(a)} 中的 SNP")
        finally:
            QApplication.restoreOverrideCursor()
            if steps:
                self.progress_end()
        if failed:
            msgbox.warning(self, "部分文件读取失败", "\n".join(failed))
        if paths:
            self.add_file_paths(paths)
        self.statusBar().showMessage(
            f"拖入导入：直接 {len(snp)} 个 + 文件夹 {len(folders)} 个 + "
            f"压缩包 {len(archives)} 个，共加载 {len(paths)} 个文件")

    # ---------------- 工具栏 ----------------
    def _build_toolbar(self):
        tb = QToolBar("主工具栏")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(tb)

        def act(icon, text, slot, checkable=False, tip=None):
            a = QAction(get_icon(icon), text, self)
            a.setCheckable(checkable)
            a.setToolTip(tip or text)
            if checkable:
                a.toggled.connect(slot)
            else:
                a.triggered.connect(slot)
            tb.addAction(a)
            return a

        # 「文件」下拉菜单：打开/项目/管理/查找/Bin Map 集中在这里
        self.btn_file = QToolButton()
        self.btn_file.setText(" 文件 ")
        self.btn_file.setIcon(get_icon("folder"))
        self.btn_file.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_file.setPopupMode(QToolButton.InstantPopup)
        self.file_menu = QMenu(self.btn_file)

        def mact(icon, text, slot, sc=None):
            a = self.file_menu.addAction(get_icon(icon), text, slot)
            a.setIconVisibleInMenu(True)
            if sc:
                a.setShortcut(QKeySequence(sc))
            return a

        mact("folder", "打开文件", self.open_files)
        mact("project", "打开项目", self.open_project)
        mact("save", "保存项目", self.save_project)
        self.file_menu.addSeparator()
        mact("edit", "文件管理…", self.open_file_manager, "Ctrl+M")
        mact("zoom", "文件查找…", self.open_file_finder, "Ctrl+F")
        mact("wafer", "Bin Map…", self.open_wafer_map, "Ctrl+G")
        mact("umap", "Umap 色阶图…", self.open_umap)
        self.file_menu.addSeparator()
        # 界面风格切换（设置持久化到 QSettings，重启后保持）
        self.theme_menu = self.file_menu.addMenu(get_icon("palette"), "界面风格")
        self._theme_group = QActionGroup(self)
        for key, label in (("fluent", "默认"), ("glass", "液态玻璃")):
            a = self.theme_menu.addAction(label)
            a.setCheckable(True)
            a.setData(key)
            a.setChecked(key == current_theme())
            self._theme_group.addAction(a)
            a.triggered.connect(
                lambda _c=False, k=key: self.set_ui_theme(k))
        self.btn_file.setMenu(self.file_menu)
        tb.addWidget(self.btn_file)

        # 「高级工具」下拉菜单：校准 / 等效电路提取 / 理论元件 / 使用说明
        self.btn_adv = QToolButton()
        self.btn_adv.setText(" 高级工具 ")
        self.btn_adv.setIcon(get_icon("gear"))
        self.btn_adv.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_adv.setPopupMode(QToolButton.InstantPopup)
        self.adv_menu = QMenu(self.btn_adv)

        def aact(icon, text, slot):
            a = self.adv_menu.addAction(get_icon(icon), text, slot)
            a.setIconVisibleInMenu(True)
            return a

        aact("edit", "校准…", self.open_calibration)
        aact("chart", "等效电路提取…", self.open_vector_fit)
        aact("plus", "理论元件对比…", self.open_theory_element)
        self.adv_menu.addSeparator()
        aact("eye", "使用说明…", self.open_help)
        self.btn_adv.setMenu(self.adv_menu)
        tb.addWidget(self.btn_adv)
        act("calcmp", "校准比对", self.open_cal_compare,
            tip="多文件夹校准件（Short/Open/Load/Thru）对比与 Gap 分析")
        tb.addSeparator()

        act("new_tab", "新建标签页", lambda: self.new_tab())
        tb.addSeparator()
        self.act_marker = act("marker", "标记", self.on_marker_mode,
                              checkable=True,
                              tip="开启后在曲线上点击可添加 x,y 标记")
        self.act_zoom = act("zoom", "框选放大", self.on_zoom_mode,
                            checkable=True,
                            tip="开启后用鼠标左键拖出矩形区域放大；"
                                "也可以直接按住右键框选，按住中键拖动平移")
        self.act_legend = act("legend", "图例", self.on_legend,
                              checkable=True, tip="显示/隐藏图例")
        # 此时标签页尚未创建，屏蔽信号避免触发 on_legend
        self.act_legend.blockSignals(True)
        self.act_legend.setChecked(True)
        self.act_legend.blockSignals(False)
        act("image", "保存图像", self.save_image)
        act("reset", "复位视图", lambda: self.current_canvas() and
            self.current_canvas().reset_view())

    def set_ui_theme(self, name):
        """切换界面风格（默认/液态玻璃）并保存设置，所有窗口即时生效。"""
        set_theme(name)
        apply_style(QApplication.instance(), name)

    def _connect_signals(self):
        self.left.sig_remove_files.connect(self.remove_selected_files)
        self.left.sig_plot.connect(self.plot_selected)
        self.left.sig_plot_split.connect(self.plot_per_param)
        self.left.sig_selection_changed.connect(self.refresh_param_grid)

        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self.on_current_tab_changed)
        # 双击标签页标题 -> 重命名
        self.tabs.tabBar().tabBarDoubleClicked.connect(self._rename_tab_dialog)

        self.right.trace_list.itemChanged.connect(self.on_trace_item_changed)
        self.right.trace_list.itemDoubleClicked.connect(self.rename_trace)
        self.right.btn_color.clicked.connect(self.batch_color)
        self.right.btn_random.clicked.connect(self.random_color)
        self.right.btn_tr_all.clicked.connect(
            lambda: self.set_filtered_traces_visible(True))
        self.right.btn_tr_none.clicked.connect(
            lambda: self.set_filtered_traces_visible(False))
        # 删除操作：列表/表格上右键菜单或 Del 键
        self._sc_del_trace = attach_delete_menu(
            self.right.trace_list, self.delete_traces)
        self._sc_del_marker = attach_delete_menu(
            self.right.marker_table, self.delete_markers)
        self._sc_del_line = attach_delete_menu(
            self.right.line_list, self.delete_const_lines)
        self.right.btn_clear_marker.clicked.connect(
            lambda: self.current_canvas() and
            self.current_canvas().remove_markers(range(len(self.current_canvas().markers))))
        self.right.btn_add_line.clicked.connect(self.add_const_line)
        self.right.value_edit.returnPressed.connect(self.add_const_line)

    # ---------------- 侧栏 ----------------
    def _on_sidebar_toggled(self, collapsed):
        if collapsed:
            self._saved_split_sizes = self.splitter.sizes()
            l, c, _r = self._saved_split_sizes
            self.splitter.setSizes(
                [l, c + _r - CollapsibleSidebar.HANDLE_W,
                 CollapsibleSidebar.HANDLE_W])
        elif self._saved_split_sizes:
            self.splitter.setSizes(self._saved_split_sizes)

    # ---------------- 标签页 ----------------
    def new_tab(self, data=None, title=None, plot_type=None):
        tab = PlotTab()
        tab.color = (data or {}).get("color") or random.choice(TAB_PALETTE)
        tab.canvas.networks = self.networks
        tab.canvas.progress_host = self     # TDR 等耗时计算的进度条出口
        tab.combo.currentIndexChanged.connect(
            lambda _i, t=tab: self.on_plot_type_changed(t))
        tab.canvas.sig_coords.connect(self.coord_label.setText)
        tab.canvas.sig_content_changed.connect(self.refresh_right)
        tab.btn_texts.clicked.connect(lambda _c=False, t=tab: self.edit_texts(t))
        idx = self.tabs.addTab(tab, title or PLOT_TYPES[0][1])
        self._install_close_button(idx, tab)
        self.tabs.setCurrentIndex(idx)
        if title:
            tab.title_override = title
        if plot_type:
            tab.set_plot_type(plot_type)
        if data:
            tab.title_override = data.get("title_override") or None
            tab.set_plot_type(data.get("plot_type", "mag"))
            tab.canvas.from_dict(data)
            tab.chk_scatter.blockSignals(True)
            tab.chk_scatter.setChecked(tab.canvas.scatter)
            tab.chk_scatter.blockSignals(False)
            tab.chk_decimate.blockSignals(True)
            tab.chk_decimate.setChecked(tab.canvas.decimate)
            tab.chk_decimate.blockSignals(False)
        self._update_tab_title(tab)
        return tab

    def _install_close_button(self, idx, tab):
        """在每个标签页右侧安装可交互的关闭(×)图标按钮。"""
        btn = QToolButton(self.tabs.tabBar())
        btn.setIcon(get_icon("close"))
        btn.setIconSize(QSize(10, 10))
        btn.setAutoRaise(True)
        btn.setFixedSize(18, 18)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip("关闭标签页")
        # 覆盖全局 QToolButton 的内边距，否则小图标被挤出可视区
        btn.setStyleSheet(
            "QToolButton { padding: 0px; border: none; background: transparent; }"
            "QToolButton:hover { background: #e0e0e0; border-radius: 4px; }")
        # tabButton() 每次返回新包装对象，不能用 is 比较，故闭包持有 tab 引用
        btn.clicked.connect(
            lambda _c=False, t=tab: self.close_tab(self.tabs.indexOf(t)))
        self.tabs.tabBar().setTabButton(idx, QTabBar.RightSide, btn)

    def close_tab(self, idx):
        w = self.tabs.widget(idx)
        self.tabs.removeTab(idx)
        w.deleteLater()
        if self.tabs.count() == 0:
            self.new_tab()

    def current_tab(self):
        return self.tabs.currentWidget()

    def current_canvas(self):
        tab = self.current_tab()
        return tab.canvas if tab else None

    def on_current_tab_changed(self, _i):
        c = self.current_canvas()
        self.act_marker.blockSignals(True)
        self.act_legend.blockSignals(True)
        self.act_zoom.blockSignals(True)
        if c:
            self.act_marker.setChecked(c.marker_mode)
            self.act_legend.setChecked(c.legend_on)
            self.act_zoom.setChecked(c.zoom_mode)
        self.act_marker.blockSignals(False)
        self.act_legend.blockSignals(False)
        self.act_zoom.blockSignals(False)
        self.refresh_right()

    def _update_tab_title(self, tab):
        idx = self.tabs.indexOf(tab)
        if idx >= 0:
            self.tabs.setTabText(idx, tab.title_override or
                                 tab.combo.currentText())
            if tab.color:
                self.tabs.setTabIcon(idx, color_icon(tab.color))

    def rename_tab(self, idx, name):
        """自定义标签页名称；空字符串恢复默认（图表类型名）。"""
        tab = self.tabs.widget(idx)
        if tab is None:
            return
        tab.title_override = name.strip() or None
        self._update_tab_title(tab)

    def _rename_tab_dialog(self, idx):
        if idx < 0:
            return
        tab = self.tabs.widget(idx)
        cur = tab.title_override or tab.combo.currentText()
        name, ok = QInputDialog.getText(
            self, "标签页重命名", "名称（留空恢复默认）:",
            QLineEdit.Normal, cur)
        if ok:
            self.rename_tab(idx, name)

    def on_plot_type_changed(self, tab):
        tab.canvas.set_plot_type(tab.plot_type)
        if tab.plot_type == "smith" and self.act_zoom.isChecked():
            self._set_action_checked(self.act_zoom, False)
        self._update_tab_title(tab)

    # ---------------- 文件管理 ----------------
    def open_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "打开 SNP 文件", "",
                                                FILE_FILTER)
        if paths:
            self.add_file_paths(paths)

    def add_file_paths(self, paths):
        failed = []
        # 去重（已加载 / 本批重复）后再解析：多进程只跑真正要读的文件
        todo, sim_files, seen = [], [], set(self.networks)
        for p in paths:
            p = canon_path(p)
            if p in seen:
                continue
            seen.add(p)
            # CITIfile / MDIF 走单独加载路径（一个文件可含多个网络）
            (sim_files if is_sim_path(p) else todo).append(p)
        many = len(todo) + len(sim_files) > 1
        if many:
            self.progress_begin(len(todo) + len(sim_files),
                                "正在加载 SNP 文件…")
        # 批量加载用多进程并行解析（excel_io.parallel_map，数量少时自动
        # 退回顺序执行）；worker 只回传 numpy 数组，Network 在主进程重建
        results = _parallel_map(
            snp_to_arrays, todo,
            progress_cb=(lambda d, _t: self.progress_step(d)) if many else None)
        for p, (f, s, z0, name, err) in zip(todo, results):
            if err:
                failed.append(f"{os.path.basename(p)}: {err}")
                continue
            try:
                self.networks[p] = network_from_arrays(f, s, z0, name)
            except Exception as e:  # noqa: BLE001 - 给用户完整错误信息
                failed.append(f"{os.path.basename(p)}: {e}")
        # 仿真格式（CITIfile/MDIF）：skrf.io 解析很快，主进程顺序读；
        # 多网络文件每个网络一个文件项（key 带 #网络名 后缀）
        for i, p in enumerate(sim_files):
            try:
                nets = load_sim_networks(p)
                for j, n in enumerate(nets):
                    key = p if len(nets) == 1 else f"{p}#{n.name}"
                    self.networks[key] = n
            except Exception as e:  # noqa: BLE001 - 给用户完整错误信息
                failed.append(f"{os.path.basename(p)}: {e}")
            if many:
                self.progress_step(len(todo) + i + 1)
        if many:
            self.progress_end()
        if failed:
            msgbox.warning(self, "部分文件加载失败", "\n".join(failed))
        self.left.set_files(list(self.networks.keys()), self.aliases)
        self.refresh_param_grid()
        self.statusBar().showMessage(f"已加载 {len(self.networks)} 个文件")

    def remove_selected_files(self):
        paths = set(self.left.selected_paths())
        if not paths:
            return
        for p in paths:
            self.networks.pop(p, None)
            self.aliases.pop(p, None)
        # 每个标签页只过滤一次、只重绘一次（批量删除大量文件时不卡顿）
        for i in range(self.tabs.count()):
            cv = self.tabs.widget(i).canvas
            remap, new_traces = {}, []
            for j, t in enumerate(cv.traces):
                if t.file in paths:
                    continue
                remap[j] = len(new_traces)
                new_traces.append(t)
            if len(new_traces) == len(cv.traces):
                continue
            cv.traces = new_traces
            # 曲线删除后重排索引，同步修正标记引用的曲线序号
            cv.markers = [dict(m, trace=remap[m["trace"]])
                          for m in cv.markers if m["trace"] in remap]
            cv.redraw()
        # 只移除被删项，不做全量重建（文件多时全量重建会明显卡顿）
        self.left.remove_paths(paths)
        self.refresh_param_grid()

    # ---------------- 文件管理窗口 ----------------
    def open_file_manager(self):
        if not self.networks:
            self.statusBar().showMessage("请先添加 SNP 文件")
            return
        entries = [{"path": p,
                    "alias": self.aliases.get(p) or os.path.basename(p),
                    "nports": n.nports}
                   for p, n in self.networks.items()]
        dlg = FileManagerDialog(self, entries)
        dlg.sig_export.connect(self.export_files)
        if dlg.exec_() != FileManagerDialog.Accepted:
            return
        checked = set()
        for e in dlg.results():
            base = os.path.basename(e["path"])
            if e["alias"] and e["alias"] != base:
                self.aliases[e["path"]] = e["alias"]
            else:
                self.aliases.pop(e["path"], None)
            if e["checked"]:
                checked.add(e["path"])
        self.left.set_files(list(self.networks.keys()), self.aliases)
        # 窗口中的勾选同步为左侧文件列表的选中状态
        self.left.file_list.blockSignals(True)
        for i in range(self.left.file_list.count()):
            it = self.left.file_list.item(i)
            it.setSelected(it.data(Qt.UserRole) in checked)
        self.left.file_list.blockSignals(False)
        self.refresh_param_grid()

    # ---------------- 文件查找窗口 ----------------
    def open_file_finder(self):
        from .finder import FileFinderDialog   # 惰性导入，加快启动
        if self._finder_dlg is None:
            self._finder_dlg = FileFinderDialog(self)
            self._finder_dlg.sig_import.connect(self.add_file_paths)
        # 复用同一实例：关闭后再打开，之前的检索位置/条件/结果都还在
        self._finder_dlg.show()
        self._finder_dlg.raise_()
        self._finder_dlg.activateWindow()

    # ---------------- Wafer Bin Map 窗口 ----------------
    def open_wafer_map(self):
        from .wafermap import WaferMapWindow   # 惰性导入，加快启动
        if self._wafer_win is None:
            self._wafer_win = WaferMapWindow(self)
            self._wafer_win.sig_import.connect(self.import_wafer_files)
        # 复用同一实例：关闭后再打开，检索位置/Excel/角色列/数据都还在
        self._wafer_win.show()
        self._wafer_win.raise_()
        self._wafer_win.activateWindow()

    # ---------------- Umap 色阶图窗口 ----------------
    def open_umap(self):
        from .umap import UmapWindow   # 惰性导入，加快启动
        if self._umap_win is None:
            self._umap_win = UmapWindow(self)
            self._umap_win.sig_import.connect(self.import_wafer_files)
        # 复用同一实例：关闭后再打开，检索位置/Excel/角色列/数据都还在
        self._umap_win.show()
        self._umap_win.raise_()
        self._umap_win.activateWindow()

    # ---------------- 高级工具窗口 ----------------
    def _show_cached(self, attr, cls_path):
        """惰性创建并前台显示复用型工具窗口（关闭后重开内容不丢）。"""
        dlg = getattr(self, attr)
        if dlg is None:
            from . import advanced            # 惰性导入，加快启动
            cls = getattr(advanced, cls_path)
            dlg = cls(self)
            setattr(self, attr, dlg)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def open_calibration(self):
        self._show_cached("_cal_dlg", "CalibrationDialog")

    def open_vector_fit(self):
        self._show_cached("_vf_dlg", "VectorFitDialog")

    def open_theory_element(self):
        self._show_cached("_theory_dlg", "TheoryElementDialog")

    # ---------------- 校准比对窗口 ----------------
    def open_cal_compare(self):
        from .calcompare import CalCompareDialog   # 惰性导入，加快启动
        if self._calcmp_win is None:
            self._calcmp_win = CalCompareDialog(self)
        # 复用同一实例：关闭后再打开，文件夹/项目设置/结果都还在
        self._calcmp_win.show()
        self._calcmp_win.raise_()
        self._calcmp_win.activateWindow()

    def open_help(self):
        self.show_help("")

    def show_help(self, anchor=""):
        """打开使用说明并跳到指定章节（供各工具对话框的「使用说明」按钮）。"""
        self._show_cached("_help_dlg", "HelpDialog")
        self._help_dlg.goto(anchor)

    def add_memory_network(self, ntwk, name):
        """把内存中的 skrf.Network 注入为虚拟文件项（不落盘），返回其 key。

        校准/VF 拟合/理论元件的结果经此加入：可正常选参数绘图，
        但不随项目保存（打开项目时会按缺失文件跳过）。"""
        key = f"<内存>/{name}"
        base, k = key, 1
        while key in self.networks:          # 同名自动加序号，不覆盖
            k += 1
            key = f"{base} ({k})"
        self.networks[key] = ntwk
        self.left.set_files(list(self.networks.keys()), self.aliases)
        self.refresh_param_grid()
        return key

    def import_wafer_files(self, entries, param):
        """导入 Wafer Bin Map / Umap 选片匹配到的 SNP 文件并绘图。

        entries: [dict(path, bin_num, bin_desc, is_pass)]；
        Pass die 曲线固定绿色，图例名标注 Bin 号，Bin 描述进悬浮提示。
        Umap 来源的 entry 无 Bin 概念：bin_num 为 0/缺失时图例名不带
        Bin 后缀，bin_desc 直接作为悬浮提示。"""
        if not entries:
            return
        self.add_file_paths([e["path"] for e in entries])
        canvas = self.current_canvas()
        if canvas is None:
            self.new_tab()
            canvas = self.current_canvas()
        try:
            m, n = parse_param(param)
        except ValueError:
            self.statusBar().showMessage(f"S 参数无效: {param}")
            return
        added, updated, skipped = 0, 0, 0
        for e in entries:
            p = canon_path(e["path"])
            net = self.networks.get(p)
            if net is None:
                skipped += 1
                continue
            if m >= net.nports or n >= net.nports:
                skipped += 1
                continue
            base = os.path.splitext(os.path.basename(p))[0]
            bnum = e.get("bin_num") or 0
            bdesc = e.get("bin_desc", "")
            name = f"{base} Bin{bnum}" if bnum else base
            tip = f"Bin {bnum}: {bdesc}" if (bnum and bdesc) else bdesc
            color = "#107c10" if e.get("is_pass") else self.next_color()
            for t in canvas.traces:         # 已有曲线则更新标注
                if t.key() == (p, param):
                    t.color, t.name, t.tooltip = color, name, tip
                    updated += 1
                    break
            else:
                canvas.traces.append(
                    Trace(p, param, color, name=name, tooltip=tip))
                added += 1
        canvas.redraw()
        self.right.setCurrentIndex(0)
        msg = f"Bin Map 导入：新增 {added} 条曲线"
        if updated:
            msg += f"，更新 {updated} 条"
        if skipped:
            msg += f"，{skipped} 个文件跳过（端口不足或加载失败）"
        self.statusBar().showMessage(msg)

    def export_files(self, entries, dest, interactive=True):
        """把 (path, alias) 列表复制到 dest，使用修改后的名称，原文件不动。

        返回 (saved, skipped)；interactive=False 时不弹消息框（便于测试）。"""
        saved, skipped = [], []
        many = len(entries) > 1
        if many:
            self.progress_begin(len(entries), "正在导出文件…")
        for i, (path, alias) in enumerate(entries):
            name = alias or os.path.basename(path)
            ext = os.path.splitext(path)[1]
            if not os.path.splitext(name)[1]:
                name += ext
            target = os.path.join(dest, name)
            if os.path.abspath(target) == os.path.abspath(path):
                skipped.append(f"{name}: 与原文件同路径")
                continue
            if os.path.exists(target):     # 不重名覆盖，自动加序号
                base, ext2 = os.path.splitext(name)
                k = 1
                while os.path.exists(target):
                    target = os.path.join(dest, f"{base}_{k}{ext2}")
                    k += 1
            try:
                if is_virtual_path(path):
                    # 压缩包成员：直接读字节写出，不经过临时解压文件
                    from . import finder as finder_mod
                    container, member = split_virtual_path(path)
                    with open(target, "wb") as fp:
                        fp.write(finder_mod.read_member_bytes(
                            container, member))
                else:
                    shutil.copy2(path, target)
                saved.append(target)
            except OSError as e:
                skipped.append(f"{name}: {e}")
            if many:
                self.progress_step(i + 1)
        if many:
            self.progress_end()
        if interactive:
            msg = f"已导出 {len(saved)} 个文件到:\n{dest}"
            if skipped:
                msg += "\n\n以下项被跳过:\n" + "\n".join(skipped)
            msgbox.information(self, "导出完成", msg)
        self.statusBar().showMessage(f"已导出 {len(saved)} 个文件")
        return saved, skipped

    def refresh_param_grid(self):
        paths = self.left.selected_paths() or list(self.networks.keys())
        nports = max((self.networks[p].nports for p in paths
                      if p in self.networks), default=0)
        self.left.rebuild_params(nports)

    # ---------------- 绘制 ----------------
    def next_color(self):
        c = DEFAULT_COLORS[self._color_cycle % len(DEFAULT_COLORS)]
        self._color_cycle += 1
        return c

    def plot_selected(self):
        canvas = self.current_canvas()
        files = self.left.selected_paths()
        params = self.left.checked_params()
        if not files or not params:
            self.statusBar().showMessage("请先在左侧选择文件和 S 参数")
            return
        added = 0
        for f in files:
            nports = self.networks[f].nports
            for prm in params:
                m, n = parse_param(prm)
                if m >= nports or n >= nports:
                    continue
                if canvas.has_trace(f, prm):
                    continue
                canvas.traces.append(Trace(f, prm, self.next_color()))
                added += 1
        canvas.redraw()
        self.right.setCurrentIndex(0)
        self.statusBar().showMessage(f"已添加 {added} 条曲线")

    def plot_per_param(self):
        """按 S 参数分标签页绘制：每个选中的 S 参数一个新标签页。"""
        files = self.left.selected_paths()
        params = self.left.checked_params()
        if not files or not params:
            self.statusBar().showMessage("请先在左侧选择文件和 S 参数")
            return
        ptype = self.current_tab().plot_type if self.current_tab() else "mag"
        created = 0
        for prm in params:
            tab = self.new_tab(title=prm, plot_type=ptype)
            m, n = parse_param(prm)
            for f in files:
                if m >= self.networks[f].nports or n >= self.networks[f].nports:
                    continue
                tab.canvas.traces.append(Trace(f, prm, self.next_color()))
            tab.canvas.redraw()
            created += 1
        self.right.setCurrentIndex(0)
        self.statusBar().showMessage(f"已按 S 参数创建 {created} 个标签页")

    # ---------------- 右侧面板联动 ----------------
    def refresh_right(self):
        # 非当前标签页的画布重绘（批量删文件等操作时每个标签页都会触发）：
        # 只更新该页的曲线数标签，避免每次都对右侧面板做 O(曲线数) 全量重建
        sender = self.sender()
        if isinstance(sender, PlotCanvas) and sender is not self.current_canvas():
            for i in range(self.tabs.count()):
                tab = self.tabs.widget(i)
                if tab.canvas is sender:
                    tab.count_label.setText(f"{len(sender.traces)} 条曲线")
                    break
            return
        tab = self.current_tab()
        if tab:
            n = len(tab.canvas.traces)
            tab.count_label.setText(f"{n} 条曲线")
        self._refreshing = True
        self.right.refresh(self.current_canvas())
        self._refreshing = False

    def on_trace_item_changed(self, item):
        if self._refreshing:
            return
        canvas = self.current_canvas()
        idx = item.data(Qt.UserRole)
        if canvas and idx is not None and idx < len(canvas.traces):
            canvas.traces[idx].visible = item.checkState() == Qt.Checked
            canvas.redraw()

    def set_filtered_traces_visible(self, on):
        """曲线列表的全选/全不选：只作用于当前搜索过滤出的条目，
        一次性改完统一重绘（避免逐条 itemChanged 触发 N 次重绘）。"""
        canvas = self.current_canvas()
        if canvas is None:
            return
        changed = 0
        self.right.trace_list.blockSignals(True)   # 避免逐条 itemChanged 触发重绘
        for i in range(self.right.trace_list.count()):
            it = self.right.trace_list.item(i)
            if it.isHidden():           # 被搜索过滤掉的不动
                continue
            idx = it.data(Qt.UserRole)
            if idx is not None and idx < len(canvas.traces):
                canvas.traces[idx].visible = on
                # 直接同步勾选状态（右侧面板刷新有签名门控，不保证重建列表）
                it.setCheckState(Qt.Checked if on else Qt.Unchecked)
                changed += 1
        self.right.trace_list.blockSignals(False)
        if changed:
            canvas.redraw()             # sig_content_changed -> 列表勾选同步
        self.statusBar().showMessage(
            f"已{'显示' if on else '隐藏'} {changed} 条曲线")

    def _selected_trace_indices(self):
        return sorted(it.data(Qt.UserRole)
                      for it in self.right.trace_list.selectedItems())

    def batch_color(self):
        canvas = self.current_canvas()
        idxs = self._selected_trace_indices()
        if not canvas or not idxs:
            self.statusBar().showMessage("请先在曲线列表中选择一条或多条曲线")
            return
        color = QColorDialog.getColor(parent=self, title="选择曲线颜色")
        if color.isValid():
            for i in idxs:
                canvas.traces[i].color = color.name()
            canvas.redraw()
            self.statusBar().showMessage(f"已批量修改 {len(idxs)} 条曲线颜色")

    def random_color(self):
        canvas = self.current_canvas()
        idxs = self._selected_trace_indices()
        if not canvas or not idxs:
            return
        for i in idxs:
            canvas.traces[i].color = "#%06x" % random.randint(0, 0xFFFFFF)
        canvas.redraw()

    def delete_traces(self):
        canvas = self.current_canvas()
        idxs = set(self._selected_trace_indices())
        if not canvas or not idxs:
            return
        remap = {}
        new_traces = []
        for i, t in enumerate(canvas.traces):
            if i in idxs:
                continue
            remap[i] = len(new_traces)
            new_traces.append(t)
        canvas.traces = new_traces
        # 曲线删除后重排索引，同步修正标记引用的曲线序号
        canvas.markers = [dict(m, trace=remap[m["trace"]])
                          for m in canvas.markers if m["trace"] in remap]
        canvas.redraw()

    def delete_markers(self):
        canvas = self.current_canvas()
        if not canvas:
            return
        rows = {self.right.marker_table.item(i.row(), 0).data(Qt.UserRole)
                for i in self.right.marker_table.selectedItems()
                if i.column() == 0}
        canvas.remove_markers(rows)

    def add_const_line(self):
        canvas = self.current_canvas()
        if not canvas:
            return
        if canvas.plot_type not in CARTESIAN:
            self.statusBar().showMessage("史密斯圆图不支持常数线")
            return
        try:
            value = float(self.value_text().strip())
        except ValueError:
            msgbox.warning(self, "数值无效",
                                "请输入数值（当前坐标轴单位下的值）")
            return
        canvas.add_const_line(self.right.axis_combo.currentData(), value)
        self.right.value_edit.clear()
        self.right.setCurrentIndex(2)

    def value_text(self):
        return self.right.value_edit.text()

    def delete_const_lines(self):
        canvas = self.current_canvas()
        if not canvas:
            return
        idxs = {it.data(Qt.UserRole)
                for it in self.right.line_list.selectedItems()}
        canvas.remove_const_lines(idxs)

    # ---------------- 工具栏开关 ----------------
    @staticmethod
    def _set_action_checked(action, on):
        action.blockSignals(True)
        action.setChecked(on)
        action.blockSignals(False)

    def on_marker_mode(self, on):
        c = self.current_canvas()
        if on:
            # 标记与框选放大互斥（都用鼠标左键）
            self._set_action_checked(self.act_zoom, False)
            if c:
                c.set_zoom_mode(False)
        if c:
            c.set_marker_mode(on)
            self.statusBar().showMessage(
                "标记模式：在曲线上点击添加 x,y 标记" if on else "标记模式已关闭")

    def on_zoom_mode(self, on):
        c = self.current_canvas()
        if on:
            if c and c.plot_type == "smith":
                self._set_action_checked(self.act_zoom, False)
                self.statusBar().showMessage("史密斯圆图不支持框选放大")
                return
            # 与标记模式互斥
            self._set_action_checked(self.act_marker, False)
            if c:
                c.set_marker_mode(False)
        if c:
            c.set_zoom_mode(on)
            self.statusBar().showMessage(
                "框选放大：左键拖出矩形区域" if on else "框选放大已关闭")

    def on_legend(self, on):
        c = self.current_canvas()
        if c:
            c.legend_on = on
            c.redraw()

    def save_image(self):
        c = self.current_canvas()
        if not c:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "保存图像", "",
            "PNG 图像 (*.png);;SVG 矢量图 (*.svg);;PDF 文档 (*.pdf);;"
            "JPEG 图像 (*.jpg)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".png"
        try:
            c.save_figure(path)
        except Exception as e:  # noqa: BLE001
            msgbox.critical(self, "保存图像失败", str(e))
            return
        self.statusBar().showMessage(f"图像已保存: {path}")

    # ---------------- 文本 / 图例编辑 ----------------
    def rename_trace(self, item):
        """双击曲线列表项 -> 编辑该曲线的图例名称。"""
        canvas = self.current_canvas()
        idx = item.data(Qt.UserRole)
        if not canvas or idx is None or idx >= len(canvas.traces):
            return
        tr = canvas.traces[idx]
        text, ok = QInputDialog.getText(
            self, "编辑图例名称", "图例名称（留空恢复默认）:",
            text=tr.name or tr.label)
        if ok:
            tr.name = text.strip()
            canvas.redraw()

    def edit_texts(self, tab):
        """图表设置对话框：标题 / 轴名 / 频率单位 / 网格间隔。"""
        c = tab.canvas
        dlg = QDialog(self)
        dlg.setWindowTitle("图表设置")
        form = QFormLayout(dlg)
        e_title = QLineEdit(c.custom_title)
        e_xlabel = QLineEdit(c.custom_xlabel)
        e_ylabel = QLineEdit(c.custom_ylabel)
        for e, ph in ((e_title, "留空使用默认标题"),
                      (e_xlabel, "留空使用默认 X 轴名"),
                      (e_ylabel, "留空使用默认 Y 轴名")):
            e.setPlaceholderText(ph)
            e.setMinimumWidth(280)
        form.addRow("标题", e_title)
        form.addRow("X 轴名称", e_xlabel)
        form.addRow("Y 轴名称", e_ylabel)

        unit_combo = QComboBox()
        unit_combo.addItems(["GHz", "MHz"])
        unit_combo.setCurrentText(c.freq_unit)
        form.addRow("频率单位", unit_combo)

        e_gridx = QLineEdit("" if c.grid_step_x is None else f"{c.grid_step_x:g}")
        e_gridy = QLineEdit("" if c.grid_step_y is None else f"{c.grid_step_y:g}")
        e_gridx.setPlaceholderText("自动")
        e_gridy.setPlaceholderText("自动")
        form.addRow("X 网格间隔", e_gridx)
        form.addRow("Y 网格间隔", e_gridy)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)

        def _parse_step(edit, name):
            text = edit.text().strip()
            if not text:
                return None
            try:
                v = float(text)
            except ValueError:
                raise ValueError(f"{name} 必须是数值") from None
            if v <= 0:
                raise ValueError(f"{name} 必须大于 0")
            return v

        def _accept():
            try:
                gx = _parse_step(e_gridx, "X 网格间隔")
                gy = _parse_step(e_gridy, "Y 网格间隔")
            except ValueError as e:
                msgbox.warning(dlg, "数值无效", str(e))
                return
            c.set_texts(e_title.text().strip(), e_xlabel.text().strip(),
                        e_ylabel.text().strip())
            c.set_freq_unit(unit_combo.currentText())
            c.set_grid_steps(gx, gy)
            dlg.accept()

        btns.accepted.connect(_accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        dlg.exec_()

    # ---------------- 项目保存 / 载入 ----------------
    def save_project(self, path=None):
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, "保存项目", "",
                                                  PROJECT_FILTER)
        if not path:
            return
        if not path.endswith(".snpproj"):
            path += ".snpproj"
        data = {
            "app": "snp-viewer",
            "version": 1,
            "files": list(self.networks.keys()),
            "aliases": self.aliases,
            "current_tab": self.tabs.currentIndex(),
            "tabs": [dict(self.tabs.widget(i).canvas.to_dict(),
                          title_override=self.tabs.widget(i).title_override or "",
                          color=self.tabs.widget(i).color or "")
                     for i in range(self.tabs.count())],
        }
        try:
            with open(path, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=2)
        except OSError as e:
            msgbox.critical(self, "保存失败", str(e))
            return
        self.statusBar().showMessage(f"项目已保存: {path}")

    def open_project(self, path=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "打开项目", "",
                                                  PROJECT_FILTER)
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, json.JSONDecodeError) as e:
            msgbox.critical(self, "打开项目失败", str(e))
            return

        self.networks.clear()
        self.aliases = {p: a for p, a in data.get("aliases", {}).items()
                        if isinstance(a, str)}
        self._color_cycle = 0
        while self.tabs.count():
            w = self.tabs.widget(0)
            self.tabs.removeTab(0)
            w.deleteLater()
        self.left.set_files([])

        missing = [p for p in data.get("files", []) if not path_exists(p)]
        self.add_file_paths([p for p in data.get("files", [])
                             if path_exists(p)])
        if missing:
            msgbox.warning(self, "以下文件不存在，已跳过",
                                "\n".join(missing))

        tabs = data.get("tabs") or [{}]
        for td in tabs:
            self.new_tab(td)
        self.tabs.setCurrentIndex(
            min(data.get("current_tab", 0), self.tabs.count() - 1))
        self.statusBar().showMessage(f"项目已载入: {path}")
