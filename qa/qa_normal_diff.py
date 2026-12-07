# -*- coding: utf-8 -*-
"""诊断「前后正文不一致」到底差在哪：逐段 diff + 指标差 + 开关隔离。"""
import sys, os, io, json, difflib
ROOT = r"D:\墨香电子书转换工坊工作区"
sys.path.insert(0, os.path.join(ROOT, "temp"))
import qa_metrics as Q

OUT = os.path.join(ROOT, "output", "正常书核查")
data = json.load(io.open(os.path.join(OUT, "正常书前后对照.json"), encoding="utf-8"))


def body(p):
    return [x for _, ps in Q.epub_texts(p) for x in ps]


for rec in data:
    runs = rec["运行"]
    p_old = runs.get("old_2033", {}).get("output", "")
    p_new = runs.get("new_2035_关", {}).get("output", "")
    p_on = runs.get("new_2035_开", {}).get("output", "")
    if not (p_old and p_new and os.path.exists(p_old) and os.path.exists(p_new)):
        continue
    a, b = body(p_old), body(p_new)
    print("=" * 78)
    print(rec["样本"])
    print("  段落数 old/new = %d / %d   总字符 = %d / %d" % (
        len(a), len(b), sum(map(len, a)), sum(map(len, b))))
    if a == b:
        print("  正文逐字一致 = True")
    else:
        sm = difflib.SequenceMatcher(None, "\n".join(a), "\n".join(b), autojunk=False)
        print("  正文相似度 = %.4f%%" % (100 * sm.ratio()))
        first = None
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                first = (i, x, y)
                break
        if first:
            print("  首处不同段 #%d: OLD %r" % (first[0], first[1][:90]))
            print("                NEW %r" % (first[2][:90],))
        ops = [op for op in sm.get_opcodes() if op[0] != "equal"]
        print("  差异块数 = %d" % len(ops))
        for tag, i1, i2, j1, j2 in ops[:6]:
            print("    %-8s old[%d:%d]=%r  new[%d:%d]=%r" % (
                tag, i1, i2, "\n".join(a)[i1:i2][:60],
                j1, j2, "\n".join(b)[j1:j2][:60]))
    ma, mb = rec.get("指标_改动前", {}), rec.get("指标_改动后", {})
    for k in ("paras", "chars", "end_rate", "adj_dup", "noise_lines", "typo_total", "median_len"):
        print("  %-12s %-10s -> %-10s %s" % (k, ma.get(k), mb.get(k),
                                             "" if ma.get(k) == mb.get(k) else "  <<< 变化"))
    if p_on and os.path.exists(p_on):
        c = body(p_on)
        print("  开关开启 vs 关闭：正文一致 = %s" % (c == b))
    print("  运行信息 old: mode=%s repaired=%s elapsed=%s" % (
        runs["old_2033"].get("mode"), runs["old_2033"].get("repaired"),
        runs["old_2033"].get("elapsed")))
    print("  运行信息 new: mode=%s repaired=%s elapsed=%s" % (
        runs["new_2035_关"].get("mode"), runs["new_2035_关"].get("repaired"),
        runs["new_2035_关"].get("elapsed")))
