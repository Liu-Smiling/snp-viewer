"""弹出窗口：S 参数快选（多端口时）、SNP 文件管理。"""
import os

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                             QFileDialog, QGridLayout, QHBoxLayout,
                             QHeaderView, QLabel, QPushButton,
                             QScrollArea, QTableWidget, QTableWidgetItem,
                             QVBoxLayout, QWidget)

from . import msgbox


class ParamSelectDialog(QDialog):
    """多端口器件的 S 参数快选窗口。"""

    def __init__(self, parent, names_states, nports):
        """
        names_states: list[(name, checked)]，按行优先（输出端口）排列
        nports: 端口数，用于网格布局
        """
        super().__init__(parent)
        self.setWindowTitle("选择 S 参数")
        self.resize(520, 480)
        lay = QVBoxLayout(self)

        lay.addWidget(QLabel(f"共 {nports} 端口 / {len(names_states)} 个参数，"
                             "勾选要绘制的项："))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        grid = QGridLayout(host)
        grid.setSpacing(6)
        self._checks = {}
        for i, (name, checked) in enumerate(names_states):
            cb = QCheckBox(name)
            cb.setChecked(checked)
            self._checks[name] = cb
            grid.addWidget(cb, i // nports, i % nports)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)

        row = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_none = QPushButton("清空")
        btn_all.clicked.connect(lambda: self._set_all(True))
        btn_none.clicked.connect(lambda: self._set_all(False))
        row.addWidget(btn_all)
        row.addWidget(btn_none)
        row.addStretch(1)
        self.summary = QLabel("")
        row.addWidget(self.summary)
        lay.addLayout(row)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        for cb in self._checks.values():
            cb.toggled.connect(self._update_summary)
        self._update_summary()

    def _set_all(self, on):
        for cb in self._checks.values():
            cb.setChecked(on)

    def _update_summary(self):
        n = sum(1 for cb in self._checks.values() if cb.isChecked())
        self.summary.setText(f"已选 {n}/{len(self._checks)}")

    def states(self):
        """-> dict[name, checked]"""
        return {n: cb.isChecked() for n, cb in self._checks.items()}


class FileManagerDialog(QDialog):
    """SNP 文件管理窗口：查看详情、勾选、重命名、另存导出。"""

    sig_export = pyqtSignal(list, str)   # [(path, alias)], 目标目录

    COL_CHECK, COL_NAME, COL_PORTS, COL_PATH = 0, 1, 2, 3

    def __init__(self, parent, entries):
        """entries: list[dict(path=..., alias=..., nports=...)]"""
        super().__init__(parent)
        self.setWindowTitle("SNP 文件管理")
        self.resize(760, 420)
        lay = QVBoxLayout(self)

        lay.addWidget(QLabel("勾选用于绘制/导出的文件；双击“名称”列可直接改名"
                             "（仅影响导出文件名和界面显示，不改原文件）。"))

        self.table = QTableWidget(len(entries), 4)
        self.table.setHorizontalHeaderLabels(["选中", "名称", "端口", "路径"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)   # 列宽自由调整
        header.setStretchLastSection(True)
        self.table.setColumnWidth(self.COL_CHECK, 50)
        self.table.setColumnWidth(self.COL_NAME, 180)
        self.table.setColumnWidth(self.COL_PORTS, 50)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        # 点击/编辑某行时加高该行，保证改名输入框显示完整
        self.table.itemClicked.connect(
            lambda item: self._bump_row_height(item.row()))
        self.table.setSelectionBehavior(QTableWidget.SelectRows)

        self._updating = True
        for r, e in enumerate(entries):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            chk.setCheckState(Qt.Checked)
            chk.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(r, self.COL_CHECK, chk)

            name = QTableWidgetItem(e["alias"])
            name.setData(Qt.UserRole, e["path"])
            self.table.setItem(r, self.COL_NAME, name)

            ports = QTableWidgetItem(str(e["nports"]))
            ports.setFlags(ports.flags() & ~Qt.ItemIsEditable)
            ports.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(r, self.COL_PORTS, ports)

            path = QTableWidgetItem(e["path"])
            path.setFlags(path.flags() & ~Qt.ItemIsEditable)
            path.setToolTip(e["path"])
            self.table.setItem(r, self.COL_PATH, path)
        self._updating = False
        lay.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.chk_all = QCheckBox("全选")
        self.chk_all.setChecked(True)
        self.chk_all.toggled.connect(self._set_all)
        row.addWidget(self.chk_all)
        self.btn_export = QPushButton("导出选中文件到目录…")
        self.btn_export.clicked.connect(self._export)
        row.addWidget(self.btn_export)
        row.addStretch(1)
        lay.addLayout(row)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _bump_row_height(self, row):
        for r in range(self.table.rowCount()):
            self.table.setRowHeight(r, 30)
        if 0 <= row < self.table.rowCount():
            self.table.setRowHeight(row, 46)

    def _set_all(self, on):
        state = Qt.Checked if on else Qt.Unchecked
        self._updating = True
        for r in range(self.table.rowCount()):
            self.table.item(r, self.COL_CHECK).setCheckState(state)
        self._updating = False

    def results(self):
        """-> list[dict(path, alias, checked)]，alias 为（可能被改过的）名称。"""
        out = []
        for r in range(self.table.rowCount()):
            name_item = self.table.item(r, self.COL_NAME)
            out.append({
                "path": name_item.data(Qt.UserRole),
                "alias": name_item.text().strip(),
                "checked": (self.table.item(r, self.COL_CHECK).checkState()
                            == Qt.Checked),
            })
        return out

    def checked_entries(self):
        return [e for e in self.results() if e["checked"]]

    def _export(self):
        entries = self.checked_entries()
        if not entries:
            msgbox.information(self, "提示", "请先勾选要导出的文件")
            return
        dest = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if dest:
            self.sig_export.emit(
                [(e["path"], e["alias"]) for e in entries], dest)
