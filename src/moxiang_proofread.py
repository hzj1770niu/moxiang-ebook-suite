# -*- coding: utf-8 -*-
"""OCR 识别文字的一键校对：词库/上下文纠错 + 可选神经模型。

两个软件共用同一套实现。校对只做等长字符替换，不增删字、不改句子说法；
当前页校对借用整本书作为词频与上下文证据，整本校对则统一统计后处理。
"""
from __future__ import annotations

import moxiang_diag as _diag
import hashlib
import json
import os
import time
from pathlib import Path

SEP = "\x00"


class ProofreadCancelled(Exception):
    pass


def _check(should_stop):
    if should_stop and should_stop():
        raise ProofreadCancelled()


def _supported_change(LX, counts, text, idx, cur, alt):
    """神经模型的建议也必须得到整本上下文支持，避免把正确字顺手改错。"""
    best = (0, 0)
    for length in (4, 3, 2):
        for off in range(length):
            j = idx - off
            if j < 0 or j + length > len(text):
                continue
            wa = text[j:j + off] + alt + text[j + off + 1:j + length]
            wc = text[j:j + off] + cur + text[j + off + 1:j + length]
            if not all(LX._CJK.match(c) for c in wa):
                continue
            a, c = counts.get(wa, 0), counts.get(wc, 0)
            if a > best[0] or (a == best[0] and c < best[1]):
                best = (a, c)
    return best[0] >= 2 and best[0] >= 2 * max(best[1], 1)


def proofread_pages(page_texts, target=None, deep=False, gpu=False,
                    progress=None, should_stop=None):
    """校对按页文本，返回 (新page_texts, 统计字典)。

    target=None 表示整本；否则只校对 target 这一页，但以整本为上下文。
    """
    pages = {int(k): str(v or "") for k, v in dict(page_texts).items()}
    if not pages:
        return {}, {"changed": 0, "lex_changed": 0, "deep_changed": 0,
                    "deep_used": False, "seconds": 0.0, "details": []}
    started = time.time()
    keys = sorted(pages)
    reference = SEP.join(pages[k] for k in keys)
    stats = {"changed": 0, "lex_changed": 0, "deep_changed": 0,
             "deep_used": False, "seconds": 0.0, "details": []}
    try:
        import moxiang_lexicon as LX
    except Exception as e:
        raise RuntimeError("纠错模块不可用：%s" % e)

    def say(msg, ratio=None):
        if progress:
            try:
                progress(msg, ratio)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_proofread.py:69")

    evidence_counts = LX._ngram_votes(reference)

    def run_one(text, label, ratio):
        _check(should_stop)
        say(label + "：词库与上下文纠错", ratio)
        if len(keys) > 1:
            # 多页书用整本重复证据，优先高精度；实测比「凭单个常见词就改」误改少。
            new, nlex, detail = LX.context_repair_conservative(
                text, reference=reference, min_support=2, ratio=2)
        else:
            # 单图/单页没有整本重复证据，只允许安全专业字组走词库单点判据。
            new, nlex, detail = LX.context_repair(
                text, reference=reference, safe_pairs_only=True)
        _check(should_stop)
        if deep:
            try:
                import moxiang_csc as CSC
                if CSC.available():
                    stats["deep_used"] = True
                    say(label + "：神经模型复核", min(1.0, (ratio or 0) + 0.05))
                    # 把神经模型的逐窗进度透传给界面：深度校对往往比词库阶段
                    # 慢得多，若这段不上报进度，用户会看到界面长时间不动、
                    # 读屏也无声，误以为卡死（实测单页约 2~3 秒）。
                    def _deep_progress(msg, r=None):
                        say(msg, min(1.0, 0.1 + 0.85 * float(r or 0)))
                    model, _, _ = CSC.correct(
                        new, use_dml=bool(gpu), should_stop=should_stop,
                        progress=_deep_progress)
                    # CSC.correct 内部遇到 should_stop 只会 break 返回，不会抛
                    # 异常；若不在返回后复查取消，校对会照常走到"校对完成"，
                    # 用户在神经模型阶段点的"取消校对"就石沉大海。这里补一刀
                    # 统一抛 ProofreadCancelled，走"已取消、原文未改动"分支。
                    _check(should_stop)
                    chars = list(new)
                    ndeep = 0
                    for i, (old, cand) in enumerate(zip(new, model)):
                        if old == cand:
                            continue
                        if len(keys) > 1 and not _supported_change(
                                LX, evidence_counts, new, i, old, cand):
                            continue
                        # 单页只接受安全专业字组，避免模型把正常同义表达改写掉。
                        if len(keys) <= 1 and (old, cand) not in LX._SAFE_PAIRS:
                            continue
                        chars[i] = cand
                        ndeep += 1
                    new = "".join(chars)
                else:
                    stats["deep_used"] = False
            except ProofreadCancelled:
                raise
            except Exception:
                ndeep = 0
        else:
            ndeep = 0
        stats["lex_changed"] += int(nlex or 0)
        stats["deep_changed"] += int(ndeep or 0)
        stats["changed"] += int(nlex or 0) + int(ndeep or 0)
        for item in (detail or [])[:30]:
            stats["details"].append(item)
        return new

    out = dict(pages)
    if target is None:
        say("正在校对整本书", 0.0)
        fixed = run_one(reference, "整本书", 0.0)
        parts = fixed.split(SEP)
        if len(parts) == len(keys):
            for k, value in zip(keys, parts):
                out[k] = value
    else:
        t = int(target)
        if t not in pages:
            raise KeyError(t)
        say("正在校对第 %d 页" % (t + 1), 0.0)
        out[t] = run_one(pages[t], "第 %d 页" % (t + 1), 0.0)
    stats["seconds"] = round(time.time() - started, 3)
    say("校对完成，共修正 %d 处" % stats["changed"], 1.0)
    return out, stats


def proofread_text(text, **kwargs):
    pages, stats = proofread_pages({0: str(text or "")}, target=0, **kwargs)
    return pages.get(0, str(text or "")), stats


def read_ocr_pages(path, gpu=False, progress=None, should_stop=None):
    """读取图片或 PDF 的识别文字，按页返回；PDF 文字层页直接复用原文。"""
    path = str(path)
    ext = os.path.splitext(path)[1].lower()
    import moxiang_core as core

    def say(msg, ratio=None):
        if progress:
            try:
                progress(msg, ratio)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_proofread.py:168")

    if ext in getattr(core, "IMAGE_INPUT_EXTS", ()):
        say("正在识别图片文字", 0.0)
        engine = None
        if gpu:
            say("正在加载本地文字识别引擎", 0.0)
            loaded = core.load_ocr_engine(use_dml=True)
            engine = loaded[0] if isinstance(loaded, tuple) else loaded
            if engine is None:
                raise RuntimeError("本地 OCR 引擎不可用")
        text, err = core.read_image(path, engine)
        if err and not text:
            raise RuntimeError(err)
        return {0: text}

    import fitz
    doc = fitz.open(path)
    try:
        engine = None
        out = {}
        total = len(doc)
        for i in range(total):
            _check(should_stop)
            page = doc[i]
            raw = (page.get_text() or "").strip()
            if len(raw) >= 50 and not core.pdf_text_is_garbled(raw):
                out[i] = raw
            else:
                if engine is None:
                    say("正在加载本地文字识别引擎", (i / max(1, total)) * 0.1)
                    loaded = core.load_ocr_engine(use_dml=bool(gpu))
                    engine = loaded[0] if isinstance(loaded, tuple) else loaded
                    if engine is None:
                        raise RuntimeError("本地 OCR 引擎不可用")
                say("正在识别第 %d/%d 页" % (i + 1, total), i / max(1, total))
                out[i] = core.ocr_pdf_page(page, engine, dpi=300)
            say("已读取第 %d/%d 页" % (i + 1, total), (i + 1) / max(1, total))
        return out
    finally:
        doc.close()


def _cache_dir():
    _pd = os.environ.get("MOXIANG_PORTABLE_DATA")
    if _pd:
        return Path(_pd) / "缓存" / "proofread_cache"
    base = os.environ.get("LOCALAPPDATA", "")
    return Path(base) / "墨香电子书转换工坊" / "proofread_cache"


def _cache_path(path):
    st = os.stat(path)
    key = hashlib.sha1((os.path.abspath(path) + "|%d|%d" %
                        (st.st_size, st.st_mtime_ns)).encode("utf-8")).hexdigest()
    return _cache_dir() / (key + ".json")


def save_cache(path, pages):
    try:
        p = _cache_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pages": {str(k): v for k, v in pages.items()},
                                   "saved_at": time.time()},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def load_cache(path):
    try:
        p = _cache_path(path)
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        return {int(k): str(v) for k, v in d.get("pages", {}).items()} or None
    except Exception:
        return None


def clear_cache(path):
    try:
        p = _cache_path(path)
        if p.is_file():
            p.unlink()
        return True
    except Exception:
        return False
