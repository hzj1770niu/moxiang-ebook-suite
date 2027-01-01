# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 - 任务队列引擎。

职责：任务模型、按完整路径去重、目标文件冲突判定、加密 PDF 入队检测、
队列状态持久化、单任务并发的串行执行器、暂停/继续/停止/取消、失败项重试。

本模块不依赖任何图形界面代码，可独立做功能验证。所有状态与输出文件
均写入 D 盘既有工作区，不写入其它位置。
"""
from __future__ import annotations

import moxiang_diag as _diag
import os
import re
import json
import shutil
import time
import threading
import traceback
from pathlib import Path
from dataclasses import dataclass, field, asdict
from typing import Callable, Optional

import moxiang_core as core
import moxiang_merge as merge

# ---------------------------------------------------------------------------
# 路径：所有输出与状态文件一律写入 D 盘既有工作区
# ---------------------------------------------------------------------------
WORKSPACE = Path(r"D:\墨香电子书转换工坊工作区")
_PD = os.environ.get("MOXIANG_PORTABLE_DATA")
if _PD:
    # 绿色便携版：队列、设置、输出默认值全部锁在「便携数据」里，
    # 即使本机恰好存在开发工作区 D:\... 也不借用，做到换机即走。
    WORKSPACE = Path(_PD) / "转换工坊"
elif not WORKSPACE.is_dir():
    WORKSPACE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "墨香电子书转换工坊"
DATA_DIR = WORKSPACE / "output" / "应用数据"
QUEUE_FILE = DATA_DIR / "queue_state.json"
SETTINGS_FILE = DATA_DIR / "settings.json"


def _stable_settings_dirs():
    """设置镜像目录：装在安装目录之外，覆盖安装 / 卸载重装都不会被清掉。

    主设置文件在 D 盘工作区，本来就不在安装目录里；但工作区不存在时程序会
    退回 %LOCALAPPDATA%\\墨香电子书转换工坊，那正是安装目录本身，卸载即丢。
    所以另外往用户漫游目录（%APPDATA%）写一份镜像，任何安装方式都能找回
    上次保存的文件夹。
    """
    dirs = []
    if _PD:
        return dirs
    try:
        ad = os.environ.get("APPDATA")
        if ad:
            dirs.append(Path(ad) / "墨香电子书转换工坊")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_queue.py:57")
    return dirs


def _settings_candidates():
    """所有可能存有用户设置的位置，按优先级无关、后面靠内容与时间挑选。"""
    paths = [SETTINGS_FILE]
    for d in _stable_settings_dirs():
        paths.append(d / "settings.json")
    # 旧版本在「没有 D 盘工作区」的机器上把设置写进了安装目录
    try:
        lap = os.environ.get("LOCALAPPDATA")
        if lap and not _PD:
            paths.append(Path(lap) / "墨香电子书转换工坊" / "output" / "应用数据" / "settings.json")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_queue.py:72")
    seen, out = set(), []
    for p in paths:
        try:
            k = str(p).lower()
        except Exception:
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    return out


def _pick_default_out_dir() -> Path:
    """用户从未设置过输出目录时使用的默认位置。

    默认放在 D 盘根目录下的中文文件夹「墨香电子书转换工坊转换完成的文件」，
    一眼就能找到；这台机器没有 D 盘时退回工作区内的「转换输出」，保证
    任何机器上都有可写位置，不会因为没有 D 盘而无法转换。
    """
    try:
        if Path("D:\\").is_dir():
            return Path("D:\\墨香电子书转换工坊转换完成的文件")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_queue.py:97")
    return WORKSPACE / "output" / "转换输出"


DEFAULT_OUT_DIR = _pick_default_out_dir()
# 旧版本的内置默认值：升级后若设置里仍是它，说明用户从没改过，改用新默认
LEGACY_DEFAULT_OUT_DIRS = {
    str(WORKSPACE / "output" / "转换输出"),
    str(WORKSPACE / "output"),
}
try:
    _lap = os.environ.get("LOCALAPPDATA")
    if _lap:
        _old_ws = Path(_lap) / "墨香电子书转换工坊"
        LEGACY_DEFAULT_OUT_DIRS.add(str(_old_ws / "output" / "转换输出"))
        LEGACY_DEFAULT_OUT_DIRS.add(str(_old_ws / "output"))
except Exception as _e:
    _diag.swallow(_e, "moxiang_queue.py:114")

STATUS_TEXT = {
    "pending": "待处理",
    "running": "正在处理",
    "done": "已完成",
    "failed": "失败",
    "skipped": "已跳过",
    "cancelled": "已取消",
    "encrypted": "需要密码",
}
FORMAT_TEXT = {"txt": "TXT", "epub": "EPUB", "pdf": "PDF 图文重排",
               "pdf_layout": "PDF 原版式"}
KIND_TEXT = {"convert": "转换", "merge": "TXT 合并"}

DEFAULT_SETTINGS = {
    "out_dir": str(DEFAULT_OUT_DIR),
    # 用户是否亲手指定过输出目录；False 表示一直用内置默认位置
    "out_dir_custom": False,
    "format": "txt",
    "speech": True,
    "font_scale": 1.0,
    "recursive": True,
    "auto_check_update": False,  # 启动时自动检查更新：默认关闭，避免频繁发版打扰
    # 用户是否亲手在「设置」菜单里改过上面这项；True 时升级迁移不再动他的选择
    "auto_check_update_user_set": False,
    "gpu": True,               # GPU 加速（Windows DirectML）：强制开启，初始设置即 GPU
    "toast": True,               # 每个任务完成/失败时发 Windows 系统通知
    "lex_fix": True,             # 词库纠错：默认开，形近错字自动改
    "deep_fix": False,           # 深度校对（神经模型）：默认关，用户开关控制
    "keep_layout": False,        # 保留原排版：另存原页画面保真副本，默认关闭
    "ad_filter": False,          # 广告与水印过滤：滤除每页重复引流广告/水印，默认关闭
    "abbyy": False,              # ABBYY 文档结构分析：递增页码/页眉/装饰线，默认关闭
    # 3.6.24：是否把插图上的文字拆进正文。默认关闭，图内文字只随图片保留；
    # 有些书文字就印在插图上时，转换前在选项/网页复选框勾选即可。
    "figure_text": False,
    "web_promo_clean": False,    # 网文推广清理：仅文本通路，默认关闭，先干跑核对再启用
    "lan_photo_dir": str(WORKSPACE / "手机照片"),  # 手机照片接收文件夹
}


def _atomic_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_settings_file(path):
    """读一份设置，返回 (内容, 修改时间)；读不到返回 (None, 0)。"""
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                return raw, path.stat().st_mtime
    except Exception as _e:
        _diag.swallow(_e, "moxiang_queue.py:166")
    return None, 0.0


def _derive_custom(raw):
    """这份设置里的输出目录是不是用户亲手指定的。"""
    if not isinstance(raw, dict):
        return False
    if "out_dir_custom" in raw:
        return bool(raw.get("out_dir_custom"))
    # 旧版本没有该标记：存过路径且不是旧内置默认值，就认定是用户自己选的
    saved = str(raw.get("out_dir") or "").strip()
    return bool(saved) and saved not in LEGACY_DEFAULT_OUT_DIRS


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    # ---- 多处设置里挑一份最该沿用的 ----
    # 覆盖安装、卸载重装、换安装目录之后，主设置文件可能不存在或还是旧的；
    # 这里在所有候选位置里挑「用户自己选过输出目录、且保存时间最新」的那份，
    # 保证升级后仍然默认沿用上次保存的文件夹。
    found = []
    for p in _settings_candidates():
        raw, mt = _read_settings_file(p)
        if raw is not None:
            found.append((1 if _derive_custom(raw) else 0, mt, p, raw))
    raw = {}
    src = None
    if found:
        best = max(found, key=lambda it: (it[0], it[1]))
        src = best[2]
        raw = best[3]
        s.update(raw)
    # ---- 输出目录迁移 ----
    s["out_dir_custom"] = _derive_custom(raw)
    if not s["out_dir_custom"]:
        s["out_dir"] = str(DEFAULT_OUT_DIR)
    # 沿用的是镜像/旧安装目录里的设置时，顺手补写回主位置与镜像，
    # 免得下次升级又要靠运气找回来
    if raw and src is not None and src != SETTINGS_FILE:
        try:
            save_settings(s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_queue.py:209")
    # ---- 升级迁移：旧版默认「启动时自动检查更新」是开启的 ----
    # 新版默认关闭。旧设置文件里仍为 True 且用户没亲手改过这项时，
    # 一次性改成 False 并写回主位置与所有镜像，避免升级后仍被更新提示打扰；
    # 之后用户自己在菜单里开启会置 user_set=True，后续升级都尊重他的选择。
    if not s.get("auto_check_update_user_set") and s.get("auto_check_update"):
        s["auto_check_update"] = False
        try:
            save_settings(s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_queue.py:219")
    # ---- 强制 GPU 加速 ----
    # 不论旧设置/镜像里存过什么（包括用户曾经取消勾选、覆盖安装遗留的
    # settings.json），一律按开启处理，并立刻写回，保证新安装与升级后的
    # 初始设置文件本身就是 GPU 加速。DirectML 不可用时引擎内部仍会静默
    # 回退 CPU，不会让转换失败。
    if s.get("gpu") is not True:
        s["gpu"] = True
        try:
            save_settings(s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_queue.py:230")
    return s


def save_settings(s):
    # 写盘时同样强制：任何路径保存设置都不会把 GPU 关掉。
    try:
        s["gpu"] = True
    except Exception as _e:
        _diag.swallow(_e, "moxiang_queue.py:239")
    ok = False
    try:
        _atomic_json(SETTINGS_FILE, s)
        ok = True
    except Exception as _e:
        _diag.swallow(_e, "moxiang_queue.py:245")
    for d in _stable_settings_dirs():
        try:
            _atomic_json(d / "settings.json", s)
        except Exception:
            pass
    return ok


def _phone_artifact_roots(settings):
    """手机上传链路的三个中转目录（照片 / 传文件转换 / 实时识别导出）。"""
    s = settings or {}
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    appdata = Path(os.environ.get("APPDATA") or str(Path.home()))
    home_conv = Path(_PD) if _PD else home
    live_base = Path(_PD) if _PD else (appdata / "电子书阅读器")
    return [
        Path(s.get("lan_photo_dir") or (WORKSPACE / "手机照片")),
        Path(s.get("lan_convert_dir") or (home_conv / "手机传文件转换")),
        Path(s.get("live_ocr_dir") or (live_base / "实时识别文字")),
    ]


def cleanup_phone_artifacts(settings=None):
    """启动时清理上一轮手机发来的文件/图片及转换产物。

    只清这三个「中转目录」内的内容，不删目录本身（服务启动时会自行重建），
    更不碰用户自己电脑上的任何原文件——原文件始终只在手机上，这些目录里
    全是副本/产物，没有保留价值。返回 {目录: 删除条目数}。
    """
    s = settings if settings is not None else load_settings()
    report = {}
    for root in _phone_artifact_roots(s):
        n = 0
        try:
            if not root.exists():
                report[str(root)] = 0
                continue
            for child in list(root.iterdir()):
                try:
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                    n += 1
                except Exception:
                    pass
        except Exception:
            pass
        report[str(root)] = n
    return report


def probe_encrypted_pdf(path) -> bool:
    """入队时检测 PDF 是否需要密码。检测失败按未加密处理，不阻塞入队。"""
    if str(path).lower().endswith(".pdf"):
        try:
            import fitz
            doc = fitz.open(str(path))
            need = bool(doc.needs_pass)
            doc.close()
            return need
        except Exception:
            return False
    return False


def safe_stem(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", name)


# ---------------------------------------------------------------------------
# 任务模型
# ---------------------------------------------------------------------------
@dataclass
class Task:
    tid: int
    source: str
    fmt: str = "txt"
    kind: str = "convert"
    status: str = "pending"
    output: str = ""
    error: str = ""
    needs_pass: bool = False
    out_name: str = ""
    title: str = ""
    added_at: float = field(default_factory=time.time)
    started_at: float = 0.0      # 本次开始执行的时间戳，用于算已用/剩余
    finished_at: float = 0.0

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        valid = set(Task.__dataclass_fields__)
        return Task(**{k: v for k, v in d.items() if k in valid})

    def label(self, index: int, note: str = "") -> str:
        """列表行文字：序号 + 文件名（note 用于「该格式暂不支持合并」等提示）。"""
        name = (Path(self.source).name if self.kind == "convert"
                else (self.title or Path(self.source).name))
        return "%03d  %s%s  ｜ %s ｜ %s" % (
            index, name, note, FORMAT_TEXT.get(self.fmt, self.fmt.upper()),
            STATUS_TEXT.get(self.status, self.status))


# ---------------------------------------------------------------------------
# 队列管理
# ---------------------------------------------------------------------------
class QueueManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.tasks: list[Task] = []
        self.batch_mode = "转换文件"
        self._seq = 0
        self.settings = load_settings()
        self._restore()

    # ---------- 持久化 ----------
    def _restore(self):
        try:
            if QUEUE_FILE.is_file():
                d = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
                self.tasks = [Task.from_dict(x) for x in d.get("tasks", [])]
                mode = d.get("batch_mode", "转换文件")
                # 旧版把单文件/批量分成两个模式；现在统一为「转换文件」。
                self.batch_mode = ("转换文件" if mode in ("单文件转换", "批量转换")
                                   else mode)
                self._seq = int(d.get("seq", 0))
                # 旧版「TXT 合并」以文件夹为任务；现在统一为一份文件列表，
                # 旧任务展开成单个文件任务，未开始的书不丢。
                if any(t.kind == "merge" for t in self.tasks):
                    migrated = []
                    for t in self.tasks:
                        if t.kind != "merge":
                            migrated.append(t)
                            continue
                        src = Path(t.source)
                        if not src.is_dir():
                            continue
                        for p in core.discover_books(src):
                            self._seq += 1
                            migrated.append(Task(tid=self._seq, source=str(p),
                                                 fmt=t.fmt or "txt", kind="convert"))
                    self.tasks = migrated
                # 上次退出时正在处理的任务恢复为待处理，保证未完成任务清单不丢
                for t in self.tasks:
                    if t.status == "running":
                        t.status = "pending"
        except Exception:
            self.tasks = []
        if not self.tasks:
            self._seq = 0

    def save(self):
        with self.lock:
            data = {"tasks": [t.to_dict() for t in self.tasks],
                    "batch_mode": self.batch_mode, "seq": self._seq}
        try:
            _atomic_json(QUEUE_FILE, data)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_queue.py:407")

    def set_batch_mode(self, mode: str):
        with self.lock:
            self.batch_mode = mode
            self.tasks = []
            self._seq = 0
        self.save()

    # ---------- 添加 ----------
    @staticmethod
    def _expand(paths, recursive: bool = True):
        """把文件夹展开为支持格式的电子书文件；文件原样保留。"""
        out = []
        for p in paths:
            p = Path(str(p))
            if p.is_dir():
                out.extend(core.discover_books(p, recursive=recursive))
            elif p.is_file():
                out.append(p)
        return out

    @staticmethod
    def default_order(files):
        """本次加入的一批文件按默认顺序排列。

        规则与资源管理器一致：文件名中的数字串按数值由小到大
        （0001、0009、0010、0019、0020、0029……），无数字的按字符序；
        不同目录先按目录名排。已加入列表的旧项不受影响，只有本次新加入
        的这一批排序——用户在列表里手工拖好的顺序不会被下次添加打乱。
        """
        return core.sort_paths(list(files))

    def add_paths(self, paths, fmt: Optional[str] = None,
                  kind: str = "convert", title: str = "",
                  recursive: bool = True, at: Optional[int] = None) -> dict:
        """把文件加入队列，按完整路径去重。返回统计供界面提示。

        at 为插入位置（新文件插在该索引之前）；None、负数或超出范围时
        追加到末尾。界面按「光标所在项之后」传入 at，用户先在列表里点
        好位置再粘贴/添加时，新文件就落在那里，而不是被丢到最末尾。

        返回值里的 start 是本批第一个文件的实际索引，count 是本批条数，
        界面据此把光标停在最后一个新文件上。
        """
        fmt = fmt or self.settings.get("format", "txt")
        # TXT 合并以「文件夹」为任务单位：合并函数本身接收目录并递归读取，
        # 不能先用 _expand 把目录展开成单本书，否则每条任务只剩一个 TXT。
        files = (self._expand(paths, recursive=recursive) if kind == "convert"
                 else [Path(str(p)) if Path(str(p)).is_dir() else Path(str(p)).parent
                       for p in paths])
        # 本次加入的一批按默认顺序（数字由小到大、无数字按字母）排列，
        # 列表里已排好的旧项保持不动，用户可随时再手工拖动调整。
        if kind == "convert":
            files = self.default_order(files)
        added, dup, unsupported, encrypted = [], 0, 0, []
        with self.lock:
            existing = {os.path.normcase(os.path.abspath(t.source)) for t in self.tasks}
            # 同名不同格式的输出名去重表：本批新任务也算进去，否则一次
            # 加进来的 a.pdf、a.docx 会抢同一个输出名。
            taken = {safe_stem(x.out_name or Path(x.source).stem) + "." + x.fmt
                     for x in self.tasks if x.kind == "convert"}
            new_tasks = []
            for p in files:
                key = os.path.normcase(os.path.abspath(str(p)))
                if key in existing:
                    dup += 1
                    continue
                if kind == "convert" and p.suffix.lower() not in core.INPUT_EXTS:
                    unsupported += 1
                    continue
                existing.add(key)
                self._seq += 1
                need = probe_encrypted_pdf(p) if kind == "convert" else False
                t = Task(tid=self._seq, source=str(p), fmt=fmt, kind=kind,
                         status="encrypted" if need else "pending",
                         needs_pass=need,
                         title=title or (p.name if kind == "merge" else ""))
                # 同一队列中同名不同格式的文件，预先区分输出名，避免互相覆盖
                if kind == "convert":
                    if safe_stem(p.stem) + "." + fmt in taken:
                        t.out_name = p.stem + "_" + p.suffix.lstrip(".").lower()
                    taken.add(safe_stem(t.out_name or p.stem) + "." + fmt)
                new_tasks.append(t)
                added.append(t)
                if need:
                    encrypted.append(t)
            # 位置按插入前的列表长度判断，避免插入后索引整体后移
            if at is None or at < 0 or at > len(self.tasks):
                pos = len(self.tasks)
            else:
                pos = int(at)
            if new_tasks:
                self.tasks[pos:pos] = new_tasks
        self.save()
        return {"added": added, "duplicate": dup,
                "unsupported": unsupported, "encrypted": encrypted,
                "start": pos, "count": len(new_tasks)}

    # ---------- 查询与修改 ----------
    def snapshot(self):
        with self.lock:
            return list(self.tasks)

    def get(self, index: int) -> Optional[Task]:
        with self.lock:
            return self.tasks[index] if 0 <= index < len(self.tasks) else None

    def count(self):
        with self.lock:
            return len(self.tasks)

    def stats(self):
        with self.lock:
            d = {k: 0 for k in STATUS_TEXT}
            for t in self.tasks:
                d[t.status] = d.get(t.status, 0) + 1
        return d

    def set_format(self, indices, fmt: str):
        """仅修改指定任务的格式，不改变新建任务使用的默认格式。"""
        with self.lock:
            for i in indices:
                if 0 <= i < len(self.tasks):
                    self.tasks[i].fmt = fmt
        self.save()

    def set_all_format(self, fmt: str):
        """仅修改整条队列的格式，不改变新建任务使用的默认格式。"""
        with self.lock:
            for t in self.tasks:
                t.fmt = fmt
        self.save()

    def remove(self, indices):
        with self.lock:
            for i in sorted(set(indices), reverse=True):
                if 0 <= i < len(self.tasks) and self.tasks[i].status != "running":
                    self.tasks.pop(i)
        self.save()

    def clear(self):
        with self.lock:
            self.tasks = []
            self._seq = 0
        self.save()

    # ---------- 排序（上移/下移按钮与鼠标拖拽共用） ----------
    def move(self, from_idx: int, to_idx: int) -> bool:
        """把第 from_idx 项移到 to_idx 位置；索引无效时不动。"""
        with self.lock:
            n = len(self.tasks)
            if not (0 <= from_idx < n) or not (0 <= to_idx < n) or from_idx == to_idx:
                return False
            if self.tasks[from_idx].status == "running":
                return False
            t = self.tasks.pop(from_idx)
            self.tasks.insert(to_idx, t)
        self.save()
        return True

    def move_many(self, indices, delta: int):
        """多选整体上移 / 下移一格；返回移动后的新索引列表。

        连续块会保持内部顺序；到顶或到底时原样返回。
        """
        idxs = sorted(set(int(i) for i in indices))
        if not idxs:
            return []
        with self.lock:
            n = len(self.tasks)
            if any(0 <= i < n and self.tasks[i].status == "running" for i in idxs):
                return idxs
            if delta < 0:
                if idxs[0] <= 0:
                    return idxs
                for i in idxs:
                    self.tasks[i - 1], self.tasks[i] = self.tasks[i], self.tasks[i - 1]
                idxs = [i - 1 for i in idxs]
            elif delta > 0:
                if idxs[-1] >= n - 1:
                    return idxs
                for i in reversed(idxs):
                    self.tasks[i + 1], self.tasks[i] = self.tasks[i], self.tasks[i + 1]
                idxs = [i + 1 for i in idxs]
        self.save()
        return idxs

    def merge_sources(self):
        """合并输出的源文件：按列表顺序，只取可合并的格式。"""
        with self.lock:
            return [t.source for t in self.tasks if merge.is_mergeable(t.source)]

    def unmergeable_count(self):
        with self.lock:
            return sum(1 for t in self.tasks if not merge.is_mergeable(t.source))

    def mergeable_count(self):
        """列表中可参与合并的文件数（合并模式至少要两个）。"""
        with self.lock:
            return sum(1 for t in self.tasks if merge.is_mergeable(t.source))

    def set_out_dir(self, path, user=True):
        """记录输出目录。user=True 表示这是用户亲手选的（浏览窗口 / 手输），
        以后升级也不会被新的内置默认值覆盖。"""
        self.settings["out_dir"] = str(path)
        if user:
            self.settings["out_dir_custom"] = True
        save_settings(self.settings)

    def out_dir(self) -> Path:
        raw = str(self.settings.get("out_dir") or "").strip()
        p = Path(raw) if raw else DEFAULT_OUT_DIR
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_queue.py:623")
        return p

    # ---------- 输出目标 ----------
    def targets_for(self, t: Task):
        """返回该任务预计写入的输出文件列表（用于冲突判定）。"""
        out = self.out_dir()
        if t.kind == "merge":
            base = safe_stem(t.title or Path(t.source).name)
            return [out / (base + "_合并.txt"), out / (base + "_合并.epub")]
        base = safe_stem(t.out_name or Path(t.source).stem)
        # 输出扩展名必须按格式表取：docx_tpl 实际写 .docx、pdf_layout 写
        # .pdf、Calibre 系列写各自扩展名。原先直接用 "."+fmt 拼出
        # xxx.docx_tpl / xxx.pdf_layout 这种不存在的文件，冲突判定和自动
        # 改名都会看错目标（图片导 Word 样式模板时尤其明显）。
        ext = core.OUTPUT_EXT.get(t.fmt, "." + t.fmt)
        suffix = "（样式模板）" if t.fmt == "docx_tpl" else ""
        return [out / (base + suffix + ext)]

    def conflict_targets(self, t: Task):
        return [p for p in self.targets_for(t) if p.exists()]

    def make_rename(self, t: Task):
        """生成不冲突的输出名，写入 out_name / title。"""
        out = self.out_dir()
        if t.kind == "merge":
            base = t.title or Path(t.source).name
            n = 1
            while (out / (safe_stem(base + "_%d" % n) + "_合并.txt")).exists():
                n += 1
            t.title = base + "_%d" % n
        else:
            base = t.out_name or Path(t.source).stem
            n = 1
            ext = core.OUTPUT_EXT.get(t.fmt, "." + t.fmt)
            suffix = "（样式模板）" if t.fmt == "docx_tpl" else ""
            while (out / (safe_stem(base + "_%d" % n) + suffix + ext)).exists():
                n += 1
            t.out_name = base + "_%d" % n


# ---------------------------------------------------------------------------
# 串行执行器
# ---------------------------------------------------------------------------
class QueueExecutor:
    """同一时刻只执行一条任务；执行期间追加的任务排列在末尾并继续被调度。"""

    def __init__(self, manager: QueueManager, emit: Callable,
                 request_conflict: Callable, perf_provider: Optional[Callable] = None):
        self.m = manager
        self.emit = emit                      # emit(kind, **payload) → 主线程队列
        self.request_conflict = request_conflict
        self.perf_provider = perf_provider
        self.lock = threading.RLock()
        self.thread: Optional[threading.Thread] = None
        self.running = False
        self.pause_ctrl: Optional[core.PauseController] = None
        self._stop_all = threading.Event()
        self.conflict_policy: Optional[str] = None
        self.merge_job: Optional[dict] = None
        self.cursor = 0
        self.retry_tids: Optional[set] = None
        self.success = 0
        self.failed = 0
        self._processed = 0
        self.started_at = 0.0                 # 本轮队列开始时间

    # ---------- 生命周期 ----------
    def is_stuck(self) -> bool:
        """running 还是 True，但执行线程已经没了——典型的「卡在 100%」。

        病根：最后一条任务发出 task_done 后，界面先按「正在转换」把列表和
        参数控件全置灰；收尾线程随后才把 running 置回 False。一旦这条收尾
        被打断（异常、被强停、线程被系统回收），running 就永远停在 True，
        界面从此什么都点不动，只能关程序。界面定时器据此自愈。
        """
        if not self.running:
            return False
        t = getattr(self, "thread", None)
        return t is None or not t.is_alive()

    def start(self, retry_only: bool = False) -> bool:
        with self.lock:
            if self.running:
                return False
            self.running = True
            self._stop_all.clear()
            self.conflict_policy = None
            self.success = self.failed = self._processed = 0
            self.started_at = time.time()
            # 重试时只跑本次标记的失败任务；执行中新追加的任务不参与。
            self.retry_tids = None
            if retry_only:
                failed = [t for t in self.m.tasks if t.status == "failed"]
                self.retry_tids = {t.tid for t in failed}
                for t in failed:
                    t.status = "pending"
                    t.error = ""
                ready = [i for i, t in enumerate(self.m.tasks)
                         if t.tid in self.retry_tids]
                self.cursor = min(ready) if ready else 0
            else:
                ready = [i for i, t in enumerate(self.m.tasks)
                         if t.status in ("pending", "encrypted")]
                self.cursor = min(ready) if ready else 0
            self.m.save()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return True

    def start_merge(self, spec: dict) -> bool:
        """合并输出：把列表里的多个文件合成一本，只跑一条任务。

        spec 包含 sources / out_path / fmt / title / author / split_mode /
        cover_mode / cover_path，全部由界面按当前选择组装。
        """
        with self.lock:
            if self.running:
                return False
            self.running = True
            self._stop_all.clear()
            self.success = self.failed = self._processed = 0
            self.started_at = time.time()
            self.retry_tids = None
            self.merge_job = dict(spec)
        self.thread = threading.Thread(target=self._run_merge, daemon=True)
        self.thread.start()
        return True

    def _run_merge(self):
        job = self.merge_job or {}
        pc = core.PauseController()
        self.pause_ctrl = pc
        res = None
        ok = False
        err = ""
        try:
            self.emit("merge_begin",
                      total=len(job.get("sources") or []),
                      title=job.get("title") or "")
            # 与逐个文件转换共用当前性能档、GPU 与词库设置，让多张图片
            # 合并时使用同一套「一个一个」OCR 引擎参数。
            settings = dict(self.m.settings or {})
            try:
                _workers, _threads = (self.perf_provider()
                                      if self.perf_provider else (None, None))
                settings["threads"] = _threads
            except Exception as _e:
                _diag.swallow(_e, "moxiang_queue.py:771")
            settings["use_dml"] = True  # 强制 GPU：合并与单文件一律 DirectML
            res = merge.merge_books(
                job.get("sources") or [], job.get("out_path") or "",
                fmt=job.get("fmt") or "epub",
                title=job.get("title") or merge.DEFAULT_TITLE,
                author=job.get("author") or "",
                split_mode=job.get("split_mode") or merge.SPLIT_RULE,
                cover_mode=job.get("cover_mode") or merge.COVER_NONE,
                cover_path=job.get("cover_path") or "",
                progress=self._progress, pause_ctrl=pc,
                settings=settings)
            self.success = 1
            ok = True
        except core.TaskStopped:
            err = "已停止"
        except Exception as e:
            self.failed = 1
            err = str(e)
            self.emit("log", text="[合并失败] " + err)
        finally:
            with self.lock:
                self.running = False
                self.pause_ctrl = None
                self.merge_job = None
            self.emit("merge_done", result=res, ok=ok, error=err,
                      out_path=job.get("out_path") or "",
                      stopped=self._stop_all.is_set())
            self.emit("queue_done", success=self.success, failed=self.failed,
                      out_dir=str(self.m.out_dir()),
                      stopped=self._stop_all.is_set(), merge=True)

    def pause(self):
        pc = self.pause_ctrl
        if pc and not pc.paused:
            pc.pause()

    def resume(self):
        pc = self.pause_ctrl
        if pc and pc.paused:
            pc.resume()

    @property
    def paused(self):
        pc = self.pause_ctrl
        return bool(pc and pc.paused)

    @property
    def stop_requested(self):
        """已请求停止、但执行线程还没退出（正在停止收尾）。"""
        return bool(self.running and self._stop_all.is_set())

    def stop(self):
        """停止当前任务，并取消全部尚未开始的任务（含需要密码的任务）。"""
        self._stop_all.set()
        pc = self.pause_ctrl
        if pc:
            pc.request_stop()
        with self.m.lock:
            for t in self.m.tasks:
                if t.status in ("pending", "encrypted"):
                    t.status = "cancelled"
        self.m.save()

    def cancel_pending(self):
        """仅取消尚未开始的任务，当前任务继续执行。"""
        with self.m.lock:
            for t in self.m.tasks:
                if t.status in ("pending", "encrypted"):
                    t.status = "cancelled"
        self.m.save()

    def shutdown(self):
        """关闭程序：中断当前任务，但保留未开始任务供下次恢复。"""
        self._stop_all.set()
        pc = self.pause_ctrl
        if pc:
            pc.request_stop()
        self.m.save()

    # ---------- 调度 ----------
    def _next(self):
        with self.m.lock:
            tasks = self.m.tasks
            i = self.cursor
            while i < len(tasks):
                # 「需要密码」也进入调度，执行时标记为失败并提示，不阻塞后续任务
                if tasks[i].status in ("pending", "encrypted"):
                    if (self.retry_tids is not None
                            and tasks[i].tid not in self.retry_tids):
                        i += 1
                        continue
                    self.cursor = i + 1
                    return i, tasks[i]
                i += 1
            self.cursor = i
            return -1, None

    def _run(self):
        try:
            while not self._stop_all.is_set():
                idx, t = self._next()
                if t is None:
                    break
                self._execute(idx, t)
        except Exception:
            self.emit("log", text="[错误] 队列执行异常：" + traceback.format_exc())
        finally:
            with self.lock:
                self.running = False
                self.pause_ctrl = None
            self.m.save()
            self.emit("queue_done", success=self.success, failed=self.failed,
                      out_dir=str(self.m.out_dir()), stopped=self._stop_all.is_set())

    # ---------- 单条执行 ----------
    def _execute(self, idx: int, t: Task):
        # 加密 PDF：不解密、不阻塞队列
        if t.needs_pass or t.status == "encrypted":
            t.status = "failed"
            t.error = "文件已加密，需要密码"
            t.finished_at = time.time()
            self.failed += 1
            self.m.save()
            self.emit("task_done", index=idx, task=t, next_task=None)
            return

        decision = self._resolve_conflict(t)
        if decision == "skip":
            t.status = "skipped"
            t.output = ""
            t.finished_at = time.time()
            self.m.save()
            self.emit("task_done", index=idx, task=t, next_task=None)
            return
        if decision == "rename":
            self.m.make_rename(t)
            self.m.save()

        t.status = "running"
        t.error = ""
        t.started_at = time.time()
        self.m.save()
        self.emit("task_begin", index=idx, task=t)

        pc = core.PauseController()
        self.pause_ctrl = pc
        out_dir = str(self.m.out_dir())
        try:
            workers, threads = (self.perf_provider() if self.perf_provider
                                else (None, None))
        except Exception:
            workers, threads = None, None
        recursive = bool(self.m.settings.get("recursive", True))
        try:
            if t.kind == "merge":
                res = core.merge_txts(t.source, out_dir, title=t.title or None,
                                      progress=self._progress, pause_ctrl=pc,
                                      recursive=recursive)
                output = res.txt_output or res.epub_output
                if not output:
                    raise RuntimeError("; ".join(res.warnings or []) or "未生成输出文件")
            else:
                res = core.convert(t.source, out_dir, t.fmt, True,
                                   progress=self._progress,
                                   pause_ctrl=pc,
                                   out_name=t.out_name or None,
                                   # MOBI/AZW3/DOCX 等由 EPUB 转出，同样要保留插图
                                   keep_images=(t.fmt in ("epub", "pdf")
                                                or t.fmt in core.CALIBRE_OUTPUT_KEYS),
                                   # GUI 自检对话框的选择：EPUB→EPUB 是否清洗重建
                                   repair_epub=bool(getattr(self.m, "epub_repair", False)),
                                   lex_fix=bool(self.m.settings.get("lex_fix", True)),
                                   deep_fix=bool(self.m.settings.get("deep_fix", False)),
                                   keep_layout=bool(self.m.settings.get("keep_layout", False)),
                                   ad_filter=bool(self.m.settings.get("ad_filter", False)),
                                   abbyy=bool(self.m.settings.get("abbyy", False)),
                                   figure_text=bool(self.m.settings.get("figure_text", False)),
                                   web_promo_clean=bool(self.m.settings.get("web_promo_clean", False)),
                                   workers=workers, threads=threads,
                                   use_dml=True)  # 强制 GPU
                output = res.output
                if not output:
                    raise RuntimeError("; ".join(res.warnings or []) or "未生成输出文件")
            t.status = "done"
            t.output = output
            t.finished_at = time.time()
            self.success += 1
        except core.TaskStopped:
            t.status = "cancelled"
            t.output = ""
            t.error = "任务已停止"
        except Exception as e:
            t.status = "failed"
            t.output = ""
            t.error = str(e)
            self.failed += 1
            self.emit("log", text="[失败] %s：%s" % (Path(t.source).name, e))
        finally:
            self.pause_ctrl = None
            t.finished_at = time.time()
            self.m.save()

        next_index, next_task = self._peek_next()
        self.emit("task_done", index=idx, task=t,
                  next_index=next_index, next_task=next_task)

    def _peek_next(self):
        with self.m.lock:
            i = self.cursor
            while i < len(self.m.tasks):
                t = self.m.tasks[i]
                if t.status in ("pending", "encrypted"):
                    if (self.retry_tids is not None
                            and t.tid not in self.retry_tids):
                        i += 1
                        continue
                    return i, t
                i += 1
        return -1, None

    def _progress(self, msg, ratio, stats=None):
        self.emit("progress", msg=msg, ratio=ratio, stats=stats)

    # ---------- 冲突 ----------
    def _resolve_conflict(self, t: Task) -> str:
        conflicts = self.m.conflict_targets(t)
        if not conflicts:
            return "overwrite"
        if self.conflict_policy:
            return self.conflict_policy
        ev = threading.Event()
        box = {"decision": "skip", "apply_all": True}
        self.emit("conflict", task=t, targets=conflicts, event=ev, box=box)
        # 由主线程弹出一次提示；超时按跳过处理，避免队列永久阻塞
        if not ev.wait(300):
            return "skip"
        decision = box.get("decision", "skip")
        if box.get("apply_all"):
            self.conflict_policy = decision
        return decision
