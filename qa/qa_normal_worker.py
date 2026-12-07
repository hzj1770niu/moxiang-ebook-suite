# -*- coding: utf-8 -*-
"""单版本单样本转换 worker：由 qa_normal_books.py 以独立进程调用。

目的：把「改动前 v2.0.33」与「改动后 v2.0.35」的 core 彻底隔离，
避免同名模块缓存串味；参数与真实界面默认一致（lex 开、deep 关、ocr 开）。
"""
import sys, os, json, io, time, inspect, traceback


def run(core_dir, src, outdir, keep):
    sys.path.insert(0, core_dir)
    import moxiang_core as C

    kw = dict(fmt="epub", ocr=True, dpi=200, lex_fix=True, deep_fix=False,
              out_name="成书")
    has_keep = "keep_layout" in inspect.signature(C.convert).parameters
    if has_keep:
        kw["keep_layout"] = bool(int(keep))
    t0 = time.time()
    r = C.convert(src, outdir, **kw)
    return {
        "output": str(r.output) if r.output else "",
        "layout_copy": str(getattr(r, "layout_copy", "") or ""),
        "pages": r.pages,
        "mode": r.mode,
        "chars": r.chars,
        "paragraphs": r.paragraphs,
        "repaired": r.repaired,
        "suspicious": r.suspicious,
        "elapsed": round(time.time() - t0, 2),
        "warnings": list(r.warnings or []),
        "has_keep_layout_param": has_keep,
        "core_version": getattr(C, "APP_VERSION", "?"),
    }


if __name__ == "__main__":
    core_dir, src, outdir, keep = sys.argv[1:5]
    os.makedirs(outdir, exist_ok=True)
    try:
        res = run(core_dir, src, outdir, keep)
    except Exception as e:
        res = {"error": "%s: %s" % (type(e).__name__, e),
               "trace": traceback.format_exc()[-1500:]}
    with io.open(os.path.join(outdir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False)[:600])
