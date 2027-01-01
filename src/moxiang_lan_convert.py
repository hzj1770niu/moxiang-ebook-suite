# -*- coding: utf-8 -*-
"""墨香 · 手机传文件局域网转换服务。

手机（安卓 Chrome / iPhone Safari）用浏览器打开电脑的局域网地址，从「文件」
APP 里挑任意本软件支持的格式（PDF / EPUB / TXT / Word / 图片等）上传；在网页
上选输出格式、选「逐文件导出」或「合并成一本」，点一下立即在电脑后台转换，
完成后页面给出下载链接，手机点链接把成品存回「文件」APP。全程不用装 APP、
不用守在电脑旁，安卓与苹果浏览器都可用。

设计要点：
  · 只用 Python 标准库 http.server，与照片上传(8765)、实时识别(8766/8767)
    使用独立端口 8768 起，互不干扰；配对码校验、单文件大小上限、按扩展名
    校验真实支持的格式，只监听局域网，不映射公网。
  · 转换走转换工坊内核 moxiang_core.convert / moxiang_merge.merge_books，
    后台单线程队列串行执行，网页轮询进度；不跨线程碰 Win32 控件。
  · 下载用一次性令牌映射真实路径，杜绝目录穿越；带 Content-Disposition，
    iPhone Safari / 安卓 Chrome 点了直接存文件。
"""
from __future__ import annotations

import moxiang_net_common as _net
from moxiang_net_common import _DOWNLOAD_MIME, _enhance_reset_js, download_mime, esc_html  # noqa: F401
import moxiang_diag as _diag
import hashlib
import io
import json
import os
import queue
import re
import secrets
import threading
import time
import traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote, quote

import moxiang_core as core
import moxiang_web_read as webread
import moxiang_task_status as task_status

DEFAULT_PORT = 8768
PORT_TRIES = 12
MAX_UPLOAD = 512 * 1024 * 1024        # 单文件上限 512MB（扫描 PDF 可能较大）

# 网页端阅读字体设置与电脑版共用同一份阅读器设置（settings.json）。
# font_size 是半点（24 = 12 磅），网页按 1pt = 4/3px 换算；行距与字体名
# 是网页端专有键，电脑端设置页以完整设置为底本保存，不会把它们写丢。
_WEB_FONT_FACES = {
    "system": '-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif',
    "song": '"SimSun","Songti SC","Noto Serif CJK SC",serif',
    "hei": '"SimHei","Heiti SC","Microsoft YaHei",sans-serif',
    "kai": '"KaiTi","Kaiti SC","STKaiti",serif',
    "mono": '"Consolas","Courier New",monospace',
}


def reader_font_values():
    """返回网页阅读页初始字体：字号 px、行距、CSS 字体族、磅值、字体键。"""
    s = {}
    try:
        import moxiang_reader_data as rd
        s = rd.load_settings() or {}
    except Exception:
        s = {}
    try:
        pt = max(6, min(24, int(round(float(s.get("font_size", 24)) / 2.0))))
    except Exception:
        pt = 12
    try:
        lh = max(1.4, min(2.6, float(s.get("web_line_height", 1.9))))
    except Exception:
        lh = 1.9
    face = str(s.get("web_font_face", "system"))
    if face not in _WEB_FONT_FACES:
        face = "system"
    return {"px": int(round(pt * 4.0 / 3.0)), "lh": round(lh, 2),
            "css": _WEB_FONT_FACES[face], "pt": pt, "face": face}


def set_reader_font(pt, lh=None, face=None):
    """网页端改字号 / 行距 / 字体：写回电脑版阅读器设置，两端立即一致。"""
    import moxiang_reader_data as rd
    s = dict(rd.load_settings() or {})
    pt = max(6, min(24, int(pt)))
    s["font_size"] = pt * 2
    if lh is not None:
        s["web_line_height"] = round(max(1.4, min(2.6, float(lh))), 2)
    if face is not None:
        if str(face) not in _WEB_FONT_FACES:
            raise ValueError("不支持的字体")
        s["web_font_face"] = str(face)
    rd.save_settings(s)
    return reader_font_values()


# 全局转换进度小窗：任务运行中持续显示进度，完成后保留一段时间供下载；
# 超时后小窗自动消失，没有任务时页面上不出现任何小窗。
TASK_WINDOW_TTL = 20 * 60

# 复用照片服务里的配对码 / 二维码 / 局域网 IP 实现，保持两端一致。
from moxiang_lan_server import (local_ipv4, make_code, qrcode_bmp,  # noqa: F401
                                safe_name, remote_shutdown, cancel_shutdown)

# 网页文件选择框 accept 串与服务端校验同源，新增格式只改 core.INPUT_EXTS。
_ACCEPT = ",".join(core.INPUT_EXTS + (".docx", ".wps"))
_ALLOWED = tuple(e.lower() for e in set(core.INPUT_EXTS) | {".docx", ".wps"})

# 网页版「原图 / 预览图」：与电脑端图片输入同源，只读打开用户磁盘上的图片，
# 绝不写/删/改名。浏览器能直接显示的格式按原字节返回（不重编码、不丢画质），
# HEIC/TIFF 等浏览器看不了的格式统一转成高质量 JPEG。
_IMAGE_VIEW_EXTS = tuple(e.lower() for e in getattr(core, "IMAGE_INPUT_EXTS", ()))
_BROWSER_IMAGE_MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}
_THUMB_CACHE = OrderedDict()
_THUMB_CACHE_MAX = 96


def is_image_file(path):
    """只读判断是否为可显示的图片文件（按扩展名 + 文件存在）。"""
    try:
        p = Path(str(path or ""))
        return p.suffix.lower() in _IMAGE_VIEW_EXTS and p.is_file()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 手机端「多选/全选图片 → 按数字升序逐张追加识别」
# 与电脑端 Ctrl+O 多选图片同一套口径：core.image_number_sorted 排序、
# core.read_image 用现有/预设 OCR 引擎逐张识别，识别完一张就追加一张文字。
# 只读打开磁盘图片，绝不写/删/改名；结果只存在内存里供页面轮询。
# ---------------------------------------------------------------------------
_BATCH_OCR = {}
_BATCH_OCR_LOCK = threading.Lock()
_BATCH_OCR_MAX = 8          # 最多保留 8 批，避免长时间运行内存堆积


def batch_ocr_start(paths):
    """启动一批逐张识别，返回 (会话 id, 图片总数, 错误信息)。"""
    imgs = [str(p) for p in (paths or []) if is_image_file(p)]
    imgs = core.image_number_sorted(imgs)
    if not imgs:
        return "", 0, "没有可识别的图片（请在选择模式里勾选或全选图片）"
    jid = secrets.token_hex(8)
    sess = {"id": jid, "total": len(imgs), "items": [], "running": True,
            "error": "", "started": time.time()}
    with _BATCH_OCR_LOCK:
        # 只保留最近的若干批，旧的直接丢弃（页面已拿到结果的批次无需保留）
        if len(_BATCH_OCR) >= _BATCH_OCR_MAX:
            for k in sorted(_BATCH_OCR,
                            key=lambda x: _BATCH_OCR[x].get("started", 0))[
                                :len(_BATCH_OCR) - _BATCH_OCR_MAX + 1]:
                _BATCH_OCR.pop(k, None)
        _BATCH_OCR[jid] = sess

    def run():
        eng = None
        try:
            loaded = core.load_ocr_engine()
            eng = loaded[0] if isinstance(loaded, tuple) else loaded
        except Exception as e:
            sess["error"] = "识别引擎加载失败：%s" % str(e)[:100]
        for p in imgs:
            if not sess["running"]:
                break
            text, err = "", ""
            try:
                text, err = core.read_image(p, ocr_engine=eng)
            except Exception as e:
                err = str(e)[:100]
            with _BATCH_OCR_LOCK:
                sess["items"].append({"name": Path(p).name,
                                      "text": text or "", "error": err or ""})
        with _BATCH_OCR_LOCK:
            sess["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return jid, len(imgs), ""


def batch_ocr_status(jid, since=0):
    """返回批次进度；since 用于前端只取新增的识别结果（逐张追加）。"""
    with _BATCH_OCR_LOCK:
        s = _BATCH_OCR.get(str(jid or ""))
        if not s:
            return {"ok": False, "error": "批次不存在或已过期"}
        items = [dict(x) for x in s["items"][int(since):]]
        return {"ok": True, "id": s["id"], "total": s["total"],
                "done": len(s["items"]), "running": s["running"],
                "error": s["error"], "items": items}


def batch_ocr_text(jid):
    """合并这一批已识别的文字，供手机下载/继续处理。"""
    with _BATCH_OCR_LOCK:
        s = _BATCH_OCR.get(str(jid or ""))
        if not s:
            return ""
        return "\n\n".join(x["text"] for x in s["items"] if x["text"])


def source_image_bytes(path, thumb=False):
    """只读返回磁盘图片的 (字节, MIME)；失败返回 (None, "")。

    thumb=True：最长边 360 的 JPEG 小预览，供文件浏览时「经过即看到预览图」；
    thumb=False：完整原图，供点开后显示。缩略图按 (路径, mtime, 大小) 缓存，
    避免读屏/鼠标逐行经过时反复解码同一张大图。
    """
    try:
        p = Path(str(path or ""))
        ext = p.suffix.lower()
        if ext not in _IMAGE_VIEW_EXTS or not p.is_file():
            return None, ""
        if not thumb and ext in _BROWSER_IMAGE_MIME:
            return p.read_bytes(), _BROWSER_IMAGE_MIME[ext]
        st = p.stat()
        key = (str(p), int(st.st_mtime_ns), int(st.st_size), bool(thumb))
        if thumb:
            hit = _THUMB_CACHE.get(key)
            if hit is not None:
                _THUMB_CACHE.move_to_end(key)
                return hit, "image/jpeg"
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:227")
        im = Image.open(str(p))
        try:
            im = ImageOps.exif_transpose(im)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:232")
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        limit = 360 if thumb else 3600
        w, h = im.size
        if max(w, h) > limit:
            k = float(limit) / max(w, h)
            im = im.resize((max(1, int(w * k)), max(1, int(h * k))),
                           Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82 if thumb else 92)
        body = buf.getvalue()
        if thumb:
            _THUMB_CACHE[key] = body
            while len(_THUMB_CACHE) > _THUMB_CACHE_MAX:
                _THUMB_CACHE.popitem(last=False)
        return body, "image/jpeg"
    except Exception:
        return None, ""

# 下载响应的真实 MIME。统一返回 application/octet-stream 时，Chrome 会把文件
# 标成「不常见内容」（DOWNLOAD_DANGER_TYPE_UNCOMMON_CONTENT），弹出「继续/取消」
# 且反复确认都落不了盘；Safari 也会在预览与下载之间来回跳。按扩展名给准确类型。
# 网页端「开始转换」之前可勾选的增强型识别/导出选项。与转换工坊「选项」
# 对话框（moxiang_gui_dialogs.OptionsDialog）及 moxiang_queue.DEFAULT_SETTINGS
# 一一对应：键、显示文案、默认值都保持一致。勾一个执行一个，可多选叠加；
# GPU 加速已强制开启，不作为勾选项。网关首页使用同一份清单的镜像常量，
# 由回归脚本断言两处一致。
ENHANCE_OPTIONS = (
    ("lex_fix", "词库纠错（推荐）", True),
    ("deep_fix", "深度校对", False),
    ("keep_layout", "保留原排版", False),
    ("ad_filter", "广告与水印过滤", False),
    ("abbyy", "ABBYY 文档结构分析", False),
    ("figure_text", "识别插图上的文字并放入正文", False),
)
ENHANCE_DEFAULTS = {k: bool(d) for k, _t, d in ENHANCE_OPTIONS}

# 复选框组自带样式，三处入口共用；fieldset/legend + label 包裹原生 checkbox，
# 读屏可直接播报名称与「已勾选/未勾选」，不额外插入 aria-live 造成刷屏。
_ENHANCE_CSS = ("<style>"
                ".mxopts{border:1px solid #dfe3ea;border-radius:10px;padding:8px 10px 10px;"
                "margin:10px 0;font-size:14px;text-align:left}"
                ".mxopts legend{padding:0 4px;color:#5c6270;font-size:13px}"
                ".mxopt{display:flex;align-items:center;gap:8px;padding:5px 0;line-height:1.45}"
                ".mxopt input{width:20px;height:20px;flex:none}"
                ".acts .mxopts{flex:1 1 100%;margin:0 0 6px}"
                "</style>")


def parse_enhance_opts(req):
    """解析网页提交的增强型开关：只认白名单，缺省沿用软件里的默认值。

    网页勾选只对本次转换生效，不写回 GUI 的 settings.json，避免手机端一次
    勾选把电脑上的默认设置改掉。旧客户端不带 opts 时结果与以前完全一致。
    """
    src = (req or {}).get("opts") if isinstance(req, dict) else None
    if not isinstance(src, dict):
        src = req if isinstance(req, dict) else {}
    out = dict(ENHANCE_DEFAULTS)
    for k, _t, _d in ENHANCE_OPTIONS:
        if k not in src:
            continue
        v = src[k]
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v.strip().lower() in ("1", "true", "on", "yes")
        else:
            out[k] = bool(v)
    return out


def enhance_checkboxes(id_prefix):
    """生成三处转换入口共用的复选框组 HTML。"""
    rows = []
    for k, t, d in ENHANCE_OPTIONS:
        rows.append('<label class="mxopt"><input type="checkbox" data-opt="%s" '
                    'id="%s_%s" autocomplete="off" data-def="%s"%s> %s</label>'
                    % (k, id_prefix, k, "1" if d else "0",
                       " checked" if d else "", esc_html(t)))
    fid = id_prefix + "_opts"
    return (_ENHANCE_CSS + '<fieldset class="mxopts" id="%s" autocomplete="off">'
            '<legend>增强型识别与导出选项</legend>%s'
            '</fieldset>' % (fid, "".join(rows)) + _enhance_reset_js(fid))


def friendly_export_error(e, stage="写出结果"):
    """把导出异常翻译成中文可读原因：说清哪一步、哪一类问题，不抛英文异常。

    分类口径按用户要求：模板渲染 / 图片占位 / 样式映射 / 编码 / 第三方库限制，
    另外补充识别引擎、格式转换、文件权限三类常见环节，便于定位。
    """
    s = str(e or "").lower()
    if "no module named" in s or "importerror" in s or "modulenotfound" in s:
        kind = "第三方库限制（缺少运行库）"
    elif "encoding" in s or "codec" in s or "gbk" in s or "utf-" in s or "编码" in str(e or ""):
        kind = "编码"
    elif "picture" in s or "image" in s or "插图" in str(e or ""):
        kind = "图片占位"
    elif "style" in s or "样式" in str(e or ""):
        kind = "样式映射"
    elif "template" in s or "tpl" in s or "模板" in str(e or ""):
        kind = "模板渲染"
    elif "calibre" in s:
        kind = "格式转换（内置转换工具）"
    elif "permission" in s or "denied" in s or "占用" in str(e or ""):
        kind = "文件权限或占用"
    elif "ocr" in s or "onnx" in s or "识别" in str(e or ""):
        kind = "文字识别引擎"
    else:
        kind = "写出结果"
    return ("导出未完成：%s环节出现%s问题，文件没有生成。"
            "可换一种格式重试；电脑上已记录详细信息。" % (stage, kind))


def image_has_text(path):
    """只读预检：图片里是否有可识别文字。异常时保守当作「没有」。"""
    try:
        txt, _err = core.read_image(str(path))
        return bool(txt and txt.strip())
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 网页
# ---------------------------------------------------------------------------
# 网页版图片预览：文件浏览时「经过即看到预览图」，点开是完整原图。
# 两个浏览页（首页内嵌浏览器、独立文件浏览页）共用同一份样式与脚本，
# 用 __PV_CSS__ / __PV_JS__ 占位符分别注入，避免两份逻辑走样。
PV_CSS = r"""
.mxthumb{flex:none;width:44px;height:44px;object-fit:cover;border-radius:6px;border:1px solid #dfe3ea;background:#fff}
.mxpv{margin:10px 0;padding:10px;border:1px solid #dfe3ea;border-radius:10px;background:#fff}
.mxpv.hide{display:none!important}
.mxpvbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.mxpvname{flex:1;min-width:0;word-break:break-all;font-size:14px;color:#1b1b1f}
.mxpvbtn{padding:9px 10px;border-radius:9px;border:1px solid #c9ced8;background:#f0f5fc;color:#0b63c5;font-size:14px;cursor:pointer}
.mxpvimg{display:block;max-width:100%;max-height:320px;height:auto;margin:0 auto;border-radius:8px}
.mxpv.cssfull{position:fixed;left:0;top:0;right:0;bottom:0;z-index:99;margin:0;border-radius:0;background:#000;display:flex!important;flex-direction:column;justify-content:center;padding:0}
.mxpv.cssfull .mxpvbar,.mxpv:fullscreen .mxpvbar{padding:8px;background:#000;justify-content:center}
.mxpv.cssfull .mxpvname,.mxpv:fullscreen .mxpvname{color:#fff;text-align:center;flex:0 1 auto}
.mxpv.cssfull .mxpvimg,.mxpv:fullscreen .mxpvimg{max-height:calc(100vh - 70px);max-width:100vw;object-fit:contain;border-radius:0}
.mxpv:fullscreen{background:#000;display:flex!important;flex-direction:column;justify-content:center;padding:0}
"""

PV_JS = r"""
// ---- 图片预览：焦点/鼠标/触摸经过图片文件即显示预览图，不必点开 ----
var mxPv=document.getElementById('mxPv'), mxPvImg=document.getElementById('mxPvImg'),
    mxPvName=document.getElementById('mxPvName'), mxPvFull=document.getElementById('mxPvFull'),
    mxPvBig=document.getElementById('mxPvBig'),
    mxPvList=document.getElementById('brList'),
    mxPvPath='', mxPvCssFull=false, mxPvLast='';
function mxIsImg(n){return /\.(png|jpg|jpeg|jpe|jfif|bmp|gif|tif|tiff|webp|ico|cur|avif|heic|heif)$/i.test(String(n||''));}
function mxPvUrl(p,thumb){return (thumb?'/browse_thumb?p=':'/browse_image?p=')+encodeURIComponent(p)+'&k='+encodeURIComponent(CODE);}
function mxPvSay(s){try{say(s);}catch(e){}}
function mxPvAnnounce(s){if(s===mxPvLast)return;mxPvLast=s;mxPvSay(s);}
function mxPvShow(p,name){
  if(!p||!mxIsImg(name)||!mxPv)return;
  if(mxPvPath===p&&!mxPv.classList.contains('hide'))return;
  mxPvPath=p;
  mxPvImg.src=mxPvUrl(p,true);
  mxPvImg.alt=name+' 的预览图';
  mxPvName.textContent='预览：'+name;
  mxPv.setAttribute('aria-label','图片预览：'+name);
  mxPv.classList.remove('hide');
}
function mxPvIsFull(){return !!(document.fullscreenElement||document.webkitFullscreenElement)||mxPvCssFull;}
function mxPvSyncBtn(){if(!mxPvFull)return;var on=mxPvIsFull();
  mxPvFull.textContent=on?'退出全屏':'全屏显示预览图';
  mxPvFull.setAttribute('aria-label',on?'退出全屏':'全屏显示预览图');}
function mxPvCss(){mxPvCssFull=true;mxPv.classList.add('cssfull');mxPvSyncBtn();mxPvAnnounce('已全屏');}
function mxPvExit(){
  if(document.fullscreenElement||document.webkitFullscreenElement){
    try{(document.exitFullscreen||document.webkitExitFullscreen).call(document);}catch(e){}
  }
  mxPvCssFull=false;mxPv.classList.remove('cssfull');mxPvSyncBtn();mxPvAnnounce('已退出全屏');
}
function mxPvToggleFull(){
  if(!mxPv||mxPv.classList.contains('hide'))return;
  if(mxPvIsFull()){mxPvExit();return;}
  var req=mxPv.requestFullscreen||mxPv.webkitRequestFullscreen;
  if(req){
    try{var r=req.call(mxPv);
      if(r&&r.then)r.then(function(){mxPvSyncBtn();mxPvAnnounce('已全屏');},function(){mxPvCss();});
      else{mxPvSyncBtn();mxPvAnnounce('已全屏');}
      return;}catch(e){}
  }
  mxPvCss();
}
// 点开就是完整原图 + OCR 识别文字：与列表里点文件名走同一条阅读页链路。
function mxPvShowBig(){
  if(!mxPvPath)return;
  var n=String(mxPvName.textContent||'').replace(/^预览：/,'');
  mxPvAnnounce('正在打开 '+n+'，显示完整原图并识别文字');
  location.href='/read?p='+encodeURIComponent(mxPvPath)+'&k='+encodeURIComponent(CODE);
}
// 进入含图片的目录即自动显示第一张预览图，不必点开、也不必有焦点动作。
function mxPvAutoFirst(){
  if(!mxPvList||!mxPv)return;
  var rows=mxPvList.querySelectorAll('.brrow,.row');
  for(var i=0;i<rows.length;i++){
    var r=rows[i];
    if(r.dataset.img==='1'&&r.dataset.p){
      mxPvShow(r.dataset.p,r.dataset.nm||'');
      return;
    }
  }
}
if(document.addEventListener){
  document.addEventListener('fullscreenchange',function(){
    if(document.fullscreenElement||document.webkitFullscreenElement){mxPvSyncBtn();mxPvAnnounce('已全屏');}
    else{mxPvCssFull=false;mxPv.classList.remove('cssfull');mxPvSyncBtn();mxPvAnnounce('已退出全屏');}
  });
  document.addEventListener('keydown',function(e){
    if(!mxPv||mxPv.classList.contains('hide'))return;
    // F11 常被浏览器自身占用，Ctrl+Alt+F 是网页端可靠的备用全屏快捷键。
    if(e.key==='F11'||((e.key==='f'||e.key==='F')&&e.ctrlKey&&e.altKey)){
      e.preventDefault();mxPvToggleFull();return;}
    if(e.key==='Escape'&&mxPvCssFull){e.preventDefault();mxPvExit();}
  });
}
if(mxPvFull)mxPvFull.addEventListener('click',mxPvToggleFull);
if(mxPvBig)mxPvBig.addEventListener('click',mxPvShowBig);
function mxRowOf(node){
  while(node&&node!==document){
    if(node.classList&&(node.classList.contains('brrow')||node.classList.contains('row')))return node;
    node=node.parentNode;
  }
  return null;
}
function mxPvHover(e){
  var r=mxRowOf(e.target);
  if(!r||r.dataset.dir==='1'||r.dataset.img!=='1')return;
  mxPvShow(r.dataset.p,r.dataset.nm||'');
}
if(mxPvList){
  mxPvList.addEventListener('focusin',mxPvHover);
  mxPvList.addEventListener('mouseover',mxPvHover);
  mxPvList.addEventListener('pointerover',mxPvHover);
  mxPvList.addEventListener('touchstart',mxPvHover,{passive:true});
}
mxPvSyncBtn();
"""

PV_HTML = r"""
<div id="mxPv" class="mxpv hide" aria-label="图片预览">
  <div class="mxpvbar">
    <span id="mxPvName" class="mxpvname"></span>
    <button id="mxPvBig" type="button" class="mxpvbtn" aria-label="打开并识别此图">打开并识别此图</button>
    <button id="mxPvFull" type="button" class="mxpvbtn" aria-label="全屏显示预览图">全屏显示预览图</button>
  </div>
  <img id="mxPvImg" class="mxpvimg" alt="预览图">
</div>
"""

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>手机传文件转换</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:18px 16px 48px;font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
h1{font-size:20px;margin:0 0 6px}
p.tip{font-size:14px;color:#5c6270;margin:0 0 14px}
.card{background:#fff;border-radius:14px;padding:16px;margin-bottom:14px;box-shadow:0 2px 10px rgba(0,0,0,.06)}
.btn{display:block;width:100%;padding:14px;border-radius:11px;border:0;background:#0b63c5;color:#fff;font-size:17px;font-weight:600;text-align:center;margin:8px 0;cursor:pointer}
.btn.sec{background:#eaf2fd;color:#0b63c5}
.btn.ghost{background:#f0f1f4;color:#333}
.btn.warn{background:#fff2e8;color:#a8430b}
.btn:disabled{opacity:.45;cursor:default}
.btn:active{opacity:.8}
input[type=file]{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}
select{width:100%;padding:12px;border-radius:10px;border:1px solid #c9ced8;font-size:16px;background:#fff;margin:6px 0}
label.lb{display:block;font-size:14px;color:#5c6270;margin-top:10px}
#stat{font-size:15px;white-space:pre-wrap;margin-top:8px}
#list,#results{font-size:14px;margin-top:8px}
.frow{display:flex;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid #eef0f4}
.frow:last-child{border-bottom:0}
.frow input[type=checkbox]{width:20px;height:20px;flex:none}
.fname{flex:1;word-break:break-all}
.fsize{color:#8a90a0;font-size:12px;flex:none}
.dl{display:block;padding:13px;border-radius:10px;background:#0a7a3f;color:#fff;text-decoration:none;font-weight:600;margin:8px 0;text-align:center}
.dl.zip{background:#8e44ad;font-size:17px}
.ok{color:#0a7a3f}.bad{color:#c0392b}
.hide{display:none!important}
.radio{display:flex;align-items:center;gap:8px;padding:8px 0;font-size:15px}
.radio input{width:20px;height:20px}
.browser{border:1px solid #dfe3ea;border-radius:12px;padding:12px;margin-top:10px;background:#fafbfc}
.browser.hide{display:none}
.brbar{display:flex;gap:6px;margin:0 0 8px}
.brbar button{flex:1;min-width:0;padding:10px 4px;border-radius:9px;border:1px solid #c9ced8;background:#fff;color:#0b63c5;font-size:14px;cursor:pointer}
.brbar button.primary{background:#0b63c5;color:#fff;border-color:#0b63c5}
.brbar button:active{opacity:.75}
.brpath{font-size:13px;color:#5c6270;word-break:break-all;margin:4px 0 8px;padding:8px 10px;background:#eef2f8;border-radius:8px}
.brnav{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.brnav button{flex:1;min-width:88px;padding:9px;border-radius:9px;border:1px solid #c9ced8;background:#fff;color:#0b63c5;font-size:14px;cursor:pointer}
.brlist{border-top:1px solid #eef0f4;margin-top:6px}
.brrow{display:flex;align-items:center;gap:10px;padding:10px 4px;border-bottom:1px solid #eef0f4;font-size:15px}
.brrow:last-child{border-bottom:0}
.brrow.sel{background:#e8f1fd}
.brico{flex:none;width:22px;text-align:center}
.brname{flex:1;word-break:break-all;cursor:pointer}
.brname.dir{color:#0b63c5}
.brsize{color:#8a90a0;font-size:12px;flex:none}
.brrow input[type=checkbox]{width:20px;height:20px;flex:none}
.browser.single .brrow input[type=checkbox]{display:none}
.bracts{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0 4px}
.bracts .btn{flex:1;min-width:130px;margin:0;font-size:15px;padding:12px 6px}
#brDown{margin-top:8px}
#brDown .dl{font-size:15px;padding:12px}
.brhint{font-size:12px;color:#8a90a0;margin:10px 0 0}
.brhint.hide{display:none}
.brsearch{display:flex;gap:6px;align-items:center;margin:0 0 8px}
.brsearch input[type=search]{flex:1;min-width:0;padding:9px;border-radius:9px;border:1px solid #c9ced8;font-size:15px}
.brsearch button{padding:9px 8px;border-radius:9px;border:1px solid #c9ced8;background:#fff;color:#0b63c5;font-size:13px;cursor:pointer}
.brsearch label{display:flex;align-items:center;gap:5px;font-size:13px;color:#5c6270;white-space:nowrap}
.brsearch label input{width:18px;height:18px}
.brname{text-align:left;border:0;background:none;padding:0;font:inherit;color:#1b1b1f}
.bracts.hide{display:none}
.brbar button:focus-visible,.brsearch button:focus-visible,.brname:focus-visible,.bracts button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
__PV_CSS__
</style>
</head>
<body>
<div class="card">
  <label class="btn" for="pick">📂 __PICK_LABEL__</label>
  <input id="pick" type="file" accept="__ACCEPT__" __MULTIPLE__>
  <button class="btn ghost hide" id="clear">清空已上传</button>
  <button class="btn sec" id="brToggle">🖥️ 浏览电脑磁盘</button>
  <div class="browser single hide" id="browser">
    <div class="brbar">
      <button id="brUp" class="primary" aria-label="上一层">⬅ 上一层</button>
      <button id="brHome" aria-label="根目录">🖥 根目录</button>
      <button id="brRefresh" aria-label="刷新">🔄 刷新</button>
      <button id="brMode" aria-pressed="false" aria-label="多选">☑ 多选</button>
      <button id="brSelAll" class="hide" aria-label="全选本文件夹所有文件">☑ 全选</button>
    </div>
    <div class="brsearch">
      <input id="brSearch" type="search" autocomplete="off" aria-label="搜索" placeholder="搜索">
      <button id="brSearchClear" type="button" aria-label="清空">✕ 清空</button>
      <label><input id="brDeep" type="checkbox" aria-label="含子目录"> 含子目录</label>
    </div>
    <div class="brpath" id="brPath">正在加载…</div>
    <div class="brnav" id="brRoots"></div>
    <div class="brlist" id="brList"></div>
    __PV_HTML__
    <div id="brActs" class="bracts hide">
      <button class="btn sec" id="brAll" aria-label="全选本文件夹图片">☑ 全选图片</button>
      <button class="btn sec" id="brOcr" aria-label="批量识别并追加">🔤 批量识别并追加</button>
      <button class="btn sec" id="brPick">加入转换列表</button>
      <button class="btn ghost" id="brOnly">仅下载</button>
      <button class="btn ghost" id="brZip">打包下载</button>
    </div>
    <div id="brDown" aria-live="polite"></div>
    <div id="brOcrRes" aria-live="polite"></div>
    <p class="brhint" id="brHint"></p>
  </div>
  <div id="stat" aria-live="polite">准备就绪，请先选择文件。</div>
  <div id="list"></div>
</div>
<div class="card hide" id="cfgCard">
  <label class="lb" for="fmt">输出格式</label>
  <select id="fmt">__FMTS__</select>
  <div class="radio" __MERGE_HIDE__><input type="radio" name="mode" id="m_single" value="single" checked><label for="m_single">逐文件分别导出</label></div>
  <div class="radio __MERGE_HIDE__"><input type="radio" name="mode" id="m_merge" value="merge"><label for="m_merge">合并成一本导出</label></div>
  <div class="radio" id="zipRow" __ZIP_ROW_HIDE__><input type="checkbox" id="zipAll" checked><label for="zipAll">打包成 ZIP 下载</label></div>
  __ENHANCE__
  <button class="btn" id="go">开始转换</button>
  <button class="btn warn hide" id="stop">停止转换</button>
</div>
<div class="card hide" id="resCard">
  <div id="results"></div>
</div>
<div class="card" id="shutCard" __SHUT_HIDE__>
  <button class="btn ghost" id="shutBtn">⏻ 关闭电脑（60 秒后）</button>
  <button class="btn ghost hide" id="shutCancel">取消关机</button>
  <div id="shutStat" aria-live="polite" style="font-size:14px;margin-top:8px"></div>
</div>
<script>
var CODE="__CODE__", SINGLE=__SINGLE__, files=[], uploading=false, job=null, timer=null;
// ---- 远程关机：二次确认 + 配对码鉴权；60 秒缓冲期间可取消 ----
var shutBtn=document.getElementById('shutBtn'), shutCancel=document.getElementById('shutCancel'), shutStat=document.getElementById('shutStat');
function shutApi(path,cb){
  return fetch(path+(path.indexOf('?')<0?'?':'&')+'k='+encodeURIComponent(CODE),{method:'POST'})
    .then(function(r){return r.json();}).then(cb)
    .catch(function(e){shutStat.textContent='操作失败：'+e;});
}
if(shutBtn){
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
}
var stat=document.getElementById('stat'), list=document.getElementById('list'),
    results=document.getElementById('results'), go=document.getElementById('go'),
    stop=document.getElementById('stop'), fmt=document.getElementById('fmt');
// 没选文件时不占地方：转换设置卡片、清空按钮、空的结果卡片都先收起，
// 选好文件后才出现，界面更干净；隐藏的控件也不会进入 Tab 与读屏顺序。
var cfgCard=document.getElementById('cfgCard'), resCard=document.getElementById('resCard'),
    clearBtn=document.getElementById('clear');
if(resCard&&window.MutationObserver){
  new MutationObserver(function(){
    resCard.classList.toggle('hide',!results.childNodes.length);
  }).observe(results,{childList:true});
}
function say(s){stat.textContent=s;}
function esc(s){var d=document.createElement('div');d.textContent=s;return d.innerHTML;}
function render(){
  list.innerHTML='';
  var has=files.length>0;
  if(cfgCard)cfgCard.classList.toggle('hide',!has);
  if(clearBtn)clearBtn.classList.toggle('hide',!has);
  if(!has){say('请先选择文件。');return;}
  files.forEach(function(f,i){
    var row=document.createElement('div');row.className='frow';
    var cb=document.createElement('input');cb.type='checkbox';cb.checked=true;cb.dataset.i=i;
    var nm=document.createElement('span');nm.className='fname';nm.textContent=(i+1)+'. '+(f.name||('文件'+(i+1)));
    var sz=document.createElement('span');sz.className='fsize';sz.textContent=(f.size/1048576).toFixed(1)+'MB';
    row.appendChild(cb);row.appendChild(nm);row.appendChild(sz);list.appendChild(row);
  });
  say('已选 '+files.length+' 个文件，正在上传…');
}
function selected(){
  var out=[];
  list.querySelectorAll('input[type=checkbox]').forEach(function(cb){if(cb.checked)out.push(files[parseInt(cb.dataset.i)].token);});
  return out;
}
function api(path,opt){
  return fetch(path+(path.indexOf('?')<0?'?':'&')+'k='+encodeURIComponent(CODE),opt);
}
function uploadOne(f,cb){
  var url='/upload?k='+encodeURIComponent(CODE)+'&name='+encodeURIComponent(f.name||('file'+(Math.random()*1e6|0)));
  fetch(url,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f})
    .then(function(r){return r.json().then(function(j){return {r:r,j:j};});})
    .then(function(x){cb(x.r.ok&&x.j.ok?{ok:true,token:x.j.token,name:x.j.name,size:f.size}:{ok:false,err:x.j.error||('HTTP '+x.r.status),name:f.name});});
}
document.getElementById('pick').addEventListener('change',function(e){
  var arr=Array.prototype.slice.call(e.target.files||[]);e.target.value='';
  if(!arr.length)return;
  if(uploading){say('正在上传，请稍候。');return;}
  if(SINGLE&&arr.length>1){say('一次只处理一个，已取第一个：'+arr[0].name);arr=arr.slice(0,1);}
  uploading=true;files=[];results.innerHTML='';job=null;render();
  var done=0,failed=0;
  arr.forEach(function(f){
    uploadOne(f,function(res){
      done++;
      if(res.ok)files.push(res);else failed++;
      if(done===arr.length){
        uploading=false;
        files.sort(function(a,b){return a.name.localeCompare(b.name,'zh');});
        render();
        say('上传完成：成功 '+files.length+' 个，失败 '+failed+' 个。');
      }
    });
  });
});
document.getElementById('clear').addEventListener('click',function(){
  if(job&&!job.done){say('转换进行中，不能清空。');return;}
  api('/clear',{method:'POST'}).then(function(r){return r.json();}).then(function(){
    files=[];job=null;results.innerHTML='';render();say('已清空。');
  });
});
// ---- 只读磁盘浏览（浏览态 / 选择态 + 搜索；正常文件管理器式）----
var brBox=document.getElementById('browser'), brRoots=document.getElementById('brRoots'),
    brPath=document.getElementById('brPath'), brList=document.getElementById('brList'),
    brDown=document.getElementById('brDown'), brHint=document.getElementById('brHint'),
    brActs=document.getElementById('brActs'),
    brSearch=document.getElementById('brSearch'), brDeep=document.getElementById('brDeep'),
    brCur='', brParent='', brChecked={}, brMulti=false,
    brRaw=[], brRemote=null, brLabel='根目录', brTimer=null, brNavSeq=0;
// A→Z 优先、其余跟在后面；同一段内的数字按数值比大小（2 在 10 前），
// 这就是「已有的 A 到 Z 以及由数字小到大」口径，桌面端 Ctrl+O 全选同源。
function mxNatCmp(a,b){
  var x=String((a&&a.name)||a||''),y=String((b&&b.name)||b||'');
  var gx=/^[a-z]/i.test(x)?0:1,gy=/^[a-z]/i.test(y)?0:1;
  if(gx!==gy)return gx-gy;
  var px=x.toLowerCase().match(/[0-9]+|[a-z]+|[^a-z0-9]+/g)||[],
      py=y.toLowerCase().match(/[0-9]+|[a-z]+|[^a-z0-9]+/g)||[];
  for(var i=0;i<Math.max(px.length,py.length);i++){
    var u=px[i],v=py[i];
    if(u===undefined)return -1;if(v===undefined)return 1;
    var nu=/^\d+$/.test(u),nv=/^\d+$/.test(v);
    if(nu&&nv){var d=parseInt(u,10)-parseInt(v,10);if(d)return d<0?-1:1;continue;}
    if(nu!==nv){
      // 首段保持原有字典序（1章.txt 在 中文.txt 前），后续段非数字优先，
      // 让 A.txt 排在 a2.txt 前、a2.txt 又排在 a10.txt 前。
      if(i===0){if(u<v)return -1;if(u>v)return 1;continue;}
      return nu?1:-1;
    }
    if(u<v)return -1;else if(u>v)return 1;
  }
  return x<y?-1:x>y?1:0;
}
function brSort(a){return (a||[]).slice().sort(mxNatCmp);}
function brHead(isRoot){
  brRoots.classList.toggle('hide',!isRoot);
  brHint.classList.toggle('hide',!isRoot);
}
function brUpdate(){
  brActs.classList.toggle('hide',!brMulti||!selectedPaths().length);
  brList.querySelectorAll('.brrow').forEach(function(r){
    if(r.dataset.dir)return;
    var on=!!brChecked[r.dataset.p];
    r.classList.toggle('sel',on);
    var cb=r.querySelector('input[type=checkbox]');if(cb)cb.checked=on;
    // 选择态下文件名本身就是勾选控件：读屏直接念「已选中/未选中」，
    // 不必再右滑到小勾选框；非选择态恢复成普通按钮（打开阅读）。
    var nm=r.querySelector('.brname');
    if(nm){
      if(brMulti){nm.setAttribute('role','checkbox');
        nm.setAttribute('aria-checked',on?'true':'false');}
      else{nm.removeAttribute('role');nm.removeAttribute('aria-checked');}
    }
  });
}
function brClearSel(){brChecked={};brUpdate();}
function selectedPaths(){return Object.keys(brChecked);}
function brToggle(p,on,name){
  if(on)brChecked[p]=1;else delete brChecked[p];
  brUpdate();say((on?'已选中 ':'已取消选中 ')+(name||p.split(/[\\\/]/).pop()));
}
function brIco(t){var e=document.createElement('span');e.className='brico';e.setAttribute('aria-hidden','true');e.textContent=t;return e;}
function brNm(item,isDir){
  var nm=document.createElement('button');nm.type='button';
  nm.className='brname'+(isDir?' dir':'');nm.textContent=item.name;
  nm.setAttribute('aria-label',item.name);
  nm.addEventListener('click',function(){
    if(isDir){
      // 选择模式下轻点文件夹：整个文件夹的文件按 A→Z / 数字小到大加入列表。
      if(brMulti){brAddFolder(item);return;}
      browse(item.path);return;
    }
    if(brMulti){brToggle(item.path,!brChecked[item.path],item.name);return;}
    say('正在打开 '+item.name+'。');
    location.href='/read?p='+encodeURIComponent(item.path)+'&k='+encodeURIComponent(CODE);
  });
  return nm;
}
// 选择模式下轻点文件夹：读该层真实文件 → 自然排序 → 一次加入转换列表。
function brAddFolder(item){
  say('正在读取文件夹 '+item.name+'…');
  api('/browse?p='+encodeURIComponent(item.path)).then(function(r){return r.json();}).then(function(j){
    if(!j.ok){say('读取失败：'+(j.error||'未知错误'));return;}
    var fs=(j.files||[]).slice().sort(mxNatCmp);
    if(!fs.length){say('此文件夹没有可加入的文件');return;}
    var paths=fs.map(function(f){return f.path;});
    say('正在把 '+item.name+' 的 '+paths.length+' 个文件加入转换列表…');
    api('/browse_pick',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({paths:paths})}).then(function(r){return r.json();}).then(function(k){
      if(!k.ok||!(k.items||[]).length){say('加入失败：'+(k.error||'没有可用文件'));return;}
      if(job&&!job.done){say('转换进行中，请等完成再加文件。');return;}
      files=k.items.slice();results.innerHTML='';brDown.innerHTML='';job=null;render();
      say('已把 '+item.name+' 的 '+files.length+' 个文件加入转换列表');
      brBox.classList.add('hide');
    }).catch(function(e){say('加入失败：'+e);});
  }).catch(function(){say('读取目录失败');});
}
function brRender(items,label){
  brList.innerHTML='';
  var ds=brSort(items.filter(function(x){return x.dir;}));
  var fs=brSort(items.filter(function(x){return !x.dir;}));
  ds.forEach(function(d){
    var row=document.createElement('div');row.className='brrow';
    row.dataset.p=d.path;row.dataset.dir='1';
    row.appendChild(brIco('📁'));row.appendChild(brNm(d,true));brList.appendChild(row);
  });
  fs.forEach(function(f){
    var row=document.createElement('div');row.className='brrow';
    row.dataset.p=f.path;row.dataset.dir='';row.dataset.nm=f.name;
    var isImg=mxIsImg(f.name);row.dataset.img=isImg?'1':'';
    var cb=document.createElement('input');cb.type='checkbox';
    // 小勾选框只给鼠标看：读屏焦点只落在文件名上，避免同名控件重复、
    // 滑一下还要再右滑一次才能选中。
    cb.setAttribute('aria-hidden','true');cb.setAttribute('tabindex','-1');
    cb.addEventListener('change',function(){brToggle(f.path,cb.checked,f.name);});
    row.appendChild(cb);
    if(isImg){
      var th=document.createElement('img');th.className='mxthumb';th.loading='lazy';
      th.src=mxPvUrl(f.path,true);th.alt='';th.setAttribute('aria-hidden','true');
      row.appendChild(th);
    }else row.appendChild(brIco(f.kind==='book'?'📖':'📄'));
    row.appendChild(brNm(f,false));
    var sz=document.createElement('span');sz.className='brsize';sz.setAttribute('aria-hidden','true');
    sz.textContent=(f.size/1048576).toFixed(1)+'MB';row.appendChild(sz);
    brList.appendChild(row);
  });
  if(!items.length){
    var e=document.createElement('div');e.className='brpath';e.textContent='（此文件夹是空的）';brList.appendChild(e);
  }
  brUpdate();
  mxPvAutoFirst();
  say(label+'，共 '+items.length+' 项');
}
function brApply(){
  var q=brSearch.value.trim().toLowerCase();
  var src=(brRemote!==null)?brRemote:brRaw;
  var arr=q?src.filter(function(it){return String(it.name).toLowerCase().indexOf(q)>=0;}):src;
  brRender(arr,(q?'搜索 '+brSearch.value.trim()+'：':'')+(brRemote!==null?'子目录结果':brLabel));
}
document.getElementById('brToggle').addEventListener('click',function(){
  brBox.classList.toggle('hide');
  if(!brBox.classList.contains('hide')&&!brCur)loadRoots();
});
function loadRoots(){
  // 进入/回到根目录一律清掉上一次的搜索词与子目录搜索状态；否则旧关键词会
  // 继续过滤真实文件列表，把有内容的目录显示成「（此文件夹是空的）」。
  brNavSeq++;var seq=brNavSeq;
  clearTimeout(brTimer);brTimer=null;
  if(brSearch.value||brDeep.checked){brSearch.value='';brDeep.checked=false;}
  brCur='';brParent='';brClearSel();brDown.innerHTML='';brHead(true);
  brRemote=null;brRaw=[];brLabel='根目录';
  brPath.textContent='根目录';
  brList.innerHTML='';
  say('正在读取磁盘列表，请稍候…');
  api('/browse_roots').then(function(r){return r.json();}).then(function(j){
    if(seq!==brNavSeq)return;
    brRoots.innerHTML='';
    (brSort(j.roots)||[]).forEach(function(rt){
      var b=document.createElement('button');b.textContent=rt.name;b.dataset.p=rt.path;
      b.addEventListener('click',function(){browse(rt.path);});brRoots.appendChild(b);
    });
    brRaw=(j.roots||[]).map(function(x){return {name:x.name,path:x.path,dir:true};});
    brApply();
  }).catch(function(){brPath.textContent='加载磁盘列表失败。';say('加载磁盘列表失败。');});
}
function browse(path){
  // 点开搜索结果里的文件夹 / 返回上一层时，必须回到正常浏览态：清搜索词、
  // 取消未发出的子目录搜索、丢弃晚到的旧响应，避免旧关键词把目录过滤成空。
  brNavSeq++;var seq=brNavSeq;
  clearTimeout(brTimer);brTimer=null;
  if(brSearch.value||brDeep.checked){brSearch.value='';brDeep.checked=false;}
  brHead(false);
  brPath.textContent='正在读取目录…';
  say('正在读取目录，请稍候…');
  api('/browse?p='+encodeURIComponent(path)).then(function(r){return r.json();}).then(function(j){
    if(seq!==brNavSeq)return;
    if(!j.ok){brPath.textContent=j.error||'读取失败';say('读取失败：'+(j.error||'未知错误'));return;}
    brCur=j.path;brParent=j.parent||'';brClearSel();brDown.innerHTML='';
    brPath.textContent=j.path;
    brRemote=null;
    brRaw=brSort(j.dirs).map(function(d){return {name:d.name,path:d.path,dir:true};})
      .concat(brSort(j.files).map(function(f){return {name:f.name,path:f.path,size:f.size,kind:f.kind,dir:false};}));
    brLabel=String(j.path).replace(/[\\\/]+$/,'').split(/[\\\/]/).pop()||j.path;
    brApply();
  }).catch(function(){brPath.textContent='读取失败。';say('读取目录失败。');});
}
document.getElementById('brUp').addEventListener('click',function(){
  if(!brCur){say('已经在根目录。');return;}
  var p=brCur.replace(/[\\\/]+$/,'');
  var drive=/^[A-Za-z]:$/.test(p);
  if(!drive&&brParent&&brParent!==brCur){browse(brParent);return;}
  loadRoots();
});
document.getElementById('brHome').addEventListener('click',function(){loadRoots();});
document.getElementById('brRefresh').addEventListener('click',function(){if(brCur)browse(brCur);else loadRoots();});
document.getElementById('brMode').addEventListener('click',function(){
  brMulti=!brMulti;brClearSel();
  brBox.classList.toggle('single',!brMulti);
  document.getElementById('brSelAll').classList.toggle('hide',!brMulti);
  var b=document.getElementById('brMode');
  b.textContent=brMulti?'退出选择':'☑ 选择';
  b.setAttribute('aria-pressed',brMulti?'true':'false');
  b.setAttribute('aria-label',brMulti?'退出选择':'选择');
  brApply();
  say(brMulti?'已进入多选模式。轻点文件夹可把整个文件夹的文件加入转换列表。':'已退出多选模式。');
});
// 选择模式下常驻「全选」：当前文件夹所有文件按 A→Z / 数字小到大勾选。
document.getElementById('brSelAll').addEventListener('click',function(){
  if(!brMulti){say('请先进入多选模式');return;}
  var src=(brRemote!==null)?brRemote:brRaw;
  var fs=src.filter(function(it){return !it.dir;}).sort(mxNatCmp),n=0;
  fs.forEach(function(it){brChecked[it.path]=1;n++;});
  brUpdate();
  say(n?('已全选 '+n+' 个文件，按 A 到 Z、数字从小到大排列'):'此文件夹没有文件');
});
// ---- 全选图片 + 批量识别并追加（与手机磁盘浏览页同一体验）----
var brOcrRes=document.getElementById('brOcrRes');
document.getElementById('brAll').addEventListener('click',function(){
  if(!brMulti){say('请先进入多选模式');return;}
  var src=(brRemote!==null)?brRemote:brRaw,n=0;
  src.forEach(function(it){if(!it.dir&&mxIsImg(it.name)){brChecked[it.path]=1;n++;}});
  brUpdate();
  say(n?('已全选 '+n+' 张图片，按文件名数字从小到大识别。'):'此文件夹没有图片');
});
var brOcrJob=null,brOcrSince=0;
function brAppendOcr(it,idx,total){
  var d=document.createElement('div');
  d.style.cssText='padding:10px;margin:8px 0;border:1px solid #dfe3ea;border-radius:10px;background:#fff';
  var h=document.createElement('div');h.style.fontWeight='600';
  h.textContent='第 '+idx+'/'+total+' 张 '+it.name;d.appendChild(h);
  var t=document.createElement('div');t.style.whiteSpace='pre-wrap';
  t.textContent=it.text||(it.error?('识别失败：'+it.error):'（这张图片没有识别到文字）');
  d.appendChild(t);brOcrRes.appendChild(d);
  say('第 '+idx+'/'+total+' 张 '+it.name+' 已识别，追加 '+String(it.text||'').length+' 字');
}
function brPollOcr(id){
  api('/browse_batch_ocr_status?id='+encodeURIComponent(id)+'&since='+brOcrSince)
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('识别批次已过期，请重新全选并识别');return;}
      (j.items||[]).forEach(function(it){brOcrSince++;brAppendOcr(it,brOcrSince,j.total);});
      if(j.running){setTimeout(function(){brPollOcr(id);},700);return;}
      var a=document.createElement('a');a.className='dl';
      a.href='/browse_batch_ocr_download?id='+encodeURIComponent(id)+'&k='+encodeURIComponent(CODE);
      a.setAttribute('download','batch_ocr.txt');a.setAttribute('aria-label','下载合并识别文字');
      a.textContent='⬇ 下载合并识别文字';brOcrRes.appendChild(a);
      say('已按顺序追加 '+j.total+' 张图片及识别文字，共 '+brOcrSince+' 段。');
      brOcrJob=null;
    }).catch(function(){setTimeout(function(){brPollOcr(id);},1500);});
}
document.getElementById('brOcr').addEventListener('click',function(){
  var paths=selectedPaths();
  if(!paths.length){say('请先在多选模式里勾选图片，或点全选图片');return;}
  if(brOcrJob){say('正在识别上一批，请等完成');return;}
  brOcrRes.innerHTML='';brOcrSince=0;
  say('正在按数字顺序逐张识别 '+paths.length+' 个所选文件…');
  api('/browse_batch_ocr',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({paths:paths})}).then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('启动失败：'+(j.error||'未知错误'));return;}
      brOcrJob=j.id;say('已开始：'+j.total+' 张图片，识别一张就追加一张文字。');
      brPollOcr(j.id);
    }).catch(function(e){say('启动失败：'+e);});
});
function brOnSearch(){
  var q=brSearch.value.trim(), seq=brNavSeq;
  if(brDeep.checked&&q&&brCur){
    clearTimeout(brTimer);
    brTimer=setTimeout(function(){
      if(seq!==brNavSeq)return;
      say('正在搜索子目录，请稍候…');
      api('/browse_search?p='+encodeURIComponent(brCur)+'&q='+encodeURIComponent(q))
        .then(function(r){return r.json();}).then(function(j){
          if(seq!==brNavSeq)return;
          if(!j.ok){say('搜索失败：'+(j.error||'未知错误'));return;}
          brRemote=brSort(j.items||[]);brApply();
          if(j.truncated)say('仅显示前 '+brRemote.length+' 项。');
        }).catch(function(){say('搜索失败：网络错误');});
    },300);
  }else{brRemote=null;brApply();}
}
brSearch.addEventListener('input',brOnSearch);
brDeep.addEventListener('change',brOnSearch);
document.getElementById('brSearchClear').addEventListener('click',function(){
  brSearch.value='';brRemote=null;brApply();brSearch.focus();
});
function showDownloads(items,zip){
  brDown.innerHTML='';job=null;results.innerHTML='';
  var h=document.createElement('div');h.className='brpath';
  h.textContent=(zip?'打包下载':'仅下载')+'：共 '+items.length+' 项';
  brDown.appendChild(h);
  items.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');
    a.href='/download/'+encodeURIComponent(r.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);
    a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name+'（'+(r.size/1048576).toFixed(1)+'MB）';
    brDown.appendChild(a);
  });
  say((zip?'打包下载':'仅下载')+'已准备好 '+items.length+' 个源文件。');
}
function doDownload(zip){
  var paths=selectedPaths();
  if(!paths.length){say('请先选择文件。');return;}
  if(zip&&paths.length<2){say('打包下载至少需要两个文件。');return;}
  say('正在准备'+(zip?'打包下载':'仅下载')+'：'+paths.length+' 个文件，请稍候…');
  api('/download_only',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({paths:paths,zip:zip})}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok||!(j.items||[]).length){say('准备失败：'+(j.error||'没有可用文件'));return;}
    showDownloads(j.items,zip);
  }).catch(function(e){say('准备失败：'+e);});
}
document.getElementById('brOnly').addEventListener('click',function(){doDownload(false);});
document.getElementById('brZip').addEventListener('click',function(){doDownload(true);});
document.getElementById('brPick').addEventListener('click',function(){
  var paths=selectedPaths();
  if(!paths.length){say('请先在浏览列表里选择要转换的书。');return;}
  if(SINGLE&&paths.length>1){say('一次只处理一个文件，已取第一个。');paths=paths.slice(0,1);}
  api('/browse_pick',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({paths:paths})}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok||!(j.items||[]).length){say('导入失败：'+(j.error||'没有可用文件'));return;}
    if(job&&!job.done){say('转换进行中，请等完成再加文件。');return;}
    files=j.items.slice();results.innerHTML='';brDown.innerHTML='';job=null;render();
    say('已加入 '+files.length+' 个文件。');
    brBox.classList.add('hide');
  }).catch(function(e){say('导入失败：'+e);});
});

function mode(){return document.querySelector('input[name=mode]:checked').value;}
function opts(){var o={};document.querySelectorAll('#pg_opts input[data-opt]').forEach(function(c){o[c.dataset.opt]=c.checked;});return o;}
go.addEventListener('click',function(){
  var sel=selected();
  if(!sel.length){say('请先勾选要转换的文件。');return;}
  if(sel.length<2&&mode()==='merge'){say('合并至少需要两个文件。');return;}
  go.disabled=true;stop.classList.remove('hide');results.innerHTML='';
  var body=JSON.stringify({fmt:fmt.value,mode:mode(),files:sel,zip:document.getElementById('zipAll').checked,opts:opts()});
  if(window.mxResetOpts)mxResetOpts();  // 勾选一次性：请求体已带走当时的选择
  api('/convert',{method:'POST',headers:{'Content-Type':'application/json'},body:body})
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('启动失败：'+(j.error||'未知错误'));go.disabled=false;stop.classList.add('hide');return;}
      job={id:j.id,done:false};poll();
    }).catch(function(e){say('启动失败：'+e);go.disabled=false;stop.classList.add('hide');});
});
stop.addEventListener('click',function(){
  if(!job)return;
  api('/stop',{method:'POST'}).then(function(r){return r.json();}).then(function(){poll();});
});
function onlyImageButton(paths){
  var b=document.createElement('button');b.className='btn';b.type='button';
  b.textContent='仅下载原图';
  b.setAttribute('aria-label','仅下载原图');
  b.addEventListener('click',function(){
    say('正在准备原图副本，请稍候…');
    api('/download_only',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({paths:paths,zip:false})}).then(function(r){return r.json();}).then(function(j){
      if(!j.ok||!(j.items||[]).length){say('准备失败：'+(j.error||'没有可用文件'));return;}
      showDownloads(j.items,false);
    }).catch(function(e){say('准备失败：'+e);});
  });
  return b;
}
function poll(){
  if(!job)return;
  api('/status?job='+encodeURIComponent(job.id)).then(function(r){return r.json();}).then(function(s){
    if(s.error){say(s.error);return;}
    if(s.state==='no_text'){
      say(s.msg||'所选图片没有可识别文字，未生成空文档。');
      job.done=true;go.disabled=false;stop.classList.add('hide');
      results.innerHTML='';
      if((s.no_text_paths||[]).length)results.appendChild(onlyImageButton(s.no_text_paths));
      return;
    }
    say(s.state==='running'?('正在转换：'+(s.msg||'')+' '+Math.round((s.ratio||0)*100)+'%'):
        (s.state==='done'?(s.msg||'转换完成。'):s.state==='stopped'?'已停止。':'失败：'+(s.msg||'')));
    job.done=(s.state!=='running'&&s.state!=='pending');
    if(job.done){
      go.disabled=false;stop.classList.add('hide');showResults(s.results||[]);
      if(s.state==='done'&&(s.no_text_paths||[]).length)results.appendChild(onlyImageButton(s.no_text_paths));
    }
    else setTimeout(poll,900);
  }).catch(function(){setTimeout(poll,1500);});
}
function showResults(rs){
  results.innerHTML='';
  if(!rs.length){say('转换结束，但没有生成文件。');return;}
  rs.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');a.href='/download/'+encodeURIComponent(r.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name+'（'+(r.size/1048576).toFixed(1)+'MB）';
    results.appendChild(a);
  });
}
fetch('/picked?k='+encodeURIComponent(CODE)).then(function(r){return r.json();}).then(function(j){
  if(j.ok&&(j.items||[]).length){files=j.items.slice();render();say('已恢复 '+files.length+' 个文件。');}
}).catch(function(){});
fetch('/ping?k='+encodeURIComponent(CODE)).then(function(r){return r.json();}).then(function(j){
  if(!j.ok)say('配对码不正确，请重新从电脑复制地址或扫码。');
});
__PV_JS__
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 手机网页「直接打开电脑里的书」：只读、边识别边显示、插图原位
# ---------------------------------------------------------------------------
BROWSE_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>浏览电脑文件</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:0 0 110px;font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#fff;color:#1b1b1f}
.bar{display:flex;gap:6px;padding:8px;position:sticky;top:0;z-index:5;background:#fff;border-bottom:1px solid #e7eaf0}
.bar button{flex:1;min-width:0;padding:11px 4px;border-radius:9px;border:1px solid #c9ced8;background:#f7f9fc;color:#0b63c5;font-size:14px;cursor:pointer}
.bar button.on{background:#0b63c5;color:#fff;border-color:#0b63c5}
.bar button:active{opacity:.75}
.bar button:focus-visible,.row button:focus-visible,.acts button:focus-visible,.sbar button:focus-visible,.dl:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
.sbar{display:flex;gap:6px;align-items:center;padding:8px;border-bottom:1px solid #e7eaf0}
.sbar input[type=search]{flex:1;min-width:0;padding:11px;border-radius:9px;border:1px solid #c9ced8;font-size:16px}
.sbar button{padding:11px 10px;border-radius:9px;border:1px solid #c9ced8;background:#f7f9fc;color:#0b63c5;font-size:14px;cursor:pointer}
.sbar label{display:flex;align-items:center;gap:5px;font-size:13px;color:#5c6270;white-space:nowrap}
.sbar label input{width:18px;height:18px}
.list{margin:0;padding:0}
.row{display:flex;align-items:center;gap:10px;padding:11px 12px;border-bottom:1px solid #eef0f4;font-size:16px}
.row:last-child{border-bottom:0}
.row.sel{background:#e8f1fd}
.ico{flex:none;width:24px;text-align:center}
.nm{flex:1;min-width:0;word-break:break-all;text-align:left;border:0;background:none;padding:0;font:inherit;color:#1b1b1f;cursor:pointer}
.nm.dir{color:#0b63c5;font-weight:600}
.sz{flex:none;color:#8a90a0;font-size:12px}
.row input[type=checkbox]{flex:none;width:22px;height:22px}
.browse .row input[type=checkbox]{display:none}
.acts{position:fixed;left:0;right:0;bottom:0;z-index:6;display:flex;gap:8px;flex-wrap:wrap;padding:10px;background:#fff;border-top:1px solid #dfe3ea}
.acts button{flex:1;min-width:130px;padding:12px 6px;border-radius:10px;border:1px solid #c9ced8;background:#f0f5fc;color:#0b63c5;font-size:15px;cursor:pointer}
.tfmt{display:flex;align-items:center;gap:8px;flex:1 1 100%;font-size:14px;color:#5c6270}
.tfmt select{flex:1;min-width:0;padding:10px;border-radius:9px;border:1px solid #c9ced8;background:#fff;font-size:15px}
.dl{display:block;padding:13px;margin:8px 12px;border-radius:10px;background:#0a7a3f;color:#fff;text-decoration:none;font-weight:600;text-align:center}
.dl.zip{background:#8e44ad}
.dlbtn{width:calc(100% - 24px);border:0;cursor:pointer;font-size:16px}
.empty{padding:16px 12px;color:#8a90a0}
#stat,#brDown,#brRes{font-size:14px;padding:0 12px;color:#5c6270;white-space:pre-wrap}
.hide{display:none!important}
__PV_CSS__
</style>
</head>
<body>
<div id="bar" class="bar">
  <button id="brUp" type="button" aria-label="上一层">⬅ 上一层</button>
  <button id="brHome" type="button" aria-label="根目录">🖥 根目录</button>
  <button id="brRefresh" type="button" aria-label="刷新">🔄 刷新</button>
  <button id="brMode" type="button" aria-pressed="false" aria-label="选择">☑ 选择</button>
  <button id="brSelAll" type="button" class="hide" aria-label="全选本文件夹所有文件">☑ 全选</button>
</div>
<div class="sbar">
  <input id="brSearch" type="search" autocomplete="off" aria-label="搜索" placeholder="搜索">
  <button id="brSearchClear" type="button" aria-label="清空">✕ 清空</button>
  <label><input id="brDeep" type="checkbox" aria-label="含子目录"> 含子目录</label>
</div>
<div id="brList" class="list browse"></div>
__PV_HTML__
<div id="brActs" class="acts hide">
  <div class="tfmt"><label for="brFmt">转换后的格式</label><select id="brFmt" aria-label="转换后的格式">__FMTS__</select></div>
  __ENHANCE__
  <button id="brAll" type="button" aria-label="全选本文件夹图片">☑ 全选图片</button>
  <button id="brOcr" type="button" aria-label="批量识别并追加">🔤 批量识别并追加</button>
  <button id="brConvert" type="button">转换所选文件</button>
  <button id="brPick" type="button">加入转换列表</button>
  <button id="brOnly" type="button">仅下载</button>
  <button id="brZip" type="button">打包下载</button>
</div>
<div id="brDown" aria-live="polite"></div>
<div id="brRes" aria-live="polite"></div>
<div id="stat" aria-live="polite"></div>
<script>
var CODE="__CODE__", SINGLE=__SINGLE__;
var brList=document.getElementById('brList'), brDown=document.getElementById('brDown'),
    brRes=document.getElementById('brRes'), brActs=document.getElementById('brActs'),
    brUp=document.getElementById('brUp'), brHome=document.getElementById('brHome'),
    brRefresh=document.getElementById('brRefresh'), brMode=document.getElementById('brMode'),
    brSearch=document.getElementById('brSearch'), brDeep=document.getElementById('brDeep'),
    brFmt=document.getElementById('brFmt'),
    brCur='', brParent='', brChecked={}, brMulti=false,
    brRaw=[], brRemote=null, brLabel='根目录', sTimer=null, LAST='', sNavSeq=0;
function api(path,opt){return fetch(path+(path.indexOf('?')<0?'?':'&')+'k='+encodeURIComponent(CODE),opt);}
function say(s){if(s===LAST)return;LAST=s;document.getElementById('stat').textContent=s;}
// A→Z 优先、其余跟在后面；数字段按数值比大小（2 在 10 前）。
function mxNatCmp(a,b){
  var x=String((a&&a.name)||a||''),y=String((b&&b.name)||b||'');
  var gx=/^[a-z]/i.test(x)?0:1,gy=/^[a-z]/i.test(y)?0:1;
  if(gx!==gy)return gx-gy;
  var px=x.toLowerCase().match(/[0-9]+|[a-z]+|[^a-z0-9]+/g)||[],
      py=y.toLowerCase().match(/[0-9]+|[a-z]+|[^a-z0-9]+/g)||[];
  for(var i=0;i<Math.max(px.length,py.length);i++){
    var u=px[i],v=py[i];
    if(u===undefined)return -1;if(v===undefined)return 1;
    var nu=/^\d+$/.test(u),nv=/^\d+$/.test(v);
    if(nu&&nv){var d=parseInt(u,10)-parseInt(v,10);if(d)return d<0?-1:1;continue;}
    if(nu!==nv){
      // 首段保持原有字典序（1章.txt 在 中文.txt 前），后续段非数字优先，
      // 让 A.txt 排在 a2.txt 前、a2.txt 又排在 a10.txt 前。
      if(i===0){if(u<v)return -1;if(u>v)return 1;continue;}
      return nu?1:-1;
    }
    if(u<v)return -1;else if(u>v)return 1;
  }
  return x<y?-1:x>y?1:0;
}
function cmpName(a,b){return mxNatCmp(a,b);}
function sortItems(arr){return (arr||[]).slice().sort(cmpName);}
function selectedPaths(){return Object.keys(brChecked);}
function syncRows(){
  brList.querySelectorAll('.row').forEach(function(r){
    if(r.dataset.dir)return;
    var on=!!brChecked[r.dataset.p];
    r.classList.toggle('sel',on);
    var cb=r.querySelector('input[type=checkbox]');if(cb)cb.checked=on;
    // 选择态下文件名就是勾选控件，读屏播报「已选中/未选中」。
    var nm=r.querySelector('.nm');
    if(nm){
      if(brMulti){nm.setAttribute('role','checkbox');
        nm.setAttribute('aria-checked',on?'true':'false');}
      else{nm.removeAttribute('role');nm.removeAttribute('aria-checked');}
    }
  });
}
function updateTools(){
  brActs.classList.toggle('hide',!brMulti||!selectedPaths().length);
  syncRows();
}
function clearSel(){brChecked={};updateTools();}
function setChecked(p,on,name){
  if(on)brChecked[p]=1;else delete brChecked[p];
  updateTools();
  say((on?'已选中 ':'已取消选中 ')+(name||p.split(/[\\\/]/).pop()));
}
function icon(t){var e=document.createElement('span');e.className='ico';e.setAttribute('aria-hidden','true');e.textContent=t;return e;}
function addRow(item,isDir){
  var row=document.createElement('div');row.className='row';
  row.dataset.p=item.path;row.dataset.dir=isDir?'1':'';
  if(!isDir)row.dataset.nm=item.name;
  var isImg=(!isDir)&&mxIsImg(item.name);row.dataset.img=isImg?'1':'';
  if(!isDir){
    var cb=document.createElement('input');cb.type='checkbox';
    // 小勾选框退出读屏焦点，只留文件名一个可聚焦控件。
    cb.setAttribute('aria-hidden','true');cb.setAttribute('tabindex','-1');
    cb.addEventListener('change',function(){setChecked(item.path,cb.checked,item.name);});
    row.appendChild(cb);
  }
  if(isImg){
    var th=document.createElement('img');th.className='mxthumb';th.loading='lazy';
    th.src=mxPvUrl(item.path,true);th.alt='';th.setAttribute('aria-hidden','true');
    row.appendChild(th);
  }else row.appendChild(icon(isDir?'📁':(item.kind==='book'?'📖':'📄')));
  var nm=document.createElement('button');nm.type='button';nm.className='nm'+(isDir?' dir':'');
  nm.textContent=item.name;nm.setAttribute('aria-label',item.name);
  nm.addEventListener('click',function(){
    if(isDir){
      // 选择模式下轻点文件夹：整个文件夹的文件按 A→Z / 数字小到大加入列表。
      if(brMulti){addFolderToPick(item);return;}
      browse(item.path);return;
    }
    if(brMulti){setChecked(item.path,!brChecked[item.path],item.name);return;}
    say('正在打开 '+item.name+'…');
    location.href='/read?p='+encodeURIComponent(item.path)+'&k='+encodeURIComponent(CODE);
  });
  row.appendChild(nm);
  if(!isDir){
    var sz=document.createElement('span');sz.className='sz';sz.setAttribute('aria-hidden','true');
    sz.textContent=(item.size/1048576).toFixed(1)+'MB';row.appendChild(sz);
  }
  brList.appendChild(row);
}
function renderList(items,label){
  brList.innerHTML='';
  items.forEach(function(it){addRow(it,it.dir);});
  if(!items.length){var e=document.createElement('div');e.className='empty';e.textContent='（此文件夹是空的）';brList.appendChild(e);}
  updateTools();
  mxPvAutoFirst();
  say(label+'，共 '+items.length+' 项');
}
// 选择模式下轻点文件夹：读该层真实文件 → 自然排序 → 一次加入转换列表。
function addFolderToPick(item){
  say('正在读取文件夹 '+item.name+'…');
  api('/browse?p='+encodeURIComponent(item.path)).then(function(r){return r.json();}).then(function(j){
    if(!j.ok){say('读取失败：'+(j.error||'未知错误'));return;}
    var fs=(j.files||[]).slice().sort(mxNatCmp);
    if(!fs.length){say('此文件夹没有可加入的文件');return;}
    var paths=fs.map(function(f){return f.path;});
    say('正在把 '+item.name+' 的 '+paths.length+' 个文件加入转换列表…');
    api('/browse_pick',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({paths:paths})}).then(function(r){return r.json();}).then(function(k){
      if(!k.ok||!(k.items||[]).length){say('加入失败：'+(k.error||'没有可用文件'));return;}
      say('已把 '+item.name+' 的 '+k.items.length+' 个文件加入转换列表，正在打开转换页…');
      location.href=location.pathname.replace(/files.*$/,'')+'?k='+encodeURIComponent(CODE)+'&from=files';
    }).catch(function(e){say('加入失败：'+e);});
  }).catch(function(){say('读取目录失败');});
}
function applyFilter(){
  var q=brSearch.value.trim().toLowerCase();
  var src=(brRemote!==null)?brRemote:brRaw;
  var arr=q?src.filter(function(it){return String(it.name).toLowerCase().indexOf(q)>=0;}):src;
  renderList(arr,(q?'搜索 '+brSearch.value.trim()+'：':'')+(brRemote!==null?'子目录结果':brLabel));
}
function showList(dirs,files,label){
  brRaw=sortItems((dirs||[]).map(function(d){return {name:d.name,path:d.path,dir:true};})
    .concat((files||[]).map(function(f){return {name:f.name,path:f.path,size:f.size,kind:f.kind,dir:false};})));
  brLabel=label;brRemote=null;clearSel();applyFilter();
}
// 每层文件夹进浏览器历史栈：安卓侧滑返回、读屏返回手势、Alt+←、退格、浏览器返回都能回上一层。
function navReplace(path){try{history.replaceState({br:1,path:path||''},'',location.href);}catch(e){}}
function navPush(path){try{history.pushState({br:1,path:path||''},'',location.href);}catch(e){}}
function loadRoots(mode){
  // mode 为空=打开页面（含从阅读页返回恢复来源目录）；'push'=点根目录；'restore'=返回手势恢复
  var st=history.state;
  if(!mode&&st&&st.br&&st.path){browse(st.path,'restore');return;}
  // 进入/回到根目录时清掉上一次搜索词与子目录搜索状态，避免旧关键词把
  // 真实目录过滤成空；晚到的旧响应一律丢弃。
  sNavSeq++;var seq=sNavSeq;
  clearTimeout(sTimer);sTimer=null;
  if(brSearch.value||brDeep.checked){brSearch.value='';brDeep.checked=false;}
  brCur='';brParent='';brRemote=null;brRaw=[];brLabel='根目录';clearSel();
  say('正在读取磁盘列表…');
  if(mode==='push')navPush('');else if(!mode)navReplace('');
  api('/browse_roots').then(function(r){return r.json();}).then(function(j){
    if(seq!==sNavSeq)return;
    brRaw=sortItems(j.roots||[]).map(function(x){return {name:x.name,path:x.path,dir:true};});
    applyFilter();
  }).catch(function(){say('加载磁盘列表失败');});
}
function browse(path,mode){
  // mode 'restore'=返回手势恢复，不再入栈；默认进入下一层并入栈
  // 点开搜索结果里的文件夹或返回上一层时，清掉残留搜索词、取消未发出的
  // 子目录搜索并丢弃旧响应，保证每层都显示真实完整内容。
  sNavSeq++;var seq=sNavSeq;
  clearTimeout(sTimer);sTimer=null;
  if(brSearch.value||brDeep.checked){brSearch.value='';brDeep.checked=false;}
  brCur='';brParent='';brRemote=null;brRaw=[];clearSel();say('正在读取目录…');
  if(mode!=='restore')navPush(path);
  api('/browse?p='+encodeURIComponent(path)).then(function(r){return r.json();}).then(function(j){
    if(seq!==sNavSeq)return;
    if(!j.ok){
      say('读取失败：'+(j.error||'未知错误'));
      // 主动进入不可读目录时退回上一层，保证历史栈与当前列表始终一致
      if(mode!=='restore'&&history.length>1)history.back();
      return;
    }
    brCur=j.path;brParent=j.parent||'';clearSel();
    var label=String(j.path).replace(/[\\\/]+$/,'').split(/[\\\/]/).pop()||j.path;
    showList(j.dirs||[],j.files||[],label);
  }).catch(function(){say('读取目录失败');});
}
window.addEventListener('popstate',function(e){
  var st=e.state, p=(st&&st.br)?(st.path||''):'';
  if(p)browse(p,'restore');else loadRoots('restore');
});
document.addEventListener('keydown',function(e){
  var ae=document.activeElement, tag=ae?ae.tagName:'';
  if(tag==='INPUT'||tag==='SELECT'||tag==='TEXTAREA')return;
  if(e.key==='Backspace'||(e.altKey&&e.key==='ArrowLeft')){
    if(history.length>1){e.preventDefault();history.back();}
  }
});
brUp.addEventListener('click',function(){
  if(!brCur){say('已经在根目录');return;}
  var p=brCur.replace(/[\\\/]+$/,'');
  if(!/^[A-Za-z]:$/.test(p)&&brParent&&brParent!==brCur){browse(brParent);return;}
  loadRoots('push');
});
brHome.addEventListener('click',function(){loadRoots('push');});
brRefresh.addEventListener('click',function(){if(brCur)browse(brCur,'restore');else loadRoots('restore');});
brMode.addEventListener('click',function(){
  brMulti=!brMulti;
  brList.classList.toggle('browse',!brMulti);
  brMode.classList.toggle('on',brMulti);
  document.getElementById('brSelAll').classList.toggle('hide',!brMulti);
  brMode.textContent=brMulti?'退出选择':'☑ 选择';
  brMode.setAttribute('aria-pressed',brMulti?'true':'false');
  brMode.setAttribute('aria-label',brMulti?'退出选择':'选择');
  clearSel();applyFilter();
  say(brMulti?'已进入多选模式。轻点文件夹可把整个文件夹的文件加入转换列表。':'已退出多选模式。');
});
// 选择模式下常驻「全选」：当前文件夹所有文件按 A→Z / 数字小到大勾选。
document.getElementById('brSelAll').addEventListener('click',function(){
  if(!brMulti){say('请先进入多选模式');return;}
  var src=(brRemote!==null)?brRemote:brRaw;
  var fs=src.filter(function(it){return !it.dir;}).sort(mxNatCmp),n=0;
  fs.forEach(function(it){brChecked[it.path]=1;n++;});
  updateTools();
  say(n?('已全选 '+n+' 个文件，按 A 到 Z、数字从小到大排列'):'此文件夹没有文件');
});
// ---- 全选图片 + 批量识别并追加：手机端与电脑端 Ctrl+O 全选同一体验 ----
document.getElementById('brAll').addEventListener('click',function(){
  if(!brMulti){say('请先进入多选模式');return;}
  var src=(brRemote!==null)?brRemote:brRaw,n=0;
  src.forEach(function(it){if(!it.dir&&mxIsImg(it.name)){brChecked[it.path]=1;n++;}});
  updateTools();
  say(n?('已全选 '+n+' 张图片，按文件名数字从小到大识别。'):'此文件夹没有图片');
});
var ocrJob=null,ocrSince=0;
function appendOcrItem(it,idx,total){
  var d=document.createElement('div');
  d.style.cssText='padding:10px 12px;margin:8px 0;border:1px solid #dfe3ea;border-radius:10px;background:#fff';
  var h=document.createElement('div');h.style.fontWeight='600';
  h.textContent='第 '+idx+'/'+total+' 张 '+it.name;d.appendChild(h);
  var t=document.createElement('div');t.style.whiteSpace='pre-wrap';
  t.textContent=it.text||(it.error?('识别失败：'+it.error):'（这张图片没有识别到文字）');
  d.appendChild(t);brRes.appendChild(d);
  say('第 '+idx+'/'+total+' 张 '+it.name+' 已识别，追加 '+String(it.text||'').length+' 字');
}
function pollOcr(id){
  api('/browse_batch_ocr_status?id='+encodeURIComponent(id)+'&since='+ocrSince)
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('识别批次已过期，请重新全选并识别');return;}
      (j.items||[]).forEach(function(it){ocrSince++;appendOcrItem(it,ocrSince,j.total);});
      if(j.running){setTimeout(function(){pollOcr(id);},700);return;}
      var a=document.createElement('a');a.className='dl';
      a.href='/browse_batch_ocr_download?id='+encodeURIComponent(id)+'&k='+encodeURIComponent(CODE);
      a.setAttribute('download','batch_ocr.txt');a.setAttribute('aria-label','下载合并识别文字');
      a.textContent='⬇ 下载合并识别文字';brRes.appendChild(a);
      say('已按顺序追加 '+j.total+' 张图片及识别文字，共 '+ocrSince+' 段。');
      ocrJob=null;
    }).catch(function(){setTimeout(function(){pollOcr(id);},1500);});
}
document.getElementById('brOcr').addEventListener('click',function(){
  var paths=selectedPaths();
  if(!paths.length){say('请先在多选模式里勾选图片，或点全选图片');return;}
  if(ocrJob){say('正在识别上一批，请等完成');return;}
  brRes.innerHTML='';ocrSince=0;
  say('正在按数字顺序逐张识别 '+paths.length+' 个所选文件…');
  api('/browse_batch_ocr',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({paths:paths})}).then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('启动失败：'+(j.error||'未知错误'));return;}
      ocrJob=j.id;say('已开始：'+j.total+' 张图片，识别一张就追加一张文字。');
      pollOcr(j.id);
    }).catch(function(e){say('启动失败：'+e);});
});
function onSearch(){
  var q=brSearch.value.trim(), seq=sNavSeq;
  if(brDeep.checked&&q&&brCur){
    clearTimeout(sTimer);
    sTimer=setTimeout(function(){
      if(seq!==sNavSeq)return;
      say('正在搜索子目录，请稍候…');
      api('/browse_search?p='+encodeURIComponent(brCur)+'&q='+encodeURIComponent(q))
        .then(function(r){return r.json();}).then(function(j){
          if(seq!==sNavSeq)return;
          if(!j.ok){say('搜索失败：'+(j.error||'未知错误'));return;}
          brRemote=sortItems(j.items||[]);applyFilter();
          if(j.truncated)say('仅显示前 '+brRemote.length+' 项。');
        }).catch(function(){say('搜索失败：网络错误');});
    },300);
  }else{brRemote=null;applyFilter();}
}
brSearch.addEventListener('input',onSearch);
brDeep.addEventListener('change',onSearch);
document.getElementById('brSearchClear').addEventListener('click',function(){
  brSearch.value='';brRemote=null;applyFilter();brSearch.focus();
});
function showDownloads(items,zip){
  brDown.innerHTML='';
  items.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');
    a.href='/download/'+encodeURIComponent(r.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);
    a.setAttribute('aria-label','下载 '+r.name);
    a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name;
    brDown.appendChild(a);
  });
  say((zip?'打包下载':'仅下载')+'已准备好 '+items.length+' 个源文件');
}
function doDownload(zip,paths){
  if(!paths){paths=selectedPaths();}
  if(!paths.length){say('请先选中文件');return;}
  if(zip&&paths.length<2){say('打包下载需要至少两个文件');return;}
  say('正在准备'+(zip?'打包下载':'仅下载')+'…');
  api('/download_only',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({paths:paths,zip:zip})}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok||!(j.items||[]).length){say('准备失败：'+(j.error||'没有可用文件'));return;}
    showDownloads(j.items,zip);
  }).catch(function(e){say('准备失败：'+e);});
}
document.getElementById('brOnly').addEventListener('click',function(){doDownload(false);});
document.getElementById('brZip').addEventListener('click',function(){doDownload(true);});
function showOnly(paths){
  var b=document.createElement('button');b.type='button';b.className='dl dlbtn';
  b.textContent='仅下载原图';b.setAttribute('aria-label','仅下载原图');
  b.addEventListener('click',function(){doDownload(false,paths);});
  brRes.appendChild(b);
}
function renderResults(rs,noText){
  brRes.innerHTML='';
  rs.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');
    a.href='/download/'+encodeURIComponent(r.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);a.setAttribute('aria-label','下载 '+r.name);
    a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name;
    brRes.appendChild(a);
  });
  say(rs.length?('转换完成，共 '+rs.length+' 个成品。'):'转换结束，但没有生成文件。');
  if(noText&&noText.length)showOnly(noText);
}
function pollJob(id){
  api('/status?job='+encodeURIComponent(id)).then(function(r){return r.json();}).then(function(s){
    if(s.error){say(s.error);return;}
    if(s.state==='no_text'){
      say(s.msg||'所选图片没有可识别文字，未生成空文档。');
      if((s.no_text_paths||[]).length)showOnly(s.no_text_paths);
      return;
    }
    if(s.state==='running'||s.state==='pending'){
      say('正在转换：'+(s.msg||'')+' '+Math.round((s.ratio||0)*100)+'%');
      setTimeout(function(){pollJob(id);},900);return;
    }
    renderResults(s.results||[],s.no_text_paths||[]);
  }).catch(function(){setTimeout(function(){pollJob(id);},1500);});
}
function brOpts(){var o={};document.querySelectorAll('#br_opts input[data-opt]').forEach(function(c){o[c.dataset.opt]=c.checked;});return o;}
document.getElementById('brConvert').addEventListener('click',function(){
  var paths=selectedPaths();
  if(!paths.length){say('请先选中文件');return;}
  if(SINGLE&&paths.length>1){say('一次只处理一个文件，已取第一个');paths=paths.slice(0,1);}
  say('正在把 '+paths.length+' 个文件加入转换列表并开始转换…');
  var body=JSON.stringify({paths:paths,fmt:brFmt.value,mode:'single',zip:false,opts:brOpts()});
  if(window.mxResetOpts)mxResetOpts();  // 勾选一次性：请求体已带走当时的选择
  api('/convert_paths',{method:'POST',headers:{'Content-Type':'application/json'},body:body})
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('转换未启动：'+(j.error||'未知错误'));return;}
      say('已加入 '+j.count+' 个文件并开始转换，请稍候…');
      brRes.innerHTML='';brDown.innerHTML='';pollJob(j.id);
    }).catch(function(e){say('转换未启动：'+e);});
});
document.getElementById('brPick').addEventListener('click',function(){
  var paths=selectedPaths();
  if(!paths.length){say('请先选中要转换的书');return;}
  if(SINGLE&&paths.length>1){say('一次只处理一个文件，已取第一个');paths=paths.slice(0,1);}
  api('/browse_pick',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({paths:paths})}).then(function(r){return r.json();}).then(function(j){
    if(!j.ok||!(j.items||[]).length){say('导入失败：'+(j.error||'没有可用文件'));return;}
    say('已加入转换列表 '+j.items.length+' 个文件，正在打开转换页…');
    location.href=location.pathname.replace(/files.*$/,'')+'?k='+encodeURIComponent(CODE)+'&from=files';
  }).catch(function(e){say('导入失败：'+e);});
});
// 打开即直接显示所有磁盘与常用文件夹，不需要任何二次确认；默认是浏览态而非选择态。
__PV_JS__
loadRoots();
</script>
</body>
</html>
"""


READ_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title></title>
<style>
*{box-sizing:border-box}
/* 阅读字体：与电脑版「设置 → 常规 → 字号」共用同一份 settings.json；
   __FONT_PX__ / __FONT_LH__ / __FONT_FACE__ 由服务端按当前设置注入。
   只作用于正文 #body，工具条与面板字号保持固定，键盘/读屏操作不受影响。 */
:root{--rdSize:__FONT_PX__px;--rdLh:__FONT_LH__;--rdFace:__FONT_FACE__}
body{margin:0;padding:16px 14px 60px;font:18px/1.9 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f7f7f5;color:#1b1b1f}
h1{font-size:20px;margin:0 0 8px;word-break:break-all}
h1:empty{display:none}
h2{font-size:17px;margin:0 0 8px}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
.bar button,.bar a{flex:1;min-width:110px;padding:12px;border-radius:10px;border:1px solid #c9ced8;background:#fff;color:#0b63c5;font-size:16px;text-align:center;text-decoration:none;cursor:pointer}
.bar button:focus,.bar a:focus,.panel button:focus,.panel input:focus{outline:3px solid #0a7a3f;outline-offset:2px}
[hidden]{display:none!important}
#stat{font-size:14px;color:#0b63c5;white-space:pre-wrap;margin:6px 0;padding:8px;border-radius:10px;background:#eaf2fd}
#stat:empty{display:none}
#prog{font-size:13px;color:#8a90a0;margin:0 0 6px;padding:0 4px}
#prog:empty{display:none}
.panel{background:#fff;border:1px solid #d8dde6;border-radius:12px;padding:12px;margin:0 0 12px}
.panel button{display:block;width:100%;padding:10px;margin:6px 0;border:1px solid #c9ced8;border-radius:9px;background:#f4f8ff;color:#0b63c5;font-size:16px;text-align:left;cursor:pointer}
.panel input{width:100%;padding:10px;border:1px solid #c9ced8;border-radius:9px;font-size:16px}
.hide{display:none}
#body{background:#fff;border-radius:14px;padding:18px 16px;box-shadow:0 2px 10px rgba(0,0,0,.06);min-height:200px;font-size:var(--rdSize);line-height:var(--rdLh);font-family:var(--rdFace)}
#body p{margin:0 0 14px;white-space:pre-wrap;word-break:break-word}
#body img{display:block;max-width:100%;height:auto;margin:14px auto;border-radius:8px}
.fontrow{display:flex;align-items:center;gap:10px;margin:10px 0;font-size:15px}
.fontrow label{flex:none;min-width:64px}
.fontrow input[type=range]{flex:1;min-width:0}
.fontrow select{flex:1;min-width:0;padding:9px;border:1px solid #c9ced8;border-radius:9px;font-size:16px;background:#fff}
.fontval{flex:none;min-width:52px;text-align:right;color:#0b63c5;font-weight:600}
.tip{font-size:14px;color:#5c6270}
body.full{padding:0}
body.full #title,body.full #mxAppBar,body.full #mxTaskWin{display:none!important}
body.full #tools{position:sticky;top:0;z-index:5;margin:0;padding:8px;background:#f7f7f5;border-bottom:1px solid #d8dde6}
/* 状态行与识别进度只留给读屏播报，不占可见版面。 */
body.full #stat,body.full #prog{position:absolute!important;width:1px;height:1px;margin:0;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
body.full #panels,body.full #body{margin-left:12px;margin-right:12px}
body.full #body{border-radius:0;box-shadow:none;min-height:calc(100vh - 120px)}
/* 进入阅读即全屏纯正文：工具条收起，点屏幕任意处或按 Esc 唤出。 */
body.full.hideui #tools,body.full.hideui #panels{display:none!important}
body.full.hideui #body{margin:0;padding:16px 14px 60px;min-height:100vh}
/* 书库按钮不放进全屏按钮组。 */
body.full #libBtn{display:none}
/* 原图面板：图片输入时与识别文字同屏显示完整原图；纯正文全屏下也不隐藏，
   读屏对象浏览随时能到达「全屏显示原图」按钮。 */
#origBox{background:#fff;border:1px solid #d8dde6;border-radius:12px;padding:10px;margin:0 0 12px}
#origBox.hide{display:none!important}
body.full.hideui #origBox{display:block!important}
.origbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.origname{flex:1;min-width:0;word-break:break-all;font-size:15px;color:#1b1b1f}
.origbtn{padding:9px 10px;border-radius:9px;border:1px solid #c9ced8;background:#f0f5fc;color:#0b63c5;font-size:15px;cursor:pointer}
#origImg{display:block;max-width:100%;max-height:70vh;height:auto;margin:0 auto;border-radius:8px}
body.origcssfull #origBox{position:fixed;left:0;top:0;right:0;bottom:0;z-index:99;margin:0;border-radius:0;background:#000;display:flex!important;flex-direction:column;justify-content:center;padding:0}
body.origcssfull .origbar,#origBox:fullscreen .origbar{padding:8px;background:#000;justify-content:center}
body.origcssfull .origname,#origBox:fullscreen .origname{color:#fff;text-align:center;flex:0 1 auto}
body.origcssfull #origImg,#origBox:fullscreen #origImg{max-height:calc(100vh - 70px);max-width:100vw;object-fit:contain;border-radius:0}
#origBox:fullscreen{background:#000;display:flex!important;flex-direction:column;justify-content:center;padding:0}
</style>
</head>
<body class="full hideui">
<h1 id="title"></h1>
<div class="bar" id="tools">
  <a id="back" aria-label="返回">← 返回</a>
  <button id="fullBtn" type="button" aria-label="全屏阅读">全屏阅读</button>
  <button id="tocBtn" type="button" aria-label="章节目录">章节目录</button>
  <button id="bmBtn" type="button" aria-label="跳到书签">跳到书签</button>
  <button id="findBtn" type="button" aria-label="查找">查找</button>
  <button id="fontBtn" type="button" aria-label="阅读字体设置">阅读字体</button>
  <button id="bmAdd" type="button" aria-label="添加书签">添加书签</button>
  <button id="libBtn" type="button" hidden aria-label="加入到书库">加入到书库</button>
</div>
<div id="stat" aria-live="polite"></div>
<div id="prog" class="tip" aria-hidden="true"></div>
<div id="panels">
  <div id="tocBox" class="panel hide" aria-label="章节目录">
    <div id="tocList"></div>
  </div>
  <div id="bmBox" class="panel hide" aria-label="书签">
    <input id="bmName" type="text" aria-label="书签名称">
    <div id="bmList"></div>
  </div>
  <div id="findBox" class="panel hide" aria-label="查找">
    <input id="findTerm" type="text" aria-label="查找关键词" placeholder="查找关键词">
    <div id="findList"></div>
  </div>
  <div id="fontBox" class="panel hide" aria-label="阅读字体设置">
    <div class="fontrow"><label for="fontSize">字号</label>
      <input id="fontSize" type="range" min="6" max="24" step="1" value="__FONT_PT__"
             aria-label="正文字号，磅">
      <span class="fontval" id="fontSizeVal">__FONT_PT__ 磅</span></div>
    <div class="fontrow"><label for="fontLh">行距</label>
      <input id="fontLh" type="range" min="1.4" max="2.6" step="0.1" value="__FONT_LH__"
             aria-label="正文行距">
      <span class="fontval" id="fontLhVal">__FONT_LH__</span></div>
    <div class="fontrow"><label for="fontFace">字体</label>
      <select id="fontFace" aria-label="正文字体">
        <option value="system">系统默认</option><option value="song">宋体</option>
        <option value="hei">黑体</option><option value="kai">楷体</option>
        <option value="mono">等宽</option>
      </select></div>
    <p class="tip">与电脑版共用同一份阅读字体设置，改动会同步到电脑端。</p>
  </div>
</div>
<div id="origBox" class="hide" aria-label="原图">
  <div class="origbar">
    <span id="origName" class="origname"></span>
    <button id="origFullBtn" type="button" class="origbtn" aria-label="全屏显示原图">全屏显示原图</button>
  </div>
  <img id="origImg" alt="原图">
</div>
<div id="body" aria-label="正文"></div>
<script>
var CODE="__CODE__", JID="", NEXT=0, TOTAL=0, TIMER=null, LAST="", CURP=null,
    BASE=location.pathname.replace(/\/[^\/]*$/,'/'), TOC=[], TOCSIG='', BOOKMARKS=[], CURBI=0,
    FULL=true, COLLAPSED=true, IDLE=null,
    RET=(function(){var v=qs('src');return (v==='lib'||v==='bm')?v:'';})(),
    SRC=RET,   // 有效进度来源：浏览磁盘命中书库时由 /read_start 提升为 lib
    STARTBI=(function(){var v=parseInt(qs('bi'),10);return isNaN(v)||v<0?-1:v;})(),
    READYBI=-1, HASBLOCKS=false, FOCUSED=false, WAITSHARED=false,
    AUTOTRIED=false,
    READING=false, RTIMER=null, LASTSTATE='running', POSTM=0,
    INTERACTED=false, REFOCUS=null, PARA_MIN=60, PARA_MAX=140;
var STS='/read_status?j=', IMG='/read_img?j=', START='/read_start', STOP='/read_stop',
    BMLIST='/bookmark_list?j=', BMADD='/bookmark_add', BMDEL='/bookmark_del', POS='/read_pos',
    LIBJOIN='/library_join', FIND='/read_search?j=', FONTSET='/read_font',
    RDPT=__FONT_PT__, RDLH=__FONT_LH__, RDFACE="__FONT_FACE_KEY__",
    RDCSS={"system":'__FONT_FACE__',"song":'"SimSun","Songti SC","Noto Serif CJK SC",serif',
           "hei":'"SimHei","Heiti SC","Microsoft YaHei",sans-serif',
           "kai":'"KaiTi","Kaiti SC","STKaiti",serif',
           "mono":'"Consolas","Courier New",monospace'};
function api(path,opt){return fetch(path+(path.indexOf('?')<0?'?':'&')+'k='+encodeURIComponent(CODE),opt);}
function qs(n){var m=new RegExp('[?&]'+n+'=([^&]*)').exec(location.search);return m?decodeURIComponent(m[1].replace(/\+/g,' ')):'';}
function say(s){if(s===LAST)return;LAST=s;document.getElementById('stat').textContent=s;}
function prog(s){document.getElementById('prog').textContent=s||'';}
// 阅读位置按书保存在电脑端，下次打开或刷新时自动回到这里（块序号 bi）。
function savePos(bi,force){
  if(!JID)return;
  var now=Date.now();
  if(!force&&now-POSTM<3000)return;
  POSTM=now;
  api(POS,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({j:JID,bi:bi,src:SRC,t:Date.now()/1000})}).catch(function(){});
}
function blocks(){return document.querySelectorAll('#body [data-bi]');}
function elBi(el){return parseInt(el.getAttribute('data-bi'),10)||0;}
// 打开即把焦点直接放到正文，并从书签/章节/上次位置定位开始读（无障碍阅读标准做法）。
function focusAt(bi){
  var auto=(STARTBI<0), els=blocks(), el=null, passed=false;
  for(var i=0;i<els.length;i++){if(elBi(els[i])<=bi)el=els[i];else{passed=true;break;}}
  if(!el)el=els[0];
  if(!el)return;
  // 目标段在后面还没取到（缓存命中后按批取回、或大书首次加载）：等下一批再定位，
  // 不要先停在前面的旧位置，否则上次进度或书签在后面的书打开会跳不到位。
  // 仍在识别、或缓存命中后还有后续批次未取完时，都等下一批再定位。
  // 自动恢复：目标块没到就直接放弃，不等后续批次；越界时也不能落到最后一块。
  // 显式书签/章节/目录跳转仍按原语义等后续批次到位后定位。
  var wait=auto?true:(LASTSTATE==='running'||NEXT<TOTAL);
  if(!passed&&wait&&elBi(el)<bi)return;
  FOCUSED=true;CURBI=elBi(el);
  try{el.scrollIntoView({block:'start'});}catch(e){}
  try{el.focus({preventScroll:true});}catch(e){}
  savePos(CURBI,true);
  // 读屏在页面刚打开时会把虚拟光标放到文档开头；等页面稳定后把焦点再落到
  // 正文一次，保证一打开就朗读正文。用户一旦开始操作就不再重试，绝不抢焦点。
  if(!INTERACTED&&!REFOCUS){
    REFOCUS=setTimeout(function(){
      REFOCUS=null;
      if(INTERACTED||!FOCUSED||!HASBLOCKS)return;
      var es=blocks(), e2=null;
      for(var k=0;k<es.length;k++){if(elBi(es[k])<=CURBI)e2=es[k];else break;}
      if(!e2)e2=es[0];
      if(!e2)return;
      try{e2.scrollIntoView({block:'start'});}catch(err){}
      try{e2.focus({preventScroll:true});}catch(err){}
    },1100);
  }
}
function maybeFocus(){
  if(FOCUSED||!HASBLOCKS||READYBI<0||!JID)return;
  // 自动恢复位置只在打开后第一批正文到位时尝试一次；用户已操作或已试过就不再移动视图，
  // 避免识别/共用进度换算结果迟到时整页自己飘到很远。显式 bi 跳转不受此限制。
  if(STARTBI<0&&(INTERACTED||AUTOTRIED))return;
  if(STARTBI<0)AUTOTRIED=true;
  focusAt(STARTBI>=0?STARTBI:READYBI);
}
// 视图跟随：只由读屏「从当前焦点开始朗读」手势或 Ctrl+Alt+R 快捷键触发；页面无按钮、无功能标题、无长提示。
function readFrom(el){
  var bi=elBi(el);CURBI=bi;FOCUSED=true;
  try{el.scrollIntoView({block:'center'});}catch(e){}
  try{el.focus({preventScroll:true});}catch(e){}
  savePos(bi);
  var t=(el.tagName==='IMG')?2200:
        Math.max(1200,Math.min(45000,String(el.textContent||'').length*220));
  RTIMER=setTimeout(stepReading,t);
}
function nextBlock(){
  var els=blocks(), ae=document.activeElement, idx=-1;
  for(var i=0;i<els.length;i++){if(els[i]===ae){idx=i;break;}}
  if(idx>=0)return els[idx+1]||null;
  for(var j=0;j<els.length;j++){if(elBi(els[j])>=CURBI)return els[j];}
  return null;
}
function stepReading(){
  if(!READING)return;
  var el=nextBlock();
  if(!el){
    if(LASTSTATE==='running'||LASTSTATE==='pending'){
      RTIMER=setTimeout(stepReading,900);return;   // 还在识别，等新段落出现继续读
    }
    savePos(CURBI,true);stopReading();return;
  }
  readFrom(el);
}
function startReading(){
  if(READING)return;READING=true;
  var ae=document.activeElement;
  if(ae&&ae.getAttribute&&ae.getAttribute('data-bi')!==null){
    // 当前段正在由读屏朗读，等它读完再从下一段接着往下，不抢朗读。
    var w=Math.max(1200,Math.min(45000,String(ae.textContent||'').length*220));
    RTIMER=setTimeout(stepReading,w);
  }else{
    var els=blocks(), el=null;
    for(var i=0;i<els.length;i++){if(elBi(els[i])>=CURBI){el=els[i];break;}}
    if(!el)el=els[0];
    if(el)readFrom(el);else RTIMER=setTimeout(stepReading,900);
  }
}
function stopReading(){
  READING=false;if(RTIMER){clearTimeout(RTIMER);RTIMER=null;}
}
// 段落聚合：服务端按原文行逐块推送，若一行一个 <p>，手机上每个焦点只有两三个字
// 或一整段被拆碎，读屏划动完全不像 Word / 网页文章的正常排版。这里把连续的行
// 边显示边并进同一个段落，遇到空行、句末且够长、或达到正常段落长度才另起一段。
// 段落仍带 data-bi（段落起始块的块序号），书签/章节/阅读位置用的坐标完全不变。
function addText(s,bi){
  var body=document.getElementById('body'), str=String(s), parts=str.split('\n');
  // 服务端每行一个块且行尾带 \n：块内换行只是行分隔，不是段落边界；
  // 只有整块都是空白（原文空行）才结束段落。
  if(!str.replace(/[\r\n\t ]/g,'')){CURP=null;return;}
  for(var i=0;i<parts.length;i++){
    var line=parts[i].replace(/\r+$/,'').replace(/^[\t ]+/,'');
    if(!line)continue;
    if(!CURP){
      CURP=document.createElement('p');CURP.setAttribute('data-bi',bi);
      CURP.setAttribute('tabindex','-1');body.appendChild(CURP);
    }
    var prev=CURP.textContent||'';
    var sep=(/[A-Za-z0-9]$/.test(prev)&&/^[A-Za-z0-9]/.test(line))?' ':'';
    CURP.appendChild(document.createTextNode(sep+line));
    var len=(CURP.textContent||'').length;
    var endish=/[。！？!?；;]["'»”’)]?$/.test(line);
    if(len>=PARA_MAX||(endish&&len>=PARA_MIN))CURP=null;
  }
}
function addImg(b,bi){
  var im=document.createElement('img');
  im.src=IMG+JID+'&n='+b.n+'&k='+encodeURIComponent(CODE);
  im.alt=b.alt||'插图';im.loading='lazy';im.setAttribute('data-bi',bi);
  im.setAttribute('tabindex','-1');
  document.getElementById('body').appendChild(im);CURP=null;
}
function goTo(bi,label){
  var el=document.querySelector('#body [data-bi="'+bi+'"]');
  if(!el){
    // 相邻文字块可能合并在同一段落里，退到最近的文字块，坐标仍是同一套 bi。
    var els=document.querySelectorAll('#body [data-bi]');
    for(var i=0;i<els.length;i++){
      var v=parseInt(els[i].getAttribute('data-bi'));
      if(v<=bi)el=els[i];else break;
    }
  }
  if(!el){say('该位置还在识别中，请稍候再跳。');return;}
  CURBI=bi;FOCUSED=true;
  el.scrollIntoView({block:'start'});
  try{el.focus({preventScroll:true});}catch(e){}
  savePos(bi,true);
  // 只跳转并把光标放到正文，读屏从该处开始朗读；不播报跳转提示、不自动起读、不抢朗读。
  if(READING)stopReading();
}
function curBi(){
  var ae=document.activeElement;
  if(ae&&ae.getAttribute&&ae.getAttribute('data-bi')!==null&&ae.getAttribute('data-bi')!==undefined)
    return parseInt(ae.getAttribute('data-bi'));
  // 页面隐藏/离开时布局已不可靠，不再按可见位置猜，直接用权威的当前位置，
  // 否则会把错误的靠后块序号写回共用进度与网页书签。
  return CURBI;
}
function renderToc(items){
  TOC=items||[];var sig=JSON.stringify(TOC);
  var btn=document.getElementById('tocBtn'), box=document.getElementById('tocBox'),
      list=document.getElementById('tocList');
  if(!TOC.length){
    btn.setAttribute('aria-label','章节目录');
    if(!box.contains(document.activeElement))box.classList.add('hide');
    TOCSIG=sig;list.innerHTML='';return;
  }
  btn.setAttribute('aria-label','章节目录');
  // 边识别边读时目录会逐章变长；内容未变就不重建，避免把焦点从目录按钮上抢走。
  if(sig===TOCSIG)return;
  TOCSIG=sig;
  var ae=document.activeElement, idx=-1;
  if(list.contains(ae))idx=Array.prototype.indexOf.call(list.children,ae);
  list.innerHTML='';
  for(var i=0;i<TOC.length;i++){(function(it,i){
    var b=document.createElement('button');b.type='button';
    b.textContent=it.title;
    b.addEventListener('click',function(){goTo(it.bi,it.title);});
    list.appendChild(b);
  })(TOC[i],i);}
  if(idx>=0&&list.children.length>idx){try{list.children[idx].focus({preventScroll:true});}catch(e){}}
}
function renderBookmarks(items){
  BOOKMARKS=items||[];var box=document.getElementById('bmList');box.innerHTML='';
  if(!BOOKMARKS.length){var t=document.createElement('p');t.className='tip';t.textContent='暂无书签';box.appendChild(t);return;}
  BOOKMARKS.forEach(function(it){
    var b=document.createElement('button');b.type='button';
    b.textContent=it.name;
    b.addEventListener('click',function(){goTo(it.bi,it.name);});
    box.appendChild(b);
    var d=document.createElement('button');d.type='button';d.textContent='删除';
    d.setAttribute('aria-label','删除');
    d.addEventListener('click',function(){
      api(BMDEL,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({j:JID,id:it.id})}).then(function(r){return r.json();}).then(function(j){
          if(j.ok){renderBookmarks(j.items);say('已删除书签。');}
          else say('删除书签未完成：'+(j.error||'请稍后重试'));
        }).catch(function(){say('删除书签未完成，请稍后重试');});
    });
    box.appendChild(d);
  });
}
// 书库归属按钮：只在非全屏阅读下出现（CSS 控制），未读出状态前不可操作。
// 书内查找：与桌面端 Ctrl+F 同口径——在当前打开的这本书正文里搜，
// 列出命中与上下文，点命中即跳到该处并把光标放到正文；边识别边搜只覆盖已识别部分。
function doFind(){
  var autoFirst=(window.__findAutoFirst===true);
  window.__findAutoFirst=false;
  if(!JID){say('还在打开这本书，请稍候再查找。');return;}
  var term=document.getElementById('findTerm').value||'';
  if(!term.trim()){say('请输入要查找的文字。');return;}
  say('正在查找…');
  api(FIND+encodeURIComponent(JID)+'&q='+encodeURIComponent(term))
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('查找失败：'+(j.error||'请稍后重试'));return;}
      var hits=j.hits||[];
      renderFind(hits,j.scanned||0);
      if(!hits.length){say('没有找到「'+term+'」。');return;}
      var more=(j.state==='running')?'（已识别部分）':'';
      if(autoFirst){
        // 与桌面端一致：查找框回车直接跳到第一处开始阅读，并清空搜索框、收起面板。
        goTo(hits[0].bi);
        say('已定位到第 1 处，共 '+hits.length+' 处'+more+'。');
        clearFindAfterJump();
        return;
      }
      say('找到 '+j.hits.length+' 处'+more+'。');
    }).catch(function(){say('查找失败，请稍后重试');});
}
function clearFindAfterJump(){
  var inp=document.getElementById('findTerm');if(inp)inp.value='';
  var box=document.getElementById('findBox');if(box)box.classList.add('hide');
}
function renderFind(hits,scanned){
  var list=document.getElementById('findList');list.innerHTML='';
  hits.forEach(function(h,i){
    var b=document.createElement('button');b.type='button';
    var ctx=String(h.text||'').replace(/\s+/g,' ').trim();
    b.textContent='第 '+(i+1)+' 处：'+ctx;
    b.setAttribute('aria-label',ctx||('第 '+(i+1)+' 处'));
    b.addEventListener('click',function(){
      goTo(h.bi);
      say('已定位到第 '+(i+1)+' 处，共 '+hits.length+' 处。');
      clearFindAfterJump();
    });
    list.appendChild(b);
  });
}
function setLib(v){
  var b=document.getElementById('libBtn');if(!b)return;
  b.hidden=false;b.disabled=false;b.dataset.inlib=v?'1':'';
  b.textContent=v?'从书库中移除':'加入到书库';
  b.setAttribute('aria-label',v?'从书库中移除':'加入到书库');
}
function loadBookmarks(retry){
  api(BMLIST+encodeURIComponent(JID)).then(function(r){return r.json();}).then(function(j){
    if(j.ok){renderBookmarks(j.items);setLib(!!j.in_library);
      // 共用进度还换算不出块序号时先不定位，等会话完成后由 render 再取，
      // 免得先落在开头再把共用进度写成 0。
      if(j.shared_pending&&!retry){WAITSHARED=true;return;}
      WAITSHARED=false;
      // 迟到的共用进度只更新数据，绝不移动已经稳定下来的视图：
      // 用户已经开始在第一页读，不能因为识别完成才算出上次位置就自己飘走。
      if(retry){READYBI=Math.max(0,parseInt(j.last_bi,10)||0);return;}
      READYBI=(STARTBI>=0?0:Math.max(0,parseInt(j.last_bi,10)||0));maybeFocus();}
    else{setLib(false);WAITSHARED=false;READYBI=0;maybeFocus();}
  }).catch(function(){setLib(false);WAITSHARED=false;READYBI=0;maybeFocus();});
}
function render(j){
  var bi=NEXT;
  (j.blocks||[]).forEach(function(b){if(b.t==='img')addImg(b,bi);else addText(b.s||'',bi);bi++;});
  NEXT=j.next||NEXT;if(typeof j.total==='number')TOTAL=j.total;
  if(j.toc)renderToc(j.toc);
  LASTSTATE=j.state||'running';
  HASBLOCKS=blocks().length>0;
  if(WAITSHARED&&TOTAL>0)loadBookmarks(true);
  maybeFocus();
  var s=j.msg||'';
  // 服务端每次最多返回一批段落。缓存命中的书可能一次就识别完（state=done），
  // 但总数超过一批时仍要继续取完，否则只显示前面一批，后面的正文与书签跳不到。
  var more=(typeof j.next==='number'&&typeof j.total==='number'&&j.next<j.total);
  if(j.state==='running'||more){
    // 识别进度只做视觉提示，不进 aria-live，避免读屏被反复打断、正文读不出来。
    prog(j.state==='running'?(j.pages?('第 '+j.page+'/'+j.pages+' 页'):'正在阅读…'):'');
    TIMER=setTimeout(poll,more?60:900);
  }else{
    prog('');
    if(j.state==='done'){LAST='';document.getElementById('stat').textContent='';}
    else say(j.state==='stopped'?'已停止。':
        j.state==='error'?('读取失败：'+String(s||'请返回重试').slice(0,40)):(s||'正在准备…'));
    // 书库 / 书签入口：会话读完后坐标稳定，及时把共用进度写回，
    // 不等离开页面的 pagehide（迟到请求也不会覆盖新页面的进度）。
    if(SRC&&FOCUSED)savePos(curBi(),true);
  }
}
function poll(){
  api(STS+encodeURIComponent(JID)+'&from='+NEXT).then(function(r){return r.json();}).then(function(j){
    if(j.error){say('出错：'+j.error);return;}render(j);
  }).catch(function(){TIMER=setTimeout(poll,1500);});
}
function showError(msg){
  var b=document.getElementById('body');if(!b||b.textContent.trim())return;
  b.textContent='';var p=document.createElement('p');p.textContent=msg;p.setAttribute('tabindex','-1');
  b.appendChild(p);try{p.focus({preventScroll:true});}catch(e){}
}
// ---- 图片输入：点开即显示完整原图，可快捷键/读屏对象浏览到全屏 ----
var origBox=document.getElementById('origBox'), origImg=document.getElementById('origImg'),
    origName=document.getElementById('origName'),
    origFullBtn=document.getElementById('origFullBtn'),
    origCssFull=false, origLast='', ORIGURL='/browse_image?p=';
function mxIsImgPath(p){return /\.(png|jpg|jpeg|jpe|jfif|bmp|gif|tif|tiff|webp|ico|cur|avif|heic|heif)$/i.test(String(p||''));}
function origAnnounce(s){if(s===origLast)return;origLast=s;say(s);}
function showOriginal(p,force){
  if(!origBox||!(force||mxIsImgPath(p)))return;
  var n=String(p).split(/[\\\/]/).pop();
  origImg.src=ORIGURL+encodeURIComponent(p)+'&k='+encodeURIComponent(CODE);
  origImg.alt=n+' 的完整原图';
  origName.textContent='原图：'+n;
  origBox.setAttribute('aria-label','原图：'+n);
  origBox.classList.remove('hide');
  origAnnounce('已显示原图：'+n+'。按 Ctrl+Alt+F 或 F11 全屏显示原图，按 F7 定位到原图。');
}
// 图片打开后原图常驻显示，不提供也不需要提供「关闭图片」按钮；
// F7 只负责定位 / 重新显示原图，绝不会把图片关掉。
function origFocus(){
  if(!origBox)return;
  if(origBox.classList.contains('hide')){
    var p=qs('p');
    if(!p){say('未指定图片。');return;}
    showOriginal(p,true);
  }else{
    if(origIsFull())origExit();
    origAnnounce('原图已显示。按 Ctrl+Alt+F 或 F11 全屏显示原图。');
    if(origFullBtn){try{origFullBtn.focus();}catch(e){}}
  }
}
function origIsFull(){return !!(document.fullscreenElement||document.webkitFullscreenElement)||origCssFull;}
function origSyncBtn(){if(!origFullBtn)return;var on=origIsFull();
  origFullBtn.textContent=on?'退出全屏':'全屏显示原图';
  origFullBtn.setAttribute('aria-label',on?'退出全屏':'全屏显示原图');}
function origCss(){origCssFull=true;document.body.classList.add('origcssfull');
  origSyncBtn();origAnnounce('已全屏');}
function origExit(){
  if(document.fullscreenElement||document.webkitFullscreenElement){
    try{(document.exitFullscreen||document.webkitExitFullscreen).call(document);}catch(e){}
  }
  origCssFull=false;document.body.classList.remove('origcssfull');
  origSyncBtn();origAnnounce('已退出全屏');
}
function origToggleFull(){
  if(!origBox||origBox.classList.contains('hide'))return;
  if(origIsFull()){origExit();return;}
  var req=origBox.requestFullscreen||origBox.webkitRequestFullscreen;
  if(req){
    try{var r=req.call(origBox);
      if(r&&r.then)r.then(function(){origSyncBtn();origAnnounce('已全屏');},function(){origCss();});
      else{origSyncBtn();origAnnounce('已全屏');}
      return;}catch(e){}
  }
  origCss();
}
if(origFullBtn)origFullBtn.addEventListener('click',origToggleFull);
document.addEventListener('fullscreenchange',function(){
  if(document.fullscreenElement||document.webkitFullscreenElement){origSyncBtn();origAnnounce('已全屏');}
  else{origCssFull=false;document.body.classList.remove('origcssfull');origSyncBtn();origAnnounce('已退出全屏');}
});
function begin(){
  var p=qs('p');
  if(!p){say('未指定要打开的文件。');showError('无法打开这本书：未指定文件。');return;}
  var name=p.split(/[\\\/]/).pop();
  document.getElementById('title').textContent=name;document.title=name;
  // 从主屏幕打开时，应用栏标题跟随当前书名（过长仍显示应用名，避免截断）。
  var ab=document.getElementById('mxAppTitle');
  if(ab&&name&&name.length<=14)ab.textContent=name;
  if(STARTBI>=0)READYBI=0;
  if(RET){var bk=document.getElementById('back');bk.textContent='← 返回';bk.setAttribute('aria-label','返回');}
  api(START,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({p:p,src:RET})})
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('启动失败：'+(j.error||'未知错误'));showError('无法打开这本书：'+(j.error||'未知错误'));return;}
      // 浏览电脑磁盘打开的书若命中书库，服务端把有效来源提升为 lib，
      // 从书库最后退出时的共用进度接着读，后续进度也写回共用进度。
      if(j.shared)SRC=j.src||'lib';
      JID=j.id;showOriginal(p,j.image);loadBookmarks();poll();
    }).catch(function(e){say('启动失败：'+e);showError('无法打开这本书：'+e);});
}
// 返回手势/按钮都回到打开这本书的那一层文件夹，像文件管理器一样。
// 用原始来源 RET 判定返回目标：命中书库的磁盘书仍回磁盘浏览页。
function goBack(){
  if(history.length>1)history.back();
  else location.href=BASE+(RET?'library':'files')+'?k='+encodeURIComponent(CODE);
}
document.getElementById('back').addEventListener('click',function(e){e.preventDefault();goBack();});
document.getElementById('tocBtn').addEventListener('click',function(){
  var box=document.getElementById('tocBox');
  if(!TOC.length){say('本书没有目录。');return;}
  var show=box.classList.contains('hide');box.classList.toggle('hide',!show);
  say(show?'章节目录已展开。':'章节目录已收起。');
});
document.getElementById('bmBtn').addEventListener('click',function(){
  var box=document.getElementById('bmBox');
  var show=box.classList.contains('hide');box.classList.toggle('hide',!show);
  if(show)loadBookmarks();
  say(show?'书签已展开。':'书签已收起。');
});
document.getElementById('findBtn').addEventListener('click',function(){
  var box=document.getElementById('findBox');
  var show=box.classList.contains('hide');box.classList.toggle('hide',!show);
  if(show){try{document.getElementById('findTerm').focus();}catch(e){}}
  say(show?'查找已展开。':'查找已收起。');
});
document.getElementById('findTerm').addEventListener('keydown',function(e){
  if(e.key==='Enter'){
    e.preventDefault();
    window.__findAutoFirst=!e.shiftKey;doFind();
  }else if(e.key==='ArrowDown'||e.key==='Down'){
    var first=document.querySelector('#findList button');
    if(first){e.preventDefault();first.focus();}
  }
});
// 阅读字体设置：与电脑版共用 settings.json。服务端已按电脑端当前设置注入
// 初始值；网页端改字号/行距/字体即时生效，并写回同一份设置。
function applyFont(pt,lh,face){
  var css=RDCSS[face]||RDCSS.system;
  document.documentElement.style.setProperty('--rdSize',Math.round(pt*4/3)+'px');
  document.documentElement.style.setProperty('--rdLh',lh);
  document.documentElement.style.setProperty('--rdFace',css);
  var a=document.getElementById('fontSizeVal'), b=document.getElementById('fontLhVal');
  if(a)a.textContent=pt+' 磅';
  if(b)b.textContent=lh;
}
function saveFont(){
  var pt=parseInt(document.getElementById('fontSize').value,10);
  var lh=parseFloat(document.getElementById('fontLh').value);
  var face=document.getElementById('fontFace').value;
  applyFont(pt,lh,face);
  api(FONTSET,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({pt:pt,lh:lh,face:face})}).then(function(r){return r.json();}).then(function(j){
      if(!j.ok)say('字体设置保存失败：'+(j.error||'请稍后重试'));
      else {RDPT=j.pt;RDLH=j.lh;RDFACE=j.face;say('阅读字体已设置为 '+j.pt+' 磅，已同步到电脑端。');}
    }).catch(function(){say('字体设置保存失败，请稍后重试');});
}
(function(){
  var s=document.getElementById('fontSize'), l=document.getElementById('fontLh'),
      f=document.getElementById('fontFace');
  if(s)s.value=RDPT; if(l)l.value=RDLH; if(f)f.value=RDFACE;
  applyFont(RDPT,RDLH,RDFACE);
})();
document.getElementById('fontBtn').addEventListener('click',function(){
  var box=document.getElementById('fontBox');
  var show=box.classList.contains('hide');box.classList.toggle('hide',!show);
  if(show){try{document.getElementById('fontSize').focus();}catch(e){}}
  say(show?'阅读字体设置已展开。':'阅读字体设置已收起。');
});
['fontSize','fontLh','fontFace'].forEach(function(id){
  var el=document.getElementById(id);
  if(el)el.addEventListener('change',saveFont);
});
document.getElementById('bmAdd').addEventListener('click',function(){
  if(!JID){say('还在打开这本书，请稍候再添加书签。');return;}
  var bi=curBi(), name=document.getElementById('bmName').value||'';
  api(BMADD,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({j:JID,name:name,bi:bi})}).then(function(r){return r.json();}).then(function(j){
      if(j.ok){renderBookmarks(j.items);document.getElementById('bmName').value='';
        document.getElementById('bmBox').classList.remove('hide');
        say('已添加书签。');}
      else say('添加书签未完成：'+(j.error||'请稍后重试'));
    }).catch(function(){say('添加书签未完成，请稍后重试');});
});
function focusReadingBlock(){
  var els=blocks(), el=null;
  for(var i=0;i<els.length;i++){if(elBi(els[i])<=CURBI)el=els[i];else break;}
  if(!el&&els.length)el=els[0];
  if(el){try{el.focus({preventScroll:true});}catch(e){}}
}
function setCollapsed(on){
  var ae=document.activeElement, t=document.getElementById('tools');
  COLLAPSED=!!on;
  document.body.classList.toggle('hideui',!!(FULL&&COLLAPSED));
  if(COLLAPSED&&ae&&t&&t.contains(ae))focusReadingBlock();
}
// 非全屏阅读：书库里没有这本书可「加入到书库」，已在书库则可「从书库中移除」。
// 加入后本次会话立即与电脑端共用进度，移除后回到独立进度。
document.getElementById('libBtn').addEventListener('click',function(){
  if(!JID){say('正在打开这本书，请稍候。');return;}
  var b=this, act=(b.dataset.inlib==='1')?'remove':'add', was=(b.dataset.inlib==='1');
  if(b.dataset.busy)return;b.dataset.busy='1';
  api(LIBJOIN,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({j:JID,action:act})}).then(function(r){return r.json();}).then(function(j){
      delete b.dataset.busy;setLib(!!j.in_library);
      if(j.ok){
        if(act==='add'){SRC='lib';savePos(curBi(),true);
          say('已加入到书库。');}
        else{SRC='';say('已从书库中移除。');}
      }else say('书库操作未完成：'+(j.error||'请稍后重试'));
    }).catch(function(){delete b.dataset.busy;setLib(was);say('书库操作未完成，请稍后重试');});
});
function idleReset(){if(IDLE)clearTimeout(IDLE);IDLE=null;}
function armIdle(){
  idleReset();
  if(!FULL||COLLAPSED)return;
  IDLE=setTimeout(function(){
    var ae=document.activeElement;
    if(ae&&document.getElementById('tools').contains(ae))return;
    setCollapsed(true);
    say('工具条已隐藏。');
  },8000);
}
// 全屏按钮：点它立即收起工具条，回到只有正文的全屏状态。
document.getElementById('fullBtn').addEventListener('click',function(){
  if(!FULL)return;
  setCollapsed(true);
  idleReset();
  say('工具条已隐藏。');
});
document.addEventListener('keydown',function(e){
  INTERACTED=true;if(REFOCUS){clearTimeout(REFOCUS);REFOCUS=null;}
  var ae=document.activeElement, tg=ae?ae.tagName:'';
  if(e.key==='F11'||((e.key==='f'||e.key==='F')&&e.ctrlKey&&e.altKey)){
    e.preventDefault();origToggleFull();return;}
  if(e.key==='F7'){e.preventDefault();origFocus();return;}
  if(e.key==='Escape'&&origCssFull){e.preventDefault();origExit();return;}
  if((e.key==='Backspace'||(e.altKey&&e.key==='ArrowLeft'))
     &&tg!=='INPUT'&&tg!=='SELECT'&&tg!=='TEXTAREA'){
    e.preventDefault();goBack();return;   // 退格 / Alt+←：返回上一层文件夹
  }
  if(e.key==='Escape'){
    if(READING){stopReading();return;}
    if(FULL&&COLLAPSED){setCollapsed(false);say('工具条已显示。');armIdle();return;}
    if(FULL){setCollapsed(true);idleReset();say('工具条已隐藏。');return;}
  }
  if(e.key===' '&&READING&&ae&&ae.getAttribute&&ae.getAttribute('data-bi')!==null){
    e.preventDefault();stopReading();return;
  }
  if((e.key==='r'||e.key==='R')&&e.ctrlKey&&e.altKey&&!e.shiftKey){
    e.preventDefault();
    if(READING)stopReading();else startReading();
    return;
  }
  // Ctrl+F：把焦点移到查找框（与桌面端一致），在输入框内不拦截以便正常输入。
  if((e.key==='f'||e.key==='F')&&e.ctrlKey&&!e.altKey&&tg!=='INPUT'){
    e.preventDefault();
    var box=document.getElementById('findBox');
    box.classList.remove('hide');
    if(FULL&&COLLAPSED)setCollapsed(false);
    try{document.getElementById('findTerm').focus();}catch(err){}
    say('查找已展开。');
    return;
  }
  if(FULL)armIdle();
});
// 全屏纯正文下点屏幕任意位置立即唤出工具条；工具条出现后单击只重置自动收起计时。
document.addEventListener('click',function(){
  INTERACTED=true;if(REFOCUS){clearTimeout(REFOCUS);REFOCUS=null;}
  if(FULL&&COLLAPSED){setCollapsed(false);say('工具条已显示。');armIdle();return;}
  if(FULL)armIdle();
},true);
// 离开/刷新前把最后阅读位置写回，下次打开直接定位。
window.addEventListener('pagehide',function(){
  if(!JID)return;
  if(FOCUSED)savePos(curBi(),true);
  // 离开阅读页后释放本次阅读会话（识别线程/内存/名额），下次打开可重新取用。
  try{if(navigator.sendBeacon)navigator.sendBeacon(STOP+'?k='+encodeURIComponent(CODE),new Blob([JSON.stringify({j:JID})],{type:'application/json'}));}catch(e){}
});
document.addEventListener('visibilitychange',function(){
  if(document.visibilityState==='hidden'&&JID&&FOCUSED)savePos(curBi(),true);
});
begin();
</script>
</body>
</html>
"""


# 网页书库分类与电脑端「书库」对话框的分类下拉完全同一口径：
# 全部 / 已读 / 未读 + 各收藏夹；收藏夹名直接读同一份 library.json，
# 电脑端新建、删除收藏夹或把书移进移出后，网页端刷新即同步，无额外步骤。
LIB_CAT_ALL = "全部"
LIB_CAT_READ = "已读"
LIB_CAT_UNREAD = "未读"


def _library_categories():
    """返回网页书库分类列表，口径与电脑端书库对话框的分类下拉一致。"""
    try:
        import moxiang_reader_data as rd
        cols = list(rd.list_collections())
    except Exception:
        cols = []
    return [LIB_CAT_ALL, LIB_CAT_READ, LIB_CAT_UNREAD] + cols


LIBRARY_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>书库与书签</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:16px 14px 48px;font:17px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
.card{background:#fff;border-radius:14px;padding:14px;margin:0 0 12px;box-shadow:0 2px 10px rgba(0,0,0,.06)}
.btn{display:block;width:100%;padding:15px;margin:8px 0;border:0;border-radius:10px;background:#0a7a3f;color:#fff;font-size:17px;font-weight:600;text-align:center;text-decoration:none}
.btn.sec{background:#0b63c5}
.btn:focus,a:focus{outline:3px solid #0b63c5;outline-offset:2px}
</style>
</head>
<body>
<div class="card">
  <a class="btn" href="/library/books?k=__K__" aria-label="书库"><span aria-hidden="true">书库</span></a>
  <a class="btn sec" href="/library/bookmarks?k=__K__" aria-label="书签"><span aria-hidden="true">书签</span></a>
</div>
</body>
</html>
"""


LIBRARY_SUB_HEAD = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>__TITLE__</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:16px 14px 170px;font:17px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
h2{font-size:17px;margin:0 0 4px;word-break:break-all}
.card{background:#fff;border-radius:14px;padding:14px;margin:0 0 12px;box-shadow:0 2px 10px rgba(0,0,0,.06)}
.tip{font-size:14px;color:#5c6270;margin:4px 0}
.btn{display:block;width:100%;padding:13px;margin:8px 0 0;border:0;border-radius:10px;background:#0a7a3f;color:#fff;font-size:16px;font-weight:600;text-align:center;text-decoration:none}
.lnk{display:block;padding:11px 12px;margin:6px 0;border:1px solid #c9ced8;border-radius:9px;background:#f4f8ff;color:#0b63c5;font-size:15px;text-decoration:none;word-break:break-all}
.bmpc{display:block;margin:6px 0;padding:11px 12px;border:1px solid #e1e5ec;border-radius:9px;background:#f7f8fa;font-size:15px;color:#3b4150;word-break:break-all}
.book{display:block;background:#fff;border-radius:14px;padding:14px;margin:0 0 12px;box-shadow:0 2px 10px rgba(0,0,0,.06);text-decoration:none;color:#1b1b1f}
.book .bt{display:block;font-size:17px;font-weight:600;word-break:break-all}
.book .bp{display:block;font-size:14px;color:#5c6270;margin-top:2px}
.btn:focus,.lnk:focus,.book:focus,a:focus{outline:3px solid #0b63c5;outline-offset:2px}
.top{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 12px}
.top a{flex:1;min-width:120px;padding:11px;border:1px solid #c9ced8;border-radius:10px;background:#fff;color:#0b63c5;font-size:15px;text-align:center;text-decoration:none}
.catbar{display:flex;align-items:center;gap:8px;margin:0 0 12px}
.catbar label{font-size:15px;color:#3b4150;white-space:nowrap}
.catbar select{flex:1;min-width:0;padding:11px 10px;border:1px solid #c9ced8;border-radius:10px;background:#fff;color:#1b1b1f;font-size:16px}
.cats{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 12px}
.cats a{flex:1 1 88px;padding:10px 8px;border:1px solid #c9ced8;border-radius:10px;background:#fff;color:#0b63c5;font-size:15px;text-align:center;text-decoration:none}
.cats a.cur{background:#0a7a3f;border-color:#0a7a3f;color:#fff;font-weight:600}
.top button{flex:1;min-width:120px;padding:11px;border:1px solid #c9ced8;border-radius:10px;background:#fff;color:#0b63c5;font-size:15px;cursor:pointer}
.top button.on{background:#0a7a3f;border-color:#0a7a3f;color:#fff;font-weight:600}
.top button:focus-visible,.book:focus-visible,.lnk:focus-visible,.pick:focus-visible,.acts button:focus-visible,.acts input:focus-visible,.acts select:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
.item,.bmrow{position:relative;margin:0 0 12px}
.item .book,.bmrow .lnk,.bmrow .bmpc{margin:0}
.item input.pick,.bmrow input.pick{position:absolute;left:12px;top:17px;width:22px;height:22px;z-index:2}
body:not(.selmode) input.pick{display:none}
.item.sel .book,.bmrow.sel .lnk,.bmrow.sel .bmpc{outline:3px solid #0b63c5;outline-offset:2px}
/* 选择态下整条书名/书签就是勾选控件：读屏摸到书名即可勾选，不必再滑到小框。 */
body.selmode .book,body.selmode .lnk,body.selmode .bmpc{cursor:pointer}
.acts{position:fixed;left:0;right:0;bottom:0;z-index:6;display:flex;gap:8px;flex-wrap:wrap;padding:10px;background:#fff;border-top:1px solid #dfe3ea;max-height:58vh;overflow:auto}
.acts button{flex:1;min-width:130px;padding:12px 6px;border-radius:10px;border:1px solid #c9ced8;background:#f0f5fc;color:#0b63c5;font-size:15px;cursor:pointer}
.acts input,.acts select{flex:1;min-width:130px;padding:12px 8px;border-radius:10px;border:1px solid #c9ced8;background:#fff;color:#1b1b1f;font-size:15px}
#stat{padding:4px 12px;font-size:14px;color:#5c6270}
.hide{display:none!important}
</style>
</head>
<body>
<div class="top"><a href="/library?k=__K__" aria-label="返回"><span aria-hidden="true">← 返回</span></a><button id="libMode" type="button" aria-pressed="false" aria-label="选择">☑ 选择</button></div>
"""


# 书库 / 书签页的选择态交互：与「浏览电脑文件」同一套做法——
# 未进入选择态时没有勾选框、没有底部操作栏；进入选择态并选中条目后，
# 底部才出现与选中项相关的操作按钮；所有操作都落到同一份 library.json /
# 书签数据上，电脑端刷新列表即同步。没有说明性长文案，控件名即动作本身。
LIB_EDIT_COMMON_JS = r"""<script>
var CODE="__CODE__", CAT=__CAT__, ITEMS=__ITEMS__, APIURL="__API__",
    CHK={}, MODE=false;
function say(s){document.getElementById('stat').textContent=s;}
function sel(){return Object.keys(CHK);}
function update(){
  var acts=document.getElementById('acts');
  if(acts)acts.classList.toggle('hide',!MODE||!sel().length);
  document.querySelectorAll('input.pick').forEach(function(cb){
    var on=!!CHK[cb.dataset.n];
    cb.checked=on;
    var row=cb.parentNode;if(row)row.classList.toggle('sel',on);
    // 书名/书签条目在选择态即勾选控件，读屏按 aria-checked 播报勾选状态。
    var hit=row?row.querySelector('.book,.lnk,.bmpc'):null;
    if(hit)hit.setAttribute('aria-checked',on?'true':'false');
  });
  document.querySelectorAll('.oneonly').forEach(function(e){
    e.classList.toggle('hide',sel().length!==1);
  });
}
// 选择态开关：把每条书名/书签变成读屏可勾选的控件（role=checkbox），
// 同时让小勾选框退出读屏焦点（aria-hidden），焦点落在书名即可勾选。
function applySelA11y(){
  document.querySelectorAll('.item,.bmrow').forEach(function(row){
    var cb=row.querySelector('input.pick');
    var hit=row.querySelector('.book,.lnk,.bmpc');
    if(!cb||!hit)return;
    if(MODE){
      hit.setAttribute('role','checkbox');
      hit.setAttribute('aria-checked',cb.checked?'true':'false');
      cb.setAttribute('aria-hidden','true');
      cb.setAttribute('tabindex','-1');
    }else{
      hit.removeAttribute('role');
      hit.removeAttribute('aria-checked');
      cb.removeAttribute('aria-hidden');
      cb.removeAttribute('tabindex');
    }
  });
}
function items(){return sel().map(function(n){return ITEMS[+n];});}
function post(action,extra){
  var body={action:action,items:items(),cat:CAT};
  if(extra)for(var k in extra)body[k]=extra[k];
  fetch(APIURL+'?k='+encodeURIComponent(CODE),{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    .then(function(r){return r.json();})
    .then(function(j){
      if(!j.ok){say(j.error||'操作未完成，请稍后重试');return;}
      say(j.msg||'已完成。');
      setTimeout(function(){location.reload();},600);
    }).catch(function(){say('操作未完成，请稍后重试');});
}
document.getElementById('libMode').addEventListener('click',function(){
  MODE=!MODE;
  document.body.classList.toggle('selmode',MODE);
  var b=document.getElementById('libMode');
  b.classList.toggle('on',MODE);
  b.textContent=MODE?'退出选择':'☑ 选择';
  b.setAttribute('aria-pressed',MODE?'true':'false');
  b.setAttribute('aria-label',MODE?'退出选择':'选择');
  CHK={};applySelA11y();update();
  say(MODE?'已进入选择模式。':'已退出选择模式。');
});
document.querySelectorAll('input.pick').forEach(function(cb){
  cb.addEventListener('change',function(){
    if(cb.checked)CHK[cb.dataset.n]=1;else delete CHK[cb.dataset.n];
    update();
    say((cb.checked?'已选中 ':'已取消选中 ')+(cb.dataset.label||''));
  });
});
// 选择态下点书名/书签条目即切换勾选，不必先滑到左上角的小勾选框；
// 未进入选择态时是普通链接（打开阅读），不拦截。
document.querySelectorAll('.item,.bmrow').forEach(function(row){
  var cb=row.querySelector('input.pick');
  var hit=row.querySelector('.book,.lnk,.bmpc');
  if(!cb||!hit)return;
  hit.addEventListener('click',function(e){
    if(!MODE)return;                 // 非选择态：正常打开阅读
    e.preventDefault();
    var n=cb.dataset.n, on=!cb.checked;
    if(on)CHK[n]=1;else delete CHK[n];
    update();
    say((on?'已选中 ':'已取消选中 ')+(cb.dataset.label||''));
  });
});
function on(id,fn){var e=document.getElementById(id);if(e)e.addEventListener('click',fn);}
function val(id){var e=document.getElementById(id);return e?String(e.value||'').trim():'';}
update();
</script>
"""

LIB_BOOKS_JS = r"""<script>
on('bMove',function(){
  var name=val('colSel');
  if(!name){say('请选择收藏夹。');return;}
  post('move',{name:name});
});
on('bNew',function(){
  var name=val('colNew');
  if(!name){say('请输入收藏夹名称。');return;}
  post('new',{name:name});
});
on('bOut',function(){post('out');});
on('bDelCol',function(){post('delcol');});
on('bRead',function(){post('read');});
on('bUnread',function(){post('unread');});
on('bDel',function(){post('del');});
</script>
"""

LIB_BOOKMARKS_JS = r"""<script>
on('bDel',function(){post('del');});
on('bRename',function(){
  var name=val('bmName');
  if(!name){say('请输入书签名称。');return;}
  post('rename',{name:name});
});
on('bMove',function(){
  var name=val('bmCol');
  if(!name){say('请选择收藏夹。');return;}
  post('move',{name:name});
});
on('bNew',function(){
  var name=val('bmNewCol');
  if(!name){say('请输入收藏夹名称。');return;}
  post('new',{name:name});
});
</script>
"""


def _lib_script(common, specific, code, cat, items, api):
    """拼出选择态脚本：配对码、当前分类、条目数据与接口都按同源数据注入。"""
    data = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    return (common.replace("__CODE__", quote(str(code), safe=""))
            .replace("__CAT__", json.dumps(str(cat), ensure_ascii=False))
            .replace("__ITEMS__", data)
            .replace("__API__", api)) + specific


def _lib_pick(n, label):
    return ('<input class="pick" type="checkbox" data-n="%d" data-label="%s" '
            'aria-label="选择 %s">' % (n, esc_html(label), esc_html(label)))


# ---------------------------------------------------------------------------
# 3.6.20 浏览器端「电脑转换状态」页：信息与系统托盘提示 / 菜单状态行同源。
# 数据只来自本进程内存（moxiang_task_status），不落盘；桌面应用重启即清空。
# ---------------------------------------------------------------------------
DESKTOP_STATUS_PAGE = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>电脑转换状态 - 墨香电子书</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:8px 10px 24px;font:14px/1.45 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
h1{font-size:16px;margin:2px 0 6px}
.card{background:#fff;border-radius:10px;padding:8px 10px;margin:0 0 8px;box-shadow:0 1px 4px rgba(0,0,0,.05)}
.stat-row{padding:6px 8px;border-radius:8px;background:#f7f8fa;outline:none}
.stat-row+.stat-row{margin-top:6px}
.stat-row:focus-visible{outline:3px solid #0b63c5;outline-offset:1px}
.stat-hd{display:flex;justify-content:space-between;gap:8px;font-size:12px;color:#5c6270}
.stat-lb{font-weight:600}
.stat-main{font-size:14px;margin:2px 0;word-break:break-all}
.stat-sub{font-size:12px;color:#555;word-break:break-all}
.bar{height:5px;border-radius:4px;background:#e8ebf1;overflow:hidden;margin:3px 0}
.bar i{display:block;height:100%;width:0;background:#0a7a3f;transition:width .3s}
.btn{display:block;width:100%;padding:10px 12px;margin:6px 0 0;border:0;border-radius:9px;background:#0a7a3f;color:#fff;font-size:15px;font-weight:600;text-align:center;cursor:pointer}
.btn:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
.btn.sec{background:#fff;color:#0b63c5;border:1px solid #c9ced8}
.btn:disabled{opacity:.55;cursor:not-allowed}
ul{margin:6px 0 0;padding:0;list-style:none}li{margin:5px 0}
li .btn{margin:0;padding:8px 10px;font-size:14px;text-align:left}
.sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
[hidden]{display:none!important}
</style></head><body>
<h1>电脑转换状态</h1>
<p class="sr" id="mxStateText" role="status" aria-live="polite">正在读取…</p>
<div class="card">
 <div class="stat-row" id="mxCurBlock" tabindex="0" role="group" aria-label="当前文件：暂无正在转换的文件。">
  <div aria-hidden="true">
   <div class="stat-hd"><span class="stat-lb">当前文件</span><span id="mxCurPct">--%</span></div>
   <div class="stat-main" id="mxCur">暂无正在转换的文件</div>
   <div class="bar" id="mxBarBox"><i id="mxBar"></i></div>
   <div class="stat-sub" id="mxTask"></div>
  </div>
 </div>
 <div class="stat-row" id="mxBatchBlock" tabindex="0" role="group" aria-label="整批：暂无转换任务。">
  <div aria-hidden="true">
   <div class="stat-hd"><span class="stat-lb">整批</span><span id="mxBatchDone">已完成 --</span></div>
   <div class="stat-main" id="mxBatch">暂无转换任务</div>
   <div class="stat-sub" id="mxDone"></div>
  </div>
 </div>
</div>
<div class="card" id="mxDoneCard" hidden>
 <button class="btn" id="mxPackBatch" type="button" hidden>打包下载本批次已完成任务</button>
 <ul id="mxFileList"></ul>
</div>
<div class="card" id="mxDoneTools" hidden>
 <button class="btn sec" id="mxClearDone" type="button">清理已完成</button>
</div>
<script>
(function(){
  var CODE=__CODE__;
  var $=function(id){return document.getElementById(id);};
  var lastState='', lastSay='', lastFilesHtml='', holdSayUntil=0;
  function setText(el,s){if(el&&el.textContent!==s)el.textContent=s;}
  function setAttr(el,k,v){if(el&&el.getAttribute(k)!==v)el.setAttribute(k,v);}
  function say(s){if(s&&s!==lastSay){lastSay=s;setText($('mxStateText'),s);}}
  function show(el,on){if(el&&el.hidden===on)el.hidden=!on;}
  function esc(s){var d=document.createElement('div');d.textContent=s==null?'':String(s);return d.innerHTML;}
  function saveAs(token,name){
    var a=document.createElement('a');
    a.href='/desktop_get?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(token);
    a.download=name||'';
    document.body.appendChild(a);a.click();a.remove();
  }
  function openDone(i,btn){
    if(btn)btn.disabled=true;
    say('正在准备下载，请稍候');
    fetch('/desktop_pack?k='+encodeURIComponent(CODE)+'&i='+encodeURIComponent(i),{cache:'no-store'})
      .then(function(x){return x.json();})
      .then(function(j){
        if(btn)btn.disabled=false;
        if(!j||!j.ok){say((j&&j.error)||'下载失败，请确认电脑端程序仍在运行');return;}
        saveAs(j.token,j.name);
        say('开始下载：'+(j.name||j.file||''));
      })
      .catch(function(){if(btn)btn.disabled=false;say('下载失败：电脑端程序未运行');});
  }
  $('mxFileList').addEventListener('click',function(ev){
    var t=ev.target;
    while(t&&t!==this&&!(t.classList&&t.classList.contains('mxOpen'))){t=t.parentNode;}
    if(t&&t!==this&&t.classList.contains('mxOpen')&&!t.disabled){openDone(t.getAttribute('data-i'),t);}
  });
  $('mxPackBatch').addEventListener('click',function(){
    var btn=this;if(btn.disabled)return;btn.disabled=true;
    say('正在打包本批次，请稍候');
    fetch('/desktop_pack_batch?k='+encodeURIComponent(CODE),{cache:'no-store'})
      .then(function(x){return x.json();})
      .then(function(j){
        btn.disabled=false;
        if(!j||!j.ok){say((j&&j.error)||'打包失败，请确认电脑端程序仍在运行');return;}
        saveAs(j.token,j.name);
        say('已打包 '+(j.count||0)+' 个文件并开始下载：'+(j.name||''));
      })
      .catch(function(){btn.disabled=false;say('打包失败：电脑端程序未运行');});
  });
  $('mxClearDone').addEventListener('click',function(){
    say('正在清理已完成');
    fetch('/desktop_clear?k='+encodeURIComponent(CODE),{method:'POST',cache:'no-store'})
      .then(function(x){return x.json();})
      .then(function(j){
        if(j&&j.ok){holdSayUntil=Date.now()+4000;lastState='';say('已清理已完成，电脑上的输出文件保留');tick();}
        else{say('清理失败，请稍后重试');}
      })
      .catch(function(){say('清理失败：电脑端程序未运行');});
  });
  function render(j){
    var d=j.display||{}, b=j.batch||{}, t=j.task||{}, c=j.current||{}, bd=j.batch_done;
    var running=j.state==='running';
    var pct=Math.max(0,Math.min(100,Number(c.percent)||0));
    var curAria, curTxt, curPct, taskTxt, batchAria, batchTxt, batchDoneTxt, doneSub;
    if(running){
      var nm=c.name?('《'+c.name+'》'):'当前文件';
      var idx=c.total?('，第 '+c.index+' / '+c.total+' 个'):'';
      var stg=c.stage?('，'+c.stage):'';
      curTxt=nm+' '+pct+'%'+idx+stg;
      curPct=pct+'%';
      taskTxt='单文件：共 '+(t.pages||'--')+' 页｜总时长 '+d.task_total_time+
        '｜已用 '+d.task_elapsed+'｜剩余 '+d.task_remaining+(t.stage?('｜'+t.stage):'');
      curAria='当前文件：'+nm+' '+pct+'%'+idx+stg+'。单文件：共 '+(t.pages||'--')+
        ' 页，总时长 '+d.task_total_time+'，已用 '+d.task_elapsed+'，剩余 '+d.task_remaining+'。';
      $('mxBar').style.width=pct+'%';
    }else{
      curTxt='暂无正在转换的文件';curPct='--%';taskTxt='';
      curAria='当前文件：暂无正在转换的文件。';
      $('mxBar').style.width='0%';
    }
    setText($('mxCur'),curTxt);setText($('mxCurPct'),curPct);setText($('mxTask'),taskTxt);
    setAttr($('mxCurBlock'),'aria-label',curAria);
    if(running){
      batchTxt='共 '+(b.total||0)+' 个项目｜已完成 '+(b.done||0)+' 个';
      batchDoneTxt=(b.done||0)+'/'+(b.total||0);
      doneSub='整批已用 '+d.batch_elapsed+'｜预计总时长 '+d.batch_estimate_total+
        '｜剩余约 '+d.batch_remaining;
      batchAria='整批：共 '+(b.total||0)+' 个项目，已完成 '+(b.done||0)+
        ' 个。整批已用 '+d.batch_elapsed+'，预计总时长 '+d.batch_estimate_total+
        '，剩余约 '+d.batch_remaining+'。';
    }else if(bd){
      batchTxt='最近一批'+(bd.note||'转换完成')+'：成功 '+bd.success+'，失败 '+bd.failed;
      batchDoneTxt='成功 '+bd.success+' / 失败 '+bd.failed;
      doneSub='整批用时 '+d.batch_done_total_time+(bd.out_dir?('｜输出目录 '+bd.out_dir):'');
      batchAria='总项目状态：'+batchTxt+'，整批用时 '+d.batch_done_total_time+
        (bd.out_dir?('，输出目录 '+bd.out_dir):'')+'。';
    }else{
      batchTxt='暂无转换任务';batchDoneTxt='已完成 --';doneSub='';
      batchAria='整批：暂无转换任务。';
    }
    setText($('mxBatch'),batchTxt);setText($('mxBatchDone'),batchDoneTxt);setText($('mxDone'),doneSub);
    setAttr($('mxBatchBlock'),'aria-label',batchAria);
    var ev=j.events||[];
    var canBatch=!!(j.can_pack_batch!==undefined?j.can_pack_batch:
      ev.filter(function(e){return !!e.out;}).length>=2);
    show($('mxPackBatch'),ev.length>0&&canBatch);
    show($('mxDoneCard'),ev.length>0||!!bd);
    show($('mxDoneTools'),ev.length>0||!!bd);
    var ul=$('mxFileList');
    var html=ev.slice().reverse().map(function(e){
      var lbl='第 '+e.index+' / '+e.total+' 个：'+e.name+'，'+e.result;
      var can=!!e.out;
      var ext=can?((String(e.out).match(/\.([A-Za-z0-9]{1,6})$/)||[])[1]||''):'';
      var aria=can?(lbl+'，点击直接下载'+(ext?(' '+ext.toUpperCase()+' 原文件'):'原文件')):
        (lbl+'，没有可下载的电脑输出文件');
      return '<li><button type="button" class="btn sec mxOpen" data-i="'+e.index+'"'+
        (can?'':' disabled')+' aria-label="'+esc(aria)+'">'+esc(lbl)+'</button></li>';
    }).join('');
    if(html!==lastFilesHtml){lastFilesHtml=html;ul.innerHTML=html;}
    var st=running?('正在转换 '+(c.percent||0)+'%')
      :(bd?('转换完成：成功 '+bd.success+'，失败 '+bd.failed):'暂无转换任务');
    if(Date.now()<holdSayUntil){return;}
    if(st!==lastState){lastState=st;say(st+(d.last_event_text?('，'+d.last_event_text):''));}
    else if(d.last_event_text&&d.last_event_text!==lastSay&&
            d.last_event_text.indexOf('已完成')===0&&running){
      say(d.last_event_text);
    }
  }
  function blank(msg){
    setText($('mxCur'),'暂无正在转换的文件');setText($('mxCurPct'),'--%');setText($('mxTask'),'');
    setText($('mxBatch'),'暂无转换任务');setText($('mxBatchDone'),'已完成 --');setText($('mxDone'),'');
    setAttr($('mxCurBlock'),'aria-label','当前文件：暂无正在转换的文件。');
    setAttr($('mxBatchBlock'),'aria-label','整批：暂无转换任务。');
    $('mxBar').style.width='0%';
    ['mxDoneCard','mxDoneTools'].forEach(function(id){show($(id),false);});
    lastState='';say(msg);
  }
  function tick(){
    fetch('/desktop_tasks?k='+encodeURIComponent(CODE),{cache:'no-store'})
      .then(function(x){return x.json();})
      .then(function(j){if(j&&j.ok===false)blank('电脑端程序未运行，暂无转换状态');else render(j);})
      .catch(function(){blank('电脑端程序未运行，暂无转换状态');});
  }
  tick();setInterval(tick,1000);
})();
</script></body></html>"""


def desktop_status_html(code):
    return DESKTOP_STATUS_PAGE.replace(
        "__CODE__", json.dumps(str(code or ""), ensure_ascii=False))


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MoxiangConvertLAN/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, ctype, status=200, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            if not getattr(self, "head_only", False):
                self.wfile.write(body)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:2559")

    def _json(self, obj, status=200):
        self._send(json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8", status)

    def _html(self, text, status=200):
        try:
            import moxiang_icons
            text = moxiang_icons.inject(text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:2570")
        self._send(text, "text/html; charset=utf-8", status)

    def _ok(self, q):
        return q.get("k", [""])[0] == self.server.lan_code

    def _body(self, limit):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        if n <= 0 or n > limit:
            return None, n
        buf = bytearray()
        left = n
        while left > 0:
            c = self.rfile.read(min(1024 * 256, left))
            if not c:
                break
            buf.extend(c)
            left -= len(c)
        return (bytes(buf) if len(buf) == n else None), n

    def do_HEAD(self):
        # 安卓 Chrome 的下载管理器在真正取文件前会先发 HEAD 探测大小/类型；
        # 不支持 HEAD 会回 501，表现就是「待下载」点继续后立刻变「取消」。
        # 复用 GET 的全部响应头逻辑，只跳过正文（HEAD 不带 body），
        # 这样 Content-Length / Content-Type / Content-Disposition 都与 GET 一致。
        self.head_only = True
        try:
            self.do_GET()
        finally:
            self.head_only = False

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            fmts = "".join('<option value="%s">%s</option>' % (k, esc_html(label))
                           for k, label in zip(core.OUTPUT_KEYS, core.OUTPUT_LABELS))
            single = bool(getattr(self.server.svc, "single_file", False))
            page = (PAGE.replace("__CODE__", self.server.lan_code)
                        .replace("__FMTS__", fmts)
                        .replace("__ACCEPT__", _ACCEPT)
                        .replace("__PICK_LABEL__",
                                 "📂 从文件 APP 选择")
                        .replace("__MULTIPLE__", "" if single else "multiple")
                        .replace("__MERGE_HIDE__", "hide" if single else "")
                        .replace("__ZIP_ROW_HIDE__", "hide" if single else "")
                        .replace("__ENHANCE__", enhance_checkboxes("pg"))
                        .replace("__SHUT_HIDE__", "")   # 关机入口两种模式都显示
                        .replace("__PV_CSS__", PV_CSS)
                        .replace("__PV_HTML__", PV_HTML)
                        .replace("__PV_JS__", PV_JS)
                        .replace("__SINGLE__", "true" if single else "false"))
            self._html(page)
            return
        if u.path in ("/files", "/files.html"):
            # 独立文件浏览页：从统一首页点进来直接显示磁盘列表，不经过
            # 转换页的展开按钮与二次确认，页面里也不放任何说明性文字。
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            single = bool(getattr(self.server.svc, "single_file", False))
            fmts = "".join('<option value="%s">%s</option>' % (k, esc_html(label))
                           for k, label in zip(core.OUTPUT_KEYS, core.OUTPUT_LABELS))
            page = (BROWSE_PAGE.replace("__CODE__", self.server.lan_code)
                        .replace("__SINGLE__", "true" if single else "false")
                        .replace("__FMTS__", fmts)
                        .replace("__PV_CSS__", PV_CSS)
                        .replace("__PV_HTML__", PV_HTML)
                        .replace("__PV_JS__", PV_JS)
                        .replace("__ENHANCE__", enhance_checkboxes("br")))
            self._html(page)
            return
        if u.path in ("/library", "/library.html"):
            # 网页「书库与书签」总入口：点进去再分「书库」与「书签」两页，
            # 都与电脑端共用同一份数据；页面只留按钮入口，无长标题与说明。
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            self._html(self.server.svc.library_html(self.server.lan_code))
            return
        if u.path in ("/library/books", "/library/books/"):
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            self._html(self.server.svc.library_books_html(
                self.server.lan_code, q.get("cat", [""])[0]))
            return
        if u.path in ("/library/bookmarks", "/library/bookmarks/"):
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            self._html(self.server.svc.library_bookmarks_html(self.server.lan_code))
            return
        if u.path == "/read":
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            fv = reader_font_values()
            page = (READ_PAGE.replace("__CODE__", self.server.lan_code)
                    .replace("__FONT_FACE_KEY__", fv["face"])
                    .replace("__FONT_PX__", str(fv["px"]))
                    .replace("__FONT_PT__", str(fv["pt"]))
                    .replace("__FONT_LH__", str(fv["lh"]))
                    .replace("__FONT_FACE__", fv["css"]))
            self._html(page)
            return
        if u.path == "/read_status":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.read_status(q.get("j", [""])[0],
                                                   q.get("from", ["0"])[0]))
            return
        if u.path == "/read_search":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.read_search(q.get("j", [""])[0],
                                                   q.get("q", [""])[0]))
            return
        if u.path == "/read_img":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            b, ct = self.server.svc.read_image(q.get("j", [""])[0],
                                               q.get("n", ["0"])[0])
            if b is None:
                self._json({"error": "插图不存在"}, 404)
                return
            self._send(b, ct)
            return
        if u.path in ("/browse_thumb", "/browse_image"):
            # 网页版图片预览 / 完整原图：只读打开用户磁盘上的图片，
            # 与 /browse 同口径，绝不写/删/改名；必须带配对码。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            p = unquote(q.get("p", [""])[0])
            body, ctype = source_image_bytes(
                p, thumb=(u.path == "/browse_thumb"))
            if body is None:
                self._json({"error": "图片不存在或无法显示"}, 404)
                return
            self._send(body, ctype,
                       extra={"X-Content-Type-Options": "nosniff"})
            return
        if u.path == "/bookmark_list":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.bookmark_list(q.get("j", [""])[0]))
            return
        if u.path == "/ping":
            self._json({"ok": self._ok(q)})
            return
        if u.path == "/status":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.status(q.get("job", [""])[0]))
            return
        if u.path == "/download" or u.path.startswith("/download/"):
            # /download/<成品名> 只是给浏览器下载管理器一个带真实扩展名的 URL：
            # 无扩展名的 /download?f=token 会被 Chrome 判成「不常见内容」并弹出
            # 「正在扫描以检测是否有恶意软件…继续/取消」，点了仍落不了盘。
            # 真正的文件仍只按令牌从服务端结果目录取，URL 里的名字不参与查找。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self.server.svc.download(self, q.get("f", [""])[0])
            return
        if u.path == "/picked":
            # 网页重新加载 / 从浏览页跳回转换页时恢复已加入的文件，
            # 避免用户又被迫用系统文件框重新选一遍。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json({"ok": True, "items": self.server.svc.picked_list()})
            return
        if u.path == "/browse_roots":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json({"ok": True, "roots": disk_roots()})
            return
        if u.path == "/browse":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            path = unquote(q.get("p", [""])[0])
            if not path:
                self._json({"error": "未指定目录"}, 400)
                return
            info = list_dir_readonly(path)
            if info is None:
                self._json({"error": "目录不可读或不存在"}, 400)
                return
            info["ok"] = True
            self._json(info)
            return
        if u.path == "/browse_batch_ocr_status":
            # 手机端多选/全选图片后逐张追加识别：返回新增的识别结果片段。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(batch_ocr_status(q.get("id", [""])[0],
                                        q.get("since", ["0"])[0]))
            return
        if u.path == "/browse_batch_ocr_download":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            body = batch_ocr_text(q.get("id", [""])[0]).encode("utf-8")
            self._send(body, "text/plain; charset=utf-8",
                       extra={"Content-Disposition":
                              'attachment; filename="batch_ocr.txt"',
                              "X-Content-Type-Options": "nosniff"})
            return
        if u.path == "/browse_search":
            # 搜索当前文件夹及其子文件夹里的文件/文件夹名称（只读）。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            path = unquote(q.get("p", [""])[0])
            term = unquote(q.get("q", [""])[0])
            if not path or not term.strip():
                self._json({"error": "请指定目录和搜索词"}, 400)
                return
            info = search_readonly(path, term)
            if info is None:
                self._json({"error": "目录不可读或不存在"}, 400)
                return
            info["ok"] = True
            self._json(info)
            return
        if u.path == "/tasks":
            # 全局转换进度小窗的状态源：任何页面都能查当前任务进度与完成后下载。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.tasks())
            return
        if u.path in ("/desktop_tasks", "/desktop_status"):
            # 3.6.20 浏览器端电脑转换状态：JSON 接口与页面，信息与系统托盘
            # 提示 / 菜单状态行同源，且只在应用运行期间存在于内存。
            if not self._ok(q):
                if u.path == "/desktop_tasks":
                    self._json({"error": "配对码不正确"}, 403)
                else:
                    self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            if u.path == "/desktop_tasks":
                self._json(self.server.svc.desktop_tasks())
            else:
                self._html(desktop_status_html(self.server.lan_code))
            return
        if u.path == "/desktop_pack":
            # 3.6.21 网页点「已完成任务」：电脑端把该任务的输出文件压缩打包成
            # ZIP 放到应用自己的网页缓存目录，返回下载令牌；只读电脑输出文件。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.pack_done(q.get("i", [""])[0]))
            return
        if u.path == "/desktop_pack_batch":
            # 3.6.22 网页「打包下载本批次已完成任务」：本批 >=2 个输出才打包 ZIP。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.pack_batch())
            return
        if u.path == "/desktop_get":
            # 3.6.21 下载上一步打包好的 ZIP；令牌只指向网页缓存目录里的 ZIP。
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self.server.svc.download(self, q.get("f", [""])[0])
            return
        self._json({"error": "Not found"}, 404)

    def do_POST(self):
        try:
            self._do_POST()
        except Exception:
            import traceback
            try:
                (self.server.svc.folder / "_mx_post_err.txt").write_text(
                    traceback.format_exc(), encoding="utf-8")
            except Exception as _e:
                _diag.swallow(_e, "moxiang_lan_convert.py:2829")
            try:
                self._json({"error": "请求处理失败"}, 500)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_lan_convert.py:2833")

    def _do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._ok(q):
            self._json({"error": "配对码不正确，请重新复制地址"}, 403)
            return
        svc = self.server.svc
        if u.path == "/desktop_clear":
            # 3.6.21 网页「清理已完成」：只清网页可见的已完成记录与网页缓存 ZIP，
            # 不删除电脑上转存导出的文件，也不动正在进行的转换。
            self._json(svc.clear_done_web())
            return
        if u.path == "/upload":
            raw, n = self._body(MAX_UPLOAD)
            if raw is None:
                self._json({"error": "文件为空或超过 512MB 上限"}, 413)
                return
            raw_name = unquote(q.get("name", [""])[0])
            ext = Path(raw_name).suffix.lower()
            name = safe_name(raw_name, ext.lstrip(".") or "dat")
            if ext not in _ALLOWED:
                self._json({"error": "不支持的格式 %s（支持 PDF/EPUB/TXT/Word/图片等）" % ext}, 400)
                return
            # 单文件模式：重新选择时自动替换旧文件，无需用户先点清空。
            if getattr(svc, "single_file", False):
                svc.clear()
            token, realname = svc.save_upload(raw, name)
            self._json({"ok": True, "token": token, "name": realname, "size": n})
            return
        if u.path == "/clear":
            try:
                svc.clear()
                self._json({"ok": True})
            except Exception as e:
                # 清空失败也要给出可读响应，不能让连接直接断开（网关会变成 502）
                try:
                    import traceback
                    with open(os.path.join(os.environ.get("TEMP", "."),
                                          "_mx_clear_err.txt"), "w",
                              encoding="utf-8") as f:
                        f.write(traceback.format_exc())
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_lan_convert.py:2872")
                self._json({"ok": False, "error": "清空失败：" + str(e)[:120]})
            return
        if u.path == "/read_start":
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                p = str(req.get("p") or "")
                rsrc = str(req.get("src") or "")
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            jid, err = svc.start_read(p, src=rsrc)
            # 浏览磁盘打开的这本书若命中电脑端书库，也按共用进度读：把会话
            # 的有效来源回给页面，让完成帧补上报与离开页面时的进度写回生效。
            eff = ""
            if jid:
                s = svc.read_hub.get(jid)
                eff = getattr(s, "src", "") if s is not None else ""
            self._json({"ok": bool(jid), "id": jid, "error": err or None,
                        "src": eff, "shared": eff in ("lib", "bm"),
                        "image": is_image_file(p)},
                       200 if jid else 400)
            return
        if u.path == "/read_stop":
            raw, _n = self._body(1024 * 1024)
            try:
                req = json.loads((raw or b"{}").decode("utf-8"))
            except Exception:
                req = {}
            self._json({"ok": svc.stop_read(str(req.get("j") or ""))})
            return
        if u.path == "/read_pos":
            raw, _n = self._body(64 * 1024)
            try:
                req = json.loads((raw or b"{}").decode("utf-8"))
            except Exception:
                req = {}
            if not isinstance(req, dict):
                req = {}
            self._json(svc.read_pos(str(req.get("j") or ""), req.get("bi", 0),
                                    str(req.get("src") or ""), req.get("t", 0)))
            return
        if u.path == "/read_font":
            # 网页端阅读字体：与电脑版共用同一份阅读器设置，只放行合法范围。
            raw, _n = self._body(64 * 1024)
            try:
                req = json.loads((raw or b"{}").decode("utf-8"))
            except Exception:
                req = {}
            if not isinstance(req, dict):
                req = {}
            try:
                pt = int(req.get("pt", 12))
                lh = float(req.get("lh", 1.9))
                face = req.get("face", "system")
                fv = set_reader_font(pt, lh, face)
                self._json({"ok": True, "pt": fv["pt"], "lh": fv["lh"],
                            "face": fv["face"], "px": fv["px"]})
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:120]}, 400)
            return
        if u.path == "/library_join":
            # 非全屏阅读页加入书库 / 从书库移除；只按当前阅读会话取路径，
            # 不接受任意磁盘路径，避免网页端改动不相关的书。
            raw, _n = self._body(64 * 1024)
            try:
                req = json.loads((raw or b"{}").decode("utf-8"))
            except Exception:
                req = {}
            if not isinstance(req, dict):
                req = {}
            self._json(svc.library_join(str(req.get("j") or ""),
                                        str(req.get("action") or "")))
            return
        if u.path in ("/library_edit", "/bookmark_edit"):
            # 书库 / 书签选择态编辑：同一份 library.json 与书签数据，
            # 服务端只放行当前数据里真实存在的书与书签。
            raw, _n = self._body(1024 * 1024)
            try:
                req = json.loads((raw or b"{}").decode("utf-8"))
            except Exception:
                req = {}
            if not isinstance(req, dict):
                req = {}
            if u.path == "/library_edit":
                self._json(svc.library_edit(req))
            else:
                self._json(svc.bookmark_edit(req))
            return
        if u.path in ("/bookmark_add", "/bookmark_del"):
            raw, _n = self._body(1024 * 1024)
            try:
                req = json.loads((raw or b"{}").decode("utf-8"))
            except Exception:
                req = {}
            if not isinstance(req, dict):
                req = {}
            jid = str(req.get("j") or "")
            if u.path == "/bookmark_add":
                self._json(svc.bookmark_add(jid, req.get("name", ""), req.get("bi", 0)))
            else:
                self._json(svc.bookmark_del(jid, req.get("id", "")))
            return
        if u.path == "/download_only":
            # 仅下载不转换：只给未转换的源文件副本，多文件可打包 ZIP。
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                paths = [str(x) for x in (req.get("paths") or [])]
                want_zip = bool(req.get("zip", False))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            items = svc.download_only(paths, want_zip)
            self._json({"ok": bool(items), "items": items,
                        "error": None if items else "没有可用文件（文件不存在或不可读）"})
            return
        if u.path == "/browse_batch_ocr":
            # 手机端磁盘浏览：多选/全选图片 → 按数字升序逐张识别并追加文字。
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                paths = [str(x) for x in (req.get("paths") or [])]
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            jid, total, err = batch_ocr_start(paths)
            self._json({"ok": bool(jid), "id": jid, "total": total,
                        "error": err or None}, 200 if jid else 400)
            return
        if u.path == "/browse_pick":
            # 只读选书：把本地书复制一份到中转目录，原文件绝不改动/删除。
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                paths = [str(x) for x in (req.get("paths") or [])]
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            if getattr(svc, "single_file", False):
                paths = paths[:1]
            picked = svc.pick_local(paths)
            self._json({"ok": bool(picked), "items": picked,
                        "error": None if picked else "没有可用文件（格式不支持或文件不存在）"})
            return
        if u.path == "/convert_paths":
            # 浏览页勾选中电脑文件后一点即可转换：服务端复制入队并直接开工。
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            jid, count, err = svc.convert_local(req)
            self._json({"ok": bool(jid), "id": jid, "count": count,
                        "error": err}, 200 if jid else 409)
            return
        if u.path == "/convert":
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            jid = svc.start_convert(req)
            if not jid:
                self._json({"ok": False, "error": "已有转换正在进行，请等完成或点停止。"}, 409)
                return
            self._json({"ok": True, "id": jid})
            return
        if u.path == "/stop":
            svc.stop_convert()
            self._json({"ok": True})
            return
        if u.path in ("/shutdown", "/shutdown_cancel"):
            if u.path == "/shutdown":
                ok, info = remote_shutdown(60)
                self._json({"ok": ok, "seconds": info} if ok
                           else {"ok": False, "error": info}, 200)
            else:
                ok, info = cancel_shutdown()
                self._json({"ok": ok, "error": None if ok else info}, 200)
            return
        self._json({"error": "Not found"}, 404)


# ---------------------------------------------------------------------------
# 只读磁盘浏览（严格只读：只列目录、只复制副本，绝不删/改/写用户磁盘）
# ---------------------------------------------------------------------------
def _name_key(name):
    """文件管理器排序键：字母开头按 A→Z 排在最前，其余稳定跟在后面。

    大小写不敏感（casefold），同名时以原名做次级键保证顺序稳定；不依赖
    系统 locale，避免不同电脑上中文/数字条目顺序漂移。
    """
    s = str(name)
    lead = s[:1].lower()
    group = 0 if "a" <= lead <= "z" else 1
    return (group, s.casefold(), s)


def disk_roots():
    """列出所有可访问磁盘根目录 + 用户常用目录（只读）。"""
    roots = []
    import string
    for c in string.ascii_uppercase:
        d = c + ":\\"
        try:
            if os.path.exists(d):
                roots.append({"path": d, "name": c + " 盘", "kind": "drive"})
        except Exception:
            pass
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    for name, sub in (("用户文档", "Documents"), ("桌面", "Desktop"),
                      ("下载", "Downloads"), ("用户主目录", "")):
        p = home / sub if sub else home
        try:
            if p.is_dir():
                roots.append({"path": str(p), "name": name, "kind": "shortcut"})
        except Exception:
            pass
    roots.sort(key=lambda x: _name_key(x["name"]))
    return roots


def list_dir_readonly(path):
    """只读列出目录：全部子目录 + 全部文件（正常文件管理器式，不按格式隐藏文件）。

    每个文件带 kind：book 表示可转换/可在手机上阅读，other 表示其它格式
    （仍可「仅下载」「打包下载」，只是不提供阅读与转换入口）。绝不写/删/改名。
    """
    try:
        p = Path(path)
        if not p.is_dir():
            return None
        parent = str(p.parent)
        dirs, files = [], []
        for child in p.iterdir():
            try:
                if child.name.startswith("."):
                    continue
                if child.is_dir():
                    dirs.append({"name": child.name, "path": str(child)})
                elif child.is_file():
                    ext = child.suffix.lower()
                    files.append({"name": child.name, "path": str(child),
                                  "size": child.stat().st_size,
                                  "kind": "book" if ext in _ALLOWED else "other"})
            except Exception:
                pass
        dirs.sort(key=lambda x: _name_key(x["name"]))
        files.sort(key=lambda x: _name_key(x["name"]))
        return {"path": str(p), "parent": parent, "dirs": dirs, "files": files}
    except Exception:
        return None


def search_readonly(path, term, limit=200, max_depth=6, seconds=8.0):
    """只读递归搜索：在指定目录下按名称（不区分大小写）匹配关键词。

    只列目录、只读 stat，绝不写/删/改名用户磁盘。带深度、数量、耗时三重
    上限，避免在系统盘或大目录上一搜就卡住网页。空关键词返回 None，由前端
    走「当前文件夹本地过滤」，不发起全盘遍历。
    """
    t = str(term or "").strip().casefold()
    if not t:
        return None
    root = Path(path)
    try:
        if not root.is_dir():
            return None
    except Exception:
        return None
    out, started = [], time.monotonic()

    def walk(folder, depth):
        try:
            children = list(folder.iterdir())
        except Exception:
            return
        for c in children:
            if len(out) >= limit or time.monotonic() - started > seconds:
                return
            try:
                if c.name.startswith("."):
                    continue
                is_dir = c.is_dir()
                rec = {"name": c.name, "path": str(c), "dir": is_dir}
                if is_dir:
                    rec["kind"] = "dir"
                else:
                    rec["size"] = c.stat().st_size
                    rec["kind"] = "book" if c.suffix.lower() in _ALLOWED else "other"
                if t in c.name.casefold():
                    out.append(rec)
                if is_dir and depth < max_depth:
                    walk(c, depth + 1)
            except Exception:
                continue

    walk(root, 0)
    out.sort(key=lambda x: _name_key(x["name"]))
    return {"path": str(root), "items": out[:limit], "truncated": len(out) >= limit}


class LanConvertService:
    """局域网手机传文件转换服务（后台线程 + 单worker转换 + 主线程无关）。"""

    def __init__(self, folder, notify=None, port=DEFAULT_PORT, code=None,
                 single_file=False, gpu_getter=None):
        self.folder = Path(folder)
        self.single_file = bool(single_file)
        # GPU 开关动态读取：用户在设置里改「GPU 加速」后，手机转换下次即生效，
        # 不用重启服务。getter 从程序当前 settings 读，兼容设置整体替换的阅读器。
        self.gpu_getter = gpu_getter if callable(gpu_getter) else (lambda: True)  # 强制 GPU
        self.notify = notify
        self.port = int(port or DEFAULT_PORT)
        self.code = code or make_code()
        self._httpd = None
        self._thread = None
        self._lock = threading.RLock()
        self._uploads = {}          # token -> {name, path, origin?}
        self._picked = []           # 当前「待转换列表」的 token 顺序，供网页重开后恢复
        self._tokens = {}           # 下载令牌 -> 结果路径
        # 3.6.22：单击已完成条目直下原格式的令牌，以及本批打包 ZIP 缓存；
        # 「清理已完成」只删这些网页侧令牌/缓存，电脑输出文件不动。
        self._done_tokens = set()
        self._batch_pack = None
        self._jobs = {}             # job id -> 状态 dict
        self.read_hub = webread.SessionHub()  # 手机网页直接阅读的流式会话
        # 书签按书保存在应用数据目录（不在手机上传的三个中转目录内），
        # 启动清理只清中转副本，书签因此能重开同一本书时保留。
        self.bookmarks = webread.BookmarkStore(
            Path(os.environ.get("MOXIANG_PORTABLE_DATA") or os.environ.get("APPDATA") or str(Path.home())) / "墨香网页阅读")
        self._job_seq = 0
        self._cur = None            # 当前 job id
        self._stop = threading.Event()
        self._worker = None
        self.ip = ""
        self.error = ""
        self.uploads = self.folder / "待转换"
        self.results = self.folder / "转换结果"
        # 「仅下载 / 打包下载」产生的源文件副本与 ZIP 都放在应用自己的中转目录，
        # 启动清理会清掉 lan_convert_dir 下所有子项，退出软件下次打开即丢弃。
        self.downloads = self.folder / "仅下载"
        # 3.6.21 网页点「已完成任务」时打包的 ZIP 缓存：只放网页下载用的临时
        # 副本，启动清理会随整个中转目录一起清掉，不碰电脑上的输出文件。
        self.web_packs = self.folder / "网页打包"

    # ---- 上传 / 下载 ----
    def save_upload(self, raw, name):
        with self._lock:
            self.uploads.mkdir(parents=True, exist_ok=True)
            token = secrets.token_hex(12)
            ext = Path(name).suffix.lower()
            stem = re.sub(r'[^\w\u4e00-\u9fff.-]', "_", Path(name).stem)[:60] or "文件"
            # 直接用源文件同名，不加 token/序号前缀；仅真重名时加 _N 区分。
            dest = self.uploads / (stem + ext)
            k = 1
            while dest.exists():
                dest = self.uploads / ("%s_%d%s" % (stem, k, ext))
                k += 1
            with open(dest, "wb") as f:
                f.write(raw)
            realname = dest.name
            self._uploads[token] = {"name": realname, "path": str(dest)}
            self._picked.append(token)
        return token, realname

    def pick_local(self, paths, any_format=False):
        """只读取本地书并复制副本进中转目录；绝不改动/删除/重命名原文件。

        网页浏览到的磁盘文件是用户原文件，这里只做两件事：
          1) open(src,'rb') 只读打开；
          2) 写入 self.uploads（应用自己的中转目录）里的副本。
        源文件路径只用于读取，从不出现在任何写/删/改名调用里。返回的 token
        与手机上传走完全相同的转换/下载/清理链路。
        any_format=True 时不限于书籍格式，用于「仅下载不转换」。
        """
        import shutil
        items = []
        with self._lock:
            self.uploads.mkdir(parents=True, exist_ok=True)
            for raw in paths:
                try:
                    src = Path(raw)
                    if not src.is_file():
                        continue
                    ext = src.suffix.lower()
                    if not any_format and ext not in _ALLOWED:
                        continue
                    # 同一个电脑文件已经加入过且副本还在时直接复用，避免反复
                    # 点「加入转换列表」把中转目录堆满同名副本。
                    dup = None
                    for t in self._picked:
                        rec = self._uploads.get(t)
                        if (rec and rec.get("origin") == str(src)
                                and Path(rec["path"]).is_file()):
                            dup = (t, rec["name"], Path(rec["path"]).stat().st_size)
                            break
                    if dup:
                        items.append({"token": dup[0], "name": dup[1],
                                      "size": dup[2], "origin": src.name})
                        continue
                    stem = re.sub(r'[^\w\u4e00-\u9fff.-]', "_", src.stem)[:60] or "文件"
                    dest = self.uploads / (stem + ext)
                    k = 1
                    while dest.exists():
                        dest = self.uploads / ("%s_%d%s" % (stem, k, ext))
                        k += 1
                    shutil.copy2(str(src), str(dest))   # 只读源 → 写中转副本
                    token = secrets.token_hex(12)
                    realname = dest.name
                    self._uploads[token] = {"name": realname, "path": str(dest),
                                            "origin": str(src)}
                    self._picked.append(token)
                    items.append({"token": token, "name": realname,
                                  "size": dest.stat().st_size,
                                  "origin": src.name})
                except Exception:
                    continue
        return items

    def picked_list(self):
        """当前待转换列表（跨页面/刷新可恢复）：只返回副本仍有效的条目。"""
        with self._lock:
            out = []
            for t in list(self._picked):
                rec = self._uploads.get(t)
                if not rec or not Path(rec["path"]).is_file():
                    continue
                try:
                    size = Path(rec["path"]).stat().st_size
                except Exception:
                    size = 0
                out.append({"token": t, "name": rec["name"], "size": size})
            return out

    def convert_local(self, req):
        """网页磁盘浏览页「转换所选文件」：勾选的电脑文件直接复制入队并开工。

        与手机文件管理/相册一致：点功能按钮时文件已经进列表，不再要求用户
        回到转换页重新用系统文件框选一次。返回 (job id, 数量, 中文失败原因)。
        """
        paths = [str(x) for x in (req.get("paths") or [])]
        if self.single_file:
            paths = paths[:1]
        if not paths:
            return None, 0, "请先选择要转换的文件"
        picked = self.pick_local(paths)
        if not picked:
            return None, 0, "没有可用文件（格式不支持或文件不存在）"
        jid = self.start_convert({
            "fmt": str(req.get("fmt", "txt")).lower(),
            "mode": req.get("mode", "single"),
            "files": [x["token"] for x in picked],
            "zip": bool(req.get("zip", False)),
            "opts": req.get("opts"),
        })
        if not jid:
            return None, len(picked), "已有转换正在进行，请等完成或点停止"
        return jid, len(picked), None

    def download(self, handler, token):
        with self._lock:
            path = self._tokens.get(token)
        if not path or not Path(path).is_file():
            handler._json({"error": "下载链接已失效，请重新转换"}, 404)
            return
        try:
            _net.serve_file_range(handler, Path(path))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:3420")

    def download_only(self, paths, want_zip=False):
        """「仅下载（不转换）」：把选中的原文件复制一份到应用自己的中转目录，
        注册下载令牌；多文件且 want_zip 时另打一个 ZIP。只提供未转换的源文件，
        不启动任何转换。产物全在 self.folder 下，退出软件/下次启动会被清掉，
        用户电脑上的原文件始终只读、不动。
        """
        import shutil
        out, copies = [], []
        self.downloads.mkdir(parents=True, exist_ok=True)
        # 每批独立子目录：重复下载同名文件也不会出现 _1 后缀，启动清理时整批丢弃。
        batch = self.downloads / ("批次_" + secrets.token_hex(6))
        batch.mkdir(parents=True, exist_ok=True)
        with self._lock:
            used = set()
            for raw in paths:
                try:
                    src = Path(raw)
                    if not src.is_file():
                        continue
                    nm = src.name
                    k = 1
                    while nm in used:
                        nm = "%s_%d%s" % (src.stem, k, src.suffix)
                        k += 1
                    used.add(nm)
                    dest = batch / nm
                    shutil.copy2(str(src), str(dest))   # 只读源 → 写应用自己的副本
                    copies.append((nm, str(dest)))
                    tok = secrets.token_hex(12)
                    self._tokens[tok] = str(dest)
                    out.append({"name": nm, "size": dest.stat().st_size,
                                "token": tok})
                except Exception:
                    continue
        if want_zip and len(copies) >= 2:
            try:
                import zipfile
                zpath = batch / "源文件打包.zip"
                with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
                    for nm, cpath in copies:
                        if Path(cpath).is_file():
                            zf.write(cpath, nm)
                if zpath.is_file() and zpath.stat().st_size > 0:
                    tok = secrets.token_hex(12)
                    with self._lock:
                        self._tokens[tok] = str(zpath)
                    out.insert(0, {"name": zpath.name,
                                   "size": zpath.stat().st_size,
                                   "token": tok, "zip": True})
            except Exception as _e:
                _diag.swallow(_e, "moxiang_lan_convert.py:3472")
        return out

    def clear(self):
        with self._lock:
            if self._cur and self._jobs.get(self._cur, {}).get("state") == "running":
                return False
            import shutil
            for d in (self.uploads, self.results, self.downloads):
                if d.exists():
                    shutil.rmtree(d, ignore_errors=True)
                d.mkdir(parents=True, exist_ok=True)
            self._uploads.clear()
            self._picked.clear()
            self._tokens.clear()
            # 清空后进度小窗不该再留着已失效的下载令牌/链接；
            # 历史 job 的文案与状态保留，只是不再计入「最近完成」展示期。
            for j in self._jobs.values():
                j["finished"] = None
                j["results"] = []
            return True

    # ---- 转换 ----
    def start_convert(self, req):
        with self._lock:
            if self._cur and self._jobs.get(self._cur, {}).get("state") == "running":
                return None
            fmt = str(req.get("fmt", "txt")).lower()
            if fmt not in core.OUTPUT_KEYS:
                return None
            mode = req.get("mode", "single")
            if mode not in ("single", "merge"):
                mode = "single"
            tokens = [str(t) for t in (req.get("files") or [])]
            if self.single_file:
                # 阅读器手机页只做单文件导出：强制取第一个、禁用合并。
                mode = "single"
                tokens = tokens[:1]
            paths = []
            for t in tokens:
                rec = self._uploads.get(t)
                if rec and Path(rec["path"]).is_file():
                    paths.append(rec["path"])
            if not paths:
                return None
            want_zip = (bool(req.get("zip", False)) and mode == "single"
                        and len(paths) >= 2)
            self._job_seq += 1
            jid = str(self._job_seq)
            self._jobs[jid] = {"state": "pending", "msg": "准备中", "ratio": 0.0,
                               "results": [], "fmt": fmt, "mode": mode,
                               "paths": paths, "want_zip": want_zip,
                               "opts": parse_enhance_opts(req)}
            self._cur = jid
            self._stop.clear()
            self._worker = threading.Thread(target=self._run, args=(jid,),
                                            name="MoxiangLanConvert", daemon=True)
            self._worker.start()
            return jid

    def stop_convert(self):
        self._stop.set()

    def _progress(self, jid, text, ratio):
        with self._lock:
            j = self._jobs.get(jid)
            if j is not None:
                j["msg"] = str(text)[:200]
                r = max(0.0, min(1.0, float(ratio or 0)))
                # 内核某些阶段（如增强处理）会在还没写完时回报 1.0；
                # 只要任务没真正结束就不显示 100%，避免「卡在 100%」的假象。
                if j["state"] == "running":
                    r = min(r, 0.99)
                j["ratio"] = r
                j["touched"] = time.monotonic()

    def _progress_msg(self, jid, text):
        """只更新阶段文案、不动进度比例（深度校对这类附加阶段专用）。"""
        with self._lock:
            j = self._jobs.get(jid)
            if j is not None:
                j["msg"] = str(text)[:200]
                j["touched"] = time.monotonic()

    def _run(self, jid):
        with self._lock:
            j = self._jobs[jid]
            fmt, mode, paths = j["fmt"], j["mode"], list(j["paths"])
            opts = dict(j.get("opts") or ENHANCE_DEFAULTS)
            j["state"] = "running"
            j["touched"] = time.monotonic()
        # 心跳：内核某些阶段（尤其增强型深度校对）无法回报进度时，也让网页
        # 与读屏持续看到「仍在处理、已用时」，不会被误认为卡死。
        hb_stop = threading.Event()
        def _heartbeat():
            t0 = time.monotonic()
            while not hb_stop.wait(3):
                with self._lock:
                    jj = self._jobs.get(jid)
                    if jj is None or jj["state"] != "running":
                        return
                    if time.monotonic() - jj.get("touched", t0) < 6:
                        continue
                    base = jj["msg"].split("（仍在处理")[0]
                    jj["msg"] = ("%s（仍在处理，已用时 %d 秒）"
                                 % (base[:150], int(time.monotonic() - t0)))[:200]
                    jj["touched"] = time.monotonic()
        hb = threading.Thread(target=_heartbeat, name="MoxiangLanHeartbeat", daemon=True)
        hb.start()
        merge_tmp = None
        try:
            self.results.mkdir(parents=True, exist_ok=True)
            out = []
            no_text = []
            failures = []
            img_exts = tuple(e.lower() for e in core.IMAGE_INPUT_EXTS)
            if mode == "single":
                total = len(paths)
                for i, src in enumerate(paths):
                    if self._stop.is_set():
                        break
                    # 图片源先只读预检：无可识别文字时不静默产出空文档，
                    # 改为收集原图路径，最后给「仅下载原图」的明确提示。
                    if Path(src).suffix.lower() in img_exts:
                        self._progress(jid, "正在检查第 %d/%d 张图片有无文字"
                                       % (i + 1, total), i / max(1, total))
                        if not image_has_text(src):
                            no_text.append(str(src))
                            continue
                    self._progress(jid, "正在转换第 %d/%d 个" % (i + 1, total),
                                   i / max(1, total))
                    def cb(msg, ratio, _st=None, i=i):
                        m = str(msg or "")
                        txt = "第 %d/%d：%s" % (i + 1, total, m)
                        # 深度校对/模型加载是附加的长耗时阶段：把窗口进度映射到
                        # 90~98% 的尾部区间，进度条会持续推进、又绝不会假满
                        # 100%（真正完成才由 _run 置 1.0），避免「卡在 100%」。
                        if m.startswith("深度校对"):
                            mm = re.search(r"(\d+)/(\d+)", m)
                            if mm:
                                sub = min(0.98, 0.90 + 0.08 * int(mm.group(1))
                                          / max(1, int(mm.group(2))))
                                self._progress(jid, txt, (i + sub) / max(1, total))
                            else:
                                self._progress_msg(jid, txt)
                        elif m.startswith("加载纠错模型"):
                            self._progress_msg(jid, txt)
                        else:
                            self._progress(jid, txt,
                                           (i + max(0, float(ratio or 0))) / max(1, total))
                    res = core.convert(src, self.results, fmt, progress=cb,
                                       pause_ctrl=_StopCtrl(self._stop),
                                       use_dml=bool(self.gpu_getter()), **opts)
                    if res.output and Path(res.output).is_file():
                        out.append(res.output)
                    else:
                        w = [str(x) for x in (res.warnings or []) if x]
                        failures.append(friendly_export_error(
                            Exception(w[-1]) if w else Exception("no output"),
                            "第 %d/%d 个文件的格式写出（%s）"
                            % (i + 1, total, core.OUTPUT_LABEL.get(fmt, fmt))))
            else:
                import shutil
                merge_tmp = self.results / ("_合并中间_" + jid)
                if merge_tmp.exists():
                    shutil.rmtree(merge_tmp, ignore_errors=True)
                merge_tmp.mkdir(parents=True, exist_ok=True)
                self._progress(jid, "正在逐份转成文字", 0.05)
                txts = []
                total = len(paths)
                for i, src in enumerate(paths):
                    if self._stop.is_set():
                        break
                    res = core.convert(src, merge_tmp, "txt",
                                       pause_ctrl=_StopCtrl(self._stop),
                                       use_dml=bool(self.gpu_getter()), **opts)
                    if res.output and Path(res.output).is_file():
                        txts.append(res.output)
                    self._progress(jid, "已整理 %d/%d 份" % (i + 1, total),
                                   0.05 + 0.45 * (i + 1) / max(1, total))
                if self._stop.is_set():
                    pass
                elif not txts:
                    self._progress(jid, "没有可合并的文字", 0.5)
                elif len(txts) == 1:
                    # 只有一份有效文字：直接按目标格式导出
                    res = core.convert(txts[0], self.results, fmt,
                                       pause_ctrl=_StopCtrl(self._stop),
                                       use_dml=bool(self.gpu_getter()), **opts)
                    if res.output and Path(res.output).is_file():
                        out.append(res.output)
                else:
                    import moxiang_merge as merge
                    ext = (core.OUTPUT_EXT.get(fmt) or ".epub").lstrip(".")
                    final = self.results / ("合并输出." + ext)
                    k = 1
                    while final.exists():
                        final = self.results / ("合并输出_%d.%s" % (k, ext))
                        k += 1
                    def mcb(msg, ratio):
                        self._progress(jid, "合并：" + str(msg), 0.5 + 0.5 * float(ratio or 0))
                    merge.merge_books(txts, final, fmt, progress=mcb,
                                      pause_ctrl=_StopCtrl(self._stop),
                                      settings=opts)
                    if final.is_file():
                        out.append(str(final))
            # 多选逐文件模式：把本批全部成品打包成一个 ZIP，方便手机一次下载。
            zip_path = None
            if (mode == "single" and j.get("want_zip") and not self._stop.is_set()
                    and len(out) >= 2):
                try:
                    import zipfile
                    self._progress(jid, "正在打包 ZIP…", 0.98)
                    # 规范名，不带时间戳/批次号；仅重名时加后缀区分。
                    zpath = self.results / "批量成品.zip"
                    k = 1
                    while zpath.exists():
                        zpath = self.results / ("批量成品_%d.zip" % k)
                        k += 1
                    seen = {}
                    pack_files = [p for p in out if Path(p).is_file()]
                    pack_total = len(pack_files)
                    pack_done = 0
                    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
                        for p in out:
                            if not Path(p).is_file():
                                continue
                            nm = Path(p).name
                            if nm in seen:
                                seen[nm] += 1
                                stem, ext = Path(nm).stem, Path(nm).suffix
                                nm = "%s_%d%s" % (stem, seen[nm], ext)
                            else:
                                seen[nm] = 1
                            self._progress(jid, "正在打包 ZIP：第 %d/%d 个成品" % (pack_done + 1, pack_total),
                                           0.98 + 0.02 * (pack_done + 1) / max(1, pack_total))
                            zf.write(p, nm)
                            pack_done += 1
                    if zpath.is_file() and zpath.stat().st_size > 0:
                        zip_path = str(zpath)
                except Exception:
                    zip_path = None
            with self._lock:
                j = self._jobs[jid]
                j["no_text_paths"] = list(no_text)
                if no_text and not out and not self._stop.is_set():
                    j["state"] = "no_text"
                    j["msg"] = ("所选图片没有可识别文字，未生成空文档。"
                                "可点「仅下载原图（不转换）」保存源文件，"
                                "或换一张带文字的图片再导出。")
                    j["ratio"] = 1.0
                    j["results"] = []
                    return
                if not out and failures and not self._stop.is_set():
                    j["state"] = "error"
                    j["msg"] = failures[-1]
                    j["ratio"] = 0.0
                    j["results"] = []
                    return
                j["results"] = []
                if zip_path and Path(zip_path).is_file():
                    tok = secrets.token_hex(12)
                    self._tokens[tok] = zip_path
                    j["results"].append({"name": Path(zip_path).name,
                                         "size": Path(zip_path).stat().st_size,
                                         "token": tok, "zip": True})
                for p in out:
                    if Path(p).is_file():
                        tok = secrets.token_hex(12)
                        self._tokens[tok] = p
                        j["results"].append({"name": Path(p).name,
                                             "size": Path(p).stat().st_size,
                                             "token": tok})
                stopped = self._stop.is_set()
                j["state"] = "stopped" if stopped else "done"
                j["msg"] = ("已停止" if stopped else
                            ("完成" + ("；其中 %d 张图片无可识别文字，未生成空文档，"
                                      "可点「仅下载原图」保存源文件" % len(no_text)
                                      if no_text else "")))
                j["ratio"] = 1.0
        except Exception as e:
            with self._lock:
                j = self._jobs[jid]
                j["state"] = "error"
                j["msg"] = friendly_export_error(e, "转换流程")
        finally:
            hb_stop.set()
            # 完成时间供全局进度小窗判断「最近完成」是否还在展示期内。
            with self._lock:
                jf = self._jobs.get(jid)
                if jf is not None:
                    jf["finished"] = time.monotonic()
            # 合并用的中间 TXT 不留垃圾；逐份转换结果已在 results 里。
            if merge_tmp is not None and merge_tmp.exists():
                try:
                    import shutil
                    shutil.rmtree(merge_tmp, ignore_errors=True)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_lan_convert.py:3770")
            if self.notify:
                try:
                    self.notify()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_lan_convert.py:3775")

    def pack_done(self, index):
        """网页点某个已完成条目：直接下载该任务在电脑上的输出原文件（不压缩）。

        3.6.22：单个已完成条目不再打包 ZIP，保持输出自身格式（PDF / EPUB /
        TXT 等）直接下载。只注册只读下载令牌，不复制、不修改电脑输出文件；
        令牌只存在于内存，重启应用或「清理已完成」后失效。
        """
        try:
            idx = int(index)
        except Exception:
            return {"ok": False, "error": "参数不正确"}
        s = task_status.snapshot()
        ev = None
        for e in (s.get("events") or []):
            try:
                if int(e.get("index") or 0) == idx:
                    ev = e
                    break
            except Exception:
                continue
        if ev is None:
            return {"ok": False, "error": "找不到该已完成任务，可能已被清理或应用已重启"}
        out = str(ev.get("out") or "")
        out_p = Path(out) if out else None
        if out_p is None or not out_p.is_file():
            return {"ok": False, "error": "该任务没有可打开的电脑输出文件（可能失败或未生成）"}
        target = os.path.abspath(str(out_p))
        with self._lock:
            tok = ""
            for k_, p_ in self._tokens.items():
                if os.path.abspath(str(p_)) == target:
                    tok = k_
                    break
            if not tok:
                tok = secrets.token_hex(12)
                self._tokens[tok] = target
            # 3.6.22：复用的令牌也登记为网页侧令牌，「清理已完成」后一并失效
            self._done_tokens.add(tok)
            return {"ok": True, "token": tok, "name": out_p.name,
                    "size": out_p.stat().st_size, "file": out_p.name,
                    "mode": "file",
                    "ext": out_p.suffix.lstrip(".").lower()}

    def pack_batch(self):
        """网页「打包下载本批次已完成任务」：只在可下载输出 >= 2 个时才打包。

        3.6.22：把本批已完成事件对应的电脑输出文件（只读）合成一个 ZIP 放到
        应用自己的网页缓存目录（手机传文件转换/网页打包），返回下载令牌；
        重复点击复用同一份缓存，输出变化时重打。只有一个输出时提示直接点击
        条目下载原格式。绝不修改、不移动、不删除电脑输出文件。
        """
        import zipfile
        s = task_status.snapshot()
        outs, seen = [], set()
        for e in (s.get("events") or []):
            out = str(e.get("out") or "")
            if not out:
                continue
            ap = os.path.abspath(out)
            try:
                if ap in seen or not os.path.isfile(ap):
                    continue
            except Exception:
                continue
            seen.add(ap)
            outs.append(Path(ap))
        if len(outs) < 2:
            if not outs:
                return {"ok": False, "error": "当前没有可下载的已完成输出文件"}
            return {"ok": False,
                    "error": "本批次只有一个可下载文件，请直接点击条目下载原文件"}
        # 3.6.22：同秒内输出更新也要重打包，指纹用纳秒修改时间 + 大小
        fp = "|".join("%s:%d:%d" % (p, p.stat().st_size, p.stat().st_mtime_ns)
                      for p in outs)
        self.web_packs.mkdir(parents=True, exist_ok=True)
        zname = "本批已完成_%d个文件.zip" % len(outs)
        zpath = self.web_packs / zname
        with self._lock:
            cache = self._batch_pack or {}
            fresh = (cache.get("fp") == fp and zpath.is_file()
                     and zpath.stat().st_size > 0)
            if fresh:
                tok = cache.get("token") or ""
                if not tok or self._tokens.get(tok) != str(zpath):
                    tok = secrets.token_hex(12)
                    self._tokens[tok] = str(zpath)
                    self._batch_pack = {"fp": fp, "token": tok}
                return {"ok": True, "token": tok, "name": zname,
                        "size": zpath.stat().st_size, "count": len(outs),
                        "mode": "zip", "files": [p.name for p in outs]}
            tmp = zpath.with_name(zname + ".part")
            used = set()
            try:
                with zipfile.ZipFile(str(tmp), "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in outs:
                        nm = p.name
                        k = 1
                        while nm in used:
                            nm = "%s_%d%s" % (p.stem, k, p.suffix)
                            k += 1
                        used.add(nm)
                        zf.write(str(p), nm)
                os.replace(str(tmp), str(zpath))
            except Exception as e:
                try:
                    tmp.unlink()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_lan_convert.py:pack_batch")
                return {"ok": False, "error": "打包失败：%s" % str(e)[:80]}
            # 清掉上一批遗留的旧批次 ZIP，网页缓存只保留当前这一份
            for old in self.web_packs.glob("本批已完成_*.zip"):
                if old.name != zname:
                    try:
                        old.unlink()
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_lan_convert.py:pack_batch_old")
            old_tok = cache.get("token")
            if old_tok:
                self._tokens.pop(old_tok, None)
            tok = secrets.token_hex(12)
            self._tokens[tok] = str(zpath)
            self._batch_pack = {"fp": fp, "token": tok}
            return {"ok": True, "token": tok, "name": zname,
                    "size": zpath.stat().st_size, "count": len(outs),
                    "mode": "zip", "files": [p.name for p in outs]}

    def clear_done_web(self):
        """网页「清理已完成」：清空内存里的已完成记录 + 删除网页缓存 ZIP。

        只清网页侧：状态中心内存与 self.web_packs 下的临时 ZIP / 下载令牌；
        绝不删除电脑上转存导出的文件，也不打断正在进行的转换。
        """
        import shutil
        cleared = task_status.clear_done()
        removed = 0
        packdir = os.path.abspath(str(self.web_packs))
        try:
            if self.web_packs.exists():
                for p in list(self.web_packs.iterdir()):
                    try:
                        if p.is_dir() and not p.is_symlink():
                            shutil.rmtree(str(p), ignore_errors=True)
                        else:
                            p.unlink()
                        removed += 1
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_lan_convert.py:clear_done")
            with self._lock:
                for tok in [t for t, p in list(self._tokens.items())
                            if os.path.dirname(os.path.abspath(str(p))) == packdir]:
                    self._tokens.pop(tok, None)
                # 3.6.22：直下原格式的令牌只在网页侧有效，清理后一并失效
                for tok in list(self._done_tokens):
                    self._tokens.pop(tok, None)
                self._done_tokens.clear()
                if self._batch_pack:
                    self._tokens.pop(self._batch_pack.get("token"), None)
                self._batch_pack = None
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:clear_done")
        return {"ok": True, "cleared": cleared, "removed": removed}

    def desktop_tasks(self):
        """电脑端转换状态快照：与系统托盘提示 / 菜单状态行同源，纯内存。

        GUI 线程写 moxiang_task_status，HTTP 线程读同一模块单例；没有文件、
        没有注册表、没有缓存，桌面应用重启后这里自然变成空白状态。
        3.6.22：附带 downloadable（可下载输出条数）与 can_pack_batch
        （>= 2 个输出时才在页面显示「打包下载本批次已完成任务」按钮）。
        """
        s = task_status.snapshot()
        s["ok"] = True
        n = sum(1 for e in (s.get("events") or []) if e.get("out"))
        s["downloadable"] = n
        s["can_pack_batch"] = n >= 2
        return s

    def status(self, jid):
        with self._lock:
            j = self._jobs.get(str(jid) or self._cur)
            if j is None:
                return {"state": "none", "msg": "", "ratio": 0, "results": []}
            return {"state": j["state"], "msg": j["msg"], "ratio": j["ratio"],
                    "results": j["results"],
                    "no_text_paths": j.get("no_text_paths", [])}

    def tasks(self):
        """全局进度小窗的状态快照：正在转换的任务 + 最近完成可下载的任务。

        没有活动任务、也没有展示期内的已完成任务时返回两个 None，前端据此
        完全不渲染小窗。只读取内存状态，不改动任何任务或文件。
        """
        def snap(jid, j):
            return {"id": str(jid), "state": j.get("state", ""),
                    "msg": j.get("msg", ""), "ratio": j.get("ratio", 0.0),
                    "fmt": j.get("fmt", ""), "mode": j.get("mode", ""),
                    "opts": dict(j.get("opts") or ENHANCE_DEFAULTS),
                    "results": [dict(r) for r in (j.get("results") or [])]}
        now = time.monotonic()
        with self._lock:
            active = None
            j = self._jobs.get(self._cur) if self._cur else None
            if j is not None and j.get("state") in ("pending", "running"):
                active = snap(self._cur, j)
            recent = None
            order = sorted(self._jobs, key=lambda x: int(x) if x.isdigit() else -1,
                           reverse=True)
            for jid in order:
                jj = self._jobs[jid]
                fin = jj.get("finished")
                if fin is None or now - fin > TASK_WINDOW_TTL:
                    continue
                if jj.get("state") in ("pending", "running"):
                    continue
                recent = snap(jid, jj)
                break
        return {"ok": True, "active": active, "recent": recent}

    # ---- 网页书库与书签（与电脑端书库、书签共用同一份数据和进度） ----
    def library_html(self, code):
        """网页「书库与书签」总入口：只提供「书库」「书签」两个按钮。"""
        k = quote(str(code or ""), safe="")
        return LIBRARY_PAGE.replace("__K__", k)

    def _library_items(self):
        try:
            import moxiang_reader_data as rd
            return list(rd.load_library().get("library", []))
        except Exception:
            return []

    def library_books_html(self, code, cat=""):
        """书库页：分类与电脑端书库对话框同源同口径，按分类列出书籍。

        分类名、每本书的收藏夹归属、已读未读全部取自同一份 library.json，
        电脑端改动后网页刷新即同步；分类用 GET 参数切换，读屏可用 Tab
        逐项到达，当前分类带 aria-current="page"。
        """
        k = quote(str(code or ""), safe="")
        names = _library_categories()
        cat = str(cat or "")
        if cat not in names:
            cat = LIB_CAT_ALL
        try:
            import moxiang_reader_data as rd
            items = list(rd.library_items())
        except Exception:
            items = []
        # 与电脑端书库对话框 _filtered_items 一致的分类口径
        if cat == LIB_CAT_READ:
            items = [x for x in items if x.get("status") == "read"]
        elif cat == LIB_CAT_UNREAD:
            items = [x for x in items if x.get("status") != "read"]
        elif cat != LIB_CAT_ALL:
            items = [x for x in items if cat in x.get("collections", [])]
        # 与桌面阅读器书库对话框一致的「分类：」下拉框：label 关联 + 读屏
        # 逐项朗读 option，当前项 selected；选择后跳到对应 cat 的 URL。
        nav = ['<div class="catbar"><label for="catSel">分类：</label>',
               '<select id="catSel" aria-label="书库分类" '
               'onchange="location.href=this.value">']
        for nm in names:
            sel = ' selected' if nm == cat else ""
            nav.append('<option value="/library/books?k=%s&cat=%s"%s>%s</option>'
                       % (k, quote(nm, safe=""), sel, esc_html(nm)))
        nav.append("</select></div>")
        cards, paths_all = [], []
        for it in items:
            p = str(it.get("path", ""))
            if not p:
                continue
            title = str(it.get("title") or "") or Path(p).name
            try:
                pct = max(0, min(100, int(it.get("percent", 0) or 0)))
            except Exception:
                pct = 0
            # 整张卡片就是一个链接：读屏滑一下只读「书名，已阅读 N%」，
            # 不再分成标题、状态、按钮三次朗读，也不加多余提示。
            # 选择态才出现勾选框，勾选后底部才有对应操作按钮。
            u = quote(p, safe="")
            n = len(paths_all)
            paths_all.append(p)
            cards.append(
                '<div class="item">%s'
                '<a class="book" href="/read?p=%s&k=%s&src=lib" aria-label="%s，已阅读 %d%%">'
                '<span class="bt" aria-hidden="true">%s</span>'
                '<span class="bp" aria-hidden="true">已阅读 %d%%</span></a></div>'
                % (_lib_pick(n, title), u, k, esc_html(title), pct,
                   esc_html(title), pct))
        if not cards:
            cards.append('<div class="card"><p class="tip">暂无书籍</p></div>')
        cols = [c for c in names if c not in (LIB_CAT_ALL, LIB_CAT_READ,
                                              LIB_CAT_UNREAD)]
        acts = ['<div id="acts" class="acts hide" role="group" aria-label="选中项操作">']
        if cols:
            opts = "".join('<option value="%s">%s</option>'
                           % (esc_html(c), esc_html(c)) for c in cols)
            acts.append('<select id="colSel" aria-label="收藏夹">%s</select>' % opts)
            acts.append('<button id="bMove" type="button">移动到收藏夹</button>')
        acts.append('<input id="colNew" type="text" aria-label="新收藏夹名称" placeholder="新收藏夹名称">')
        acts.append('<button id="bNew" type="button">新建收藏夹</button>')
        if cat in cols:
            acts.append('<button id="bOut" type="button">移出本收藏夹</button>')
            acts.append('<button id="bDelCol" type="button">删除本收藏夹</button>')
        acts.append('<button id="bRead" type="button">标为已读</button>')
        acts.append('<button id="bUnread" type="button">标为未读</button>')
        acts.append('<button id="bDel" type="button">从书库移除</button>')
        acts.append("</div>")
        page = (LIBRARY_SUB_HEAD.replace("__TITLE__",
                    "书库" if cat == LIB_CAT_ALL else "书库 - " + cat)
                .replace("__K__", k))
        script = _lib_script(LIB_EDIT_COMMON_JS, LIB_BOOKS_JS,
                             code, cat, paths_all, "/library_edit")
        return (page + "".join(nav) + "".join(cards) + "".join(acts)
                + '<div id="stat" aria-live="polite"></div>' + script
                + "</body>\n</html>\n")

    def library_bookmarks_html(self, code):
        """书签页：按书列出网页书签（可直达）与电脑端书签名称。"""
        k = quote(str(code or ""), safe="")
        try:
            import moxiang_reader_data as rd
            pc_bm = rd.load_bookmarks()
        except Exception:
            pc_bm = {}
        cards, bm_items = [], []
        for it in self._library_items():
            p = str(it.get("path", ""))
            if not p:
                continue
            title = str(it.get("title") or "") or Path(p).name
            try:
                wb = self.bookmarks.list(self.bookmarks.key(p))
            except Exception:
                wb = []
            pc = pc_bm.get(p) or []
            if not wb and not pc:
                continue
            u = quote(p, safe="")
            parts = ['<div class="card">']
            web_names = set()
            for b in wb[:30]:
                nm = str(b.get("name") or "书签")
                web_names.add(nm)
                try:
                    bi = max(0, int(b.get("bi", 0) or 0))
                except Exception:
                    bi = 0
                # 链接名称就是书签名，滑一下读一个书签，不加动作说明与段号冗余提示。
                parts.append('<div class="bmrow">%s'
                             '<a class="lnk" href="/read?p=%s&k=%s&src=bm&bi=%d" aria-label="%s">'
                             '<span aria-hidden="true">%s</span></a></div>'
                             % (_lib_pick(len(bm_items), nm), u, k, bi,
                                esc_html(nm), esc_html(nm)))
                bm_items.append({"kind": "web", "path": p,
                                 "id": str(b.get("id") or ""), "name": nm})
            for b in pc[:20]:
                nm = str(b.get("label") or "书签")[:80]
                if nm in web_names:
                    continue
                # 电脑端书签只列名称本身，不加来源说明前缀。
                parts.append('<div class="bmrow">%s<span class="bmpc">%s</span></div>'
                             % (_lib_pick(len(bm_items), nm), esc_html(nm)))
                try:
                    pos = int(b.get("pos", 0) or 0)
                except Exception:
                    pos = 0
                bm_items.append({"kind": "pc", "path": p,
                                 "pos": pos, "name": nm})
            parts.append('</div>')
            cards.append("".join(parts))
        if not cards:
            cards.append('<div class="card"><p class="tip">暂无书签</p></div>')
        cols = [c for c in _library_categories()
                if c not in (LIB_CAT_ALL, LIB_CAT_READ, LIB_CAT_UNREAD)]
        acts = ['<div id="acts" class="acts hide" role="group" aria-label="选中项操作">']
        acts.append('<button id="bDel" type="button">删除书签</button>')
        acts.append('<input id="bmName" class="oneonly" type="text" aria-label="新书签名称" placeholder="新书签名称">')
        acts.append('<button id="bRename" class="oneonly" type="button">重命名书签</button>')
        if cols:
            opts = "".join('<option value="%s">%s</option>'
                           % (esc_html(c), esc_html(c)) for c in cols)
            acts.append('<select id="bmCol" aria-label="收藏夹">%s</select>' % opts)
            acts.append('<button id="bMove" type="button">把书移动到收藏夹</button>')
        acts.append('<input id="bmNewCol" type="text" aria-label="新收藏夹名称" placeholder="新收藏夹名称">')
        acts.append('<button id="bNew" type="button">新建收藏夹</button>')
        acts.append("</div>")
        page = (LIBRARY_SUB_HEAD.replace("__TITLE__", "书签")
                .replace("__K__", k))
        script = _lib_script(LIB_EDIT_COMMON_JS, LIB_BOOKMARKS_JS,
                             code, "", bm_items, "/bookmark_edit")
        return (page + "".join(cards) + "".join(acts)
                + '<div id="stat" aria-live="polite"></div>' + script
                + "</body>\n</html>\n")

    # ---- 网页端书库 / 书签编辑：与电脑端写同一份数据 ----
    @staticmethod
    def _edit_collections():
        return [c for c in _library_categories()
                if c not in (LIB_CAT_ALL, LIB_CAT_READ, LIB_CAT_UNREAD)]

    @staticmethod
    def _edit_paths(items):
        """只放行书库里真实存在的书，并换成库里的原始路径写法。"""
        try:
            import moxiang_reader_data as rd
        except Exception:
            return []
        out = []
        for x in list(items or [])[:200]:
            meta = rd.library_meta(str(x or ""))
            if meta is not None:
                out.append(str(meta.get("path") or ""))
        return [p for p in dict.fromkeys(out) if p]

    def _edit_move(self, paths, name, cat=""):
        """把书放进收藏夹；从当前收藏夹分类移动时先移出原分类。"""
        import moxiang_reader_data as rd
        colls = self._edit_collections()
        for p in paths:
            if cat and cat in colls and cat != name:
                rd.remove_book_collection(p, cat)
            rd.add_book_collection(p, name)
        return len(paths)

    def library_edit(self, req):
        """书库选择态操作：移动 / 新建 / 移出 / 删除收藏夹 / 已读未读 / 移除书籍。"""
        try:
            import moxiang_reader_data as rd
        except Exception:
            return {"ok": False, "error": "书库数据不可用"}
        action = str(req.get("action") or "")
        cat = str(req.get("cat") or "")
        name = str(req.get("name") or "").strip()[:60]
        colls = self._edit_collections()
        paths = self._edit_paths(req.get("items") or [])
        if action == "delcol":
            if cat not in colls:
                return {"ok": False, "error": "当前分类不是收藏夹"}
            return ({"ok": True, "msg": "已删除收藏夹「%s」" % cat}
                    if rd.remove_collection(cat)
                    else {"ok": False, "error": "删除收藏夹未完成"})
        if not paths:
            return {"ok": False, "error": "请先选择书籍"}
        n = len(paths)
        if action == "move":
            if name not in colls:
                return {"ok": False, "error": "请选择收藏夹"}
            self._edit_move(paths, name, cat)
            return {"ok": True, "msg": "已移动 %d 本到收藏夹「%s」" % (n, name)}
        if action == "new":
            if not name:
                return {"ok": False, "error": "请输入收藏夹名称"}
            created = rd.add_collection(name)
            self._edit_move(paths, name)
            return {"ok": True, "msg": ("已新建收藏夹「%s」并加入 %d 本" % (name, n))
                    if created else ("已加入收藏夹「%s」：%d 本" % (name, n))}
        if action == "out":
            if cat not in colls:
                return {"ok": False, "error": "当前分类不是收藏夹"}
            for p in paths:
                rd.remove_book_collection(p, cat)
            return {"ok": True, "msg": "已从收藏夹「%s」移出 %d 本" % (cat, n)}
        if action in ("read", "unread"):
            for p in paths:
                rd.set_book_status(p, action)
            return {"ok": True, "msg": "已标为%s：%d 本"
                    % ("已读" if action == "read" else "未读", n)}
        if action == "del":
            m = sum(1 for p in paths if rd.remove_library_path(p))
            return {"ok": True, "msg": "已从书库移除 %d 本" % m}
        return {"ok": False, "error": "不支持的操作"}

    def _edit_bookmarks(self, req):
        """校验网页传来的书签确实存在于当前数据里，返回可操作的条目。"""
        try:
            import moxiang_reader_data as rd
        except Exception:
            return []
        out = []
        for x in list(req.get("items") or [])[:200]:
            if not isinstance(x, dict):
                continue
            p = str(x.get("path") or "")
            if rd.library_meta(p) is None:
                continue
            kind = str(x.get("kind") or "")
            if kind == "web":
                bid = str(x.get("id") or "")
                key = self.bookmarks.key(p)
                if any(str(b.get("id") or "") == bid
                       for b in self.bookmarks.list(key)):
                    out.append((kind, p, bid, key))
            elif kind == "pc":
                try:
                    pos = int(x.get("pos", 0) or 0)
                except Exception:
                    continue
                if any(int(b.get("pos", -1)) == pos
                       for b in (rd.load_bookmarks().get(p) or [])):
                    out.append((kind, p, pos, ""))
        return out

    def bookmark_edit(self, req):
        """书签选择态操作：删除 / 重命名 / 把书移动到收藏夹 / 新建收藏夹。"""
        try:
            import moxiang_reader_data as rd
        except Exception:
            return {"ok": False, "error": "书签数据不可用"}
        action = str(req.get("action") or "")
        name = str(req.get("name") or "").strip()[:60]
        valid = self._edit_bookmarks(req)
        if not valid:
            return {"ok": False, "error": "请先选择书签"}
        if action == "del":
            n = 0
            for kind, p, v, key in valid:
                if kind == "web":
                    n += 1 if self.bookmarks.delete(key, v) else 0
                else:
                    n += 1 if rd.remove_bookmark(p, v) else 0
            return {"ok": True, "msg": "已删除 %d 个书签" % n}
        if action == "rename":
            if len(valid) != 1:
                return {"ok": False, "error": "请只选择一个书签"}
            if not name:
                return {"ok": False, "error": "请输入书签名称"}
            kind, p, v, key = valid[0]
            ok = (self.bookmarks.rename(key, v, name) is not None
                  if kind == "web" else rd.rename_bookmark(p, v, name))
            return ({"ok": True, "msg": "已重命名为「%s」" % name} if ok
                    else {"ok": False, "error": "重命名未完成"})
        # 去重书名，保持原顺序
        paths = list(dict.fromkeys([p for _k, p, _v, _key in valid]))
        if action == "move":
            if name not in self._edit_collections():
                return {"ok": False, "error": "请选择收藏夹"}
            self._edit_move(paths, name)
            return {"ok": True, "msg": "已把 %d 本书移动到收藏夹「%s」"
                    % (len(paths), name)}
        if action == "new":
            if not name:
                return {"ok": False, "error": "请输入收藏夹名称"}
            created = rd.add_collection(name)
            self._edit_move(paths, name)
            return {"ok": True, "msg": ("已新建收藏夹「%s」并加入 %d 本书" % (name, len(paths)))
                    if created else ("已加入收藏夹「%s」：%d 本书" % (name, len(paths)))}
        return {"ok": False, "error": "不支持的操作"}

    # ---- 手机网页直接打开电脑里的书（只读、边识别边显示、含插图） ----
    def effective_src(self, path, src=""):
        """返回这个阅读会话实际使用的进度来源。

        书库 / 书签入口本来就是共用进度；从「浏览电脑磁盘」直接打开的书，
        若这本书同时在电脑端书库里，也视为书库入口，从书库最后退出时的
        进度接着读、并把进度写回共用进度。不在书库里的磁盘书仍独立保存。
        """
        s = str(src or "")
        if s in ("lib", "bm"):
            return s
        try:
            import moxiang_reader_data as rd
            if rd.in_library(str(path)):
                return "lib"
        except Exception as _e:
            _diag.swallow(_e, "moxiang_lan_convert.py:4164")
        return s

    def start_read(self, path, src=""):
        """只读打开：只读取源文件，绝不写/删/改用户磁盘。

        src 只标记打开来源（书库 / 书签 / 浏览磁盘），供共用进度判定，
        不改变任何读取或识别行为。返回 (会话 id, 错误)：保持两元组，
        有效来源落在会话的 src 上，由 /read_start 读回给页面。
        """
        try:
            p = Path(str(path or ""))
            if not p.is_file():
                return None, "文件不存在或不是文件"
            if p.suffix.lower() not in _ALLOWED:
                return None, "暂不支持在网页上阅读这个格式"
            use_dml = bool(self.gpu_getter())
        except Exception as e:
            return None, "无法打开文件：%s" % str(e)[:100]
        # 浏览电脑磁盘打开的书（src 为空）按电脑端「从资源管理器打开时加入
        # 书库」开关决定归属：开启则写进书库并与书库共用进度，关闭则不写。
        # 书库 / 书签入口本来就在书库，不重复写；只动 library.json，源文件
        # 仍保持只读。开关读电脑端同一份设置，网页端不另设开关。
        if not str(src or ""):
            try:
                import moxiang_reader_data as rd
                st = rd.load_settings() or {}
                if bool(st.get("ask_add_to_library", True)):
                    rd.add_library_path(str(p))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_lan_convert.py:4194")
        eff = self.effective_src(str(p), src)
        return self.read_hub.start(str(p), use_dml=use_dml, src=eff)

    def library_join(self, jid, action):
        """非全屏阅读页「加入到书库 / 从书库中移除」。

        只动 library.json 的书库归属，不碰源文件、不删网页书签与阅读位置；
        加入成功时把当前会话提升为共用进度会话，立刻写回一次进度。
        """
        s, _key, err = self._bm_session(jid)
        if err:
            return {"ok": False, "error": err, "in_library": False}
        try:
            import moxiang_reader_data as rd
            if action == "remove":
                ok = rd.remove_library_path(s.path)
                if ok:
                    s.src = ""       # 移除后本次会话按独立进度继续读
                return {"ok": ok, "in_library": rd.in_library(s.path),
                        "error": None if ok else "这本书不在书库里"}
            if action == "add":
                ok = rd.add_library_path(s.path)
                if ok:
                    s.src = "lib"    # 本次会话立即与书库共用进度
                return {"ok": ok, "in_library": rd.in_library(s.path),
                        "error": None if ok else "这本书已经在书库里"}
            return {"ok": False, "error": "操作无效",
                    "in_library": rd.in_library(s.path)}
        except Exception as e:
            return {"ok": False, "error": "书库操作失败：" + str(e)[:100],
                    "in_library": False}

    def read_status(self, jid, from_idx):
        s = self.read_hub.get(jid)
        if s is None:
            return {"error": "阅读会话不存在或已结束，请返回浏览页重新打开"}
        try:
            frm = int(from_idx)
        except Exception:
            frm = 0
        return s.status(frm)

    def read_search(self, jid, term):
        """在当前打开的这本书正文里搜关键词，命中块序号与目录/书签同源。"""
        s = self.read_hub.get(jid)
        if s is None:
            return {"ok": False, "error": "阅读会话不存在或已结束，请返回浏览页重新打开"}
        return s.search(term)

    def read_image(self, jid, n):
        s = self.read_hub.get(jid)
        if s is None:
            return None, ""
        return s.image(n)

    def stop_read(self, jid):
        return self.read_hub.stop(jid)

    # ---- 网页阅读书签（按书保存，与目录跳转共用块序号 bi） ----
    def _bm_session(self, jid):
        s = self.read_hub.get(jid)
        if s is None:
            return None, None, "阅读会话不存在或已结束，请返回浏览页重新打开"
        return s, self.bookmarks.key(s.path), ""

    def bookmark_list(self, jid):
        s, key, err = self._bm_session(jid)
        if err:
            return {"ok": False, "error": err, "items": [], "last_bi": 0,
                    "shared_pending": False, "in_library": False}
        last = self.bookmarks.get_pos(key)
        pending = False
        in_lib = False
        rd = None
        try:
            import moxiang_reader_data as rd
            in_lib = rd.in_library(s.path)
        except Exception:
            in_lib = False
        # 书库 / 书签入口：与电脑端共用一份进度。优先用上次网页端记下的
        # 全文块序号 web_bi（会话刚启动、块还没产出时也能直达）；没有则等
        # 会话完成后按共用比例换算，期间不先落到开头，避免把进度写成 0。
        # 浏览磁盘打开但命中书库的书，start_read 已把会话来源提升为 lib。
        if getattr(s, "src", "") in ("lib", "bm") and rd is not None:
            try:
                meta = rd.library_meta(s.path) or {}
                ratio, _ts, _psrc = rd.get_shared_progress(s.path)
                with s.lock:
                    total = len(s.blocks)
                    state = s.state
                wb, wt = meta.get("web_bi"), meta.get("web_total")
                if ratio is not None:
                    if wb is not None and wt:
                        last = max(0, int(wb))
                        if total > 0 and state == "done" and int(wt) > 0 and total != int(wt):
                            last = max(0, min(total - 1,
                                             int(round(float(wb) / int(wt) * total))))
                    elif total > 0 and state == "done":
                        last = max(0, min(total - 1, int(round(ratio * total))))
                    else:
                        pending = True
            except Exception as _e:
                _diag.swallow(_e, "moxiang_lan_convert.py:4297")
        return {"ok": True, "items": self.bookmarks.list(key),
                "last_bi": last, "shared_pending": pending,
                "in_library": in_lib}

    def read_pos(self, jid, bi, src="", t=0):
        """上报网页阅读位置，按书持久化，下次打开直接从这里开始读。

        书库 / 书签入口打开的书：同时把同一位置按比例写回电脑端书库数据，
        电脑端与网页端共用一个进度；浏览磁盘打开但命中书库的书（start_read
        已把会话来源提升为 lib）也写共享进度，未加入书库的书不写。
        t 是页面发出请求的时间（Unix 秒）：离开旧阅读页时 pagehide 的迟到
        请求若晚于新页面已写入的共享进度，就不能再把它改回去。
        """
        s, key, err = self._bm_session(jid)
        if err:
            return {"ok": False, "error": err}
        v = self.bookmarks.set_pos(key, bi)
        if str(src or "") in ("lib", "bm") or getattr(s, "src", "") in ("lib", "bm"):
            try:
                with s.lock:
                    total = len(s.blocks)
                    state = s.state
                # 只在会话读完后写共用进度：边识别边读时 blocks 只是全文的
                # 一部分，拿它当分母会把比例算大、把电脑端进度带偏。前端在
                # 阅读完成那一帧会补一次上报，不必依赖离开页面的 pagehide。
                if total > 0 and state == "done":
                    import moxiang_reader_data as rd
                    meta = rd.library_meta(s.path) or {}
                    _r, cur_ts, _psrc = rd.get_shared_progress(s.path)
                    try:
                        prev_sts = float(meta.get("progress_session_ts") or 0)
                    except Exception:
                        prev_sts = 0.0
                    try:
                        req_ts = float(t or 0)
                    except Exception:
                        req_ts = 0.0
                    # 旧阅读页离开时的迟到请求（会话启动早于当前写入者），
                    # 或明显早于当前共用进度的请求，一律不再改写共用进度。
                    stale = (prev_sts and s.ts < prev_sts - 0.3) or \
                            (req_ts and cur_ts and req_ts < cur_ts - 0.3)
                    if not stale:
                        rd.set_shared_progress(s.path, v * 1.0 / total, "web",
                                               web_bi=v, web_total=total,
                                               session_ts=s.ts)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_lan_convert.py:4344")
        return {"ok": True, "bi": v}

    def bookmark_add(self, jid, name, bi):
        s, key, err = self._bm_session(jid)
        if err:
            return {"ok": False, "error": err, "items": []}
        try:
            b = int(bi)
        except Exception:
            return {"ok": False, "error": "阅读位置无效，请稍候再试", "items": []}
        with s.lock:
            total = len(s.blocks)
        # 边识别边读时只标记已产出的位置，不能记到还没识别出来的段落。
        b = max(0, min(b, max(0, total - 1)))
        item = self.bookmarks.add(key, name, b)
        return {"ok": True, "item": item, "items": self.bookmarks.list(key)}

    def bookmark_del(self, jid, bid):
        _s, key, err = self._bm_session(jid)
        if err:
            return {"ok": False, "error": err, "items": []}
        ok = self.bookmarks.delete(key, str(bid or ""))
        return {"ok": ok, "items": self.bookmarks.list(key),
                "error": None if ok else "书签不存在或已被删除"}

    # ---- 生命周期 ----
    def start(self):
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.results.mkdir(parents=True, exist_ok=True)
        self.ip = local_ipv4()
        last = ""
        for p in range(self.port, self.port + PORT_TRIES):
            try:
                httpd = ThreadingHTTPServer(("0.0.0.0", p), _Handler)
                httpd.daemon_threads = True
                httpd.lan_code = self.code
                httpd.lan_service = self
                httpd.svc = self
                self._httpd = httpd
                self.port = p
                break
            except OSError as e:
                last = str(e)
                continue
        if self._httpd is None:
            self.error = "端口被占用，无法启动服务：%s" % last[:120]
            return {"ok": False, "error": self.error}
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.3},
                                        name="MoxiangConvertLAN", daemon=True)
        self._thread.start()
        return {"ok": True, "ip": self.ip, "port": self.port, "code": self.code,
                "url": self.url(), "folder": str(self.folder)}

    def url(self):
        return "http://%s:%d/?k=%s" % (self.ip, self.port, self.code)

    def stop(self):
        self._stop.set()
        _net.stop_http_server(self)

    @property
    def running(self):
        return self._httpd is not None


class _StopCtrl:
    """把 threading.Event 适配成内核 pause_ctrl（只实现 check()）。"""

    def __init__(self, event):
        self._event = event

    def check(self):
        return not self._event.is_set()
