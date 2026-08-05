"""高级工具（CITI/MDIF 导入、校准、Vector Fitting、理论元件、使用说明）
的离屏冒烟验证。

1. CITI/MDIF 往返：skrf 写出 .mdf（2 个网络）、手写最小 .cti 文本，
   经主窗口新加载路径全部导入成功（多网络文件每个网络一个文件项）；
2. 校准闭环：已知误差盒级联理想件作“实测”，OnePort / SOLT 校准后
   apply_cal(误差盒 ** DUT) 与 DUT 的 S 误差 < 1e-3（含对话框全流程）；
3. Vector Fitting：已知 RLC 1 端口网络 auto_fit，拟合响应 RMS 相对
   误差 < 1%（含对话框全流程：拟合曲线虚线叠加）；
4. 理论元件：串联 L=1nH @1GHz 的 |S21| 与手算公式一致（误差 < 1e-6，
   含对话框全流程）；
5. 对话框可实例化（offscreen）、帮助文本非空、章节锚点可跳转。

用法: PYTHONIOENCODING=utf-8 QT_QPA_PLATFORM=offscreen \
    .venv/Scripts/python scripts/smoke_advanced.py
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import skrf as rf  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from snp_viewer.advanced import (  # noqa: E402
    HELP_HTML, CalibrationDialog, HelpDialog, TheoryElementDialog,
    VectorFitDialog)
from snp_viewer.main_window import FILE_FILTER, MainWindow  # noqa: E402
from snp_viewer.models import is_sim_path, load_sim_networks  # noqa: E402

_checks = 0


def ok(cond, msg):
    global _checks
    _checks += 1
    if not cond:
        raise AssertionError(msg)
    print(f"  ok: {msg}")


def make_cti_text():
    """最小 CITIfile 文本：2 端口、4 频点、RI 格式。"""
    return """CITIFILE A.01.01
# smoke test citi
NAME smktest
VAR freq MAG 4
DATA S[1,1] RI
DATA S[2,1] RI
DATA S[1,2] RI
DATA S[2,2] RI
VAR_LIST_BEGIN
1.000000e+09
2.000000e+09
3.000000e+09
4.000000e+09
VAR_LIST_END
BEGIN
0.1,0.01
0.2,0.02
0.3,0.03
0.4,0.04
END
BEGIN
0.9,0.0
0.8,0.0
0.7,0.0
0.6,0.0
END
BEGIN
0.9,0.0
0.8,0.0
0.7,0.0
0.6,0.0
END
BEGIN
0.1,-0.01
0.2,-0.02
0.3,-0.03
0.4,-0.04
END
"""


def test_sim_import(w, tmp):
    print("[1] CITI/MDIF 导入")
    ok(".cti" in FILE_FILTER and ".mdf" in FILE_FILTER,
       "FILE_FILTER 含 CITIfile/MDIF 过滤项")
    freq = rf.Frequency(1, 10, 10, "GHz")
    med = rf.media.DefinedGammaZ0(freq, z0=50)
    # MDIF：skrf 写出 2 个网络 -> 走新加载路径导入
    from skrf.io import Mdif
    from skrf.networkSet import NetworkSet
    mdf = os.path.join(tmp, "two_nets.mdf")
    Mdif.write(NetworkSet([med.line(10, "mm", name="line1"),
                           med.thru(name="thru1")]), mdf, comments="smoke")
    # CITI：skrf 只支持读，手写最小文本
    cti = os.path.join(tmp, "mini.cti")
    with open(cti, "w", encoding="ascii") as fp:
        fp.write(make_cti_text())
    ok(is_sim_path(mdf) and is_sim_path(cti) and not is_sim_path("a.s2p"),
       "is_sim_path 只认 cti/citi/mdf")
    nets = load_sim_networks(mdf)
    ok(len(nets) == 2 and {n.name for n in nets} ==
       {"two_nets:line1", "two_nets:thru1"},
       "MDIF 多网络解析并命名（文件基名:网络名）")
    n0 = len(w.networks)
    w.add_file_paths([mdf, cti])
    ok(len(w.networks) == n0 + 3,
       f"mdf 2 网络 + cti 1 网络全部导入（{n0} -> {len(w.networks)}）")
    ok(any(k.endswith(".mdf#line1") or "line1" in k for k in w.networks),
       "多网络文件项 key 带网络名后缀")
    cti_key = [k for k in w.networks if k.endswith(".cti")][0]
    cn = w.networks[cti_key]
    ok(cn.nports == 2 and len(cn.f) == 4 and
       abs(cn.s[0, 1, 0] - 0.9) < 1e-12,
       "CITI 文本解析正确（2 端口 4 频点，S21=0.9）")
    return freq, med


def test_calibration(w, freq, med):
    print("[2] 校准闭环（OnePort / SOLT + 对话框全流程）")
    # 误差盒：有损线 + 失配（shunt C）
    error_box = (med.line(5, "mm") ** med.shunt_capacitor(0.2e-12)
                 ** med.line(3, "mm"))

    def mem(ntwk, name):
        ntwk.name = name
        return w.add_memory_network(ntwk, name)

    # ---- OnePort：理想件经误差盒“实测” ----
    ideals1 = [med.short(nports=1), med.open(nports=1), med.match(nports=1)]
    keys1 = [mem(error_box ** k, f"sol_std{i}") for i, k in enumerate(ideals1)]
    w0 = 2 * np.pi * freq.f
    z_dut = 1j * w0 * 1e-9 + 10
    dut1 = rf.Network(frequency=freq,
                      s=((z_dut - 50) / (z_dut + 50)).reshape(-1, 1, 1), z0=50)
    key_dut1 = mem(error_box ** dut1, "dut_meas_1p")
    dlg = CalibrationDialog(w)
    dlg.refresh()
    roles = list(dlg._role_combos)
    ok(len(roles) == 3, "SOL 角色行：开路/短路/负载")
    for role, key in zip(roles, keys1):
        dlg._role_combos[role].setCurrentIndex(
            dlg._role_combos[role].findData(key))
    dlg.compute()
    ok(dlg.cal is not None and len(dlg.cal.coefs) == 3,
       "OnePort 计算成功（3 个误差项）")
    tidx = dlg.target_combo.findData(key_dut1)
    dlg.target_combo.setCurrentIndex(tidx)
    dlg.apply()
    cal_key = f"<内存>/{w.networks[key_dut1].name} [校准]"
    ok(cal_key in w.networks, "校准结果作为内存网络加入（[校准] 后缀）")
    err = np.max(np.abs(w.networks[cal_key].s - dut1.s))
    ok(err < 1e-3, f"OnePort 闭环 S11 误差 {err:.3g} < 1e-3")

    # ---- SOLT：纯 skrf 闭环（对话框路径与 OnePort 相同） ----
    from skrf.calibration import SOLT
    ideals2 = [med.short(nports=2), med.open(nports=2),
               med.match(nports=2), med.thru()]
    cal2 = SOLT(measured=[error_box ** k for k in ideals2], ideals=ideals2)
    dut2 = med.line(20, "mm") ** med.shunt_capacitor(0.5e-12)
    err2 = np.max(np.abs(cal2.apply_cal(error_box ** dut2).s - dut2.s))
    ok(err2 < 1e-3, f"SOLT 闭环 S 误差 {err2:.3g} < 1e-3")
    dlg.close()


def test_vector_fit(w, freq):
    print("[3] Vector Fitting（已知 RLC 1 端口 + 对话框全流程）")
    w0 = 2 * np.pi * freq.f
    z = 10 + 1j * w0 * 2e-9 + 1 / (1j * w0 * 50e-12)   # 串 R+L+C 接地
    dut = rf.Network(frequency=freq,
                     s=((z - 50) / (z + 50)).reshape(-1, 1, 1), z0=50)
    dut.name = "rlc_dut"
    key = w.add_memory_network(dut, "rlc_dut")
    dlg = VectorFitDialog(w)
    dlg.refresh()
    dlg.net_combo.setCurrentIndex(dlg.net_combo.findData(key))
    dlg._rebuild_params()
    n_traces0 = len(w.current_canvas().traces)
    dlg.fit()
    ok(dlg.vf is not None, "auto_fit 成功")
    resp = dlg.vf.get_model_response(0, 0, freqs=freq.f)
    rel = (np.sqrt(np.mean(np.abs(resp - dut.s[:, 0, 0]) ** 2))
           / np.sqrt(np.mean(np.abs(dut.s[:, 0, 0]) ** 2)))
    ok(rel < 0.01, f"拟合 RMS 相对误差 {rel:.3g} < 1%")
    traces = w.current_canvas().traces
    ok(len(traces) == n_traces0 + 1 and traces[-1].style == "--"
       and traces[-1].name.startswith("VF拟合"),
       "拟合曲线以虚线叠加到当前画布（VF拟合 前缀）")
    ok(dlg.btn_spice.isEnabled(), "拟合后「导出 SPICE」可用")
    sp = os.path.join(tempfile.mkdtemp(), "eq.sp")
    dlg.vf.write_spice_subcircuit_s(sp, fitted_model_name="rlc_eq")
    ok(os.path.getsize(sp) > 200 and ".SUBCKT" in open(sp).read(),
       "SPICE 子电路导出（含 .SUBCKT）")
    dlg.close()
    return key


def test_theory(w, freq, med):
    print("[4] 理论元件（串联 L 手算对照 + 对话框全流程）")
    # 纯生成器对照：skrf media 串联电感 vs ABCD 手算
    net = med.inductor(1e-9)
    i1 = int(np.argmin(np.abs(net.f - 1e9)))
    z = 1j * 2 * np.pi * 1e9 * 1e-9
    expect = abs(2 / (2 + z / 50))
    ok(abs(abs(net.s[i1, 1, 0]) - expect) < 1e-6,
       f"串联 L=1nH @1GHz |S21|={abs(net.s[i1, 1, 0]):.9f} 与手算一致")
    # 对话框全流程：手动频率范围生成串联 L
    dlg = TheoryElementDialog(w)
    dlg.refresh()
    dlg.elem_combo.setCurrentIndex(1)       # 串联 L
    dlg.value_edit.setText("1n")
    dlg.rb_manual.setChecked(True)
    dlg.f0_edit.setText("0.5G")
    dlg.f1_edit.setText("2G")
    dlg.sp_points.setValue(16)
    n0 = len(w.current_canvas().traces)
    dlg.build()
    traces = w.current_canvas().traces
    ok(len(traces) == n0 + 1 and traces[-1].style == "--",
       "理论曲线以虚线加入绘图")
    gen = w.networks[traces[-1].file]
    ok(gen.name == "理论:串联 L 1nH", f"理论网络命名: {gen.name}")
    j = int(np.argmin(np.abs(gen.f - 1e9)))
    zj = 1j * 2 * np.pi * gen.f[j] * 1e-9
    ok(abs(abs(gen.s[j, 1, 0]) - abs(2 / (2 + zj / 50))) < 1e-6,
       "对话框生成的 |S21| 与手算公式一致（<1e-6）")
    # 1 端口接地电容反射
    dlg.elem_combo.setCurrentIndex(5)       # 并联 C -> 1 端口即接地 C
    dlg.value_edit.setText("4.7p")
    dlg.port_combo.setCurrentIndex(1)
    dlg.build()
    gen1 = w.networks[w.current_canvas().traces[-1].file]
    zc = 1 / (1j * 2 * np.pi * gen1.f * 4.7e-12)
    ok(np.max(np.abs(gen1.s[:, 0, 0] - (zc - 50) / (zc + 50))) < 1e-12,
       "1 端口接地 C 的 S11 与 (Z-z0)/(Z+z0) 一致")
    dlg.close()


def test_help(w):
    print("[5] 对话框可实例化 + 使用说明")
    ok(len(HELP_HTML) > 2000, "帮助富文本非空")
    for anchor in ("basic", "tdr", "cal", "vf", "theory", "binmap",
                   "umap", "finder"):
        ok(f'name="{anchor}"' in HELP_HTML, f"帮助含章节锚点 {anchor}")
    ok("重采样" in HELP_HTML and "等距" in HELP_HTML,
       "TDR/TDT 章节含非等距频点重采样说明")
    dlg = HelpDialog(w)
    ok(len(dlg.browser.toPlainText()) > 1500, "帮助对话框文本渲染非空")
    dlg.goto("cal")
    dlg.goto("")
    w.show_help("vf")                       # 主窗口复用实例 + 章节跳转
    ok(w._help_dlg is not None, "主窗口 show_help 复用实例")
    for cls in (CalibrationDialog, VectorFitDialog, TheoryElementDialog):
        d = cls(w)
        d.show()
        d.close()
    print("  ok: 三个工具对话框 offscreen 实例化/显示/关闭")


def main():
    app = QApplication([])
    from snp_viewer.style import apply_style
    apply_style(app)
    w = MainWindow()
    tmp = tempfile.mkdtemp()

    freq, med = test_sim_import(w, tmp)
    test_calibration(w, freq, med)
    test_vector_fit(w, freq)
    test_theory(w, freq, med)
    test_help(w)

    # 附带：内存网络可正常绘图（redraw 不炸，虚线曲线入图）
    w.current_canvas().redraw()
    ok(len(w.current_canvas()._line_artists) > 0,
       "含虚线曲线的画布 redraw 正常")

    print(f"SMOKE ADVANCED OK（{_checks} 项检查）")


if __name__ == "__main__":
    main()
