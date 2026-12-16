# -*- coding: utf-8 -*-
"""一键校对模块回归：整本/当前页/取消/缓存/单页/PDF文字层。"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, r"D:/墨香电子书转换工坊工作区/src")
sys.path.insert(0, r"D:/墨香电子书转换工坊工作区/output")
import moxiang_proofread as PR
import moxiang_lexicon as LX
import test_proofread_benchmark as B

LX.load_biglex()
clean = B.make_book(pages=12)
noisy = {k: B.corrupt(v, .10, 3000 + k) for k, v in clean.items()}
fixed, stats = PR.proofread_pages(noisy)
assert stats["changed"] > 0
for k in clean:
    assert len(fixed[k]) == len(clean[k])
    for a, b, c in zip(noisy[k], fixed[k], clean[k]):
        assert not (a != b and b != c), ("出现改错", k, a, b, c)

changed_page = next(k for k in sorted(noisy) if fixed[k] != noisy[k])
before = noisy[changed_page]
only, _ = PR.proofread_pages(noisy, target=changed_page)
assert only[changed_page] == fixed[changed_page]
for k in noisy:
    if k != changed_page:
        assert only[k] == noisy[k]

try:
    PR.proofread_pages(noisy, should_stop=lambda: True)
    raise AssertionError("取消未生效")
except PR.ProofreadCancelled:
    pass

# 干净书零改动
clean2 = B.make_book(pages=8)
same, st = PR.proofread_pages(clean2)
assert same == clean2 and st["changed"] == 0

# 单页安全词库路径
one, st = PR.proofread_pages({0: "炙甘草汤中黄芩与茯苓配伍。"})
assert len(one[0]) == len("炙甘草汤中黄芩与茯苓配伍。")

with tempfile.TemporaryDirectory(dir=r"D:/墨香电子书转换工坊工作区/output") as td:
    p = Path(td) / "样本.txt"
    p.write_text("测试", encoding="utf-8")
    assert PR.save_cache(str(p), {0: "校正后"})
    assert PR.load_cache(str(p)) == {0: "校正后"}
    assert PR.clear_cache(str(p)) and PR.load_cache(str(p)) is None

    # PDF 文字层读取，不触发 OCR
    import fitz
    pdf = Path(td) / "样本.pdf"
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_textbox(pg.rect, "这是足够长的文字层测试。" * 20,
                      fontsize=11, fontname="china-s")
    doc.save(str(pdf))
    doc.close()
    pages = PR.read_ocr_pages(str(pdf))
    assert pages and "文字层测试" in pages[0]

    # 转换流程必须优先应用保存的校对缓存
    import moxiang_core as core
    cached = {0: "已校对内容" * 30}
    assert PR.save_cache(str(pdf), cached)
    result = core.convert(str(pdf), td, fmt="txt", ocr=False)
    assert result.output and Path(result.output).is_file(), result.warnings
    converted = Path(result.output).read_text(encoding="utf-8")
    assert "已校对内容" in converted and "文字层测试" not in converted
    assert PR.clear_cache(str(pdf))

print("PROOFREAD_TEST_OK", json.dumps(stats, ensure_ascii=False))
