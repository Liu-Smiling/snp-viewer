"""生成 Wafer Bin Map / Umap 功能的演示数据。

输出到 demo_data/wafermap/：
- wafer_bins.xlsx  —— BinData 表：LOT_ID / WAFER / DIE_X / DIE_Y / BIN
  + GAIN / NF / PAE 三个数值参数列（Umap 色阶图演示用，带径向梯度与
  随机起伏，fail die 相应恶化），两片 wafer（L01_W01、L01_W02），
  圆形边缘裁切，Bin 1 为 Pass，其余为 "数字:描述" 形式的 fail bin；
- snp/  —— 每个 die 对应一个两端口 .s2p 文件，
  文件名 DUT_L01_W01_<x>_<y>_<日期>_<时间>.s2p（含 LOT_WAFER_X_Y 查找串），
  S21 为带通响应，中心频率/带宽随 die 坐标变化，fail die 增益恶化；
  W02 只生成约 7 成文件，演示“未匹配到文件”的情况。

运行：./.venv/Scripts/python.exe scripts/make_wafer_demo.py
"""
import os
import random

import numpy as np
import skrf as rf
import xlsxwriter

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__),
                                     "..", "demo_data", "wafermap"))
SNP_DIR = os.path.join(ROOT, "snp")
XLSX = os.path.join(ROOT, "wafer_bins.xlsx")

LOT = "L01"
WAFERS = ("W01", "W02")
RADIUS = 6.2                      # 圆形 wafer 半径（die 数）
# (bin 号, 描述, 概率)；Bin 1 为 Pass
BIN_DEFS = [(1, "", 0.80),
            (2, "OpenFail", 0.06),
            (3, "ShortFail", 0.05),
            (4, "LeakHigh", 0.05),
            (5, "LowGain", 0.04)]


def pick_bin(rng):
    r, acc = rng.random(), 0.0
    for b, desc, p in BIN_DEFS:
        acc += p
        if r <= acc:
            return b, desc
    return 1, ""


def make_params(x, y, bin_num, rng):
    """Umap 演示用的数值参数：GAIN/NF/PAE。

    带径向梯度（中心好、边缘差）与随机起伏；fail die 相应恶化。"""
    r2 = (x * x + y * y) ** 0.5 / RADIUS          # 0..1，圆心到边缘
    bad = bin_num != 1
    gain = 18.0 - 2.5 * r2 + rng.gauss(0, 0.4) - (3.0 if bad else 0.0)
    nf = 1.2 + 0.8 * r2 + rng.gauss(0, 0.08) + (0.9 if bad else 0.0)
    pae = 42.0 - 6.0 * r2 + rng.gauss(0, 1.2) - (8.0 if bad else 0.0)
    return round(gain, 3), round(nf, 3), round(pae, 3)


def make_snp(path, x, y, bin_num, rng):
    """带通两端口：中心频率随 X、带宽随 Y 变化，fail die 增益恶化。"""
    freq = rf.Frequency(1, 10, 101, "GHz")
    f = freq.f / 1e9
    fc = 4.8 + 0.12 * x + rng.normal(0, 0.05)
    bw = 2.2 + 0.06 * y
    resp = 1.0 / (1.0 + ((f - fc) / (bw / 2)) ** 4)      # 四阶带通
    gain = 1.0 if bin_num == 1 else 0.55 + 0.1 * rng.random()
    s21 = gain * resp * (1 + 0.02 * rng.standard_normal(len(f)))
    s11 = 0.05 + 0.25 * (1 - resp) + 0.01 * rng.standard_normal(len(f))
    s = np.zeros((len(f), 2, 2), dtype=complex)
    s[:, 1, 0] = s[:, 0, 1] = s21
    s[:, 0, 0] = s[:, 1, 1] = s11
    ntwk = rf.Network(frequency=freq, s=s, z0=50,
                      name=os.path.splitext(os.path.basename(path))[0])
    ntwk.write_touchstone(path)


def main():
    os.makedirs(SNP_DIR, exist_ok=True)
    rng = random.Random(42)
    nrng = np.random.default_rng(42)

    dies = []          # (wafer, x, y, bin_str, gain, nf, pae)
    n_files = 0
    for wafer in WAFERS:
        for x in range(-6, 7):
            for y in range(-6, 7):
                if (x * x + y * y) ** 0.5 > RADIUS:
                    continue
                b, desc = pick_bin(rng)
                gain, nf, pae = make_params(x, y, b, rng)
                dies.append((wafer, x, y,
                             f"{b}:{desc}" if desc else str(b),
                             gain, nf, pae))
                # W01 全部生成，W02 约 7 成（演示未匹配）
                if wafer == "W02" and rng.random() < 0.3:
                    continue
                ts = f"202405{rng.randint(10, 12)}_" \
                     f"{rng.randint(8, 18):02d}{rng.randint(0, 59):02d}" \
                     f"{rng.randint(0, 59):02d}"
                name = f"DUT_{LOT}_{wafer}_{x}_{y}_{ts}.s2p"
                make_snp(os.path.join(SNP_DIR, name), x, y, b, nrng)
                n_files += 1

    wb = xlsxwriter.Workbook(XLSX)
    ws = wb.add_worksheet("BinData")
    ws.write_row(0, 0, ["LOT_ID", "WAFER", "DIE_X", "DIE_Y", "BIN",
                        "GAIN", "NF", "PAE"])
    for i, (wafer, x, y, bin_str, gain, nf, pae) in enumerate(dies, 1):
        ws.write_row(i, 0, [LOT, wafer, x, y, bin_str, gain, nf, pae])
    wb.close()

    n_pass = sum(1 for d in dies if d[3] == "1")
    print(f"Excel: {XLSX}（{len(dies)} die，Pass {n_pass}）")
    print(f"SNP : {SNP_DIR}（{n_files} 个文件）")


if __name__ == "__main__":
    main()
