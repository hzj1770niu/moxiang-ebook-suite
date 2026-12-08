# -*- coding: utf-8 -*-
"""广告/ABBYY 核查 worker：单版本单样本，独立进程避免模块缓存串味。

用法: qa_ad_worker.py <core_dir> <src> <outdir> <flags:0|1|2|3>
  flags 位：bit0=ad_filter（广告与水印过滤），bit1=abbyy（ABBYY 文档结构分析）
  0=全关  1=仅广告  2=仅ABBYY  3=两者都开
参数与真实界面默认一致（lex 开、deep 关、ocr 开、keep_layout 关）。
"""
import sys, os, json, io, time, traceback


def run(core_dir, src, outdir, flags):
    sys.path.insert(0, core_dir)
    import moxiang_core as C
    flags = int(flags)
    ad_on, ab_on = bool(flags & 1), bool(flags & 2)
    kw = dict(fmt="epub", ocr=True, dpi=200, lex_fix=True, deep_fix=False,
              keep_layout=False, out_name="成书")
    kw["ad_filter"] = ad_on
    kw["abbyy"] = ab_on
    t0 = time.time()
    r = C.convert(src, outdir, **kw)
    return {
        "output": str(r.output) if r.output else "",
        "pages": r.pages,
        "mode": r.mode,
        "chars": r.chars,
        "paragraphs": r.paragraphs,
        "elapsed": round(time.time() - t0, 2),
        "warnings": list(r.warnings or []),
        "core_version": getattr(C, "APP_VERSION", "?"),
        "ad_filter": ad_on,
        "abbyy": ab_on,
        "abbyy_stats": dict(getattr(C, "LAST_ABBYY_STATS", {})),
    }


if __name__ == "__main__":
    core_dir, src, outdir, flags = sys.argv[1:5]
    os.makedirs(outdir, exist_ok=True)
    try:
        res = run(core_dir, src, outdir, flags)
    except Exception as e:
        res = {"error": "%s: %s" % (type(e).__name__, e),
               "trace": traceback.format_exc()[-1500:]}
    with io.open(os.path.join(outdir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False)[:600])
