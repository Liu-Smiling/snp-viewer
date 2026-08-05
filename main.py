"""SNP 曲线分析工具入口。"""
import os
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication


def main():
    # Windows 任务栏按 AppUserModelID 分组并选用图标；不设置时任务栏
    # 经常回退到默认图标（setWindowIcon 管不到任务栏按钮的分组图标）。
    # 需在创建 QApplication 之前调用；与 build_nuitka.py 的
    # --company-name/--product-name 保持一致，便于固定到任务栏。
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Smiling.SNPViewer")

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName("SNP Viewer")

    from snp_viewer import assets_dir
    app.setWindowIcon(QIcon(os.path.join(assets_dir(), "icon.ico")))

    # 全局异常捕获：未处理的异常弹窗（风格同欢迎页），而不是直接闪退
    from snp_viewer import errbox
    errbox.install()

    # 先弹欢迎页、加载重模块（skrf/matplotlib 等）放后面：
    # 打包后点击图标能立即看到 splash，主程序在后台继续加载
    from snp_viewer.splash import SplashWindow
    splash = SplashWindow()
    splash.show()
    app.processEvents()                     # 立即把 splash 画出来

    try:
        from snp_viewer.style import apply_style, current_theme
        from snp_viewer.main_window import MainWindow
        apply_style(app, current_theme())
        win = MainWindow()
    except Exception:                       # noqa: BLE001 - 启动致命错误
        import traceback
        # 事件循环尚未运行，用模态弹窗展示，关窗即退出
        errbox.show_exception_modal(traceback.format_exc())
        sys.exit(1)

    # 欢迎窗关闭（点击任意处或超时）后再显示主窗口
    splash.sig_closed.connect(win.show)
    sys.exit(app.exec_())


if __name__ == "__main__":
    # 多进程（excel_io.parallel_map）在 Windows spawn 模式下子进程会
    # 重入本程序；freeze_support 让打包后的 exe 正确进入 worker 分支
    import multiprocessing
    multiprocessing.freeze_support()
    main()
