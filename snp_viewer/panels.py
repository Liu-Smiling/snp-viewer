"""左右侧面板：文件/S参数选择（左），曲线/标记/常数线管理（右）。"""
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (QComboBox, QCheckBox, QGridLayout, QHBoxLayout,
                             QHeaderView, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMenu, QPushButton, QShortcut,
                             QSizePolicy, QTableWidget, QTableWidgetItem,
                             QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .icons import get_icon, color_icon
from .models import make_param_names


def _title(text):
    lb = QLabel(text)
    lb.setObjectName("sectionTitle")
    return lb


def attach_delete_menu(widget, on_delete):
    """给列表/表格的选中区域加右键“删除选中”菜单和 Del 快捷键。

    返回创建的 QShortcut（保持引用，便于测试与防 GC）。"""
    widget.setContextMenuPolicy(Qt.CustomContextMenu)

    def _menu(pos):
        if not widget.selectedItems():
            return
        m = QMenu(widget)
        m.addAction(get_icon("trash"), "删除选中", on_delete)
        m.exec_(widget.viewport().mapToGlobal(pos))

    widget.customContextMenuRequested.connect(_menu)
    sc = QShortcut(QKeySequence.Delete, widget)
    sc.setContext(Qt.WidgetWithChildrenShortcut)
    sc.activated.connect(on_delete)
    return sc


def dropped_local_paths(mime):
    """取拖入的本地文件/文件夹路径；toLocalFile() 正确处理中文等非 ASCII 路径。"""
    return [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]


class DropListWidget(QListWidget):
    """支持拖入本地文件/文件夹的列表。

    accept_cb(path) 判断路径是否可收；add_cb([path...]) 负责添加。
    无可收路径时 ignore，事件继续向父窗口传播（父窗口可收其它类型）。"""

    def __init__(self, accept_cb, add_cb, parent=None):
        super().__init__(parent)
        self._accept_cb = accept_cb
        self._add_cb = add_cb
        self.setAcceptDrops(True)

    def _ok_paths(self, mime):
        return [p for p in dropped_local_paths(mime) if self._accept_cb(p)]

    def dragEnterEvent(self, event):
        if self._ok_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._ok_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = self._ok_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self._add_cb(paths)
        else:
            event.ignore()


class CollapsibleSidebar(QWidget):
    """可折叠侧边栏：点击左缘竖条按钮收起/展开，默认展开。"""

    toggled = pyqtSignal(bool)   # True = 已收起

    HANDLE_W = 16

    def __init__(self, content, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.btn = QToolButton()
        self.btn.setFixedWidth(self.HANDLE_W)
        self.btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setStyleSheet(
            "QToolButton { background: #f0f0f0; border: none;"
            " border-left: 1px solid #e5e5e5; border-radius: 0px;"
            " padding: 0px; color: #666; }"
            "QToolButton:hover { background: #e4e4e4; color: #0067c0; }")
        self.btn.clicked.connect(self.toggle)
        lay.addWidget(self.btn)
        lay.addWidget(content, 1)
        self.content = content
        self._collapsed = False
        self.set_collapsed(False)

    def collapsed(self):
        return self._collapsed

    def toggle(self):
        self.set_collapsed(not self._collapsed)
        self.toggled.emit(self._collapsed)

    def set_collapsed(self, collapsed):
        self._collapsed = collapsed
        self.content.setVisible(not collapsed)
        self.btn.setText("»" if not collapsed else "«")
        self.btn.setToolTip("收起侧栏" if not collapsed else "展开侧栏")
        self.setMaximumWidth(16777215 if not collapsed else self.HANDLE_W)


def _bump_row_height(table, row):
    """点击某行时加高该行，避免内容显示不全。"""
    for r in range(table.rowCount()):
        table.setRowHeight(r, 26)
    if 0 <= row < table.rowCount():
        table.setRowHeight(row, 44)


def _setup_table(table, widths):
    """表格：列宽可拖动调整，点击行时行高增加。"""
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.Interactive)
    header.setStretchLastSection(True)
    for i, w in enumerate(widths):
        table.setColumnWidth(i, w)
    table.verticalHeader().setDefaultSectionSize(26)
    table.itemClicked.connect(lambda item, t=table: _bump_row_height(t, item.row()))


class LeftPanel(QWidget):
    """SNP 文件列表 + S 参数批量选择。"""

    sig_remove_files = pyqtSignal()
    sig_plot = pyqtSignal()
    sig_plot_split = pyqtSignal()
    sig_selection_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        lay.addWidget(_title("SNP 文件"))
        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.file_list.itemSelectionChanged.connect(self.sig_selection_changed)
        lay.addWidget(self.file_list, 3)
        # 删除选中：右键菜单 / Del 键（按钮已移除，入口集中在顶部“文件”菜单）
        self._sc_del = attach_delete_menu(
            self.file_list, lambda: self.sig_remove_files.emit())
        hint = QLabel("右键或按 Del 删除选中文件；打开/管理/查找/Bin Map "
                      "在顶部「文件」菜单。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        lay.addWidget(_title("S 参数（批量选择）"))
        # 端口数 <= 4：内嵌复选框网格
        self._param_host = QWidget()
        self._param_grid = QGridLayout(self._param_host)
        self._param_grid.setContentsMargins(2, 2, 2, 2)
        self._param_grid.setSpacing(4)
        lay.addWidget(self._param_host, 4)
        # 端口数 > 4：改为弹窗选择，避免挤压绘图区域
        self._param_popup = QWidget()
        pop_lay = QVBoxLayout(self._param_popup)
        pop_lay.setContentsMargins(2, 2, 2, 2)
        self.btn_params = QPushButton("选择 S 参数…")
        self.btn_params.clicked.connect(self._open_param_dialog)
        self.param_summary = QLabel("")
        self.param_summary.setObjectName("hint")
        pop_lay.addWidget(self.btn_params)
        pop_lay.addWidget(self.param_summary)
        pop_lay.addStretch(1)
        self._param_popup.hide()
        lay.addWidget(self._param_popup, 4)

        row2 = QHBoxLayout()
        self.btn_all = QPushButton("全选")
        self.btn_none = QPushButton("清空")
        self.btn_all.clicked.connect(lambda: self._set_all(True))
        self.btn_none.clicked.connect(lambda: self._set_all(False))
        row2.addWidget(self.btn_all)
        row2.addWidget(self.btn_none)
        row2.addStretch(1)
        lay.addLayout(row2)

        self.btn_plot = QPushButton(get_icon("chart"), " 绘制到当前标签页")
        self.btn_plot.clicked.connect(self.sig_plot)
        lay.addWidget(self.btn_plot)

        self.btn_plot_split = QPushButton(get_icon("new_tab"),
                                          " 按 S 参数分标签页绘制")
        self.btn_plot_split.setToolTip("为每个选中的 S 参数各建一个标签页，"
                                       "页内画出所有选中文件的该参数曲线")
        self.btn_plot_split.clicked.connect(self.sig_plot_split)
        lay.addWidget(self.btn_plot_split)

        hint = QLabel("提示：可多选文件 × 多选 S 参数，\n一次性把多条曲线画进当前图。")
        hint.setObjectName("hint")
        lay.addWidget(hint)

        self._checks = {}
        self._built_once = False

    # ---------- 文件 ----------
    def set_files(self, paths, aliases=None):
        """aliases: dict[path, 显示名称]，None 用文件名。"""
        aliases = aliases or {}
        selected = set(self.selected_paths())
        self.file_list.blockSignals(True)
        self.file_list.setUpdatesEnabled(False)     # 大量项时避免逐项重绘
        self.file_list.clear()
        for p in paths:
            import os
            it = QListWidgetItem(aliases.get(p) or os.path.basename(p))
            it.setData(Qt.UserRole, p)
            it.setToolTip(p)
            self.file_list.addItem(it)
            if p in selected:
                it.setSelected(True)
        self.file_list.setUpdatesEnabled(True)
        self.file_list.blockSignals(False)

    def remove_paths(self, paths):
        """从列表中移除给定路径的项（批量删除不做全量重建，文件多时不卡顿）。"""
        lw = self.file_list
        lw.blockSignals(True)
        lw.setUpdatesEnabled(False)
        try:
            n, k = lw.count(), len(paths)
            if k >= n:
                lw.clear()                      # 全选删除快路径
            elif k * 2 > n:
                # 删掉大半：重建剩余项比逐个 takeItem（每次 O(n) 搬移）更快
                keep = [(lw.item(i).text(), lw.item(i).data(Qt.UserRole),
                         lw.item(i).toolTip())
                        for i in range(n)
                        if lw.item(i).data(Qt.UserRole) not in paths]
                lw.clear()
                for text, p, tip in keep:
                    it = QListWidgetItem(text)
                    it.setData(Qt.UserRole, p)
                    it.setToolTip(tip)
                    lw.addItem(it)
            else:
                for i in range(n - 1, -1, -1):
                    if lw.item(i).data(Qt.UserRole) in paths:
                        lw.takeItem(i)
        finally:
            lw.setUpdatesEnabled(True)
            lw.blockSignals(False)
        self.sig_selection_changed.emit()

    def selected_paths(self):
        return [it.data(Qt.UserRole) for it in self.file_list.selectedItems()]

    # ---------- S 参数 ----------
    PARAM_POPUP_THRESHOLD = 4     # 端口数超过此值改为弹窗选择

    def rebuild_params(self, nports):
        # 端口数不变时保留现有勾选，避免不必要的重建/闪烁
        if nports == getattr(self, "_nports", None):
            return
        self._nports = nports
        old = set(self.checked_params())
        while self._param_grid.count():
            item = self._param_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)   # 立即从界面移除，避免重影
                w.deleteLater()
        self._checks = {}
        if nports < 1:
            self._built_once = False
            self._param_host.hide()
            self._param_popup.hide()
            return
        for i, name in enumerate(make_param_names(nports)):
            cb = QCheckBox(name)
            # 无默认勾选：仅恢复用户之前已选中的项
            if name in old:
                cb.setChecked(True)
            self._checks[name] = cb
            self._param_grid.addWidget(cb, i // nports, i % nports)
        self._built_once = True
        # 端口多时用弹窗快选，避免大面积复选框挤压绘图区域
        if nports > self.PARAM_POPUP_THRESHOLD:
            self._param_host.hide()
            self._param_popup.show()
        else:
            self._param_popup.hide()
            self._param_host.show()
        self._update_param_summary()

    def _update_param_summary(self):
        total = len(self._checks)
        n = len(self.checked_params())
        self.param_summary.setText(f"已选 {n}/{total} 个参数" if total else "")

    def _open_param_dialog(self):
        from .dialogs import ParamSelectDialog
        states = [(n, cb.isChecked()) for n, cb in self._checks.items()]
        dlg = ParamSelectDialog(self, states, self._nports or 1)
        if dlg.exec_() == ParamSelectDialog.Accepted:
            for name, on in dlg.states().items():
                if name in self._checks:
                    self._checks[name].setChecked(on)
            self._update_param_summary()

    def checked_params(self):
        return [n for n, cb in self._checks.items() if cb.isChecked()]

    def _set_all(self, on):
        for cb in self._checks.values():
            cb.setChecked(on)
        self._update_param_summary()


class RightPanel(QTabWidget):
    """曲线管理 / 标记列表 / 常数线与交点表。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDocumentMode(True)
        self._trace_sig = None    # 曲线列表结构签名（无变化时跳过全量重建）
        self._full_sig = None     # 标记/常数线/交点表的完整签名

        # ---- 曲线 ----
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(_title("当前标签页的曲线（可多选批量改色）"))
        row = QHBoxLayout()
        self.ed_trace_search = QLineEdit()
        self.ed_trace_search.setPlaceholderText("搜索曲线（图例名 / 文件路径）…")
        self.ed_trace_search.setClearButtonEnabled(True)
        self.ed_trace_search.textChanged.connect(self._apply_trace_filter)
        row.addWidget(self.ed_trace_search, 1)
        self.btn_tr_all = QPushButton("全选")
        self.btn_tr_none = QPushButton("全不选")
        self.btn_tr_all.setToolTip("显示当前搜索过滤出的所有曲线")
        self.btn_tr_none.setToolTip("隐藏当前搜索过滤出的所有曲线")
        row.addWidget(self.btn_tr_all)
        row.addWidget(self.btn_tr_none)
        lay.addLayout(row)
        self.trace_list = QListWidget()
        self.trace_list.setSelectionMode(QListWidget.ExtendedSelection)
        lay.addWidget(self.trace_list, 1)
        row = QHBoxLayout()
        self.btn_color = QPushButton(get_icon("palette"), " 颜色")
        self.btn_random = QPushButton(get_icon("random"), " 随机色")
        row.addWidget(self.btn_color)
        row.addWidget(self.btn_random)
        lay.addLayout(row)
        hint = QLabel("勾选框控制显示/隐藏；选中多条后可批量改色；\n"
                      "双击曲线可编辑图例名称；右键或 Del 删除选中。")
        hint.setObjectName("hint")
        lay.addWidget(hint)
        self.addTab(tab, "曲线")

        # ---- 标记 ----
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(_title("标记 (Marker)"))
        self.marker_table = QTableWidget(0, 3)
        self.marker_table.setHorizontalHeaderLabels(["曲线", "X", "Y"])
        _setup_table(self.marker_table, (120, 90, 100))
        self.marker_table.verticalHeader().setVisible(False)
        self.marker_table.setSelectionBehavior(QTableWidget.SelectRows)
        lay.addWidget(self.marker_table, 1)
        row = QHBoxLayout()
        self.btn_clear_marker = QPushButton("清空")
        row.addWidget(self.btn_clear_marker)
        row.addStretch(1)
        lay.addLayout(row)
        hint = QLabel("开启工具栏「标记」模式后，在曲线上点击即可添加；"
                      "右键或 Del 删除选中。")
        hint.setObjectName("hint")
        lay.addWidget(hint)
        self.addTab(tab, "标记")

        # ---- 常数线 ----
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(_title("常数线"))
        row = QHBoxLayout()
        self.axis_combo = QComboBox()
        self.axis_combo.addItem("Y 水平线", "y")
        self.axis_combo.addItem("X 垂直线", "x")
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("当前坐标单位下的数值")
        self.btn_add_line = QPushButton(get_icon("plus"), " 添加")
        row.addWidget(self.axis_combo)
        row.addWidget(self.value_edit, 1)
        row.addWidget(self.btn_add_line)
        lay.addLayout(row)
        self.line_list = QListWidget()
        self.line_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.line_list.setMaximumHeight(110)
        lay.addWidget(self.line_list)
        hint_del = QLabel("右键或 Del 删除选中常数线。")
        hint_del.setObjectName("hint")
        lay.addWidget(hint_del)
        lay.addWidget(_title("交点（线性拟合插值）"))
        self.inter_table = QTableWidget(0, 4)
        self.inter_table.setHorizontalHeaderLabels(["常数线", "曲线", "X", "Y"])
        _setup_table(self.inter_table, (100, 100, 90, 100))
        self.inter_table.verticalHeader().setVisible(False)
        self.inter_table.setSelectionBehavior(QTableWidget.SelectRows)
        lay.addWidget(self.inter_table, 1)
        self.addTab(tab, "常数线")

    # ---------- 刷新（由主窗口调用） ----------
    def _apply_trace_filter(self):
        """按搜索框内容过滤曲线列表（匹配图例名 / 完整文件路径）。"""
        q = self.ed_trace_search.text().strip().casefold()
        for i in range(self.trace_list.count()):
            it = self.trace_list.item(i)
            text = it.data(Qt.UserRole + 1) or ""
            it.setHidden(bool(q) and q not in text)

    def refresh(self, canvas):
        if canvas is None:
            self._trace_sig = None
            self._full_sig = None
            self.trace_list.blockSignals(True)
            self.trace_list.clear()
            self.trace_list.blockSignals(False)
            self.marker_table.setRowCount(0)
            self.line_list.clear()
            self.inter_table.setRowCount(0)
            return

        # 签名门控：曲线成百上千时，每次重绘都全量重建列表非常昂贵。
        # 结构签名不含显隐（勾选状态由调用方直接同步），只在曲线增删、
        # 改名、变色时重建；完整签名进一步覆盖标记/常数线/交点表。
        traces = canvas.traces
        trace_sig = (len(traces),
                     tuple((id(t), t.color, t.name) for t in traces))
        if trace_sig != self._trace_sig:
            self._trace_sig = trace_sig
            self.trace_list.blockSignals(True)
            self.trace_list.clear()
            for i, tr in enumerate(traces):
                it = QListWidgetItem(color_icon(tr.color), tr.label)
                it.setData(Qt.UserRole, i)
                # 供搜索过滤的小写文本（图例名 + 完整路径）
                it.setData(Qt.UserRole + 1,
                           f"{tr.label} {tr.file}".casefold())
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if tr.visible else Qt.Unchecked)
                self.trace_list.addItem(it)
            self.trace_list.blockSignals(False)
            self._apply_trace_filter()      # 重建后保持搜索过滤状态

        full_sig = (trace_sig,
                    tuple(t.visible for t in traces),
                    len(canvas.markers), len(canvas.const_lines),
                    canvas.plot_type, canvas.freq_unit, canvas.decimate)
        if full_sig == self._full_sig:
            return
        self._full_sig = full_sig

        self.marker_table.setRowCount(0)
        self.line_list.clear()
        self.inter_table.setRowCount(0)

        for i, mk in enumerate(canvas.markers):
            r = self.marker_table.rowCount()
            self.marker_table.insertRow(r)
            name = (canvas.traces[mk["trace"]].label
                    if mk["trace"] < len(canvas.traces) else "?")
            c0 = QTableWidgetItem(name)
            c0.setData(Qt.UserRole, i)
            self.marker_table.setItem(r, 0, c0)
            self.marker_table.setItem(r, 1, QTableWidgetItem(canvas.format_x(mk["x"])))
            self.marker_table.setItem(r, 2, QTableWidgetItem(canvas.format_y(mk["y"])))

        for i, ln in enumerate(canvas.const_lines):
            it = QListWidgetItem(canvas.const_line_name(ln))
            it.setData(Qt.UserRole, i)
            self.line_list.addItem(it)

        for row in canvas.intersections():
            r = self.inter_table.rowCount()
            self.inter_table.insertRow(r)
            self.inter_table.setItem(r, 0, QTableWidgetItem(row["line"]))
            self.inter_table.setItem(r, 1, QTableWidgetItem(row["trace"]))
            self.inter_table.setItem(r, 2, QTableWidgetItem(canvas.format_x(row["x"])))
            self.inter_table.setItem(r, 3, QTableWidgetItem(canvas.format_y(row["y"])))
