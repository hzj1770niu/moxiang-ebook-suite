# -*- coding: utf-8 -*-
"""真实「正常书」前后对照：改动前 v2.0.33 vs 改动后 v2.0.35。

回答四个问题：
  1. 加了「保留原排版」和朗读顺序修复后，正常书的主输出有没有被影响；
  2. 文字层/正常排版书的识别准确率与排版准确率实测值；
  3. 改动带来的「提升」到底落在哪里；
  4. 原排版该另存成什么格式、落到哪个路径。
口径统一复用 temp/qa_metrics.py；前后对照必须调同一函数。
"""
import sys, os, io, json, subprocess, hashlib, re, difflib, time

ROOT = r"D:\墨香电子书转换工坊工作区"
PY = os.path.join(ROOT, "Python313", "python.exe")
NEW = os.path.join(ROOT, "src")
OLD = os.path.join(ROOT, "temp", "old_2033", "src")
WORKER = os.path.join(ROOT, "temp", "qa_normal_worker.py")
TEMP = os.path.join(ROOT, "temp")
OUT = os.path.join(ROOT, "output", "正常书核查")
sys.path.insert(0, TEMP)
import qa_metrics as Q  # noqa: E402

BOOKS = [
    ("readme_文字层技术文档33页", r"G:\应用\文字处理\ePub编辑器\readme.pdf"),
    ("2020用数据看懂中国发展_文字层单栏53页",
     r"G:\电子书\2020年付费版电子书\2020：用数据看懂中国发展\2020：用数据看懂中国发展.pdf"),
    ("上瘾谜题_文字层单栏182页",
     r"G:\电子书\0111新书四本\0111新书四本\上瘾谜题\上瘾谜题.pdf"),
    ("ml_双栏文字层5页", r"G:\有声读物\文学朗诵\周末文萃\周末文萃二\ml.pdf"),
    ("小王子_原生EPUB正常排版",
     r"G:\电子书\100部国外名著最佳译本！值得收藏\100部国外名著最佳译本！值得收藏\11小王子.epub"),
]
# 需要额外验证「开关开启不影响主输出」的样本（前 2 本 + 原生 EPUB）
KEEP_ON_BOOKS = {0, 1, 4}


def norm(s):
    return re.sub(r"\s+", "", s or "")


def epub_body(path):
    """成书正文（按章顺序拼接的段落序列）与目录。"""
    chaps = Q.epub_texts(path)
    paras = [p for _, ps in chaps for p in ps]
    navfile, nav = Q.nav_items(path)
    return paras, nav


def pdf_source_text(path):
    import fitz
    d = fitz.open(path)
    s = "".join(pg.get_text() for pg in d)
    d.close()
    return s


def source_text(path):
    if path.lower().endswith(".epub"):
        paras, _ = epub_body(path)
        return "\n".join(paras)
    return pdf_source_text(path)


def char_keep_ratio(src_text, out_text):
    """源文字层字符在成书中的保留率（difflib 最长匹配块口径）。"""
    a, b = norm(src_text), norm(out_text)
    if not a:
        return None
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    matched = sum(bl.size for bl in sm.get_matching_blocks())
    return round(100.0 * matched / len(a), 2)


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_one(core_dir, src, outdir, keep):
    os.makedirs(outdir, exist_ok=True)
    rj = os.path.join(outdir, "result.json")
    if os.path.exists(rj):
        try:
            return json.load(io.open(rj, encoding="utf-8"))
        except Exception:
            pass
    p = subprocess.run([PY, WORKER, core_dir, src, outdir, str(int(keep))],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=900)
    if not os.path.exists(rj):
        return {"error": "worker 未产出 result.json",
                "stdout": (p.stdout or "")[-800:], "stderr": (p.stderr or "")[-800:]}
    return json.load(io.open(rj, encoding="utf-8"))


def main():
    os.makedirs(OUT, exist_ok=True)
    report = []
    for bi, (name, src) in enumerate(BOOKS):
        if not os.path.exists(src):
            print("缺少样本", src, flush=True)
            continue
        base = os.path.join(OUT, name)
        cases = [("old_2033", OLD, 0), ("new_2035_关", NEW, 0)]
        if bi in KEEP_ON_BOOKS:
            cases.append(("new_2035_开", NEW, 1))
        rec = {"样本": name, "源文件": src, "类型": "EPUB 原生" if src.lower().endswith(".epub") else "PDF 文字层"}
        results = {}
        for tag, core, keep in cases:
            t0 = time.time()
            r = run_one(core, src, os.path.join(base, tag), keep)
            r["墙钟耗时秒"] = round(time.time() - t0, 1)
            results[tag] = r
            print("[%s] %s -> %s" % (name, tag, "OK" if not r.get("error") else r["error"]), flush=True)
        rec["运行"] = results

        # ---- 主输出逐字 / 指标 / 目录 前后对照 ----
        a, b = results.get("old_2033", {}), results.get("new_2035_关", {})
        if a.get("output") and b.get("output") and os.path.exists(a["output"]) and os.path.exists(b["output"]):
            pa, na = epub_body(a["output"])
            pb, nb = epub_body(b["output"])
            rec["主输出正文逐字一致_改动前后"] = (pa == pb)
            rec["主输出目录一致_改动前后"] = (na == nb)
            ma, mb = Q.metrics(a["output"]), Q.metrics(b["output"])
            rec["指标_改动前"] = ma
            rec["指标_改动后"] = mb
            rec["指标全项一致"] = (ma == mb)
            rec["识别准确率_源文字层字符保留率"] = char_keep_ratio(source_text(src), "\n".join(pb))
            rec["排版准确率_段落句末收尾率"] = mb["end_rate"]
            rec["相邻重复段"] = mb["adj_dup"]
            rec["噪声行"] = mb["noise_lines"]
            rec["字数"] = mb["chars"]
            rec["段落数"] = mb["paras"]
            rec["章节数"] = mb["chapters"]
            rec["字节一致_改动前后"] = (md5(a["output"]) == md5(b["output"]))
            # 开关隔离
            c = results.get("new_2035_开")
            if c and c.get("output") and os.path.exists(c["output"]):
                pc, nc = epub_body(c["output"])
                rec["开关开启_主输出正文逐字一致"] = (pc == pb)
                rec["开关开启_目录一致"] = (nc == nb)
                cp = c.get("layout_copy") or ""
                rec["保真副本"] = os.path.basename(cp) if cp else ""
                if cp and os.path.exists(cp):
                    rec["保真副本字节级等于原件"] = (md5(cp) == md5(src))
                    rec["保真副本大小MB"] = round(os.path.getsize(cp) / 1048576, 2)
                rec["关闭时无副本"] = not (b.get("layout_copy") or "")
        report.append(rec)
        print("  前后正文一致=%s 指标一致=%s 字符保留率=%s 收尾率=%s" % (
            rec.get("主输出正文逐字一致_改动前后"), rec.get("指标全项一致"),
            rec.get("识别准确率_源文字层字符保留率"), rec.get("排版准确率_段落句末收尾率")), flush=True)

    with io.open(os.path.join(OUT, "正常书前后对照.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("===== 汇总 =====", flush=True)
    for r in report:
        print("%-38s 前后一致=%-5s 指标一致=%-5s 保留率=%-6s 收尾率=%-5s 重复=%s" % (
            r["样本"][:38], r.get("主输出正文逐字一致_改动前后"), r.get("指标全项一致"),
            r.get("识别准确率_源文字层字符保留率"), r.get("排版准确率_段落句末收尾率"),
            r.get("相邻重复段")), flush=True)


if __name__ == "__main__":
    main()
