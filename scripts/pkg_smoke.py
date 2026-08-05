"""打包环境冒烟测试：在 Nuitka standalone 下验证 TDR / 史密斯圆图等关键路径。

源码运行: .venv/Scripts/python scripts/pkg_smoke.py
打包运行: 构建产物 exe 直接运行（无窗口），结果写到 exe 同目录
          pkg_smoke_result.txt，全部通过时文件含 "SMOKE OK"。
"""
import os
import sys
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# offscreen 平台默认找不到字体导致控件文字不渲染，指向系统字体目录
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if "__compiled__" not in globals():           # 源码运行：把项目根加入路径
    sys.path.insert(0, ROOT)


def _out_path():
    if "__compiled__" in globals():           # Nuitka 打包：写到 exe 旁边
        return os.path.join(os.path.dirname(os.path.abspath(sys.executable)),
                            "pkg_smoke_result.txt")
    return os.path.join(ROOT, "scripts", "pkg_smoke_result.txt")


def main():
    out = _out_path()
    lines = []

    def flush():
        with open(out, "w", encoding="utf-8") as fp:
            fp.write("\n".join(lines) + "\n")

    def run(name, fn):
        try:
            fn()
            lines.append(f"[OK]   {name}")
        except Exception:                       # noqa: BLE001 - 要完整记录错误
            lines.append(f"[FAIL] {name}\n{traceback.format_exc()}")
        print(lines[-1].splitlines()[0], flush=True)
        flush()                                 # 边跑边写：崩溃也能看到进度

    # --- 1. scipy 延迟子模块（issue #3330：scipy>=1.15 在 Nuitka 下易缺） ---
    def _scipy():
        import scipy.integrate
        import scipy.signal
        scipy.signal.get_window("hamming", 8)
        assert len(scipy.integrate.cumulative_trapezoid(
            [1.0, 1.0], initial=0)) == 2
    run("import scipy.signal / scipy.integrate", _scipy)

    # --- 2. TDR 阶跃响应阻抗（走 skrf step_response -> scipy） ---
    def _tdr():
        import numpy as np
        import skrf as rf
        from snp_viewer.plot_canvas import tdr_impedance
        f = np.linspace(1e9, 10e9, 201)
        s = np.zeros((len(f), 2, 2), dtype=complex)
        s[:, 0, 0] = 0.3 * np.exp(-1j * f / 1e9)
        ntwk = rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"),
                          s=s, z0=50)
        r = tdr_impedance(ntwk, 0, 0)
        assert r is not None and len(r[0]) > 4
    run("TDR tdr_impedance", _tdr)

    # --- 3. 史密斯圆图网格绘制 ---
    def _smith():
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from snp_viewer.plot_canvas import draw_smith_grid
        fig = Figure()
        ax = fig.add_subplot(111)
        draw_smith_grid(ax)
        FigureCanvasAgg(fig).draw()
    run("史密斯圆网格绘制", _smith)

    # --- 4. 完整画布：TDR / 史密斯 两种图表类型重绘（走 PyQt5 回调） ---
    def _canvas():
        import numpy as np
        import skrf as rf
        from PyQt5.QtWidgets import QApplication
        from snp_viewer.models import Trace
        from snp_viewer.plot_canvas import PlotCanvas
        app = QApplication.instance() or QApplication([])
        f = np.linspace(1e9, 10e9, 201)
        s = np.zeros((len(f), 2, 2), dtype=complex)
        s[:, 0, 0] = 0.3 * np.exp(-1j * f / 1e9)
        s[:, 1, 0] = 0.5 * np.exp(-1j * f / 2e9)
        ntwk = rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"),
                          s=s, z0=50)
        cv = PlotCanvas()
        cv.networks = {"mem": ntwk}
        cv.traces = [Trace("mem", "S11"), Trace("mem", "S21", "#107c10")]
        cv.set_plot_type("tdr")
        assert len(cv._line_artists) == 2, "TDR 未绘出曲线"
        cv.set_plot_type("smith")
        assert len(cv._line_artists) == 2, "史密斯圆未绘出曲线"
        cv.set_plot_type("mag")
        assert len(cv._line_artists) == 2, "切回幅度未绘出曲线"
        app.processEvents()
    run("PlotCanvas TDR/史密斯/幅度 重绘", _canvas)

    # --- 5. polars 原生库与多进程池（spawn 子进程在打包 exe 下可用） ---
    def _pool():
        import polars as pl
        df = pl.DataFrame({"a": [1.0, None], "b": ["x", "y"]})
        assert df["a"].to_list()[0] == 1.0 and df.height == 2
        from snp_viewer.excel_io import parallel_map, pool_probe
        # min_tasks=1 强制走进程池：验证打包后 spawn 能正常工作
        rs = parallel_map(pool_probe, [1, 2, 3, 4], min_tasks=1)
        assert [x for _pid, x in rs] == [1, 2, 3, 4], "进程池结果错序"
        pids = {pid for pid, _x in rs}
        assert len(pids) >= 1 and os.getpid() not in pids, "未在子进程执行"
    run("polars 与多进程池（spawn）", _pool)

    # --- 6. 全局异常弹窗（风格同 splash，文本可滚动/追加） ---
    def _errbox():
        from PyQt5.QtWidgets import QApplication
        from snp_viewer.errbox import ExceptionDialog
        app = QApplication.instance() or QApplication([])
        dlg = ExceptionDialog(
            "Traceback (most recent call last):\n  File \"x.py\", line 1\n"
            "ValueError: 冒烟测试错误\n" * 8)
        dlg.show()
        app.processEvents()
        assert "ValueError" in dlg.ed.toPlainText()
        dlg.append_text("RuntimeError: 又一错误")
        assert "又一错误" in dlg.ed.toPlainText()
        dlg.close()
    run("全局异常弹窗", _errbox)

    ok = all(ln.startswith("[OK]") for ln in lines)
    lines.append("SMOKE OK" if ok else "SMOKE FAILED")
    flush()
    if not ok:                                  # 让调用方能拿到非零退出码
        sys.exit(1)


if __name__ == "__main__":
    # 多进程 spawn 子进程重入本程序时走 worker 分支，不再跑一遍冒烟
    import multiprocessing
    multiprocessing.freeze_support()
    main()
