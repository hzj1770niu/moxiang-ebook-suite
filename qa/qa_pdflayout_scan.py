# -*- coding: utf-8 -*-
"""用户最关心的一条路径实跑：无文字层扫描书 → 选「PDF 原版式·可朗读」。

对照同一份扫描件走「保留原排版」开关生成的保真副本，验证：
  视觉画面是否 100% 原排版 + 读屏朗读顺序是否正常（不串栏、不回绕、不念断）。
"""
import sys, os, json, io, hashlib
ROOT = r"D:\墨香电子书转换工坊工作区"
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "temp"))
import moxiang_core as C
import qa_metrics as Q
import fitz

SRC = os.path.join(ROOT, "output", "保留原排版核查", "_slice_扫描杂志_前4页.pdf")
OUT = os.path.join(ROOT, "output", "原排版导出路径核查")
os.makedirs(OUT, exist_ok=True)


def fingerprints(path, scale=0.35):
    d = fitz.open(path)
    hs = [hashlib.md5(pg.get_pixmap(matrix=fitz.Matrix(scale, scale),
                                    alpha=False).samples).hexdigest() for pg in d]
    n = d.page_count
    d.close()
    return n, hs


def main():
    src = SRC
    n0, h0 = fingerprints(src)
    print("源：%d 页，零文字层扫描件，%s" % (
        n0, hashlib.md5(open(src, "rb").read()).hexdigest()[:10]), flush=True)

    cases = [
        ("A_PDF原版式可朗读", dict(fmt="pdf_layout", keep_layout=False)),
        ("B_保留原排版副本", dict(fmt="epub", keep_layout=True)),
    ]
    res = []
    for tag, kw in cases:
        d = os.path.join(OUT, tag)
        os.makedirs(d, exist_ok=True)
        r = C.convert(src, d, ocr=True, dpi=200, lex_fix=True, deep_fix=False,
                      out_name="成书", **kw)
        pdf = r.output if kw["fmt"] == "pdf_layout" else r.layout_copy
        rec = {"方案": tag, "主输出": os.path.basename(r.output or ""),
               "副本": os.path.basename(r.layout_copy or ""),
               "mode": r.mode, "耗时": r.elapsed}
        if pdf and os.path.exists(pdf):
            n1, h1 = fingerprints(pdf)
            rec["文件"] = os.path.basename(pdf)
            rec["画面一致率"] = round(100.0 * sum(a == b for a, b in zip(h0, h1)) / n0, 1)
            rec["页数一致"] = (n1 == n0)
            m = Q.pdf_reading_order_metrics(pdf, src)
            for k in ("补写页", "原样页", "隐藏文字字符", "补写页_顺序一致率",
                      "补写文字自身单调率", "补写页_坐标回绕",
                      "朗读被短行念断处数", "不一致页号"):
                rec[k] = m[k]
            # 逐页取字前几行，直观看有没有左右栏交替
            doc = fitz.open(pdf)
            rec["样例_按内容流"] = [s.strip() for s in doc[0].get_text(
                "text", sort=False).splitlines() if s.strip()][:8]
            rec["样例_按坐标"] = [s.strip() for s in doc[0].get_text(
                "text", sort=True).splitlines() if s.strip()][:8]
            doc.close()
        rec["日志"] = [w for w in (r.warnings or []) if "原版式" in w or "保留原排版" in w]
        res.append(rec)
        print("[%s] %s\n  画面一致率=%s 顺序一致率=%s 回绕=%s 念断=%s" % (
            tag, rec.get("文件"), rec.get("画面一致率"),
            rec.get("补写页_顺序一致率"), rec.get("补写页_坐标回绕"),
            rec.get("朗读被短行念断处数")), flush=True)
    with io.open(os.path.join(OUT, "扫描书原排版导出对照.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print("===== 逐页前8行对照（第1页） =====", flush=True)
    for r in res:
        print(r["方案"], "按内容流:", r.get("样例_按内容流"), flush=True)
        print(" " * 8, "按坐标:", r.get("样例_按坐标"), flush=True)


if __name__ == "__main__":
    main()
