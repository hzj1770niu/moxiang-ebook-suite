# -*- coding: utf-8 -*-
"""Word 样式模板输出（OOXML / ECMA-376 公开机制，纯本地实现）。

这是「Office 排版模板」落地的第 1 层：不做版式重建，只把识别结果按
Word 公开的标准样式机制写成一份**可继续编辑、排版稳定、可发给别人**的
.docx。所用规则全部来自公开的 ECMA-376 / ISO/IEC 29500 与 [MS-OI29500]：

  * styles.xml：Title / Heading 1~3 / Normal / Caption / Quote 的中西文字体、
    字号、段前段后、行距、正文首行缩进 2 字符、两端对齐；
  * 章节标题套用内置 Heading 样式（自带 w:outlineLvl），Word 导航窗格与
    自动目录直接可用，不靠手打空格假装标题；
  * 文档开头插入 TOC 域（TOC \\o "1-3" \\h \\z \\u），并在 settings.xml
    置 w:updateFields=true，Word 打开时即可更新目录与页码；
  * 页眉放书名、页脚放 PAGE 域页码，A4 页面与标准页边距；
  * 可选分栏（w:cols num=2，双栏原书用），默认单栏；
  * 插图按原阅读顺序插入、居中，并加 Caption 题注。

实现只用 python-docx（MIT）与 lxml（BSD），**不引入 pdf2docx（AGPL）代码**、
不调用未公开的 Office 排版 / PDF Reflow 引擎、不下载任何模型、不联网。
原书逐页画面保真不归本模块管，那是「PDF 原版式·可朗读」的职责。
"""
import moxiang_diag as _diag
import re
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

# 章节 / 小节标题：只认硬标题，避免把「2.3% 增长」这种句子当章节
_HEAD_RE = re.compile(
    r"^\s*(?:"
    r"第\s*[一二三四五六七八九十百千零〇\d]+\s*[章节回卷篇部节]"
    r"|[Cc]hapter\s+\d+"
    r"|[Pp]art\s+[IVX\d]+"
    r"|[一二三四五六七八九十]+\s*[、.．]"
    r"|卷\s*[一二三四五六七八九十\d]+"
    r"|序[言章]|前言|导[言论]|绪论|附录|参考文献|后记|作者简介"
    r")", re.X)
_SUB_RE = re.compile(
    r"^\s*(?:第\s*[一二三四五六七八九十百千零〇\d]+\s*节"
    r"|\d+(?:\.\d+){0,2}\s+\S"
    r"|[一二三四五六七八九十]+\s*[、.．]\s*\S)")
_END_PUNCT = "。！？；，、,.!?;:”」』）)]】》"

# 批量图片合并时，标题/章名可能被注入源图片文件名（001.jpg、01 001、
# 001合并 等）。这类名字既不是书名也不是章节标题，写进页眉或每章标题会
# 在「每章另起一页」的 Word 里变成每页重复的图片文件名，必须挡掉。
_IMG_EXT_RE = re.compile(
    r"\.(?:jpe?g|png|bmp|tiff?|webp|gif|heic|jfif|pdf|txt|epub)$", re.I)
_NUM_MERGE_RE = re.compile(r"^\s*\d{1,6}\s*合并\s*$")


def _is_filename_title(t):
    """判断是不是「图片文件名式」的标题（而不是人起的书名/章名）。

    判据统一放在 moxiang_core.is_filename_title，导出/模板/合并共用一份，
    避免三处规则漂移后又在某一种格式里漏出图片文件名。
    """
    try:
        import moxiang_core as core
        return core.is_filename_title(t)
    except Exception:
        s = str(t or "").strip()
        if not s:
            return False
        if _IMG_EXT_RE.search(s) or _NUM_MERGE_RE.match(s):
            return True
        body = re.sub(r"^\s*\d{1,4}\s+", "", s).strip()
        if not body or re.search(r"[\u4e00-\u9fff]", body):
            return False
        return bool(re.fullmatch(r"[0-9A-Za-z_.\-]+", body))


def _is_plain_source(title, elements=None, chapters=None):
    """判断这次导出是不是「图片 / 多图批量」来源。

    判据与 _is_filename_title 同源：书名是编号式文件名（001、001.jpg、
    01 001）、或按文件分章后所有章名都为空/文件名式，都说明原稿里本来
    没有书名、目录和章节标题。这类导出只能有识别出来的原文，封面书名、
    「目　录」、TOC 域结果、页眉页码一律是原文不存在的内容，必须整体跳过。
    普通书籍（有真实书名或真实章名）仍保留原有的封面、目录与页眉页码。
    """
    if _is_filename_title(title):
        return True
    if chapters:
        return all((not _clean(str(t or "")))
                   or _clean(str(t or "")) == "正文"
                   or _is_filename_title(t) for t, _b in chapters)
    if elements:
        heads = [_clean(str(v)) for k, v in elements if k in ("h", "heading")]
        return (not heads) or all(_is_filename_title(h) for h in heads)
    return False


# ---------------------------------------------------------------------------
# OOXML 底层小工具
# ---------------------------------------------------------------------------
def _set_style_font(style, ascii_font, east_font, size, bold=None,
                    color=None, italic=None):
    """同时设置 ascii / hAnsi / eastAsia / cs，中文 Word 才不会回退成宋体。"""
    f = style.font
    f.name = ascii_font
    f.size = Pt(size)
    if bold is not None:
        f.bold = bold
    if italic is not None:
        f.italic = italic
    if color is not None:
        f.color.rgb = color
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr, val in (("w:ascii", ascii_font), ("w:hAnsi", ascii_font),
                      ("w:eastAsia", east_font), ("w:cs", ascii_font)):
        rfonts.set(qn(attr), val)


def _add_field(paragraph, instr):
    """插入一个 Word 域：begin / instrText / separate / end。"""
    def _char(kind):
        r = paragraph.add_run()
        el = OxmlElement("w:fldChar")
        el.set(qn("w:fldCharType"), kind)
        r._r.append(el)

    _char("begin")
    r = paragraph.add_run()
    it = OxmlElement("w:instrText")
    it.set(XML_SPACE, "preserve")
    it.text = instr
    r._r.append(it)
    _char("separate")
    r = paragraph.add_run("1")
    r.font.size = Pt(9)
    _char("end")


def _set_update_fields(doc):
    settings = doc.settings.element
    uf = settings.find(qn("w:updateFields"))
    if uf is None:
        uf = OxmlElement("w:updateFields")
        settings.append(uf)
    uf.set(qn("w:val"), "true")


def _set_columns(section, num):
    if num <= 1:
        return
    sect_pr = section._sectPr
    cols = sect_pr.find(qn("w:cols"))
    if cols is None:
        cols = OxmlElement("w:cols")
        sect_pr.append(cols)
    cols.set(qn("w:num"), str(int(num)))
    cols.set(qn("w:space"), "425")
    cols.set(qn("w:equalWidth"), "1")


# ---------------------------------------------------------------------------
# 样式表：这是「模板」的核心，改这里就等于改 Word 模板
# ---------------------------------------------------------------------------
def _build_styles(doc, columns=1, body_pt=12):
    st = doc.styles

    normal = st["Normal"]
    _set_style_font(normal, "Calibri", "等线", body_pt)
    pf = normal.paragraph_format
    pf.first_line_indent = Pt(body_pt * 2)      # 正文首行缩进 2 字符
    pf.line_spacing = 1.5
    pf.space_before = Pt(0)
    pf.space_after = Pt(4)
    pf.widow_control = True
    normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    title = st["Title"]
    _set_style_font(title, "Calibri", "黑体", 22, bold=True)
    title.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_after = Pt(18)
    title.paragraph_format.first_line_indent = Pt(0)

    for lvl, size, before, after in ((1, 16, 18, 12), (2, 14, 12, 8),
                                     (3, 12.5, 8, 6)):
        h = st["Heading %d" % lvl]
        _set_style_font(h, "Calibri", "黑体", size, bold=True,
                        color=RGBColor(0x1F, 0x1F, 0x1F))
        p = h.paragraph_format
        p.first_line_indent = Pt(0)
        p.space_before = Pt(before)
        p.space_after = Pt(after)
        p.keep_with_next = True
        p.keep_together = True
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        if lvl == 1:
            p.page_break_before = True    # 每章另起一页，符合 Office 模板惯例

    cap = st["Caption"] if "Caption" in st else st.add_style("Caption", 1)
    _set_style_font(cap, "Calibri", "楷体", 9, color=RGBColor(0x60, 0x60, 0x60))
    cap.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.first_line_indent = Pt(0)
    cap.paragraph_format.space_after = Pt(6)

    if "Quote" in st:
        q = st["Quote"]
        _set_style_font(q, "Calibri", "楷体", 11)
        q.paragraph_format.first_line_indent = Pt(0)
        q.paragraph_format.left_indent = Cm(1.2)
        q.paragraph_format.right_indent = Cm(1.2)

    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.8)
    sec.top_margin = Cm(2.5)
    sec.bottom_margin = Cm(2.5)
    sec.header_distance = Cm(1.2)
    sec.footer_distance = Cm(1.2)
    _set_columns(sec, columns)


def _build_header_footer(doc, title, plain=False):
    sec = doc.sections[0]
    hp = sec.header.paragraphs[0]
    # 传空串表示「不要页眉文字」：批量图片场景不留任何每页重复文本。
    hp.text = "" if plain else (title or "")
    hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hp.style = doc.styles["Caption"]
    for r in hp.runs:
        r.font.size = Pt(9)

    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp.style = doc.styles["Caption"]
    # 纯正文（图片来源）连页码都不写：页脚「— 1 —」也是原稿没有的文字，
    # 读屏会念出来，与「只留识别出来的原文」冲突。
    if plain:
        return
    r = fp.add_run("— ")
    r.font.size = Pt(9)
    _add_field(fp, "PAGE")
    r = fp.add_run(" —")
    r.font.size = Pt(9)


# ---------------------------------------------------------------------------
# 内容块构造：("h", 文本, 级别) / ("p", 文本) / ("img", png_bytes)
# ---------------------------------------------------------------------------
def _is_heading(line):
    s = line.strip().lstrip("\u3000 ")
    if not s or len(s) > 42 or s[-1] in _END_PUNCT:
        return False
    # 「第X节」属二级标题，交给 _is_sub 处理，别和「第X章」挤在一级目录里
    if re.match(r"^\s*第\s*[一二三四五六七八九十百千零〇\d]+\s*节", s):
        return False
    return bool(_HEAD_RE.match(s))


def _is_sub(line):
    s = line.strip().lstrip("\u3000 ")
    if not s or len(s) > 36 or s[-1] in _END_PUNCT:
        return False
    return bool(_SUB_RE.match(s))


def _clean(line):
    return line.strip().lstrip("\u3000 ").strip()


def _merge_lines(lines):
    """连续非空行并成一个自然段；空行分段；英文单词之间补空格。"""
    paras, buf = [], ""
    for raw in lines:
        s = _clean(raw)
        if not s:
            if buf:
                paras.append(buf)
                buf = ""
            continue
        if buf:
            sep = " " if (re.search(r"[A-Za-z0-9]$", buf)
                          and re.match(r"^[A-Za-z0-9]", s)) else ""
            buf += sep + s
        else:
            buf = s
    if buf:
        paras.append(buf)
    return paras


def _from_text(text):
    blocks = []
    lines = (text or "").splitlines()
    pending = []
    for raw in lines:
        s = _clean(raw)
        if not s:
            if pending:
                blocks.extend(("p", p) for p in _merge_lines(pending))
                pending = []
            continue
        if _is_heading(raw):
            if pending:
                blocks.extend(("p", p) for p in _merge_lines(pending))
                pending = []
            blocks.append(("h", s, 1))
        elif _is_sub(raw):
            if pending:
                blocks.extend(("p", p) for p in _merge_lines(pending))
                pending = []
            blocks.append(("h", s, 2))
        else:
            pending.append(raw)
    if pending:
        blocks.extend(("p", p) for p in _merge_lines(pending))
    return blocks


def _from_chapters(chapters):
    blocks = []
    for t, body in chapters:
        tt = _clean(t or "")
        # 图片批量合并时「按文件分章」会生成「01 001」这类文件名式章名；
        # Heading 1 自带「每章另起一页」，写进去就成了每页重复的图片文件名。
        # 这一层直接丢掉这种标题，正文照常保留。
        if tt and tt != "正文" and not _is_filename_title(tt):
            # split_chapters 会把「第一节」也当章级标记；在 Word 模板里
            # 按标题语义降级为二级，否则自动目录里章与节平级、层级全乱。
            blocks.append(("h", tt, 2 if _is_sub(t or "") else 1))
        pending = []
        for raw in (body or "").splitlines() + [""]:
            s = _clean(raw)
            if not s:
                if pending:
                    blocks.extend(("p", p) for p in _merge_lines(pending))
                    pending = []
                continue
            if _is_sub(raw):
                if pending:
                    blocks.extend(("p", p) for p in _merge_lines(pending))
                    pending = []
                blocks.append(("h", s, 2))
            else:
                pending.append(raw)
    return blocks


def _from_elements(elements):
    blocks = []
    for kind, val in elements:
        if kind == "img":
            data = val[1] if isinstance(val, (tuple, list)) and len(val) > 1 else val
            if isinstance(data, (bytes, bytearray)):
                blocks.append(("img", bytes(data)))
            continue
        s = str(val or "")
        if kind == "h":
            for line in s.splitlines():
                t = _clean(line)
                # 图文元素里也可能混入「001.jpg / 01 001」这类文件名式
                # 标题；Heading 1 每章另起一页会把文件名重复写到每一页。
                if t and not _is_filename_title(t):
                    blocks.append(("h", t, 2 if _is_sub(line) else 1))
            continue
        for chunk in s.split("\n\n"):
            chunk = chunk.strip()
            if not chunk:
                continue
            sub = _from_text(chunk)
            if sub:
                blocks.extend(sub)
            else:
                blocks.append(("p", _clean(chunk)))
    return blocks


def _pick_blocks(text, elements=None, chapters=None):
    has_img = bool(elements) and any(k == "img" for k, _ in elements)
    if has_img:
        return _from_elements(elements)
    if chapters and len(chapters) > 1:
        return _from_chapters(chapters)
    if elements:
        b = _from_elements(elements)
        if any(x[0] == "h" for x in b):
            return b
    return _from_text(text or "")


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def write_docx_template(text, out_path, title=None, elements=None,
                        chapters=None, columns=1, progress=None,
                        plain_body=None):
    """把识别结果写成带标准样式的 .docx，返回 (路径, 错误信息)。

    elements: 可选图文元素 [("text"/"p"/"h", 文本), ("img", (key, png_bytes))]；
    chapters: 可选 [(章节标题, 正文), ...]，由调用方用 split_chapters 生成；
    columns: 分栏数，默认 1；双栏原书可传 2。
    """
    def report(msg, ratio):
        if progress:
            try:
                progress(msg, ratio)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_docx_tpl.py:412")

    try:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        title = (title or out_path.stem or "转换结果").strip()
        report("正在生成 Word 样式模板…", 0.90)

        doc = Document()
        _build_styles(doc, columns=columns)
        # 图片 / 多图批量来源：原稿里没有书名、目录、章节标题，导出只留
        # 识别出来的原文；封面「转换结果」、「目　录」、TOC 域结果「1」、
        # 页眉页码都是原文不存在的内容，全部不写。
        plain = (_is_plain_source(title, elements=elements, chapters=chapters)
                 if plain_body is None else bool(plain_body))
        # 页眉每页重复：图片文件名/编号式标题不作页眉，避免 001.jpg 每页出现。
        _build_header_footer(doc,
                             "" if _is_filename_title(title) else title,
                             plain=plain)
        if not plain:
            _set_update_fields(doc)
            cover_title = "" if _is_filename_title(title) else title
            if cover_title:
                p = doc.add_paragraph(cover_title, style="Title")
                p.paragraph_format.page_break_before = False
            # 自动目录（TOC 域）
            # 目录标题故意不用 Heading 样式：否则 TOC 域会把「目录」自己列进目录
            toc_h = doc.add_paragraph("目　录", style="Title")
            toc_h.paragraph_format.page_break_before = True
            toc_h.paragraph_format.keep_with_next = True
            toc_p = doc.add_paragraph()
            toc_p.paragraph_format.first_line_indent = Pt(0)
            _add_field(toc_p, r'TOC \o "1-3" \h \z \u')
        # 文稿里只能有原文内容：任何「在 Microsoft Word 中按…」之类的
        # 使用说明、署名、模板提示都不写进导出的 Word 正文。

        blocks = _pick_blocks(text, elements=elements, chapters=chapters)
        total = max(1, len(blocks))
        n_img = 0
        for i, block in enumerate(blocks):
            kind = block[0]
            if kind == "h":
                lvl = block[2] if len(block) > 2 else 1
                doc.add_paragraph(block[1], style="Heading %d" % min(3, max(1, lvl)))
            elif kind == "img":
                try:
                    pic_p = doc.add_paragraph()
                    pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    pic_p.paragraph_format.first_line_indent = Pt(0)
                    pic_p.add_run().add_picture(BytesIO(block[1]), width=Cm(12))
                    n_img += 1
                except Exception:
                    pass
            else:
                doc.add_paragraph(block[1], style="Normal")
            if i % 200 == 0:
                report("正在排版正文 %d/%d…" % (i + 1, total),
                       0.90 + 0.09 * (i + 1) / total)
        if n_img:
            report("已插入 %d 张插图" % n_img, 0.99)
        doc.save(str(out_path))
        report("Word 样式模板已生成", 1.0)
        return str(out_path), ""
    except Exception as e:
        return None, "Word 样式模板生成失败：%s" % e
