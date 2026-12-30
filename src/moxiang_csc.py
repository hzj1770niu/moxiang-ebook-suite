# -*- coding: utf-8 -*-
"""可选：神经网络中文纠错（MacBERT4CSC，ONNX 量化版，约 120 MB）。

只在用户打开「深度校对」时才加载。它补的是规则层不敢碰的部分：
  · 己/已/巳、人/入、未/末 这类两边都是常用字的形近错；
  · 上下文语义明显不通、但字形不像的错（如「血压偏商」→「偏高」）。
模型不在程序里，也不需要 PyTorch：用 onnxruntime 直接跑；首次开启时
从镜像下载一次，之后离线可用。

安全策略与规则层一致：一个字只有在「换成模型给的答案后置信度显著更高」
时才改，其余一律保留原样。
"""
import os
import threading
import time

_model_lock = threading.Lock()
_state = {"session": None, "vocab": None, "inv": None, "err": ""}

MIRROR = "https://hf-mirror.com/gandli/macbert4csc-base-chinese-q8-onnx/resolve/main/"
# 下载源按顺序试：国外直连只有墙外网络才通，所以镜像放第一。
SOURCES = (
    "https://hf-mirror.com/gandli/macbert4csc-base-chinese-q8-onnx/resolve/main/",
    "https://huggingface.co/gandli/macbert4csc-base-chinese-q8-onnx/resolve/main/",
)
FILES = ("model_quantized.onnx", "vocab.txt")
# (最小字节数, 判定函数)——镜像限流时会返回一段 HTML/JSON 错误页并存成
# model_quantized.onnx，只看「文件存在」会把坏文件当成功。
_MIN_SIZE = {"model_quantized.onnx": 100 << 20, "vocab.txt": 40 << 10}
MODEL_DIRNAME = os.path.join("models", "zh_jiaodui")


def _file_ok(path, fn):
    try:
        if os.path.getsize(path) < _MIN_SIZE.get(fn, 1):
            return False
    except OSError:
        return False
    if fn == "vocab.txt":
        try:
            with open(path, "rb") as f:
                head = f.read(4096)
            return b"[PAD]" in head or b"\n" in head
        except OSError:
            return False
    return True


def _candidates():
    here = os.path.dirname(os.path.abspath(__file__))
    out = [
        os.path.join(here, "..", MODEL_DIRNAME),
        os.path.join(here, MODEL_DIRNAME),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "墨香电子书转换工坊", MODEL_DIRNAME),
    ]
    return [os.path.abspath(p) for p in out if p]


def model_dir():
    """已有模型的目录（找不到返回 None）。目录在但文件是坏的也不算。"""
    for p in _candidates():
        if all(_file_ok(os.path.join(p, f), f) for f in FILES):
            return p
    return None


def available():
    return model_dir() is not None


def _fetch_one(url, dst, fn, progress=None, tries=4):
    """断点续传 + 失败重试地抓一个文件；成功返回 (True, "")。"""
    import time
    import urllib.error
    import urllib.request

    tmp = dst + ".part"
    for k in range(tries):
        got = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        req = urllib.request.Request(url, headers={"User-Agent": "moxiang-ebook"})
        if got:
            # 续传：上次断在中途，别从 0 开始重下 115 MB
            req.add_header("Range", "bytes=%d-" % got)
        try:
            if progress and not got:
                # 握手可能要十几秒，先给一句反馈，别让状态栏看着像卡死
                progress("正在连接下载源…", None)
            with urllib.request.urlopen(req, timeout=30) as r:
                if got and r.status != 206:
                    got = 0            # 服务端不认 Range，只能重头写
                total = int(r.headers.get("Content-Length") or 0) + got
                mode = "ab" if got else "wb"
                with open(tmp, mode) as f:
                    while True:
                        buf = r.read(1 << 20)
                        if not buf:
                            break
                        f.write(buf)
                        got += len(buf)
                        if progress:
                            # 拿不到长度时 frac=None：界面只报已下载多少 MB，
                            # 不会显示一个永远不动的百分比
                            progress("下载纠错模型 %s（%.1f MB）" % (fn, got / 1048576.0),
                                     (got / total) if total else None)
            if not _file_ok(tmp, fn):
                os.remove(tmp)
                return False, "下载到的文件不完整（可能被镜像限流）"
            os.replace(tmp, dst)
            return True, ""
        except urllib.error.HTTPError as e:
            if e.code in (404, 403):
                return False, "镜像上找不到该文件（HTTP %d）" % e.code
            if e.code == 416:            # 已经下完
                try:
                    if _file_ok(tmp, fn):
                        os.replace(tmp, dst)
                        return True, ""
                except OSError:
                    pass
                os.remove(tmp)
            err = "HTTP %d" % e.code
        except Exception as e:
            err = str(e) or e.__class__.__name__
        if k + 1 < tries:
            time.sleep(min(8, 2 ** k))   # 2s、4s、8s 退避后重试（续传）
    return False, err


def download(progress=None, timeout=1200):
    """下载模型到第一个可写目录；progress(文字, 百分比或 None) 用于界面提示。

    三个源依次试、断了续传、坏文件重下；全失败时返回一句能照着做的话，
    不把 urllib 的英文异常直接丢给用户。
    """
    dest = None
    for p in _candidates():
        try:
            os.makedirs(p, exist_ok=True)
            dest = p
            break
        except Exception:
            continue
    if not dest:
        return False, "没有可写目录"

    for fn in FILES:
        dst = os.path.join(dest, fn)
        if _file_ok(dst, fn):
            continue
        if os.path.exists(dst):
            try:
                os.remove(dst)          # 上次留下的坏文件
            except OSError:
                pass
        last = ""
        for base in SOURCES:
            ok, msg = _fetch_one(base + fn, dst, fn, progress)
            if ok:
                break
            last = msg
            if progress:
                progress("换下一个下载源：%s" % fn, None)
        else:
            return False, ("下载失败（%s）。可以手动下载 %s 放到：\n%s"
                           % (last, "、".join(FILES), dest))
    return True, dest



def load(progress=None, use_dml=False, should_stop=None):
    """加载 ONNX 会话；失败返回 (None, 原因)，不抛异常。

    模型首次加载（建 InferenceSession，约 1~3 秒）期间也要能响应取消：
    否则用户在这段时间点「取消校对」毫无反应，界面像卡死。取消时抛出
    ProofreadCancelled，由上层统一走「已取消」分支。
    """
    def _cancel():
        if should_stop and should_stop():
            from moxiang_proofread import ProofreadCancelled
            raise ProofreadCancelled()
    _cancel()
    with _model_lock:
        if (_state["session"] is not None
                and bool(_state.get("dml_mode")) == bool(use_dml)):
            return _state["session"], ""
        d = model_dir()
        if not d:
            if any(os.path.isdir(p) for p in _candidates()):
                return None, "纠错模型文件不完整，请在选项里重新下载"
            return None, "尚未下载纠错模型"
        try:
            import onnxruntime as ort
            import numpy as np  # noqa: F401
        except Exception as e:
            return None, "缺少 onnxruntime：%s" % e
        try:
            _cancel()
            if progress:
                progress("加载纠错模型", 0.0)
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 4) // 2))
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            model_path = os.path.join(d, "model_quantized.onnx")
            providers = (["DmlExecutionProvider", "CPUExecutionProvider"]
                        if use_dml else ["CPUExecutionProvider"])
            try:
                sess = ort.InferenceSession(model_path, sess_options=so,
                                            providers=providers)
            except Exception:
                if not use_dml:
                    raise
                # DirectML 建会话失败：回退 CPU，绝不中断校对
                sess = ort.InferenceSession(
                    model_path, sess_options=so,
                    providers=["CPUExecutionProvider"])
            # DML 会静默回退 CPU，必须复核实际生效的执行器
            dml_status = ("ok" if use_dml and
                          "DmlExecutionProvider" in sess.get_providers()
                          else ("fallback" if use_dml else ""))
            vocab = {}
            with open(os.path.join(d, "vocab.txt"), "r", encoding="utf-8") as f:
                for i, line in enumerate(f):
                    vocab[line.rstrip("\n")] = i
            _state.update(session=sess, vocab=vocab,
                          inv={v: k for k, v in vocab.items()}, err="",
                          dml_mode=bool(use_dml), dml_status=dml_status)
            return sess, ""
        except Exception as e:
            _state["err"] = str(e)
            return None, "模型加载失败：%s" % e


def _encode(s, vocab):
    ids = [vocab.get(ch, vocab.get("[UNK]", 100)) for ch in s]
    return ids


def _windows(text, win=170, overlap=24):
    """把正文切成带重叠的窗口；优先在换行处断开，避免把词拦腰截断。"""
    n = len(text)
    out, i = [], 0
    while i < n:
        j = min(i + win, n)
        if j < n:
            cut = text.rfind("\n", i + win // 2, j)
            if cut > i:
                j = cut
        out.append((i, j))
        if j >= n:
            break
        i = max(j - overlap, i + 1)
    return out


def _infer_span(s, e, chars, sess, names, vocab, inv, cls_id, sep_id,
                min_prob, min_ratio, only_confusable, LX):
    """\u5355\u7a97\u63a8\u7406\uff1a\u8fd4\u56de\u8be5\u7a97\u5185\u91c7\u7eb3\u7684\u5b57\u5f62\u66ff\u6362 [(idx, cand)]\uff08\u53ea\u8bfb chars\uff09\u3002"""
    import numpy as np
    seg = "".join(chars[s:e])
    ids = [cls_id] + _encode(seg, vocab) + [sep_id]
    L = len(ids)
    feed = {"input_ids": np.array([ids], dtype=np.int64),
            "attention_mask": np.ones((1, L), dtype=np.int64),
            "token_type_ids": np.zeros((1, L), dtype=np.int64)}
    feed = {k: v for k, v in feed.items() if k in names}
    logits = sess.run(None, feed)[0][0]
    m = logits.max(axis=1, keepdims=True)
    exp = np.exp(logits - m)
    prob = exp / exp.sum(axis=1, keepdims=True)
    pred = logits.argmax(axis=1)
    out = []
    n = len(chars)
    for t in range(1, L - 1):
        idx = s + t - 1
        if idx >= n:
            break
        pid = int(pred[t])
        if pid == ids[t]:
            continue
        cand = inv.get(pid, "")
        if not cand or len(cand) != 1 or not ("\u4e00" <= cand <= "\u9fff"):
            continue
        p_new = float(prob[t, pid])
        p_old = float(prob[t, ids[t]])
        if p_new < min_prob or p_new < min_ratio * p_old:
            continue
        if only_confusable and LX is not None:
            if cand not in LX._ALT.get(chars[idx], ()):
                continue
        if chars[idx] == cand:
            continue
        if LX is not None and hasattr(LX, "is_simp_trad_pair"):
            if LX.is_simp_trad_pair(chars[idx], cand):
                continue
        out.append((idx, cand))
    return out


def correct(text, only_confusable=True, win=170, overlap=24, batch=1,
            progress=None, log=None, should_stop=None, use_dml=False,
            min_prob=0.50, min_ratio=1.5):
    """逐窗跑模型，返回 (新文本, 改动数, 明细)。

    only_confusable=True 时只采纳「改的字与原文属同一形近字组」的建议。
    神经模型也会提出同义改写（把「商」改成「高」这种语义猜测），那不是
    我们要的——原书一个字都不能换说法，所以默认只认字形层面的替换。
    """
    # 一次转换里 text_fix_elements 会被多个写出路径重复调用，每次都对整本
    # 正文逐窗跑模型会成倍拉长耗时（网页端表现为进度卡住、迟迟不出成品）。
    # 相同文本与相同参数的结果是确定的，缓存一份即可，模型不重复推理。
    import hashlib
    key = (hashlib.blake2b(str(text).encode("utf-8", "replace"),
                           digest_size=16).hexdigest(),
           bool(only_confusable), win, overlap, batch, bool(use_dml),
           float(min_prob), float(min_ratio))

    def finish(out, n, detail):
        # 中途被「停止」打断的是半成品，不能作为缓存
        if not (should_stop and should_stop()):
            _state["cache"] = (key, out, n, detail)
        return out, n, detail

    cached = _state.get("cache")
    if cached and cached[0] == key and not (should_stop and should_stop()):
        return cached[1], cached[2], cached[3]
    chars = list(str(text))
    spans = _windows("".join(chars), win, overlap)
    total = max(1, len(spans))
    # 长文本按窗并行推理：单线程逐窗跑几千窗要十几分钟，界面像卡死。
    # onnxruntime 的 Session.run 线程安全，多个线程共享同一会话即可；
    # 实测并发时 CPU 推理比 DirectML 单路更快（DML 还会与 OCR 抢 GPU）。
    nw = 1
    try:
        _cpu = os.cpu_count() or 4
        if len(spans) >= 8:
            nw = max(1, min(8, _cpu // 4))
    except Exception:
        nw = 1
    sess, err = load(use_dml=bool(use_dml) and nw < 2, progress=progress,
                     should_stop=should_stop)
    if sess is None:
        if log:
            log("深度校对跳过：%s", err)
        return text, 0, []
    import numpy as np
    try:
        import moxiang_lexicon as LX
    except Exception:
        LX = None
    names = [i.name for i in sess.get_inputs()]
    vocab = _state["vocab"]
    inv = _state["inv"]
    cls_id = vocab.get("[CLS]", 101)
    sep_id = vocab.get("[SEP]", 102)

    changes = []
    done = 0
    step = max(1, total // 100)

    def _one(se):
        s0, e0 = se
        return s0, _infer_span(s0, e0, chars, sess, names, vocab, inv,
                               cls_id, sep_id, min_prob, min_ratio,
                               only_confusable, LX)

    if nw > 1:
        from concurrent.futures import ThreadPoolExecutor
        _last = [0.0]
        ex = ThreadPoolExecutor(max_workers=nw)
        try:
            futs = [ex.submit(_one, se) for se in spans]
            for fut in futs:
                if should_stop and should_stop():
                    break
                try:
                    s0, found = fut.result()
                except Exception as ex2:
                    if log:
                        log("模型推理失败：%s", ex2)
                    break
                changes.extend((s0, idx, cand) for idx, cand in found)
                done += 1
                if progress and (done % step == 0 or done == total):
                    now = time.monotonic()
                    if now - _last[0] >= 0.4 or done == total:
                        _last[0] = now
                        progress("深度校对 %d/%d 窗" % (done, total),
                                 done / total)
        finally:
            ex.shutdown(wait=True, cancel_futures=True)
    else:
        for se in spans:
            if should_stop and should_stop():
                break
            try:
                s0, found = _one(se)
            except Exception as ex2:
                if log:
                    log("模型推理失败：%s", ex2)
                break
            changes.extend((s0, idx, cand) for idx, cand in found)
            done += 1
            if progress and done % 20 == 0:
                progress("深度校对 %d/%d 窗" % (done, total), done / total)

    if not changes:
        return finish("".join(chars), 0, [])
    # 同一位置被相邻重叠窗重复命中时，按窗口先后只取第一个候选
    picked = {}
    for _s, idx, cand in changes:
        if idx not in picked:
            picked[idx] = cand
    for idx, cand in picked.items():
        if chars[idx] != cand:
            chars[idx] = cand
    changes = sorted(picked.items())
    out = "".join(chars)
    detail = []
    for idx, cand in changes[:200]:
        detail.append((cand, out[max(0, idx - 8):idx + 8].replace("\n", " ")))
    return finish(out, len(changes), detail)

