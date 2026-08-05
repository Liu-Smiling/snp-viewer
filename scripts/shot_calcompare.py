"""校准比对窗口 offscreen 截图：保存 scripts/shots/calcmp_v2.png。

造 3 个文件夹（base/off/c4）测试数据，实例化对话框、执行比对后
grab() 全窗口截图，供人工/AI 目检：行高、左右比例、Gap 表格列宽、
图例时间、颜色色块。

用法: PYTHONIOENCODING=utf-8 QT_QPA_PLATFORM=offscreen \
    .venv/Scripts/python scripts/shot_calcompare.py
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
sys.path.insert(0, os.path.dirname(__file__))

from PyQt5.QtWidgets import QApplication  # noqa: E402

from snp_viewer import calcompare as cc  # noqa: E402
from smoke_calcompare import make_snp, wait_scan  # noqa: E402


def main():
    app = QApplication([])
    from snp_viewer.style import apply_style
    apply_style(app)

    tmp = tempfile.mkdtemp()
    cc.configs_path = lambda: os.path.join(tmp, "calcompare_configs.json")
    cc.state_path = lambda: os.path.join(tmp, ".calcompare_state.json")

    d_base = os.path.join(tmp, "base_cal_2024A")
    d_off = os.path.join(tmp, "lineB_recal")
    d_c4 = os.path.join(tmp, "lineC_4port")
    for d in (d_base, d_off, d_c4):
        os.makedirs(d)
    load_mag = 10 ** (-30 / 20)
    make_snp(os.path.join(d_base, "A_SHORT.s2p"), 2, -1.0, 0.0)
    make_snp(os.path.join(d_base, "A_OPEN.s2p"), 2, 1.0, 0.0)
    make_snp(os.path.join(d_base, "A_LOAD.s2p"), 2, load_mag, 0.0)
    make_snp(os.path.join(d_base, "A_THRU.s2p"), 2, 0.01, 0.5)
    make_snp(os.path.join(d_off, "B_SHORT.s2p"), 2, -0.98, 0.0, npts=21)
    make_snp(os.path.join(d_off, "B_OPEN.s2p"), 2, 0.99, 0.0, npts=21)
    make_snp(os.path.join(d_off, "B_LOAD.s2p"), 2,
             load_mag * 10 ** (2 / 20), 0.0, npts=21)
    make_snp(os.path.join(d_off, "B_THRU.s2p"), 2, 0.01,
             0.5 * 10 ** (-1.5 / 20), npts=21)
    make_snp(os.path.join(d_c4, "C_THRU4.s4p"), 4, 0.01, 0.7)

    dlg = cc.CalCompareDialog()
    dlg.add_folders([d_base, d_off, d_c4])
    wait_scan(dlg, app)

    # 项目设置：Load 演示「匹配串 + 手动选择」并集，Thru12 带 spec 判定
    dlg._proj["Short"] = {"checked": True, "match": "SHORT", "spec": "",
                          "files": {}}
    dlg._proj["Load"] = {
        "checked": True, "match": "LOAD", "spec": "1.0",
        "files": {d_c4: [os.path.join(d_c4, "C_THRU4.s4p")]}}
    dlg._proj["Thru12"] = {"checked": True, "match": "THRU", "spec": "2.0",
                           "files": {}}
    # 长标签名用例：验证标签加宽 + 自定义关闭按钮不挤
    dlg._proj["Thru14"] = {"checked": True, "match": "THRU", "spec": "",
                           "files": {}}
    dlg._proj["Thru34"] = {"checked": True, "match": "THRU", "spec": "",
                           "files": {}}
    dlg._rebuild_project_rows()
    dlg._folder_colors[d_off] = "#ca5010"       # 自定义颜色演示
    dlg._refresh_folder_list()
    dlg.proj_table.selectRow(dlg._row_keys.index("Load"))
    dlg.proj_table.scrollToTop()
    dlg.run_compare()

    dlg.show()
    app.processEvents()
    shots = os.path.join(ROOT, "scripts", "shots")
    os.makedirs(shots, exist_ok=True)
    out = os.path.join(shots, "calcmp_v2.png")
    dlg.grab().save(out)
    print("saved:", out, "size:", dlg.size().width(), "x",
          dlg.size().height())
    # Gap 表格（Thru12 标签页）单列一张，目检列宽自适应
    dlg.tabs.setCurrentIndex(dlg.tabs.count() - 1)
    app.processEvents()
    out2 = os.path.join(shots, "calcmp_v2_gap.png")
    dlg.grab().save(out2)
    print("saved:", out2)
    dlg.close()


if __name__ == "__main__":
    main()
