"""文件查找：按“连接符拼接字符串”或正则，在文件夹/压缩包中深度检索 SNP 文件。

- 检索位置支持文件夹（os.scandir 深度遍历，比 os.walk 少一次逐文件 stat，
  目录项类型/修改时间直接取自 readdir 缓存）与 zip / 7z / rar 压缩包，
  文件夹/压缩包下的所有 SNP 文件（含任意深层子路径）都会纳入检索范围；
- zip / rar 命中的文件不解压：返回“压缩包::成员”虚拟路径，加载时直接读
  成员字节流交给 skrf（read_member_text）；7z 因 py7zr 无逐成员读接口，
  仍解压到临时目录（Extractor）；
- Excel 导入用 fastexcel 解析、polars 处理（见 excel_io），
  多文件多进程并行读取，速度快于 openpyxl + pandas；
- 预过滤用 Aho-Corasick 自动机：对每个文件名只扫描一遍即可找出所有
  命中串，复杂度与查找串数量基本无关（串多文件多时提速几个数量级）；
- 扫描在后台线程（ScanWorker）中进行，多个检索位置再用多进程并行，
  大压缩包不会卡死界面。
"""
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                             QComboBox, QDialog,
                             QDialogButtonBox, QFileDialog, QHBoxLayout,
                             QHeaderView, QInputDialog, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem,
                             QProgressBar, QPushButton, QScrollArea, QSplitter,
                             QTableWidget, QTableWidgetItem,
                             QVBoxLayout, QWidget)

from . import msgbox
from .models import make_virtual_path
from .panels import DropListWidget, attach_delete_menu, dropped_local_paths

SNP_EXT_RE = re.compile(r"\.s\d+p$", re.IGNORECASE)
REGEX_GROUP = "正则匹配"
CONNECTOR_DEFAULT = "_"
ARCHIVE_EXTS = (".zip", ".7z", ".rar")
EXCEL_EXTS = (".xlsx", ".xlsm", ".xlsb", ".xls")

# 重复匹配处理策略：(key, 显示名)
POLICIES = [("all", "全部导入"),
            ("mtime_new", "修改时间最新"),
            ("mtime_old", "修改时间最旧"),
            ("name_new", "文件名时间最新"),
            ("name_old", "文件名时间最旧")]


def is_snp_name(name):
    return bool(SNP_EXT_RE.search(name))


def is_archive_name(path):
    return os.path.splitext(path)[1].lower() in ARCHIVE_EXTS


def is_excel_name(path):
    return os.path.splitext(path)[1].lower() in EXCEL_EXTS


def is_location(path):
    """可作为检索位置：存在的文件夹，或 zip / 7z / rar 压缩包文件。"""
    return os.path.isdir(path) or (
        os.path.isfile(path) and is_archive_name(path))


def _base(member):
    """压缩包成员名（'/' 分隔）或相对路径取文件名部分。"""
    return member.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def dedupe(seq):
    """保序去重，忽略空串。"""
    seen, out = set(), []
    for s in seq:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


_TIME_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_./]?(\d{2})[-_./]?(\d{2})"
    r"(?:[-_T ]?(\d{2})[:.-]?(\d{2})(?:[:.-]?(\d{2})"
    r"(?:\.(\d{1,18}))?)?)?(?!\d)")

_FEMTO_DIGITS = 15        # 飞秒 = 小数点后 15 位


def name_time_key(name):
    """取文件名（不含后缀）中最后一个时间串，返回可比较键。

    键为 (datetime, 飞秒数字符串)：秒以后的小数按飞秒精度参与比较，
    不足 15 位右侧补零；无时间串返回 (datetime.min, 全零)。
    """
    stem = os.path.splitext(name)[0]
    best = None
    for m in _TIME_RE.finditer(stem):
        y, mo, d, h, mi, s = (int(g) if g else 0 for g in m.groups()[:6])
        frac = (m.group(7) or "").ljust(_FEMTO_DIGITS, "0")
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            continue
        if (h or mi) and not (h < 24 and mi < 60 and s < 60):
            continue
        try:
            best = (datetime(y, mo, d, h, mi, s), frac)   # 遍历完即取最后一个
        except ValueError:
            continue
    return best or (datetime.min, "0" * _FEMTO_DIGITS)


class Hit:
    """一个命中的 SNP 文件（文件夹中的文件或压缩包成员）。"""
    __slots__ = ("name", "container", "member", "mtime", "is_archive")

    def __init__(self, name, container, member, mtime, is_archive):
        self.name = name            # 文件名
        self.container = container  # 文件夹根路径 或 压缩包路径
        self.member = member        # 文件夹内相对路径 或 包内成员名
        self.mtime = mtime          # 修改时间戳，未知为 0
        self.is_archive = is_archive

    def location_text(self):
        if self.is_archive:
            return f"{self.container} 内: {self.member}"
        return self.container

    def fs_path(self):
        """非压缩包命中的实际文件系统路径。"""
        return os.path.join(self.container, self.member)


# ---------------- 扫描 ----------------

def _iter_folder_raw(root):
    """os.scandir 递归遍历（深度优先），产出 (相对路径, 文件名, mtime)。

    比 os.walk 高效：DirEntry 的类型/属性直接取自目录枚举（Windows 上
    is_dir/is_file/stat 不触发额外系统调用），os.walk 除枚举外还要为
    每个 SNP 文件单独 getmtime（一次 stat syscall/文件）。
    产出轻量元组而非 Hit：海量文件中往往只有少量命中，
    Hit 对象只在命中时构造（见 search_hits），省掉全量对象创建。"""
    stack = [root]
    while stack:
        dirpath = stack.pop()
        try:
            with os.scandir(dirpath) as it:
                entries = list(it)
        except OSError:                 # 无权限/已删除的目录跳过
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                    continue
                if not is_snp_name(e.name):
                    continue
                try:
                    mt = e.stat(follow_symlinks=False).st_mtime
                except OSError:
                    mt = 0.0
                yield os.path.relpath(e.path, root), e.name, mt
            except OSError:             # 枚举到一半被移走的项
                continue


def iter_folder(root):
    """os.scandir 递归遍历，产出 Hit（_iter_folder_raw 的薄包装）。"""
    for rel, name, mt in _iter_folder_raw(root):
        yield Hit(name, root, rel, mt, False)


def _parse_archive(path):
    """解析压缩包，返回 [(成员名, 文件名, mtime)]（仅 SNP 成员）。"""
    ext = os.path.splitext(path)[1].lower()
    out = []
    if ext == ".zip":
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                base = _base(info.filename)
                if is_snp_name(base):
                    out.append((info.filename, base,
                                datetime(*info.date_time).timestamp()))
    elif ext == ".7z":
        import py7zr
        with py7zr.SevenZipFile(path, "r") as z:
            for fi in z.list():
                if fi.is_directory:
                    continue
                base = _base(fi.filename)
                if is_snp_name(base):
                    ts = fi.creationtime.timestamp() if fi.creationtime else 0.0
                    out.append((fi.filename, base, ts))
    elif ext == ".rar":
        import rarfile
        with rarfile.RarFile(path) as z:
            for info in z.infolist():
                if info.isdir():
                    continue
                base = _base(info.filename)
                if is_snp_name(base):
                    mt = info.mtime.timestamp() if info.mtime else 0.0
                    out.append((info.filename, base, mt))
    else:
        raise ValueError(f"不支持的压缩包格式: {path}")
    return out


from collections import OrderedDict  # noqa: E402

# 压缩包成员索引缓存：大压缩包重复查找时不必重新解析中央目录
# （成员几十万的 zip 仅解析一次就要数秒）。键 = 压缩包绝对路径，
# 值 = ((mtime, size), 成员索引)；压缩包变动（mtime/size 变化）自动失效。
_ARCHIVE_CACHE = OrderedDict()
_ARCHIVE_CACHE_MAX = 8            # 最多缓存的压缩包个数（LRU 逐出）


def _archive_index(path):
    """压缩包内 SNP 成员索引 [(成员名, 文件名, mtime)]（带 LRU 缓存）。"""
    key = os.path.abspath(path)
    try:
        st = os.stat(path)
        stamp = (st.st_mtime, st.st_size)
    except OSError:
        stamp = None
    ent = _ARCHIVE_CACHE.get(key)
    if ent is not None and ent[0] == stamp:
        _ARCHIVE_CACHE.move_to_end(key)
        return ent[1]
    members = _parse_archive(path)
    if stamp is not None:
        _ARCHIVE_CACHE[key] = (stamp, members)
        _ARCHIVE_CACHE.move_to_end(key)
        while len(_ARCHIVE_CACHE) > _ARCHIVE_CACHE_MAX:
            _ARCHIVE_CACHE.popitem(last=False)
    return members


def _iter_archive_raw(path):
    """产出 (成员名, 文件名, mtime) 轻量元组（仅 SNP 成员）。"""
    yield from _archive_index(path)


def iter_archive(path):
    """压缩包内 SNP 成员，产出 Hit（_archive_index 的薄包装）。"""
    for member, base, mt in _archive_index(path):
        yield Hit(base, path, member, mt, True)


# ---------------- 压缩包成员直读（免解压） ----------------

# 打开的压缩包句柄缓存：从同一压缩包加载大量成员时，不必每个成员
# 都重新解析一遍中央目录（超大 zip 单次解析就要数秒）。
# 键含 mtime/size，压缩包变动自动换新句柄；LRU 逐出时关闭旧句柄。
_READ_HANDLES = OrderedDict()
_READ_HANDLES_MAX = 4


def _archive_handle(path):
    st = os.stat(path)      # 打不开时抛错，与原行为一致
    key = (os.path.abspath(path), st.st_mtime, st.st_size)
    h = _READ_HANDLES.get(key)
    if h is None:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".zip":
            h = zipfile.ZipFile(path)
        elif ext == ".rar":
            import rarfile
            h = rarfile.RarFile(path)
        else:
            raise ValueError(f"该格式不支持直接读取（需解压）: {path}")
        _READ_HANDLES[key] = h
        _READ_HANDLES.move_to_end(key)
        while len(_READ_HANDLES) > _READ_HANDLES_MAX:
            _k, old = _READ_HANDLES.popitem(last=False)
            try:
                old.close()
            except Exception:  # noqa: BLE001 - 关闭失败无碍
                pass
    return h


def read_member_bytes(container, member):
    """直接读取 zip / rar 包内成员的字节，不落盘。"""
    ext = os.path.splitext(container)[1].lower()
    if ext == ".zip":
        return _archive_handle(container).read(member)
    if ext == ".rar":
        import rarfile
        try:
            return _archive_handle(container).read(member)
        except rarfile.RarCannotExec:
            raise RuntimeError(
                "读取 RAR 需要系统安装 UnRAR 或 7-Zip，"
                "未检测到可用工具，无法读取: " + container) from None
    raise ValueError(f"该格式不支持直接读取（需解压）: {container}")


def read_member_text(container, member):
    """读成员并按文本解码：优先 UTF-8，失败退 latin-1（Touchstone 为文本）。"""
    data = read_member_bytes(container, member)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def hit_to_path(hit, extractor=None):
    """命中 -> 可加载路径。

    文件夹命中返回真实路径；zip / rar 返回“压缩包::成员”虚拟路径
    （免解压直读）；7z 仍需解压到临时目录，必须传入 Extractor。"""
    if not hit.is_archive:
        return hit.fs_path()
    ext = os.path.splitext(hit.container)[1].lower()
    if ext in (".zip", ".rar"):
        return make_virtual_path(os.path.abspath(hit.container), hit.member)
    if extractor is None:
        raise ValueError("7z 压缩包需要解压器才能读取")
    return extractor.path_for(hit)


def _scan_location(loc, matcher, pattern, groups, abort_cb=None):
    """扫描单个检索位置，命中的 Hit 追加进 groups（逐位置容错）。"""
    is_dir = os.path.isdir(loc)
    try:
        it = _iter_folder_raw(loc) if is_dir else _iter_archive_raw(loc)
        n = 0
        for locator, base, mt in it:
            n += 1
            # 大压缩包成员极多时也周期性响应取消（每 8192 个检查一次）
            if abort_cb and (n & 0x1FFF) == 0 and abort_cb():
                raise SearchAborted
            hit = None      # 惰性构造：只有命中的成员才创建 Hit 对象
            if matcher:
                matched = matcher.find(base)
                if matched:
                    hit = Hit(base, loc, locator, mt, not is_dir)
                    for s in matched:
                        groups[s].append(hit)
            if pattern is not None and pattern.search(base):
                if hit is None:
                    hit = Hit(base, loc, locator, mt, not is_dir)
                groups[REGEX_GROUP].append(hit)
    except SearchAborted:
        raise
    except Exception as e:  # noqa: BLE001 - 单个位置失败不拖垮整体
        print(f"检索位置失败 {loc}: {e}")


def search_hits(locations, strings, pattern=None, progress_cb=None,
                abort_cb=None):
    """在 locations 中深度检索 SNP 文件（文件夹/压缩包下所有 SNP 都纳入范围）。

    strings: 去重后的拼接串列表；pattern: 编译好的正则（可为 None）。
    progress_cb: 可选回调 progress_cb(已完成位置数, 总位置数)，用于进度条。
    abort_cb: 可选回调，返回 True 时抛出 SearchAborted 终止扫描。
    返回 dict: 拼接串（或 REGEX_GROUP） -> [Hit, ...]
    """
    groups = {s: [] for s in strings}
    if pattern is not None:
        groups[REGEX_GROUP] = []
    matcher = _ACMatcher(strings) if strings else None
    total = len(locations)
    for done, loc in enumerate(locations):
        if abort_cb and abort_cb():
            raise SearchAborted
        _scan_location(loc, matcher, pattern, groups, abort_cb)
        if progress_cb:
            progress_cb(done + 1, total)
    return groups


def _search_one(arg):
    """多进程 worker：检索单个位置，返回该位置的部分结果 dict。

    arg = (loc, strings, pattern)。AC 自动机随任务在 worker 内重建：
    查找串极多时每个 worker 各建一次，但多位置并行扫描总体仍快。"""
    loc, strings, pattern = arg
    groups = {s: [] for s in strings}
    if pattern is not None:
        groups[REGEX_GROUP] = []
    matcher = _ACMatcher(strings) if strings else None
    _scan_location(loc, matcher, pattern, groups)
    return groups


def search_hits_parallel(locations, strings, pattern=None, progress_cb=None,
                         abort_cb=None):
    """多进程版 search_hits：每个检索位置一个并行任务，结果按位置顺序合并。

    位置数 < 3 时直接走单进程 search_hits（进程池启动开销不划算）。
    取消以位置粒度生效：abort_cb 为 True 时抛 SearchAborted。"""
    if len(locations) < 3:
        return search_hits(locations, strings, pattern,
                           progress_cb, abort_cb)
    from .excel_io import TaskAborted, parallel_map

    groups = {s: [] for s in strings}
    if pattern is not None:
        groups[REGEX_GROUP] = []
    args = [(loc, strings, pattern) for loc in locations]
    total = len(locations)

    def tick(d, t):
        if abort_cb and abort_cb():
            raise TaskAborted           # 穿透 parallel_map 的池重建逻辑
        if progress_cb:
            progress_cb(d, total)

    try:
        parts = parallel_map(_search_one, args, progress_cb=tick)
    except TaskAborted:
        raise SearchAborted from None
    for part in parts:
        for key, hits in part.items():
            groups[key].extend(hits)
    return groups


class SearchAborted(Exception):
    """检索被用户取消。"""


class _ACMatcher:
    """多模式子串匹配（Aho-Corasick 自动机）。

    对每个文件名只扫描一遍即可找出所有命中串，复杂度
    O(文件名长度 + 命中数)，与查找串数量基本无关；
    查找串成百上千（Bin Map 选片）、文件几十万（大压缩包）时，
    比“大正则交替 / 逐串子串判断”快几个数量级。
    语义与逐串子串判断完全一致（含互相包含的串，如 "X1" 与 "X1_Y2"）。"""

    def __init__(self, strings):
        self._low2orig = {}
        goto = [{}]
        out = [[]]
        for s in strings:
            low = s.casefold()
            self._low2orig.setdefault(low, []).append(s)
            node = 0
            for ch in low:
                nxt = goto[node].get(ch)
                if nxt is None:
                    nxt = len(goto)
                    goto[node][ch] = nxt
                    goto.append({})
                    out.append([])
                node = nxt
            out[node].append(low)
        # BFS 建 fail 链接，并把 fail 链上的后缀命中合并进各节点输出
        fail = [0] * len(goto)
        from collections import deque
        q = deque(goto[0].values())
        while q:
            r = q.popleft()
            for ch, nxt in goto[r].items():
                q.append(nxt)
                f = fail[r]
                while f and ch not in goto[f]:
                    f = fail[f]
                fail[nxt] = goto[f].get(ch, 0)
                if out[fail[nxt]]:
                    out[nxt] = out[nxt] + out[fail[nxt]]
        self._goto, self._fail, self._out = goto, fail, out

    def find(self, text):
        """text 中命中的所有原始串（set）。"""
        node = 0
        matched = set()
        goto, fail, out = self._goto, self._fail, self._out
        low2orig = self._low2orig
        for ch in text.casefold():
            nxt = goto[node].get(ch)            # 快路径：单次 dict 查找
            if nxt is None:                     # 沿 fail 链回退
                while node and ch not in goto[node]:
                    node = fail[node]
                nxt = goto[node].get(ch, 0)
            node = nxt
            if out[node]:
                for low in out[node]:
                    matched.update(low2orig[low])
        return matched


class ScanWorker(QThread):
    """后台线程执行 search_hits，大压缩包扫描时界面不卡死。"""

    sig_progress = pyqtSignal(int, int)
    sig_done = pyqtSignal(object)      # groups dict；取消/失败时为 None

    def __init__(self, locations, strings, pattern=None, parent=None):
        super().__init__(parent)
        self._locations = locations
        self._strings = strings
        self._pattern = pattern
        self._abort = False
        self.error = ""

    def abort(self):
        self._abort = True

    def run(self):
        try:
            groups = search_hits_parallel(
                self._locations, self._strings, self._pattern,
                progress_cb=self.sig_progress.emit,
                abort_cb=lambda: self._abort)
        except SearchAborted:
            groups = None
        except Exception as e:      # noqa: BLE001 - 汇报给界面统一处理
            groups = None
            self.error = str(e)
        self.sig_done.emit(groups)


def apply_policy(groups, policy):
    """按重复匹配策略收敛每个组，返回 [(组名, Hit), ...]（保持组的顺序）。"""
    out = []
    for key, hits in groups.items():
        if not hits:
            continue
        if policy == "all" or len(hits) == 1:
            out.extend((key, h) for h in hits)
        elif policy == "mtime_new":
            out.append((key, max(hits, key=lambda h: h.mtime)))
        elif policy == "mtime_old":
            out.append((key, min(hits, key=lambda h: h.mtime)))
        elif policy == "name_new":
            out.append((key, max(hits, key=lambda h: name_time_key(h.name))))
        elif policy == "name_old":
            out.append((key, min(hits, key=lambda h: name_time_key(h.name))))
    return out


# ---------------- 解压 ----------------

class Extractor:
    """把压缩包命中成员解压到临时目录（仅 7z 等无法直读的格式使用），
    返回可加载的文件路径。

    zip / rar 的打开句柄按压缩包缓存：从同一压缩包大量取成员时，
    不必每个成员都重新解析一遍中央目录（成员多时提速明显）。"""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="snp_finder_")
        self._cache = {}
        self._handles = {}          # 压缩包路径 -> 打开的 ZipFile/RarFile
        self._n = 0

    def _zip_handle(self, path):
        h = self._handles.get(path)
        if h is None:
            h = zipfile.ZipFile(path)
            self._handles[path] = h
        return h

    def _rar_handle(self, path):
        import rarfile
        h = self._handles.get(path)
        if h is None:
            h = rarfile.RarFile(path)
            self._handles[path] = h
        return h

    def path_for(self, hit):
        if not hit.is_archive:
            return hit.fs_path()
        key = (hit.container, hit.member)
        if key in self._cache:
            return self._cache[key]
        self._n += 1
        safe = re.sub(r'[\\/:*?"<>|]', "_", hit.name) or f"file{self._n}"
        dest = os.path.join(self.dir, f"{self._n}_{safe}")
        ext = os.path.splitext(hit.container)[1].lower()
        if ext == ".zip":
            with self._zip_handle(hit.container).open(hit.member) as src, \
                    open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
        elif ext == ".7z":
            import py7zr
            with py7zr.SevenZipFile(hit.container, "r") as z:
                z.extract(path=self.dir, targets=[hit.member])
            src = os.path.join(self.dir, hit.member.replace("/", os.sep))
            shutil.move(src, dest)
        elif ext == ".rar":
            import rarfile
            try:
                data = self._rar_handle(hit.container).read(hit.member)
            except rarfile.RarCannotExec:
                raise RuntimeError(
                    "读取 RAR 需要系统安装 UnRAR 或 7-Zip，"
                    "未检测到可用工具，无法解压: " + hit.container)
            with open(dest, "wb") as dst:
                dst.write(data)
        self._cache[key] = dest
        return dest

    def extract_7z_batch(self, hits):
        """批量取出一批 7z 命中：每个压缩包只开一个会话、一次 extract
        多目标（path_for 逐个处理时每个成员都要重开一次包，成员多很慢）。
        只接受 7z 命中；返回 {(container, member): 解压后路径}。"""
        out = {}
        by_container = {}
        for h in hits:
            by_container.setdefault(h.container, []).append(h)
        for container, hs in by_container.items():
            todo = [h for h in hs
                    if (h.container, h.member) not in self._cache]
            if todo:
                import py7zr
                with py7zr.SevenZipFile(container, "r") as z:
                    z.extract(path=self.dir,
                              targets=[h.member for h in todo])
                for h in todo:
                    self._n += 1
                    safe = (re.sub(r'[\\/:*?"<>|]', "_", h.name)
                            or f"file{self._n}")
                    dest = os.path.join(self.dir, f"{self._n}_{safe}")
                    src = os.path.join(self.dir,
                                       h.member.replace("/", os.sep))
                    shutil.move(src, dest)
                    self._cache[(h.container, h.member)] = dest
            for h in hs:
                out[(h.container, h.member)] = self._cache[
                    (h.container, h.member)]
        return out


# ---------------- Excel 导入 ----------------

def excel_sheet_names(path):
    import fastexcel
    return fastexcel.read_excel(path).sheet_names


def excel_read_columns(paths, sheet, columns, progress_cb=None):
    """从多个 Excel 读取指定 sheet 的指定列，同列纵向拼接。

    缺少该 sheet 或该列的文件自动跳过。返回 {列名: [字符串, ...]}。
    progress_cb: 可选回调 progress_cb(已处理文件数, 总文件数)。
    多文件用多进程并行解析（见 excel_io），结果按文件顺序拼接。
    """
    from .excel_io import excel_columns_one, parallel_map

    out = {c: [] for c in columns}
    args = [(p, sheet, columns) for p in paths]
    for part in parallel_map(excel_columns_one, args,
                             progress_cb=progress_cb):
        for c in columns:
            out[c].extend(part[c])
    return out


# ---------------- 界面 ----------------

class PasteTable(QTableWidget):
    """支持从 Excel 直接 Ctrl+V 粘贴的表格；新行自动填充连接符。"""

    sig_pasted = pyqtSignal()       # 粘贴完成（用于刷新统计）

    def __init__(self, rows, cols, parent=None):
        super().__init__(rows, cols, parent)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Paste):
            self.paste_clipboard()
            return
        super().keyPressEvent(event)

    def fill_connector(self, row):
        if self.item(row, 0) is None:
            it = QTableWidgetItem(CONNECTOR_DEFAULT)
            it.setTextAlignment(Qt.AlignCenter)
            self.setItem(row, 0, it)

    def append_row(self):
        self.insertRow(self.rowCount())
        self.fill_connector(self.rowCount() - 1)

    def ensure_rows(self, n):
        """一次 setRowCount 扩行（逐行 insertRow 在大数据量时很慢）。"""
        old = self.rowCount()
        if old >= n:
            return
        self.setRowCount(n)
        for r in range(old, n):
            self.fill_connector(r)

    def ensure_cols(self, n, header_cb):
        while self.columnCount() < n:
            c = self.columnCount()
            self.insertColumn(c)
            header_cb(c)

    def paste_clipboard(self):
        text = QApplication.clipboard().text()
        if not text or not text.strip():
            return
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        cells = [ln.split("\t") for ln in lines]
        r0 = max(self.currentRow(), 0)
        # 连接符列自动填充、不参与粘贴：光标在连接符列时内容自动右移一列
        c0 = max(self.currentColumn(), 1)
        ncols = max(len(r) for r in cells)
        # 批量写入：屏蔽信号（否则每个单元格都触发整表统计）并暂停刷新
        self.blockSignals(True)
        self.setUpdatesEnabled(False)
        self.ensure_rows(r0 + len(cells))
        self.ensure_cols(c0 + ncols, self._default_header)
        for i, row in enumerate(cells):
            for j, val in enumerate(row):
                self.setItem(r0 + i, c0 + j, QTableWidgetItem(val.strip()))
        self.setUpdatesEnabled(True)
        self.blockSignals(False)
        self.sig_pasted.emit()

    def _default_header(self, col):
        self.setHorizontalHeaderItem(col, QTableWidgetItem(f"列{col}"))


class ExcelImportDialog(QDialog):
    """选择多个 Excel 文件 -> 选择 sheet -> 勾选要导入的列。"""

    def __init__(self, parent, files):
        super().__init__(parent)
        self.setWindowTitle("从 Excel 导入")
        self.resize(480, 420)
        self.files = files
        lay = QVBoxLayout(self)

        lay.addWidget(QLabel("已选文件（缺少所选 sheet / 列的文件自动跳过）："))
        lst = QListWidget()
        for f in files:
            QListWidgetItem(f, lst)
        lst.setMaximumHeight(90)
        lay.addWidget(lst)

        row = QHBoxLayout()
        row.addWidget(QLabel("工作表:"))
        self.cmb_sheet = QComboBox()
        row.addWidget(self.cmb_sheet, 1)
        lay.addLayout(row)

        lay.addWidget(QLabel("勾选要导入的列（同名列跨文件纵向拼接）："))
        row = QHBoxLayout()
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("搜索列名，过滤后可配合下面按钮批量勾选")
        self.ed_filter.textChanged.connect(self._filter_columns)
        row.addWidget(self.ed_filter, 1)
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_all.setToolTip("勾选当前过滤出的所有列")
        b_none.setToolTip("取消勾选当前过滤出的所有列")
        b_all.clicked.connect(lambda: self._check_visible(True))
        b_none.clicked.connect(lambda: self._check_visible(False))
        row.addWidget(b_all)
        row.addWidget(b_none)
        lay.addLayout(row)
        self.col_list = QListWidget()
        lay.addWidget(self.col_list, 1)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

        self._sheets = {}     # sheet 名 -> 出现在几个文件中
        self._load_sheets()
        self.cmb_sheet.currentTextChanged.connect(self._load_columns)
        if self.cmb_sheet.count():
            self._load_columns(self.cmb_sheet.currentText())

    def _load_sheets(self):
        order = []
        for f in self.files:
            try:
                names = excel_sheet_names(f)
            except Exception as e:  # noqa: BLE001
                msgbox.warning(self, "Excel 读取失败", f"{f}\n{e}")
                continue
            for n in names:
                if n not in self._sheets:
                    self._sheets[n] = 0
                    order.append(n)
                self._sheets[n] += 1
        for n in order:
            self.cmb_sheet.addItem(f"{n}（{self._sheets[n]}/{len(self.files)} 个文件）", n)

    def _load_columns(self, _display):
        self.col_list.clear()
        sheet = self.cmb_sheet.currentData()
        if not sheet:
            return
        from .excel_io import read_sheet
        cols = []
        for f in self.files:
            try:
                df = read_sheet(f, sheet)       # 无此 sheet 返回 None
                if df is not None:
                    for c in df.columns:
                        if c not in cols:
                            cols.append(c)
                    break      # 列名以第一个含该 sheet 的文件为准
            except Exception:  # noqa: BLE001
                continue
        for c in cols:
            it = QListWidgetItem(str(c), self.col_list)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)

    def _filter_columns(self, text):
        text = text.strip().casefold()
        for i in range(self.col_list.count()):
            it = self.col_list.item(i)
            it.setHidden(bool(text) and text not in it.text().casefold())

    def _check_visible(self, on):
        """勾选/取消当前过滤出的列（搜索后批量选中）。"""
        state = Qt.Checked if on else Qt.Unchecked
        for i in range(self.col_list.count()):
            it = self.col_list.item(i)
            if not it.isHidden():
                it.setCheckState(state)

    def result_columns(self):
        sheet = self.cmb_sheet.currentData()
        cols = [self.col_list.item(i).text()
                for i in range(self.col_list.count())
                if self.col_list.item(i).checkState() == Qt.Checked]
        return sheet, cols


class FileFinderDialog(QDialog):
    """文件查找主窗口：条件表格 + 检索位置 + 策略 + 结果导入。"""

    sig_import = pyqtSignal(list)   # [文件路径]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SNP 文件查找")
        # 允许最大化/最小化，方便查看大量结果
        self.setWindowFlags(self.windowFlags() |
                            Qt.WindowMinMaxButtonsHint |
                            Qt.WindowCloseButtonHint)
        self.resize(960, 760)
        self.extractor = Extractor()
        self._hits = []             # 当前结果行对应的 Hit
        self._worker = None         # 后台扫描线程（ScanWorker）
        self.setAcceptDrops(True)   # 拖入文件夹/压缩包 -> 检索位置；Excel -> 导入

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(10, 10, 10, 10)

        # 三个模块放在竖直 QSplitter 中，可拖动调整各自显示高度（有最小高度），
        # 整体超出窗口时由外层滚动区滚动显示
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        self._split = split
        self._popouts = {}          # section widget -> (弹窗, 原位置)

        # ---- 模块 1：检索位置 ----
        sec_loc = QWidget()
        lay_loc = QVBoxLayout(sec_loc)
        lay_loc.setContentsMargins(0, 0, 0, 0)
        lay_loc.addWidget(QLabel("检索位置（文件夹或 zip / 7z / rar 压缩包，深度检索；"
                                 "可直接拖入；拖入 Excel 文件则直接导入条件）："))
        row = QHBoxLayout()
        self.btn_add_dir = QPushButton("添加文件夹…")
        self.btn_add_arc = QPushButton("添加压缩包…")
        self.btn_add_dir.clicked.connect(self._add_dir)
        self.btn_add_arc.clicked.connect(self._add_archive)
        row.addWidget(self.btn_add_dir)
        row.addWidget(self.btn_add_arc)
        row.addStretch(1)
        row.addWidget(self._popout_btn(sec_loc, "检索位置"))
        lay_loc.addLayout(row)
        self.loc_list = DropListWidget(is_location, self.add_locations)
        # Ctrl/Shift 多选 + 框选，配合右键/Del 批量移除选中项
        self.loc_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # 移除选中：右键菜单 / Del 键
        self._sc_del_loc = attach_delete_menu(self.loc_list, self._del_loc)
        lay_loc.addWidget(self.loc_list)
        sec_loc.setMinimumHeight(130)
        split.addWidget(sec_loc)

        # ---- 模块 2：条件表格 ----
        sec_tbl = QWidget()
        lay_tbl = QVBoxLayout(sec_tbl)
        lay_tbl.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("条件表格（每行各列用连接符拼成查找串，支持 Excel 粘贴"
                             "（从连接符列之后开始）；拖动表头可调整列顺序，"
                             "拼接按列位置进行）："))
        row.addStretch(1)
        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("hint")
        row.addWidget(self.lbl_count)
        lay_tbl.addLayout(row)

        row = QHBoxLayout()
        for text, fn in (("添加行", self._add_row),
                         ("删除选中行", self._del_rows),
                         ("新增列…", self._add_col),
                         ("删除当前列", self._del_col),
                         ("从 Excel 导入…", self._import_excel),
                         ("清空表格", self._clear_table)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self._popout_btn(sec_tbl, "条件表格"))
        lay_tbl.addLayout(row)

        self.table = PasteTable(1, 1)
        self.table.setHorizontalHeaderLabels(["连接符"])
        it = self.table.horizontalHeaderItem(0)
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        self.table.fill_connector(0)
        th = self.table.horizontalHeader()
        th.setSectionResizeMode(QHeaderView.Interactive)
        th.setStretchLastSection(True)
        th.setSectionsMovable(True)             # 拖动调整列位置
        th.sectionMoved.connect(self._snap_connector)
        self.table.verticalHeader().setDefaultSectionSize(30)
        # 点击/编辑行时加高该行，避免输入框显示不全
        self.table.itemClicked.connect(
            lambda it: self._bump_row(it.row()))
        self.table.itemChanged.connect(lambda _it: self._update_count())
        self.table.sig_pasted.connect(self._update_count)
        lay_tbl.addWidget(self.table)
        sec_tbl.setMinimumHeight(180)
        split.addWidget(sec_tbl)

        # ---- 模块 3：查找结果 ----
        sec_res = QWidget()
        lay_res = QVBoxLayout(sec_res)
        lay_res.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.lbl_result = QLabel("查找结果：")
        row.addWidget(self.lbl_result)
        row.addStretch(1)
        b_all = QPushButton("全选")
        b_none = QPushButton("全不选")
        b_all.clicked.connect(lambda: self._check_results(True))
        b_none.clicked.connect(lambda: self._check_results(False))
        row.addWidget(b_all)
        row.addWidget(b_none)
        row.addWidget(self._popout_btn(sec_res, "查找结果"))
        lay_res.addLayout(row)

        self.res_table = QTableWidget(0, 5)
        self.res_table.setHorizontalHeaderLabels(
            ["选中", "文件名", "匹配串", "所在位置", "修改时间"])
        hh = self.res_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)   # 位置列自适应
        self.res_table.setColumnWidth(0, 46)
        self.res_table.setColumnWidth(1, 220)
        self.res_table.setColumnWidth(2, 110)
        self.res_table.setColumnWidth(4, 150)
        self.res_table.verticalHeader().setVisible(False)
        lay_res.addWidget(self.res_table)
        sec_res.setMinimumHeight(160)
        split.addWidget(sec_res)

        split.setSizes([160, 300, 240])
        lay.addWidget(split, 1)

        # ---- 正则 + 策略 ----
        row = QHBoxLayout()
        row.addWidget(QLabel("或直接用正则匹配文件名:"))
        self.ed_regex = QLineEdit()
        self.ed_regex.setPlaceholderText(r"例如 DUT_\d+_2024\d{4}（留空则不使用）")
        row.addWidget(self.ed_regex, 1)
        row.addWidget(QLabel("重复匹配处理:"))
        self.cmb_policy = QComboBox()
        for key, label in POLICIES:
            self.cmb_policy.addItem(label, key)
        row.addWidget(self.cmb_policy)
        lay.addLayout(row)

        self.btn_search = QPushButton("开始查找")
        self.btn_search.clicked.connect(self._search)
        lay.addWidget(self.btn_search)
        # 查找进度条（WinUI3 配色，样式见 style.py 的 QProgressBar）
        self.progress = QProgressBar()
        self.progress.setFormat("%p%")
        self.progress.hide()
        lay.addWidget(self.progress)

        row = QHBoxLayout()
        self.btn_import = QPushButton("导入选中到 SNP 文件列表")
        self.btn_import.clicked.connect(self._import)
        self.btn_import.setEnabled(False)
        row.addStretch(1)
        row.addWidget(self.btn_import)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        row.addWidget(b_close)
        lay.addLayout(row)

        # 整体可滚动：窗口缩小时内容不挤压，超出部分滚动显示
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self._update_count()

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

    def _snap_connector(self, *_args):
        """连接符列锁定在第一列：被拖动后立即移回。"""
        hh = self.table.horizontalHeader()
        v = hh.visualIndex(0)
        if v != 0:
            hh.moveSection(v, 0)
        self._update_count()

    def _bump_row(self, row):
        for r in range(self.table.rowCount()):
            self.table.setRowHeight(r, 30)
        if 0 <= row < self.table.rowCount():
            self.table.setRowHeight(row, 46)

    # ---------- 检索位置 ----------
    def _add_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择要检索的文件夹")
        if d:
            self.add_locations([d])

    def _add_archive(self):
        # DontUseNativeDialog：Windows 原生对话框选中大压缩包时，系统 shell
        # 扩展（zip 文件夹集成、WinRAR/7-Zip 扩展等）会同步扫描压缩包生成
        # 详情/图标，把应用挂死；Qt 自带对话框不经 shell 扩展，避免卡死。
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择压缩包", "", "压缩包 (*.zip *.7z *.rar)",
            options=QFileDialog.DontUseNativeDialog)
        self.add_locations(paths)

    def add_locations(self, paths):
        """添加检索位置（去重）；拖入和按钮都走这里。

        统一 normpath：拖入的路径是 '/' 分隔，文件对话框是 '\\' 分隔，
        不归一化字符串去重会失效。"""
        existing = {os.path.normpath(p) for p in self.locations()}
        for p in paths:
            p = os.path.normpath(p)
            if is_location(p) and p not in existing:
                QListWidgetItem(p, self.loc_list)
                existing.add(p)

    def _del_loc(self):
        for it in self.loc_list.selectedItems():
            self.loc_list.takeItem(self.loc_list.row(it))

    def locations(self):
        return [self.loc_list.item(i).text()
                for i in range(self.loc_list.count())]

    # ---------- 拖放 ----------
    def dragEnterEvent(self, event):
        paths = dropped_local_paths(event.mimeData())
        if any(is_location(p) or is_excel_name(p) for p in paths):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        locs, xls = [], []
        for p in dropped_local_paths(event.mimeData()):
            if is_location(p):
                locs.append(p)
            elif is_excel_name(p):
                xls.append(p)
        if not (locs or xls):
            event.ignore()
            return
        event.acceptProposedAction()
        if locs:
            self.add_locations(locs)
        if xls:
            self._import_excel(xls)

    # ---------- 条件表格 ----------
    def _add_row(self):
        self.table.append_row()

    def _del_rows(self):
        for r in sorted({i.row() for i in self.table.selectedIndexes()},
                        reverse=True):
            self.table.removeRow(r)

    def _add_col(self):
        name, ok = QInputDialog.getText(self, "新增列", "列名:", QLineEdit.Normal, "")
        if not ok or not name.strip():
            return
        c = self.table.columnCount()
        self.table.insertColumn(c)
        it = QTableWidgetItem(name.strip())
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        self.table.setHorizontalHeaderItem(c, it)

    def _del_col(self):
        c = self.table.currentColumn()
        if c <= 0:
            msgbox.information(self, "提示", "第一列（连接符）不能删除。")
            return
        self.table.removeColumn(c)

    def _clear_table(self):
        self.table.setRowCount(0)
        self.table.append_row()

    def _import_excel(self, paths=None):
        """从 Excel 导入条件列；paths 为 None 时弹文件对话框（按钮入口），
        传入路径列表时直接使用（拖放入口）。"""
        if paths is None:
            paths, _ = QFileDialog.getOpenFileNames(
                self, "选择 Excel 文件（可多选）", "",
                "Excel 文件 (*.xlsx *.xlsm *.xlsb *.xls)")
        if not paths:
            return
        dlg = ExcelImportDialog(self, paths)
        if dlg.exec_() != ExcelImportDialog.Accepted:
            return
        sheet, cols = dlg.result_columns()
        if not sheet or not cols:
            return
        # 大文件/多文件导入耗时：读文件 + 填表格两段进度
        self.progress.setRange(0, len(paths) + len(cols))
        self.progress.setValue(0)
        self.progress.show()

        def _read_progress(done, _total):
            self.progress.setValue(done)
            QApplication.processEvents()

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            data = excel_read_columns(paths, sheet, cols, _read_progress)
            self._fill_columns(data, self.progress, len(paths))
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()

    def _fill_columns(self, data, progress=None, progress_base=0):
        """把导入的列追加到表格右侧；新列不可为连接符列。

        大数据量时屏蔽表格信号、暂停刷新，并按列推进进度条。"""
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        maxlen = max((len(v) for v in data.values()), default=0)
        self.table.ensure_rows(max(1, maxlen))
        for i, (name, values) in enumerate(data.items()):
            c = self.table.columnCount()
            self.table.insertColumn(c)
            it = QTableWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemIsEditable)
            self.table.setHorizontalHeaderItem(c, it)
            for r, v in enumerate(values):
                self.table.setItem(r, c, QTableWidgetItem(v))
            if progress is not None:
                progress.setValue(progress_base + i + 1)
                QApplication.processEvents()
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(False)
        self._update_count()

    def row_strings(self):
        """按行拼接字符串：连接符.join(非空单元格)，列顺序按表头视觉位置。"""
        hh = self.table.horizontalHeader()
        # 视觉位置 -> 逻辑列；跳过逻辑第 0 列（连接符）
        cols = [hh.logicalIndex(v) for v in range(hh.count())]
        cols = [c for c in cols if c != 0]
        out = []
        for r in range(self.table.rowCount()):
            conn_it = self.table.item(r, 0)
            conn = (conn_it.text().strip() if conn_it else "") or CONNECTOR_DEFAULT
            vals = []
            for c in cols:
                it = self.table.item(r, c)
                if it and it.text().strip():
                    vals.append(it.text().strip())
            if vals:
                out.append(conn.join(vals))
        return out

    def _update_count(self):
        raw = self.row_strings()
        uniq = dedupe(raw)
        self.lbl_count.setText(f"共 {len(raw)} 条，去重后 {len(uniq)} 条")

    # ---------- 查找 ----------
    def _search(self):
        if self._worker is not None and self._worker.isRunning():
            return                                  # 上一次查找还在进行
        locs = self.locations()
        if not locs:
            msgbox.information(self, "提示", "请先添加检索位置。")
            return
        strings = dedupe(self.row_strings())
        pattern = None
        text = self.ed_regex.text().strip()
        if text:
            try:
                pattern = re.compile(text, re.I)
            except re.error as e:
                msgbox.warning(self, "正则表达式错误", str(e))
                return
        if not strings and pattern is None:
            msgbox.information(self, "提示", "请填写条件表格或正则表达式。")
            return
        self.btn_search.setEnabled(False)
        self.progress.setRange(0, len(locs))
        self.progress.setValue(0)
        self.progress.show()
        # 后台线程扫描：大压缩包/大量文件时界面不卡死
        self._worker = ScanWorker(locs, strings, pattern, self)
        self._worker.sig_progress.connect(
            lambda done, _total: self.progress.setValue(done))
        self._worker.sig_done.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, groups):
        self.progress.hide()
        self.btn_search.setEnabled(True)
        if groups is None:
            if self._worker and self._worker.error:
                msgbox.warning(self, "查找失败", self._worker.error)
            return
        policy = self.cmb_policy.currentData()
        pairs = apply_policy(groups, policy)
        self._show_results(pairs, groups)

    # 结果行数上限：防止“全部导入”策略下几十万行拖垮界面甚至耗尽内存
    RESULT_ROW_CAP = 20000

    def _show_results(self, pairs, groups):
        shown = pairs[: self.RESULT_ROW_CAP]
        self._hits = [h for _k, h in shown]
        tbl = self.res_table
        tbl.setUpdatesEnabled(False)
        tbl.setRowCount(len(shown))
        for r, (key, hit) in enumerate(shown):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            chk.setCheckState(Qt.Checked)
            tbl.setItem(r, 0, chk)
            tbl.setItem(r, 1, QTableWidgetItem(hit.name))
            tbl.setItem(r, 2, QTableWidgetItem(key))
            loc = QTableWidgetItem(hit.location_text())
            loc.setFlags(loc.flags() & ~Qt.ItemIsEditable)
            loc.setToolTip(hit.location_text())   # 长路径悬浮可见
            tbl.setItem(r, 3, loc)
            mt = (datetime.fromtimestamp(hit.mtime).strftime("%Y-%m-%d %H:%M:%S")
                  if hit.mtime else "-")
            tbl.setItem(r, 4, QTableWidgetItem(mt))
        tbl.setUpdatesEnabled(True)
        total = sum(len(v) for v in groups.values())
        msg = f"查找结果：命中 {total} 个，按策略保留 {len(pairs)} 个"
        if len(pairs) > len(shown):
            msg += (f"（结果过多，仅显示前 {len(shown)} 个；"
                    "可用“重复匹配处理”策略收敛）")
        self.lbl_result.setText(msg)
        self.btn_import.setEnabled(bool(shown))

    def _check_results(self, on):
        state = Qt.Checked if on else Qt.Unchecked
        for r in range(self.res_table.rowCount()):
            self.res_table.item(r, 0).setCheckState(state)

    # ---------- 导入 ----------
    def selected_hits(self):
        return [self._hits[r] for r in range(self.res_table.rowCount())
                if self.res_table.item(r, 0).checkState() == Qt.Checked]

    def _import(self):
        hits = self.selected_hits()
        if not hits:
            return
        paths, failed = [], []
        self.progress.setRange(0, len(hits))
        self.progress.setValue(0)
        self.progress.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            # 7z 命中先按包批量解压（每个包一次会话一次 extract）；
            # zip/rar 返回虚拟路径（加载时免解压直读）
            hits_7z = {id(h) for h in hits
                       if h.is_archive
                       and h.container.lower().endswith(".7z")}
            got = {}
            if hits_7z:
                try:
                    got = self.extractor.extract_7z_batch(
                        [h for h in hits if id(h) in hits_7z])
                except Exception as e:  # noqa: BLE001
                    failed.append(f"7z 批量解压失败: {e}")
            for i, h in enumerate(hits):
                p = got.get((h.container, h.member))
                if p is not None:
                    paths.append(p)
                elif id(h) not in hits_7z:
                    try:
                        paths.append(hit_to_path(h, self.extractor))
                    except Exception as e:  # noqa: BLE001
                        failed.append(f"{h.name}: {e}")
                self.progress.setValue(i + 1)
                QApplication.processEvents()
        finally:
            QApplication.restoreOverrideCursor()
            self.progress.hide()
        if failed:
            msgbox.warning(self, "部分文件读取失败", "\n".join(failed))
        if paths:
            self.sig_import.emit(paths)
            parent = self.parentWidget()
            if parent and hasattr(parent, "statusBar"):
                parent.statusBar().showMessage(
                    f"文件查找：已导入 {len(paths)} 个 SNP 文件")

    def _stop_worker(self):
        """取消后台扫描并等其退出，避免线程残留访问已销毁的控件。"""
        if self._worker is not None and self._worker.isRunning():
            self._worker.abort()
            self._worker.wait(10000)

    def done(self, r):
        # “关闭”按钮走 accept()（不经 closeEvent），同样要先停后台扫描
        self._stop_worker()
        super().done(r)

    def closeEvent(self, event):
        self._stop_worker()
        super().closeEvent(event)
