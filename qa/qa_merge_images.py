# -*- coding: utf-8 -*-
"""多张图片合并导出回归：逐张 OCR + 边识别边写出 + 各格式导出。

测试输出全部写在 D 盘工作区 output/_merge_images_test 下。
"""
import os
import sys
import shutil
from pathlib import Path

ROOT = Path(r"D:/墨香电子书转换工坊工作区")
sys.path.insert(0, str(ROOT / "src"))

import moxiang_core as core
import moxiang_merge as merge

OUT = ROOT / "output" / "_merge_images_test"
OUT.mkdir(parents=True, exist_ok=True)

RESULTS = []


def make_images(n=3):
    """生成 n 张带中文文字的图片，供真实 OCR 使用。"""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(r"C:/Windows/Fonts/msyh.ttc", 38)
    texts = [
        ["第一章 山行", "远上寒山石径斜", "白云生处有人家"],
        ["第二章 江雪", "千山鸟飞绝", "万径人踪灭"],
        ["第三章 春晓", "春眠不觉晓", "处处闻啼鸟"],
    ]
    paths = []
    for i in range(n):
        lines = texts[i % len(texts)]
        im = Image.new("RGB", (900, 420), "white")
        d = ImageDraw.Draw(im)
        y = 45
        for line in lines:
            d.text((60, y), line, font=font, fill="black")
            y += 90
        p = OUT / ("图片%02d.png" % (i + 1))
        im.save(p)
        paths.append(str(p))
    return paths


def check(fmt, paths, use_real_ocr=True, expect_ext=None, split_mode=None,
          cover_mode=None, settings=None):
    ext = expect_ext or core.OUTPUT_EXT.get(fmt, "." + fmt)
    dst = OUT / ("合并结果_%s%s" % (fmt, ext))
    if dst.exists():
        dst.unlink()
    logs = []

    def prog(msg, ratio=None):
        logs.append((str(msg), ratio))

    kw = {}
    if split_mode:
        kw["split_mode"] = split_mode
    if cover_mode:
        kw["cover_mode"] = cover_mode
    if settings:
        kw["settings"] = settings
    try:
        res = merge.merge_books(paths, dst, fmt=fmt, title="多图合并测试",
                                author="测试", progress=prog, **kw)
    except Exception as e:
        import traceback
        RESULTS.append((fmt, "FAIL", "%s: %s" % (type(e).__name__, e),
                        traceback.format_exc()[-800:]))
        print(fmt, "FAIL", type(e).__name__, str(e)[:300])
        return
    ok = dst.is_file() and dst.stat().st_size > 0
    # 内容校验：docx 用 zip 读 document.xml，epub 用 zip，txt 直接读
    content = ""
    has_text = False
    try:
        if ext == ".txt":
            content = dst.read_text(encoding="utf-8")
            has_text = ("测试文字" in content or "测试章节" in content
                        or "正文内容" in content)
        elif ext in (".docx", ".epub"):
            import zipfile
            with zipfile.ZipFile(dst) as z:
                names = z.namelist()
                target = "word/document.xml" if ext == ".docx" else None
                if target is None:
                    target = next((n for n in names if n.endswith(".xhtml")
                                   and "chap" in n), names[0])
                content = z.read(target).decode("utf-8", "ignore")
            has_text = ("测试文字" in content or "测试章节" in content
                        or "正文内容" in content)
        elif ext == ".pdf":
            head = dst.read_bytes()[:8]
            has_text = head.startswith(b"%PDF")
        elif ext in (".mobi", ".azw3"):
            head = dst.read_bytes()[:80]
            has_text = b"BOOKMOBI" in head or b"MOBI" in head or b"TPZ" in head
        elif ext == ".rtf":
            raw = dst.read_bytes()
            has_text = raw.startswith(b"{\\rtf") and len(raw) > 1000
        else:
            has_text = dst.stat().st_size > 1000
    except Exception as e:
        content = "READERR:" + str(e)
    # 中间文件必须清理干净
    leftovers = [p.name for p in OUT.glob(".*moxiang_merge*")]
    passed = ok and has_text and not leftovers
    RESULTS.append((fmt, "PASS" if passed else "FAIL",
                    "size=%d chars=%d chapters=%d failed=%s warnings=%s"
                    % (dst.stat().st_size if ok else 0, res.chars, res.chapters,
                       res.failed, res.warnings[:3]),
                    "leftovers=%s logs=%d" % (leftovers, len(logs))))
    print(fmt, "PASS" if passed else "FAIL",
          "size", dst.stat().st_size if ok else 0, "chars", res.chars,
          "chapters", res.chapters, "failed", res.failed,
          "leftovers", leftovers, "logs", len(logs))


def main():
    fake = []
    for i in range(3):
        p = OUT / ("伪图%02d.png" % (i + 1))
        p.write_bytes(b"fake")
        fake.append(str(p))
    # 打桩：避免每个格式都加载 OCR 引擎，专注验证导出管线
    core.read_image = lambda src, ocr_engine=None: (
        "第%s张图片识别出的测试文字。\n\n第一章 测试章节" %
        Path(src).stem[-2:], "")

    print("=== 打桩：各格式导出（含之前报错的 docx_tpl）===")
    for fmt in ("txt", "epub", "docx_tpl", "docx", "pdf", "pdf_layout",
                "mobi", "azw3", "rtf"):
        check(fmt, fake, expect_ext=core.OUTPUT_EXT.get(fmt, "." + fmt))

    print("=== 分章方式 / 封面 / 设置传递 ===")
    check("epub", fake, expect_ext=".epub", split_mode=merge.SPLIT_FILE)
    check("epub", fake, expect_ext=".epub", cover_mode=merge.COVER_FIRST)
    check("docx_tpl", fake, expect_ext=".docx",
          settings={"threads": 2, "use_dml": False, "lex_fix": True})

    print("=== 混合 TXT 与图片 ===")
    txt = OUT / "正文.txt"
    txt.write_text("这是 TXT 文件里的正文内容。\n\n第二章 补充章节", encoding="utf-8")
    check("txt", [fake[0], str(txt), fake[1]], expect_ext=".txt")

    print("=== 失败文件跳过 ===")
    bad = OUT / "空图.png"
    bad.write_bytes(b"")
    check("txt", [fake[0], str(bad), fake[1]], expect_ext=".txt")

    print("=== 停止时保留已写出内容 ===")
    class StopAfterTwo:
        def __init__(self):
            self.n = 0

        def check(self):
            self.n += 1
            return self.n <= 2

    p = OUT / "停止测试.txt"
    if p.exists():
        p.unlink()
    try:
        merge.merge_books(fake, p, fmt="txt", pause_ctrl=StopAfterTwo())
    except core.TaskStopped:
        pass
    print("stopped_partial", p.is_file(), p.stat().st_size if p.is_file() else 0)
    RESULTS.append(("stop_keeps_partial",
                    "PASS" if p.is_file() and p.stat().st_size > 0 else "FAIL",
                    "size=%d" % (p.stat().st_size if p.is_file() else 0), ""))

    print("\n=== SUMMARY ===")
    bad = [r for r in RESULTS if r[1] != "PASS"]
    for r in RESULTS:
        print(r[0], r[1], r[2], r[3] if r[1] != "PASS" else "")
    print("TOTAL", len(RESULTS), "PASS", len(RESULTS) - len(bad), "FAIL", len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
