"""数据模型与小工具函数。"""
import os
import re
from dataclasses import dataclass, asdict

# ---------------- 压缩包虚拟路径 ----------------
# “压缩包路径::包内成员名”形式的伪路径：zip/rar 命中的 SNP 不解压到临时目录，
# 加载时直接读成员字节流交给 skrf（见 finder.read_member_text）。
# Windows 文件名不允许出现 ':'，正常路径不会有 '::'，作分隔符安全。
VIRT_SEP = "::"


def is_virtual_path(path):
    return isinstance(path, str) and VIRT_SEP in path


def split_virtual_path(path):
    """虚拟路径 -> (压缩包路径, 包内成员名)。"""
    return path.split(VIRT_SEP, 1)


def make_virtual_path(container, member):
    return f"{container}{VIRT_SEP}{member}"


def canon_path(p):
    """统一路径规范：真实路径取 abspath；虚拟路径只规范化容器部分，
    成员名固定用 '/'（zip/rar 包内路径约定，读取时按原名查找）。"""
    if is_virtual_path(p):
        c, m = split_virtual_path(p)
        return make_virtual_path(os.path.abspath(c), m.replace("\\", "/"))
    return os.path.abspath(p)


def path_exists(p):
    """存在性检查：虚拟路径检查压缩包本体是否存在。"""
    if is_virtual_path(p):
        return os.path.isfile(split_virtual_path(p)[0])
    return os.path.exists(p)

# 默认曲线配色（取自 WinUI 调色板，辨识度高）
DEFAULT_COLORS = [
    "#0067c0", "#d83b01", "#107c10", "#881798", "#ca5010",
    "#038387", "#c30052", "#5b5fc7", "#986f0b", "#e81123",
]

_PARAM_RE_1 = re.compile(r"^[Ss](\d{1,2}),(\d{1,2})$")   # S2,1 形式
_PARAM_RE_2 = re.compile(r"^[Ss](\d)(\d)$")               # S21 形式
_VALUE_RE = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([kMGmunp]?)\s*$")
_SUFFIX = {"": 1.0, "k": 1e3, "M": 1e6, "G": 1e9,
           "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12}


@dataclass
class Trace:
    """一条曲线：某个 SNP 文件中的某个 S 参数。"""
    file: str
    param: str
    color: str = DEFAULT_COLORS[0]
    visible: bool = True
    name: str = ""          # 自定义图例名，空则使用默认
    tooltip: str = ""       # 鼠标悬浮提示（如 Bin 描述），空则无
    style: str = "-"        # matplotlib 线型（"-" 实线 / "--" 虚线等）

    @property
    def label(self):
        if self.name:
            return self.name
        return f"{os.path.splitext(os.path.basename(self.file))[0]}:{self.param}"

    def key(self):
        return (canon_path(self.file), self.param.upper())

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        return Trace(file=d["file"], param=d["param"],
                     color=d.get("color", DEFAULT_COLORS[0]),
                     visible=d.get("visible", True),
                     name=d.get("name", ""),
                     tooltip=d.get("tooltip", ""),
                     style=d.get("style", "-"))


def parse_param(param):
    """'S21' / 'S2,1' -> (输出端口, 输入端口)，0 基索引。"""
    m = _PARAM_RE_1.match(param) or _PARAM_RE_2.match(param)
    if not m:
        raise ValueError(f"无法解析 S 参数名: {param}")
    return int(m.group(1)) - 1, int(m.group(2)) - 1


def make_param_names(nports):
    """按行优先（输出端口）生成 S 参数名列表。"""
    names = []
    for i in range(1, nports + 1):
        for j in range(1, nports + 1):
            names.append(f"S{i}{j}" if nports <= 9 else f"S{i},{j}")
    return names


def parse_value(text):
    """解析带工程后缀的数值，如 '2.4G' -> 2.4e9，'-3' -> -3.0。"""
    m = _VALUE_RE.match(str(text))
    if not m:
        raise ValueError(f"无法解析数值: {text!r}（支持 k/M/G/m/u/n/p 后缀）")
    return float(m.group(1)) * _SUFFIX[m.group(2)]


def eng(value, unit="", places=3):
    """工程计数法格式化，如 2.4e9 -> '2.4GHz'。"""
    if value is None:
        return ""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if v == 0:
        return f"0{unit}"
    sign = "-" if v < 0 else ""
    v = abs(v)
    for factor, prefix in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k"),
                           (1.0, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n"),
                           (1e-12, "p")):
        if v >= factor * 0.9999 or factor == 1e-12:
            return f"{sign}{v / factor:.{places}g}{prefix}{unit}"
    return f"{sign}{v:.{places}g}{unit}"


def snp_to_arrays(path):
    """解析 SNP 文件 -> (f_hz, s, z0, name, error)。

    供多进程批量加载（excel_io.parallel_map）：返回值全部可 pickling
    （numpy 数组 / 字符串），skrf.Network 在主进程重建。
    出错不抛异常，错误信息由 error 带回主进程统一汇报。"""
    import io as _io

    try:
        import skrf as rf
        if is_virtual_path(path):
            from . import finder           # worker 内惰性导入
            container, member = split_virtual_path(path)
            buf = _io.StringIO(finder.read_member_text(container, member))
            # skrf 依据 .name 的扩展名识别 Touchstone 格式
            buf.name = member.replace("\\", "/").rsplit("/", 1)[-1]
            n = rf.Network(buf)
        else:
            n = rf.Network(path)
        return n.f, n.s, n.z0, (n.name or ""), ""
    except Exception as e:  # noqa: BLE001 - 单个文件失败不拖垮整体
        return None, None, None, "", str(e)


def network_from_arrays(f_hz, s, z0, name=""):
    """snp_to_arrays 的逆操作：在主进程把 numpy 数组重建为 skrf.Network。"""
    import skrf as rf
    nt = rf.Network(frequency=rf.Frequency.from_f(f_hz, unit="Hz"),
                    s=s, z0=z0)
    nt.name = name
    return nt


# ---------------- 仿真软件导出格式（CITIfile / MDIF） ----------------
# 与 Touchstone 不同，一个文件可包含多个网络；解析在主进程顺序完成
# （skrf.io 的解析很快，且多网络结果不适合 parallel_map 的
# “一文件一结果”模型）。
SIM_EXTS = (".cti", ".citi", ".mdf")


def is_sim_path(path):
    """是否为仿真软件导出格式（CITIfile / MDIF）文件路径。"""
    return (not is_virtual_path(path)
            and os.path.splitext(path)[1].lower() in SIM_EXTS)


def load_sim_networks(path):
    """解析 CITIfile / MDIF 文件 -> list[skrf.Network]（全部网络）。

    网络命名规则：“文件基名:网络名”（无网络名时用序号）。"""
    from skrf.io import Citi, Mdif
    ext = os.path.splitext(path)[1].lower()
    nets = (Citi(path) if ext in (".cti", ".citi") else Mdif(path)).networks
    if not nets:
        raise ValueError("文件中没有可导入的网络")
    base = os.path.splitext(os.path.basename(path))[0]
    for i, n in enumerate(nets):
        n.name = f"{base}:{n.name}" if n.name else f"{base}:{i + 1}"
    return nets
