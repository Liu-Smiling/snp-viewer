"""用 Nuitka 把 SNP Viewer 打包成 Windows 桌面程序。

采用 --standalone（文件夹发布）而非 --onefile：
onefile 每次启动都要自解压到临时目录，启动慢数秒；
standalone 直接运行 exe，启动快。产物在 dist/main.dist/，
整个文件夹可拷贝分发（也可再压缩成 zip）。

运行：./.venv/Scripts/python.exe scripts/build_nuitka.py
"""
import os
import subprocess
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")

CMD = [
    PY, "-m", "nuitka",
    "--standalone",                    # 文件夹发布：启动快（无自解压）
    "--enable-plugin=pyqt5",
    # scipy>=1.15 的子模块是运行期懒加载（scipy.signal/integrate 等），
    # Nuitka 默认跟进不全，调用 TDR 时直接段错误（Nuitka issue #3330）；
    # 完整包含整个 scipy 包可修复
    "--include-package=scipy",
    # polars 的 Rust 原生扩展运行期懒加载，完整包含避免打包后缺模块
    "--include-package=polars",
    "--windows-console-mode=disable",  # GUI 程序不弹控制台
    # 启动欢迎窗的风景图片资源
    "--include-data-dir=snp_viewer/assets=snp_viewer/assets",
    "--output-dir=dist",
    "--output-filename=SNPViewer.exe",
    "--remove-output",
    "--assume-yes-for-downloads",
    # exe / 任务栏图标（scripts/make_icon.py 生成，多尺寸 ico）
    "--windows-icon-from-ico=snp_viewer/assets/icon.ico",
    # company+product 同时给出时 Nuitka 会在 exe 内嵌
    # AppUserModelID（Smiling.SNPViewer），与 main.py 中代码设置的一致，
    # 任务栏分组/固定才能用对图标
    "--company-name=Smiling",
    "--product-name=SNPViewer",
    "--file-version=1.0.0.0",
    "--product-version=1.0.0.0",
    "--file-description=SNP Viewer",
    # 不开链接期优化（LTO）：TDR 段错误的根因是上面 scipy 包含问题，
    # 与 LTO 无关（--lto=yes/no 冒烟均通过）；LTO 编译慢且收益小，不开启
    "--lto=no",
    "--jobs=8",
    # 用不到的库不跟进，减小体积
    "--nofollow-import-to=pytest",
    "--nofollow-import-to=tkinter",
    "--nofollow-import-to=IPython",
    "--nofollow-import-to=notebook",
    "main.py",
]


def main():
    os.chdir(ROOT)
    print(" ".join(CMD))
    r = subprocess.run(CMD)
    if r.returncode != 0:
        sys.exit(r.returncode)
    # --output-filename 只改 exe 名，目录名仍为主模块名 main.dist
    exe = os.path.join(ROOT, "dist", "main.dist", "SNPViewer.exe")
    print("\n打包完成:", exe)
    assert os.path.exists(exe), "未找到产物 exe"


if __name__ == "__main__":
    main()
