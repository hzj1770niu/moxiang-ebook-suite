# -*- coding: utf-8 -*-
"""「保留原排版」整本真实文件实跑（不切片、不合成）。

任务书第七节要求以本机硬盘真实文件实跑；本脚本对整本原 PDF 验证：
  画面一致率 / 扫描页可朗读率 / 无重复朗读 / 不二次 OCR 的耗时。
变量隔离（开与关主输出逐字一致）由 qa_keep_layout.py 的小样本 A/B 覆盖。
"""
import sys, os, json, hashlib, io, time
sys.path.insert(0, r"D:\墨香电子书转换工坊工作区\src")
import fitz
import moxiang_core as CORE

OUT = r"D:\墨香电子书转换工坊工作区\output\保留原排版核查"
os.makedirs(OUT, exist_ok=True)

BOOKS = [
    ("电脑报2012年第01期_整本88页",
     r"G:\电子书\期刊杂志\电脑报2012到2026\2012（全）\电脑报2012年第01期.pdf"),
    ("ePub编辑器readme_整本33页_文字层",
     r"G:\应用\文字处理\ePub编辑器\readme.pdf"),
]


def render_fingerprints(path, scale=0.35):
    d = fitz.open(path)
    hs = []
    for pg in d:
        pix = pg.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        hs.append(hashlib.md5(pix.samples).hexdigest())
    n = d.page_count
    d.close()
    return n, hs


def text_chars(path, idxs):
    d = fitz.open(path)
    out = {}
    for i in idxs:
        if 0 <= i < d.page_count:
            out[i] = len(d[i].get_text().strip())
    d.close()
    return out


def main():
    res = []
    for name, src in BOOKS:
        if not os.path.exists(src):
            print("缺少样本", src, flush=True)
            continue
        rec = {"样本": name, "源文件": src}
        t0 = time.time()
        d = fitz.open(src)
        npages = d.page_count
        d.close()
        rec["页数"] = npages
        rec["原件大小MB"] = round(os.path.getsize(src) / 1048576, 1)
        scanned = CORE.pdf_scanned_pages(src)
        rec["原件无文字层页数"] = len(scanned)
        orig_tl = text_chars(src, list(range(min(npages, 30))))
        had_text = {i: v for i, v in orig_tl.items() if v >= 8}

        outdir = os.path.join(OUT, "整本_" + name.replace("/", "_"))
        os.makedirs(outdir, exist_ok=True)
        t1 = time.time()
        r = CORE.convert(src, outdir, "epub", ocr=True, dpi=200,
                         lex_fix=True, deep_fix=False, keep_layout=True,
                         out_name="成书")
        rec["转换耗时秒"] = round(time.time() - t1, 1)
        rec["主输出"] = os.path.basename(r.output) if r.output else ""
        rec["副本"] = os.path.basename(r.layout_copy) if r.layout_copy else ""
        rec["保真日志"] = [w for w in (r.warnings or []) if "保留原排版" in w]

        cp = r.layout_copy
        if cp and os.path.exists(cp):
            t2 = time.time()
            n1, h1 = render_fingerprints(src)
            n2, h2 = render_fingerprints(cp)
            rec["副本页数"] = n2
            rec["页数一致"] = (n1 == n2 == npages)
            same = sum(1 for a, b in zip(h1, h2) if a == b)
            rec["画面一致页数"] = same
            rec["画面一致率"] = round(100.0 * same / max(1, npages), 1)
            rec["指纹比对耗时秒"] = round(time.time() - t2, 1)
            rec["副本大小MB"] = round(os.path.getsize(cp) / 1048576, 1)

            tl = text_chars(cp, scanned)
            rec["扫描页补写后可读数"] = sum(1 for v in tl.values() if v >= 8)
            rec["扫描页可朗读率"] = round(
                100.0 * rec["扫描页补写后可读数"] / max(1, len(scanned)), 1)
            rec["隐藏文字层总字符"] = sum(tl.values())
            ctl = text_chars(cp, list(had_text.keys()))
            rec["原有文字层页增量"] = {str(i): ctl.get(i, 0) - v
                                       for i, v in had_text.items()}
            rec["无重复朗读"] = all(abs(ctl.get(i, 0) - v) <= 2
                                   for i, v in had_text.items())
        else:
            rec["错误"] = "副本未生成"
        rec["总耗时秒"] = round(time.time() - t0, 1)
        res.append(rec)
        print(json.dumps(rec, ensure_ascii=False, indent=1), flush=True)
    p = os.path.join(OUT, "整本核查结果.json")
    io.open(p, "w", encoding="utf-8").write(
        json.dumps(res, ensure_ascii=False, indent=2))
    print("已写出", p, flush=True)


if __name__ == "__main__":
    main()
