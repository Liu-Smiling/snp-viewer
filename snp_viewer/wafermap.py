"""Wafer Bin Map：从 Excel 读取 LOT/WAFER/DIE/BIN 数据，分图绘制 Wafer Map，
选片后拼接查找串检索 SNP 并导入绘图。

- Excel 用 fastexcel 解析、polars 处理（见 excel_io），多文件/多 Sheet
  多进程并行读取；按 5 个角色列（LOT ID/WAFER ID/DIE X/DIE Y/BIN）
  读取，SITE 角色列可选（Bin 统计按 site 分列），
  不同文件/Sheet 的同名角色列纵向拼接；
- BIN 支持纯数字或 “数字:描述” 格式，Bin 1 视为 Pass（默认绿色 #107c10）；
- 每个 (LOT, WAFER) 分组一张 Map（imshow 栅格绘制，大 die 数也快）；
- Map 窗口支持点选/框选 Die，用自定义连接符拼成查找串，
  复用 finder 的深度检索（文件夹 + zip/7z/rar）与重复匹配策略导入 SNP；
  选点表格可弹出为独立窗口（关闭后自动嵌回）；
- 分组可批量打开，并可导出自包含的交互式 HTML 网页（SVG 栅格 + 悬浮提示）；
- 角色列默认值保存在 QSettings；主窗口复用本窗口实例，关闭后重开数据不丢。
"""
import colorsys
import html as html_mod
import json
import os
import random

import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.colors import ListedColormap
from matplotlib.patches import Rectangle
from PyQt5.QtCore import Qt, QSettings, QUrl, pyqtSignal
from PyQt5.QtGui import QColor, QCursor, QDesktopServices, QGuiApplication, \
    QKeySequence
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                             QColorDialog, QComboBox,
                             QDialog, QFileDialog, QHBoxLayout, QHeaderView,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem,
                             QProgressBar, QPushButton,
                             QScrollArea, QShortcut, QSpinBox, QSplitter,
                             QTableWidget,
                             QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)

from . import finder
from . import msgbox
from .excel_io import df_rows as _df_rows
from .excel_io import parallel_map as _parallel_map
from .excel_io import parse_bin  # noqa: F401 - selftest 等从这里导入
from .excel_io import wafer_pair_rows as _wafer_pair_rows
from .excel_io import wafer_pair_sheet as _wafer_pair_sheet
from .icons import color_icon, get_icon
from .models import parse_param
from .panels import DropListWidget, attach_delete_menu

ROLES = ["LOT ID", "WAFER ID", "DIE X", "DIE Y", "BIN"]
SITE_ROLE = "SITE"          # 可选角色列：测试 Site（Bin 统计按 site 分列显示）
PASS_BIN = 1
PASS_COLOR = "#107c10"

EXCEL_FILTER = "Excel 文件 (*.xlsx *.xlsm *.xls);;所有文件 (*)"

# 两处 Bin 面板（主窗口配色表 / Map 显示开关表）共用的列定义：
# Bin / 描述 / Die 数量 / 比例 / 复测回来数量 / 复测回来比例（比例两位小数）；
# 数据带 SITE 列时，每个 site 再追加「Site N 比例 / Site N 复测回来比例」两列
BIN_TBL_COLS = ["Bin", "描述", "Die 数量", "比例", "复测回来", "复测回来比例"]


def make_bin_tbl():
    """新建 Bin 表格：不可编辑；列宽先按内容自适应一次，之后保留用户拖动
    调整的宽度（_fit_done 标记）。"""
    tbl = QTableWidget(0, len(BIN_TBL_COLS))
    tbl.setHorizontalHeaderLabels(BIN_TBL_COLS)
    tbl.verticalHeader().setVisible(False)
    tbl.setEditTriggers(QTableWidget.NoEditTriggers)
    hh = tbl.horizontalHeader()
    hh.setSectionResizeMode(QHeaderView.Interactive)   # 允许用户拖宽/拖窄
    hh.setStretchLastSection(False)
    return tbl


def _num_item(text):
    """数值列单元格：右对齐，多位数字列上下行读数方便。"""
    it = QTableWidgetItem(text)
    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return it


def _site_sort_key(s):
    """site 排序键：纯数字按数值排前，其余按字符串排后。"""
    return (0, int(s)) if str(s).isdigit() else (1, str(s))


def site_columns(rows):
    """数据中出现的 site 值（排序后）；未选 SITE 角色列（行无 site）时为空。"""
    return sorted({r.get("site", "") for r in rows if r.get("site")},
                  key=_site_sort_key)


def set_bin_tbl_sites(tbl, sites):
    """按 site 列表调整 Bin 表格列数与表头：每个 site 追加比例/复测回来
    比例两列；列定义变化时重置自适应标记，重新按内容列宽一次。"""
    headers = BIN_TBL_COLS + [h for s in sites for h in
                              (f"Site {s} 比例", f"Site {s} 复测回来比例")]
    if getattr(tbl, "_headers", None) != headers:
        tbl.setColumnCount(len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl._headers = headers
        tbl._fit_done = False


def _cache_lookup(cache, path, sheet):
    """读取列名时缓存的整表 DataFrame：(path, sheet) -> (mtime, df)。
    文件 mtime 变了（外部改过重存）视为失效，返回 None 走重新读取。"""
    if not cache:
        return None
    ent = cache.get((path, sheet))
    if not ent:
        return None
    mt, df = ent
    try:
        if mt is None or os.path.getmtime(path) != mt:
            return None
    except OSError:
        return None
    return df


def read_wafer_data(paths, sheets, role_map, progress_cb=None, cache=None):
    """按角色列读取 Excel 数据，同角色列跨文件/Sheet 纵向拼接。

    role_map: {角色: 列名}；sheets: 要读取的 sheet 名列表。
    SITE 角色可选：role_map 给出 SITE 列时行带 site 值（某 Sheet 无此列
    不跳过，该行 site 为 ''），未给出时行 site 均为 ''。
    cache: 可选的整表缓存（见 _cache_lookup），读取列名时 fastexcel
    本来就把整个 sheet 解析完了，这里命中缓存直接取角色列，
    不再把同一 sheet 重复解析一遍。
    5 个角色列不全的 sheet 跳过。返回 (rows, skipped)：
    rows = [dict(lot, wafer, x, y, bin_num, bin_desc, site)]，
    skipped = [跳过的 "文件 / sheet" 描述]。

    性能：未命中缓存的 (文件, Sheet) 用多进程并行解析（见 excel_io），
    结果按原 (文件 × Sheet) 顺序拼接，复测前后等顺序语义不变。
    """
    rows, skipped = [], []
    pairs = [(p, s) for p in paths for s in sheets]
    total = max(len(pairs), 1)
    cols = [role_map[r] for r in ROLES]
    site_col = (role_map.get(SITE_ROLE) or "").strip() or None

    # 先查缓存：命中的直接取列，未命中的收集起来交给多进程
    cached, todo = {}, []
    for i, (p, sheet) in enumerate(pairs):
        df = _cache_lookup(cache, p, sheet)
        if df is not None:
            cached[i] = df
        else:
            todo.append(i)

    done = [len(cached)]
    results = {}
    if todo:
        args = [(pairs[i][0], pairs[i][1], cols, site_col) for i in todo]

        def tick(d, t):
            if progress_cb:
                progress_cb(done[0] + d, total)

        for i, res in zip(todo, _parallel_map(
                _wafer_pair_rows, args, progress_cb=tick)):
            results[i] = res

    for i, (p, sheet) in enumerate(pairs):
        base = os.path.basename(p)
        if i in cached:                     # 命中整表缓存：校验角色列后取列
            df = cached[i]
            if not all(c in df.columns for c in cols):
                skipped.append(f"{base} / {sheet}（角色列不全）")
                continue
            # 切片带上 site 列（去重防止与角色列重复选择时出错）
            take = list(dict.fromkeys(
                cols + ([site_col]
                        if site_col and site_col in df.columns else [])))
            rows.extend(_df_rows(df[take], cols, site_col))
        else:
            r, skip = results[i]
            if skip:
                skipped.append(f"{base} / {sheet}（{skip}）")
            else:
                rows.extend(r)
    return rows, skipped


def random_bin_color():
    """与 WinUI 调色板和谐的随机色（中饱和、中高亮度）。

    避开绿色 hue 区间：Pass(Bin 1) 固定绿色 #107c10，失效 Bin 再随机到
    接近绿的颜色会看不清、易与合格 die 混淆。"""
    while True:
        h = random.random()
        if not 0.20 <= h <= 0.46:       # 约 72°~166°，绿色及邻近的黄绿/青
            break
    r, g, b = colorsys.hsv_to_rgb(h, 0.55, 0.85)
    return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"


def _esc(s):
    return html_mod.escape(str(s), quote=True)


def write_maps_html(path, groups, bin_colors, selections=None,
                    die_aspect=False):
    """把分组 Bin Map 写成自包含交互网页（WinUI3 风格，SVG 栅格）。

    网页功能：
    - 点击右侧 Bin 图例切换该 Bin 显示，支持全开 / 全关；
    - 视图模式：展开（全部 Map 平铺）/ 切换（按钮切换单张）/ 叠图；
    - 叠图：所有 Map 按坐标叠加，选中的 Bin 在多张 Map 同坐标出现时
      颜色随片数加深；可设阈值（≥N 片相同失效才突出，低于阈值不突出），
      未选中或未达阈值的 die 显示为单一灰色；
    - 复测（同一坐标多次测试）：可切换 复测后 / 复测前 / 复测恢复 视图；
      复测恢复视图只突出“复测前 Fail、复测后 Pass”的 die（按复测前
      Bin 着色，悬浮可见复测前失效 Bin），其余 die 显示灰色；
      Bin 图例显示复测回来率（复测前失效率 − 复测后失效率），可参与排序；
    - 「Die 反比」开关：die 宽:高 = Y 方向数:X 方向数（反比，与软件内
      「Die 按 X/Y 反比」一致），关闭为正方形 die；无需重新导出即可切换；
    - 已打开的 Map 的选中 Die 以红框标出。

    groups: {(lot, wafer): [row...]}；selections: 可选，{(lot, wafer): {(x, y)}}；
    die_aspect: 「Die 反比」开关的初始状态（一般跟随软件内的勾选）。
    返回导出的 Map 数量。"""
    selections = selections or {}
    maps, cards = [], []
    bin_count, bin_desc_map = {}, {}
    first_bin, last_bin = {}, {}      # (lot,wafer,x,y) -> 复测前/后的 bin
    has_retest = False
    for (lot, waf), rows in sorted(groups.items()):
        xs = sorted({r["x"] for r in rows})
        ys = sorted({r["y"] for r in rows})
        if not xs or not ys:
            continue
        x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
        wpx, hpx = x1 - x0 + 1, y1 - y0 + 1
        sel = selections.get((lot, waf), set())
        rects = [f'<rect x="0" y="0" width="{wpx}" height="{hpx}" fill="#f3f3f3"/>']
        counts = {}
        jrows = []
        # 复测标记：同坐标第一次为复测前，最后一次为复测后
        f_at, l_at = {}, {}
        for r in rows:
            k = (r["x"], r["y"])
            f_at.setdefault(k, r)
            l_at[k] = r
            gk = (lot, waf, r["x"], r["y"])
            first_bin.setdefault(gk, r["bin_num"])
            last_bin[gk] = r["bin_num"]
        if len(rows) > len(f_at):
            has_retest = True
        rec = {k: f_at[k]["bin_num"] for k in f_at
               if f_at[k]["bin_num"] != PASS_BIN
               and l_at[k]["bin_num"] == PASS_BIN}
        for r in rows:
            b = r["bin_num"]
            counts[b] = counts.get(b, 0) + 1
            bin_count[b] = bin_count.get(b, 0) + 1
            if r["bin_desc"] and b not in bin_desc_map:
                bin_desc_map[b] = r["bin_desc"]
            jrows.append([r["x"], r["y"], b, r["bin_desc"]])
            k = (r["x"], r["y"])
            # 复测视图切换用的数据属性：首/末次出现、恢复坐标的复测前 Bin
            attrs = ""
            if r is f_at[k]:
                attrs += ' data-f="1"'
                if k in rec:
                    attrs += f' data-r="{rec[k]}"'
            if r is l_at[k]:
                attrs += ' data-l="1"'
                if k in rec:
                    attrs += ' data-rc="1"'
            if k in rec and r is f_at[k]:
                l = l_at[k]
                tip = (f"({r['x']}, {r['y']})  复测恢复：复测前 Bin {b}"
                       + (f"：{r['bin_desc']}" if r["bin_desc"] else "")
                       + f" → 复测后 Bin {l['bin_num']}"
                       + (f"：{l['bin_desc']}" if l["bin_desc"] else ""))
            else:
                tip = f"({r['x']}, {r['y']})  Bin {b}"
                if r["bin_desc"]:
                    tip += f"：{r['bin_desc']}"
            if (r["x"], r["y"]) in sel:
                tip += "  [已选]"
            stroke = (' stroke="#e81123" stroke-width="0.14"'
                      if (r["x"], r["y"]) in sel else "")
            # Y 轴向下递增（与软件内默认视图一致）：y = 行号 - 最小行号
            rects.append(
                f'<rect data-b="{b}"{attrs} x="{r["x"] - x0}" y="{r["y"] - y0}"'
                f' width="1" height="1" fill="{bin_colors.get(b, "#999999")}"'
                f"{stroke}><title>{_esc(tip)}</title></rect>")
        maps.append({"lot": lot, "wafer": waf, "rows": jrows})
        n_pass = counts.get(PASS_BIN, 0)
        total = len(rows)
        yield_pc = f"{n_pass / total * 100:.1f}%" if total else "-"
        # Die 反比缩放因子：宽:高 = Y 数:X 数 -> 宽乘 fx（Y 数/X 数），
        # 高不变；网页端 toggleAspect() 据此改 <g> transform 与 viewBox
        fx = hpx / wpx
        cards.append(f"""
<section class="card">
  <h2>LOT {_esc(lot)} <span class="dim">/</span> Wafer {_esc(waf)}</h2>
  <div class="badges">
    <span>共 {total} die</span><span class="pass">Pass {n_pass}</span>
    <span>良率 {yield_pc}</span><span>已选 {len(sel)}</span>
  </div>
  <svg class="map" viewBox="0 0 {wpx} {hpx}" preserveAspectRatio="xMidYMid meet"
    data-w="{wpx}" data-h="{hpx}" data-s="{fx:.6g}">
    <g class="mapg">{''.join(rects)}</g>
  </svg>
</section>""")
    # 复测回来率：复测前失效率 − 复测后失效率（按物理 die 数归一）
    n_die = len(first_bin)
    rates = {}
    if has_retest and n_die:
        cf, cl = {}, {}
        for b in first_bin.values():
            cf[b] = cf.get(b, 0) + 1
        for b in last_bin.values():
            cl[b] = cl.get(b, 0) + 1
        rates = {b: (cf.get(b, 0) - cl.get(b, 0)) / n_die * 100
                 for b in set(cf) | set(cl)}
    data = {"maps": maps,
            "retest": has_retest,
            "bins": [{"num": b, "desc": bin_desc_map.get(b, ""),
                      "color": bin_colors.get(b, "#999999"),
                      "count": bin_count[b],
                      "rec": round(rates.get(b, 0.0), 2)}
                     for b in sorted(bin_count)]}
    data_js = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wafer Bin Map</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei",
         sans-serif; background: #f3f3f3; color: #1b1b1b; padding: 32px 24px; }
  .wrap { max-width: 1120px; margin: 0 auto; }
  header h1 { font-size: 26px; font-weight: 600; color: #1b1b1b; }
  header p { color: #5f5f5f; margin-top: 4px; font-size: 13.5px; }
  /* 工具栏（WinUI 命令栏） */
  .cmdbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap;
            margin: 18px 0; padding: 10px 12px; background: #fdfdfd;
            border: 1px solid #e5e5e5; border-radius: 8px;
            box-shadow: 0 1px 2px rgba(0,0,0,0.04); }
  .seg { display: inline-flex; background: #ececec; border-radius: 8px;
         padding: 3px; gap: 2px; }
  .seg button { border: none; background: transparent; padding: 5px 16px;
                font-size: 13px; border-radius: 6px; cursor: pointer;
                color: #424242; font-family: inherit; }
  .seg button.on { background: #ffffff; color: #0067c0; font-weight: 600;
                   box-shadow: 0 1px 3px rgba(0,0,0,0.12); }
  .btn { padding: 6px 14px; font-size: 13px; border-radius: 6px; cursor: pointer;
         border: 1px solid #d1d1d1; background: #fdfdfd; color: #1b1b1b;
         font-family: inherit; }
  .btn:hover { background: #f5f5f5; }
  .btn.primary { background: #0067c0; border-color: #0067c0; color: #fff; }
  .btn.primary:hover { background: #1975c5; }
  .layout { display: flex; gap: 16px; align-items: flex-start; }
  .main { flex: 1 1 auto; min-width: 0; }
  /* 右侧 Bin 图例面板 */
  .side { flex: 0 0 268px; background: #fdfdfd; border: 1px solid #e5e5e5;
          border-radius: 8px; padding: 12px; position: sticky; top: 16px; }
  .side h3 { font-size: 13.5px; font-weight: 600; margin-bottom: 4px; }
  .side .hint { font-size: 12px; color: #757575; margin-bottom: 8px; }
  #binSearch { width: 100%; padding: 6px 9px; font-size: 12.5px;
               border: 1px solid #d1d1d1; border-radius: 6px;
               margin-bottom: 8px; font-family: inherit; }
  #binSearch:focus { outline: none; border-color: #0067c0; }
  /* Bin 多（>100）时滚动显示，compact 紧凑模式防止页面溢出 */
  #legend { max-height: calc(100vh - 280px); overflow-y: auto;
            scrollbar-width: thin; }
  #legend.compact .chip { padding: 3px 6px; font-size: 12px; margin-bottom: 2px; }
  #legend.compact .chip .sw { width: 11px; height: 11px; }
  .chip { display: flex; align-items: center; gap: 8px; width: 100%;
          padding: 7px 9px; margin-bottom: 5px; font-size: 13px;
          border: 1px solid #e5e5e5; border-radius: 6px; background: #fff;
          cursor: pointer; color: #6b6b6b; font-family: inherit;
          text-align: left; }
  .chip.on { color: #1b1b1b; border-color: #c7c7c7; }
  .chip .sw { width: 14px; height: 14px; border-radius: 4px; flex: none;
              box-shadow: inset 0 0 0 1px rgba(0,0,0,0.12); }
  .chip:not(.on) .sw { filter: grayscale(0.9); opacity: 0.45; }
  .chip .cnt { margin-left: auto; font-size: 12px; color: #8a8a8a;
               white-space: nowrap; }
  .chip .ck { width: 15px; font-weight: 700; color: #0067c0; }
  .chip:not(.on) .ck { visibility: hidden; }
  .side .row { display: flex; gap: 6px; margin-top: 8px; }
  .side .row .btn { flex: 1; padding: 5px 0; font-size: 12.5px; }
  /* Map 卡片 */
  .card { margin-bottom: 16px; padding: 16px 18px; background: #ffffff;
          border: 1px solid #e5e5e5; border-radius: 8px;
          box-shadow: 0 1px 3px rgba(0,0,0,0.05); }
  .card h2 { font-size: 15.5px; font-weight: 600; }
  .dim { color: #8a8a8a; }
  .badges { display: flex; gap: 8px; margin: 10px 0 12px; flex-wrap: wrap; }
  .badges span { font-size: 12px; padding: 3px 10px; border-radius: 999px;
                 background: #eef4fb; color: #2f5f8f; }
  .badges .pass { background: #e7f6ec; color: #107c10; }
  .map { width: 100%; max-width: 660px; background: #f3f3f3;
         border: 1px solid #e5e5e5; border-radius: 6px; display: block; }
  /* 切换模式的 Map 按钮条 */
  #switchBar { display: none; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
  .mapbtn { padding: 6px 14px; font-size: 13px; border-radius: 6px;
            border: 1px solid #d1d1d1; background: #fdfdfd; cursor: pointer;
            font-family: inherit; color: #424242; }
  .mapbtn.on { background: #0067c0; border-color: #0067c0; color: #fff;
               font-weight: 600; }
  /* 叠图 */
  #overlayBox { display: none; }
  #thrBox { display: none; align-items: center; gap: 8px; font-size: 13px;
            color: #424242; }
  #thrBox input { width: 64px; padding: 5px 8px; font-size: 13px;
                  border: 1px solid #d1d1d1; border-radius: 6px;
                  font-family: inherit; }
  #ovstat { font-size: 12.5px; color: #5f5f5f; margin-top: 10px; }
  footer { margin-top: 20px; color: #8a8a8a; font-size: 12.5px; }
  /* 渲染性能：die 方块走硬边光栅化；屏外卡片跳过渲染 */
  .map { shape-rendering: crispEdges; }
  .card { content-visibility: auto; contain-intrinsic-size: auto 420px; }
</style>
<style id="binStyle"></style></head><body>
<div class="wrap">
<header><h1>Wafer Bin Map</h1>
<p>由 SNP Viewer 导出 · 悬浮 Die 查看 Bin 详情 · 红框为软件中选中的 Die ·
点击右侧 Bin 可开关显示</p></header>

<div class="cmdbar">
  <div class="seg">
    <button id="segGrid" class="on" onclick="setMode('grid')">展开</button>
    <button id="segSwitch" onclick="setMode('switch')">切换</button>
    <button id="segOverlay" onclick="setMode('overlay')">叠图</button>
  </div>
  <div class="seg" id="viewSeg" style="display:none">
    <button id="segLast" class="on" onclick="setView('last')">复测后</button>
    <button id="segFirst" onclick="setView('first')">复测前</button>
    <button id="segRec" onclick="setView('rec')">复测恢复</button>
  </div>
  <button class="btn" id="btnGrid" onclick="toggleGrid()">晶格线</button>
  <button class="btn" id="btnAspect" onclick="toggleAspect()"
    title="die 宽:高 = Y 方向数:X 方向数（反比），关闭为正方形 die">Die 反比</button>
  <div id="thrBox">≥&nbsp;<input id="thr" type="number" min="1" value="2"
    onchange="renderOverlay()">&nbsp;片同位相同失效才突出</div>
</div>
<div id="switchBar"></div>

<div class="layout">
  <div class="main">
    <div id="maps">__CARDS__</div>
    <section class="card" id="overlayBox">
      <h2>叠图（全部 Map 同坐标叠加）</h2>
      <div class="badges"><span>选中的 Bin 同坐标重复出现 → 颜色随片数加深</span>
        <span>未选中 / 未达阈值 → 单一灰色</span></div>
      <svg class="map" id="ovsvg" preserveAspectRatio="xMidYMid meet"></svg>
      <div id="ovstat"></div>
    </section>
  </div>
  <aside class="side">
    <h3>Bin 显示开关</h3>
    <div class="hint" id="legendHint">点击可显示 / 隐藏该 Bin（叠图中作为突出对象）</div>
    <input id="binSearch" placeholder="搜索 Bin 号 / 描述…"
           oninput="renderLegend()">
    <div class="row">
      <button class="btn" onclick="sortBins('num')">按 Bin 号</button>
      <button class="btn" onclick="sortBins('cnt')">按失效数量</button>
      <button class="btn" id="btnSortRec" style="display:none"
              onclick="sortBins('rec')">按复测回来率</button>
      <button class="btn" id="btnSortDir"
              onclick="toggleSortDir()">降序 ▼</button>
    </div>
    <div id="legend"></div>
    <div class="row">
      <button class="btn" onclick="setAll(true)">全开</button>
      <button class="btn" onclick="setAll(false)">全关</button>
    </div>
  </aside>
</div>
<footer>共 __N__ 个 Map · 生成于 SNP Viewer</footer>
</div>
<script>
const DATA = __DATA__;
const PASS = 1;
const active = new Set(DATA.bins.map(b => b.num));
let mode = 'grid', curMap = 0, viewMode = 'last';
const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));
if (DATA.retest) {
  $('#viewSeg').style.display = 'inline-flex';
  $('#btnSortRec').style.display = '';
}

function effRows(m) {
  // 当前复测视图下的有效 die 行：复测前=同坐标首次，复测后=末次，
  // 复测恢复=复测前 Fail 且复测后 Pass 的坐标（取其复测前行）
  if (!DATA.retest) return m.rows;
  const first = new Map(), last = new Map();
  m.rows.forEach(r => {
    const k = r[0] + ',' + r[1];
    if (!first.has(k)) first.set(k, r);
    last.set(k, r);
  });
  if (viewMode === 'first') return Array.from(first.values());
  if (viewMode === 'rec') {
    const out = [];
    first.forEach((f, k) => {
      const l = last.get(k);
      if (f[2] !== PASS && l[2] === PASS) out.push(f);
    });
    return out;
  }
  return Array.from(last.values());
}
function setView(v) {
  viewMode = v;
  $('#segLast').classList.toggle('on', v === 'last');
  $('#segFirst').classList.toggle('on', v === 'first');
  $('#segRec').classList.toggle('on', v === 'rec');
  applyAll();
}
function legendScope() {
  // 当前范围的 Bin 计数与总 die 数：切换视图只统计当前片
  const cnt = new Map();
  let total = 0;
  const maps = (mode === 'switch') ? [DATA.maps[curMap]] : DATA.maps;
  maps.forEach(m => effRows(m).forEach(r => {
    cnt.set(r[2], (cnt.get(r[2]) || 0) + 1);
    total++;
  }));
  return { cnt, total };
}
function renderLegend() {
  const box = $('#legend');
  const q = ($('#binSearch').value || '').trim().toLowerCase();
  const { cnt, total } = legendScope();
  box.innerHTML = '';
  box.classList.toggle('compact', DATA.bins.length > 100);   // >100 紧凑模式
  $('#legendHint').textContent = mode === 'switch'
    ? '当前片的 Bin（点击显示 / 隐藏）'
    : '点击可显示 / 隐藏该 Bin（叠图中作为突出对象）';
  DATA.bins.forEach(b => {
    const c = cnt.get(b.num) || 0;
    if (mode === 'switch' && c === 0) return;   // 切换视图只显示当前片的
    const label = `bin ${b.num} ${b.desc || ''}`.toLowerCase();
    if (q && !label.includes(q)) return;        // 快捷搜索过滤
    const pct = total ? (c / total * 100).toFixed(1) : '0.0';
    const el = document.createElement('button');
    el.className = 'chip' + (active.has(b.num) ? ' on' : '');
    const tag = b.num === 1 ? ' (Pass)' : '';
    const recTxt = DATA.retest
      ? ` · 回来率 ${b.rec >= 0 ? '+' : ''}${b.rec.toFixed(1)}%` : '';
    el.innerHTML = `<span class="sw" style="background:${b.color}"></span>` +
      `<span>Bin ${b.num}${tag}${b.desc ? '：' + b.desc : ''}</span>` +
      `<span class="cnt">${c} · ${pct}%${recTxt}</span><span class="ck">✓</span>`;
    el.onclick = () => {
      active.has(b.num) ? active.delete(b.num) : active.add(b.num);
      applyAll();
    };
    box.appendChild(el);
  });
}
function setAll(on) {
  active.clear();
  if (on) DATA.bins.forEach(b => active.add(b.num));
  applyAll();
}
let gridOn = false;                            // 晶格线开关
function toggleGrid() {
  gridOn = !gridOn;
  $('#btnGrid').classList.toggle('primary', gridOn);
  applyAll();
}
// Die 反比开关：宽:高 = Y 数:X 数（每张 Map 的缩放因子存在 svg data-s 上）；
// 通过 <g class="mapg"> 的 scale 变换实现，rect 坐标不变，红框/悬浮不受影响
let aspectOn = __DIE_ASPECT__;
function applyAspect() {
  $$('#maps svg.map').forEach(svg => {
    const w = parseFloat(svg.dataset.w), h = parseFloat(svg.dataset.h);
    const s = parseFloat(svg.dataset.s || '1');
    svg.querySelector('g.mapg').setAttribute('transform',
      aspectOn ? `scale(${s} 1)` : '');
    svg.setAttribute('viewBox', `0 0 ${aspectOn ? w * s : w} ${h}`);
  });
  $('#btnAspect').classList.toggle('primary', aspectOn);
  if (mode === 'overlay') renderOverlay();
}
function toggleAspect() {
  aspectOn = !aspectOn;
  applyAspect();
}
let sortMode = 'num', sortAsc = false;         // Bin 排序键与方向（默认降序）
function sortBins(mode) {                      // Bin 列表排序：Bin 号 / 失效数量 / 复测回来率
  sortMode = mode;
  applyBinSort();
}
function toggleSortDir() {                     // 升序 / 降序切换
  sortAsc = !sortAsc;
  $('#btnSortDir').textContent = sortAsc ? '升序 ▲' : '降序 ▼';
  applyBinSort();
}
function applyBinSort() {
  const { cnt } = legendScope();
  const d = sortAsc ? 1 : -1;
  if (sortMode === 'num') DATA.bins.sort((a, b) => d * (a.num - b.num));
  else if (sortMode === 'rec') DATA.bins.sort((a, b) => d * (b.rec - a.rec));
  else DATA.bins.sort((a, b) =>
    d * ((cnt.get(b.num) || 0) - (cnt.get(a.num) || 0)));
  renderLegend();
}
function applyAll() {
  renderLegend();
  // 用一条 CSS 规则控制显隐：O(Bin 数)，避免遍历全部 die 节点
  let css = '';
  if (viewMode === 'first') {
    css += '#maps rect[data-b]:not([data-f]){display:none}';
  } else if (viewMode === 'last') {
    css += '#maps rect[data-b]:not([data-l]){display:none}';
  } else {
    // 复测恢复：非恢复坐标取末次行铺灰；恢复坐标按复测前 Bin 着色
    css += '#maps rect[data-b]{display:none}';
    css += '#maps rect[data-l]:not([data-rc]){display:inline;fill:#c4c9d4}';
    DATA.bins.forEach(b => {
      if (active.has(b.num))
        css += `#maps rect[data-r="${b.num}"]{display:inline;fill:${b.color}}`;
    });
  }
  if (viewMode !== 'rec') DATA.bins.forEach(b => {
    if (!active.has(b.num)) css += `#maps rect[data-b="${b.num}"]{display:none}`;
  });
  if (gridOn) css += '#maps rect[data-b],#ovsvg rect~rect' +
    '{stroke:rgba(255,255,255,0.9);stroke-width:0.06}';
  $('#binStyle').textContent = css;
  if (mode === 'overlay') renderOverlay();
}
function setMode(m) {
  mode = m;
  $('#segGrid').classList.toggle('on', m === 'grid');
  $('#segSwitch').classList.toggle('on', m === 'switch');
  $('#segOverlay').classList.toggle('on', m === 'overlay');
  $('#switchBar').style.display = m === 'switch' ? 'flex' : 'none';
  $('#overlayBox').style.display = m === 'overlay' ? 'block' : 'none';
  $('#thrBox').style.display = m === 'overlay' ? 'flex' : 'none';
  $$('#maps .card').forEach((c, i) => {
    c.style.display = (m === 'switch' && i !== curMap) ? 'none' : '';
  });
  if (m === 'switch') renderSwitchBar();
  if (m === 'overlay') renderOverlay();
  renderLegend();                 // 范围变化 -> 刷新 Bin 计数/过滤
}
function renderSwitchBar() {
  const bar = $('#switchBar');
  bar.innerHTML = '';
  DATA.maps.forEach((m, i) => {
    const b = document.createElement('button');
    b.className = 'mapbtn' + (i === curMap ? ' on' : '');
    b.textContent = `${m.lot} / ${m.wafer}`;
    b.onclick = () => { curMap = i; setMode('switch'); };
    bar.appendChild(b);
  });
}
function shade(hex, f) {                      // f: 0..1 加深
  const n = parseInt(hex.slice(1), 16);
  const r = Math.round(((n >> 16) & 255) * (1 - f));
  const g = Math.round(((n >> 8) & 255) * (1 - f));
  const b = Math.round((n & 255) * (1 - f));
  return `rgb(${r},${g},${b})`;
}
let ovCellsCache = {};                        // 叠图单元缓存（按复测视图）
function buildCells() {
  const ck = viewMode;
  if (ovCellsCache[ck]) return ovCellsCache[ck];
  let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9;
  const cell = new Map();                     // 数值键 -> {x,y,bins,tips}
  DATA.maps.forEach(m => {
    effRows(m).forEach(r => {
      const [x, y, b, d] = r;
      x0 = Math.min(x0, x); x1 = Math.max(x1, x);
      y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      const k = (x + 32768) * 65536 + (y + 32768);
      let c = cell.get(k);
      if (!c) { c = { x, y, bins: new Map(), tips: [] }; cell.set(k, c); }
      c.bins.set(b, (c.bins.get(b) || 0) + 1);
      c.tips.push(`${m.wafer}: Bin ${b}${d ? '：' + d : ''}` +
                  (viewMode === 'rec' ? '（复测前失效）' : ''));
    });
  });
  ovCellsCache[ck] = { cell, x0, x1, y0, y1 };
  return ovCellsCache[ck];
}
function renderOverlay() {
  const thr = Math.max(1, parseInt($('#thr').value) || 1);
  const svg = $('#ovsvg');
  const NS = 'http://www.w3.org/2000/svg';
  const { cell, x0, x1, y0, y1 } = buildCells();
  if (cell.size === 0) {                      // 复测恢复视图可能无任何恢复 die
    svg.innerHTML = '';
    $('#ovstat').textContent = '当前视图下没有可叠加的 die';
    return;
  }
  const W = x1 - x0 + 1, H = y1 - y0 + 1;
  const s = H / W;                            // Die 反比缩放因子（与单图一致）
  svg.setAttribute('viewBox', `0 0 ${aspectOn ? W * s : W} ${H}`);
  const frag = document.createDocumentFragment();
  const bg = document.createElementNS(NS, 'rect');
  bg.setAttribute('x', 0); bg.setAttribute('y', 0);
  bg.setAttribute('width', W); bg.setAttribute('height', H);
  bg.setAttribute('fill', '#f3f3f3');
  frag.appendChild(bg);
  const colorOf = {};
  DATA.bins.forEach(b => colorOf[b.num] = b.color);
  let hi = 0;
  cell.forEach(c => {
    const { x, y } = c;
    let best = 0, bestCnt = 0;
    c.bins.forEach((cnt, b) => {
      if (active.has(b) && cnt > bestCnt) { best = b; bestCnt = cnt; }
    });
    const rect = document.createElementNS(NS, 'rect');
    rect.setAttribute('x', x - x0); rect.setAttribute('y', y - y0);   // Y 向下递增
    rect.setAttribute('width', 1); rect.setAttribute('height', 1);
    let fill, note;
    if (bestCnt > 0 && bestCnt >= thr) {
      const f = 0.15 + 0.55 * (bestCnt - 1) /
                Math.max(1, DATA.maps.length - 1);
      fill = shade(colorOf[best] || '#999999', f);
      hi++;
      note = `同位相同失效 ${bestCnt}/${DATA.maps.length} 片 → Bin ${best}`;
    } else {
      fill = '#c4c9d4';                       // 未选中 / 未达阈值：单一颜色
      note = '未突出';
    }
    rect.setAttribute('fill', fill);
    const t = document.createElementNS(NS, 'title');
    t.textContent = `(${x}, ${y})\\n` + c.tips.join('\\n') + `\\n${note}`;
    rect.appendChild(t);
    frag.appendChild(rect);
  });
  svg.innerHTML = '';
  const g = document.createElementNS(NS, 'g');
  if (aspectOn) g.setAttribute('transform', `scale(${s} 1)`);
  g.appendChild(frag);
  svg.appendChild(g);
  $('#ovstat').textContent = `突出显示 ${hi} 个坐标（阈值 ≥${thr} 片，` +
    `共 ${cell.size} 个有 die 坐标）`;
}
renderLegend();
applyAspect();      // Die 反比初始状态（跟随导出时软件内的勾选）
</script>
</body></html>"""
    page = page.replace("__CARDS__", "\n".join(cards))
    page = page.replace("__N__", str(len(cards)))
    page = page.replace("__DATA__", data_js)
    page = page.replace("__DIE_ASPECT__", "true" if die_aspect else "false")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    return len(cards)


class RolePicker(QWidget):
    """单个角色（如 LOT ID）的列名单选框，支持搜索过滤。"""

    def __init__(self, role, parent=None):
        super().__init__(parent)
        self.role = role
        self.setMinimumWidth(160)   # 保证圆角边框完整显示
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 0)   # 给列表圆角边框留出余地
        lay.setSpacing(4)
        lay.addWidget(QLabel(f"<b>{role}</b>"))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索列名…")
        self.ed_search.textChanged.connect(self._filter)
        lay.addWidget(self.ed_search)
        self.list = QListWidget()
        self.list.setMinimumHeight(110)
        lay.addWidget(self.list)

    def _filter(self, text):
        t = text.strip().casefold()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(t) and t not in it.text().casefold())

    def set_columns(self, cols, default=""):
        cur = self.selected()
        self.list.clear()
        self.list.addItems(cols)
        want = default if default in cols else cur
        if want in cols:
            self.list.setCurrentRow(cols.index(want))

    def selected(self):
        it = self.list.currentItem()
        return it.text() if it else ""


class WaferMapWindow(QDialog):
    """Wafer Bin Map 主窗口：检索位置 + Excel/Sheet + 角色列 + 分组与配色。"""

    sig_import = pyqtSignal(list, str)   # ([entry...], S 参数名)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Wafer Bin Map")
        self.setWindowFlags(self.windowFlags() |
                            Qt.WindowMinMaxButtonsHint |
                            Qt.WindowCloseButtonHint)
        self.resize(1020, 800)
        self.extractor = finder.Extractor()
        self.settings = QSettings("SNP-Viewer", "WaferMap")
        self.rows = []               # read_wafer_data 的全部行
        self.groups = {}             # (lot, wafer) -> [row...]
        self.bin_colors = {}         # bin 号 -> 颜色
        self._maps = {}              # (lot, wafer) -> WaferMapDialog
        self._popouts = {}           # section widget -> (弹窗, 原位置)
        self._sheet_cache = {}       # (path, sheet) -> (mtime, 整表 DataFrame)

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(10, 10, 10, 10)

        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        self._split = split

        # ---- 模块 1：SNP 检索位置 ----
        sec_loc = QWidget()
        l1 = QVBoxLayout(sec_loc)
        l1.setContentsMargins(0, 0, 0, 0)
        l1.addWidget(QLabel("SNP 检索位置（文件夹或 zip / 7z / rar，深度检索；"
                            "可直接拖入；右键或 Del 移除选中）："))
        row = QHBoxLayout()
        self.btn_add_dir = QPushButton(get_icon("folder"), " 添加文件夹…")
        self.btn_add_arc = QPushButton("添加压缩包…")
        self.btn_add_dir.clicked.connect(self._add_dir)
        self.btn_add_arc.clicked.connect(self._add_archive)
        for b in (self.btn_add_dir, self.btn_add_arc):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self._popout_btn(sec_loc, "SNP 检索位置"))
        l1.addLayout(row)
        self.loc_list = DropListWidget(finder.is_location, self.add_locations)
        # Ctrl/Shift 多选 + 框选，配合右键/Del 批量移除选中项
        self.loc_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._sc_del_loc = attach_delete_menu(self.loc_list, self._del_loc)
        l1.addWidget(self.loc_list)
        sec_loc.setMinimumHeight(120)
        split.addWidget(sec_loc)

        # ---- 模块 2：Excel 文件与 Sheet 选择 ----
        sec_xls = QWidget()
        l2 = QVBoxLayout(sec_xls)
        l2.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Excel 文件与 Sheet（同名 Sheet/列自动合并；"
                             "可拖入 Excel 文件；右键或 Del 移除选中文件）："))
        row.addStretch(1)
        self.btn_add_xls = QPushButton("添加 Excel…")
        self.btn_read_sheets = QPushButton("读取 Sheet")
        self.btn_add_xls.clicked.connect(self._add_excel)
        self.btn_read_sheets.clicked.connect(self._read_sheets)
        for b in (self.btn_add_xls, self.btn_read_sheets):
            row.addWidget(b)
        row.addWidget(self._popout_btn(sec_xls, "Excel 文件与 Sheet"))
        l2.addLayout(row)
        mid = QHBoxLayout()
        self.xls_list = DropListWidget(finder.is_excel_name, self.add_excel_files)
        # Ctrl/Shift 多选 + 框选，配合右键/Del 批量移除选中项
        self.xls_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._sc_del_xls = attach_delete_menu(self.xls_list, self._del_excel)
        mid.addWidget(self.xls_list, 3)
        right = QVBoxLayout()
        rrow = QHBoxLayout()
        self.ed_sheet = QLineEdit()
        self.ed_sheet.setPlaceholderText("搜索 Sheet…")
        self.ed_sheet.textChanged.connect(self._filter_sheets)
        rrow.addWidget(self.ed_sheet, 1)
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_all.clicked.connect(lambda: self._check_sheets(True))
        b_none.clicked.connect(lambda: self._check_sheets(False))
        rrow.addWidget(b_all)
        rrow.addWidget(b_none)
        right.addLayout(rrow)
        self.sheet_list = QListWidget()
        right.addWidget(self.sheet_list)
        mid.addLayout(right, 2)
        l2.addLayout(mid)
        sec_xls.setMinimumHeight(170)
        split.addWidget(sec_xls)

        # ---- 模块 3：角色列选择 + 读取数据 ----
        sec_role = QWidget()
        l3 = QVBoxLayout(sec_role)
        l3.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("角色列（前 5 个各选一列，SITE 可选；可搜索；"
                             "缺失列的 Sheet 自动跳过）："))
        row.addStretch(1)
        self.btn_read_cols = QPushButton("读取列名")
        self.btn_def = QPushButton(get_icon("save"), " 保存为默认")
        self.btn_def.setToolTip("记住当前角色列选择，下次读取列名后自动选中")
        self.btn_read_cols.clicked.connect(self._read_columns)
        self.btn_def.clicked.connect(self._save_defaults)
        row.addWidget(self.btn_read_cols)
        row.addWidget(self.btn_def)
        row.addWidget(self._popout_btn(sec_role, "角色列"))
        l3.addLayout(row)
        prow = QHBoxLayout()
        prow.setSpacing(8)
        self.pickers = {}
        for role in ROLES + [SITE_ROLE]:
            pk = RolePicker(role)
            self.pickers[role] = pk
            prow.addWidget(pk)
        l3.addLayout(prow)
        row = QHBoxLayout()
        self.btn_read_data = QPushButton(get_icon("chart"), " 读取数据并分组")
        self.btn_read_data.clicked.connect(self._read_data)
        row.addWidget(self.btn_read_data)
        self.lbl_data = QLabel("")
        self.lbl_data.setObjectName("hint")
        row.addWidget(self.lbl_data, 1)
        l3.addLayout(row)
        sec_role.setMinimumHeight(230)
        split.addWidget(sec_role)

        # ---- 模块 4：分组列表 + Bin 配色 ----
        sec_grp = QWidget()
        l4 = QVBoxLayout(sec_grp)
        l4.setContentsMargins(0, 0, 0, 0)
        grow = QHBoxLayout()
        gleft = QVBoxLayout()
        row = QHBoxLayout()
        row.addWidget(QLabel("分组（双击打开 Wafer Map）："))
        row.addStretch(1)
        row.addWidget(self._popout_btn(sec_grp, "分组与 Bin 配色"))
        gleft.addLayout(row)
        self.group_list = QListWidget()
        self.group_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.group_list.itemDoubleClicked.connect(self._open_map_item)
        gleft.addWidget(self.group_list)
        row = QHBoxLayout()
        self.btn_open_map = QPushButton("打开选中 Map")
        self.btn_open_map.setToolTip("可多选分组，批量打开")
        self.btn_open_map.clicked.connect(self._open_map_selected)
        row.addWidget(self.btn_open_map)
        self.btn_export = QPushButton(get_icon("image"), " 导出网页…")
        self.btn_export.setToolTip("把选中（未选则全部）分组导出为 WinUI3 风格交互网页"
                                   "（Bin 显隐 / 展开 / 切换 / 叠图），"
                                   "导出后在浏览器打开")
        self.btn_export.clicked.connect(self._export_html)
        row.addWidget(self.btn_export)
        row.addStretch(1)
        row.addWidget(QLabel("X 方向:"))
        self.cmb_x = QComboBox()
        self.cmb_x.addItems(["递增 →", "递增 ←"])
        row.addWidget(self.cmb_x)
        row.addWidget(QLabel("Y 方向:"))
        self.cmb_y = QComboBox()
        self.cmb_y.addItems(["递增 ↑", "递增 ↓"])
        self.cmb_y.setCurrentIndex(1)       # 默认 Y 轴向下递增（晶圆图惯例）
        row.addWidget(self.cmb_y)
        self.cmb_x.currentIndexChanged.connect(self._refresh_maps)
        self.cmb_y.currentIndexChanged.connect(self._refresh_maps)
        gleft.addLayout(row)
        grow.addLayout(gleft, 3)
        gright = QVBoxLayout()
        row = QHBoxLayout()
        row.addWidget(QLabel("Bin 配色（双击改色，Bin 1 为 Pass）："))
        row.addStretch(1)
        self.chk_bin_stats = QCheckBox("数量/百分比")
        self.chk_bin_stats.setChecked(True)
        self.chk_bin_stats.setToolTip("在每个 Bin 后显示失效数量及其占比")
        self.chk_bin_stats.toggled.connect(lambda _on: self._refresh_bins())
        row.addWidget(self.chk_bin_stats)
        row.addWidget(QLabel("排序:"))
        self.cmb_bin_sort = QComboBox()
        self.cmb_bin_sort.addItems(["按 Bin 号", "按失效数量", "按复测回来"])
        self.cmb_bin_sort.currentIndexChanged.connect(
            lambda _i: self._refresh_bins())
        row.addWidget(self.cmb_bin_sort)
        self.cmb_bin_dir = QComboBox()
        self.cmb_bin_dir.addItems(["降序", "升序"])      # 默认降序
        self.cmb_bin_dir.currentIndexChanged.connect(
            lambda _i: self._refresh_bins())
        row.addWidget(self.cmb_bin_dir)
        self.btn_rand = QPushButton(get_icon("random"), " 随机配色")
        self.btn_rand.setToolTip("为除 Bin 1 外的所有 Bin 重新随机配色")
        self.btn_rand.clicked.connect(self._randomize_colors)
        row.addWidget(self.btn_rand)
        gright.addLayout(row)
        self.bin_tbl = make_bin_tbl()
        self.bin_tbl.itemDoubleClicked.connect(self._pick_color)
        gright.addWidget(self.bin_tbl)
        grow.addLayout(gright, 2)
        l4.addLayout(grow)
        sec_grp.setMinimumHeight(150)
        split.addWidget(sec_grp)

        split.setSizes([140, 200, 250, 180])
        lay.addWidget(split, 1)

        self.progress = QProgressBar()
        self.progress.setFormat("%p%")
        self.progress.hide()
        lay.addWidget(self.progress)

        row = QHBoxLayout()
        row.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        row.addWidget(b_close)
        lay.addLayout(row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    # ---------------- 模块弹出 ----------------
    def _popout_btn(self, section, title):
        b = QPushButton("弹出")
        b.setToolTip(f"把“{title}”弹出为独立窗口查看/编辑，关闭后自动回到原位")
        b.clicked.connect(lambda: self._popout(section, title))
        return b

    def _popout(self, section, title):
        """把某个模块从分栏移入独立窗口；关闭弹窗后自动放回原位。

        移动的是模块本体而非副本，因此在弹窗中的编辑直接生效。"""
        pair = self._popouts.get(section)
        if pair:
            pair[0].raise_()
            pair[0].activateWindow()
            return
        idx = self._split.indexOf(section)
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setWindowFlags(Qt.Window |
                           Qt.WindowMinMaxButtonsHint |
                           Qt.WindowCloseButtonHint)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(section)
        dlg.resize(max(self.width() - 60, 700), 480)
        section.show()
        self._popouts[section] = (dlg, idx)
        dlg.finished.connect(lambda _r, s=section: self._dock_back(s))
        dlg.show()          # 非模态：主窗口与弹窗可同时操作

    def _dock_back(self, section):
        pair = self._popouts.pop(section, None)
        if not pair:
            return
        _dlg, idx = pair
        self._split.insertWidget(idx, section)
        section.show()

    # ---------------- 检索位置 ----------------
    def _add_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择检索文件夹")
        if d:
            self.add_locations([d])

    def _add_archive(self):
        # DontUseNativeDialog：Windows 原生对话框选中大压缩包时，系统 shell
        # 扩展（zip 文件夹集成、WinRAR/7-Zip 扩展等）会同步扫描压缩包生成
        # 详情/图标，把应用挂死；Qt 自带对话框不经 shell 扩展，避免卡死。
        ps, _ = QFileDialog.getOpenFileNames(
            self, "选择压缩包", "", "压缩包 (*.zip *.7z *.rar);;所有文件 (*)",
            options=QFileDialog.DontUseNativeDialog)
        self.add_locations(ps)

    def add_locations(self, paths):
        """添加检索位置（去重）；拖入和按钮都走这里。

        统一 normpath：拖入的路径是 '/' 分隔，文件对话框是 '\\' 分隔。"""
        existing = {os.path.normpath(p) for p in self.locations()}
        for p in paths:
            p = os.path.normpath(p)
            if finder.is_location(p) and p not in existing:
                self.loc_list.addItem(p)
                existing.add(p)

    def _del_loc(self):
        for it in self.loc_list.selectedItems():
            self.loc_list.takeItem(self.loc_list.row(it))

    def locations(self):
        return [self.loc_list.item(i).text()
                for i in range(self.loc_list.count())]

    # ---------------- Excel / Sheet ----------------
    def _add_excel(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "选择 Excel 文件", "",
                                             EXCEL_FILTER)
        self.add_excel_files(ps)

    def add_excel_files(self, paths):
        """添加 Excel 文件（去重）；拖入和按钮都走这里。

        统一 normpath：拖入的路径是 '/' 分隔，文件对话框是 '\\' 分隔。"""
        for p in paths:
            p = os.path.normpath(p)
            if not finder.is_excel_name(p):
                continue
            if self.xls_list.findItems(p, Qt.MatchExactly):
                continue
            self.xls_list.addItem(p)

    def _del_excel(self):
        for it in self.xls_list.selectedItems():
            self.xls_list.takeItem(self.xls_list.row(it))

    def excel_files(self):
        return [self.xls_list.item(i).text()
                for i in range(self.xls_list.count())]

    def _filter_sheets(self, text):
        t = text.strip().casefold()
        for i in range(self.sheet_list.count()):
            it = self.sheet_list.item(i)
            it.setHidden(bool(t) and t not in it.text().casefold())

    def _check_sheets(self, on):
        state = Qt.Checked if on else Qt.Unchecked
        for i in range(self.sheet_list.count()):
            it = self.sheet_list.item(i)
            if not it.isHidden():
                it.setCheckState(state)

    def checked_sheets(self):
        return [self.sheet_list.item(i).text()
                for i in range(self.sheet_list.count())
                if self.sheet_list.item(i).checkState() == Qt.Checked]

    def _read_sheets(self):
        files = self.excel_files()
        if not files:
            self.lbl_data.setText("请先添加 Excel 文件")
            return
        names = []
        self.progress.setRange(0, len(files))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for i, p in enumerate(files):
                try:
                    for s in finder.excel_sheet_names(p):
                        if s not in names:
                            names.append(s)
                except Exception as e:  # noqa: BLE001
                    print(f"读取 Sheet 失败 {p}: {e}")
                self.progress.setValue(i + 1)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        self.sheet_list.clear()
        for s in names:
            it = QListWidgetItem(s)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.sheet_list.addItem(it)
        self.lbl_data.setText(f"共 {len(names)} 个 Sheet")

    # ---------------- 角色列 ----------------
    def _read_columns(self):
        files, sheets = self.excel_files(), self.checked_sheets()
        if not files or not sheets:
            self.lbl_data.setText("请先添加 Excel 并勾选 Sheet")
            return
        cols = []
        pairs = [(p, s) for p in files for s in sheets]
        self.progress.setRange(0, len(pairs))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            # fastexcel 解析 sheet 时整表已加载：多进程并行读取并缓存，
            # 供“读取数据并分组”直接取列，同一 sheet 不解析两遍
            results = _parallel_map(
                _wafer_pair_sheet, pairs,
                progress_cb=lambda d, t: (self.progress.setValue(d),
                                          QApplication.processEvents()))
            for (p, s), (df, err) in zip(pairs, results):
                if err:
                    print(f"读取列名失败 {p}/{s}: {err}")
                    continue
                if df is None:
                    continue            # 无此 Sheet
                try:
                    mt = os.path.getmtime(p)
                except OSError:
                    mt = None
                self._sheet_cache[(p, s)] = (mt, df)
                for c in df.columns:
                    if c and c not in cols:
                        cols.append(c)
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        for role in ROLES + [SITE_ROLE]:
            self.pickers[role].set_columns(
                cols, self.settings.value(f"role/{role}", "", type=str))
        self.lbl_data.setText(f"共 {len(cols)} 个列名")

    def _save_defaults(self):
        for role in ROLES + [SITE_ROLE]:
            self.settings.setValue(f"role/{role}", self.pickers[role].selected())
        self.lbl_data.setText("已保存默认角色列")

    def role_map(self):
        return {r: self.pickers[r].selected() for r in ROLES + [SITE_ROLE]}

    # ---------------- 数据读取与分组 ----------------
    def _read_data(self):
        files, sheets = self.excel_files(), self.checked_sheets()
        rmap = self.role_map()
        if not files or not sheets:
            self.lbl_data.setText("请先添加 Excel 并勾选 Sheet")
            return
        if not all(rmap[r] for r in ROLES):
            self.lbl_data.setText("请为 5 个角色各选一列（SITE 可选）")
            return
        self.progress.setRange(0, len(files) * len(sheets))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            rows, skipped = read_wafer_data(
                files, sheets, rmap,
                progress_cb=lambda d, t: (self.progress.setValue(d),
                                          QApplication.processEvents()),
                cache=self._sheet_cache)
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        self.rows = rows
        self._close_maps()                  # 旧 Map 数据已失效
        self.groups = {}
        for r in rows:
            self.groups.setdefault((r["lot"], r["wafer"]), []).append(r)
        self._refresh_groups()
        self._refresh_bins()
        msg = f"共 {len(rows)} 个 Die，{len(self.groups)} 个分组"
        if skipped:
            msg += f"；跳过 {len(skipped)} 个 Sheet（角色列不全或无此 Sheet）"
        self.lbl_data.setText(msg)

    def _refresh_groups(self):
        self.group_list.clear()
        for (lot, waf), rs in sorted(self.groups.items()):
            it = QListWidgetItem(f"LOT {lot} / Wafer {waf} — {len(rs)} die")
            it.setData(Qt.UserRole, (lot, waf))
            self.group_list.addItem(it)

    def _refresh_bins(self):
        for r in self.rows:
            b = r["bin_num"]
            if b not in self.bin_colors:
                self.bin_colors[b] = PASS_COLOR if b == PASS_BIN \
                    else random_bin_color()
        desc = {}
        counts = {}
        first_bin, last_bin = {}, {}    # (lot,wafer,x,y) -> 复测前/后的 bin
        first_site = {}                 # (lot,wafer,x,y) -> 复测前测试的 site
        sites = site_columns(self.rows)
        s_cnt, s_tot = {s: {} for s in sites}, {s: 0 for s in sites}
        for r in self.rows:
            counts[r["bin_num"]] = counts.get(r["bin_num"], 0) + 1
            if r["bin_desc"] and r["bin_num"] not in desc:
                desc[r["bin_num"]] = r["bin_desc"]
            k = (r["lot"], r["wafer"], r["x"], r["y"])
            if k not in first_bin:
                first_bin[k] = r["bin_num"]
                first_site[k] = r.get("site", "")
            last_bin[k] = r["bin_num"]
            s = r.get("site", "")       # 每 site 的 Bin 占比按测试行统计
            if s in s_cnt:
                s_cnt[s][r["bin_num"]] = s_cnt[s].get(r["bin_num"], 0) + 1
                s_tot[s] += 1
        # 复测回来：复测前 Fail、复测后 Pass 的 die，按复测前 Bin 归类；
        # 每 site 的回来数量按复测前测试所在 site 归类，分母为该 site 的
        # 物理 die 数（与整体复测回来比例口径一致）
        n_die = len(first_bin)
        has_retest = len(self.rows) > n_die and n_die > 0
        rec = {}
        s_die, s_rec = {s: 0 for s in sites}, {s: {} for s in sites}
        for k, b in first_bin.items():
            s = first_site[k]
            if s in s_die:
                s_die[s] += 1
            if has_retest and b != PASS_BIN and last_bin[k] == PASS_BIN:
                rec[b] = rec.get(b, 0) + 1
                if s in s_rec:
                    s_rec[s][b] = s_rec[s].get(b, 0) + 1
        total = sum(counts.values())
        show_stats = (self.chk_bin_stats.isChecked()
                      if hasattr(self, "chk_bin_stats") else True)
        order = sorted(self.bin_colors)
        sort_mode = (self.cmb_bin_sort.currentIndex()
                     if hasattr(self, "cmb_bin_sort") else 0)
        # 排序方向可选，默认降序（方向框未建时也按降序）
        dir_combo = getattr(self, "cmb_bin_dir", None)
        descending = dir_combo is None or dir_combo.currentIndex() == 0
        if sort_mode == 1:              # 按失效数量
            order.sort(key=lambda b: counts.get(b, 0), reverse=descending)
        elif sort_mode == 2:            # 按复测回来数量
            order.sort(key=lambda b: rec.get(b, 0), reverse=descending)
        else:                           # 按 Bin 号
            order.sort(reverse=descending)
        tbl = self.bin_tbl
        set_bin_tbl_sites(tbl, sites)
        tbl.blockSignals(True)
        tbl.setRowCount(0)
        for b in order:
            row = tbl.rowCount()
            tbl.insertRow(row)
            it0 = QTableWidgetItem(
                color_icon(self.bin_colors[b], 16),
                f"Bin {b}" + ("（Pass）" if b == PASS_BIN else ""))
            it0.setData(Qt.UserRole, b)
            tbl.setItem(row, 0, it0)
            tbl.setItem(row, 1, QTableWidgetItem(desc.get(b, "")))
            tbl.setItem(row, 2, _num_item(str(counts.get(b, 0))))
            tbl.setItem(row, 3, _num_item(
                f"{counts.get(b, 0) / total * 100:.2f}%" if total else "-"))
            rc = rec.get(b, 0)
            tbl.setItem(row, 4, _num_item(str(rc) if has_retest else "-"))
            tbl.setItem(row, 5, _num_item(
                f"{rc / n_die * 100:.2f}%" if has_retest else "-"))
            for i, s in enumerate(sites):   # 每 site：Bin 占比 / 复测回来比例
                tbl.setItem(row, 6 + 2 * i, _num_item(
                    f"{s_cnt[s].get(b, 0) / s_tot[s] * 100:.2f}%"))
                tbl.setItem(row, 7 + 2 * i, _num_item(
                    f"{s_rec[s].get(b, 0) / s_die[s] * 100:.2f}%"
                    if has_retest and s_die[s] else "-"))
        tbl.blockSignals(False)
        if not getattr(tbl, "_fit_done", False):
            tbl.resizeColumnsToContents()
            tbl._fit_done = True
        # 「数量/百分比」开关 -> 显隐统计列（只留 Bin/描述）
        for c in range(2, tbl.columnCount()):
            tbl.setColumnHidden(c, not show_stats)

    def _pick_color(self, item):
        b = self.bin_tbl.item(item.row(), 0).data(Qt.UserRole)
        c = QColorDialog.getColor(QColor(self.bin_colors[b]), self,
                                  f"Bin {b} 颜色")
        if c.isValid():
            self.bin_colors[b] = c.name()
            self.bin_tbl.item(item.row(), 0).setIcon(color_icon(c.name(), 16))
            self._refresh_maps()

    def _randomize_colors(self):
        for b in self.bin_colors:
            if b != PASS_BIN:
                self.bin_colors[b] = random_bin_color()
        self._refresh_bins()
        self._refresh_maps()

    # ---------------- Map 窗口 ----------------
    def _open_map_item(self, item):
        self.open_map(*item.data(Qt.UserRole))

    def _open_map_selected(self):
        items = self.group_list.selectedItems()
        if not items:
            self.lbl_data.setText("请先选中一个或多个分组")
            return
        for it in items:                    # 批量打开
            self.open_map(*it.data(Qt.UserRole))

    def open_map(self, lot, wafer):
        key = (lot, wafer)
        dlg = self._maps.get(key)
        if dlg is None:
            dlg = WaferMapDialog(self, lot, wafer, self.groups[key])
            self._maps[key] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _export_html(self):
        if not self.groups:
            self.lbl_data.setText("请先读取数据并分组")
            return
        keys = [it.data(Qt.UserRole)
                for it in self.group_list.selectedItems()]
        if not keys:                        # 未选中则导出全部
            keys = list(self.groups.keys())
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 Bin Map 网页", "wafer_binmap.html",
            "HTML 网页 (*.html);;所有文件 (*)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".html"
        sels = {k: d.selected for k, d in self._maps.items()}
        # 「Die 反比」初始状态跟随已打开 Map 的勾选（无打开的 Map 时默认关）
        daspect = any(d.chk_daspect.isChecked() for d in self._maps.values())
        n = write_maps_html(path, {k: self.groups[k] for k in keys},
                            self.bin_colors, sels, die_aspect=daspect)
        self.lbl_data.setText(f"已导出 {n} 个 Map 到网页: {path}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _refresh_maps(self):
        for dlg in self._maps.values():
            dlg.refresh_plot()

    def _close_maps(self):
        """数据重新读取后，旧 Map 引用的行数据已失效，销毁重建。"""
        for dlg in self._maps.values():
            dlg.stop_worker()
            dlg.deleteLater()
        self._maps.clear()

    def emit_import(self, entries, param):
        self.sig_import.emit(entries, param)


class WaferMapDialog(QDialog):
    """单个 (LOT, WAFER) 的 Bin Map：imshow 栅格 + 点选/框选 + 查找导入。

    右侧带本片 Bin 列表面板（与导出网页类似的视图）：可搜索、
    按 Bin 号/失效数量/复测回来数量排序、单个或批量开关 Bin 的显示；
    数据带 SITE 列时按 site 分列显示 Bin 占比与复测回来比例。

    复测：同一坐标出现多次视为复测，第一次为“复测前”，最后一次为
    “复测后”。视图组合框可切换复测前/复测后 Map，或只看“复测恢复”
    （复测前 Fail、复测后 Pass）的 die —— 恢复 die 按复测前 Bin 着色，
    其余 die 显示灰色，悬浮可见复测前的失效 Bin。"""

    RETEST_GRAY = "#c4c9d4"     # 复测恢复视图中“其余 die”的灰色
    MAX_GRID_CELLS = 4_000_000  # 留空布局的栅格上限，超出退回紧凑布局

    def __init__(self, win, lot, wafer, rows):
        super().__init__(win)
        self.win = win
        self.lot, self.wafer = lot, wafer
        self.rows = rows
        self.first_at = {}              # (x,y) -> 第一次测试的行（复测前）
        self.last_at = {}               # (x,y) -> 最后一次测试的行（复测后）
        self._n_tests = {}              # (x,y) -> 测试次数
        for r in rows:
            k = (r["x"], r["y"])
            self.first_at.setdefault(k, r)
            self.last_at[k] = r
            self._n_tests[k] = self._n_tests.get(k, 0) + 1
        self.die_at = self.first_at     # 选择/查找沿用“复测前”行
        self.has_retest = len(rows) > len(self.first_at)
        self._rec = {}                  # (x,y) -> 复测前 bin（仅 Fail→Pass 坐标）
        for k, f in self.first_at.items():
            if (f["bin_num"] != PASS_BIN
                    and self.last_at[k]["bin_num"] == PASS_BIN):
                self._rec[k] = f["bin_num"]
        self.selected = set()               # {(x, y)}
        self.hidden_bins = set()            # 本片关闭显示的 Bin
        self._worker = None                 # 后台查找线程（finder.ScanWorker）
        self._str2die = {}                  # 查找串 -> die 行（查找时用）
        self._param = ""
        self._press = None          # 左键按下（点选/框选）
        self._rect = None
        self._zpress = None         # 右键按下（框选放大）
        self._zrect = None
        self._sel_artist = None

        self.setWindowTitle(f"Wafer Map — LOT {lot} / Wafer {wafer}")
        self.setWindowFlags(self.windowFlags() |
                            Qt.WindowMinMaxButtonsHint |
                            Qt.WindowCloseButtonHint)
        self.resize(1060, 680)

        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("连接符:"))
        self.ed_conn = QLineEdit("_")
        self.ed_conn.setMaximumWidth(60)
        row.addWidget(self.ed_conn)
        self.chk_wpad = QCheckBox("Wafer ID 补齐")
        self.chk_wpad.setToolTip(
            "开启后匹配串中的 WAFER 按位左补零再参与拼接，\n"
            "如 Wafer 2 补 2 位 -> 02（LOT_02_X_Y）")
        row.addWidget(self.chk_wpad)
        self.spin_wpad = QSpinBox()
        self.spin_wpad.setRange(1, 6)
        self.spin_wpad.setValue(2)              # 默认补成 2 位
        self.spin_wpad.setSuffix(" 位")
        self.spin_wpad.setEnabled(False)        # 勾选补齐后可用
        row.addWidget(self.spin_wpad)
        self.chk_wpad.toggled.connect(self._on_wpad_changed)
        self.spin_wpad.valueChanged.connect(
            lambda _v: self._refresh_sel_table())
        self.ed_conn.textChanged.connect(
            lambda _t: self._refresh_sel_table())
        row.addWidget(QLabel("S 参数:"))
        self.cmb_param = QComboBox()
        self.cmb_param.setEditable(True)
        self.cmb_param.addItems(["S21", "S11", "S12", "S22"])
        row.addWidget(self.cmb_param)
        row.addWidget(QLabel("重复匹配:"))
        self.cmb_policy = QComboBox()
        for key, label in finder.POLICIES:
            self.cmb_policy.addItem(label, key)
        row.addWidget(self.cmb_policy)
        row.addWidget(QLabel("视图:"))
        self.cmb_view = QComboBox()
        self.cmb_view.addItem("复测前", "first")
        self.cmb_view.addItem("复测后", "last")
        self.cmb_view.addItem("复测恢复 Fail→Pass", "rec")
        self.cmb_view.setToolTip(
            "复测前 = 同一坐标第一次测试；复测后 = 最后一次测试；\n"
            "复测恢复 = 只突出“复测前 Fail、复测后 Pass”的 die"
            "（按复测前 Bin 着色），其余 die 显示灰色")
        self.cmb_view.currentIndexChanged.connect(
            lambda _i: self.refresh_plot())
        if not self.has_retest:
            self.cmb_view.setEnabled(False)
            self.cmb_view.setToolTip("本组无复测数据（同一坐标只测试过一次）")
        row.addWidget(self.cmb_view)
        self.btn_import = QPushButton(get_icon("zoom"), " 查找并导入 SNP")
        self.btn_import.clicked.connect(self._do_import)
        row.addWidget(self.btn_import)
        self.btn_clear = QPushButton("清除选择")
        self.btn_clear.setToolTip("清除所有已选中的 Die 标记")
        self.btn_clear.clicked.connect(self.clear_selection)
        row.addWidget(self.btn_clear)
        self.btn_reset = QPushButton(get_icon("reset"), " 复位视图")
        self.btn_reset.setToolTip("恢复完整 Map 视图，已选中的 Die 保持不变")
        self.btn_reset.clicked.connect(self.refresh_plot)
        row.addWidget(self.btn_reset)
        self.chk_grid = QCheckBox("晶格线")
        self.chk_grid.setToolTip("显示/隐藏 die 之间的晶格分割线")
        self.chk_grid.toggled.connect(lambda _on: self.refresh_plot())
        row.addWidget(self.chk_grid)
        self.chk_daspect = QCheckBox("Die 按 X/Y 反比")
        self.chk_daspect.setToolTip(
            "开启后 die 格子的宽:高 = Y 方向数量:X 方向数量（反比），\n"
            "die 越多的一边格子越窄；关闭为等比正方形（晶圆不变形）")
        self.chk_daspect.toggled.connect(lambda _on: self.refresh_plot())
        row.addWidget(self.chk_daspect)
        row.addStretch(1)
        self.lbl_sel = QLabel("已选 0")
        row.addWidget(self.lbl_sel)
        lay.addLayout(row)

        # 左图右表：Map 画布 + 本片 Bin 列表面板
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.fig = Figure(figsize=(6, 5.6), dpi=100)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        split.addWidget(self.canvas)
        split.addWidget(self._build_bin_panel())
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([600, 460])
        lay.addWidget(split, 1)

        # 选点表格：选中 Die 的坐标/Bin/描述与程序合成的匹配串；
        # 包一层容器，可弹出为独立窗口（关闭后自动嵌回原位）
        self._tbl_pop = None                # (弹窗, 主布局原位置)
        self._tbl_sec = QWidget()
        tlay = QVBoxLayout(self._tbl_sec)
        tlay.setContentsMargins(0, 0, 0, 0)
        tlay.setSpacing(2)
        trow = QHBoxLayout()
        trow.addStretch(1)
        self.btn_tbl_pop = QPushButton("弹出表格")
        self.btn_tbl_pop.setToolTip(
            "把选点表格弹出为独立窗口查看，关闭后自动回到原位")
        self.btn_tbl_pop.clicked.connect(self._popout_table)
        trow.addWidget(self.btn_tbl_pop)
        tlay.addLayout(trow)
        self.sel_table = QTableWidget(0, 5)
        self.sel_table.setHorizontalHeaderLabels(
            ["X", "Y", "Bin", "描述", "匹配串"])
        self.sel_table.verticalHeader().setVisible(False)
        self.sel_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.sel_table.setMaximumHeight(130)
        hh = self.sel_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)   # 匹配串列自适应
        self.sel_table.setColumnWidth(0, 50)
        self.sel_table.setColumnWidth(1, 50)
        self.sel_table.setColumnWidth(2, 60)
        self.sel_table.setColumnWidth(3, 110)
        tlay.addWidget(self.sel_table)
        lay.addWidget(self._tbl_sec)

        self.progress = QProgressBar()
        self.progress.setFormat("%p%")
        self.progress.hide()
        lay.addWidget(self.progress)
        self.lbl_info = QLabel("左键点选 Die，左键拖动框选（累加选择），"
                               "右键拖动框选放大；悬浮显示 Bin 描述；查找串 = "
                               "LOT + 连接符 + WAFER + 连接符 + X + 连接符 + Y"
                               "（勾选 Wafer ID 补齐后按位补零）；"
                               "下方表格列出选中 Die 与合成的匹配串；"
                               "Ctrl+C 复制 Map 图像到剪贴板")
        self.lbl_info.setObjectName("hint")
        lay.addWidget(self.lbl_info)

        self.canvas.mpl_connect("button_press_event", self._on_press)
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("button_release_event", self._on_release)

        # Ctrl+C 复制 Map 图像到剪贴板（焦点在文本输入框时仍复制文本）
        sc = QShortcut(QKeySequence("Ctrl+C"), self)
        sc.setContext(Qt.WindowShortcut)
        sc.activated.connect(self._copy_image)

        # 默认开启 Wafer ID 补齐；必须在 sel_table 等控件建好后勾选，
        # 因为 toggled 会同步触发 _refresh_sel_table
        self.chk_wpad.setChecked(True)
        self.refresh_plot()

    def _copy_image(self):
        """Ctrl+C：把 Map 画布图像复制到剪贴板；
        焦点在文本输入框（连接符/S 参数）时让位给文本复制。"""
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):
            fw.copy()
            return
        QGuiApplication.clipboard().setPixmap(self.canvas.grab())
        self.lbl_info.setText("Map 图像已复制到剪贴板")

    # ---------------- Bin 列表面板 ----------------
    def _build_bin_panel(self):
        side = QWidget()
        side.setMinimumWidth(360)
        v = QVBoxLayout(side)
        v.setContentsMargins(8, 0, 0, 0)
        v.setSpacing(4)
        v.addWidget(QLabel("<b>Bin 显示开关（本片）</b>"))
        self.ed_bin_search = QLineEdit()
        self.ed_bin_search.setPlaceholderText("搜索 Bin 号 / 描述…")
        self.ed_bin_search.textChanged.connect(self._refresh_bin_panel)
        v.addWidget(self.ed_bin_search)
        row = QHBoxLayout()
        row.addWidget(QLabel("排序:"))
        self.cmb_bin_sort = QComboBox()
        self.cmb_bin_sort.addItems(["按 Bin 号", "按失效数量", "按复测回来"])
        self.cmb_bin_sort.currentIndexChanged.connect(self._refresh_bin_panel)
        row.addWidget(self.cmb_bin_sort, 1)
        self.cmb_bin_dir = QComboBox()
        self.cmb_bin_dir.addItems(["降序", "升序"])      # 默认降序
        self.cmb_bin_dir.currentIndexChanged.connect(self._refresh_bin_panel)
        row.addWidget(self.cmb_bin_dir)
        v.addLayout(row)
        self.bin_tbl = make_bin_tbl()
        self.bin_tbl.itemChanged.connect(self._on_bin_item_changed)
        v.addWidget(self.bin_tbl, 1)
        row = QHBoxLayout()
        b_all = QPushButton("全开")
        b_none = QPushButton("全关")
        b_all.clicked.connect(lambda: self._set_all_bins(True))
        b_none.clicked.connect(lambda: self._set_all_bins(False))
        row.addWidget(b_all)
        row.addWidget(b_none)
        v.addLayout(row)
        return side

    def _bin_stats(self):
        """当前视图有效 die 的各 Bin 数量与描述：counts {bin: n}, desc {bin: 描述}。"""
        counts, desc = {}, {}
        for r in self._eff_rows():
            b = r["bin_num"]
            counts[b] = counts.get(b, 0) + 1
            if r["bin_desc"] and b not in desc:
                desc[b] = r["bin_desc"]
        return counts, desc

    def _rec_counts(self):
        """各 Bin 的复测回来数量：复测前 Fail、复测后 Pass 的 die，
        按复测前 Bin 归类。"""
        rec = {}
        for b in self._rec.values():
            rec[b] = rec.get(b, 0) + 1
        return rec

    def _refresh_bin_panel(self):
        # 单趟统计当前视图有效 die：整体 Bin 数量/描述 + 每 site 的 Bin 数量
        counts, desc = {}, {}
        sites = site_columns(self.rows)     # 本片全部 site，列不随视图切换变化
        s_cnt, s_tot = {s: {} for s in sites}, {s: 0 for s in sites}
        for r in self._eff_rows():
            b = r["bin_num"]
            counts[b] = counts.get(b, 0) + 1
            if r["bin_desc"] and b not in desc:
                desc[b] = r["bin_desc"]
            s = r.get("site", "")
            if s in s_cnt:
                s_cnt[s][b] = s_cnt[s].get(b, 0) + 1
                s_tot[s] += 1
        total = sum(counts.values())
        rec = self._rec_counts()
        n_die = len(self.first_at)
        # 每 site 的复测回来：按复测前测试所在 site 归类，
        # 分母为该 site 的物理 die 数（与整体口径一致）
        s_die, s_rec = {s: 0 for s in sites}, {s: {} for s in sites}
        for k, f in self.first_at.items():
            s = f.get("site", "")
            if s in s_die:
                s_die[s] += 1
                if k in self._rec:
                    b0 = self._rec[k]
                    s_rec[s][b0] = s_rec[s].get(b0, 0) + 1
        q = self.ed_bin_search.text().strip().casefold()
        bins = sorted(counts)
        sort_mode = self.cmb_bin_sort.currentIndex()
        descending = self.cmb_bin_dir.currentIndex() == 0   # 默认降序
        if sort_mode == 1:      # 按失效数量
            bins.sort(key=lambda b: counts[b], reverse=descending)
        elif sort_mode == 2:    # 按复测回来数量
            bins.sort(key=lambda b: rec.get(b, 0), reverse=descending)
        else:                   # 按 Bin 号
            bins.sort(reverse=descending)
        tbl = self.bin_tbl
        set_bin_tbl_sites(tbl, sites)
        tbl.blockSignals(True)
        tbl.setRowCount(0)
        for b in bins:
            label = f"Bin {b}" + (f"：{desc[b]}" if b in desc else "")
            if b == PASS_BIN:
                label += "（Pass）"
            if q and q not in label.casefold():
                continue
            row = tbl.rowCount()
            tbl.insertRow(row)
            it0 = QTableWidgetItem(
                color_icon(self.win.bin_colors.get(b, "#999999"), 16),
                f"Bin {b}" + ("（Pass）" if b == PASS_BIN else ""))
            it0.setData(Qt.UserRole, b)
            it0.setFlags(it0.flags() | Qt.ItemIsUserCheckable)
            it0.setCheckState(Qt.Unchecked if b in self.hidden_bins
                              else Qt.Checked)
            tbl.setItem(row, 0, it0)
            tbl.setItem(row, 1, QTableWidgetItem(desc.get(b, "")))
            tbl.setItem(row, 2, _num_item(str(counts[b])))
            tbl.setItem(row, 3, _num_item(
                f"{counts[b] / total * 100:.2f}%" if total else "-"))
            rc = rec.get(b, 0)
            tbl.setItem(row, 4,
                        _num_item(str(rc) if self.has_retest else "-"))
            tbl.setItem(row, 5, _num_item(
                f"{rc / n_die * 100:.2f}%"
                if self.has_retest and n_die else "-"))
            for i, s in enumerate(sites):   # 每 site：Bin 占比 / 复测回来比例
                tbl.setItem(row, 6 + 2 * i, _num_item(
                    f"{s_cnt[s].get(b, 0) / s_tot[s] * 100:.2f}%"
                    if s_tot[s] else "-"))
                tbl.setItem(row, 7 + 2 * i, _num_item(
                    f"{s_rec[s].get(b, 0) / s_die[s] * 100:.2f}%"
                    if self.has_retest and s_die[s] else "-"))
        tbl.blockSignals(False)
        if not getattr(tbl, "_fit_done", False):
            tbl.resizeColumnsToContents()
            # Qt 的列宽自适应不含勾选框宽度，Bin 列补一点避免文字被截断
            tbl.setColumnWidth(0, tbl.columnWidth(0) + 24)
            tbl._fit_done = True

    def _on_bin_item_changed(self, item):
        if item.column() != 0:              # 只有 Bin 列带勾选框
            return
        b = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.hidden_bins.discard(b)
        else:
            self.hidden_bins.add(b)
        self.refresh_plot()

    def _set_all_bins(self, on):
        if on:
            self.hidden_bins.clear()
        else:
            self.hidden_bins = set(self._bin_stats()[0])
        self.refresh_plot()

    # ---------------- 视图（复测） ----------------
    def view_mode(self):
        """当前视图：first（复测前）/ last（复测后）/ rec（复测恢复）。"""
        return self.cmb_view.currentData() if self.has_retest else "first"

    def _eff_rows(self):
        """当前视图的有效 die 行：复测前/后取每坐标首/末次测试；
        恢复视图取“复测前 Fail、复测后 Pass”坐标的复测前行。"""
        mode = self.view_mode()
        if mode == "last":
            return list(self.last_at.values())
        if mode == "rec":
            return [self.first_at[k] for k in self._rec]
        return list(self.first_at.values())

    # ---------------- 绘制 ----------------
    def refresh_plot(self):
        self.ax.clear()
        if not self.rows:
            self.canvas.draw_idle()
            return
        xs = sorted({r["x"] for r in self.rows})
        ys = sorted({r["y"] for r in self.rows})
        # 整列/整行坐标缺失时留空：栅格覆盖完整整数区间，不挤压在一起；
        # 坐标区间过大（稀疏坐标）时退回紧凑布局，防止栅格占用过多内存
        x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
        if (x1 - x0 + 1) * (y1 - y0 + 1) <= self.MAX_GRID_CELLS:
            xs_u, ys_u = range(x0, x1 + 1), range(y0, y1 + 1)
        else:
            xs_u, ys_u = xs, ys
        xi = {x: i for i, x in enumerate(xs_u)}
        yi = {y: i for i, y in enumerate(ys_u)}
        bins = sorted(self.win.bin_colors)
        bi = {b: i for i, b in enumerate(bins)}
        mode = self.view_mode()
        grid = np.full((len(ys_u), len(xs_u)), np.nan)
        if mode == "rec":
            # 复测恢复视图：有 die 的坐标统一铺灰，
            # 恢复（Fail→Pass）的 die 按复测前 Bin 着色覆盖
            igray = len(bins)
            for k in self.die_at:
                grid[yi[k[1]], xi[k[0]]] = igray
            for k, b in self._rec.items():
                if b not in self.hidden_bins:   # 面板中关闭的 Bin 回落为灰
                    grid[yi[k[1]], xi[k[0]]] = bi[b]
            colors = [self.win.bin_colors[b] for b in bins] + [self.RETEST_GRAY]
        else:
            for r in self._eff_rows():
                if r["bin_num"] in self.hidden_bins:     # 面板中关闭的 Bin 不显示
                    continue
                grid[yi[r["y"]], xi[r["x"]]] = bi[r["bin_num"]]
            colors = [self.win.bin_colors[b] for b in bins]
        cmap = ListedColormap(colors)
        cmap.set_bad("#f3f3f3")             # 无 die 的空位
        ext = [xs_u[0] - 0.5, xs_u[-1] + 0.5, ys_u[0] - 0.5, ys_u[-1] + 0.5]
        # 默认 aspect="equal"：X/Y 等比例，晶圆不因两边长度不同而变形（保持圆形）；
        # 勾选「Die 按 X/Y 反比」后格子宽:高 = Y 数:X 数（die 越多的一边越窄）
        nx, ny = len(xs_u), len(ys_u)
        aspect = (nx / ny) if self.chk_daspect.isChecked() else "equal"
        self.ax.imshow(np.ma.masked_invalid(grid), cmap=cmap,
                       vmin=0, vmax=max(len(colors) - 1, 1),
                       extent=ext, origin="lower", aspect=aspect,
                       interpolation="nearest", zorder=1)
        # 轴增长方向由主窗口组合框决定（Y 默认向下递增）
        if self.win.cmb_x.currentIndex() == 1:
            self.ax.set_xlim(ext[1], ext[0])
        else:
            self.ax.set_xlim(ext[0], ext[1])
        if self.win.cmb_y.currentIndex() == 1:
            self.ax.set_ylim(ext[3], ext[2])
        else:
            self.ax.set_ylim(ext[2], ext[3])
        if self.chk_grid.isChecked():       # 晶格线：die 边界的细白线
            self.ax.set_xticks([x - 0.5 for x in xs_u] + [xs_u[-1] + 0.5],
                               minor=True)
            self.ax.set_yticks([y - 0.5 for y in ys_u] + [ys_u[-1] + 0.5],
                               minor=True)
            self.ax.grid(which="minor", color="#ffffff", lw=0.5, zorder=2)
            self.ax.tick_params(which="minor", length=0)
        self.ax.set_xlabel("DIE X")
        self.ax.set_ylabel("DIE Y")
        self.ax.tick_params(labelsize=8)
        self._sel_artist = self.ax.scatter(
            [], [], s=140, marker="s", facecolors="none",
            edgecolors="#e81123", linewidths=1.6, zorder=3)
        self._update_sel_overlay()
        self.fig.tight_layout()
        self.canvas.draw_idle()
        self._refresh_bin_panel()

    def _update_sel_overlay(self):
        if self._sel_artist is None:
            return
        pts = list(self.selected)
        self._sel_artist.set_offsets(pts if pts else np.empty((0, 2)))
        self.lbl_sel.setText(f"已选 {len(pts)}")
        self._refresh_sel_table()

    # 选中极多时表格只显示前若干行，避免数十万单元格卡界面
    SEL_TABLE_CAP = 2000

    def _refresh_sel_table(self):
        """选点表格：选中 Die 的 X/Y/Bin/描述 + 程序合成的匹配串。

        连接符、Wafer ID 补齐设置变化时同步刷新（匹配串随之变化）。"""
        tbl = self.sel_table
        keys = sorted(self.selected)[:self.SEL_TABLE_CAP]
        tbl.setUpdatesEnabled(False)
        tbl.setRowCount(len(keys))
        for i, k in enumerate(keys):
            r = self.die_at[k]
            for j, v in enumerate((str(k[0]), str(k[1]),
                                   f"Bin {r['bin_num']}", r["bin_desc"],
                                   self._match_str(k))):
                tbl.setItem(i, j, QTableWidgetItem(v))
        tbl.setUpdatesEnabled(True)

    def _on_wpad_changed(self, on):
        self.spin_wpad.setEnabled(on)
        self._refresh_sel_table()

    # ---------------- 选点表格弹出 ----------------
    def _popout_table(self):
        """把选点表格移入独立窗口；关闭弹窗后自动嵌回原位。

        移动的是表格本体而非副本，弹出期间点选/框选仍实时刷新。"""
        if self._tbl_pop is not None:
            self._tbl_pop[0].raise_()
            self._tbl_pop[0].activateWindow()
            return
        idx = self.layout().indexOf(self._tbl_sec)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"选点表格 — LOT {self.lot} / Wafer {self.wafer}")
        dlg.setWindowFlags(Qt.Window |
                           Qt.WindowMinMaxButtonsHint |
                           Qt.WindowCloseButtonHint)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(8, 8, 8, 8)
        v.addWidget(self._tbl_sec)
        dlg.resize(760, 420)
        self.sel_table.setMaximumHeight(16777215)   # 弹窗中表格占满
        self._tbl_sec.show()
        self._tbl_pop = (dlg, idx)
        dlg.finished.connect(self._dock_table)
        dlg.show()              # 非模态：Map 与表格弹窗可同时操作

    def _dock_table(self, _r=0):
        pair, self._tbl_pop = self._tbl_pop, None
        if pair is None:
            return
        _dlg, idx = pair
        self.layout().insertWidget(idx, self._tbl_sec)
        self.sel_table.setMaximumHeight(130)
        self._tbl_sec.show()

    # ---------------- 交互 ----------------
    def _die_near(self, x, y):
        if x is None or y is None:
            return None
        key = (int(round(x)), int(round(y)))
        if key in self.die_at and abs(x - key[0]) <= 0.6 and abs(y - key[1]) <= 0.6:
            return key
        return None

    def _on_press(self, event):
        if event.inaxes is not self.ax:
            return
        if event.button == 1:
            self._press = (event.x, event.y, event.xdata, event.ydata)
        elif event.button == 3:
            self._zpress = (event.x, event.y, event.xdata, event.ydata)

    def _on_motion(self, event):
        if event.inaxes is not self.ax or event.xdata is None:
            QToolTip.hideText()
            return
        if self._press is not None:         # 左键拖动 -> 框选（并集）
            dx = abs(event.x - self._press[0])
            dy = abs(event.y - self._press[1])
            if dx > 6 or dy > 6:
                x0, y0 = self._press[2], self._press[3]
                if self._rect is not None:
                    self._rect.remove()
                self._rect = Rectangle(
                    (min(x0, event.xdata), min(y0, event.ydata)),
                    abs(event.xdata - x0), abs(event.ydata - y0),
                    fc="#0067c0", ec="#0067c0", lw=1.0, alpha=0.15, zorder=2)
                self.ax.add_patch(self._rect)
                self.canvas.draw_idle()
            return
        if self._zpress is not None:        # 右键拖动 -> 框选放大
            dx = abs(event.x - self._zpress[0])
            dy = abs(event.y - self._zpress[1])
            if dx > 6 or dy > 6:
                x0, y0 = self._zpress[2], self._zpress[3]
                if self._zrect is not None:
                    self._zrect.remove()
                self._zrect = Rectangle(
                    (min(x0, event.xdata), min(y0, event.ydata)),
                    abs(event.xdata - x0), abs(event.ydata - y0),
                    fc="#107c10", ec="#107c10", lw=1.0, alpha=0.12, zorder=2)
                self.ax.add_patch(self._zrect)
                self.canvas.draw_idle()
            return
        # 悬浮显示 die 信息（光标旁 QToolTip + 底部栏）
        key = self._die_near(event.xdata, event.ydata)
        if key:
            tip = self._tip_for(key)
            self.lbl_info.setText(tip)
            QToolTip.showText(QCursor.pos(), tip, self.canvas)
        else:
            QToolTip.hideText()

    def _tip_for(self, key):
        """悬浮提示：按当前视图给出该坐标的 Bin 信息。

        复测坐标标注测试次数；恢复视图标明复测前的失效 Bin。"""
        f = self.first_at.get(key)
        l = self.last_at.get(key)
        if f is None:
            return ""
        x, y = key
        n = self._n_tests.get(key, 1)

        def _txt(r):
            s = f"Bin {r['bin_num']}"
            if r["bin_desc"]:
                s += f"：{r['bin_desc']}"
            return s

        mode = self.view_mode()
        if mode == "rec":
            if key in self._rec:
                return (f"({x}, {y})  复测恢复：复测前 {_txt(f)} → "
                        f"复测后 {_txt(l)}")
            return f"({x}, {y})  {_txt(l)}（非复测恢复 die）"
        if mode == "last":
            tip = f"({x}, {y})  {_txt(l)}"
            if n > 1:
                tip += f"（复测后 / 共测 {n} 次；复测前 {_txt(f)}）"
            return tip
        tip = f"({x}, {y})  {_txt(f)}"
        if n > 1:
            tip += f"（复测前 / 共测 {n} 次；复测后 {_txt(l)}）"
        return tip

    def _on_release(self, event):
        if event.button == 3 and self._zpress is not None:
            _, _, x0, y0 = self._zpress
            self._zpress = None
            if self._zrect is not None:     # 框选放大
                rect, self._zrect = self._zrect, None
                rect.remove()
                if event.xdata is not None:
                    x1, y1 = event.xdata, event.ydata
                    if x0 != x1 and y0 != y1:
                        lo_x, hi_x = sorted((x0, x1))
                        lo_y, hi_y = sorted((y0, y1))
                        # 保持当前轴增长方向（支持递增 ←/↓ 模式）
                        if self.ax.get_xlim()[0] > self.ax.get_xlim()[1]:
                            self.ax.set_xlim(hi_x, lo_x)
                        else:
                            self.ax.set_xlim(lo_x, hi_x)
                        if self.ax.get_ylim()[0] > self.ax.get_ylim()[1]:
                            self.ax.set_ylim(hi_y, lo_y)
                        else:
                            self.ax.set_ylim(lo_y, hi_y)
                self.canvas.draw_idle()
            return
        if self._press is None or event.button != 1:
            return
        px, py, x0, y0 = self._press
        self._press = None
        if self._rect is not None:          # 框选：并集（保留之前点选）
            rect, self._rect = self._rect, None
            rect.remove()
            if event.xdata is not None:
                x1, y1 = event.xdata, event.ydata
                lo_x, hi_x = sorted((x0, x1))
                lo_y, hi_y = sorted((y0, y1))
                self.selected |= {k for k in self.die_at
                                  if lo_x <= k[0] <= hi_x
                                  and lo_y <= k[1] <= hi_y}
        elif event.inaxes is self.ax:       # 点选：切换单个
            key = self._die_near(event.xdata, event.ydata)
            if key:
                self.selected.symmetric_difference_update({key})
        self._update_sel_overlay()
        self.canvas.draw_idle()

    def clear_selection(self):
        self.selected.clear()
        self._update_sel_overlay()
        self.canvas.draw_idle()

    # ---------------- 查找导入 ----------------
    def _wafer_str(self, r):
        """匹配串中的 WAFER 部分：开启长度补齐时按位左补零
        （如 Wafer 2 补 2 位 -> 02）；非数字 Wafer 长度已达位宽则不变。"""
        w = r["wafer"]
        if self.chk_wpad.isChecked():
            w = w.zfill(self.spin_wpad.value())
        return w

    def _match_str(self, k):
        """程序合成的 die 匹配串：LOT + 连接符 + WAFER + 连接符 + X + 连接符 + Y。"""
        c = self.ed_conn.text() or "_"
        r = self.die_at[k]
        return f"{r['lot']}{c}{self._wafer_str(r)}{c}{k[0]}{c}{k[1]}"

    def selected_strings(self):
        """选中 Die 的查找串（去重，保持顺序）。"""
        keys = sorted(self.selected)
        return finder.dedupe([self._match_str(k) for k in keys])

    def _do_import(self):
        if self._worker is not None and self._worker.isRunning():
            return                                  # 上一次查找还在进行
        if not self.selected:
            msgbox.information(self, "未选择 Die",
                                    "请先点选或框选要导入的 Die")
            return
        locs = self.win.locations()
        if not locs:
            msgbox.information(self, "无检索位置",
                                    "请先在主窗口添加 SNP 检索位置")
            return
        param = self.cmb_param.currentText().strip().upper().replace(" ", "")
        try:
            parse_param(param)
        except ValueError as e:
            msgbox.warning(self, "S 参数无效", str(e))
            return
        strings = self.selected_strings()
        self._param = param
        self._str2die = {self._match_str(k): self.die_at[k]
                         for k in sorted(self.selected)}
        self.btn_import.setEnabled(False)
        self.progress.setRange(0, len(locs))
        self.progress.setValue(0)
        self.progress.show()
        # 后台线程扫描：大压缩包/大量文件时界面不卡死
        self._worker = finder.ScanWorker(locs, strings, parent=self)
        self._worker.sig_progress.connect(
            lambda done, _total: self.progress.setValue(done))
        self._worker.sig_done.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, groups):
        self.btn_import.setEnabled(True)
        if groups is None:
            self.progress.hide()
            if self._worker and self._worker.error:
                msgbox.warning(self, "查找失败", self._worker.error)
            return
        pairs = finder.apply_policy(groups, self.cmb_policy.currentData())
        entries, failed = [], []
        self.progress.setRange(0, max(len(pairs), 1))
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for i, (key, hit) in enumerate(pairs):
                die = self._str2die.get(key)
                if die is None:
                    continue
                try:
                    path = finder.hit_to_path(hit, self.win.extractor)
                    entries.append(dict(
                        path=path, bin_num=die["bin_num"],
                        bin_desc=die["bin_desc"],
                        is_pass=(die["bin_num"] == PASS_BIN)))
                except Exception as e:      # noqa: BLE001
                    failed.append(f"{hit.name}: {e}")
                self.progress.setValue(i + 1)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        missed = len(self.selected) - len(entries) - len(failed)
        msg = f"匹配 {len(entries)} 个文件"
        if missed > 0:
            msg += f"，{missed} 个 Die 未匹配到文件"
        if failed:
            msgbox.warning(self, "部分文件解压失败", "\n".join(failed))
        self.lbl_info.setText(msg)
        if entries:
            self.win.emit_import(entries, self._param)

    def stop_worker(self):
        """取消后台查找并等其退出（重新读取数据/关闭窗口前调用）。"""
        if self._worker is not None and self._worker.isRunning():
            self._worker.abort()
            self._worker.wait(10000)

    def closeEvent(self, event):
        # 关闭只是隐藏：实例由主窗口 _maps 保留，再次打开时选中标记、
        # 缩放状态都在（重新读取数据时才会销毁重建）
        self.stop_worker()
        event.ignore()
        self.hide()
