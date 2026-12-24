# -*- coding: utf-8 -*-
"""手机相机实时引导识别（电子书阅读器专用）。

电脑与手机在同一局域网时使用：

* 手机浏览器打开 ``https://<电脑局域网IP>:<端口>/?k=配对码``。
  局域网里的实时取景必须用加密连接，浏览器才肯把摄像头交给网页；
  这里用本地根 CA 签发的短期叶证书（含当前局域网 IP、有效期 390 天）。
  iPhone / iPad 首次需在统一入口首页安装一次本地根证书并在
  「设置 → 通用 → 关于本机 → 证书信任设置」开启完全信任，之后不再弹
  「非私人连接」；不需要公网域名、不需要装 App。
* 页面优先用 ``getUserMedia`` 连续取景，每帧抓图上传 ``/frame``；
  浏览器不给摄像头时（iOS 证书未完全信任、微信内置浏览器等）自动降级为
  ``<input type=file capture>`` 连拍，拍一张传一张，功能完全一样。
* 服务端每帧做 OCR，按文字块在画面里的位置/大小算出方向提示
  （左一点、右一点、上一点、下一点、再靠近一点、稍微拿远一点、已对准），
  回传给手机由网页中文语音播报，并带振动与屏幕文字。
* 认出的**新增**文字通过 ``notify`` 回调（只投递窗口消息，不碰控件）
  交回阅读器主线程：读屏立刻播报，并追加到阅读器正文的空白文本处。

隐私与安全：只监听局域网、带 6 位配对码、单帧 8MB 上限、按文件头校验
图片格式；服务只在「手机相机实时识别」窗口打开期间运行。随程序分发的
自签证书私钥不含任何用户数据，配对码才是访问控制。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import ssl
import threading
import time
import unicodedata
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from moxiang_lan_server import serve_download

# 复用照片服务的远程关机实现（配对码已在各路由校验通过后调用）。
try:
    from moxiang_lan_server import remote_shutdown, cancel_shutdown
except Exception:  # 阅读器安装目录同样带 moxiang_lan_server.py
    def remote_shutdown(seconds=60, reason=""):
        return False, "关机模块不可用"
    def cancel_shutdown():
        return False, "关机模块不可用"

DEFAULT_PORT = 8766          # HTTP：连拍降级 / 状态 / 备用页面
DEFAULT_TLS_PORT = 8767      # HTTPS：实时取景
PORT_TRIES = 12
MAX_FRAME = 20 * 1024 * 1024
MAX_PDF = 200 * 1024 * 1024      # 扫描版 PDF 上传上限
# 网页端可切换的识别方案（与转换工坊增强型选项同名同默认值）。
# 「保留原排版」是转换时另存保真副本，对纯文字追加链路没有意义，不接入。
SCHEME_DEFAULTS = {"lex_fix": True, "deep_fix": False,
                   "ad_filter": False, "abbyy": False}
PDF_TEXT_THRESHOLD = 50          # 单页文字层字符数达此值即视为可用文字页
CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

_HERE = Path(__file__).resolve().parent
CERT_PEM = _HERE / "data" / "live_ocr_cert.pem"
KEY_PEM = _HERE / "data" / "live_ocr_key.pem"

_MAGIC_JPEG = b"\xff\xd8\xff"
_MAGIC_PNG = b"\x89PNG\r\n\x1a\n"


def make_code(n=6):
    return "".join(secrets.choice(CODE_CHARS) for _ in range(n))


def local_ipv4():
    """取本机在局域网里真正可被手机访问的地址。"""
    import socket
    best = ""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        best = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    if best and not best.startswith("127."):
        return best
    try:
        for x in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = x[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass
    return best or "127.0.0.1"


def esc_html(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def sniff_frame(head: bytes):
    if head.startswith(_MAGIC_JPEG):
        return "jpg"
    if head.startswith(_MAGIC_PNG):
        return "png"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in (
            b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis"):
        return "heic"
    return ""


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def _dedup_key(s):
    """去重专用的归一化键：去掉所有空白与标点符号，只留文字/数字/字母。

    OCR 对同一页文字逐帧识别时，标点、空格、全角半角会自然抖动
    （「注意安全」/「注意安全。」/「注意安全!」），若用普通归一化做
    精确匹配会把同一段话误判为新内容、反复追加进电脑正文。

    注意：本函数只用于「判断是否为重复内容」，绝不改动 frame_text——
    手机朗读读的是原始 frame_text（j.text），再次扫到同一段文字时
    手机仍会照常朗读，去重只影响送进电脑的 added。
    """
    out = []
    for ch in (s or ""):
        cat = unicodedata.category(ch)
        if cat.startswith("P") or cat.startswith("Z") or ch.isspace():
            continue  # 标点 / 分隔符 / 空白：去重时视为噪声
        out.append(ch)
    return "".join(out)


def _near_equal(a, b, max_diff=2, min_ratio=0.80):
    """判断两段去重键是否只是「个别字 OCR 抖动」造成的差异。

    真实手机对准时，OCR 偶尔会在一段话中间多认、少认或认错一两个字
    （「泥土气息」→「泥土的气息」/「泥土气自」）。此时精确匹配和标点
    归一化都会失效，整段被当成新内容反复追加到正文结尾。

    这里用 SequenceMatcher 做近似比较：只允许两键长度相差不超过
    ``max_diff`` 个字，且相似度不低于 ``min_ratio``，才视为同一段。
    长度差太大说明是真正不同的内容，绝不能误判为重复。
    """
    if a == b:
        return True
    if not a or not b:
        return False
    if abs(len(a) - len(b)) > max_diff:
        return False
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= min_ratio


def _tail_new_part(appended_key, frame_key, min_new):
    """在「近似重复」的帧里找出尾部真正的新内容（归一化后的键）。

    场景：历史已有 A，本帧是 A 的抖动版 A' 后面接了新内容 B
    （如「…泥土气自…不多。」后新认出「他笑了」）。这时整帧不是历史的
    子串，但前面的绝大部分是重复的，只有尾部 B 才是真正新增。

    做法：在历史键的尾部开一个长度与帧相近的滑窗，用 SequenceMatcher
    的 opcodes 找到「帧里匹配不到的尾部连续段」。只有差异确实集中在
    帧的尾部（前面大段能对上）才返回这段新内容；若差异散落在中间
    （纯抖动），返回空串表示整帧重复。
    """
    n = len(frame_key)
    if n < min_new or not appended_key:
        return ""
    # 取历史尾部做对齐窗口（重复内容总在最近追加的部分）
    win = appended_key[-max(n + 8, 64):]
    sm = SequenceMatcher(None, win, frame_key, autojunk=False)
    ops = sm.get_matching_blocks()
    # 帧里最后一个匹配块结束的位置；其后的未匹配尾部即为新增候选
    last_end = 0
    matched = 0
    for blk in ops:
        if blk.size == 0:  # SequenceMatcher 末尾的哨兵块，不计入
            continue
        last_end = max(last_end, blk.b + blk.size)
        matched += blk.size
    trailing = frame_key[last_end:]
    # 前面必须有足够比例能对上，才认为「只是尾部新增」而不是全新一帧
    covered = matched / n if n else 0.0
    if covered < 0.60:
        return ""
    if len(trailing) < min_new:
        return ""
    return trailing


def guide(lines, width, height, score=1.0):
    """按 OCR 文字块的位置与大小给出「对准文字」的方向提示。

    返回 ``(提示文字, 是否已对准)``。提示说的是**手机该往哪边移**：
    文字块偏画面右侧，说明镜头要往右移才能把它放到中间。
    取景时提示会被反复朗读并显示，因此一律用 2～4 字极简短词，
    不再用长句解释，避免盖住识别文字与操作按钮；含义见 F1 帮助文档。
    """
    if not lines:
        return "对准书页", False
    x0 = min(float(l[0]) for l in lines)
    x1 = max(float(l[2]) for l in lines)
    y0 = min(float(l[1]) for l in lines)
    y1 = max(float(l[3]) for l in lines)
    hs = sorted(float(l[3]) - float(l[1]) for l in lines if l[3] > l[1])
    med_h = hs[len(hs) // 2] if hs else 0.0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = (cx - width / 2) / width, (cy - height / 2) / height
    ratio = med_h / height if height else 0.0
    chars = sum(len(str(l[4])) for l in lines)

    # 文字太小/太大优先：这时左右微调没有意义
    if ratio and ratio < 0.018:
        return "靠近", False
    if ratio and ratio > 0.115:
        return "拿远", False
    if abs(dx) > 0.13:
        return "向%s移" % ("右" if dx > 0 else "左"), False
    if abs(dy) > 0.13:
        return "向%s移" % ("下" if dy > 0 else "上"), False
    if score and score < 0.62:
        return "拿稳", False
    if chars < 4:
        return "对准整行", False
    if (x1 - x0) < width * 0.30:
        return "已对准", True
    return "已对准", True


def incremental(appended: str, frame_text: str, min_new: int = 3):
    """从一帧文字里挑出「还没追加过」的新增部分。

    连续取景时相邻帧高度重复；用最长「已追加尾部 / 本帧头部」重叠去掉
    重复内容，再对轻微 OCR 抖动做相似度兜底，避免把同一行反复追加。
    """
    f = (frame_text or "").strip()
    if not f:
        return ""
    # 全部改用去重专用键：忽略标点/空白抖动，避免同一段文字被反复送进电脑。
    # frame_text 本身保持原样，手机朗读（j.text）不受影响。
    nf = _dedup_key(f)
    na = _dedup_key(appended)
    if nf in na:
        return ""
    # 【修复：中间一字抖动导致重复】整帧近似重复：本帧与历史某段只差一两个字
    # （行边界/个别字 OCR 抖动），视为已追加过，整帧不重复送进电脑。
    # 只比较历史尾部窗口，避免长正文中出现过的相同句子被误判。
    hist_window = na[-max(len(nf) + 16, 80):]
    if _near_equal(nf, hist_window):
        return ""
    tail = (appended or "")[-400:]
    ntail = _dedup_key(tail)
    best = 0
    # 从长到短找重叠；限制上界避免超大帧时 O(n^2)
    top = min(len(f), 160)
    for k in range(top, 1, -1):
        if ntail.endswith(_dedup_key(f[:k])):
            best = k
            break
    added = f[best:] if best else f
    if len(_dedup_key(added)) < min_new:
        return ""
    # 逐行去重：尾部重叠只切一刀，OCR 把同一短句识别成多份（如连读几遍
    # 「小心台阶」）或重复句粘着新内容时，剩余重复份会被当成新增反复追加。
    # 这里把「历史里已出现过的整行」和「本帧内重复的整行」都剔除，只留新行。
    # 用去重键整行精确匹配（非子串），避免误删恰好含相同片段的正常行；
    # 去重键忽略标点/空白，因此「注意安全」与「注意安全。」视为同一行。
    na_lines = [x for x in (_dedup_key(ln) for ln in (appended or "").splitlines()) if x]
    kept, seen = [], []
    for ln in added.splitlines():
        n = _dedup_key(ln)
        if not n:
            continue
        # 精确重复：历史行里出现过，或本帧内已保留过
        if n in na_lines or n in seen:
            continue
        # 【修复】近似重复：同一行只差一两个字的 OCR 抖动，视为重复行
        if any(_near_equal(n, past) for past in na_lines):
            continue
        if any(_near_equal(n, s) for s in seen):
            continue
        seen.append(n)
        kept.append(ln)
    added = "\n".join(kept)
    if len(_dedup_key(added)) < min_new:
        return ""
    # 【修复】前面大段重复 + 尾部几个字是真新增：只留尾部新内容
    nadd = _dedup_key(added)
    tail_new = _tail_new_part(na, nadd, min_new)
    if tail_new and tail_new != nadd and len(tail_new) < len(nadd):
        # 用归一化后的尾部新内容，尽量还原到原文（按行顺序拼回）
        added = tail_new
    # 抖动兜底：新增部分若几乎全是已追加文本里出现过的短碎片，忽略
    nadd = _dedup_key(added)
    if len(nadd) <= 8 and (nadd in na or any(_near_equal(nadd, past) for past in na_lines)):
        return ""
    return added


# ---------------------------------------------------------------------------
# 扫描层 PDF 逐页识别会话（网页端「逐页追加 + 编辑 + 增量导出」）
# ---------------------------------------------------------------------------
# 边界（用户 2026-12-24 明确收敛）：只有扫描层 PDF 才需要 OCR 才要编辑；
# 规范文字层 PDF 与其他格式一律走原有转换/导出链路，不给编辑入口。
# 乱码/不规范文字层 PDF 属另一回事，由专门 PDF 编辑工具负责，本链路不接。
_PDF_JOBS = {}
_PDF_JOBS_LOCK = threading.Lock()
_PDF_JOBS_MAX = 8
# MuPDF 全局 context 非线程安全：HTTP 线程判类型与后台线程逐页渲染必须串行，
# 否则高频并发（回归里网页上传 + 实时取景同时跑）会让 pythonw.exe 段错误。
_FITZ_LOCK = threading.Lock()


def _pdf_text_is_garbled(raw):
    """复用内核的乱码文字层判定；内核不可用时退回本地简化判据。"""
    try:
        import moxiang_core as core
        return bool(core.pdf_text_is_garbled(raw))
    except Exception:
        dense = (raw or "").replace(" ", "").replace("\n", "").replace("\r", "")
        return bool(re.search(r"[!\"#$%&'()*+,\-./]{6,}", dense))


def pdf_page_kind(doc, i):
    """逐页判定：文字页（有可用文字层）/ 扫描页（需要 OCR）。

    与转换工坊 convert() 的 repair_mode 同一套判据，保证网页端与转换端
    对同一份 PDF 结论一致；混合型 PDF 由此自然逐页分流。
    """
    try:
        raw = doc[i].get_text().strip()
    except Exception:
        raw = ""
    if len(raw) >= PDF_TEXT_THRESHOLD and not _pdf_text_is_garbled(raw):
        return "text", raw
    return "scan", raw


def pdf_is_text_layer(doc):
    """整本判定：抽查页全是可用文字页 → 规范文字层 PDF，不进网页编辑链路。

    只有「基本没有文字层」或「含扫描页 / 乱码页」的 PDF 才进入逐页识别；
    大部头最多抽查约 24 页，避免打开一本几百页的书就卡住手机上传。
    """
    pages = len(doc)
    if not pages:
        return False
    step = max(1, pages // 24)
    idxs = list(range(0, pages, step))
    if idxs[-1] != pages - 1:
        idxs.append(pages - 1)
    for i in idxs:
        kind, _raw = pdf_page_kind(doc, i)
        if kind != "text":
            return False
    return True


def pdf_job_start(data, name, live):
    """启动扫描层 PDF 逐页识别任务，返回 (jid, total, kind, error)。"""
    if not data or not data.startswith(b"%PDF"):
        return "", 0, "", "不是有效的 PDF 文件"
    try:
        import fitz
        with _FITZ_LOCK:
            doc = fitz.open(stream=data, filetype="pdf")
            total = len(doc)
            if total <= 0:
                doc.close()
                return "", 0, "", "PDF 没有页面"
            text_layer = pdf_is_text_layer(doc)
            doc.close()
    except Exception as e:
        return "", 0, "", "PDF 打开失败：%s" % str(e)[:120]
    if text_layer:
        return "", total, "text", (
            "这是规范文字层 PDF，无需重新识别，也没有编辑入口；"
            "请用「选择文件」走原有转换/导出。")
    with _PDF_JOBS_LOCK:
        for k in [k for k, v in _PDF_JOBS.items() if not v["running"]]:
            _PDF_JOBS.pop(k, None)
        if len(_PDF_JOBS) >= _PDF_JOBS_MAX:
            return "", 0, "", "同时处理的 PDF 太多，请稍后再试"
        jid = secrets.token_hex(8)
        _PDF_JOBS[jid] = {"id": jid, "name": name or "扫描版PDF",
                          "total": total, "items": [], "running": True,
                          "error": "", "kind": "scan", "started": time.time()}
    threading.Thread(target=_pdf_job_run, args=(jid, data, live),
                     daemon=True).start()
    return jid, total, "scan", ""


def _pdf_job_run(jid, data, live):
    """后台逐页识别：扫描页 OCR 全文、文字页直接提取，整页追加到同一文字区。

    每完成一页就写入会话 items，网页按识别速度轮询并逐页追加，不中断、
    可随时编辑、可随时点导出；导出只复用已完成页，后续页继续自动追加。
    """
    with _PDF_JOBS_LOCK:
        sess = _PDF_JOBS.get(jid)
    if not sess:
        return
    try:
        import fitz
        # 后台线程自己重新打开文档，避免 PyMuPDF 文档对象跨线程共用。
        with _FITZ_LOCK:
            doc = fitz.open(stream=data, filetype="pdf")
            total = len(doc)
        for i in range(total):
            with _PDF_JOBS_LOCK:
                if not sess["running"]:
                    break
            # 所有 fitz 文档操作串行（MuPDF 全局 context 非线程安全），
            # OCR 推理阶段释放锁，避免长时间阻塞网页端其它请求。
            with _FITZ_LOCK:
                kind, raw = pdf_page_kind(doc, i)
            text, err = "", ""
            try:
                if kind == "text":
                    # 混合型 PDF 里的文字页：直接用文字层（带分栏排序），不 OCR
                    try:
                        import moxiang_core as core
                        with _FITZ_LOCK:
                            text = core.extract_pdf_text_layer(doc, doc[i])
                    except Exception:
                        text = raw
                else:
                    with _FITZ_LOCK:
                        png = doc[i].get_pixmap(dpi=150).tobytes("png")
                    text, err = live.ocr_frame_text(png)
                if text:
                    live.append_page_text(text)   # 整页全文追加，不走帧去重
            except Exception as e:
                err = "第 %d 页处理失败：%s" % (i + 1, str(e)[:100])
            with _PDF_JOBS_LOCK:
                sess["items"].append({"name": "第 %d 页" % (i + 1),
                                     "kind": kind, "text": text or "",
                                     "chars": len(text or ""), "error": err})
        with _FITZ_LOCK:
            try:
                doc.close()
            except Exception:
                pass
    except Exception as e:
        with _PDF_JOBS_LOCK:
            sess["error"] = str(e)[:160]
    finally:
        with _PDF_JOBS_LOCK:
            sess["running"] = False
            sess["finished"] = time.time()


def pdf_job_status(jid, since=0):
    """增量状态：只返回 since 之后新完成的页，网页据此逐页追加文字。"""
    with _PDF_JOBS_LOCK:
        s = _PDF_JOBS.get(jid)
        if not s:
            return {"ok": False, "error": "任务不存在或已过期"}
        try:
            n = max(0, int(since))
        except Exception:
            n = 0
        return {"ok": True, "id": jid, "kind": s["kind"], "name": s["name"],
                "total": s["total"], "done": len(s["items"]),
                "running": s["running"], "items": list(s["items"][n:]),
                "error": s["error"]}


# ---------------------------------------------------------------------------
# 手机端网页
# ---------------------------------------------------------------------------
LIVE_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>手机相机实时识别</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:16px 14px 40px;font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
h1{font-size:20px;margin:0 0 6px}
p.tip{font-size:14px;color:#5c6270;margin:0 0 14px}
.card{background:#fff;border-radius:14px;padding:14px;margin-bottom:12px;box-shadow:0 2px 10px rgba(0,0,0,.06)}
.btn{display:block;width:100%;padding:15px;border-radius:11px;border:0;background:#0b63c5;color:#fff;font-size:17px;font-weight:600;text-align:center;margin:8px 0;cursor:pointer}
.btn.sec{background:#eaf2fd;color:#0b63c5}
.btn.ghost{background:#f0f1f4;color:#333}
.btn:active{opacity:.8}
.btn:disabled{opacity:.45;cursor:default}
select{width:100%;padding:12px;border-radius:10px;border:1px solid #c9ced8;font-size:16px;background:#fff;margin:6px 0}
label.lb{display:block;font-size:14px;color:#5c6270;margin-top:10px}
.dl{display:block;padding:13px;border-radius:10px;background:#0a7a3f;color:#fff;text-decoration:none;font-weight:600;margin:8px 0;text-align:center}
input[type=file]{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}
video{width:100%;border-radius:10px;background:#000;display:none;max-height:34vh}
#hint{font-size:20px;font-weight:700;color:#0b63c5;min-height:0;margin:6px 0}
#stat{font-size:14px;color:#5c6270;white-space:pre-wrap}
#text{font-size:17px;line-height:1.9;white-space:pre-wrap;max-height:none;overflow:visible;margin-top:10px;padding:12px;border:1px solid #d5dce8;border-radius:10px;background:#fff;word-break:break-word}
#frameText{font-size:17px;line-height:1.8;white-space:pre-wrap;max-height:none;overflow:visible;margin-top:8px;padding:10px 12px;border:1px solid #d5dce8;border-radius:9px;background:#f8faff;word-break:break-word}
#text:focus,#frameText:focus,#editArea:focus{outline:3px solid #0b63c5;outline-offset:2px}
/* 追加的每一段文字：随内容自然占屏、可触摸、可实时聚焦朗读。
   tabindex=-1 只做程序化聚焦，绝不污染 Tab 序列与满屏文字下的按钮定位。 */
#text .seg{display:block;white-space:pre-wrap;word-break:break-word;border-radius:6px;padding:0 2px}
#text .seg:focus{outline:2px solid #0b63c5;outline-offset:2px;background:#eef4ff}
#editArea{width:100%;min-height:34vh;font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;padding:10px;border:1px solid #0b63c5;border-radius:10px;background:#fff;color:#1b1b1f}
#editStat{font-size:14px;color:#5c6270;white-space:pre-wrap;margin-top:6px}
/* 状态播报只给读屏听，不占屏幕、不盖识别文字与按钮 */
.sr-only{position:absolute!important;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.mxopts{border:1px solid #dfe3ea;border-radius:10px;padding:6px 10px;margin:8px 0;font-size:14px;text-align:left}
.mxopt{display:flex;align-items:center;gap:8px;padding:4px 0}
.mxopt input{width:20px;height:20px;flex:none}
.hide{display:none!important}
.pickrow{display:flex;align-items:center;gap:8px}
.pickrow .btn{margin:8px 0}
.btn.mini{display:inline-block;width:auto;padding:10px 12px;margin:0 4px 0 0;font-size:15px;border-radius:9px}
#pending{border-top:1px solid #eee;margin-top:8px;padding-top:6px}
.pitem{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid #f0f0f0}
.pitem:focus{outline:2px solid #0b63c5}
.pthumb{width:56px;height:56px;object-fit:cover;border-radius:8px;border:1px solid #ddd;background:#f3f4f6}
.pmeta{flex:1;min-width:0}
.pname{font-size:15px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pno{font-size:13px;color:#5c6270}
.pops{display:flex;flex-direction:column;gap:4px}
#viewer{position:fixed;inset:0;background:rgba(0,0,0,.92);z-index:50;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:16px}
#viewerImg{max-width:100%;max-height:78vh;border-radius:8px}
#viewerBar{display:flex;gap:10px;margin-top:14px}
/* 快捷操作条：无论文字区追加多少内容，关键控件始终在屏顶可见、Tab 第一站可达 */
#quickBar{position:sticky;top:0;z-index:20;background:#fff;border:1px solid #d5dce8;border-radius:11px;padding:9px 10px;margin:0 0 12px;box-shadow:0 2px 8px rgba(0,0,0,.09)}
#quickBar .qt{font-size:13px;color:#5c6270;margin:0 0 5px}
.qbtn{display:inline-block;padding:9px 11px;margin:2px 5px 2px 0;border-radius:8px;border:0;background:#0b63c5;color:#fff;font-size:14px;font-weight:600;cursor:pointer}
.qbtn.sec{background:#eaf2fd;color:#0b63c5}
.qbtn:focus{outline:3px solid #0b63c5;outline-offset:2px}
/* 常驻操作条：文字区随内容增长占满屏幕时，开始/暂停、拍照、相册、发送始终可点 */
#quickBar .oprow{display:flex;flex-wrap:wrap;gap:6px;margin-top:7px;padding-top:7px;border-top:1px solid #eef1f6}
.qbtn.op{background:#0a7a3f;padding:10px 12px;font-size:15px}
.qbtn.op.sec{background:#eaf2fd;color:#0b63c5}
.qbtn.op:focus{outline:3px solid #0a7a3f;outline-offset:2px}
</style>
</head>
<body>
<nav id="quickBar" role="navigation" aria-label="快捷操作：无论屏幕上追加多少文字，都能一键定位编辑、发送、文字区与导出等控件">
  <button class="qbtn" id="qToggle" aria-keyshortcuts="Alt+6" aria-label="Alt+6 开始或暂停实时识别">Alt+6 开始/暂停识别</button>
  <button class="qbtn" id="qEdit" aria-keyshortcuts="Alt+1" aria-label="Alt+1 跳到编辑文字">Alt+1 编辑文字</button>
  <button class="qbtn" id="qSend" aria-keyshortcuts="Alt+2" aria-label="Alt+2 跳到发送照片">Alt+2 发送照片</button>
  <button class="qbtn" id="qText" aria-keyshortcuts="Alt+3" aria-label="Alt+3 跳到已追加文字">Alt+3 已追加文字</button>
  <button class="qbtn" id="qFrame" aria-keyshortcuts="Alt+4" aria-label="Alt+4 跳到本帧文字">Alt+4 本帧文字</button>
  <button class="qbtn sec" id="qExport" aria-keyshortcuts="Alt+5" aria-label="Alt+5 跳到导出并下载">Alt+5 导出下载</button>
  <div class="oprow" role="group" aria-label="常驻操作">
    <button class="qbtn op" id="qShot" aria-label="拍一张照片发送到电脑">拍一张</button>
    <button class="qbtn op sec" id="qPick" aria-label="从相册多选照片">相册多选</button>
    <button class="qbtn op" id="qSendNow" aria-label="按顺序发送照片到电脑">按顺序发送</button>
  </div>
</nav>
<div class="card">
  <video id="v" autoplay playsinline muted></video>
  <div id="hint" aria-live="assertive"></div>
  <div id="ann" class="sr-only" aria-live="polite"></div>
  <!-- 无障碍通道：每一帧刚刷新的文字由读屏自动播报，不用手动触摸。
       sr-only 不占屏幕；polite 让方向提示（assertive）优先。 -->
  <div id="frameLive" class="sr-only" aria-live="polite" aria-atomic="true"></div>
  <label class="btn" id="shootLabel" for="cam">📷 拍一张发送到电脑</label>
  <input id="cam" type="file" accept="image/*" capture="environment">
  <label class="btn sec" id="albumLabel" for="album">🖼️ 相册多选发送</label>
  <input id="album" type="file" accept="image/*" multiple>
  <label class="btn sec" id="pdfLabel" for="pdf">📄 扫描版 PDF 逐页识别</label>
  <input id="pdf" type="file" accept="application/pdf,.pdf" multiple>
  <button class="btn sec" id="speak">重听方向提示</button>
  <button class="btn" id="stop" aria-pressed="false" aria-label="开始识别">▶ 开始识别</button>
  <fieldset class="mxopts" id="live_opts" aria-label="识别方案">
    <label class="mxopt"><input type="checkbox" data-opt="lex_fix" checked autocomplete="off">词库纠错</label>
    <label class="mxopt"><input type="checkbox" data-opt="deep_fix" autocomplete="off">深度校对</label>
    <label class="mxopt"><input type="checkbox" data-opt="ad_filter" autocomplete="off">广告与水印过滤</label>
    <label class="mxopt"><input type="checkbox" data-opt="abbyy" autocomplete="off">ABBYY 文档结构分析</label>
  </fieldset>
  <div id="stat" class="sr-only" aria-live="polite"></div>
  <div id="frameStat" class="sr-only" aria-live="polite"></div>
  <div id="frameText" class="hide" role="region" tabindex="0" aria-live="off"
       aria-label="本帧识别到的文字"></div>
  <div class="pickrow" style="margin-top:8px">
    <button class="btn mini" id="editBtn" aria-label="编辑已追加的识别文字，修改错字">✎ 编辑文字</button>
  </div>
  <!-- 全文区不做 aria-live：追加再多文字也不会持续朗读抢占语音；
       每一段新文字会以 tabindex=-1 的程序化焦点实时送到读屏，
       不用手动触摸也能立刻听到；Alt+3 或 Tab 可聚焦本 region 逐行阅读。 -->
  <div id="text" role="region" tabindex="0" aria-live="off"
       aria-label="已追加的识别文字"></div>
  <textarea id="editArea" class="hide" aria-label="编辑已追加的识别文字，可修改错字"></textarea>
  <!-- 保存/取消放在编辑框之后，保证进入编辑态后按 Tab 就能到达，不必 Shift+Tab。 -->
  <div class="pickrow hide" id="editOps">
    <button class="btn mini" id="editSave" aria-label="保存文字修改">保存修改</button>
    <button class="btn mini" id="editCancel" aria-label="取消编辑，不保存修改">取消编辑</button>
  </div>
  <div id="editStat" class="sr-only" aria-live="polite"></div>
  <div id="pdfStat" class="sr-only" aria-live="polite"></div>
</div>
<div class="card hide" id="pendingCard">
  <div id="pending" role="list" aria-label="待发送照片"></div>
  <button class="btn" id="sendPending">按顺序发送到电脑</button>
  <button class="btn ghost" id="cancelPending">取消</button>
</div>
<div class="card" id="exportCard">
  <label class="lb" for="expFmt">输出格式</label>
  <select id="expFmt">__FMTS__</select>
  <div class="radio" style="display:flex;align-items:center;gap:8px;padding:6px 0;font-size:15px">
    <input type="checkbox" id="expOnly" style="width:20px;height:20px">
    <label for="expOnly">只导出本次拍/选的照片识别出的文字</label>
  </div>
  <button class="btn" id="expGo">导出并生成下载链接</button>
  <div id="expStat" class="sr-only" aria-live="polite"></div>
  <div id="expResults"></div>
</div>
<div id="viewer" class="hide" role="dialog" aria-label="照片">
  <img id="viewerImg" alt="放大的照片">
  <div id="viewerBar">
    <button class="btn mini" id="viewerClose">返回列表</button>
  </div>
</div>
<div class="card" id="shutCard">
  <button class="btn ghost" id="shutBtn">⏻ 关闭电脑（60 秒后）</button>
  <button class="btn ghost hide" id="shutCancel">取消关机</button>
  <div id="shutStat" class="sr-only" aria-live="polite"></div>
</div>
<script>
var CODE="__CODE__", TLS="__TLS__";
// ---- 远程关机：二次确认 + 配对码鉴权；60 秒缓冲期间可取消 ----
var shutBtn=document.getElementById('shutBtn'), shutCancel=document.getElementById('shutCancel'), shutStat=document.getElementById('shutStat');
function shutApi(path,cb){
  fetch(path+'?k='+encodeURIComponent(CODE),{method:'POST',cache:'no-store'})
    .then(function(r){return r.json();}).then(cb)
    .catch(function(e){shutStat.textContent='操作失败：'+e;});
}
shutBtn.addEventListener('click',function(){
  if(!window.confirm('确定要在 60 秒后关闭这台电脑吗？\n如误点，可在电脑上或点下面的「取消关机」撤销。'))return;
  shutApi('/shutdown',function(j){
    if(j.ok){shutBtn.classList.add('hide');shutCancel.classList.remove('hide');
      shutStat.textContent='已安排关机，'+j.seconds+' 秒后关闭电脑。';}
    else{shutStat.textContent='关机失败：'+(j.error||'未知错误');}
  });
});
shutCancel.addEventListener('click',function(){
  shutApi('/shutdown_cancel',function(j){
    shutStat.textContent=j.ok?'已取消关机。':('取消失败：'+(j.error||''));
    if(j.ok){shutCancel.classList.add('hide');shutBtn.classList.remove('hide');}
  });
});
var v=document.getElementById('v'), hintEl=document.getElementById('hint'),
    stat=document.getElementById('stat'), textEl=document.getElementById('text'),
    frameTextEl=document.getElementById('frameText'),
    frameStatEl=document.getElementById('frameStat'),
    cam=document.getElementById('cam'), shoot=document.getElementById('shootLabel'),
    editBtn=document.getElementById('editBtn'), editSave=document.getElementById('editSave'),
    editCancel=document.getElementById('editCancel'), editArea=document.getElementById('editArea'),
    editOps=document.getElementById('editOps'), editStat=document.getElementById('editStat'),
    pdfStatEl=document.getElementById('pdfStat');
var paused=false, busy=false, stream=null, timer=null, lastHint='', lastHintAt=0,
    frames=0, words=0, mode='init', lastFrameAt=0,
    // 实时识别默认「未开始」：进页面不申请相机、不抓帧、不产生任何文字。
    // 点一下开始，再点暂停；相册/拍照/扫描版 PDF 的逐页发送不受此状态影响。
    livePaused=true, liveStarted=false;
function setHint(s,force){
  var now=Date.now();
  hintEl.textContent=s;
  if(force || (s!==lastHint || now-lastHintAt>2600)){
    lastHint=s; lastHintAt=now;
    // 方向提示不能抢断正在朗读的识别文字：文字在念时只更新屏幕短词，
    // 不 cancel、不插播；空闲时才把短方向词念出来。
    try{
      if(window.speechSynthesis && !speechSynthesis.speaking){
        var u=new SpeechSynthesisUtterance(s); u.lang='zh-CN'; u.rate=1.15;
        speechSynthesis.speak(u);
      }
    }catch(e){}
    if(navigator.vibrate) navigator.vibrate(s.indexOf('已对准')>=0?[40]:[25,60,25]);
  }
}
// 帧数 / 识别了多少字属于干扰信息，用户明确不需要播报：
// 状态 aria-live 区保持空白，语音只留给识别出来的文字与必要操作回执。
function render(){ }
function schemeOpts(){var o={};document.querySelectorAll('#live_opts input[data-opt]').forEach(function(c){o[c.dataset.opt]=c.checked;});return o;}
function frameUrl(){ return '/frame?k='+encodeURIComponent(CODE)+'&opts='+encodeURIComponent(JSON.stringify(schemeOpts())); }
// 点「拍照」或从相册选图时，立即让电脑端清掉实时识别积累的去重记录。
// 这样对上一帧识别有怀疑、重新拍同一页时，整页文字会重新送入电脑，不会被去重挡住。
function resetDedup(){
  try{
    fetch('/reset?k='+encodeURIComponent(CODE),{method:'POST',cache:'no-store'}).catch(function(){});
  }catch(e){}
}
// 手机端朗读「本帧识别到的全部文字」：不管是否与之前重复、是否倒回扫描，
// 只要有文字刷新就读出来，方便全盲用户靠声音确认镜头角度与落点。
// 这与「送电脑」彻底解耦：电脑/文本框只收去重后的 added，这里读的是 j.text。
// 去重只是不把重复文字送进电脑，绝不影响手机朗读。连续取景反复认出
// 同一页时做短时相同文字节流，避免语音轰炸；换页/换文字立即朗读。
var lastSpoken='', lastSpokenAt=0;
function speakText(s){
  s=(s||'').replace(/\s+/g,' ').trim();
  if(!s) return;
  var now=Date.now();
  if(s===lastSpoken && now-lastSpokenAt<2600) return;
  lastSpoken=s; lastSpokenAt=now;
  try{
    if(window.speechSynthesis){
      var u=new SpeechSynthesisUtterance(s); u.lang='zh-CN'; u.rate=1.05;
      speechSynthesis.speak(u);
    }
  }catch(e){}
}
// 是实时取景抓帧，还是逐页拍照发送（整页）。两者走同一个识别接口，但反馈不同。
var pageMode=false;
// 逐页回执：打断等待提示，立即把结果念出来（setHint 会 cancel，故单独处理）。
// 非方向提示的状态回执：只朗读、只写读屏播报区，不在屏幕上留文字。
function announce(s){
  s=(s||'').trim(); if(!s) return;
  var a=document.getElementById('ann'); if(a) a.textContent=s;
  try{
    if(window.speechSynthesis){
      speechSynthesis.cancel();
      var u=new SpeechSynthesisUtterance(s); u.lang='zh-CN'; u.rate=1.05;
      speechSynthesis.speak(u);
    }
  }catch(e){}
}
function sayNow(s){ announce(s); }
// ---------- 网页文字区：本帧文字立刻上屏 + 追加文字可编辑 ----------
// 读屏要求：两个文字区都是 role=region + tabindex=0，Tab 可聚焦朗读；
// 聚焦变化与状态变化由 aria-live 区朗读，不用 aria-live 全文逐帧轰炸。
var editing=false;
function editSay(s){ editStat.textContent=s; }
// 每帧刚刷新的文字：除上屏外，同时走无障碍通道由读屏直接播报，
// 不需要用户每次去触摸文字区；相同文字短时内不重复轰炸。
var lastLive='', lastLiveAt=0;
function showFrameText(s){
  // 每一帧全文立马呈现；无文字时整块收起，不留占位框与解释文字。
  var t=String(s||'').trim();
  frameTextEl.textContent=t;
  frameTextEl.classList.toggle('hide',!t);
  frameStatEl.textContent='';
  if(t){
    var now=Date.now();
    if(t!==lastLive || now-lastLiveAt>=2600){
      var lv=document.getElementById('frameLive');
      if(lv) lv.textContent=t;
      lastLive=t; lastLiveAt=now;
    }
  }
}
// 文字一出来就实时聚焦到最新那一段：读屏不用手动触摸也能立刻朗读。
function userOperating(){
  var a=document.activeElement;
  if(!a || a===document.body) return false;
  var t=(a.tagName||'').toLowerCase();
  if(t==='button'||t==='input'||t==='textarea'||t==='select'||t==='a'||t==='label') return true;
  try{
    if(a.closest && (a.closest('#quickBar')||a.closest('#editOps')||a.closest('#exportCard'))) return true;
  }catch(e){}
  return false;
}
function focusLatest(seg){
  if(editing || userOperating()) return;   // 正在操作常驻按钮/编辑框时绝不抢焦点
  try{ seg.focus({preventScroll:true}); }catch(e){ try{ seg.focus(); }catch(e2){} }
  try{ seg.scrollIntoView({block:'nearest'}); }catch(e){}
}
// 全文纯文本（编辑/保存共用），段落之间保留换行。
function fullText(){
  var segs=textEl.querySelectorAll('.seg');
  if(!segs.length) return textEl.textContent;
  var a=[]; for(var i=0;i<segs.length;i++) a.push(segs[i].textContent);
  return a.join('\n');
}
// 把纯文本重建为可聚焦段落（保存修改、方案重置后结构保持一致）。
function renderText(t,autoFocus){
  textEl.textContent='';
  var parts=String(t||'').split('\n'), seg=null;
  for(var i=0;i<parts.length;i++){
    if(!parts[i] && i===parts.length-1) break;
    seg=document.createElement('div');
    seg.className='seg'; seg.setAttribute('tabindex','-1');
    seg.textContent=parts[i];
    textEl.appendChild(seg);
  }
  if(autoFocus && seg) focusLatest(seg);
  return seg;
}
function appendText(s){
  if(!s) return;
  // 只把文字本身自然追加进文档流；不写帧数、不写字数、不弹任何统计回执。
  words+=s.length;
  if(editing){
    // 编辑态：新识别文字自动追加到末尾，但保留用户光标与已改的错字，绝不覆盖。
    var st=editArea.selectionStart, en=editArea.selectionEnd, v=editArea.value;
    // 用户编辑后可能删掉末尾换行：先补一个换行，避免新文字粘在上一行末尾。
    editArea.value = v + ((v && v.charAt(v.length-1)!=='\n') ? '\n' : '') + s + '\n';
    try{ editArea.setSelectionRange(st,en); }catch(e){}
    editSay('编辑中：新识别文字已自动追加到末尾，未覆盖你的修改。');
  }else{
    // 每段独立成块：文字随内容增长占屏，焦点实时送到最新一段并朗读。
    var seg=document.createElement('div');
    seg.className='seg'; seg.setAttribute('tabindex','-1');
    seg.textContent=s;
    textEl.appendChild(seg);
    focusLatest(seg);
  }
}
function enterEdit(){
  if(editing) return;
  editing=true;
  editArea.value=fullText();
  textEl.classList.add('hide');
  editArea.classList.remove('hide');
  editBtn.classList.add('hide');
  editOps.classList.remove('hide');
  editArea.focus();
  editSay('已进入编辑，可修改错字；按 Tab 到「保存修改」，Alt+S 保存、Esc 取消；后续识别到的新文字会自动追加到末尾，不会覆盖你的修改。');
  sayNow('已进入文字编辑，可修改错字');
}
function exitEdit(save){
  if(!editing) return;
  editing=false;
  var t=editArea.value;
  renderText(t,false);
  textEl.classList.remove('hide');
  editArea.classList.add('hide');
  editOps.classList.add('hide');
  editBtn.classList.remove('hide');
  if(save){
    editSay('正在保存修改…');
    fetch('/set_text?k='+encodeURIComponent(CODE),{method:'POST',cache:'no-store',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text:t,only:false})})
      .then(function(r){return r.json();})
      .then(function(j){
        editSay(j&&j.ok?('已保存修改；后续新文字会继续追加。')
                       :('保存失败：'+((j&&j.error)||'未知错误')));
        sayNow(j&&j.ok?'修改已保存':'保存失败');
      }).catch(function(e){editSay('保存失败：'+e);sayNow('保存失败');});
  }else{
    editSay('已取消编辑，文字未改动。');
    sayNow('已取消编辑');
  }
  try{ editBtn.focus(); }catch(e){}
}
editBtn.addEventListener('click',enterEdit);
editSave.addEventListener('click',function(){exitEdit(true);});
editCancel.addEventListener('click',function(){exitEdit(false);});
// 读屏/键盘全程可达：编辑态里 Alt+S 保存、Esc 取消，不必依赖鼠标或反向 Tab。
document.addEventListener('keydown',function(e){
  if(!editing) return;
  if(e.key==='Escape'){ e.preventDefault(); exitEdit(false); }
  else if(e.altKey && (e.key==='s'||e.key==='S')){ e.preventDefault(); exitEdit(true); }
});
function handle(j){
  frames++;
  if(!j || j.error){ sayNow('识别失败，请重拍这一页'); render(); return; }
  if(j && j.scheme_changed){ switchScheme(); return; }
  // 不管是实时取景还是相册/拍照发送，本帧全文都立刻上屏，读屏可聚焦。
  if(j && ('text' in j)) showFrameText(j.text);
  if(pageMode){
    // 逐页拍照：整页识别完成后给明确回执；重复页不重复送入电脑。
    appendText(j.added);
    if(j.added) speakText(j.added);
  } else {
    if(j && j.hint) setHint(j.hint,false);
    // 手机端：只要识别到文字就朗读（含重复、含倒回扫描），与去重/送电脑无关。
    if(j && j.text) speakText(j.text);
    // 电脑端/文本框：只写去重后的新增文字，重复内容不重复送入。
    appendText(j.added);
  }
  render();
}
var pageQueue=[], batchRunning=false; // 串行队列，元素是 File；出队后压缩再上传，保证顺序一张一张追加
function nextQueued(){
  if(pageMode && pageQueue.length && !busy && !paused){
    batchRunning=true;
    var f=pageQueue.shift();
    announce('正在识别下一页');
    uploadPhoto(f); return true;
  }
  // 识别中导出后，队列继续跑完：播报「新文字已自动追加，可再次导出」。
  // 已完成的照片不重新入队、不重复识别，只处理未开始与未完成的后续任务。
  if(batchRunning && pageMode && !pageQueue.length && !busy){
    batchRunning=false;
    sayNow('剩余照片已全部识别并追加，可再次导出获取完整文本');
    expSay('新识别的文字已自动追加，可再次导出获取完整文本。');
  }
  return false;
}
function enqueueFiles(files){
  enterPageMode();
  for(var i=0;i<files.length;i++) pageQueue.push(files[i]);
  nextQueued();
}
function upload(blob){
  if(busy){ if(pageMode){ pageQueue.push(blob); setHint('这一页正在排队，请稍候…',true); } return; }
  if(paused) return;
  busy=true;
  fetch(frameUrl(),{method:'POST',headers:{'Content-Type':'image/jpeg'},body:blob})
   .then(function(r){return r.json();})
   .then(function(j){busy=false;handle(j);nextQueued();})
   .catch(function(e){busy=false;setHint('网络中断，请检查手机和电脑是否在同一 WiFi',true);nextQueued();});
}
// 拍照/相册原图常超 8MB 上限，先压到长边 1920、JPEG 0.86（整页识别足够清晰），
// 解码失败（如个别 HEIC）则原样上传。压缩是异步的，完成后才上传下一张，保证顺序。
function uploadPhoto(file){
  if(!file){ nextQueued(); return; }
  var u='';
  var done=function(blob){ try{ if(u) URL.revokeObjectURL(u); }catch(e){} upload(blob||file); };
  try{
    var img=new Image();
    img.onload=function(){
      try{
        var scale=Math.min(1,1920/Math.max(img.width||0,img.height||0));
        var c=document.createElement('canvas');
        c.width=Math.max(1,Math.round((img.width||1920)*scale));
        c.height=Math.max(1,Math.round((img.height||1080)*scale));
        c.getContext('2d').drawImage(img,0,0,c.width,c.height);
        c.toBlob(function(b){ done(b); },'image/jpeg',0.86);
      }catch(e){ done(file); }
    };
    img.onerror=function(){ done(file); };
    u=URL.createObjectURL(file);
    img.src=u;
  }catch(e){ done(file); }
}
function grab(){
  if(livePaused||!stream||busy) return;
  var w=v.videoWidth||1280, h=v.videoHeight||960;
  var scale=Math.min(1,1280/Math.max(w,h));
  var c=document.createElement('canvas'); c.width=Math.round(w*scale); c.height=Math.round(h*scale);
  c.getContext('2d').drawImage(v,0,0,c.width,c.height);
  if(c.toBlob) c.toBlob(function(b){ if(b) upload(b); },'image/jpeg',0.82);
  else upload(null);
}
function startLive(s){
  stream=s; liveStarted=true; pageMode=false; mode='live';
  v.srcObject=s; v.style.display='block';
  v.play().catch(function(){});
  announce('相机已打开'); render();
  if(livePaused){ syncToggle(); return; }
  if(timer){ clearInterval(timer); }
  timer=setInterval(grab,700); grab();
}
function enterPageMode(){
  // 逐页拍照：停掉实时抓帧，避免两种模式并发上传互相打断。
  resetDedup();
  if(timer){ clearInterval(timer); timer=null; }
  pageMode=true; mode='shot'; paused=false;
  livePaused=true; syncToggle(); render();
}
function fallback(reason){
  enterPageMode();
  v.style.display='none';
  livePaused=true; liveStarted=false;
  var b=document.getElementById('stop');
  if(b){ b.disabled=true; b.textContent='相机不可用'; b.setAttribute('aria-label','相机不可用，请用相册多选或拍一张发送照片'); }
  announce('相机不可用，请改用相册多选或拍一张发送照片');
  stat.textContent=(reason||'');
}
// 开始/暂停按钮的文案与状态：读屏可播报，aria-pressed 表示是否正在识别。
function syncToggle(){
  var b=document.getElementById('stop'); if(!b||b.disabled) return;
  if(livePaused){
    b.textContent=liveStarted?'▶ 继续识别':'▶ 开始识别';
    b.setAttribute('aria-label',liveStarted?'继续识别':'开始识别');
    b.setAttribute('aria-pressed','false');
  }else{
    b.textContent='⏸ 暂停识别';
    b.setAttribute('aria-label','暂停识别');
    b.setAttribute('aria-pressed','true');
  }
}
function toggleLive(){
  var b=document.getElementById('stop');
  if(b && b.disabled) return;
  if(livePaused){
    livePaused=false; pageMode=false; mode='live';
    if(!liveStarted){ tryCam(); }
    else{
      if(timer){ clearInterval(timer); }
      timer=setInterval(grab,700); announce('已继续实时识别'); grab();
    }
    syncToggle(); render();
  }else{
    livePaused=true;
    if(timer){ clearInterval(timer); timer=null; }
    announce('已暂停实时识别'); syncToggle(); render();
  }
  if(b) try{ b.focus(); }catch(e){}
}
function tryCam(){
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia||location.protocol!=='https:'){
    fallback('当前不是加密连接，浏览器不允许网页连续取景。'); return;
  }
  navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1280},height:{ideal:960}}})
   .then(startLive)
   .catch(function(e){ fallback('相机权限被拒绝或浏览器不支持：'+(e&&e.name||e)); });
}
function initIdle(){ render(); syncToggle(); announce('未开始识别'); }
// ---------- 识别方案切换：清空旧文字 + 用缓存原图从头重识别 ----------
// 每套方案的纠错/模型/过滤口径不同，绝不能接着追加；清空后逐张重跑，
// 网页按识别速度轮询、逐条追加，期间仍可编辑与导出。
var schemeTimer=null, schemeSince=0;
function switchScheme(){
  if(editing) exitEdit(false);
  if(timer){ clearInterval(timer); timer=null; }
  livePaused=true; syncToggle();
  fetch('/scheme?k='+encodeURIComponent(CODE),{method:'POST',cache:'no-store',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({opts:schemeOpts()})})
   .then(function(r){return r.json();}).then(function(j){
      if(!j||!j.ok){ announce('方案切换失败'); return; }
      if(!j.changed) return;
      textEl.textContent=''; frameTextEl.textContent='';
      frameTextEl.classList.add('hide'); frameStatEl.textContent='';
      frames=0; words=0; render();
      announce('方案已切换，正在清空并重新识别，共 '+j.total+' 张');
      schemeSince=0;
      if(schemeTimer){ clearTimeout(schemeTimer); schemeTimer=null; }
      pollScheme();
   }).catch(function(){ announce('方案切换失败'); });
}
function pollScheme(){
  fetch('/scheme_status?k='+encodeURIComponent(CODE)+'&since='+schemeSince,{cache:'no-store'})
   .then(function(r){return r.json();}).then(function(j){
      if(!j||!j.ok) return;
      var its=j.items||[];
      for(var i=0;i<its.length;i++){
        var it=its[i];
        if(it.reset!==undefined){ renderText(it.reset,false); words=it.reset.length; }
        else if(it.text){ appendText(it.text); frames++; showFrameText(it.text); }
      }
      schemeSince=j.next||schemeSince;
      render();
      if(j.finished){ announce('重新识别完成'); return; }
      schemeTimer=setTimeout(pollScheme,700);
   }).catch(function(){ schemeTimer=setTimeout(pollScheme,1500); });
}
document.querySelectorAll('#live_opts input[data-opt]').forEach(function(c){
  c.addEventListener('change',switchScheme);
});
shoot.addEventListener('click',function(){ resetDedup(); enterPageMode(); });
document.getElementById('albumLabel').addEventListener('click',resetDedup);
cam.addEventListener('change',function(e){
  var fs=e.target.files||[];
  if(fs.length){
    announce('正在识别');
    enqueueFiles([fs[0]]);
  }
  e.target.value='';
});

// ---------- 相册多选：待发送列表 / 排序 / 放大 / 按序发送 ----------
var pending=[], purls=[], viewerIdx=-1;
var pendingCard=document.getElementById('pendingCard'),
    pendingEl=document.getElementById('pending'),
    viewer=document.getElementById('viewer'),
    viewerImg=document.getElementById('viewerImg');
// 从文件名里取数值（最后一组数字），用于默认由小到大排序；无数字视为 0。
function numOf(name){
  var m=String(name||'').match(/\d+/g);
  return m && m.length ? parseInt(m[m.length-1],10) : 0;
}
function sortPending(){
  pending.sort(function(a,b){
    var d=numOf(a.name)-numOf(b.name);
    if(d) return d;
    return String(a.name).localeCompare(String(b.name));
  });
}
function clearPurls(){ for(var i=0;i<purls.length;i++){ try{ URL.revokeObjectURL(purls[i]); }catch(e){} } purls=[]; }
function esc(s){ return String(s==null?'':s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
function renderPending(){
  pendingEl.innerHTML='';
  for(var i=0;i<pending.length;i++){
    (function(f,idx){
      var row=document.createElement('div');
      row.className='pitem'; row.setAttribute('role','listitem'); row.tabIndex=0;
      row.setAttribute('aria-label','第 '+(idx+1)+' 张，'+f.name);
      var url=URL.createObjectURL(f); purls.push(url);
      var img=document.createElement('img');
      img.className='pthumb'; img.src=url; img.alt='第 '+(idx+1)+' 张，'+f.name;
      img.setAttribute('aria-label','第 '+(idx+1)+' 张，'+f.name);
      img.addEventListener('click',function(){ openViewer(idx); });
      var meta=document.createElement('div'); meta.className='pmeta';
      meta.innerHTML='<div class="pname">'+esc(f.name)+'</div><div class="pno">第 '+(idx+1)+' / '+pending.length+' 张 · 约 '+Math.max(1,Math.round(f.size/1024))+' KB</div>';
      var ops=document.createElement('div'); ops.className='pops';
      var up=document.createElement('button'); up.className='btn mini';
      up.textContent='↑ 上移'; up.setAttribute('aria-label','第 '+(idx+1)+' 张上移');
      up.disabled=(idx===0);
      up.addEventListener('click',function(){ movePending(idx,-1); });
      var dn=document.createElement('button'); dn.className='btn mini';
      dn.textContent='↓ 下移'; dn.setAttribute('aria-label','第 '+(idx+1)+' 张下移');
      dn.disabled=(idx===pending.length-1);
      dn.addEventListener('click',function(){ movePending(idx,1); });
      ops.appendChild(up); ops.appendChild(dn);
      row.appendChild(img); row.appendChild(meta); row.appendChild(ops);
      pendingEl.appendChild(row);
    })(pending[i],i);
  }
}
function movePending(i,dir){
  var j=i+dir;
  if(j<0||j>=pending.length) return;
  var t=pending[i]; pending[i]=pending[j]; pending[j]=t;
  renderPending();
  sayNow('已移到第 '+(j+1)+' 张，共 '+pending.length+' 张，'+pending[j].name);
  var rows=pendingEl.querySelectorAll('.pitem');
  if(rows[j]) try{ rows[j].focus(); }catch(e){}
}
function openViewer(i){
  var f=pending[i]; if(!f) return;
  viewerIdx=i;
  viewerImg.src=URL.createObjectURL(f);
  viewerImg.alt='放大的第 '+(i+1)+' 张，'+f.name;
  viewer.classList.remove('hide');
  document.getElementById('viewerClose').focus();
  sayNow('第 '+(i+1)+' 张，'+f.name);
}
function closeViewer(){
  viewer.classList.add('hide');
  try{ URL.revokeObjectURL(viewerImg.src); }catch(e){}
  viewerImg.src='';
  var rows=pendingEl.querySelectorAll('.pitem');
  if(viewerIdx>=0 && rows[viewerIdx]) try{ rows[viewerIdx].focus(); }catch(e){}
  if(viewerIdx>=0) sayNow('第 '+(viewerIdx+1)+' 张');
}
document.getElementById('album').addEventListener('change',function(e){
  var fs=Array.prototype.slice.call(e.target.files||[]);
  e.target.value='';
  if(!fs.length) return;
  // 选好照片后也再清一次，确保相册入口一定不会沿用实时识别的去重记录。
  resetDedup();
  if(timer){ clearInterval(timer); timer=null; }
  pageMode=true; mode='shot'; paused=false; render();
  clearPurls(); pending=fs; sortPending(); renderPending();
  pendingCard.classList.remove('hide');
  sayNow('已选择 '+pending.length+' 张照片');
});
document.getElementById('sendPending').addEventListener('click',function(){
  if(!pending.length){ sayNow('没有待发送的照片'); return; }
  if(busy || pageQueue.length){ setHint('还有照片正在发送，请稍候…',true); return; }
  var files=pending.slice();
  clearPurls(); pending=[]; pendingEl.innerHTML='';
  pendingCard.classList.add('hide');
  sayNow('正在发送 '+files.length+' 张照片');
  enqueueFiles(files);
});
document.getElementById('cancelPending').addEventListener('click',function(){
  clearPurls(); pending=[]; pendingEl.innerHTML='';
  pendingCard.classList.add('hide');
  sayNow('已取消发送');
});
// ---------- 满屏文字时的读屏快速定位（固定操作条 + 全局快捷键） ----------
// 文字区可以追加几万字，但绝不抢焦点、不持续朗读全文；读屏用户随时用
// Alt+1～5 直达编辑 / 发送 / 全文区 / 本帧文字 / 导出，不必在长文里翻找。
function jumpTo(id,label){
  var el=document.getElementById(id);
  if(!el || el.classList.contains('hide')) return false;
  // 父级容器被 hide 时元素自身没有 hide 类，focus 会静默失败：
  // 读屏仍停在原焦点，快捷跳转形同虚设。用可见矩形判定后回退到可见入口。
  if(!el.getClientRects().length) return false;
  try{ el.focus(); }catch(e){}
  try{ el.scrollIntoView({block:'center'}); }catch(e){}
  if(label) sayNow('已跳到'+label);
  return true;
}
function quickEdit(){
  if(editing){ jumpTo('editArea','文字编辑框'); return; }
  if(!jumpTo('editBtn','编辑文字按钮')) return;
}
// 本帧文字区无文字时是收起的；Alt+4 / 快捷栏仍要能到达并给中文回执。
function quickFrame(){
  if(frameTextEl.classList.contains('hide')) frameTextEl.classList.remove('hide');
  jumpTo('frameText','本帧文字区');
}
function quickSend(){
  if(!jumpTo('sendPending','按顺序发送到电脑按钮')){
    jumpTo('albumLabel','相册多选发送');
  }
}
document.getElementById('qEdit').addEventListener('click',quickEdit);
document.getElementById('qSend').addEventListener('click',quickSend);
document.getElementById('qText').addEventListener('click',function(){jumpTo('text','已追加文字区');});
document.getElementById('qFrame').addEventListener('click',quickFrame);
document.getElementById('qExport').addEventListener('click',function(){jumpTo('expGo','导出并生成下载链接按钮');});
// 常驻操作条与屏内控件共用同一套处理逻辑：文字区再长，滚到任何位置都能一键操作。
document.getElementById('qShot').addEventListener('click',function(){ try{ shoot.click(); }catch(e){} });
document.getElementById('qPick').addEventListener('click',function(){
  var a=document.getElementById('album'); if(a) try{ a.click(); }catch(e){}
});
document.getElementById('qSendNow').addEventListener('click',function(){
  var sp=document.getElementById('sendPending');
  if(sp && sp.getClientRects().length){ try{ sp.click(); }catch(e){} }
  else quickSend();
});
// label 本身可聚焦后，回车/空格也要能触发文件选择，不能只靠鼠标。
document.getElementById('albumLabel').setAttribute('tabindex','0');
document.getElementById('pdfLabel').setAttribute('tabindex','0');
document.getElementById('shootLabel').setAttribute('tabindex','0');
['albumLabel','pdfLabel','shootLabel'].forEach(function(id){
  var lb=document.getElementById(id);
  lb.addEventListener('keydown',function(e){
    if(e.key==='Enter'||e.key===' '){ e.preventDefault(); lb.click(); }
  });
});
document.addEventListener('keydown',function(e){
  if(!e.altKey) return;
  var map={'1':'edit','2':'send','3':'text','4':'frame','5':'export','6':'toggle'};
  var k=map[e.key]; if(!k) return;
  e.preventDefault();
  if(k==='edit') quickEdit();
  else if(k==='send') quickSend();
  else if(k==='text') jumpTo('text','已追加文字区');
  else if(k==='frame') quickFrame();
  else if(k==='export') jumpTo('expGo','导出并生成下载链接按钮');
  else if(k==='toggle') toggleLive();
});

// ---------- 扫描版 PDF：逐页识别 → 文字按识别速度逐页追加 ----------
// 只有扫描层 PDF 进入本链路；规范文字层 PDF 与其他格式被 /pdf 直接挡回，
// 不给编辑入口，仍走「选择文件」原有转换/导出。
var pdfFiles=[], pdfJobId='', pdfSince=0, pdfActive=false,
    pdfDone=0, pdfJobTotal=0, pdfTimer=null;
function pdfSay(s){ pdfStatEl.textContent=s; }
function pdfPendingCount(){
  var n=pdfFiles.length;
  if(pdfActive) n += Math.max(0, pdfJobTotal - pdfDone);
  return n;
}
function startPdfNext(){
  if(pdfActive || !pdfFiles.length) return false;
  var f=pdfFiles.shift();
  pdfActive=true; pdfSince=0; pdfDone=0; pdfJobTotal=0; pdfJobId='';
  enterPageMode();
  pdfSay('正在上传 '+f.name+'，准备逐页识别…');
  fetch('/pdf?k='+encodeURIComponent(CODE)+'&name='+encodeURIComponent(f.name),
        {method:'POST',headers:{'Content-Type':'application/pdf'},body:f})
   .then(function(r){return r.json();})
   .then(function(j){
      if(!j || !j.ok){
        pdfActive=false; pdfJobId='';
        if(j && j.kind==='text'){
          pdfSay(f.name+' 是规范文字层 PDF，无需识别与编辑，请用「选择文件」走转换导出。');
          sayNow('文字层 PDF 无需识别，请用选择文件导出');
        }else{
          pdfSay('PDF 处理失败：'+((j&&j.error)||'未知错误'));
          sayNow('PDF 处理失败');
        }
        startPdfNext(); return;
      }
      pdfJobId=j.id; pdfJobTotal=j.total||0;
      pdfSay('已开始逐页识别 '+f.name+'，共 '+pdfJobTotal+' 页；文字按识别速度逐页追加，可随时编辑或直接导出。');
      sayNow('开始逐页识别，共 '+pdfJobTotal+' 页');
      pollPdf();
   }).catch(function(e){
      pdfActive=false; pdfJobId='';
      pdfSay('PDF 上传失败：'+e); sayNow('PDF 上传失败');
      startPdfNext();
   });
  return true;
}
function pollPdf(){
  if(!pdfActive || !pdfJobId) return;
  fetch('/pdf_status?k='+encodeURIComponent(CODE)+'&id='+encodeURIComponent(pdfJobId)+'&since='+pdfSince)
   .then(function(r){return r.json();})
   .then(function(j){
      if(!j || !j.ok){
        pdfActive=false; pdfJobId='';
        pdfSay('识别状态获取失败：'+((j&&j.error)||''));
        return;
      }
      pdfSince=j.done||0; pdfDone=pdfSince; pdfJobTotal=j.total||0;
      (j.items||[]).forEach(function(it){
        showFrameText(it.text);   // 本页全文立刻上屏，读屏可聚焦
        appendText(it.text);      // 逐页慢慢增加文字；编辑态只追加不覆盖
        if(it.error) pdfSay(it.name+'：'+it.error);
      });
      if(j.running){
        pdfSay('已追加 '+pdfSince+' / '+pdfJobTotal+' 页'+
               (pdfFiles.length?('，后面还有 '+pdfFiles.length+' 个 PDF'):'')+
               '，可编辑或随时导出。');
        pdfTimer=setTimeout(pollPdf,350);
      }else{
        pdfActive=false; pdfJobId='';
        pdfSay((j.name||'PDF')+' 已全部识别追加（'+pdfSince+' 页），可再次导出获取完整文本。');
        sayNow('PDF 已全部识别追加，可再次导出');
        expSay('新识别的文字已自动追加，可再次导出获取完整文本。');
        if(!startPdfNext()) nextQueued();
      }
   }).catch(function(e){ pdfTimer=setTimeout(pollPdf,700); });
}
document.getElementById('pdf').addEventListener('change',function(e){
  var fs=Array.prototype.slice.call(e.target.files||[]);
  e.target.value='';
  if(!fs.length) return;
  var bad=fs.filter(function(f){return !/\.pdf$/i.test(f.name||'');});
  var pdfs=fs.filter(function(f){return /\.pdf$/i.test(f.name||'');});
  if(bad.length){
    pdfSay('已忽略 '+bad.length+' 个非 PDF：其他格式请用「选择文件」走转换导出，不进入本页编辑。');
    sayNow('其他格式请用选择文件导出');
  }
  if(!pdfs.length) return;
  resetDedup();
  for(var i=0;i<pdfs.length;i++) pdfFiles.push(pdfs[i]);
  pdfSay('已选择 '+pdfs.length+' 个 PDF，等待逐页识别…');
  startPdfNext();
});
// ---------- 导出识别文字成书（手机全程闭环：选格式→导出→下载） ----------
var expStat=document.getElementById('expStat'), expRes=document.getElementById('expResults'),
    expOnly=document.getElementById('expOnly'), expGo=document.getElementById('expGo');
function expSay(s){expStat.textContent=s;}
document.getElementById('expGo').addEventListener('click',function(){
  // 识别过程中点导出：先复用已完成的结果生成文档，不中断后台队列；
  // 队列里未开始/未识别完成的照片继续跑，新文字自动追加，可再次导出。
  var left=pageQueue.length+(busy?1:0)+pdfPendingCount();
  expGo.disabled=true; expRes.innerHTML='';
  expSay('正在电脑上导出'+(left?('，还有 '+left+' 项待识别'):'')+'，请稍候…');
  fetch('/export?k='+encodeURIComponent(CODE),{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({fmt:document.getElementById('expFmt').value,
                         only:expOnly.checked, pending:left})})
    .then(function(r){return r.json().then(function(j){return {r:r,j:j};});})
    .then(function(x){
      expGo.disabled=false;
      var j=x.j;
      if(j&&j.no_text){expSay((j.msg||'还没有可识别文字，未生成空文档。')+(j.pending?('还有 '+j.pending+' 项在识别，完成后可再导出。'):''));return;}
      if(!x.r.ok||!j.ok){expSay((j&&j.error)?('导出未完成：'+j.error):('HTTP '+x.r.status));return;}
      expSay('导出完成。'+
             (j.pending?('还有 '+j.pending+' 项未识别完成，后台继续识别，新文字会自动追加，可再次导出获取完整文本。'):''));
      (j.results||[]).forEach(function(it){
        var a=document.createElement('a');a.className='dl';
        a.href='/download/'+encodeURIComponent(it.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(it.token);
        a.setAttribute('download',it.name);
        a.textContent='⬇ 下载 '+it.name+'（'+(it.size/1048576).toFixed(2)+'MB）';
        expRes.appendChild(a);
      });
      if(j.suggestReset) expSay(expStat.textContent+'\n如需重拍同一页，请先刷新本页。');
    }).catch(function(e){expGo.disabled=false;expSay('导出失败：'+e);});
});
document.getElementById('viewerClose').addEventListener('click',closeViewer);
document.getElementById('speak').addEventListener('click',function(){ if(lastHint) setHint(lastHint,true); else announce('未开始识别'); });
document.getElementById('stop').addEventListener('click',toggleLive);
document.getElementById('qToggle').addEventListener('click',toggleLive);
initIdle();
</script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MoxiangLiveOCR/1.0"

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        # 浏览器/读屏软件关闭页面时产生的连接重置不是故障，别刷屏成
        # 「Exception occurred during processing of request」吓人日志。
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not getattr(self, "head_only", False):
            self.wfile.write(body)

    def _html(self, text, status=200):
        try:
            import moxiang_icons
            text = moxiang_icons.inject(text)
        except Exception:
            pass
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not getattr(self, "head_only", False):
            self.wfile.write(body)

    def _ok_code(self, q):
        return q.get("k", [""])[0] == self.server.lan_code

    def _drain_body(self):
        """拒绝请求前读掉请求体，否则 HTTP/1.1 下客户端还在发 body 时
        连接被重置（WinError 10053），手机端会误报「网络中断」而非真实错误。"""
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        left = max(0, min(n, MAX_FRAME))
        while left > 0:
            c = self.rfile.read(min(256 * 1024, left))
            if not c:
                break
            left -= len(c)

    def _read_body(self, limit):
        """读取请求体，返回 (bytes, 长度)；为空或超限返回 (None, n)。"""
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        if n <= 0 or n > limit:
            return None, n
        chunks, got = [], 0
        while got < n:
            c = self.rfile.read(min(256 * 1024, n - got))
            if not c:
                break
            chunks.append(c)
            got += len(c)
        return (b"".join(chunks) if got == n else None), n

    def do_HEAD(self):
        # 安卓 Chrome 下载管理器会先发 HEAD 探测；复用 GET 的响应头逻辑，
        # 只跳过正文，保证 Content-Length 与 GET 一致。
        self.head_only = True
        try:
            self.do_GET()
        finally:
            self.head_only = False

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            if not self._ok_code(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑上复制地址或扫码。</p>", 403)
                return
            # 手机首次成功打开页面 = 已连上电脑；通知主线程自动隐藏引导页。
            self.server.live.mark_connected()
            tls = "1" if getattr(self.server, "is_tls", False) else "0"
            import moxiang_core as core
            fmts = "".join('<option value="%s">%s</option>' % (k, esc_html(label))
                           for k, label in zip(core.OUTPUT_KEYS, core.OUTPUT_LABELS))
            self._html(LIVE_PAGE.replace("__CODE__", self.server.lan_code)
                                .replace("__TLS__", tls)
                                .replace("__FMTS__", fmts))
            return
        if u.path == "/scheme_status":
            if not self._ok_code(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.live.scheme_status(q.get("since", ["0"])[0]))
            return
        if u.path == "/status":
            self._json({"ok": self._ok_code(q), "stats": self.server.live.stats()})
            return
        if u.path == "/pdf_status":
            if not self._ok_code(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(pdf_job_status(q.get("id", [""])[0],
                                      q.get("since", ["0"])[0]))
            return
        if u.path == "/download" or u.path.startswith("/download/"):
            if not self._ok_code(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self.server.live.download(self, q.get("f", [""])[0])
            return
        self._json({"error": "Not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/shutdown", "/shutdown_cancel"):
            if not self._ok_code(q):
                self._drain_body()
                self._json({"error": "配对码不正确"}, 403)
                return
            if u.path == "/shutdown":
                ok, info = remote_shutdown(60)
                self._json({"ok": ok, "seconds": info} if ok
                           else {"ok": False, "error": info}, 200)
            else:
                ok, info = cancel_shutdown()
                self._json({"ok": ok, "error": None if ok else info}, 200)
            return
        if u.path == "/scheme":
            if not self._ok_code(q):
                self._drain_body()
                self._json({"error": "配对码不正确，请重新复制地址"}, 403)
                return
            raw, n = self._read_body(MAX_FRAME)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            self._json(self.server.live.set_scheme(req))
            return
        if u.path == "/reset":
            if not self._ok_code(q):
                self._drain_body()
                self._json({"error": "配对码不正确，请重新复制地址"}, 403)
                return
            self.server.live.reset_dedup()
            self._json({"ok": True})
            return
        if u.path == "/pdf":
            # 扫描层 PDF 逐页识别入口：规范文字层 PDF 与其他格式直接挡回，
            # 不创建任务、不给编辑入口，仍走「选择文件」原有转换/导出。
            if not self._ok_code(q):
                self._drain_body()
                self._json({"error": "配对码不正确，请重新复制地址"}, 403)
                return
            raw, n = self._read_body(MAX_PDF)
            if raw is None:
                self._json({"error": "PDF 为空或超过 200MB 上限"}, 413)
                return
            jid, total, kind, err = pdf_job_start(
                raw, q.get("name", [""])[0], self.server.live)
            self._json({"ok": bool(jid), "id": jid, "total": total,
                        "kind": kind, "error": err or None},
                       200 if (jid or kind == "text") else 400)
            return
        if u.path == "/set_text":
            # 网页端「编辑文字」保存：编辑后的全文成为新的去重/导出基线，
            # 后续识别只追加新文字，不覆盖用户改过的错字。
            if not self._ok_code(q):
                self._drain_body()
                self._json({"error": "配对码不正确，请重新复制地址"}, 403)
                return
            raw, n = self._read_body(MAX_FRAME)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            self._json(self.server.live.set_text(req))
            return
        if u.path == "/export":
            if not self._ok_code(q):
                self._drain_body()
                self._json({"error": "配对码不正确，请重新复制地址"}, 403)
                return
            raw, n = self._read_body(MAX_FRAME)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            self._json(self.server.live.export_text(req))
            return
        if u.path != "/frame":
            self._drain_body()
            self._json({"error": "Not found"}, 404)
            return
        if not self._ok_code(q):
            self._drain_body()
            self._json({"error": "配对码不正确，请重新复制地址"}, 403)
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        if n <= 32 or n > MAX_FRAME:
            self._drain_body()
            self._json({"error": "画面大小不合法或超过 20MB 上限"}, 413)
            return
        chunks, got = [], 0
        try:
            while got < n:
                c = self.rfile.read(min(256 * 1024, n - got))
                if not c:
                    break
                chunks.append(c)
                got += len(c)
            if got != n:
                raise ValueError("数据不完整")
            data = b"".join(chunks)
            if not sniff_frame(data[:32]):
                raise ValueError("不是支持的画面格式（JPEG/PNG/HEIC）")
            try:
                opts = json.loads(q.get("opts", [""])[0] or "{}")
            except Exception:
                opts = None
            out = self.server.live.process_frame(data, opts)

            self._json(out)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": "识别失败：%s" % str(e)[:120]}, 500)


class LiveOcrService:
    """手机相机实时引导识别服务（HTTP 后台线程 + 主线程通知回调）。"""

    def __init__(self, notify=None, port=DEFAULT_PORT, tls_port=DEFAULT_TLS_PORT,
                 code=None, cert=None, key=None, on_connect=None, dedup=True,
                 gpu_getter=None):
        self.notify = notify
        # GPU 开关动态读取：实时识别引擎按当前设置决定是否走显卡。
        self.gpu_getter = gpu_getter if callable(gpu_getter) else (lambda: True)  # 强制 GPU
        # 去重开关：默认开启；关闭后每帧 OCR 全文都原样追加到电脑正文，
        # 用于核对被去重误杀的文字。手机端朗读的 text 始终不受影响。
        self.dedup = bool(dedup)
        # 手机浏览器首次成功打开引导页面时回调：连接已建立，引导页可自动隐藏。
        self.on_connect = on_connect
        self.connected = False
        self.port = int(port or DEFAULT_PORT)
        self.tls_port = int(tls_port or DEFAULT_TLS_PORT)
        self.code = code or make_code()
        self.cert = Path(cert) if cert else CERT_PEM
        self.key = Path(key) if key else KEY_PEM
        self._servers = []
        self._threads = []
        self._lock = threading.Lock()
        self._pending = []
        self._engine = None
        self._engine_lock = threading.Lock()
        self._appended = ""
        self._export_all = ""        # 会话内全部追加文字（reset_dedup 不清空），供「导出全部」
        self._tokens = {}            # 下载令牌 -> 结果文件路径（一次性映射，杜绝穿越）
        self._export_folder = None   # 导出结果目录（由桌面窗口注入）
        self._scheme = dict(SCHEME_DEFAULTS)
        self._frame_cache = []       # 本批有效帧原图（有序，供切换方案重跑）
        self._frame_cache_dir = None # live_ocr_dir/帧缓存，启动清理会一并清掉
        self._cache_lock = threading.Lock()
        self._rescan = {"running": False, "items": [], "done": 0,
                      "total": 0, "finished": False}
        self._last_hint = ""
        self._last_hint_at = 0.0
        self.frames = 0
        self.words = 0
        self.error = ""
        self.ip = ""
        self.tls_ok = False
        self._engine_error = ""

    # ---- OCR ----
    def _get_engine(self):
        with self._engine_lock:
            want_gpu = bool(self.gpu_getter())
            # 用户在设置里切换 GPU 开关后重建引擎，让开关即时生效。
            if getattr(self, "_engine_gpu", None) != want_gpu:
                self._engine = None
                self._engine_error = ""
                self._engine_gpu = want_gpu
            if self._engine is None and not self._engine_error:
                try:
                    import moxiang_core as core
                    eng, _ver = core.load_ocr_engine(use_dml=want_gpu)
                    if eng is None:
                        raise RuntimeError("OCR 引擎未加载")
                    self._engine = eng
                except Exception as e:
                    self._engine_error = "OCR 引擎加载失败：%s" % str(e)[:120]
            return self._engine

    def _compute_added(self, frame_text):
        """本次要追加到电脑正文的文字；只影响 added，不影响手机朗读的 text。"""
        if not frame_text:
            return ""
        if self.dedup:
            return incremental(self._appended, frame_text)
        # 用户关掉去重：整帧原样送入，宁可重复也不漏字。
        return frame_text

    def set_dedup(self, enabled):
        """设置页改动后即时生效，不必重开实时识别服务。"""
        with self._lock:
            self.dedup = bool(enabled)

    def _ocr_lines(self, data: bytes):
        """解码一帧/一页图像并识别，返回 (ordered, lines, w, h, score, error)。

        相册照片与扫描版 PDF 页面共用同一套图像解码、曲面展平、行序修复
        与 OCR 引擎，保证两种入口的识别质量完全一致。
        """
        import numpy as np
        from PIL import Image, ImageOps
        eng = self._get_engine()
        if eng is None:
            return [], [], 0, 0, 0.0, self._engine_error or "OCR 引擎不可用"
        import moxiang_core as core
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        im = im.convert("RGB")
        # 过大的画面先缩到长边 1600，识别更快也更稳（不改变构图）
        if max(im.size) > 1600:
            k = 1600 / max(im.size)
            im = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
        arr = np.asarray(im)
        h, w = arr.shape[:2]
        # 手机实时取景拍摊开的书页也会卷曲：同一套曲面展平按帧处理，
        # 只在多行同向明显弯曲时生效，平整画面 0.1 秒内原样跳过；
        # 展平不改变画面尺寸，取景方向提示与增量文字逻辑完全不变。
        try:
            import moxiang_page_dewarp as DEW
            flat = DEW.dewarp_page(arr)
            if flat is not None:
                arr = flat
        except Exception:
            pass
        try:
            # 同一个 ONNX Runtime 会话不能被两个线程同时推理：PDF 逐页后台
            # 线程与实时取景 /frame 并发时会段错误，推理全程用引擎锁串行。
            with self._engine_lock:
                res = core.run_ocr(eng, arr)
        except Exception as e:
            return [], [], w, h, 0.0, "识别出错：%s" % str(e)[:100]
        lines = core._ocr_result_to_lines(res, score_threshold=0.5)
        scores = []
        for it in res:
            try:
                scores.append(float(it[2]))
            except Exception:
                pass
        score = sum(scores) / len(scores) if scores else 0.0
        try:
            lines = core._drop_margin_fragments(lines, w)
        except Exception:
            pass
        try:
            ordered = core._order_image_ocr_lines(lines, w)
        except Exception:
            ordered = [l[4] for l in sorted(lines, key=lambda L: (L[1], L[0]))]
        return ordered, lines, w, h, score, ""

    def ocr_frame_text(self, data: bytes):
        """把一张页面图像识别成全文；不写正文、不做帧去重（供 PDF 逐页用）。

        返回 (frame_text, error)。PDF 每一页都是独立新内容，不能套用连续
        取景的增量去重，否则相邻页重复的句子会被误杀。
        """
        ordered, _lines, _w, _h, _score, err = self._ocr_lines(data)
        if err:
            return "", err
        return "\n".join(str(x).strip() for x in ordered if str(x).strip()), ""

    def append_page_text(self, text):
        """PDF 逐页识别：整页全文追加到正文与导出基线，不走帧去重。

        网页「编辑文字」保存（set_text）后，后续页仍只追加到末尾，
        不会覆盖用户改过的错字；识别中导出只复用已完成页。
        """
        t = str(text or "").strip()
        if not t:
            return 0
        with self._lock:
            self._appended = (self._appended + ("\n" if self._appended else "") + t)
            self._export_all = (self._export_all + ("\n" if self._export_all else "") + t)
            self.words += len(t)
        return len(t)

    def _normalize_scheme(self, src):
        """只认白名单键；缺省沿用软件默认方案，杜绝未知选项串入。"""
        out = dict(SCHEME_DEFAULTS)
        if isinstance(src, dict):
            for k in SCHEME_DEFAULTS:
                if k not in src:
                    continue
                v = src[k]
                out[k] = (v if isinstance(v, bool)
                          else str(v).strip().lower() in ("1", "true", "on", "yes"))
        return out

    def _apply_scheme_text(self, text):
        """按当前方案校对一帧文字；不改 core.TEXT_FIX 全局态，避免与转换链路串扰。"""
        t = str(text or "")
        if not t:
            return ""
        o = dict(self._scheme)
        try:
            import moxiang_lexicon as LX
            if o.get("lex_fix"):
                t, _n, _ = LX.context_repair(t)
            # 与转换工坊一致：繁体书回转总是执行，简体书零改动。
            t, _n2, _ = LX.restore_traditional(t)
        except Exception:
            pass
        if o.get("deep_fix"):
            try:
                import moxiang_csc
                if moxiang_csc.available():
                    t2, _n3, _ = moxiang_csc.correct(t, use_dml=bool(self.gpu_getter()))
                    if t2:
                        t = t2
            except Exception:
                pass
        return t

    def _cache_frame(self, data):
        """只缓存「确实产生新增文字」的帧原图，避免实时取景每 700ms 一帧撑爆磁盘。

        目录位于 live_ocr_dir 下，重启应用 / 下次打开随其它中转缓存一起清除。
        """
        d = self._frame_cache_dir
        if d is None:
            return
        try:
            d.mkdir(parents=True, exist_ok=True)
            with self._cache_lock:
                p = d / ("%06d.jpg" % (len(self._frame_cache) + 1))
                p.write_bytes(data)
                self._frame_cache.append(str(p))
        except Exception:
            pass

    def set_scheme(self, req):
        """切换识别方案：清空旧文字与去重基线，用缓存原图按新方案从头重跑。"""
        opts = self._normalize_scheme((req or {}).get("opts"))
        with self._lock:
            if opts == self._scheme:
                return {"ok": True, "changed": False, "scheme": dict(opts)}
            self._scheme = dict(opts)
            self._appended = ""
            self._export_all = ""
            self.words = 0
            frames = list(self._frame_cache)
            self._rescan = {"running": True, "items": [], "done": 0,
                            "total": len(frames), "finished": False}
        threading.Thread(target=self._rescan_run, args=(frames, dict(opts)),
                         name="MoxiangSchemeRescan", daemon=True).start()
        return {"ok": True, "changed": True, "total": len(frames),
                "scheme": dict(opts)}

    def scheme_status(self, since=0):
        """网页轮询：按识别速度逐条取走新文字，不中断、可编辑、可导出。"""
        try:
            n = max(0, int(since or 0))
        except Exception:
            n = 0
        with self._lock:
            r = dict(self._rescan)
            items = list(r.get("items") or [])[n:]
            return {"ok": True, "items": items, "since": n,
                    "next": n + len(items), "total": r.get("total", 0),
                    "done": r.get("done", 0), "running": bool(r.get("running")),
                    "finished": bool(r.get("finished")),
                    "scheme": dict(self._scheme)}

    def _rescan_run(self, frames, opts):
        """按新方案用缓存原图从头逐帧重识别；整批完成后再做跨页过滤。"""
        texts = []
        for p in frames:
            try:
                data = Path(p).read_bytes()
            except Exception:
                continue
            ordered, _lines, _w, _h, _score, err = self._ocr_lines(data)
            if err:
                continue
            t = self._apply_scheme_text(
                "\n".join(str(x).strip() for x in ordered if str(x).strip()))
            if not t:
                continue
            texts.append(t)
            with self._lock:
                self._appended = (self._appended + ("\n" if self._appended else "") + t)
                self._export_all = (self._export_all + ("\n" if self._export_all else "") + t)
                self.words += len(t)
                self._rescan["items"].append({"text": t, "chars": len(t)})
                self._rescan["done"] += 1
        # 广告水印过滤 / ABBYY 文档结构分析是跨页整书统计，整批齐了才做一次，
        # 并把最终全文回写，网页端收到 reset 指令后替换文字区。
        if texts and (opts.get("ad_filter") or opts.get("abbyy")):
            try:
                import moxiang_core as core
                pages = core.filter_repeated_watermarks(
                    texts, abbyy=bool(opts.get("abbyy")),
                    ad_enabled=bool(opts.get("ad_filter")))[0]
                final = "\n".join(str(x) for x in pages if str(x).strip())
                with self._lock:
                    self._appended = final
                    self._export_all = final
                    self.words = len(final)
                    self._rescan["items"].append({"reset": final})
            except Exception:
                pass
        with self._lock:
            self._rescan["running"] = False
            self._rescan["finished"] = True

    def process_frame(self, data: bytes, opts=None):
        """识别一帧画面，返回提示与新增文字，并通过 notify 通知主线程。

        网页每帧都带上当前方案；方案与会话不一致时拒绝追加，防止不同方案
        的文字混进同一批结果（用户 2026-12-24 明确要求）。
        """
        if opts is not None:
            want = self._normalize_scheme(opts)
            with self._lock:
                if want != self._scheme:
                    return {"ok": False, "error": "识别方案已变更，请清空后重新识别",
                            "scheme_changed": True}
        ordered, lines, w, h, score, err = self._ocr_lines(data)
        if err:
            return {"ok": False, "error": err}
        frame_text = self._apply_scheme_text(
            "\n".join(str(x).strip() for x in ordered if str(x).strip()))
        hint, aligned = guide(lines, w, h, score)
        added = self._compute_added(frame_text)
        if added:
            self._cache_frame(data)
            with self._lock:
                self._appended = (self._appended + ("\n" if self._appended else "")
                                  + added)
                self._export_all = (self._export_all + ("\n" if self._export_all else "")
                                    + added)
                self.words += len(added)
        # 同一提示至少间隔 1.2 秒才重复返回，手机端也按此播报
        now = time.monotonic()
        if hint == self._last_hint and now - self._last_hint_at < 1.2:
            speak_hint = ""
        else:
            speak_hint = hint
            self._last_hint, self._last_hint_at = hint, now
        with self._lock:
            self.frames += 1
        out = {"ok": True, "hint": speak_hint, "aligned": aligned,
               "text": frame_text, "added": added,
               "total": self.words, "frames": self.frames}
        if added or speak_hint:
            with self._lock:
                self._pending.append(out)
            if self.notify:
                try:
                    self.notify()
                except Exception:
                    pass
        return out

    # ---- 连接状态 ----
    def mark_connected(self):
        """手机浏览器成功打开页面时调用：幂等，只回调一次。"""
        first = False
        with self._lock:
            if not self.connected:
                self.connected = True
                first = True
        if first and self.on_connect:
            try:
                self.on_connect()
            except Exception:
                pass

    # ---- 供主线程调用 ----
    def drain(self):
        with self._lock:
            out, self._pending = self._pending, []
        return out

    def stats(self):
        with self._lock:
            return {"frames": self.frames, "words": self.words,
                    "dedup": self.dedup,
                    "pending": len(self._pending), "engine_error": self._engine_error}

    def appended_text(self):
        with self._lock:
            return self._appended

    def set_text(self, req):
        """网页端「编辑文字」保存：以网页上编辑后的全文为准回写服务端。

        ``_appended`` 同时是 ``incremental()`` 的去重基线，回写后已完成
        的文字不会被重复送入电脑；后续帧只把新增部分追加到末尾，用户
        改过的错字不会被覆盖。``_export_all`` 同步更新，保证「导出全部」
        与网页上编辑后的文字一致。识别队列不受影响，继续跑未完成的照片。
        """
        text = str((req or {}).get("text", "") or "")
        with self._lock:
            self._appended = text
            self._export_all = text
            self.words = len(text)
        return {"ok": True, "chars": len(text)}

    def clear_text(self):
        with self._lock:
            self._appended = ""
            self._export_all = ""
            self.words = 0

    def reset_dedup(self):
        """拍照/相册选图时调用：只清空去重历史，正文与统计保持不变。"""
        with self._lock:
            self._appended = ""

    def set_export_folder(self, folder):
        """由桌面引导窗口注入导出结果目录；帧原图缓存放同一中转目录内，
        重启应用 / 下次打开时随其它缓存一起被启动清理清掉。"""
        self._export_folder = Path(folder) if folder else None
        self._frame_cache_dir = (self._export_folder / "帧缓存"
                                 if self._export_folder else None)

    def export_text(self, req):
        """把已追加的识别文字导出成书，返回可直接下载的结果列表。

        only=True 只导出「本次拍/选」的文字（reset_dedup 以来的 _appended）；
        only=False 导出会话内全部追加文字（_export_all）。全程复用阅读器
        内核 core.export_text_to，格式与阅读器「导出为」完全一致。
        """
        fmt = str((req or {}).get("fmt", "txt") or "txt").lower()
        only = bool((req or {}).get("only", False))
        # 网页在识别过程中点导出时带回队列里「未开始 / 未完成」的照片数：
        # 导出只复用已完成的结果，后台队列不中断，新文字随后自动追加。
        try:
            pending = max(0, int((req or {}).get("pending", 0) or 0))
        except Exception:
            pending = 0
        with self._lock:
            src = self._appended if only else self._export_all
            text = str(src or "")
            folder = self._export_folder
        if not text.strip():
            return {"ok": True, "no_text": True, "chars": 0, "results": [],
                    "pending": pending, "running": bool(pending),
                    "msg": ("还没有可识别文字，未生成空文档。可先在手机上"
                            "直接保存原图，或拍一张带文字的照片再导出。")}
        import moxiang_core as core
        if fmt not in core.OUTPUT_KEYS:
            return {"ok": False, "error": "不支持的输出格式：%s" % fmt}
        base = folder or (Path(os.environ.get("TEMP", ".")) / "墨香识别文字导出")
        try:
            base = Path(base)
            base.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return {"ok": False, "error": "无法创建导出目录：%s" % str(e)[:120]}
        ext = core.OUTPUT_EXT.get(fmt) or ".txt"
        # 规范名，不带时间戳/批次号；仅重名时加后缀区分。
        stem = "识别文字" + ext
        out = base / stem
        k = 1
        while out.exists():
            out = base / ("识别文字_%d%s" % (k, ext))
            k += 1
        try:
            path, err = core.export_text_to(text, out, fmt)
        except Exception as e:
            try:
                from moxiang_lan_server import _export_reason
                reason = _export_reason(e, "格式写出（%s）" % fmt)
            except Exception:
                reason = ("导出未完成：格式写出环节出现问题，未生成文件；"
                          "可换一种格式重试，电脑上已记录详细信息。")
            return {"ok": False, "error": reason}
        if err or not path or not Path(path).is_file():
            return {"ok": False, "error": err or "导出未生成文件"}
        p = Path(path)
        tok = secrets.token_hex(12)
        with self._lock:
            self._tokens[tok] = str(p)
        return {"ok": True, "chars": len(text),
                "pending": pending, "running": bool(pending),
                "results": [{"name": p.name, "size": p.stat().st_size, "token": tok}]}

    def download(self, handler, token):
        """一次性令牌映射真实路径下载，带 Content-Disposition 供手机存文件。"""
        with self._lock:
            path = self._tokens.get(token)
        if not path or not Path(path).is_file():
            handler._json({"error": "下载链接已失效，请重新导出"}, 404)
            return
        serve_download(handler, path)

    def _make(self, port, tls=False):
        for p in range(port, port + PORT_TRIES):
            try:
                httpd = ThreadingHTTPServer(("0.0.0.0", p), _Handler)
                httpd.daemon_threads = True
                httpd.lan_code = self.code
                httpd.live = self
                httpd.is_tls = tls
                if tls:
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    ctx.load_cert_chain(str(self.cert), str(self.key))
                    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
                t = threading.Thread(target=httpd.serve_forever,
                                     kwargs={"poll_interval": 0.3},
                                     name="MoxiangLiveOCR%s" % ("TLS" if tls else ""),
                                     daemon=True)
                t.start()
                self._servers.append(httpd)
                self._threads.append(t)
                return p
            except OSError:
                continue
            except Exception as e:
                self.error = "启动服务失败：%s" % str(e)[:120]
                return None
        return None

    def start(self):
        self.ip = local_ipv4()
        # Safari 严格校验证书：改用本地根 CA 签发的短期叶证书 + 证书链，
        # 手机信任根证书一次后不再反复弹「非私人连接」。按当前 IP 缓存。
        try:
            import moxiang_tls_cert
            _dyn = moxiang_tls_cert.ensure_lan_cert(self.ip, key_pem=self.key)
            if _dyn and Path(_dyn).is_file():
                self.cert = Path(_dyn)
        except Exception:
            pass  # 异常回退内置静态证书，绝不阻断启动
        p = self._make(self.port, tls=False)
        if p is None:
            self.error = self.error or "端口被占用，无法启动服务"
            return {"ok": False, "error": self.error}
        self.port = p
        if self.cert.is_file() and self.key.is_file():
            q = self._make(self.tls_port, tls=True)
            self.tls_ok = q is not None
            if q:
                self.tls_port = q
        return {"ok": True, "ip": self.ip, "port": self.port,
                "tls_port": self.tls_port if self.tls_ok else 0,
                "code": self.code, "url": self.url(),
                "tls_url": self.tls_url(), "tls": self.tls_ok}

    def url(self):
        return "http://%s:%d/?k=%s" % (self.ip, self.port, self.code)

    def tls_url(self):
        if not self.tls_ok:
            return ""
        return "https://%s:%d/?k=%s" % (self.ip, self.tls_port, self.code)

    def best_url(self):
        return self.tls_url() or self.url()

    def stop(self):
        for s in self._servers:
            try:
                s.shutdown()
                s.server_close()
            except Exception:
                pass
        self._servers, self._threads = [], []

    @property
    def running(self):
        return bool(self._servers)


def qrcode_bmp(text: str, path: Path, box=260):
    """生成二维码 BMP（复用工坊局域网模块里的 OpenCV 编码器）。"""
    try:
        import moxiang_lan_server as lan
        return lan.qrcode_bmp(text, path, box)
    except Exception:
        import cv2
        import numpy as np
        from PIL import Image
        enc = cv2.QRCodeEncoder_create()
        img = enc.encode(text)
        im = Image.fromarray(np.asarray(img)).convert("L").resize((box, box))
        im.save(str(path), "BMP")
        return str(path)
