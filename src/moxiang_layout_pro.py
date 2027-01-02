# -*- coding: utf-8 -*-
"""扫描版书刊的版面重建（转换工坊与阅读器共用）。

把 OCR 的「行坐标」还原成可读的阅读顺序：

  · 多栏正文：先按「横跨全宽的横条」（大标题、跨栏图注）把页面切成水平带，
    带内再按行左边界聚类分栏，栏内按行距与首行缩进合并成自然段；
    同一段被栏缝切开时自动接上。不做水平带切分，跨栏大标题会把上下两个
    不同的栏组压成同一簇，段序就乱了（读到一半跳到另一篇的开头）。
  · 无线框表格：杂志的配置表没有线框，靠「价格/型号/纯数字片段」横向吸收
    邻接文字长成表格，按视觉行对齐输出，型号与价格不会再错位。
  · 插图：只裁「有墨且不被正文覆盖」的块；框内正文面积占比 <= 8%，
    单图 <= 30% 页面积。整页缩略图会把正文再印一遍，视觉上像重复一页，
    翻页还要多解一张大图，所以一律不生成。

对外只有一个入口 build_page()，返回 [(kind, data)]：
    ("h", 标题)        ("p", 自然段)      ("table", [行文本, ...])
    ("img", (x0,y0,x1,y1))
坐标与传入的 lines 同空间（渲染像素）。
"""
import re

W_TOL_RATIO = 0.022        # 左边界聚类容差（相对页宽）：OCR 行框起点会抖动
                           # 40~50 像素，容差太小会把同一栏切成两栏，栏序就乱了
FULL_W_RATIO = 0.62        # 判定「横跨全宽」的宽度阈值
SPREAD_SPLIT = True        # 横排跨页拼版自动切版（detect_spread）；出了问题
                           # 可以先关掉这一项，回到「整页当一页排」的旧行为
HEADER_RATIO = 0.085       # 页眉带（页面顶部比例）
FOOTER_RATIO = 0.065       # 页脚带
# 3.6.24：PDF→EPUB 误把普通短段当小标题（OCR 行框高度有抖动，1.28 倍就会
# 误判）。标题必须明显大于正文、且不能带句末标点，比例收紧到 1.42。
HEAD_RATIO = 1.42
PARA_END = "。！？…”』」》!?."

# 3.6.31：标题形态判据（唯一一份，供版面重建与 EPUB 导出口共用）。
# 之前只查「句末标点/图注/过长」，PDF 版面把一行行正文碎片判成 h 时，
# 这些碎片大多不带句末标点，于是 EPUB 里出现几千条 <h2>，读屏按 H 键
# 跳标题、标题列表全被正文淹没。判据改为「必须像标题」：
# 不含句中/句末停顿标点、不含括号补充/&、引号书名号成对、不以虚词或
# 截断符号收尾。宁可少一个标题，也不能让正文混进标题导航。
_TITLE_PUNCT = "，、；：。！？…,;:!?"
_TITLE_WEAK_TAIL = set("的了在和与及并而则也就都等把被从使为对以之其且或但"
                       "更很还最将于让给同朝向按其被将且或上中下里外间")
_TITLE_PAIRS = (("“", "”"), ("‘", "’"), ("《", "》"), ("（", "）"), ("(", ")"),
                ("【", "】"), ("[", "]"))
# 正文功能词：长行里出现这些词基本是被 OCR 切断的一行正文，不是标题。
_TITLE_BODY_FUNC = re.compile(
    r"因为|由于|所以|如果|虽然|但是|而且|并且|其中|可以|可能|出现|进行|通过"
    r"|根据|关于|对于|以及|已经|将要|主要|通常|例如|如图|如下|所示")


def title_like_text(s, max_len=32):
    """像不像一个独立标题：只做文本形态判断，不涉及字号/坐标。"""
    s = str(s or "").strip()
    if not s or len(s) > max_len or len(s) < 2:
        return False
    if not re.search(r"[A-Za-z\u4e00-\u9fff]", s):
        return False
    if re.match(r"^(图|表|Figure|Fig\.?|Table)\s*[\d一二三四五六七八九十]", s, re.I):
        return False
    if len(s) >= 12 and _TITLE_BODY_FUNC.search(s):
        return False
    if any(c in _TITLE_PUNCT for c in s):
        # 行首编号小标题「二、给CPU降温」「3. 修改数据地图」是明确标题，
        # 只放行编号后的那个顿号/句点；句中再出现停顿标点仍是正文。
        m = re.match(r"^[（(]?[0-9零〇一二三四五六七八九十百]{1,3}\s*[、.．)）]\s*", s)
        rest = s[m.end():] if m else ""
        if not (m and rest and not any(c in _TITLE_PUNCT for c in rest)):
            return False
    if any(c in s for c in "（）()[]【】&"):
        return False
    if s[-1] in "…-–~～·./\\|" or s[-1] in _TITLE_WEAK_TAIL:
        return False
    for a, b in _TITLE_PAIRS:
        if s.count(a) != s.count(b):
            return False
        # 数量成对还不够：先闭后开（器”或“我的电）是句子中间截断的碎片
        if a in s and b in s and s.index(b) < s.index(a):
            return False
    return True

# 插图判据
FIG_MIN_AREA = 0.030       # 至少占整页 3%
FIG_MIN_INK = 0.14         # 框内深色像素占比下限
FIG_MAX_BODY = 0.08        # 框内正文面积占比上限
FIG_MAX_AREA = 0.30        # 单图最大占页面积

NUM_RE = re.compile(r"^[\d\.,]+$|^[\d\.]+\s*(元|fps|分|秒|%|KB/s|MB/s|GB|MB|TB|W)$")


def is_num(t):
    return bool(NUM_RE.match(t.strip()))


def han(t):
    return sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")


def punct(t):
    return sum(1 for ch in t if ch in "，。、；：！？”’》")


# ---------------------------------------------------------------------------
# 基础几何
# ---------------------------------------------------------------------------
def median_height(lines):
    hs = sorted(l[3] - l[1] for l in lines)
    return hs[len(hs) // 2] if hs else 20


def group_rows(lines, med_h):
    """按 y 重叠把行合并成视觉行，行内片段按 x 排序。"""
    order = sorted(lines, key=lambda l: ((l[1] + l[3]) / 2.0, l[0]))
    rows, cur = [], []
    for ln in order:
        cy = (ln[1] + ln[3]) / 2.0
        if cur:
            prev = sum((c[1] + c[3]) / 2.0 for c in cur) / len(cur)
            if cy - prev > med_h * 0.62:
                rows.append(sorted(cur, key=lambda l: l[0]))
                cur = [ln]
                continue
        cur.append(ln)
    if cur:
        rows.append(sorted(cur, key=lambda l: l[0]))
    return rows


def drop_header_footer(lines, W, H, med_h):
    """页眉页脚只丢「短行」：刊名、版号、页码都在顶部/底部，长行可能是正文首行。"""
    keep = []
    for l in lines:
        short = (l[2] - l[0]) < W * 0.32 and (l[3] - l[1]) <= med_h * 1.35
        if short and (l[3] < H * HEADER_RATIO or l[1] > H * (1.0 - FOOTER_RATIO)):
            continue
        keep.append(l)
    return keep


# ---------------------------------------------------------------------------
# 无线框表格
# ---------------------------------------------------------------------------
def _box_overlap(box, boxes):
    """box 被 boxes 覆盖的最大比例（按面积）。"""
    x0, y0, x1, y1 = box
    area = max(1.0, (x1 - x0) * (y1 - y0))
    best = 0.0
    for b in boxes or ():
        ix = min(x1, b[2]) - max(x0, b[0])
        iy = min(y1, b[3]) - max(y0, b[1])
        if ix > 0 and iy > 0:
            best = max(best, ix * iy / area)
    return best


def find_tables(rows, W, med_h, img_boxes=None):
    """连续 3 行以上出现纯数字/价格片段才认表；正文页不会长这样，误判率低。"""
    num_rows = [any(is_num(f[4]) for f in r) for r in rows]
    gap_max = W * 0.12
    out = []
    i, n = 0, len(rows)
    while i < n:
        if not num_rows[i]:
            i += 1
            continue
        j = i
        while j + 1 < n:
            if num_rows[j + 1]:
                j += 1
            elif j + 2 < n and num_rows[j + 2]:
                j += 2
            else:
                break
        if j - i + 1 < 3:
            i = j + 1
            continue
        ids = set()
        nums = [f for r in rows[i:j + 1] for f in r if is_num(f[4])]
        # 横向范围只用表格自身数字格的左右边界，外扩一点点。
        # 原来左边扩 0.30 页宽，而报纸常是「左栏正文 + 右栏表格」并排，
        # 这一扩就把左栏正文整行圈进表格，正文从书里消失（读到一半跳一段）。
        lo_x = min(f[0] for f in nums) - W * 0.05
        hi_x = max(f[2] for f in nums) + W * 0.04
        for k in range(i, j + 1):
            row = rows[k]
            flags = [is_num(f[4]) for f in row]
            if not any(flags):
                continue

            def cell_ok(f):
                """单元格样式：短、窄、不以标点结尾；型号里字母数字多的片段也算。

                必须同时卡「长度」和「宽度」：正文行里常带英文型号（「Xeon E5
                处理器主要定位于」），只看字母占比会被当成表格格子吸收，整行
                正文随之从书里消失，读者看到的就是「读到一半跳了一段」。
                表格格子都是短词，宽度一般不超过栏宽的 14%。
                """
                t = f[4]
                if len(t) > 20 or (f[2] - f[0]) > W * 0.14:
                    return False
                if t and t[-1] in "。，、；：！？”』」":
                    return False
                alnum = sum(1 for ch in t if ch.isascii() and ch.isalnum())
                if alnum / max(1, len(t)) > 0.35:
                    return True
                return han(t) < 14

            keep = [False] * len(row)
            for idx, f in enumerate(row):
                if not flags[idx]:
                    continue
                keep[idx] = cell_ok(f)
                p = idx
                while p > 0 and (row[p][0] - row[p - 1][2]) < gap_max:
                    if not cell_ok(row[p - 1]):
                        break
                    p -= 1
                    keep[p] = True
                p = idx
                while p + 1 < len(row) and (row[p + 1][0] - row[p][2]) < gap_max:
                    if not cell_ok(row[p + 1]):
                        break
                    p += 1
                    keep[p] = True
            for idx, f in enumerate(row):
                if keep[idx] and lo_x <= f[0] <= hi_x:
                    ids.add(id(f))
        cells = [f for r in rows[i:j + 1] for f in r if id(f) in ids]
        if len(cells) < 6:
            i = j + 1
            continue
        # 饼图、柱图的刻度数字和围绕图的图注会凑成「假表格」，把整片正文吸走。
        # 落在彩色图块里的文字一律不建表，交回正文/文本流处理。
        _tb = (min(f[0] for f in cells), min(f[1] for f in cells),
               max(f[2] for f in cells), max(f[3] for f in cells))
        if img_boxes and _box_overlap(_tb, img_boxes) > 0.45:
            i = j + 1
            continue
        # 真表格的列左边界必须上下对齐（同一列起点在一半以上的行里重复出现）。
        # 图文混排的报纸版面里，图注、刻度、正文碎片凑出的「表」每一行起点
        # 都不同，用这一条整体否掉，比逐格收紧安全得多。
        xs = sorted(f[0] for f in cells)
        ctol = W * 0.02
        cl = cluster_positions(xs, ctol)
        nrow = len(rows[i:j + 1])
        need = max(2, int(round(nrow * 0.50)))
        strong = [c for c in cl
                  if sum(1 for x in xs if abs(x - c) <= ctol) >= need]
        if len(strong) < 2:
            i = j + 1
            continue
        top_y = min(f[1] for f in cells)
        bot_y = max(f[3] for f in cells)
        # 表头、「合计」这类不含数字的行，落在表格纵横向范围内也并入
        k0, k1 = max(0, i - 2), min(n, j + 3)
        for k in range(k0, k1):
            for f in rows[k]:
                # 只按格子样式并入：带数字的正文行（「Xeon E5 处理器主要定位于」）
                # 以前靠 is_num 绕过长度/宽度限制混进表格，这是丢正文的主因之一。
                if (lo_x <= f[0] <= hi_x
                        and top_y - med_h * 2.0 <= f[1] <= bot_y + med_h * 0.8
                        and cell_ok(f)):
                    ids.add(id(f))
        cells = [f for r in rows[k0:k1] for f in r if id(f) in ids]
        out.append({"ids": ids, "rows": rows[k0:k1],
                    "top": min(f[1] for f in cells),
                    "bottom": max(f[3] for f in cells)})
        i = j + 1
    return out


def table_lines(tbl):
    """表格按视觉行输出：一格一格用「，」连起来，行与行之间换行。"""
    ids = tbl["ids"]
    out = []
    for r in tbl["rows"]:
        cells = [f[4].strip() for f in r if id(f) in ids and f[4].strip()]
        if cells:
            out.append("，".join(cells))
    return out


def table_bboxes(tables):
    boxes = []
    for t in tables:
        fr = [f for r in t["rows"] for f in r if id(f) in t["ids"]]
        if fr:
            boxes.append((min(f[0] for f in fr), min(f[1] for f in fr),
                          max(f[2] for f in fr), max(f[3] for f in fr)))
    return boxes


# ---------------------------------------------------------------------------
# 分栏与段落
# ---------------------------------------------------------------------------
def cluster_positions(vals, tol):
    vals = sorted(vals)
    groups = []
    for v in vals:
        if groups and v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def split_columns(lines, W):
    """按行左边界聚类成栏。

    判据分两步，缺一不可：
      ① 左边界容差聚类（OCR 的行框起点会抖 40~50 像素，容差给到 2.2% 页宽）；
      ② 逐簇判断它是不是「真正的新栏」：起点必须落在**前一栏右边界之外**。
         缩进首行、图注、表格型号行的起点都落在前一栏的横向范围里，只是
         起点缩进了一两个字，它们属于前一栏，不能各自成栏。

    只按①分栏时，右栏里「对于这类配置来说…」这类缩进行会和本栏正文
    拆成两簇，按 x 排序后整段被甩到页尾，读起来就是「读到一半跳回上面」。
    """
    if not lines:
        return []
    tol = W * W_TOL_RATIO
    starts = cluster_positions([l[0] for l in lines], tol)
    if len(starts) < 2:
        return [{"x0": min(l[0] for l in lines), "lines": lines}]
    cols = []
    for s in starts:
        seg = [l for l in lines if abs(l[0] - s) <= tol]
        if seg:
            cols.append({"x0": s, "lines": seg})
    cols.sort(key=lambda c: c["x0"])
    merged = []
    for c in cols:
        if merged:
            prev = merged[-1]
            xs = sorted(l[2] for l in prev["lines"])
            prev_right = xs[len(xs) // 2]        # 前一栏的右边界（中位数）
            if c["x0"] <= prev_right + tol * 0.5:
                prev["lines"].extend(c["lines"])
                continue
        merged.append(c)
    return merged


def _label_like(t):
    """图注、型号、参数行：短、没有句末标点、很少汉字或带型号。

    这类行是表格格子、配置单型号、测试成绩（航嘉冷静王标准版 /
    9.1fps(DX10 模式) / Intel Pentium G620 / 《天堂2.5》1280×720、低画质）。
    它们夹在正文行之间，若按普通行合并，会和正文句子粘成
    「…如何AMD A4-3400 SeriesAMD APU A4-3400入门级高性价比机型…」这种
    读不通的怪段，读到一半就像跳到别处。所以见到就断开段落。
    """
    s = str(t).strip()
    if not s or len(s) > 22:
        return False
    if s[-1] in "。！？”』」":
        return False
    if punct(s) >= 1:
        return False                       # 带逗号的是正常句子，不是标签
    alnum = sum(1 for ch in s if ch.isascii() and ch.isalnum())
    if alnum >= 3 and alnum / len(s) >= 0.3:
        return True                        # 型号/单位：AMD A4-3400、9.1fps
    return han(s) <= 10                    # 短标签：航嘉冷静王标准版


def merge_paras(lines, col_x0, med_h, char_w, right=None, with_y=False):
    """栏内按行距、首行缩进、「上一行是否满行」合并自然段。

    返回 [(文本, 是否缩进, 是否大字号, 是否满行)]；with_y=True 时每项再
    附加「该段首行的 y 坐标」，供 build_page 把插图/表格按真实版面位置插入，
    旧调用方不传该参数时返回值逐字不变。
    只看「上一行末尾有没有句号」会把
    段中行当成段末（引号、逗号结尾的行很多），所以再加一条：上一行撑满到
    栏右边界才可能是段中行；段落最后一行通常不满。栏右边界取中位数，
    个别超长行（含英文、跨栏）会把 max 拉偏，导致整栏每行都判成段末。

    缩进只在「上一行没顶到右边界」时才算新段：OCR 行框会左右抖 40~50 像素，
    有时把一行末尾两个字（「…性能出色，」的「色，」）划到下一行开头，这时
    本行看起来缩进了，其实还是同一段。只认缩进就会把一句话切成两段，
    用户读起来就是「话说一半跳到下一段」。
    """
    seq = sorted(lines, key=lambda l: ((l[1] + l[3]) / 2.0, l[0]))
    if right is None and seq:
        xs = sorted(l[2] for l in seq)
        right = xs[len(xs) // 2]

    def _full(x1):
        """这一行是否撑满到栏右边界（判定「这一段还没写完」的唯一依据）。"""
        return right is not None and x1 is not None and x1 >= right - char_w * 2.2

    # 版眉、栏目名这类短行有时被排进正文中间，把一句话切成两半：
    # 「…对业界的观察与思」+「以旧换新」+「考之外，又新增了…」。
    # 四个条件同时成立才当插入物丢掉：短、非大字、上一行撑满且没收尾、
    # 下一行不缩进（是续文）。同时满足几乎只出现在版眉上。
    if right is not None and len(seq) >= 3:
        drop = set()
        for i in range(1, len(seq) - 1):
            a, m, b = seq[i - 1], seq[i], seq[i + 1]
            t = m[4].strip()
            if not t or len(t) > 8 or han(t) > 6:
                continue
            if (m[3] - m[1]) > med_h * HEAD_RATIO:
                continue
            if a[2] < right - char_w * 2.2:
                continue
            if a[4].strip()[-1:] in PARA_END:
                continue
            if (b[0] - col_x0) > char_w * 1.1:
                continue
            drop.add(id(m))
        if drop:
            seq = [l for l in seq if id(l) not in drop]

    paras, buf, buf_y, last_y, last_x1, buf_indent, buf_big = [], "", None, None, None, True, False

    def _para(text, indented, big, y, full=None):
        item = (text, indented, big, _full(last_x1) if full is None else full)
        return item + (y,) if with_y else item

    for ln in seq:
        t = ln[4].strip()
        if not t:
            continue
        cy = (ln[1] + ln[3]) / 2.0
        indented = (ln[0] - col_x0) > char_w * 1.1
        big = (ln[3] - ln[1]) > med_h * HEAD_RATIO
        gap_big = last_y is not None and (cy - last_y) > med_h * 1.9
        if _label_like(t) and not big:
            # 标签行自成一段，不与上下文粘连，也不开启新段
            if buf:
                paras.append(_para(buf, buf_indent, buf_big, buf_y))
                buf = ""
            paras.append(_para(t, True, big, ln[1], False))
            last_y, last_x1 = cy, ln[2]
            continue
        if big and buf:
            # 大字号的栏内小标题不能并进上一段末句
            paras.append(_para(buf, buf_indent, buf_big, buf_y))
            buf = ""
        if not buf:
            buf, buf_y, last_y, last_x1, buf_indent, buf_big = t, ln[1], cy, ln[2], indented, big
            continue
        prev_full = right is not None and last_x1 >= right - char_w * 2.2
        strong_full = right is not None and last_x1 >= right - char_w * 0.8
        cont = (prev_full and (not gap_big) and buf[-1] not in PARA_END
                and len(buf) < 460 and ((not indented) or strong_full))
        if cont:
            buf += t
            buf_big = buf_big or big
        else:
            paras.append(_para(buf, buf_indent, buf_big, buf_y))
            buf, buf_y, buf_indent, buf_big = t, ln[1], indented, big
        last_y, last_x1 = cy, ln[2]
    if buf:
        paras.append(_para(buf, buf_indent, buf_big, buf_y))
    return paras


def _row_text(row):
    return "".join(f[4].strip() for f in row).strip()


def _bands(rows, W, med_h):
    """按「横跨全宽的横条」把页面切成水平带：[(kind, rows)]，kind 为 cols / wide。

    这一层是段序正确的前提：上半带三栏、中间一条跨栏大标题、下半带又是
    三栏时，若整页一起聚类，标题行的左边界会把上下两带的栏混成一簇，
    读起来就是读到一半跳到另一篇。

    判据必须严格：**单片段且宽度 >= 62% 页宽**才算跨栏横条。多栏页的同一
    视觉行也会横跨整页宽（左栏一段 + 右栏一段），若按宽度判，两栏文字会
    被拼成一句（「在黄浦江畔举行的联想结语」就是这么来的）。
    连续多行跨栏（导语、摘要）合成一个带，带内再合并自然段。
    """
    bands, cur, cur_wide, last_y1 = [], [], False, None
    for r in rows:
        if not r:
            continue
        span = r[-1][2] - r[0][0]
        wide = len(r) == 1 and span >= W * FULL_W_RATIO
        y0 = min(f[1] for f in r)
        y1 = max(f[3] for f in r)
        # 宽导语、跨栏摘要的最后一行常常不满行：紧跟上面的跨栏行、左边界
        # 对得上，就仍算同一个跨栏带，否则最后一行会被甩到下一带、顺序错位
        if cur and cur_wide and not wide and len(r) == 1:
            prev_x0 = cur[-1][0][0]
            if (abs(r[0][0] - prev_x0) <= W * 0.025
                    and (last_y1 is None or y0 - last_y1 <= med_h * 1.9)):
                wide = True
        if cur and wide != cur_wide:
            bands.append(("wide" if cur_wide else "cols", cur))
            cur = []
        cur_wide = wide
        last_y1 = y1
        cur.append(r)
    if cur:
        bands.append(("wide" if cur_wide else "cols", cur))
    return bands


def _is_heading(line, med_h):
    """字高明显大于正文 + 短 + 不带句末/停顿标点：是标题而不是正文行。

    3.6.24：排除句末标点结尾的完整句子与「图 1-2 …」图注，避免把普通短段
    识别成标题（PDF 转 EPUB 后满篇假 h2，读屏逐段念「标题 2」干扰听读）。
    """
    if not line:
        return False
    t = str(line[4]).strip()
    if not title_like_text(t):
        return False
    if re.match(r"^(图|表|Figure|Fig\.?|Table)\s*[\d一二三四五六七八九十]", t, re.I):
        return False
    return (line[3] - line[1]) > med_h * HEAD_RATIO


def _drop_axis_labels(row):
    """图表刻度、图示标注（02 / 13% / 414 / 版号 A10）混在视觉行里。

    同一视觉行里字数多的片段是真正正文，必须保留；只丢「汉字不到两个且很短」
    的独立片段（纯符号串、刻度、孤立英文）。真正带汉字的标签不动。
    """
    if len(row) < 2:
        return row
    keep = [f for f in row
            if han(str(f[4])) >= 2 or len(str(f[4]).strip()) >= 14]
    return keep or row


def _para_kind(txt, big):
    """大字号、短、含 3 个以上汉字、不带句末/停顿标点：栏内小标题。

    要求含汉字是必须的：栏内插着的 Price／$699／版号 B04 也是大字号，
    当成标题排就会在正文里多出几个居中加粗的怪东西。
    3.6.24：带 。！？ 的完整句子、图注（图 1-2 …）不再算标题；OCR 把普通
    短段框高一点就判 h 是 PDF→EPUB 乱拆标题的主因。
    """
    if not big:
        return "p"
    s = str(txt or "").strip()
    if not title_like_text(s) or han(s) < 3:
        return "p"
    if re.match(r"^(图|表|Figure|Fig\.?|Table)\s*[\d一二三四五六七八九十]", s, re.I):
        return "p"
    return "h"


def _drop_text_in_boxes(lines, boxes):
    """去掉中心落在插图框内的 OCR 文字行（插图上的文字）。

    3.6.24：用户要求「是否把插图上的文字拆分进正文」可选。关闭时，
    识别出来的图内标注/对话框文字随插图一起保留在图片里，不再单独成段
    或误判成标题；开启时逐字照旧。
    """
    if not lines or not boxes:
        return lines
    out = []
    for l in lines:
        try:
            cx = (float(l[0]) + float(l[2])) / 2.0
            cy = (float(l[1]) + float(l[3])) / 2.0
        except Exception:
            out.append(l)
            continue
        hit = False
        for b in boxes:
            try:
                if float(b[0]) <= cx <= float(b[2]) and float(b[1]) <= cy <= float(b[3]):
                    hit = True
                    break
            except Exception:
                continue
        if not hit:
            out.append(l)
    return out


_AD_RE = re.compile(
    r"(免费领|加微信|微信号\s*[：:]|加薇信|加威信|薇信号|威信号"
    r"|扫码关注|关注公众号"
    r"|获取资料|领取资料|更多资料|全套资料|扫码获取|扫码领取|长按识别"
    r"|加v信|加薇信|加威信|加我|私聊|资源群|电子书群|资料群)")


def _is_ad_line(t, ad_filter=True):
    """书里夹的盗版/引流小字：「免费领中医电子书加微信：13728626514」。

    这类行常常压在两段正文之间，OCR 会把它和上下行一起并进自然段，读屏
    念到一半突然冒出一串手机号。命中引流写法且带数字/极短的一律丢；
    正文里正常讨论「微信」的文章不会同时出现「加微信/微信号：」这种写法。
    ad_filter=False（开关关闭）时一律不删，原文照留。
    """
    if not ad_filter:
        return False
    s = str(t).strip()
    if not s or len(s) > 40:
        return False
    if not _AD_RE.search(s):
        return False
    # 正文白名单：完整句、章节标题、带书名号的长句一律不动
    if len(s) >= 24 and s[-1] in "。！？…”』」》":
        return False
    if re.match(r"^第[一二三四五六七八九十百零〇\d]+[章节回卷篇部节]", s):
        return False
    if "《" in s and len(s) >= 20:
        return False
    return bool(re.search(r"\d", s)) or len(s) <= 16


def is_noise(t):
    """OCR 残留：孤立符号、页码条、装饰线、几乎没字内容的碎片。"""
    t = str(t).strip()
    if len(t) < 2:
        return True
    # 转版标记：报纸把文章拆到下一版时留的「下转B04版」「上接B03版」。
    # 电子书里没有版次概念，留着只有读屏会念一句莫名其妙的话。
    if re.match(r"^[（(【\[]?(上接|下转|转至|转)\s*[A-Za-z]{0,2}\s*\d{1,3}\s*版", t):
        return True
    # 版眉：58|特别策划、20主题策划、NB 地带|23 —— 栏名加版号，每版重复
    if len(t) <= 18 and re.search(r"[|｜]\s*\d{1,3}\s*$|\d{1,3}\s*[|｜]", t) and han(t) <= 8:
        return True
    if (len(t) <= 10 and re.match(r"^\d{1,3}\s*", t)
            and re.search(r"(策划|专题|特别|地带|周刊|特刊)", t)):
        return True
    # 双语栏目头：总编寄语|From the editor、NB地带|NB Zone —— 栏目名不是正文，
    # 混在段落流里会把上一句截成「…观察与思」+「考」两截
    if (len(t) <= 30 and han(t) <= 12 and re.search(r"[A-Za-z]{4,}", t)
            and re.search(r"[|｜]", t)):
        return True
    h = han(t)
    if h == 0:
        # 没有汉字：纯数字串、纯符号串都是残留；型号（字母+数字混合）留着
        sym = sum(1 for c in t if not c.isalnum())
        if sym / max(1, len(t)) > 0.35:
            return True
        return len(t) <= 4
    if h <= 1 and len(t) <= 6:
        return True
    return False


# ---------------------------------------------------------------------------
# 插图裁切
# ---------------------------------------------------------------------------
def _body_like(line, med_h):
    """正文样式的行：字高接近常规行高、字数 >= 10。艺术字、logo 不算正文。

    3.6.24：短文（插图上的标注、图例、对话框文字）不算正文，否则插图里
    的几行标注会把插图区误判成「正文区」，整张插图检测不到、图内文字
    还会被拆出来当正文/标题。
    """
    return (line[3] - line[1]) <= med_h * 1.6 and len(line[4].strip()) >= 10


def body_cover(lines, box, med_h=None):
    """框内被正文行占掉的面积比例。"""
    x0, y0, x1, y1 = box
    area = max(1.0, (x1 - x0) * (y1 - y0))
    if med_h is None:
        med_h = median_height(lines)
    cov = 0.0
    for l in lines:
        if not _body_like(l, med_h):
            continue
        ix = max(0.0, min(x1, l[2]) - max(x0, l[0]))
        iy = max(0.0, min(y1, l[3]) - max(y0, l[1]))
        cov += ix * iy
    return cov / area


def find_figures(gray, lines, exclude=None, max_n=2):
    """裁出真正的照片/图表/广告，返回 [(x0,y0,x1,y1)]，框内正文占比 <= 8%。

    以 12 像素网格判断：格内有墨且不被正文遮罩盖住才算图形格。只按「暗像素」
    取候选会把照片高光整片丢掉，得到的框碎成细条，所以按墨迹密度判断。
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    h, w = gray.shape
    if h < 200 or w < 200:
        return []
    med_h = median_height(lines)

    text = np.zeros((h, w), np.uint8)
    px = max(2, int(w * 0.006))
    py = max(2, int(h * 0.004))
    for l in lines:
        if not _body_like(l, med_h):
            continue
        text[max(0, int(l[1]) - py):min(h, int(l[3]) + py),
             max(0, int(l[0]) - px):min(w, int(l[2]) + px)] = 1
    text_d = cv2.dilate(text, np.ones((9, 9), np.uint8), iterations=1)

    cell = 12
    gh, gw = max(1, h // cell), max(1, w // cell)
    ink = cv2.resize((gray < 205).astype(np.float32), (gw, gh),
                     interpolation=cv2.INTER_AREA)
    tcv = cv2.resize(text_d.astype(np.float32), (gw, gh),
                     interpolation=cv2.INTER_AREA)
    grid = ((ink > 0.06) & (tcv < 0.45)).astype(np.uint8)
    grid[: int(gh * 0.045), :] = 0
    grid[int(gh * 0.955):, :] = 0
    grid[:, : max(1, int(gw * 0.02))] = 0
    grid[:, int(gw * 0.98):] = 0
    for x0, y0, x1, y1 in (exclude or []):
        grid[max(0, int(y0) // cell - 1): int(y1) // cell + 1,
             max(0, int(x0) // cell - 1): int(x1) // cell + 1] = 0
    k = np.ones((3, 3), np.uint8)
    grid = cv2.morphologyEx(grid, cv2.MORPH_CLOSE, k, iterations=2)
    grid = cv2.morphologyEx(grid, cv2.MORPH_OPEN, k, iterations=1)

    cnts, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    page_area = float(h * w)
    cand = []
    for c in cnts:
        gx, gy, gcw, gch = cv2.boundingRect(c)
        x0, y0 = gx * cell, gy * cell
        x1, y1 = min(w, (gx + gcw) * cell), min(h, (gy + gch) * cell)
        bw, bh = x1 - x0, y1 - y0
        if bw < w * 0.06 or bh < h * 0.05:
            continue
        if bw * bh < page_area * FIG_MIN_AREA:
            continue
        cand.append((bw * bh, x0, y0, x1, y1))
    cand.sort(reverse=True)

    out = []
    for _area, x0, y0, x1, y1 in cand:
        if len(out) >= max_n:
            break
        box = (x0, y0, x1, y1)
        # 外接框常把已排成文字的表格框进来：沿表格 y 范围切掉，保留更大的一侧
        for _ in range(3):
            bb, best = None, 0
            for eb in (exclude or []):
                ix = max(0, min(box[2], eb[2]) - max(box[0], eb[0]))
                iy = max(0, min(box[3], eb[3]) - max(box[1], eb[1]))
                if ix * iy > best:
                    best, bb = ix * iy, eb
            if not bb or best < 0.02 * (box[2] - box[0]) * (box[3] - box[1]):
                break
            up = (box[1], bb[1])
            dn = (bb[3], box[3])
            box = ((box[0], up[0], box[2], up[1])
                   if (up[1] - up[0]) >= (dn[1] - dn[0])
                   else (box[0], dn[0], box[2], dn[1]))
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw < w * 0.06 or bh < h * 0.05:
            continue
        if bw * bh < page_area * FIG_MIN_AREA:
            continue
        if bw * bh > page_area * FIG_MAX_AREA:
            continue
        sub = gray[int(box[1]):int(box[3]), int(box[0]):int(box[2])]
        if sub.size == 0 or float((sub < 205).mean()) < FIG_MIN_INK:
            continue
        if body_cover(lines, box, med_h) > FIG_MAX_BODY:
            continue
        dup = False
        for a0, b0, a1, b1 in out:
            ix = max(0, min(box[2], a1) - max(box[0], a0))
            iy = max(0, min(box[3], b1) - max(box[1], b0))
            if ix * iy > 0.3 * min(bw * bh, (a1 - a0) * (b1 - b0)):
                dup = True
                break
        if not dup:
            out.append((int(box[0]), int(box[1]), int(box[2]), int(box[3])))
    return out


def _join_split_paras(out, safe=True):
    """段落被栏内小标题打断时接回去：p(未完) + h + p → h + p+p。

    报纸为了把栏内小标题插进正文，会把一段切成标题上方、下方两截。按版面
    顺序排出来就是「…只要兼容机的性能能够应付日」戛然而止，下一段又从
    「常的文字处理…」接着说，用户听感上就是话说一半跳了、或者丢字。
    把小标题提到段前、正文接回完整，内容一个字不动。

    safe=True（默认）时只在「标题像栏内小标题」时才接：文章标题（如杂志
    三栏页的「学新歌找个助手帮忙」）下面接着的是**另一篇文章**，把它和上
    一篇的结尾拼在一起，读屏听起来就是两篇文章串成了一段——这比断句更糟。
    """
    res, i, n = [], 0, len(out)
    while i < n:
        if (i + 2 < n and out[i][0] == "p" and out[i + 1][0] == "h"
                and out[i + 2][0] == "p"):
            a, h, b = str(out[i][1]), str(out[i + 1][1]), str(out[i + 2][1])
            head_like = (safe and len(h) <= 12 and not re.match(r"^[\d一二三四五六七八九十]+[、.．]", h)
                         and not re.search(r"[|｜]", h))
            if (head_like and len(a) >= 30 and a[-1] not in PARA_END and han(a) >= 20
                    and not _label_like(b) and len(b) > 12):
                res.append(("h", h))
                res.append(("p", a + b))
                i += 3
                continue
        res.append(out[i])
        i += 1
    return res


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def is_vertical_layout(lines):
    """本页是否为竖排版式（繁体竖排书 / 中文古籍）。

    与 moxiang_core._is_vertical_layout 同一判据：只统计含 CJK 字符的框，
    「扁宽」框计横排、「细高或近方」框计竖排；横向中文占比 < 35% 且中文
    不少于 8 字才算竖排。纯图页、英文页返回 False（没有中文可排，不影响）。
    """
    def cjk(s):
        return sum(1 for c in str(s) if 0x2E80 <= ord(c) <= 0x9FFF
                   or 0x3000 <= ord(c) <= 0x303F or 0xFF00 <= ord(c) <= 0xFFEF)

    if not lines:
        return False
    v_chars = h_chars = 0
    for ln in lines:
        try:
            w = float(ln[2]) - float(ln[0])
            h = float(ln[3]) - float(ln[1])
            text = ln[4]
        except Exception:
            continue
        n = cjk(text)
        if n <= 0:
            continue
        if w > h * 1.6:
            h_chars += n
        else:
            v_chars += n
    total = v_chars + h_chars
    return total >= 8 and h_chars / float(total) < 0.35


def detect_spread(lines, width, height):
    """横排跨页拼版：一页图里平摊扫了两个书页，返回中缝 x（像素），否则 None。

    为什么要切：横排跨页时左右两页同一高度的行会被当成分栏，栏内合并段落
    时把「左页末句」和「右页首句」接成一句，读起来就是跨页串行。切开后
    每半各走一遍分栏，左页读完再读右页。

    为什么竖排不调这个：竖排页的列本来就按 x 从右到左输出，右页整页天然在
    前、左页在后，分段也按列独立，不存在跨页合并，切了反而多一层风险。

    判据（全部满足才切，宁可漏切不误切）：
      1. 中缝空档宽度 >= 8% 页宽（单页三栏的中线空档实测最大 6.4%）
      2. 空档中心在 38%~62% 页宽之间
      3. 左右两半各 >= 10% 的行
      4. 横跨中缝的行 <= 3%
      5. 左右两半的内容块各占 >= 30% 页宽
    """
    n = len(lines)
    if not SPREAD_SPLIT or n < 8 or width <= 0:
        return None
    bw = max(3.0, width * 0.004)
    nb = int(width / bw) + 2
    cover = bytearray(nb)
    for l in lines:
        try:
            a = max(0, int(float(l[0]) / bw))
            b = min(nb - 1, int(float(l[2]) / bw))
        except Exception:
            continue
        for k in range(a, b + 1):
            cover[k] = 1
    lo, hi = int(width * 0.35 / bw), int(width * 0.65 / bw)
    best_seg, best_s, best_e = 0, 0, 0
    k = lo
    while k < hi:
        if cover[k]:
            k += 1
            continue
        s = k
        while k < hi and not cover[k]:
            k += 1
        if k - s > best_seg:
            best_seg, best_s, best_e = k - s, s, k - 1
    if best_seg <= 0:
        return None
    gap_ratio = best_seg * bw / float(width)
    # 中缝至少 8% 页宽才切。实测：电脑报单页（三栏）中线区最大空档 6.4%，
    # 双栏书的栏间距一般 3%~5%，而平摊扫描的跨页缝（左右页边距相加）都在
    # 10% 上下（罗浮 10.8%、电脑报跨页 11.2%）。门槛取 8% 是宁可漏切：
    # 漏切只是保持现状，误切会把单页正文劈成两半，代价不对等。
    if gap_ratio < 0.08:
        return None
    xc = (best_s + best_e) / 2.0 * bw
    if not (0.38 * width <= xc <= 0.62 * width):
        return None
    L, R = [], []
    for l in lines:
        try:
            cx = (float(l[0]) + float(l[2])) / 2.0
        except Exception:
            continue
        (L if cx < xc else R).append(l)
    if len(L) < 0.10 * n or len(R) < 0.10 * n:
        return None
    cross = 0
    for l in lines:
        try:
            if float(l[0]) < xc - width * 0.005 and float(l[2]) > xc + width * 0.005:
                cross += 1
        except Exception:
            continue
    if cross / float(n) > 0.03:
        return None
    try:
        lw = (max(float(l[2]) for l in L) - min(float(l[0]) for l in L)) / float(width)
        rw = (max(float(l[2]) for l in R) - min(float(l[0]) for l in R)) / float(width)
    except Exception:
        return None
    if lw < 0.30 or rw < 0.30:
        return None
    return xc


def build_page_vertical(lines, width, height, page_no=None, gray=None,
                        want_figures=True, figure_text=True):
    """竖排页 → [(kind, data)]：列从右到左、列内从上到下。

    只服务竖排版式，横排页永远走 build_page 原路径（两者互不影响）。
    排序复用 moxiang_core.layout_order_vertical：细高框聚成列、列内按 y
    拼接自然段、列按 x 从右到左输出，与本模块同一坐标口径。
    """
    W = float(width)
    lines = [l for l in lines if str(l[4]).strip()]
    if not lines:
        return [("page", page_no)] if page_no else []
    figs = []
    if want_figures and gray is not None:
        try:
            figs = find_figures(gray, lines, max_n=3)
        except Exception:
            figs = []
    if not figure_text and figs:
        lines = _drop_text_in_boxes(lines, figs)
    try:
        from moxiang_core import layout_order_vertical
        els = layout_order_vertical([l[:5] for l in lines], width=W,
                                    images=figs or None,
                                    return_elements=True)
    except Exception:
        els = [("text", str(l[4]).strip()) for l in lines]
    out = []
    for kind, val in els:
        if kind == "text":
            s = str(val).strip()
            if s and not is_noise(s):
                out.append(("p", s))
        elif kind == "img":
            out.append(("img", val))
    if page_no:
        out.append(("page", page_no))
    return out


def build_page(lines, width, height, page_no=None, gray=None,
               want_figures=True, want_tables=True, img_boxes=None,
               ad_filter=True, vertical=None, figure_text=True):
    """一页 → [(kind, data)]，顺序即阅读顺序。

    lines  : [[x0, y0, x1, y1, text, score], ...]
    gray   : 同一页的灰度图（numpy uint8），None 则不裁插图
    img_boxes: 彩色图块 [(x0,y0,x1,y1)]，与 lines 同坐标，用来把「图里的
               刻度数字」挡在表格外
    ad_filter: 是否过滤页面里的引流广告小字（「获取资料加微信」一类）。
               由转换工坊的「广告与水印过滤」开关传入，关闭时原文照留。
    vertical: True 强制竖排、False 强制横排、None 逐页自动判定。竖排只改
              本页阅读顺序，横排路径一行不变。
    figure_text: 是否把插图/照片上的文字拆分进正文。True 保持旧行为；
              False（3.6.24 默认）把中心落在插图框内的文字行去掉，图内文字
              只随图片保留，不单独成段、不误判成标题。
    """
    if vertical is None:
        vertical = is_vertical_layout(lines)
    if vertical:
        return build_page_vertical(lines, width, height, page_no=page_no,
                                   gray=gray, want_figures=want_figures,
                                   figure_text=figure_text)
    raw = [l for l in lines if str(l[4]).strip()]
    W, H = float(width), float(height)
    if not raw:
        return [("page", page_no)] if page_no else []

    med_h = median_height(raw)
    char_w = med_h * 0.92
    body = drop_header_footer(raw, W, H, med_h)
    body = [l for l in body if not _is_ad_line(l[4], ad_filter)]
    rows = group_rows(body, med_h)

    tables = find_tables(rows, W, med_h, img_boxes) if want_tables else []
    t_ids = set()
    for t in tables:
        t_ids |= t["ids"]
    t_boxes = table_bboxes(tables)
    rest = [l for l in body if id(l) not in t_ids]

    figures = []
    if want_figures and gray is not None:
        figures = find_figures(gray, body, exclude=t_boxes)
    if not figure_text:
        _fboxes = list(figures)
        if img_boxes:
            _fboxes.extend(img_boxes)
        if _fboxes:
            rest = _drop_text_in_boxes(rest, _fboxes)

    flow = []          # [{"y", "kind", "data"}]
    rest_rows = group_rows(rest, med_h) if rest else []
    rest_rows = [r for r in (_drop_axis_labels(r) for r in rest_rows) if r]
    for kind, band_rows in _bands(rest_rows, W, med_h):
        flat = [l for r in band_rows for l in r]
        if not flat:
            continue
        if kind == "wide":
            # 跨栏横条：首行是标题就当标题，其余按自然段合并（导语常连排多行）
            head_is_title = _is_heading(flat[0], med_h)
            if head_is_title:
                flow.append({"y": flat[0][1], "kind": "h",
                             "data": str(flat[0][4]).strip()})
                flat = flat[1:]
            if not flat:
                continue
            x0 = min(l[0] for l in flat)
            for txt, indented, big, full, py in merge_paras(flat, x0, med_h, char_w, with_y=True):
                if (flow and flow[-1]["kind"] in ("p", "h") and not indented
                        and flow[-1].get("full") and len(flow[-1]["data"]) > 24
                        and not big and not _label_like(txt)
                        and flow[-1]["data"][-1] not in PARA_END):
                    flow[-1]["data"] += txt
                    flow[-1]["full"] = full
                    continue
                flow.append({"y": py, "kind": _para_kind(txt, big),
                             "data": txt, "full": full})
            continue

        cols = split_columns(flat, W)
        cols.sort(key=lambda c: c["x0"])
        for c in cols:
            for txt, indented, big, full, py in merge_paras(c["lines"], c["x0"], med_h, char_w, with_y=True):
                # 上一栏末段没句末标点、且末行确实撑满到栏右边界、本段又不缩进：
                # 才能认定同一段被栏缝切开。少了「满行」这一条，上一栏是上一篇
                # 文章的结尾（本来就不满行），下一栏下一篇的开头就会被硬接上去，
                # 读屏听起来就是三篇文章互相串行。
                if (flow and flow[-1]["kind"] in ("p", "h") and not indented
                        and flow[-1].get("full") and len(flow[-1]["data"]) > 24
                        and not big and not _label_like(txt)
                        and flow[-1]["data"][-1] not in PARA_END):
                    flow[-1]["data"] += txt
                    flow[-1]["full"] = full
                    continue
                flow.append({"y": py, "kind": _para_kind(txt, big),
                             "data": txt, "full": full})

    extras = []
    for tbl in tables:
        lines_out = table_lines(tbl)
        if lines_out:
            extras.append({"y": tbl["top"], "kind": "table", "data": lines_out})
    for b in figures:
        extras.append({"y": b[1], "kind": "img", "data": b})
    for it in sorted(extras, key=lambda it: it["y"]):
        pos = len(flow)
        for i, b in enumerate(flow):
            if b["y"] > it["y"]:
                pos = i
                break
        flow.insert(pos, it)

    out = []
    for b in flow:
        kind, data = b["kind"], b["data"]
        if kind in ("p", "h"):
            if not is_noise(data):
                out.append((kind, data))
        elif kind == "table":
            rows = [r for r in data if not is_noise(r)]
            if len(rows) >= 2:
                out.append(("table", rows))
            else:
                out.extend(("p", r) for r in rows)
        else:
            out.append((kind, data))
    if page_no is not None:
        out.append(("page", page_no))
    # 不再做「p + 小标题 + p」的事后拼接：报纸的栏内小标题和杂志的文章标题
    # 在纯文本层面长得一模一样，一旦猜错就把两篇文章接成一段，读屏直接串。
    # 断在半句（顺序仍对）比把两篇拼成一篇（内容错乱）代价小得多。
    return out


def page_text(elements):
    """只取文字（表格按行拼接），供 TXT / 朗读 / 全文检索使用。"""
    parts = []
    for kind, val in elements:
        if kind in ("p", "h"):
            parts.append(str(val))
        elif kind == "table":
            parts.extend(str(x) for x in val)
    return "\n".join(parts)
