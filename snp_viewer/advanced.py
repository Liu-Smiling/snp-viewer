"""高级工具：校准（SOL/SOLT）、等效电路提取（Vector Fitting）、
理论元件对比曲线，以及全软件的使用说明对话框。

三个工具对话框都不写盘：结果网络经主窗口 add_memory_network 注入为
虚拟文件项（key 以 "<内存>/" 开头），与普通文件一样参与选参数绘图。
"""
import os

import numpy as np
import skrf as rf
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog,
                             QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QPushButton, QRadioButton, QSpinBox,
                             QTextBrowser, QVBoxLayout)
from skrf.calibration import OnePort, SOLT
from skrf.vectorFitting import VectorFitting

from . import msgbox
from .models import Trace, eng, make_param_names, parse_param, parse_value


def _net_items(main):
    """已加载网络的 (显示名, key) 列表（供各对话框下拉框使用）。"""
    return [(main.aliases.get(p) or n.name or os.path.basename(p), p)
            for p, n in main.networks.items()]


def _fill_combo(combo, items):
    """刷新下拉框内容并尽量保留原选中项（按 data 匹配）。"""
    cur = combo.currentData()
    combo.blockSignals(True)
    combo.clear()
    for label, key in items:
        combo.addItem(label, key)
    idx = combo.findData(cur)
    if idx >= 0:
        combo.setCurrentIndex(idx)
    combo.blockSignals(False)


def _add_dashed_trace(main, key, param, name):
    """把结果网络的一条曲线以虚线叠加到当前画布。"""
    canvas = main.current_canvas()
    if canvas is None:
        main.new_tab()
        canvas = main.current_canvas()
    canvas.traces.append(
        Trace(key, param, main.next_color(), name=name, style="--"))
    canvas.redraw()
    main.right.setCurrentIndex(0)


class CalibrationDialog(QDialog):
    """校准对话框：SOL（单端口）/ SOLT（双端口）。

    标准件从已加载网络中选择；理想件用 skrf media 在实测频点上自动生成
    （z0 取实测网络的端口阻抗）。校准对象缓存在对话框上，可多次应用；
    应用结果作为内存网络加入文件列表（名称带 “[校准]” 后缀）。"""

    # (算法键, 显示名, 端口数, 标准件角色)
    ALGOS = (
        ("sol", "单端口 SOL（OnePort）", 1,
         ("开路 (Open)", "短路 (Short)", "负载 (Load)")),
        ("solt", "双端口 SOLT", 2,
         ("开路 (Open)", "短路 (Short)", "负载 (Load)", "直通 (Thru)")),
    )

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.cal = None                     # 已计算的校准对象（可多次应用）
        self.setWindowTitle("校准（Calibration）")
        self.resize(500, 380)
        lay = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel("算法:"))
        self.algo_combo = QComboBox()
        for key, label, _np, _roles in self.ALGOS:
            self.algo_combo.addItem(label, key)
        self.algo_combo.currentIndexChanged.connect(self._rebuild_roles)
        row.addWidget(self.algo_combo, 1)
        lay.addLayout(row)

        self.form = QFormLayout()
        lay.addLayout(self.form)
        self._role_combos = {}              # 角色 -> QComboBox
        self._rebuild_roles(first=True)

        self.info = QLabel("尚未计算校准")
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("应用目标:"))
        self.target_combo = QComboBox()
        row2.addWidget(self.target_combo, 1)
        lay.addLayout(row2)

        btns = QHBoxLayout()
        btn_calc = QPushButton("计算校准")
        btn_calc.clicked.connect(self.compute)
        btn_apply = QPushButton("应用到目标")
        btn_apply.clicked.connect(self.apply)
        btn_help = QPushButton("使用说明")
        btn_help.clicked.connect(lambda: self.main.show_help("cal"))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        for b in (btn_calc, btn_apply, btn_help, btn_close):
            btns.addWidget(b)
        lay.addLayout(btns)

    def _rebuild_roles(self, first=False):
        """按当前算法重建标准件角色行。"""
        while self.form.rowCount():
            self.form.removeRow(0)
        self._role_combos = {}
        _key, _label, _np, roles = self.ALGOS[self.algo_combo.currentIndex()]
        for role in roles:
            combo = QComboBox()
            _fill_combo(combo, _net_items(self.main))
            self._role_combos[role] = combo
            self.form.addRow(role, combo)
        if not first:
            # 切换算法后旧校准不再适用，提示重算（首次构造不提示）
            self.cal = None
            self.info.setText("算法已切换，请重新计算校准")

    def showEvent(self, e):
        self.refresh()
        super().showEvent(e)

    def refresh(self):
        """用当前已加载网络刷新全部下拉框（尽量保留原选择）。"""
        items = _net_items(self.main)
        _fill_combo(self.target_combo, items)
        for combo in self._role_combos.values():
            _fill_combo(combo, items)
        # 默认把主窗口当前选中的第一个文件作为应用目标
        sel = self.main.left.selected_paths()
        if sel:
            idx = self.target_combo.findData(sel[0])
            if idx >= 0:
                self.target_combo.setCurrentIndex(idx)

    def _selected_measured(self):
        """校验并返回 [(角色, 网络)]；不合法时弹提示并返回 None。"""
        _key, _label, nports, roles = self.ALGOS[self.algo_combo.currentIndex()]
        measured = []
        for role in roles:
            key = self._role_combos[role].currentData()
            if key is None:
                msgbox.warning(self, "标准件未选择",
                               f"请为「{role}」选择一个已加载的网络")
                return None
            ntwk = self.main.networks[key]
            if ntwk.nports != nports:
                msgbox.warning(self, "端口数不符",
                               f"「{role}」需要 {nports} 端口网络，"
                               f"所选为 {ntwk.nports} 端口")
                return None
            measured.append((role, ntwk))
        f0 = measured[0][1].f
        for role, ntwk in measured[1:]:
            if len(ntwk.f) != len(f0) or not np.allclose(ntwk.f, f0):
                msgbox.warning(self, "频点不一致",
                               f"「{role}」的频点与其他标准件不一致，"
                               "无法构造校准（请保证各标准件同频点）")
                return None
        return measured

    def compute(self):
        akey, alabel, nports, _roles = self.ALGOS[self.algo_combo.currentIndex()]
        measured = self._selected_measured()
        if measured is None:
            return
        # 理想件：skrf media 在实测频点上自动生成，z0 取实测网络端口阻抗
        z0 = measured[0][1].z0
        z0_scalar = float(np.real(z0[0, 0]))
        med = rf.media.DefinedGammaZ0(measured[0][1].frequency, z0=z0_scalar)
        if akey == "sol":
            ideals = [med.short(nports=1), med.open(nports=1), med.match(nports=1)]
        else:
            ideals = [med.short(nports=2), med.open(nports=2),
                      med.match(nports=2), med.thru()]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            cls = OnePort if akey == "sol" else SOLT
            cal = cls(measured=[n for _r, n in measured], ideals=ideals)
        except Exception as e:  # noqa: BLE001 - 给用户完整错误信息
            msgbox.critical(self, "校准计算失败", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.cal = cal
        self.info.setText(
            f"{alabel} 校准已计算：{len(measured)} 个标准件、"
            f"{len(measured[0][1].f)} 个频点、{len(cal.coefs)} 个误差项"
            f"（理想件 z0 = {z0_scalar:g}Ω）")

    def apply(self):
        if self.cal is None:
            msgbox.warning(self, "尚未计算校准", "请先点击「计算校准」")
            return
        key = self.target_combo.currentData()
        if key is None:
            msgbox.warning(self, "未选择目标", "请选择要应用校准的网络")
            return
        ntwk = self.main.networks[key]
        nports = self.ALGOS[self.algo_combo.currentIndex()][2]
        if ntwk.nports != nports:
            msgbox.warning(self, "端口数不符",
                           f"当前算法要求 {nports} 端口网络，"
                           f"目标为 {ntwk.nports} 端口")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            cald = self.cal.apply_cal(ntwk)
        except Exception as e:  # noqa: BLE001 - 给用户完整错误信息
            msgbox.critical(self, "应用校准失败", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        name = (ntwk.name or os.path.basename(key)) + " [校准]"
        cald.name = name
        self.main.add_memory_network(cald, name)
        self.main.statusBar().showMessage(f"已应用校准，新增文件项: {name}")
        self.refresh()                  # 刷新下拉框（新文件项可选）


class VectorFitDialog(QDialog):
    """等效电路提取：对单条 S 参数做 Vector Fitting。

    2 端口网络先提取所选参数构成 1 端口子网络再拟合；拟合响应以虚线
    叠加到当前画布，可导出 SPICE 子电路模型（仅限单条 S 参数拟合，
    本对话框始终如此）。"""

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.vf = None                      # 最近一次拟合结果（供导出 SPICE）
        self.setWindowTitle("等效电路提取（Vector Fitting）")
        self.resize(500, 300)
        lay = QVBoxLayout(self)

        form = QFormLayout()
        self.net_combo = QComboBox()
        self.net_combo.currentIndexChanged.connect(self._rebuild_params)
        form.addRow("网络", self.net_combo)
        self.param_combo = QComboBox()
        form.addRow("S 参数", self.param_combo)
        self.sp_real = QSpinBox()
        self.sp_real.setRange(1, 20)
        self.sp_real.setValue(2)
        form.addRow("初始实极点数", self.sp_real)
        self.sp_cmplx = QSpinBox()
        self.sp_cmplx.setRange(0, 20)
        self.sp_cmplx.setValue(2)
        form.addRow("初始共轭极点对", self.sp_cmplx)
        lay.addLayout(form)

        self.info = QLabel("选择网络与 S 参数后点击「开始拟合」")
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)

        btns = QHBoxLayout()
        btn_fit = QPushButton("开始拟合")
        btn_fit.clicked.connect(self.fit)
        self.btn_spice = QPushButton("导出 SPICE")
        self.btn_spice.setEnabled(False)
        self.btn_spice.clicked.connect(self.export_spice)
        btn_help = QPushButton("使用说明")
        btn_help.clicked.connect(lambda: self.main.show_help("vf"))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        for b in (btn_fit, self.btn_spice, btn_help, btn_close):
            btns.addWidget(b)
        lay.addLayout(btns)

    def showEvent(self, e):
        self.refresh()
        super().showEvent(e)

    def refresh(self):
        """刷新网络下拉框并重建 S 参数列表。"""
        _fill_combo(self.net_combo, _net_items(self.main))
        sel = self.main.left.selected_paths()
        if sel:
            idx = self.net_combo.findData(sel[0])
            if idx >= 0:
                self.net_combo.setCurrentIndex(idx)
        self._rebuild_params()

    def _rebuild_params(self):
        """按所选网络端口数重建 S 参数下拉框。"""
        cur = self.param_combo.currentText()
        self.param_combo.blockSignals(True)
        self.param_combo.clear()
        key = self.net_combo.currentData()
        if key is not None:
            names = make_param_names(self.main.networks[key].nports)
            self.param_combo.addItems(names)
            idx = self.param_combo.findText(cur)
            self.param_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.param_combo.blockSignals(False)

    def fit(self):
        key = self.net_combo.currentData()
        param = self.param_combo.currentText()
        if key is None or not param:
            msgbox.warning(self, "未选择网络", "请先选择网络与 S 参数")
            return
        ntwk = self.main.networks[key]
        m, n = parse_param(param)
        # 提取单条 S 参数构成 1 端口子网络再拟合（z0 取输入端口阻抗）
        sub = rf.Network(frequency=ntwk.frequency,
                         s=ntwk.s[:, m:m + 1, n:n + 1].copy(),
                         z0=ntwk.z0[:, n:n + 1].copy())
        vf = VectorFitting(sub)
        # auto_fit 一般 <1s（百点、个位数极点），同步执行 + 等待光标即可
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            vf.auto_fit(n_poles_init_real=self.sp_real.value(),
                        n_poles_init_cmplx=self.sp_cmplx.value())
            resp = vf.get_model_response(0, 0, freqs=ntwk.f)
        except Exception as e:  # noqa: BLE001 - 给用户完整错误信息
            msgbox.critical(self, "拟合失败", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        fit_net = rf.Network(frequency=ntwk.frequency,
                             s=np.asarray(resp).reshape(-1, 1, 1), z0=sub.z0)
        base = ntwk.name or os.path.basename(key)
        name = f"VF拟合 {base}:{param}"
        fit_net.name = name
        new_key = self.main.add_memory_network(fit_net, name)
        _add_dashed_trace(self.main, new_key, "S11", name)
        rms = float(vf.get_rms_error())
        self.info.setText(
            f"拟合完成：{len(vf.poles)} 个极点，RMS 误差 {rms:.3g}；"
            "拟合曲线（虚线）已叠加到当前画布")
        self.vf = vf
        self.btn_spice.setEnabled(True)
        self.main.statusBar().showMessage(f"Vector Fitting 完成: {name}")

    def export_spice(self):
        if self.vf is None:
            msgbox.warning(self, "尚未拟合", "请先点击「开始拟合」")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 SPICE 模型", "", "SPICE 子电路 (*.sp)")
        if not path:
            return
        if not path.lower().endswith(".sp"):
            path += ".sp"
        try:
            self.vf.write_spice_subcircuit_s(
                path, fitted_model_name="s_equivalent")
        except Exception as e:  # noqa: BLE001 - 给用户完整错误信息
            msgbox.critical(self, "导出失败", str(e))
            return
        msgbox.information(self, "导出完成", f"SPICE 子电路已保存:\n{path}")


class TheoryElementDialog(QDialog):
    """理论元件对比：生成理想 R/L/C（串联/并联，1/2 端口）理论曲线，
    以虚线叠加到当前图，与实测曲线对比验证。

    2 端口理论网络直接用 skrf media 的现成 lumped 元件（resistor /
    inductor / capacitor / shunt_* 系列，与 ABCD 级联公式等价）；
    1 端口为元件接地的负载反射 S11 = (Z-z0)/(Z+z0)。"""

    # (键, 显示名, 单位)
    ELEMS = (("series_R", "串联 R", "Ω"), ("series_L", "串联 L", "H"),
             ("series_C", "串联 C", "F"), ("shunt_R", "并联 R", "Ω"),
             ("shunt_L", "并联 L", "H"), ("shunt_C", "并联 C", "F"))

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("理论元件对比")
        self.resize(500, 340)
        lay = QVBoxLayout(self)

        form = QFormLayout()
        self.elem_combo = QComboBox()
        for key, label, _unit in self.ELEMS:
            self.elem_combo.addItem(label, key)
        form.addRow("元件拓扑", self.elem_combo)
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("数值，支持工程单位，如 1n / 4.7p / 50")
        form.addRow("元件值", self.value_edit)
        self.port_combo = QComboBox()
        self.port_combo.addItem("2 端口（串联=信号路径 / 并联=对地）", 2)
        self.port_combo.addItem("1 端口（接地负载，看反射 S11）", 1)
        form.addRow("端口形式", self.port_combo)
        self.z0_edit = QLineEdit("50")
        form.addRow("参考阻抗 z0 (Ω)", self.z0_edit)
        lay.addLayout(form)

        row_net = QHBoxLayout()
        self.rb_net = QRadioButton("频率跟随网络:")
        self.rb_net.setChecked(True)
        self.net_combo = QComboBox()
        row_net.addWidget(self.rb_net)
        row_net.addWidget(self.net_combo, 1)
        lay.addLayout(row_net)

        row_man = QHBoxLayout()
        self.rb_manual = QRadioButton("手动范围:")
        row_man.addWidget(self.rb_manual)
        self.f0_edit = QLineEdit("1G")
        self.f1_edit = QLineEdit("10G")
        self.f0_edit.setPlaceholderText("起始，如 1M")
        self.f1_edit.setPlaceholderText("终止，如 10G")
        self.sp_points = QSpinBox()
        self.sp_points.setRange(10, 10001)
        self.sp_points.setValue(201)
        row_man.addWidget(self.f0_edit)
        row_man.addWidget(QLabel("~"))
        row_man.addWidget(self.f1_edit)
        row_man.addWidget(QLabel("点数"))
        row_man.addWidget(self.sp_points)
        lay.addLayout(row_man)

        btns = QHBoxLayout()
        btn_gen = QPushButton("生成并加入绘图")
        btn_gen.clicked.connect(self.build)
        btn_help = QPushButton("使用说明")
        btn_help.clicked.connect(lambda: self.main.show_help("theory"))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        for b in (btn_gen, btn_help, btn_close):
            btns.addWidget(b)
        lay.addLayout(btns)

    def showEvent(self, e):
        self.refresh()
        super().showEvent(e)

    def refresh(self):
        """刷新「频率跟随网络」下拉框。"""
        _fill_combo(self.net_combo, _net_items(self.main))
        sel = self.main.left.selected_paths()
        if sel:
            idx = self.net_combo.findData(sel[0])
            if idx >= 0:
                self.net_combo.setCurrentIndex(idx)

    def _freq_hz(self):
        """频率轴（Hz）：跟随所选网络或手动起止；失败弹提示返回 None。"""
        if self.rb_net.isChecked():
            key = self.net_combo.currentData()
            if key is None:
                msgbox.warning(self, "未选择网络",
                               "请选择要跟随的网络，或改用「手动范围」")
                return None
            return self.main.networks[key].f.copy()
        try:
            f0 = parse_value(self.f0_edit.text())
            f1 = parse_value(self.f1_edit.text())
        except ValueError as e:
            msgbox.warning(self, "频率无效", str(e))
            return None
        if not 0 < f0 < f1:
            msgbox.warning(self, "频率无效", "起始频率必须大于 0 且小于终止频率")
            return None
        return np.linspace(f0, f1, self.sp_points.value())

    def build(self):
        ekey, elabel, unit = self.ELEMS[self.elem_combo.currentIndex()]
        try:
            val = parse_value(self.value_edit.text())
            z0 = parse_value(self.z0_edit.text())
        except ValueError as e:
            msgbox.warning(self, "数值无效", str(e))
            return
        if val <= 0 or z0 <= 0:
            msgbox.warning(self, "数值无效", "元件值与参考阻抗必须大于 0")
            return
        f = self._freq_hz()
        if f is None:
            return
        freq = rf.Frequency.from_f(f, unit="Hz")
        nports = self.port_combo.currentData()
        if nports == 2:
            med = rf.media.DefinedGammaZ0(freq, z0=z0)
            gen = {"series_R": med.resistor, "series_L": med.inductor,
                   "series_C": med.capacitor, "shunt_R": med.shunt_resistor,
                   "shunt_L": med.shunt_inductor,
                   "shunt_C": med.shunt_capacitor}[ekey]
            net = gen(val)
            param = "S21"
            name = f"理论:{elabel} {eng(val)}{unit}"
        else:
            # 1 端口：元件作为接地负载，S11 = (Z-z0)/(Z+z0)
            w = 2 * np.pi * freq.f
            if ekey.endswith("_R"):
                z = np.full(len(w), complex(val))
            elif ekey.endswith("_L"):
                z = 1j * w * val
            else:
                z = 1.0 / (1j * w * val)
            net = rf.Network(frequency=freq,
                             s=((z - z0) / (z + z0)).reshape(-1, 1, 1), z0=z0)
            param = "S11"
            name = f"理论:接地{elabel.split()[1]} {eng(val)}{unit}"
        net.name = name
        new_key = self.main.add_memory_network(net, name)
        _add_dashed_trace(self.main, new_key, param, name)
        self.main.statusBar().showMessage(f"已生成理论曲线: {name}")


# ---------------- 使用说明 ----------------
HELP_HTML = """<html><body style="font-size:13px; color:#333;">
<h2>SNP 曲线分析工具 · 使用说明</h2>

<h3><a name="basic"></a>1. 基础操作</h3>
<ul>
<li><b>打开文件</b>：文件 → 打开文件（可多选），或直接把文件/文件夹/
压缩包拖入主窗口；左侧勾选文件、勾选 S 参数后点「绘图」，
「分参数绘图」则每个 S 参数一个标签页。</li>
<li><b>图表类型</b>：幅度(dB)/相位/群延时/驻波比/实部/虚部/TDR/TDT/
史密斯圆图；「散点图」按原始采样点绘制，「降采样」只抽稀显示不改数据。</li>
<li><b>标记</b>：工具栏「标记」开启后点击曲线添加 x,y 标记，右侧
「标记」页可删除；<b>框选放大</b>：按住右键直接框选（或开「框选放大」
用左键），中键拖动平移，滚轮缩放，「复位视图」恢复。</li>
<li><b>图例</b>：工具栏「图例」开关；双击曲线列表项可改图例名，
右侧可批量改色/随机色/显隐。</li>
<li><b>常数线</b>：右侧「常数线」页添加 X/Y 常数线，自动列出与各曲线
的交点。</li>
<li><b>保存</b>：「保存图像」导出 PNG/SVG/PDF/JPG（画布上 Ctrl+C 直接
复制图像）；「保存项目 / 打开项目」保存全部文件与标签页布局。</li>
<li><b>图表设置</b>：标签页上的「设置」或双击标题/轴名直接编辑。</li>
</ul>

<h3><a name="formats"></a>2. 支持的文件格式</h3>
<ul>
<li><b>Touchstone</b>（.s1p ~ .s8p / .ts）：批量加载走多进程并行解析。</li>
<li><b>CITIfile</b>（.cti / .citi）与 <b>MDIF</b>（.mdf）：仿真软件导出
格式。一个文件含多个网络时全部导入，每个网络一个文件项，名称为
“文件名:网络名”。注意：CITIfile 只支持读取。</li>
<li>拖入的 zip/rar 压缩包中的 Touchstone 文件免解压直读。</li>
</ul>

<h3><a name="tdr"></a>3. TDR / TDT 时域分析</h3>
<ul>
<li>图表类型选「TDR 阻抗」看反射参数（如 S11）的阶跃响应阻抗，
「TDT 传输」看传输参数（如 S21）的阶跃传输响应。</li>
<li><b>非等距频点自动重采样</b>：时域变换要求频点等距。软件自动检测
等距性，不等距时先线性插值到等距网格再计算：目标间隔取<b>较细一侧</b>
（间隔的 5% 分位数，而非平均值），避免抽稀密集频段、保留远端反射的
长时间窗；点数上限 8192。重采样只影响 TDR/TDT 计算，不修改原始数据。</li>
</ul>

<h3><a name="cal"></a>4. 校准（高级工具 → 校准…）</h3>
<ol>
<li>先把各标准件的实测文件加载进软件（开路/短路/负载/直通）。</li>
<li>选算法：单端口 SOL（OnePort，3 个标准件）或双端口 SOLT
（4 个标准件），为每个角色选择对应网络；各标准件端口数与频点必须一致。</li>
<li>理想件自动生成：skrf 在实测频点上生成理想开路/短路/负载/直通，
z0 取实测文件的端口阻抗。</li>
<li>点「计算校准」：显示标准件数、频点数、误差项数；校准结果缓存，
可反复应用。</li>
<li>「应用目标」选择待校准网络后点「应用到目标」，结果作为新文件项
加入列表（名称带 “[校准]” 后缀），像普通文件一样选参数绘图。</li>
</ol>

<h3><a name="vf"></a>5. 等效电路提取（高级工具 → 等效电路提取…）</h3>
<ol>
<li>选择网络与 S 参数（如 S11），设置初始极点数（一般默认即可）。</li>
<li>点「开始拟合」：Vector Fitting 自动增阶到目标误差；完成后显示
极点数与 RMS 误差，拟合响应以<b>虚线</b>叠加到当前画布，便于与实测
曲线对比。</li>
<li>「导出 SPICE」把拟合的等效电路保存为 .sp 子电路模型（仅支持
单条 S 参数的拟合结果，即本工具的输出）。</li>
</ol>

<h3><a name="theory"></a>6. 理论元件对比（高级工具 → 理论元件对比…）</h3>
<ol>
<li>选拓扑（串联/并联 R/L/C），输入元件值（支持工程单位：1n、4.7p、
50 等）与参考阻抗 z0。</li>
<li>端口形式：2 端口（串联=串在信号路径、并联=对地并联，看 S21）
或 1 端口（元件接地作负载，看反射 S11）。</li>
<li>频率范围跟随某个已加载网络，或手动起止 + 点数。</li>
<li>「生成并加入绘图」：理论曲线以<b>虚线</b>叠加，与实测曲线对比，
验证实测件的等效值。</li>
</ol>

<h3><a name="binmap"></a>7. Wafer Bin Map（文件 → Bin Map…）</h3>
<ul>
<li>从 Excel 读取 LOT/WAFER/DIE X/DIE Y/BIN 五列，每个 (LOT, WAFER)
一张 Map；Bin 1 视为 Pass（绿色）。</li>
<li>点选/框选 Die 后用连接符拼查找串，深度检索文件夹/压缩包中的
SNP 并导入绘图；可导出自包含交互式 HTML。</li>
</ul>

<h3><a name="umap"></a>8. Umap 色阶图（文件 → Umap 色阶图…）</h3>
<ul>
<li>与 Bin Map 类似，但把 Bin 换成多选数值参数列（如 GAIN/NF/PAE）
的连续色阶分布图，参数列下拉快速切换；颜色范围自动或手动。</li>
</ul>

<h3><a name="finder"></a>9. 文件查找（文件 → 文件查找…）</h3>
<ul>
<li>按“连接符拼接字符串”或正则在文件夹 / zip / 7z / rar 中深度检索
SNP 文件（任意深层子路径），命中的 zip/rar 成员免解压直读导入。</li>
</ul>

<h3><a name="memnet"></a>10. 内存网络说明</h3>
<ul>
<li>校准结果、VF 拟合曲线、理论元件都是<b>内存网络</b>（文件列表中
路径以 “&lt;内存&gt;/” 开头）：可正常绘图、改色、加标记，但<b>不随
项目文件保存</b>，也不能导出为文件；如需保留请先保存图像或导出
SPICE 模型。</li>
</ul>
</body></html>"""


class HelpDialog(QDialog):
    """使用说明：只读富文本，分节介绍各项功能；可跳转到指定章节。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("使用说明")
        self.resize(640, 560)
        lay = QVBoxLayout(self)
        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(False)
        self.browser.setHtml(HELP_HTML)
        lay.addWidget(self.browser, 1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)

    def goto(self, anchor):
        """滚动到指定章节（空字符串回到开头）。"""
        if anchor:
            self.browser.scrollToAnchor(anchor)
        else:
            from PyQt5.QtGui import QTextCursor
            self.browser.moveCursor(QTextCursor.Start)
