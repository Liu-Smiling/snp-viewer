"""生成演示用 Touchstone 文件（demo_data/ 目录）。"""
import os

import numpy as np
import skrf as rf

OUT = os.path.join(os.path.dirname(__file__), "..", "demo_data")


def write_2port(path, f, s11, s21):
    s = np.zeros((len(f), 2, 2), dtype=complex)
    s[:, 0, 0] = s11
    s[:, 1, 0] = s21
    s[:, 0, 1] = s21 * 0.9            # 弱互易差异
    s[:, 1, 1] = s11 * 0.8
    ntwk = rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"), s=s, z0=50)
    ntwk.write_touchstone(path)


def main():
    os.makedirs(OUT, exist_ok=True)
    f = np.linspace(0.5e9, 10e9, 801)

    # 带通滤波器 A：中心 4 GHz
    tc = 0.8e-9
    mag = np.exp(-((f - 4e9) / 1.2e9) ** 2)
    s21 = mag * np.exp(-1j * 2 * np.pi * f * tc)
    s11 = 0.35 * (1 - mag) * np.exp(-1j * 2 * np.pi * f * tc * 1.7 + 0.5)
    write_2port(os.path.join(OUT, "filter_a.s2p"), f, s11, s21)

    # 带通滤波器 B：中心 6 GHz，更宽
    mag = np.exp(-((f - 6e9) / 1.8e9) ** 2)
    s21 = mag * np.exp(-1j * 2 * np.pi * f * 1.3e-9)
    s11 = 0.3 * (1 - mag) * np.exp(-1j * 2 * np.pi * f * 2.2e-9 + 1.1)
    write_2port(os.path.join(OUT, "filter_b.s2p"), f, s11, s21)

    # 低噪放：宽带增益 + 纹波
    mag = 10 ** (12 / 20) * (1 + 0.06 * np.sin(2 * np.pi * f / 0.7e9))
    s21 = mag * np.exp(-1j * 2 * np.pi * f * 2.5e-9)
    s11 = 0.12 * np.exp(-1j * 2 * np.pi * f * 1.1e-9)
    write_2port(os.path.join(OUT, "lna.s2p"), f, s11, s21)

    # 4 端口器件（差分示例）
    s = np.zeros((len(f), 4, 4), dtype=complex)
    rng = np.random.default_rng(7)
    for i in range(4):
        s[:, i, i] = 0.1 * np.exp(-1j * 2 * np.pi * f * (1 + 0.2 * i) * 1e-9)
        for j in range(4):
            if i != j:
                m = 0.5 * np.exp(-((f - (3 + i + j) * 1e9) / 2.5e9) ** 2)
                s[:, i, j] = m * np.exp(-1j * 2 * np.pi * f * (0.6 + 0.1 * i) * 1e-9)
    ntwk = rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"), s=s, z0=50)
    ntwk.write_touchstone(os.path.join(OUT, "dut_4port.s4p"))

    # 5 端口器件（验证多端口弹窗快选）
    n5 = 5
    s = np.zeros((len(f), n5, n5), dtype=complex)
    for i in range(n5):
        s[:, i, i] = 0.08 * np.exp(-1j * 2 * np.pi * f * (1 + 0.15 * i) * 1e-9)
        for j in range(n5):
            if i != j:
                m = 0.4 * np.exp(-((f - (2.5 + 0.8 * (i + j)) * 1e9) / 2.0e9) ** 2)
                s[:, i, j] = m * np.exp(-1j * 2 * np.pi * f
                                        * (0.5 + 0.1 * (i + j)) * 1e-9)
    ntwk = rf.Network(frequency=rf.Frequency.from_f(f, unit="Hz"), s=s, z0=50)
    ntwk.write_touchstone(os.path.join(OUT, "dut_5port.s5p"))

    print("已生成:", *sorted(os.listdir(OUT)), sep="\n  ")


if __name__ == "__main__":
    main()
