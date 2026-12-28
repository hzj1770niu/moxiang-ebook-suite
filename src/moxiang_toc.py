# -*- coding: utf-8 -*-
"""目录（TOC）提取与定位。

阅读器的目录面板、单本导出、转换工坊批量导出**共用本模块**，
保证同一本书从两个入口导出时章节与层级完全一致。

对外接口
    read(path, rule=None, meta=None) -> {"items": [...], "source": "..."}
        items: [{"title", "level", "kind", "page", "href", "pos"}]
        kind: "page"（PDF 页码）/ "spine"（EPUB 内部文件）/ "text"（TXT 规则切分）/ "none"
    resolve(items, plain_text, page_offsets=None, spine_offsets=None)
        把章节换算成正文中的字符位置（RichEdit 插入点 / 导出分段位置）。
    split_txt(text, rule=None)
        TXT 按规则切章，返回 [{"title", "level", "pos"}]（pos 为源文本偏移）。

设计要点
- 只认「文件自带目录」的格式：EPUB 的 nav/NCX、PDF 书签、FB2 的 section、
  Calibre 已转出的 EPUB（MOBI/AZW3/CHM/DOC 等）。没有就如实返回空，
  绝不按标题猜测伪造目录。
- TXT 没有自带目录，按统一分章规则切分；规则只维护这一份。
"""
import moxiang_diag as _diag
import os
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# ---------------------------------------------------------------------------
# TXT 分章规则（唯一定义处：阅读器目录、单本导出、批量导出都用它）
# ---------------------------------------------------------------------------
# 与用户给定规则一致，只把「章号与标题之间的空白」从必选改为可选：
# 中文排版里「第一章 风起」和「第一章风起」两种写法都很常见，必须都能切。
TXT_RULE = (
    r"^(?:第[0-9零一二三四五六七八九十百千两〇]+[章节節回卷部篇集话计讲课折幕场辑编册]"
    r"|序章|序言|自序|代序|前言|引言|楔子|引子|尾声|终章|结语|后记|跋|番外"
    r"|卷[0-9零一二三四五六七八九十]+|上卷|中卷|下卷"
    # 英文章节头：Chapter / Episode / Part，编号支持阿拉伯数字、罗马数字
    # （Chapter XII、Chapter iv）与中文数字（Chapter 三）
    r"|(?:CHAPTER|Chapter|chapter|EPISODE|Episode|episode|PART|Part|part)"
    r"[ 　\t]+(?:[0-9０-９]+|[IVXLCivxlc]+|[零一二三四五六七八九十百]+))"
    r"[ 　\t]*(?:[：:、·.．][ 　\t]*)?[^　]{0,30}$"
)

TXT_RULE_TIP = (
    "TXT 没有自带目录，按这条规则自动分章。默认规则识别："
    "第X章／节／回／卷／部／篇／集／话／计／讲／课／折／幕／场／辑／编／册、"
    "序章、序言、自序、前言、引言、"
    "楔子、引子、尾声、终章、结语、后记、跋、番外、卷X、上卷／中卷／下卷、"
    "Chapter N、Episode N、Part N"
    "（编号支持阿拉伯数字、罗马数字与中文数字）。"
    "标题长度上限 30 字，超长或不在行首的同类字样不会误判。"
)

MAX_TITLE = 30
VOLUME_HINT = re.compile(r"^(?:卷|上卷|中卷|下卷|第[0-9零一二三四五六七八九十百千两〇]+[卷部篇集])")

# 默认分章规则所有可能开头的字（见 TXT_RULE）。normalize_line 只做
# strip 空白、全角数字转半角、空白合一，不会改变首字符，所以「先看首字符」
# 是安全的预筛：绝大多数正文行一次便宜的判断就能跳过，长篇小说分章从
# 逐行正则降到只处理候选行，章数、标题、层级、pos 全部不变。
_DEFAULT_RULE_HEADS = frozenset(
    "第序自代前引楔尾终结后跋番卷上中下CcEePp")

_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_LINE_STRIP = " \t\u3000\u00a0\u2002\u2003"


def normalize_line(line):
    """规整一行再匹配：去行首缩进与两端空白、全角数字转半角、多空白合一。"""
    s = str(line).rstrip("\r\n").strip(_LINE_STRIP)
    if not s:
        return ""
    s = s.translate(_FW_DIGITS)
    s = re.sub(r"[ \t\u3000\u00a0]+", " ", s)
    return s.strip(" ")


def compile_rule(rule=None):
    """编译用户规则；写错时退回默认规则（不抛异常，不阻断阅读）。"""
    text = (rule or "").strip() or TXT_RULE
    try:
        return re.compile(text, re.M), text
    except re.error:
        return re.compile(TXT_RULE, re.M), TXT_RULE


def _rule_hits(norm, pat):
    if not norm or len(norm) < 2:
        return False
    try:
        return bool(pat.match(norm))
    except Exception:
        return False


def split_txt(text, rule=None, max_title=MAX_TITLE):
    """按规则切分 TXT，返回 [{"title", "level", "pos", "kind":"text"}]。

    pos 是该行在源文本里的字符偏移（用于导出时切段）；阅读器另有逐行
    顺序定位，不依赖这个值。
    title：匹配到的整行（长度超过 30 字则截断），符合「标题即原行」的要求。
    level：卷／部／篇这类更高一层记 1，其余记 2；全书没有卷时全部记 1。
    少于两章视为无目录，返回空列表。
    """
    if not text:
        return []
    pat, rule_src = compile_rule(rule)
    # 默认规则才启用首字符预筛；用户自定义规则可能以任意字符开头，原样逐行处理。
    fast = rule_src == TXT_RULE
    items = []
    offset = 0
    for raw in str(text).splitlines(True):
        if fast:
            head = raw.rstrip("\r\n").lstrip(_LINE_STRIP)
            if not head or head[0] not in _DEFAULT_RULE_HEADS:
                offset += len(raw)
                continue
        norm = normalize_line(raw)
        if _rule_hits(norm, pat):
            title = norm if len(norm) <= max_title else norm[:max_title]
            items.append({"title": title, "level": 1, "pos": offset,
                          "kind": "text", "page": 0, "href": ""})
        offset += len(raw)
    if len(items) < 2:
        return []
    if any(VOLUME_HINT.match(i["title"]) for i in items):
        for it in items:
            it["level"] = 1 if VOLUME_HINT.match(it["title"]) else 2
    return items


# ---------------------------------------------------------------------------
# EPUB：EPUB3 nav 优先，其次 EPUB2 NCX
# ---------------------------------------------------------------------------
def _zip_names(zf):
    """EPUB 内文件名大小写不统一（EPUB/ 与 epub/ 混用），建索引按小写读。"""
    idx = {}
    for n in zf.namelist():
        idx.setdefault(n.lower(), n)
    return idx


def _zip_read(zf, name, idx=None):
    """按名字读 EPUB 内部文件，自动兼容大小写差异。"""
    if not name:
        return None
    idx = idx or _zip_names(zf)
    real = idx.get(str(name).replace("\\", "/").lower())
    if real is None:
        return None
    try:
        return zf.read(real)
    except Exception:
        return None


def _epub_paths(zf):
    """返回 (opf 路径, opf 文本)。"""
    data = _zip_read(zf, "META-INF/container.xml")
    if data is None:
        return "", ""
    container = data.decode("utf-8", "ignore")
    m = re.search(r'full-path="([^"]+)"', container)
    if not m:
        return "", ""
    opf = m.group(1)
    body = _zip_read(zf, opf)
    return opf, (body or b"").decode("utf-8", "ignore")


def _parse_nav_html(html, nav_dir=""):
    """EPUB3 nav 文档 -> 嵌套目录项。"""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []
    soup = BeautifulSoup(html, "html.parser")
    nav = None
    for cand in soup.find_all("nav"):
        t = (cand.get("epub:type") or cand.get("type") or "").lower()
        if "toc" in t:
            nav = cand
            break
    if nav is None:
        nav = soup.find("nav")
    if nav is None:
        return []
    items = []

    def walk(ol, level):
        if level > 8:
            return
        for li in ol.find_all("li", recursive=False):
            # 只看本层，不能递归找：递归会把子层的 <a> 当成这一层的条目，
            # 于是「第二卷」这种只有卷名的父项被顶替、子项还会重复出现两次。
            a = li.find("a", recursive=False)
            span = li.find("span", recursive=False)
            title = ""
            href = ""
            if a is not None:
                title = a.get_text(" ", strip=True)
                href = a.get("href") or ""
            elif span is not None:
                title = span.get_text(" ", strip=True)
            if title:
                items.append({"title": title.strip(), "level": level,
                              "kind": "spine", "page": 0,
                              "href": _norm_href(href, nav_dir), "pos": None})
            sub = li.find("ol", recursive=False)
            if sub is not None:
                walk(sub, level + 1)

    top = nav.find("ol")
    if top is not None:
        walk(top, 1)
    return items


def _parse_ncx(xml, ncx_dir=""):
    """EPUB2 NCX -> 嵌套目录项。"""
    items = []
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml)
    except Exception:
        return items

    def walk(node, level):
        if level > 8:
            return
        for np in node.findall("./{*}navPoint"):
            label = np.find("./{*}navLabel/{*}text")
            content = np.find("./{*}content")
            title = (label.text or "").strip() if label is not None else ""
            src = content.get("src", "") if content is not None else ""
            if title:
                items.append({"title": title, "level": level, "kind": "spine",
                              "page": 0, "href": _norm_href(src, ncx_dir),
                              "pos": None})
            walk(np, level + 1)

    # navPoint 在 <navMap> 里，不是 <ncx> 的直接子节点；以前从 root
    # 直接 findall("./{*}navPoint") 一个都找不到，EPUB2（Calibre 转出的
    # EPUB 几乎都是）目录因此全部读不出来，表现为「目录空的 / 只有几条」。
    navmap = root.find("./{*}navMap")
    walk(navmap if navmap is not None else root, 1)
    return items


def _norm_href(href, base_dir=""):
    """把目录里的 href 规整成 EPUB 内部相对路径（去掉锚点、统一分隔符）。"""
    h = (href or "").split("#")[0].strip()
    if not h:
        return ""
    h = h.replace("\\", "/")
    try:
        from urllib.parse import unquote
        h = unquote(h)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_toc.py:257")
    if base_dir and not h.startswith("/"):
        h = os.path.normpath(os.path.join(base_dir, h)).replace("\\", "/")
    return h.lstrip("./").lower()


def read_epub(path):
    """读 EPUB 自带目录，返回 (items, source)。"""
    try:
        zf = zipfile.ZipFile(str(path))
    except Exception:
        return [], "none"
    with zf:
        idx = _zip_names(zf)
        opf_path, opf = _epub_paths(zf)
        base = os.path.dirname(opf_path).replace("\\", "/")

        # 1) EPUB3 nav
        nav_href = ""
        m = re.search(r'<item[^>]*properties="[^"]*\bnav\b[^"]*"[^>]*>', opf or "")
        if m:
            h = re.search(r'href="([^"]+)"', m.group(0))
            if h:
                nav_href = h.group(1)
        for cand in ([nav_href] if nav_href else []) + ["nav.xhtml", "nav.html",
                                                        "toc.xhtml", "toc.html"]:
            if not cand:
                continue
            name = _norm_href(cand, base)
            data = _zip_read(zf, name, idx) or _zip_read(zf, cand, idx)
            if data is None:
                continue
            items = _parse_nav_html(data.decode("utf-8", "ignore"),
                                    os.path.dirname(name))
            if items:
                return items, "epub-nav"

        # 2) EPUB2 NCX：spine@toc 指向的 manifest item
        ncx_href = ""
        mt = re.search(r'<spine[^>]*\btoc="([^"]+)"', opf or "")
        if mt:
            tid = mt.group(1)
            mi = re.search(r'<item[^>]*id="%s"[^>]*>' % re.escape(tid), opf or "")
            if mi:
                h = re.search(r'href="([^"]+)"', mi.group(0))
                if h:
                    ncx_href = h.group(1)
        for cand in ([ncx_href] if ncx_href else []) + ["toc.ncx"]:
            if not cand:
                continue
            name = _norm_href(cand, base)
            data = _zip_read(zf, name, idx) or _zip_read(zf, cand, idx)
            if data is None:
                continue
            items = _parse_ncx(data.decode("utf-8", "ignore"),
                               os.path.dirname(name))
            if items:
                return items, "epub-ncx"
    return [], "none"


# ---------------------------------------------------------------------------
# PDF：只用书签大纲；扫描件没有大纲就是没有目录（不伪造）
# ---------------------------------------------------------------------------
def read_pdf(path):
    try:
        import fitz
    except Exception:
        return [], "none"
    try:
        doc = fitz.open(str(path))
    except Exception:
        return [], "none"
    try:
        try:
            toc = doc.get_toc(simple=True)
        except TypeError:
            toc = doc.get_toc()
        items = []
        for row in toc or []:
            if len(row) < 3:
                continue
            level, title, page = int(row[0]), str(row[1] or "").strip(), int(row[2])
            if not title:
                continue
            items.append({"title": title, "level": max(1, min(level, 8)),
                          "kind": "page", "page": page, "href": "", "pos": None})
        return items, ("pdf-outline" if items else "none")
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# FB2：内置 section/title 结构
# ---------------------------------------------------------------------------
def read_fb2(path):
    try:
        import xml.etree.ElementTree as ET
        tree = ET.parse(str(path))
    except Exception:
        return [], "none"
    root = tree.getroot()
    items = []

    def local(tag):
        return tag.rsplit("}", 1)[-1]

    def walk(node, level):
        if level > 8:
            return
        for sec in list(node):
            if local(sec.tag) != "section":
                continue
            title = ""
            for child in list(sec):
                if local(child.tag) == "title":
                    parts = [p.text or "" for p in child
                             if local(p.tag) in ("p", "empty-line")]
                    title = " ".join(x.strip() for x in parts if x.strip())
                    break
            if title:
                items.append({"title": title, "level": level, "kind": "text",
                              "page": 0, "href": "", "pos": None})
            walk(sec, level + 1)

    body = None
    for child in list(root):
        if local(child.tag) == "body":
            body = child
            break
    if body is not None:
        walk(body, 1)
    return (items, "fb2" if items else "none")


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------
def read(path, rule=None, meta=None):
    """读一本书的目录，返回 {"items", "source"}；没有目录时 items 为空。"""
    path = str(path or "")
    ext = os.path.splitext(path)[1].lower()
    meta = meta or {}

    # MOBI/AZW3/CHM/DOC 等：阅读器已用 Calibre 转出 EPUB，目录就在那份 EPUB 里
    converted = meta.get("toc_source_path")
    if converted and os.path.exists(str(converted)):
        items, src = read_epub(converted)
        if items:
            return {"items": items, "source": "converted-" + src}
        return {"items": [], "source": "none"}

    if ext == ".epub":
        items, src = read_epub(path)
        return {"items": items, "source": src}
    if ext == ".pdf":
        items, src = read_pdf(path)
        return {"items": items, "source": src}
    if ext == ".fb2":
        items, src = read_fb2(path)
        if items:
            return {"items": items, "source": src}
    if ext == ".txt":
        try:
            text = _read_txt(path)
        except Exception:
            text = ""
        items = split_txt(text, rule)
        return {"items": items, "source": "txt-rule" if items else "none"}
    if ext in (".html", ".htm", ".xhtml"):
        # 结构化来源优先：直接复用转换/阅读共用的 HTML 解析器给出的
        # h1~h3 标题与层级，不另写章节识别规则。桌面端与网页端因此
        # 对同一本 HTML 得到相同章数；没有标题标签时返回空目录。
        try:
            import moxiang_core as core
            d, _err = core.read_html(path)
            chs = (d or {}).get("chapters") or []
            levels = (d or {}).get("chapter_levels") or []
            items = []
            for i, ch in enumerate(chs):
                title = str(ch[0] or "").strip()
                if not title or title == "正文":
                    continue
                items.append({"title": title, "kind": "html",
                              "level": max(1, min(3, int(levels[i] or 1)
                                                  if i < len(levels) else 1))})
            if len(items) >= 2:
                return {"items": items, "source": "html-headings"}
        except Exception as _e:
            _diag.swallow(_e, "moxiang_toc.py:446")
        return {"items": [], "source": "none"}
    # 其它格式（doc 等）没有自带目录可读，靠转换后的 EPUB/HTML 结构化来源
    return {"items": [], "source": "none"}


def _read_txt(path):
    """TXT 读取：与阅读器一致，自动识别常见中文编码。"""
    import moxiang_core as core
    text, err = core.read_txt(path)
    if text is None:
        raise IOError(err or "TXT 读取失败")
    return text


# ---------------------------------------------------------------------------
# 位置定位
# ---------------------------------------------------------------------------
def resolve(items, plain_text, page_offsets=None, spine_offsets=None):
    """把目录项换算成字符位置，写回 item["pos"]。

    page_offsets：[(页号, 字符位置), ...]（PDF 逐页记录）
    spine_offsets：[(EPUB 内部文件名, 字符位置), ...]
    TXT / FB2 没有锚点，用「从上一章之后开始找同名行」的顺序匹配。
    匹配不到时保持 pos=None，阅读器会退回按页码或按比例定位。
    """
    if not items:
        return items
    total = len(plain_text or "")
    page_map = {int(k): int(v) for k, v in (page_offsets or [])}
    spine_map = {str(k): int(v) for k, v in (spine_offsets or [])}

    # 同一个 href 对应多个目录项：Calibre 转出的 EPUB（MOBI/AZW3/DOCX/CHM…）
    # NCX 习惯把整本书放进一个 index_split_000.html，靠 #filepos… 锚点区分，
    # 而 href 去锚点后全变成同一个文件名。spine 起点对每一章都相同，不能当
    # 精确位置（否则目录所有章节都跳到同一处）；这种项改用标题文本定位，
    # 文本也找不到时才退回 spine 起点。
    from collections import Counter as _Counter
    _href_n = _Counter(str(it.get("href") or "") for it in items
                       if it.get("kind") == "spine" and it.get("href"))

    # 先按锚点定位
    for it in items:
        pos = None
        if it.get("kind") == "page" and it.get("page"):
            pos = page_map.get(int(it["page"]))
        elif it.get("kind") == "spine" and it.get("href"):
            href = it["href"]
            pos = spine_map.get(href)
            if pos is None:
                base = os.path.basename(href)
                for k, v in spine_map.items():
                    if os.path.basename(k) == base:
                        pos = v
                        break
        if pos is not None and 0 <= pos <= total:
            if (it.get("kind") == "spine"
                    and _href_n.get(str(it.get("href") or ""), 0) > 1):
                it["_anchor_fallback"] = pos
            else:
                it["pos"] = pos

    # 剩下的（TXT / FB2 / 锚点失配 / 共享 href）按标题顺序在正文里找
    if total:
        # 性能：目录里只有几十到几千个标题，绝大多数正文行不可能命中。
        # 先按标题首字符做便宜预筛，只对这些候选行跑 normalize_line（含正则），
        # 其余行存空标记；同时用两个并行数组代替每行一个元组，省掉百万级
        # 小对象。行序、cursor 语义、匹配口径全部不变，目录跳转位置一致。
        heads = set()
        for it in items:
            if it.get("pos") is None:
                w = normalize_line(it.get("title") or "")
                if w:
                    heads.add(w[0])
        norms = []
        offs = []
        off = 0
        for line in plain_text.splitlines(True):
            head = line.rstrip("\r\n").lstrip(_LINE_STRIP)
            if head and head[0] in heads:
                norms.append(normalize_line(line))
            else:
                norms.append("")
            offs.append(off)
            off += len(line)
        cursor = 0
        for it in items:
            if it.get("pos") is not None:
                cursor = max(cursor, int(it["pos"]))
                continue
            want = normalize_line(it.get("title") or "")
            if not want:
                continue
            hit = None
            for idx in range(cursor, len(norms)):
                text = norms[idx]
                if not text:
                    continue
                if text == want or text.startswith(want):
                    hit = offs[idx]
                    cursor = idx + 1
                    break
            if hit is not None:
                it["pos"] = hit
    # 标题文本没找到的共享 href 项：退回 spine 起点；临时键一律清掉
    for it in items:
        fb = it.pop("_anchor_fallback", None)
        if it.get("pos") is None and fb is not None:
            it["pos"] = fb
    return items


def outline_levels(items):
    """目录项的层级是否真的有层次（用于决定默认展开几层）。"""
    return max([int(i.get("level") or 1) for i in items] or [1])
