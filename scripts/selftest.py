"""离屏自检：覆盖全部功能与优化项。

用法: .venv/Scripts/python scripts/selftest.py
"""
import json
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# offscreen 平台默认找不到字体导致控件文字不渲染，指向系统字体目录
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication, QHeaderView  # noqa: E402

from snp_viewer.main_window import MainWindow  # noqa: E402
from snp_viewer.models import Trace  # noqa: E402
from snp_viewer.plot_canvas import trace_xy  # noqa: E402

DEMO = os.path.join(ROOT, "demo_data")
SHOTS = os.path.join(ROOT, "scripts", "shots")
FILES = [os.path.join(DEMO, n) for n in
         ("filter_a.s2p", "filter_b.s2p", "lna.s2p", "dut_4port.s4p",
          "dut_5port.s5p")]


def nearest(x, y, x0):
    import numpy as np
    i = int(np.argmin(np.abs(x - x0)))
    return float(x[i]), float(y[i])


def fake_ev(canvas, xdata, ydata, x=100, y=100, button=1, dblclick=False):
    return SimpleNamespace(inaxes=canvas.ax, x=x, y=y, xdata=xdata,
                           ydata=ydata, button=button, dblclick=dblclick)


def main():
    os.makedirs(SHOTS, exist_ok=True)
    from PyQt5.QtCore import Qt
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication([])
    from snp_viewer.style import apply_style
    apply_style(app)

    w = MainWindow()
    w.resize(1480, 920)
    w.add_file_paths(FILES)
    assert len(w.networks) == 5, w.networks.keys()
    assert not w.left.checked_params()      # S 参数批量选择无默认勾选
    fa, fb, lna, dut, dut5 = FILES

    # --- 高分屏：图标按 4 倍超采样（绘制时从高分辨率源图平滑缩放） ---
    from snp_viewer.icons import get_icon
    sizes = get_icon("chart").availableSizes()
    assert max(s.width() for s in sizes) >= 40, sizes
    print("图标高分屏超采样 ✓")

    # --- Tab0: 幅度，多文件混合曲线 ---
    c0 = w.current_canvas()
    for f, p, c in ((fa, "S21", "#0067c0"), (fb, "S21", "#d83b01"),
                    (lna, "S21", "#107c10"), (fa, "S11", "#881798")):
        c0.traces.append(Trace(f, p, c))
    c0.redraw()
    assert len(c0._line_artists) == 4

    # 标记 + 常数线 + 交点拟合（X 一律使用显示单位，默认 GHz）
    x, y = trace_xy(w.networks[fa], "S21", "mag")
    mx, my = nearest(x, y, 4e9)
    c0.add_marker(0, mx / 1e9, my)
    mx2, my2 = nearest(x, y, 6.5e9)
    c0.add_marker(0, mx2 / 1e9, my2)
    c0.add_const_line("y", -3.0)
    c0.add_const_line("x", 5.0)
    inter = c0.intersections()
    print("交点数量:", len(inter))
    assert len(inter) >= 6, inter
    xline = [r for r in inter if r["line"].startswith("X")][0]
    assert abs(xline["x"] - 5.0) < 1e-9

    # === 优化点 1a：X 轴只显示数值，单位在轴标题 ===
    assert c0.ax.get_xlabel() == "频率 (GHz)"
    assert c0._line_artists[0][1].get_xdata().max() == 10.0  # 10GHz -> 10
    c0.set_freq_unit("MHz")
    assert c0.ax.get_xlabel() == "频率 (MHz)"
    assert c0._line_artists[0][1].get_xdata().max() == 10000.0
    assert abs(c0.markers[0]["x"] - 4000.0) < 20.0   # 标记随单位换算
    assert abs(c0.const_lines[1]["value"] - 5000.0) < 1e-9
    xline_mhz = [r for r in c0.intersections() if r["line"].startswith("X")][0]
    assert abs(xline_mhz["x"] - 5000.0) < 1e-9
    c0.set_freq_unit("GHz")
    assert abs(c0.const_lines[1]["value"] - 5.0) < 1e-9
    print("X 轴单位 GHz/MHz 切换 ✓")

    # === 优化点 1b：网格间隔自定义 ===
    from matplotlib.ticker import MultipleLocator
    c0.set_grid_steps(1, 20)
    assert isinstance(c0.ax.xaxis.get_major_locator(), MultipleLocator)
    assert isinstance(c0.ax.yaxis.get_major_locator(), MultipleLocator)
    c0.set_grid_steps(None, None)
    c_tdr = None  # 后面建 TDR 页再验证“时间 (ns)”
    print("网格间隔自定义 ✓")

    # --- 左侧批量选择 -> 绘制（去重验证）---
    for i in range(w.left.file_list.count()):
        w.left.file_list.item(i).setSelected(True)
    w.left._checks["S11"].setChecked(False)
    w.left._checks["S21"].setChecked(True)
    w.plot_selected()
    keys = [t.key() for t in c0.traces]
    assert len(keys) == len(set(keys)) == 6, keys   # 新增 dut/dut5 的 S21

    # --- 其它图表类型标签页 ---
    w.new_tab({"plot_type": "gd",
               "traces": [Trace(fa, "S21").to_dict(), Trace(fb, "S21").to_dict()]})
    tab_tdr = w.new_tab(
        {"plot_type": "tdr",
         "traces": [Trace(fa, "S11").to_dict(), Trace(lna, "S11").to_dict()]})
    tab_smith = w.new_tab(
        {"plot_type": "smith",
         "traces": [Trace(fa, "S11").to_dict(), Trace(fb, "S11").to_dict()]})
    w.new_tab({"plot_type": "swr",
               "traces": [Trace(dut, "S11").to_dict(), Trace(dut, "S21").to_dict(),
                          Trace(dut, "S31").to_dict()]})
    assert w.tabs.count() == 5
    c_tdr = tab_tdr.canvas
    assert c_tdr.ax.get_xlabel() == "时间 (ns)"
    # 回归：TDR X 轴必须是纳秒级数值（曾因换算方向相反而全部显示为 0）
    line0 = c_tdr._line_artists[0][1]
    xdata = line0.get_xdata()
    assert 0.1 < float(xdata[-1]) < 1e4, f"TDR X 轴范围异常: {xdata[-1]}"
    print("TDR 时间轴 (ns) ✓")

    # === 史密斯圆切换回归 ===
    cs = tab_smith.canvas
    cs.set_plot_type("mag")
    assert cs.ax.get_aspect() == "auto" and len(cs._line_artists) == 2
    cs.set_plot_type("smith")
    print("史密斯圆切换回归 ✓")

    # === 散点图模式 ===
    c0.scatter = True
    c0.redraw()
    assert c0._line_artists[0][1].get_linestyle() == "None"
    c0.scatter = False
    c0.redraw()

    # === 文本编辑 + 保存图像 ===
    c0.set_texts(title="滤波器对比", xlabel="频率 (GHz)", ylabel="增益 (dB)")
    img = os.path.join(SHOTS, "export_test.png")
    c0.save_figure(img)
    assert os.path.getsize(img) > 10000
    print("文本编辑 + 保存图像 ✓")

    # === 框选放大（显示单位） ===
    c0.set_zoom_mode(True)
    c0._on_press(fake_ev(c0, 2.0, -5))
    c0._on_motion(fake_ev(c0, 6.0, -40, x=200, y=200))
    c0._on_release(fake_ev(c0, 6.0, -40, x=200, y=200))
    assert c0.ax.get_xlim() == (2.0, 6.0), c0.ax.get_xlim()
    assert c0.ax.get_ylim() == (-40.0, -5.0)
    c0.reset_view()
    c0.set_zoom_mode(False)
    print("框选放大 ✓")

    # === 中键平移 + 右键框选（无需开启模式） ===
    xlim0 = c0.ax.get_xlim()
    c0._on_press(fake_ev(c0, 5.0, -10, x=300, y=300, button=2))
    c0._on_motion(fake_ev(c0, 5.6, -10, x=400, y=300, button=2))
    c0._on_release(fake_ev(c0, 5.6, -10, x=400, y=300, button=2))
    assert c0.ax.get_xlim() != xlim0                       # 中键拖动已平移
    c0.reset_view()
    assert not c0.zoom_mode
    c0._on_press(fake_ev(c0, 3.0, -20, x=300, y=300, button=3))
    c0._on_motion(fake_ev(c0, 6.0, -5, x=600, y=200, button=3))
    c0._on_release(fake_ev(c0, 6.0, -5, x=600, y=200, button=3))
    assert c0.ax.get_xlim() == (3.0, 6.0)                  # 右键框选放大
    assert c0.ax.get_ylim() == (-20.0, -5.0)
    c0.reset_view()
    print("中键平移 + 右键框选 ✓")

    # === 图例名称编辑 ===
    tr = c0.traces[0]
    tr.name = "滤波器A-S21"
    assert tr.label == "滤波器A-S21"
    tr.name = ""

    # === 按 S 参数分标签页绘制 ===
    n_tabs = w.tabs.count()
    w.plot_per_param()
    assert w.tabs.count() == n_tabs + 1
    tab_s21 = w.tabs.widget(w.tabs.count() - 1)
    assert tab_s21.title_override == "S21"
    assert len(tab_s21.canvas.traces) == 5   # 5 个文件
    print("按 S 参数分标签页 ✓")

    # === 曲线列表：搜索过滤 + 全选/全不选批量显隐 ===
    cv_s21 = tab_s21.canvas
    assert w.current_canvas() is cv_s21
    w.right.ed_trace_search.setText("lna")
    vis_items = [w.right.trace_list.item(i)
                 for i in range(w.right.trace_list.count())
                 if not w.right.trace_list.item(i).isHidden()]
    assert len(vis_items) == 1 and "lna" in vis_items[0].text().casefold()
    w.set_filtered_traces_visible(False)        # 只隐藏过滤出的 lna
    assert all(not t.visible for t in cv_s21.traces if "lna" in t.file)
    assert all(t.visible for t in cv_s21.traces if "lna" not in t.file)
    w.right.ed_trace_search.setText("")         # 清空搜索 -> 全部显示
    assert not any(w.right.trace_list.item(i).isHidden()
                   for i in range(w.right.trace_list.count()))
    w.set_filtered_traces_visible(True)
    assert all(t.visible for t in cv_s21.traces)
    print("曲线列表搜索 + 全选/全不选 ✓")

    # === 表格列宽可拖 ===
    mode = w.right.inter_table.horizontalHeader().sectionResizeMode(0)
    assert mode == QHeaderView.Interactive

    # === 优化点 2：右侧可折叠侧栏 ===
    assert not w.sidebar.collapsed()
    w.sidebar.toggle()
    assert w.sidebar.collapsed() and w.right.isHidden()
    assert w.splitter.sizes()[2] <= 18, w.splitter.sizes()
    w.sidebar.toggle()
    assert not w.sidebar.collapsed() and not w.right.isHidden()
    assert w.splitter.sizes()[2] > 200
    print("右侧可折叠侧栏 ✓")

    # === 优化点 3：5 端口 -> S 参数弹窗快选 ===
    from snp_viewer.dialogs import ParamSelectDialog
    w.left.file_list.clearSelection()
    w.left.file_list.item(4).setSelected(True)   # dut_5port
    assert len(w.left._checks) == 25
    assert w.left._param_host.isHidden() and not w.left._param_popup.isHidden()
    assert "已选" in w.left.param_summary.text()
    states = [(n, cb.isChecked()) for n, cb in w.left._checks.items()]
    dlg = ParamSelectDialog(w, states, 5)
    st = dlg.states()
    assert len(st) == 25 and st["S21"]
    dlg._checks["S33"].setChecked(True)
    assert dlg.states()["S33"]
    print("S 参数弹窗快选 ✓")
    # 恢复全选文件供后续使用
    for i in range(w.left.file_list.count()):
        w.left.file_list.item(i).setSelected(True)

    # === 优化点 4：文件管理窗口（改名/勾选/导出） ===
    from snp_viewer.dialogs import FileManagerDialog
    entries = [{"path": p, "alias": os.path.basename(p), "nports": n.nports}
               for p, n in w.networks.items()]
    fdlg = FileManagerDialog(w, entries)
    fdlg.table.item(0, FileManagerDialog.COL_NAME).setText(" renamed_a ")
    fdlg.table.item(1, FileManagerDialog.COL_CHECK).setCheckState(0)  # 取消勾选
    res = fdlg.results()
    assert res[0]["alias"] == "renamed_a"
    assert res[0]["checked"] and not res[1]["checked"]
    fdlg._set_all(True)
    assert all(e["checked"] for e in fdlg.results())
    dest = tempfile.mkdtemp()
    saved, skipped = w.export_files(
        [(res[0]["path"], res[0]["alias"])], dest, interactive=False)
    assert len(saved) == 1 and not skipped
    assert os.path.exists(os.path.join(dest, "renamed_a.s2p"))
    assert os.path.exists(res[0]["path"])      # 原文件不受影响
    w.aliases[res[0]["path"]] = "renamed_a"
    w.left.set_files(list(w.networks.keys()), w.aliases)
    assert w.left.file_list.item(0).text() == "renamed_a"
    print("文件管理窗口 + 导出改名 ✓")

    # --- 项目保存/载入往返（含新字段）---
    c0.traces[1].name = "自定义B"
    c0.set_grid_steps(2, 25)
    c0.set_freq_unit("MHz")
    w.tabs.widget(0).chk_scatter.setChecked(True)
    w.tabs.widget(0).chk_decimate.setChecked(True)
    proj = os.path.join(ROOT, "scripts", "test_project.snpproj")
    w.save_project(proj)
    saved = json.load(open(proj, encoding="utf-8"))
    assert len(saved["tabs"]) == 6
    assert saved["aliases"].get(res[0]["path"]) == "renamed_a"
    assert saved["tabs"][0]["color"] == w.tabs.widget(0).color

    w2 = MainWindow()
    w2.open_project(proj)
    assert w2.tabs.count() == 6
    c0b = w2.tabs.widget(0).canvas
    assert len(c0b.traces) == 6
    assert c0b.scatter is True
    assert c0b.decimate is True
    assert w2.tabs.widget(0).chk_decimate.isChecked()
    assert c0b.custom_title == "滤波器对比"
    assert c0b.freq_unit == "MHz"
    assert c0b.grid_step_x == c0.grid_step_x
    assert c0b.grid_step_y == 25
    assert c0b.traces[1].name == "自定义B"
    assert [t.to_dict() for t in c0b.traces] == [t.to_dict() for t in c0.traces]
    assert c0b.intersections() == c0.intersections()
    assert w2.aliases.get(res[0]["path"]) == "renamed_a"
    assert w2.left.file_list.item(0).text() == "renamed_a"
    assert w2.tabs.widget(5).title_override == "S21"
    assert w2.tabs.widget(0).color == w.tabs.widget(0).color
    assert not w2.tabs.tabBar().tabIcon(0).isNull()
    print("项目往返一致（含别名/单位/网格）✓")

    # --- 标签页关闭按钮 ---
    from PyQt5.QtWidgets import QTabBar
    n = w2.tabs.count()
    btn = w2.tabs.tabBar().tabButton(n - 1, QTabBar.RightSide)
    btn.click()
    app.processEvents()
    assert w2.tabs.count() == n - 1
    print("标签页关闭按钮 ✓")

    # === 文件查找：拼接串/正则/压缩包/策略/Excel 导入 ===
    import re
    import shutil
    import zipfile
    from datetime import datetime

    import py7zr
    import xlsxwriter

    from snp_viewer import finder
    from snp_viewer.finder import (REGEX_GROUP, Extractor, FileFinderDialog,
                                   apply_policy, dedupe, name_time_key,
                                   search_hits)

    # --- 夹具：文件夹树 + zip + 7z + 两个 Excel ---
    froot = tempfile.mkdtemp(prefix="snp_find_")
    os.makedirs(os.path.join(froot, "a", "deep"))
    p_old = os.path.join(froot, "a", "DUT_X1_Y2_20240101.s2p")
    p_new = os.path.join(froot, "a", "DUT_X1_Y2_20250102.s2p")
    p_deep = os.path.join(froot, "a", "deep", "DUT_X3_Y4.s2p")
    for p in (p_old, p_new, p_deep):
        shutil.copy(FILES[0], p)
    os.utime(p_old, (1000000000, 1000000000))   # 2001，必为最旧
    os.utime(p_new, (1700000000, 1700000000))
    open(os.path.join(froot, "note.txt"), "w").write("x")   # 非 SNP 应忽略
    zpath = os.path.join(froot, "arc.zip")
    with zipfile.ZipFile(zpath, "w") as z:
        z.write(FILES[0], "inner/DUT_X1_Y2_20230601.s2p")
        z.write(FILES[0], "DUT_X5_Y6.s2p")
    z7path = os.path.join(froot, "arc.7z")
    with py7zr.SevenZipFile(z7path, "w") as z:
        z.write(FILES[0], "sub/DUT_X7_Y8.s2p")

    # 引擎：拼接串去重 + 文件夹/zip/7z 深度检索
    strings = dedupe(["X1_Y2", "X1_Y2", "X3_Y4", "X7_Y8", ""])
    assert strings == ["X1_Y2", "X3_Y4", "X7_Y8"]
    groups = search_hits([froot, zpath, z7path], strings)
    assert len(groups["X1_Y2"]) == 3            # 文件夹 2 个 + zip 内 1 个
    assert groups["X3_Y4"][0].name == "DUT_X3_Y4.s2p"   # 深层子目录命中
    assert groups["X7_Y8"][0].is_archive        # 7z 命中
    assert len(apply_policy(groups, "all")) == 5
    # 策略：修改时间最旧 -> 2001 的文件；文件名时间最新/最旧
    g12 = dict([(k, h) for k, h in apply_policy(groups, "mtime_old")
                if k == "X1_Y2"])
    assert g12["X1_Y2"].name == "DUT_X1_Y2_20240101.s2p"
    g12 = dict([(k, h) for k, h in apply_policy(groups, "name_new")
                if k == "X1_Y2"])
    assert g12["X1_Y2"].name == "DUT_X1_Y2_20250102.s2p"
    g12 = dict([(k, h) for k, h in apply_policy(groups, "name_old")
                if k == "X1_Y2"])
    assert g12["X1_Y2"].name == "DUT_X1_Y2_20230601.s2p"  # zip 成员
    assert name_time_key("DUT_X1_Y2_20250102.s2p") == \
        (datetime(2025, 1, 2), "0" * 15)
    assert name_time_key("no_time_here.s2p") == (datetime.min, "0" * 15)
    # 飞秒级小数参与排序
    k1 = name_time_key("a_20250102_153000.123456789012345.s2p")
    k2 = name_time_key("a_20250102_153000.123456789012346.s2p")
    assert k2 > k1
    # 正则匹配
    g2 = search_hits([froot], [], re.compile(r"DUT_X\d+_Y\d+", re.I))
    assert len(g2[REGEX_GROUP]) == 3
    # 互相包含的串都能命中（"X1" 是 "X1_Y2" 的前缀，与同位置最长串一起返回）
    g3 = search_hits([froot], ["X1", "X1_Y2"])
    names_x1 = {h.name for h in g3["X1"]}
    assert names_x1 == {"DUT_X1_Y2_20240101.s2p", "DUT_X1_Y2_20250102.s2p"}
    assert {h.name for h in g3["X1_Y2"]} == names_x1
    # 取消回调：应立即终止并抛出 SearchAborted
    try:
        search_hits([froot], ["X1"], abort_cb=lambda: True)
        raise AssertionError("应抛出 SearchAborted")
    except finder.SearchAborted:
        pass
    print("匹配器重叠命中 + 取消回调 ✓")
    # 解压：zip / 7z 成员 -> 临时文件
    ext = Extractor()
    assert os.path.exists(ext.path_for(groups["X7_Y8"][0]))
    zip_hit = [h for h in groups["X1_Y2"] if h.is_archive][0]
    assert os.path.exists(ext.path_for(zip_hit))
    print("文件查找引擎：检索/策略/正则/解压 ✓")

    # === zip/rar 免解压直读：虚拟路径 -> skrf 直接解析 ===
    import numpy as np
    import skrf as rf
    from snp_viewer.main_window import load_network
    from snp_viewer.models import (canon_path, is_virtual_path, path_exists,
                                   split_virtual_path)
    vp = finder.hit_to_path(zip_hit)
    assert is_virtual_path(vp) and canon_path(vp) == vp
    assert path_exists(vp) and not path_exists("D:/no_such.zip::a.s2p")
    assert split_virtual_path(vp)[1].endswith("DUT_X1_Y2_20230601.s2p")
    nt = load_network(vp)
    ref_nt = rf.Network(FILES[0])
    assert np.allclose(nt.s, ref_nt.s) and np.allclose(nt.f, ref_nt.f)
    n0 = len(w.networks)
    w.add_file_paths([vp])                      # 主窗口直接加载虚拟路径
    assert len(w.networks) == n0 + 1 and vp in w.networks
    # 虚拟路径导出：内容与原文件一致
    saved, skipped = w.export_files([(vp, "vtest.s2p")], dest,
                                    interactive=False)
    assert len(saved) == 1 and not skipped
    assert open(saved[0], "rb").read() == open(FILES[0], "rb").read()
    # 7z 无直读接口，仍走解压（真实路径）
    p7 = finder.hit_to_path(groups["X7_Y8"][0], ext)
    assert os.path.exists(p7) and not is_virtual_path(p7)
    # 项目往返含虚拟路径（zip 仍存在时可重载）
    w.networks.pop(vp)
    w.left.set_files(list(w.networks.keys()), w.aliases)
    print("zip/rar 免解压直读 + 虚拟路径导出 ✓")

    # Excel 导入：两个文件同列纵向拼接（fastexcel 解析）
    def _mk_xlsx(path, sheet, rows):
        wb = xlsxwriter.Workbook(path)
        ws = wb.add_worksheet(sheet)
        ws.write_row(0, 0, ["X坐标", "Y坐标", "其它"])
        for i, row in enumerate(rows, 1):
            ws.write_row(i, 0, row)
        wb.close()
    x1 = os.path.join(froot, "d1.xlsx")
    x2 = os.path.join(froot, "d2.xlsx")
    _mk_xlsx(x1, "SheetA", [["X1", "Y2", 1], ["X3", "Y4", 2]])
    _mk_xlsx(x2, "SheetA", [["X5", "Y6", 3]])
    data = finder.excel_read_columns([x1, x2], "SheetA", ["X坐标", "Y坐标"])
    assert data["X坐标"] == ["X1", "X3", "X5"]
    assert data["Y坐标"] == ["Y2", "Y4", "Y6"]
    edlg = finder.ExcelImportDialog(w, [x1, x2])
    sheet, cols = edlg.result_columns()
    assert sheet == "SheetA" and cols[:2] == ["X坐标", "Y坐标"]
    print("Excel 导入（多文件纵向拼接）✓")

    # 对话框：Excel 粘贴 / 拼接串 / 查找 / 策略 / 导入到主窗口
    def wait_scan(dlg):
        """后台扫描线程结束并把结果信号投递到界面。"""
        dlg._worker.wait(30000)
        app.processEvents()

    fdlg = FileFinderDialog(w)
    for loc in (froot, zpath, z7path):
        fdlg.loc_list.addItem(loc)
    QApplication.clipboard().setText("X1\tY2\nX1\tY2\nX7\tY8")
    fdlg.table.setCurrentCell(0, 1)
    fdlg.table.paste_clipboard()
    assert fdlg.table.item(0, 0).text() == "_"          # 连接符自动填充
    assert fdlg.row_strings() == ["X1_Y2", "X1_Y2", "X7_Y8"]
    assert "去重后 2" in fdlg.lbl_count.text()
    fdlg.cmb_policy.setCurrentIndex(0)                  # 全部导入
    fdlg._search()
    wait_scan(fdlg)
    assert fdlg.res_table.rowCount() == 4               # 3 + 1
    fdlg.cmb_policy.setCurrentIndex(3)                  # 文件名时间最新
    fdlg._search()
    wait_scan(fdlg)
    assert fdlg.res_table.rowCount() == 2
    assert any(h.name == "DUT_X1_Y2_20250102.s2p"
               for h in fdlg.selected_hits())
    got = []
    fdlg.sig_import.connect(got.append)
    n0 = len(w.networks)
    fdlg._import()
    assert got and len(got[0]) == 2
    w.add_file_paths(got[0])                            # 模拟主窗口槽函数
    assert len(w.networks) == n0 + 2
    assert hasattr(fdlg, "progress")                    # 查找进度条
    print("文件查找窗口：粘贴/拼接/策略/导入 ✓")

    # 列拖动排序 -> 拼接按视觉列序；连接符列锁定在第一列
    hh = fdlg.table.horizontalHeader()
    hh.moveSection(2, 1)                                # Y坐标 移到 X坐标 前
    assert fdlg.row_strings()[0] == "Y2_X1"
    hh.moveSection(hh.visualIndex(0), 2)                # 拖动连接符列 -> 弹回
    assert hh.visualIndex(0) == 0
    hh.moveSection(1, 2)                                # 还原 X/Y 顺序
    assert fdlg.row_strings()[0] == "X1_Y2"
    print("条件表格列拖动排序 + 连接符锁定 ✓")

    # 删除选中：右键菜单 + Del 键（按钮已移除）
    assert not hasattr(fdlg, "btn_del_loc")
    assert hasattr(fdlg, "_sc_del_loc")
    fdlg.loc_list.addItem("D:/to_remove")
    it = fdlg.loc_list.item(fdlg.loc_list.count() - 1)
    it.setSelected(True)
    fdlg._del_loc()
    assert not fdlg.loc_list.findItems("D:/to_remove", Qt.MatchExactly)
    print("检索位置右键/Del 删除 ✓")

    # Excel 导入对话框：搜索过滤 + 批量勾选
    edlg.ed_filter.setText("X坐标")
    vis = [edlg.col_list.item(i) for i in range(edlg.col_list.count())
           if not edlg.col_list.item(i).isHidden()]
    assert len(vis) == 1 and vis[0].text() == "X坐标"
    edlg._check_visible(False)
    assert vis[0].checkState() == 0
    edlg._check_visible(True)
    assert vis[0].checkState() == 2
    edlg.ed_filter.setText("")
    print("Excel 列搜索过滤 + 全选/全不选 ✓")

    # === 标签页随机配色 + 双击重命名 ===
    t0 = w.tabs.widget(0)
    assert t0.color and t0.color.startswith("#")
    assert not w.tabs.tabBar().tabIcon(0).isNull()
    w.rename_tab(0, "我的标签")
    assert w.tabs.tabBar().tabText(0) == "我的标签"
    w.rename_tab(0, "")                                 # 空名恢复默认
    assert w.tabs.tabBar().tabText(0) == t0.combo.currentText()
    assert w.tabs.cornerWidget(Qt.TopRightCorner) is None   # 右侧加号已移除
    print("标签页随机配色 + 重命名 ✓")

    # === 查找窗模块弹出独立窗口（弹窗内编辑直接生效，关闭回到原位） ===
    sec = fdlg._split.widget(1)                         # 条件表格模块
    fdlg._popout(sec, "条件表格")
    assert fdlg._split.indexOf(sec) == -1
    _pop, pop_idx = fdlg._popouts[sec]
    fdlg.table.item(0, 1).setText("Z9")
    assert fdlg.row_strings()[0] == "Z9_Y2"
    fdlg.table.item(0, 1).setText("X1")
    fdlg._dock_back(sec)
    assert fdlg._split.indexOf(sec) == pop_idx
    print("模块弹出独立窗口 ✓")

    # === 查找窗口复用：关闭再打开内容保留 ===
    w.open_file_finder()
    d1 = w._finder_dlg
    d1.loc_list.addItem("D:/some_dir")
    d1.accept()                                         # 关闭（隐藏）
    assert d1.isHidden()
    w.open_file_finder()
    assert w._finder_dlg is d1
    assert d1.loc_list.count() == 1
    assert d1.loc_list.item(0).text() == "D:/some_dir"
    d1.close()
    print("查找窗口关闭后内容恢复 ✓")

    # === 拖入打开（含中文路径） ===
    from PyQt5.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
    from PyQt5.QtGui import QDragEnterEvent, QDropEvent
    cn = os.path.join(froot, "测试_中文 文件.s2p")
    shutil.copy(FILES[0], cn)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(cn)])
    ev = QDragEnterEvent(QPoint(10, 10), Qt.CopyAction, mime,
                         Qt.LeftButton, Qt.NoModifier)
    w.dragEnterEvent(ev)
    assert ev.isAccepted()
    n0 = len(w.networks)
    dev = QDropEvent(QPointF(10, 10), Qt.CopyAction, mime,
                     Qt.LeftButton, Qt.NoModifier)
    w.dropEvent(dev)
    assert len(w.networks) == n0 + 1
    assert any("测试_中文 文件" in p for p in w.networks)
    print("拖入打开（中文路径）✓")

    # 主窗口拖入文件夹：深度检索其中所有 SNP（含 deep 子目录）
    n0 = len(w.networks)
    mime_dir = QMimeData()
    mime_dir.setUrls([QUrl.fromLocalFile(os.path.join(froot, "a"))])
    dev_dir = QDropEvent(QPointF(10, 10), Qt.CopyAction, mime_dir,
                         Qt.LeftButton, Qt.NoModifier)
    w.dropEvent(dev_dir)
    assert dev_dir.isAccepted()
    assert len(w.networks) == n0 + 2    # a 下 2 个 + deep 1 个，其中
                                        # 20250102 前面查找已导入，去重
    print("主窗口拖入文件夹（深度检索）✓")

    # 查找窗口检索位置列表拖入（去重 / 非压缩包文件过滤）
    sub = os.path.join(froot, "a")
    mime_loc = QMimeData()
    mime_loc.setUrls([QUrl.fromLocalFile(sub),
                      QUrl.fromLocalFile(zpath),
                      QUrl.fromLocalFile(os.path.join(froot, "note.txt"))])
    n_loc = fdlg.loc_list.count()
    dev_loc = QDropEvent(QPointF(5, 5), Qt.CopyAction, mime_loc,
                         Qt.LeftButton, Qt.NoModifier)
    fdlg.loc_list.dropEvent(dev_loc)
    assert dev_loc.isAccepted()
    assert fdlg.loc_list.count() == n_loc + 1     # 只新增子文件夹
    print("查找窗口检索位置拖入 ✓")

    # === 状态栏进度条 ===
    assert w.progress.objectName() == "statusProgress"
    w.progress_begin(2, "测试")
    assert not w.progress.isHidden()
    w.progress_step(1)
    w.progress_end()
    assert w.progress.isHidden()
    print("状态栏进度条 ✓")

    # === 大批量 Excel：进度回调 + 填表性能（信号屏蔽批量写入） ===
    import time
    big = os.path.join(froot, "big.xlsx")
    wb = xlsxwriter.Workbook(big)
    wsx = wb.add_worksheet("S")
    wsx.write_row(0, 0, ["A列", "B列"])
    for i in range(3000):
        wsx.write_row(i + 1, 0, [f"K{i}", f"V{i}"])
    wb.close()
    calls = []
    bdata = finder.excel_read_columns([big], "S", ["A列", "B列"],
                                      lambda d, t: calls.append((d, t)))
    assert len(bdata["A列"]) == 3000 and calls[-1] == (1, 1)
    fdlg3 = FileFinderDialog(w)
    t_start = time.time()
    fdlg3._fill_columns(bdata)
    elapsed = time.time() - t_start
    assert elapsed < 20, f"填表耗时 {elapsed:.1f}s"
    assert fdlg3.table.rowCount() == 3000
    assert fdlg3.row_strings()[0] == "K0_V0"
    assert "3000" in fdlg3.lbl_count.text()
    fdlg3.close()
    print(f"大批量 Excel 导入性能（3000 行 {elapsed:.1f}s）✓")

    # === 降采样（LTTB）===
    import numpy as np
    import skrf as rf
    from snp_viewer.plot_canvas import _lttb
    xs = np.linspace(0, 100, 20001)
    ys = np.sin(xs) + np.exp(-((xs - 50) ** 2) / 2)
    xd, yd = _lttb(xs, ys, 2000)
    assert len(xd) == 2000
    assert xd[0] == xs[0] and xd[-1] == xs[-1]          # 首尾保留
    f_big = np.linspace(1e9, 10e9, 20001)
    s_big = np.zeros((len(f_big), 2, 2), dtype=complex)
    s_big[:, 1, 0] = np.sin(np.linspace(0, 30, len(f_big))) * 0.5
    w.networks["big"] = rf.Network(
        frequency=rf.Frequency.from_f(f_big, unit="Hz"), s=s_big, z0=50)
    c0.traces.append(Trace("big", "S21", "#123456"))
    c0.decimate = False
    c0.redraw()
    assert len(c0._line_artists[-1][1].get_xdata()) == 20001
    c0.decimate = True
    c0.redraw()
    assert len(c0._line_artists[-1][1].get_xdata()) == 2000
    c0.traces.pop()                                     # 还原现场
    c0.decimate = False
    c0.redraw()
    w.networks.pop("big")
    print("降采样（LTTB）✓")

    # === TDR 批量绘制进度条 + 结果缓存 ===
    c_tdr._tdr_cache.clear()
    c_tdr._disp_cache.clear()                   # 显示缓存也要清，否则直接命中
    c_tdr.redraw()
    assert c_tdr.progress_host is w                     # new_tab 已接线
    assert w.progress.isHidden()                        # begin/end 成对
    assert len(c_tdr._tdr_cache) == 2                   # 两条曲线均缓存
    assert len(c_tdr._disp_cache) == 2                  # 显示数据同样缓存
    print("TDR 进度条 + 缓存 ✓")

    # === 显示数据缓存：重复重绘不重复计算 ===
    c0._disp_cache.clear()
    c0.redraw()
    n_cache = len(c0._disp_cache)
    assert n_cache >= len(c0.visible_indices())
    c0.redraw()
    assert len(c0._disp_cache) == n_cache       # 二次重绘全部命中，无新增

    # === 悬停最近曲线（悬停信息提示的数据源） ===
    line0 = c0._line_artists[0][1]
    xd0, yd0 = line0.get_data()
    px, py = c0.ax.transData.transform((xd0[10], yd0[10]))
    ev = fake_ev(c0, float(xd0[10]), float(yd0[10]), x=float(px), y=float(py))
    best = c0._nearest_line(ev)
    assert best is not None and best[1] == c0._line_artists[0][0]
    assert best[0] ** 0.5 <= c0.PICK_TOL_PX
    far = c0._nearest_line(fake_ev(c0, 1e9, 1e9, x=10_000, y=10_000))
    assert far is None or far[0] ** 0.5 > c0.PICK_TOL_PX
    c0._invalidate_px()
    assert c0._px_cache is None
    print("显示缓存 + 悬停最近曲线 ✓")

    # === 自适应降采样：曲线多时单条点数自动摊薄 ===
    c0.decimate = True
    assert c0._eff_decimate_n(10) == c0.DECIMATE_N      # 少量曲线不摊薄
    assert c0._eff_decimate_n(120) == 1000              # 120k 预算 / 120 条
    c0.decimate = False
    assert c0._eff_decimate_n(120) == 0                 # 关闭后不抽稀
    c0.decimate = True                                  # 与默认勾选保持一致

    # === Wafer Bin Map ===
    from PyQt5.QtCore import QSettings
    from snp_viewer import wafermap
    from snp_viewer.wafermap import WaferMapWindow, parse_bin, read_wafer_data

    assert parse_bin("1") == (1, "")
    assert parse_bin("1:Pass") == (1, "Pass")           # Pass 也可带描述
    assert parse_bin("2:OpenShort") == (2, "OpenShort")
    assert parse_bin("3.0") == (3, "")
    assert parse_bin("abc") == (None, "")

    # 「文件」下拉菜单：打开/项目/管理/查找/Bin Map 集中 + 快捷键
    texts = [a.text() for a in w.file_menu.actions()]
    for key in ("打开文件", "打开项目", "保存项目", "文件管理", "文件查找",
                "Bin Map"):
        assert any(key in t for t in texts), key
    sc = {a.text(): a.shortcut().toString() for a in w.file_menu.actions()}
    assert sc[[t for t in texts if "文件查找" in t][0]] == "Ctrl+F"
    assert sc[[t for t in texts if "Bin Map" in t][0]] == "Ctrl+G"
    assert sc[[t for t in texts if "文件管理" in t][0]] == "Ctrl+M"
    assert w._sc_tab.key().toString() == "Tab"        # Tab 新建标签页
    assert w._sc_img.key().toString() == "Ctrl+S"     # 绘图区 Ctrl+S 存图
    assert not hasattr(w.left, "btn_add")             # 旧按钮行已移除
    assert not hasattr(w.left, "btn_remove")
    assert not hasattr(w.right, "btn_del_trace")
    print("文件下拉菜单 + 快捷键 ✓")

    # SNP 夹具：文件名含 LOT_WAFER_X_Y_时间
    wdir = os.path.join(froot, "wafer_snp")
    os.makedirs(wdir, exist_ok=True)
    for lot, waf, x, y, tail in (("L01", "W03", 10, 20, "20240101"),
                                 ("L01", "W03", 11, 20, "20240102"),
                                 ("L01", "W04", 5, 6, "20240101")):
        shutil.copy(FILES[0], os.path.join(
            wdir, f"DUT_{lot}_{waf}_{x}_{y}_{tail}.s2p"))

    # Excel 夹具：两个文件同名 Sheet 纵向拼接，BIN 含纯数字与 “数字:描述”
    def _mk_wafer_xlsx(path, rows):
        wb = xlsxwriter.Workbook(path)
        ws = wb.add_worksheet("BinData")
        ws.write_row(0, 0, ["LOT_ID", "WAFER", "PX", "PY", "BIN"])
        for i, row in enumerate(rows, 1):
            ws.write_row(i, 0, row)
        wb.close()
    wx1 = os.path.join(froot, "w1.xlsx")
    wx2 = os.path.join(froot, "w2.xlsx")
    _mk_wafer_xlsx(wx1, [["L01", "W03", 10, 20, "1:Pass"],
                         ["L01", "W03", 11, 20, "2:Fail"]])
    _mk_wafer_xlsx(wx2, [["L01", "W04", 5, 6, "1"],
                         ["L01", "W04", 7, 8, "3:Open"]])
    rmap = dict(zip(wafermap.ROLES, ["LOT_ID", "WAFER", "PX", "PY", "BIN"]))
    rows, skipped = read_wafer_data([wx1, wx2], ["BinData"], rmap)
    assert len(rows) == 4 and not skipped
    assert rows[0]["bin_num"] == 1 and rows[0]["bin_desc"] == "Pass"
    assert rows[1]["bin_num"] == 2 and rows[1]["bin_desc"] == "Fail"
    print("Wafer 数据读取（纵向拼接 / Bin 解析）✓")

    # 多进程（polars + 进程池）：6 个文件强制走池，结果与逐文件顺序执行一致
    from snp_viewer.excel_io import parallel_map, pool_probe, wafer_pair_rows
    many_x = [os.path.join(froot, f"wx_{i}.xlsx") for i in range(6)]
    for i, p in enumerate(many_x):
        _mk_wafer_xlsx(p, [["L02", f"W{i:02d}", 1, 2, "1:Pass"],
                           ["L02", f"W{i:02d}", 3, 4, f"{i + 2}:F{i}"]])
    rows_mp, sk_mp = read_wafer_data(many_x, ["BinData"], rmap)
    cols5 = [rmap[r] for r in wafermap.ROLES]
    rows_sq = []
    for p in many_x:
        r1, sk1 = wafer_pair_rows((p, "BinData", cols5))
        assert not sk1
        rows_sq.extend(r1)
    assert rows_mp == rows_sq and not sk_mp, "多进程读取结果与顺序执行不一致"
    # 进程池确实在子进程执行且结果保序
    probes = parallel_map(pool_probe, list(range(8)), min_tasks=1)
    assert [x for _pid, x in probes] == list(range(8)), "进程池结果错序"
    assert os.getpid() not in {pid for pid, _x in probes}, "未在子进程执行"
    print("多进程 Excel 读取（polars / 结果一致 / 保序）✓")

    # SNP 多进程解析：numpy 数组重建 Network 与直接加载逐点一致
    from snp_viewer.models import network_from_arrays, snp_to_arrays
    f0, s0, z00, nm0, err0 = snp_to_arrays(FILES[0])
    assert not err0
    nt_a = network_from_arrays(f0, s0, z00, nm0)
    nt_b = rf.Network(FILES[0])
    assert np.allclose(nt_a.f, nt_b.f) and np.allclose(nt_a.s, nt_b.s)
    assert np.allclose(nt_a.z0, nt_b.z0)
    print("SNP 多进程解析（数组重建一致）✓")

    # 多进程查找：多位置并行检索与单进程结果一致
    from snp_viewer.finder import search_hits, search_hits_parallel
    scan_dirs = []
    for i in range(3):
        d = os.path.join(froot, f"scan_{i}")
        os.makedirs(d, exist_ok=True)
        shutil.copy(FILES[0], os.path.join(d, f"PROBE_A{i}_2024010{i + 1}.s2p"))
        shutil.copy(FILES[1], os.path.join(d, f"PROBE_B{i}.s2p"))
        scan_dirs.append(d)
    g_seq = search_hits(scan_dirs, ["PROBE_A", "PROBE_B"])
    g_par = search_hits_parallel(scan_dirs, ["PROBE_A", "PROBE_B"])
    key = lambda g: {k: sorted(h.fs_path() for h in v) for k, v in g.items()}
    assert key(g_seq) == key(g_par), "多进程查找结果与单进程不一致"
    print("多进程查找（结果一致）✓")

    # 全局异常弹窗：风格同 splash，异常经钩子汇入同一弹窗，文本可滚动
    from snp_viewer import errbox
    errbox.install()
    try:
        raise ValueError("自检测试异常")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    app.processEvents()
    assert errbox._dialog is not None, "异常弹窗未弹出"
    assert "自检测试异常" in errbox._dialog.ed.toPlainText()
    errbox._dialog.append_text("RuntimeError: 连续异常")
    errbox._dialog.grab().save(os.path.join(SHOTS, "errbox.png"))
    errbox._dialog.close()
    app.processEvents()
    assert errbox._dialog is None, "弹窗关闭后未复位"
    print("全局异常弹窗 ✓")

    # 主窗口集成：文件菜单 + 实例复用
    w.open_wafer_map()
    wwin = w._wafer_win
    assert isinstance(wwin, WaferMapWindow)
    wwin.loc_list.addItem(wdir)
    wwin.xls_list.addItem(wx1)
    wwin.xls_list.addItem(wx2)
    wwin._read_sheets()
    assert wwin.sheet_list.count() == 1
    assert wwin.sheet_list.item(0).text() == "BinData"
    # 角色默认：QSettings 预置后读取列名自动选中
    qs = QSettings("SNP-Viewer", "WaferMap")
    for role, col in rmap.items():
        qs.setValue(f"role/{role}", col)
    wwin._read_columns()
    for role, col in rmap.items():
        assert wwin.pickers[role].selected() == col, role
    assert wafermap.SITE_ROLE in wwin.pickers          # SITE 可选角色列
    assert wwin.pickers[wafermap.SITE_ROLE].selected() == ""   # 默认不选
    wwin._read_data()
    assert len(wwin.rows) == 4 and len(wwin.groups) == 2
    assert all(r["site"] == "" for r in wwin.rows)     # 未选 SITE -> 无 site
    assert wwin.group_list.count() == 2
    assert wwin.bin_colors[1] == wafermap.PASS_COLOR
    assert wwin.cmb_y.currentIndex() == 1                 # Y 默认向下递增
    # Bin 配色表：数量/比例分列（两位小数），「数量/百分比」开关显隐统计列
    def _bin_text(tbl, num):
        for r in range(tbl.rowCount()):
            if tbl.item(r, 0).data(Qt.UserRole) == num:
                return " | ".join(tbl.item(r, c).text()
                                  for c in range(tbl.columnCount()))
        return ""
    assert wwin.bin_tbl.columnCount() == 6              # 无 site 时不加列
    t_b1 = _bin_text(wwin.bin_tbl, 1)                   # Bin1 = 2/4
    assert "| 2 | 50.00%" in t_b1, t_b1
    wwin.chk_bin_stats.setChecked(False)
    assert wwin.bin_tbl.isColumnHidden(3) and wwin.bin_tbl.isColumnHidden(5)
    wwin.chk_bin_stats.setChecked(True)
    assert not wwin.bin_tbl.isColumnHidden(3)
    qs.clear()                                          # 不污染环境
    print("Wafer 主窗口：Sheet/列名/角色默认/分组/Bin 统计 ✓")

    # 模块弹出独立窗口 + 角色框最小宽度（圆角显示完整）
    sec = wwin._split.widget(1)
    wwin._popout(sec, "Excel 文件与 Sheet")
    assert wwin._split.indexOf(sec) == -1
    _pop, pop_idx = wwin._popouts[sec]
    wwin._dock_back(sec)
    assert wwin._split.indexOf(sec) == pop_idx
    assert wwin.pickers["BIN"].minimumWidth() >= 140
    assert hasattr(wwin, "_sc_del_loc") and hasattr(wwin, "_sc_del_xls")
    print("Wafer 模块弹出 + 角色框尺寸 + 右键/Del 删除 ✓")

    # Map 窗口：绘制 + 点选/框选 + 方向
    wwin.open_map("L01", "W03")
    md = wwin._maps[("L01", "W03")]
    assert md.ax.images, "imshow 未绘制"

    def _ev(x, y, button=1, px=0, py=0):
        return SimpleNamespace(button=button, inaxes=md.ax,
                               xdata=x, ydata=y, x=px, y=py)
    md._on_press(_ev(10, 20))
    md._on_release(_ev(10, 20))
    assert md.selected == {(10, 20)}
    md._on_press(_ev(9.5, 19.5, px=100, py=100))        # 拖动 >6px = 框选
    md._on_motion(_ev(11.5, 20.5, px=150, py=150))
    md._on_release(_ev(11.5, 20.5, px=150, py=150))
    assert md.selected == {(10, 20), (11, 20)}          # 并集：点选不丢
    md._on_press(_ev(11, 20))                           # 再次点选 = 取消
    md._on_release(_ev(11, 20))
    assert md.selected == {(10, 20)}
    md._on_press(_ev(9.5, 19.5, px=100, py=100))        # 再次框选补回
    md._on_motion(_ev(11.5, 20.5, px=150, py=150))
    md._on_release(_ev(11.5, 20.5, px=150, py=150))
    assert md.selected == {(10, 20), (11, 20)}
    assert md.selected_strings() == ["L01_W03_10_20", "L01_W03_11_20"]
    # 悬浮显示 Bin 描述
    md._on_motion(_ev(11, 20))
    assert "Bin 2" in md.lbl_info.text() and "Fail" in md.lbl_info.text()
    md._on_motion(_ev(0.01, 0.01))
    # 右键框选放大（保持轴方向，Y 默认向下递增）
    md._on_press(_ev(9.6, 19.6, button=3, px=100, py=100))
    md._on_motion(_ev(10.6, 20.6, px=150, py=150))
    md._on_release(_ev(10.6, 20.6, button=3, px=150, py=150))
    assert md.ax.get_xlim() == (9.6, 10.6)
    assert md.ax.get_ylim() == (20.6, 19.6)
    md.refresh_plot()                                   # 复位视图
    x0, x1 = md.ax.get_xlim()
    y0, y1 = md.ax.get_ylim()
    assert y0 > y1                                      # 默认 Y 向下递增
    wwin.cmb_x.setCurrentIndex(1)                       # X 递增 ←
    assert md.ax.get_xlim() == (x1, x0)
    wwin.cmb_x.setCurrentIndex(0)
    assert md.ax.get_xlim() == (x0, x1)
    wwin.cmb_y.setCurrentIndex(0)                       # Y 递增 ↑
    assert md.ax.get_ylim() == (y1, y0)
    wwin.cmb_y.setCurrentIndex(1)
    assert md.ax.get_ylim() == (y0, y1)
    md.btn_clear.click()                                # 清除选择
    assert md.selected == set()
    md._on_press(_ev(10, 20))
    md._on_release(_ev(10, 20))
    md._on_press(_ev(11, 20))
    md._on_release(_ev(11, 20))
    assert md.selected == {(10, 20), (11, 20)}
    print("Wafer Map：点选/框选并集/放大/清除/方向 ✓")

    # 本片 Bin 表格面板：数量/比例分列（两位小数）/搜索/排序/单个与批量开关
    assert md.bin_tbl.rowCount() == 2                     # Bin 1 / Bin 2
    r2 = [r for r in range(md.bin_tbl.rowCount())
          if md.bin_tbl.item(r, 0).data(Qt.UserRole) == 2][0]
    assert md.bin_tbl.item(r2, 2).text() == "1"           # 失效数量
    assert md.bin_tbl.item(r2, 3).text() == "50.00%"      # 比例两位小数
    md.bin_tbl.item(r2, 0).setCheckState(Qt.Unchecked)    # 关闭 Bin 2
    assert md.hidden_bins == {2}
    r2 = [r for r in range(md.bin_tbl.rowCount())
          if md.bin_tbl.item(r, 0).data(Qt.UserRole) == 2][0]
    md.bin_tbl.item(r2, 0).setCheckState(Qt.Checked)
    assert md.hidden_bins == set()
    md._set_all_bins(False)                               # 全关
    assert md.hidden_bins == {1, 2}
    md._set_all_bins(True)                                # 全开
    assert md.hidden_bins == set()
    md.ed_bin_search.setText("Fail")                      # 搜索过滤
    assert md.bin_tbl.rowCount() == 1
    md.ed_bin_search.setText("")
    md.cmb_bin_sort.setCurrentIndex(1)                    # 按失效数量排序
    md.cmb_bin_sort.setCurrentIndex(0)
    # 晶格线开关（offscreen 下 tick 对象延迟到绘制时生成，验证 minor 定位器即可）
    from matplotlib.ticker import FixedLocator
    md.chk_grid.setChecked(True)
    assert isinstance(md.ax.xaxis.get_minor_locator(), FixedLocator)
    assert isinstance(md.ax.yaxis.get_minor_locator(), FixedLocator)
    md.chk_grid.setChecked(False)
    assert not isinstance(md.ax.xaxis.get_minor_locator(), FixedLocator)
    print("Bin 列表面板（搜索/排序/开关）+ 晶格线 ✓")

    # Map 正方形（X/Y 等比例）+ die 反比 + 选点表格 + Wafer ID 长度补齐
    assert md.ax.get_aspect() == 1.0                    # imshow aspect="equal"
    md.chk_daspect.setChecked(True)                     # die 按 X/Y 数量反比
    assert md.ax.get_aspect() == 2.0                    # nx/ny = 2/1，格子 1:2 竖长
    md.chk_daspect.setChecked(False)
    assert md.ax.get_aspect() == 1.0
    assert md.sel_table.rowCount() == 2                 # 选点表格随选择同步
    assert md.sel_table.item(0, 4).text() == "L01_W03_10_20"
    assert md.sel_table.item(1, 4).text() == "L01_W03_11_20"
    rows_pad = [dict(lot="L9", wafer="2", x=3, y=5, bin_num=2, bin_desc="Open")]
    mpad = wafermap.WaferMapDialog(wwin, "L9", "2", rows_pad)
    mpad.selected = {(3, 5)}
    mpad._refresh_sel_table()
    assert mpad.chk_wpad.isChecked()                    # 补齐默认勾选
    assert mpad.spin_wpad.isEnabled()
    assert mpad.selected_strings() == ["L9_02_3_5"]     # 默认补成 2 位
    assert mpad.sel_table.item(0, 4).text() == "L9_02_3_5"
    mpad.chk_wpad.setChecked(False)                     # 关闭补齐
    assert not mpad.spin_wpad.isEnabled()
    assert mpad.selected_strings() == ["L9_2_3_5"]
    mpad.chk_wpad.setChecked(True)
    mpad.spin_wpad.setValue(4)
    assert mpad.selected_strings() == ["L9_0002_3_5"]
    mpad.chk_wpad.setChecked(False)
    assert mpad.selected_strings() == ["L9_2_3_5"]
    mpad.close()
    print("Map 正方形 + die 反比 + 选点表格 + Wafer ID 补齐 ✓")

    # 查找并导入：Pass 绿色 + Bin 号标注 + 描述悬浮提示
    w.tabs.setCurrentIndex(0)
    canvas = w.current_canvas()
    n0 = len(w.networks)
    md._do_import()
    md._worker.wait(30000)          # 后台扫描线程结束
    app.processEvents()             # 投递查找完成信号 -> 解压并导入
    assert len(w.networks) == n0 + 2
    tr1 = [t for t in canvas.traces
           if "DUT_L01_W03_10_20" in t.file][0]
    tr2 = [t for t in canvas.traces
           if "DUT_L01_W03_11_20" in t.file][0]
    assert tr1.color == "#107c10" and "Bin1" in tr1.name
    assert tr1.tooltip == "Bin 1: Pass"                 # 1:Pass 也算 Pass
    assert "Bin2" in tr2.name and tr2.tooltip == "Bin 2: Fail"
    assert canvas._has_tooltips
    print("Wafer 导入：绿色 Pass / Bin 标注 / 悬浮提示 ✓")

    # 截图 + 关闭重开：Map 实例与选中标记都保留
    wwin.show()
    md.show()
    app.processEvents()
    wwin.grab().save(os.path.join(SHOTS, "wafermap.png"))
    md.grab().save(os.path.join(SHOTS, "wafermap_map.png"))
    md.close()
    assert md.isHidden()
    wwin.open_map("L01", "W03")
    assert wwin._maps[("L01", "W03")] is md
    assert md.selected == {(10, 20), (11, 20)}
    md.hide()
    wwin.accept()
    assert wwin.isHidden()
    w.open_wafer_map()
    assert w._wafer_win is wwin and len(wwin.rows) == 4
    wwin.close()
    print("Wafer 窗口关闭后重开数据保留 ✓")

    # 批量打开 + 复位视图保留选择 + 导出网页
    wwin.group_list.selectAll()
    wwin._open_map_selected()
    assert set(wwin._maps) == {("L01", "W03"), ("L01", "W04")}
    md._on_press(_ev(9.6, 19.6, button=3, px=100, py=100))
    md._on_motion(_ev(10.6, 20.6, px=150, py=150))
    md._on_release(_ev(10.6, 20.6, button=3, px=150, py=150))
    assert md.ax.get_xlim() == (9.6, 10.6)
    md.btn_reset.click()                                # 复位视图
    assert md.ax.get_xlim() == (9.5, 11.5)
    assert md.selected == {(10, 20), (11, 20)}          # 选择不丢
    from snp_viewer.wafermap import write_maps_html
    out = os.path.join(froot, "maps.html")
    sels = {k: d.selected for k, d in wwin._maps.items()}
    n = write_maps_html(out, wwin.groups, wwin.bin_colors, sels)
    assert n == 2
    txt = open(out, encoding="utf-8").read()
    assert "LOT L01" in txt and "Bin 2" in txt and "Fail" in txt
    assert "#e81123" in txt                             # 选中 Die 红框
    assert "叠图" in txt and "全关" in txt and "全开" in txt
    assert '"maps"' in txt and "renderOverlay" in txt   # 交互脚本与数据
    assert "切换" in txt and "展开" in txt              # 视图模式
    assert "c.tips.join('\\n')" in txt                  # JS 换行转义保留
    assert "binSearch" in txt and "toFixed(1)" in txt   # 搜索框 + 百分比
    assert "compact" in txt and "legendScope" in txt    # 超长优化 + 当前片
    assert "toggleGrid" in txt and "晶格线" in txt       # 晶格线开关
    assert "sortBins" in txt and "按失效数量" in txt      # Bin 列表排序
    assert 'y="0"' in txt                               # Y 向下递增（首行在顶部）
    print("批量打开 / 复位保留选择 / 导出网页 ✓")

    # === 复测视图 / 复测回来率 / 整列缺失留空 ===
    wx3 = os.path.join(froot, "w3.xlsx")
    _mk_wafer_xlsx(wx3, [["L02", "W01", 1, 1, "2:Open"],
                         ["L02", "W01", 2, 1, "3:Short"],
                         ["L02", "W01", 3, 1, "1:Pass"],
                         ["L02", "W01", 4, 1, "2:Open"],
                         ["L02", "W01", 6, 1, "1:Pass"],   # x=5 整列缺失
                         ["L02", "W01", 1, 1, "1:Pass"],   # 复测：Fail→Pass
                         ["L02", "W01", 4, 1, "2:Open"]])  # 复测：仍 Fail
    rows3, _sk3 = read_wafer_data([wx3], ["BinData"], rmap)
    assert len(rows3) == 7
    wwin2 = WaferMapWindow(w)
    wwin2.rows = rows3
    for r in rows3:
        wwin2.groups.setdefault((r["lot"], r["wafer"]), []).append(r)
    wwin2._refresh_groups()
    wwin2._refresh_bins()
    # 主窗口 Bin 表格：复测回来数量与比例（5 die，bin2 复测回来 1 个 = 20.00%）
    t_b2 = _bin_text(wwin2.bin_tbl, 2)
    assert "| 1 | 20.00%" in t_b2, t_b2
    wwin2.cmb_bin_sort.setCurrentIndex(2)               # 按复测回来率排序
    wwin2.cmb_bin_sort.setCurrentIndex(0)
    wwin2.open_map("L02", "W01")
    md2 = wwin2._maps[("L02", "W01")]
    assert md2.has_retest and md2.cmb_view.isEnabled()
    assert md2._rec == {(1, 1): 2}                      # 仅 (1,1) Fail→Pass
    # 缺失留空：x∈{1,2,3,4,6} -> 栅格宽 6（x=5 列留空）
    bins3 = sorted(wwin2.bin_colors)
    arr = md2.ax.images[0].get_array()
    assert arr.shape == (1, 6), arr.shape
    assert np.ma.is_masked(arr[0, 4])                   # x=5 空白
    # 默认复测前视图：(1,1) 显示首次测试 bin2
    assert arr[0, 0] == bins3.index(2)
    # 复测后视图：(1,1) -> bin1
    md2.cmb_view.setCurrentIndex(1)
    arr = md2.ax.images[0].get_array()
    assert arr[0, 0] == bins3.index(1)
    # 复测恢复视图：(1,1) 按复测前 bin2 着色，其余 die 灰色
    md2.cmb_view.setCurrentIndex(2)
    arr = md2.ax.images[0].get_array()
    assert arr[0, 0] == bins3.index(2)
    assert arr[0, 1] == len(bins3)                      # (2,1) 灰色
    assert arr[0, 5] == len(bins3)                      # (6,1) 灰色
    tip = md2._tip_for((1, 1))
    assert "复测恢复" in tip and "Bin 2" in tip and "Bin 1" in tip
    assert "非复测恢复" in md2._tip_for((2, 1))
    # 本片 Bin 表格：复测回来数量/比例 + 排序
    t_p2 = _bin_text(md2.bin_tbl, 2)
    assert "| 1 | 20.00%" in t_p2, t_p2
    md2.cmb_bin_sort.setCurrentIndex(2)
    md2.cmb_bin_sort.setCurrentIndex(0)
    md2.cmb_view.setCurrentIndex(0)                     # 还原复测前视图
    # 导出网页：复测视图切换 + 回来率 + 排序
    out2 = os.path.join(froot, "maps_retest.html")
    n2 = write_maps_html(out2, wwin2.groups, wwin2.bin_colors)
    assert n2 == 1
    txt2 = open(out2, encoding="utf-8").read()
    assert '"retest": true' in txt2 and 'data-r="2"' in txt2
    assert "复测后" in txt2 and "复测前" in txt2 and "复测恢复" in txt2
    assert "按复测回来率" in txt2 and "回来率" in txt2
    assert "effRows" in txt2 and "setView" in txt2
    md2.close()
    wwin2.close()
    print("复测视图 / 复测回来率 / 整列缺失留空 ✓")

    # === SITE 角色列：每 site 的 Bin 比例 / 复测回来比例 ===
    def _mk_wafer_site_xlsx(path, rows):
        wb = xlsxwriter.Workbook(path)
        ws = wb.add_worksheet("BinData")
        ws.write_row(0, 0, ["LOT_ID", "WAFER", "PX", "PY", "BIN", "SITE"])
        for i, row in enumerate(rows, 1):
            ws.write_row(i, 0, row)
        wb.close()
    wx4 = os.path.join(froot, "w4.xlsx")
    _mk_wafer_site_xlsx(wx4, [["L03", "W01", 1, 1, "2:Open", 1],
                              ["L03", "W01", 2, 1, "1:Pass", 1],
                              ["L03", "W01", 3, 1, "3:Short", 2],
                              ["L03", "W01", 4, 1, "1:Pass", 2],
                              ["L03", "W01", 1, 1, "1:Pass", 1],  # 复测回来
                              ["L03", "W01", 3, 1, "1:Pass", 2]])  # 复测回来
    rmap_s = dict(rmap)
    rmap_s["SITE"] = "SITE"
    rows4, sk4 = read_wafer_data([wx4], ["BinData"], rmap_s)
    assert not sk4 and len(rows4) == 6
    assert [r["site"] for r in rows4] == ["1", "1", "2", "2", "1", "2"]
    # Sheet 无 SITE 列：不跳过，行 site 为 ''
    rows_ns, sk_ns = read_wafer_data([wx1], ["BinData"], rmap_s)
    assert not sk_ns and all(r["site"] == "" for r in rows_ns)
    # site 排序：数字按数值
    assert wafermap.site_columns(
        [dict(site="10"), dict(site="2"), dict(site=""), dict(site="A")]
    ) == ["2", "10", "A"]
    wwin3 = WaferMapWindow(w)
    wwin3.rows = rows4
    for r in rows4:
        wwin3.groups.setdefault((r["lot"], r["wafer"]), []).append(r)
    wwin3._refresh_groups()
    wwin3._refresh_bins()
    # 表头：6 个基础列 + 每个 site 两列（比例 / 复测回来比例）
    hdr = [wwin3.bin_tbl.horizontalHeaderItem(c).text()
           for c in range(wwin3.bin_tbl.columnCount())]
    assert hdr[6:] == ["Site 1 比例", "Site 1 复测回来比例",
                       "Site 2 比例", "Site 2 复测回来比例"], hdr
    # Bin2：整体 1/6=16.67%，回来 1/4=25.00%；site1 1/3=33.33%、回来 1/2=50.00%
    t_b2 = _bin_text(wwin3.bin_tbl, 2)
    assert "| 1 | 16.67% | 1 | 25.00% | 33.33% | 50.00% | 0.00% | 0.00%" \
        in t_b2, t_b2
    # Bin3：site2 1/3=33.33%、回来 1/2=50.00%
    t_b3 = _bin_text(wwin3.bin_tbl, 3)
    assert "| 0.00% | 0.00% | 33.33% | 50.00%" in t_b3, t_b3
    # 「数量/百分比」开关连同 site 统计列一起显隐
    wwin3.chk_bin_stats.setChecked(False)
    assert wwin3.bin_tbl.isColumnHidden(9)
    wwin3.chk_bin_stats.setChecked(True)
    assert not wwin3.bin_tbl.isColumnHidden(9)
    # Map 窗口本片 Bin 表：同样的 site 分列；复测后视图只统计末次测试
    wwin3.open_map("L03", "W01")
    md3 = wwin3._maps[("L03", "W01")]
    assert md3.bin_tbl.columnCount() == 10
    t_p2 = _bin_text(md3.bin_tbl, 2)        # 复测前视图：site1 1/2=50.00%
    assert "| 50.00% | 50.00% | 0.00% | 0.00%" in t_p2, t_p2
    md3.cmb_view.setCurrentIndex(1)                     # 复测后视图
    assert md3.bin_tbl.rowCount() == 1                  # 末次全部 Pass
    t_p1 = _bin_text(md3.bin_tbl, 1)
    assert "| 4 | 100.00% | 0 | 0.00% | 100.00% | 0.00% | 100.00% | 0.00%" \
        in t_p1, t_p1
    md3.cmb_view.setCurrentIndex(2)                     # 复测恢复视图
    t_r2 = _bin_text(md3.bin_tbl, 2)                    # 恢复 die 全在 site1
    assert "| 100.00% | 50.00% | 0.00% | 0.00%" in t_r2, t_r2
    md3.cmb_view.setCurrentIndex(0)
    md3.close()
    wwin3.close()
    print("SITE 角色列 / 每 site Bin 比例与复测回来比例 ✓")

    for d in wwin._maps.values():
        d.hide()
    wwin.close()

    # SNP 文件列表：右键/Del 删除选中（批量删除只重绘一次）
    n0 = len(w.networks)
    w.left.file_list.clearSelection()
    w.left.file_list.item(0).setSelected(True)
    w.left.file_list.item(1).setSelected(True)
    assert len(w.left.selected_paths()) == 2
    w.remove_selected_files()
    assert len(w.networks) == n0 - 2
    print("SNP 文件列表右键/Del 批量删除 ✓")

    # === 性能优化项 ===
    # 多曲线（>LC_MIN_LINES）走 LineCollection 批量渲染 + 向量化拾取
    from snp_viewer.models import make_param_names
    from snp_viewer.plot_canvas import PlotCanvas as _PC
    tab_lc = w.new_tab()
    c_lc = tab_lc.canvas
    avail = [f for f in FILES if f in w.networks]
    pairs = [(f, p) for f in avail
             for p in make_param_names(w.networks[f].nports)]
    while len(c_lc.traces) <= _PC.LC_MIN_LINES + 5:
        for f, p in pairs:
            c_lc.traces.append(Trace(f, p, "#0067c0"))
    n_tr = len(c_lc.traces)
    c_lc.redraw()
    assert c_lc._lc is not None and not c_lc._line_artists
    assert len(c_lc._lc_traces) == n_tr            # demo 文件参数全部有效
    # 图例走代理句柄且按上限截断
    leg = c_lc.ax.get_legend()
    assert leg is not None
    assert len(leg.get_lines()) <= _PC.LEGEND_BEST_MAX + 1
    # 向量化最近点查找：精确命中某段上的点
    x_lc, y_lc = c_lc._lc_xy[0]
    jmid = len(x_lc) // 2
    px, py = c_lc.ax.transData.transform((x_lc[jmid], y_lc[jmid]))
    ev_lc = fake_ev(c_lc, float(x_lc[jmid]), float(y_lc[jmid]),
                    x=float(px), y=float(py))
    best = c_lc._nearest_line(ev_lc)
    assert best is not None and best[1] == c_lc._lc_traces[0]
    assert best[2] == jmid and best[3] is None     # LC 模式无独立 Line2D
    x_pt, y_pt = c_lc._point_data(best[1], best[2], best[3])
    assert abs(x_pt - x_lc[jmid]) < 1e-9 and abs(y_pt - y_lc[jmid]) < 1e-9
    # LC 模式下点击添加标记（曲线序号与数据坐标正确）
    c_lc._add_marker_near(ev_lc)
    assert len(c_lc.markers) == 1
    assert c_lc.markers[0]["trace"] == best[1]
    assert abs(c_lc.markers[0]["x"] - x_lc[jmid]) < 1e-9
    # 减到阈值以下回到 Line2D 模式
    c_lc.traces = c_lc.traces[:4]
    c_lc.markers.clear()
    c_lc.redraw()
    assert c_lc._lc is None and len(c_lc._line_artists) == 4
    w.close_tab(w.tabs.indexOf(tab_lc))
    print("LineCollection 批量渲染 + 向量化拾取 ✓")

    # 压缩包索引缓存：同一 zip 二次查找结果一致（走缓存不重复解析）
    finder._ARCHIVE_CACHE.clear()
    ga = search_hits([zpath], strings)
    assert os.path.abspath(zpath) in finder._ARCHIVE_CACHE
    gb = search_hits([zpath], strings)
    assert [h.name for h in ga["X1_Y2"]] == [h.name for h in gb["X1_Y2"]]
    assert len(gb["X1_Y2"]) == 1
    print("压缩包索引缓存 ✓")

    # 加载句柄缓存：从同一 zip 直读两个成员（句柄复用、内容一致）
    b1 = finder.read_member_bytes(zpath, "inner/DUT_X1_Y2_20230601.s2p")
    b2 = finder.read_member_bytes(zpath, "DUT_X5_Y6.s2p")
    assert b1 == b2 == open(FILES[0], "rb").read()
    assert any(k[0] == os.path.abspath(zpath)
               for k in finder._READ_HANDLES)
    print("压缩包加载句柄缓存 ✓")

    # 7z 批量解压：一次会话取全部成员
    h7 = groups["X7_Y8"][0]
    got7 = ext.extract_7z_batch([h7])
    assert os.path.exists(got7[(h7.container, h7.member)])
    print("7z 批量解压 ✓")

    # SNP 文件大批量删除：部分删除（重建剩余项）+ 全选删除（clear 快路径）
    tmp_many = os.path.join(froot, "many_snp")
    os.makedirs(tmp_many, exist_ok=True)
    many = []
    for k in range(30):
        dst = os.path.join(tmp_many, f"many_{k:03d}.s2p")
        shutil.copy2(FILES[0], dst)
        many.append(os.path.abspath(dst))
    n_before = len(w.networks)
    w.add_file_paths(many)
    assert len(w.networks) == n_before + 30
    many_set = set(many)
    for i in range(w.left.file_list.count()):
        it = w.left.file_list.item(i)
        it.setSelected(it.data(Qt.UserRole) in many_set)
    w.remove_selected_files()
    assert len(w.networks) == n_before
    assert not any(w.left.file_list.item(i).data(Qt.UserRole) in many_set
                   for i in range(w.left.file_list.count()))
    # 全选删除用独立窗口验证（避免清空主窗口影响后续截图）
    w2 = MainWindow()
    w2.add_file_paths(many)
    w2.left.file_list.selectAll()
    w2.remove_selected_files()
    assert len(w2.networks) == 0 and w2.left.file_list.count() == 0
    w2.deleteLater()
    print("SNP 文件大批量/全选删除 ✓")

    # Bin 排序方向：默认降序，可切升序（排序键不变，方向可选）
    w.open_wafer_map()
    wbin = w._wafer_win
    wbin.cmb_bin_dir.setCurrentIndex(0)
    wbin._refresh_bins()
    ord_desc = [wbin.bin_tbl.item(i, 0).data(Qt.UserRole)
                for i in range(wbin.bin_tbl.rowCount())]
    assert ord_desc == sorted(ord_desc, reverse=True)
    wbin.cmb_bin_dir.setCurrentIndex(1)             # 升序（切换即刷新）
    ord_asc = [wbin.bin_tbl.item(i, 0).data(Qt.UserRole)
               for i in range(wbin.bin_tbl.rowCount())]
    assert ord_asc == sorted(ord_asc)
    wbin.cmb_bin_dir.setCurrentIndex(0)             # 还原默认降序
    assert "toggleSortDir" in txt2 and "降序" in txt2
    print("Bin 列表升/降序 ✓")

    # --- 截图 ---
    w.show()
    for i in range(w.tabs.count()):
        w.tabs.setCurrentIndex(i)
        app.processEvents()
        w.grab().save(os.path.join(SHOTS, f"tab{i}.png"))
    w.tabs.setCurrentIndex(0)
    for j, name in ((1, "markers"), (2, "constlines")):
        w.right.setCurrentIndex(j)
        app.processEvents()
        w.grab().save(os.path.join(SHOTS, f"right_{name}.png"))
    # 侧栏收起状态 + 弹窗样式
    w.right.setCurrentIndex(0)
    w.sidebar.set_collapsed(True)
    w._on_sidebar_toggled(True)
    app.processEvents()
    w.grab().save(os.path.join(SHOTS, "sidebar_collapsed.png"))
    w.sidebar.set_collapsed(False)
    w._on_sidebar_toggled(False)
    app.processEvents()
    fdlg2 = FileManagerDialog(w, entries)
    fdlg2.show()
    app.processEvents()
    fdlg2.grab().save(os.path.join(SHOTS, "file_manager.png"))
    fdlg2.close()
    pdlg = ParamSelectDialog(w, states, 5)
    pdlg.show()
    app.processEvents()
    pdlg.grab().save(os.path.join(SHOTS, "param_dialog.png"))
    pdlg.close()
    fdlg.show()
    app.processEvents()
    fdlg.grab().save(os.path.join(SHOTS, "finder.png"))
    fdlg.close()
    print("截图已保存到", SHOTS)
    print("SELFTEST OK")


if __name__ == "__main__":
    main()
