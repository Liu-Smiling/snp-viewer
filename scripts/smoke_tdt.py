"""TDR 重采样策略改进 + 新增 TDT 的离屏冒烟验证：

1. 「10M/0.2M/1M 三段混合间隔」非等距网络：tdr_impedance/tdt_response
   返回有限值；_uniform_freq_grid 重采样后网格间隔取较细一侧
   （0.2M 量级，不再是平均间隔），点数 <= 8192（含触发上限的用例）；
2. demo_data/dut_4port.s4p 的 TDT(S21)：值域合理（实部、量级 <= 1 附近）；
3. tdr/tdt 缓存不串味：同 file+param 切类型结果不同且各自命中缓存。

用法: .venv/Scripts/python scripts/smoke_tdt.py
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import skrf as rf  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from snp_viewer.plot_canvas import (  # noqa: E402
    _TD_MAX_N, _uniform_freq_grid, PlotCanvas, tdr_impedance, tdt_response)

DUT4 = os.path.join(ROOT, "demo_data", "dut_4port.s4p")


def mixed_freq(n_a, n_b, n_c):
    """10M/0.2M/1M 三段混合间隔频点（Hz）。"""
    f0 = 1e8
    fa = f0 + 10e6 * np.arange(n_a)
    fb = fa[-1] + 0.2e6 * np.arange(1, n_b + 1)
    fc = fb[-1] + 1e6 * np.arange(1, n_c + 1)
    return np.concatenate([fa, fb, fc])


def synth_s(f, nports):
    """光滑合成 S 参数：延迟线 + 小反射，保证时域结果有限。"""
    tau = 2e-9
    s = np.zeros((len(f), nports, nports), complex)
    for p in range(nports):
        s[:, p, p] = 0.15 * np.exp(-2j * np.pi * f * tau)
    for m in range(nports):
        for n in range(nports):
            if m != n:
                s[:, m, n] = 0.3 * np.exp(-2j * np.pi * f * 2 * tau)
    return s


def make_ntwk(f, nports):
    return rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"),
                      s=synth_s(f, nports), z0=50)


def check_finite(out, tag):
    assert out is not None, tag
    t, y = out
    assert len(t) > 10 and np.all(np.isfinite(t)) and np.all(np.isfinite(y)), tag
    print(f"  {tag}: {len(t)} 点, y ∈ [{y.min():.3g}, {y.max():.3g}] ✓")


def check_grid(ntwk, df_target_exp, tag):
    """重采样后：等距、间隔 ≈ 目标间隔（较细一侧）、点数 <= 上限。"""
    df_orig = np.diff(ntwk.f)
    g = _uniform_freq_grid(ntwk)
    assert g is not ntwk, f"{tag}: 非等距应触发重采样"
    df_new = np.diff(g.f)
    assert np.ptp(df_new) <= 1e-9 * df_new.mean(), f"{tag}: 网格应严格等距"
    assert len(g.f) <= _TD_MAX_N, f"{tag}: 点数超上限 {len(g.f)}"
    rel = abs(df_new[0] - df_target_exp) / df_target_exp
    assert rel < 0.01, f"{tag}: 间隔 {df_new[0]:.4g} 偏离目标 {df_target_exp:.4g}"
    assert df_new[0] < 0.5 * df_orig.mean(), \
        f"{tag}: 间隔 {df_new[0]:.4g} 应显著细于平均 {df_orig.mean():.4g}"
    print(f"  {tag}: {len(ntwk.f)} -> {len(g.f)} 点, "
          f"df {df_orig.mean():.4g}(平均) -> {df_new[0]:.4g} Hz ✓")


def main():
    app = QApplication([])

    # ---------- 任务1：三段混合间隔（不触发上限） ----------
    f1 = mixed_freq(100, 150, 100)     # span ~1.12GHz, 平均 df ~3.2MHz
    span1 = f1[-1] - f1[0]
    n1 = int(round(span1 / 0.2e6)) + 1
    assert n1 <= _TD_MAX_N
    print(f"三段混合: {len(f1)} 点, 平均 df = {np.diff(f1).mean():.4g} Hz, "
          f"目标 n = {n1}")
    for nports in (1, 2):
        ntwk = make_ntwk(f1, nports)
        check_grid(ntwk, 0.2e6, f"{nports} 端口重采样")
        check_finite(tdr_impedance(ntwk, 0, 0), f"{nports} 端口 TDR(S11)")
        check_finite(tdt_response(ntwk, 0, 0), f"{nports} 端口 TDT(S11 自选)")
        if nports == 2:
            check_finite(tdt_response(ntwk, 1, 0), "2 端口 TDT(S21)")
            check_finite(tdr_impedance(ntwk, 1, 0), "2 端口 TDR(S21 自选)")

    # ---------- 任务1：触发 8192 上限的密集用例 ----------
    f2 = mixed_freq(400, 200, 100)     # span ~4.1GHz, 0.2M 段 -> n 理论值超上限
    span2 = f2[-1] - f2[0]
    assert int(round(span2 / 0.2e6)) + 1 > _TD_MAX_N   # 前提：确实需要封顶
    ntwk2 = make_ntwk(f2, 2)
    g2 = _uniform_freq_grid(ntwk2)
    assert len(g2.f) == _TD_MAX_N, f"应封顶到 {_TD_MAX_N}，实际 {len(g2.f)}"
    df2 = np.diff(g2.f)
    assert np.ptp(df2) <= 1e-9 * df2.mean()
    assert abs(df2[0] - span2 / (_TD_MAX_N - 1)) / (span2 / (_TD_MAX_N - 1)) < 0.01
    check_finite(tdt_response(ntwk2, 1, 0), "封顶用例 TDT(S21)")
    print(f"  密集用例封顶: {len(ntwk2.f)} -> {len(g2.f)} 点, "
          f"df = {df2[0]:.4g} Hz ✓")

    # ---------- 等距网络原样返回 ----------
    feq = np.linspace(1e8, 5e9, 500)
    neq = make_ntwk(feq, 2)
    assert _uniform_freq_grid(neq) is neq
    print("等距网络原样返回 ✓")

    # ---------- 任务2：真实文件 TDT(S21) 值域 ----------
    dut = rf.Network(DUT4)
    t, y = tdt_response(dut, 1, 0)
    assert np.all(np.isfinite(y)) and np.isrealobj(y)
    assert np.abs(y).max() <= 1.5, f"TDT 幅值异常: {np.abs(y).max()}"
    assert t[-1] > t[0] and t[0] <= 0 < t[-1]   # 保留上升沿
    print(f"dut_4port TDT(S21): {len(t)} 点, y ∈ [{y.min():.3f}, {y.max():.3f}], "
          f"t ∈ [{t[0]*1e9:.3f}, {t[-1]*1e9:.3f}] ns ✓")

    # ---------- 任务2：tdr/tdt 缓存不串味 ----------
    c = PlotCanvas()
    c.networks["f"] = make_ntwk(f1, 2)
    c.plot_type = "tdr"
    d_tdr = c._display_data(c.networks["f"], "S21", file="f")
    assert ("tdr", "f", "S21") in c._tdr_cache
    c.plot_type = "tdt"
    d_tdt = c._display_data(c.networks["f"], "S21", file="f")
    assert ("tdt", "f", "S21") in c._tdr_cache
    assert len(c._tdr_cache) == 2, "同 file+param 两种类型应各占一键"
    # 结果不同：TDR 为阻抗（中位值 ~z0 量级），TDT 为传输系数（<=1 附近）
    assert np.median(d_tdr[1]) > 2.0, "TDR 应为阻抗量级"
    assert np.abs(d_tdt[1]).max() <= 1.5, "TDT 应为传输系数量级"
    assert not np.allclose(d_tdr[1], d_tdt[1])
    # 各自命中缓存（同一对象复用）
    assert c._display_data(c.networks["f"], "S21", file="f") is d_tdt
    c.plot_type = "tdr"
    assert c._display_data(c.networks["f"], "S21", file="f") is d_tdr
    print("tdr/tdt 缓存键独立、同 file+param 切类型不串味且各自命中 ✓")

    # ---------- TDT 接入 redraw 全流程 ----------
    c.traces = []
    from snp_viewer.models import Trace
    c.networks[DUT4] = dut
    c.traces.append(Trace(DUT4, "S21", "#0067c0"))
    c.set_plot_type("tdt")
    c.redraw()
    assert c._line_artists, "TDT 曲线应被绘制"
    assert c._x_unit_str() == "ns" and c._default_xlabel() == "时间 (ns)"
    print("TDT redraw 全流程（轴单位 ns / 标签）✓")

    print("SMOKE TDT OK")


if __name__ == "__main__":
    main()
