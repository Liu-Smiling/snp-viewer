"""SNP 曲线分析工具 (PyQt5 + scikit-rf)."""
import os

__version__ = "1.0.0"


def assets_dir():
    """资源目录（源码与 Nuitka 打包布局下都有效）。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def app_dir():
    """软件所在目录：打包后为 exe 所在目录，源码运行为项目根目录。

    校准比对配置等用户数据只写在这里，不写注册表/AppData。"""
    import sys
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
