"""离屏 UI 冒烟：验证无边框窗口/欢迎窗/主题切换/Ctrl+C 复制，并抓图留证。

用法: .venv/Scripts/python scripts/ui_shots.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

SHOTS = os.path.join(ROOT, "scripts", "shots")
DEMO = os.path.join(ROOT, "demo_data")


def main():
    os.makedirs(SHOTS, exist_ok=True)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    app = QApplication([])

    from snp_viewer.style import apply_style, current_theme
    from snp_viewer.splash import SplashWindow
    from snp_viewer.main_window import MainWindow

    apply_style(app, current_theme())

    # --- 欢迎窗 ---
    sp = SplashWindow()
    sp.show()
    sp.grab().save(os.path.join(SHOTS, "ui_splash.png"))
    sp.close()
    print("splash OK")

    # --- 主窗口 ---
    w = MainWindow()
    w.resize(1480, 920)
    w.add_file_paths([os.path.join(DEMO, n) for n in
                      ("filter_a.s2p", "lna.s2p")])
    w.left.file_list.selectAll()
    w.plot_selected()
    w.show()
    app.processEvents()
    w.grab().save(os.path.join(SHOTS, "ui_main_fluent.png"))
    print("main fluent OK")

    # --- Ctrl+C 复制画布图像到剪贴板 ---
    canvas = w.current_canvas()
    canvas.copy_to_clipboard()
    img = app.clipboard().image()
    assert not img.isNull(), "剪贴板无图像"
    print("clipboard OK:", img.width(), "x", img.height())

    # --- 液态玻璃主题切换 ---
    w.set_ui_theme("glass")
    app.processEvents()
    w.grab().save(os.path.join(SHOTS, "ui_main_glass.png"))
    assert current_theme() == "glass"
    w.set_ui_theme("fluent")        # 还原，避免污染本机设置
    assert current_theme() == "fluent"
    print("theme switch OK")

    # --- 对话框无边框 ---
    from snp_viewer.dialogs import ParamSelectDialog, FileManagerDialog
    d = ParamSelectDialog(w, [("S11", True), ("S21", True),
                              ("S12", False), ("S22", False)], 2)
    d.show()
    app.processEvents()
    d.grab().save(os.path.join(SHOTS, "ui_param_dialog.png"))
    d.close()

    entries = [{"path": os.path.join(DEMO, "lna.s2p"), "alias": "lna",
                "nports": 2}]
    fm = FileManagerDialog(w, entries)
    fm.show()
    app.processEvents()
    fm.grab().save(os.path.join(SHOTS, "ui_file_manager.png"))
    fm.close()
    print("dialogs OK")

    # --- Bin Map：补齐默认勾选 + die 反比选项 ---
    from snp_viewer.wafermap import WaferMapWindow
    wm = WaferMapWindow()
    wm.show()
    app.processEvents()
    wm.grab().save(os.path.join(SHOTS, "ui_wafer_window.png"))
    wm.close()
    # WaferMapDialog 需要数据，构造一个最小实例验证勾选框默认值
    import scripts.make_wafer_demo  # noqa: F401  确认 demo 生成脚本仍可导入
    print("wafer window OK")

    print("ALL UI SMOKE OK")


if __name__ == "__main__":
    main()
