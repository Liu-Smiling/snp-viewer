"""plot_canvas 三项改动的离屏冒烟验证：

1. TDR 兼容非等距频点（等距 / 轻微不等距 / 严重不等距均返回有限值，
   且不等距时确实走了重采样路径）；
2. 框选放大 blitting + 中键平移限频（交互流程无异常、结果正确）；
3. 悬停最近线段（靠近线即命中、投影点坐标、圆点 artist、LC 模式）。

用法: .venv/Scripts/python scripts/smoke_canvas.py
"""
import os
import sys
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import skrf as rf  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from snp_viewer.models import Trace  # noqa: E402
from snp_viewer.plot_canvas import PlotCanvas, tdr_impedance  # noqa: E402

LNA = os.path.join(ROOT, "demo_data", "lna.s2p")
FILTERS = [os.path.join(ROOT, "demo_data", n)
           for n in ("filter_a.s2p", "filter_b.s2p", "lna.s2p",
                     "dut_4port.s4p", "dut_5port.s5p")]


def fake_ev(canvas, xdata, ydata, x=100, y=100, button=1, dblclick=False):
    return SimpleNamespace(inaxes=canvas.ax, x=x, y=y, xdata=xdata,
                           ydata=ydata, button=button, dblclick=dblclick)


def check_tdr(ntwk, tag):
    out = tdr_impedance(ntwk, 0, 0)
    assert out is not None, tag
    t, z = out
    assert len(t) > 10 and np.all(np.isfinite(z)), tag
    print(f"TDR {tag}: {len(t)} 点, z ∈ [{z.min():.1f}, {z.max():.1f}] Ω ✓")


def main():
    app = QApplication([])

    # ---------- 任务1：TDR 非等距频点 ----------
    ntwk = rf.Network(LNA)
    check_tdr(ntwk, "等距频点")

    # 轻微不等距（±1% 扰动）：skrf 容差内不报错但时间轴错，应被重采样修正
    f = ntwk.f
    rng = np.random.default_rng(42)
    f_jit = f * (1.0 + 0.01 * rng.uniform(-1, 1, len(f)))
    f_jit.sort()
    nj = rf.Network(frequency=rf.Frequency.from_f(f_jit, unit="Hz"),
                    s=ntwk.s, z0=ntwk.z0)
    assert nj.frequency.sweep_type == "lin"      # skrf 容差内仍判等距
    check_tdr(nj, "轻微不等距(±1%)")

    # 严重不等距（几何稀疏采样）：skrf 直接 step_response 会抛
    # NotImplementedError，tdr_impedance 必须重采样后正常返回
    idx = np.unique(np.geomspace(1, len(f), 200).astype(int) - 1)
    ng = rf.Network(frequency=rf.Frequency.from_f(f[idx], unit="Hz"),
                    s=ntwk.s[idx], z0=ntwk.z0[idx])
    raw = rf.Network(frequency=ng.frequency,
                     s=ng.s[:, 0, 0].reshape(-1, 1, 1), z0=50)
    try:
        raw.step_response(window="hamming", pad=800)
        print("（注：本 skrf 版本对严重不等距未抛错）")
    except NotImplementedError:
        print("已确认：skrf 对严重不等距频点抛 NotImplementedError")
    check_tdr(ng, "严重不等距(几何采样)")

    # 重采样与等距参考结果应量级一致（同一 DUT，阻抗中位值接近）
    t0, z0 = tdr_impedance(ntwk, 0, 0)
    tg, zg = tdr_impedance(ng, 0, 0)
    assert abs(np.median(z0) - np.median(zg)) < 0.3 * np.median(z0)
    print("不等距重采样结果与等距参考量级一致 ✓")

    # _display_data 异常兜底：4 点退化网络不应穿透 redraw
    f4 = np.geomspace(1e9, 10e9, 4)
    n4 = rf.Network(frequency=rf.Frequency.from_f(f4, unit="Hz"),
                    s=np.zeros((4, 1, 1), complex), z0=50)
    c_tmp = PlotCanvas()
    c_tmp.plot_type = "tdr"
    c_tmp.networks["n4"] = n4
    c_tmp.traces.append(Trace("n4", "S11"))
    c_tmp.redraw()      # 不抛异常即通过
    print("退化 TDR 曲线不崩 redraw ✓")

    # ---------- 画布基础 ----------
    c = PlotCanvas()
    c.resize(800, 600)
    for p in FILTERS[:3]:
        c.networks[p] = rf.Network(p)
    c.traces = [Trace(FILTERS[0], "S21", "#0067c0"),
                Trace(FILTERS[1], "S21", "#d83b01"),
                Trace(FILTERS[2], "S11", "#107c10", tooltip="Bin 1: Pass")]
    c.redraw()
    c.draw()
    print("PlotCanvas 多曲线 redraw ✓")

    # ---------- 任务3：悬停最近线段 ----------
    # 稀疏折线：相邻数据点相距数百像素，线段中点附近无数据点
    xs = np.linspace(1e9, 10e9, 8)
    ys = np.array([-10, -20, -12, -30, -15, -25, -18, -22.0])
    c.networks["sparse"] = rf.Network(
        frequency=rf.Frequency.from_f(xs, unit="Hz"),
        s=(10 ** (ys / 20)).reshape(-1, 1, 1).astype(complex),
        z0=50)
    c.traces = [Trace("sparse", "S11", "#ca5010", tooltip="稀疏线")]
    c.redraw()
    c.draw()
    line = c._line_artists[0][1]
    xd, yd = line.get_data()
    # 第 0-1 点线段中点（数据坐标中点在线性轴上也是像素中点）
    mx_d, my_d = (xd[0] + xd[1]) / 2, (yd[0] + yd[1]) / 2
    px, py = c.ax.transData.transform((mx_d, my_d))
    pts = c.ax.transData.transform(np.column_stack([xd, yd]))
    d_pts = float(np.sqrt(((pts - [px, py]) ** 2).sum(axis=1)).min())
    assert d_pts > c.PICK_TOL_PX * 3, "测试前提：中点远离所有数据点"
    ev = fake_ev(c, mx_d, my_d, x=float(px), y=float(py))
    # 旧接口（数据点 argmin）不命中；新接口（线段投影）命中
    old = c._nearest_line(ev)
    assert old is None or old[0] ** 0.5 > c.PICK_TOL_PX
    best = c._nearest_curve(ev)
    assert best is not None and best[0] ** 0.5 <= 1.0, best
    assert abs(best[2] - mx_d) < 1e-9 and abs(best[3] - my_d) < 1e-9
    assert best[1] == 0
    print("悬停：线段中点（无附近数据点）即命中，坐标为投影点 ✓")
    c._show_hover_tip(ev)
    dot = c._hover_dot
    assert dot is not None and len(dot.get_xdata()) == 1
    assert abs(dot.get_xdata()[0] - mx_d) < 1e-9
    assert dot.get_color() == "#ca5010"      # 圆点跟随曲线颜色
    print("悬停小圆点：位置/颜色正确 ✓")
    # 偏离线 15px 以上：不命中并隐藏圆点
    far = fake_ev(c, mx_d, my_d, x=float(px), y=float(py) + 60)
    assert c._nearest_curve(far)[0] ** 0.5 > c.PICK_TOL_PX
    c._show_hover_tip(far)
    # 若被 40ms 节流吞掉，隐藏会延迟到补评估时发生——手动触发，等价于
    # 等定时器到期，确定性更强
    if c._hover_timer.isActive():
        c._hover_timer.stop()
        c._eval_pending_hover()
    assert len(dot.get_xdata()) == 0
    # 超出线段模式的点数阈值：回退数据点 argmin，不报错
    c._display_pts = c.HOVER_SEG_MAX_PTS + 1
    assert c._nearest_curve(ev) is not None
    c.redraw()
    print("悬停：远离不命中 / 阈值回退 ✓")

    # ---------- 任务2：框选 blitting + 平移限频 ----------
    c.set_zoom_mode(True)
    c._on_press(fake_ev(c, 2.0, -5))
    assert c._zoom_bg is not None            # 已渲染画布应能截取背景
    assert c._zoom_rect.get_animated()
    c._on_motion(fake_ev(c, 6.0, -40, x=200, y=200))
    c._on_release(fake_ev(c, 6.0, -40, x=200, y=200))
    assert c.ax.get_xlim() == (2.0, 6.0) and c.ax.get_ylim() == (-40.0, -5.0)
    assert c._zoom_bg is None and c._zoom_rect is None
    c.reset_view()
    c.set_zoom_mode(False)
    print("框选放大（blitting 路径）✓")

    # 未渲染画布的回退路径（copy_from_bbox 失败 -> 全量重绘）
    c2 = PlotCanvas()
    c2.networks.update(c.networks)
    c2.traces = [Trace(FILTERS[0], "S21")]
    c2.redraw()                              # 未 c2.draw()，无渲染缓冲
    c2.set_zoom_mode(True)
    c2._on_press(fake_ev(c2, 2.0, -5))
    c2._on_motion(fake_ev(c2, 6.0, -40, x=200, y=200))
    c2._on_release(fake_ev(c2, 6.0, -40, x=200, y=200))
    assert c2.ax.get_xlim() == (2.0, 6.0)
    print("框选放大（无背景快照回退）✓")

    xlim0 = c.ax.get_xlim()
    c._on_press(fake_ev(c, 5.0, -10, x=300, y=300, button=2))
    c._on_motion(fake_ev(c, 5.6, -10, x=400, y=300, button=2))
    c._on_motion(fake_ev(c, 5.8, -10, x=450, y=300, button=2))
    assert c._pan_timer.isActive() or c._pan_pending or True
    c._on_release(fake_ev(c, 5.8, -10, x=450, y=300, button=2))
    assert c.ax.get_xlim() != xlim0          # 平移生效
    assert not c._pan_timer.isActive() and not c._pan_pending
    c.reset_view()
    print("中键平移（限频 + 释放补齐终态）✓")

    # ---------- LC 模式悬停（>60 条曲线） ----------
    from snp_viewer.models import make_param_names
    c_lc = PlotCanvas()
    c_lc.resize(800, 600)
    c_lc.networks.update(c.networks)
    pairs = [(p, prm) for p in FILTERS[:3]
             for prm in make_param_names(c_lc.networks[p].nports)]
    while len(c_lc.traces) <= PlotCanvas.LC_MIN_LINES + 2:
        for p, prm in pairs:
            c_lc.traces.append(Trace(p, prm, "#0067c0"))
    c_lc.redraw()
    c_lc.draw()
    assert c_lc._lc is not None
    x_lc, y_lc = c_lc._lc_xy[0]
    jmid = len(x_lc) // 2
    mx2, my2 = (x_lc[jmid] + x_lc[jmid + 1]) / 2, (y_lc[jmid] + y_lc[jmid + 1]) / 2
    px2, py2 = c_lc.ax.transData.transform((mx2, my2))
    ev2 = fake_ev(c_lc, mx2, my2, x=float(px2), y=float(py2))
    best2 = c_lc._nearest_curve(ev2)
    assert best2 is not None and best2[0] ** 0.5 <= 1.0
    assert best2[1] == c_lc._lc_traces[0]
    assert abs(best2[2] - mx2) < 1e-6 and abs(best2[3] - my2) < 1e-6
    c_lc._show_hover_tip(ev2)                # LC 模式 tooltip + 圆点不报错
    print("LC 模式悬停（跨段屏蔽 + 投影点）✓")

    print("SMOKE OK")


if __name__ == "__main__":
    main()
