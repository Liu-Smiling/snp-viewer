# SNP Viewer —— S 参数曲线分析工具

一款基于 **PyQt5 + scikit-rf + matplotlib** 的桌面端射频 S 参数（Touchstone `.sNp`）曲线分析工具，中文界面，WinUI3 / Fluent 风格。面向射频工程师的日常场景：多文件 S 参数对比绘图、TDR/TDT 时域分析、校准与校准比对、晶圆 Bin Map / Umap 色阶图、压缩包内文件检索等。

![主界面](docs/screenshots/main_db.png)

## 功能特性

### 文件与数据加载
- 支持 Touchstone `.s1p` ~ `.s8p`、`.ts`，以及 CITIfile（`.cti/.citi`）、MDIF（`.mdf`）仿真格式
- **压缩包免解压直读**：直接打开 zip / rar 中的 SNP 文件（7z 自动解压到临时目录），可把整个压缩包或文件夹拖进窗口，自动深度检索全部 SNP
- 多文件批量加载走**多进程并行解析**（worker 数按 CPU 核数与可用内存自适应）
- 文件管理窗口：重命名别名、勾选、批量导出选中文件到目录

### 绘图与交互
- 9 种图表类型：幅度 (dB)、相位 (°)、群延时 (ns)、驻波比 (SWR)、实部、虚部、**TDR 阻抗**、**TDT 传输**、**史密斯圆图**（手绘归一化网格，悬停显示 Γ 与归一化阻抗）
- TDR/TDT 基于 skrf `step_response`（Hamming 窗），非等距频点自动重采样
- 多标签页：可拖动排序、双击重命名、每页独立图表类型与曲线集，支持"按 S 参数分标签页绘制"
- 标记（Marker）：点击曲线在真实采样点加标记，右侧面板表格管理
- 常数线：X/Y 常数线自动计算与各曲线的交点并列成表
- 悬停拾取：鼠标靠近曲线显示最近点坐标 tooltip（按线段投影精确计算）
- 缩放/平移：右键拖框放大、左键框选放大、中键平移、滚轮以光标为中心缩放
- 双击图中标题/轴名直接编辑；支持自定义频率单位、网格间隔
- 图像导出 PNG/SVG/PDF/JPG（200 dpi），`Ctrl+C` 复制图像到剪贴板
- 大数据流畅：LTTB 降采样、超过 60 条曲线自动合并批量渲染、显示缓存

![史密斯圆图](docs/screenshots/smith.png)
![标记与右侧面板](docs/screenshots/markers.png)

### 高级分析工具
- **校准（SOL / SOLT）**：单端口 / 双端口校准，标准件从已加载网络中选取，理想件自动生成，校准结果以"[校准]"后缀注入内存网络
- **等效电路提取（Vector Fitting）**：对单条 S 参数做矢量拟合，拟合曲线虚线叠加显示 RMS 误差，可**导出 SPICE 子电路（.sp）**
- **理论元件对比**：生成理想串联/并联 R/L/C 理论曲线与实测对比，元件值支持工程单位（如 `1n`、`4.7p`）
- **校准比对（独立窗口）**：多文件夹校准件（Short/Open/Load/Thru）对比与 **Gap 分析**，第一个文件夹为基准（★），可设 spec (dB) 判定 Pass/Fail，配置可保存复用

![校准比对](docs/screenshots/calcompare.png)

### 晶圆分析
- **Wafer Bin Map**：从 Excel 读取 LOT/WAFER/DIE X/DIE Y/BIN（Bin 1 视为 Pass），生成晶圆 Bin 分布图；支持点选/框选 Die、复测视图（复测前/后/恢复）、Bin 统计；选中 Die 可一键拼查找串检索并导入对应 SNP 绘图；可**导出自包含交互式 HTML**
- **Umap 色阶图**：晶圆数值参数（GAIN/NF/PAE 等）分布色阶图，多参数列切换，多种色图与颜色范围策略（自动 / 中位值±Nσ / 手动 / 离散色带），所有 Map 可统一颜色范围

![Wafer Bin Map](docs/screenshots/wafermap.png)

### 文件查找（Ctrl+F）
- 在文件夹和 zip/7z/rar 压缩包中**深度检索** SNP 文件
- 条件表格按"连接符 + 多列"拼查找串，支持从 Excel 粘贴/导入条件，也支持正则匹配文件名
- 预过滤使用 Aho-Corasick 自动机，后台线程 + 多进程并行扫描
- 重复匹配策略：全部导入 / 修改时间最新最旧 / 文件名时间最新最旧
- 检索结果勾选后一键导入 SNP 文件列表

![文件查找](docs/screenshots/finder.png)

### 其他
- 项目文件 `.snpproj`（JSON）：保存文件列表、别名、全部标签页的完整画布状态（图表类型、曲线、颜色、标记、常数线等），随时恢复工作现场
- 双主题：Fluent（默认）/ 液态玻璃，自动记忆
- 全局异常捕获弹窗，不闪退、可复制 traceback
- 启动欢迎页（随机风景图 + 小技巧）
- 高 DPI 支持，全部图标 QPainter 手绘 4 倍超采样

## 运行环境

- Windows（主要目标平台，Linux/macOS 理论上可运行但未测试）
- Python 3.10+

## 安装与运行

```bash
git clone https://github.com/Liu-Smiling/snp-viewer.git
cd snp-viewer

python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
# source .venv/bin/activate

pip install -r requirements.txt
python main.py
```

`demo_data/` 目录自带示例数据（`.s2p/.s4p/.s5p`、晶圆演示 Excel、示例项目 `1.snpproj`），可直接拖入窗口体验。

## 快速上手

1. **加载文件**：点「文件 → 打开文件」，或直接把 SNP 文件 / 文件夹 / 压缩包拖进窗口
2. **绘图**：左侧勾选文件和 S 参数，点「绘制到当前标签页」；多选文件 × 多选参数可一次性画多条曲线
3. **切换图表类型**：标签页顶部的下拉框切换 幅度/相位/群延时/SWR/TDR/TDT/史密斯圆图 等
4. **标记**：点工具栏「标记」进入标记模式，在曲线上点击添加；右侧「标记」页管理
5. **保存图像**：`Ctrl+S` 或工具栏「保存图像」；`Ctrl+C` 直接复制图像
6. **保存项目**：「文件 → 保存项目」把当前所有标签页存为 `.snpproj`，下次一键恢复

### 常用快捷键

| 快捷键 | 功能 |
|---|---|
| `Tab` | 新建标签页 |
| `Ctrl+S` | 保存图像 |
| `Ctrl+C` | 复制图像到剪贴板 |
| `Ctrl+F` | 文件查找 |
| `Ctrl+M` | 文件管理 |
| `Ctrl+G` | Wafer Bin Map |
| `Del` / 右键 | 删除选中文件或曲线 |

更多细节见软件内「高级工具 → 使用说明」（内置 10 章帮助文档）。

## 打包为 exe（Nuitka）

```bash
python scripts/build_nuitka.py
```

输出 `dist/main.dist/SNPViewer.exe`（standalone 模式，启动快，免 Python 环境）。

## 开发与测试

```bash
# offscreen 全功能自检（走主窗口全流程并截图到 scripts/shots/）
python scripts/selftest.py

# 打包环境冒烟测试
python scripts/pkg_smoke.py
```

## 目录结构

```
├── main.py               # 程序入口
├── requirements.txt
├── snp_viewer/           # 主程序包
│   ├── main_window.py    # 主窗口（文件操作、标签页、工具栏）
│   ├── plot_canvas.py    # 绘图画布（9 种图表、交互、性能优化）
│   ├── models.py         # 网络加载（Touchstone/CITIfile/MDIF/压缩包）
│   ├── panels.py         # 左右面板（文件列表、曲线/标记/常数线）
│   ├── advanced.py       # 校准 / Vector Fitting / 理论元件对比 / 帮助
│   ├── calcompare.py     # 校准比对（Gap 分析）
│   ├── wafermap.py       # Wafer Bin Map + 交互式 HTML 导出
│   ├── umap.py           # Umap 色阶图
│   ├── finder.py         # 文件查找（深度检索压缩包）
│   ├── excel_io.py       # Excel 读取 + 多进程池
│   ├── dialogs.py        # 文件管理等对话框
│   ├── style.py          # Fluent / 液态玻璃主题
│   └── ...
├── scripts/              # 打包、自检、冒烟、演示数据生成脚本
├── demo_data/            # 示例数据
└── docs/screenshots/     # README 截图
```

## 技术栈

PyQt5 · scikit-rf · matplotlib · numpy · polars + fastexcel（Excel 解析）· py7zr / rarfile（压缩包）· Nuitka（打包）

## License

[MIT](LICENSE)
