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
# 曲目编号：唱片封底常把「01.」「3」单独检测成一个框，置信度还偏低。
# 它们是目录信息，不是艺术字碎片，一律保留。
_TRACKNO = re.compile(r"^\d{1,2}\s*[.、．)）]?\s*$")
# 曲目行开头把「一」认成破折号（红色细笔画横），如「01. —水隔天涯」。
_LEAD_DASH = re.compile(r"^(\d{1,3}\s*[.、．]?\s*)[—–－]\s*(?=[\u4e00-\u9fff])")
_ORPHAN_PREFIX = re.compile(r"^(ISRC|ISBN)\s*$", re.I)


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
# 唱片封面上常见、只有两三个字母却确实有效的介质 / 规格标识。
# 这些框经常被检测成独立小框，丢掉后封底信息就少一行（真实 F 盘样本里
# 出现过 PHILIPS 封面单独一个「CD」框被 is_fragment 当成碎片删掉）。
_MEDIA_TAG = re.compile(
    r"^(?:CD|LD|VCD|DVD|SACD|DTS|HQ|LP|EP|XRCD|LPCD|HDCD|K2HD|UHQ|MQA|SHM|"
    r"BD|AAD|ADD|DDD|Stereo|MONO|STEREO)\s*\d*$", re.I)


def is_fragment(text, score=1.0):
    """低价值的碎片行：单个字母/数字、被裁切的半截词、低置信孤立字。"""
    t = str(text or "").strip()
    if not t:
        return True
    if _TIME.match(t):
        return False
    # 曲目编号即便只有 1~3 个字符、置信度低，也是有效目录信息。
    if _TRACKNO.match(t):
        return False
    # 介质 / 规格标识是有效信息，不能按「单个字母」误删。
    if _MEDIA_TAG.match(t):
        return False
    if len(t) <= 2 and not _CJK.search(t):
        return True
    if len(t) <= 3 and float(score) < 0.80 and not _CJK.search(t):
        return True
    return False


def is_junk_line(text):
    """成文后的「字母沙拉」行：大片孤立单字母被同行合并出来的图形噪声。

    封面上的笔刷、色块、花纹常被检测成一堆 1~2 个字母的碎片，排序后
    拼成「o   i  a  fe    e   teter」「Be       o    t   ay」这类行。
    只在「无汉字、至少 4 个词、七成以上是 1~2 字符短词、没有长单词」时
    判定为噪声；正常英文标题（含长单词）与含汉字的曲目行一律不动。

    F 盘真实唱片图里还发现一类误删：全是短词的**信息行**被当成沙拉，
    例如「Nos. 16, 24, 25, 26 and 27」「in D major, op. 43」「CD 1 2 3」。
    真正的图形噪声几乎不含数字与标点，故含数字或标点时一律保留。
    """
    t = str(text or "").strip()
    if not t or _CJK.search(t) or len(t) < 4:
        return False
    if re.search(r"[0-9]", t) or re.search(r"[^\w\s]", t):
        return False
    toks = t.split()
    if len(toks) < 4:
        return False
    alnum = [re.sub(r"\W", "", x) for x in toks]
    short = sum(1 for x in alnum if len(x) <= 2)
    return short / float(len(toks)) >= 0.7 and not any(len(x) >= 7 for x in alnum)


def join_orphan_prefixes(text):
    """把被切开的「ISRC」「ISBN」前缀与下一行编号重新拼回去。

    唱片封底小字里这些前缀常单独成一个框；行合并收紧后可能与编号分家，
    只在下一行确实以编号/字母代码开头（不以汉字开头）时合并。
    """
    lines = str(text or "").split("\n")
    out, i = [], 0
    while i < len(lines):
        cur = lines[i].strip()
        nxt = lines[i + 1].lstrip() if i + 1 < len(lines) else ""
        if _ORPHAN_PREFIX.match(cur) and nxt and not _CJK.search(nxt[:4]):
            out.append(cur + " " + nxt)
            i += 2
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def fix_track_text(text):
    """曲目行开头的破折号回改成「一」，并接好被切开的标准编号前缀。"""
    t = str(text or "")
    t = "\n".join(_LEAD_DASH.sub(r"\g<1>一", x) for x in t.split("\n"))
    return join_orphan_prefixes(t)


def clean_text(text):
    """唱片图片成文后的保守清理：去图形噪声行 + 曲目行微调。"""
    if not text:
        return text
    lines = [x for x in str(text).split("\n") if not is_junk_line(x)]
    return fix_track_text("\n".join(lines))


def attach_track_numbers(lines, width=None):
    """把单独成框的曲目编号并回同一行右侧的曲名框。

    唱片封底常把「01」「02」印在左侧独立一列，OCR 检测成独立小框且基线
    比曲名低半行；旧流程会把它当碎片丢掉（曲目没编号），或收紧行合并后
    单独占一行（编号与曲名分家，读屏念起来更乱）。这里只在「至少 3 个
    独立编号 + 右侧近距离有含汉字的曲名框 + 纵向在同一行」时把编号
    前置到曲名文本里，并删掉编号框；证据不足一律原样返回。
    """
    nums = [i for i, L in enumerate(lines)
            if _TRACKNO.match(str(L[4]).strip())]
    if len(nums) < 3:
        return lines
    hs = sorted(L[3] - L[1] for L in lines if L[3] > L[1])
    med_h = hs[len(hs) // 2] if hs else 20.0
    max_dx = max(60.0, med_h * 5.0)
    tol_y = max(12.0, med_h * 1.3)
    drop, merged = set(), {}
    for i in nums:
        L = lines[i]
        nx1, ncy = float(L[2]), (float(L[1]) + float(L[3])) / 2.0
        best, best_key = None, None
        for j, M in enumerate(lines):
            if j in nums or j in merged or j in drop:
                continue
            t = str(M[4]).strip()
            if not _CJK.search(t) or _TIME.match(t) or _TRACKNO.match(t):
                continue
            dx = float(M[0]) - nx1
            if dx < -4.0 or dx > max_dx:
                continue
            mcy = (float(M[1]) + float(M[3])) / 2.0
            dy = abs(ncy - mcy)
            if dy > tol_y:
                continue
            # 编号框基线通常比曲名低半行，纵向距离相近时优先取「上方」
            # 的曲名，避免整列编号错位一行（01 配到第二首歌）。
            key = (0 if ncy > mcy else 1, dy, dx)
            if best_key is None or key < best_key:
                best, best_key = j, key
        if best is None:
            continue
        M = lines[best]
        merged[best] = "%s %s" % (str(L[4]).strip(), str(M[4]).strip())
        drop.add(i)
    if not merged:
        return lines
    # 大多数编号都并回曲名后，剩下没配上的孤立编号多半是别处的装饰数字，
    # 单独占一行反而干扰阅读；一并删掉（只在确实成表时才这么做）。
    if len(merged) >= 3:
        drop.update(nums)
    out = []
    for i, L in enumerate(lines):
        if i in drop:
            continue
        if i in merged:
            out.append((L[0], L[1], L[2], L[3], merged[i]))
        else:
            out.append(L)
    return out


# ---- 跨栏合并框：检测模型的「双栏同行连成一个框」 ----
def _engine_items(out):
    """把 v6 对象 / v3 二元组统一成 [(box, text, score), ...]。"""
    if hasattr(out, "boxes") and hasattr(out, "txts"):
        if out.boxes is None or out.txts is None:
            return []
        return list(zip(out.boxes, out.txts, out.scores))
    if isinstance(out, tuple):
        return out[0] or []
    return out or []


def _box_line(item):
    try:
        box, text, score = item[0], str(item[1]), float(item[2])
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        return (min(xs), min(ys), max(xs), max(ys), text, score, item)
    except Exception:
        return None


def _x_hist_gaps(lines, width, bins=100, min_cells=2):
    hist = [0] * bins
    for L in lines:
        a = max(0, min(bins - 1, int(float(L[0]) / width * bins)))
        b = max(0, min(bins - 1, int(float(L[2]) / width * bins)))
        for k in range(a, b + 1):
            hist[k] += 1
    gaps, start = [], None
    for k in range(bins):
        if hist[k] == 0:
            if start is None:
                start = k
        else:
            if start is not None:
                if k - start >= min_cells and 18 <= start < bins - 8:
                    gaps.append((start, k))
                start = None
    return gaps


def split_wide_boxes(engine, img, result):
    """把「左右两栏同一视觉行被检测成一个超宽框」的框切开重识别。

    PP-OCR 的检测模型在紧凑双栏版面（书页、唱片封底曲目表）上，偶尔把
    左右两栏同一高度的文字连成一个横跨整页的框，识别结果就成了
    「左栏前半句 + 右栏另一句」这种看似大量错字的串行。后处理排序无法
    拆开框内文字，只能回到原图：先用其它窄框的 x 投影找到贯穿版面的
    空白竖带，再把超宽框按竖带切成左右两片分别识别，坐标映射回原图。

    只在证据充分时动手：>= 6 个框、>= 4 个窄框、空白竖带两侧各 >= 3 个
    窄框且有 >= 2 对同高行、宽框本身高度接近普通行高；两片识别出的文字
    总长度还必须与原文本相近。证据不足或任何异常都原样返回。
    """
    if engine is None or img is None or not result:
        return result
    try:
        h, w = img.shape[:2]
        if w < 400 or h < 120:
            return result
        ls = [x for x in (_box_line(it) for it in result) if x]
        if len(ls) < 6:
            return result
        narrow = [L for L in ls if (L[2] - L[0]) < w * 0.55]
        if len(narrow) < 4:
            return result
        hs = sorted(L[3] - L[1] for L in ls if L[3] > L[1])
        med_h = hs[len(hs) // 2] if hs else 20.0
        gaps = _x_hist_gaps(narrow, w)
        if not gaps:
            return result
        # 真正的「双栏同行被连成一个框」通常一次影响多行；只有一个超宽框
        # 时多半只是页面底部的一条英文版权长句，切开反而把句子拆成三段。
        wide_c = [L for L in ls
                  if (L[2] - L[0]) >= w * 0.62 and len(L[4].strip()) >= 8
                  and (L[3] - L[1]) <= max(40.0, med_h * 2.2)]
        if len(wide_c) < 2:
            return result
        best = None
        for a, b in gaps:
            cut = (a + b) / 2.0 / 100 * w
            left = [L for L in narrow if (L[0] + L[2]) / 2.0 < cut]
            right = [L for L in narrow if (L[0] + L[2]) / 2.0 > cut]
            if len(left) < 3 or len(right) < 3:
                continue
            # 两栏行数应大致均衡；「一列时长 + 一整页曲目」这类不对称版面
            # 的宽框往往只是横跨全页的版权长句，不是跨栏串行。
            if min(len(left), len(right)) < 0.35 * max(len(left), len(right)):
                continue
            tol = max(8.0, med_h * 0.9)
            used, pairs = set(), 0
            for L in left:
                cy = (L[1] + L[3]) / 2.0
                for j, M in enumerate(right):
                    if j not in used and abs(cy - (M[1] + M[3]) / 2.0) <= tol:
                        used.add(j)
                        pairs += 1
                        break
            if pairs >= 2 and (best is None or (b - a) > (best[1] - best[0])):
                best = (a, b, cut, left, right, tol)
        if best is None:
            return result
        _a, _b, cut, left, right, tol = best
        # 注意：跨栏合并框所在的那一行，左右两栏本来就都被并进这个框里，
        # 因此不能要求「同高还有左右窄框」；全局的栏缝 + 同高配对证据已足够。
        out, changed = [], 0
        for L in ls:
            x0, y0, x1, y1, text, score, item = L
            wide = ((x1 - x0) >= w * 0.62 and x0 < cut < x1
                    and len(text.strip()) >= 8
                    and (y1 - y0) <= max(40.0, med_h * 2.2))
            if not wide:
                out.append(item)
                continue
            try:
                yy0, yy1 = max(0, int(y0) - 3), min(h, int(y1) + 4)
                xx0, xx1 = max(0, int(x0) - 3), min(w, int(x1) + 4)
                pieces = []
                for lo, hi, ox in ((xx0, int(cut), xx0),
                                   (int(cut), xx1, int(cut))):
                    crop = img[yy0:yy1, lo:hi]
                    if crop.size == 0 or crop.shape[1] < 12 or crop.shape[0] < 8:
                        pieces.append([])
                        continue
                    got = []
                    for it in _engine_items(engine(crop)):
                        bl = _box_line(it)
                        if bl and str(bl[4]).strip():
                            got.append((bl[0] + ox, bl[1] + yy0, bl[2] + ox,
                                        bl[3] + yy0, str(bl[4]).strip(), float(bl[5])))
                    got.sort(key=lambda q: q[0])
                    pieces.append(got)
                if not pieces[0] or not pieces[1]:
                    out.append(item)
                    continue
                la = " ".join(x[4] for x in pieces[0])
                rb = " ".join(x[4] for x in pieces[1])
                n0 = len(text.strip())
                if not (0.55 * n0 <= len(la) + len(rb) <= 1.6 * n0 + 6
                        and len(la) <= n0 + 4 and len(rb) <= n0 + 4):
                    out.append(item)
                    continue
                for got in pieces:
                    for (gx0, gy0, gx1, gy1, gt, gs) in got:
                        box = [(gx0, gy0), (gx1, gy0), (gx1, gy1), (gx0, gy1)]
                        out.append((box, gt, gs))
                changed += 1
            except Exception:
                out.append(item)
        return out if changed else result
    except Exception:
        return result


# ---- 栏分组：唱片封面/封底曲目表专用 ----
def _column_split(lines, width):
    """把行按 x 投影切成若干「栏」，返回 [[行, ...], ...]（按栏左边界排序）。

    只在证据充分时切：至少 8 行、画面中部存在宽度 >= 2% 的空白间隙、
    每栏都有 >= 3 行，且左右两栏有 >= 2 对「同一视觉高度」的文字行。
    切不出来返回 None，交给原有排序逻辑。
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
    # 找连续空白 >= 2 格的间隙；只要画面中部的内部间隙（页边空白不算栏缝）
    gaps, start = [], None
    for k in range(bins):
        if hist[k] == 0:
            if start is None:
                start = k
        else:
            if start is not None:
                if k - start >= 2 and 18 <= start < bins - 8:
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
    # 双栏的决定性证据：左右栏存在同一视觉高度的行（>= 2 对）。
    # 单栏书页偶尔也会出现一条窄空白带（缩进/短行），但没有左右配对，
    # 这样就不会被误切成「先读完整左半、再读完整右半」。
    if len(groups) == 2:
        hs = sorted(L[3] - L[1] for L in lines if L[3] > L[1])
        med_h = hs[len(hs) // 2] if hs else 20.0
        tol = max(8.0, med_h * 0.9)
        left = sorted(((L[1] + L[3]) / 2.0) for L in groups[0])
        right = sorted(((L[1] + L[3]) / 2.0) for L in groups[1])
        pairs, used, dys = 0, set(), []
        for a in left:
            for j, b in enumerate(right):
                if j not in used and abs(a - b) <= tol:
                    used.add(j)
                    pairs += 1
                    dys.append(abs(a - b))
                    break
        if pairs < 2:
            return None
        # 斜拍 / 透视图里两栏基线整体错开，配对行的中心差会明显大于字高；
        # 这种版面强行分栏会把左右栏文字按错位的 y 拼在一起，宁可回退到
        # 原来的行排序（它至少不会把不同栏的长句并成一行）。
        dys.sort()
        if dys[len(dys) // 2] > max(10.0, med_h * 0.45):
            return None
    return [g for g in groups if g]


def _intra_two_columns(group, med_h):
    """判断某一「栏」内部是否还藏着没切开的左右两栏。

    边缘碎片不再被误删后，x 直方图会多出版权 / 厂牌窄栏，_column_split
    有时只把它切出去，真正的左右双栏却全留在同一个组里；这时栏内排序
    会把「YOU ARE」「ALL RIGHT」这类左右同高行拼成一行，反而比不分栏更糟。
    组内左半 / 右半还有 >= 2 对同高度行时，判定为「没切干净」，整体回退。
    """
    n = len(group)
    if n < 6:
        return False
    xs = [(float(L[0]) + float(L[2])) / 2.0 for L in group]
    mid = (min(xs) + max(xs)) / 2.0
    left = [(L[1] + L[3]) / 2.0 for L, x in zip(group, xs) if x < mid]
    right = [(L[1] + L[3]) / 2.0 for L, x in zip(group, xs) if x >= mid]
    if len(left) < 2 or len(right) < 2:
        return False
    tol = max(8.0, med_h * 0.9)
    used, pairs = set(), 0
    for a in sorted(left):
        for j, b in enumerate(sorted(right)):
            if j not in used and abs(a - b) <= tol:
                used.add(j)
                pairs += 1
                break
    return pairs >= 2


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
    # 没切干净的组宁可整体回退，也不要把两栏同高行横向拼成一行。
    if any(_intra_two_columns(g, med_h) for g in groups):
        return None, False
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
