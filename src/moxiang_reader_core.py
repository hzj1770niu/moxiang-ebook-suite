# -*- coding: utf-8 -*-
"""电子书阅读器 - 内容解析与 RTF 排版核心

独立模块，只复用 moxiang_core 已验证的解析/识别方案：
- PDF 文字层：extract_pdf_text_layer（逐页、版面分栏排序，不漏字）
- PDF 扫描版：load_ocr_engine(PP-OCRv6) + layout_order_lines + detect_image_regions
- EPUB / HTML / Calibre 系列：ebooklib + BeautifulSoup，按原位置保留插图

输出统一的 RTF 文本，交给 RichEdit 原生控件显示：
- 文字：RTF 段落，首行缩进，正确阅读顺序
- 图片：RTF \\pict 内联（\\pngblip / \\jpegblip），按原位置顺序插入
RichEdit 是 Windows 原生控件，MSAA/UIA 无障碍树由系统自动生成，
任何读屏（NVDA/争渡/讲述人/阳光/JAWS）均可朗读、光标可移动、文本可选中。
"""
import moxiang_diag as _diag
from moxiang_core import pdf_text_is_garbled  # noqa: F401
import os
import sys
import io
import re
import time
import math
import struct
import base64
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import moxiang_core as core

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# RTF 工具
# ---------------------------------------------------------------------------
# RTF 体积达到这个量（字节）就改用纯文本灌入 RichEdit，避免解析几百万元素
# 的 \uNNNN 转义把主线程堵死。8MB 约合 100 万字，正常单本书远达不到。
PLAIN_TEXT_RTF_LIMIT = 8 * 1024 * 1024
# 超过这个字数的 TXT 直接走纯文本通道：不再逐行生成几十 MB 的 RTF
# （反正阅读器会改用 plain_text 灌 RichEdit），省掉百万次 rtf_escape 逐字循环。
PLAIN_TEXT_TXT_LIMIT = 1_000_000


def rtf_escape(text):
    """把普通文本转义为 RTF 正文内容。"""
    out = []
    for ch in str(text):
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "{":
            out.append("\\{")
        elif ch == "}":
            out.append("\\}")
        elif ch == "\n":
            out.append("\\par ")
        elif ch == "\t":
            out.append("\\tab ")
        elif o < 32:
            continue
        elif o < 128:
            out.append(ch)
        elif o <= 0xFFFF:
            out.append("\\u%d?" % (o if o < 0x8000 else o - 0x10000))
        else:
            # 超出 BMP，按 UTF-16 代理对输出
            v = o - 0x10000
            hi = 0xD800 + (v >> 10)
            lo = 0xDC00 + (v & 0x3FF)
            out.append("\\u%d?\\u%d?" % (hi - 0x10000, lo - 0x10000))
    return "".join(out)


def bytes_to_hex(data):
    """图片字节 -> RTF \\pict 的十六进制内容。"""
    try:
        return "".join("%02x" % b for b in bytes(data))
    except Exception:
        return ""


# 兼容旧名
png_to_pngblip = bytes_to_hex


def _image_size(data):
    """读取图片宽高（Pillow，回退 PNG 头）；失败返回默认值。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(bytes(data)))
        return int(im.size[0]), int(im.size[1])
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:91")
    try:
        b = bytes(data)
        if b[:8] == PNG_MAGIC and len(b) >= 24:
            w, h = struct.unpack(">II", b[16:24])
            return int(w), int(h)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:98")
    return 480, 320


def _norm_image(data, max_side=700, max_bytes=120 * 1024):
    """任意图片字节 -> (可用字节, RTF 图片标签)。

    尽量原样保留 PNG/JPEG（避免体积膨胀），超大或超大尺寸时缩放/重编码。
    返回 None 表示该图片无法嵌入，应跳过。
    """
    if not data:
        return None
    b = bytes(data)
    if b[:8] == PNG_MAGIC:
        tag = "pngblip"
    elif b[:2] == b"\xff\xd8":
        tag = "jpegblip"
    else:
        tag = "jpegblip"  # GIF/WebP 等需转码

    im = None
    w = h = 0
    need_recode = len(b) > max_bytes
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(b))
        w, h = im.size
        if max(w, h) > max_side:
            need_recode = True
    except Exception:
        im = None

    if need_recode:
        if im is None:
            return None
        try:
            im.load()
            if max(w, h) > max_side:
                r = max_side / float(max(w, h))
                im = im.resize((max(1, int(w * r)), max(1, int(h * r))), Image.LANCZOS)
            out = io.BytesIO()
            if tag == "pngblip":
                im.save(out, "PNG", optimize=True)
            else:
                im.convert("RGB").save(out, "JPEG", quality=78)
            return out.getvalue(), tag
        except Exception:
            return None

    # 原样使用：必须是 RichEdit 认识的 PNG 或 JPEG
    if b[:8] != PNG_MAGIC and b[:2] != b"\xff\xd8":
        return None
    return b, tag


def _pict(hexdata, width_px, height_px, tag="pngblip"):
    """生成一个内联图片的 RTF 片段。

    RTF 规范：\\picw/\\pich 是位图的原始像素尺寸，
    \\picwgoal/\\pichgoal 是期望显示尺寸（单位 twips，1px = 15 twips）。
    早期版本把四个值都写成 twips，\\picw 被放大 15 倍，RichEdit
    无法正确建立图片对象，导致图片虽然占位却不显示。
    """
    if not hexdata:
        return ""
    wpx = max(1, int(width_px or 480))
    hpx = max(1, int(height_px or 320))
    wgoal, hgoal = wpx * 15, hpx * 15
    return ("{\\pict\\%s\\picw%d\\pich%d\\picwgoal%d\\pichgoal%d %s}"
            % (tag, wpx, hpx, wgoal, hgoal, hexdata))


class RtfBuilder:
    """累积正文段落与内联图片，产出完整 RTF 文档。"""

    def __init__(self, title="", font_size=24, on_text=None,
                 page_mode=False, page_rows=0, page_cols=0, space_indent=True,
                 on_block=None, on_preview=None):
        self.parts = []
        self.font_size = font_size  # 半点，24 = 12pt
        self.title = title or ""
        # ---- 书页翻页（视觉分页）----
        # 只在正文里插入页界分隔行、给段落加左右留白，**不切碎正文**：
        # 整篇文字仍连续存放在同一个 RichEdit 里，所以读屏可以一路连读，
        # 查找、书签、全选、导出、朗读都不受影响；翻页只是视觉与滚动位置。
        self.page_mode = bool(page_mode) and int(page_rows or 0) > 0
        self.page_rows = max(4, int(page_rows or 0))
        self.page_cols = max(8, int(page_cols or 0) or 38)
        self.page_no = 1
        self._rows_used = 0
        self.page_marks = []      # [(页码, 纯文本偏移)]，供「上一页 / 下一页」精确跳转
        # 书页左右留白（twips）：每种字号约 1.6 个字宽，版心收窄，像书的内页
        self.page_pad = int(self.font_size * 10 * 1.6)
        # 首行缩进：RichEdit 解析 RTF 时忽略 i（实测同段首行与第二行左边缘
        # 完全对齐），所以改用两个全角空格把首行“顶”进去。缩进字符只计入
        # 控件字符偏移，不进 on_text 流——导出文本、字数统计、朗读都不含它。
        self.space_indent = bool(space_indent)
        self._blank_run = 0  # 连续空行计数，用于压缩多余空段落
        # on_text(纯文本片段)：供阅读器在解析过程中「边识别边读」增量显示。
        # 回调在后台解析线程触发，实现方需自行做线程同步。
        self.on_text = on_text
        # on_block(kind, data, extra)：结构化流式回调，按正文原始顺序输出
        # ("text", 文本片段) 或 ("img", 图片字节, 标签)。供「手机网页直接阅读」
        # 边识别边显示文字与插图；不传时零开销，桌面阅读器的 on_text 不受影响。
        self.on_block = on_block
        # on_preview(str)：仅供「开头预览」用（MOBI 等转换期间先读前文），
        # 不进正文累积、不影响字数/导出/网页块流；最终仍以完整正文为准。
        self.on_preview = on_preview
        self._suppress_block_text = False
        # 已产出的纯文本长度。与 RichEdit 中的字符位置一一对应（RTF 渲染后
        # 就是这些文本），目录跳转据此把「第几页 / 第几个文件」换算成插入点。
        self.plain_len = 0
        self.marks = {}
        # 网页端（on_block）坐标系里的同一批位置：on_block 只发正文文字，
        # 不含首行缩进空格、插图占位「[插图]\n」、页码行，所以与 plain_len
        # 不相等。网页阅读的目录定位必须用它，否则 anchor 偏移会错位。
        self.web_len = 0
        self.marks_web = {}
        # 控件里最终会出现的纯文本（含首行缩进的空格、页码行），逐字累积。
        # 超大文档不走 RTF（RichEdit 解析几千万字节的 \uNNNN 转义要好几分钟，
        # 主线程被占满、窗口像卡死），改用这里的纯文本直接灌进去，字符位置与
        # RTF 渲染结果完全一致，书签/目录/朗读都对得上。
        self.text_chunks = []
        # 超大 TXT：只累积纯文本，不再累积每行一个 RTF 段落
        self.rtf_skipped = False

    def mark(self, name, value):
        """记下当前插入点对应的「位置标记」（如页号、文件序号）。"""
        self.marks.setdefault(name, []).append((value, self.plain_len))
        self.marks_web.setdefault(name, []).append((value, self.web_len))

    def snapshot(self):
        """记下正文累积状态，供「换解析方案重渲染」时精确回滚（保留标题）。"""
        return (list(self.parts), self.plain_len, list(self.text_chunks),
                {k: list(v) for k, v in self.marks.items()},
                list(self.page_marks), self._blank_run, self.page_no,
                self._rows_used, self.rtf_skipped,
                self.web_len,
                {k: list(v) for k, v in self.marks_web.items()})

    def restore(self, snap):
        (self.parts, self.plain_len, self.text_chunks, self.marks,
         self.page_marks, self._blank_run, self.page_no,
         self._rows_used, self.rtf_skipped,
         self.web_len, self.marks_web) = snap

    # ---------------- 书页分页 ----------------
    def _rows_of(self, text, size=None):
        """估算一段文字在当前版面占几行：中文按全角、西文按半角累计宽度。"""
        cols = self.page_cols
        if size and self.font_size and int(size) != int(self.font_size):
            cols = max(6, int(round(cols * float(self.font_size) / float(size))))
        rows = 0
        for line in str(text).split("\n"):
            w = 0.0
            for ch in line:
                w += 1.0 if ord(ch) > 0x2E7F else 0.55
            rows += max(1, int(math.ceil(w / cols))) if w else 1
        return rows

    def _place(self, rows):
        """写一段之前先登记行数；本页装不下就先换页。"""
        rows = max(1, int(rows))
        if self.page_mode and self._rows_used + rows > self.page_rows:
            self._new_page()
        self._rows_used += rows

    def _new_page(self):
        self.page_no += 1
        label = "第 %d 页" % self.page_no
        # 页界：一条带下边框（横线）的居中页码行，视觉上就是翻页线。
        # 只计入字符偏移（书签/目录定位仍准），**不进 on_text 流**，
        # 因此导出文本、字数统计、增量朗读里都不会混进页码。
        if not self.rtf_skipped:
            self.parts.append(
                "{\\pard\\qc\\sb240\\brdrb\\brdrs\\brdrw6\\brsp80\\sa240\\fs%d %s\\par}"
                % (max(16, self.font_size - 4), rtf_escape(label)))
        self.plain_len += len(label) + 1
        self.text_chunks.append(label + "\n")
        self.page_marks.append((self.page_no, self.plain_len))
        self._rows_used = 2

    def _emit(self, s):
        if s:
            self.plain_len += len(s)
            self.text_chunks.append(s)
        if self.on_text and s:
            try:
                self.on_text(s)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:264")
        if self.on_block and s and not self._suppress_block_text:
            # 网页端实际收到的字符数（与 on_block 的 text 长度完全同步），
            # 用于把目录 anchor 偏移换算到网页块坐标。
            self.web_len += len(s)
            try:
                self.on_block("text", s, "")
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:269")

    def preview(self, text):
        """推送一段「开头预览」纯文本（只给阅读区临时显示，不进正文模型）。"""
        if self.on_preview and text:
            try:
                self.on_preview(str(text))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:preview")

    def heading(self, text):
        if self.page_mode:
            self._place(self._rows_of(text, self.font_size + 6) + 1)
        self._emit(str(text) + "\n")
        self.parts.append(
            "{\\pard\\qc\\b\\fs%d\\sa240 %s\\par}" % (self.font_size + 6, rtf_escape(text)))

    def page_break(self):
        self._emit("\n")
        self.parts.append("{\\pard\\pagebreak\\par}")

    def text(self, text):
        if not text:
            return
        # 按行拆分，每行一个首行缩进段落；连续空行只保留一个，
        # 避免读屏用户要按很多次方向键才到正文。
        # 非书页模式下 _place() 只是算行数就丢掉，没必要为每行做逐字符
        # 宽度统计；超大文档也不再逐行攒 RTF 段落与 rtf_escape 转义。
        measure = self.page_mode
        emit_rtf = not self.rtf_skipped
        for line in str(text).split("\n"):
            if line.strip() == "":
                if self._blank_run >= 1:
                    continue
                self._blank_run += 1
                if measure:
                    self._place(1)
                self._emit("\n")
                if emit_rtf:
                    self.parts.append("{\\pard\\fi0\\sa60 \\par}")
            else:
                self._blank_run = 0
                if measure:
                    self._place(self._rows_of(line, self.font_size))
                self._emit(line + "\n")
                if emit_rtf:
                    pad = ("\\li%d\\ri%d" % (self.page_pad, self.page_pad)
                           if self.page_mode else "")
                    self.parts.append(
                        "{\\pard%s\\sa80\\fs%d %s\\par}"
                        % (pad, self.font_size, rtf_escape(line)))

    def styled(self, runs, align="left", indent=0.0, first=0.0,
               size=None, bold=False, italic=False):
        """按原书排版输出一个段落：对齐方式、缩进、字号与粗斜体都保留。

        runs: [(文本, 粗体, 斜体), ...]，纯文本内容与 text() 完全一致，
        因此读屏朗读顺序、字数统计、朗读断句都不受影响——只是显示更像原书。
        """
        plain = "".join(t for t, _b, _i in runs)
        plain = plain.replace("\xa0", " ")
        fs = int(size or self.font_size)
        if not plain.strip():
            if self._blank_run >= 1:
                return
            self._blank_run += 1
            self._place(1)
            self._emit("\n")
            self.parts.append("{\\pard\\fi0\\sa60 \\par}")
            return
        self._blank_run = 0
        if self.page_mode:
            self._place(self._rows_of(plain, fs))
        pad = ""
        # 居中 / 靠右的段落不缩进：前置空格会被算进居中计算，文字整体偏右
        if first and self.space_indent and align not in ("center", "right"):
            pad = "\u3000" * max(1, int(round(first)))
            self.plain_len += len(pad)   # 控件里确实多了缩进字符，书签/跳转要对得上
            self.text_chunks.append(pad)
        self._emit(plain + "\n")
        props = ["\\pard"]
        props.append({"center": "\\qc", "right": "\\qr",
                      "justify": "\\qj"}.get(align, "\\ql"))
        # RTF 的 li/fi 单位是 twips；font_size 是半点，1 个字号 ≈ font_size*10 twips
        li = int(self.font_size * 10 * indent) if indent else 0
        if self.page_mode:          # 书页左右留白，正文块窄一点更像内页
            li += self.page_pad
        # 顺序必须是 \li → \ri → \fi：RichEdit 解析 RTF 时若 \ri 出现在
        # \li 之前，会把后面跟的 \fi（首行缩进）一并丢掉（实测）。
        if li:
            props.append("\\li%d" % li)
        if self.page_mode:
            props.append("\\ri%d" % self.page_pad)
        props.append("\\sa80\\fs%d" % fs)
        body = []
        if pad:
            body.append(rtf_escape(pad))
        for t, b, i in runs:
            seg = "\\line ".join(rtf_escape(x) for x in str(t).split("\n"))
            if not seg:
                continue
            pre = ""
            if b or bold:
                pre += "\\b "
            if i or italic:
                pre += "\\i "
            body.append("{%s%s}" % (pre, seg) if pre else seg)
        self.parts.append("{" + "".join(props) + " " + "".join(body) + "\\par}")

    def image(self, img_bytes, width_px=None, height_px=None, alt=""):
        norm = _norm_image(img_bytes)
        if not norm:
            return
        data, tag = norm
        hexdata = bytes_to_hex(data)
        if not hexdata:
            return
        if width_px is None or height_px is None:
            w, h = _image_size(data)
            width_px = width_px or w
            height_px = height_px or h
        # 限制最大显示宽度，避免超宽图片撑破版面
        max_w = 600
        if width_px > max_w:
            ratio = max_w / float(width_px)
            height_px = int(height_px * ratio)
            width_px = max_w
        if self.page_mode:
            # 图片按高度折成行数，避免一整页图被页界切成两半
            rows = max(2, int(round(height_px * 15.0 / (self.font_size * 12.0))) + 1)
            self._place(rows)
        self._suppress_block_text = True
        try:
            self._emit("[插图]\n")
        finally:
            self._suppress_block_text = False
        if self.on_block:
            try:
                self.on_block("img", data, tag or "")
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:401")
        self.parts.append(
            "{\\pard\\qc\\sa160 %s\\par}" % _pict(hexdata, width_px, height_px, tag))

    def plain_text(self):
        """控件里最终的纯文本（与 RTF 渲染出的文字逐字相同）。"""
        return "".join(self.text_chunks)

    def build(self):
        header = (
            "{\\rtf1\\ansi\\ansicpg936\\deff0"
            "{\\fonttbl{\\f0\\fnil\\fcharset134 Microsoft YaHei;}"
            "{\\f1\\fnil\\fcharset0 Microsoft YaHei;}}"
            "\\f0\\fs%d\\viewkind4\\uc1\\pard\\li0\\ri0\\sl240\\slmult1 "
        ) % self.font_size
        return header + "".join(self.parts) + "}"


# ---------------------------------------------------------------------------
# HTML / EPUB：按原位置保留插图的解析
# ---------------------------------------------------------------------------
_MARK = "\ue000"  # 私有区占位符，正文中几乎不可能出现
_BLOCK_TAGS = ["p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
               "li", "tr", "section", "blockquote", "pre", "td"]
MAX_IMAGES = 400  # 防止超大图册把 RTF 撑爆


def _split_html(html_str, lookup, img_counter=None):
    """HTML 片段 -> [("text", 文本), ("img", 图片字节)]，保持原位置顺序。

    lookup(src) -> 图片原始字节或 None。用占位符切分保证图文顺序与原文一致。
    """
    try:
        from bs4 import BeautifulSoup, NavigableString
    except ImportError:
        return [("text", html_str)]
    soup = BeautifulSoup(html_str, "html.parser")
    for t in soup(["script", "style", "head"]):
        t.decompose()
    markers = {}
    for idx, img in enumerate(soup.find_all(["img", "image"])):
        src = (img.get("src") or img.get("xlink:href") or img.get("href") or "")
        src = (src.split("?")[0])
        data = lookup(src) if lookup else None
        if data is None and src:
            data = lookup(os.path.basename(src)) if lookup else None
        if data is None:
            img.decompose()
            continue
        if img_counter is not None and img_counter[0] >= MAX_IMAGES:
            img.decompose()
            continue
        markers[idx] = data
        if img_counter is not None:
            img_counter[0] += 1
        img.replace_with(NavigableString("%s%d%s" % (_MARK, idx, _MARK)))
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(_BLOCK_TAGS):
        try:
            tag.append("\n")
        except Exception:
            pass
    text = soup.get_text("")
    pat = re.compile("(%s\\d+%s)" % (_MARK, _MARK))
    out = []
    for part in pat.split(text):
        if not part:
            continue
        m = re.fullmatch("%s(\\d+)%s" % (_MARK, _MARK), part)
        if m:
            data = markers.get(int(m.group(1)))
            if data:
                out.append(("img", data))
        else:
            out.append(("text", part))
    return out


def _render_parts(builder, parts, meta):
    for kind, val in parts:
        if kind == "text":
            builder.text(val)
            meta["chars"] += len(val)
        else:
            before = meta["images"]
            builder.image(val)
            if meta["images"] == before:
                # image() 内部可能跳过（格式不支持），这里不重复计数
                pass


def _render_html(builder, html_str, lookup, meta, img_counter=None):
    parts = _split_html(html_str, lookup, img_counter)
    # 计数由 builder.image 无法直接反馈，这里按成功嵌入数统计
    for kind, val in parts:
        if kind == "text":
            builder.text(val)
            meta["chars"] += len(val)
        else:
            n_before = len(builder.parts)
            builder.image(val)
            if len(builder.parts) > n_before:
                meta["images"] += 1


_HEAD_SIZE = {"h1": 8, "h2": 6, "h3": 4, "h4": 2, "h5": 1, "h6": 1}
_FLOW_BLOCK = ("p", "div", "section", "article", "blockquote", "pre", "li",
               "dd", "dt", "td", "th", "tr", "table", "ul", "ol", "figure",
               "h1", "h2", "h3", "h4", "h5", "h6", "center")


def _tag_img_bytes(tag, lookup):
    """从 <img> 取图片字节（支持 src/srcset/data URI）。"""
    if lookup is None:
        return None
    src = tag.get("src") or ""
    if not src and tag.get("srcset"):
        first = (tag.get("srcset") or "").split(",")[0].strip()
        src = first.split(" ")[0] if first else ""
    if not src:
        return None
    key = core._normalize_img_src(src)
    got = lookup(key)
    if got is None:
        got = lookup(os.path.basename(key))
    return got


def html_flow(html_str, lookup, css_text=""):
    """HTML → 原书排版元素流：段落(带对齐/缩进/字号/粗斜体) 与 原位图片。

    与 _split_html 的关系：文字内容完全一致，只是额外保留原书的排版线索，
    供「原版方式查看」使用；关闭该开关时仍走原来的纯文本路径。
    """
    try:
        from bs4 import BeautifulSoup, NavigableString
    except ImportError:
        return [("p", {}, [(re.sub(r"<[^>]+>", "", str(html_str)), False, False)])]
    # 传入的可能是字节（EPUB 里的 XHTML 原始内容）：直接交给 BeautifulSoup
    # 让它按 <meta charset> / BOM 自行判定编码，避免变成 "b'\\xe6\\x8e...'" 乱码。
    soup = BeautifulSoup(html_str, "html.parser")
    # 先从 <style> 里收集「.类名 { text-align: center }」这类简单对齐规则，
    # 很多 EPUB 的把居中写在 CSS 类里（题记、诗句、图注），只看标签会漏掉。
    css_align = {}

    def _eat_css(txt):
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", txt or ""):
            m = re.search(r"text-align\s*:\s*([a-zA-Z]+)", body)
            if not m:
                continue
            val = m.group(1).lower()
            for one in sel.split(","):
                one = one.strip().lstrip(".").strip().lower()
                if one:
                    css_align[one] = val

    _eat_css(css_text)          # EPUB 自带样式表（.c{text-align:center}）
    for st_tag in soup.find_all("style"):
        _eat_css(st_tag.string or st_tag.get_text() or "")   # 文档内联样式
    for t in soup(["script", "style", "head"]):
        t.decompose()
    out = []

    def emit(runs, props):
        runs = [(re.sub(r"[ \t\r\f\v]+", " ", t), b, i)
                for t, b, i in runs if t and t.strip()]
        if runs:
            out.append(("p", dict(props), runs))

    def _align_of(tag, base):
        """元素的横向对齐：<center> / style="text-align:..." / CSS 类。"""
        a = str(base.get("align") or "left")
        nm = (getattr(tag, "name", "") or "").lower()
        if nm == "center":
            a = "center"
        stl = (getattr(tag, "style", "") or "").lower()
        m = re.search(r"text-align\s*:\s*([a-z]+)", stl)
        if m:
            a = m.group(1)
        elif tag.get("class"):
            cls = tag.get("class")
            if isinstance(cls, str):
                cls = cls.split()
            for c in cls:
                v = css_align.get(str(c).lower())
                if v:
                    a = v
                    break
        return {"center": "center", "right": "right",
                "justify": "justify"}.get(a, "left")

    def props_for(name, base, tag=None):
        p = dict(base)
        if tag is not None:
            p["align"] = _align_of(tag, p)
        if name in _HEAD_SIZE:
            # 标题层级随结构化回调一起给网页阅读页做目录；RTF 排版完全不变，
            # 桌面端不传 on_block 时零开销，规则仍只有这一份。
            p["head_level"] = int(name[1])
            # 标题默认居中，但作者显式写了左对齐/靠右时要尊重
            if tag is None or p.get("align", "left") == "left":
                p["align"] = "center"
            p.update(bold=True, size_delta=_HEAD_SIZE[name], indent=0.0, first=0.0)
        elif name in ("li",):
            p.update(indent=1.0, first=0.0, bullet=True)
        elif name in ("dd",):
            p.update(indent=1.5, first=0.0)
        elif name in ("blockquote",):
            p.update(indent=1.5, first=0.0)
        elif name in ("p", "div", "section", "article", "pre", "center"):
            if "first" not in p:
                p["first"] = 2.0
            p.setdefault("indent", 0.0)
        return p

    def walk(node, props, bold, italic, buf):
        for ch in getattr(node, "children", []):
            if isinstance(ch, NavigableString):
                s = str(ch)
                if s.strip() or s == " ":
                    buf.append((s, bold, italic))
                continue
            name = (getattr(ch, "name", "") or "").lower()
            if not name or name in ("script", "style", "head"):
                continue
            if name == "br":
                buf.append(("\n", False, False))
                continue
            if name in ("img", "image"):
                got = _tag_img_bytes(ch, lookup)
                if got:
                    emit(buf, props)
                    del buf[:]
                    out.append(("img", got))
                continue
            if name in _FLOW_BLOCK:
                emit(buf, props)
                del buf[:]
                sub = props_for(name, props, ch)
                walk(ch, sub, bold or name in ("th",), italic, buf)
                # 收尾必须用子级的排版属性：用父级 props 会把标题的居中、
                # 字号、li 的缩进全部抹掉（1.4.6 的标题其实一直是左对齐）。
                emit(buf, sub)
                del buf[:]
            else:
                nb = bold or name in ("b", "strong", "th")
                ni = italic or name in ("i", "em", "cite")
                walk(ch, props, nb, ni, buf)

    body = soup.body if soup.body is not None else soup
    buf = []
    walk(body, {"align": "left", "indent": 0.0, "first": 2.0,
                "size_delta": 0, "bold": False, "bullet": False}, False, False, buf)
    emit(buf, {"align": "left", "indent": 0.0, "first": 2.0, "size_delta": 0})
    return out


def _render_html_faithful(builder, html_str, lookup, meta, img_counter=None,
                          css_text="", img_ocr=None):
    """按原书排版把 HTML 灌入 RTF（对齐、缩进、字号、粗斜体、原位插图）。

    img_ocr：可选的「插图字节 → 识别文字」回调，只在纯图片电子书（无文字层）
    自动识别时传入；识别出的文字按原图位置写在该张插图前，插图本身原位保留。
    """
    for item in html_flow(html_str, lookup, css_text):
        if item[0] == "p":
            _k, props, runs = item
            builder.styled(
                runs, align=props.get("align", "left"),
                indent=props.get("indent", 0.0), first=props.get("first", 0.0),
                size=builder.font_size + int(props.get("size_delta", 0) or 0),
                bold=bool(props.get("bold")))
            meta["chars"] += sum(len(t) for t, _b, _i in runs)
            lvl = int(props.get("head_level") or 0)
            if lvl and getattr(builder, "on_block", None):
                # 标题标签与层级（h1~h6）作为结构化目录信号，文字仍由
                # styled→_emit→on_block("text") 正常输出，不重复、不改顺序。
                try:
                    builder.on_block("h",
                                     "".join(str(t) for t, _b, _i in runs), lvl)
                except Exception:
                    pass
        else:
            data = item[1]
            if img_counter is not None and img_counter[0] >= MAX_IMAGES:
                continue
            if img_ocr is not None:
                try:
                    _t = img_ocr(data)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader_core.py:img_ocr")
                    _t = ""
                if _t and _t.strip():
                    builder.text(_t)
                    meta["chars"] += len(_t)
            n_before = len(builder.parts)
            builder.image(data)
            if len(builder.parts) > n_before:
                meta["images"] += 1
                if img_counter is not None:
                    img_counter[0] += 1


def _epub_image_ocr_text(data, engine):
    """把 EPUB 内的一张插图当作扫描页做本地 OCR，返回按版面顺序的文字。

    与 PDF 扫描页完全同一套口径（run_ocr_enhanced → _ocr_result_to_lines →
    layout_order_lines），不写临时文件、不联网，识别引擎在整本书里只加载一次。
    """
    import io
    import numpy as np
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        # 与 read_image 相同的安全边长：超大扫描图先等比缩小，避免引擎
        # 分配超大临时数组；版面坐标始终在同一张图上，不影响行序。
        w, h = im.size
        if max(w, h) > 3600:
            s = 3600.0 / max(w, h)
            im = im.resize((max(1, int(w * s)), max(1, int(h * s))),
                           Image.Resampling.LANCZOS)
        img = np.asarray(im)
        result = core.run_ocr_enhanced(engine, img)
        lines = core._ocr_result_to_lines(result)
        ordered = core.layout_order_lines(lines, width=img.shape[1])
        return "\n".join(ordered)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:_epub_image_ocr_text")
        return ""


def _make_epub_image_ocr(say=None):
    """构造「插图 → 识别文字」回调；引擎不可用时返回 None 保持原行为。"""
    try:
        loaded = core.load_ocr_engine()
        engine = loaded[0] if isinstance(loaded, tuple) else loaded
    except Exception:
        engine = None
    if engine is None:
        return None
    state = {"n": 0}

    def _fn(data, _engine=engine, _st=state):
        _st["n"] += 1
        if say and _st["n"] % 10 == 0:
            try:
                say("正在识别插图中的文字：第 %d 张" % _st["n"], 0.1)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:ocr_say")
        text = _epub_image_ocr_text(data, _engine)
        if text and text.strip():
            _st["ok"] = _st.get("ok", 0) + 1
            _fn.n_done = _st["ok"]
        return text

    _fn.n_done = 0
    return _fn


def _save_promo_meta(path, meta, rep):
    """清理结果只写 meta 与独立 TXT 报告，绝不进入正文与导出流。"""
    if rep is None:
        return
    try:
        import moxiang_web_promo as _wp
        rp = _wp.save_result_report(rep, Path(path).stem) if rep.items else ""
        meta["web_promo"] = rep.result_meta(rp)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:promo_report")


def _load_epub(path, builder, meta, faithful=False, say=None, allow_ocr=True,
               web_promo_clean=False):
    """EPUB：按 spine 阅读顺序渲染文字 + 原位置插图（原子写入，失败不污染 builder）。

    纯图片转制的书（某些 MOBI/EPUB 直接把扫描页/漫画页当插图塞进来，没有
    文字层）在这里自动改用本地 OCR：按原图顺序把识别文字写在该张插图前，
    插图原位保留，读屏不再一路只读到「插图」。正常文字书完全不走这条路径。
    """
    try:
        import ebooklib
        from ebooklib import epub as _epub
    except ImportError:
        return False, "缺少 ebooklib"
    try:
        book = _epub.read_epub(str(path))
        img_map = {}
        for item in book.get_items():
            try:
                if item.get_type() == ebooklib.ITEM_IMAGE:
                    data = item.get_content()
                    name = item.get_name() or ""
                    for k in (name, name.lstrip("./"), os.path.basename(name)):
                        if k:
                            img_map[k] = data
            except Exception:
                continue

        def lookup(src):
            s = (src or "").lstrip("./")
            return (img_map.get(src) or img_map.get(s)
                    or img_map.get(os.path.basename(s)))

        docs = []
        try:
            for entry in (book.spine or []):
                idref = entry[0] if isinstance(entry, (tuple, list)) else entry
                it = book.get_item_with_id(idref)
                if it is not None:
                    docs.append(it)
        except Exception:
            docs = []
        if not docs:
            docs = [i for i in book.get_items()
                    if i.get_type() == ebooklib.ITEM_DOCUMENT]

        # 跳过 EPUB 导航页（nav）：很多书把 nav 也放进 spine，正文开头就会
        # 冒出「书名 / 第1章 / 第2章…」一整页目录，读屏用户要一路翻过去。
        # 只认 properties 里的 nav 标记与 nav.xhtml/nav.html 这种文件名，
        # 避免把真正叫 toc.xhtml 的正文目录章误删；过滤后为空则保留原样。
        def _is_nav_item(it):
            try:
                if any(str(p).lower() == "nav" for p in (it.properties or [])):
                    return True
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:740")
            nm = (it.get_name() or "").lstrip("./").lower()
            return nm.endswith(("nav.xhtml", "nav.html", "nav.htm"))

        _kept = [d for d in docs if not _is_nav_item(d)]
        if _kept:
            docs = _kept

        # 收集 EPUB 自带的样式表：很多书的句子居中、题记缩进都写在 CSS 类里
        _css_chunks = []
        try:
            for _it in book.get_items():
                if _it.get_type() == ebooklib.ITEM_STYLE:
                    _raw = _it.get_content()
                    if isinstance(_raw, bytes):
                        _raw = _raw.decode("utf-8", "ignore")
                    _css_chunks.append(_raw)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_core.py:758")
        css_text = "\n".join(_css_chunks)

        # 网文推广清理（阅读态）：按 spine 全章汇总做跨章重复统计，只改正文
        # 文本节点；报告与命中明细写进 meta，绝不进入 on_text / 导出正文。
        _promo_map = {}
        if web_promo_clean and docs:
            try:
                import moxiang_web_promo as _wp
                _raws = []
                for it in docs:
                    try:
                        _raw = it.get_content()
                        if isinstance(_raw, bytes):
                            try:
                                _raw = _raw.decode("utf-8")
                            except UnicodeDecodeError:
                                _raw = _raw.decode("gb18030", "ignore")
                        _raws.append(_raw)
                    except Exception:
                        _raws.append("")
                _cleaned, _rep = _wp._clean_html_fragments(
                    _raws, source=path, apply=True)
                _promo_map = {id(it): c for it, c in zip(docs, _cleaned)}
                _save_promo_meta(path, meta, _rep)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:epub_promo")

        def _render_all(img_ocr=None):
            counter = [0]
            has_text = False
            # 逐个 spine 文件就地渲染，并记下它在正文中的起始字符位置：
            # EPUB 目录（nav / NCX）是按文件+锚点跳转的，靠这份对照表换算成插入点。
            for it in docs:
                name = (it.get_name() or "").lstrip("./").lower()
                content = _promo_map.get(id(it))
                if content is None:
                    try:
                        content = it.get_content()
                    except Exception:
                        continue
                if faithful:
                    # 统一走原书排版：保留标题层级、对齐、缩进、粗斜体与插图原位
                    builder.mark("spine", name)
                    before = meta["chars"]
                    _render_html_faithful(builder, content, lookup, meta, counter,
                                          css_text, img_ocr=img_ocr)
                    if meta["chars"] > before:
                        has_text = True
                    continue
                try:
                    parts = _split_html(content, lookup, counter)
                except Exception:
                    continue
                if not parts:
                    continue
                builder.mark("spine", name)
                for kind, val in parts:
                    if kind == "text":
                        if str(val).strip():
                            has_text = True
                        builder.text(val)
                        meta["chars"] += len(val)
                    else:
                        if img_ocr is not None:
                            try:
                                _t = img_ocr(val)
                            except Exception as _e:
                                _diag.swallow(_e, "moxiang_reader_core.py:img_ocr2")
                                _t = ""
                            if _t and _t.strip():
                                has_text = True
                                builder.text(_t)
                                meta["chars"] += len(_t)
                        n_before = len(builder.parts)
                        builder.image(val)
                        if len(builder.parts) > n_before:
                            meta["images"] += 1
            return has_text

        snap = builder.snapshot()
        chars0 = meta["chars"]
        images0 = meta["images"]
        # 探测阶段先缓冲结构化回调：纯图片书要回滚重渲染，第一次的插图
        # 事件不能泄漏到网页阅读页（否则同一张插图会被推两次）。
        _real_block = builder.on_block
        _buf = []
        if _real_block:
            builder.on_block = lambda k, d, e: _buf.append((k, d, e))
        _replayed = False
        try:
            has_text = _render_all()
            # 没有文字层、但确实渲染出了插图：纯图片转制的书。回滚刚才只含
            # 插图的渲染，复用 PDF 扫描页的本地 OCR 方案按原图顺序重新出
            # 文字 + 保留插图。
            if (not has_text and allow_ocr and meta["images"] > images0
                    and img_map):
                ocr_fn = _make_epub_image_ocr(say)
                if ocr_fn is not None:
                    if say:
                        try:
                            say("这本书是纯图片的，正在逐页识别文字，请稍等…", 0.1)
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_reader_core.py:ocr_hint")
                    builder.restore(snap)
                    meta["chars"] = chars0
                    meta["images"] = images0
                    builder.on_block = _real_block
                    has_text = _render_all(img_ocr=ocr_fn)
                    _replayed = True
                    if has_text:
                        meta["ocr_images"] = getattr(ocr_fn, "n_done", 0)
                        meta["warnings"].append(
                            "这本书没有文字层，已自动识别 %d 张插图中的文字" %
                            meta["ocr_images"])
        finally:
            builder.on_block = _real_block
        if not _replayed and _real_block:
            # 未回滚重渲染（正常文字书或引擎不可用）：探测阶段事件即最终结果
            for _k, _d, _e in _buf:
                try:
                    _real_block(_k, _d, _e)
                except Exception:
                    pass
        if not has_text:
            return False, "EPUB 中没有可读取的正文"
        meta["spine_offsets"] = list(builder.marks.get("spine") or [])
        meta["spine_offsets_web"] = list(builder.marks_web.get("spine") or [])
        return True, None
    except Exception as e:
        return False, "EPUB 解析失败：%s" % e


# ---------------------------------------------------------------------------
# 内容解析：返回 (rtf 文本, 元信息 dict) 或 (None, 错误说明)
# ---------------------------------------------------------------------------
def probe_format_error(path, ext):
    """打开文件前先看魔数，识别「损坏 / DRM 加密」并给出中文人话提示。

    DRM 加密的文件（Kindle 商店 AZW3、Adobe EPUB/PDF 等）内部数据被加密，
    扩展名虽对，文件头却不是标准格式；任何软件都无法直接读取正文。与其让
    用户看到空白页或英文异常，不如这里直接给出可操作的中文说明。
    返回中文提示字符串；格式正常或无法判定时返回 None（继续正常解析）。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(64)
    except Exception:
        return None
    if len(head) < 4:
        return "这个文件是空的或已损坏，无法打开。"
    ok = False
    if ext in (".pdf",):
        ok = head[:4] == b"%PDF"
    elif ext in (".epub",):
        ok = head[:2] == b"PK"          # EPUB 本质是 ZIP
    elif ext in (".mobi", ".azw", ".azw3", ".prc"):
        # MOBI/AZW3：头部偏移 60 处是 "MOBI"/"BOOKMOBI"
        ok = (b"MOBI" in head or b"BOOKMOBI" in head
              or head[:3] in (b"MOB", b"BOO"))
        # 有些 Palm 头前 4 字节即标识，放宽：只要能找到 MOBI 字样即认为正常
        if not ok:
            try:
                with open(path, "rb") as f:
                    ok = b"MOBI" in f.read(4096)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:839")
    else:
        return None                      # 其它格式交给原解析器判断
    if ok:
        return None
    return (
        "打不开这本书：文件可能已损坏，或者带有 DRM 加密保护。\n"
        "带 DRM 的电子书（如 Kindle 商店购买的 AZW3/MOBI、Adobe 加密的"
        " EPUB/PDF、借阅平台下载的加密书）内部是加密的，本软件不支持打开"
        "或转换 DRM 文件，任何阅读软件也无法直接读取。\n"
        "请在书的来源平台按正规方式去除 DRM，或换一份未加密的副本再打开。"
    )


def load_document(path, progress=None, font_size=24, on_text=None,
                  repair_garbled=True, ocr_page_limit=0, should_stop=None,
                  faithful=True, page_mode=False, page_rows=0, page_cols=0,
                  threads=None, workers=None, use_dml=False, on_block=None,
                  on_preview=None, web_promo_clean=False):
    """on_text(str)：可选，解析过程中逐段回调纯文本，用于「边识别边读」增量显示。
    on_preview(str)：可选，转换前推送的「开头预览」纯文本（MOBI 等），不进正文。
    on_block(kind, data, extra)：可选，按原顺序回调文字片段与插图字节（网页阅读用）。
    后台线程调用，实现方需自行做线程同步；最终仍返回完整 RTF（含插图）。

    repair_garbled：自动检测损坏的老式中文 PDF 文字层并改用 OCR 重新识别。
    ocr_page_limit：单次最多 OCR 的页数，0 = 不限（整本）。
    should_stop：可选回调，返回 True 时提前结束识别并保留已产出内容。
    faithful：保留原书排版（标题层级、对齐、缩进、粗斜体、插图原位）。
              1.4.7 起统一走这条路径，旧的纯文本流显示已移除；参数仅为兼容。
    page_mode / page_rows / page_cols：书页翻页（视觉分页）。只在正文里插入
              页界分隔行与左右留白，整篇文字仍连续存放在控件里，读屏不受影响。
    """
    faithful = True
    path = str(path)
    ext = os.path.splitext(path)[1].lower()
    b = RtfBuilder(title=Path(path).stem, font_size=font_size, on_text=on_text,
                   page_mode=page_mode, page_rows=page_rows, page_cols=page_cols,
                   on_block=on_block, on_preview=on_preview)
    meta = {"path": path, "ext": ext, "pages": 0, "chars": 0,
            "images": 0, "mode": "", "warnings": [], "page_marks": []}


    # DRM / 损坏文件：先给人话提示，不让用户对着空白页或英文异常发懵。
    fmt_err = probe_format_error(path, ext)
    if fmt_err:
        meta["error"] = fmt_err
        meta["error_kind"] = "drm_or_corrupt"
        return None, meta

    def say(msg, ratio=None):
        if progress:
            try:
                progress(msg, ratio)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:890")

    try:
        if ext == ".pdf":
            ok = _load_pdf(path, b, meta, say, font_size,
                           repair_garbled=repair_garbled,
                           ocr_page_limit=ocr_page_limit,
                           should_stop=should_stop,
                           threads=threads, use_dml=use_dml)
            if not ok:
                return None, meta.get("error", "PDF 解析失败")
        elif ext == ".txt":
            text, err = core.read_txt(path)
            if text is None:
                return None, err or "TXT 读取失败"
            if web_promo_clean:
                import moxiang_web_promo as _wp
                text, _rep = _wp.clean_text(text, source=path, apply=True)
                _save_promo_meta(path, meta, _rep)
            b.heading(Path(path).name)
            # 百万字级的网络小说：直接产出与 RTF 逐字一致的纯文本，
            # 不再构造几十 MB、最终根本不会灌进 RichEdit 的 RTF 段落。
            if len(text) >= PLAIN_TEXT_TXT_LIMIT:
                b.rtf_skipped = True
            b.text(text)
            meta["mode"] = "text"
            meta["chars"] = len(text)
        elif ext in getattr(core, "IMAGE_INPUT_EXTS", ()):
            # 单张图片：本地 OCR 识别文字（模糊/手写图自动增强后再识别），
            # 结果作为可朗读正文，读者可继续用「文件→导出为」导出任意格式。
            say("正在识别图片文字…", 0.05)
            import moxiang_reader_data as rdata
            text = rdata.ocr_edit_get_page(path, 0)
            els = None
            if text is None:
                # 拍的书页照片里若有插图：从原图裁出、按原位置与文字一起
                # 放进 RTF；「导出为」经 rtf_to_elements 原样带回导出文稿。
                text, err, els = core.read_image(path, with_elements=True)
                if text:
                    # 与扫描版 PDF 识别同一套成书校对（词库 + 繁体回转）
                    text, _nfix = core.fix_text_block(text)
            else:
                err = ""
            # 图片一律不写文件名标题：Ctrl+O 多选、拖拽、Ctrl+V 粘贴、
            # 单张打开、网页端打开全部汇到这里，正文只放识别文字。
            # 用户 2026-12-24 明确要求「不管通过怎么样的方式进来的图片，
            # 都不要带有图片的标题」，所以这里不能调用 b.heading(文件名)。
            fig_els = els if els and any(k == "img" for k, _ in els) else None
            if fig_els:
                # 拍的书页里检测到彩色插图：按识别时的纵坐标把插图与文字行
                # 一起灌进正文（与 PDF 扫描页同一套图文元素流口径），书页上
                # 原有的插图在正文与导出文稿里都回到原位；没有插图的普通
                # 照片仍是纯文字正文，零变化、读屏不受影响。
                _feed_elements(b, fig_els, {}, meta)
            elif text:
                b.text(text)
            # 书页照片里的插图按原位置收进 meta：阅读器「导出为」把它交给
            # 成书引擎内嵌原图；正文 RichEdit 只放文字，读屏与编辑不受影响。
            meta["image_elements"] = list(fig_els or [])
            meta["images"] = sum(1 for k, _ in (fig_els or []) if k == "img")
            meta["mode"] = "image-ocr"
            meta["chars"] = len(text or "")
            if err:
                meta["warning"] = err
                say(err, 1.0)
        elif ext == ".epub":
            b.heading(Path(path).name)
            ok, err = _load_epub(path, b, meta, faithful=faithful, say=say,
                                 web_promo_clean=web_promo_clean)
            if not ok:
                # 回退：至少保证文字能读
                b2 = RtfBuilder(title=Path(path).stem, font_size=font_size,
                                page_mode=page_mode, page_rows=page_rows,
                                page_cols=page_cols, on_block=on_block)
                b2.heading(Path(path).name)
                text, terr = core.read_epub_text(path)
                if text is None:
                    return None, terr or err or "EPUB 读取失败"
                b2.text(text)
                b = b2
                meta["chars"] = len(text)
                meta["images"] = 0
                meta["mode"] = "epub-text"
                meta["warnings"].append(err or "插图不可用")
            else:
                meta["mode"] = "epub"
        elif ext in (".html", ".htm", ".xhtml"):
            data, err = core.read_html(path)
            if web_promo_clean:
                import moxiang_web_promo as _wp
                if isinstance(data, dict):
                    data, _rep = _wp.clean_html_data(data, source=path, apply=True)
                elif isinstance(data, str):
                    data, _rep = _wp.clean_text(data, source=path, apply=True)
                else:
                    _rep = None
                _save_promo_meta(path, meta, _rep)
            b.heading(Path(path).name)
            if isinstance(data, dict):
                imgs = dict(data.get("images") or [])

                def _lk(src, d=imgs):
                    return d.get(src) or d.get(os.path.basename(str(src)))

                levels = list(data.get("chapter_levels") or [])
                chapters = list(data.get("chapters") or [])

                def _render_html_all(img_ocr=None):
                    counter = [0]
                    for _ci, (_title, frag) in enumerate(chapters):
                        # 章首标题作为结构化目录信号给网页阅读页；桌面端不传
                        # on_block 时零开销，正文与解析规则完全不变。
                        if getattr(b, "on_block", None) and _title:
                            try:
                                b.on_block("hnext", str(_title),
                                           max(1, min(3, int(levels[_ci] or 1)))
                                           if _ci < len(levels) else 1)
                            except Exception:
                                pass
                        if faithful:
                            _render_html_faithful(b, frag, _lk, meta, counter,
                                                  img_ocr=img_ocr)
                        else:
                            _render_html(b, frag, _lk, meta, counter)

                snap = b.snapshot()
                chars0 = meta["chars"]
                images0 = meta["images"]
                _real_block = b.on_block
                _buf = []
                # 探测阶段先缓冲结构化回调：若判定为纯图片书要回滚重渲染，
                # 第一次的文字/插图事件不能泄漏到网页阅读页（否则插图翻倍）。
                if _real_block:
                    b.on_block = lambda k, d, e: _buf.append((k, d, e))
                _replayed = False
                try:
                    _render_html_all()
                    # 纯图片网页/HTML 书：只有 <img> 没有文字层。与 EPUB 完全
                    # 同一套本地 OCR 口径按原图顺序出文字，原有插图原位保留。
                    if (meta["chars"] == chars0 and meta["images"] > images0
                            and imgs):
                        ocr_fn = _make_epub_image_ocr(say)
                        if ocr_fn is not None:
                            if say:
                                try:
                                    say("这本书是纯图片的，正在逐页识别文字，请稍等…",
                                        0.1)
                                except Exception as _e:
                                    _diag.swallow(
                                        _e, "moxiang_reader_core.py:html_ocr_hint")
                            b.restore(snap)
                            meta["chars"] = chars0
                            meta["images"] = images0
                            b.on_block = _real_block
                            _render_html_all(img_ocr=ocr_fn)
                            _replayed = True
                            if meta["chars"] > chars0:
                                meta["ocr_images"] = getattr(ocr_fn, "n_done", 0)
                                meta["warnings"].append(
                                    "这本书没有文字层，已自动识别 %d 张插图中的文字"
                                    % meta["ocr_images"])
                finally:
                    b.on_block = _real_block
                if not _replayed and _real_block:
                    # 未回滚重渲染：探测阶段的事件就是最终结果，按原顺序补发
                    for _k, _d, _e in _buf:
                        try:
                            _real_block(_k, _d, _e)
                        except Exception:
                            pass
                meta["mode"] = "html"
                if meta["chars"] == 0:
                    return None, err or "HTML 中没有可提取的正文"
            elif isinstance(data, str):
                b.text(data)
                meta["chars"] = len(data)
                meta["mode"] = "html"
            else:
                return None, err or "HTML 读取失败"
        elif ext in getattr(core, "WPS_INPUT_EXTS", (".wps", ".wpt")):
            # WPS 文字文档：与转换工坊同一个模块判内核、同一套后续流程，
            # 读出来的顺序与排版和转换工坊导出的完全一致。
            import shutil
            import tempfile
            import moxiang_wps as WPS
            wps_tmp = tempfile.mkdtemp(prefix="moxiang_wps_read_")
            try:
                doc, note, werr = WPS.to_docx(path, wps_tmp, say)
                if not doc:
                    return None, werr or "这个 .wps 读不出来"
                meta["warnings"].append("源文件是 WPS 文档：%s" % note)
                say("读取 WPS 文档...", 0.1)
                ok = _load_via_calibre(doc, b, meta, say, font_size, faithful,
                                       title=Path(path).name)
                if not ok:
                    return None, meta.get("error") or "WPS 文档读取失败"
            finally:
                shutil.rmtree(wps_tmp, ignore_errors=True)
        else:
            # Calibre 系列：先转 EPUB 再按图文解析
            ok = _load_via_calibre(path, b, meta, say, font_size, faithful)
            if not ok:
                return None, meta.get("error", "该格式读取失败")

        rtf = b.build()
        meta["page_marks"] = list(b.page_marks)
        meta["page_count"] = b.page_no if b.page_mode else 0
        # 超大文档（RTF 超过 8MB，约 100 万字以上）附带纯文本：阅读器改用它直接
        # 灌进 RichEdit。RichEdit 解析这种体量的 \uNNNN 转义要几分钟，主线程被
        # 占满就成了「打开电子书卡死」。普通书不附带，省内存、保留排版和插图。
        if len(rtf) >= PLAIN_TEXT_RTF_LIMIT or b.rtf_skipped:
            meta["plain_text"] = b.plain_text()
        return rtf, meta
    except Exception as e:
        return None, "%s\n%s" % (e, traceback.format_exc(limit=3))


def _feed_elements(builder, elements, images, meta, recs=None, emit=True):
    """把 [("text",..),("img",key/(key,png)/(x0,y0,x1,y1,key)),...] 按顺序灌入 RTF。

    recs：可选列表，传入时同步收集「可序列化的页面内容记录」
    （["t", 文本] / ["i", base64图片, 宽, 高]），供 OCR 识别缓存落盘。
    emit：False 时只收集 recs 与计数、不向 builder 发射（用于先收集再按
    编辑覆盖决定显示内容的场景）。
    """
    for el in elements:
        # layout_order_lines 在未传 images 时，return_elements=True 仍返回纯字符串
        if isinstance(el, str):
            if emit:
                builder.text(el)
            meta["chars"] += len(el)
            if recs is not None:
                recs.append(["t", str(el)])
            continue
        if not isinstance(el, (tuple, list)) or len(el) < 2:
            continue
        kind, val = el[0], el[1]
        if kind == "text":
            if emit:
                builder.text(val)
            meta["chars"] += len(str(val))
            if recs is not None:
                recs.append(["t", str(val)])
        elif kind == "img":
            png = None
            width = height = None
            if isinstance(val, tuple) and len(val) == 2 and isinstance(val[1], (bytes, bytearray)):
                png = val[1]
            elif isinstance(val, (bytes, bytearray)):
                png = val
            elif isinstance(val, str):
                png = images.get(val)
            elif isinstance(val, tuple) and len(val) >= 5:
                # (x0, y0, x1, y1, key) —— 来自 layout_order_lines 的 images
                key = val[4]
                png = images.get(key)
                try:
                    width = int(val[2] - val[0])
                    height = int(val[3] - val[1])
                except Exception:
                    pass
            if png:
                if emit:
                    n_before = len(builder.parts)
                    builder.image(png, width, height)
                    if len(builder.parts) > n_before:
                        meta["images"] += 1
                        if recs is not None:
                            try:
                                recs.append(["i", base64.b64encode(bytes(png)).decode("ascii"),
                                             width, height])
                            except Exception:
                                pass
                else:
                    # 只收集 recs 不发射；插图计数由随后 _replay_page 真正
                    # 写入 builder 时统计，否则同一页会被重复计一次。
                    if recs is not None:
                        try:
                            recs.append(["i", base64.b64encode(bytes(png)).decode("ascii"),
                                         width, height])
                        except Exception:
                            pass


def _recs_text(recs):
    """一页内容记录里的纯文字（只取 t 记录）。"""
    return "\n".join(str(r[1]) for r in (recs or [])
                     if isinstance(r, (list, tuple)) and len(r) > 1
                     and r[0] == "t")


def _update_book_trad(state, text):
    """累计识别原文，判断整本书是不是繁体书（只升不降，判定后不再重复）。

    逐页单独判定时，短页/目录页样本不足会回落成不回转，同一本书里就会
    有的页繁体、有的页简繁混杂；这里用累计样本做整本判定，判定为繁体书
    后后续页一律强制回转（简体书样本比例不足，永远不判为繁体书）。
    """
    if state is None or state.get("is_trad") or not text:
        return
    room = 20000 - len(state.get("sample", ""))
    if room > 0:
        state["sample"] = state.get("sample", "") + text[:room]
    try:
        import moxiang_lexicon as LX
        _t, _n, is_trad = LX.restore_traditional(state.get("sample", ""))
        if is_trad:
            state["is_trad"] = True
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:1129")


def _replay_page(b, recs, meta, force_trad=False, fix=True):
    """把缓存保存的一页内容记录重放进 RTF 构建器（按当前字号重新排版）。

    builder.text / builder.image 内部会照常触发 on_text 增量回调，
    因此重放缓存页时「边识别边读」预览同样立即生效。
    fix：识别原文按统一成书校对口径（词库形近字 + 繁体回转）再显示，
    与转换工坊输出、阅读器导出保持同一份文字；用户手动编辑过的页传
    fix=False，尊重用户改字。缓存里的 recs 仍保存引擎原文，不改写缓存。
    """
    for r in recs:
        try:
            if r[0] == "t":
                txt = str(r[1])
                if fix:
                    if force_trad:
                        txt, _n = core.fix_text_block(txt, force_trad=True)
                    else:
                        txt, _n = core.fix_text_block(txt)
                b.text(txt)
                meta["chars"] += len(txt)
            elif r[0] == "i":
                png = base64.b64decode(r[1])
                n_before = len(b.parts)
                b.image(png, r[2] or None, r[3] or None)
                if len(b.parts) > n_before:
                    meta["images"] += 1
        except Exception:
            continue


def _apply_ocr_edit(recs, edit_text):
    """把某页的 recs 按用户编辑后的整页文本替换。

    recs 为 [["t", 文本], ["i", 图片, 宽, 高], ...]；编辑后该页的纯文本
    由 edit_text 完全替代：先放编辑后文本（作为一个文字记录），再保留原有
    插图（图片不动，只换文字）。返回新 recs。
    """
    if edit_text is None:
        return recs
    new_recs = []
    if str(edit_text):
        new_recs.append(["t", str(edit_text)])
    for r in recs:
        try:
            if r and r[0] == "i":
                new_recs.append(list(r))
        except Exception:
            continue
    return new_recs


# 老式中文 PDF（Adobe PageMaker 6.5C + Acrobat PDFWriter 5.0 等，常见于
# 1990 年代期刊合订本）的典型缺陷：汉字字形被塞进 /exclam、/quotedbl 等
# 拉丁字形槽位，字体只有 /Differences 没有 ToUnicode CMap。于是 get_text()
# 抽出的是一串 !"#$%&'() 之类的符号 —— 文字层的 Unicode 映射已永久丢失，
# PDF 内部没有任何信息可以还原，只能按页面图像重新 OCR 识别。
# 这类文件的页面图像本身是清晰的，PP-OCRv6 识别质量接近原文。
# ---------------------------------------------------------------------------
# PDF 文字层页：文字 + 插图一起按原版面位置输出
# ---------------------------------------------------------------------------
_PDF_IMG_MIN_PT = 24.0     # 小于这个尺寸（pt）的多半是项目符号/装饰线/小图标


def _pdf_xref_to_bytes(doc, xref):
    """取出 PDF 里一张图片的原始字节，尽量不重编码（保清晰、体积小）。"""
    try:
        info = doc.extract_image(int(xref))
    except Exception:
        info = None
    if info:
        data = info.get("image")
        ext = str(info.get("ext") or "").lower()
        if data:
            if ext in ("png", "jpeg", "jpg"):
                return bytes(data)
            # JPX/BMP/GIF/TIFF 等：转成 PNG，EPUB 与 RichEdit 都认
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(bytes(data)))
                out = io.BytesIO()
                if im.mode not in ("RGB", "RGBA", "L"):
                    im = im.convert("RGB")
                im.save(out, "PNG")
                return out.getvalue()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:1249")
    try:
        import fitz
        pix = fitz.Pixmap(doc, int(xref))
        if pix.n - pix.alpha >= 4:      # CMYK 等需要转色彩空间
            pix = fitz.Pixmap(fitz.csRGB, pix)
        return pix.tobytes("png")
    except Exception:
        return None


def _pdf_text_page_images(doc, page):
    """文字层页上的位图插图：[(bbox, bytes), ...]，过滤装饰图与整页背景。

    此前文字层页只取 get_text()，页面上的插图完全没有进入正文，
    所以「导出为 EPUB」时图片位置全是空的。这里按 bbox 取回原图，
    交给 layout_order_lines 与文字一起排序，做到图在原位。
    """
    out = []
    try:
        infos = page.get_image_info(xrefs=True)
    except Exception:
        return out
    try:
        pw = float(page.rect.width) or 1.0
        ph = float(page.rect.height) or 1.0
    except Exception:
        return out
    area = pw * ph
    cache = {}
    for info in infos or []:
        try:
            x0, y0, x1, y1 = [float(v) for v in info.get("bbox")]
        except Exception:
            continue
        w, h = abs(x1 - x0), abs(y1 - y0)
        if w < _PDF_IMG_MIN_PT or h < _PDF_IMG_MIN_PT:
            continue                       # 小图标、项目符号、装饰线
        if w * h >= area * 0.9:
            continue                       # 整页背景图：那是扫描件本身，不是插图
        if h < 60 and (y1 <= ph * 0.08 or y0 >= ph * 0.92):
            continue                       # 页眉页脚的窄横幅
        try:
            xref = int(info.get("xref") or 0)
        except Exception:
            xref = 0
        data = None
        if xref:
            if xref in cache:
                data = cache[xref]
            else:
                data = _pdf_xref_to_bytes(doc, xref)
                cache[xref] = data
        if data:
            out.append(((x0, y0, x1, y1), data))
    return out


def _pdf_text_page_elements(doc, page):
    """文字层页 -> (elements, {key: bytes}, 纯文本)。

    elements 形如 [("text", 文本), ("img", (x0,y0,x1,y1,key)), ...]，
    与扫描页走同一套 RTF / EPUB 输出路径，插图因此能留在原位置。
    """
    items = []
    try:
        blocks = page.get_text("blocks")
    except Exception:
        blocks = []
    for blk in blocks:
        try:
            if len(blk) >= 7 and int(blk[6]) != 0:
                continue               # 图片块（默认不输出，稳妥跳过）
            t = str(blk[4] or "").strip()
            if not t:
                continue
            items.append((blk[0], blk[1], blk[2], blk[3], t))
        except Exception:
            continue
    images = _pdf_text_page_images(doc, page)
    imgs, deco = {}, []
    for j, (box, data) in enumerate(images):
        key = "tp%d" % j
        imgs[key] = data
        deco.append(tuple(box) + (key,))
    if not items and not deco:
        return [], {}, ""
    try:
        tables = core.detect_page_tables(page)
    except Exception:
        tables = None
    try:
        els = core.layout_order_lines(
            items, width=page.rect.width, images=deco or None,
            tables=tables, return_elements=True)
    except Exception:
        els = [("text", ln[4]) for ln in sorted(items, key=lambda l: (l[1], l[0]))]
        els += [("img", d) for d in deco]
    text = "\n".join(str(e[1]) for e in els
                     if isinstance(e, (tuple, list)) and e[0] == "text")
    return els, imgs, text


def ocr_full_text_pages(path, pages=None, repair_garbled=True):
    """读某本扫描版书的 OCR 识别结果，按页返回文本（应用用户编辑覆盖）。

    供「编辑识别文字」对话框使用：每页文本 = 该页所有文字记录拼接；
    若该页有用户编辑覆盖，用编辑后文本替代。未编辑的页与屏幕显示一致，
    过统一成书校对（词库形近字 + 繁体回转，整本判定）。
    返回 {页码: 文本}。
    无缓存 / 未识别则返回空 dict。
    """
    import moxiang_reader_data as rdata
    path = str(path)
    try:
        if pages is None:
            import fitz
            _d = fitz.open(path)
            pages = len(_d)
            _d.close()
    except Exception:
        return {}
    try:
        d, idx = rdata.ocr_cache_load_index(path, int(pages), bool(repair_garbled))
        if idx is None:
            return {}
        done = int(idx.get("done", 0) or 0)
        raw = {}
        edited = set()
        for i in range(min(done, int(pages))):
            recs = rdata.ocr_cache_load_page(d, i)
            if not recs:
                continue
            txt = _recs_text(recs)
            try:
                edit_t = rdata.ocr_edit_get_page(path, i)
                if edit_t is not None:
                    txt = str(edit_t)
                    edited.add(i)
            except Exception:
                pass
            if txt:
                raw[i] = txt
        state = {"sample": "", "is_trad": False}
        for i in sorted(raw):
            if i not in edited:
                _update_book_trad(state, raw[i])
        out = {}
        for i, txt in raw.items():
            if i in edited:
                out[i] = txt
            else:
                out[i] = core.fix_text_block(
                    txt, force_trad=state["is_trad"])[0]
        return out
    except Exception:
        return {}


def _load_ocr_engine_quietly(threads=None, use_dml=False):
    """首次建 DirectML 会话时把后台解析线程临时降到 BELOW_NORMAL 优先级。

    GPU 引擎首次加载会连着创建 det/cls/rec 的 ORT 会话并把模型搬进显存，
    约 5 秒的系统级瞬时争用会让读屏 watchdog 触发 freeze recovery。加载
    期间降低本线程优先级，把 CPU 时间片让给读屏与界面线程；加载完立刻
    恢复，不影响后续每页识别速度。probe=False 省掉额外的空白图预热推理，
    会话在第一页真实识别时随识别一起建立，少一次资源峰值叠加。
    非 Windows 或降权失败时原样加载，绝不因优化改变识别结果。
    """
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentThread.restype = wintypes.HANDLE
        k32.GetThreadPriority.argtypes = [wintypes.HANDLE]
        k32.GetThreadPriority.restype = ctypes.c_int
        k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k32.SetThreadPriority.restype = wintypes.BOOL
        BELOW_NORMAL = -1
        cur = k32.GetCurrentThread()
        # 后台解析线程整个识别期间本来就是 BELOW_NORMAL，这里必须恢复成
        # 进入前的优先级，不能写死 NORMAL 把整段识别的降级抵消掉。
        old_pri = k32.GetThreadPriority(cur)
        ok = k32.SetThreadPriority(cur, BELOW_NORMAL)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:ocr_engine_quietly")
        return core.load_ocr_engine(threads, use_dml, probe=False)
    try:
        return core.load_ocr_engine(threads, use_dml, probe=False)
    finally:
        if ok:
            k32.SetThreadPriority(cur, old_pri)


def _load_pdf(path, b, meta, say, font_size,
              repair_garbled=True, ocr_page_limit=0, should_stop=None,
              threads=None, use_dml=False):
    try:
        import fitz
    except Exception as e:
        meta["error"] = "缺少 PyMuPDF：%s" % e
        return False
    doc = fitz.open(path)
    pages = len(doc)
    meta["pages"] = pages

    # 逐页判断：有足够文字层的页直接提取（不漏字），扫描页走 OCR。
    # 关键修复：不能用 pdf_has_text_layer 抽样前几页就整体判定，
    # 否则"混合 PDF"（部分页有文字层、部分是图片）会整本漏掉图片页文字。
    TEXT_THRESHOLD = 50  # 单页文字层字符数阈值
    page_kind = []       # 每页: "text" 或 "ocr"
    ocr_pages = 0
    garbled_pages = 0
    for i in range(pages):
        raw = doc[i].get_text().strip()
        bad = bool(repair_garbled and pdf_text_is_garbled(raw))
        if bad:
            garbled_pages += 1
        kind = "text" if (len(raw) >= TEXT_THRESHOLD and not bad) else "ocr"
        page_kind.append(kind)
        if kind == "ocr":
            ocr_pages += 1

    if ocr_pages == 0:
        meta["mode"] = "text-layer"
    elif ocr_pages == pages:
        meta["mode"] = "ocr"
    else:
        meta["mode"] = "mixed（%d 文字页 + %d 识别页）" % (pages - ocr_pages, ocr_pages)
    if garbled_pages:
        meta["mode"] += "｜已修复 %d 页乱码文字层" % garbled_pages
        meta["warnings"].append(
            "检测到 %d 页损坏的中文文字层（老式 PDF 自定义字体编码，无 Unicode 映射），"
            "已自动改用 OCR 从页面图像重新识别。" % garbled_pages)

    b.heading(Path(path).name)
    # 3.6.17：页数/识别模式、乱码文字层修复提示、中断/限页说明属于界面提示，
    # 只放进 meta（状态栏 desc 播报），绝不写进正文——否则「导出为」/TXT 导出
    # 会把提示带到正文开头（用户实测在导出文件原 PDF 内容前看到
    # 「共 N 页｜…已修复 N 页乱码文字层」等字样）。
    if garbled_pages:
        meta["warnings"].append(
            "本书文字层损坏，正在后台逐页重新识别；前面的内容会随识别进度立即"
            "出现在正文，可直接开始阅读；识别进度自动保存，中途退出后下次打开"
            "将自动从断点续读；如需中断，按 Alt 打开「视图」菜单选择「停止后台识别」。")

    # ---- OCR 识别缓存（断点续读）----
    # 只有含扫描页/乱码页的书才启用；纯文字层 PDF 提取是毫秒级，无需缓存。
    # 缓存按「路径+大小+修改时间」哈希定位，文件被替换或修改后自动失效。
    rdata = None
    cache_dir = None
    cache_done = 0        # 缓存连续覆盖到的页号边界（0..cache_done-1 的识别页均已缓存）
    cache_restored = 0    # 本次实际从缓存恢复的页数
    if ocr_pages:
        import moxiang_reader_data as rdata
        cache_dir, cache_idx = rdata.ocr_cache_load_index(path, pages, repair_garbled)
        if cache_idx is not None:
            cache_done = int(cache_idx.get("done", 0))
            # 只信任连续前缀：碰到缺失的识别页文件即截断（有效部分保留）
            for i in range(min(cache_done, pages)):
                if page_kind[i] == "ocr" and not rdata.ocr_cache_page_path(cache_dir, i).exists():
                    cache_done = i
                    break
        if cache_done > 0:
            meta["mode"] += "｜断点续读：已缓存前 %d 页" % cache_done
        else:
            # 无可用缓存（首次打开或缓存失效）：清掉残留，本次重新积累
            rdata.ocr_cache_drop(path)
            cache_done = 0

    # 引擎懒加载：只有真的遇到需要 OCR 的页才创建 DirectML 会话。
    # 混合 PDF 前面的文字层页、断点续读的缓存页都不需要引擎，先让读屏
    # 读到已有文字；首次 GPU 初始化的瞬时争用也推迟到后台识别真正开始
    # 之后，且加载期间后台线程降级（见 _load_ocr_engine_quietly）。
    engine = version = None
    engine_pending = bool(ocr_pages)

    try:
        import numpy as np
        ocr_done = 0          # 本次新识别的页数（受 ocr_page_limit 限制，不含缓存恢复）
        saved_done = cache_done   # 已落盘的连续进度边界
        stopped = False
        limited = False
        trad_state = {"sample": "", "is_trad": False}   # 整本繁体书判定（见 _update_book_trad）
        for i in range(pages):
            # 大部头乱码书整本识别可能耗时很久，允许用户随时中断；
            # 已识别内容（含增量预览）与已识别页的缓存全部保留，下次打开续读。
            if should_stop and should_stop():
                stopped = True
                meta["notice"] = ("（已停止后台识别。已识别的内容与进度已保存，"
                                  "下次打开本书将从断点自动续读。）")
                break
            if page_kind[i] == "text":
                b.mark("page", i + 1)
                els, imgs, t = _pdf_text_page_elements(doc, doc[i])
                if imgs:
                    _feed_elements(b, els, imgs, meta)
                    meta["chars"] += len(t)
                else:
                    b.text(t)
                    meta["chars"] += len(t)
                say("提取文字层 第 %d/%d 页" % (i + 1, pages), (i + 1) / float(pages))
            else:
                # 优先使用缓存：该页此前已识别过（关窗口 / Ctrl+Q 保留的进度）
                if i < cache_done and rdata is not None:
                    recs = rdata.ocr_cache_load_page(cache_dir, i)
                    if recs is not None:
                        b.mark("page", i + 1)
                        _update_book_trad(trad_state, _recs_text(recs))
                        _replay_page(b, recs, meta,
                                     force_trad=trad_state["is_trad"])
                        cache_restored += 1
                        say("读取缓存 第 %d/%d 页" % (i + 1, pages),
                            (i + 1) / float(pages))
                        if i < pages - 1:
                            b.page_break()
                        continue
                if ocr_page_limit and ocr_done >= ocr_page_limit:
                    limited = True
                    meta["notice"] = (
                        "（已按设置识别 %d 页。全书共 %d 页；已识别部分已缓存，"
                        "下次打开将自动续读；如需识别整本，"
                        "请在「设置 → 阅读」把识别页数上限改为 0 后重新打开。）"
                        % (ocr_done, pages))
                    break
                if engine_pending:
                    loaded = _load_ocr_engine_quietly(threads, use_dml)
                    engine, version = (loaded if isinstance(loaded, tuple)
                                       else (loaded, None))
                    engine_pending = False
                    if engine is None:
                        doc.close()
                        meta["error"] = ("本书含 %d 个扫描页，但本地 OCR 引擎不可用"
                                         % ocr_pages)
                        return False
                    if version:
                        meta["mode"] += "｜OCR: " + str(version)
                # 300dpi：与转换工坊一致，形近字（圆/圈、竞/竟）少认错
                pix = doc[i].get_pixmap(dpi=300)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                if pix.n == 4:
                    img = img[:, :, :3]
                result = core.run_ocr_enhanced(engine, img)
                lines = core._ocr_result_to_lines(result)
                imgs = {}
                deco = []
                recs = []   # 同步收集本页内容记录（文字+插图），供缓存落盘
                try:
                    import moxiang_layout_pro as LAY
                except Exception:
                    LAY = None
                els = None
                if LAY is not None and lines:
                    # 同一套版面重建：跨页拼版先按中缝切左右两页，再按跨栏横条
                    # 切带、带内分栏、栏内合并自然段；竖排按列右→左。切块函数与
                    # 转换工坊共用，两个软件读同一页的结果必须一致。
                    page_els = []
                    for bl_lines, bl_img, _bl_cb, bl_w, bl_x0 in core._spread_blocks(
                            lines, img, None, pix.width, pix.height):
                        bl_gray = bl_img[:, :, 0] if getattr(bl_img, "ndim", 0) == 3 else bl_img
                        sub = LAY.build_page(bl_lines, bl_w, pix.height,
                                             gray=bl_gray, img_boxes=[],
                                             vertical=LAY.is_vertical_layout(bl_lines))
                        for _k, _v in sub:
                            if _k == "img" and bl_x0:
                                _v = (_v[0] + bl_x0, _v[1], _v[2] + bl_x0, _v[3])
                            page_els.append((_k, _v))
                    els = []
                    for kind, val in page_els:
                        if kind == "img":
                            jpg = core._crop_figure_jpeg(img, val)
                            if not jpg:
                                continue
                            key = "p%d_%d" % (i, len(imgs))
                            imgs[key] = jpg
                            els.append(("img", key))
                        elif kind == "table":
                            els.append(("text", "\n".join(str(x) for x in val)))
                        elif kind in ("p", "h"):
                            els.append(("text", str(val)))
                if els is None:
                    scale = pix.width / float(doc[i].rect.width or 1)
                    tables = core.detect_page_tables(doc[i], scale=scale, img=img)
                    boxes = core.detect_image_regions(img)
                    for j, box in enumerate(boxes):
                        key = "p%d_%d" % (i, j)
                        png = core.crop_image_region(img, box)
                        if png:
                            imgs[key] = png
                            deco.append(box + (key,))
                    els = core.layout_order_lines(
                        lines, width=pix.width, images=deco, tables=tables,
                        return_elements=True)
                b.mark("page", i + 1)
                # 先只收集本页 recs（文字+插图），不向 builder 发射；
                # 再按该页是否有用户编辑覆盖重放：有则显示编辑后文本+保留插图，
                # 没有则显示引擎识别原文。recs（引擎原文）照常写缓存落盘。
                _feed_elements(b, els, imgs, meta, recs=recs, emit=False)
                try:
                    edit_t = rdata.ocr_edit_get_page(path, i)
                except Exception:
                    edit_t = None
                _update_book_trad(trad_state, _recs_text(recs))
                if edit_t is not None:
                    _replay_page(b, _apply_ocr_edit(recs, edit_t), meta, fix=False)
                else:
                    _replay_page(b, recs, meta,
                                 force_trad=trad_state["is_trad"])
                ocr_done += 1
                # 每页识别完成立即落盘：中途退出（关窗口 / Ctrl+Q）也不丢进度
                if rdata is not None:
                    try:
                        rdata.ocr_cache_save_page(cache_dir, i, recs)
                        saved_done = i + 1
                        rdata.ocr_cache_save_index(
                            cache_dir, path, pages, repair_garbled, saved_done,
                            meta["mode"], meta["chars"], meta["images"])
                    except Exception:
                        pass
                say("%s 第 %d/%d 页（%s）" %
                    ("重新识别乱码页" if garbled_pages else "识别",
                     i + 1, pages, version or "OCR"),
                    (i + 1) / float(pages))
            if i < pages - 1:
                b.page_break()
        # 收尾写一次进度：完整跑完即全书；中断/受限则保留已落盘边界
        if rdata is not None:
            final_done = pages if (not stopped and not limited) else saved_done
            try:
                rdata.ocr_cache_save_index(
                    cache_dir, path, pages, repair_garbled, final_done,
                    meta["mode"], meta["chars"], meta["images"])
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:1636")
            if cache_restored and ocr_done == 0 and not stopped and not limited:
                meta["mode"] += "（全部来自识别缓存）"
        meta["page_offsets"] = b.marks.get("page") or []
        meta["page_offsets_web"] = b.marks_web.get("page") or []
        doc.close()
        say("读取完成，共 %d 页" % pages, 1.0)
        return True
    except Exception as e:
        doc.close()
        meta["error"] = "读取失败：%s" % e
        return False


# ---------------------------------------------------------------------------
# Calibre 转换结果缓存
#
# 阅读器每次打开 MOBI/AZW3/CHM 都要先转一遍 EPUB，几十 MB 的套装书要
# 跑几分钟。缓存按「规范化路径 + 源文件大小/修改时间 + 口径版本」定位，
# 同一本书第二次打开直接读缓存，源文件改了自动失效。转换出的 EPUB 同时
# 作为目录来源（moxiang_toc.read 的 toc_source_path），此前临时 EPUB 在
# 读取结束就被删掉，MOBI 的目录因此一直是空的。
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# MOBI/AZW/AZW3 开头文字快速预览
#
# MOBI 系格式要先经 Calibre 转成 EPUB，首次转换动辄几十秒到几分钟，期间
# 正文区一片空白，读屏用户只能干等。这里在本地直接解 PalmDB 记录表的前
# 若干条文本记录（PalmDOC 压缩或未压缩），清洗成纯文本先放进阅读区：
# 打开后约 0.1 秒就能读前文，转换完成后再由完整正文整体替换。
# HUFF/CDIC 压缩、DRM 加密、解析异常一律返回 None，照常等 Calibre 转换。
# ---------------------------------------------------------------------------
_MOBI_PREVIEW_EXTS = (".mobi", ".azw", ".azw3", ".prc")
_MOBI_PREVIEW_MAX = 20000


def _palmdoc_decompress(data):
    """PalmDOC（LZ77 变种）解压，MOBI 最常见压缩方式（compression=2）。"""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        c = data[i]
        i += 1
        if c == 0:
            out.append(0)
        elif c <= 8:
            out += data[i:i + c]
            i += c
        elif c <= 0x7F:
            out.append(c)
        elif c <= 0xBF:
            if i >= n:
                break
            pair = (c << 8) | data[i]
            i += 1
            dist = (pair >> 3) & 0x07FF
            length = (pair & 7) + 3
            if dist <= 0 or dist > len(out):
                continue
            for _ in range(length):
                out.append(out[-dist])
        else:
            out.append(0x20)
            out.append(c ^ 0x80)
    return bytes(out)


class _HuffCdic:
    """MOBI HUFF/CDIC 压缩解压器（仅用于开头预览；算法参照 Calibre 实现）。"""

    def __init__(self, huffs):
        import struct as _st
        self._st = _st
        self.q = _st.Struct(">Q").unpack_from
        self.dictionary = []
        self.dict1 = ()
        self.mincode = ()
        self.maxcode = ()
        self._load_huff(huffs[0])
        for c in huffs[1:]:
            self._load_cdic(c)

    def _load_huff(self, huff):
        _st = self._st
        if huff[0:8] != b"HUFF\x00\x00\x00\x18":
            raise ValueError("bad HUFF header")
        off1, off2 = _st.unpack_from(">LL", huff, 8)

        def unpack1(v):
            codelen, term, maxcode = v & 0x1F, v & 0x80, v >> 8
            if codelen == 0:
                raise ValueError("bad codelen")
            maxcode = ((maxcode + 1) << (32 - codelen)) - 1
            return codelen, term, maxcode
        self.dict1 = tuple(map(unpack1, _st.unpack_from(">256L", huff, off1)))
        dict2 = _st.unpack_from(">64L", huff, off2)
        self.mincode = tuple(v << (32 - cl)
                             for cl, v in enumerate((0,) + dict2[0::2]))
        self.maxcode = tuple(((v + 1) << (32 - cl)) - 1
                             for cl, v in enumerate((0,) + dict2[1::2]))

    def _load_cdic(self, cdic):
        _st = self._st
        if cdic[0:8] != b"CDIC\x00\x00\x00\x10":
            raise ValueError("bad CDIC header")
        phrases, bits = _st.unpack_from(">LL", cdic, 8)
        n = min(1 << bits, phrases - len(self.dictionary))
        h = _st.Struct(">H").unpack_from
        for off in _st.unpack_from(">%dH" % n, cdic, 16):
            (blen,) = h(cdic, 16 + off)
            self.dictionary.append(
                (cdic[18 + off:18 + off + (blen & 0x7FFF)], blen & 0x8000))

    def unpack(self, data):
        q = self.q
        bitsleft = len(data) * 8
        data += b"\x00\x00\x00\x00\x00\x00\x00\x00"
        pos = 0
        (x,) = q(data, pos)
        n = 32
        s = []
        while True:
            if n <= 0:
                pos += 4
                (x,) = q(data, pos)
                n += 32
            code = (x >> n) & 0xFFFFFFFF
            codelen, term, maxcode = self.dict1[code >> 24]
            if not term:
                while code < self.mincode[codelen]:
                    codelen += 1
                maxcode = self.maxcode[codelen]
            n -= codelen
            bitsleft -= codelen
            if bitsleft < 0:
                break
            r = (maxcode - code) >> (32 - codelen)
            slice_, flag = self.dictionary[r]
            if not flag:
                self.dictionary[r] = None
                slice_ = self.unpack(slice_)
                self.dictionary[r] = (slice_, 1)
            s.append(slice_)
        return b"".join(s)


def _mobi_html_to_text(raw):
    """MOBI 内嵌 HTML 片段粗清洗成可朗读纯文本（预览用，不追求逐字还原）。"""
    import re as _re
    import html as _html
    s = raw
    s = _re.sub(r"(?is)<(script|style|head|title)[^>]*>.*?</\1\s*>", " ", s)
    s = _re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = _re.sub(r"(?i)<mbp:pagebreak[^>]*>", "\n", s)
    s = _re.sub(r"(?i)</(p|div|h[1-6]|li|tr|blockquote|section|article|table)[^>]*>",
                "\n", s)
    s = _re.sub(r"(?i)<(p|div|h[1-6]|li|tr|blockquote|section|article)[^>]*>", "\n", s)
    s = _re.sub(r"<[^>]+>", "", s)
    try:
        s = _html.unescape(s)
    except Exception:
        pass
    s = s.replace("\x00", "").replace("\xa0", " ").replace("\r", "\n")
    lines = []
    blank = 0
    for ln in s.split("\n"):
        ln = ln.replace("\t", " ").strip()
        if not ln:
            blank += 1
            if blank > 1 or not lines:
                continue
        else:
            blank = 0
        lines.append(ln)
    return "\n".join(lines).strip()


def _mobi_quick_text(path, max_chars=_MOBI_PREVIEW_MAX):
    """快速提取 MOBI/AZW/AZW3 开头文字（毫秒级）；不支持则返回 None。

    支持未压缩(1)、PalmDOC(2)、HUFF/CDIC(17480) 三种文本压缩；
    DRM 加密、未知压缩或任何解析异常都返回 None，照常等 Calibre 转换。
    """
    try:
        with open(str(path), "rb") as f:
            head = f.read(78)
            if len(head) < 78:
                return None
            num_records = int.from_bytes(head[76:78], "big")
            if num_records < 2:
                return None
            f.seek(78)
            tbl = f.read(num_records * 8)
            if len(tbl) < 16:
                return None
            offs = [int.from_bytes(tbl[i * 8:i * 8 + 4], "big")
                    for i in range(len(tbl) // 8)]
            f.seek(0, 2)
            fsize = f.tell()
            if offs[0] <= 0 or offs[0] >= fsize:
                return None
            f.seek(offs[0])
            end0 = offs[1] if len(offs) > 1 and offs[1] > offs[0] else fsize
            rec0 = f.read(min(end0 - offs[0], 65536))
            if len(rec0) < 32:
                return None
            compression = int.from_bytes(rec0[0:2], "big")
            text_len = int.from_bytes(rec0[4:8], "big")
            text_recs = int.from_bytes(rec0[8:10], "big")
            encryption = int.from_bytes(rec0[12:14], "big")
            if encryption != 0:
                return None             # 有 DRM，不预览
            huff = None
            if compression == 17480:
                # HUFF/CDIC：记录号直接取自记录 0 偏移 0x70 处的两个 DWORD
                if len(rec0) < 0x78:
                    return None
                h_off = int.from_bytes(rec0[0x70:0x74], "big")
                h_num = int.from_bytes(rec0[0x74:0x78], "big")
                if h_num < 1 or h_off < 1 or h_off >= len(offs):
                    return None
                huffs = []
                for hi in range(h_off, min(h_off + h_num, len(offs))):
                    a = offs[hi]
                    b_ = offs[hi + 1] if hi + 1 < len(offs) else fsize
                    if a <= 0 or b_ <= a or b_ - a > 4 * 1048576:
                        return None
                    f.seek(a)
                    huffs.append(f.read(b_ - a))
                if len(huffs) < 2:
                    return None
                huff = _HuffCdic(huffs)
            elif compression not in (1, 2):
                return None
            encoding = "utf-8"
            if len(rec0) >= 32 and rec0[16:20] == b"MOBI":
                code = int.from_bytes(rec0[28:32], "big")
                if code == 1252:
                    encoding = "cp1252"
            if text_recs <= 0 or text_recs > num_records - 1:
                text_recs = num_records - 1
            chunks = []
            total = 0
            last_idx = min(text_recs, len(offs) - 1)
            for idx in range(1, last_idx + 1):
                a = offs[idx]
                b_ = offs[idx + 1] if idx + 1 < len(offs) else fsize
                if a <= 0 or b_ <= a or a >= fsize:
                    break
                f.seek(a)
                raw = f.read(min(b_ - a, 65536))
                if not raw:
                    break
                if compression == 2:
                    raw = _palmdoc_decompress(raw)
                elif huff is not None:
                    raw = huff.unpack(raw)
                chunks.append(raw)
                total += len(raw)
                if (text_len and total >= text_len) or total >= max_chars * 4:
                    break
            if not chunks:
                return None
            data = b"".join(chunks)
            if text_len and len(data) > text_len:
                data = data[:text_len]
            txt = _mobi_html_to_text(data.decode(encoding, "ignore"))
            if not txt or len(txt) < 20:
                return None
            return txt[:max_chars]
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:mobi_quick_text")
        return None


_CONVERT_CACHE_VER = "v2"


def _convert_cache_paths(path):
    """返回 (已缓存的 EPUB 路径或 None, 本次应写入的目标路径或 None)。"""
    try:
        import hashlib
        import moxiang_reader_data as rdata
        st = os.stat(path)
        raw = "%s|%d|%d|%s" % (os.path.normcase(os.path.abspath(str(path))),
                                st.st_size, int(st.st_mtime), _CONVERT_CACHE_VER)
        key = hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:24]
        d = Path(rdata.DATA_DIR) / "convert_cache"
        d.mkdir(parents=True, exist_ok=True)
        ep = d / (key + ".epub")
        hit = str(ep) if ep.is_file() and ep.stat().st_size > 0 else None
        return hit, str(ep)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:cache_paths")
        return None, None


def _convert_cache_trim(target, keep=20):
    """只留最近用过的若干份，避免缓存无限占磁盘。"""
    try:
        d = Path(target).parent
        eps = sorted((p for p in d.glob("*.epub") if p.is_file()),
                     key=lambda p: p.stat().st_mtime, reverse=True)
        for p in eps[keep:]:
            try:
                p.unlink()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:cache_unlink")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_core.py:cache_trim")


def _load_via_calibre(path, b, meta, say, font_size, faithful=False, title=None):
    """MOBI/AZW3/CHM/DOC/DOCX/RTF/MHT 等：转 EPUB 再按图文解析。

    title：书内标题用的文件名。WPS 文档会先转成临时 .docx，读的虽然是临时
    文件，标题仍要用用户原来的文件名，不能把中转文件名显示出来。
    """
    import shutil
    import tempfile
    # Word 自动化兜底只适用于 Word 能真正打开的格式；MOBI/AZW3/CHM/DJVU 等
    # 喂给 Word 会弹出不可见的格式错误框并永久卡住，绝不能再走这条兜底。
    _WORD_EXTS = (".doc", ".docx", ".rtf", ".mht", ".odt", ".wps", ".wpt")
    _ext = Path(str(path)).suffix.lower()
    tmp = tempfile.mkdtemp(prefix="moxiang_reader_")
    try:
        epub_path = os.path.join(tmp, "converted.epub")
        hit, cache_dst = _convert_cache_paths(path)
        # 目录来源用持久的缓存 EPUB，不用会在 finally 里删掉的临时文件
        meta["toc_source_path"] = cache_dst or ""
        if hit:
            say("读取已缓存的转换结果…", 0.05)
            try:
                os.utime(hit, None)   # 记一次「最近使用」，清理时优先保留
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:cache_touch")
            out, err = hit, None
        else:
            # 首次转换耗时较长：先把本地解出的开头文字放进阅读区，
            # 让用户打开就能读前文，不必等 Calibre 转换全部跑完。
            if _ext in _MOBI_PREVIEW_EXTS:
                try:
                    _pv = _mobi_quick_text(path, _MOBI_PREVIEW_MAX)
                    if _pv:
                        b.preview(_pv)
                except Exception as _e:
                    _diag.swallow(_e,
                                  "moxiang_reader_core.py:mobi_quick_preview")
            say("转换中：%s" % (title or Path(path).name), 0.05)
            # 二三十 MB 的套装书首次转换要几十分钟。明确告知预计耗时，
            # 并把 Calibre 的百分比折算成 10% 一档播报，避免读屏用户以为
            # 软件卡死；转换结果已有缓存，再打开直接读缓存。
            try:
                _mb = os.path.getsize(str(path)) / 1048576
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_core.py:load_size")
                _mb = 0
            if _mb >= 10:
                say("这本文集较大（约 %.0f MB），首次转换约需 %d 分钟，"
                    "完成后会缓存，下次打开很快。" % (_mb, int(_mb)), 0.05)
            _last_step = [-1]

            def _prog(msg, frac):
                try:
                    step = int(max(0.0, (frac or 0) - 0.01) / 0.30 * 100) // 10
                except Exception:
                    return
                if step > _last_step[0]:
                    _last_step[0] = step
                    say(msg, frac)

            out, err = core.calibre_to_epub(path, cache_dst or epub_path,
                                            progress=_prog)
            if out and cache_dst:
                _convert_cache_trim(cache_dst)
        b.heading(title or Path(path).name)
        if not out or not os.path.exists(str(out)):
            if _ext in _WORD_EXTS:
                # DOC/DOCX/RTF/MHT 等可用 Word COM 兜底；限时执行，超时即结束
                # 本次兜底并清掉新开的 Word 进程，绝不无限卡住阅读会话。
                html_path = os.path.join(tmp, "converted.html")
                hout, herr = core.word_to_html(path, html_path, progress=None,
                                               timeout=60)
                if hout and os.path.exists(str(hout)):
                    hdata, hterr = core.read_html(hout)
                    if isinstance(hdata, dict):
                        imgs = dict(hdata.get("images") or [])

                        def _lk(src, d=imgs):
                            return d.get(src) or d.get(os.path.basename(str(src)))

                        counter = [0]
                        for _t, frag in (hdata.get("chapters") or []):
                            if faithful:
                                _render_html_faithful(b, frag, _lk, meta, counter)
                            else:
                                _render_html(b, frag, _lk, meta, counter)
                        meta["mode"] = "word-html"
                        if meta["chars"] > 0:
                            return True
                meta["error"] = err or herr or "转换失败"
                return False
            # 非 Word 格式：如实返回 Calibre 失败原因，不再落入 Word 兜底。
            meta["error"] = err or "转换失败"
            return False

        # 转出的 EPUB 已保留插图与原位置，用图文解析路径
        ok, e2 = _load_epub(out, b, meta, faithful=faithful, say=say)
        if ok:
            meta["mode"] = "calibre-epub"
            return True
        # 回退纯文本
        text, terr = core.read_epub_text(out)
        if text is None:
            meta["error"] = terr or e2 or "EPUB 读取失败"
            return False
        b.text(text)
        meta["chars"] = len(text)
        meta["mode"] = "calibre-epub-text"
        meta["warnings"].append(e2 or "插图不可用")
        return True
    finally:
        # 临时转换目录只在本次读取期间需要，结束后清掉，避免每次打开都在
        # 系统临时目录留下几十 MB 的中转文件。
        shutil.rmtree(tmp, ignore_errors=True)
