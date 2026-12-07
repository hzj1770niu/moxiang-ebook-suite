# -*- coding: utf-8 -*-
"""阶段一/二共用的质量指标。对任意 EPUB 或 (elements) 出一口径一致的统计。

设计原则：只统计「正文可见文本」，口径写死，前后对照必须调用同一个函数。
"""
import re, zipfile, statistics, os

END = "。！？…”』」）】》.!?"
# 电脑报任务书点名的 OCR 错字（旧结果里应存在，词库/语义层是否修掉是阶段一要点）
KNOWN_TYPOS = {
    "独罪": "独显", "处压器": "处理器", "类寸": "英寸",
    "Sik": "Silk", "Oday": "0day", "2C内存": "2G内存",
    "2C 内存": "2G 内存",
}
# 噪声行判据（广告/版式套话/署名/网址/@短行）
NOISE_PAT = re.compile(
    r"下转|上接|责编|美编|组版|责校|主编|本期编辑|"
    r"^@|http|https|www\.|t\.sina|t\.qq|"
    r"免费领|加微信|微信号|公众号|QQ群|报价|促销|抢购|"
    r"^[\s\d\|\-—·]+$"
)


def epub_texts(path):
    """返回 [(章节文件名, [段落文本,...])]，按文件名顺序（=正文顺序）。"""
    z = zipfile.ZipFile(path)
    names = [n for n in z.namelist() if n.lower().endswith((".xhtml", ".html"))]
    # 排除 nav/toc/cover
    names = [n for n in names if not re.search(r"nav|toc|cover|title", n, re.I)]
    names.sort()
    out = []
    for n in names:
        s = z.read(n).decode("utf-8", "ignore")
        body = s.split("<body", 1)[-1]
        body = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", body, flags=re.S | re.I)
        paras = []
        for m in re.finditer(r"<(p|h1|h2|h3|li|div|td)[^>]*>(.*?)</\1>", body, re.S | re.I):
            t = re.sub(r"<[^>]+>", "", m.group(2))
            t = (t.replace("&nbsp;", " ").replace("&amp;", "&")
                  .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
            t = re.sub(r"\s+", " ", t).strip()
            if t:
                paras.append(t)
        out.append((n, paras))
    return out


def metrics(path):
    """核心指标字典。"""
    chaps = epub_texts(path)
    allp = [p for _, ps in chaps for p in ps]
    n = len(allp)
    chars = sum(len(p) for p in allp)
    end_ok = sum(1 for p in allp if p and p[-1] in END)
    lens = [len(p) for p in allp] or [0]
    noise = [p for p in allp if NOISE_PAT.search(p) and len(p) < 40]
    typo_hits = {}
    joined = "\n".join(allp)
    for bad, good in KNOWN_TYPOS.items():
        c = joined.count(bad)
        if c:
            typo_hits[bad] = c
    nchap = len(chaps)
    return {
        "chapters": nchap,
        "paras": n,
        "chars": chars,
        "avg_len": round(statistics.mean(lens), 1),
        "median_len": round(statistics.median(lens), 1),
        "end_rate": round(100.0 * end_ok / n, 1) if n else 0.0,
        "paras_per_chap": round(n / nchap, 1) if nchap else 0,
        "noise_lines": len(noise),
        "typo_hits": typo_hits,
        "typo_total": sum(typo_hits.values()),
        "adj_dup": sum(1 for a, b in zip(allp, allp[1:]) if a == b),
    }


def nav_items(path):
    z = zipfile.ZipFile(path)
    for n in ("EPUB/nav.xhtml", "nav.xhtml", "EPUB/toc.ncx", "toc.ncx"):
        try:
            s = z.read(n).decode("utf-8", "ignore")
        except KeyError:
            continue
        if n.endswith(".ncx"):
            items = re.findall(r"<text>(.*?)</text>", s, re.S)
        else:
            items = re.findall(r"<a[^>]*>(.*?)</a>", s, re.S)
        return n, [re.sub(r"<[^>]+>", "", t).strip() for t in items]
    return None, []


# ---------------------------------------------------------------------------
# 任务书第 10.8 节：「保留原排版」保真副本的朗读顺序指标
# 口径写死：比较「非空行序列」，不比较原始字符串（sort=True 会改变 block 间
# 的换行/空格，那不是朗读顺序）。责任范围只算「补写页」——原件自带文字层
# 的页一个字不改，朗读顺序由原书自己决定，改动它就违反「原页原封不动」。
# ---------------------------------------------------------------------------
LEAD_BAN = "，。！？；：、…）」』】>》\"'\u201c\u2018"


def _broken_short(lines):
    """短行夹在两句长正文中间（朗读会被念断）的处数。"""
    n = 0
    for i, s in enumerate(lines):
        if (0 < i < len(lines) - 1 and len(s) <= 12
                and not any(c in s for c in END)
                and len(lines[i - 1]) >= 12 and len(lines[i + 1]) >= 12
                and lines[i - 1][-1] not in END
                and lines[i - 1][-1] not in "，、；："
                and lines[i + 1][0] not in LEAD_BAN):
            n += 1
    return n


def pdf_reading_order_metrics(copy_pdf, src_pdf):
    """保真副本朗读顺序指标。返回 dict，前后对照必须调用本函数。"""
    import fitz
    doc, src = fitz.open(copy_pdf), fitz.open(src_pdf)
    n = doc.page_count
    mismatch_added, mismatch_orig, wrap_added = [], [], []
    nonmono_pages = []     # 补写文字自身坐标非严格递增的页
    total_chars, broken_total = 0, 0
    sample = {}
    for i in range(n):
        p = doc[i]
        flow = [s.strip() for s in p.get_text("text", sort=False).splitlines()
                if s.strip()]
        coord = [s.strip() for s in p.get_text("text", sort=True).splitlines()
                 if s.strip()]
        orig_chars = len(src[i].get_text().strip()) if i < src.page_count else 0
        added = orig_chars < 8
        total_chars += sum(len(s) for s in flow)
        if added:
            broken_total += _broken_short(flow)
            d = p.get_text("dict")
            spans = [(round(sp["bbox"][1], 2), round(sp["bbox"][0], 2))
                     for blk in d.get("blocks", [])
                     for ln in blk.get("lines", []) for sp in ln.get("spans", [])]
            ys = [y for y, _ in spans]
            if len(ys) - len(set(ys)):
                wrap_added.append(i)
            # 只取本功能补写的隐藏文字（统一 x=24 单列），排除原件自带的
            # 页码/空白 span；混合页里这些原件对象会混入坐标排序，但不影响
            # 补写文字自身的阅读顺序。
            ours = [y for y, x in spans if abs(x - 24.0) <= 1.0]
            if ours and not all(ours[k] < ours[k + 1]
                                for k in range(len(ours) - 1)):
                nonmono_pages.append(i)
            if i < 3:
                sample[i] = flow[:12]
        if flow != coord:
            (mismatch_added if added else mismatch_orig).append(i)
    n_added = sum(1 for i in range(n)
                  if (len(src[i].get_text().strip()) if i < src.page_count else 0) < 8)
    doc.close()
    src.close()
    return {
        "页数": n,
        "补写页": n_added,
        "原样页": n - n_added,
        "隐藏文字字符": total_chars,
        "补写页_两种方式不一致": len(mismatch_added),
        "补写页_顺序一致率": round(1 - len(mismatch_added) / float(n_added or 1), 4),
        "补写页_坐标回绕": len(wrap_added),
        "补写文字自身坐标非单调页": len(nonmono_pages),
        "补写文字自身单调率": round(1 - len(nonmono_pages) / float(n_added or 1), 4),
        "原样页_两种方式不一致(原书自带)": len(mismatch_orig),
        "朗读被短行念断处数": broken_total,
        "不一致页号": mismatch_added[:12],
        "样例前3页文字": sample,
    }


if __name__ == "__main__":
    import sys, json
    if len(sys.argv) == 3 and sys.argv[1].lower().endswith(".pdf"):
        print(json.dumps(pdf_reading_order_metrics(sys.argv[1], sys.argv[2]),
                         ensure_ascii=False, indent=1))
    else:
        for p in sys.argv[1:]:
            print(os.path.basename(p))
            print(json.dumps(metrics(p), ensure_ascii=False, indent=1))
