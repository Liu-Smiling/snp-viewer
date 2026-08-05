"""绘制 SNP Viewer 软件图标：WinUI 蓝圆角方块 + 白色带通曲线 + 橙色 Marker。

输出 snp_viewer/assets/icon.png（256×256，Qt 运行时用）和
icon.ico（16~256 多尺寸，Nuitka --windows-icon-from-ico 给 exe 用）。

运行：./.venv/Scripts/python.exe scripts/make_icon.py
"""
import math
import os

from PIL import Image, ImageDraw

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
OUT_DIR = os.path.join(ROOT, "snp_viewer", "assets")

S = 1024                # 4 倍超采样画布，缩小后边缘平滑
RADIUS = int(S * 0.22)  # 圆角
TOP = (15, 108, 189)    # #0f6cbd WinUI 浅蓝
BOTTOM = (0, 78, 140)   # #004e8c 深蓝
CURVE = (255, 255, 255)
MARKER = (255, 140, 0)  # #ff8c00


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 竖直渐变底
    grad = Image.new("RGB", (1, S))
    for y in range(S):
        grad.putpixel((0, y), lerp(TOP, BOTTOM, y / (S - 1)))
    grad = grad.resize((S, S)).convert("RGBA")
    img.paste(grad, (0, 0), rounded_mask(S, RADIUS))

    d = ImageDraw.Draw(img)
    # 带通曲线：高斯峰形，两侧裙边落在基线上
    base_y, peak_h, cx, w = 0.74 * S, 0.44 * S, 0.5, 0.165
    pts = []
    for i in range(241):
        x = 0.14 + 0.72 * i / 240
        y = base_y - peak_h * math.exp(-((x - cx) / w) ** 2)
        pts.append((x * S, y))
    lw = int(S * 0.052)
    d.line(pts, fill=CURVE, width=lw, joint="curve")
    for p in (pts[0], pts[-1]):          # 圆头端点
        d.ellipse([p[0] - lw / 2, p[1] - lw / 2,
                   p[0] + lw / 2, p[1] + lw / 2], fill=CURVE)
    # 峰顶橙色 Marker（白边圆点）
    mx, my = pts[120]
    r, ring = S * 0.062, S * 0.018
    d.ellipse([mx - r - ring, my - r - ring, mx + r + ring, my + r + ring],
              fill=CURVE)
    d.ellipse([mx - r, my - r, mx + r, my + r], fill=MARKER)

    png_path = os.path.join(OUT_DIR, "icon.png")
    img.resize((256, 256), Image.LANCZOS).save(png_path)
    ico_path = os.path.join(OUT_DIR, "icon.ico")
    img.save(ico_path, format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                    (64, 64), (128, 128), (256, 256)])
    print("已生成:", png_path)
    print("已生成:", ico_path)


if __name__ == "__main__":
    main()
