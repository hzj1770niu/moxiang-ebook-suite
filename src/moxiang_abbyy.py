# -*- coding: utf-8 -*-
"""ABBYY ADRT 风格「整本文档级结构分析」规则层（纯规则复刻，非 ABBYY 引擎）。

边界说明（重要）：ABBYY FineReader Engine 是闭源商业引擎，本模块不是它、也
不含它的任何代码或模型。这里按 ABBYY 公开技术文档对 ADRT（Adaptive Document
Recognition Technology）的描述，用确定性规则复刻其中**可安全落地**的判定
思想——它靠「假设-验证 + 通读整本文档」而不是单页孤立判断：

  A. 整本文档级分析：先通读全书再判定，而非逐页孤立判断。ABBYY 文档明确
     「first and last document pages are identified」，页眉被判定为「需要在
     每一页重复出现」的逻辑元素，生成 Word 时放进 Header/Footer 而非正文。
  B. 递增页码序列：第 1 页底部「Page 1」、第 2 页底部「Page 2」→ 判为页码，
     归入 Footer。这是现有 filter_repeated_watermarks 的真实缺口：它的签名
     保留数字，每页页码不同 → 归一化签名不同 → 认不出来。本层按「位置带 +
     短行 + 页数递增 + 跨页数量」四重条件补上。
  C. 页眉页脚位置带：页顶/页底固定区域内的跨页重复短行，数字变化也认。
  D. 首末页例外：封面 / 目录 / 版权页通常不带页眉页脚，不参与「每页重复」
     统计，但用中段页学到的签名仍可回套到首末页。
  E. 目录点线（TOC dotted leaders）：「章名·····12」识别为目录元素并保护，
     不参与页码 / 页眉统计，也不会被当重复短行误删。
  F. 分隔符 / 装饰线对象：ABBYY 把 separators 单列为版面对象；整行纯符号
     的行单独分类并滤除。
  G. 图片区文字不并正文、多栏先左后右：沿用 moxiang_layout_pro 既有实现
     （img_boxes / split_columns / layout_order_lines），本层不重复处理。

刻意不在本层范围（避免误伤）：页面方向检测、双页 spread 检测、竖排文字、
手写体、表格结构重建。这些由版面层 / 识别引擎承担。

安全约束：本模块只输出「建议」，且**全部按页号+原文精确删除**，不使用泛化
签名去全书匹配（防止「1」被泛化成「#」后误删正文编号）。最终是否执行由
调用方决定：仅在「广告与水印过滤」开关开启时被调用，且经过
moxiang_core._wm_protected 白名单复核；开关关闭时本模块完全不参与，原文
一行不动。
"""
import re
from collections import defaultdict

__all__ = ["analyze"]

# ---- 结构对象正则 ---------------------------------------------------------
# 页码：纯数字 / - 12 - / Page 12 / 第 12 页 / 12 / 88。
# 刻意不匹配「2012年第01期」这类带中文的报头，避免把刊期当页码。
_PAGE_NO_RE = re.compile(
    r"^\s*(?:"
    r"(\d{1,4})"                              # 12
    r"|[-—–－]\s*(\d{1,4})\s*[-—–－]"       # - 12 -
    r"|page\.?\s*(\d{1,4})"                  # Page 12
    r"|第\s*(\d{1,4})\s*页"                  # 第 12 页
    r"|(\d{1,4})\s*[/／]\s*\d{1,4}"         # 12 / 88
    r")\s*$", re.I)

# 目录点线：连续点/省略号/短横后跟页码结尾
_TOC_RE = re.compile(r"[.·•…_—\-=]{4,}\s*\d{1,4}\s*$")

# 装饰分隔线：整行纯符号（无汉字/字母/数字），≥4 个
_SEP_RE = re.compile(r"^[^\w\u4e00-\u9fff]{4,}$")

# 章节标题：绝不作为页眉页脚删除
_CHAP_RE = re.compile(r"^第[一二三四五六七八九十百零〇\d]+[章节回卷篇部节]")

# 完整句末标点：正文标志
_END_PUNCT = "。！？…；”』」》】）)"


def _page_no(s):
    """返回该行的页码数字；不是页码行返回 None。"""
    m = _PAGE_NO_RE.match(str(s).strip())
    if not m:
        return None
    for g in m.groups():
        if g is not None:
            try:
                return int(g)
            except (TypeError, ValueError):
                return None
    return None


def _norm(s):
    """与 moxiang_core._wm_normalize 同口径的归一化签名（仅用于统计，不用于删除）。"""
    t = re.sub(r"\s+", "", str(s).strip()).lower()
    t = re.sub(r"[^\w\u4e00-\u9fff]", "", t)
    t = re.sub(r"\d+", "#", t)
    t = re.sub(r"[a-z]{5,}", "@", t)
    return t


def analyze(pages, min_pages=4, top_band=0.12, bottom_band=0.88):
    """通读整本文档，返回 (drop_at, protect_at, safe_norms, stats)。

    pages      : list[str]，每页按阅读顺序拼好的多行文本。
    drop_at    : {页号: set(原文行)}  —— 建议**按页精确**删除的结构行
                 （递增页码 / 页眉页脚 / 装饰分隔线），不做全书泛化匹配。
    protect_at : {页号: set(原文行)}  —— 明确保护、不得因签名被删的行
                 （目录点线等目录元素）。
    safe_norms : dict[norm -> 样本原文] —— 候选加入全局签名集的「跨页重复
                 页眉」，供 EPUB 保留插图 / 原版式文字层路径一致剔除。
                 调用方必须逐条用 _wm_protected(样本) 复核后才可合并
                 （ABBYY 判定已排除完整句/章节，但长句白名单仍需复核）。
                 递增页码、装饰线**不放进来**：前者泛化后会误伤正文编号，
                 后者归一化后是空串。
    stats      : 分类明细，供核查报告与日志使用。

    全部判定都必须满足「位置带 + 短行 + 跨页证据」，任何一条不满足即保留。
    """
    per_page = []
    for t in pages:
        ls = [ln.strip() for ln in str(t).splitlines() if ln.strip()]
        per_page.append(ls)
    n = len(per_page)
    stats = {"页数": n, "参与统计页": 0, "排除的首末页": [],
             "递增页码命中": 0, "页眉页脚命中": 0, "装饰分隔线命中": 0,
             "目录点线保护": 0, "删除行总数": 0}
    if n < min_pages:
        stats["跳过"] = "页数不足 %d" % min_pages
        return {}, {}, {}, stats

    # D. 首末页：页数够多时，第 1 页与最后一页不参与「每页重复」统计
    excluded = {0, n - 1} if n >= 6 else set()
    stat_pages = [i for i in range(n) if i not in excluded]
    stats["排除的首末页"] = sorted(excluded)
    stats["参与统计页"] = len(stat_pages)

    drop_at = defaultdict(set)
    protect_at = defaultdict(set)
    safe_norms = {}          # norm -> 样本原文（供调用方白名单复核）

    def _edge_lines(i):
        """返回该页位于页顶 / 页底位置带内的 (行, 序号比例, 是否页脚侧)。"""
        ls = per_page[i]
        L = len(ls)
        for j, ln in enumerate(ls):
            frac = (j / float(L - 1)) if L > 1 else 1.0
            if frac <= top_band or frac >= bottom_band:
                yield ln, frac, frac >= bottom_band

    # E. 目录点线：全书识别并保护，且不参与后续统计
    toc_lines = set()
    for i in range(n):
        for j, ln in enumerate(per_page[i]):
            if _TOC_RE.search(ln):
                protect_at[i].add(ln)
                toc_lines.add(ln)
                stats["目录点线保护"] += 1

    # B. 递增页码序列：位置带 + 短行 + 跨页递增（允许跳号 / 缺页）
    cand = {}
    for i in stat_pages:
        for ln, _frac, _foot in _edge_lines(i):
            if ln in toc_lines or len(ln) > 24:
                continue
            num = _page_no(ln)
            if num is None:
                continue
            cand.setdefault(i, (ln, num))
            break                      # 每页只取一个页码候选
    pairs = [(i, cand[i][0], cand[i][1]) for i in stat_pages if i in cand]
    if len(pairs) >= min_pages:
        nums = [p[2] for p in pairs]
        inc = sum(1 for a, b in zip(nums, nums[1:]) if b > a)
        span_ok = (max(nums) - min(nums)) <= (n + 4)
        if inc >= (len(nums) - 1) * 0.7 and span_ok:
            for i, ln, _num in pairs:
                drop_at[i].add(ln)
                stats["递增页码命中"] += 1
            # 首末页单独识别（ABBYY）：不参与序列统计，但确认页码模式后回套。
            # 只删「位置带内 + 同型页码 + 数字落在已确认序列邻域」的行，
            # 避免封面上的年份「2012」、版次「第 1 版」被误当页码。
            lo, hi = min(nums) - 2, max(nums) + 2
            for i in excluded:
                for ln, _frac, _foot in _edge_lines(i):
                    if ln in toc_lines or len(ln) > 24:
                        continue
                    num = _page_no(ln)
                    if num is not None and lo <= num <= hi:
                        drop_at[i].add(ln)
                        stats["递增页码命中"] += 1
                        break

    # C. 页眉页脚位置带：跨页重复的短行，数字变化也认（归一化后同签名）
    band = defaultdict(lambda: {"pages": set(), "raws": defaultdict(set)})
    for i in stat_pages:
        for ln, _frac, _foot in _edge_lines(i):
            if ln in toc_lines or len(ln) > 60 or not ln:
                continue
            if ln[-1] in _END_PUNCT or _CHAP_RE.match(ln):
                continue                       # 完整句 / 章节标题一律不碰
            if _SEP_RE.match(ln):
                continue                       # 装饰线交给 F 处理
            if _page_no(ln) is not None:
                continue                       # 页码交给 B，别混进安全签名
            nm = _norm(ln)
            if not nm:
                continue
            b = band[nm]
            b["pages"].add(i)
            b["raws"][i].add(ln)
    need = max(min_pages, int(len(stat_pages) * 0.6))
    for nm, b in band.items():
        if len(b["pages"]) < need:
            continue
        # 只把「跨页重复的页眉」做成可泛化签名；长度 >= 4 且非空，
        # 避免空串 / 单字签名在全书乱匹配。样本原文一起带出，供白名单复核。
        if len(nm) >= 4:
            for raws in b["raws"].values():
                safe_norms.setdefault(nm, next(iter(raws)))
                break
        for i, raws in b["raws"].items():
            for ln in raws:
                drop_at[i].add(ln)
                stats["页眉页脚命中"] += 1
        # 用中段页学到的签名回套首末页（ABBYY: 首末页单独识别）
        for i in excluded:
            for ln in per_page[i]:
                if len(ln) <= 60 and _norm(ln) == nm:
                    drop_at[i].add(ln)
                    stats["页眉页脚命中"] += 1

    # F. 分隔符 / 装饰线对象：整行纯符号，且至少在 2 页出现（防止正文省略号）
    sep = defaultdict(set)
    for i in range(n):
        for j, ln in enumerate(per_page[i]):
            if ln in toc_lines:
                continue
            if _SEP_RE.match(ln):
                sep[ln].add(i)
    for ln, pgs in sep.items():
        if len(pgs) >= 2:
            for i in pgs:
                drop_at[i].add(ln)
                stats["装饰分隔线命中"] += 1

    stats["删除行总数"] = sum(len(v) for v in drop_at.values())
    return dict(drop_at), dict(protect_at), safe_norms, stats


if __name__ == "__main__":
    # 自测：12 页，每页一条递增页码 + 固定页眉 + 正文 + 装饰线 + 目录点线
    pages = []
    for i in range(12):
        pages.append("\n".join([
            "电脑报 2012 年第 01 期",
            "第一章 六经辨证总论",
            "肝主疏泄，肾主藏精，脾胃为后天之本，气血生化之源，此乃临证之根基。",
            "目录条目·····12" if i == 0 else "本页导读·····%d" % (i + 1),
            "────────────",
            "Page %d" % (i + 1),
        ]))
    d, p, sn, s = analyze(pages)
    print(s)
    print("安全签名:", sorted(sn.keys()))
    print("第 1 页删除:", sorted(d.get(0, [])))
    print("目录行保护:", sorted(p.get(0, [])))
    print("正文仍在:", all("肝主疏泄" in "\n".join(
        [ln for ln in pages[i].splitlines() if ln not in d.get(i, set())])
        for i in range(12)))
