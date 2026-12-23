# -*- coding: utf-8 -*-
"""唱片封面 / CD 内页等「多栏、繁体、短文本」图片的 OCR 质量增强。

为什么单独做一层：书本正文页是单栏长行，唱片封面则是两栏曲目表、
繁体（港台版）标题、大字艺术字、编号/时间混排。RapidOCR 的 small 模型
对这种版面的单字识别置信度常常 0.95+，但错在三个地方：

  1) 版面：左右两栏的曲目被 _order_image_ocr_lines 按「同一视觉行」横向
     拼成一行（「良耜葛生」「石板腰鼓蘭洞房」「7:231」），看起来像大量错字；
  2) 繁简：同一张繁体封面里混入简体字（展平图二次识别 / 模型字形不稳），
     如「這位美国女歌手的生命虽然短暂」，读起来就是错字；
  3) 碎片：封面大字被拆成单个字母或半截词（H / B / R / 2HD / RK KNOPFLER），
     低置信度的碎片混进正文。

本模块只在 core.read_image（单张图片输入）里调用，不碰 PDF 扫描页、
不碰 layout_order_lines，因此对整本书转换零影响。所有处理都保守：
只在有明确证据时改动，任何异常都原样返回。
"""
import re

_CJK = re.compile(r"[\u4e00-\u9fff]")
_TIME = re.compile(r"^\d{1,2}[:']\d{2}|^\d+\.\d+$")
_FRAG = re.compile(r"^[\s\W_]*[A-Za-z0-9]{1,2}[\s\W_]*$")


# ---- 简繁判断（复用 moxiang_lexicon 里的 LCMapStringEx 封装） ----
def _s2t(s):
    try:
        import moxiang_lexicon as LX
        return LX._s2t(s)
    except Exception:
        return s


def _t2s(s):
    try:
        import moxiang_lexicon as LX
        return LX._t2s(s)
    except Exception:
        return s


def _script_counts(text):
    """统计一段文字里的「仅繁体字」与「仅简体字」个数。

    一个汉字 c：若 _t2s(c) != c，说明 c 是繁体特有字（如 憶、蓮、暫）；
    若 _s2t(c) != c，说明 c 是简体特有字（如 忆、莲、暂）。
    简繁同形字（人、山、中）两边都相等，不计入，正是我们想要的。
    """
    trad = simp = 0
    for c in text:
        if not _CJK.match(c):
            continue
        try:
            if _t2s(c) != c:
                trad += 1
            elif _s2t(c) != c:
                simp += 1
        except Exception:
            continue
    return trad, simp


def unify_script(text):
    """整页繁简一致性：繁体占绝对多数时把混入的简体字回转繁体，反之亦然。

    只处理「单字转换可逆」的汉字，且要求多数派 >= 3 个字、比例 >= 4 倍；
    比例不够（比如纯英文、简繁本来就混排）一律不动。
    """
    if not text or not _CJK.search(text):
        return text
    trad, simp = _script_counts(text)
    if trad >= 3 and trad >= 4 * max(simp, 1):
        conv = _s2t
    elif simp >= 3 and simp >= 4 * max(trad, 1):
        conv = _t2s
    else:
        return text
    out = []
    for c in text:
        if _CJK.match(c):
            try:
                d = conv(c)
                # 只接受单字→单字、且确实发生简繁切换的转换，
                # 避免把「後/后」这类不可逆映射误伤（LCMapStringEx 是字对字）。
                out.append(d if len(d) == 1 and d != c else c)
            except Exception:
                out.append(c)
        else:
            out.append(c)
    return "".join(out)


# ---- 碎片过滤 ----
def is_fragment(text, score=1.0):
    """低价值的碎片行：单个字母/数字、被裁切的半截词、低置信孤立字。"""
    t = str(text or "").strip()
    if not t:
        return True
    if _TIME.match(t):
        return False
    if len(t) <= 2 and not _CJK.search(t):
        return True
    if len(t) <= 3 and float(score) < 0.80 and not _CJK.search(t):
        return True
    return False


# ---- 栏分组：唱片封面/封底曲目表专用 ----
def _column_split(lines, width):
    """把行按 x 投影切成若干「栏」，返回 [[行, ...], ...]（按栏左边界排序）。

    只在证据充分时切：至少 8 行、存在宽度 >= 画面 4% 的空白间隙、
    且每栏都有 >= 3 行。切不出来返回 None，交给原有排序逻辑。
    """
    n = len(lines)
    if n < 8 or not width or width <= 0:
        return None
    bins = 100
    hist = [0] * bins
    for x0, _y0, x1, _y1, _t in lines:
        a = max(0, min(bins - 1, int(float(x0) / width * bins)))
        b = max(0, min(bins - 1, int(float(x1) / width * bins)))
        for k in range(a, b + 1):
            hist[k] += 1
    # 找连续空白 >= 4 格的间隙（画面 4% 宽）
    gaps, start = [], None
    for k in range(bins):
        if hist[k] == 0:
            if start is None:
                start = k
        else:
            if start is not None:
                if k - start >= 4 and 0 < start < bins - 1:
                    gaps.append((start, k))
                start = None
    if not gaps:
        return None
    edges = [0]
    for a, b in gaps:
        edges.extend((a, b))
    edges.append(bins)
    ranges = [(edges[i], edges[i + 1]) for i in range(0, len(edges), 2)
              if edges[i + 1] > edges[i]] if len(edges) % 2 == 0 else []
    if len(ranges) < 2:
        return None
    groups = [[] for _ in ranges]
    for L in lines:
        cx = (float(L[0]) + float(L[2])) / 2.0
        k = max(0, min(bins - 1, int(cx / width * bins)))
        for gi, (lo, hi) in enumerate(ranges):
            if lo <= k < hi:
                groups[gi].append(L)
                break
    if any(len(g) < 3 for g in groups):
        return None
    return [g for g in groups if g]


def order_cover_lines(lines, width, scores=None):
    """唱片封面类图片的行排序：先分栏，栏内按 y 再按 x，栏间不横向拼接。

    返回 (行文本列表, 是否启用分栏)。不启用时返回 (None, False)，
    core.read_image 会走原来的 _order_image_ocr_lines。
    """
    groups = _column_split(lines, width)
    if not groups:
        return None, False
    med_h = sorted(L[3] - L[1] for L in lines if L[3] > L[1])
    med_h = med_h[len(med_h) // 2] if med_h else 20.0
    tol = max(5.0, med_h * 0.55)
    out = []
    for g in groups:
        ls = sorted(g, key=lambda L: ((L[1] + L[3]) / 2.0, L[0]))
        buf, last_cy = [], None
        for L in ls:
            cy = (L[1] + L[3]) / 2.0
            if buf and last_cy is not None and abs(cy - last_cy) <= tol:
                buf.append(L)
            else:
                if buf:
                    buf.sort(key=lambda L: L[0])
                    out.append(" ".join(str(x[4]) for x in buf))
                buf, last_cy = [L], cy
        if buf:
            buf.sort(key=lambda L: L[0])
            out.append(" ".join(str(x[4]) for x in buf))
    return out, True


def refine_text(text, force=False):
    """对最终成文文本做繁简一致化（默认整页判断，force 时逐行判断）。"""
    if not text:
        return text
    if not force:
        return unify_script(text)
    return "\n".join(unify_script(x) for x in text.split("\n"))


# ---- 低置信行的「行级重识别」 ----
def rerun_low_conf(engine, img, result, threshold=0.85):
    """把置信度偏低的行单独裁出来放大再识别，只接受明显更可信的结果。

    唱片封面（尤其繁体艺术字）里，0.8~0.9 的行往往是真错字，而整页
    重识别会连好行一起换掉；逐行重识别开销小、不扰动其它行。
    result 是 [(box, text, score), ...]；返回同结构的新列表。
    """
    if engine is None or not result or img is None:
        return result
    try:
        import numpy as np
        from PIL import Image, ImageOps, ImageEnhance, ImageFilter
    except Exception:
        return result
    h, w = img.shape[:2]
    out = []
    changed = 0
    for item in result:
        try:
            box, text, score = item[0], str(item[1]), float(item[2])
        except Exception:
            out.append(item)
            continue
        if (score >= threshold or len(text.strip()) < 2
                or not _CJK.search(text)):
            out.append(item)
            continue
        try:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            x0, x1 = max(0, int(min(xs)) - 4), min(w, int(max(xs)) + 5)
            y0, y1 = max(0, int(min(ys)) - 4), min(h, int(max(ys)) + 5)
            if x1 - x0 < 8 or y1 - y0 < 8:
                out.append(item)
                continue
            crop = img[y0:y1, x0:x1]
            im = Image.fromarray(crop[:, :, :3] if getattr(crop, "ndim", 0) == 3 else crop)
            im = im.resize((im.width * 2, im.height * 2), Image.LANCZOS)
            if im.mode != "L":
                im = im.convert("L")
            im = ImageOps.autocontrast(im, cutoff=1)
            im = im.filter(ImageFilter.UnsharpMask(radius=1.0, percent=120, threshold=2))
            r = engine(np.asarray(im.convert("RGB")))
            if hasattr(r, "txts") and r.txts is not None and len(r.txts):
                txts, scores = r.txts, r.scores
                best = max(range(len(txts)), key=lambda i: float(scores[i]))
                nt, ns = str(txts[best]), float(scores[best])
                # 只接受「更可信且内容相近」的结果，防止把碎片换成不相干文字
                if ns > score + 0.04 and abs(len(nt.strip()) - len(text.strip())) <= 2 \
                        and nt.strip():
                    out.append((box, nt, ns))
                    changed += 1
                    continue
        except Exception:
            pass
        out.append(item)
    return out
