# -*- coding: utf-8 -*-
# 维护索引：模块分层、依赖方向与长函数地图见 github/repo/docs/代码结构说明.md
"""
墨香电子书转换工坊 - 核心转换引擎
功能：多格式电子书转换、文字层提取、扫描版 OCR、排版优化、缺字漏字弥补
设计原则：全部本地处理，页面不外传，断网可用
"""
import moxiang_diag as _diag
import os
import re
import sys
import json
import time
import shutil
import codecs
import threading
from collections import OrderedDict
from pathlib import Path
from dataclasses import dataclass, asdict

APP_NAME = "墨香电子书转换工坊"   # 内部引擎标识与历史数据目录名，保持不变
APP_VERSION = "3.6.31"
# 3.0 起两款软件合并为一个应用「墨香电子书」：阅读与批量转换同属一个程序、
# 一个安装包、一个更新入口。窗口标题、关于、帮助等面向用户的名称一律用 SUITE_NAME。
SUITE_NAME = "墨香电子书"
SUITE_VERSION = "3.6.31"

# 批量转换支持的输入格式；批量仅输出 TXT 纯文本与保留插图的 EPUB 电子书
# HTML/HTM/XHTML 由内置解析器处理，其余由内置 Calibre 转换为 EPUB 后再解析。
CALIBRE_INPUT_EXTS = (".mobi", ".azw", ".azw3", ".prc", ".fb2", ".lit", ".pdb",
                      ".chm", ".doc", ".docx", ".rtf", ".mht", ".odt", ".djvu")
# WPS 文字文档 .wps/.wpt：两种内核（Word 内核 / WPS 私有内核），由 moxiang_wps
# 判内核后分别处理，详见该模块说明。
WPS_INPUT_EXTS = (".wps", ".wpt")
# 图片格式：作为「单页扫描件」走本地 OCR 识别（run_ocr_enhanced 会先增强
# 模糊/手写图再识别），多张按文件名顺序排队，合并/导出流程与多 TXT 一致。
# 这张表同时驱动：转换输入过滤器、阅读器「打开方式」关联、合并工具图片识别。
# 新增格式只改这里；每个格式都必须能被 PIL 真正解码，否则右键会出现
# 「点开却提示打不开」的假入口。HEIC/HEIF 由 read_image 注册 pillow_heif 解码。
IMAGE_INPUT_EXTS = (
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".bmp", ".gif",
    ".tif", ".tiff", ".webp", ".ico", ".cur", ".avif", ".heic", ".heif",
)
INPUT_EXTS = (((".pdf", ".epub", ".txt", ".html", ".htm", ".xhtml")
               + CALIBRE_INPUT_EXTS + WPS_INPUT_EXTS + IMAGE_INPUT_EXTS))

# ---- 源文件名式标题判据（唯一一份，供导出/模板/合并共用）------------------
# 多张图片 001.jpg、002.png，或按文件分章生成的「01 001」「001合并」，
# 都是源文件编号，不是原书里人起的书名或章节名。任何导出格式都不能把它
# 写进文稿、书名元数据、页眉或章名——那都是原稿里根本不存在的内容。
_IMG_EXT_RE = re.compile(
    r"\.(?:jpe?g|png|bmp|tiff?|webp|gif|heic|jfif|pdf|txt|epub)$", re.I)
_NUM_MERGE_RE = re.compile(r"^\s*\d{1,6}\s*合并\s*$")


def is_filename_title(t):
    """判断「编号/图片文件名式」标题；含汉字或正常词组的书名/章名返回 False。"""
    s = str(t or "").strip()
    if not s:
        return False
    if _IMG_EXT_RE.search(s) or _NUM_MERGE_RE.match(s):
        return True
    body = re.sub(r"^\s*\d{1,4}\s+", "", s).strip()
    if not body or re.search(r"[\u4e00-\u9fff]", body):
        return False
    return bool(re.fullmatch(r"[0-9A-Za-z_.\-]+", body))


def doc_title(title):
    """导出用的书名：文件名式一律返回空串（表示「原稿没有书名」）。

    空串由各写出器处理：EPUB 不写图片名作 dc:title，Word 模板进入纯正文
    模式不写封面/目录/页眉。正常书名原样保留。
    """
    return "" if is_filename_title(title) else str(title or "").strip()


def input_file_filter():
    """两个软件共用的「打开文件」过滤器串（竖线分隔）。

    转换工坊与阅读器都从 INPUT_EXTS 生成，新增格式只改一处，两端不会走样；
    阅读器会把竖线换成 NUL 交给 OPENFILENAMEW。
    """
    exts = ";".join("*" + e for e in INPUT_EXTS)
    return "支持的电子书 (%s)|%s|所有文件 (*.*)|*.*" % (exts, exts)

# 全部输出格式。前三种由本程序直接写出；其余由内置 Calibre 从 EPUB 转出。
# 转换工坊的下拉框、菜单与阅读器「导出为」共用这一张表，确保两端格式一致。
OUTPUT_FORMATS = (
    ("txt",  "TXT 纯文本",   ".txt"),
    ("epub", "EPUB 电子书",  ".epub"),
    ("pdf",  "PDF 图文重排",  ".pdf"),
    ("pdf_layout", "PDF 原版式·可朗读", ".pdf"),
    ("docx_tpl", "Word 样式模板·可编辑", ".docx"),
    ("mobi", "MOBI 电子书",  ".mobi"),
    ("azw3", "AZW3 电子书",  ".azw3"),
    ("fb2",  "FB2 电子书",   ".fb2"),
    ("docx", "Word 文档（Calibre 转换）", ".docx"),
    ("rtf",  "RTF 文档",     ".rtf"),
    ("lit",  "LIT 电子书",   ".lit"),
    ("pdb",  "PDB 电子书",   ".pdb"),
    ("snb",  "SNB 电子书",   ".snb"),
    ("lrf",  "LRF 电子书",   ".lrf"),
)
OUTPUT_KEYS = tuple(k for k, _label, _ext in OUTPUT_FORMATS)
OUTPUT_LABELS = tuple(label for _k, label, _ext in OUTPUT_FORMATS)
OUTPUT_EXTS = tuple(ext for _k, _label, ext in OUTPUT_FORMATS)
OUTPUT_LABEL = {k: label for k, label, _ext in OUTPUT_FORMATS}
OUTPUT_EXT = {k: ext for k, _label, ext in OUTPUT_FORMATS}
# 需要先生成 EPUB、再交给内置 Calibre 转出的格式
CALIBRE_OUTPUT_KEYS = frozenset(
    k for k in OUTPUT_KEYS
    if k not in ("txt", "epub", "pdf", "pdf_layout", "docx_tpl"))


# ---------------------------------------------------------------------------
# 暂停 / 继续 / 停止控制器
# ---------------------------------------------------------------------------
class TaskStopped(Exception):
    """任务被用户请求停止时抛出，由上层转换为正常的停止结果。"""


class PauseController:
    """图形界面与转换引擎共享的任务控制器。

    check() 置于耗时循环的暂停点；暂停时阻塞等待继续信号，收到停止信号后
    返回 False。暂停期间不再提交新的识别任务，已提交的任务完成后即停住，
    避免持续占用处理器资源。
    """

    def __init__(self):
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._changed = threading.Event()

    def pause(self):
        self._paused.set()
        self._changed.set()

    def resume(self):
        self._paused.clear()
        self._changed.set()

    def request_stop(self):
        self._stop.set()
        self._changed.set()

    @property
    def paused(self):
        return self._paused.is_set()

    @property
    def stopped(self):
        return self._stop.is_set()

    def check(self):
        """暂停点：返回 False 表示任务已被请求停止。"""
        while True:
            if self._stop.is_set():
                return False
            if not self._paused.is_set():
                return True
            self._changed.wait(0.2)
            self._changed.clear()


# ---------------------------------------------------------------------------
# 进度统计：页数、用时、剩余时间（书面化字段，供界面与通知使用）
# ---------------------------------------------------------------------------
def fmt_duration(seconds):
    """把秒数格式化为「时:分:秒」，不足一小时用「分:秒」。"""
    if seconds is None or seconds < 0:
        return "--:--"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


class ProgressStats:
    """进度统计器：按已完成比例线性估算总时长与剩余时长。

    字段均为简洁书面字段：book_index/book_total、pages_done/pages_total、
    elapsed/total/remaining（秒）、ratio（0~1）。
    """

    def __init__(self, start=None):
        self.start = start if start is not None else time.time()
        self.book_index = 0
        self.book_total = 0
        self.pages_done = 0
        self.pages_total = 0
        self.ratio = 0.0

    def update(self, ratio, pages_done=None, pages_total=None,
               book_index=None, book_total=None):
        self.ratio = max(0.0, min(1.0, ratio))
        if pages_done is not None:
            self.pages_done = int(pages_done)
        if pages_total is not None:
            self.pages_total = int(pages_total)
        if book_index is not None:
            self.book_index = int(book_index)
        if book_total is not None:
            self.book_total = int(book_total)

    def as_dict(self):
        elapsed = time.time() - self.start
        total = elapsed / self.ratio if self.ratio > 0.001 else None
        remaining = (total - elapsed) if total is not None else None
        return {
            "book_index": self.book_index,
            "book_total": self.book_total,
            "pages_done": self.pages_done,
            "pages_total": self.pages_total,
            "ratio": self.ratio,
            "elapsed": round(elapsed, 1),
            "total": round(total, 1) if total is not None else None,
            "remaining": round(remaining, 1) if remaining is not None else None,
        }

# ---------------------------------------------------------------------------
# 自适应性能调度：针对本机配置，吃满性能但不超限
# 本机：i9-13980HX 24核32线程 / 16GB RAM / RTX 4060
# 策略：worker 数 = min(逻辑核-2, 内存可承载数)，预留 2 核 + 2GB 给系统
# ---------------------------------------------------------------------------
import ctypes

def detect_hardware():
    """检测本机 CPU/内存，返回可用并行参数"""
    try:
        import os
        logical = os.cpu_count() or 4
        physical = logical // 2
    except Exception:
        logical, physical = 4, 2
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEMORYSTATUSEX(); m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        ram_gb = m.ullTotalPhys / (1024**3)
        avail_gb = m.ullAvailPhys / (1024**3)
    except Exception:
        ram_gb, avail_gb = 8.0, 4.0
    # 关键结论（实测）：每个 OCR 进程都要独立加载 ~0.5GB 的 v6 模型，
    # 多进程会成倍吃内存并触发系统换页——实测 4/8 进程反而比单进程慢 2.5 倍。
    # 真正的提速点在「引擎内部的多线程推理」（单进程内吃满物理核），实测提速 ~19%。
    # 因此默认单进程；只有内存确实富余时才允许手动开多进程档。
    # 实测 8 线程最优（16 线程因调度开销反而略慢），高核机器也不超过 8
    default_threads = max(2, min(physical, 8))
    # 安全多进程数：按当前可用内存算，每进程 0.9GB，预留 2GB。不足则只允许 1 个
    safe_workers = max(1, int((avail_gb - 2) / 0.9)) if avail_gb > 2 else 1
    return {"logical_cores": logical, "physical_cores": physical,
            "ram_gb": round(ram_gb, 1), "avail_gb": round(avail_gb, 1),
            "workers": 1,                 # 默认单进程（最稳最快）
            "threads": default_threads,   # 引擎内推理线程数
            "max_workers": safe_workers}  # 内存允许时的可选多进程上限

HW = detect_hardware()

def hardware_text():
    return (f"本机配置：{HW['logical_cores']} 逻辑核 / {HW['physical_cores']} 物理核，"
            f"内存 {HW['ram_gb']} GB（可用 {HW['avail_gb']} GB），"
            f"OCR 引擎 {HW['threads']} 线程推理"
            + (f"，内存富余可开最多 {HW['max_workers']} 进程" if HW["max_workers"] > 1 else ""))

# ---------------------------------------------------------------------------
# 内置模型清单（逐项列出存储占用，透明披露）
# ---------------------------------------------------------------------------
MODEL_MANIFEST = [
    {"name": "PP-OCRv6 检测 det", "size_mb": 9.5, "role": "检测页面中文字区域位置"},
    {"name": "PP-OCRv6 识别 rec", "size_mb": 20.3, "role": "将文字区域识别为文本（最高精度）"},
    {"name": "方向分类 cls", "size_mb": 0.6, "role": "判断文字方向，自动旋转"},
    {"name": "版面分析（投影法）", "size_mb": 0.0, "role": "自动检测栏间隙/跨栏标题，保证阅读顺序"},
    {"name": "识别字典", "size_mb": 0.1, "role": "字符映射字典"},
]

def model_manifest_text():
    lines = [f"{APP_NAME} v{APP_VERSION} 内置模型与存储占用清单", "=" * 46]
    total = 0.0
    for m in MODEL_MANIFEST:
        lines.append(f"  {m['name']:<24} {m['size_mb']:>6.1f} MB  {m['role']}")
        total += m["size_mb"]
    lines.append("-" * 46)
    lines.append(f"  {'模型合计':<24} {total:>6.1f} MB")
    lines.append(f"  {'程序本体与运行库':<24} {'33.0':>6} MB")
    lines.append(f"  {'安装包(压缩后)':<24} {'约188':>6} MB")
    lines.append("说明：全部识别在本机完成，页面不外传，断网可用。")
    return "\n".join(lines)

# ---------------------------------------------------------------------------
# 缺字漏字弥补规则
# ---------------------------------------------------------------------------
# OCR 常见形近字误识别修正（保守规则：只修高置信度、低频正当字）
OCR_CONFUSIONS = {
    "囗": "口", "氵去": "法", "丿": "撇",
    "捌": "捌", "〇": "零",
    "曰本": "日本",
}
# 断行合并：行尾若为下列字符，视为段落未结束
CONTINUE_CHARS = set(",，、;；:：")
# 行尾若为下列字符，视为段落结束
END_CHARS = set("。！？!?）)】》」』”’…")
# 疑似缺字标记（不擅自编造内容，只标记供人工核对）
SUSPICIOUS_PATTERNS = [
    (re.compile(r"[\u4e00-\u9fff]([ \t]*□[ \t]*)[\u4e00-\u9fff]"), "方框缺字"),
    # 只统计「同一行内汉字之间连续 2 个以上水平空格」：\s 会把段落分隔
    # \n\n 也算进来（《金三角國軍血淚史》494 页实测旧规则报 38 处，全是
    # 段间换行）；改成单个空格后又会把「石炳鑫 男」「附錄二 第二章」
    # 「第2支隊 余開榮」这类人名/附录/表格的合法排版空格当断字（全书
    # 仍报 38 处，无一处真断字）。单个空格无法与合法排版区分，只把
    # 「连续 2 个以上」当作可疑断字，并在压缩空格之前统计。
    (re.compile(r"[\u4e00-\u9fff][ \t]{2,}[\u4e00-\u9fff]"), "异常空格"),
]

@dataclass
class ConvertResult:
    source: str
    output: str
    pages: int
    mode: str            # text-layer / ocr / mixed
    chars: int
    paragraphs: int
    repaired: int
    suspicious: int
    elapsed: float
    warnings: list
    layout_copy: str = ""   # 「保留原排版」保真副本路径（开关关闭时为空）

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------------------
# 文本修复与排版
# ---------------------------------------------------------------------------
def repair_text(text: str):
    """缺字漏字弥补 + 断行合并 + 形近字修正，返回 (修复文本, 修复数, 疑似数)"""
    fixed = 0
    suspicious = 0
    for wrong, right in OCR_CONFUSIONS.items():
        if wrong == right:
            continue
        n = text.count(wrong)
        if n:
            text = text.replace(wrong, right)
            fixed += n

    # 「曰」被认成「日」：古籍、医书里「《素问·疟论篇》曰：」是固定写法，
    # 前面是书名号或篇/经/传/论、后面紧跟冒号，只可能是「曰」。
    # （早先的表里有一条「曰→日」的粗规则，把整本书的「曰」全改错了。）
    yue = re.findall(r"([》〉」』篇经传论注疏纪略])\s*日([：:])", text)
    if yue:
        text = re.sub(r"([》〉」』篇经传论注疏纪略])\s*日([：:])", r"\1曰\2", text)
        fixed += len(yue)

    lines = [ln.strip() for ln in text.splitlines()]
    merged = []
    buf = ""
    for ln in lines:
        if not ln:
            if buf:
                merged.append(buf)
                buf = ""
            continue
        if not buf:
            buf = ln
            continue
        prev = buf[-1]
        # 章节标题必须独占一段：既不能把标题并进上一段，也不能把下一行
        # 并进标题（否则「第一章 开端」会变成「第一章 开端正文…」，
        # 标题被污染、按规则分章也跟着错）
        if _is_chapter_line(buf) or _is_chapter_line(ln):
            merged.append(buf)
            buf = ln
            continue
        # 短行且没有句末标点：标题、署名、图注、栏目标记、期号栏。
        # 这类行不能与下一行合并，否则杂志会读成「日映荷花别□本刊记者
        # 王耕 臧捷1998年，世界信息产业…」这种标题粘正文（实测）。
        if _is_heading_like(buf) or _is_heading_like(ln):
            merged.append(buf)
            buf = ln
            continue
        # 上一行以续接字符结尾，或既非句末也非标题，则合并
        if prev in CONTINUE_CHARS or (prev not in END_CHARS and len(ln) > 0):
            buf += ln
        else:
            merged.append(buf)
            buf = ln
    if buf:
        merged.append(buf)

    text = "\n\n".join(merged)

    # 疑似缺字：方框缺字全程可统计；「异常空格」只看汉字间连续 2 个以上
    # 的水平空格，且必须在压缩多余空格之前统计（压缩后 2 个就变 1 个了）。
    # 段落分隔 \n\n、章节标题/人名表/附录对照表里的单个空格都是原书排版，
    # 不是 OCR 断字，不计入。
    box_pat, space_pat = (p for p, _ in SUSPICIOUS_PATTERNS)
    suspicious += len(box_pat.findall(text))
    suspicious += len(space_pat.findall(text))

    # 清理重复空白、行内多余空格
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip(), fixed, suspicious


def detect_columns(blocks):
    """兼容旧接口：根据 block 横坐标分布判断分栏（新版用 layout_order_lines）"""
    if len(blocks) < 4:
        return sorted(blocks, key=lambda b: b[1])
    return layout_order_lines(blocks, width=None)


# ---------------------------------------------------------------------------
# 插图区域检测：为 EPUB 保留"原位置图片"
# ---------------------------------------------------------------------------
def detect_image_regions(img, min_band_px=160, color_thresh=25,
                         row_ratio=0.04, col_ratio=0.12, min_fill=0.25,
                         min_colors=40):
    """从扫描页图像中检测彩色插图/照片区域。

    杂志、报纸的正文是黑白高对比文字，照片/广告插图含彩色像素。
    用「彩色像素的行投影」找连续彩图带，再在带内用列投影定左右边界。
    返回 [(x0, y0, x1, y1), ...]，坐标与输入 img 同源（像素）。

    img: numpy HxWx3 (uint8)
    """
    try:
        import numpy as np
    except ImportError:
        return []
    if img is None or getattr(img, "ndim", 0) != 3 or img.shape[2] < 3:
        return []
    a = img[:, :, :3].astype(np.int16)
    spread = a.max(axis=2) - a.min(axis=2)
    color = spread > color_thresh
    h, w = color.shape
    rp = color.sum(axis=1)
    bands = []
    s = None
    for y in range(h):
        hot = rp[y] > w * row_ratio
        if hot and s is None:
            s = y
        elif not hot and s is not None:
            if y - s >= min_band_px:
                bands.append((s, y))
            s = None
    if s is not None and h - s >= min_band_px:
        bands.append((s, h))

    regions = []
    for y0, y1 in bands:
        cp = color[y0:y1].sum(axis=0)
        need = (y1 - y0) * col_ratio
        xs = np.where(cp > need)[0]
        if len(xs) < w * 0.05:
            continue
        # 带内可能有左右多块图，按列投影间隙切分
        segs = []
        cs = None
        colhot = cp > need
        for x in range(w):
            if colhot[x] and cs is None:
                cs = x
            elif not colhot[x] and cs is not None:
                if x - cs >= w * 0.06:
                    segs.append((cs, x))
                cs = None
        if cs is not None and w - cs >= w * 0.06:
            segs.append((cs, w))
        if not segs:
            segs = [(int(xs.min()), int(xs.max()) + 1)]
        # 同一彩图带内，间隔很小的段合并为一张完整插图
        # （横幅照片中灰白建筑区域彩色像素少，会被误切成多段）
        merged = []
        for seg in segs:
            if merged and seg[0] - merged[-1][1] < w * 0.10:
                merged[-1] = (merged[-1][0], max(merged[-1][1], seg[1]))
            else:
                merged.append(seg)
        for x0, x1 in merged:
            if x1 - x0 >= w * 0.05:
                # 填充率过滤：彩色标题/logo 填充率低（零散文字），
                # 真正照片/插图是大面积连续色块，填充率高。
                sub = color[y0:y1, int(x0):int(x1)]
                fill = float(sub.mean()) if sub.size else 0.0
                if fill < min_fill:
                    continue
                # 颜色多样性：真正的照片/插图颜色层次丰富；
                # 大号彩色标题字虽有彩色，但独立颜色数很少 → 排除。
                tile = img[int(y0):int(y1), int(x0):int(x1), :3]
                if tile.size:
                    small = tile[::max(1, tile.shape[0]//80), ::max(1, tile.shape[1]//80)]
                    q = (small.astype(np.int16) // 32).reshape(-1, 3)
                    ncol = len(np.unique(q.view([('', np.uint8)] * 3).ravel()))
                    # 小格灰度方差：真照片各局部明暗不同（纹理丰富），
                    # 纯色标题字各格颜色一致（方差低）。
                    g = small.mean(axis=2)
                    gs = 10
                    gh2, gw2 = g.shape
                    means = []
                    for r in range(gs):
                        for col in range(gs):
                            ya, yb = r*gh2//gs, (r+1)*gh2//gs
                            xa, xb = col*gw2//gs, (col+1)*gw2//gs
                            if yb > ya and xb > xa:
                                means.append(g[ya:yb, xa:xb].mean())
                    tvar = float(np.std(means)) if means else 0
                    # 大面积纯色块（示意图、纯色封面、色块插图）颜色单一、
                    # 方差低，但填充率极高且占页面积大，同样应保留。
                    big_flat = (fill >= 0.9
                                and (x1 - x0) * (y1 - y0) >= 0.04 * w * h)
                    if (ncol >= min_colors and tvar >= 12) or big_flat:
                        # 细长横条（宽高比 >=5 且高度不到页高 10%）几乎都是彩色
                        # 大标题艺术字或版面色带，裁出来就是一条拉长的字，放进
                        # 书里像把标题又印了一遍。真正的横幅照片没这么扁。
                        bw, bh = x1 - x0, y1 - y0
                        if bw >= bh * 5 and bh < h * 0.10:
                            continue
                        regions.append((int(x0), int(y0), int(x1), int(y1)))
    regions.sort(key=lambda r: (r[1], r[0]))
    return regions


def crop_image_region(img, box, max_px=1400):
    """从页面图像裁出插图区域，返回 PNG 字节；过大则等比缩小。"""
    import io
    from PIL import Image
    x0, y0, x1, y1 = box
    x0 = max(0, x0); y0 = max(0, y0)
    x1 = min(img.shape[1], x1); y1 = min(img.shape[0], y1)
    if x1 <= x0 or y1 <= y0:
        return None
    im = Image.fromarray(img[y0:y1, x0:x1])
    if max(im.size) > max_px:
        im.thumbnail((max_px, max_px), Image.LANCZOS)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _marker_variants(stems):
    """图片 stem -> 可能混进导出文稿的「原文件名标记」全集。"""
    out = set()
    for s in (stems or []):
        s = str(s or "").strip()
        if not s:
            continue
        out.add(s.lower())
        for ext in (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif",
                    ".tiff", ".gif", ".heic", ".avif"):
            out.add((s + ext).lower())
        out.add((s + "合并").lower())
    return out


def strip_image_name_markers(text, stems=None):
    """删掉图片来源导出文稿里孤立成行的原文件名标记。

    用户 2026-12-25 明确要求：导入多张照片导出文字后不要再出现 001、002、
    003、004 这类每张图片的原文件名。只删「整行恰好等于某个输入图片名」的
    行（含 001.jpg、01 001、001合并 三种派生写法）；正文里其它数字、章节
    编号与书名一律保留。stems 为空时原样返回，普通电子书完全不受影响。
    """
    variants = _marker_variants(stems)
    if not variants:
        return text
    out = []
    for line in str(text or "").split("\n"):
        s = line.strip()
        low = s.lower()
        hit = low in variants
        if not hit:
            m = re.match(r"^\s*\d{1,4}\s+(.+?)\s*$", s)
            if m and m.group(1).lower() in variants:
                hit = True
        if not hit:
            out.append(line)
    return "\n".join(out)


def _image_ocr_elements(text, lines, cboxes, img, key_prefix="img"):
    """把 read_image 的文字与检测到的彩色插图按纵坐标交织成图文元素流。

    文字逐行沿用识别原文（不换排序口径，斜拍书页行序修复等成果不受影响）；
    插图用 crop_image_region 从**原图**裁出 PNG，按其 y 中心插到对应文字行
    之前，因此导出文稿里插图回到原文位置。返回
    [("text", 行文本), ("img", (key, png_bytes)), ...]，与 rtf_to_elements
    的元素口径一致，可直接交给 export_text_to 写出带图版本。
    """
    rows = [l for l in str(text or "").split("\n") if l.strip()]
    ys = []
    for ln in sorted(lines or [], key=lambda L: ((float(L[1]) + float(L[3])) / 2.0,
                                                 float(L[0]))):
        ys.append((float(ln[1]) + float(ln[3])) / 2.0)
    imgs = []
    for i, box in enumerate(sorted(cboxes or [], key=lambda b: (float(b[1]), float(b[0])))):
        try:
            data = crop_image_region(img, box)
        except Exception:
            data = None
        if data:
            imgs.append(((float(box[1]) + float(box[3])) / 2.0,
                         ("%s%d" % (key_prefix, i + 1), data)))
    if not imgs:
        return [("text", r) for r in rows]
    out, k = [], 0
    for idx, row in enumerate(rows):
        y = ys[idx] if idx < len(ys) else (ys[-1] if ys else float("inf"))
        while k < len(imgs) and imgs[k][0] <= y:
            out.append(("img", imgs[k][1]))
            k += 1
        out.append(("text", row))
    while k < len(imgs):
        out.append(("img", imgs[k][1]))
        k += 1
    return out


def _crop_figure_jpeg(img, box, max_w=680, quality=66):
    """从扫描页裁出插图并存成 JPEG，返回字节。

    扫描页上的照片/广告都是位图，存 PNG 一张就两三百 KB，整本几十兆，
    苹果图书翻页时解码大图会明显卡；JPEG 质量 66 在手机屏上看不出差别。
    """
    import io
    from PIL import Image
    x0, y0, x1, y1 = [int(v) for v in box]
    x0 = max(0, x0); y0 = max(0, y0)
    x1 = min(img.shape[1], x1); y1 = min(img.shape[0], y1)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    im = Image.fromarray(img[y0:y1, x0:x1]).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, max(1, int(im.height * max_w / im.width))),
                       Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 版面分析：消除串栏/串版，按真实阅读顺序输出
# ---------------------------------------------------------------------------
def _looks_like_false_columns(lines, starts, w, full_width_ratio=0.62):
    """判断 x0 聚类出的多个「栏起点」是否其实来自通栏行或同行碎片。

    真实分栏时，栏内正文行的右边缘不会越过下一栏起点；若存在「非通栏」
    的行左边缘在起点左侧、右边缘却越过起点，说明这些起点只是同一行内的
    不同缩进/碎片，按它们分栏会把一行拆到两栏里（串栏）。通栏标题、
    跨栏图片本就允许跨越所有起点，不计入。
    """
    band = w * 0.02
    for ln in lines:
        if ln[2] - ln[0] > w * full_width_ratio:
            continue
        for s in starts[1:]:
            if ln[0] < s - band and ln[2] > s + band:
                return True
    return False


def _find_column_gaps(lines, width, min_gap_ratio=0.02, valley_ratio=0.42):
    """
    用 X 轴覆盖投影找栏间隙，返回间隙区间列表 [(x0,x1), ...]。
    同时支持稀疏（双栏，间隙零覆盖）和密集（三栏，间隙为局部低谷）版面：
      - 先找低覆盖连续段（稀疏版面的间隙）
      - 再找局部低谷（值 < 邻近窗口峰值 * valley_ratio，且宽度足够）
    """
    xs = [ln[2] for ln in lines] + [ln[0] for ln in lines]
    w = width or (max(xs) - min(xs) + 1)
    bins = 140
    bw = max(1.0, w / bins)
    occ = [0.0] * bins
    for ln in lines:
        x0, x1 = ln[0], ln[2]
        a = max(0, int(x0 / bw))
        b = min(bins - 1, int(x1 / bw))
        for i in range(a, b + 1):
            occ[i] += 1.0

    gaps = []
    # --- 策略0：行左边缘(x0)聚类 —— 多栏版面的左边缘高度一致，最可靠 ---
    # 正文行的 x0 会在每栏起点形成密集峰值（如 100/700/1300/1900/2600）
    x0_hist = {}
    for ln in lines:
        if ln[3] - ln[1] > 0:  # 有效行
            key = int(ln[0] / (w * 0.012))  # 桶宽约1.2%页宽
            x0_hist[key] = x0_hist.get(key, 0) + 1
    # 找显著峰值桶（行数 >= 总量的4%）
    peak_thr = max(2, len(lines) * 0.04)
    peaks = sorted(k for k, v in x0_hist.items() if v >= peak_thr)
    # 合并相邻桶
    merged_peaks = []
    for k in peaks:
        if merged_peaks and k - merged_peaks[-1][-1] <= 2:
            merged_peaks[-1].append(k)
        else:
            merged_peaks.append([k])
    starts = [sum(g) / len(g) * (w * 0.012) for g in merged_peaks]
    # 报纸/杂志常排 4~5 栏，栏间距仅约页宽 10%~14%，
    # 原来的 15% 阈值会把中间几栏合并。这里降到 10%，仍远大于缩进。
    starts = [s for s in starts if s < w * 0.95]
    filtered = []
    for s in starts:
        if not filtered or s - filtered[-1] > w * 0.10:
            filtered.append(s)
    starts = filtered
    if len(starts) >= 2 and not _looks_like_false_columns(lines, starts, w):
        # 栏间隙 = 相邻起点中点附近的边界
        band = w * 0.012
        for i in range(len(starts) - 1):
            # 栏间隙位于“下一栏起点”之前，而不是两个起点中点。
            # 用中点会把上一栏正文拦腰截断（多栏杂志里每栏宽度≈起点间距）。
            boundary = starts[i + 1] - band
            gaps.append((boundary - band, boundary + band))
        # 左边界
        if starts[0] > w * 0.04:
            gaps.append((0, starts[0] - band))
        # 右边界不强行加间隙：多栏时最后一栏可能很宽，
        # 用 starts[-1]+固定比例会把正文误切到“页外”。
        gaps.sort()
        return gaps

    # --- 策略A：绝对低覆盖段（稀疏版面）---
    low_thr = max(1.0, len(lines) * 0.05)
    s = None
    for i, v in enumerate(occ):
        if v <= low_thr and s is None:
            s = i
        if v > low_thr and s is not None:
            if (i - s) * bw >= w * min_gap_ratio:
                gaps.append((s * bw, i * bw))
            s = None
    if s is not None and (bins - s) * bw >= w * min_gap_ratio:
        gaps.append((s * bw, bins * bw))

    # --- 策略B：局部低谷（密集多栏版面）---
    peak = max(occ) if occ else 0
    win = 6  # 左右各看6格(~130px)的峰值
    valley_thr = peak * valley_ratio
    s = None
    for i in range(bins):
        l = max(0, i - win)
        r = min(bins, i + win + 1)
        local_peak = max(occ[l:r]) if r > l else 0
        is_valley = occ[i] <= valley_thr and local_peak >= peak * 0.45
        # 排除页面边缘
        if i * bw < w * 0.03 or i * bw > w * 0.97:
            is_valley = False
        if is_valley and s is None:
            s = i
        if not is_valley and s is not None:
            # 放宽：局部低谷即便只有1格宽也是有效分界线（密集三栏）
            if i > 0 and (i - s) >= 1:
                gaps.append((s * bw, i * bw))
            s = None
    if s is not None and s < bins - 1:
        gaps.append((s * bw, min(bins, s + 1) * bw))

    # 合并重叠间隙，按位置排序
    gaps.sort()
    merged = []
    for g in gaps:
        if merged and g[0] <= merged[-1][1] + bw:
            merged[-1] = (merged[-1][0], max(merged[-1][1], g[1]))
        else:
            merged.append(g)
    # 合并后宽度太小的单点间隙（密集三栏的窄低谷），单独作为分界线保留
    # 只要它确实是局部低谷（两侧有高覆盖正文），就有效
    final = []
    for g in merged:
        gw = g[1] - g[0]
        if gw >= w * min_gap_ratio:
            final.append(g)
        else:
            gi = int(((g[0] + g[1]) / 2) / bw)
            if 0 <= gi < bins:
                l = max(0, gi - win)
                r = min(bins, gi + win + 1)
                if max(occ[l:r]) >= peak * 0.45 and occ[gi] <= peak * valley_ratio:
                    final.append(g)   # 窄但真实的分界线
    return final


def _join_fragments(parts):
    """拼接同一视觉行的 OCR 碎片。

    相邻两片若都是 ASCII 字母/数字收尾与开头，补一个空格，避免 OCR 把
    "Hello" + "world" 直接粘成 "Helloworld"；中文之间、中英之间保持原样，
    不插入多余空格。
    """
    out = ""
    for raw in parts:
        t = (raw or "").strip()
        if not t:
            continue
        if out:
            a, b = out[-1], t[0]
            if (a.isascii() and b.isascii() and not a.isspace() and
                    not b.isspace() and (a.isalnum() or b.isalnum())):
                out += " "
        out += t
    return out


def _merge_visual_lines(lines, y_tol, max_x_gap):
    """单栏/无分栏时，把同一视觉行中 X 上相邻的 OCR 碎片拼成一行。

    只合并 X 上紧邻的碎片（间距 <= max_x_gap），避免把「误判为单栏」的
    左右栏同一 Y 的两段文字拼到一行造成串栏。排序仍按 (Y, X)。
    """
    col = sorted(lines, key=lambda l: (l[1], l[0]))
    out, buf, last_y = [], [], None

    def flush():
        if buf:
            buf.sort(key=lambda l: l[0])
            out.append(_join_fragments([b[4] for b in buf]))

    for ln in col:
        cy = (ln[1] + ln[3]) / 2
        if (last_y is not None and abs(cy - last_y) <= y_tol and buf and
                ln[0] - buf[-1][2] <= max_x_gap):
            buf.append(ln)
        else:
            flush()
            buf, last_y = [ln], cy
    flush()
    return out


def _line_center(ln):
    return (ln[0] + ln[2]) / 2


def _split_line_at_gaps(ln, bounds, gaps, med_h=None):
    """把一个跨栏的 OCR 文本框按栏边界切开，避免两栏文字被拼成一行。

    报纸/杂志的 OCR 检测框有时会同时罩住相邻两栏的文字。原样输出会把
    两栏内容接到一起（串栏）。这里按各栏内的可见宽度比例切分文本。
    真正通栏的标题/图片由调用方提前识别，不进入此函数。

    med_h 给出时，行高明显大于正文（标题、大字）的行一律不切：
    标题本身是完整语义单元，按字符切开会变成「第一章 双栏排」「版测试」，
    读屏与导出都会前后错位（实测三栏/双栏样本必现）。
    """
    x0, y0, x1, y1, text = ln
    if med_h and (float(y1) - float(y0)) > med_h * 1.25:
        return [ln]
    total = max(1.0, x1 - x0)
    crossed = False
    for g0, g1 in gaps:
        overlap = min(x1, g1) - max(x0, g0)
        if overlap > max(3.0, total * 0.03):
            crossed = True
            break
    if not crossed:
        return [ln]

    segs = []
    for i, (b0, b1) in enumerate(bounds):
        a, b = max(x0, b0), min(x1, b1)
        if b - a > max(8.0, total * 0.08):
            segs.append((a, b, i))
    if len(segs) <= 1:
        return [ln]

    chars = list(text.strip())
    n = len(chars)
    if n < 4:
        return [ln]
    out = []
    used = 0
    for k, (a, b, i) in enumerate(segs):
        if k == len(segs) - 1:
            part = "".join(chars[used:])
        else:
            cnt = max(1, round(n * (b - a) / total))
            cnt = min(cnt, n - used - (len(segs) - k - 1))
            part = "".join(chars[used:used + cnt])
            used += cnt
        if part.strip():
            out.append((a, y0, b, y1, part.strip()))
    return out if len(out) >= 2 else [ln]


def _is_vertical_layout(lines):
    """判断本页是否为竖排版式（繁体中文书籍 / 中文古籍）。

    依据「中文字符」加权的文本框形状：竖排列框是「细高」的（h > w），
    横排行框是「扁宽」的（w 明显大于 h）。竖排页上常有页眉、页码、
    英文图注等横排元素，但它们不含中文——只统计 CJK 字符可完全
    排除这类干扰。判定：横向中文占比 < 35%（且中文不少于 8 字）。
    近方形框（单字、标点）按竖向统计——竖排页的单字列、页码都是
    近方形；横排页里近方形中文框极少，不影响判定。
    """
    def cjk(s):
        return sum(1 for c in str(s) if 0x2E80 <= ord(c) <= 0x9FFF
                   or 0x3000 <= ord(c) <= 0x303F or 0xFF00 <= ord(c) <= 0xFFEF)

    if not lines:
        return False
    v_chars = h_chars = 0
    for ln in lines:
        try:
            x0, y0, x1, y1 = float(ln[0]), float(ln[1]), float(ln[2]), float(ln[3])
            text = ln[4]
        except Exception:
            continue
        n = cjk(text)
        if n <= 0:
            continue
        w = x1 - x0
        h = y1 - y0
        if w > h * 1.6:
            h_chars += n
        else:
            v_chars += n
    total = v_chars + h_chars
    return total >= 8 and h_chars / float(total) < 0.35


def layout_order_vertical(lines, width=None, images=None, return_elements=False):
    """竖排页版面排序：列从右到左，列内从上到下。

    竖排书（繁体中文、古籍）的阅读方向与传统横排相反：
      - 整页由若干竖列组成，第一列在最右侧，依次向左；
      - 每列内文字自上而下连续阅读。
    OCR 的每个竖排检测框天然对应一列中的一段（框内文字已是
    自上而下的正确顺序），因此只需：
      1. 按 x 坐标把框聚成竖列；
      2. 列内按 y 排序，y 紧邻的竖排段拼接为连续文本，间隔大则分段；
      3. 列按 x 从右到左输出。
    少量横排元素（页眉、英文图注、页码）按 x 位置归入最近列、
    在列内按 y 独立成行——朗读时它出现在与其版面位置对应的段落附近。
    images: 插图区域 [(x0,y0,x1,y1[,key]), ...]，同样归列、按 y 插入。
    返回格式与 layout_order_lines 完全一致。
    """
    if not lines:
        if images and return_elements:
            ims = sorted(images, key=lambda b: (float(b[1]), float(b[0])))
            return [("img", b) for b in ims]
        return []
    all_x = [ln[2] for ln in lines] + [ln[0] for ln in lines]
    all_y = [ln[3] for ln in lines] + [ln[1] for ln in lines]
    w = width or (max(all_x) - min(all_x) + 1)
    h = max(all_y) - min(all_y) + 1

    # 页眉/页脚窄行过滤（与横排分支同标准，避免页码混入正文流）
    body = []
    for ln in lines:
        x0, y0, x1, y1, text = ln
        t = text.strip()
        tiny = (y1 - y0) < h * 0.012
        if ((y0 < h * 0.02 or y0 > h * 0.965) and tiny and len(t) <= 6):
            continue
        body.append(ln)
    if not body:
        body = lines

    # 竖排字宽（列宽）中位数：列内拼接与列间判定的基准
    vw = sorted(float(ln[2]) - float(ln[0]) for ln in body
                if float(ln[3]) - float(ln[1]) > (float(ln[2]) - float(ln[0])))
    med_vw = vw[len(vw) // 2] if vw else w * 0.02

    # --- 1. 聚列 ---
    # 正文竖列 = 「细高且不宽」的框：x 对齐良好、y 必然错开，先单独聚列。
    # 大框（竖排标题、整页图）若作为列代表会「吞并」它横跨的所有列，
    # 因此大元素与横排元素不参与列代表，事后按 x 重叠归入最近的列。
    # 通栏大元素（覆盖近半页）按 y 前置/后置，与横排分支的通栏图同规则。
    def _box(e):
        b = e[4][:4]   # e = (x0, cx, cy, kind, item)
        return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))

    elems = []  # (x0, cx, cy, kind, item)
    for ln in body:
        b = (float(ln[0]), float(ln[1]), float(ln[2]), float(ln[3]))
        elems.append((b[0], (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0, "text", ln))
    if images:
        for box in images:
            b = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
            elems.append((b[0], (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0, "img", box))
    elems.sort(key=lambda e: e[0])

    def _is_column_item(b):
        bw, bh = b[2] - b[0], b[3] - b[1]
        return bh > bw and bw <= med_vw * 2.5

    def _same_col(ca, cb):
        ax0, ay0, ax1, ay1 = ca
        bx0, by0, bx1, by1 = cb
        ov = min(ax1, bx1) - max(ax0, bx0)
        min_w = min(ax1 - ax0, bx1 - bx0)
        if min_w <= 0:
            return False
        y_ov = min(ay1, by1) - max(ay0, by0)
        min_h = min(ay1 - ay0, by1 - by0)
        if min_h > 0 and y_ov > 0.6 * min_h:
            return ov > 0.8 * min_w      # 同一水平位置：近乎完全重叠才算同列
        return ov > 0.25 * min_w         # 上下错开：宽松重叠即可

    body_top = min((b[1] for e in elems for b in [_box(e)]), default=0)
    body_bottom = max((b[3] for e in elems for b in [_box(e)]), default=h)
    body_range = max(1.0, body_bottom - body_top)

    top_items, bottom_items = [], []   # 通栏大元素：页顶 / 页底前置后置
    col_elems = []                     # 参与聚列的竖排窄框
    others = []                        # 大框与横排元素：事后归列
    for e in elems:
        b = _box(e)
        bw = b[2] - b[0]
        big = bw > w * 0.45 or (b[3] - b[1]) > h * 0.55
        if big:
            by = (b[1] + b[3]) / 2.0
            if by <= body_top + body_range * 0.15:
                top_items.append(e)
            elif by >= body_bottom - body_range * 0.15:
                bottom_items.append(e)
            else:
                others.append(e)       # 中部大元素仍归列（按 y 插入列流）
        elif _is_column_item(b):
            col_elems.append(e)
        else:
            others.append(e)

    cols = []  # 每列 {"rep": 最近窄框的 x 区间, "items": [...]}
    for e in col_elems:
        b = _box(e)
        placed = None
        for c in reversed(cols[-4:]):   # 只回看最近几列（已按 x0 排序）
            if _same_col(c["rep"], b):
                placed = c
                break
        if placed:
            placed["items"].append(e)
            placed["rep"] = b           # 列位置跟踪：窄框间 x 一致，漂移可忽略
        else:
            cols.append({"rep": b, "items": [e]})

    # 横排元素 / 大元素：归入 x 重叠最大的列；与任何列都不重叠则独立成列
    for e in others:
        b = _box(e)
        best, best_ov = None, 0.0
        for c in cols:
            ov = min(c["rep"][2], b[2]) - max(c["rep"][0], b[0])
            if ov > best_ov:
                best, best_ov = c, ov
        if best is not None:
            best["items"].append(e)
        else:
            cols.append({"rep": b, "items": [e]})

    # --- 2. 列内按 y 排序；竖排段 y 紧邻则拼接，间隔大则分段 ---
    # 同列内两个竖排段 y 间隔小于 1.8 倍字宽（字高≈字宽）视为同段连续；
    # 拼接要求前后两个框都是竖排细高框，横排元素（图注/页眉）独立成行。
    join_gap = med_vw * 1.8

    def _is_vertical_box(it):
        return (float(it[3]) - float(it[1])) > (float(it[2]) - float(it[0]))

    def _flush():
        nonlocal buf
        if buf:
            joined = "".join(b[4] for b in buf)
            if joined.strip():
                result.append(joined if not return_elements else ("text", joined))
        buf = []

    result = []
    top_items.sort(key=lambda e: e[2])
    for e in top_items:
        if e[3] == "text":
            if e[4][4].strip():
                result.append(e[4][4] if not return_elements else ("text", e[4][4]))
        elif return_elements:
            result.append(("img", e[4]))
    for c in sorted(cols, key=lambda c: -c["rep"][0]):  # 右列在前
        members = sorted(c["items"], key=lambda e: (e[2], e[1]))
        buf = []       # 当前拼接中的连续文本段
        buf_y1 = None
        for x0, cx, cy, kind, item in members:
            if kind != "text":
                _flush()               # 图片：先吐出已积累文本
                if return_elements:
                    result.append(("img", item))
                continue
            ix0, iy0, ix1, iy1 = (float(item[0]), float(item[1]),
                                  float(item[2]), float(item[3]))
            y_gap = (iy0 - buf_y1) if buf_y1 is not None else 1e9
            if (buf and y_gap <= join_gap and _is_vertical_box(item)
                    and _is_vertical_box(buf[-1])):
                buf.append(item)       # 竖排连续段：直接续接
                buf_y1 = iy1
                continue
            _flush()
            buf, buf_y1 = [item], iy1
        _flush()
    bottom_items.sort(key=lambda e: e[2])
    for e in bottom_items:
        if e[3] == "text":
            if e[4][4].strip():
                result.append(e[4][4] if not return_elements else ("text", e[4][4]))
        elif return_elements:
            result.append(("img", e[4]))
    return result


def _cluster_1d(values, max_gap):
    """把一维坐标聚成簇，返回每簇 [min, max, center]。"""
    values = list(values)
    if not values:
        return []
    vals = sorted(float(v) for v in values)
    groups = [[vals[0], vals[0]]]
    for v in vals[1:]:
        if v - groups[-1][1] <= max_gap:
            groups[-1][1] = v
        else:
            groups.append([v, v])
    return [[g[0], g[1], (g[0] + g[1]) / 2.0] for g in groups]


def _raster_table_regions(img):
    """从扫描页位图里找有线框的表格，返回 [(x0,y0,x1,y1,row_count,col_count)]。

    只对「横竖线都明显」的表格下手，避免把正文段落或插图误判成表格；
    无框线表格仍由原有版面排序按行输出，不会丢字。
    """
    try:
        import cv2
        import numpy as np
    except Exception:
        return []
    try:
        h, w = img.shape[:2]
        if h < 200 or w < 200:
            return []
        gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY) if img.ndim == 3 else img
        bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
        # 长核开运算：只有真正贯通的表格线能保留，中文笔画的横竖笔
        # （一个字的长度）会被抹掉，避免把正文行误当成表格线。
        hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, w // 16), 1))
        vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(40, h // 16)))
        hor = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
        ver = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)
        # 候选线阈值按页宽/页高的比例设，不按整页 28% 卡死，
        # 否则占页高不到三成的小表格永远漏检。
        hrows = _cluster_1d(np.where(hor.sum(axis=1) > max(w * 0.18, 150))[0], 4)
        vcols = _cluster_1d(np.where(ver.sum(axis=0) > max(h * 0.03, 80))[0], 4)
        if len(hrows) < 3 or len(vcols) < 3:
            return []
        # 只保留彼此真正相交的线（长横线 / 长竖线可能来自不同区域）
        def _linked_h(g):
            y = int(g[2])
            return sum(1 for c in vcols
                       if np.any(bw[max(0, y - 2):min(h, y + 3),
                                    max(0, int(c[2]) - 2):min(w, int(c[2]) + 3)])
                       ) >= max(2, len(vcols) // 2)
        def _linked_v(g):
            x = int(g[2])
            return sum(1 for r in hrows
                       if np.any(bw[max(0, int(r[2]) - 2):min(h, int(r[2]) + 3),
                                    max(0, x - 2):min(w, x + 3)])
                       ) >= max(2, len(hrows) // 2)
        hrows = [g for g in hrows if _linked_h(g)]
        vcols = [g for g in vcols if _linked_v(g)]
        if len(hrows) < 3 or len(vcols) < 3:
            return []
        x0, x1 = vcols[0][2], vcols[-1][2]
        y0, y1 = hrows[0][2], hrows[-1][2]
        if x1 - x0 < w * 0.18 or y1 - y0 < h * 0.08:
            return []
        if x1 - x0 > w * 0.85 or y1 - y0 > h * 0.55:
            return []
        if (x1 - x0) * (y1 - y0) < w * h * 0.025:
            return []
        # 线必须在候选区域内真正贯通，防止把多栏正文的竖边误当表格线
        ya, yb = int(y0), min(h, int(y1) + 1)
        xa, xb = int(x0), min(w, int(x1) + 1)
        vgood = [g for g in vcols if xa <= g[2] <= xb
                 and np.count_nonzero(ver[ya:yb, max(0, int(g[2]) - 1):
                                          min(w, int(g[2]) + 2)].max(axis=1))
                 >= (yb - ya) * 0.45]
        hgood = [g for g in hrows if ya <= g[2] <= yb
                 and np.count_nonzero(hor[max(0, int(g[2]) - 1):
                                          min(h, int(g[2]) + 2), xa:xb].max(axis=0))
                 >= (xb - xa) * 0.45]
        if len(vgood) < 3 or len(hgood) < 3:
            return []
        return [(float(vgood[0][2]), float(hgood[0][2]),
                 float(vgood[-1][2]), float(hgood[-1][2]),
                 len(hgood) - 1, len(vgood) - 1)]
    except Exception:
        return []


def detect_page_tables(page, scale=1.0, img=None):
    """取页面表格结构：矢量 / 文字层用 PyMuPDF；纯扫描页用线框检测。

    返回 [{bbox:(x0,y0,x1,y1), cells:[[(x0,y0,x1,y1),...],... ],
           rows, cols, extract:[[str,...],...]}]，坐标与 OCR 行一致。
    """
    out = []
    try:
        words_raw = page.get_text("words") or []
    except Exception:
        words_raw = []
    try:
        found = page.find_tables()
        for tb in (found.tables or []):
            x0, y0, x1, y1 = [float(v) * scale for v in tb.bbox]
            rows = getattr(tb, "row_count", 0) or 0
            cols = getattr(tb, "col_count", 0) or 0
            flat = list(tb.cells or [])
            # PyMuPDF 的 Table.cells 是「行优先的一维 Rect 列表」，不是嵌套列表
            if cols > 0 and len(flat) >= rows * cols:
                cells = [[tuple(float(v) * scale for v in flat[r * cols + c])
                          for c in range(cols)] for r in range(rows)]
            else:
                cells = []
            if not cells:
                continue
            try:
                extract = [[str(c or "") for c in row] for row in (tb.extract() or [])]
            except Exception:
                extract = []
            # 词级坐标：上层传进来的是文本「块」，一块可能横跨多个单元格，
            # 只按块归格会把整行塞进第一格并重复补出第二格（实测）。
            b0, b1, b2, b3 = [float(v) for v in tb.bbox]
            tw = []
            for w in words_raw:
                try:
                    wx0, wy0, wx1, wy1, wt = w[0], w[1], w[2], w[3], w[4]
                except Exception:
                    continue
                cw = (float(wx0) + float(wx1)) / 2.0
                ch = (float(wy0) + float(wy1)) / 2.0
                if b0 - 2 <= cw <= b2 + 2 and b1 - 2 <= ch <= b3 + 2:
                    tw.append((float(wx0) * scale, float(wy0) * scale,
                               float(wx1) * scale, float(wy1) * scale, str(wt)))
            out.append({"bbox": (x0, y0, x1, y1), "cells": cells,
                        "rows": rows, "cols": cols, "extract": extract,
                        "words": tw})
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:1256")
    if img is not None:
        for x0, y0, x1, y1, rows, cols in _raster_table_regions(img):
            # 与 PyMuPDF 已识别表格重叠则跳过，避免重复输出
            if any(min(x1, t["bbox"][2]) - max(x0, t["bbox"][0]) > (x1 - x0) * 0.4
                   and min(y1, t["bbox"][3]) - max(y0, t["bbox"][1]) > (y1 - y0) * 0.4
                   for t in out):
                continue
            cw = (x1 - x0) / float(cols)
            ch = (y1 - y0) / float(rows)
            cells = [[(x0 + c * cw, y0 + r * ch, x0 + (c + 1) * cw, y0 + (r + 1) * ch)
                      for c in range(cols)] for r in range(rows)]
            out.append({"bbox": (x0, y0, x1, y1), "cells": cells,
                        "rows": rows, "cols": cols, "extract": []})
    return out


def _table_lines_to_text(lines, table):
    """把表格内文字按单元格、再按行还原为可朗读文本。

    优先用词级坐标（table["words"]）：上层给的文本行是「块」，一个块常
    横跨相邻两格，只按块归格会出现「T11 T12，T12」这种重复与缺行。
    没有词级数据时（纯扫描页 OCR）回落到行级归格。
    """
    cells = table.get("cells") or []
    if not cells:
        return ""
    grid = [["" for _ in row] for row in cells]
    words = table.get("words") or []
    if words:
        buckets = [[[] for _ in row] for row in cells]
        for wx0, wy0, wx1, wy1, wtxt in words:
            cx = (float(wx0) + float(wx1)) / 2.0
            cy = (float(wy0) + float(wy1)) / 2.0
            hit = False
            for r, row in enumerate(cells):
                for c, rect in enumerate(row):
                    if (rect[0] - 3 <= cx <= rect[2] + 3
                            and rect[1] - 3 <= cy <= rect[3] + 3):
                        buckets[r][c].append((float(wy0), float(wx0), wtxt))
                        hit = True
                        break
                if hit:
                    break
        for r, row in enumerate(cells):
            for c in range(len(row)):
                items = sorted(buckets[r][c])
                if items:
                    grid[r][c] = _join_fragments([t for _, _, t in items])
    else:
        # 行级兜底（OCR）：按中心点归入单元格；同一格多行按阅读顺序拼接
        for ln in lines:
            cx = (float(ln[0]) + float(ln[2])) / 2.0
            cy = (float(ln[1]) + float(ln[3])) / 2.0
            for r, row in enumerate(cells):
                placed = False
                for c, rect in enumerate(row):
                    if (rect[0] - 3 <= cx <= rect[2] + 3
                            and rect[1] - 3 <= cy <= rect[3] + 3):
                        part = str(ln[4]).strip()
                        if part:
                            grid[r][c] = (grid[r][c] + " " + part).strip()
                        placed = True
                        break
                if placed:
                    break
    # OCR 没读到内容的格子再补文字层提取值，避免同一格重复两遍
    for r, row in enumerate(table.get("extract") or []):
        for c, val in enumerate(row):
            if r < len(grid) and c < len(grid[r]) and not grid[r][c] and str(val or "").strip():
                grid[r][c] = " ".join(str(val).split())
    rows = []
    for r, row in enumerate(grid):
        vals = [v for v in row if v.strip()]
        if vals:
            rows.append("第%d行：%s。" % (r + 1, "，".join(vals)))
    if not rows:
        return ""
    return "表格开始，共%d行%d列。\n%s\n表格结束。" % (
        len(grid), max((len(r) for r in grid), default=0), "\n".join(rows))


def _split_horizontal_bands(lines, width, med_h, h):
    """按横贯整页的大垂直空白把页面切成「通栏段」：先分段，段内再聚栏。

    有些页面上半部单栏、下半部双栏（或反之），整页一次性找栏间隙必然
    串栏。只有各段的栏数不同才启用分段，避免把普通段落间距切成碎段。

    关键：空白必须**横贯整页**才算分带。旧实现只看相邻两行的纵向间距，
    双栏页左右栏段落疏密不同（左栏三段、右栏两段），左栏行与右栏下一行
    之间就会出现「假空白」，把连续的双栏页切成上下两段；段内只剩两三行
    便退化按 y 横排，左栏后半段被排到右栏之后（实测双栏带表格样本必现）。
    """
    items = sorted(lines, key=lambda ln: (float(ln[1]), float(ln[3])))
    # 1. 把所有行的纵向占用区间合并成「有内容的 y 区间」
    spans = []
    for ln in items:
        try:
            y0, y1 = float(ln[1]), float(ln[3])
        except Exception:
            continue
        if y1 < y0:
            y0, y1 = y1, y0
        spans.append((y0, y1))
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + med_h * 0.8:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    # 2. 相邻内容区间之间的空隙足够大，且横贯整页 → 分带
    thr = max(med_h * 3.2, h * 0.035)
    cuts = []
    for k in range(len(merged) - 1):
        if merged[k + 1][0] - merged[k][1] >= thr:
            cuts.append((merged[k][1] + merged[k + 1][0]) / 2.0)
    if not cuts:
        return []
    bands = [[] for _ in range(len(cuts) + 1)]
    for ln in items:
        cy = (float(ln[1]) + float(ln[3])) / 2.0
        idx = sum(1 for c in cuts if cy > c)
        bands[idx].append(ln)
    bands = [b for b in bands if b]
    if len(bands) < 2 or max(len(b) for b in bands) < 2:
        return []
    sigs = []
    for band in bands:
        gaps = [g for g in _find_column_gaps(band, width)
                if g[1] - g[0] >= width * 0.012
                and g[0] > width * 0.01 and g[1] < width * 0.99]
        sigs.append(len(gaps))
    if len(set(sigs)) < 2:
        return []
    return bands



# 版面排序/输出辅助：原 layout_order_lines 内的嵌套函数，闭包依赖改为显式参数。
def _sort_layout_column(col, med_h, y_tol):
    col = sorted(col, key=lambda l: (l[1], l[0]))
    out, buf, last_y = [], [], None
    x_gap = max(12.0, med_h * 1.35)
    for ln in col:
        cy = (ln[1] + ln[3]) / 2
        # 同一视觉行还要求 X 上紧邻，避免把并排的多个信息块
        # （如页脚几个办事处的电话）硬拼成一长串。
        near = bool(buf) and ln[0] - buf[-1][2] <= x_gap
        if last_y is not None and abs(cy - last_y) <= y_tol and near:
            buf.append(ln)
        else:
            if buf:
                buf.sort(key=lambda l: l[0])
                out.append({"y": last_y, "text": _join_fragments([b[4] for b in buf])})
            buf, last_y = [ln], cy
    if buf:
        buf.sort(key=lambda l: l[0])
        out.append({"y": last_y, "text": _join_fragments([b[4] for b in buf])})
    return out

def _emit_layout_item(it, out, return_elements):
    if "img" in it:
        if return_elements:
            out.append(("img", it["img"]))
    else:
        t = it["text"].strip()
        if t:
            out.append(("text", t) if return_elements else t)

def layout_order_lines(lines, width=None, y_tolerance_ratio=0.012, full_width_ratio=0.62,
                       images=None, return_elements=False, tables=None, _banded=False,
                       keep_header=False):
    """
    版面分析排序：消除串栏、串版。
    lines: 每项 (x0, y0, x1, y1, text) —— 文本行的文本框。
    images: 可选 [(x0,y0,x1,y1), ...] 图片区域；提供时按版面位置插入。
    tables: 可选 detect_page_tables() 的结果；表格内文字按单元格行优先输出，
            供读屏软件逐行朗读，不会与正文串栏。
    返回按阅读顺序排列的 text 列表；return_elements=True 时返回
    [("text", 文本), ("img", (x0,y0,x1,y1)), ...] 供 EPUB 保留插图位置。

    策略：
      1. 过滤页眉/页脚工具栏（居中成组、极窄、纯数字或UI词）。
      2. X 投影找栏间隙 → 确定栏边界。
      3. 跨栏元素（宽度 > 阈值）识别为标题/通栏图，按 Y 归入栏序列。
      4. 每栏内按 Y 排序，同一视觉行的碎片按 X 拼接。
      5. 从左到右依次输出各栏。
    """
    if not lines:
        # 纯插图页（扫描书的图版页、跨页大图）：没有文字也要把图按位置输出
        if images and return_elements:
            ims = sorted(images, key=lambda b: (float(b[1]), float(b[0])))
            return [("img", b) for b in ims]
        return []

    # 竖排版式（繁体中文书籍 / 古籍）：列从右到左、列内自上而下，
    # 横排算法会把竖列拼成乱序，必须走专门的竖排排序。
    if not _banded and _is_vertical_layout(lines):
        result = layout_order_vertical(
            lines, width=width, images=images, return_elements=return_elements)
        # 竖排页上的表格极少；有则按表格行优先附在页尾，避免打乱列序。
        for table in tables or []:
            text = _table_lines_to_text(lines, table)
            if text:
                result.append(("text", text) if return_elements else text)
        return result

    if len(lines) <= 3 and not (return_elements and images):
        # 少于等于 3 行时走快速路径；但带插图且要保留元素结构时不能走，
        # 否则「两行图注 + 一张大图」的页面会把图丢掉。
        seq = [ln[4] for ln in sorted(lines, key=lambda l: (l[1], l[0]))]
        return [("text", s) for s in seq] if return_elements else seq

    all_x = [ln[2] for ln in lines] + [ln[0] for ln in lines]
    all_y = [ln[3] for ln in lines] + [ln[1] for ln in lines]
    w = width or (max(all_x) - min(all_x) + 1)
    h = max(all_y) - min(all_y) + 1
    # 行高以中位数为准，避免页面高度导致的过大容差串入相邻行
    heights = sorted(ln[3] - ln[1] for ln in lines if ln[3] > ln[1])
    med_h = heights[len(heights) // 2] if heights else 20
    y_tol = max(4, med_h * 0.62)

    # --- 表格：把框内文字按单元格行优先拼成一个「跨栏块」，再参与排序 ---
    if tables:
        body_lines = []
        table_lines = [[] for _ in tables]
        for ln in lines:
            cx = (float(ln[0]) + float(ln[2])) / 2.0
            cy = (float(ln[1]) + float(ln[3])) / 2.0
            hit = None
            for ti, table in enumerate(tables):
                tx0, ty0, tx1, ty1 = table["bbox"]
                if tx0 - 4 <= cx <= tx1 + 4 and ty0 - 4 <= cy <= ty1 + 4:
                    hit = ti
                    break
            if hit is None:
                body_lines.append(ln)
            else:
                table_lines[hit].append(ln)
        for table, tlines in zip(tables, table_lines):
            text = _table_lines_to_text(tlines, table)
            if not text:
                # 没有 OCR 行但文字层能提取出表格内容时，不能丢字
                grid = table.get("extract") or []
                if grid:
                    rows = ["第%d行：%s。" % (r + 1, "，".join(
                        " ".join(str(c or "").split()) for c in row if str(c or "").strip()))
                        for r, row in enumerate(grid)]
                    rows = [r for r in rows if r.split("：", 1)[-1].strip("。 ")]
                    if rows:
                        text = "表格开始，共%d行%d列。\n%s\n表格结束。" % (
                            len(grid), max((len(r) for r in grid), default=0),
                            "\n".join(rows))
            if text:
                bx0, ty0, bx1, ty1 = [float(v) for v in table["bbox"]]
                # 用表格真实的横向范围：单栏内的表格归到所在栏，横跨两栏
                # 的宽表格才当跨栏块。旧实现一律写成全宽 (0..w)，同页的
                # 栏间隙识别会失效，整页退化成单栏、左右栏串读（实测）。
                body_lines.append((bx0, ty0, bx1, ty1, text))
        lines = body_lines
        if len(lines) <= 3:
            seq = [ln[4] for ln in sorted(lines, key=lambda l: (l[1], l[0]))]
            return [("text", s) for s in seq] if return_elements else seq

    # --- 先分段后聚栏：上半单栏 / 下半双栏这类混合版面不串栏 ---
    if not _banded:
        bands = _split_horizontal_bands(lines, w, med_h, h)
        if bands:
            result = []
            for band in bands:
                by0 = min(float(ln[1]) for ln in band)
                by1 = max(float(ln[3]) for ln in band)
                imgs = [im for im in (images or [])
                        if by0 - med_h * 2 <= (float(im[1]) + float(im[3])) / 2.0
                        <= by1 + med_h * 2]
                result.extend(layout_order_lines(
                    band, width=w, images=imgs or None,
                    return_elements=return_elements, _banded=True))
            return result

    # --- 1. 过滤阅读器工具栏/页脚（页面顶部或底部的极窄居中文字组）---
    ui_words = ("读览天下", "目录", "缩小", "放大", "双页", "搜索", "工具")
    # 页眉页脚判定只在「内容基本铺满整页」时启用。用内容范围当页高，
    # 内容只占上半页的页面（样本 E：标题+两段）会把后半页当成页脚，
    # 正常正文被整段删掉。
    top_y = min(float(ln[1]) for ln in lines)
    bot_y = max(float(ln[3]) for ln in lines)
    span_y = max(1.0, bot_y - top_y)
    full_page = span_y >= med_h * 30
    body = []
    for ln in lines:
        x0, y0, x1, y1, text = ln
        t = text.strip()
        # 日期 / 期号 / 版本号是正文信息（封面日期、刊期、版本说明），不是
        # 页眉页脚。广告过滤删掉页底水印行后版面底边会重算，这类行会被
        # 推成「最后一行」落进页脚死区被误删（E 样本「2024 年4 月」实测）。
        # 只保护严格格式的短标识行，不影响刊名页眉的过滤。
        if re.match(r"^\s*(?:\d{1,4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?"
                    r"|第\s*\d{1,4}\s*期|[Vv]\s*\d+(?:\.\d+)+)\s*$", t):
            body.append(ln)
            continue
        lw = float(x1) - float(x0)
        # 用「行高中位数」而非整页高度判定极窄行：扫描页页高很大时，
        # h*0.012 会远大于真实页眉/页码的行高，导致它们完全漏过滤。
        tiny = (y1 - y0) < med_h * 0.72
        is_top = y0 < h * 0.02
        is_bottom = y0 > h * 0.965
        ui_hit = any(u in t for u in ui_words) and len(t) <= 12
        if (is_top or is_bottom) and tiny and (ui_hit or len(t) <= 6):
            continue
        # 严格边缘带：页眉刊名、期号、页码。杂志页脚（"电脑爱好者 1998.1."）
        # 的行高和正文几乎相同（OCR 框 11 pt vs 正文 10.4 pt），靠「窄行」
        # 判不出来，只能按「贴边 + 不太长」判。正文跨页续读的首行一般在
        # 顶部 5% 以外，不会被误删。
        if full_page and not keep_header:
            rel_t = (float(y0) - top_y) / span_y
            rel_b = (float(y1) - top_y) / span_y
            if (rel_t < 0.035 or rel_b > 0.962) and len(t) <= 20:
                continue
            # 杂志的刊名 + 期号页眉常跨栏整宽、字号小于正文，位置只是
            # "靠近"边缘而进不了上面那条死区间。不过滤就会被读成
            # 「尚未形成较大规模的市 电脑爱好者 1998.1. 场」这种插句。
            if (rel_t < 0.075 or rel_b > 0.925) and tiny and (lw > w * 0.55 or len(t) <= 6):
                continue
        # 页码：纯数字、极短、水平居中。有些电子书转出的 PDF 把页码放在
        # 页面上部 9% 处，行高与正文相同（"7" 高 19.4 pt vs 正文 15 pt），
        # 边缘带和窄行两条规则都抓不到，会被当成正文念出来（实测）。
        # keep_header=True 时（原版式 PDF 文字层）页码保留，与画面一致。
        if not keep_header:
            bare = t.replace(" ", "").replace("．", "").replace(".", "")
            if bare.isdigit() and len(bare) <= 4:
                cx = (float(x0) + float(x1)) / 2.0
                if abs(cx - w / 2.0) < w * 0.08:
                    continue
        body.append(ln)
    if not body:
        body = lines

    # --- 2. 找栏间隙 ---
    gaps = _find_column_gaps(body, w)
    # 密集多栏（如报纸）的真实栏间隙可能只有约 2% 页宽，不能用 3% 阈值
    # 一律丢掉，否则只剩页边两个间隙 → 退化为单栏按 y 横排 → 串栏。
    # 这里只剔除极窄的噪声间隙（< 0.6% 页宽），保留 x0 聚类识别出的栏边界。
    gaps = [g for g in gaps if g[1] - g[0] >= w * 0.006]
    # 页边距不算栏间隙；否则所有行的栏号会被整体加一。
    # 注意：页边间隙可能正好贴在页面边界上（右页边到 w、左页边从 0 起），
    # 用「> 1% 且 < 99%」筛不掉，会把单栏页硬拆成两栏，导致中间的整宽插图
    # 被塞进空栏、跑到页首（PDF→EPUB 实测丢位置）。这里一律只保留页内的间隙。
    sep_gaps = [g for g in gaps if g[0] > w * 0.01 and g[1] < w * 0.99]
    gaps = sep_gaps
    if not gaps:
        if not return_elements:
            return _merge_visual_lines(body, y_tol, max(12.0, med_h * 1.35))
        # 保留插图元素时必须走下面统一的「栏 + 图片插入」流程，
        # 否则图片会在无栏页丢失（EPUB / 图文重排 PDF 都需要元素结构）。
        bounds, gaps = [(0, w)], []

    bounds = []
    cur = 0
    for g0, g1 in gaps:
        mid = (g0 + g1) / 2
        if mid > cur + w * 0.05:
            bounds.append((cur, mid))
        cur = g1
    if w - cur > w * 0.05:
        bounds.append((cur, w))
    if len(bounds) < 2:
        if not return_elements:
            return _merge_visual_lines(body, y_tol, max(12.0, med_h * 1.35))
        bounds = [(0, w)]

    # --- 3. 分配行到栏 ---
    columns = [[] for _ in bounds]
    spanning = []
    for ln in body:
        lw = ln[2] - ln[0]
        # 跨栏元素：跨越两个及以上栏边界且宽度接近整页，作为标题/通栏处理
        crossed = 0
        for g0, g1 in gaps:
            if ln[0] < g0 and ln[2] > g1:
                crossed += 1
        if crossed >= 1 and lw > w * full_width_ratio:
            spanning.append(ln)
            continue
        # OCR 检测框可能横跨栏间隙，先把文字按栏切开，再按左边缘归栏。
        # 这样即使检测框粘住相邻两栏，也不会把两栏文字拼成一句。
        for part in _split_line_at_gaps(ln, bounds, gaps, med_h):
            lx = part[0]
            # OCR 行的左边缘常落在栏间隙里（例如 421 落在 402~442 的间隙中），
            # 此时改用行中心归栏，避免被分到左边一栏造成串栏。
            if any(g0 <= lx <= g1 for g0, g1 in gaps):
                lx = (part[0] + part[2]) / 2
            idx = sum(1 for g0, g1 in gaps if lx > (g0 + g1) / 2)
            idx = min(idx, len(columns) - 1)
            columns[idx].append(part)

    # --- 4. 栏内按 Y 排序，同一视觉行碎片按 X 拼接，处理跨栏标题插入 ---
    col_items = [_sort_layout_column(c, med_h, y_tol) for c in columns]

    # 跨栏标题：按 Y 插入到 "该 Y 之上最后一行" 所在的栏序列里
    for sp in spanning:
        sy = (sp[1] + sp[3]) / 2
        # 找该 Y 附近正文行最多的栏
        counts = []
        for items in col_items:
            counts.append(sum(1 for it in items if abs(it["y"] - sy) < h * 0.25))
        ci = counts.index(max(counts)) if counts else 0
        col_items[ci].append({"y": sy, "text": sp[4]})
        col_items[ci].sort(key=lambda it: it["y"])

    # --- 5. 组装输出；若提供图片区域，按版面位置插入到对应栏 ---
    top_images, bottom_images = [], []   # 通栏图：页顶/页底，全局插入
    if images:
        body_top = min((ln[1] for ln in body), default=0)
        body_bottom = max((ln[3] for ln in body), default=h)
        for box in images:
            bx0, by0, bx1, by1 = box[0], box[1], box[2], box[3]
            bw = bx1 - bx0
            by = (by0 + by1) / 2
            crossed = sum(1 for g0, g1 in gaps if bx0 < g0 and bx1 > g1)
            item = {"y": by, "img": box}  # 原样透传（含可选 key）
            if crossed >= 1 or bw > w * full_width_ratio:
                # 通栏图：位于正文之上 → 全文最前；位于正文之下 → 全文最后
                if by <= body_top + (body_bottom - body_top) * 0.12:
                    top_images.append(item)
                elif by >= body_bottom - (body_bottom - body_top) * 0.12:
                    bottom_images.append(item)
                else:
                    # 中部通栏：优先放到「该图之下第一个有文字的栏」之前；找不到就放
                    # 文字最多的那一栏，绝不落到没有文字的空栏（那会把图推到页首）。
                    ci = None
                    for i in range(len(bounds) - 1, -1, -1):
                        col_y = [it["y"] for it in col_items[i] if "text" in it]
                        if col_y and min(col_y) >= by:
                            ci = max(0, i - 1)
                            break
                    if ci is None:
                        counts = [sum(1 for it in items if "text" in it)
                                  for items in col_items]
                        ci = counts.index(max(counts)) if counts else 0
                    col_items[ci].append(item)
                    col_items[ci].sort(key=lambda it: it["y"])
            else:
                # 栏内图：按图片中心 x 找所属栏，按 Y 插入该栏
                bcx = (bx0 + bx1) / 2
                ci = 0
                for i, (b0, b1) in enumerate(bounds):
                    if b0 <= bcx < b1:
                        ci = i
                        break
                col_items[ci].append(item)
                col_items[ci].sort(key=lambda it: it["y"])
        top_images.sort(key=lambda it: it["y"])
        bottom_images.sort(key=lambda it: it["y"])

    result = []
    for it in top_images:
        _emit_layout_item(it, result, return_elements)
    for items in col_items:
        for it in items:
            _emit_layout_item(it, result, return_elements)
    for it in bottom_images:
        _emit_layout_item(it, result, return_elements)
    return result


# ---------------------------------------------------------------------------
# 跨页重复水印 / 广告 / 页眉页脚过滤
# ---------------------------------------------------------------------------
# 最近一次 ABBYY ADRT 分析的分类明细，供转换日志/核查报告读取（纯观测用）
LAST_ABBYY_STATS = {}
# 按页精确删除的结构行（{页号: set(原文)}），供下游图文/原版式路径一致剔除。
# 页码每页不同，绝不能做成全局泛化签名，只能按页精确匹配。
LAST_ABBYY_DROP = {}
# 明确保护的目录元素（{页号: set(原文)}），下游不得误删。
LAST_ABBYY_PROTECT = {}

# 强广告水印词：命中且跨页重复即可判定为水印
_WM_STRONG_HINTS = (
    "微信", "weixin", "加微信", "vx", "加v", "qq群", "qq号", "扫码", "二维码",
    "公众号", "请加", "更多资源", "网盘", "http", "www.", ".com", "淘宝", "网店",
    "客服", "热线", "联系电话", "订购", "vip", "破解版", "完整版", "资源群",
    # 盗版电子书引流常见写法（「获取资料加 XX 微信」一类，用户 2026-12-07 点名）
    # 注意：不放「威信/薇信/备注」这类正文常用词，避免历史书、表格列头被误删；
    # 谐音写法只在下面的 _WM_SOLICIT_RE 引流句式里才认。
    "获取资料", "领取资料", "更多资料", "全套资料", "免费领取", "加v信",
    "扣扣", "企鹅群", "电子书群", "资料群",
    "扫码获取", "扫码领取", "长按识别", "商务合作", "加我", "私聊",
)
# 弱广告词：需要更短的行、更高的跨页重复率才过滤，避免误伤正文
_WM_WEAK_HINTS = ("资源", "下载", "关注", "论坛", "交流", "领取", "免费", "字幕",
                  "详情", "访问", "请访")

# 引流句式：14 字内同时出现「动作词」和「联络方式」才算强特征。微信号每页
# 不同、行里夹标点也认；正文里正常讨论「微信」的长句不会同时满足。
_WM_SOLICIT_RE = re.compile(
    r"(?:获取|领取|下载|更多|全套|完整|免费|联系|咨询|加|扫|长按|关注|私信)"
    r"[^，。；！？\n]{0,14}"
    r"(?:微信|薇信|威信|vx|v信|weixin|qq|扣扣|企鹅|公众号|二维码|扫码|群|联系方式)"
    r"|(?:微信|薇信|威信|vx|v信|weixin|qq|扣扣|公众号|二维码)"
    r"[^，。；！？\n]{0,10}"
    r"(?:获取|领取|加|联系|咨询|扫码|进群)",
    re.I)


def _wm_protected(raw):
    """正文白名单：这些行哪怕跨页重复也不删，宁可留一句水印也不丢正文。"""
    s = str(raw).strip()
    if len(s) > 80:
        return True                       # 长句必是正文
    if re.match(r"^第[一二三四五六七八九十百零〇\d]+[章节回卷篇部节]", s):
        return True                       # 章节标题
    # 日期 / 期号 / 版本号是正文信息，不是每页重复的报头。封面或每页页眉
    # 印「2024 年4 月」「第 3 期」「V 3.1.0」很常见，此前被「几乎所有页都
    # 出现的极短行」误删（2.0.37 误伤对照实测）。宁可留着也不能删。
    if re.match(r"^\s*(?:\d{1,4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?"
                r"|第\s*\d{1,4}\s*期|[Vv]\s*\d+(?:\.\d+)+)\s*$", s):
        return True
    if _WM_SOLICIT_RE.search(s):
        return False                      # 明确引流句式不保护
    # 水印/引流语几乎不带句末标点；带完整句末标点的一律视作正文，
    # 哪怕它每页重复、哪怕里面恰好提到「微信」。
    if s and s[-1] in "。！？…；”』」》】）)":
        return True
    if len(s) >= 40:
        return True
    if len(s) >= 20 and ("《" in s or "「" in s or '"' in s):
        return True                       # 带书名/引用的正文句
    return False


def _wm_base(s):
    """基础签名：去空白标点、保留数字字母（正文行严格比对，避免误删"第1段/第2段"）。"""
    s = re.sub(r"\s+", "", str(s).strip()).lower()
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s)


def _wm_normalize(s):
    """广告行签名：在基础签名上把号码/长英文串泛化，识别"每页换微信号"的同类水印。"""
    s = _wm_base(s)
    s = re.sub(r"\d+", "#", s)
    s = re.sub(r"[a-z]{5,}", "@", s)
    return s


# OCR 常把页脚水印并进上一段末尾，例如
# 「…六、软坚散结·免费领中医电子书加微信：I37286265I4」。
# 从引流关键词起、到行尾、中间不含句末标点的片段，作为「候选尾巴」单独统计。
_WM_INLINE_RE = re.compile(
    # 起点用最靠前的动作词：「获取更多中医资料 加微信：XXX」要整句剥掉，
    # 不能只从「加微信」起剥而留下半句「获取更多中医资料」在正文里。
    # 尾巴下方还要过 _WM_SOLICIT_RE / 强词复核，正文里「获取更好的体验」
    # 这类不含联络方式的句子不会被误当尾巴。
    r"(?:免费领|免费领取|获取|领取|更多|全套|扫码|长按识别"
    r"|加微信|加v信|薇信号|威信号|微信号|加我|私聊)"
    r"[^，。；！？\n]{0,44}$", re.I)


def _wm_tail(raw):
    """把一行拆成 (正文前缀, 引流尾巴)；没有尾巴时返回 (原文, None)。"""
    s = str(raw).strip()
    m = _WM_INLINE_RE.search(s)
    if not m:
        return s, None
    tail = m.group(0).strip(" ·・|｜-—、，")
    if not (6 <= len(tail) <= 60):
        return s, None
    # 尾巴必须自带强特征，避免把正常句子尾部吃掉
    if not (_WM_SOLICIT_RE.search(tail)
            or any(h in tail.lower() for h in _WM_STRONG_HINTS)):
        return s, None
    prefix = s[:m.start()].rstrip(" ·・|｜-—、，")
    return prefix, tail


# ---- 每页固定页眉/页码（「广告与水印过滤」开启时生效）------------------
# 扫描版图书常见：每页第一行印「页码 + 书名(年份)」，例如
#   「iv 金三角國軍血淚史(1950-1981)」「480金三角國军血淚史(1950-1981)」
# OCR 把它排进正文首行，甚至与正文首行粘成一行；断行合并时又会把上一页
# 末句与下一页正文从中间切断，读屏还会逐页念一遍书名。
# 旧过滤认不出来的三个原因：页码是罗马数字/阿拉伯数字、OCR 把「國」认成
# 「圆/国」、整行以「)」结尾被当成「完整句」受白名单保护。
# 这里按「剥离页码前缀 + 形近字归一 + 跨页重复 + 页首位置带」单独判定，
# 只在开关开启、证据充分时剥掉页眉片段，正文一个字不动。
_WM_HEAD_PAGE_PREFIX_RE = re.compile(
    r"^\s*(?:[ivxlcdm]{1,8}|[IVXLCDM]{1,8}|\d{1,4})\s*", re.I)
# 只用于「页眉签名」比较，绝不改动正文：扫描 OCR 高频形近字归一
_WM_HEAD_FOLD = {
    "圆": "國", "国": "國", "囯": "國", "圀": "國",
    "军": "軍", "泪": "淚", "涙": "淚",
    "歴": "歷", "历": "歷", "暦": "曆",
    "畧": "略", "峯": "峰", "羣": "群",
}
_WM_HEAD_END_PUNCT = set("。！？…；”』」》】")
_CHAP_HEAD_RE = re.compile(r"^第[一二三四五六七八九十百零〇\d]+[章节回卷篇部节]")
# {签名: 去掉页码前缀后的页眉样本原文}，供剥离时定位边界
LAST_HEAD_SAMPLES = {}


def _wm_head_norm(raw):
    """页眉签名：剥离行首页码前缀，去标点空白，形近字归一。

    刻意不泛化数字：页眉里的年份/卷期是固定的，泛化成 # 会让
    「金三角國軍血淚史(1」这种半截文本也命中，剥离时把年份后半段
    错留在正文里。页码前缀已在上一层单独剥掉。
    """
    s = _WM_HEAD_PAGE_PREFIX_RE.sub("", str(raw).strip())
    s = re.sub(r"\s+", "", s).lower()
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", s)
    return "".join(_WM_HEAD_FOLD.get(ch, ch) for ch in s)


def _wm_head_safe(raw):
    """页眉候选白名单复核：这些行即便跨页重复也不当页眉剥。"""
    s = str(raw).strip()
    if not s or len(s) > 60 or len(s) < 4:
        return False
    if _CHAP_HEAD_RE.match(s):
        return False                      # 章节标题
    if s[-1] in _WM_HEAD_END_PUNCT:
        return False                      # 完整句
    if re.match(r"^\s*(?:\d{1,4}\s*年\s*\d{1,2}\s*月|第\s*\d{1,4}\s*期|[Vv]\s*\d+(?:\.\d+)+)", s):
        return False                      # 日期/期号/版本号/版次是正文信息
    if "《" in s or "「" in s or '"' in s:
        return False                      # 带书名/引用的正文句
    if _WM_SOLICIT_RE.search(s):
        return False                      # 引流广告交给广告层
    # 纯数字/纯符号：交给 ABBYY 层，避免把正文编号吞掉
    if not re.search(r"[\u4e00-\u9fff]", s):
        return False
    if re.search(r"[.·•…_—\-=]{2,}\s*\d{1,4}\s*$", s):
        return False                      # 目录点线（含「……133」这类）
    if "……" in s or "..." in s:
        return False
    return True


def _strip_running_head(s, heads):
    """剥掉行首的「页码前缀 + 每页重复页眉」，保留后面粘着的正文。

    heads: {"H:<签名>"} 集合。用签名逐字符定位页眉结束位置，避免按样本
    原文硬匹配时被 OCR 形近字（國/圆/国）打回。
    """
    if not heads:
        return s
    m = _WM_HEAD_PAGE_PREFIX_RE.match(s)
    start = m.end() if m else 0
    body = s[start:]
    if not body:
        return s
    # 逐字符累加，找到第一个签名与已确认页眉相等的位置
    acc = ""
    limit = min(len(body), 64)
    for i in range(limit):
        acc += body[i]
        nm = _wm_head_norm(acc)
        if ("H:" + nm) in heads:
            # 签名不含标点，会在最后一个「)」之前命中；把页眉自带的
            # 收尾括号/分隔点一并吞掉，避免正文里留下一个孤立的「)」。
            rest = body[i + 1:].lstrip(")）]】」』》 ·・|｜-—、，")
            return rest
    return s


def strip_watermark_line(raw, norms):
    """按已确认的水印签名清理一行：返回清理后的文本，空串表示整行删除。

    既处理「整行就是水印」，也处理「水印粘在正文段尾」——后者只剥尾巴，
    前面的正文一个字不留地保留。另处理以「H:」开头的**页眉签名**：
    页码前缀 + 每页重复的书名页眉粘在行首时只剥页眉，后面正文照留。
    """
    s = str(raw).strip()
    if not s:
        return ""
    heads = {x for x in norms if isinstance(x, str) and x.startswith("H:")}
    if heads:
        s = _strip_running_head(s, heads)
        if not s:
            return ""
    prefix, tail = _wm_tail(s)
    if tail is not None and _wm_normalize(tail) in norms:
        return prefix
    if _wm_normalize(s) in norms:
        return ""
    return s


def filter_repeated_watermarks(pages, min_pages=3, min_ratio=0.5,
                               abbyy=False, ad_enabled=True):
    """跨页统计并过滤重复水印/广告/页眉页脚文字。

    pages: 每页文本列表（各页已按阅读顺序拼成字符串）。
    ad_enabled: 是否执行「引流广告/推广水印」判定（由「广告与水印过滤」开关控制）。
    abbyy: 是否叠加 ABBYY ADRT 风格「整本文档级结构分析」规则层
           （递增页码、位置带页眉页脚、首末页、目录点线保护、装饰线），
           由独立的「ABBYY 文档结构分析」开关控制，与广告过滤互不依赖、可叠加。
    两个开关都为 False 时调用方不会调用本函数，原文一行不动。
    返回 (清理后的页列表, 被删归一化签名集合, 样例原文列表, 删除总行数)。

    判定：归一化行在足够多页面重复出现，且满足以下任一条件——
      1) 命中强广告词且行较短；
      2) 总在页首/页尾出现且重复率高；
      3) 命中弱广告词且行很短、重复率高；
      4) 几乎所有页都出现的极短行（栏目名/报头）。
    另外：OCR 把水印并进段落末尾时，会把「引流关键词→行尾」的尾巴单独
    统计；确认是跨页水印后只剥掉尾巴、保留前面的正文（strip_watermark_line）。
    """
    n = len(pages)
    if n < min_pages:
        return list(pages), set(), [], 0

    # ABBYY ADRT 规则层：整本文档级分析，输出「按页精确删除」与「目录保护」。
    # 递增页码每页不同，绝不能泛化匹配（纯数字归一成 # 会误伤正文编号），
    # 所以只用 drop_at 逐行精确删；跨页重复页眉才做成可泛化签名，且逐条
    # 用 _wm_protected 复核后才并入全局签名集，供图文/原版式路径一致剔除。
    ab_drop, ab_protect, ab_safe, ab_stats = {}, {}, {}, {}
    if abbyy:
        try:
            import moxiang_abbyy
            ab_drop, ab_protect, ab_safe, ab_stats = moxiang_abbyy.analyze(pages)
        except Exception:
            ab_drop, ab_protect, ab_safe, ab_stats = {}, {}, {}, {}
    LAST_ABBYY_STATS.clear()
    LAST_ABBYY_STATS.update(ab_stats)
    LAST_ABBYY_DROP.clear()
    LAST_ABBYY_DROP.update(ab_drop)
    LAST_ABBYY_PROTECT.clear()
    LAST_ABBYY_PROTECT.update(ab_protect)

    LAST_HEAD_SAMPLES.clear()
    per_page = []
    counts, samples, positions = {}, {}, {}
    for text in pages:
        lines = [ln.strip() for ln in str(text).splitlines() if ln.strip()]
        total = max(1, len(lines))
        info = []
        seen = set()
        for idx, raw in enumerate(lines):
            base = _wm_base(raw)
            has_ad = (any(h in base for h in _WM_STRONG_HINTS + _WM_WEAK_HINTS)
                      or bool(_WM_SOLICIT_RE.search(raw)))
            # 正文用严格签名；命中广告词/引流句式的行用泛化签名（号码可变）
            norm = _wm_normalize(raw) if has_ad else base
            info.append((raw, norm, idx / total))
            # 整行签名 + 粘连尾部签名都参与跨页统计（每页同类只计一次）
            _prefix, tail = _wm_tail(raw)
            cands = [(norm, raw)]
            if tail is not None:
                cands.append((_wm_normalize(tail), tail))
            # 每页固定页眉/页码：只在页首/页尾位置带取候选，且必须带
            # 可变页码前缀（罗马数字或阿拉伯数字），不碰普通正文行。
            if ad_enabled and (idx / total <= 0.15 or idx / total >= 0.85):
                m = _WM_HEAD_PAGE_PREFIX_RE.match(raw)
                if m and m.end() < len(raw):
                    core = raw[m.end():].strip()
                    hn = _wm_head_norm(raw)
                    if (core and _wm_head_safe(core) and len(hn) >= 6
                            and ("#" in hn or len(hn) >= 8)):
                        cands.append(("H:" + hn, core))
            for cnorm, craw in cands:
                if cnorm and cnorm not in seen:
                    seen.add(cnorm)
                    counts[cnorm] = counts.get(cnorm, 0) + 1
                    samples.setdefault(cnorm, craw)
                    positions.setdefault(cnorm, []).append(idx / total)
        per_page.append(info)

    removed_norms, removed_raw = set(), set()
    for norm, cnt in (counts.items() if ad_enabled else ()):
        ratio = cnt / n
        if cnt < min_pages:
            continue
        raw = samples[norm]
        if norm.startswith("H:"):
            # 每页固定页眉/页码：页码可变、书名可能被 OCR 认成形近字，
            # 已用 _wm_head_norm 归一；再要求「位置带 + 多处重复」双证据。
            # 扫描书常有大段封面/目录/图页不带页眉，比例门槛不能太高，
            # 否则整本书页眉命中率被前几十页稀释掉。
            pos = positions[norm]
            edge = sum(1 for p in pos if p <= 0.15 or p >= 0.85) / len(pos)
            if cnt >= 4 and ratio >= 0.25 and edge >= 0.85:
                removed_norms.add(norm)
                removed_raw.add(raw)
                LAST_HEAD_SAMPLES[norm[2:]] = raw
            continue
        if _wm_protected(raw):
            continue                     # 长句/章节标题/完整句一律不删
        solicit = bool(_WM_SOLICIT_RE.search(raw))
        # 引流句式特征强，跨页重复门槛放宽到 30%；其余仍按 min_ratio
        if ratio < (0.30 if solicit else min_ratio):
            continue
        low = raw.lower()
        length = len(raw)
        pos = positions[norm]
        edge = sum(1 for p in pos if p <= 0.12 or p >= 0.88) / len(pos)
        strong = any(h in low for h in _WM_STRONG_HINTS)
        weak = any(h in low for h in _WM_WEAK_HINTS)
        hit = False
        if solicit and length <= 60:
            hit = True                   # 「获取资料加微信」：3 页以上重复即滤
        elif strong and length <= 60 and (ratio >= 0.6 or edge >= 0.6):
            hit = True
        elif edge >= 0.7 and length <= 60 and ratio >= 0.8:
            hit = True
        elif weak and length <= 30 and ratio >= 0.6:
            hit = True
        elif ratio >= 0.9 and length <= 24:
            hit = True          # 每页都有的短报头/栏目名
        if hit:
            removed_norms.add(norm)
            removed_raw.add(raw)

    # 跨页重复页眉做成可泛化签名：逐条用正文白名单复核，安全的才合并。
    # 这样 EPUB 保留插图 / 原版式文字层路径也能一致剔除同一批页眉。
    for nm, sample in ab_safe.items():
        if nm and not _wm_protected(sample):
            removed_norms.add(nm)
            removed_raw.add(sample)

    clean, removed_count = [], 0
    for pi, info in enumerate(per_page):
        kept = []
        drops, protects = ab_drop.get(pi, ()), ab_protect.get(pi, ())
        for raw, norm, _pos in info:
            if raw in protects:
                kept.append(raw)              # 目录点线等：ABBYY 明确保护，绝不删
                continue
            if raw in drops and not _wm_protected(raw):
                removed_count += 1            # 按页精确删除的结构行
                removed_raw.add(raw)
                continue
            cleaned = strip_watermark_line(raw, removed_norms)
            if cleaned != raw:
                removed_count += 1
            if cleaned:
                kept.append(cleaned)
        clean.append("\n".join(kept))
    return clean, removed_norms, sorted(removed_raw), removed_count


# ---------------------------------------------------------------------------
# PDF 处理
# ---------------------------------------------------------------------------
# 老式 PDF（PageMaker / Acrobat PDFWriter 等）把汉字塞进 /exclam 等拉丁字形
# 槽位且不写 ToUnicode CMap，get_text() 得到的是连续 !"#$% 符号串。这类文字层
# 的 Unicode 映射已永久丢失，PDF 内部无法无损还原，只能按页面图像重新 OCR。
_PDF_GARBLED_PAT = re.compile(r"""[!"#$%&'()*+,\-./]{6,}""")


def pdf_text_is_garbled(text):
    """判断 PDF 单页文字层是否为损坏的自定义编码（中文乱码）。

    判据互不依赖，任一命中即认为该页文字层不可信：
    1) 连续 6 个以上从 ! 开始排布的符号 —— PDFWriter 子集编码的特异特征；
    2) 符号占比异常高；
    3) 几乎没有汉字，却大量出现拉丁扩展区的乱码字符（子集字体无 Unicode 映射）。
    纯英文 PDF 属于正常文字层，不会被判为乱码（英文书仍走快速文字提取）。
    对正常中英文 PDF 实测零误伤。
    """
    if not text:
        return False
    dense = text.replace(" ", "").replace("\n", "").replace("\r", "")
    if _PDF_GARBLED_PAT.search(dense):
        return True
    t = re.sub(r"\s+", "", text)
    n = len(t)
    if n < 30:
        return False
    han = sum(1 for c in t if 0x4E00 <= ord(c) <= 0x9FFF)
    weird = sum(1 for c in t if 0x80 <= ord(c) <= 0x024F)
    sus = sum(1 for c in t if (0x21 <= ord(c) <= 0x2F or 0x3A <= ord(c) <= 0x40
                               or 0x5B <= ord(c) <= 0x60 or 0x7B <= ord(c) <= 0x7E))
    if sus / float(n) > 0.12:
        return True
    return han / float(n) < 0.05 and weird / float(n) > 0.30


def pdf_has_text_layer(doc, sample=8):
    """抽样判断 PDF 是否含文字层"""
    total = 0
    n = min(sample, len(doc))
    if n == 0:
        return False
    for i in range(n):
        total += len(doc[i].get_text().strip())
    return total / n >= 50


def _text_items_outside_images(items, image_boxes):
    """去掉文字块里「整块落在插图框内」的那些块（插图上的文字）。

    3.6.24「识别插图上的文字并放入正文」开关关闭时用：PDF 文字层里压在图
    片/插图上的文字（扫描件 OCR 层、漫画对话框、图上标注）随插图一起保留在
    图片里，不再单独拆成正文行。块与插图重叠面积 >= 60% 才算图内文字，
    正常跨图排版的正文段落不会被误删。
    """
    if not items or not image_boxes:
        return items
    out = []
    for it in items:
        try:
            x0, y0, x1, y1 = (float(v) for v in it[:4])
        except Exception:
            out.append(it)
            continue
        area = max(1.0, (x1 - x0) * (y1 - y0))
        inside = 0.0
        for b in image_boxes:
            try:
                ix = max(0.0, min(x1, float(b[2])) - max(x0, float(b[0])))
                iy = max(0.0, min(y1, float(b[3])) - max(y0, float(b[1])))
            except Exception:
                continue
            inside += ix * iy
        if inside / area < 0.6:
            out.append(it)
    return out


def extract_pdf_text_layer(doc, page, progress=None, marks=None,
                           figure_text=True):
    """提取文字层，按版面分栏排序（消除串栏）。

    marks: pdf_repeated_text_marks() 的结果，用于剔除每页重复的水印/页眉页脚。
    figure_text: 是否把插图上的文字拆进正文；False 时丢弃落在图片框内的文字块。
    """
    items = page_text_blocks(page, marks)
    if not figure_text:
        try:
            imgs = pdf_page_images(doc, page, text_blocks=len(items))
        except Exception:
            imgs = []
        if imgs:
            items = _text_items_outside_images(
                items, [bb for bb, _d, _e in imgs])
    tables = detect_page_tables(page)
    ordered = layout_order_lines(items, width=page.rect.width, tables=tables)
    return "\n".join(ordered)


def pdf_repeated_xrefs(doc):
    """找出几乎每页都出现的图片（页眉标志、水印、底纹），返回 xref 集合。

    这类装饰图如果逐页带进 EPUB，会变成几十上百张重复图片，
    既撑大文件又在每页正文里插一张无关图，因此整本排除。
    """
    counts = {}
    try:
        total = len(doc)
    except Exception:
        return set()
    if total < 3:
        return set()
    try:
        for i in range(total):
            seen = set()
            for info in doc[i].get_image_info(xrefs=True) or []:
                x = int(info.get("xref") or 0)
                if x and x not in seen:
                    seen.add(x)
                    counts[x] = counts.get(x, 0) + 1
    except Exception:
        return set()
    limit = max(3, int(total * 0.5))
    return {x for x, c in counts.items() if c >= limit}


_REPEAT_DIGIT_RE = re.compile(r"[0-9０-９]+")


def _norm_repeat_line(s):
    """跨页重复行的归一化键。

    三步都必要：
      1. 数字归一成 # —— 页码、期号、日期每页都在变，不归一对不上；
      2. 去掉所有标点与符号 —— 扫描件的文字层是 OCR 结果，同一句页眉
        在每页会认成「&004钱从哪里来」「-^钱从哪里来」「£钱从哪里来」，
        符号一保留就永远统计不到重复；
      3. 转小写 —— 英文页眉大小写不固定。
    """
    s = _REPEAT_DIGIT_RE.sub("#", str(s).replace("\u3000", " "))
    s = re.sub(r"[^\w#]+", "", s, flags=re.UNICODE)
    s = re.sub(r"#+", "#", s)
    return s.lower()


def _span_is_light(sp):
    """浅色/半透明文字：典型水印画法（浅灰、半透明）。"""
    try:
        # alpha 在 PyMuPDF 里是 0~255，255 为完全不透明
        if float(sp.get("alpha", 255) or 0) < 140:
            return True
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:2207")
    try:
        c = int(sp.get("color") or 0)
    except Exception:
        return False
    r, g, b = (c >> 16) & 255, (c >> 8) & 255, c & 255
    # 纯白/浅灰：三通道都高且接近（彩色正文、白底黑字都不算）
    return min(r, g, b) >= 185 and (max(r, g, b) - min(r, g, b)) < 60


def _line_is_oblique(ln):
    """斜向文字（既不是水平也不是竖排）：水印最常见的形态。"""
    d = ln.get("dir") or (1.0, 0.0)
    try:
        dx, dy = abs(float(d[0])), abs(float(d[1]))
    except Exception:
        return False
    return dx > 0.15 and dy > 0.15


def pdf_repeated_text_marks(doc, max_pages=400):
    """找出几乎每页都出现、位置固定的文字行，作为「水印/页眉页脚」名单。

    返回 None（这本书干净）或:
      {"marks": {(归一化文本, y 桶)}, "oblique": set(文本), "light": set(文本),
       "pages": 采样页数, "threshold": 判定阈值}

    判定口径（三条任一）：
      1. 同一文本 + 同一高度位置（0.5% 页高为桶）出现在 ≥45% 的页；
      2. 斜向文字出现在 ≥20% 的页（横排书里正常没有斜字）；
      3. 浅色/半透明文字出现在 ≥20% 的页。

    只读文字层，扫描件（图片里的水印）不适用。
    """
    try:
        total = len(doc)
    except Exception:
        return None
    if total < 4:
        return None
    if total <= max_pages:
        idxs = list(range(total))
    else:
        step = total / float(max_pages)
        idxs = sorted({min(total - 1, int(k * step)) for k in range(max_pages)})
    counts, obl, light = {}, {}, {}
    for i in idxs:
        page = doc[i]
        try:
            h = float(page.rect.height) or 1.0
            dd = page.get_text("dict")
        except Exception:
            continue
        seen = set()
        for b in dd.get("blocks", []):
            if b.get("type", 0) != 0:
                continue
            for ln in b.get("lines", []):
                spans = ln.get("spans") or []
                txt = "".join(sp.get("text", "") for sp in spans)
                k = _norm_repeat_line(txt)
                if not k:
                    continue
                bb = ln.get("bbox") or (0, 0, 0, 0)
                yb = int(round(((float(bb[1]) + float(bb[3])) / 2.0) / h * 200))
                key = (k, yb)
                if key in seen:
                    continue
                seen.add(key)
                counts[key] = counts.get(key, 0) + 1
                if _line_is_oblique(ln):
                    obl[k] = obl.get(k, 0) + 1
                if spans and all(_span_is_light(sp) for sp in spans):
                    light[k] = light.get(k, 0) + 1
    n = len(idxs)
    if n < 4:
        return None
    thr = max(3, int(round(n * 0.45)))
    othr = max(2, int(round(n * 0.2)))
    cand = set()
    for (k, yb), c in counts.items():
        if c < thr:
            continue
        # 纯数字键一律不交给本层：归一化后所有数字都塌成「#」，一旦命中
        # 就会把全书任意数字（页码、年份、步骤号、正文里的编号）当水印删，
        # 删掉数字后整句被切断，读屏听到的是半句话（2.0.37 误伤对照实测：
        # readme 干净技术文档被误删 8 行、6 处断句）。递增页码改由
        # 「ABBYY 文档结构分析」层按页精确判定，带序列递增验证与白名单。
        if not k.strip("#"):
            continue
        cand.add((k, yb))
    # 同一句话在同一页出现在 4 个以上不同高度 → 那是「每页结构相同的正文」
    # （杂志栏目、诗歌、表格模板），不是水印。真水印只占固定的一两行。
    spread = {}
    for k, yb in cand:
        spread.setdefault(k, set()).add(yb)
    marks = {kk for kk in cand if len(spread[kk[0]]) <= 3}
    oblique = {k for k, c in obl.items() if c >= othr and k.strip("#")}
    lights = {k for k, c in light.items() if c >= othr and k.strip("#")}
    if not marks and not oblique and not lights:
        return None
    return {"marks": marks, "oblique": oblique, "light": lights,
            "pages": n, "threshold": thr}


def _watermark_hit_level(ln, spans, txt, marks, page_h):
    """判定一行的水印可信度：0 不是水印，1 仅位置重复，2 强特征。

    强特征（斜向 / 浅色半透明 / 贴页边）是水印的固有画法，几乎不会误判；
    仅「位置重复」的弱特征可能是每页同款正文，交给调用方限量使用。
    """
    if not marks:
        return 0
    k = _norm_repeat_line(txt)
    if not k or not k.strip("#"):
        return 0                       # 纯数字：不归本层管
    # 正文白名单双保险：长句、带句末标点的完整句、章节标题一律不判水印。
    # 这一层按「归一化签名」删整行，比 filter_repeated_watermarks 更早，
    # 必须在命中前就把正文挡住，否则会连带把段落切断。
    if _wm_protected(txt):
        return 0
    # 日期 / 期号 / 版本行（「2024 年4 月」「第 3 期」「V 3.1.0」）是正文
    # 信息，不是水印：这类行归一化后是「#年#月」这类短键，位置又固定，
    # 最容易被「位置重复」误判。宁可留着也不能删。
    if re.match(r"^\s*(?:\d{1,4}\s*年\s*\d{1,2}\s*月|第\s*\d{1,4}\s*期"
                r"|[Vv]\s*\d+(?:\.\d+)+)\s*$", str(txt)):
        return 0
    if k in marks["oblique"] and _line_is_oblique(ln):
        return 2
    if k in marks["light"] and spans and all(_span_is_light(sp) for sp in spans):
        return 2
    bb = ln.get("bbox") or (0, 0, 0, 0)
    h = page_h or 1.0
    yb = int(round(((float(bb[1]) + float(bb[3])) / 2.0) / h * 200))
    # 不同页同一页眉的行高会差 1~2 pt，位置桶允许上下两格
    for dy in (0, -1, 1, -2, 2):
        if (k, yb + dy) in marks["marks"]:
            rel = ((float(bb[1]) + float(bb[3])) / 2.0) / h
            return 2 if (rel < 0.12 or rel > 0.88) else 1
    return 0


def page_text_blocks(page, marks=None):
    """页面文字块 → [(x0, y0, x1, y1, 文本)]，可选剔除跨页重复的水印行。

    marks 为空时与 page.get_text("blocks") 完全等价（绝大多数书走这条路径，
    行为不变）。有 marks 时改走 dict 行级结构，才能把块内的水印行单独抽掉，
    同时保留「块」这个粒度供分栏/表格排序使用。

    保护：一页里被判定为水印的行超过 40%，说明判定不可信（可能整页是同款
    表格或诗歌），这一页放弃过滤，宁可留着重复，也不能删正文。
    """
    blocks = page.get_text("blocks")
    plain = [(b[0], b[1], b[2], b[3], b[4].strip())
             for b in blocks if len(b) >= 5 and isinstance(b[4], str) and b[4].strip()]
    if not marks:
        return plain
    try:
        dd = page.get_text("dict")
    except Exception:
        return plain
    try:
        h = float(page.rect.height) or 1.0
    except Exception:
        h = 1.0
    rows = []   # [(块号, 行文本, 命中等级)]
    block_bbox = {}
    for bi, b in enumerate(dd.get("blocks", [])):
        if b.get("type", 0) != 0:
            continue
        block_bbox[bi] = b.get("bbox") or (0, 0, 0, 0)
        for ln in b.get("lines", []):
            spans = ln.get("spans") or []
            txt = "".join(sp.get("text", "") for sp in spans)
            if not txt.strip():
                continue
            rows.append((bi, txt, _watermark_hit_level(ln, spans, txt, marks, h)))
    weak = sum(1 for _bi, _t, lv in rows if lv >= 1)
    strong = sum(1 for _bi, _t, lv in rows if lv >= 2)
    # 只删「强特征」行（斜向 / 浅色半透明 / 贴页边）。
    # 「仅位置重复」的弱特征不删：日期、期号、栏目名、章节名常常恰好每页
    # 出现在同一位置，删掉就是把正文信息弄丢（2.0.37 误伤对照实测：readme
    # 的「2024 年4 月」版本日期被当水印删）。宁可漏删一句重复页眉，也不能
    # 误杀正文——这正是用户要求「哪怕没有误伤也要留开关」的同一条原则。
    allow_level = 2
    if rows and strong > len(rows) * 0.4:
        return plain        # 整页几乎全是候选 → 判定失效，宁可留着
    out = []
    cur_bi = None
    keep = []
    for bi, txt, lv in rows:
        if cur_bi is not None and bi != cur_bi:
            if keep:
                bb = block_bbox.get(cur_bi) or (0, 0, 0, 0)
                out.append((bb[0], bb[1], bb[2], bb[3], "\n".join(keep).strip()))
            keep = []
        cur_bi = bi
        if lv >= allow_level:
            continue
        keep.append(txt)
    if keep:
        bb = block_bbox.get(cur_bi) or (0, 0, 0, 0)
        out.append((bb[0], bb[1], bb[2], bb[3], "\n".join(keep).strip()))
    return out


def pdf_page_images(doc, page, min_side=24.0, min_ratio=0.0015,
                    max_ratio=0.85, skip_xrefs=None, text_blocks=0):
    """取出文字层页面上「正文级」的图片，返回 [(bbox, 原始字节, 扩展名)]。

    坐标单位与文字块一致（PDF 点），供 layout_order_lines 按版面位置插入。
    只跳过图标、装饰线、极小色块、整页底图与逐页重复的水印/标志，
    正文插图/照片一律保留原始清晰度：优先用文档内嵌的原图字节，
    取不到（带蒙版或变换）再按区域渲染。
    """
    out = []
    try:
        infos = page.get_image_info(xrefs=True) or []
    except Exception:
        return out
    pw = float(page.rect.width or 1)
    ph = float(page.rect.height or 1)
    page_area = pw * ph
    for info in infos:
        bbox = info.get("bbox")
        if not bbox:
            continue
        try:
            x0, y0, x1, y1 = (float(v) for v in bbox[:4])
        except Exception:
            continue
        x0, y0 = max(0.0, x0), max(0.0, y0)
        x1, y1 = min(pw, x1), min(ph, y1)
        if x1 - x0 < min_side or y1 - y0 < min_side:
            continue
        area = (x1 - x0) * (y1 - y0)
        if area < page_area * min_ratio:
            continue
        xref = int(info.get("xref") or 0)
        # 整页底图（扫描页/底纹）：页面上还有成段文字时视为背景，不带出
        if area > page_area * max_ratio and text_blocks >= 3:
            continue
        if xref and skip_xrefs and xref in skip_xrefs:
            continue
        data, ext = None, "png"
        if xref:
            try:
                base = doc.extract_image(xref)
                data = base.get("image")
                ext = (base.get("ext") or "png").lower()
            except Exception:
                data = None
        if not data:
            try:
                import fitz
                zoom = 200 / 72.0
                pix = page.get_pixmap(clip=fitz.Rect(x0, y0, x1, y1),
                                      matrix=fitz.Matrix(zoom, zoom))
                data, ext = pix.tobytes("png"), "png"
            except Exception:
                continue
        out.append(((x0, y0, x1, y1), data, ext))
    return out


def extract_pdf_text_layer_elements(doc, page, skip_xrefs=None, marks=None,
                                    figure_text=True):
    """文字层页面 → 图文元素序列 [("text", 文本), ("img", (key, 字节, 扩展名))]。

    与 OCR 路径同一套版面排序，图片因此回到原文位置；页面没有插图时返回空
    元素列表，调用方仍走原来的纯文字路径，行为不变。
    marks: pdf_repeated_text_marks() 的结果，用于剔除水印/页眉页脚。
    返回 (元素列表, 该页纯文本)。
    """
    items = page_text_blocks(page, marks)
    imgs = pdf_page_images(doc, page, skip_xrefs=skip_xrefs, text_blocks=len(items))
    if not figure_text and imgs:
        # 插图上的文字不拆进正文：保留图片，丢掉落在图片框里的文字块
        items = _text_items_outside_images(items, [bb for bb, _d, _e in imgs])
        if not items:
            return [], ""
    tables = detect_page_tables(page)
    if not imgs:
        ordered = layout_order_lines(items, width=page.rect.width, tables=tables)
        return [], "\n".join(ordered)
    box_list = []
    pool = {}
    for k, (bb, data, ext) in enumerate(imgs):
        key = "p%dx%d" % (int(page.number), k)
        pool[key] = (key, data, ext)
        box_list.append((bb[0], bb[1], bb[2], bb[3], key))
    els = layout_order_lines(items, width=page.rect.width, images=box_list,
                             tables=tables, return_elements=True)
    out, text = [], []
    for kind, val in els:
        if kind == "text":
            out.append(("text", val))
            text.append(val)
        else:
            key = val[4] if len(val) > 4 else None
            item = pool.get(key)
            if item:
                out.append(("img", item))
    return out, "\n".join(text)


def run_ocr(engine, img):
    """统一调用 OCR 引擎，返回兼容 v3/v6 的 [(box,text,score), ...] 列表"""
    if engine is None:
        return []
    out = engine(img)
    # v6: RapidOCROutput 对象（.boxes/.txts/.scores）
    if hasattr(out, "boxes") and hasattr(out, "txts"):
        boxes, txts, scores = out.boxes, out.txts, out.scores
        if boxes is None or txts is None:
            return []
        return list(zip(boxes, txts, scores))
    # v3: (result, elapse) 二元组
    if isinstance(out, tuple):
        return out[0] or []
    return out or []


def _ocr_line_quality(result, score_threshold=0.5):
    """统计 (有效行数, 低置信行数)，用来判断这一页是否模糊/低对比扫描。"""
    good = low = 0
    for item in result or []:
        try:
            if not str(item[1]).strip():
                continue
            if float(item[2]) >= score_threshold:
                good += 1
            else:
                low += 1
        except Exception:
            continue
    return good, low


def run_ocr_enhanced(engine, img):
    """低质量扫描页二次识别：先正常识别；只有整页无有效行或低置信行较多时，
    才把图像做灰度/自动对比度/轻度锐化增强后重试，取有效行更多的结果。

    清晰页只跑一次，零额外开销；只对模糊、发灰、对比度不足的页重试。
    增强仅用于第二次识别，不改写原图，也不改变图像尺寸（版面坐标不受影响）。
    """
    first = run_ocr(engine, img)
    good, low = _ocr_line_quality(first)
    if good > 0 and low < 2:
        return first
    try:
        import numpy as np
        from PIL import Image, ImageOps, ImageEnhance, ImageFilter
        src = img[:, :, :3] if getattr(img, "ndim", 0) == 3 else img
        im = Image.fromarray(src)
        if im.mode != "L":
            im = im.convert("L")
        im = ImageOps.autocontrast(im, cutoff=1)
        im = ImageEnhance.Contrast(im).enhance(1.35)
        im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=140, threshold=2))
        arr = np.asarray(im.convert("RGB"))
        second = run_ocr(engine, arr)
    except Exception:
        return first
    good2, _ = _ocr_line_quality(second)
    return second if good2 > good else first


def _ocr_result_to_lines(result, score_threshold=0.5):
    """把 OCR 结果（v3/v6 统一格式）转换为 (x0,y0,x1,y1,text) 行列表"""
    lines = []
    if result:
        for item in result:
            try:
                box, text, score = item[0], item[1], float(item[2])
                if score >= score_threshold and text.strip():
                    x0 = min(float(p[0]) for p in box)
                    y0 = min(float(p[1]) for p in box)
                    x1 = max(float(p[0]) for p in box)
                    y1 = max(float(p[1]) for p in box)
                    lines.append((x0, y0, x1, y1, text.strip()))
            except Exception:
                continue
    return lines


def _ocr_result_score(result):
    """OCR 结果综合质量分：有效行数 × 平均置信度，低置信行罚分。
    用于比较「原图」与「卷曲展平图」哪一次识别更可信；只做相对比较。"""
    good, low = _ocr_line_quality(result)
    scores = []
    for item in result or []:
        try:
            if str(item[1]).strip():
                scores.append(float(item[2]))
        except Exception:
            continue
    avg = (sum(scores) / float(len(scores))) if scores else 0.0
    return good * (0.5 + avg) - 2.0 * low


def image_number_key(path):
    """批量图片排序键：按文件名里的数字从小到大（001、002、010…）。

    没有数字的文件名排在最后、再按名称排，保证「全选一个纯图片文件夹」
    时的追加顺序就是书页顺序，不受资源管理器返回顺序影响。
    """
    import os
    import re
    name = os.path.basename(str(path))
    nums = [int(x) for x in re.findall(r"\d+", name)]
    return (nums or [1 << 30], name.lower())


def image_number_sorted(paths):
    """去重后按数字升序排好一组图片路径。"""
    return sorted(set(map(str, paths or [])), key=image_number_key)


def _baseline_detrend(lines):
    """卷曲页残余弯曲：减去「同一视觉行内框中心随 x 变化的共同二次趋势」。

    书页卷曲或斜拍时，一行文字的左右两端 y 不同，行中心是一条弧线；
    按中心 y 排序就会把上行右端和下行左端混在一起，出现错行 / 串行。
    这里先在粗分的视觉行内取「框中心 y 相对该行中位 y 的残差」，
    对所有残差拟合一条共同的二次曲线 f(x)，再把每个框的 y 减去 f(x)。
    正常页 f(x) 幅度极小，低于阈值直接原样返回，不会改变既有行序。
    """
    if len(lines) < 8:
        return lines
    try:
        import numpy as np
    except Exception:
        return lines
    try:
        ls = sorted(lines, key=lambda L: ((L[1] + L[3]) / 2.0, L[0]))
        cy = np.asarray([(L[1] + L[3]) / 2.0 for L in ls], dtype=np.float64)
        cx = np.asarray([(L[0] + L[2]) / 2.0 for L in ls], dtype=np.float64)
        heights = [L[3] - L[1] for L in ls if L[3] > L[1]]
        med_h = float(np.median(heights)) if heights else 20.0
        # 弯曲行的左右端 y 可差到一个字高以上，分行容差须按行高而非
        # 「相邻框中心差中位数」取值，否则同一行会被拆成多组、趋势估不出来。
        tol = max(4.0, med_h * 1.2)
        groups, cur = [], [0]
        for i in range(1, len(ls)):
            if cy[i] - cy[cur[-1]] <= tol:
                cur.append(i)
            else:
                groups.append(cur)
                cur = [i]
        groups.append(cur)
        meds = [float(np.median(cy[g])) for g in groups]
        d = np.diff(meds)
        d = d[d > 2.0]
        step = float(np.median(d)) if d.size else max(2.0 * med_h, 20.0)
        span = max(1.0, float(cx.max() - cx.min()))
        px, py = [], []
        for g in groups:
            if len(g) < 3:
                continue
            gi = np.asarray(g)
            if float(cx[gi].max() - cx[gi].min()) < 0.30 * span:
                continue
            med = float(np.median(cy[gi]))
            for i in g:
                px.append(cx[i])
                py.append(cy[i] - med)
        if len(px) < 10:
            return lines
        x, y = np.asarray(px), np.asarray(py)
        c0 = float((x.min() + x.max()) / 2.0)
        half = max(1.0, float((x.max() - x.min()) / 2.0))
        t = (x - c0) / half
        c = np.polyfit(t, y, 2)
        r = y - np.polyval(c, t)
        mad = float(np.median(np.abs(r - np.median(r))))
        keep = np.abs(r) <= max(1.5, 2.5 * mad)
        if keep.sum() >= 10:
            c = np.polyfit(t[keep], y[keep], 2)
        # 训练样本的 x 只覆盖部分行；外推到全图时二次项会爆炸（004.jpg
        # 曾把首行中心从 309 推到 -4134），必须把 t 夹回拟合区间。
        t_all = np.clip((cx - c0) / half, -1.0, 1.0)
        f = np.polyval(c, t_all)
        if float(np.max(np.abs(f))) < max(1.5, step * 0.10):
            return lines
        # 拉直一根弯曲基线只需要补偿「不到半行距」的偏移。幅度超过半行距，
        # 或校正后把原本单调的行序拧出大量逆序，说明拟合到的是斜拍/透视的
        # 整体倾斜而不是书页弯曲：此时一律放弃校正，保留原始 y 排序。
        # D:/测试 4 张斜拍书页就是这样被拧成「大量错字」的（实为行序错乱）。
        if float(np.max(np.abs(f))) > max(2.0, step * 0.5):
            return lines
        cy2 = cy - f
        back = sum(1 for i in range(len(cy2) - 1)
                   if cy2[i + 1] < cy2[i] - max(2.0, med_h * 0.15))
        if back > max(2, int(len(cy2) * 0.12)):
            return lines
        # 取到 0.01 像素：消除浮点残差，否则同一行碎片的中心 y 会差
        # 1e-14 而抢在 x 之前参与排序，反而把碎片顺序打乱。
        return [(L[0], round(float(L[1] - f[i]), 2), L[2],
                 round(float(L[3] - f[i]), 2), L[4])
                for i, L in enumerate(ls)]
    except Exception:
        return lines


def _order_image_ocr_lines(lines, width):
    """照片类输入的 OCR 行排序（与 PDF 扫描页口径不同，专治「相邻行串行」）。

    手机/相机拍书页时，RapidOCR 通常把「整行文字」给成一个检测框；受透视
    和倾斜影响，框高忽大忽小，行高中位数会被少数大框拉高。
    layout_order_lines 用「行高中位数 * 0.62」当同一视觉行容差，容差一旦
    超过真实行距，_merge_visual_lines 就会把上下相邻两行横向拼成一行，
    出现「教教学过程是学习者…」「…经营评估主要采用的方法…」这种看似
    大量错字的串行——单字识别其实是对的，是行序坏了。

    这里改用「相邻行纵向中心差的中位数」估计真实行距，容差取它的一半
    以内；并且只有 x 上确实不重叠、又紧邻的碎片才允许拼成一行（页眉
    「职业模块5」+「与」这类被拆开的同行文字仍能正确合起来）。
    """
    if not lines:
        return []
    # 卷曲 / 斜拍页：先把同一视觉行的弯曲基线拉直，再按中心 y 排序，
    # 否则上行右端与下行左端会交叉，造成串行与错行（详见 _baseline_detrend）。
    lines = _baseline_detrend(lines)
    ls = sorted(lines, key=lambda L: (round((L[1] + L[3]) / 2.0, 2), L[0]))
    centers = [(L[1] + L[3]) / 2.0 for L in ls]
    heights = sorted(L[3] - L[1] for L in ls if L[3] > L[1])
    med_h = heights[len(heights) // 2] if heights else 20.0
    # 同行碎片被拆成多个框时，相邻中心差里混着大量「碎片间距」，
    # 直接取中位数会把容差压到几像素、同行碎片反而合不起来。
    # 只保留大于半个字高的差，才是真实的「行距」。
    steps = sorted(centers[i + 1] - centers[i]
                   for i in range(len(centers) - 1)
                   if centers[i + 1] - centers[i] > max(2.0, med_h * 0.6))
    med_step = steps[len(steps) // 2] if steps else 0.0
    # 容差同时受「真实行距」与「行高」约束，取较小者，杜绝容差大于行距
    tol = (min(max(4.0, med_step * 0.45), max(4.0, med_h * 0.60))
           if med_step else max(4.0, med_h * 0.45))
    # 唱片封底/封面的「大字标题 + 副标题」「logo + 版权小字」常常只隔
    # 十几像素就变成另一栏文字；旧值 med_h*1.20 会把它们横向拼成一行
    # （「陈洁丽拥有迷人的声线…」「DXD dsc版权所有翻版必究」），读起来
    # 就是错行。收紧到 0.82 倍行高后，真同行碎片的短间隔仍能合上。
    x_gap = max(10.0, med_h * 0.82)
    # 允许同行碎片有少量 x 重叠（OCR 框贴合不准），但整行框重叠几百像素
    # 必须排除：dx = 后一框左边缘 - 前一框右边缘，整行框会是很大的负数。
    overlap_tol = max(4.0, med_h * 0.35)
    out, buf, last_cy = [], [], None

    def flush():
        if buf:
            buf.sort(key=lambda L: L[0])
            out.append(_join_fragments([b[4] for b in buf]))

    for L in ls:
        cy = (L[1] + L[3]) / 2.0
        dx = L[0] - buf[-1][2] if buf else 0.0
        near = bool(buf) and (-overlap_tol <= dx <= x_gap)
        # 竖排文字：每个字列是一个窄高框，同一 y 带里有多列，横向拼起来
        # 就成了「雨林唱片陈洁丽演唱」这种假串行。竖排列一律单独成行。
        if near and buf:
            vw_a = buf[-1][2] - buf[-1][0]
            vh_a = buf[-1][3] - buf[-1][1]
            vw_b = L[2] - L[0]
            vh_b = L[3] - L[1]
            if (vh_a > max(60.0, vw_a * 2.0)
                    or vh_b > max(60.0, vw_b * 2.0)):
                near = False
        # 两个框在 x 上重叠且高度差超过 1.45 倍时，多半是「大字标题」
        # 与「普通文字行」被误判成同一视觉行的碎片，不要横向拼接。
        if near and dx < 0 and buf:
            h1 = buf[-1][3] - buf[-1][1]
            h2 = L[3] - L[1]
            if min(h1, h2) > 0 and max(h1, h2) / min(h1, h2) > 1.45:
                near = False
        if last_cy is not None and abs(cy - last_cy) <= tol and near:
            buf.append(L)
        else:
            flush()
            buf, last_cy = [L], cy
    flush()
    return out


def _drop_margin_fragments(lines, width):
    """手机拍摊开的书页：剔除画面边缘露出的「相邻页/页边碎片」文字栏。

    拍摄整本书时，镜头常把左边或右边另一页的边缘一起拍进去。这些碎片
    文字框贴着图像边缘、又短又碎，交给版面排序后会被当成独立一栏，和正
    文同一视觉行横向拼在一起，出现「标读贵例」「模仿装件分组息系」这类
    看似大量错字的乱码行——其实单字识别置信度很高，是串栏造成的。

    做法：把文本行的 x 覆盖范围投影到直方图，用「连续空白」找出栏间
    隙；只剔除紧贴画面左右边缘、宽度很窄、字数远少于主栏的段。真正的
    双栏排版（两栏都很宽、字数相当）不受影响，PDF 扫描页流程不调用本函数。
    """
    n = len(lines)
    if n < 8 or not width or width <= 0:
        return lines
    bins = 60
    hist = [0] * bins
    for x0, _y0, x1, _y1, _t in lines:
        a = max(0, min(bins - 1, int(float(x0) / width * bins)))
        b = max(0, min(bins - 1, int(float(x1) / width * bins)))
        for k in range(a, b + 1):
            hist[k] += 1
    # 手机拍书页时，相邻页只露出很窄一条，与主栏之间常常只有 1~2 格
    # （约画面 2~3% 宽）的空隙，阈值不能定得太宽。
    segs, start = [], None
    for k in range(bins):
        if hist[k] == 0:
            if start is None:
                start = k
        else:
            if start is not None:
                if k - start >= 1 and start > 0:
                    segs.append((0, start, k))   # (前段起点, 间隙起点, 间隙终点)
                start = None
    if not segs:
        return lines
    # 按间隙切分 x 轴，得到 [(bin起, bin止), ...]
    cuts = [0]
    for _s, g0, g1 in segs:
        cuts.extend((g0, g1))
    cuts.append(bins)
    ranges = []
    for i in range(0, len(cuts), 2):
        lo, hi = cuts[i], cuts[i + 1] if i + 1 < len(cuts) else bins
        if hi > lo:
            ranges.append((lo, hi))
    if len(ranges) < 2:
        return lines
    groups = [[] for _ in ranges]
    for idx, (x0, _y0, x1, _y1, t) in enumerate(lines):
        cx = (float(x0) + float(x1)) / 2.0
        k = max(0, min(bins - 1, int(cx / width * bins)))
        for gi, (lo, hi) in enumerate(ranges):
            if lo <= k < hi:
                groups[gi].append(idx)
                break
    stat = lambda g: (sum(len(str(lines[i][4])) for i in g), len(g))
    main = max(groups, key=lambda g: stat(g)[0])
    main_chars = stat(main)[0]
    drop = set()
    for gi, (lo, hi) in enumerate(ranges):
        g = groups[gi]
        chars, cnt = stat(g)
        seg_w = (hi - lo) / float(bins)
        edge = (lo == 0) or (hi == bins)
        # 唱片封底/内页的左右窄栏常是厂牌竖排大字（KOCH / SCHWANN /
        # KRENEK）、「The Complete」「Alle Werke」这类多词标题，或曲目时间表。
        # 它们同样贴边、字数少于主栏，按旧条件会被当成「相邻页碎片」整栏删掉，
        # 用户看到的就是漏字。只有每行都是「无空格、不超过 4 字」的真碎片
        # 才允许剔除；组内出现任何长行 / 多词行时整组保留。
        tiny = all(len(str(lines[i][4]).strip()) <= 4
                   and " " not in str(lines[i][4]).strip() for i in g)
        if (edge and seg_w < 0.20 and cnt >= 3 and tiny
                and chars < main_chars * 0.40
                and sum(float(lines[i][2]) - float(lines[i][0]) for i in g) / cnt
                < width * 0.25):
            drop.update(g)
    # 保险：一次剔掉过半正文，说明判定不可靠，宁可保留原样
    if not drop or len(drop) > n * 0.45:
        return lines
    return [l for i, l in enumerate(lines) if i not in drop]


def read_image(src, ocr_engine=None, with_elements=False):
    """把一张图片当作单页扫描件做本地 OCR，返回 (识别文本, 错误信息)。

    走 run_ocr_enhanced：清晰图只识别一次；手写 / 模糊 / 低对比图会自动
    灰度 + 自动对比度 + 轻度锐化后再识别，取有效行更多的结果，用户无感。
    版面用 layout_order_lines 排序，与 PDF 扫描页识别口径一致。
    with_elements=True 时返回 (文本, 错误信息, 图文元素流)：书页里的彩色
    插图从原图裁出、按原位置插在文字行之间，供导出文稿保留原图。
    """
    try:
        from PIL import Image
        import numpy as np
        # 苹果原相机 HEIC/HEIF：PIL 需先注册 pillow-heif 解码器才能打开；
        # 解码器随安装包分发，缺失时退回普通 PIL 格式，不影响其它图片。
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:2885")
        im = Image.open(str(src))
        # 手机照片常带 EXIF 旋转，先按方向摆正再识别
        try:
            from PIL import ImageOps
            im = ImageOps.exif_transpose(im)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:2892")
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        # 超高像素照片（扫描件 / 单反翻拍）先等比缩到安全边长：
        # OCR 检测模型本身会把图缩到 ~1000px，原尺寸只带来数倍内存与耗时，
        # 大图还容易触发引擎/预处理分配超大临时数组导致 MemoryError。
        # 版面坐标全程在同一张缩放图上，不影响行序；「显示原图」读的是原文件。
        try:
            W, H = im.size
            if max(W, H) > 3600:
                s = 3600.0 / max(W, H)
                im = im.resize((max(1, int(W * s)), max(1, int(H * s))),
                               Image.Resampling.LANCZOS)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:2906")
        img = np.asarray(im)
    except Exception as e:
        return "", "图片打不开：%s" % e

    if ocr_engine is None:
        try:
            loaded = load_ocr_engine()
            ocr_engine = (loaded[0] if isinstance(loaded, tuple) else loaded)
        except Exception as e:
            return "", "本地 OCR 引擎不可用：%s" % e
    if ocr_engine is None:
        return "", "本地 OCR 引擎不可用，请检查 rapidocr 安装"

    # 书页拍摄卷曲（曲面畸变）：先检测并展平，只在「明显卷曲且展平有效」
    # 时启用；展平图与原图各识别一次，按有效行数与置信度取更优的结果。
    flat_img = None
    try:
        import moxiang_page_dewarp as DEW
        flat_img = DEW.dewarp_page(img)
    except Exception:
        flat_img = None
    try:
        result = run_ocr_enhanced(ocr_engine, img)
    except MemoryError:
        # 极少数超大图在引擎内部仍要分配大临时数组；再缩一半兜底，
        # 保证「打不开/内存不足」有明确提示而不是整个识别流程抛异常。
        try:
            im2 = Image.fromarray(img[:, :, :3] if getattr(img, "ndim", 0) == 3 else img)
            im2 = im2.resize((max(1, im2.width // 2), max(1, im2.height // 2)),
                             Image.Resampling.LANCZOS)
            img = np.asarray(im2)
            flat_img = None
            result = run_ocr_enhanced(ocr_engine, img)
        except MemoryError:
            return "", "图片太大，内存不足，无法识别；请先缩小图片再试"
    if flat_img is not None:
        try:
            alt = run_ocr_enhanced(ocr_engine, flat_img)
            if _ocr_result_score(alt) > _ocr_result_score(result) + 0.05:
                result, img = alt, flat_img
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:2948")
    # 唱片封面 / CD 内页：大字被拆成的单字母、半截词、低置信碎片先剔除，
    # 否则混进正文就像「大量错字」。只在单张图片输入这一条路径生效。
    try:
        import moxiang_cover_ocr as COV
        # 检测模型把紧凑双栏的左右两行连成一个超宽框时，回到原图切开重识别，
        # 否则排序再准也拆不开框内已经串在一起的左右半句。
        try:
            result = COV.split_wide_boxes(ocr_engine, img, result)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:2958")
        result = [x for x in result
                  if not COV.is_fragment(x[1], float(x[2]) if len(x) > 2 else 1.0)]
        # 低置信行单独放大重识别（只换明显更可信的），修繁体/艺术字形近错字
        result = COV.rerun_low_conf(ocr_engine, img, result)
    except Exception:
        COV = None
    lines = _ocr_result_to_lines(result)
    h, w = img.shape[:2]
    # 唱片封底把曲目编号单独印成一列时，编号框与曲名框基线错开，
    # 事前并回同一行，既不丢编号也不让编号单独占一行（详见 cover_ocr）。
    if COV is not None and lines:
        try:
            lines = COV.attach_track_numbers(lines, w)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:2973")
    # 拍摊开的书页时，画面边缘的相邻页碎片会被版面排序当成一栏，
    # 与正文同一行横向拼接，看起来像「错字很多」。先剔除这类边缘碎片栏。
    lines = _drop_margin_fragments(lines, w)

    # 唱片封底曲目表常是左右两栏：不能把两栏同一高度的文字横向拼成一行。
    # 有明确栏间隙证据时走分栏排序，否则完全沿用原来的照片行排序。
    cover_lines = None
    if COV is not None and lines:
        try:
            cover_lines, used = COV.order_cover_lines(lines, w)
            if not used:
                cover_lines = None
        except Exception:
            cover_lines = None
    if cover_lines is not None:
        text = "\n".join(cover_lines)
    elif lines:
        # 单行/少量水平排列文字（如书名、标题图、一行标语）：OCR 会把同一行
        # 拆成多个文本框，layout_order_lines 的栏位判定偶尔把左右顺序弄反。
        # 若所有行的纵向中心落在同一条水平带内，直接按 x 排序拼成一行。
        centers = [(y0 + y1) / 2.0 for (x0, y0, x1, y1, _t) in lines]
        band = max(centers) - min(centers)
        avg_h = sum((y1 - y0) for (x0, y0, x1, y1, _t) in lines) / float(len(lines))
        if band <= max(8.0, avg_h * 0.6):
            ordered = [t for (_x0, _y0, _x1, _y1, t)
                       in sorted(lines, key=lambda L: L[0])]
            text = " ".join(ordered)
        else:
            # 照片类输入走专用排序：用真实行距而不是行高中位数定容差，
            # 避免把上下相邻两行拼成一行（详见 _order_image_ocr_lines）。
            ordered = _order_image_ocr_lines(lines, w)
            text = "\n".join(ordered)
    else:
        text = ""
    # 港台版唱片封面整页繁体时，混入的简体字（二次识别/模型字形不稳造成）
    # 读起来就是错字；按整页多数派统一回转，简繁本来就混排时不动。
        if COV is not None:
            try:
                text = COV.refine_text(text)
                # 唱片图片专用保守清理：图形噪声行、破折号冒充「一」、
                # 被切开的 ISRC/ISBN 前缀。普通书页照片不会命中这些规则。
                text = COV.clean_text(text)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:3017")
    err = "" if text.strip() else "这张图片里没有识别到文字"
    if with_elements:
        try:
            cboxes = detect_image_regions(img)
        except Exception:
            cboxes = []
        try:
            els = _image_ocr_elements(text, lines, cboxes, img)
        except Exception:
            els = [("text", l) for l in str(text or "").split("\n") if l.strip()]
        return text, err, els
    return text, err


def ocr_pdf_page(page, ocr_engine, dpi=200):
    """对扫描页做本地 OCR + 版面分析（消除串栏）"""
    pix = page.get_pixmap(dpi=dpi)
    import numpy as np
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        img = img[:, :, :3]
    result = run_ocr_enhanced(ocr_engine, img)
    lines = _ocr_result_to_lines(result)
    scale = pix.width / float(page.rect.width or 1)
    tables = detect_page_tables(page, scale=scale, img=img)
    ordered = layout_order_lines(lines, width=pix.width, tables=tables)
    return "\n".join(ordered)


# 引擎优先级：PP-OCRv6（rapidocr 3.x，本地最高精度）> PP-OCRv3（rapidocr_onnxruntime）
V6_ENV = r"D:\墨香电子书转换工坊工作区\temp\rapidocr3env"

def _v6_candidate_dirs():
    """PP-OCRv6 包（rapidocr 3.x + 模型）的搜索路径，按优先级排列。

    安装版：包随程序放在 {app}\rapidocr_v6（src 的上一级目录）。
    开发版：保留原临时环境路径，方便本机继续调试。
    """
    dirs = []
    try:
        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dirs.append(os.path.join(app_root, "rapidocr_v6"))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:3061")
    dirs.append(V6_ENV)
    return [d for d in dirs if os.path.isdir(d)]


# GPU 加速状态：'' 未请求 / 'ok' 已生效 / 'fallback' 静默回退 CPU（不中断转换）
OCR_DML_STATUS = ""
OCR_DML_PROBE_ERR = ""
# 多进程 worker 的引擎参数（spawn 子进程通过 initializer 注入）
_OCR_WORKER_CFG = {"threads": None, "use_dml": False}


def _dml_probe_load(factory, params):
    """构造引擎期间监听实际创建的 ORT 会话，读回真正生效的 provider。

    RapidOCR 3.x 把会话藏在 C 扩展对象里，递归 vars() 取不到；
    包装 onnxruntime.InferenceSession 才能可靠戳破「静默回退 CPU」。
    """
    import onnxruntime as ort
    created = []
    orig = ort.InferenceSession

    def spy(*args, **kwargs):
        sess = orig(*args, **kwargs)
        try:
            created.append(list(sess.get_providers()))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:3088")
        return sess

    ort.InferenceSession = spy
    try:
        eng = factory(params=params)
    finally:
        ort.InferenceSession = orig
    return eng, created


def _ocr_worker_init(threads=None, use_dml=False):
    """ProcessPoolExecutor 子进程初始化：把性能档与 GPU 开关带进子进程。"""
    global _OCR_WORKER_CFG
    _OCR_WORKER_CFG = {"threads": threads, "use_dml": bool(use_dml)}


def _engine_providers(eng):
    """直接读引擎内 ORT 会话真正生效的 provider 列表（不依赖 import hook）。

    RapidOCR 3.x 的 det/cls/rec 是懒加载子模块；会话藏在
    eng.text_det.session.session（OrtInferSession.session 才是 InferenceSession）。
    之前的做法是在 import rapidocr 前 hook onnxruntime.InferenceSession，
    但 rapidocr 一旦被缓存，第二次调用 load_ocr_engine 就抓不到会话，
    误判成 fallback —— 这正是「4060 显卡开了 GPU 却提示降级 CPU」的根因。
    这里改为直接向引擎要真实会话，任何调用顺序都准确。
    """
    provs = []
    try:
        for part in ("text_det", "text_cls", "text_rec"):
            holder = getattr(eng, part, None)
            if holder is None:
                continue
            sess = getattr(holder, "session", None)
            if sess is None:
                continue
            # OrtInferSession.session 是真正的 onnxruntime.InferenceSession
            real = getattr(sess, "session", sess)
            getter = getattr(real, "get_providers", None)
            if callable(getter):
                for p in (getter() or []):
                    if p not in provs:
                        provs.append(p)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:3132")
    return provs


def _dml_status_from_engine(eng):
    """根据引擎真实 provider 得出 GPU 状态：'ok' / 'fallback'。"""
    return "ok" if any("DmlExecutionProvider" in p
                       for p in _engine_providers(eng)) else "fallback"


def load_ocr_engine(threads=None, use_dml=False, probe=True):
    """加载本地 OCR 引擎：优先 PP-OCRv6，回退 PP-OCRv3。
    返回 (engine, version) 二元组，兼容旧代码只取第一个值。
    threads: 引擎内推理线程数，None 用自适应值。
    use_dml: 启用 Windows DirectML（调用独显/核显 GPU），不联网、不需要 CUDA。
    probe: 构造后立刻跑一张空白图，把 det/cls/rec 三个 ORT 会话建出来并
           读出真实 provider（转换工坊要据此提示「GPU 未生效」）。阅读器
           传 probe=False 省掉这次额外建会话+空白推理，让会话在第一页真实
           识别时随识别一起建立，减少首次 GPU 初始化的瞬时资源峰值。
    """
    global OCR_DML_STATUS, OCR_DML_PROBE_ERR
    OCR_DML_STATUS = ""
    OCR_DML_PROBE_ERR = ""
    # GPU 模式下神经网络在显卡上跑，CPU 只需 1 线程做前后处理；
    # 仍吃满 8~10 线程正是转换时「CPU 卡死」的根因。
    eff_threads = 1 if use_dml else int(threads or HW.get("threads", 8))
    # 说明：GPU 是否生效，构造引擎后直接读引擎内 ORT 会话的真实 provider
    # （见 _engine_providers / _dml_status_from_engine）。不再 hook
    # onnxruntime.InferenceSession —— 那招只在首次 import rapidocr 前有效，
    # 第二次加载后误报 fallback，导致「4060 显卡开 GPU 却提示降级 CPU」。
    # 1) 尝试 PP-OCRv6（rapidocr 3.x，独立环境）
    for env_dir in _v6_candidate_dirs():
        if env_dir not in sys.path:
            sys.path.insert(0, env_dir)
        try:
            from rapidocr import RapidOCR as RapidOCR6
            params = {
                "Global.max_side_len": 4000,
                "Global.text_score": 0.5,
                "EngineConfig.onnxruntime.intra_op_num_threads": eff_threads,
            }
            if use_dml:
                params["EngineConfig.onnxruntime.use_dml"] = True
            eng = RapidOCR6(params=params)
            if use_dml and probe:
                # RapidOCR 3.x 的 det/cls/rec 是懒加载：构造时不建会话，
                # 必须跑一次极小图把会话真正建出来，才读得到实际 provider。
                # 空白图只触发检测模型，日志会有一条「检测结果为空」，属预期。
                try:
                    import numpy as np
                    eng(np.zeros((64, 64, 3), dtype=np.uint8))
                except Exception as we:
                    OCR_DML_PROBE_ERR = str(we)
                OCR_DML_STATUS = _dml_status_from_engine(eng)
            setattr(eng, "_moxiang_version", "PP-OCRv6")
            return eng, "PP-OCRv6"
        except Exception as e:
            _last_err = str(e)
            if env_dir in sys.path:
                sys.path.remove(env_dir)
    if use_dml:
        OCR_DML_STATUS = "fallback"
    # 2) 回退 PP-OCRv3
    # 老引擎不读外部线程参数，默认会按 CPU 核数开满 intra-op 线程，把整机
    # 拖慢（读屏/界面也抢不到时间片）。构造期临时包一层 SessionOptions，
    # 强制使用上面算好的 eff_threads（DML 模式下为 1），构造完立即还原。
    try:
        from rapidocr_onnxruntime import RapidOCR
        _r3u = None
        _orig_so = None
        try:
            import rapidocr_onnxruntime.utils as _r3u
            _orig_so = _r3u.SessionOptions

            def _limited_so(*a, **k):
                so = _orig_so(*a, **k)
                try:
                    so.intra_op_num_threads = max(1, int(eff_threads))
                    so.inter_op_num_threads = 1
                except Exception:
                    pass
                return so
            _r3u.SessionOptions = _limited_so
        except Exception:
            _r3u = None
        try:
            eng = RapidOCR()
        finally:
            if _r3u is not None and _orig_so is not None:
                _r3u.SessionOptions = _orig_so
        setattr(eng, "_moxiang_version", "PP-OCRv3")
        return eng, "PP-OCRv3"
    except Exception:
        return None, None


_MP_NOCONSOLE_PATCHED = False
_MP_PATCH_ERROR = ""       # 补丁失败原因，供界面与诊断读取，绝不静默吞掉


def _patch_mp_no_console():
    """Windows 下 multiprocessing spawn 用 _winapi.CreateProcess 直接起解释器，
    没带 CREATE_NO_WINDOW；解释器是 python.exe（控制台程序）时每起一个 OCR
    子进程就弹一个黑色终端窗口，且不随主窗口隐藏。

    只替换 popen_spawn_win32 模块内的 _winapi 引用为代理，给 spawn 出来的
    子进程加 CREATE_NO_WINDOW；不改主程序其它 CreateProcess，也不碰
    stdout/stderr 管道（OCR 多进程靠管道回传识别结果，不能被 detach 掉）。
    """
    global _MP_NOCONSOLE_PATCHED, _MP_PATCH_ERROR
    if _MP_NOCONSOLE_PATCHED:
        return
    try:
        import multiprocessing.popen_spawn_win32 as _psw

        class _NoConsoleWinapi:
            def __init__(self, real):
                object.__setattr__(self, "_real", real)

            def __getattr__(self, name):
                return getattr(object.__getattribute__(self, "_real"), name)

            def CreateProcess(self, *args, **kwargs):
                a = list(args)
                if len(a) >= 6:
                    a[5] = int(a[5] or 0) | 0x08000000  # CREATE_NO_WINDOW
                elif "creationflags" in kwargs:
                    kwargs["creationflags"] = \
                        int(kwargs["creationflags"] or 0) | 0x08000000
                else:
                    kwargs["creationflags"] = 0x08000000
                return object.__getattribute__(self, "_real").CreateProcess(
                    *a, **kwargs)

        object.__setattr__(_psw, "_winapi", _NoConsoleWinapi(_psw._winapi))
        _MP_NOCONSOLE_PATCHED = True
    except Exception:
        # 补丁失败时黑色终端窗口会悄悄回来，必须留下可查的痕迹。
        # 写进用户数据目录的诊断日志，并把原因留在模块变量里供界面播报。
        import traceback
        _MP_PATCH_ERROR = traceback.format_exc()
        try:
            import time as _time
            _pd = os.environ.get("MOXIANG_PORTABLE_DATA")
            _d = (Path(_pd) / "缓存" if _pd else
                  Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME)
            _d.mkdir(parents=True, exist_ok=True)
            with open(_d / "mp_patch_error.log", "a", encoding="utf-8") as _f:
                _f.write("[%s] %s\n" % (
                    _time.strftime("%Y-%m-%d %H:%M:%S"), _MP_PATCH_ERROR))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:3255")


def _ensure_mp_executable():
    """GUI 用 pythonw 启动时，多进程子解释器没有标准流（stdout/stderr 为 None），
    OCR 子进程会静默失败——每页返回空串，最后输出一本空白书。
    实测：改用同目录的 python.exe 作为子进程解释器后恢复正常。
    同时给 spawn 注入 CREATE_NO_WINDOW，避免 python.exe 弹出黑色终端窗口。
    """
    try:
        _patch_mp_no_console()
        import multiprocessing as _mp
        exe = sys.executable or ""
        if exe.lower().endswith("pythonw.exe"):
            cand = os.path.join(os.path.dirname(exe), "python.exe")
            if os.path.exists(cand):
                _mp.set_executable(cand)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:3273")


_OCR_WORKER = None   # 每个子进程内缓存一个引擎实例

def _dedup_page_marker(els):
    """跨页切分后两半各带一个 ("page", n)，合并成一个并放到页尾。

    一页两个分章标记会让 EPUB 把同一页切成两章（后一章只剩右半边），
    所以只留最后一个；位置留在页尾，跨页接缝仍被认作页界。
    """
    marks = [e for e in els if e[0] == "page"]
    if len(marks) <= 1:
        return els
    out = [e for e in els if e[0] != "page"]
    out.append(marks[-1])
    return out


def _spread_blocks(lines, img, cboxes, w, h):
    """横排跨页拼版拆成左右两块，返回 [(lines, img, cboxes, sub_w)]。

    平摊扫描的一页图里有两个书页，横排时左右页同一高度的行会被当分栏，
    栏内合并段落会把两页的句子接成一句（跨页串行）。切开后每半各走一遍
    分栏，左页读完再读右页。

    不切的情况一律原样返回一块（调用方不需要分支）：
      · 无文字 / 版面模块缺失 / 判不出中缝
      · 竖排页：按列右→左输出，右页天然在前，不存在跨页合并
    """
    one = [(lines, img, cboxes, w, 0)]
    if not lines:
        return one
    try:
        import moxiang_layout_pro as LAY
        if LAY.is_vertical_layout(lines):
            return one
        xc = LAY.detect_spread(lines, w, h)
    except Exception:
        return one
    if not xc:
        return one
    ci = int(round(xc))
    if ci < 0.30 * w or ci > 0.70 * w:
        return one
    L, R = [], []
    for l in lines:
        try:
            cx = (float(l[0]) + float(l[2])) / 2.0
        except Exception:
            continue
        if cx < ci:
            L.append(list(l))
        else:
            row = list(l)
            row[0] = float(row[0]) - ci
            row[2] = float(row[2]) - ci
            R.append(row)
    if not L or not R:
        return one
    out = []
    for sub_lines, x0 in ((L, 0), (R, ci)):
        sub_w = ci if x0 == 0 else w - ci
        if img is None:
            sub_img = None
        elif getattr(img, 'ndim', 0) >= 2:
            sub_img = img[:, x0:x0 + sub_w]
        else:
            sub_img = img
        sub_cb = []
        for b in (cboxes or []):
            try:
                cx = (float(b[0]) + float(b[2])) / 2.0
                inside = (cx < ci) if x0 == 0 else (cx >= ci)
                if not inside:
                    continue
                if x0:
                    sub_cb.append((float(b[0]) - x0, float(b[1]),
                                   float(b[2]) - x0, float(b[3])))
                else:
                    sub_cb.append((float(b[0]), float(b[1]),
                                   float(b[2]), float(b[3])))
            except Exception:
                continue
        out.append((sub_lines, sub_img, sub_cb, sub_w, x0))
    return out


def _ocr_page_worker(src, page_index, dpi=200, ad_filter=True,
                     figure_text=False):
    """多进程 worker：处理单页扫描 OCR（模块级函数，可被 pickle）"""
    global _OCR_WORKER
    if _OCR_WORKER is None:
        loaded = load_ocr_engine(_OCR_WORKER_CFG.get("threads"),
                                 _OCR_WORKER_CFG.get("use_dml", False))
        _OCR_WORKER = loaded[0] if isinstance(loaded, tuple) else loaded
        if _OCR_WORKER is None:
            return "", False
    import fitz
    import numpy as np
    doc = fitz.open(src)
    try:
        page = doc[page_index]
        pix = page.get_pixmap(dpi=dpi)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 4:
            img = img[:, :, :3]
        result = run_ocr_enhanced(_OCR_WORKER, img)
        lines = _ocr_result_to_lines(result)
        try:
            import moxiang_layout_pro as LAY
        except Exception:
            LAY = None
        vert = bool(lines) and _is_vertical_layout(lines)
        if LAY is not None and lines:
            # 与 EPUB 同一套版面重建：按栏合并成自然段，读屏不再一行一顿
            parts = []
            for bl in _spread_blocks(lines, img, None, pix.width, pix.height):
                bl_gray = bl[1][:, :, 0] if getattr(bl[1], "ndim", 0) == 3 else bl[1]
                parts.append(LAY.page_text(LAY.build_page(
                    bl[0], bl[3], pix.height, gray=bl_gray,
                    ad_filter=ad_filter, vertical=vert,
                    figure_text=figure_text)))
            return "\n".join(p for p in parts if p), vert
        scale = pix.width / float(page.rect.width or 1)
        tables = detect_page_tables(page, scale=scale, img=img)
        ordered = layout_order_lines(lines, width=pix.width, tables=tables)
        return "\n".join(ordered), vert
    finally:
        doc.close()


def _ocr_page_worker_img(src, page_index, dpi=300, ad_filter=True,
                         figure_text=False):
    """EPUB 用 worker：返回 [(kind, val)]，图片为 (key, jpeg_bytes, "jpg")。

    走 moxiang_layout_pro 的版面重建：按「跨栏横条」切水平带、带内分栏、
    栏内合并自然段，无线框表格按行对齐，插图只裁不含正文的块。
    旧实现是一行一段，翻页时页尾会重复、表格价格错位，已不再使用。
    """
    global _OCR_WORKER
    if _OCR_WORKER is None:
        loaded = load_ocr_engine(_OCR_WORKER_CFG.get("threads"),
                                 _OCR_WORKER_CFG.get("use_dml", False))
        _OCR_WORKER = loaded[0] if isinstance(loaded, tuple) else loaded
        if _OCR_WORKER is None:
            return [], False
    import fitz
    import numpy as np
    doc = fitz.open(src)
    try:
        page = doc[page_index]
        pix = page.get_pixmap(dpi=dpi)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 4:
            img = img[:, :, :3]
        lines = _ocr_result_to_lines(run_ocr_enhanced(_OCR_WORKER, img))
        if not lines:
            return [], False
        vert = False
        try:
            import moxiang_layout_pro as LAY
        except Exception:
            LAY = None
        if LAY is None:
            # 版面模块缺失时退回旧排序，宁可排得糙也不能整页丢
            tables = detect_page_tables(page, scale=pix.width / float(page.rect.width or 1),
                                        img=img)
            return [("text", t) for t in layout_order_lines(
                lines, width=pix.width, tables=tables)], False
        vert = LAY.is_vertical_layout(lines)
        try:
            cboxes = detect_image_regions(img)
        except Exception:
            cboxes = []
        out = []
        fig_no = 0
        for bl_lines, bl_img, bl_cb, bl_w, _x0 in _spread_blocks(
                lines, img, cboxes, pix.width, pix.height):
            bl_gray = bl_img[:, :, 0] if bl_img.ndim == 3 else bl_img
            els = LAY.build_page(bl_lines, bl_w, pix.height,
                                 page_no=page_index + 1, gray=bl_gray,
                                 img_boxes=bl_cb, ad_filter=ad_filter,
                                 vertical=vert, figure_text=figure_text)
            for kind, val in els:
                if kind == "img":
                    jpg = _crop_figure_jpeg(bl_img, val)
                    if not jpg:
                        continue
                    fig_no += 1
                    out.append(("img", ("p%d_f%d" % (page_index, fig_no), jpg, "jpg")))
                elif kind == "table":
                    out.append(("table", list(val)))
                else:
                    out.append((kind, val))
        return _dedup_page_marker(out), vert
    finally:
        doc.close()


def _page_elements_inproc(doc, i, dpi, ocr_engine, figure_text=False):
    """单进程兜底的「一页 → 图文元素」，与 _ocr_page_worker_img 同一套版面重建。

    并行 OCR 失败（内存不足最常见的表现）后如果退回旧的 layout_order_lines，
    出来的书是一行一段、表格错位——用户看到的就是「换一种情况就差很多」。
    两条路径必须共用 layout_pro，质量才一致。
    """
    import numpy as np
    pix = doc[i].get_pixmap(dpi=max(int(dpi or 200), 300))
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        img = img[:, :, :3]
    lines = _ocr_result_to_lines(run_ocr_enhanced(ocr_engine, img))
    if not lines:
        return [], False
    try:
        import moxiang_layout_pro as LAY
    except Exception:
        LAY = None
    if LAY is None:
        return [("text", t) for t in layout_order_lines(lines, width=pix.width)], False
    vert = LAY.is_vertical_layout(lines)
    try:
        cboxes = detect_image_regions(img)
    except Exception:
        cboxes = []
    out, fig_no = [], 0
    for bl_lines, bl_img, bl_cb, bl_w, _x0 in _spread_blocks(
            lines, img, cboxes, pix.width, pix.height):
        bl_gray = bl_img[:, :, 0] if bl_img.ndim == 3 else bl_img
        els = LAY.build_page(bl_lines, bl_w, pix.height, page_no=i + 1,
                             gray=bl_gray, img_boxes=bl_cb, vertical=vert,
                             figure_text=figure_text)
        for kind, val in els:
            if kind == "img":
                jpg = _crop_figure_jpeg(bl_img, val)
                if not jpg:
                    continue
                fig_no += 1
                out.append(("img", ("p%d_f%d" % (i, fig_no), jpg, "jpg")))
            elif kind == "table":
                out.append(("table", list(val)))
            else:
                out.append((kind, val))
    return _dedup_page_marker(out), vert


def _layout_page_items(page, engine, dpi=200):
    """单页 OCR + 版面排序，返回 (阅读顺序全文, [(text, x0,y0,x1,y1)], 是否竖排)。

    第二个元素供「原版式 PDF」写不可见文字层用：bbox 为图像坐标，
    与 layout_order_lines 的输出顺序严格一致，读屏按序朗读不串栏。
    第三个元素是竖排标记：竖排页写文字层时不做「短标题归页尾」重排。
    """
    pix = page.get_pixmap(dpi=dpi)
    import numpy as np
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        img = img[:, :, :3]
    lines = _ocr_result_to_lines(run_ocr_enhanced(engine, img))
    vert = bool(lines) and _is_vertical_layout(lines)
    blocks = _spread_blocks(lines, img, None, pix.width, pix.height)
    if len(blocks) == 1:
        scale = pix.width / float(page.rect.width or 1)
        tables = detect_page_tables(page, scale=scale, img=img)
        ordered = layout_order_lines(lines, width=pix.width, tables=tables,
                                     keep_header=True)
        return ("\n".join(ordered), _text_layer_items(lines, ordered), vert)
    # 横排跨页：每半各排一次，bbox 加回半页偏移，文字层与画面位置仍然对得上
    texts, items = [], []
    for bl_lines, bl_img, _cb, bl_w, x0 in blocks:
        ordered = layout_order_lines(bl_lines, width=bl_w, keep_header=True)
        texts.append("\n".join(ordered))
        for it in _text_layer_items(bl_lines, ordered):
            a1, a3 = it[1], it[3]
            if x0 and a1 is not None and a3 is not None:
                a1, a3 = a1 + x0, a3 + x0
            items.append((it[0], a1, it[2], a3, it[4]))
    return ("\n".join(t for t in texts if t), items, vert)


def _ocr_page_layout_worker(src, page_index, dpi=200, ad_filter=True,
                             figure_text=False):
    """原版式 PDF 用 worker：返回 (全文, 带 bbox 的阅读顺序文字)。

    ad_filter 在此仅占位（保持与其他 worker 同一调用签名）：原版式路径的
    广告/水印统一由 convert 主进程的 filter_repeated_watermarks 处理。
    """
    global _OCR_WORKER
    if _OCR_WORKER is None:
        loaded = load_ocr_engine(_OCR_WORKER_CFG.get("threads"),
                                 _OCR_WORKER_CFG.get("use_dml", False))
        _OCR_WORKER = loaded[0] if isinstance(loaded, tuple) else loaded
        if _OCR_WORKER is None:
            return "", []
    import fitz
    doc = fitz.open(src)
    try:
        return _layout_page_items(doc[page_index], _OCR_WORKER, dpi)
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# EPUB / TXT 处理
# ---------------------------------------------------------------------------
def read_epub_text(path):
    """读取 EPUB 正文文字"""
    try:
        from ebooklib import epub
        from bs4 import BeautifulSoup
    except ImportError:
        return None, "缺少 ebooklib/beautifulsoup4"
    try:
        book = epub.read_epub(str(path))
        parts = []
        for item in book.get_items():
            if item.get_type() == 9:  # DOCUMENT
                soup = BeautifulSoup(item.get_content(), "html.parser")
                for tag in soup(["script", "style"]):
                    tag.decompose()
                parts.append(soup.get_text("\n"))
        return "\n".join(parts), None
    except Exception as e:
        return None, str(e)


# ---------------------------------------------------------------------------
# 图片资源解析：本地文件 / data URI / 网络链接 统一取字节
# ---------------------------------------------------------------------------
IMG_EXTS = ("png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "svg")
_IMG_MAGIC = ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"),
              (b"BM", "bmp"), (b"II*\x00", "tif"), (b"MM\x00*", "tif"))

# 单张图片上限 24MB、整本上限 400 张：防止个别站点给出无长度响应时
# 无限下载，也防止图册把内存撑爆（与阅读器 MAX_IMAGES 保持一致）。
IMG_HTTP_MAX_BYTES = 24 * 1024 * 1024
IMG_TOTAL_MAX = 400


def _img_ext_of(name="", mime="", data=b""):
    """推断图片扩展名：先看 MIME，再看文件名，最后看字节头。"""
    m = (mime or "").lower()
    if "jpeg" in m or "jpg" in m:
        return "jpg"
    for key in ("png", "gif", "webp", "bmp", "tiff", "tif", "svg"):
        if key in m:
            return "tif" if key == "tiff" else key
    ext = ""
    try:
        ext = Path((name or "").split("?")[0]).suffix.lower().lstrip(".")
    except Exception:
        ext = ""
    if ext in ("jpeg", "jpe"):
        ext = "jpg"
    if ext in ("tiff",):
        ext = "tif"
    if ext in IMG_EXTS:
        return ext
    head = bytes(data[:16]) if data else b""
    if head.lstrip().startswith(b"<svg") or b"<svg" in head:
        return "svg"
    for magic, e in _IMG_MAGIC:
        if head.startswith(magic):
            return e
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return "png"


def _img_is_probably_image(data):
    """粗略判断字节是不是图片，避免把 404 网页当成图片塞进书里。"""
    if not data or len(data) < 40:
        return False
    head = bytes(data[:16])
    if head.lstrip()[:1] == b"<":
        return False            # HTML/XML（含 SVG 由调用处单独放行）
    for magic, _e in _IMG_MAGIC:
        if head.startswith(magic):
            return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    return False


def _http_open(url, timeout=15):
    """打开网络资源：先直连，再退回系统代理（与更新器同一套策略）。"""
    import urllib.request
    errors = []
    for handler in (urllib.request.ProxyHandler({}), None):
        try:
            opener = (urllib.request.build_opener(handler) if handler is not None
                      else urllib.request.build_opener())
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "MoxiangEbookConverter/" + APP_VERSION,
                "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8",
            })
            return opener.open(req, timeout=timeout), None
        except Exception as e:
            errors.append(str(e))
    return None, (errors[-1] if errors else "网络不可用")


def fetch_image(url, timeout=15, max_bytes=IMG_HTTP_MAX_BYTES):
    """下载一张网络图片，返回 (字节, 扩展名, 错误信息)。

    data URI 在此一并解析，调用方不用区分 http/https/data。
    """
    u = (url or "").strip()
    if not u:
        return None, "", "空链接"
    if u[:5].lower() == "data:":
        import base64
        try:
            head, _, payload = u[5:].partition(",")
            if ";base64" in head.lower():
                raw = base64.b64decode(payload, validate=False)
            else:
                from urllib.parse import unquote
                raw = unquote(payload).encode("latin-1", "ignore")
            return raw, _img_ext_of("", head.split(";")[0], raw), None
        except Exception as e:
            return None, "", "内嵌图片解码失败：%s" % e
    if not re.match(r"(?i)^https?://", u):
        return None, "", "不是网络链接"
    resp, err = _http_open(u, timeout=timeout)
    if resp is None:
        return None, "", err or "连接失败"
    try:
        try:
            length = int(resp.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length and length > max_bytes:
            return None, "", "图片过大（%d MB）" % (length // 1048576)
        chunks, got = [], 0
        while True:
            b = resp.read(65536)
            if not b:
                break
            chunks.append(b)
            got += len(b)
            if got > max_bytes:
                return None, "", "图片超过 %d MB，已跳过" % (max_bytes // 1048576)
        raw = b"".join(chunks)
        mime = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
        ext = _img_ext_of(u, mime, raw)
        if ext == "svg":
            return raw, "svg", None
        if not _img_is_probably_image(raw):
            return None, "", "返回内容不是图片（%s）" % (mime or "未知类型")
        return raw, ext, None
    except Exception as e:
        return None, "", str(e) or "下载中断"
    finally:
        try:
            resp.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:3727")


def _normalize_img_src(src):
    """把 HTML 里的各种写法收敛成可直接使用的形式。"""
    s = (src or "").strip().strip("\"'")
    s = s.replace("\\", "/")
    if not s:
        return ""
    if s[:5].lower() == "data:" or re.match(r"(?i)^https?://", s):
        return s
    if s[:7].lower() == "file://":
        from urllib.parse import unquote
        s = unquote(s[7:])
        if re.match(r"^/[A-Za-z]:", s):
            s = s[1:]
        return s
    return s.split("#")[0]


def _pick_from_srcset(srcset, base_url=""):
    """从 srcset 里挑分辨率最高的一张。"""
    best, best_w = "", -1
    for part in (srcset or "").split(","):
        p = part.strip()
        if not p:
            continue
        bits = p.split()
        url = bits[0]
        w = 0
        if len(bits) > 1:
            m = re.match(r"^(\d+(?:\.\d+)?)([wx])$", bits[1])
            if m:
                w = float(m.group(1)) * (1 if m.group(2) == "w" else 100)
        if w > best_w:
            best, best_w = url, w
    if best and base_url:
        from urllib.parse import urljoin
        best = urljoin(base_url, best)
    return best


def html_fragment_elements(frag, lookup):
    """HTML 片段 → [("text", 文本), ("img", (名称, 字节, 扩展名))]，保持原顺序。

    lookup(src) 返回 (名称, 字节, 扩展名) 或 None；返回 None 的图片不进入
    元素流（调用方负责统计并在转换结果里提示），保证输出里没有死链。
    """
    try:
        from bs4 import BeautifulSoup, NavigableString
    except ImportError:
        return [("text", re.sub(r"<[^>]+>", "", str(frag)))]
    MARK = "\ue000MI\ue000"
    # 注意：frag 常是 bytes（ebooklib 的 get_content 返回 bytes）。
    # str(bytes) 会得到 "b'\\xe6\\x8e...'" 这种字面量，整本转出来全是乱码，
    # 必须先按 UTF-8 解码再交给解析器。
    if isinstance(frag, (bytes, bytearray)):
        try:
            frag = bytes(frag).decode("utf-8")
        except UnicodeDecodeError:
            frag = bytes(frag).decode("utf-8", "ignore")
    soup = BeautifulSoup(str(frag), "html.parser")
    for t in soup(["script", "style", "head"]):
        t.decompose()
    markers = {}
    pid = 0
    for img in soup.find_all(["img", "image"]):
        src = _normalize_img_src(img.get("src") or img.get("xlink:href")
                                 or img.get("href") or "")
        if not src and img.get("srcset"):
            src = _normalize_img_src(_pick_from_srcset(img.get("srcset")))
        item = lookup(src) if lookup else None
        if not item:
            # 原位置保留一个占位标记，正文不会因为缺图而连成一段
            img.decompose()
            continue
        markers[pid] = item
        img.replace_with(NavigableString("%s%d%s" % (MARK, pid, MARK)))
        pid += 1
    # 标题层级要留住：EPUB 的章节在 <h1>/<h2> 里，若一律压成纯文本，转 PDF
    # 时就没有书签、转 EPUB 时也没有目录（只剩正则猜章节，猜不中就全丢）。
    H_MARK = "\ue002MH%d\ue002"
    for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        try:
            lvl = int(tag.name[1])
        except Exception:
            lvl = 2
        htxt = " ".join(tag.get_text(" ").split())
        if not htxt:
            continue
        try:
            tag.clear()
            tag.append(NavigableString((H_MARK % lvl) + htxt + "\ue003"))
        except Exception:
            continue
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
                              "li", "tr", "section", "blockquote", "pre", "td"]):
        try:
            tag.append("\n")
        except Exception:
            pass
    text = soup.get_text("")
    out = []
    pat = re.compile("(%s\\d+%s)" % (MARK, MARK))
    hpat = re.compile("\ue002MH(\\d)\ue002(.*?)\ue003", re.S)
    for part in pat.split(text):
        if not part:
            continue
        m = re.fullmatch("%s(\\d+)%s" % (MARK, MARK), part)
        if m:
            item = markers.get(int(m.group(1)))
            if item:
                out.append(("img", item))
            continue
        # 标题标记 → ("h", 标题)；其余当正文
        for seg in re.split("(\ue002MH\\d\ue002.*?\ue003)", part, flags=re.S):
            if not seg:
                continue
            hm = hpat.fullmatch(seg)
            if hm:
                t = " ".join(hm.group(2).split())
                if t:
                    out.append(("h", t))
            elif seg.strip():
                out.append(("text", seg))
    return out


def read_epub_elements(path, max_images=IMG_TOTAL_MAX):
    """EPUB → 按 spine 顺序的图文元素流，图片带原始字节。

    返回 (elements, warnings)。用于把 EPUB 源转成「保留原位置插图」的
    PDF / 图文重排，避免只取文字导致插图全丢。
    """
    try:
        import ebooklib
        from ebooklib import epub as _epub
        import posixpath
    except ImportError:
        return [], ["缺少 ebooklib"]
    warnings = []
    try:
        book = _epub.read_epub(str(path))
    except Exception as e:
        return [], ["EPUB 解析失败：%s" % e]
    img_map = {}
    for item in book.get_items():
        try:
            if item.get_type() != ebooklib.ITEM_IMAGE:
                continue
            data = item.get_content()
            name = (item.get_name() or "").lstrip("./")
            for k in (name, posixpath.basename(name)):
                if k:
                    img_map[k] = (data, _img_ext_of(name, "", data))
        except Exception:
            continue

    docs = []
    try:
        for entry in (book.spine or []):
            idref = entry[0] if isinstance(entry, (tuple, list)) else entry
            it = book.get_item_with_id(idref)
            if it is not None and it.get_type() == ebooklib.ITEM_DOCUMENT:
                docs.append(it)
    except Exception:
        docs = []
    if not docs:
        docs = [i for i in book.get_items()
                if i.get_type() == ebooklib.ITEM_DOCUMENT]

    elements, counter, missing = [], 0, 0
    miss = [0]
    for it in docs:
        base = posixpath.dirname((it.get_name() or "").lstrip("./"))
        try:
            content = it.get_content()
        except Exception:
            continue

        def lookup(src, _base=base):
            if not src:
                return None
            key = _normalize_img_src(src)
            if key[:5].lower() == "data:":
                raw, ext, _err = fetch_image(key)
                return (("data", raw, ext or "png") if raw else None)
            cand = [key, key.lstrip("./"),
                    posixpath.normpath(posixpath.join(_base, key)) if _base else key,
                    posixpath.basename(key)]
            for c in cand:
                c = (c or "").lstrip("./")
                if c and c in img_map:
                    data, ext = img_map[c]
                    return ("img", data, ext)
            miss[0] += 1
            return None

        parts = html_fragment_elements(content, lookup)
        for kind, val in parts:
            if kind == "text":
                elements.append(("text", val))
            elif kind == "h":
                elements.append(("h", val))
            elif counter < max_images:
                counter += 1
                elements.append(("img", ("e%04d" % counter, val[1], val[2])))
    missing = miss[0]
    if missing:
        warnings.append("有 %d 张插图未能在 EPUB 内找到，已跳过" % missing)
    # 读不出任何文字但确有图片（纯图册/固定版式书）同样允许输出
    return elements, warnings


def find_calibre():
    """查找 ebook-convert，用于 MOBI/AZW3 等格式转换。

    优先级：软件自带 Calibre > PATH > 系统安装目录。
    安装包已内置 Calibre，因此没有单独安装 Calibre 的电脑也能读取 Kindle 格式。
    """
    import shutil
    # 1) 软件内置（与本文件同级的 calibre 目录）
    base = Path(__file__).resolve().parent
    for rel in [
        base / "calibre" / "ebook-convert.exe",
        base.parent / "calibre" / "ebook-convert.exe",
    ]:
        if rel.exists():
            return str(rel)
    # 2) PATH 中的 ebook-convert
    p = shutil.which("ebook-convert")
    if p:
        return p
    # 3) 系统安装目录（向后兼容）
    for cand in [r"C:\Program Files\Calibre2\ebook-convert.exe",
                 r"C:\Program Files (x86)\Calibre2\ebook-convert.exe"]:
        if os.path.exists(cand):
            return cand
    return None


def _calibre_run(exe, args, timeout=600, retries=5, progress=None,
                 base=0.0, span=1.0, stop_when=None):
    """调用 Calibre 命令行，失败自动重试。

    批量转换时偶发一次「conversion.py, line 242, in __call__」的失败
    （Calibre 自己的临时目录/文件句柄竞争），同一个文件单独再转一次就
    正常。另有一类更隐蔽的瞬时竞争：ebook-convert.exe 连一行输出都没有
    就以代码 5 退出（阅读器 GUI 打开 MOBI/AZW3 时偶发）。为此每次调用
    都给 ebook-convert 独立的临时/配置/缓存目录，并在 60 秒内失败时按
    递增且带抖动的间隔最多重试 5 次。真正的格式错误仍会如实报错。

    progress 不为空时，实时读取 Calibre 自己输出的百分比（如「34% 正在
    对电子书进行转换…」），按 base + span×百分比 折算成本程序的进度，
    让进度条持续前进、读屏持续有反馈，而不是从 1% 直接跳到 90%。
    """
    import subprocess
    import threading
    import tempfile
    import shutil
    import random
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0

    def _run_once(mode=0):
        # 从 IDE / 自动化工具等宿主进程里启动阅读器时，环境会带 PYTHONPATH、
        # PYTHONHOME、PYTHONUTF8 等变量。内置 Calibre 自带 Python 运行时，
        # 继承宿主 PYTHONPATH 后会去加载宿主的 shim / sitecustomize，启动即
        # 以代码 5 退出且一行输出都没有（表现为「转换组件异常退出」）。
        # 只剔除 PYTHON* 变量，其余环境原样保留，不影响任何正常调用。
        _env = {k: v for k, v in os.environ.items()
                if not k.upper().startswith("PYTHON")}
        # 多个 ebook-convert 同时跑（阅读器打开 + 我的批量转换/其它软件）
        # 会争用同一套 Calibre 临时/配置/缓存目录，偶发静默退出（代码 5）。
        # 每次调用给一份独立目录，彻底消除共享状态竞争；用完即删。
        _cal = tempfile.mkdtemp(prefix="mxcal_")
        if mode in (0, 1):
            for _k in ("CALIBRE_TEMP_DIR", "CALIBRE_CACHE_DIRECTORY",
                       "CALIBRE_CONFIG_DIRECTORY"):
                _env[_k] = os.path.join(_cal, _k.lower())
                try:
                    os.makedirs(_env[_k], exist_ok=True)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_core.py:cal_dir")
        if mode == 1:
            # 有些进程状态下，Qt / 字体 / 插件缓存写在 %LOCALAPPDATA%、
            # %APPDATA% 里，光隔离 CALIBRE_* 目录还不够：ebook-convert 仍
            # 静默退出 5。把整套用户目录也换成这一份独立目录，彻底与宿主
            # 进程及其它 Calibre 实例隔离。
            _home = os.path.join(_cal, "home")
            _pairs = (("APPDATA", os.path.join(_home, "Roaming")),
                      ("LOCALAPPDATA", os.path.join(_home, "Local")),
                      ("USERPROFILE", _home),
                      ("TEMP", os.path.join(_cal, "tmp")),
                      ("TMP", os.path.join(_cal, "tmp")))
            for _k, _v in _pairs:
                try:
                    os.makedirs(_v, exist_ok=True)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_core.py:home_dir")
                _env[_k] = _v
            try:
                _drv, _rest = os.path.splitdrive(_home)
                _env["HOMEDRIVE"] = _drv
                _env["HOMEPATH"] = _rest
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:home_drive")
        # mode 2：退回宿主默认 Calibre 配置目录（仍剔除 PYTHON*）。
        # 某些机器上独立空配置目录首次初始化反而不稳，默认目录已初始化好。
        # Calibre 的启动器是 36KB 的 bypy launcher，靠 python314.dll 与
        # app/bin 下的 DLL 运行。宿主 PATH 里若混进其它 Python / node / 沙箱
        # 目录里的同名 DLL，launcher 会加载错版本、连一行输出都没有就退出 5。
        # 后面两种模式把 PATH 收敛到 Calibre 自带 bin + 系统目录。
        _calibre_bin = os.path.join(os.path.dirname(str(exe)), "app", "bin")
        if mode in (1, 2) and os.path.isdir(_calibre_bin):
            _sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
            _env["PATH"] = os.pathsep.join([
                _calibre_bin,
                os.path.join(_sysroot, "System32"),
                _sysroot,
                os.path.join(_sysroot, "System32", "Wbem"),
            ])
        # 启动器在自身目录找 python-lib.bypy.frozen / app/bin，工作目录固定
        # 为 exe 所在目录，不受宿主进程当前目录影响。
        _cwd = os.path.dirname(str(exe)) or None
        # mode 3：交给一份干净的中间进程启动转换组件。阅读器主进程加载了
        # 朗读、OCR、COM、读屏与界面等大量运行时，某些状态下它直接派生的
        # bypy launcher 会连一行输出都没有就退出码 5；而同一个宿主里由
        # 普通 python.exe 派生则稳定成功。中间进程只做一次 subprocess.call，
        # 环境仍是我们构造的干净 _env，输出原样透传给上面的读取线程。
        _cmd = [str(exe)] + [str(a) for a in args]
        if mode == 3:
            _py = os.path.join(os.path.dirname(sys.executable), "python.exe")
            if not os.path.exists(_py):
                _py = "python.exe"
            _code = (
                "import subprocess,sys;"
                "si=subprocess.STARTUPINFO();"
                "si.dwFlags|=subprocess.STARTF_USESHOWWINDOW;"
                "si.wShowWindow=0;"
                "sys.exit(subprocess.call([sys.argv[1]]+sys.argv[2:],"
                "startupinfo=si,"
                "creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0x08000000)))"
            )
            _cmd = [_py, "-c", _code] + _cmd
        # ebook-convert 是控制台程序，只设 SW_HIDE 仍会闪出黑色窗口，
        # 还要用户手动 Alt+F4。CREATE_NO_WINDOW 才真正禁止创建控制台窗口。
        try:
            p = subprocess.Popen(
                _cmd, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                encoding="utf-8", errors="ignore", bufsize=1, startupinfo=si,
                env=_env, cwd=_cwd,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            lines = []

            def _read():
                try:
                    for line in p.stdout:
                        s = line.rstrip("\r\n")
                        if not s:
                            continue
                        lines.append(s)
                        if progress is None:
                            continue
                        m = re.match(r"\s*(\d{1,3})\s*%", s)
                        if not m:
                            continue
                        try:
                            pct = max(0, min(100, int(m.group(1))))
                        except ValueError:
                            continue
                        try:
                            progress("正在转换：%d%%" % pct,
                                     base + span * pct / 100.0)
                        except Exception:
                            pass
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_core.py:4021")

            th = threading.Thread(target=_read, daemon=True)
            th.start()
            rc = None
            if stop_when is None:
                try:
                    rc = p.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    rc = None
            else:
                # 超大书直读：等到 Calibre 输入阶段产物落盘就主动结束进程，
                # 不再让它进入卡几十分钟的 CSS 重排阶段。主动停止按成功返回，
                # 由调用方检查产物是否真的可用。
                _deadline = time.time() + timeout
                while time.time() < _deadline:
                    try:
                        rc = p.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    try:
                        if stop_when():
                            p.kill()
                            try:
                                p.wait(10)
                            except Exception as _e:
                                _diag.swallow(_e, "moxiang_core.py:stop_when_wait")
                            lines.append("已获取输入阶段产物")
                            rc = 0
                            break
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_core.py:stop_when_check")
            if rc is None:
                p.kill()
                try:
                    p.wait(10)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_core.py:4032")
                lines.append("转换超时（%d 秒）" % timeout)
                rc = -1
            th.join(1.0)

            class _R:
                pass
            r = _R()
            r.returncode = rc
            r.stdout = "\n".join(lines)
            r.stderr = ""
            return r
        finally:
            # Popen 抛异常、超时、正常返回，都要收掉这次的独立目录，
            # 不能只放在正常路径末尾，否则异常时会在临时目录里堆垃圾。
            shutil.rmtree(_cal, ignore_errors=True)

    last = None
    _MODES = (0, 3, 1, 2)   # 直接 → 干净中间进程 → 完全隔离 → 默认配置
    mode = 0
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            last = _run_once(mode)
        except Exception as e:
            last = e
            if attempt < retries and time.time() - t0 < 60:
                time.sleep(1.0 + attempt * 0.5 + random.random() * 0.5)
                continue
            raise
        if last.returncode == 0:
            return last, ""
        # 一行输出都没有的退出码 5 = Calibre 自身运行时没起来，原地重试
        # 往往还是同样结果。换一种环境隔离策略再试，覆盖「共享配置目录
        # 竞争」「用户目录缓存被占用」「独立空目录首次初始化不稳」三类
        # 进程级状态，避免偶发状态下六次重试全是同一种失败。
        _silent = (last.returncode == 5 and
                   not (last.stdout or last.stderr or "").strip())
        if _silent and attempt < retries:
            mode = _MODES[(_MODES.index(mode) + 1) % len(_MODES)]
        if attempt < retries and time.time() - t0 < 60:
            time.sleep(1.0 + attempt * 0.5 + random.random() * 0.5)
            continue
        return last, " ".join((last.stderr or last.stdout or "").split())
    return last, ""


def _calibre_err_text(raw, limit=200):
    """把 Calibre 的错误输出压成一句能读的话（取最后一段有意义的行）。"""
    raw = (raw or "").strip()
    if not raw:
        return "未知原因"
    lines = [x.strip() for x in raw.replace("\r", "\n").split("\n") if x.strip()]
    tail = ""
    # 报错最后一行通常是「ValueError: 具体原因」：只取原因本身，不要把
    # 前面 Traceback 里的磁盘路径碎片（如 rsion\\plugins\\xxx.py"）带给用户。
    pat = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)\s*:\s*(.+)$")
    for x in reversed(lines):
        m = pat.match(x)
        if m:
            tail = m.group(1)
            break
    if not tail:
        tail = lines[-1] if lines else raw
        # Calibre 的报错最后一行通常是「Error: xxx」，优先取它
        for x in reversed(lines):
            if x.lower().startswith("error") or "error:" in x.lower():
                tail = x
                break
    tail = " ".join(tail.split())
    low = tail.lower()
    # 常见英文原因翻成中文人话，用户能看懂发生了什么、下一步怎么办。
    if "contains no text, only images" in low or ("djvu" in low and "only images" in low):
        return ("这本 DJVU 是扫描图片版，里面没有文字层，暂时无法直接读取；"
                "可以先用其他工具把它转成 PDF 再打开。")
    if re.search(r"\bdrm\b", low) or "encrypted" in low or "encryption" in low:
        return "这个文件带有加密保护，无法读取或转换。"
    if "no such file" in low or "file not found" in low:
        return "找不到要读取的文件。"
    return tail[-limit:]


def _calibre_timeout(src):
    """按源文件体积给转换时间：600 秒只够普通单本，几十 MB 的套装书
    （白话二十四史 38MB、阿加莎作品集 29MB）结构检测与拆分页就要
    二三十分钟。实测 38MB 那本 1552 秒仍停在 34%、2400 秒也未跑完，
    因此按 60 秒/MB 放大并留 1 小时硬上限；首次慢由转换缓存兜住，
    再打开直接读缓存，避免损坏文件把会话无限拖住。
    """
    try:
        mb = os.path.getsize(str(src)) / 1048576
    except Exception:
        return 600
    return int(min(3600, max(600, 600 + mb * 60)))


# ---------------------------------------------------------------------------
# 超大 MOBI 快路径：只截取 Calibre 输入阶段的解包产物，自己重组 EPUB。
# 38.1MB《白话二十四史》完整转换卡在「Flattening CSS and remapping font
# sizes」阶段：38MB 的单一 HTML 逐元素重排，实测两次超时共 5766 秒仍失败；
# 而 Calibre 解包（Input 阶段）只要二三十秒。这里用 --debug-pipeline 拿到
# input 目录（HTML + NCX + 图片 + CSS）后立刻结束 Calibre 进程，再按 NCX
# 锚点切章写出带目录的 EPUB，几十秒就能打开。
# ---------------------------------------------------------------------------
def _mobi_pipe_ready(pipe_dir, state):
    """Calibre 输入阶段产物是否已落盘且大小稳定。"""
    ind = os.path.join(str(pipe_dir), "input")
    try:
        names = os.listdir(ind)
    except Exception:
        return False
    htmls = [n for n in names
             if n.lower().endswith((".html", ".htm", ".xhtml"))
             and n.lower() != "debug-raw.html"]
    if not htmls:
        return False
    if not any(n.lower().endswith((".opf", ".ncx")) for n in names):
        return False
    total = 0
    try:
        for n in names:
            p = os.path.join(ind, n)
            if os.path.isfile(p):
                total += os.path.getsize(p)
    except Exception:
        return False
    if total <= 0:
        return False
    # 连续约 0.75 秒（0.25 秒一轮）大小不变，说明写盘结束
    if state.get("size") == total:
        state["same"] = int(state.get("same", 0)) + 1
        return state["same"] >= 3
    state["size"] = total
    state["same"] = 0
    return False


def _mobi_ncx_items(ncx_path):
    """解析 NCX：（标题, 目标文件名, 锚点 id）列表。"""
    import xml.etree.ElementTree as ET
    out = []
    root = ET.parse(str(ncx_path)).getroot()
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "navPoint":
            continue
        label, src = "", ""
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "navLabel":
                for t in child.iter():
                    if t.tag.rsplit("}", 1)[-1] == "text":
                        label = (t.text or "").strip()
            elif tag == "content":
                src = child.attrib.get("src", "")
        if not label:
            continue
        fname, _, anchor = src.partition("#")
        out.append((label, os.path.basename(fname or ""), anchor))
    return out


def _mobi_opf_meta(opf_path):
    """从 OPF 取 HTML 的 spine 顺序、样式与书名。"""
    import html as htmlmod
    seq, css, title = [], [], ""
    try:
        txt = open(str(opf_path), "r", encoding="utf-8", errors="ignore").read()
    except Exception:
        return seq, css, title
    m = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", txt, re.S)
    if m:
        title = htmlmod.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
    items = {}
    for m in re.finditer(r"<item\b[^>]*>", txt):
        tag = m.group(0)
        mid = re.search(r'\bid="([^"]+)"', tag)
        href = re.search(r'\bhref="([^"]+)"', tag)
        mt = re.search(r'media-type="([^"]+)"', tag)
        if not (mid and href):
            continue
        items[mid.group(1)] = (href.group(1), (mt.group(1) if mt else "").lower())
        if "css" in (mt.group(1) if mt else "").lower() and href.group(1) not in css:
            css.append(href.group(1))
    for m in re.finditer(r"<itemref\b[^>]*>", txt):
        idref = re.search(r'idref="([^"]+)"', m.group(0))
        if not idref:
            continue
        href, mt = items.get(idref.group(1), ("", ""))
        if not href:
            continue
        if "html" in mt or href.lower().endswith((".html", ".htm", ".xhtml")):
            if href not in seq:
                seq.append(href)
    return seq, css, title


def _mobi_input_to_epub(input_dir, out_path, title=None):
    """把 Calibre 输入阶段产物（HTML/NCX/图片/CSS）按目录锚点切章写成 EPUB。"""
    try:
        from ebooklib import epub
        from lxml import etree, html as lhtml
    except Exception as e:
        return None, "缺少 EPUB 生成依赖：%s" % e
    try:
        ind = str(input_dir)
        names = sorted(os.listdir(ind))
        htmls = [n for n in names
                 if n.lower().endswith((".html", ".htm", ".xhtml"))
                 and n.lower() != "debug-raw.html"]
        if not htmls:
            return None, "输入阶段没有 HTML 产物"
        # 有 OPF 时按其 spine 顺序读 HTML，并取书名与样式
        seq, css_files, opf_title = [], [], ""
        for n in names:
            if n.lower().endswith(".opf"):
                seq, css_files, opf_title = _mobi_opf_meta(os.path.join(ind, n))
                break
        ordered = [n for n in seq if n in htmls]
        for n in htmls:
            if n not in ordered:
                ordered.append(n)
        # NCX 目录（toc.ncx 优先）
        ncx_items = []
        ncx_name = ""
        for cand in ("toc.ncx", "index.ncx"):
            if cand in names:
                try:
                    ncx_items = _mobi_ncx_items(os.path.join(ind, cand))
                    ncx_name = cand
                except Exception:
                    ncx_items = []
                break
        if not ncx_name:
            for n in names:
                if n.lower().endswith(".ncx"):
                    try:
                        ncx_items = _mobi_ncx_items(os.path.join(ind, n))
                        ncx_name = n
                    except Exception:
                        ncx_items = []
                    break
        if not css_files:
            css_files = [n for n in names if n.lower().endswith(".css")]
        css_ok = bool(css_files) and os.path.isfile(
            os.path.join(ind, css_files[0]))
        css_href = css_files[0] if css_ok else ""

        book = epub.EpubBook()
        book.set_identifier("moxiang-" + str(int(time.time() * 1000)))
        book.set_title(title or opf_title or "转换结果")
        book.set_language("zh-CN")

        # CSS 与图片资源（保持 input 目录里的相对路径，正文引用不需要改）
        for p in sorted(Path(ind).rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(ind)).replace("\\", "/")
            low = rel.lower()
            if low.endswith(".css"):
                book.add_item(epub.EpubItem(
                    uid="css_" + rel.replace("/", "_").replace(".", "_"),
                    file_name=rel, media_type="text/css", content=p.read_bytes()))
            elif low.endswith((".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".bmp")):
                ext = low.rsplit(".", 1)[-1]
                mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg",
                        "png": "image/png", "gif": "image/gif",
                        "svg": "image/svg+xml", "webp": "image/webp",
                        "bmp": "image/bmp"}.get(ext, "application/octet-stream")
                book.add_item(epub.EpubItem(
                    uid="img_" + rel.replace("/", "_").replace(".", "_"),
                    file_name=rel, media_type=mime, content=p.read_bytes()))

        chap_items = []
        chap_no = 0
        for fn in ordered:
            try:
                raw = Path(os.path.join(ind, fn)).read_bytes()
                # Calibre 输入阶段的 index.html 固定是 UTF-8；先按 UTF-8 解成
                # 字符串再交给 lxml，避免个别文件缺 meta 声明时被当成 latin-1
                try:
                    root = lhtml.fromstring(raw.decode("utf-8"))
                except UnicodeDecodeError:
                    root = lhtml.fromstring(raw)
                body = root.find("body")
                if body is None:
                    body = root
                children = list(body)
            except Exception:
                continue
            # 本文件对应的 NCX 条目
            want = [(lbl, anc) for (lbl, f, anc) in ncx_items
                    if (not f) or f == fn]
            cuts = []
            if want and children:
                # 先建锚点 → body 顶层子元素索引（锚点在更深层时归到其顶层祖先）
                pos_of = {}
                want_ids = {a for _l, a in want if a}
                if want_ids:
                    for i, el in enumerate(children):
                        for sub in el.iter():
                            sid = sub.get("id")
                            if sid in want_ids and sid not in pos_of:
                                pos_of[sid] = i
                for lbl, anc in want:
                    if not anc:
                        pos = 0
                    else:
                        pos = pos_of.get(anc)
                        if pos is None:
                            continue
                    cuts.append((lbl, pos))
            if not cuts:
                # 无锚点目录：整个 HTML 作为一章（有目录条目就用第一条标题）
                lbl = want[0][0] if want else (Path(fn).stem if len(ordered) > 1
                                               else (title or opf_title or "正文"))
                cuts = [(lbl, 0)]
            else:
                cuts.sort(key=lambda x: x[1])
                clean = []
                for lbl, pos in cuts:
                    if clean and pos <= clean[-1][1]:
                        if pos == clean[-1][1] and lbl != clean[-1][0]:
                            # 同一位置的两个目录项：保留更细的后一项标题
                            clean[-1] = (lbl, pos)
                        continue
                    clean.append((lbl, pos))
                cuts = clean
                if cuts[0][1] > 0:
                    cuts.insert(0, ("前言", 0))
            for n, (lbl, start) in enumerate(cuts):
                end = cuts[n + 1][1] if n + 1 < len(cuts) else len(children)
                parts = [etree.tostring(el, encoding="unicode", method="html")
                         for el in children[start:end]]
                if not parts:
                    continue
                chap_no += 1
                esc = (lbl or "正文").replace("&", "&amp;").replace(
                    "<", "&lt;").replace(">", "&gt;")
                link = ("<link rel='stylesheet' href='%s'/>" % css_href) if css_href else ""
                c = epub.EpubHtml(title=lbl or "正文",
                                  file_name="chap%04d.xhtml" % chap_no, lang="zh-CN")
                c.content = ("<html xmlns='http://www.w3.org/1999/xhtml'><head>"
                             "<meta charset='utf-8'/>"
                             "<title>%s</title>%s</head><body>%s</body></html>"
                             % (esc, link, "".join(parts)))
                book.add_item(c)
                chap_items.append(c)

        if not chap_items:
            return None, "输入阶段 HTML 为空"
        book.toc = tuple(chap_items)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = ["nav"] + chap_items
        try:
            out_path = Path(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if out_path.exists():
                out_path.unlink()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:direct_out_prep")
        epub.write_epub(str(out_path), book)
        if not os.path.exists(str(out_path)) or os.path.getsize(str(out_path)) <= 0:
            return None, "EPUB 写出为空"
        return str(out_path), None
    except Exception as e:
        return None, "重组 EPUB 失败：%s" % e


def _mobi_direct_to_epub(src, dst, progress=None, timeout=300):
    """超大 MOBI 快路径：Calibre 只跑输入阶段，取到解包产物就结束。"""
    exe = find_calibre()
    if not exe:
        return None, "未找到内置转换组件，无法读取该格式（请检查安装是否完整）"
    import tempfile
    import shutil
    tmp = tempfile.mkdtemp(prefix="mxmobi_")
    pipe = os.path.join(tmp, "pipe")
    tmp_out = os.path.join(tmp, "calibre_out.epub")
    state = {}
    try:
        if progress:
            try:
                progress("正在读取超大电子书结构…", 0.01)
            except Exception:
                pass
        _calibre_run(
            exe, [str(src), tmp_out, "--debug-pipeline", pipe],
            timeout=timeout, retries=0, progress=None,
            stop_when=lambda: _mobi_pipe_ready(pipe, state))
        ind = os.path.join(pipe, "input")
        if not os.path.isdir(ind):
            return None, "输入阶段未产出"
        title = Path(str(src)).stem
        out, err = _mobi_input_to_epub(ind, dst, title=title)
        if out:
            if progress:
                try:
                    progress("已按目录重组为 EPUB", 0.30)
                except Exception:
                    pass
            return out, None
        return None, err or "重组 EPUB 失败"
    except Exception as e:
        return None, "超大书直读异常：%s" % e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# 超大 MOBI 优先走直读的门槛（MB）：普通书仍走完整 Calibre 转换。
_MOBI_DIRECT_MB = 20


def calibre_to_epub(src, dst, progress=None):
    """用 Calibre 把 MOBI/CHM/DOC/DOCX/RTF/MHT 等格式转成保留插图的 EPUB"""
    exe = find_calibre()
    if not exe:
        return None, "未找到内置转换组件，无法读取该格式（请检查安装是否完整）"
    if progress:
        src_ext = Path(src).suffix.upper().lstrip(".")
        progress(f"调用 Calibre 转换 {src_ext} 格式（保留插图）...", 0.01)
    try:
        # 内置组件自己会输出 1%…100%，折算到 0.01-0.31：进度条连续前进，
        # 读屏可随之播报；读完后的解析阶段再由后续步骤接管。
        timeout = _calibre_timeout(src)
        try:
            _mb = os.path.getsize(str(src)) / 1048576
        except Exception:
            _mb = 0
        _ext = Path(str(src)).suffix.lower()
        _tried_direct = False
        # 超大 MOBI 套装书：完整转换会卡在 CSS 重排（38.1MB 实测两次超时共
        # 5766 秒仍失败），优先只截取输入阶段解包产物自己重组 EPUB（实测
        # 约 30 秒可读、目录与正文完整）。普通大小的 MOBI 仍走原流程。
        if _ext in (".mobi", ".prc", ".azw", ".azw3") and _mb >= _MOBI_DIRECT_MB:
            _tried_direct = True
            d_out, d_err = _mobi_direct_to_epub(src, dst, progress=progress)
            if d_out:
                return d_out, None
            try:
                if os.path.exists(str(dst)):
                    os.remove(str(dst))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:direct_cleanup")
        # 8MB 以上的套装书：启发式（章节/排版修复）会逐段跑正则，实测
        # 28.9MB 的阿加莎作品集要 1831 秒、38.1MB 白话二十四史 1552 秒
        # 才走到 34%。关启发式 + --flow-size=0 的轻量路径，阿加莎 1096
        # 秒完成且 NCX 目录仍是 45 章，38MB 那本 1200 秒已推进到 67%。
        # 轻量路径失败就删掉半成品，照旧回退到启发式路径，不影响普通书。
        if _mb >= 8:
            r, raw = _calibre_run(exe, [str(src), str(dst), "--flow-size=0"],
                                  timeout=timeout,
                                  progress=progress, base=0.01, span=0.30)
            if r.returncode == 0 and os.path.exists(str(dst)) and \
                    os.path.getsize(str(dst)) > 0:
                return str(dst), None
            try:
                os.remove(str(dst))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:fast_path_cleanup")
        r, raw = _calibre_run(exe, [str(src), str(dst), "--enable-heuristics"],
                              timeout=timeout,
                              progress=progress, base=0.01, span=0.30)
        if (r.returncode != 0 or not os.path.exists(str(dst))) and \
                ("折分点" in (raw or r.stdout or "") or
                 "SplitError" in (raw or r.stdout or "")):
            # EPUB 输出默认按 260KB 切 HTML，某些书（如奥术神座）单个
            # index.html 261KB 又找不到折分点，直接抛 SplitError。禁用
            # 按大小切分再转一次即可成功，普通书完全不受影响。
            r, raw = _calibre_run(exe, [str(src), str(dst),
                                        "--enable-heuristics", "--flow-size=0"],
                                  timeout=max(timeout, 1200),
                                  progress=progress, base=0.01, span=0.30)
        if r.returncode != 0 or not os.path.exists(str(dst)):
            # 常规转换失败的最后兜底：MOBI 系仍可尝试输入阶段直读重组
            if not _tried_direct and _ext in (".mobi", ".prc", ".azw", ".azw3"):
                d_out, d_err = _mobi_direct_to_epub(src, dst, progress=progress)
                if d_out:
                    return d_out, None
            reason = _calibre_err_text(raw or (r.stderr or r.stdout))
            if reason == "未知原因":
                return None, "Calibre 转换失败：转换组件异常退出（代码 %s）" % r.returncode
            # 已经是给人看的完整中文说明时不再叠一层英文组件名
            if reason.endswith("。"):
                return None, reason
            return None, "Calibre 转换失败：%s" % reason
        return str(dst), None
    except Exception as e:
        return None, f"Calibre 转换异常: {e}"


def calibre_convert(src, dst, progress=None):
    """用内置 Calibre 把 EPUB 转成 MOBI/AZW3/DOCX 等全部受支持格式。

    与 calibre_to_epub 分开，避免改变已验证的 Kindle 输入路径；
    输出路径固定为 dst，失败时返回 (None, 错误信息)。
    """
    exe = find_calibre()
    if not exe:
        return None, "未找到内置转换组件，无法导出该格式（请检查安装是否完整）"
    dst = str(dst)
    if progress:
        ext = Path(dst).suffix.upper().lstrip(".")
        progress("正在生成 %s 格式…" % ext, 0.90)
    try:
        # 与读入路径同样按体积给时间：工坊批量转换 / 阅读器导出为
        # MOBI、AZW3、DOCX 时，中间 EPUB 也可能有几十 MB，固定 600 秒
        # 会把大书误判为转换失败。输出格式仍保留启发式以稳住排版与目录。
        r, raw = _calibre_run(exe, [str(src), dst, "--enable-heuristics"],
                              timeout=_calibre_timeout(src),
                              progress=progress, base=0.90, span=0.09)
        if r.returncode != 0 or not os.path.exists(dst):
            return None, "%s 生成失败：%s" % (
                Path(dst).suffix.upper().lstrip("."),
                _calibre_err_text(raw or (r.stderr or r.stdout)))
        return dst, None
    except Exception as e:
        return None, "%s 生成异常：%s" % (
            Path(dst).suffix.upper().lstrip("."), e)



def _word_pids():
    """列出当前 WINWORD.EXE 进程号（用于只清理本次兜底新开的 Word）。"""
    import subprocess
    try:
        out = subprocess.check_output(
            ['tasklist', '/FI', 'IMAGENAME eq WINWORD.EXE', '/FO', 'CSV', '/NH'],
            text=True, errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
        pids = set()
        for line in out.splitlines():
            parts = [x.strip('"') for x in line.split('","')]
            if len(parts) > 1 and parts[0].lower().startswith('winword'):
                try:
                    pids.add(int(parts[1]))
                except Exception:
                    pass
        return pids
    except Exception:
        return set()


def _kill_word_pids(pids):
    import subprocess
    for pid in pids:
        try:
            subprocess.run(['taskkill', '/PID', str(pid), '/F'],
                           capture_output=True,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW',
                                                 0x08000000))
        except Exception:
            pass


def word_to_html(src, dst_html, progress=None, timeout=None):
    """用本机 Word 自动化把 DOC/DOCX/RTF/MHT 转成 HTML。

    Word 对这些格式的支持完整，可保留目录标题层级与图片；作为 Calibre
    转换失败时的兜底路径。返回 (html路径, 错误信息)。

    timeout：可选秒数。Word 遇到打不开的格式会弹出不可见的对话框并永久
    卡住调用线程，网页阅读里这会把整条阅读会话与名额一起占死。传了
    timeout 就放到后台线程执行，超时结束本次新开的 Word 进程并返回失败，
    绝不让兜底无限阻塞。
    """
    if progress:
        progress("调用 Word 转换文档格式（保留插图）...", 0.02)
    # Word 的自动化接口只认绝对路径：传相对路径会报「很抱歉，找不到您的文件」，
    # 明明文件就在那里（命令行/脚本调用最容易踩到）。
    src = os.path.abspath(str(src))
    dst_html = os.path.abspath(str(dst_html))
    result = []
    cancel = threading.Event()

    def _work():
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:4211")
        app = None
        last_err = ""
        try:
            for attempt in range(2):
                if cancel.is_set():
                    break
                try:
                    import win32com.client
                    # DispatchEx：新开专用实例，不附着到用户正在编辑的 Word，
                    # 兜底结束 Quit 时也不会把用户的文档一起关掉。
                    app = win32com.client.DispatchEx("Word.Application")
                    try:
                        app.Visible = False
                    except Exception:
                        pass      # 残留实例可能拒绝设置该属性，忽略即可
                    try:
                        app.DisplayAlerts = 0
                    except Exception:
                        pass
                    try:
                        # 扩展名与内容不符的文件（.wps 改名成 .doc、老式 WPS 存盘等）会被
                        # Word 的文件校验拦下，报「Office 检测到此文件存在一个问题」；
                        # 跳过校验才能打开。
                        app.FileValidation = 1
                    except Exception:
                        pass
                    doc = app.Documents.Open(str(src), ReadOnly=True,
                                             ConfirmConversions=False,
                                             AddToRecentFiles=False)
                    try:
                        doc.SaveAs(str(dst_html), FileFormat=8)   # wdFormatHTML
                    finally:
                        doc.Close(False)
                    if not os.path.exists(str(dst_html)):
                        raise RuntimeError("Word 转换未生成 HTML 文件")
                    result.append((str(dst_html), None))
                    return
                except Exception as e:
                    last_err = str(e)
                finally:
                    if app is not None:
                        try:
                            app.Quit()
                        except Exception:
                            pass
                        try:
                            del app
                        except Exception:
                            pass
                    app = None
                if cancel.is_set():
                    break
                time.sleep(0.5)
            result.append((None, "Word 转换失败: %s" % last_err))
        finally:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:4271")

    if not timeout or timeout <= 0:
        _work()
    else:
        before = _word_pids()
        th = threading.Thread(target=_work, daemon=True, name="WordFallback")
        th.start()
        th.join(timeout)
        if th.is_alive():
            cancel.set()
            _kill_word_pids(_word_pids() - before)
            # 被杀后工作线程可能刚进入下一轮尝试，稍等并补清一次。
            th.join(3)
            _kill_word_pids(_word_pids() - before)
            return None, "Word 转换超时（%d 秒）" % int(timeout)
    if result:
        return result[0]
    return None, "Word 转换失败"


def detect_encoding(path, sample_size=262144):
    """
    自动检测文本编码，避免中文乱码。
    优先用 charset_normalizer 智能识别（支持 UTF-8/GB18030/UTF-16/Big5/Shift-JIS 等），
    辅以中文合理性校验；失败时回退到手工尝试。
    返回 (encoding_name, confidence_str)
    """
    raw = Path(path).read_bytes()
    sample = raw[:sample_size]

    # BOM 直接判定（最可靠）
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", "BOM"
    if sample.startswith(b"\xff\xfe"):
        return "utf-16", "BOM"
    if sample.startswith(b"\xfe\xff"):
        return "utf-16-be", "BOM"

    def zh_score(text):
        """中文合理性打分：常用汉字比例 + 替换符/乱码惩罚"""
        if not text:
            return -1e9
        n = len(text)
        cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
        bad = text.count("\ufffd") + text.count("\x00")
        return cjk / n * 100 - bad * 10

    # charset_normalizer 智能检测
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(sample).best()
        if best and best.encoding:
            enc = best.encoding.replace("utf_8", "utf-8").replace("gb18030", "gb18030")
            try:
                text = raw.decode(enc, errors="replace")
                score = zh_score(text[:20000])
                # 纯英文书 CJK 比例低也正常，只要没有大量替换符即可
                if text.count("\ufffd") < len(text) * 0.01:
                    return enc, "auto"
            except (LookupError, UnicodeDecodeError) as _e:
                _diag.swallow(_e, "moxiang_core.py:4332")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:4334")

    # 回退：按优先级尝试，选中文得分最高的
    best_enc, best_score = None, -1e9
    for enc in ("utf-8", "gb18030", "utf-16", "big5", "shift_jis", "cp1252"):
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        score = zh_score(text[:20000])
        if score > best_score:
            best_enc, best_score = enc, score
    if best_enc:
        return best_enc, "fallback"
    return "utf-8", "default"


def read_txt(path):
    """读取 TXT，自动检测编码，返回 (文本, 错误信息)。

    同一套解码方案：先按 BOM / UTF-8 严格解码，再按 charset_normalizer
    与候选编码逐一解码，取中文合理性与乱码惩罚综合得分最高者。这样同一
    文件夹内不同编码的文件也能统一无乱码地读取。
    """
    raw = Path(path).read_bytes()
    return decode_bytes(raw)


# 已知乱码特征：UTF-8 被当成 GBK 解码后常见的汉字序列
_MOJIBAKE_HINTS = ("锘", "锛", "鏂", "涓", "銆", "鐨", "鈥", "鎴", "鍒",
                   "缁", "瀹", "鏃", "璇", "璁", "浜", "寮", "鏁", "鏄")


def _text_quality(text):
    """文本质量打分：中文比例越高越好，替换符/NUL/典型乱码特征扣分。"""
    if not text:
        return -1e9
    n = len(text)
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    bad = text.count("\ufffd") + text.count("\x00")
    moji = sum(text.count(h) for h in _MOJIBAKE_HINTS)
    return cjk / n * 100 - bad * 30 - moji * 4


def decode_bytes(raw, sample_limit=20000):
    """统一解码字节串，返回 (文本, 编码名)。

    顺序：BOM → UTF-8 严格 → charset_normalizer → 候选编码打分 → 兜底替换。
    所有 TXT 输入（单文件、批量、合并）共用此函数，确保编码策略一致。
    """
    if not raw:
        return "", "empty"
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", errors="replace"), "utf-8-sig(BOM)"
    if raw.startswith(codecs.BOM_UTF32_LE) or raw.startswith(codecs.BOM_UTF32_BE):
        return raw.decode("utf-32", errors="replace"), "utf-32(BOM)"
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        return raw.decode("utf-16", errors="replace"), "utf-16(BOM)"

    # UTF-8 严格解码成功通常就是正确编码（UTF-8 的字节序列在 GBK 下多数非法）
    try:
        text = raw.decode("utf-8")
        if text.count("\ufffd") == 0:
            return text, "utf-8"
    except UnicodeDecodeError as _e:
        _diag.swallow(_e, "moxiang_core.py:4399")

    # 性能：打分只看前 sample_limit 个字符，所以用 256KB 采样片段判编码即可，
    # 不必像以前那样把整本大 TXT 按 5 种候选各全量解码一遍（GBK 长篇小说
    # 会白白解码五份几百万字的字符串）。选定编码后再全量解码一次，编码
    # 判定口径、打分、回退规则与结果完全一致。
    sample = raw[:262144]
    candidates = []       # (得分, 编码, 是否宽松解码)

    # 智能检测
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(sample).best()
        if best and best.encoding:
            enc = best.encoding.replace("utf_8", "utf-8")
            text = sample.decode(enc, errors="replace")
            candidates.append((_text_quality(text[:sample_limit]), enc, True))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:4417")

    # 固定候选：GB18030 覆盖 GBK/GB2312，Big5 繁体，Shift-JIS 日文
    for enc in ("gb18030", "big5", "shift_jis", "cp1252"):
        try:
            text = sample.decode(enc, errors="replace")
        except (UnicodeDecodeError, LookupError):
            continue
        candidates.append((_text_quality(text[:sample_limit]), enc, False))

    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        # 得分过低说明 detections 都不可信，退回 UTF-8 替换符，避免输出乱码；
        # 某个编码整本严格解码失败时按得分顺序试下一个（与原实现跳过该候选等价）。
        fallback = None
        for score, enc, relaxed in candidates:
            if score <= -50:
                break
            try:
                return raw.decode(enc, errors="replace" if relaxed else "strict"), enc
            except (UnicodeDecodeError, LookupError):
                if fallback is None and not relaxed:
                    fallback = enc
                continue
        # 采样判定明显可信、但整本严格解码被极少量非法字节卡住时（老式 GBK
        # 大书里常见的 0xFFFF 分隔符 / 坏扇区残留），用得分最高的候选宽松解码。
        # 只替换那几个字节，正文与分章规则照常；否则整本退回 UTF-8 替换符，
        # 几千万字全变问号、目录归零。正常文件走不到这里，判定口径不变。
        if fallback:
            try:
                return raw.decode(fallback, errors="replace"), fallback + "(容错)"
            except LookupError as _e:
                _diag.swallow(_e, "moxiang_core.py:4449")

    return raw.decode("utf-8", errors="replace"), "utf-8(替换解码)"


# ---------------------------------------------------------------------------
# 文件名自然排序：数字按数值升序，无数字按字符序
# ---------------------------------------------------------------------------
def natural_key(name):
    """生成自然排序键：0001、1、2、10 按数值由小到大；无数字按字符序。

    文件名中的数字串（含前导零）解析为整数，避免字典序出现 10 排在 2 前面。
    无数字的文件名按小写化字符序列排列。
    """
    s = str(name)
    parts = re.split(r"(\d+)", s)
    key = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part), len(part), ""))   # 0 < 1，数字段优先按数值
        else:
            key.append((1, 0, 0, part.casefold()))
    return key


def sort_paths(paths):
    """按自然顺序排列路径列表：先父目录名，再文件名。"""
    return sorted(paths, key=lambda p: (natural_key(p.parent.name),
                                        natural_key(p.name), str(p).casefold()))


def read_html(path):
    """
    读取 HTML/HTM 电子书，返回 (结构化内容, 错误信息)。
    结构化内容: {"title":书名, "chapters":[(标题, HTML片段)], "images":[(文件名, bytes)]}
    HTML 中的图片按原位置保留；图片路径相对 HTML 所在目录解析。
    """
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return None, "缺少 beautifulsoup4"
    try:
        p = Path(path)
        enc, _ = detect_encoding(path)
        html_bytes = p.read_bytes()
        try:
            html = html_bytes.decode(enc, errors="replace")
        except Exception:
            html = html_bytes.decode("utf-8", errors="replace")
        soup = BeautifulSoup(html, "html.parser")

        title = soup.title.get_text(strip=True) if soup.title else p.stem

        # 收集全部图片：本地相对路径 / 相对 URL / data URI / 网络链接。
        # 网络图片当场下载并内嵌，避免「另存为网页」的书插图全丢。
        images, failed, remote_kept = [], [], []
        cache = {}
        base_url = ""
        base_tag = soup.find("base", href=True)
        if base_tag is not None:
            base_url = base_tag.get("href") or ""
        if not base_url:
            base_url = ""   # 相对链接一律按 HTML 所在目录解析

        def resolve(src, srcset=""):
            """解析一个图片地址 → (文件名, 字节)；失败返回 None。"""
            raw = _normalize_img_src(src)
            if not raw and srcset:
                raw = _normalize_img_src(
                    _pick_from_srcset(srcset, base_url) if base_url
                    else _pick_from_srcset(srcset))
            if not raw:
                return None
            if raw in cache:
                return cache[raw]
            data, ext = None, ""
            is_remote = bool(re.match(r"(?i)^https?://", raw))
            if raw[:5].lower() == "data:":
                data, ext, _e = fetch_image(raw)
            elif is_remote:
                data, ext, _e = fetch_image(raw)
            else:
                from urllib.parse import unquote
                cands = [p.parent / raw, p.parent / unquote(raw)]
                for ip in cands:
                    try:
                        ip = ip.resolve()
                    except Exception:
                        continue
                    if ip.exists() and ip.is_file():
                        try:
                            data = ip.read_bytes()
                            ext = _img_ext_of(ip.name, "", data)
                        except Exception:
                            data = None
                        break
                if not data and base_url:
                    # <base href> 指定的站点 + 相对路径 → 按网络图片处理
                    from urllib.parse import urljoin
                    full = urljoin(base_url, raw)
                    if re.match(r"(?i)^https?://", full):
                        data, ext, _e = fetch_image(full)
                        is_remote = True
            if data:
                ext = ext or _img_ext_of(raw, "", data)
                if ext not in IMG_EXTS:
                    ext = _img_ext_of(raw, "", data)
                fname = f"image_{len(cache)+1:03d}.{ext}"
                cache[raw] = (fname, data)
                return cache[raw]
            cache[raw] = None
            if is_remote:
                remote_kept.append(raw)
            return None

        def handle_src_tag(tag, attr="src", srcset_attr=""):
            src = tag.get(attr) or ""
            srcset = tag.get(srcset_attr) or "" if srcset_attr else ""
            got = resolve(src, srcset)
            if got:
                images.append(got)
                tag[attr] = got[0]
                return True
            if src and re.match(r"(?i)^https?://", src):
                # 网络图下载失败：保留原链接（在线阅读器仍可显示），不删图位
                tag[attr] = src
                return True
            failed.append(src or "(空链接)")
            tag.decompose()
            return False

        for img in soup.find_all("img"):
            handle_src_tag(img, "src", "srcset")
        # SVG 内嵌图片（部分电子书用 <svg><image xlink:href="…"/>）
        for node in soup.find_all(["image", "svg:image"]):
            href = (node.get("xlink:href") or node.get("href") or "")
            got = resolve(href)
            if got:
                images.append(got)
                for a in ("xlink:href", "href"):
                    if node.get(a):
                        node[a] = got[0]
            elif not (href and re.match(r"(?i)^https?://", href)):
                try:
                    node.decompose()
                except Exception:
                    pass
            if href and not got and not re.match(r"(?i)^https?://", href):
                failed.append(href)

        # 按标题标签分段形成章节
        chapters = []
        chapter_levels = []   # 与 chapters 一一对应的标题层级（桌面端不读，零影响）
        headings = soup.find_all(["h1", "h2", "h3"])
        if headings and len(headings) >= 2:
            # 有标题层级：按标题分割
            body_start = headings[0]
            intro_nodes = []
            for node in list(body_start.previous_siblings):
                if getattr(node, "name", None):
                    s = node.get_text(" ", strip=True)
                    if s:
                        intro_nodes.insert(0, s)
            if intro_nodes:
                chapters.append(("引言", "<p>" + "</p><p>".join(
                    re.sub(r"\s+", " ", x) for x in intro_nodes if x) + "</p>"))
                chapter_levels.append(1)
            for h in headings:
                htitle = h.get_text(" ", strip=True) or "章节"
                nodes = []
                n = h.next_sibling
                while n is not None and not (getattr(n, "name", None) in ("h1", "h2", "h3")):
                    if getattr(n, "name", None):
                        nodes.append(str(n))
                    n = n.next_sibling
                chapters.append((htitle, "".join(nodes)))
                chapter_levels.append(max(1, min(3, int(h.name[1]))))
        else:
            # 无标题层级：整体作为一章，保留 <pre> 排版
            for tag in soup(["script", "style"]):
                tag.decompose()
            body = soup.body if soup.body else soup
            content = "".join(str(x) for x in body.contents)
            content = content.replace("<pre>", "").replace("</pre>", "")
            # 清理 <pre> 里带出的回车实体，避免正文出现 &#13;
            content = content.replace("&#13;", "").replace("\r", "")
            chapters.append(("正文", content))
            chapter_levels.append(1)

        if not chapters:
            return None, "HTML 中没有可提取的正文"
        notes = []
        if images:
            notes.append("已内嵌 %d 张插图" % len(images))
        if remote_kept:
            notes.append("有 %d 张网络图片下载失败，正文已保留原链接（%s）"
                         % (len(remote_kept), os.path.basename(remote_kept[0])))
        if failed:
            notes.append("有 %d 张图片在本机找不到文件，已跳过（%s）"
                         % (len(failed), failed[0][:80]))
        return {"title": title, "chapters": chapters,
                "chapter_levels": chapter_levels, "images": images,
                "warnings": notes}, None
    except Exception as e:
        return None, f"HTML 读取失败: {e}"


def html_elements(data):
    """read_html 的结构化数据 → 图文元素流（供保留插图的 PDF / 图文重排用）。

    章节标题作为独立文本元素，图片按正文原位置插入，与 EPUB 输出一致。
    """
    imgs = {fname: (fname, blob, _img_ext_of(fname, "", blob))
            for fname, blob in (data.get("images") or [])}

    def lookup(src):
        key = _normalize_img_src(src)
        if key in imgs:
            return imgs[key]
        base = os.path.basename(key)
        return imgs.get(base)

    out = []
    for ctitle, frag in (data.get("chapters") or []):
        if ctitle and str(ctitle).strip():
            out.append(("text", str(ctitle).strip()))
        out.extend(html_fragment_elements(frag, lookup))
    return out


def write_epub_html(data, out_path, title=None):
    """把 read_html 的结构化数据写成带图片的 EPUB"""
    try:
        from ebooklib import epub
    except ImportError:
        return None, "缺少 ebooklib"
    try:
        book = epub.EpubBook()
        book_title = title or data.get("title") or "转换结果"
        book.set_identifier("moxiang-" + str(int(time.time())))
        book.set_title(book_title)
        book.set_language("zh-CN")
        css = """@charset "utf-8";
body { font-family: "Microsoft YaHei", "SimSun", sans-serif; font-size:1em; line-height:1.8; }
h1 { text-align:center; font-size:1.4em; }
p { text-indent:2em; margin:0.4em 0; }
img { max-width:100%; height:auto; display:block; margin:1em auto; }
"""
        st = epub.EpubItem(uid="style", file_name="style/main.css",
                           media_type="text/css", content=css.encode("utf-8"))
        book.add_item(st)

        # 内嵌图片：正文片段里引用的是裸文件名（read_html 已把 src 改写为
        # image_001.png 形式），因此图片必须放在包根目录的同名路径，
        # 否则链接指向不存在的 images/…，阅读器里就是"图片丢失"。
        for fname, blob in data.get("images", []):
            mt = "image/jpeg" if fname.lower().endswith((".jpg", ".jpeg")) else \
                 ("image/png" if fname.lower().endswith(".png") else "image/gif")
            item = epub.EpubItem(uid=fname, file_name=fname,
                                 media_type=mt, content=blob)
            book.add_item(item)

        chap_items = []
        for idx, (ctitle, htmlfrag) in enumerate(data.get("chapters", [])):
            c = epub.EpubHtml(title=ctitle, file_name=f"chap{idx+1:04d}.xhtml", lang="zh-CN")
            c.content = (f"<html><head><title>{ctitle}</title>"
                         f"<link rel='stylesheet' href='style/main.css'/></head>"
                         f"<body><h1>{ctitle}</h1>{htmlfrag}</body></html>")
            book.add_item(c)
            chap_items.append(c)
        book.toc = tuple(chap_items)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = ["nav"] + chap_items
        epub.write_epub(str(out_path), book)
        return out_path, None
    except Exception as e:
        return None, f"EPUB 生成失败: {e}"


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
def write_txt(text, out_path):
    Path(out_path).write_text(text, encoding="utf-8")
    return out_path


# ---------------------------------------------------------------------------
# TXT 章节识别：用通用正则按标题分割，生成 EPUB 目录
# ---------------------------------------------------------------------------
# 常见中文小说章节标题正则（按优先级排列）
CHAPTER_PATTERNS = [
    # 第X章/回/节/卷/部/篇/集/计/讲/课/折/幕/场/辑/编/册 + 可选标题
    re.compile(r"^\s*第\s*[零〇○一二两三四五六七八九十百千万亿0-9０-９]+\s*[章节回卷部篇集话计讲课折幕场辑编册]\s*[^\n]{0,40}$"),
    # 卷X / 第X卷
    re.compile(r"^\s*卷\s*[零〇○一二两三四五六七八九十百千万0-9]+\s*[^\n]{0,40}$"),
    # 数字序号：1. / 1、/ 第一章风格的数字
    re.compile(r"^\s*[0-9]{1,4}\s*[.．、]\s*[^\n]{1,40}$"),
    # Chapter/N/Part 英文
    re.compile(r"^\s*(?:Chapter|Chaper|PART|Part|VOL|Vol)\s*[0-9IVXLC]+\b[^\n]{0,40}$", re.I),
    # 序章/楔子/尾声/番外/后记/自序/引子 等独立成行
    re.compile(r"^\s*(?:序章|序言|自序|楔子|引子|尾声|后记|番外|终章|结语|引言|前言|楔子[一二三四五六七八九十]?)\s*[^\n]{0,20}$"),
    # 中文数字序号：一、童年 / 三．出发（中文书最常见的分节写法）
    re.compile(r"^\s*[零〇一二三四五六七八九十百]{1,3}\s*[、.．]\s*(?![零〇一二三四五六七八九十百两])\s*[^\n]{1,40}$"),
    # 括号序号：（二）归途 / (三)出发
    re.compile(r"^\s*[（(][零〇一二三四五六七八九十百]{1,3}[)）]\s*[^\n]{1,40}$"),
    # 上部 / 中部 / 下部 这类卷册标题
    re.compile(r"^\s*[上中下]部\s*[^\n]{0,30}$"),
]


# 章节标题不会以句末/停顿标点结尾。「第一章讲的是这个道理。」这类正文句子
# 若被当成标题，取消 80 条上限后一本书能造出几百个假章节，必须先挡掉。
_HEAD_TAIL_BAD = "。，、；：,;:"

# 分章规则只能有一份：阅读器目录、单本导出、批量转 EPUB 必须是同一套，
# 否则「另一处能切出来、这里切不出来」——目录里就只剩一条「正文」。
# moxiang_toc.TXT_RULE 是唯一定义处，这里只缓存编译结果，避免逐行重复编译。
_TOC_RULE = {"tried": False, "mod": None, "pat": None}


def _toc_rule_match(line):
    """这一行是否命中公共分章规则（moxiang_toc.TXT_RULE）。"""
    if not _TOC_RULE["tried"]:
        _TOC_RULE["tried"] = True
        try:
            import moxiang_toc as _toc
            _TOC_RULE["mod"] = _toc
            _TOC_RULE["pat"] = _toc.compile_rule()[0]
        except Exception:
            _TOC_RULE["mod"] = None
            _TOC_RULE["pat"] = None
    mod, pat = _TOC_RULE["mod"], _TOC_RULE["pat"]
    if mod is None or pat is None:
        return False
    try:
        return mod._rule_hits(mod.normalize_line(line), pat)
    except Exception:
        return False


def _is_chapter_line(line):
    """判断一行是否为章节标题（宽档：公共规则 + 数字/中文序号）"""
    s = (line or "").strip()
    if not s or len(s) > 45:
        return False
    if s[-1] in _HEAD_TAIL_BAD:
        return False
    if _toc_rule_match(s):
        return True
    for pat in CHAPTER_PATTERNS:
        if pat.match(s):
            return True
    return False


STRONG_CHAPTER_PATTERNS = [
    CHAPTER_PATTERNS[0],   # 第X章 / 回 / 节 / 卷 / 部 / 篇 / 集
    CHAPTER_PATTERNS[1],   # 卷X
    CHAPTER_PATTERNS[3],   # Chapter / Part N
    CHAPTER_PATTERNS[4],   # 序章 / 楔子 / 尾声 / 番外 / 后记
]


def _is_strong_chapter_line(line):
    """只要「第X章/回/卷」「Chapter N」「序章/尾声」这类硬章节标题。

    PDF 目录书签用这一档：普通「1.」列表项也算章节的话，一本散文集
    会生成上百条大纲，iPhone 图书里翻目录反而更难用。

    判据 = 公共分章规则（moxiang_toc.TXT_RULE，含「第十二话」「Chapter 三」
    「Episode 5」「上卷/中卷」）+ 本模块历史上认的硬标题（自序/结语/引言 等）。
    取并集，只增不减：旧版能切出来的章节，新版绝不能丢。
    """
    s = (line or "").strip()
    if not s or len(s) > 45:
        return False
    if s[-1] in _HEAD_TAIL_BAD:
        return False
    if _toc_rule_match(s):
        return True
    return any(pat.match(s) for pat in STRONG_CHAPTER_PATTERNS)


def _is_heading_like(line):
    """短行且无句末标点：标题、署名、图注、栏目标记、期号栏。

    只用于 repair_text 的断行合并保护（这类行必须独占一段），
    不参与按规则分章，避免把正文短句误当成章节。
    """
    s = (line or "").strip()
    if not s or len(s) > 14:
        return False
    if s[-1] in END_CHARS or s[-1] in CONTINUE_CHARS:
        return False
    if s[0] in "，。、；：）”’》】":
        return False
    return True


def _norm_chapter_title(title):
    """章节标题归一化：去掉空白、标点、破折号，用于识别重复标题"""
    s = re.sub(r"[\s\u3000]", "", title)
    s = re.sub(r"[—\-－_：:·.．,，、\"'“”‘’()（）\[\]【】]", "", s)
    return s


def chunk_chapters(text, size=9000):
    """没有章节结构时的兜底分块：按篇幅切成若干「第 N 部分」。

    单章过大是 Apple Books 翻页闪退的主因（一本书塞进一个 XHTML，
    每次翻页都要把整章塞进排版引擎）。切分尽量落在段落边界，标题里
    标明序号，读者仍能从目录跳转。
    """
    body = str(text or "")
    if len(body) <= size:
        return [("正文", body)]
    out, n, pos = [], 1, 0
    while pos < len(body):
        end = min(pos + size, len(body))
        if end < len(body):
            cut = body.rfind("\n\n", pos, end)
            if cut > pos + size // 2:
                end = cut
        seg = body[pos:end].strip()
        if seg:
            out.append(("第 %d 部分" % n, seg))
            n += 1
        pos = end
    return out or [("正文", body)]


def split_chapters(text, min_chapter=3):
    """
    用正则识别章节标题，把纯文本切分成 [(标题, 正文), ...]。
    自动合并相邻的重复标题（如"第一章 搭救"+"第一章搭救——"）。
    若识别到的章节数 < min_chapter，则视为无章节结构，返回单章。
    """
    lines = text.splitlines()
    # 与 EPUB / PDF 目录同一套口径：优先「第X章」级硬标题，没有才退数字序号，
    # 命中过多（编号列表）视为噪声不分章，避免目录里塞满「2.367%…」这种句子
    picked, _strict = pick_chapter_marks(lines, min_chapter)
    marks = [(i, lines[i].strip()) for i in picked]   # (行号, 标题)
    if not marks:
        return [("正文", text)]

    # 合并相邻重复标题：标题归一化相同 且 前者正文为空 → 用前者标题名，正文起点用后者
    merged = []
    i = 0
    while i < len(marks):
        start, title = marks[i]
        # 向后看：紧邻的下一标记若与当前是同一章（归一化相同），且中间无正文，则跳过后者
        while (i + 1 < len(marks) and
               _norm_chapter_title(marks[i + 1][1]) == _norm_chapter_title(title) and
               marks[i + 1][0] - start <= 3):
            i += 1
        # 重复标题取后者：目录页的「第二章」后面紧跟正文的「第二章」，
        # 正文起点必须用后者，否则该章正文为空、整章被当成空页丢掉
        merged.append((marks[i][0], title))
        i += 1
    marks = merged

    # 书籍自己的目录页：连续多个标题之间几乎没有正文，是目录条目而不是正文分章。
    # 整批丢弃（不是留到最后一条），交给正文里的真标题去分章，
    # 否则「第二章」会被目录里的条目占掉、正文挤进上一章（实测「引子」吞掉整本）。
    drop = set()
    k = 0
    while k < len(marks):
        j = k
        while j + 1 < len(marks):
            gap = "\n".join(lines[marks[j][0] + 1:marks[j + 1][0]]).strip()
            if len(gap) < 15:
                j += 1
            else:
                break
        if j - k >= 2:
            drop.update(range(k, j + 1))
            k = j + 1
        else:
            k += 1
    if drop and len(marks) - len(drop) >= min_chapter:
        marks = [m for i, m in enumerate(marks) if i not in drop]

    if len(marks) < min_chapter:
        return [("正文", text)]

    chapters = []
    head = "\n".join(lines[:marks[0][0]]).strip()
    if head and len(head) > 20:
        chapters.append(("序", head))

    for k, (start, title) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(lines)
        body = "\n".join(lines[start + 1:end]).strip()
        # 正文开头若仍是标题行，去掉
        blines = body.splitlines()
        while blines and _is_chapter_line(blines[0]):
            blines = blines[1:]
        body = "\n".join(blines).strip()
        chapters.append((title, body))

    # 目录页里的「第一章 xxx」与正文标题会形成只有标题没有正文的空章，
    # 丢掉这些空章，EPUB 里才不会出现一串空页面（正文一个字都不少）
    kept = [(t, b) for t, b in chapters if b.strip()]
    if kept:
        chapters = kept
    return chapters


def write_epub_chapters(chapters, out_path, title="转换结果", cover=None):
    """按章节列表生成带目录的 EPUB"""
    try:
        from ebooklib import epub
    except ImportError:
        return None, "缺少 ebooklib"
    book = epub.EpubBook()
    book.set_identifier("moxiang-" + str(int(time.time())))
    book.set_title(title)
    book.set_language("zh-CN")
    css = """@charset "utf-8";
body { font-family: "Microsoft YaHei", "SimSun", "Noto Sans CJK SC", sans-serif;
       font-size: 1em; line-height: 1.8; }
p { text-indent: 2em; margin: 0.4em 0; }
h1 { text-align:center; font-size:1.4em; margin:1.2em 0 0.8em; }
"""
    style = epub.EpubItem(uid="style", file_name="style/main.css",
                          media_type="text/css", content=css.encode("utf-8"))
    book.add_item(style)

    if cover and isinstance(cover, tuple) and isinstance(cover[0], (bytes, bytearray)):
        cdata, cext = apple_safe_image(cover[0], cover[1] if len(cover) > 1 else "png")
        book.set_cover("images/cover." + cext, cdata, create_page=False)

    chap_items = []
    for idx, (ctitle, cbody) in enumerate(chapters):
        # 空章名不造「第N节」：那是原稿里没有的标题，Calibre 转 Word 时会
        # 变成正文里凭空出现的一行。
        c = epub.EpubHtml(title=ctitle or "",
                          file_name=f"chap{idx+1:04d}.xhtml", lang="zh-CN")
        paras = [p for p in cbody.split("\n\n") if p.strip()]
        if not paras:
            paras = [p for p in cbody.split("\n") if p.strip()]
        body_html = f"<h1>{ctitle}</h1>" if ctitle and ctitle != "正文" else ""
        for p in paras:
            esc = p.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            body_html += f"<p>{esc}</p>"
        c.content = f"<html><head><title>{ctitle}</title><link rel='stylesheet' href='style/main.css'/></head><body>{body_html}</body></html>"
        book.add_item(c)
        chap_items.append(c)

    # 只有真实章名才进目录；图片批量没有章名时不生成一串空目录项。
    book.toc = tuple(c for c, (t, _b) in zip(chap_items, chapters)
                     if (t or "").strip() and (t or "").strip() != "正文")
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + chap_items
    epub.write_epub(str(out_path), book)
    return out_path, None


def write_epub(text, out_path, title="转换结果"):
    """生成带中文字体声明的 EPUB，避免缺字体"""
    try:
        from ebooklib import epub
    except ImportError:
        return None, "缺少 ebooklib"
    book = epub.EpubBook()
    book.set_identifier("moxiang-" + str(int(time.time())))
    book.set_title(title)
    book.set_language("zh-CN")

    css = """@charset "utf-8";
body { font-family: "Microsoft YaHei", "SimSun", "Noto Sans CJK SC", sans-serif;
       font-size: 1em; line-height: 1.8; }
p { text-indent: 2em; margin: 0.4em 0; }
"""
    style = epub.EpubItem(uid="style", file_name="style/main.css",
                          media_type="text/css", content=css.encode("utf-8"))
    book.add_item(style)

    paras = [p for p in text.split("\n\n") if p.strip()]
    # 无章节结构的原文：不造「正文」这种原稿没有的章名/目录项，
    # 否则 Calibre 转 Word 时会把它写成一行凭空标题。
    c1 = epub.EpubHtml(title="", file_name="chap01.xhtml", lang="zh-CN")
    body = "".join(f"<p>{p.replace('&', '&amp;').replace('<', '&lt;')}</p>" for p in paras)
    c1.content = f"<html><head><link rel='stylesheet' href='style/main.css'/></head><body>{body}</body></html>"
    book.add_item(c1)
    book.toc = ()
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1]
    epub.write_epub(str(out_path), book)
    return out_path, None


def rtf_to_elements(rtf, max_images=300):
    """RTF -> [("text", 文本), ("img", (key, 图片字节)), ...]，保持原位置。

    阅读器把正文与插图都放在 RTF 里（\\pict 内联），但导出其它格式时只用
    纯文本，插图就全丢了。这里按段落顺序还原：RtfBuilder 每个元素都是
    {\\pard…\\par} 一段，段内有 \\pict 就是插图，否则取段落文字。逐段处理
    可以完全避开字体表等文件头，不会混进乱字符。
    """
    s = str(rtf or "")
    if not s:
        return []
    out = []
    n_img = 0
    pos = 0
    while True:
        k = s.find("{\\pard", pos)
        if k < 0:
            break
        end = s.find("\\par}", k)
        if end < 0:
            break
        seg = s[k + 1:end]
        pos = end + 5
        if "\\pict" in seg:
            m = re.search(r"\\pict\\(\w+)[^{}]*? ([0-9a-fA-F]{16,})", seg)
            if not m or n_img >= max_images:
                continue
            try:
                data = bytes.fromhex(m.group(2))
            except Exception:
                continue
            if not data:
                continue
            key = "rtf%d" % n_img
            n_img += 1
            out.append(("img", (key, data)))
            continue
        # 段内文字：先解 \uNNNN? 与 \'XX，再清掉其余控制字
        t = re.sub(r"\\u(-?\d+)\?",
                   lambda x: chr(int(x.group(1)) & 0xFFFF), seg)
        t = re.sub(r"\\'([0-9a-fA-F]{2})",
                   lambda x: chr(int(x.group(1), 16)), t)
        t = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", t)
        t = t.replace("\\\\", "\\").replace("\\{", "{").replace("\\}", "}")
        t = t.replace("{", "").replace("}", "").strip("\n")
        if t.strip():
            out.append(("text", t))
    return out


# Apple Books（iPhone / iPad 自带图书）只稳定支持 JPEG / PNG / GIF / SVG。
# PDF 内嵌图常见 JPEG2000（jpx）、TIFF、BMP，网页源常见 WebP、AVIF，
# 原样打包会在苹果设备上变成空白图，必须统一转 PNG。
_APPLE_IMG_EXT = ("png", "jpg", "jpeg", "gif", "svg")


def apple_safe_image(data, ext):
    """把苹果图书不支持的图片格式转成 PNG，返回 (字节, 扩展名)。"""
    ext = (ext or "png").lower().lstrip(".")
    if ext == "jpe":
        ext = "jpg"
    if ext in _APPLE_IMG_EXT:
        return data, ext
    try:
        from PIL import Image
        import io as _io
        im = Image.open(_io.BytesIO(data))
        im.load()
        if im.mode in ("P", "LA", "PA"):
            im = im.convert("RGBA")
        elif im.mode not in ("RGB", "RGBA", "L"):
            im = im.convert("RGB")
        buf = _io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        return buf.getvalue(), "png"
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:5123")
    try:
        import fitz
        pix = fitz.Pixmap(data)
        if pix.colorspace is not None and pix.colorspace.n not in (1, 3):
            pix = fitz.Pixmap(fitz.csRGB, pix)
        return pix.tobytes("png"), "png"
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:5131")
    # 实在解不开就退回 PNG 声明（宁可一张图出错，不让整本损坏）
    return data, "png"


def pdf_cover_candidate(doc, max_chars=200):
    """PDF 首页像封面（文字很少）时渲染成 JPEG，供 EPUB 书影用。

    Apple Books 书架按 cover-image 显示书影，没封面就是灰底文字块。
    首页文字多的（正文/目录直接从第一页开始）不当作封面，避免张冠李戴。
    """
    try:
        if doc is None or len(doc) < 1:
            return None
        page = doc[0]
        if len((page.get_text() or "").strip()) > max_chars:
            return None
        pix = page.get_pixmap(dpi=150)
        return pix.tobytes("jpg", jpg_quality=85), "jpeg"
    except Exception:
        return None


MAX_CHAPTERS = 80            # 宽规则（1. / 一、）的噪声上限
MAX_STRONG_CHAPTERS = 2000   # 硬编号标题的上限（防病态文件，正常书到不了）


def pick_chapter_marks(lines, min_chapters=3, max_chapters=MAX_CHAPTERS):
    """从行/段落列表里挑章节标题下标。

    优先「第X章 / 第X回 / 卷X / Chapter N」这类硬标题；一本书没有硬标题时
    才退到「一、」「1.」这种宽规则。宽规则命中过多（一本散文集的编号列表
    能命中一百多条）视为列表噪声，宁可不分章，也不给用户一堆假章节。

    80 条上限只约束宽规则。硬编号标题是明确的章号，一本 300 章的长篇小说
    不该因为「超过 80 章」就整本不分章、目录只剩一条「正文」——那是实测
    发现的老问题（18300 行、300 章的书原来输出 1 章）。
    """
    items = [str(x) for x in lines]
    strong = [i for i, t in enumerate(items) if _is_strong_chapter_line(t)]
    if min_chapters <= len(strong) <= MAX_STRONG_CHAPTERS:
        return strong, True
    loose = [i for i, t in enumerate(items) if _is_chapter_line(t)]
    if min_chapters <= len(loose) <= max_chapters:
        return loose, False
    return [], False


def _chapter_spans(elements, min_chapters=3):
    """在图文元素流里找章节标题，返回 [(起, 止, 标题)]。

    苹果图书里整本书塞进一个 XHTML 会明显变慢，而且没有目录无法跳章。
    识别不到 min_chapters 个标题就当无章节结构，整本一章。
    """
    texts = [str(v) if k == "text" else "" for k, v in elements]
    marks, _strict = pick_chapter_marks(texts, min_chapters)
    if not marks:
        return [(0, len(elements), "正文")]
    spans = []
    if marks[0] > 0:
        head = "".join(str(elements[i][1]) for i in range(marks[0]) if elements[i][0] == "text")
        if len(head.strip()) > 20:
            spans.append((0, marks[0], "序"))
    for k, idx in enumerate(marks):
        end = marks[k + 1] if k + 1 < len(marks) else len(elements)
        spans.append((idx, end, str(elements[idx][1]).strip()))
    return spans


_SEAM_MARK_RE = re.compile(r"^(上接|下转|转|见)\s*[A-Za-z]?\s*\d+\s*版")


def strip_running_heads(page_elements, pages):
    """删掉每页重复的页眉页脚（书名、丛书名、栏目名）。

    扫描书顶部几乎每页都印丛书名/书名。逐页识别后它混进正文：读屏每翻一页
    先念一遍书名，正文段尾还会被粘住（「…处方以逍遥散…当归、现代著名老中医
    名著重刊丛书」）。规则：同一文本在 3 页以上都出现在该页首个/末个文本位，
    就当页眉页脚处理。只删这类每页复现的短行，正文一句不动。
    """
    heads, tails = {}, {}

    def key(t):
        return re.sub(r"\s+", "", str(t))[:40]

    for i in range(pages):
        els = page_elements.get(i) or []
        txt = [(j, v) for j, (k, v) in enumerate(els) if k in ("p", "h", "text")]
        if not txt:
            continue
        for (j, v), box in ((txt[0], heads), (txt[-1], tails)):
            s = str(v).strip()
            # 正文白名单：日期/期号/版本号、章节标题、完整句、长句即使每页
            # 重复也是正文信息，不是版式噪声。2.0.37 误伤对照实测「2024 年4 月」
            # 曾被这一层当成重复页眉整行删掉（本函数只有 ad_filter=True 才跑，
            # 所以表现为「开广告过滤才丢日期、开 ABBYY 不丢」）。引流广告句
            # 命中 _WM_SOLICIT_RE 时 _wm_protected 返回 False，仍照常滤除。
            if 2 <= len(s) <= 60 and not _wm_protected(s):
                box.setdefault(key(s), []).append((i, j))
    drop = set()
    for box in (heads, tails):
        for _k, hits in box.items():
            if len({h[0] for h in hits}) >= 3:
                drop |= set(hits)
    if not drop:
        return page_elements
    out = {}
    for i in range(pages):
        els = page_elements.get(i)
        if not els:
            continue
        out[i] = [e for j, e in enumerate(els) if (i, j) not in drop]
    return out


def repair_page_seams(elements):
    """跨页接缝修复：页尾残句去重 + 被切成两页的段落接回去。

    扫描刊是逐页独立识别的，一篇文章从上一版排到下一版时会出现两种毛病：

      ① 上一页末尾留着半句（「对于这类配置来说，我优先推荐搭配」），下一
         页又从完整一句重新排（「对于这类配置来说，我优先推荐搭配19英寸
         的液晶显示器…」）。翻过这一页就像同一两句读了两遍。
      ② 上一页末段没写完（结尾不是句末标点），下一页接着写后半句，中间
         只隔着「上接B03版」，读起来像话没说完就跳了。

    这里按页界统一处理：① 删掉页尾那半句（下一页有完整的，内容不丢）；
    ② 把两截接成一段。只动重复与断裂处，一个字不加不减。
    """
    els = list(elements)
    pages = [i for i, (k, _v) in enumerate(els) if k == "page"]
    if len(pages) < 2:
        return els
    drop = set()
    append = {}
    for pi in pages:
        prev = None
        for j in range(pi - 1, max(-1, pi - 12), -1):
            if els[j][0] in ("p", "text"):
                prev = j
                break
            if els[j][0] == "page":
                break
        nxt = None
        for j in range(pi + 1, min(len(els), pi + 8)):
            if els[j][0] in ("p", "text"):
                nxt = j
                break
            if els[j][0] == "page":
                break
        if prev is None or nxt is None or prev in drop or nxt in drop:
            continue
        a, b = str(els[prev][1]).strip(), str(els[nxt][1]).strip()
        if not a or not b:
            continue
        # ① 页尾残句 = 下一页某段的开头几个字，且下一页更长 → 残句是重复的
        if (6 <= len(a) <= 60 and a[-1] not in "。！？…”』」》"
                and not _SEAM_MARK_RE.match(a) and a[:10] == b[:10]
                and len(b) > len(a)):
            drop.add(prev)
            continue
        # 反向：下一页那句其实是上一页的残片（更短），留上一页的完整版
        if (6 <= len(b) <= 60 and b[-1] not in "。！？…”』」》"
                and not _SEAM_MARK_RE.match(b) and b[:10] == a[:10]
                and len(a) > len(b) + 6):
            drop.add(nxt)
            continue
        # ② 页尾段没写完，下一页正文接着写 → 接成一段
        if (len(a) >= 25 and a[-1] not in "。！？…”』」》"
                and not _SEAM_MARK_RE.match(b) and els[nxt][0] != "h"
                and len(b) >= 12):
            append[prev] = b
            drop.add(nxt)
    # ③ 版面署名/微博号：报纸每版页脚都印「工程师点评|王宇」「责编|… 美编|…」
    # 「@电脑报薛昱」，跨版续文时两版都有，读者会连着听到两遍。同一张署名
    # 只留第一次出现。正文以「编辑点评：」开头的不含竖线，不会误伤。
    seen_sign = set()
    for i, (k, v) in enumerate(els):
        if i in drop or k not in ("p", "h", "text"):
            continue
        t = str(v).strip()
        nhan = sum(1 for c in t if "\u4e00" <= c <= "\u9fff")
        if not t or len(t) > 40 or nhan > 30:
            continue
        if not (t.startswith("@") or ("|" in t or "｜" in t)):
            continue
        key = re.sub(r"\s+", "", t)
        if key in seen_sign:
            drop.add(i)
        else:
            seen_sign.add(key)
    out = []
    for i, (k, v) in enumerate(els):
        if i in drop:
            continue
        if i in append:
            out.append((k, str(v).rstrip() + str(append[i]).lstrip()))
        else:
            out.append((k, v))
    return out


_SENT_END = "。！？…”’』」）】》〉〕.?!~；;：:"


def _join_cut(a, b):
    """拼两截断句：中文直接接，英文单词之间补一个空格。"""
    if not a:
        return b
    if not b:
        return a
    if a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum():
        return a + " " + b
    return a + b


def merge_cut_segments(elements):
    """把被版面块切碎的一句话接回去（文字层 PDF 与 OCR 共用）。

    文字层 PDF 的文本块是按行/按栏输出的，一句话常被切成两个块，中间还夹
    着下一块的标题：``…以至终生不`` + ``会忘记。写在前面的话``。读起来就是
    「话没说完突然跳走」。这里只做一件事：上一段没以句末标点收尾时，从下一
    段里取出到第一个句末标点为止的部分接上去，剩下的仍作为独立段落。

    上一个段落短于 15 字时不拼——那多半是「工程师点评」「航嘉冷静王标准版」
    这类标签，拼上去反而把标签糊进正文。text 元素可能含多行，只取末行判断。
    """
    out = []
    for kind, val in elements:
        if kind in ("p", "text") and out and out[-1][0] in ("p", "text"):
            prev = str(out[-1][1])
            lines = prev.rstrip().split("\n")
            last = lines[-1].strip()
            t = str(val).strip()
            if last and len(last) >= 15 and last[-1] not in _SENT_END and t:
                cut = -1
                for i, ch in enumerate(t[:60]):
                    if ch in _SENT_END:
                        cut = i
                        break
                if cut >= 0:
                    lines[-1] = _join_cut(last, t[:cut + 1])
                    pkind = out[-1][0]
                    out[-1] = (pkind, "\n".join(lines))
                    rest = t[cut + 1:].strip()
                    if rest:
                        out.append((kind, rest))
                    continue
                if len(t) > 25:
                    lines[-1] = _join_cut(last, t)
                    out[-1] = (out[-1][0], "\n".join(lines))
                    continue
        out.append((kind, val))
    return out


def merge_cut_text(text):
    """纯文本版本的断句缝合：把 PDF 文本块切开的半句话接回上一段。

    文字层 PDF 整本书最终走 split_chapters/纯文本分章（不经元素列表），
    断句就发生在「一个文本块一段」这一层。规则与 merge_cut_segments 一致：
    上一段末行不足 15 字不拼（那是标签），末行无句末标点才拼，只取到下一个
    句末标点为止，剩余部分仍独立成段。
    """
    segs = [s.strip() for s in re.split(r"\n\s*\n", str(text or "")) if s.strip()]
    out = []
    for s in segs:
        if out:
            prev = out[-1]
            lines = prev.split("\n")
            last = lines[-1].strip()
            if len(last) >= 15 and last[-1] not in _SENT_END:
                cut = -1
                for i, ch in enumerate(s[:60]):
                    if ch in _SENT_END:
                        cut = i
                        break
                if cut >= 0:
                    lines[-1] = _join_cut(last, s[:cut + 1])
                    out[-1] = "\n".join(lines)
                    rest = s[cut + 1:].strip()
                    if rest:
                        out.append(rest)
                    continue
                if len(s) > 25:
                    lines[-1] = _join_cut(last, s)
                    out[-1] = "\n".join(lines)
                    continue
        out.append(s)
    return "\n\n".join(out)


_BARE_CHAPTER_RE = re.compile(r"^第\s*[零〇○一二两三四五六七八九十百千万亿0-9０-９]+\s*[章节回卷部篇集]\s*$")


def _page_head_title(elements, start, end, head):
    """把光秃秃的「第七章」补成「第七章 厥阴辨证原理及临证指要」。

    扫描件里章号和大标题常被切成两三个文本块，中间还夹着「一、两阴交尽」
    这种编号小标题，所以往后找第一条「不带编号、不带句末标点」的短行。
    宁可只留「第七章」，也不猜——补错标题比目录难看更糟糕。
    """
    head = (head or "").strip()
    if not head or not _BARE_CHAPTER_RE.match(head):
        return head
    cand = None
    for kind, val in elements[start:end]:
        if kind not in ("text", "p", "h"):
            continue
        for ln in str(val).split("\n")[:2]:
            s = " ".join(ln.split())
            if not s or s == head or len(s) > 26 or len(s) < 4:
                continue
            if _is_chapter_line(s) or re.match(r"^[（(]?[0-9零〇一二三四五六七八九十百]{1,3}\s*[、.．)）]", s):
                continue
            if s[-1] in _SENT_END or s[-1] in "，、；：":
                continue
            if re.fullmatch(r"[0-9〇一二三四五六七八九十百\s\-—–]+", s):
                continue
            cand = s
            break
        if cand:
            break
    return (head + " " + cand) if cand else head


def _epub_chapter_spans(elements):
    """EPUB 分章：优先按 ("page", n) 标记（扫描页 OCR 一页一章），否则按标题。

    一页一章是给苹果图书的：单章只有几十 KB，翻页不必解析几百 KB 的大文件；
    「整本一个大章节」正是之前翻到页尾闪退回书架的原因。

    返回 (spans, page_mode)；page_mode=True 说明是按原刊页切的，
    目录要另外聚合（见 _page_mode_toc）。
    """
    pages = [i for i, (k, _v) in enumerate(elements) if k == "page"]
    if len(pages) >= 2:
        spans = []
        if pages[0] > 0:
            spans.append((0, pages[0], "封面"))
        for n, i in enumerate(pages):
            end = pages[n + 1] if n + 1 < len(pages) else len(elements)
            if end <= i + 1:
                continue
            spans.append((i + 1, end, "原刊第 %s 页" % elements[i][1]))
        if spans:
            return spans, True
    return _chapter_spans(elements), False


def _page_mode_toc(chapters, items, heads):
    """一页一章的扫描书：目录按原刊章节聚合，不再平铺 N 条「原刊第 N 页」。

    文件仍是一页一个 XHTML（翻页稳定、单文件小），只有目录这一层还原成
    「第几章」。531 页的书原来目录 530 条、读屏要念半小时，现在十条左右。

    **页码永远不进目录**：识别不到 3 个硬章节标题时（《朱小南妇科经验选》
    这类无章节书），目录只留一条「正文」，不再退化成逐页的「原刊第 N 页」
    ——读者要翻十几次目录才能越过封面和前言，而页码本身不带任何信息。

    返回 book.toc 的列表；每条都挂在真实 EpubHtml 上（锚点 id 唯一），
    不另外造 Link——否则 NCX 里多条 navPoint 会撞成同一个 id。
    """
    groups, front, cur = [], [], None
    for (ctitle, _parts), item, head in zip(chapters, items, heads):
        if head and _is_strong_chapter_line(head):
            cur = [head, item]
            groups.append(cur)
        elif cur is None:
            front.append(item)

    def retitle(item, title):
        item.title = title
        try:
            item.content = re.sub(r"<title>.*?</title>",
                                  "<title>%s</title>" % title,
                                  str(item.content), count=1, flags=re.S)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:5509")
        return item

    if len(groups) < 3:
        # 识别到的真章节不足：只列已有的章节（有就列，没有就一条「正文」），
        # 未识别到的页仍然在书里，顺着翻就能读到，只是不占目录条目。
        if groups:
            toc = []
            if front:
                toc.append(retitle(front[0], "正文前"))
            for title, first in groups:
                toc.append((retitle(first, title), []))
            return toc
        if not items:
            return []
        # 页级文件自身的标题也一并改掉：Calibre 再转 MOBI/AZW3 时不会
        # 拿「原刊第 N 页」当章节名去生成新目录。
        first_page = retitle(items[0], "正文")
        for it in items[1:]:
            retitle(it, "正文")
        return [first_page]

    toc = []
    if front:
        toc.append(retitle(front[0], "正文前（封面·序·目录）"))
    for title, first in groups:
        toc.append((retitle(first, title), []))
    return toc


# ---------------- EPUB 源自检与清洗重建 ----------------
# 第三方工具（PDF→EPUB）常留下这些痕迹，苹果旁白读到会重复念、卡住不往下走：
#   ① 一页一个 XHTML 文件，每页末尾塞「返回目录」，链接还是无效锚点；
#   ② 每页重复刊头（栏目名、出版日期、责编/设计/校对）；
#   ③ 纯页码、扫码提示、中转站水印。
# 这些都不是 EPUB 规范要求的内容，属于转换残留，清掉不影响正文一个字。
# 出现在任何位置都算残留（正文里不会这么写）
_EPUB_JUNK_ANY = [
    r"^返回目录$", r"^返回书目$", r"^返\s*回\s*目\s*录$", r"^回目录$", r"^回到目录$",
    r"^(责编|编辑|设计|校对|美编|排版|视觉|监制|统筹)\s*[：:].{0,60}$",
    r"^(扫码|扫一扫|扫描二维码).{0,24}$",
]
# 只在文件首尾才当页眉页脚：正文里单独一行的「1」「2025年1月6日」可能是
# 列表项、数据表、正文日期，绝不能一刀切删掉（实测会误杀《思考的维度》17 行）。
_EPUB_JUNK_EDGE = [
    r"^[-—–\s]*\d{1,3}[-—–\s]*$",                       # 纯页码
    r"^第?\s*\d{1,3}\s*页$",
    r"^\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日$",       # 出版日期
    r"^第\s*\d+\s*期$",
    r"^[\u4e00-\u9fa5]{2,8}\s*[（(]\s*\d{4}\s*年?\s*第?\s*\d+\s*期?[)）]$",
]
_EPUB_JUNK_ANY_RE = re.compile("|".join("(?:%s)" % p for p in _EPUB_JUNK_ANY), re.I)
_EPUB_JUNK_EDGE_RE = re.compile("|".join("(?:%s)" % p for p in _EPUB_JUNK_EDGE), re.I)
_EPUB_SPAM_RE = re.compile(
    r"(此电子书|本书|本电子书|本资源).{0,24}(制作|整理|提供|搜集).{0,120}(微信|公众号|QQ|qq|网址|群)",
    re.S)


def epub_junk_line(s, edge=False):
    """这一行是不是转换工具留下的页脚套话。

    edge=True 表示该行位于文件开头或结尾（页眉/页脚位置），此时纯页码、
    出版日期、刊名期号才算残留；正文中间的同类行一律当正文保留。
    """
    s = " ".join(str(s).split())
    if not s:
        return False
    if _EPUB_JUNK_ANY_RE.match(s):
        return True
    if edge and _EPUB_JUNK_EDGE_RE.match(s):
        return True
    if len(s) < 200 and _EPUB_SPAM_RE.search(s):
        return True
    return False


def epub_health(path):
    """EPUB 体检，只看结构不解图片，几十毫秒。

    返回 (issues, info)：
      issues  [{"key","title","count"}]，空列表 = 结构正常
      info    {"docs","junk_lines","junk_chars","median","bad_links","fixed","toc_docs"}
    """
    import zipfile

    issues = []
    info = {"docs": 0, "junk_lines": 0, "junk_chars": 0, "median": 0,
            "bad_links": 0, "fixed": False, "toc_docs": 0, "images": 0}
    try:
        z = zipfile.ZipFile(str(path))
    except Exception as e:
        return [], info
    names = z.namelist()
    opfs = [n for n in names if n.lower().endswith(".opf")]
    if not opfs:
        z.close()
        return [], info
    opf = z.read(opfs[0]).decode("utf-8", "ignore")
    base = opfs[0].rsplit("/", 1)[0] if "/" in opfs[0] else ""
    info["fixed"] = bool(re.search(
        r"(rendition:layout[^>]*pre-paginated|pre-paginated[^>]*rendition:layout)", opf, re.I))

    man = {}
    for m in re.finditer(r"<item\s[^>]*>", opf):
        tag = m.group(0)
        i = re.search(r'id="([^"]+)"', tag)
        h = re.search(r'href="([^"]+)"', tag)
        t = re.search(r'media-type="([^"]+)"', tag)
        if i and h:
            mt = (t.group(1) if t else "").lower()
            man[i.group(1)] = (h.group(1), mt)
            if mt.startswith("image/"):
                info["images"] += 1
    docs = []
    for m in re.finditer(r"<itemref\s[^>]*>", opf):
        i = re.search(r'idref="([^"]+)"', m.group(0))
        if not i:
            continue
        href, mt = man.get(i.group(1), (None, ""))
        if not href:
            continue
        if not href.startswith(base + "/") and base:
            href = base + "/" + href.lstrip("/")
        docs.append(href.lstrip("/"))
    docs = [d for d in docs if d in names]
    info["docs"] = len(docs)

    sizes = []
    for d in docs:
        try:
            raw = z.read(d)
        except Exception:
            continue
        sizes.append(len(raw))
        txt = raw.decode("utf-8", "ignore")
        body = re.sub(r"<(head|script|style)[^>]*>.*?</\1>", "", txt, flags=re.S | re.I)
        body = re.sub(r"</(p|div|h[1-6]|li|tr)>", "\n", body, flags=re.I)
        body = re.sub(r"<br\s*/?>", "\n", body, flags=re.I)
        plain = re.sub(r"<[^>]+>", "\n", body)
        plain = plain.replace("&nbsp;", " ").replace("&amp;", "&")
        _lines = [" ".join(x.split()) for x in plain.split("\n")]
        _lines = [x for x in _lines if x]
        for _i, s in enumerate(_lines):
            if epub_junk_line(s, edge=(_i < 2 or _i >= len(_lines) - 2)):
                info["junk_lines"] += 1
                info["junk_chars"] += len(s)
        info["bad_links"] += len(re.findall(r'href="#[^"]*\.xhtml[^"]*"', txt, re.I))
        if re.search(r"<title[^>]*>[^<]*目录", txt, re.I) or "toc" in d.lower():
            info["toc_docs"] += 1
    z.close()
    if sizes:
        info["median"] = sorted(sizes)[len(sizes) // 2]

    if info["junk_lines"] >= 10 or info["junk_chars"] >= 200:
        issues.append({"key": "junk", "title": "页脚/刊头套话",
                       "count": info["junk_lines"]})
    if info["bad_links"] >= 5:
        issues.append({"key": "bad_link", "title": "无效的「返回目录」链接",
                       "count": info["bad_links"]})
    # 注意：文件数多、单个文件小，本身不是病 —— 按章/按篇拆分的书都这样。
    # 只有同时存在页脚套话或无效「返回目录」链接时，才说明是「一页一文件」的
    # PDF 转换残留，这时把它作为附加说明挂到问题时上（见 GUI 文案）。
    if info["fixed"]:
        issues.append({"key": "fixed", "title": "固定版式排版（旁白只能逐页翻）", "count": 1})
    return issues, info


def epub_repair(src, out, progress=None):
    """EPUB 源清洗重建：去掉页脚套话、按原文章边界分文件、图片一张不丢。

    用于「同一本 EPUB 转 EPUB」时，把第三方工具留下的结构毛病修掉。
    返回 (out_path, warnings)。
    """
    import html as htmlmod
    import posixpath
    try:
        import ebooklib
        from ebooklib import epub as _epub
    except ImportError:
        return None, ["缺少 ebooklib，无法重建 EPUB"]

    warns = []
    try:
        book = _epub.read_epub(str(src))
    except Exception as e:
        return None, ["EPUB 解析失败：%s" % e]

    img_map = {}
    for item in book.get_items():
        try:
            if item.get_type() != ebooklib.ITEM_IMAGE:
                continue
            name = (item.get_name() or "").lstrip("./")
            data = item.get_content()
            img_map[name] = (data, _img_ext_of(name, "", data))
        except Exception:
            continue

    docs = []
    for entry in (book.spine or []):
        idref = entry[0] if isinstance(entry, (tuple, list)) else entry
        it = book.get_item_with_id(idref)
        if it is not None and it.get_type() == ebooklib.ITEM_DOCUMENT:
            docs.append(it)
    if not docs:
        docs = [i for i in book.get_items() if i.get_type() == ebooklib.ITEM_DOCUMENT]

    junk_lines = junk_chars = 0
    chapters = []
    for it in docs:
        try:
            content = it.get_content()
        except Exception:
            continue
        name = (it.get_name() or "").lstrip("./")
        raw = content.decode("utf-8", "ignore") if isinstance(content, (bytes, bytearray)) else str(content)
        # 书自带的目录页：整页都是链接，旁白会顺着念一长串标题，跳过
        if len(re.findall(r"<a\s[^>]*>", raw, re.I)) >= 8 and len(re.sub(r"<[^>]+>", "", raw)) < 600:
            warns.append("跳过原书目录页 1 个")
            continue
        base = posixpath.dirname(name)

        def lookup(s, _b=base):
            if not s:
                return None
            k = _normalize_img_src(s)
            for cand in (k, k.lstrip("./"),
                         posixpath.normpath(posixpath.join(_b, k)) if _b else k,
                         posixpath.basename(k)):
                cand = (cand or "").lstrip("./")
                if cand in img_map:
                    data, ext = img_map[cand]
                    return ("img", data, ext)
            return None

        title = ""
        m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        if m:
            s = " ".join(re.sub(r"<[^>]+>", "", m.group(1)).split())
            if 2 <= len(s) <= 60:
                title = s
        if not title:
            m = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", raw, re.S | re.I)
            if m:
                s = " ".join(re.sub(r"<[^>]+>", "", m.group(1)).split())
                if 2 <= len(s) <= 60:
                    title = s

        parts = html_fragment_elements(content, lookup)
        els = []
        blank = 0
        for kind, val in parts:
            if kind == "img":
                els.append(("img", val))
                continue
            kept = []
            _src_lines = [" ".join(ln.split()) for ln in str(val).replace("\xa0", " ").split("\n")]
            _nz = [x for x in _src_lines if x]
            for _pos, s in enumerate(_nz):
                edge = (_pos < 2 or _pos >= len(_nz) - 2)
                if epub_junk_line(s, edge=edge):
                    junk_lines += 1
                    junk_chars += len(s)
                    continue
                kept.append(s)
            t = "\n".join(kept).strip()
            if t:
                els.append(("text", t))
        ntext = sum(len(str(v)) for k, v in els if k == "text")
        nimg = sum(1 for k, _ in els if k == "img")
        if ntext < 10 and nimg == 0:
            continue
        chapters.append((title or ("第%d篇" % (len(chapters) + 1)), els))

    if not chapters:
        return None, ["清洗后没有内容"]

    title_all = os.path.splitext(os.path.basename(str(src)))[0]
    bk = _epub.EpubBook()
    bk.set_identifier("moxiang-fix-" + re.sub(r"[^0-9A-Za-z]", "", title_all)[:18]
                      + str(abs(hash(str(src))) % 10 ** 8))
    bk.set_title(title_all)
    bk.set_language("zh-CN")
    css = ('@charset "utf-8";'
           'body{font-family:"PingFang SC","Microsoft YaHei",serif;line-height:1.75;margin:0 5%;}'
           'p{margin:0.5em 0;text-indent:0;}'
           'h1{text-align:center;margin:0.9em 0;font-size:1.35em;}'
           'div.mx-img{text-align:center;margin:1em 0;}'
           'div.mx-img img{max-width:100%;height:auto;}')
    bk.add_item(_epub.EpubItem(uid="style", file_name="style/main.css",
                               media_type="text/css", content=css.encode("utf-8")))

    items = []
    gimg = 0
    for idx, (ct, els) in enumerate(chapters, 1):
        body = ["<h1>%s</h1>" % htmlmod.escape(ct)] if ct else []
        for kind, val in els:
            if kind == "text":
                for para in str(val).split("\n"):
                    s = para.strip()
                    if s:
                        body.append("<p>%s</p>" % htmlmod.escape(s))
                continue
            _key, data, ext = val
            data, ext = apple_safe_image(data, ext)
            ext = "jpg" if ext in ("jpg", "jpeg") else ext
            if ext not in ("png", "jpg", "gif", "svg"):
                ext = "png"
            mime = {"png": "image/png", "jpg": "image/jpeg",
                    "gif": "image/gif", "svg": "image/svg+xml"}[ext]
            gimg += 1
            fn = "images/fig%04d.%s" % (gimg, ext)
            bk.add_item(_epub.EpubItem(uid="img%d" % gimg, file_name=fn,
                                       media_type=mime, content=data))
            body.append('<div class="mx-img"><img src="%s" alt="插图%d"/></div>' % (fn, gimg))
        c = _epub.EpubHtml(title=ct or ("第%d篇" % idx),
                           file_name="chap%04d.xhtml" % idx, lang="zh-CN")
        c.content = ('<?xml version="1.0" encoding="utf-8"?>\n'
                     '<html xmlns="http://www.w3.org/1999/xhtml" '
                     'xmlns:epub="http://www.idpf.org/2007/ops"><head>'
                     "<link rel='stylesheet' href='style/main.css'/></head><body>"
                     + "".join(body) + "</body></html>")
        bk.add_item(c)
        items.append(c)

    bk.toc = tuple(items)
    bk.add_item(_epub.EpubNcx())
    bk.add_item(_epub.EpubNav())
    bk.spine = ["nav"] + items
    try:
        _epub.write_epub(str(out), bk)
    except Exception as e:
        return None, ["写出 EPUB 失败：%s" % e]
    warns.append("已清洗 EPUB：去掉页脚/刊头套话 %d 行 %d 字，按 %d 篇重排，图片 %d 张"
                 % (junk_lines, junk_chars, len(chapters), gimg))
    return str(out), warns


# progress / deep_stop 由 convert() 每次调用时注入：深度校对（神经模型逐窗
# 复核）是很长的附加阶段，必须把「第几窗」回报给界面并响应停止，否则打开
# 该选项后网页进度会一直停着不动、也不出下载链接。GUI 未注入时为 None。
TEXT_FIX = {"lex": True, "deep": False, "trad": True,
            "progress": None, "deep_stop": None}


def text_fix_elements(elements, force_trad=False):
    """成书前的文字校对：形近字纠错（词库+上下文），可选神经模型。

    只做「同长度字符替换」，不增删一个字、不改句法，所以不会改变原文说法；
    lex 默认开（4 本干净书实测 0 处误改），deep 默认关（慢，只在老旧模糊
    扫描件上由用户主动开启）。
    force_trad：整本已判定为繁体书的分页/流式场景强制回转（见
    moxiang_lexicon.restore_traditional），默认 False 仍按样本自动判定。
    """
    idx = [i for i, (k, _v) in enumerate(elements) if k in ("text", "p")]
    if not idx:
        return elements, 0
    try:
        import moxiang_lexicon as LX
    except Exception:
        return elements, 0

    sep = "\x00"
    blob = sep.join(str(elements[i][1]) for i in idx)
    total = 0
    try:
        if TEXT_FIX.get("lex", True):
            blob, total, _ = LX.context_repair(blob)
        # 繁体书：把 OCR 误认成简体的字回转成繁体；简体书零改动。
        if TEXT_FIX.get("trad", True):
            blob, ntrad, _is_trad = LX.restore_traditional(
                blob, force=bool(force_trad))
            total += ntrad
        if TEXT_FIX.get("deep"):
            try:
                import moxiang_csc
                if moxiang_csc.available():
                    blob2, n2, _ = moxiang_csc.correct(
                        blob, use_dml=TEXT_FIX.get("gpu", False),
                        progress=TEXT_FIX.get("progress"),
                        should_stop=TEXT_FIX.get("deep_stop"))
                    if n2:
                        blob, total = blob2, total + n2
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:5893")
    except Exception:
        return elements, 0

    parts = blob.split(sep)
    if len(parts) != len(idx):
        return elements, 0
    for i, p in zip(idx, parts):
        elements[i] = (elements[i][0], p)
    return elements, total


_TEXT_FIX_CACHE = OrderedDict()
_TEXT_FIX_CACHE_MAX = 3


def fix_text_block(text, force_trad=False):
    """对一段最终正文应用与 EPUB 同一套成书校对（形近字纠错 + 繁体回转）。

    早先只有 write_epub_elements 调用 text_fix_elements，扫描书输出 TXT /
    PDF 图文重排 / Word 模板时正文仍是 OCR 原样的简繁混杂；统一走这里后
    各文字格式的正文一致（规则幂等，EPUB 路径重复调用不会二次改动）。
    force_trad=True 用于整本已判定繁体书后的分页处理（阅读器边识别边读），
    短页不再单独做比例判定；简体书不传 True。
    返回 (新文本, 改动字数)。

    性能：同一份 OCR 结果连续导出 TXT/EPUB/Word/PDF 等多种格式时，成书校对
    只算一次；缓存连「改动字数」一起保存，提示里的修正字数不会少报。深度
    神经校对（带进度/停止回调）不缓存，短文本不值得缓存。
    """
    text = str(text or "")
    cfg = (bool(TEXT_FIX.get("lex", True)), bool(TEXT_FIX.get("trad", True)),
           bool(TEXT_FIX.get("deep")), bool(TEXT_FIX.get("gpu", False)),
           bool(force_trad))
    cacheable = (not cfg[2]) and len(text) >= 20000
    key = (text, cfg)
    if cacheable:
        hit = _TEXT_FIX_CACHE.get(key)
        if hit is not None:
            _TEXT_FIX_CACHE.move_to_end(key)
            return hit
    els, n = text_fix_elements([("text", text)], force_trad=force_trad)
    out = els[0][1]
    if cacheable:
        _TEXT_FIX_CACHE[key] = (out, n)
        while len(_TEXT_FIX_CACHE) > _TEXT_FIX_CACHE_MAX:
            _TEXT_FIX_CACHE.popitem(last=False)
    return out, n


def _epub_heading_ok(txt):
    """3.6.31：EPUB 正文里的 h 必须是像标题的短句，正文碎片一律降级成段。

    3.6.24 只查句末标点/图注/超长，拦不住「网（简称希望网校）便应运而生了，
    从而使希」「在有的系统中可能出现因为PCI设备的冲突引起」这类不带句末
    标点的 OCR 正文碎片。实测《电脑爱好者2000年全》被写成 4801 条 <h2>，
    读屏按 H 键跳标题、标题列表全被正文淹没。改用与版面重建共用的
    title_like_text（唯一一份形态判据），宁可少一个标题也不让正文进导航。
    """
    try:
        import moxiang_layout_pro as _LAY
        return _LAY.title_like_text(txt)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:_epub_heading_ok")
        return False


def _epub_strict_heading(txt):
    """密度闸严格模式下仍然可信的标题：硬章节标题、编号小标题。"""
    s = str(txt or "").strip()
    if _is_strong_chapter_line(s):
        return True
    return bool(re.match(r"^[（(]?[0-9零〇一二三四五六七八九十百]{1,3}\s*[、.．)）]", s))


def _epub_heading_budget(elements):
    """标题密度闸：正常书不干预，假标题泛滥时启用严格模式并限量。

    h 占文本元素比例 <= 10% 属正常（每页一两个文章标题）；实测乱标记
    的书高达 47%。返回 (strict, 上限)。上限按文本量给，避免整本书一条
    标题都不剩，也避免前几章把配额吃光。
    """
    texts = sum(1 for k, _ in elements if k in ("text", "p", "h"))
    heads = sum(1 for k, _ in elements if k == "h")
    if not texts or heads / float(texts) <= 0.10:
        return False, 0
    return True, max(1, texts // 10)


def _epub_heading_context_ok(elements, i):
    """上下文闸：夹在没说完的正文之间的 h 是被 OCR 切断的一行正文。"""
    prev = nxt = None
    for j in range(i - 1, -1, -1):
        if elements[j][0] in ("text", "p", "h"):
            prev = str(elements[j][1]).strip()
            break
    for j in range(i + 1, len(elements)):
        if elements[j][0] in ("text", "p", "h"):
            nxt = str(elements[j][1]).strip()
            break
    if prev and prev[-1] not in _SENT_END:
        return False
    if nxt and (nxt[0] in "，。、；：！？…”』」》" or
                (nxt[0].isascii() and nxt[0].islower())):
        return False
    return True


def write_epub_elements(elements, images, out_path, title="转换结果", cover=None):
    """生成带"原位置插图"的 EPUB，兼容苹果图书（EPUB 3.3）。

    elements: [("text", 文本), ("img", (key, bytes, ext)), ...] —— 按阅读顺序
    images:   {key: png_bytes} —— 图片资源（旧式调用）
    cover:    (bytes, ext) 或 None —— 封面图，写入 properties="cover-image"
    """
    try:
        from ebooklib import epub
    except ImportError:
        return None, "缺少 ebooklib"
    import html as htmlmod

    elements = merge_cut_segments(list(elements))
    elements, _nfix = text_fix_elements(elements)
    book = epub.EpubBook()
    book.set_identifier("moxiang-" + str(int(time.time() * 1000)))
    book.set_title(title)
    book.set_language("zh-CN")

    css = """@charset "utf-8";
body { font-family: "PingFang SC", "Microsoft YaHei", "SimSun", serif;
       font-size: 1em; line-height: 1.75; margin: 0 5%; }
p { text-indent: 2em; margin: 0.4em 0; }
h1 { text-align: center; font-size: 1.35em; margin: 1.4em 0 1em; text-indent: 0;
     page-break-before: always; }
h1.first { page-break-before: avoid; }
h2 { font-size: 1.06em; font-weight: bold; text-align: center; text-indent: 0;
     margin: 1.1em 0 0.6em; page-break-after: avoid; }
div.mx-img { text-align: center; margin: 0.9em 0; text-indent: 0; }
div.mx-img img { max-width: 100%; height: auto; }
table.mx-tbl { width: 100%; border-collapse: collapse; font-size: 0.86em;
               margin: 0.9em 0; text-indent: 0; }
table.mx-tbl td { border: 1px solid #bbb; padding: 0.28em 0.42em; }
p.mx-page { text-align: center; font-size: 0.8em; color: #999; text-indent: 0;
            margin: 1.4em 0 0.2em; }
"""
    style = epub.EpubItem(uid="style", file_name="style/main.css",
                          media_type="text/css", content=css.encode("utf-8"))
    book.add_item(style)

    # 封面：Apple Books 书架用它显示书影
    if cover and isinstance(cover, tuple) and isinstance(cover[0], (bytes, bytearray)):
        cdata, cext = apple_safe_image(cover[0], cover[1] if len(cover) > 1 else "png")
        cmime = "image/jpeg" if cext in ("jpg", "jpeg") else (
            "image/gif" if cext == "gif" else "image/png")
        cname = "images/cover." + cext
        book.set_cover(cname, cdata, create_page=False)

    img_no = 0
    strict_heads, head_budget = _epub_heading_budget(elements)
    allowed_heads = None
    if strict_heads:
        # 先挑出可信标题，再按预算等间隔取样：配额不能被前几章吃光，
        # 否则书的后半段一条标题都没有，读屏标题导航反而更没法用。
        cand = [i for i, (k, v) in enumerate(elements)
                if k == "h" and _epub_heading_ok(v)
                and (_epub_strict_heading(v)
                     or _epub_heading_context_ok(elements, i))]
        if len(cand) > head_budget:
            step = len(cand) / float(head_budget)
            cand = [cand[int(j * step)] for j in range(head_budget)]
        allowed_heads = set(cand)
    spans, page_mode = _epub_chapter_spans(elements)
    chapters = []       # [(标题, html 片段列表)]
    heads = []          # page_mode 时每页首行的章标题（没有则 None）
    for start, end, ctitle in spans:
        parts = []
        first = True
        head = None
        for idx, (kind, val) in enumerate(elements[start:end], start):
            if kind in ("text", "p", "h"):
                txt = str(val)
                is_chapter = (first and kind == "text"
                              and _is_strong_chapter_line(txt))
                hd_ok = False
                if kind == "h" and _epub_heading_ok(txt):
                    hd_ok = (idx in allowed_heads) if strict_heads else True
                if hd_ok or is_chapter:
                    esc = htmlmod.escape(txt)
                    if is_chapter and first and page_mode and head is None:
                        head = _page_head_title(elements, start, end, txt)
                    # 只有硬章节标题才升 h1；普通 h 一律 h2，避免每章首行
                    # 恰好是误判的正文碎片时被顶成一级标题污染导航。
                    if first and (is_chapter or _epub_strict_heading(txt)):
                        parts.append(f'<h1 class="first">{esc}</h1>')
                    else:
                        parts.append(f"<h2>{esc}</h2>")
                else:
                    esc = htmlmod.escape(txt).replace("\n", "<br/>")
                    parts.append(f"<p>{esc}</p>")
                first = False
            elif kind == "table":
                rows = []
                for line in (val or []):
                    cells = [c.strip() for c in str(line).split("，") if c.strip()]
                    if not cells:
                        continue
                    rows.append("<tr>" + "".join(
                        f"<td>{htmlmod.escape(c)}</td>" for c in cells) + "</tr>")
                if rows:
                    parts.append('<table class="mx-tbl">' + "".join(rows) + "</table>")
                    first = False
            elif kind == "page":
                # 一页一章的分章标记：章内不再重复页码，章标题已标明原刊页
                continue
            elif kind == "img":
                ext = "png"
                if isinstance(val, tuple) and len(val) >= 2 and isinstance(val[1], (bytes, bytearray)):
                    raw = val[1]
                    if len(val) > 2 and val[2]:
                        ext = str(val[2]).lower().lstrip(".")
                else:
                    raw = images.get(val)
                if not raw:
                    continue
                data, ext = apple_safe_image(raw, ext)
                img_no += 1
                mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                        "gif": "image/gif", "svg": "image/svg+xml"}.get(ext, "image/png")
                fname = f"images/fig{img_no:03d}.{ext}"
                book.add_item(epub.EpubItem(uid=f"img{img_no}", file_name=fname,
                                            media_type=mime, content=data))
                parts.append(
                    f'<div class="mx-img"><img src="{fname}" alt="插图{img_no}"/></div>')
        if parts:
            chapters.append((ctitle, parts))
            heads.append(head)

    if not chapters:
        chapters = [("正文", ["<p></p>"])]
        heads = [None]

    items = []
    for n, (ctitle, parts) in enumerate(chapters, 1):
        # 一页一章时不要把「原刊第 N 页」写进 XHTML 的标题：目录已聚合成章节名，
        # 但部分阅读器与再转换工具（Calibre 转 MOBI/AZW3）会拿文件标题当章节名，
        # 页码就又冒出来了。正文一个字不动，只把标题换成中性名。
        shown = str(ctitle or "正文")
        if page_mode and shown.startswith("原刊第"):
            shown = "正文"
        c = epub.EpubHtml(title=shown or ("第 %d 节" % n),
                          file_name="chap%04d.xhtml" % n, lang="zh-CN")
        c.content = ("<html><head><title>%s</title>"
                     "<link rel='stylesheet' href='style/main.css'/></head>"
                     "<body>%s</body></html>" % (htmlmod.escape(shown or "正文"), "".join(parts)))
        book.add_item(c)
        items.append(c)

    book.toc = tuple(_page_mode_toc(chapters, items, heads) if page_mode else items)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + items
    epub.write_epub(str(out_path), book)
    return out_path, None


def _pdf_outline(c, title, seq):
    """给 PDF 加一条一级目录书签：Apple Books / 预览 / Adobe 都能按章跳转。

    PDF 没有 outline 时，iPhone 的图书只给页码缩略图，长书基本没法翻章。
    """
    try:
        key = "mxch%04d" % seq
        c.bookmarkPage(key)
        c.addOutlineEntry(str(title).strip()[:80], key, 0, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_core.py:6090")


def write_pdf(text, out_path):
    """生成带嵌入中文字体的 PDF（使用系统中文字体，避免缺字）"""
    # 不间断空格 U+00A0 在多数中文字体中没有字形，会渲染成豆腐块 □，
    # 统一替换为普通空格，避免视觉缺字（字数不变）。
    text = text.replace("\xa0", " ")
    try:
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:
        return None, "缺少 reportlab"
    font = "Helvetica"
    for fp in [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc",
               r"C:\Windows\Fonts\msyhbd.ttc"]:
        if os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont("CN", fp))
                font = "CN"
                break
            except Exception:
                continue
    c = canvas.Canvas(str(out_path), pagesize=(595, 842))
    c.setFont(font, 11)
    width, height, y = 595, 842, 800
    outline_no = 0
    _heads = [p.strip().split("\n")[0] for p in text.split("\n\n") if p.strip()]
    _marks, _strict = pick_chapter_marks(_heads)
    _is_ch = (_is_strong_chapter_line if _strict else _is_chapter_line) if _marks else (lambda _s: False)
    for para in text.split("\n\n"):
        if not para.strip():
            continue
        head = para.strip().split("\n")[0]
        if head and _is_ch(head):
            outline_no += 1
            _pdf_outline(c, head, outline_no)
        # 简单折行：按可见宽度切分
        line = ""
        for ch in para:
            test = line + ch
            if pdfmetrics.stringWidth(test, font, 11) > width - 80:
                if line:
                    if y < 60:
                        c.showPage(); c.setFont(font, 11); y = 800
                    c.drawString(40, y, line)
                    y -= 18
                line = ch
            else:
                line = test
        if line:
            if y < 60:
                c.showPage(); c.setFont(font, 11); y = 800
            c.drawString(40, y, line)
            y -= 18
        y -= 6
    c.save()
    return out_path, None


def _register_cn_font():
    """注册系统中文字体供 PDF 使用，返回字体名（失败退回 Helvetica）。"""
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:
        return "Helvetica"
    for fp in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc",
               r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(fp):
            try:
                if "MXCN" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("MXCN", fp))
                return "MXCN"
            except Exception:
                continue
    return "Helvetica"


def write_pdf_elements(elements, images, out_path, title=None, progress=None):
    """PDF 图文重排：文字按阅读顺序重新排版，图片插在原文出现的位置。

    elements: [("text", 文本), ("img", (key, png_bytes)), ...]
    与 write_pdf 的区别只在于保留图片，读屏顺序与纯文本完全一致。
    """
    try:
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.lib.utils import ImageReader
    except ImportError:
        return None, "缺少 reportlab"
    import io

    elements = merge_cut_segments(list(elements))
    font = _register_cn_font()
    fs, leading = 11, 18
    pw, ph, margin = 595, 842, 40
    usable = pw - margin * 2
    c = canvas.Canvas(str(out_path), pagesize=(pw, ph))
    c.setTitle(title or Path(out_path).stem)
    y = ph - margin

    def new_page():
        c.showPage()
        c.setFont(font, fs)
        return ph - margin

    c.setFont(font, fs)
    outline_no = 0
    # 目录口径与 EPUB 一致：有「第X章」级标题就用严格档，否则退到数字/中文序号
    _lines = [ln.strip() for k, v in elements
              if k in ("text", "p", "h") for ln in str(v).split("\n")]
    _marks, _strict = pick_chapter_marks(_lines)
    _is_ch = (_is_strong_chapter_line if _strict else _is_chapter_line) if _marks else (lambda _s: False)
    for kind, val in elements:
        if kind == "h":
            # 章节标题：单独一行、加粗偏大，并写进 PDF 书签（iPhone 图书、
            # 桌面阅读器的目录都读 outline）。原书的 <h1>/<h2> 是现成的层级，
            # 比用正则猜章节可靠得多——猜不中就是一本没有目录的 PDF。
            head = str(val).strip()
            if not head:
                continue
            outline_no += 1
            if y < margin + leading * 2:
                y = new_page()
            _pdf_outline(c, head, outline_no)
            hfs = fs + 3
            c.setFont(font, hfs)
            line = ""
            y -= leading * 0.4
            for ch in head:
                test = line + ch
                if pdfmetrics.stringWidth(test, font, hfs) > usable:
                    if y < margin + leading:
                        y = new_page()
                        c.setFont(font, hfs)
                    c.drawString(margin, y, line)
                    y -= leading
                    line = ch
                else:
                    line = test
            if line:
                if y < margin + leading:
                    y = new_page()
                    c.setFont(font, hfs)
                c.drawString(margin, y, line)
                y -= leading
            c.setFont(font, fs)
            y -= 4
            continue
        if kind in ("text", "p"):
            for para in str(val).split("\n"):
                para = para.replace("\xa0", " ")
                if not para.strip():
                    y -= fs * 0.6
                    continue
                if kind == "text" and _is_ch(para):
                    outline_no += 1
                    if y < margin + leading:
                        y = new_page()
                    _pdf_outline(c, para, outline_no)
                line = ""
                for ch in para:
                    test = line + ch
                    if pdfmetrics.stringWidth(test, font, fs) > usable:
                        if y < margin + leading:
                            y = new_page()
                        c.drawString(margin, y, line)
                        y -= leading
                        line = ch
                    else:
                        line = test
                if line:
                    if y < margin + leading:
                        y = new_page()
                    c.drawString(margin, y, line)
                    y -= leading
                y -= 2
        elif kind == "img":
            png = None
            iext = "png"
            if isinstance(val, tuple) and len(val) >= 2 and isinstance(val[1], (bytes, bytearray)):
                png = val[1]
                if len(val) > 2 and val[2]:
                    iext = str(val[2])
            elif isinstance(val, str):
                png = (images or {}).get(val)
            if not png:
                continue
            # reportlab 只认 PNG / JPEG；PDF 内嵌的 JPEG2000、TIFF 等先转 PNG
            if iext.lower().lstrip(".") not in ("png", "jpg", "jpeg"):
                png, iext = apple_safe_image(png, iext)
            try:
                img = ImageReader(io.BytesIO(png))
                iw, ih = img.getSize()
            except Exception:
                continue
            dw = min(usable, float(iw))
            dh = dw * float(ih) / max(1.0, float(iw))
            if dh > ph - margin * 2:
                dh = ph - margin * 2
                dw = dh * float(iw) / max(1.0, float(ih))
            if y - dh < margin:
                y = new_page()
            try:
                c.drawImage(img, margin + (usable - dw) / 2.0, y - dh,
                            width=dw, height=dh)
            except Exception:
                continue
            y -= dh + 6
    c.save()
    return str(out_path), None


def _norm_ws(s):
    """去掉全部空白，用于把阅读顺序文本与 OCR 原始行对齐。"""
    return re.sub(r"\s+", "", str(s or ""))


def _text_layer_items(lines, ordered):
    """把阅读顺序文本与原始行 bbox 对齐。

    返回 [(text, x0, y0, x1, y1)]；对不上的（多行拼接、表格伪行）bbox 为 None，
    写入时按页面内的流水位置摆放 —— 不可见，只为让读屏按顺序读到。
    """
    buckets = {}
    for ln in lines or []:
        try:
            buckets.setdefault(_norm_ws(ln[4]), []).append(ln)
        except Exception:
            continue
    items = []
    for t in ordered or []:
        key = _norm_ws(t)
        cand = buckets.get(key) if key else None
        if cand:
            ln = cand.pop(0)
            items.append((t, float(ln[0]), float(ln[1]), float(ln[2]), float(ln[3])))
        else:
            items.append((t, None, None, None, None))
    return items


def write_pdf_layout(src_pdf, out_path, page_items, dpi=200, progress=None,
                     vertical_pages=None):
    """原版式 PDF：在原 PDF 页上补写「不可见但可选中、可朗读」的文字层。

    页面画面原封不动（矢量文字、分栏、表格线、插图、广告、页码全部留在原位），
    只对无文字层的页写 render mode 3 的隐藏文字。隐藏文字一律忽略传入的 bbox，
    按阅读顺序铺成单列线性流：y 严格递增、绝不回绕，夹在断句中间的栏间短标题
    归到页尾。这样无论读屏按内容流朗读，还是按坐标取字（复制文本 / Acrobat
    朗读），得到的都是同一个阅读顺序，不会左右栏交替、不会把后半页念到前面。

    转换工坊「PDF 原版式·可朗读」、阅读器「导出为 → PDF 原版式·可朗读」、
    「保留原排版」保真副本三条入口共用本函数，效果完全一致。
    page_items: {页码: [(text, ...), ...]} —— 元素顺序即阅读顺序；bbox 可带可不带，
    一律忽略（隐藏文字不可见，落点不影响画面）。不重新渲染页面，体积几乎不增加。
    vertical_pages: 竖排页页码集合。这些页**不做**「栏间短标题归页尾」重排——
    竖排每段本来就短，挪动会把整段甩到页尾、顺序全乱。横排页照旧。
    """
    try:
        import fitz
    except ImportError:
        return None, "缺少 PyMuPDF"
    src = str(src_pdf)
    try:
        doc = fitz.open(src)
    except Exception as e:
        return None, "无法打开源 PDF：%s" % e
    total = len(doc)
    written = 0
    try:
        for i in range(total):
            items = page_items.get(i) or []
            if not items:
                continue          # 已有文字层的页原样保留，无需补写
            page = doc[i]
            ph = page.rect.height
            if ph <= 1:
                ph = 842
            # 收集该页全部文字行（元素顺序即阅读顺序）；bbox 一律忽略——
            # 隐藏文字本来不可见，按原坐标铺在双栏位置反而会让按坐标取字
            # 左右栏交替串栏。统一铺成单列，画面仍是原版面，朗读顺序却固定。
            lines = []
            for item in items:
                for seg in str(item[0] or "").split("\n"):
                    if seg.strip():
                        lines.append(seg.strip())
            if not lines:
                continue
            # 栏间短标题／广告短句归页尾，读屏念到的是连贯句子。
            # 竖排页跳过：竖排每段都短，挪动会把整段甩到页尾、顺序全乱。
            if not (vertical_pages and i in vertical_pages):
                lines = _reading_order_for_speech(lines)
            top = 16.0
            bottom = max(top + 1.0, ph - 16.0)
            step = (bottom - top) / float(len(lines))
            fs = min(3.0, max(0.4, step * 0.8))
            try:
                for k, seg in enumerate(lines):
                    y = top + k * step
                    try:
                        page.insert_text(fitz.Point(24.0, y), seg, fontsize=fs,
                                         fontname="china-s", render_mode=3,
                                         color=(0, 0, 0))
                        written += 1
                    except Exception:
                        continue
            except Exception:
                continue
            if progress and (i % 10 == 0 or i == total - 1):
                progress("写入原版式文字层 第 %d/%d 页" % (i + 1, total),
                         min(0.99, (i + 1) / float(total)))
        doc.save(str(out_path), garbage=3, deflate=True)
    except Exception as e:
        return None, "写出原版式 PDF 失败：%s" % e
    finally:
        try:
            doc.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:6411")
    if not written:
        # 一页都没写进文字层（例如全部页都已有文字层）时，退回原件交付
        import shutil
        try:
            shutil.copyfile(src, str(out_path))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:6418")
    return str(out_path), None


def pdf_scanned_pages(src_pdf, min_chars=8):
    """返回源 PDF 中「没有文字层」的页号列表（扫描页）。

    一页取不到文字（或只有零星几个字符）就按扫描页处理——这类页复制原件
    虽然版式原样，但读屏一个字也读不到，必须在导出时补隐藏文字层。
    """
    try:
        import fitz
    except ImportError:
        return []
    try:
        doc = fitz.open(str(src_pdf))
    except Exception:
        return []
    out = []
    try:
        for i in range(len(doc)):
            try:
                if len(doc[i].get_text().strip()) < int(min_chars):
                    out.append(i)
            except Exception:
                out.append(i)
    finally:
        try:
            doc.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:6448")
    return out


def ensure_pdf_text_layer(src_pdf, out_path, dpi=200, progress=None):
    """把源 PDF 变成「版式原样 + 可朗读」的 PDF。

    有文字层的页一页不动（矢量文字、分栏、表格、插图都留在原位）；
    扫描页现场识别，按阅读顺序写 render mode 3 的隐藏文字。整本都有
    文字层时直接复制原件，体积与字节完全不变。
    返回 (输出路径, 错误信息, 补写页数)。
    """
    src = str(src_pdf)
    if not src.lower().endswith(".pdf") or not os.path.exists(src):
        return None, "源文件不是 PDF", 0
    need = pdf_scanned_pages(src)
    if not need:
        import shutil
        try:
            shutil.copyfile(src, str(out_path))
            return str(out_path), None, 0
        except Exception as e:
            return None, "复制原 PDF 失败：%s" % e, 0
    loaded = load_ocr_engine(_OCR_WORKER_CFG.get("threads"),
                             _OCR_WORKER_CFG.get("use_dml", False))
    engine = loaded[0] if isinstance(loaded, tuple) else loaded
    if engine is None:
        return None, "本书含 %d 个扫描页，但本地 OCR 引擎不可用" % len(need), 0
    import numpy as np
    import fitz
    page_items = {}
    vpages = set()
    try:
        doc = fitz.open(src)
    except Exception as e:
        return None, "无法打开源 PDF：%s" % e
    try:
        for n, i in enumerate(need):
            try:
                pix = doc[i].get_pixmap(dpi=dpi)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                    pix.height, pix.width, pix.n)
                if pix.n == 4:
                    img = img[:, :, :3]
                lines = _ocr_result_to_lines(run_ocr_enhanced(engine, img))
                if not lines:
                    continue
                if _is_vertical_layout(lines):
                    vpages.add(i)
                scale = pix.width / float(doc[i].rect.width or 1)
                tables = detect_page_tables(doc[i], scale=scale, img=img)
                boxes = detect_image_regions(img)
                deco = [b + ("p%d_%d" % (i, j),) for j, b in enumerate(boxes)]
                els = layout_order_lines(lines, width=pix.width, images=deco,
                                         tables=tables, return_elements=True)
                ordered = [e[1] for e in els if e[0] == "text"]
                page_items[i] = _text_layer_items(lines, ordered)
            except Exception:
                continue
            if progress:
                progress("补写文字层 第 %d/%d 页" % (n + 1, len(need)),
                         min(0.95, (n + 1) / float(len(need))))
    finally:
        try:
            doc.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:6514")
    if not page_items:
        import shutil
        try:
            shutil.copyfile(src, str(out_path))
            return str(out_path), None, 0
        except Exception as e:
            return None, "复制原 PDF 失败：%s" % e, 0
    # 与成书正文同一套校对：隐藏文字层也做形近字纠错 + 繁体回转，
    # 保证阅读器「导出为 PDF 原版式」复制/搜索/朗读的字与 EPUB 一致。
    for _pi in list(page_items):
        _fixed = []
        for _it in page_items[_pi]:
            _t1, _n = fix_text_block(str(_it[0] or ""))
            _fixed.append((_t1,) + tuple(_it[1:]))
        page_items[_pi] = _fixed
    ret, err = write_pdf_layout(src, out_path, page_items, dpi=dpi,
                                progress=progress, vertical_pages=vpages)
    return ret, err, len(page_items)


def _reading_order_for_speech(lines):
    """把夹在断句中间的栏间短标题/广告行归到页尾，让读屏念到连贯句子。

    只调整朗读顺序，不删字、不改字，画面与文字内容完全不变。仅当「短行」
    （<=12 字、无句末标点）夹在两句较长的正文行之间、且前一行不是句末、
    后一行不是句首标点时才移动；连排的栏目标题不会被误伤。这样双栏版面
    里被版面分析误插进句子中间的短标题不会把一句话念成两截。

    竖排页不调用本函数（由 write_pdf_layout 的 vertical_pages 排除）：
    竖排每段本来就短，短行是正文而不是栏间标题，挪动会把整段甩到页尾。
    """
    END = "。！？；：…．!?;:」』》）】\"'\u201d\u2019"
    LEAD_BAN = "，。！？；：、…）」』】>》\"'\u201c\u2018"
    tail, out = [], []
    n = len(lines)
    for idx, s in enumerate(lines):
        short = len(s) <= 12 and not any(c in s for c in END)
        prev = out[-1] if out else ""
        nxt = lines[idx + 1] if idx + 1 < n else ""
        broken = (0 < idx < n - 1 and len(prev) >= 12 and len(nxt) >= 12
                  and prev[-1] not in END and prev[-1] not in "，、；："
                  and nxt[0] not in LEAD_BAN)
        if short and broken:
            tail.append(s)
        else:
            out.append(s)
    return out + tail


def write_keep_layout_copy(src, out_dir, safe, orig_ext, dpi=200, progress=None,
                           scanned_pages=None, page_texts=None,
                           main_output=None, main_fmt=None, vertical_pages=None):
    """「保留原排版」：另存一份原页画面原封不动的保真副本。

    与主转换流程完全隔离——不重排、不过滤广告、不合并段落、不重建目录、
    不跑词库/语义/神经纠错。PDF 源的每页画面（矢量文字、分栏、表格线、
    插图、广告、页码）保持原样；扫描页仅补一层 render mode 3 的不可见文字，
    让读屏能按阅读顺序朗读：文字按版面阅读顺序排成单列线性流（左栏念完再
    念右栏，不左右交替），夹在断句中间的栏间短标题归到页尾、不打断句子，
    坐标严格递增不回绕。文字直接复用本次已识别的结果，不二次 OCR。
    原件自带可读文字层的页一个字不改、字节级保留，朗读顺序由原书决定。
    EPUB / MOBI / TXT 等源直接字节级复制原文件，分章、目录、插图、样式原样。

    返回 (副本路径或空串, 日志说明)。默认关闭，不影响任何现有指标。
    """
    import shutil
    src = str(src or "")
    out_dir = Path(out_dir)
    ext = str(orig_ext or Path(src).suffix).lower()
    # 主输出本来就是「PDF 原版式·可朗读」时，它本身就是保真副本，不重复生成
    if main_fmt == "pdf_layout" and main_output and os.path.exists(str(main_output)):
        return str(main_output), (
            "保留原排版：主输出已是原版式 PDF，副本即主输出，未重复生成")

    if ext == ".pdf":
        out = out_dir / f"{safe}（原排版保真）.pdf"
        items = {}
        # 只给「原件该页几乎没有文字层」的页补隐藏文字。原件已有可读文字
        # 的页必须原样保留，否则同一句会被读屏念两遍（原有文字 + 补写文字）。
        need = set(pdf_scanned_pages(src))
        for i in (scanned_pages or []):
            if int(i) not in need:
                continue
            t = ""
            if isinstance(page_texts, dict):
                t = page_texts.get(i, "")
            elif page_texts and 0 <= int(i) < len(page_texts):
                t = page_texts[int(i)]
            lines = [s.strip() for s in str(t or "").split("\n") if s.strip()]
            if lines:
                # 只传文字、不带 bbox；铺成单列线性流并把栏间短标题归页尾
                # 的动作统一由 write_pdf_layout 完成，三条原排版入口效果一致。
                items[int(i)] = [(s,) for s in lines]
        if items:
            ret, err = write_pdf_layout(src, out, items, dpi=dpi, progress=progress,
                                        vertical_pages=vertical_pages)
            if ret:
                return str(out), (
                    "保留原排版：已另存 %s（原页画面未改动，%d 个扫描页补可朗读"
                    "隐藏文字层，复用本次识别结果，未二次 OCR）" % (out.name, len(items)))
            return "", "保留原排版副本生成失败：" + (err or "未知原因")
        # 全书都有文字层：原件本身就是「原排版 + 可读文本」，字节级原样交付
        try:
            shutil.copyfile(src, str(out))
            return str(out), (
                "保留原排版：已字节级原样交付 %s（原 PDF 自带可读文字层，"
                "画面与文字层均未改动）" % out.name)
        except Exception as e:
            return "", "保留原排版副本生成失败：%s" % e

    out = out_dir / f"{safe}（原排版保真）{ext or '.bin'}"
    try:
        shutil.copyfile(src, str(out))
        return str(out), ("保留原排版：已字节级复制原文件为 %s，分章、目录、"
                          "插图与样式原样保留" % out.name)
    except Exception as e:
        return "", "保留原排版副本生成失败：%s" % e


def export_pdf_layout(text, src_path, out_path, progress=None):
    """阅读器「导出为 → PDF 原版式·可朗读」入口。

    源文件是 PDF 时保留原版式：有文字层的页原样，扫描页补隐藏文字层
    （否则读屏读不到字）；其余格式没有原版式可保，退回与纯文本顺序一致
    的图文重排 PDF。
    """
    src_path = str(src_path or "")
    if src_path.lower().endswith(".pdf") and os.path.exists(src_path):
        ret, err, _n = ensure_pdf_text_layer(src_path, out_path, progress=progress)
        return ret, err
    elements = [("text", t) for t in str(text or "").split("\n\n") if t.strip()]
    elements, _n = text_fix_elements(elements)
    return write_pdf_elements(elements, {}, out_path, Path(out_path).stem, progress)


def export_text_to(text, out_path, fmt=None, title=None, progress=None,
                   elements=None, image_stems=None):
    """把纯文本导出为任一受支持格式，供墨香电子书「导出为」复用。

    TXT/EPUB/PDF 由本程序直接写出；其余格式先写临时 EPUB，再用内置
    Calibre 转换，临时文件在返回前删除。返回 (输出路径, 错误信息)。
    elements: 可选 [("text", 文本), ("img", (key, png_bytes)), ...]，给出时
    按原阅读位置插入插图（阅读器从 RTF 里还原），否则只用 text。
    image_stems: 图片来源的输入图片 stem 列表；给出时清掉文稿里孤立成行的
    原文件名标记（001 / 001.jpg / 01 001），只影响图片来源导出。
    """
    out_path = Path(out_path)
    if fmt is None:
        fmt = out_path.suffix.lower().lstrip(".")
    fmt = str(fmt).lower().lstrip(".")
    if fmt not in OUTPUT_KEYS:
        return None, "不支持的导出格式：%s" % fmt
    # 图片 / 多图批量来源：源文件名是「001.jpg」这类编号，既不是书名也不是
    # 章名。统一在这里挡成空书名，EPUB 的 dc:title、Word 的封面/目录/页眉
    # 就不会写出原稿里根本不存在的文字。
    src_title = title if title is not None else out_path.stem
    book_title = doc_title(src_title)
    plain = is_filename_title(src_title)
    # 图片名式标题本身就说明这是图片来源：自动把这个编号也纳入清洗范围，
    # 免得某条调用链忘了传 image_stems 又漏出 001 这类标记。
    stems = list(image_stems or [])
    if plain:
        stems.append(src_title)
    if stems:
        text = strip_image_name_markers(text, stems)
        if elements:
            elements = [(k, strip_image_name_markers(v, stems) if k == "text" else v)
                        for k, v in elements]
            elements = [(k, v) for k, v in elements if k != "text" or str(v).strip()]
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return None, "无法创建导出目录：%s" % e
    # 阅读器「导出为」所有格式统一走成书校对（形近字纠错 + 繁体回转）：
    # 正文与图文元素分别过一遍，保证与转换工坊输出同一套文字口径。
    text, _nfix = fix_text_block(text)
    if elements:
        elements, _n2 = text_fix_elements(list(elements))
        _nfix += _n2
    has_img = bool(elements) and any(k == "img" for k, _ in elements)

    def _via_calibre(builder):
        tmp = out_path.with_name("." + out_path.stem + ".moxiang_tmp.epub")
        ret, err = builder(tmp)
        if err:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:6704")
            return None, err
        try:
            return calibre_convert(str(tmp), str(out_path), progress)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:6713")

    def _plain_epub(p):
        """无插图来源的中间/最终 EPUB：与「导出为 EPUB」同一套章节规则。

        以前导出 MOBI/AZW3/DOCX 等格式走的是 write_epub（整本塞一页、
        book.toc 为空），章节规则只作用在导出 EPUB 上，转出去的书没有
        章节目录。现在统一按公共分章规则切章、写带 NCX 目录的多文件
        EPUB，Calibre 再转任意输出格式时目录都能一并带过去。
        """
        chapters = split_chapters(text)
        if len(chapters) <= 1 and len(text) > 24000:
            chapters = chunk_chapters(text)
        if len(chapters) > 1:
            return write_epub_chapters(chapters, p, book_title)
        return write_epub(text, p, book_title)

    if fmt == "txt":
        # 统一返回 (路径, 错误信息)：write_txt 只回路径，调用方按元组解包会崩。
        try:
            write_txt(text, out_path)
            return str(out_path), ""
        except Exception as e:
            return None, str(e)
    if fmt == "pdf":
        if has_img:
            return write_pdf_elements(elements, {}, out_path,
                                      book_title, progress)
        return write_pdf(text, out_path)
    if fmt == "pdf_layout":
        # 无源文件上下文（纯文本导出）：没有原版式可保，输出可朗读的重排 PDF
        if has_img:
            return write_pdf_elements(elements, {}, out_path,
                                      book_title, progress)
        return export_pdf_layout(text, None, out_path, progress)
    if fmt == "epub":
        if has_img:
            return write_epub_elements(elements, {}, out_path,
                                       book_title)
        # 阅读器导出也是给手机图书看的：有章节就拆文件，别整本塞一页
        return _plain_epub(out_path)
    if fmt == "docx_tpl":
        # Word 样式模板：按公开 OOXML 样式机制本地写出，不走 Calibre，
        # 标题套内置 Heading 样式、带 TOC 域与页眉页码，可继续编辑。
        # 缺运行库时不能把英文异常抛给网页/桌面，明确报出环节与问题类别。
        try:
            import moxiang_docx_tpl as dtpl
        except Exception:
            return None, ("Word 样式模板渲染环节缺少文档生成运行库"
                         "（第三方库限制类问题），无法写出可编辑 Word，"
                         "请改用其他格式或稍后重试；电脑上已记录详细信息。")
        try:
            return dtpl.write_docx_template(
                text, out_path, title=book_title, plain_body=plain,
                elements=elements, chapters=split_chapters(text),
                progress=progress)
        except Exception:
            return None, ("Word 样式模板渲染环节失败（模板渲染类问题），"
                         "未能写出可编辑 Word；电脑上已记录详细信息。")
    if has_img:
        return _via_calibre(lambda p: write_epub_elements(
            elements, {}, p, book_title))
    return _via_calibre(_plain_epub)


# ---------------------------------------------------------------------------
# 主转换流程
# ---------------------------------------------------------------------------
def probe_drm_or_corrupt(path):
    """转换前识别「DRM 加密 / 损坏」文件，返回中文人话提示；正常返回 None。

    与阅读器的 probe_format_error 同一套判据（魔数），但这里返回单行提示，
    作为 ConvertResult.warnings 给用户，避免英文异常。
    """
    try:
        ext = os.path.splitext(str(path))[1].lower()
        if ext not in (".pdf", ".epub", ".mobi", ".azw", ".azw3", ".prc"):
            return None
        with open(path, "rb") as f:
            head = f.read(64)
    except Exception:
        return None
    if len(head) < 4:
        return "文件是空的或已损坏，无法转换。"
    if ext == ".pdf":
        ok = head[:4] == b"%PDF"
    elif ext == ".epub":
        ok = head[:2] == b"PK"
    else:
        ok = b"MOBI" in head or b"BOOKMOBI" in head
        if not ok:
            try:
                with open(path, "rb") as f:
                    ok = b"MOBI" in f.read(4096)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:6798")
    if ok:
        return None
    return ("文件可能已损坏或带有 DRM 加密，无法转换。"
            "DRM 加密的电子书（Kindle 商店 AZW3/MOBI、Adobe 加密 EPUB/PDF、"
            "借阅平台加密书）本软件不支持，请提供未加密副本。")



# OCR 主流程辅助：原 convert 内的嵌套函数，闭包依赖改为显式参数（行为不变）。
def _store_ocr_page(i, r, parts, layout_pages, page_elements, vertical_pages, want_layout, want_imgs):
    """统一落库：三种 OCR worker 的返回值分别存入对应结构。

                worker 统一在返回值尾部附带竖排标记（bool）：竖排页单独记账，
                供 PDF 文字层跳过「短标题归页尾」重排；横排页标记为 False，
                走原有逻辑，一行不变。
                """
    vflag = False
    if isinstance(r, tuple):
        if len(r) == 2 and isinstance(r[1], bool):
            r, vflag = r[0], r[1]
        elif len(r) == 3 and isinstance(r[2], bool):
            r, vflag = (r[0], r[1]), r[2]
    if vflag:
        vertical_pages.add(i)
    if want_layout:
        text_i, items = r
        parts[i] = text_i
        layout_pages[i] = items
    elif want_imgs:
        page_elements[i] = r
        txt_parts = []
        for k, v in r:
            if k in ("text", "p", "h"):
                txt_parts.append(str(v))
            elif k == "table":
                txt_parts.extend(str(x) for x in v)
        parts[i] = "\n".join(txt_parts)
    else:
        parts[i] = r

def _report_ocr_progress(done, progress, n, total):
    """OCR 阶段统一上报：进度只增不倒退，并带已完成页数供读屏播报。"""
    if not progress:
        return
    # OCR 阶段占 2%~96%，剩余区间留给后处理；不能从 2% 倒退到 0。
    ratio = 0.02 + 0.94 * (max(0, done) / float(total))
    progress(f"本地识别 第 {done}/{total} 页（{n} 进程）", ratio)

def _abbyy_line_keep(i, ln, wm_norms):
    s = str(ln).strip()
    if s in LAST_ABBYY_PROTECT.get(i, ()):
        return s                      # 目录点线：明确保护
    if s in LAST_ABBYY_DROP.get(i, ()) and not _wm_protected(s):
        return ""                     # 按页精确删除
    return strip_watermark_line(s, wm_norms)

def convert(src, out_dir, fmt="txt", ocr=True, dpi=200, progress=None, title=None,
            keep_images=True, workers=None, threads=None, pause_ctrl=None,
            out_name=None, repair_epub=False, lex_fix=True, deep_fix=False,
            keep_layout=False, ad_filter=False, abbyy=False,
            web_promo_clean=False, use_dml=False, figure_text=False):
    """转换单个文件，返回 ConvertResult。
    threads: 引擎内推理线程数（主要提速手段）；workers: 进程数（仅内存富余时有用）。
    pause_ctrl: PauseController 实例，用于暂停/继续/停止当前转换。
    out_name: 指定输出文件名（不含扩展名）；批量时用于避免同名格式互相覆盖。
    repair_epub: EPUB 转 EPUB 时是否清洗重建（去页脚套话/返回目录死链、按篇重排）。
                 默认 False，保持「原样复制」的旧行为。
    keep_layout: 额外产出一份「保留原排版」保真副本。该副本与全部整改逻辑隔离：
                 不重排、不过滤广告、不合并段落、不重建目录、不做词库/语义纠错，
                 原页画面原封不动（PDF）或原文件字节级复制（EPUB），扫描页只补
                 一层不可见但可朗读的隐藏文字。默认关闭，不增加转换耗时。
    figure_text: 是否把插图/照片上的文字拆进正文（默认 False）。关闭时图内
                 文字只随插图保留在图片里，不单独成段、不误判成标题；有些
                 书的文字就印在插图上时可在转换前勾选打开。只影响 PDF / 图片
                 OCR 通路，文本格式不参与。
    web_promo_clean: 网文推广清理开关（默认 False），仅用于 TXT / EPUB /
                 HTML 等文本通路，清除第三方书源插入的引流文字与网址；
                 不影响 PDF 识别、图片 OCR、转换与导出进度。关闭时输出逐字不变。
    ad_filter: 广告与水印过滤开关。默认 False（关闭时一行不删，原文照留），
               开启后统一执行：跨页重复的引流广告/推广水印/页眉页脚、单页
               引流小字、文字层重复水印行、逐页重复的装饰图。用户担心误删
               正文时可随时关闭，拿回未过滤的原文。规则自带正文白名单
               （长句、完整句、章节标题一律不删）。
    abbyy: ABBYY ADRT 风格文档结构分析开关，独立、默认 False。开启后按
           ABBYY 公开文档描述的「整本文档级」判定思想补滤：随页递增的
           页码（Page 1/Page 2…）、位置带内跨页重复的页眉页脚、首末页
           例外、目录点线保护、纯符号装饰分隔线。与 ad_filter 互不依赖、
           可叠加；关闭时完全不参与。删除一律按页精确执行，且经正文
           白名单复核。注：ABBYY FineReader 是闭源商业引擎，本开关是
           规则思想复刻，不含其代码或模型。
    """
    start = time.time()
    TEXT_FIX["lex"] = bool(lex_fix)
    TEXT_FIX["deep"] = bool(deep_fix)
    TEXT_FIX["gpu"] = bool(use_dml)
    TEXT_FIX["progress"] = progress
    TEXT_FIX["deep_stop"] = ((lambda: not pause_ctrl.check())
                            if pause_ctrl is not None else None)
    global _OCR_WORKER_CFG
    _OCR_WORKER_CFG = {"threads": threads, "use_dml": bool(use_dml)}
    src = str(src)
    # DRM / 损坏文件：转换前先看魔数，直接返回中文说明，避免给用户一堆
    # 看不懂的英文异常。检测失败（读不到文件）时不拦，交给原流程报错。
    drm_msg = probe_drm_or_corrupt(src)
    if drm_msg:
        return ConvertResult(src, "", 0, "drm_or_corrupt", 0, 0, 0, 0,
                             time.time() - start, [drm_msg])
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    calibre_epub = None  # Kindle 格式经 Calibre 转出的、保留插图的 EPUB
    promo_epub_tmp = None  # 网文推广清理后的 EPUB 临时副本
    cover_img = None     # EPUB 封面（PDF 首页含字少时作为书影）
    epub_passthrough = False  # EPUB 源直接沿用（图片、分章、目录原样带出）

    def cleanup_calibre_temp():
        """清理中间 EPUB（Kindle 中转 / 网文推广清理副本），不留临时文件。"""
        for _tmp in (calibre_epub, promo_epub_tmp):
            if _tmp and os.path.exists(str(_tmp)):
                try:
                    os.remove(str(_tmp))
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_core.py:6862")

    def checkpoint():
        """转换各阶段的暂停点；返回 False 表示任务被请求停止。"""
        if pause_ctrl is None:
            return True
        if not pause_ctrl.check():
            cleanup_calibre_temp()   # 停止时不留下中间文件
            raise TaskStopped()
        return True

    # 所有进度回调都经过暂停点：无论文字层、OCR 还是 EPUB 写入阶段，
    # 点击暂停后立即停住，点击继续后从原位置恢复。
    # 同时附带结构化进度统计：页数、已用时长、预计总时长、剩余时长。
    orig_progress = progress
    stats = ProgressStats(start)
    page_re = re.compile(r"第\s*(\d+)\s*/\s*(\d+)\s*页")
    _ratio_seen = [0.0]
    if orig_progress is not None:
        def progress(msg, ratio):
            if pause_ctrl is not None:
                checkpoint()
            try:
                r = max(0.0, min(1.0, float(ratio)))
            except (TypeError, ValueError):
                r = _ratio_seen[0]
            # 进度单调不减：深度校对等收尾阶段内部从 0 起算，
            # 前面已经报到 96% 时不能倒退回 0%，否则进度条像卡死。
            if r < _ratio_seen[0]:
                r = _ratio_seen[0]
            else:
                _ratio_seen[0] = r
            m = page_re.search(msg)
            if m:
                stats.update(r, pages_done=int(m.group(1)),
                             pages_total=int(m.group(2)))
            else:
                stats.update(r)
            orig_progress(msg, r, stats.as_dict())
        # 深度校对的进度回调也要走单调包装（3.6.16 前直接指向原始 progress，
        # 校对阶段从 0 起算会盖掉前面的百分比）
        TEXT_FIX["progress"] = progress

    if not checkpoint():
        return ConvertResult(src, "", 0, "stopped", 0, 0, 0, 0,
                             time.time()-start, ["任务已停止"])

    warnings = []
    pages = 0
    mode = "unknown"
    raw = ""
    page_elements = {}   # EPUB / 图文重排 PDF 的图文元素
    layout_pages = {}    # 原版式 PDF：每页的阅读顺序文字与 bbox
    vertical_pages = set()   # 竖排页页码：只供 PDF 文字层跳过朗读重排，不影响正文
    html_data = None     # HTML 结构化数据（保留图片与标题层级）
    ocr_idx = []         # 扫描页页号（「保留原排版」副本据此补隐藏文字层）
    ocr_engine = None    # 图片/扫描PDF 共用的本地 OCR 引擎，按需加载
    parts = []           # 逐页原始识别文本（未重排、未纠错、未过滤）

    orig_ext = Path(src).suffix.lower()
    ext = orig_ext
    orig_src = src          # .wps 会被换成中转文件，对外仍报原始路径与文件名
    wps_stem = None
    wps_temp = None
    wps_dir = None

    # WPS 文字文档：判内核后换成可读文档，其余流程（分章、竖排、跨页切版、
    # 广告过滤、Word 模板…）与 .doc/.docx 完全共用，两个软件行为一致。
    if orig_ext in WPS_INPUT_EXTS:
        try:
            import moxiang_wps as WPS
        except Exception as e:
            return ConvertResult(src, "", 0, "unsupported", 0, 0, 0, 0,
                                 time.time()-start, ["WPS 模块不可用：%s" % e])
        import tempfile as _tf
        wps_dir = _tf.mkdtemp(prefix="moxiang_wps_")   # 放系统临时目录，不弄脏输出目录
        wps_path, wps_note, wps_err = WPS.to_docx(src, wps_dir, progress)
        if not wps_path:
            return ConvertResult(src, "", 0, "unsupported", 0, 0, 0, 0,
                                 time.time()-start, [wps_err or "这个 .wps 读不出来"])
        wps_stem = Path(src).stem
        wps_temp = wps_path
        warnings.append("源文件是 WPS 文档：%s" % wps_note)
        src = wps_path
        ext = Path(wps_path).suffix.lower()
        orig_ext = ext

    # Kindle/CHM/Word/RTF/MHT 等格式：先用 Calibre 转成保留插图的 EPUB，再走 EPUB 路径
    if ext in CALIBRE_INPUT_EXTS:
        tmp_epub = out_dir / ("." + re.sub(r'[\\/:*?"<>|]', "_", Path(src).stem) + "_calibre.epub")
        converted, err = calibre_to_epub(src, tmp_epub, progress)
        if err:
            # Calibre 不支持该格式时，用本机 Word 转 HTML 再解析（覆盖 DOC/RTF/MHT/CHM）
            word_exts = (".doc", ".docx", ".rtf", ".mht", ".chm")
            if ext in word_exts:
                tmp_html = out_dir / ("." + re.sub(r'[\\/:*?"<>|]', "_", Path(src).stem) + "_word.html")
                html_path, werr = word_to_html(src, tmp_html, progress)
                if html_path:
                    html_data, herr = read_html(html_path)
                    if html_data:
                        ext = ".html"
                        src_for_read = html_path
                        # Word 另存的 HTML 会把图片放在同名 .files 目录，
                        # 图片字节已在 read_html 里读进内存，这里连同目录一起清掉
                        try:
                            os.remove(tmp_html)
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_core.py:6955")
                        try:
                            side = Path(str(tmp_html)[:-5] + ".files")
                            if side.is_dir():
                                shutil.rmtree(side, ignore_errors=True)
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_core.py:6961")
                    else:
                        return ConvertResult(src, "", 0, "unsupported", 0, 0, 0, 0,
                                             time.time()-start, [herr or "HTML 解析失败"])
                else:
                    return ConvertResult(src, "", 0, "unsupported", 0, 0, 0, 0,
                                         time.time()-start, [err + "；" + werr])
            else:
                return ConvertResult(src, "", 0, "unsupported", 0, 0, 0, 0,
                                     time.time()-start, [err])
        else:
            calibre_epub = converted
            ext = ".epub"       # 后续按 EPUB 文字层处理
            src_for_read = converted
    else:
        src_for_read = src

    # 网文推广清理（仅文本通路）：EPUB 源先做保结构清理，图片/目录/元数据不动。
    # 清理结果放在输出目录的隐藏临时文件里，下游 raw、图文元素与 EPUB 直通都
    # 统一读 src_for_read，PDF / 图片识别通路完全不进入此分支。
    if web_promo_clean and orig_ext == ".epub" and ext == ".epub":
        try:
            import moxiang_web_promo as _wp
            _pt = out_dir / ("." + re.sub(r'[\\/:*?"<>|]', "_", Path(src).stem)
                             + "_promo.epub")
            _rep = _wp.clean_epub_file(src, str(_pt), source=orig_src, apply=True)
            if _rep is not None and getattr(_rep, "items", None):
                promo_epub_tmp = _pt
                src_for_read = str(_pt)
                warnings.append("网文推广清理：已清除 %d 处推广文字" % len(_rep.items))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:7600")

    if ext in (".pdf",):
        import fitz
        doc = fitz.open(src)
        pages = len(doc)
        # 先逐页扫一遍文字层，只找"编码损坏"的页（老式 PageMaker /
        # PDFWriter 自定义字体，无 Unicode 映射，抽出的是 !"#$% 符号串）。
        # 关键：只有确实检测到乱码才启用逐页修复，正常 PDF 的行为完全不变，
        # 避免把仅含页码、广告短句的正常页误送进 OCR。
        raw_pages = []
        garbled_idx = []
        for i in range(pages):
            try:
                raw = doc[i].get_text().strip()
            except Exception:
                raw = ""
            raw_pages.append(raw)
            if pdf_text_is_garbled(raw):
                garbled_idx.append(i)
        repair_mode = bool(garbled_idx)
        garbled_set = set(garbled_idx)

        if repair_mode:
            TEXT_THRESHOLD = 50
            ocr_idx = [i for i in range(pages)
                       if i in garbled_set or len(raw_pages[i]) < TEXT_THRESHOLD]
            text_idx = [i for i in range(pages) if i not in set(ocr_idx)]
            if not ocr_idx:
                mode = "text-layer"
            elif len(ocr_idx) == pages:
                mode = "ocr"
            else:
                mode = "mixed（%d 文字页 + %d 识别页）" % (len(text_idx), len(ocr_idx))
            mode += "｜已修复 %d 页乱码文字层" % len(garbled_idx)
            warnings.append(
                "检测到 %d 页损坏的中文文字层（老式 PDF 自定义字体编码，无 Unicode 映射），"
                "已自动改用 OCR 从页面图像重新识别。" % len(garbled_idx))
        elif pdf_has_text_layer(doc):
            # 正常文字层 PDF：保持原有整本快速提取路径，零改动
            ocr_idx, text_idx = [], list(range(pages))
            mode = "text-layer"
        else:
            # 正常扫描版 PDF：保持原有整本并行 OCR 路径
            ocr_idx, text_idx = list(range(pages)), []
            mode = "ocr"
        if ocr_idx and not ocr:
            warnings.append("含扫描页/乱码页且未启用OCR，这些页输出可能为空")
        parts = [""] * pages
        loaded = load_ocr_engine(threads, use_dml) if (ocr_idx and ocr) else None
        if use_dml and OCR_DML_STATUS == "fallback":
            warnings.append("GPU 加速未生效（本机无可用 DirectML 设备），"
                           "已自动回退 CPU，识别正常继续。")
        ocr_engine, ocr_version = (loaded if isinstance(loaded, tuple) else (loaded, None))
        if ocr_idx and ocr and ocr_engine is None:
            warnings.append("本地OCR引擎不可用，请检查 rapidocr 安装")
        elif ocr_version:
            warnings.append(f"OCR引擎：{ocr_version}")
            if progress:
                progress(f"使用本地引擎 {ocr_version}", 0.01)

        # 1) 正常文字层页：极快，顺序提取（不漏字、不串栏）
        # 需要保留插图的不只是 EPUB/PDF：MOBI/AZW3/DOCX 等先落成 EPUB 再转，
        # 同样必须在这一步把插图带出来，否则转出来就是一本无图的书。
        want_img_pages = (keep_images
                          and (fmt in ("epub", "pdf", "docx_tpl")
                               or fmt in CALIBRE_OUTPUT_KEYS))
        skip_img_xrefs = set()
        if want_img_pages and progress:
            progress("保留原位置插图：正在提取文字层页面图片", 0.01)
        if want_img_pages:
            # 逐页重复的装饰图（页眉标志/水印/底纹）也归广告开关管：
            # 关闭时一张不删，原文图片全部带出。
            skip_img_xrefs = pdf_repeated_xrefs(doc) if ad_filter else set()
        # 跨页重复的水印/页眉页脚：全书统计一次，逐页剔除。
        # 不做这一步，读屏会把每页同一句水印、刊名、页码念一遍（听感上是
        # 「一直在原地重复」），300 页的书里就多念几千次。
        wm_marks = None
        if ad_filter and len(text_idx) >= 4:
            try:
                wm_marks = pdf_repeated_text_marks(doc)
            except Exception:
                wm_marks = None
            if wm_marks:
                warnings.append(
                    "已滤除每页重复的水印/页眉页脚 %d 类（读屏不会再逐页重复）"
                    % (len(wm_marks["marks"]) + len(wm_marks["oblique"]) + len(wm_marks["light"])))
        for i in text_idx:
            if not checkpoint():
                doc.close()
                return ConvertResult(src, "", pages, "stopped", 0, 0, 0, 0,
                                     time.time()-start, ["任务已停止"])
            if want_img_pages:
                els, txt = extract_pdf_text_layer_elements(
                    doc, doc[i], skip_img_xrefs, marks=wm_marks,
                    figure_text=figure_text)
                parts[i] = txt
                if els:
                    page_elements[i] = els
            else:
                parts[i] = extract_pdf_text_layer(doc, doc[i], marks=wm_marks,
                                                  figure_text=figure_text)
            if progress and i % 5 == 0:
                progress(f"提取文字层 第 {i+1}/{pages} 页", (i+1)/pages)

        # 2) 扫描页 / 乱码页：多进程并行 OCR，吃满多核但留系统余量
        if ocr_idx and ocr_engine:
            from concurrent.futures import ProcessPoolExecutor, as_completed
            from concurrent.futures import wait as _cf_wait, FIRST_COMPLETED as _cf_first
            req = workers if workers else HW["workers"]
            total = len(ocr_idx)
            # 每个 OCR 子进程要装一份检测+识别模型，实测吃 1.7~1.9GB。按可用
            # 内存封顶：开满 4 个进程在 6GB 可用内存的机器上会被系统一次性
            # 杀光（「第一次能转、第二次全失败」就是这么来的），然后整本退回
            # 单进程，用户等的就是十几分钟。
            try:
                _mem_cap = max(1, int((float(HW.get("avail_gb") or 4.0) - 1.6) / 1.8))
            except Exception:
                _mem_cap = 1
            n = min(int(req), HW["max_workers"], _mem_cap, max(1, total))
            want_imgs = want_img_pages
            want_layout = (fmt == "pdf_layout" and orig_ext == ".pdf")
            if want_layout:
                worker = _ocr_page_layout_worker
            elif want_imgs:
                worker = _ocr_page_worker_img
            else:
                worker = _ocr_page_worker
            if want_imgs and progress:
                progress("保留原位置插图：正在提取图片", 0.015)
            if want_layout and progress:
                progress("原版式模式：正在记录文字位置", 0.015)
            if progress:
                progress(f"并行OCR：{n} 个进程处理 {total} 页", 0.02)

            try:
                _ensure_mp_executable()
                # 3.6.28：手动管理进程池。原先进出 with 时会在退出时等待全部
                # 已提交页面跑完（扫描页一页十几秒），点停止后界面长时间像卡死；
                # 现在停止/出错时直接结束 OCR 子进程并立即返回。
                ex = ProcessPoolExecutor(
                    max_workers=n,
                    initializer=_ocr_worker_init,
                    initargs=(threads, use_dml))
                _pool_ok = False
                try:
                    # 逐页提交，暂停时不再投递新任务，减少处理器占用
                    futs = {}
                    submitted = 0
                    batch = max(n * 2, 4)
                    while submitted < total:
                        if not checkpoint():
                            doc.close()
                            return ConvertResult(src, "", pages, "stopped", 0, 0, 0, 0,
                                                 time.time()-start, ["任务已停止"])
                        for _ in range(batch):
                            if submitted >= total:
                                break
                            pi = ocr_idx[submitted]
                            # 扫描页重新识别用 300dpi：实测耗时与 200dpi 接近，
                            # 但形近字（圆/圈、竞/竟）明显少认错
                            odpi = dpi
                            if worker is _ocr_page_worker_img and dpi < 300:
                                odpi = 300
                            futs[ex.submit(worker, src, pi, odpi, ad_filter,
                                           figure_text)] = pi
                            submitted += 1
                        for fut in list(futs):
                            if not fut.done():
                                continue
                            i = futs.pop(fut)
                            try:
                                _store_ocr_page(i, fut.result(), parts, layout_pages, page_elements, vertical_pages, want_layout, want_imgs)
                            except Exception as e:
                                warnings.append(f"第{i+1}页OCR失败: {e}")
                            _report_ocr_progress(submitted - len(futs), progress, n, total)
                        if pause_ctrl is not None and pause_ctrl.paused:
                            # 等待已提交任务完成期间保持暂停，不投递新页
                            while futs and pause_ctrl.paused:
                                if not pause_ctrl.check():
                                    doc.close()
                                    return ConvertResult(src, "", pages, "stopped", 0, 0, 0, 0,
                                                         time.time()-start, ["任务已停止"])
                                time.sleep(0.1)
                                for fut in list(futs):
                                    if fut.done():
                                        i = futs.pop(fut)
                                        try:
                                            _store_ocr_page(i, fut.result(), parts, layout_pages, page_elements, vertical_pages, want_layout, want_imgs)
                                        except Exception as e:
                                            warnings.append(f"第{i+1}页OCR失败: {e}")
                                        _report_ocr_progress(submitted - len(futs), progress, n, total)
                    if futs:
                        # 全部页面已提交，剩下的页在这里完成。必须逐页上报进度，
                        # 否则大部头扫描书在这一段会长时间停在 2% 且没有页数播报。
                        # 3.6.28：不用 as_completed 死等下一页——每 0.2 秒醒一次
                        # 检查停止请求，点停止立刻有反应，不再等当前页 OCR 跑完。
                        done = submitted - len(futs)
                        while futs:
                            if not checkpoint():
                                doc.close()
                                return ConvertResult(src, "", pages, "stopped", 0, 0, 0, 0,
                                                     time.time()-start, ["任务已停止"])
                            ready, _pend = _cf_wait(list(futs), timeout=0.2,
                                                    return_when=_cf_first)
                            for fut in ready:
                                i = futs.pop(fut)
                                try:
                                    _store_ocr_page(i, fut.result(), parts, layout_pages, page_elements, vertical_pages, want_layout, want_imgs)
                                except Exception as e:
                                    warnings.append(f"第{i+1}页OCR失败: {e}")
                                done += 1
                                _report_ocr_progress(done, progress, n, total)
                    _pool_ok = True
                finally:
                    if _pool_ok:
                        ex.shutdown(wait=True)
                    else:
                        # 停止 / 出错：不等已提交的页面跑完，取消排队任务并结束
                        # 还在跑的 OCR 子进程，界面立刻退出「正在转换」。
                        try:
                            ex.shutdown(wait=False, cancel_futures=True)
                        except Exception:
                            pass
                        try:
                            _procs = list(getattr(ex, "_processes", {}).values())
                        except Exception:
                            _procs = []
                        for _p in _procs:
                            try:
                                _p.terminate()
                            except Exception:
                                pass
            except TaskStopped:
                # 用户点了停止：直接结束，不当作并行失败去回退单进程。
                raise
            except Exception as e:
                # 多进程不可用时回退单进程
                warnings.append(f"并行失败，回退单进程：{e}")
                for i in ocr_idx:
                    if not checkpoint():
                        doc.close()
                        return ConvertResult(src, "", pages, "stopped", 0, 0, 0, 0,
                                             time.time()-start, ["任务已停止"])
                    if want_layout:
                        text_i, items, _v = _layout_page_items(doc[i], ocr_engine, dpi)
                        parts[i] = text_i
                        layout_pages[i] = items
                        if _v:
                            vertical_pages.add(i)
                    elif want_imgs:
                        pe, _v = _page_elements_inproc(doc, i, dpi, ocr_engine,
                                                       figure_text=figure_text)
                        if _v:
                            vertical_pages.add(i)
                        page_elements[i] = pe
                        parts[i] = "\n".join(
                            str(v) if kk in ("p", "h", "text") else "\n".join(map(str, v))
                            for kk, v in pe if kk in ("p", "h", "text", "table"))
                    else:
                        parts[i] = ocr_pdf_page(doc[i], ocr_engine, dpi)
                    if progress:
                        progress(f"OCR 第 {i+1}/{pages} 页", (i+1)/pages)

        # 2.5) 兜底：并行识别出空页时（子进程被杀、pythonw 无控制台等）必须重识别，
        # 否则会静默交出一本空白书——用户看到的是「转换成功、打开全空」。
        if ocr_idx and ocr_engine:
            empty_pages = [i for i in ocr_idx if not (parts[i] or "").strip()]
            if empty_pages:
                warnings.append("并行识别有 %d 页未返回文字，已改用单进程重新识别"
                                % len(empty_pages))
                for k, i in enumerate(empty_pages):
                    if not checkpoint():
                        doc.close()
                        return ConvertResult(src, "", pages, "stopped", 0, 0, 0, 0,
                                             time.time()-start, ["任务已停止"])
                    if want_imgs:
                        pe, _v = _page_elements_inproc(doc, i, dpi, ocr_engine,
                                                       figure_text=figure_text)
                        if _v:
                            vertical_pages.add(i)
                        page_elements[i] = pe
                        parts[i] = "\n".join(
                            str(v) if kk in ("p", "h", "text") else "\n".join(map(str, v))
                            for kk, v in pe if kk in ("p", "h", "text", "table"))
                    elif want_layout:
                        text_i, items, _v = _layout_page_items(doc[i], ocr_engine, dpi)
                        parts[i] = text_i
                        layout_pages[i] = items
                    else:
                        parts[i] = ocr_pdf_page(doc[i], ocr_engine, dpi)
                    if progress:
                        progress(f"单进程重识别 第 {k+1}/{len(empty_pages)} 页",
                                 0.02 + 0.94 * max(0, k) / max(1, len(empty_pages)))

        # 3) 混合模式生成保留插图的 EPUB / 图文重排 PDF 时，补齐文字层页的文本元素
        if page_elements and want_img_pages:
            for i in text_idx:
                if page_elements.get(i):
                    continue          # 已由文字层插图提取填好（图文元素齐全）
                if parts[i].strip():
                    page_elements[i] = [("text", parts[i]), ("page", i + 1)]
        if doc is not None and str(fmt).lower() == "epub":
            try:
                cover_img = pdf_cover_candidate(doc)
            except Exception:
                cover_img = None
        doc.close()

        # 跨页重复水印/广告/报头过滤：文字层与 OCR 两条路径统一处理。
        # 受「广告与水印过滤」开关控制：关闭时一行不删，原文照留。
        if ad_filter or abbyy:
            parts, wm_norms, wm_samples, wm_count = filter_repeated_watermarks(
                parts, abbyy=bool(abbyy), ad_enabled=bool(ad_filter))
        else:
            wm_norms, wm_samples, wm_count = set(), [], 0
            LAST_ABBYY_STATS.clear()
            LAST_ABBYY_DROP.clear()
            LAST_ABBYY_PROTECT.clear()
        if LAST_ABBYY_STATS.get("删除行总数"):
            a = LAST_ABBYY_STATS
            warnings.append(
                "ABBYY 文档结构分析：页码 %d、页眉页脚 %d、装饰线 %d、目录点线保护 %d"
                % (a.get("递增页码命中", 0), a.get("页眉页脚命中", 0),
                   a.get("装饰分隔线命中", 0), a.get("目录点线保护", 0)))
        # ABBYY 按页精确删除的结构行，在图文/原版式路径也要一致剔除。
        # 页码每页不同，只按「页号 + 原文」精确匹配，绝不做全书泛化，
        # 否则正文编号（如「1」「2012」）会被误删。
        has_abbyy = bool(LAST_ABBYY_DROP)
        if wm_count or has_abbyy:
            if wm_count:
                examples = "；".join(wm_samples[:3])
                warnings.append(f"已过滤 {wm_count} 处跨页重复水印/广告/版式文字：{examples}")
                if progress:
                    progress(f"已过滤 {wm_count} 处重复水印/广告文字", 0.96)
            # EPUB 保留插图路径：整行水印删除、粘在段尾的水印只剥尾巴；
            # 微信号每页不同也能命中（签名已泛化数字），图片照常保留。
            if page_elements:
                for i in list(page_elements):
                    kept_els = []
                    for kind, val in page_elements[i]:
                        if kind in ("text", "p", "h"):
                            lines = [c for c in (_abbyy_line_keep(i, ln, wm_norms)
                                     for ln in str(val).splitlines()) if c]
                            if lines:
                                kept_els.append((kind, "\n".join(lines)))
                        else:
                            kept_els.append((kind, val))
                    page_elements[i] = kept_els
            # 原版式 PDF 的隐藏文字层同样剔除整行水印，避免读屏把广告念出来
            if layout_pages:
                for i in list(layout_pages):
                    layout_pages[i] = [
                        it for it in layout_pages[i]
                        if _abbyy_line_keep(i, str(it[0]).split("\n")[0], wm_norms)
                    ]

        raw = "\n".join(parts)
    elif ext in (".epub",):
        raw, err = read_epub_text(src_for_read)
        if err:
            warnings.append(err)
        mode = "text-layer"
        # EPUB 源：图片、分章与目录本来就在书里，重新抽文字再拼会丢失插图。
        # 输出 EPUB 或 Kindle/Word 等由 Calibre 转出的格式时，直接沿用原书
        # （Calibre 中间文件同样由它转出），图片与原文位置完整保留。
        # 注意：MOBI/AZW3 等格式在上一步已被改写成 .epub 中间文件，
        # 那些是 calibre_epub 路径，不能在这里再复制原始压缩包。
        if (keep_images and orig_ext == ".epub"
                and fmt in (("epub",) + tuple(CALIBRE_OUTPUT_KEYS))):
            # 用户选了「修复」时，EPUB→EPUB 不走原样复制，改走清洗重建
            epub_passthrough = not (repair_epub and str(fmt).lower() == "epub")
    elif ext in (".txt",):
        raw, err = read_txt(src)
        if err:
            warnings.append(err)
        mode = "text-layer"
    elif ext in IMAGE_INPUT_EXTS:
        # 图片 = 单页扫描件：走与扫描 PDF 相同的本地 OCR + 增强 + 版面排序。
        # ocr_engine 在前部已按设置加载（ocr/ocr_idx 分支），这里直接复用；
        # 若未加载（用户关了 OCR），按需兜底加载一次。
        if progress:
            progress("正在识别图片文字…", 0.2)
        raw, err = read_image(src, ocr_engine if (ocr and ocr_engine) else None)
        if err:
            warnings.append(err)
        mode = "ocr"
    elif ext in (".html", ".htm", ".xhtml"):
        if not html_data:   # Word 兜底路径已预解析时直接复用
            html_data, err = read_html(src_for_read if str(src_for_read) != str(src) else src)
            if err:
                warnings.append(err)
        if html_data:
            warnings.extend(html_data.get("warnings") or [])
            raw = "\n\n".join(
                re.sub(r"<[^>]+>", "", frag) for _, frag in (html_data.get("chapters") or [])
            )
            raw = re.sub(r"\n{3,}", "\n\n", raw)
        mode = "text-layer"
    else:
        return ConvertResult(src, "", 0, "unsupported", 0, 0, 0, 0,
                             time.time()-start, [f"暂不支持格式: {ext}"])

    if not checkpoint():
        return ConvertResult(src, "", pages, mode, 0, 0, 0, 0,
                             time.time()-start, ["任务已停止"])

    raw = raw or ""
    # 网文推广清理（仅文本通路：TXT / HTML / 网页抓取来源；PDF 与图片识别不进入）
    # 开关关闭时整段不执行，输出与原有流程逐字一致。
    if web_promo_clean and ext in (".txt", ".html", ".htm", ".xhtml"):
        try:
            import moxiang_web_promo as _wp
            _src_name = Path(src).name
            if html_data is not None:
                html_data, _rep = _wp.clean_html_data(html_data, source=_src_name, apply=True)
                raw = "\n\n".join(re.sub(r"<[^>]+>", "", frag)
                                  for _, frag in (html_data.get("chapters") or []))
                raw = re.sub(r"\n{3,}", "\n\n", raw)
            else:
                raw, _rep = _wp.clean_text(raw, source=_src_name, apply=True)
            if _rep is not None and _rep.items:
                warnings.append("网文推广清理：已清除 %d 处推广文字" % len(_rep.items))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:7990")
    # 转换工坊「校对识别文字」保存的人工/自动校对结果，优先于本次 OCR。
    # 缓存键含源文件大小与修改时间；源文件变化后自动失效，不会套用到旧书。
    if ext == ".pdf" or ext in IMAGE_INPUT_EXTS:
        try:
            import moxiang_proofread as _PR
            _proof_pages = _PR.load_cache(src)
            if _proof_pages:
                if parts:
                    for _i, _t in _proof_pages.items():
                        if 0 <= int(_i) < len(parts):
                            parts[int(_i)] = str(_t)
                    raw = "\n".join(parts)
                elif ext in IMAGE_INPUT_EXTS:
                    raw = str(_proof_pages.get(0, raw))
                if page_elements:
                    for _i, _t in _proof_pages.items():
                        _i = int(_i)
                        if _i in page_elements:
                            _keep = [it for it in page_elements[_i]
                                     if it[0] not in ("text", "p", "h")]
                            page_elements[_i] = [("text", str(_t))] + _keep
                if layout_pages:
                    for _i, _t in _proof_pages.items():
                        _i = int(_i)
                        _items = layout_pages.get(_i) or []
                        _lines = str(_t).splitlines()
                        if len(_items) == len(_lines):
                            layout_pages[_i] = [(ln,) + tuple(it[1:])
                                                for ln, it in zip(_lines, _items)]
                warnings.append("已应用识别文字校对结果（%d 页）" % len(_proof_pages))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_core.py:7424")
    text, fixed, suspicious = repair_text(raw)
    text = merge_cut_text(text)
    # 统一成书前校对：形近字纠错 + 繁体书误认简体回转。与 EPUB 同一套规则，
    # 让 TXT / PDF / Word 等输出与 EPUB 的文字一致，不再只有 EPUB 被修正。
    if progress:
        _cur = _ratio_seen[0] if _ratio_seen else 0.0
        _td = "词库 + 深度模型" if TEXT_FIX.get("deep") else "词库"
        progress("正在做成书前文字校对（%s）…" % _td, max(_cur, 0.01))
    text, _n_tfix = fix_text_block(text)
    fixed += _n_tfix
    # 正文一个字都没有时不能静默产出空文件再报「成功」：多半是扫描件
    # 没启用 OCR，或源文件本身是纯图页。给一条读屏能念到的明确提示，
    # 让用户核对，而不是拿到一个 0 字节文件还以为转换正常。
    # 例外：「PDF 原版式·可朗读」走的是画面保真 + 隐藏文字层，正文文本
    # 本来就不经过这里，不算异常。
    if not text.strip() and fmt != "pdf_layout":
        warnings.append(
            "未提取到任何文字：本次输出可能是空文件。若源文件是扫描版 PDF，"
            "请确认 OCR 已启用；若是纯图片页，属正常。建议打开输出核对。")
    # EPUB→EPUB 清洗重建时正文由 epub_repair 重新解析，主流程这条 text 用不上，
    # 报「疑似缺字」只会误导用户（正文其实好好的）
    # 计数里混了两类：「方框缺字」是扫描件真的缺字，「异常空格」多半只是
    # EPUB/HTML 原始排版的空格。早先一律报成「N 处疑似缺字，已用□标记」，
    # 结果纯文本源明明一个字没缺（EPUB→Word 实测报 1191 处，正文里 0 个□），
    # 用户会以为输出坏了。现在分开报，纯文本源且没有□时不再提示。
    if suspicious and not (repair_epub and str(fmt).lower() == "epub" and ext == ".epub"):
        n_box = text.count("□")
        if n_box:
            warnings.append("发现 %d 处方框缺字（□），已在正文标注，请打开输出核对" % n_box)
        elif mode != "text-layer":
            warnings.append("发现 %d 处异常空格（OCR 断字），正文未改动，建议打开输出抽查" % suspicious)

    # 非 PDF 源要输出 PDF（图文重排 / 原版式）时，必须先把原书的图文元素
    # 按阅读顺序读出来；只拿文字会让 EPUB / HTML / Word / Kindle 源的插图全丢。
    doc_elements = []
    if fmt in ("pdf", "pdf_layout", "docx_tpl") and ext != ".pdf":
        if html_data:
            doc_elements = html_elements(html_data)
        elif ext == ".epub":
            doc_elements, ews = read_epub_elements(src_for_read)
            warnings.extend(ews)
        n_img = sum(1 for k, _v in doc_elements if k == "img")
        if n_img:
            warnings.append("已按原书位置保留 %d 张插图" % n_img)

    stem = wps_stem or Path(src).stem   # .wps 用原文件名，别用中转文件名
    # 源文件名是编号式（001.jpg / 001）时统一挡成空书名：EPUB 元数据、
    # Word 封面与目录都不写原稿里不存在的图片标题。输出文件名仍可用编号。
    book_title = doc_title(title or stem)
    plain = is_filename_title(title or stem)
    safe = re.sub(r'[\\/:*?"<>|]', "_", out_name or stem)
    # MOBI/AZW3/DOCX 等先走已验证的 EPUB 路径，最后一步交给内置 Calibre
    base_fmt = "epub" if fmt in CALIBRE_OUTPUT_KEYS else fmt
    if base_fmt == "txt":
        out = out_dir / f"{safe}.txt"
        ret, err = write_txt(text, out), None
    elif base_fmt == "epub":
        # Calibre 输出格式使用独立临时 EPUB，避免覆盖同名的既有 EPUB 成书
        out = out_dir / (f".{safe}.moxiang_tmp.epub"
                         if fmt in CALIBRE_OUTPUT_KEYS else f"{safe}.epub")
        if calibre_epub:
            # Kindle 格式：Calibre 转出的 EPUB 已完美保留插图与原位置，直接使用
            shutil.copyfile(calibre_epub, out)
            ret, err = str(out), None
            try:
                os.remove(calibre_epub)   # 清理临时文件
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:7488")
        elif orig_ext == ".epub" and str(fmt).lower() == "epub" and repair_epub:
            # 清洗重建：去掉第三方工具留下的页脚套话与「返回目录」死链，
            # 按原文章边界重新分文件，图片逐张搬运
            if progress:
                progress("正在清洗并重建 EPUB…", 0.97)
            ret, rwarns = epub_repair(src_for_read, str(out))
            warnings.extend(rwarns or [])
        elif epub_passthrough:
            try:
                shutil.copyfile(src_for_read, str(out))
                ret, err = str(out), None
                warnings.append("EPUB 源：插图、分章与目录按原书完整保留")
            except Exception as e:
                ret, err = None, "复制原 EPUB 失败：%s" % e
        elif page_elements:
            # 保留原位置插图：按页顺序汇总图文元素
            if ad_filter:
                page_elements = strip_running_heads(page_elements, pages)
            all_els = []
            for i in range(pages):
                all_els.extend(page_elements.get(i, []))
            # 跨页接缝：页尾残句去重 / 被切成两页的段落接回去，避免翻页重复与断句
            all_els = repair_page_seams(all_els)
            # 对文本元素做缺字修复
            fixed_els = []
            for k, v in all_els:
                if k in ("text", "p", "h"):
                    t, f, s = repair_text(v)
                    fixed += f
                    suspicious += s
                    # 一段里常含多段（PDF 一个文字块就是整页）：必须拆开，
                    # 否则 EPUB 里整页挤成一个 <p>（首行缩进只一次）、
                    # 章节标题混在长段里也认不出来，iPhone 图书里没有目录。
                    for seg in t.split("\n\n"):
                        seg = seg.strip()
                        if seg:
                            fixed_els.append((k, seg))
                else:
                    fixed_els.append((k, v))
            ret, err = write_epub_elements(fixed_els, {}, out, book_title, cover=cover_img)
        elif html_data:
            # HTML：用原图片与标题层级生成带目录的 EPUB
            ret, err = write_epub_html(html_data, out, book_title)
        elif ext == ".txt":
            # TXT：正则识别章节标题，生成带目录的 EPUB
            chapters = split_chapters(text)
            if len(chapters) > 1:
                ret, err = write_epub_chapters(chapters, out, book_title, cover=cover_img)
                warnings.append(f"正则识别章节 {len(chapters)} 个，已生成目录")
            elif len(text) > 24000:
                # 没识别到章节标题：按篇幅切成「第 N 部分」，至少保证有目录、
                # 单章不超大（Apple Books 翻页闪退主因），与阅读器导出口径一致。
                chapters = chunk_chapters(text)
                ret, err = write_epub_chapters(chapters, out, book_title, cover=cover_img)
                warnings.append(f"未识别到章节标题，已按篇幅自动分成 {len(chapters)} 部分")
            else:
                ret, err = write_epub(text, out, book_title)
        else:
            # 无插图的 PDF / Word / Kindle 等源：同样按章节拆文件，
            # 一本书塞进一个 XHTML 在 iPhone 图书里会卡，而且没有目录跳章
            chapters = split_chapters(text)
            auto_chunked = False
            if len(chapters) <= 1 and len(text) > 24000:
                # 没识别出章节标题也不能塞成一个几 MB 的 XHTML（Apple Books 会闪退），
                # 按篇幅切开，至少保证每次翻页只渲染一小块
                chapters = chunk_chapters(text)
                warnings.append(f"未识别到章节标题，已按篇幅自动分成 {len(chapters)} 部分")
                auto_chunked = True
            if len(chapters) > 1:
                ret, err = write_epub_chapters(chapters, out, book_title, cover=cover_img)
                if not auto_chunked:
                    warnings.append(f"正则识别章节 {len(chapters)} 个，已生成目录")
            else:
                ret, err = write_epub(text, out, book_title)
    elif base_fmt == "pdf":
        out = out_dir / f"{safe}.pdf"
        all_els = []
        if page_elements:
            # 图文重排：文字按阅读顺序重排，图片回到原文位置
            if ad_filter:
                page_elements = strip_running_heads(page_elements, pages)
            for i in range(pages):
                all_els.extend(page_elements.get(i, []))
            all_els = repair_page_seams(all_els)
        elif doc_elements:
            # EPUB / HTML / Word / Kindle 源：按原书图文顺序重排，插图不丢
            all_els = list(doc_elements)
        if all_els:
            fixed_els = []
            for k, v in all_els:
                if k in ("text", "p", "h"):
                    t, f, s = repair_text(v)
                    fixed += f
                    suspicious += s
                    # 一段里常含多段（PDF 一个文字块就是整页）：必须拆开，
                    # 否则 EPUB 里整页挤成一个 <p>（首行缩进只一次）、
                    # 章节标题混在长段里也认不出来，iPhone 图书里没有目录。
                    for seg in t.split("\n\n"):
                        seg = seg.strip()
                        if seg:
                            fixed_els.append((k, seg))
                else:
                    fixed_els.append((k, v))
            fixed_els, _n = text_fix_elements(fixed_els)
            fixed += _n
            ret, err = write_pdf_elements(fixed_els, {}, out, book_title, progress)
        else:
            ret, err = write_pdf(text, out)
    elif base_fmt == "pdf_layout":
        # 用户要求：输出为原 PDF 时保留原文件名，只加 .pdf，不附加任何后缀。
        # 单次转换只会产出一种主格式，不会与「PDF 图文重排」同目录同时存在。
        out = out_dir / f"{safe}.pdf"
        if layout_pages:
            # 原版式：保留原页画面，补写不可见可朗读文字层。
            # 隐藏文字层同样做一遍成书校对，复制/搜索/朗读与成书正文一致。
            _fixed_layout = {}
            for _pi, _items in layout_pages.items():
                _fi = []
                for _it in _items:
                    _t0 = str(_it[0] or "")
                    _t1, _n = (fix_text_block(_t0) if _t0 else (_t0, 0))
                    fixed += _n
                    _fi.append((_t1,) + tuple(_it[1:]))
                _fixed_layout[_pi] = _fi
            ret, err = write_pdf_layout(src, out, _fixed_layout, dpi=dpi,
                                        progress=progress,
                                        vertical_pages=vertical_pages)
        elif orig_ext == ".pdf":
            # 没有需要补写的页：全书都有现成文字层，原件本就是「原版式 + 可读文本」
            try:
                shutil.copyfile(src, str(out))
                ret, err = str(out), None
                if mode == "text-layer":
                    warnings.append("原 PDF 自带可读文字层，已按原版式原样交付")
                else:
                    warnings.append("这些页没有可补文字层的识别结果，已原样交付；"
                                    "扫描页需启用 OCR 才能朗读")
            except Exception as e:
                ret, err = None, "复制原 PDF 失败：%s" % e
        else:
            # 非 PDF 源没有原版式可保：退回图文重排，插图仍按原位置带出
            elements = list(doc_elements) or [("text", t)
                                              for t in text.split("\n\n") if t.strip()]
            # doc_elements 是原书图文元素，没走过 repair_text，需补一次校对
            elements, _n = text_fix_elements(elements)
            fixed += _n
            ret, err = write_pdf_elements(elements, {}, out, book_title, progress)
            warnings.append("源文件不是 PDF，无原版式可保留，已输出图文重排 PDF"
                            + ("（插图保留在原位置）" if doc_elements else ""))
    elif base_fmt == "docx_tpl":
        # Word 样式模板（OOXML）：不走 Calibre，按公开样式机制本地写出。
        # 与「PDF 原版式·可朗读」分工：那个保画面，这个给可继续编辑的 Word 排版。
        out = out_dir / f"{safe}（样式模板）.docx"
        els = None
        if page_elements:
            if ad_filter:
                page_elements = strip_running_heads(page_elements, pages)
            all_els = []
            for i in range(pages):
                all_els.extend(page_elements.get(i, []))
            all_els = repair_page_seams(all_els)
            els = []
            for k, v in all_els:
                if k in ("text", "p", "h"):
                    t, f, s = repair_text(v)
                    fixed += f
                    suspicious += s
                    for seg in t.split("\n\n"):
                        seg = seg.strip()
                        if seg:
                            els.append((k, seg))
                else:
                    els.append((k, v))
        elif doc_elements:
            els = list(doc_elements)
        if els:
            els, _n = text_fix_elements(els)
            fixed += _n
        try:
            import moxiang_docx_tpl as dtpl
            ret, err = dtpl.write_docx_template(
                text, out, title=book_title, plain_body=plain, elements=els,
                chapters=split_chapters(text), progress=progress)
        except Exception:
            # 运行库缺失/模板渲染异常一律转成中文可读原因，不抛英文异常给上层。
            ret, err = None, ("Word 样式模板渲染环节缺少文档生成运行库或渲染失败"
                             "（第三方库限制 / 模板渲染类问题），无法写出可编辑 Word；"
                             "电脑上已记录详细信息。")
        if ret:
            warnings.append("已生成带标题样式、自动目录域与页眉页码的可编辑 Word 文档")
    else:
        return ConvertResult(src, "", pages, mode, len(text), 0, fixed, suspicious,
                             time.time()-start, [f"不支持输出格式: {fmt}"])
    if err:
        warnings.append(err)

    # 最后一步：EPUB → MOBI/AZW3/DOCX/…（内置 Calibre，无需联网）
    if fmt in CALIBRE_OUTPUT_KEYS:
        if not ret:
            return ConvertResult(src, "", pages, mode, len(text), 0, fixed, suspicious,
                                 time.time()-start, [f"EPUB 中间文件生成失败：{err}"])
        tmp_epub = out
        final = out_dir / f"{safe}{OUTPUT_EXT[fmt]}"
        ret, c_err = calibre_convert(str(tmp_epub), str(final), progress)
        if ret:
            try:
                if Path(tmp_epub) != final and Path(tmp_epub).exists():
                    Path(tmp_epub).unlink()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_core.py:7698")
        if c_err:
            warnings.append(c_err)

    # 统一清理 Kindle 格式转换产生的中间 EPUB（输出 TXT/PDF 时同样需要清理）
    cleanup_calibre_temp()

    # 「保留原排版」：另存一份原页画面保真副本。放在全部写出动作之后，
    # 与整改流程彻底隔离；主输出的任何指标都不因这个开关而变化。
    layout_copy = ""
    if keep_layout:
        def _keep_progress(msg, ratio):
            if progress:
                progress("保留原排版副本：" + msg, 0.97 + 0.028 * float(ratio))
        try:
            layout_copy, kl_note = write_keep_layout_copy(
                src, out_dir, safe, orig_ext, dpi=dpi,
                progress=_keep_progress,
                scanned_pages=ocr_idx, page_texts=parts,
                main_output=ret, main_fmt=fmt, vertical_pages=vertical_pages)
            if kl_note:
                warnings.append(kl_note)
        except Exception as e:
            warnings.append("保留原排版副本未生成：%s" % e)

    if wps_dir:
        shutil.rmtree(wps_dir, ignore_errors=True)   # WPS 中转文件用完即删
    return ConvertResult(
        source=orig_src, output=str(ret) if ret else "", pages=pages, mode=mode,
        chars=len(text), paragraphs=len([p for p in text.split("\n\n") if p.strip()]),
        repaired=fixed, suspicious=suspicious, elapsed=round(time.time()-start, 2),
        warnings=warnings, layout_copy=layout_copy,
    )


# ---------------------------------------------------------------------------
# 批量转换：排队逐本处理，不同时识别多本，避免占用大量硬件资源
# ---------------------------------------------------------------------------
def discover_books(folder, exts=INPUT_EXTS, recursive=True):
    """扫描目录内支持的电子书文件，按自然顺序返回路径列表。"""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    it = folder.rglob("*") if recursive else folder.glob("*")
    files = [p for p in it if p.is_file() and p.suffix.lower() in exts]
    return sort_paths(files)


@dataclass
class BatchResult:
    total: int
    succeeded: int
    failed: int
    results: list
    elapsed: float


def batch_convert(folder, out_dir, fmt="txt", ocr=True, dpi=200, progress=None,
                  title=None, keep_images=True, workers=None, threads=None,
                  pause_ctrl=None, recursive=True):
    """批量转换目录内电子书：按自然顺序排队，一次仅处理一本。

    fmt 支持 "txt" 与 "epub"。EPUB 模式默认保留原位置插图。
    每完成一本才启动下一本，不与其它书并发识别。
    """
    start = time.time()
    files = discover_books(folder, recursive=recursive)
    total = len(files)
    results = []
    succeeded = failed = 0
    if not files:
        return BatchResult(0, 0, 0, [], 0.0)
    batch_stats = ProgressStats(start)

    for idx, src in enumerate(files):
        if pause_ctrl is not None and not pause_ctrl.check():
            break

        def sub(msg, ratio, st=None, i=idx, s=src):
            if not progress:
                return
            overall = (i + max(0.0, min(1.0, ratio))) / total
            book_index, book_total = i + 1, total
            pages_done = pages_total = 0
            if st:
                pages_done = st.get("pages_done", 0)
                pages_total = st.get("pages_total", 0)
            batch_stats.update(overall, pages_done=pages_done, pages_total=pages_total,
                               book_index=book_index, book_total=book_total)
            d = batch_stats.as_dict()
            d["book_name"] = s.stem
            d["event"] = "book_start" if "开始识别" in msg else (
                "book_done" if ("已完成" in msg or "处理失败" in msg) else "")
            progress(f"第 {book_index}/{book_total} 本《{s.stem}》 {msg}", overall, d)

        sub("开始识别", 0.0)
        # 同一书名不同格式时加上原格式后缀，避免输出文件互相覆盖
        siblings = [f for f in files if f.stem == src.stem]
        name = f"{src.stem}_{src.suffix.lstrip('.').lower()}" if len(siblings) > 1 else src.stem
        try:
            result = convert(src, out_dir, fmt, ocr, dpi, progress=sub, title=title,
                             keep_images=keep_images, workers=workers, threads=threads,
                             pause_ctrl=pause_ctrl, out_name=name)
        except TaskStopped:
            break
        results.append(result)
        if result.output:
            succeeded += 1
        else:
            failed += 1
        sub("已完成" if result.output else "处理失败", (idx+1)/total)

    return BatchResult(total, succeeded, failed, results, round(time.time()-start, 2))


# ---------------------------------------------------------------------------
# TXT 合并：多个 TXT 合并为一个大 TXT，并输出为带目录的 EPUB
# ---------------------------------------------------------------------------
@dataclass
class MergeResult:
    txt_output: str
    epub_output: str
    files: int
    chapters: int
    chars: int
    elapsed: float
    warnings: list


def merge_txts(folder, out_dir, title=None, progress=None, pause_ctrl=None,
               recursive=True, keep_txt=True):
    """把一个目录内的多个 TXT 按自然顺序合并为大 TXT，并输出为 EPUB。

    每本 TXT 的一切编码均经 decode_bytes 统一解码，避免混合编码目录乱码。
    目录内数字文件名按数值升序（0001、1、2、10），无数字文件名按字符序。
    """
    start = time.time()
    folder = Path(folder)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    it = folder.rglob("*.txt") if recursive else folder.glob("*.txt")
    files = [p for p in it if p.is_file()]
    files = sort_paths(files)
    total = len(files)
    if not files:
        return MergeResult("", "", 0, 0, 0, 0.0, ["目录内未找到 TXT 文件"])

    chapters = []
    warnings = []
    used_encodings = {}
    for idx, p in enumerate(files):
        if pause_ctrl is not None and not pause_ctrl.check():
            break
        if progress:
            progress(f"读取第 {idx+1}/{total} 个文本：{p.name}", (idx+1)/total / 2)
        raw = p.read_bytes()
        text, enc = decode_bytes(raw)
        used_encodings[enc] = used_encodings.get(enc, 0) + 1
        if "\ufffd" in text:
            warnings.append(f"{p.name} 存在无法识别的字符，已保留占位符")
        clean, fixed, suspicious = repair_text(text)
        if suspicious:
            warnings.append(f"{p.name} 发现 {suspicious} 处疑似缺字")
        chapters.append((p.stem, clean))

    # 合并为一个大 TXT：章与章之间空行分隔
    merged = "\n\n".join(body for _, body in chapters)
    book_title = title or (folder.name if folder.name else "合并电子书")
    safe = re.sub(r'[\\/:*?"<>|]', "_", book_title)

    txt_out = ""
    if keep_txt:
        if pause_ctrl is not None and not pause_ctrl.check():
            return MergeResult("", "", len(files), len(chapters), len(merged),
                               round(time.time()-start, 2), ["任务已停止"])
        txt_out = str(write_txt(merged, out_dir / f"{safe}_合并.txt"))

    if progress:
        progress("生成 EPUB 电子书", 0.75)
    if pause_ctrl is not None and not pause_ctrl.check():
        return MergeResult(txt_out, "", len(files), len(chapters), len(merged),
                           round(time.time()-start, 2), ["任务已停止"])
    epub_out, err = write_epub_chapters(chapters, out_dir / f"{safe}_合并.epub", book_title)
    if err:
        warnings.append(err)
    if progress:
        progress("合并完成", 1.0)

    enc_text = "，".join(f"{k}×{v}" for k, v in sorted(used_encodings.items()))
    warnings.append(f"统一解码方案已处理编码：{enc_text}")

    return MergeResult(txt_out, str(epub_out) if epub_out else "",
                       len(files), len(chapters), len(merged),
                       round(time.time()-start, 2), warnings)


if __name__ == "__main__":
    print(model_manifest_text())
