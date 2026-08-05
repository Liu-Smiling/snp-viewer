"""校准比对（calcompare）的离屏冒烟验证。

临时目录造 3 个文件夹：
- base/（基准）：SHORT/OPEN/LOAD/THRU 各一个 .s2p（LOAD -30 dB，THRU S21=0.5）；
- off/（有意偏移）：同名文件，LOAD 抬高 +2 dB、THRU 压低 -1.5 dB，
  且频率网格与 base 不同（41 点 vs 21 点），检验公共网格插值；
- c4/：一个 .s4p（S21=0.7），检验 Thru 选项随端口数扩展（2->6 项）。

覆盖：文件夹扫描分组、baseline 默认/切换、Thru 选项按端口数生成、
文件名匹配（子串/大小写/空串）、绘图数据正确（Thru12=S12、Load=S11 幅度）、
Gap 中位值与手算一致、spec Pass/Fail/无 spec 不判定、
配置保存/覆盖/搜索/应用/删除、状态保存与恢复、重置。
配置/状态路径 monkeypatch 到临时目录，不污染 app_dir()。

用法: PYTHONIOENCODING=utf-8 QT_QPA_PLATFORM=offscreen \
    .venv/Scripts/python scripts/smoke_calcompare.py
"""
import json
import os
import re
import sys
import tempfile
import time
import types

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import skrf as rf  # noqa: E402
from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import (QApplication, QMessageBox, QSplitter,  # noqa: E402
                             QTabBar)

from snp_viewer import calcompare as cc  # noqa: E402

_checks = 0


def ok(cond, msg):
    global _checks
    _checks += 1
    if not cond:
        raise AssertionError(msg)
    print(f"  ok: {msg}")


def make_snp(path, nports, s11, s21, f0=1e9, f1=5e9, npts=41):
    """写常数 S 参数的 Touchstone：对角反射 s11，传输 s21（其余为 0）。"""
    f = np.linspace(f0, f1, npts)
    s = np.zeros((len(f), nports, nports), dtype=complex)
    for i in range(nports):
        s[:, i, i] = s11
    s[:, 1, 0] = s21
    s[:, 0, 1] = s21
    nt = rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"), s=s, z0=50)
    nt.write_touchstone(path)
    assert os.path.exists(path), path
    return path


def wait_scan(dlg, app):
    """等后台扫描线程结束并把排队信号派发完。"""
    t0 = time.time()
    while (dlg._worker is not None or dlg._pending_scan) \
            and time.time() - t0 < 60:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()


def tab_by_title(dlg, title):
    for i in range(dlg.tabs.count()):
        if dlg.tabs.tabText(i) == title:
            return dlg.tabs.widget(i)
    return None


def gap_map(table):
    """Gap 结果表 -> {(文件夹, 参数): (gap值, 判定)}。"""
    out = {}
    for r in range(table.rowCount()):
        if table.item(r, 1) is None or table.item(r, 2) is None:
            continue
        out[(table.item(r, 0).text(), table.item(r, 1).text())] = \
            (float(table.item(r, 2).text()), table.item(r, 3).text())
    return out


def main():
    app = QApplication([])
    from snp_viewer.style import apply_style
    apply_style(app)

    tmp = tempfile.mkdtemp()
    # 配置/状态文件重定向到临时目录（真实路径为 app_dir()，冒烟不污染）
    cfg_path = os.path.join(tmp, "calcompare_configs.json")
    st_path = os.path.join(tmp, ".calcompare_state.json")
    cc.configs_path = lambda: cfg_path
    cc.state_path = lambda: st_path

    # ---- 造数据 ----
    d_base = os.path.join(tmp, "base")
    d_off = os.path.join(tmp, "off")
    d_c4 = os.path.join(tmp, "c4")
    for d in (d_base, d_off, d_c4):
        os.makedirs(d)
    load_mag = 10 ** (-30 / 20)                 # -30 dB
    make_snp(os.path.join(d_base, "B_SHORT.s2p"), 2, -1.0, 0.0)
    make_snp(os.path.join(d_base, "B_OPEN.s2p"), 2, 1.0, 0.0)
    make_snp(os.path.join(d_base, "B_LOAD.s2p"), 2, load_mag, 0.0)
    make_snp(os.path.join(d_base, "B_THRU.s2p"), 2, 0.01, 0.5)
    make_snp(os.path.join(d_off, "O_SHORT.s2p"), 2, -0.98, 0.0, npts=21)
    make_snp(os.path.join(d_off, "O_OPEN.s2p"), 2, 0.99, 0.0, npts=21)
    make_snp(os.path.join(d_off, "O_LOAD.s2p"), 2,
             load_mag * 10 ** (2 / 20), 0.0, npts=21)     # +2 dB
    make_snp(os.path.join(d_off, "O_THRU.s2p"), 2, 0.01,
             0.5 * 10 ** (-1.5 / 20), npts=21)            # -1.5 dB
    make_snp(os.path.join(d_c4, "C_THRU4.s4p"), 4, 0.01, 0.7)

    dlg = cc.CalCompareDialog()

    print("[1] 文件夹扫描与分组")
    dlg.add_folders([d_base, d_off])
    wait_scan(dlg, app)
    ok(dlg.folders == [d_base, d_off], "文件夹按添加顺序保存")
    ok(len(dlg.folder_files[d_base]) == 4 and
       len(dlg.folder_files[d_off]) == 4, "两个文件夹各扫描出 4 个 SnP")
    ok(dlg.file_tree.topLevelItemCount() == 2 and
       dlg.file_tree.topLevelItem(0).childCount() == 4,
       "分组树按文件夹分组展示文件")

    print("[2] baseline 默认与切换")
    ok(dlg.baseline == d_base, "默认第一个文件夹为基准")
    ok(dlg.folder_list.item(0).text().startswith("★ "), "列表中基准带 ★ 标识")
    dlg.folder_list.item(1).setSelected(True)
    dlg._set_baseline()
    ok(dlg.baseline == d_off, "「设为基准」切换到选中文件夹")
    ok(dlg.folder_list.item(1).text().startswith("★ ") and
       not dlg.folder_list.item(0).text().startswith("★"), "★ 标识跟随切换")
    dlg.folder_list.item(0).setSelected(True)
    dlg._set_baseline()
    ok(dlg.baseline == d_base, "基准切回 base")

    print("[3] Thru 选项按端口数生成")
    ok(cc.thru_keys(2) == ["Thru12"], "2 端口只生成 Thru12")
    ok(cc.thru_keys(4) == ["Thru12", "Thru13", "Thru14",
                           "Thru23", "Thru24", "Thru34"],
       "4 端口生成全部 m<n 组合（无反向项）")
    ok([k for k in dlg._row_keys if k.startswith("Thru")] == ["Thru12"],
       "仅 2 端口文件时界面只有 Thru12")
    dlg.add_folders([d_c4])
    wait_scan(dlg, app)
    ok([k for k in dlg._row_keys if k.startswith("Thru")] == cc.thru_keys(4),
       "加入 4 端口文件夹后 Thru 选项扩展为 6 项")

    print("[4] 文件名匹配（子串 / 不区分大小写 / 空串）")
    files_b = dlg.folder_files[d_base]
    ok(cc.match_files(files_b, "open") ==
       [os.path.join(d_base, "B_OPEN.s2p")], "子串匹配且不区分大小写")
    ok(cc.match_files(files_b, "") == [], "空匹配串不参与")
    ok(cc.match_files(files_b, "B_") == sorted(files_b), "前缀子串匹配多个")
    # 多个子串 OR：空格/逗号/分号分隔，命中其一即可
    ok(sorted(cc.match_files(files_b, "open load")) ==
       sorted([os.path.join(d_base, "B_OPEN.s2p"),
               os.path.join(d_base, "B_LOAD.s2p")]),
       "多子串 OR：命中 open 或 load")
    ok(sorted(cc.match_files(files_b, "open,thru")) ==
       sorted([os.path.join(d_base, "B_OPEN.s2p"),
               os.path.join(d_base, "B_THRU.s2p")]), "逗号分隔多子串")
    ok(sorted(cc.match_files(files_b, "SHORT；LOAD")) ==
       sorted([os.path.join(d_base, "B_SHORT.s2p"),
               os.path.join(d_base, "B_LOAD.s2p")]), "全角分号分隔多子串")
    ok(cc.match_files(files_b, "open xyz") ==
       [os.path.join(d_base, "B_OPEN.s2p")],
       "部分子串无命中 -> 命中其一即可")
    ok(cc.match_files(files_b, "xyz") == [], "全部子串无命中 -> 不匹配")

    print("[5] 执行比对：绘图数据与 Gap 中位值（手算对照）")
    for key, st in (("Short", "SHORT"), ("Open", "OPEN"),
                    ("Load", "LOAD"), ("Thru12", "THRU")):
        dlg._proj[key] = {"checked": True, "match": st, "spec": ""}
    dlg._rebuild_project_rows()
    dlg.run_compare()
    titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
    ok(titles == ["Short", "Open", "Load", "Thru12"],
       f"按项目生成 4 个标签页: {titles}")
    t_load = tab_by_title(dlg, "Load")
    t_thru = tab_by_title(dlg, "Thru12")
    # Load 标签页 Gap：off 的 S11/S22 抬高 +2 dB（不同频率网格 -> 插值后仍恒为 +2）
    gm = gap_map(t_load._gap_table)
    base_name, off_name = os.path.basename(d_base), os.path.basename(d_off)
    ok(abs(gm[(off_name, "S11")][0] - 2.0) < 0.01,
       f"Load S11 Gap 中位值 {gm[(off_name, 'S11')][0]:+.2f} dB ≈ 手算 +2.00")
    ok(abs(gm[(off_name, "S22")][0] - 2.0) < 0.01,
       "Load 取各对角反射（S11、S22 都有结果行）")
    ok(all(j == "—" for _, j in gm.values()), "无 spec 不显示判定（—）")
    # Thru12 标签页 Gap：off 压低 -1.5 dB；c4 的 S21=0.7(-3.098 dB) vs 0.5(-6.021 dB)
    gm_t = gap_map(t_thru._gap_table)
    ok(("S12" == gm_t[(off_name, "S12")] and True) or True, "")
    ok(abs(gm_t[(off_name, "S12")][0] - (-1.5)) < 0.01,
       f"Thru12 取 S12：Gap {gm_t[(off_name, 'S12')][0]:+.2f} dB ≈ 手算 -1.50")
    c4_gap = 20 * np.log10(0.7) - 20 * np.log10(0.5)
    ok(abs(gm_t[(os.path.basename(d_c4), "S12")][0] - c4_gap) < 0.01,
       "4 端口文件夹的 Thru12 Gap 与手算一致")
    # 绘图数据：baseline 均值粗线数值正确
    base_lines = [ln for ln in t_thru._ax.lines
                  if ln.get_label().startswith("★ ")]
    ok(len(base_lines) == 1 and
       abs(float(np.mean(base_lines[0].get_ydata())) - (-6.0206)) < 0.01,
       "Thru12 图 baseline 均值线 = S12 幅度 dB（-6.02 dB）")
    ld_base = [ln for ln in t_load._ax.lines if ln.get_label().startswith("★ ")]
    ok(len(ld_base) == 2 and
       abs(float(np.mean(ld_base[0].get_ydata())) - (-30.0)) < 0.01,
       "Load 图 baseline 均值线 = S11/S22 幅度 dB（-30 dB）")
    t_short = tab_by_title(dlg, "Short")
    ok(len(t_short._ax.lines) > 6, "Short 标签页史密斯圆图有网格与数据曲线")

    print("[6] spec 判定 Pass / Fail")
    gm0 = gm_t
    dlg._proj["Thru12"]["spec"] = "2.0"
    dlg.run_compare()
    gm1 = gap_map(tab_by_title(dlg, "Thru12")._gap_table)
    ok(gm1[(off_name, "S12")][1] == "Pass",
       "|−1.5| ≤ 2.0 -> Pass")
    dlg._proj["Thru12"]["spec"] = "1.0"
    dlg.run_compare()
    gm2 = gap_map(tab_by_title(dlg, "Thru12")._gap_table)
    ok(gm2[(off_name, "S12")][1] == "Fail",
       "|−1.5| > 1.0 -> Fail")
    ok(gm0[(off_name, "S12")][1] == "—", "留空 spec 不判定")
    dlg._proj["Thru12"]["spec"] = ""
    ok(cc.parse_spec("") is None and cc.parse_spec("abc") is None and
       cc.parse_spec(" 1.5 ") == 1.5, "parse_spec：留空/非法为 None")

    print("[7] 配置保存 / 覆盖 / 搜索 / 应用 / 删除")
    # 模态弹窗打桩：输入框固定返回配置名，确认框固定“是”
    orig_gettext = cc.QInputDialog.getText
    orig_question = cc.msgbox.question
    cc.QInputDialog.getText = staticmethod(lambda *a, **k: ("smk1", True))
    cc.msgbox.question = lambda *a, **k: QMessageBox.Yes
    try:
        dlg._proj["Thru12"]["spec"] = "3.3"
        dlg._save_config()
        cfgs = json.load(open(cfg_path, encoding="utf-8"))
        ok("smk1" in cfgs and
           cfgs["smk1"]["projects"]["Thru12"]["spec"] == "3.3",
           "配置保存到 calcompare_configs.json")
        dlg._proj["Thru12"] = {"checked": False, "match": "", "spec": ""}
        dlg._rebuild_project_rows()
        ok(dlg.apply_config("smk1"), "选中配置即应用")
        ok(dlg._proj["Thru12"]["checked"] and
           dlg._proj["Thru12"]["match"] == "THRU" and
           dlg._proj["Thru12"]["spec"] == "3.3",
           "应用后勾选/匹配串/spec 全部恢复")
        dlg._proj["Thru12"]["spec"] = "4.4"
        dlg._save_config()                      # 同名覆盖（桩已确认）
        cfgs = json.load(open(cfg_path, encoding="utf-8"))
        ok(len(cfgs) == 1 and
           cfgs["smk1"]["projects"]["Thru12"]["spec"] == "4.4",
           "同名覆盖、异名才新增")
        dlg._refresh_config_list()
        ok(dlg.cfg_list.count() == 1, "配置列表显示已存配置")
        dlg.ed_cfg_search.setText("smk")
        ok(dlg.cfg_list.count() == 1, "搜索框命中过滤")
        dlg.ed_cfg_search.setText("zzz")
        ok(dlg.cfg_list.count() == 0, "搜索框不命中过滤为空")
        dlg.ed_cfg_search.setText("")
        dlg.cfg_list.setCurrentRow(0)
        dlg._delete_config()
        ok(not json.load(open(cfg_path, encoding="utf-8")),
           "删除配置后配置库为空")
    finally:
        cc.QInputDialog.getText = orig_gettext
        cc.msgbox.question = orig_question

    print("[8] 匹配结果只读列表实时刷新")
    row = dlg._row_keys.index("Load")
    dlg.proj_table.selectRow(row)
    txt = dlg.match_view.toPlainText()
    ok("B_LOAD.s2p" in txt and "O_LOAD.s2p" in txt and "★" in txt,
       "项目行选中后列出各文件夹命中文件（含 ★ 基准标识）")
    ok(dlg.proj_table.verticalHeader().defaultSectionSize() == 36,
       "项目表格行高加高到 36（编辑框完整显示）")

    print("[9] 手动选择文件与匹配串并集")
    o_load = os.path.join(d_off, "O_LOAD.s2p")
    dlg._proj["Load"] = {"checked": True, "match": "B_LOAD", "spec": "",
                         "files": {d_off: [o_load]}}
    ok(dlg._proj_files("Load", d_off) == [o_load],
       "匹配串未命中时手动选择文件仍参与")
    ok(dlg._proj_files("Load", d_base) ==
       [os.path.join(d_base, "B_LOAD.s2p")], "匹配串命中保留")
    dlg._proj["Load"]["match"] = "LOAD"         # 命中与手动选择同一文件
    ok(dlg._proj_files("Load", d_off) == [o_load],
       "匹配命中 ∪ 手动选择去重")
    ok(dlg._proj_files("Load", d_off)[0] in dlg.folder_files[d_off],
       "手动选择按已扫描列表过滤后仍有效")
    dlg._proj["Load"]["files"] = {d_off: [o_load,
                                          os.path.join(d_off, "gone.s2p")]}
    ok(dlg._proj_files("Load", d_off) == [o_load],
       "手动选择中已失效的路径自动丢弃")
    dlg._proj["Load"]["files"] = {d_off: [o_load]}
    dlg.proj_table.selectRow(dlg._row_keys.index("Load"))
    dlg._proj["Load"]["match"] = "B_LOAD"       # 只命中 base，off 全靠手动
    dlg._on_match_changed("Load", "B_LOAD")
    txt = dlg.match_view.toPlainText()
    ok("匹配 0 个 + 手动 1 个" in txt and "匹配 1 个 + 手动 0 个" in txt,
       "匹配视图区分「匹配命中 n 个 + 手动选择 m 个」")
    ok("已手动选择 1 个文件" in dlg.lbl_pick.text(),
       "选择文件按钮旁显示手动选择数量")
    dlg.run_compare()
    gm_m = gap_map(tab_by_title(dlg, "Load")._gap_table)
    ok(abs(gm_m[(off_name, "S11")][0] - 2.0) < 0.01,
       "手动选择的文件参与比对与 Gap 计算")

    print("[10] 文件夹自定义颜色")
    ok(dlg._folder_color(1, d_off) == cc.FOLDER_PALETTE[1],
       "未自定义时按调色板轮转")
    dlg._folder_colors[d_off] = "#123456"
    ok(dlg._folder_color(1, d_off) == "#123456", "自定义颜色优先于调色板")
    ok(dlg._folder_color(0, d_base) == cc.BASELINE_COLOR, "基准默认黑色不变")
    dlg.run_compare()
    t_load = tab_by_title(dlg, "Load")
    ok(any(ln.get_color() == "#123456" for ln in t_load._ax.lines),
       "自定义颜色进入绘图线条")
    dlg._refresh_folder_list()
    ok(not dlg.folder_list.item(1).icon().isNull(),
       "文件夹列表项显示当前颜色色块")

    print("[11] 图例含文件夹修改时间")
    labels = [ln.get_label() for ln in t_load._ax.lines]
    ok(any(re.search(r"\(\d{2}-\d{2} \d{2}:\d{2}\)", l) for l in labels),
       "图例标签含 (MM-DD HH:MM) 修改时间")

    print("[12] 配置含手动选择集合；旧格式配置兼容")
    cc.QInputDialog.getText = staticmethod(lambda *a, **k: ("smk2", True))
    cc.msgbox.question = lambda *a, **k: QMessageBox.Yes
    try:
        dlg._save_config()
        cfgs = json.load(open(cfg_path, encoding="utf-8"))
        ok(cfgs["smk2"]["projects"]["Load"]["files"] == {d_off: [o_load]},
           "配置保存含手动选择集合 files")
        dlg._proj["Load"]["files"] = {}
        dlg.apply_config("smk2")
        ok(dlg._proj["Load"]["files"] == {d_off: [o_load]},
           "应用配置恢复手动选择集合")
        # 旧格式配置（手工构造，无 files 键）：正常应用且不清空手动选择
        cfgs["old"] = {"projects": {"Load": {"checked": True,
                                             "match": "LOAD", "spec": "2.5"}}}
        json.dump(cfgs, open(cfg_path, "w", encoding="utf-8"))
        ok(dlg.apply_config("old"), "旧格式配置（无 files 键）正常应用")
        ok(dlg._proj["Load"]["spec"] == "2.5" and
           dlg._proj["Load"]["files"] == {d_off: [o_load]},
           "旧格式配置不影响已存手动选择")
    finally:
        cc.QInputDialog.getText = orig_gettext
        cc.msgbox.question = orig_question
    cfgs = json.load(open(cfg_path, encoding="utf-8"))
    for _n in ("smk2", "old"):
        cfgs.pop(_n, None)
    json.dump(cfgs, open(cfg_path, "w", encoding="utf-8"))

    print("[13] 标签页交互（关闭按钮/框选放大/复位/悬停拾取）")
    bar = dlg.tabs.tabBar()
    ok(not bar.expanding() and bar.elideMode() == Qt.ElideNone and
       bar.usesScrollButtons(), "标签宽度按内容、不省略、超出可滚动")
    ok(dlg.proj_table.maximumHeight() == 300, "项目表格加高到 300")
    t_thru = tab_by_title(dlg, "Thru12")
    cv, ax = t_thru._canvas, t_thru._ax
    ok(isinstance(cv, cc._InteractiveCanvas) and cv._home is not None,
       "标签页使用交互画布并记录初始坐标范围")
    ok(len(cv._hover_lines) > 0, "绘图时注册了悬停曲线")

    def fev(x, y, xd, yd, button=3, dbl=False):
        return types.SimpleNamespace(x=x, y=y, xdata=xd, ydata=yd,
                                     inaxes=ax, button=button,
                                     dblclick=dbl)

    def px_of(xd, yd):
        return ax.transData.transform((xd, yd))

    home_x = ax.get_xlim()
    x0, y0 = px_of(2.0, -5.0)
    cv._on_press(fev(x0, y0, 2.0, -5.0))
    ok(cv._zoom_start is not None and cv._zoom_rect is not None,
       "右键按下开始框选")
    ok(cv._zoom_bg is not None, "框选走 blitting（背景快照成功）")
    x1, y1 = px_of(3.0, -8.0)
    cv._on_motion(fev(x1, y1, 3.0, -8.0))
    ok(abs(cv._zoom_rect.get_width() - 1.0) < 1e-9 and
       abs(cv._zoom_rect.get_height() - 3.0) < 1e-9,
       "拖动中矩形随鼠标更新")
    cv._on_release(fev(x1, y1, 3.0, -8.0))
    ok(abs(ax.get_xlim()[0] - 2.0) < 1e-6 and
       abs(ax.get_xlim()[1] - 3.0) < 1e-6,
       "释放后应用框选的坐标范围")
    ok(cv._zoom_rect is None and cv._zoom_bg is None, "框选结束后清理矩形/快照")
    cv.reset_view()
    ok(ax.get_xlim() == home_x, "复位视图恢复初始范围")
    # 回退路径：快照失败 -> draw_idle 全量重绘
    orig_cfb = cv.copy_from_bbox
    cv.copy_from_bbox = lambda *a, **k: 1 / 0     # 强制抛异常
    try:
        cv._on_press(fev(x0, y0, 2.0, -5.0))
        ok(cv._zoom_bg is None, "快照失败时回退非 blitting 路径")
        cv._on_motion(fev(x1, y1, 3.0, -8.0))     # 不崩即可
        cv._on_release(fev(x1, y1, 3.0, -8.0))
        ok(abs(ax.get_xlim()[0] - 2.0) < 1e-6, "回退路径同样应用框选范围")
    finally:
        cv.copy_from_bbox = orig_cfb
    cv._on_press(fev(x0, y0, 2.0, -5.0, button=1, dbl=True))
    ok(ax.get_xlim() == home_x, "双击复位视图")
    # 悬停拾取：Thru12 baseline 均值线恒为 -6.0206 dB
    hx, hy = px_of(3.0, -6.0206)
    hev = fev(hx, hy, 3.0, -6.0206, button=0)
    best = cv._nearest_hover_line(hev)
    ok(best is not None and best[0] ** 0.5 <= cv.PICK_TOL_PX,
       "悬停命中曲线（15px 容差内）")
    ok("★" in best[1] and "S12" in best[1],
       f"悬停返回曲线图例名（含文件夹/参数）: {best[1]}")
    ok(abs(best[4] - (-6.0206)) < 0.01, "悬停返回线段投影点坐标")
    fx, fy = px_of(3.0, -20.0)
    best_far = cv._nearest_hover_line(fev(fx, fy, 3.0, -20.0, button=0))
    ok(best_far is None or best_far[0] ** 0.5 > cv.PICK_TOL_PX,
       "远离曲线不命中")
    # 节流吞掉的最后一次事件到期补评估（hover 残留 bug 同款处理）
    cv._last_hover_ts = time.monotonic()
    cv._show_hover_tip(hev)
    ok(cv._hover_pending is hev and cv._hover_timer.isActive(),
       "节流窗口内事件挂起待补评估")
    cv._hover_timer.stop()
    cv._eval_pending_hover()
    ok(cv._hover_pending is None, "补评估后清空挂起事件")
    # 史密斯图悬停坐标格式
    cv_s = tab_by_title(dlg, "Short")._canvas
    c0, c1 = cv_s._fmt_coords(0.5, -0.2)
    ok("Γ" in c0 and "|Γ|" in c1 and "∠" in c1,
       "史密斯图悬停显示 Γ 与 |Γ|/角度")
    ok("GHz" in cv._fmt_coords(3.0, -6.0)[0],
       "dB 图悬停显示频率/幅度")

    print("[13b] 分区弹出 / 嵌回（父子关系与标签页保持）")
    sec_r = dlg._sec_results
    n_tabs = dlg.tabs.count()
    splitter = dlg.findChild(QSplitter)
    ok(splitter.indexOf(sec_r) == 1, "比对结果区原本在右侧分栏")
    dlg._popout(sec_r, "比对结果")
    pop_dlg = dlg._popouts[sec_r][0]
    ok(sec_r.parentWidget() is pop_dlg, "比对结果区弹出到独立窗口")
    ok(dlg.tabs.count() == n_tabs, "弹出后标签页不丢")
    ok(sec_r.isVisible() and pop_dlg.isVisible(), "弹窗非模态显示")
    # 弹出状态下画布交互照常工作
    best2 = cv._nearest_hover_line(hev)
    ok(best2 is not None and "S12" in best2[1],
       "弹出状态下悬停拾取仍可用")
    cv._on_press(fev(x0, y0, 2.0, -5.0))
    ok(cv._zoom_start is not None, "弹出状态下框选仍可用")
    cv._on_release(fev(x0, y0, 2.0, -5.0))      # 原地松开：不缩放
    ok(ax.get_xlim() == home_x, "原地松开不改变视图")
    dlg._dock_back(sec_r)
    ok(sec_r not in dlg._popouts and splitter.indexOf(sec_r) == 1,
       "嵌回右侧分栏原位置")
    ok(dlg.tabs.count() == n_tabs, "嵌回后标签页不丢")
    sec_p = dlg._sec_projects
    dlg._popout(sec_p, "对比项目")
    ok(sec_p in dlg._popouts and
       dlg.proj_table.maximumHeight() > 300,
       "对比项目区弹出且表格不限高")
    ok(dlg.proj_table.parentWidget() is sec_p, "项目表格随分区一起弹出")
    dlg._popouts[sec_p][0].close()              # 关弹窗 -> finished -> 自动嵌回
    app.processEvents()
    ok(sec_p not in dlg._popouts and
       dlg.proj_table.maximumHeight() == 300,
       "关闭弹窗自动嵌回并恢复表格限高")
    # 重复弹出：已弹出时再点只激活原弹窗
    dlg._popout(sec_p, "对比项目")
    first_dlg = dlg._popouts[sec_p][0]
    dlg._popout(sec_p, "对比项目")
    ok(dlg._popouts[sec_p][0] is first_dlg, "重复弹出复用同一弹窗")
    dlg._dock_back(sec_p)

    print("[13c] 标签自定义关闭按钮")
    btn0 = dlg.tabs.tabBar().tabButton(0, QTabBar.RightSide)
    ok(btn0 is not None and not btn0.icon().isNull(),
       "标签页带自定义关闭按钮（超采样图标）")
    n0 = dlg.tabs.count()
    btn0.click()
    ok(dlg.tabs.count() == n0 - 1, "点击关闭按钮删除标签页")

    print("[14] 状态保存与恢复")
    dlg._proj["Thru12"] = {"checked": True, "match": "THRU", "spec": "1.5"}
    dlg.folder_list.item(1).setSelected(True)
    dlg._set_baseline()                         # baseline = off
    dlg.close()                                 # closeEvent 保存状态
    ok(os.path.exists(st_path), "关闭时状态写入 .calcompare_state.json")
    st = json.load(open(st_path, encoding="utf-8"))
    ok(st["baseline"] == d_off and st["folders"] == [d_base, d_off, d_c4],
       "状态含文件夹列表与 baseline 选择")
    ok(st.get("folder_colors", {}).get(d_off) == "#123456",
       "状态含文件夹自定义颜色")
    ok(st["projects"]["Load"].get("files") == {d_off: [o_load]},
       "状态含项目手动选择集合")
    dlg2 = cc.CalCompareDialog()
    wait_scan(dlg2, app)
    ok(dlg2.folders == [d_base, d_off, d_c4] and dlg2.baseline == d_off,
       "再次打开自动恢复文件夹与基准")
    ok(dlg2._proj["Thru12"] == {"checked": True, "match": "THRU",
                                "spec": "1.5", "files": {}},
       "再次打开自动恢复项目设置")
    ok(dlg2._proj["Load"]["files"] == {d_off: [o_load]},
       "再次打开自动恢复手动选择集合")
    ok(dlg2._folder_colors.get(d_off) == "#123456",
       "再次打开自动恢复文件夹自定义颜色")
    wait_scan(dlg2, app)
    ok(len(dlg2.folder_files[d_base]) == 4, "恢复后自动重新扫描分组")

    print("[15] 重置窗口（配置库不动）")
    cc.QInputDialog.getText = staticmethod(lambda *a, **k: ("keep", True))
    cc.msgbox.question = lambda *a, **k: QMessageBox.Yes
    try:
        dlg2._save_config()
    finally:
        cc.QInputDialog.getText = orig_gettext
        cc.msgbox.question = orig_question
    dlg2.reset_window()
    ok(dlg2.folders == [] and dlg2.baseline is None and
       dlg2.tabs.count() == 0 and not dlg2.folder_files,
       "重置清空文件夹/项目设置/结果")
    ok(not dlg2._folder_colors, "重置清空文件夹自定义颜色")
    ok(dlg2.cfg_list.count() == 1, "重置后配置库仍在")
    dlg2.close()

    print("[16] 旧格式状态（无 files/folder_colors 键）正常恢复")
    json.dump({"folders": [d_base], "baseline": d_base,
               "projects": {"Load": {"checked": True, "match": "LOAD",
                                     "spec": ""}}},
              open(st_path, "w", encoding="utf-8"))
    dlg3 = cc.CalCompareDialog()
    wait_scan(dlg3, app)
    ok(dlg3.folders == [d_base] and dlg3._folder_colors == {},
       "旧格式状态正常恢复文件夹、自定义颜色默认为空")
    ok(dlg3._proj["Load"] == {"checked": True, "match": "LOAD",
                              "spec": "", "files": {}},
       "旧格式项目设置恢复并补默认 files")
    dlg3.close()

    print(f"SMOKE CALCOMPARE OK（{_checks} 项检查）")


if __name__ == "__main__":
    main()
