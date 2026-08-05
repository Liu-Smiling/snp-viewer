"""Umap 色阶图 + 导出网页 Die 反比开关的离屏冒烟测试。

用法: PYTHONIOENCODING=utf-8 .venv/Scripts/python scripts/smoke_umap.py
覆盖：
- UmapWindow 用 demo excel 走完整链路：读取 Sheet -> 读取列名 ->
  参数列（GAIN/NF/PAE）列出与多选 -> 读取数据分组 -> 打开 UmapDialog；
- UmapDialog：切换参数列重绘、统一/单独范围、中位值±Nσ、离散色阶、
  选点表格弹出/嵌回、窗口关闭隐藏、模拟选中 die 的匹配串；
- write_maps_html：die_aspect 开关写入 HTML，SVG data 属性/缩放因子正确，
  且不带参数调用保持向后兼容。
"""
import os
import re
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# offscreen 平台默认找不到字体导致控件文字不渲染，指向系统字体目录
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from snp_viewer.umap import UmapWindow  # noqa: E402
from snp_viewer.wafermap import write_maps_html  # noqa: E402

XLSX = os.path.join(ROOT, "demo_data", "wafermap", "wafer_bins.xlsx")

_checks = 0


def ok(cond, msg):
    global _checks
    _checks += 1
    if not cond:
        raise AssertionError(msg)
    print(f"  ok: {msg}")


def select_role(win, role, col):
    pk = win.pickers[role]
    for i in range(pk.list.count()):
        if pk.list.item(i).text() == col:
            pk.list.setCurrentRow(i)
            return
    raise AssertionError(f"角色列 {col} 未找到")


def main():
    app = QApplication.instance() or QApplication(sys.argv)

    # ---------- Umap 窗口完整链路 ----------
    print("[Umap 窗口]")
    win = UmapWindow()
    win.add_excel_files([XLSX])
    win._read_sheets()
    ok("BinData" in win.checked_sheets(), "Sheet BinData 已列出并勾选")
    win._read_columns()
    for role, col in (("LOT ID", "LOT_ID"), ("WAFER ID", "WAFER"),
                      ("DIE X", "DIE_X"), ("DIE Y", "DIE_Y")):
        select_role(win, role, col)
    plist = [win.param_list.item(i).text()
             for i in range(win.param_list.count())]
    ok(all(c in plist for c in ("GAIN", "NF", "PAE")),
       f"参数列列出 GAIN/NF/PAE（实际: {plist}）")
    ok("LOT_ID" not in plist and "WAFER" not in plist,
       "非数值列不在参数列候选中")
    ok("DIE_X" not in win.checked_params()
       and "DIE_Y" not in win.checked_params(),
       "与角色列同名的参数在读取时被排除")
    # 参数列搜索：过滤显示，全选/全不选只作用于可见项
    win.ed_param.setText("nf")
    vis = [win.param_list.item(i).text()
           for i in range(win.param_list.count())
           if not win.param_list.item(i).isHidden()]
    ok(vis == ["NF"], f"搜索 nf 只显示 NF（实际 {vis}）")
    win._check_params(False)
    ok("NF" not in win.checked_params() and "GAIN" in win.checked_params(),
       "搜索状态下全不选只作用于可见项")
    win._check_params(True)
    win.ed_param.setText("")
    # 多选：取消 NF，确认 checked_params 跟随
    for i in range(win.param_list.count()):
        if win.param_list.item(i).text() == "NF":
            win.param_list.item(i).setCheckState(Qt.Unchecked)
    ok("NF" not in win.checked_params(), "取消勾选后 NF 不在 checked_params")
    for i in range(win.param_list.count()):
        t = win.param_list.item(i).text()
        if t == "NF":
            win.param_list.item(i).setCheckState(Qt.Checked)
        elif t == "BIN":                    # BIN 列虽含数字，本测试不绘制
            win.param_list.item(i).setCheckState(Qt.Unchecked)
    win._read_data()
    ok(len(win.groups) == 2, f"按 (LOT, WAFER) 分出 2 组（实际 {len(win.groups)}）")
    ok(win.param_cols == ["GAIN", "NF", "PAE"],
       f"param_cols 记录勾选参数（实际 {win.param_cols}）")
    r0 = win.rows[0]
    ok(set(r0["params"]) == {"GAIN", "NF", "PAE"}
       and all(isinstance(v, float) for v in r0["params"].values()),
       "数据行带 3 个 float 参数值")

    # ---------- UmapDialog ----------
    print("[UmapDialog]")
    win.open_map("L01", "W01")
    dlg = win._maps[("L01", "W01")]
    ok([dlg.cmb_pcol.itemText(i) for i in range(dlg.cmb_pcol.count())]
       == ["GAIN", "NF", "PAE"], "对话框参数下拉列出多选参数")
    ok(dlg._cbar is not None, "colorbar 已创建")
    vmin0 = dlg._auto_range()
    dlg.cmb_pcol.setCurrentIndex(1)         # 切到 NF，触发重绘
    ok(dlg.cur_param() == "NF", "切换参数列为 NF")
    ok(dlg._auto_range() != vmin0, "自动范围随参数切换更新")
    # 统一范围：默认勾选「统一范围」，本地范围条禁用，跟随主窗口设置
    ok(dlg.chk_follow.isChecked() and not dlg.range_bar.isEnabled(),
       "默认跟随统一范围（本地范围条禁用）")
    win.range_spec = {"mode": "manual", "nsigma": 3.0,
                      "vmin": 1.0, "vmax": 2.5, "levels": 0}
    win._refresh_maps()
    im = [a for a in dlg.ax.get_images()][0]
    ok(im.norm.vmin == 1.0 and im.norm.vmax == 2.5,
       f"统一手动范围应用到跟随的 Map（实际 {im.norm.vmin}/{im.norm.vmax}）")
    # 单独调整：取消「统一范围」后本地范围条生效并覆盖统一设置
    dlg.chk_follow.setChecked(False)
    ok(dlg.range_bar.isEnabled(), "取消统一后本地范围条可用")
    dlg.range_bar.cmb_mode.setCurrentIndex(2)       # 手动范围
    dlg.range_bar.spin_vmin.setValue(0.0)
    dlg.range_bar.spin_vmax.setValue(9.0)
    dlg.range_bar.btn_apply.click()
    im = [a for a in dlg.ax.get_images()][0]
    ok(im.norm.vmin == 0.0 and im.norm.vmax == 9.0,
       f"单独调整覆盖统一范围（实际 {im.norm.vmin}/{im.norm.vmax}）")
    # 中位值±Nσ：与手算一致（当前参数为 NF）
    dlg.range_bar.cmb_mode.setCurrentIndex(1)       # 中位值±Nσ（立即生效）
    import numpy as np
    vals = np.array([r["params"]["NF"] for r in dlg.rows], dtype=float)
    med, sd = float(np.median(vals)), float(vals.std())
    lo, hi, lv = dlg._resolve_range()
    ok(abs(lo - (med - 3 * sd)) < 1e-9 and abs(hi - (med + 3 * sd)) < 1e-9
       and lv == 0, f"中位值±3σ 范围 {lo:.4g}/{hi:.4g} 与手算一致")
    # 离散色阶：levels=5 -> BoundaryNorm 6 条边界 + 5 色重采样色图
    dlg.range_bar.spin_levels.setValue(5)
    im = [a for a in dlg.ax.get_images()][0]
    from matplotlib.colors import BoundaryNorm
    ok(isinstance(im.norm, BoundaryNorm)
       and len(im.norm.boundaries) == 6 and im.cmap.N == 5,
       "色阶数 5 -> BoundaryNorm 6 条边界、色图 5 色")
    ok(dlg._cbar is not None, "离散色阶下 colorbar 正常")
    # 回默认：连续 + 自动 + 跟随统一
    dlg.range_bar.spin_levels.setValue(0)
    dlg.range_bar.cmb_mode.setCurrentIndex(0)
    dlg.chk_follow.setChecked(True)
    win.range_spec = {"mode": "auto", "nsigma": 3.0,
                      "vmin": 0.0, "vmax": 1.0, "levels": 0}
    win._refresh_maps()
    im = [a for a in dlg.ax.get_images()][0]
    from matplotlib.colors import Normalize
    ok(isinstance(im.norm, Normalize), "恢复自动连续范围")
    # Ctrl+C 复制图像到剪贴板
    from PyQt5.QtGui import QGuiApplication
    dlg._copy_image()
    ok(not QGuiApplication.clipboard().pixmap().isNull(),
       "Ctrl+C 复制 Map 图像到剪贴板")
    # Map + colorbar 整体居中
    pos = dlg.ax.get_position()
    cpos = dlg._cbar.ax.get_position()
    cx = (pos.x0 + cpos.x1) / 2
    cy = (min(pos.y0, cpos.y0) + max(pos.y1, cpos.y1)) / 2
    ok(abs(cx - 0.5) < 0.02 and abs(cy - 0.5) < 0.02,
       f"Map + colorbar 整体居中（中心 {cx:.3f}, {cy:.3f}）")
    # 窗口尺寸变化后重新排版仍居中（最大化/拖分栏场景）
    dlg.resize(1600, 720)
    app.processEvents()
    dlg._relayout_draw()
    app.processEvents()
    pos = dlg.ax.get_position()
    cpos = dlg._cbar.ax.get_position()
    cx = (pos.x0 + cpos.x1) / 2
    cy = (min(pos.y0, cpos.y0) + max(pos.y1, cpos.y1)) / 2
    ok(abs(cx - 0.5) < 0.02 and abs(cy - 0.5) < 0.02,
       f"窗口拉宽后 Map 仍居中（中心 {cx:.3f}, {cy:.3f}）")
    dlg._on_fig_resize(None)
    ok(dlg._resize_timer.isActive(), "resize 事件触发防抖重排定时器")
    dlg._resize_timer.stop()
    # 模拟选中 die -> 匹配串
    k = next(iter(dlg.die_at))
    dlg.selected.add(k)
    dlg._update_sel_overlay()
    expect = f"L01_W01_{k[0]}_{k[1]}"
    ok(dlg._match_str(k) == expect,
       f"匹配串 {dlg._match_str(k)} == {expect}")
    ok(dlg.selected_strings() == [expect], "selected_strings 去重保序")
    ok(dlg.sel_table.rowCount() == 1
       and dlg.sel_table.item(0, 4).text() == expect,
       "选点表格含匹配串列")
    # 选点表格弹出为独立窗口，关闭后自动嵌回原位
    dlg._popout_table()
    ok(dlg._tbl_pop is not None and dlg.sel_table.maximumHeight() > 1000,
       "选点表格弹出为独立窗口（表格占满弹窗）")
    pop = dlg._tbl_pop[0]
    ok(pop.isVisible() and dlg._tbl_sec.parentWidget() is pop,
       "表格容器移入弹窗")
    pop.close()
    ok(dlg._tbl_pop is None
       and dlg.sel_table.maximumHeight() == 130
       and dlg._tbl_sec.parentWidget() is dlg,
       "弹窗关闭后表格自动嵌回原位")
    # 关闭修复：Map 窗口可关闭（隐藏保留实例），重新打开状态还在
    dlg.close()
    ok(not dlg.isVisible() and win._maps[("L01", "W01")] is dlg,
       "Umap 窗口可正常关闭（隐藏且实例保留）")
    dlg.show()
    ok(dlg.isVisible() and dlg.selected, "重新打开后选中标记仍在")
    # Die 反比 + 晶格线开关不炸
    dlg.chk_daspect.setChecked(True)
    dlg.chk_grid.setChecked(True)
    dlg.chk_daspect.setChecked(False)
    dlg.stop_worker()

    # ---------- 导出网页 Die 反比 ----------
    print("[write_maps_html die_aspect]")
    rows = [{"lot": "L01", "wafer": "W01", "x": x, "y": y,
             "bin_num": 1, "bin_desc": ""}
            for x in range(3) for y in range(6)]     # X 数 3，Y 数 6
    groups = {("L01", "W01"): rows}
    tmp = tempfile.mkdtemp()
    p1 = os.path.join(tmp, "a.html")
    n = write_maps_html(p1, groups, {1: "#107c10"},
                        selections={("L01", "W01"): {(0, 0)}},
                        die_aspect=True)
    ok(n == 1, "导出 1 个 Map")
    h = open(p1, encoding="utf-8").read()
    ok('id="btnAspect"' in h and "toggleAspect()" in h,
       "网页含「Die 反比」开关按钮")
    ok("let aspectOn = true;" in h, "die_aspect=True 时开关初始为开")
    m = re.search(r'data-w="(\d+)" data-h="(\d+)" data-s="([\d.]+)"', h)
    ok(m is not None, "SVG 带 data-w/h/s 缩放信息")
    w, hh, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
    ok((w, hh) == (3, 6), f"栅格尺寸 {w}x{hh} == 3x6")
    ok(abs(s - 2.0) < 1e-6, f"缩放因子 {s} == Y/X = 2")
    ok('class="mapg"' in h and "scale(" in h, "die rect 包在可缩放 <g> 中")
    rects = re.findall(r'<rect data-b="1"[^>]*width="1" height="1"', h)
    ok(len(rects) == 18, f"18 个 die rect 保持 1x1（缩放由 transform 承担）"
                         f"（实际 {len(rects)}）")
    ok('stroke="#e81123"' in h, "选中 die 红框仍在")
    # 向后兼容：不传 die_aspect
    p2 = os.path.join(tmp, "b.html")
    write_maps_html(p2, groups, {1: "#107c10"})
    h2 = open(p2, encoding="utf-8").read()
    ok("let aspectOn = false;" in h2, "不传 die_aspect 时开关默认关")

    # ---------- import_wafer_files 兼容（Umap 无 Bin 的 entry） ----------
    print("[import_wafer_files]")
    from snp_viewer.main_window import MainWindow
    mw = MainWindow()
    snp_dir = os.path.join(ROOT, "demo_data", "wafermap", "snp")
    snp = os.path.join(snp_dir, sorted(os.listdir(snp_dir))[0])
    base = os.path.splitext(os.path.basename(snp))[0]
    mw.import_wafer_files(
        [dict(path=snp, bin_num=0, bin_desc="GAIN=17.2", is_pass=False)],
        "S21")
    t = mw.current_canvas().traces[-1]
    ok(t.name == base, f"bin_num=0 时图例名不带 Bin 后缀（实际 {t.name}）")
    ok(t.tooltip == "GAIN=17.2", f"参数名/值进悬浮提示（实际 {t.tooltip}）")
    mw.import_wafer_files([dict(path=snp)], "S21")   # 缺字段也容忍
    ok(mw.current_canvas().traces[-1].tooltip == "",
       "缺 bin_num/bin_desc/is_pass 字段不报错")
    # Bin Map 原有 entry 行为不变
    mw.new_tab()
    mw.import_wafer_files(
        [dict(path=snp, bin_num=1, bin_desc="", is_pass=True)], "S21")
    t = mw.current_canvas().traces[-1]
    ok(t.name == f"{base} Bin1" and t.color == "#107c10"
       and t.tooltip == "", "Bin Map 原有 entry 行为不变")

    print(f"SMOKE OK（{_checks} 项断言）")


if __name__ == "__main__":
    main()
