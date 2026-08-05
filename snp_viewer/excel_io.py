"""Excel 读取（fastexcel 解析 + polars 处理）与多进程并行加速。

本模块不依赖 PyQt / matplotlib：多进程 worker（spawn 子进程）只需加载
本模块即可工作，启动开销小。wafermap / finder 的 Excel 读取都走这里。

并行策略（"榨干性能但不崩溃"）：
- worker 数按硬件自适应：min(CPU 核数, 可用内存 / 0.5GB, 任务数)，
  解析大 Excel 时每 worker 预留约 0.5GB 内存，避免把机器打爆；
- 进程池全局复用（懒创建），避免每次操作都付出 spawn 启动成本；
- 池损坏（BrokenProcessPool 等）自动重建一次，仍失败退回顺序执行，
  任何环境下功能都可用；
- 结果按任务提交顺序返回（pool.map 保序），复测前后等顺序语义不变。
"""
import os
import re
import threading

# ---------------- 单元格 / Bin 解析（纯函数，worker 也用） ----------------

_BIN_RE = re.compile(r"^\s*(\d+)\s*(?::\s*(.+?))?\s*$")


def is_na(v):
    """空值判断：None 或 NaN（不依赖 pandas）。"""
    return v is None or (isinstance(v, float) and v != v)


def cell_str(v):
    """单元格 -> 字符串；空值为 ''；浮点整数（Excel 数字常读成浮点）去 .0。"""
    if is_na(v):
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def cell_int(v):
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def cell_float(v):
    """单元格 -> float；空值/非数值为 NaN（Umap 参数列用）。"""
    if is_na(v):
        return float("nan")
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return float("nan")


def parse_bin(value):
    """BIN 值 -> (bin 号, 描述)。支持 '3' 或 '3:OpenShort'。无法解析返回 (None, '')。"""
    if value is None:
        return None, ""
    s = str(value).strip()
    if s.endswith(".0"):           # Excel 数字常被读成浮点
        s = s[:-2]
    m = _BIN_RE.match(s)
    if not m:
        return None, ""
    return int(m.group(1)), (m.group(2) or "").strip()


# ---------------- fastexcel + polars 读取 ----------------

def read_sheet(path, sheet, use_columns=None, n_rows=None):
    """读单个 sheet 为 polars.DataFrame；列名统一 strip 成 str。

    sheet 不存在返回 None；其它错误抛异常给调用方决定跳过策略。"""
    import fastexcel

    reader = fastexcel.read_excel(path)
    if sheet not in reader.sheet_names:
        return None
    kw = {}
    if use_columns is not None:
        kw["use_columns"] = use_columns
    if n_rows is not None:
        kw["n_rows"] = n_rows
    df = reader.load_sheet_by_name(sheet, **kw).to_polars()
    ren = {c: str(c).strip() for c in df.columns}
    ren = {k: v for k, v in ren.items() if k != v}
    if ren:
        df = df.rename(ren)
    return df


def df_rows(df, cols, site_col=None):
    """从整表 DataFrame 提取角色列 -> [dict(lot, wafer, x, y, bin_num, bin_desc, site)]。

    cols 顺序固定为 (LOT, WAFER, DIE X, DIE Y, BIN)；site_col 可选，
    未给出或表中无此列时行的 site 为 ''。"""
    data = [df[c].to_list() for c in cols]
    sdata = (df[site_col].to_list()
             if site_col and site_col in df.columns else None)
    rows = []
    for i, (lot, waf, x, y, b) in enumerate(zip(*data)):
        xi, yi = cell_int(x), cell_int(y)
        bnum, bdesc = parse_bin(b)
        if xi is None or yi is None or bnum is None:
            continue
        rows.append(dict(lot=cell_str(lot), wafer=cell_str(waf),
                         x=xi, y=yi, bin_num=bnum, bin_desc=bdesc,
                         site=cell_str(sdata[i]) if sdata is not None else ""))
    return rows


def df_umap_rows(df, cols, param_cols):
    """从整表 DataFrame 提取 Umap 数据行。

    cols 顺序固定为 (LOT, WAFER, DIE X, DIE Y)（无 BIN 角色）；
    param_cols 为用户多选的数值参数列，单元格转 float，非数值为 NaN。
    返回 [dict(lot, wafer, x, y, params={列名: float})]；
    X/Y 无法解析为整数的行跳过。"""
    data = [df[c].to_list() for c in cols]
    pdata = {c: (df[c].to_list() if c in df.columns else None)
             for c in param_cols}
    rows = []
    n = len(data[0]) if data else 0
    for i in range(n):
        xi, yi = cell_int(data[2][i]), cell_int(data[3][i])
        if xi is None or yi is None:
            continue
        params = {c: (cell_float(vals[i]) if vals is not None
                      else float("nan"))
                  for c, vals in pdata.items()}
        rows.append(dict(lot=cell_str(data[0][i]),
                         wafer=cell_str(data[1][i]),
                         x=xi, y=yi, params=params))
    return rows


# ---------------- 多进程 worker（必须模块级，可 pickling） ----------------

def wafer_pair_rows(arg):
    """worker：解析一个 (文件, sheet) 的 wafer 数据。

    arg = (path, sheet, cols[, site_col])。返回 (rows, skip_reason)；
    skip_reason 为空串表示成功。"""
    path, sheet, cols = arg[:3]
    site_col = arg[3] if len(arg) > 3 else None
    try:
        df = read_sheet(path, sheet)
        if df is None:
            return [], "无此 Sheet"
        if not all(c in df.columns for c in cols):
            return [], "角色列不全"
        # 切片要带上 site 列（去重防止与角色列重复选择时出错）
        take = list(dict.fromkeys(
            cols + ([site_col] if site_col and site_col in df.columns else [])))
        return df_rows(df[take], cols, site_col), ""
    except Exception as e:      # noqa: BLE001 - 单个文件失败不拖垮整体
        return [], f"读取失败: {e}"


def wafer_pair_sheet(arg):
    """worker：整表读取一个 (文件, sheet)（读取列名/建缓存用）。

    arg = (path, sheet)。返回 (df, err)；df 为 polars.DataFrame（可 pickling），
    sheet 不存在时 df 为 None 且 err 为空串。"""
    path, sheet = arg
    try:
        return read_sheet(path, sheet), ""
    except Exception as e:      # noqa: BLE001
        return None, str(e)


def umap_pair_rows(arg):
    """worker：解析一个 (文件, sheet) 的 Umap 数据（角色列 + 数值参数列）。

    arg = (path, sheet, cols, param_cols)；cols 顺序 (LOT, WAFER, X, Y)。
    角色列不全跳过；个别参数列缺失不跳过（该列全部填 NaN）。
    返回 (rows, skip_reason)；skip_reason 为空串表示成功。"""
    path, sheet, cols, param_cols = arg
    try:
        df = read_sheet(path, sheet)
        if df is None:
            return [], "无此 Sheet"
        if not all(c in df.columns for c in cols):
            return [], "角色列不全"
        return df_umap_rows(df, cols, param_cols), ""
    except Exception as e:      # noqa: BLE001 - 单个文件失败不拖垮整体
        return [], f"读取失败: {e}"


def excel_columns_one(arg):
    """worker：读一个文件的指定列，单元格全部转字符串。

    arg = (path, sheet, columns)。返回 {列名: [字符串, ...]}（缺 sheet/列的
    列给出空列表，读取失败同样空列表）。"""
    path, sheet, columns = arg
    out = {c: [] for c in columns}
    try:
        df = read_sheet(path, sheet)
        if df is not None:
            for c in columns:
                if c in df.columns:
                    out[c] = [cell_str(v) for v in df[c].to_list()]
    except Exception as e:      # noqa: BLE001
        print(f"Excel 读取失败 {path}: {e}")
    return out


def pool_probe(x):
    """冒烟测试用：验证打包环境下 spawn 子进程池可用。返回 (pid, x)。"""
    return os.getpid(), x


class TaskAborted(Exception):
    """任务流被调用方主动中止（如查找取消）：直接向上抛，不触发池重建。"""


# ---------------- 进程池（硬件自适应 + 全局复用 + 顺序兜底） ----------------

def default_workers():
    """并行 worker 数：min(CPU 核数, 可用内存 / 0.5GB)，至少 1。

    每个 Excel/SNP 解析 worker 预留约 0.5GB：内存紧张的老机器自动
    降并发，避免多进程同时解析大文件把内存打爆。"""
    n = os.cpu_count() or 4
    try:
        import psutil
        avail = psutil.virtual_memory().available
        n = min(n, max(1, int(avail // (512 * 1024 ** 2))))
    except Exception:           # noqa: BLE001 - 拿不到内存信息就只看 CPU
        pass
    return max(1, n)


_POOL = None
_POOL_LOCK = threading.Lock()


def _get_pool():
    """全局懒创建进程池（worker 数 = default_workers()，建好后复用）。"""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            from concurrent.futures import ProcessPoolExecutor
            _POOL = ProcessPoolExecutor(max_workers=default_workers())
        return _POOL


def _reset_pool():
    global _POOL
    with _POOL_LOCK:
        old, _POOL = _POOL, None
    if old is not None:
        try:
            old.shutdown(wait=False, cancel_futures=True)
        except Exception:       # noqa: BLE001 - 池已损坏时 shutdown 也可能抛
            pass


import atexit  # noqa: E402

# 进程退出前主动关池：否则池管理线程在解释器收尾阶段才醒来，
# 会向 stderr 打无害但吓人的 AttributeError（模块已开始析构）
atexit.register(_reset_pool)


def parallel_map(fn, args, progress_cb=None, min_tasks=4):
    """多进程并行执行 fn(arg)，结果按 args 顺序返回（保序）。

    任务数 < min_tasks 或只有 1 个可用 worker 时直接顺序执行；
    进程池损坏时自动重建一次，仍失败退回顺序执行（功能不中断）。
    progress_cb: 可选，每完成一个任务回调 progress_cb(已完成数, 总数)。
    所有任务都是纯函数（读文件 -> 返回数据），失败重跑无副作用。
    """
    args = list(args)
    total = len(args)
    done = [0]

    def tick():
        done[0] += 1
        if progress_cb:
            progress_cb(done[0], total)

    def sequential():
        out = []
        for a in args:
            out.append(fn(a))
            tick()
        return out

    if total < min_tasks or default_workers() < 2:
        return sequential()
    for attempt in range(2):            # 第一次失败重建池再试一次
        try:
            out = []
            for r in _get_pool().map(fn, args):
                out.append(r)
                tick()
            return out
        except TaskAborted:
            raise                       # 主动取消：直接向上抛，不重试
        except Exception as e:          # noqa: BLE001 - 含 BrokenProcessPool
            print(f"多进程执行失败（{'重试' if attempt == 0 else '退回顺序执行'}）: {e}")
            _reset_pool()
    return sequential()
