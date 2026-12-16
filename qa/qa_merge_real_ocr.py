# -*- coding: utf-8 -*-
"""真实图片 OCR 合并回归：验证现有「一个一个」引擎只加载一次、逐张复用。"""
import sys
import time
from pathlib import Path

ROOT = Path(r"D:/墨香电子书转换工坊工作区")
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "output" / "_merge_images_test"

import moxiang_core as core
import moxiang_merge as merge
from test_merge_images import make_images

orig_load = core.load_ocr_engine
orig_read = core.read_image
load_calls = []
read_calls = []


def spy_load(*a, **kw):
    load_calls.append((a, kw))
    return orig_load(*a, **kw)


def spy_read(src, ocr_engine=None):
    read_calls.append((Path(src).name, ocr_engine is not None))
    return orig_read(src, ocr_engine)


core.load_ocr_engine = spy_load
core.read_image = spy_read


def main():
    imgs = make_images(3)
    print("images", [Path(p).name for p in imgs])
    results = []
    for fmt in ("txt", "docx_tpl", "epub"):
        load_calls.clear()
        read_calls.clear()
        dst = OUT / ("真实OCR_%s%s" % (fmt, core.OUTPUT_EXT[fmt]))
        if dst.exists():
            dst.unlink()
        t0 = time.time()
        res = merge.merge_books(imgs, dst, fmt=fmt, title="真实图片合并",
                                settings={"threads": 2, "use_dml": False})
        el = round(time.time() - t0, 1)
        ok = (dst.is_file() and dst.stat().st_size > 0 and res.chars > 0
              and len(load_calls) == 1 and len(read_calls) == 3
              and all(eng for _n, eng in read_calls)
              and not res.failed)
        content = ""
        if fmt == "txt":
            content = dst.read_text(encoding="utf-8")
        elif fmt == "docx_tpl":
            import zipfile
            with zipfile.ZipFile(dst) as z:
                content = z.read("word/document.xml").decode("utf-8", "ignore")
        else:
            import zipfile
            with zipfile.ZipFile(dst) as z:
                n = next(x for x in z.namelist() if "chap" in x and x.endswith(".xhtml"))
                content = z.read(n).decode("utf-8", "ignore")
        hit = [w for w in ("山行", "江雪", "春晓", "寒山", "鸟飞", "闻啼")
               if w in content]
        ok = ok and len(hit) >= 2
        results.append((fmt, ok))
        print(fmt, "PASS" if ok else "FAIL", "size", dst.stat().st_size,
              "chars", res.chars, "elapsed", el,
              "load_calls", len(load_calls), "read_calls", len(read_calls),
              "engine_reused", all(e for _n, e in read_calls),
              "ocr_hits", hit, "warnings", res.warnings[:3])
    bad = [f for f, ok in results if not ok]
    print("REAL_OCR_TOTAL", len(results), "PASS", len(results) - len(bad),
          "FAIL", len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
