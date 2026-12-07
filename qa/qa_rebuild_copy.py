# -*- coding: utf-8 -*-
"""不二次 OCR，复用上一轮保真副本里已识别的文字，用修复后的写出逻辑重建副本。

用于秒级验证「朗读顺序」两处修复：
  1) y 坐标严格单调、不回绕 —— 按内容流与按坐标取字得到同一顺序
  2) 栏间短标题归到页尾 —— 句子不再被广告/栏目标题念断
"""
import sys, os
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"D:\墨香电子书转换工坊工作区\src")
import fitz
import moxiang_core as C

SRC = r"G:\电子书\期刊杂志\电脑报2012到2026\2012（全）\电脑报2012年第01期.pdf"
OLD = (r"D:\墨香电子书转换工坊工作区\output\保留原排版核查"
       r"\整本_电脑报2012年第01期_整本88页\成书（原排版保真）.pdf")
NEW = r"D:\墨香电子书转换工坊工作区\output\保留原排版核查\重建_修复朗读顺序.pdf"

d = fitz.open(OLD)
items = {}
for i in range(d.page_count):
    lines = [s.strip() for s in d[i].get_text("text").split("\n") if s.strip()]
    if lines:
        items[i] = [(s,) for s in C._reading_order_for_speech(lines)]
d.close()
ret, err = C.write_pdf_layout(SRC, NEW, items, dpi=200)
print("重建结果:", ret, err, "页数:", len(items))

# 画面保真校验
a = fitz.open(SRC)
b = fitz.open(NEW)
same = 0
for i in range(min(a.page_count, b.page_count)):
    pa = a[i].get_pixmap(matrix=fitz.Matrix(0.35, 0.35), alpha=False)
    pb = b[i].get_pixmap(matrix=fitz.Matrix(0.35, 0.35), alpha=False)
    if pa.samples == pb.samples:
        same += 1
print("画面一致页数: %d/%d" % (same, b.page_count))
a.close()
b.close()
