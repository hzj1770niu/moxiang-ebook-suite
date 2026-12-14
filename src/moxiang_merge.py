# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 · 合并输出

把文件列表里的多个 TXT 合成一本书：书名、作者、章节划分方式（内置规则 /
按文件分章）、封面（无 / 自选图片 / 正文首页），再按选定格式输出。

章节划分两条路径互不混用：
  · 按文件分章（SPLIT_FILE）：列表顺序即章节顺序，读一个文件写一章，
    可以边读边写，章名是「序号 + 文件名」；
  · 按内置规则（SPLIT_RULE）：必须先把全部文件按列表顺序合并成整篇，
    再统一识别「第一章」等标题分章，跨文件的同一章不会被切断。

调用关系：工坊队列（moxiang_queue）→ free_books()；旧命令行合并参数也映射到
这里的合并输出方式，保持老用户结果不变。
"""
import io
import math
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import moxiang_core as core

# ---------------------------------------------------------------- 常量
SPLIT_RULE = "rule"          # 按内置规则识别章节（默认）
SPLIT_FILE = "file"          # 按文件分章
SPLIT_CHOICES = ((SPLIT_RULE, "按内置规则识别章节"),
                 (SPLIT_FILE, "按文件分章"))
SPLIT_LABEL = dict(SPLIT_CHOICES)

COVER_NONE = "none"
COVER_IMAGE = "image"
COVER_FIRST = "first"
COVER_CHOICES = ((COVER_NONE, "无封面"),
                 (COVER_IMAGE, "使用图片作为封面"),
                 (COVER_FIRST, "使用首页作为封面"))
COVER_LABEL = dict(COVER_CHOICES)

# TXT 直接合并；图片先本地 OCR 成文字再合并（按列表/文件名顺序），
# 与多 TXT 合并的命名、分章、导出流程完全一致。其它格式仍置灰。
MERGE_EXTS = (".txt", ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")
COVER_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
COVER_MAX_BYTES = 20 * 1024 * 1024
COVER_MIN_SIDE = 300
COVER_SIZE = (1200, 1800)     # 2:3，常见电子书封面比例
COVER_QUALITY = 90
DEFAULT_TITLE = "合并输出"
# 这些格式没有封面概念，界面上整组置灰
NO_COVER_FORMATS = ("txt",)


class CoverError(Exception):
    """封面图片不合格；message 直接展示给用户。"""


@dataclass
class MergeOutcome:
    output: str = ""
    fmt: str = ""
    files: int = 0
    chapters: int = 0
    chars: int = 0
    elapsed: float = 0.0
    failed: list = field(default_factory=list)    # [(文件名, 原因)]
    warnings: list = field(default_factory=list)
    cover_written: bool = False
    cover_note: str = ""


# ---------------------------------------------------------------- 小工具
def is_mergeable(path):
    return Path(str(path)).suffix.lower() in MERGE_EXTS


def safe_filename(title, fallback=DEFAULT_TITLE):
    """书名 -> 安全文件名：去掉 Windows 非法字符，限长。"""
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(title or "")).strip().strip(".")
    name = re.sub(r"\s+", " ", name)
    if len(name) > 80:
        name = name[:80].rstrip()
    return name or fallback


def split_authors(author):
    """作者字段支持多人写法：中英文逗号、顿号、分号都当分隔符。"""
    parts = [a.strip() for a in re.split(r"[,，、;；]+", str(author or ""))]
    return [a for a in parts if a]


def _esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


# ---------------------------------------------------------------- 封面
def load_cover(path):
    """校验并载入封面图，返回 PIL.Image；不合格抛 CoverError。"""
    raw = str(path or "").strip()
    if not raw:
        raise CoverError("请先选择封面图片")
    p = Path(raw)
    if not p.is_file():
        raise CoverError("文件不存在：%s" % p.name)
    if p.suffix.lower() not in COVER_EXTS:
        raise CoverError("不是支持的图片格式（jpg、jpeg、png、webp、bmp）")
    try:
        size = p.stat().st_size
    except OSError as e:
        raise CoverError("无法读取文件：%s" % str(e)[:60])
    if size <= 0:
        raise CoverError("文件是空的")
    if size > COVER_MAX_BYTES:
        raise CoverError("图片 %.1f MB，超过 20 MB 上限" % (size / 1048576.0))
    try:
        from PIL import Image
        im = Image.open(p)
        im.load()
    except Exception as e:
        raise CoverError("无法解码为图片：%s" % str(e)[:80])
    w, h = im.size
    if min(w, h) < COVER_MIN_SIDE:
        raise CoverError("图片 %d×%d 像素，短边低于 %d 像素" % (w, h, COVER_MIN_SIDE))
    return im


def describe_cover(path, im=None):
    """封面文字描述（读屏用）：文件名、像素尺寸、长宽比。"""
    p = Path(str(path))
    im = im if im is not None else load_cover(p)
    w, h = im.size
    g = math.gcd(int(w), int(h)) or 1
    a, b = w // g, h // g
    ratio = "%d:%d" % (a, b) if (a <= 30 and b <= 30) else "%.2f:1" % (w / float(h))
    return "封面：%s，%d×%d 像素，长宽比 %s" % (p.name, w, h, ratio)


def cover_jpeg(im):
    """等比缩放后居中裁切成 2:3，避免拉伸变形；返回 JPEG 字节。"""
    from PIL import Image
    tw, th = COVER_SIZE
    w, h = im.size
    scale = max(tw / float(w), th / float(h))
    nw = max(tw, int(round(w * scale)))
    nh = max(th, int(round(h * scale)))
    im = im.convert("RGB").resize((nw, nh), Image.LANCZOS)
    left = (nw - tw) // 2
    top = (nh - th) // 2
    im = im.crop((left, top, left + tw, top + th))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=COVER_QUALITY, optimize=True)
    return buf.getvalue()


_FONT_CANDIDATES = (r"C:\Windows\Fonts\msyh.ttc",
                    r"C:\Windows\Fonts\msyhl.ttc",
                    r"C:\Windows\Fonts\simhei.ttf",
                    r"C:\Windows\Fonts\simsun.ttc")


def _cover_font(size):
    from PIL import ImageFont
    for fp in _FONT_CANDIDATES:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap(draw, text, font, max_w, max_lines=400):
    out = []
    for para in str(text or "").replace("\r", "").split("\n"):
        para = para.strip()
        if not para:
            if out:
                out.append("")
            continue
        cur = ""
        for ch in para:
            if draw.textlength(cur + ch, font=font) <= max_w:
                cur += ch
            else:
                out.append(cur)
                cur = ch
                if len(out) >= max_lines:
                    return out
        if cur:
            out.append(cur)
        if len(out) >= max_lines:
            break
    return out


def render_first_page(chapters, size=COVER_SIZE):
    """把正文第一页画成封面图（白底黑字，按输出页面尺寸排版）。"""
    from PIL import Image, ImageDraw
    tw, th = size
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    margin = int(tw * 0.085)
    max_w = tw - margin * 2
    title = (chapters[0][0] if chapters else "") or ""
    body = (chapters[0][1] if chapters else "") or ""
    f_title = _cover_font(max(18, int(th * 0.045)))
    f_body = _cover_font(max(14, int(th * 0.030)))
    y = margin
    for line in _wrap(d, title, f_title, max_w, 3):
        d.text((margin, y), line, font=f_title, fill="black")
        y += int(th * 0.062)
    y += int(th * 0.02)
    line_h = int(th * 0.046)
    for line in _wrap(d, body, f_body, max_w):
        if y + line_h > th - margin:
            break
        d.text((margin, y), line, font=f_body, fill="black")
        y += line_h
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=COVER_QUALITY, optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------- 分章
def file_stem(path, index):
    """列表里第 index 个文件的「干净文件名」：去掉自带的序号前缀。"""
    raw_stem = Path(str(path)).stem or ("第%d个文件" % (index + 1))
    stem = re.sub(r"^\s*\d{1,4}\s*[、.．_\-\s]\s*", "", raw_stem).strip()
    return stem or raw_stem


def chapters_by_file(path, text, index, width):
    """按文件分章：一个文件正好一章，章名是「序号 + 文件名」。

    这条路径不依赖其它文件，读一个就能写一章，可以边读边写。
    """
    return [("%0*d %s" % (width, index + 1, file_stem(path, index)), text)]


def chapters_by_rule(joined_text):
    """按内置规则分章：输入必须是「全部文件合并后的整篇正文」。

    整篇识别才能跨文件接续（上一册末尾的章节延续到下一册、同一章被拆在
    两个文件里都不会被切断）。识别不到章节结构时返回单章。
    """
    return core.split_chapters(joined_text)


def _join_texts(texts):
    """把各文件正文按列表顺序拼成一篇；用空行分段，保留文件间边界。"""
    return "\n\n".join(text for _i, _p, text in texts)


def chapters_for(path, text, index, width, split_mode):
    """兼容旧调用：只按文件分章，规则分章请用 chapters_by_rule。"""
    return chapters_by_file(path, text, index, width)


# ---------------------------------------------------------------- EPUB
def write_epub_book(chapters, out_path, title, author="", cover=None):
    """章节目录 + 书名/作者 + 可选封面，写一份 EPUB。返回 (路径, 错误)。"""
    try:
        from ebooklib import epub
    except ImportError:
        return None, "缺少 ebooklib"
    book = epub.EpubBook()
    book.set_identifier("moxiang-merge-%d" % int(time.time() * 1000))
    book.set_title(str(title or DEFAULT_TITLE))
    book.set_language("zh-CN")
    for name in split_authors(author):
        try:
            book.add_author(name)
        except Exception:
            pass
    css = """@charset "utf-8";
body { font-family: "Microsoft YaHei", "SimSun", "Noto Sans CJK SC", sans-serif;
       font-size: 1em; line-height: 1.8; }
p { text-indent: 2em; margin: 0.4em 0; }
h1 { text-align:center; font-size:1.4em; margin:1.2em 0 0.8em; }
"""
    style = epub.EpubItem(uid="style", file_name="style/main.css",
                          media_type="text/css", content=css.encode("utf-8"))
    book.add_item(style)

    items = []
    for idx, (ctitle, cbody) in enumerate(chapters):
        ctitle = (ctitle or ("第%d节" % (idx + 1))).strip()
        c = epub.EpubHtml(title=ctitle, file_name="chap%04d.xhtml" % (idx + 1),
                          lang="zh-CN")
        paras = [p for p in cbody.split("\n\n") if p.strip()]
        if not paras:
            paras = [p for p in cbody.split("\n") if p.strip()]
        head = "" if ctitle == "正文" else "<h1>%s</h1>" % _esc(ctitle)
        body = "".join("<p>%s</p>" % _esc(p) for p in paras)
        c.content = ("<html><head><title>%s</title>"
                     "<link rel='stylesheet' href='style/main.css'/></head>"
                     "<body>%s%s</body></html>" % (_esc(ctitle), head, body))
        book.add_item(c)
        items.append(c)

    book.toc = tuple(items)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    cover_page = None
    if cover:
        try:
            book.set_cover("cover.jpg", cover, create_page=False)
            book.add_metadata(None, "meta", "", {"name": "cover",
                                                 "content": "cover-img"})
            cp = epub.EpubHtml(title="封面", file_name="cover.xhtml", lang="zh-CN")
            cp.content = ('<html><head><title>封面</title></head>'
                          '<body style="margin:0;padding:0;text-align:center">'
                          '<img src="cover.jpg" alt="封面" '
                          'style="max-width:100%;height:auto"/></body></html>')
            book.add_item(cp)
            cover_page = cp
        except Exception:
            cover_page = None

    book.spine = ["nav"] + ([cover_page] if cover_page else []) + items
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        epub.write_epub(str(out_path), book)
    except Exception as e:
        return None, "写入 EPUB 失败：%s" % str(e)[:120]
    return out_path, None


# ---------------------------------------------------------------- 主流程
def merge_books(paths, out_path, fmt="epub", title=DEFAULT_TITLE, author="",
                split_mode=SPLIT_RULE, cover_mode=COVER_NONE, cover_path="",
                progress=None, pause_ctrl=None):
    """把多个 TXT 合并成一本，按 fmt 输出。

    progress(文本, 比例)；pause_ctrl 为 core.PauseController，被停止时抛
    core.TaskStopped。单个文件读取失败只记录并跳过，不影响其余文件。
    """
    start = time.time()
    out_path = Path(out_path)
    fmt = str(fmt or "").lower().lstrip(".") or "epub"
    title = str(title or "").strip() or DEFAULT_TITLE
    sources = [Path(str(p)) for p in (paths or [])]
    res = MergeOutcome(fmt=fmt, files=len(sources))
    if len(sources) < 2:
        raise RuntimeError("合并输出至少需要两个文件")

    total = len(sources)
    width = 2 if total < 100 else 3
    texts = []          # [(原列表序号, 路径, 文本)]
    for i, p in enumerate(sources):
        if pause_ctrl is not None and not pause_ctrl.check():
            raise core.TaskStopped()
        if progress:
            progress("正在读取第 %d/%d 个文件：%s" % (i + 1, total, p.name),
                     0.45 * (float(i) / total))
        try:
            # 图片：先做本地 OCR（run_ocr_enhanced 自动增强模糊/手写图），
            # 转成文字后与多 TXT 走完全相同的合并/分章/导出流程。
            if p.suffix.lower() in core.IMAGE_INPUT_EXTS:
                ocr_text, ocr_err = core.read_image(str(p))
                if ocr_err and not ocr_text.strip():
                    raise ValueError(ocr_err)
                text = ocr_text
                if progress:
                    progress("已识别图片 %s：%d 字" % (p.name, len(text)),
                             0.45 * (float(i + 1) / total))
            else:
                raw = p.read_bytes()
                if not raw.strip():
                    raise ValueError("文件是空的")
                text, enc = core.decode_bytes(raw)
            clean, _fixed, suspicious = core.repair_text(text)
            if "\ufffd" in clean:
                res.warnings.append("%s 存在无法识别的字符" % p.name)
            if suspicious:
                res.warnings.append("%s 疑似缺字 %d 处" % (p.name, suspicious))
            clean = clean.strip()
            if not clean:
                raise ValueError("没有可用的正文内容")
            texts.append((i, p, clean))
        except Exception as e:
            res.failed.append((p.name, str(e)[:100]))
            if progress:
                progress("跳过 %s：%s" % (p.name, str(e)[:60]),
                         0.45 * (float(i + 1) / total))
            continue
    if not texts:
        detail = "；".join("%s（%s）" % (n, r) for n, r in res.failed[:5])
        raise RuntimeError("所有文件都读取失败：%s" % detail)

    # ---- 分章：两条完全独立的路径（输出 TXT 没有章节概念，直接跳过）
    chapters = []
    if fmt == "txt":
        chapters = [("正文", _join_texts(texts))]
    elif split_mode == SPLIT_FILE:
        # 按文件分章：读一个文件写一章，不依赖后面的文件，可以边读边写。
        # 章名序号用「连续序号」而不是原列表序号：某个文件读取失败被跳过时，
        # 原序号会变成 01、03、04，读屏念目录容易误以为漏了一章。
        for seq, (_idx, p, text) in enumerate(texts):
            chapters.extend(chapters_by_file(p, text, seq, width))
    else:
        # 按内置规则分章：必须先把全部文件合并成整篇，再统一识别章节，
        # 这样跨文件的同一章不会被切断、章节序号也不会错乱。
        if progress:
            progress("正在合并全文并识别章节", 0.55)
        joined = _join_texts(texts)
        chapters = chapters_by_rule(joined)
        if len(chapters) <= 1:
            # 整篇里没有章节结构（例如一堆各自独立的短篇）：退回按文件分章，
            # 至少保证每个文件都在书里，并明确告知用户
            chapters = []
            for seq, (_idx, p, text) in enumerate(texts):
                chapters.extend(chapters_by_file(p, text, seq, width))
            res.warnings.append("全文未识别到章节标题，已按文件分章输出")
            if progress:
                progress("未识别到章节标题，已按文件分章", 0.58)
    if not chapters:
        raise RuntimeError("没有可输出的章节")

    # ---- 封面
    cover = None
    if fmt in NO_COVER_FORMATS:
        res.cover_note = "该格式不支持封面，未写入"
    elif cover_mode == COVER_IMAGE:
        try:
            im = load_cover(cover_path)
            cover = cover_jpeg(im)
            res.cover_note = describe_cover(cover_path, im)
        except CoverError as e:
            res.cover_note = "封面读取失败（%s），已按无封面输出" % e
            res.warnings.append("封面未写入：%s" % e)
        except Exception as e:
            res.cover_note = "封面处理失败（%s），已按无封面输出" % str(e)[:60]
            res.warnings.append("封面未写入：%s" % str(e)[:120])
    elif cover_mode == COVER_FIRST:
        try:
            cover = render_first_page(chapters)
            res.cover_note = "封面取正文第一页"
        except Exception as e:
            res.cover_note = "首页封面生成失败（%s），已按无封面输出" % str(e)[:60]
            res.warnings.append("封面未写入：%s" % str(e)[:120])
    else:
        res.cover_note = "无封面"

    if pause_ctrl is not None and not pause_ctrl.check():
        raise core.TaskStopped()

    # ---- 输出
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        raise RuntimeError("无法创建输出目录：%s" % str(e)[:120])

    if fmt == "txt":
        if progress:
            progress("正在写出 TXT", 0.80)
        body = "\n\n".join(text for _i, _p, text in texts)
        try:
            core.write_txt(body, out_path)
        except Exception as e:
            raise RuntimeError("写入 TXT 失败：%s" % str(e)[:120])
    elif fmt == "epub":
        if progress:
            progress("正在生成 EPUB 电子书", 0.80)
        got, err = write_epub_book(chapters, out_path, title, author, cover)
        if err:
            raise RuntimeError(err)
    else:
        if progress:
            progress("正在生成中间 EPUB", 0.62)
        tmp = out_path.with_name("." + out_path.stem + ".moxiang_merge.epub")
        got, err = write_epub_book(chapters, tmp, title, author, cover)
        if err:
            raise RuntimeError(err)
        try:
            if progress:
                progress("正在转换格式", 0.80)
            out, err2 = core.calibre_convert(str(tmp), str(out_path), progress)
            if err2:
                raise RuntimeError(err2)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    res.output = str(out_path)
    res.chapters = len(chapters)
    res.chars = sum(len(b) for _t, b in chapters)
    res.cover_written = bool(cover) and fmt not in NO_COVER_FORMATS
    res.elapsed = round(time.time() - start, 2)
    if progress:
        progress("合并完成", 1.0)
    return res


def report_text(res):
    """把结果整理成一句可播报的结束报告。"""
    parts = ["输出 %s" % res.output,
             "共 %d 章" % res.chapters]
    if res.failed:
        parts.append("失败 %d 个文件（%s）" % (
            len(res.failed), "、".join(n for n, _r in res.failed[:3])))
    parts.append("封面：" + (res.cover_note or "无封面"))
    return "；".join(parts)
