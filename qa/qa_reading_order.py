# -*- coding: utf-8 -*-
"""「保留原排版」保真副本朗读顺序核查（整本真实文件）。

口径统一由 qa_metrics.pdf_reading_order_metrics 提供，见任务书第 10.8 节。
读屏读 PDF 有两种取字方式：按内容流顺序（NVDA 等）、按坐标推断阅读顺序
（Acrobat 朗读 / 复制文本，fitz sort=True）；两者行序列必须完全一致。
责任范围只算「补写页」；原件自带文字层的页原样保留，顺序由原书决定。
"""
import sys, os, json, io
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"D:\墨香电子书转换工坊工作区\temp")
from qa_metrics import pdf_reading_order_metrics

ROOT = r"D:\墨香电子书转换工坊工作区"
Q = r"output\保留原排版核查"
CASES = [
    (u"2.0.35 修复后·重建副本（电脑报88页）",
     os.path.join(ROOT, Q, u"重建_修复朗读顺序.pdf"),
     r"G:\电子书\期刊杂志\电脑报2012到2026\2012（全）\电脑报2012年第01期.pdf"),
    (u"2.0.35 修复后·整本端到端实跑副本（电脑报88页）",
     os.path.join(ROOT, Q, u"整本_电脑报2012年第01期_整本88页\成书（原排版保真）.pdf"),
     r"G:\电子书\期刊杂志\电脑报2012到2026\2012（全）\电脑报2012年第01期.pdf"),
    (u"2.0.34 修复前·旧副本（电脑报88页）",
     os.path.join(ROOT, Q, u"旧版对照_成书（原排版保真）.pdf"),
     r"G:\电子书\期刊杂志\电脑报2012到2026\2012（全）\电脑报2012年第01期.pdf"),
    (u"readme 33页（32页原样 + 1页补写）",
     os.path.join(ROOT, Q, u"整本_ePub编辑器readme_整本33页_文字层\成书（原排版保真）.pdf"),
     r"G:\应用\文字处理\ePub编辑器\readme.pdf"),
]


def main():
    out = {}
    for name, cp, sp in CASES:
        print("=" * 72)
        print(name)
        if not os.path.exists(cp):
            print("  文件不存在（跳过）：", cp)
            continue
        r = pdf_reading_order_metrics(cp, sp)
        out[name] = r
        for k in ("页数", "补写页", "原样页", "隐藏文字字符",
                  "补写页_两种方式不一致", "补写页_顺序一致率",
                  "补写页_坐标回绕", "补写文字自身单调率",
                  "原样页_两种方式不一致(原书自带)",
                  "朗读被短行念断处数"):
            print("  %-32s %s" % (k, r[k]))
        print("  不一致页号", r["不一致页号"])
        for i, lines in list(r["样例前3页文字"].items())[:1]:
            print("  --- 第%d页按内容流朗读的前几行 ---" % (i + 1))
            for s in lines[:10]:
                print("    " + s[:64])
    with io.open(os.path.join(ROOT, Q, u"朗读顺序核查.json"),
                 "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
