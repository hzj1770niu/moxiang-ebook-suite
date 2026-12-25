# -*- coding: utf-8 -*-
"""墨香 · 手机照片局域网接收服务。

手机（安卓 Chrome / iPhone Safari）用浏览器访问电脑的局域网地址，网页上
「拍照」调起系统相机、「从相册批量选择」一次勾选几十上百张，逐张上传；
服务端把照片写进固定文件夹，再交给主窗口加入任务列表去识别。

设计要点：
  · 只用 Python 标准库 http.server，不引入 Flask/FastAPI；Python 3.13 已
    移除 cgi，因此前端用 fetch 直接发二进制 body + 文件名，服务端不做
    multipart 解析。
  · 绑定 0.0.0.0，配对码校验、单张大小上限、按文件头识别真实格式，
    只监听局域网，不映射公网。
  · 苹果「原相机格式」HEIC/HEIF 自动转成高质量 JPEG（quality 97、
    4:4:4 无子采样、不缩放、保留 EXIF 并摆正方向），原图另存「原图」目录，
    既不破坏画质也不丢原始文件。
  · 不能跨线程直接操作 Win32 控件：收到文件后只入队并调用 notify 回调，
    由主线程 PostMessage 后自己加入列表。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import socket
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

DEFAULT_PORT = 8765
PORT_TRIES = 12
MAX_UPLOAD = 80 * 1024 * 1024      # iPhone 原图 / ProRAW 可能较大
CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"   # 去掉易混淆的 0/O/1/I

# 下载响应的真实 MIME。与 moxiang_lan_convert._DOWNLOAD_MIME 保持一致，
# 改动时两边同步；一律 application/octet-stream 会被 Chrome 判成「不常见内容」，
# 手机上就一直弹「继续/取消」下不了文件。
_DOWNLOAD_MIME = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".mobi": "application/x-mobipocket-ebook",
    ".azw": "application/vnd.amazon.ebook",
    ".azw3": "application/vnd.amazon.ebook",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".wps": "application/msword",
    ".rtf": "application/rtf",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
    ".cbz": "application/vnd.comicbook+zip",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".mp4": "video/mp4",
}


def download_mime(name):
    return _DOWNLOAD_MIME.get(Path(str(name or "")).suffix.lower(),
                             "application/octet-stream")


def serve_download(handler, path):
    """统一的文件下载响应，供照片服务/实时识别/转换服务的 /download 共用。

    安卓 Chrome 的下载管理器先发 HEAD 探测，再带 Range 分段取回；不回精确
    MIME、不回 206、不支持 HEAD，都会表现成「待下载 → 点继续 → 取消」。
    """
    try:
        p = Path(path)
        n = p.stat().st_size
        name = p.name
        from urllib.parse import quote as _quote
        fallback = re.sub(r"[^\x20-\x7e]", "_", name) or "download"
        disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
            fallback.replace('"', "_"), _quote(name))
        start, end, status = 0, n - 1, 200
        rng = handler.headers.get("Range") or ""
        mt = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
        if mt:
            a, b = mt.group(1), mt.group(2)
            if a:
                start = int(a)
                end = int(b) if b else n - 1
            elif b:
                start = max(0, n - int(b))
            end = min(end, n - 1)
            if start >= n or start > end:
                handler.send_response(416)
                handler.send_header("Content-Range", "bytes */%d" % n)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            # 请求整个文件（bytes=0-）时回 200：安卓下载管理器把它当首次请求，
            # 回 206 会被当成续传已有分片，容易直接取消下载。
            if not (start == 0 and end == n - 1):
                status = 206
        length = max(0, end - start + 1)
        handler.send_response(status)
        handler.send_header("Content-Type", download_mime(name))
        handler.send_header("Content-Length", str(length))
        handler.send_header("Content-Disposition", disp)
        handler.send_header("Accept-Ranges", "bytes")
        if status == 206:
            handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, n))
        # no-store 会让部分手机下载管理器取回内容失败，改用可缓存但不复用。
        handler.send_header("Cache-Control", "private, max-age=0")
        # 禁止 MIME 嗅探，避免 Chrome 把成品当成「内容类型不明」触发深度扫描。
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        if getattr(handler, "head_only", False):
            return
        with open(p, "rb") as f:
            f.seek(start)
            remain = length
            while remain > 0:
                c = f.read(min(1024 * 256, remain))
                if not c:
                    break
                handler.wfile.write(c)
                remain -= len(c)
    except Exception:
        pass


def _export_reason(e, stage):
    """导出失败给中文可读原因：说明哪一步、哪一类问题，不抛英文异常。"""
    s = str(e or "").lower()
    raw = str(e or "")
    if "no module named" in s or "modulenotfound" in s or "importerror" in s:
        kind = "第三方库限制（缺少运行库）"
    elif "encoding" in s or "codec" in s or "utf-" in s or "编码" in raw:
        kind = "编码"
    elif "style" in s or "样式" in raw:
        kind = "样式映射"
    elif "tpl" in s or "template" in s or "模板" in raw:
        kind = "模板渲染"
    elif "picture" in s or "image" in s or "插图" in raw:
        kind = "图片占位"
    elif "calibre" in s:
        kind = "格式转换（内置转换工具）"
    elif "permission" in s or "denied" in s or "占用" in raw:
        kind = "文件权限或占用"
    else:
        kind = "写出结果"
    return ("导出未完成：%s环节出现%s问题，文件没有生成。"
            "可换一种格式重试；电脑上已记录详细信息。" % (stage, kind))

# 文件头 → (扩展名, 说明)
_MAGIC = (
    (b"\xff\xd8\xff", "jpg", "JPEG"),
    (b"\x89PNG\r\n\x1a\n", "png", "PNG"),
    (b"GIF87a", "gif", "GIF"),
    (b"GIF89a", "gif", "GIF"),
    (b"BM", "bmp", "BMP"),
    (b"II*\x00", "tif", "TIFF"),
    (b"MM\x00*", "tif", "TIFF"),
)
_FTYP_HEIF = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis",
              b"hevm", b"hevs", b"mif1", b"msf1")


def sniff_image(head: bytes):
    """按文件头判断真实图片格式，返回 (扩展名, 说明)；不认识返回 (None, '')。"""
    if not head:
        return None, ""
    for magic, ext, desc in _MAGIC:
        if head.startswith(magic):
            return ext, desc
    if head.startswith(b"RIFF") and len(head) >= 12 and head[8:12] == b"WEBP":
        return "webp", "WEBP"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12].lower()
        if brand in _FTYP_HEIF:
            return "heic", "HEIC/HEIF（苹果原相机格式）"
        if brand in (b"avif", b"avis"):
            return "avif", "AVIF"
    return None, ""


def local_ipv4():
    """取本机局域网出口 IPv4（不发包，靠 UDP connect 拿出口地址）。"""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith(("192.168.", "10.", "172.16.", "172.17.",
                              "172.18.", "172.19.", "172.2", "172.30.", "172.31.")):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def make_code(n=6):
    return "".join(secrets.choice(CODE_CHARS) for _ in range(n))


def remote_shutdown(seconds=60, reason="墨香：手机远程关闭电脑"):
    """从局域网手机端发起的关机请求。

    只在配对码校验通过后由各服务的 /shutdown 路由调用；默认留 60 秒缓冲，
    便于用户取消（shutdown.exe /a）。不弹控制台。返回 (ok, 说明)。
    """
    import subprocess
    try:
        seconds = max(0, min(int(seconds), 600))
    except Exception:
        seconds = 60
    try:
        subprocess.Popen(
            ["shutdown.exe", "/s", "/t", str(seconds), "/c", reason[:120]],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000)
        return True, seconds
    except Exception as e:
        return False, str(e)[:160]


def cancel_shutdown():
    """取消尚未执行的关机（shutdown.exe /a）。返回 (ok, 说明)。"""
    import subprocess
    try:
        subprocess.Popen(
            ["shutdown.exe", "/a"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=0x08000000)
        return True, "已取消关机"
    except Exception as e:
        return False, str(e)[:160]


def safe_name(name: str, ext: str):
    """清洗上传文件名：只留主干，去掉路径与控制字符，补正确扩展名。

    保留为公共清洗函数；接收落盘名不再使用手机端传来的名字，统一由
    seq_name() / LanUploadService.next_seq() 按接收顺序生成。
    """
    name = unquote(name or "")
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    stem = Path(name).stem.strip().strip(".")
    if not stem:
        stem = "照片"
    stem = stem[:80]
    return stem + "." + ext


def seq_name(n: int):
    """接收顺序编号：001、002、003 …；超过 999 自然进位为 1000、1001。"""
    return "%03d" % max(1, int(n))


def _register_heif():
    """注册 HEIF 解码器；未安装 pillow-heif 时返回 False。"""
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        return True
    except Exception:
        return False


def heic_to_jpeg(src: Path, dst: Path):
    """HEIC/HEIF → 高质量 JPEG，不缩放、不降采样、保留 EXIF 并摆正方向。

    JPEG 本身是有损格式，这里用 quality=97 + subsampling=0（4:4:4）+
    optimize，把二次压缩损失压到肉眼不可辨；原 HEIC 由调用方另存保留。
    返回 (ok, 说明)。
    """
    if not _register_heif():
        return False, "本机缺少 HEIC 解码组件"
    try:
        from PIL import Image, ImageOps
        with Image.open(str(src)) as im:
            exif = im.getexif()
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            # 方向已摆正，清掉 EXIF 里的 Orientation，避免读图时二次旋转
            try:
                exif[274] = 1
            except Exception:
                exif = None
            kw = dict(quality=97, subsampling=0, optimize=True,
                      dpi=(72, 72))
            if exif is not None:
                try:
                    kw["exif"] = exif.tobytes()
                except Exception:
                    pass
            im.save(str(dst), "JPEG", **kw)
        return True, "已转为高质量 JPEG（quality 97，4:4:4 无子采样，尺寸与方向不变）"
    except Exception as e:
        return False, "HEIC 转码失败：%s" % str(e)[:120]


def qrcode_bmp(text: str, path: Path, box=260):
    """用 OpenCV 二维码编码器生成 BMP（LoadImageW 只认 BMP/ICO）。"""
    try:
        import cv2
        import numpy as np
        from PIL import Image
        enc = cv2.QRCodeEncoder_create()
        arr = enc.encode(text)
        if arr is None:
            return False
        arr = np.asarray(arr)
        if arr.ndim == 3:
            arr = arr[:, :, 0]
        # OpenCV 编码输出：255=白底、0=黑码（左上角定位角为白静区）。
        # 直接按原值成图即「黑码白底」，切勿再取反：取反会变成白码黑底，
        # 手机摄像头/微信扫一扫识别不了（静态打赏码无此问题，只有动态配对码受影响）。
        a = (arr > 0).astype("uint8") * 255
        im = Image.fromarray(a).convert("L")   # 黑码白底，手机可扫
        pad = 4
        q = im.size[0] + pad * 2
        canvas = Image.new("L", (q, q), 255)
        canvas.paste(im, (pad, pad))
        canvas = canvas.resize((box, box), Image.NEAREST).convert("RGB")
        canvas.save(str(path), "BMP")
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 网页
# ---------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>手机照片上传</title>
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:18px 16px 40px;font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
h1{font-size:20px;margin:0 0 6px}
p.tip{font-size:14px;color:#5c6270;margin:0 0 16px}
.card{background:#fff;border-radius:14px;padding:16px;margin-bottom:14px;box-shadow:0 2px 10px rgba(0,0,0,.06)}
.btn{display:block;width:100%;padding:15px;border-radius:11px;border:0;background:#0b63c5;color:#fff;font-size:17px;font-weight:600;text-align:center;margin:8px 0;cursor:pointer}
.btn.sec{background:#eaf2fd;color:#0b63c5}
.btn.ghost{background:#f0f1f4;color:#333}
.btn:active{opacity:.8}
input[type=file]{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}
#stat{font-size:15px;white-space:pre-wrap;margin-top:8px}
#list{font-size:13px;color:#5c6270;max-height:180px;overflow:auto;margin-top:8px}
.ok{color:#0a7a3f}.bad{color:#c0392b}
.hide{display:none}
select,input[type=checkbox]{font-size:16px}
select{width:100%;padding:11px;border-radius:10px;border:1px solid #cfd4dc;background:#fff;margin:6px 0}
.exrow{display:flex;align-items:center;gap:8px;padding:6px 0;font-size:15px}
.exrow input{width:20px;height:20px}
.dl{display:block;padding:12px;margin:8px 0;background:#0a7a3f;color:#fff;border-radius:10px;text-decoration:none;font-weight:600;text-align:center}
.dl:active{opacity:.8}
#expStat{font-size:14px;white-space:pre-wrap;margin-top:8px}
</style>
</head>
<body>
<div class="card">
  <label class="btn" for="cam">📷 拍照</label>
  <input id="cam" type="file" accept="image/*" capture="environment">
  <label class="btn sec" for="lib">🖼 从相册批量选择</label>
  <input id="lib" type="file" accept="image/*" multiple>
  <button class="btn ghost hide" id="stop">停止上传</button>
  <button class="btn ghost hide" id="retry">重试失败的照片</button>
  <div id="stat" aria-live="polite">准备就绪。</div>
  <div id="list"></div>
</div>
<div class="card hide" id="exportCard">
  <label class="lb" for="expFmt">输出格式</label>
  <select id="expFmt">__FMTS__</select>
  <label class="exrow"><input type="checkbox" id="expOnly"> 只导出本次照片</label>
  <button class="btn" id="expGo">识别并导出成书</button>
  <div id="expStat" aria-live="polite">准备就绪。</div>
  <div id="expResults"></div>
</div>
<div class="card" id="shutCard">
  <button class="btn ghost" id="shutBtn">⏻ 关闭电脑（60 秒后）</button>
  <button class="btn ghost hide" id="shutCancel">取消关机</button>
  <div id="shutStat" aria-live="polite" style="font-size:14px;margin-top:8px"></div>
</div>
<script>
var CODE = "__CODE__";
// ---- 远程关机：二次确认 + 配对码鉴权；60 秒缓冲期间可取消 ----
var shutBtn = document.getElementById('shutBtn'), shutCancel = document.getElementById('shutCancel'), shutStat = document.getElementById('shutStat');
function shutApi(path, cb){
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
var files = [], failed = [], idx = 0, done = 0, ok = 0, stop = false, busy = false;
var stat = document.getElementById('stat'), list = document.getElementById('list'),
    stopBtn = document.getElementById('stop'), retryBtn = document.getElementById('retry'),
    exportCard = document.getElementById('exportCard');
function say(s){ stat.textContent = s; }
function log(s, cls){ var d=document.createElement('div'); if(cls) d.className=cls; d.textContent=s; list.appendChild(d); list.scrollTop=list.scrollHeight; }
function render(){
  say('共 '+files.length+' 张，已完成 '+done+' 张，成功 '+ok+' 张，失败 '+failed.length+' 张。'+(busy?' 正在上传第 '+(idx+1)+' 张…':''));
  // 还没选照片时不显示上传后的操作工具与导出卡片，界面更干净；隐藏时也不进 Tab/读屏顺序。
  var uploading=files.length>0&&!stop&&(busy||done+failed.length<files.length);
  if(stopBtn)stopBtn.classList.toggle('hide',!uploading);
  if(retryBtn)retryBtn.classList.toggle('hide',!failed.length);
  if(exportCard)exportCard.classList.toggle('hide',!(ok>0));
}
function reset(filesIn){ files=filesIn.slice(0); failed=[]; idx=0; done=0; ok=0; stop=false; render(); }
function push(f){ if(stop) return; idx=done+failed.length; busy=true; render();
  var url='/upload?k='+encodeURIComponent(CODE)+'&name='+encodeURIComponent(f.name||'photo.jpg');
  fetch(url,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f})
   .then(function(r){ return r.json().then(function(j){ return {r:r,j:j}; }); })
   .then(function(x){ done++; busy=false;
      if(x.r.ok && x.j.ok){ ok++; log('✓ '+(x.j.name||f.name)+(x.j.converted?'（'+x.j.note+'）':''),'ok'); }
      else { failed.push(f); log('✗ '+(f.name||'照片')+'：'+(x.j.error||('HTTP '+x.r.status)),'bad'); }
      render(); next(); })
   .catch(function(e){ done++; busy=false; failed.push(f); log('✗ '+(f.name||'照片')+'：网络错误 '+e,'bad'); render(); next(); });
}
function next(){ if(stop||busy) return; if(idx < files.length && done+failed.length < files.length){ push(files[done+failed.length]); }
  else if(!busy && done+failed.length >= files.length && files.length){ say('上传完成：共 '+files.length+' 张，成功 '+ok+' 张，失败 '+failed.length+' 张。'); } }
function start(fs){ if(!fs.length) return; reset(fs); next(); }
document.getElementById('cam').addEventListener('change',function(e){ start(Array.prototype.slice.call(e.target.files||[])); e.target.value=''; });
document.getElementById('lib').addEventListener('change',function(e){ start(Array.prototype.slice.call(e.target.files||[])); e.target.value=''; });
document.getElementById('stop').addEventListener('click',function(){ stop=true; if(stopBtn)stopBtn.classList.add('hide'); say('已停止。'); });
document.getElementById('retry').addEventListener('click',function(){ if(!failed.length){ say('没有失败的照片。'); return; } start(failed.slice(0)); });
// ---------- 导出已上传照片：识别成文字→成书→下载 ----------
var expStat=document.getElementById('expStat'), expRes=document.getElementById('expResults'),
    expOnly=document.getElementById('expOnly'), expGo=document.getElementById('expGo'), expTimer=null;
function expSay(s){ expStat.textContent=s; }
function pollExport(){
  fetch('/export_status?k='+encodeURIComponent(CODE),{cache:'no-store'})
   .then(function(r){return r.json();})
   .then(function(j){
     if(j.state==='running'){ expSay(j.msg||'正在电脑上识别照片，请稍候…'); expTimer=setTimeout(pollExport,1200); return; }
     expTimer=null; expGo.disabled=false;
     if(j.state==='error'){ expSay(j.msg||'导出未完成。'); return; }
     if(j.state==='no_text'){
       expSay(j.msg||'这些照片里没有可识别文字，未生成空文档。');
       expRes.innerHTML='';
       var h=document.createElement('div');h.className='tip';
       h.textContent='直接下载原图：';expRes.appendChild(h);
       (j.results||[]).forEach(function(it){
         var a=document.createElement('a');a.className='dl';
         a.href='/download/'+encodeURIComponent(it.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(it.token);
         a.setAttribute('download',it.name);
         a.textContent='⬇ 下载原图 '+it.name+'（'+(it.size/1048576).toFixed(2)+'MB）';
         expRes.appendChild(a);
       });
       return;
     }
     if(j.state==='done'){
       expSay('导出完成：'+(j.msg||''));
       expRes.innerHTML='';
       (j.results||[]).forEach(function(it){
         var a=document.createElement('a'); a.className='dl';
         a.href='/download/'+encodeURIComponent(it.name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(it.token);
         a.setAttribute('download',it.name);
         a.textContent='⬇ 下载 '+it.name+'（'+(it.size/1048576).toFixed(2)+'MB）';
         expRes.appendChild(a);
       });
     }
   })
   .catch(function(e){ expTimer=null; expGo.disabled=false; expSay('查询进度失败：'+e); });
}
expGo.addEventListener('click',function(){
  expGo.disabled=true; expRes.innerHTML=''; expSay('已提交，正在电脑上识别照片…');
  fetch('/export?k='+encodeURIComponent(CODE),{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({fmt:document.getElementById('expFmt').value,only:expOnly.checked})})
   .then(function(r){return r.json().then(function(j){return {r:r,j:j};});})
   .then(function(x){
     if(!x.r.ok||!x.j.ok){ expGo.disabled=false; expSay('导出失败：'+((x.j&&x.j.error)||('HTTP '+x.r.status))); return; }
     expSay(x.j.msg||'正在识别…'); expTimer=setTimeout(pollExport,800);
   })
   .catch(function(e){ expGo.disabled=false; expSay('提交失败：'+e); });
});
</script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MoxiangLAN/1.0"

    def log_message(self, fmt, *args):
        pass  # 不往控制台刷访问日志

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
            import moxiang_core as _core
            fmts = "".join(
                '<option value="%s">%s</option>' % (k, _label)
                for k, _label, _ext in _core.OUTPUT_FORMATS)
            self._html(PAGE.replace("__CODE__", self.server.lan_code)
                            .replace("__FMTS__", fmts))
            return
        if u.path == "/ping":
            self._json({"ok": self._ok_code(q),
                        "received": self.server.lan_service.stats()["received"]})
            return
        svc = self.server.lan_service
        if u.path == "/export_status":
            if not self._ok_code(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(svc.export_status(), 200)
            return
        if u.path == "/download" or u.path.startswith("/download/"):
            if not self._ok_code(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            token = q.get("f", [""])[0]
            svc.download(self, token)
            return
        self._json({"error": "Not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        svc0 = self.server.lan_service
        if u.path in ("/shutdown", "/shutdown_cancel"):
            if not self._ok_code(q):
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
        if u.path == "/export":
            if not self._ok_code(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except Exception:
                n = 0
            if n <= 0 or n > 1024 * 64:
                self._json({"error": "请求不合法"}, 400)
                return
            raw = self.rfile.read(n)
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            self._json(svc0.start_export(req or {}), 200)
            return
        if u.path != "/upload":
            self._json({"error": "Not found"}, 404)
            return
        if not self._ok_code(q):
            self._json({"error": "配对码不正确，请重新复制地址"}, 403)
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        if n <= 32 or n > MAX_UPLOAD:
            self._json({"error": "照片大小不合法或超过 80MB 上限"}, 413)
            return
        svc = self.server.lan_service
        tmp = svc.folder / ("." + secrets.token_hex(8) + ".part")
        got, digest = 0, hashlib.sha256()
        try:
            with open(tmp, "wb") as f:
                while got < n:
                    chunk = self.rfile.read(min(1024 * 256, n - got))
                    if not chunk:
                        break
                    f.write(chunk)
                    digest.update(chunk)
                    got += len(chunk)
            if got != n:
                raise IOError("数据不完整")
            with open(tmp, "rb") as f:
                head = f.read(32)
            ext, desc = sniff_image(head)
            if not ext:
                raise ValueError("不是支持的图片格式（仅支持 JPEG/PNG/HEIC/WEBP/BMP/GIF/TIFF）")
            day = svc.folder / time.strftime("%Y%m%d")
            day.mkdir(parents=True, exist_ok=True)
            # 忽略手机端原始文件名（IMG_0101、IMG_0086 …），统一按接收顺序
            # 编号 001、002、003 …；同一日期目录内不覆盖、不重复占号。
            dup_name = svc.find_digest(digest.hexdigest())
            if dup_name:
                tmp.unlink(missing_ok=True)
                tmp = None
                self._json({"ok": True, "duplicate": True, "name": dup_name,
                            "note": "已存在，跳过"})
                svc.note_duplicate(str(day / dup_name))
                return
            stem = svc.next_seq(day)
            dest = day / (stem + "." + ext)
            while dest.exists():
                stem = svc.next_seq(day)
                dest = day / (stem + "." + ext)
            converted, note = False, desc
            if ext in ("heic", "avif"):
                # 原图完整保留，另写一份高质量 JPEG 供工坊识别
                orig = svc.folder / "原图"
                orig.mkdir(parents=True, exist_ok=True)
                keep = orig / (dest.stem + "." + ext)
                kk = 1
                while keep.exists():
                    kk += 1
                    keep = orig / (dest.stem + "_%d" % kk + "." + ext)
                os.replace(str(tmp), str(keep))
                tmp = None
                jpg = day / (dest.stem + ".jpg")
                kk = 1
                while jpg.exists():
                    kk += 1
                    jpg = day / (dest.stem + "_%d" % kk + ".jpg")
                ok, note = heic_to_jpeg(keep, jpg)
                if not ok:
                    self._json({"error": note}, 422)
                    return
                dest = jpg
                converted = True
            else:
                os.replace(str(tmp), str(dest))
                tmp = None
            svc.remember_digest(digest.hexdigest(), dest.name)
            svc.note_received(str(dest))
            self._json({"ok": True, "name": dest.name, "converted": converted,
                        "note": note, "size": got})
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": "保存失败：%s" % str(e)[:120]}, 500)
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass


class LanUploadService:
    """局域网照片接收服务（后台线程 + 主线程通知回调）。"""

    def __init__(self, folder, notify=None, port=DEFAULT_PORT, code=None,
                 gpu_getter=None):
        self.folder = Path(folder)
        # GPU 开关动态读取：手机照片导出成书时按当前设置决定是否走显卡。
        self.gpu_getter = gpu_getter if callable(gpu_getter) else (lambda: True)  # 强制 GPU
        self.notify = notify
        self.port = int(port or DEFAULT_PORT)
        self.code = code or make_code()
        self._httpd = None
        self._thread = None
        self._lock = threading.Lock()
        self._pending = []
        self.received = 0
        self.duplicates = 0
        self.last_name = ""
        self.error = ""
        self.ip = ""
        self._seq_day = ""          # 当前序号计数器对应的日期目录
        self._seq_next = 1
        self._seen = {}             # 内容摘要 -> 已保存文件名，避免重复占号
        # ---- 手机端「导出已上传照片」状态 ----
        self._batch = []            # 本次会话上传的照片路径（供「只导出本次」）
        self._all_photos = []       # 会话内全部已上传照片路径（含历史，去重）
        self._exp = {"state": "idle", "msg": "", "results": []}
        self._download_tokens = {}  # 下载令牌 -> 结果文件路径
        self._stop_exp = threading.Event()

    # ---- 供 HTTP 线程调用 ----
    def next_seq(self, day):
        """按接收顺序分配三位序号；同一日期目录内单调递增且不重复。

        服务重启或跨天后，从目录里已有的序号文件继续，不覆盖已接收照片；
        加锁分配，多个上传线程同时到达也不会拿到同一个序号。
        """
        with self._lock:
            key = str(day)
            if self._seq_day != key:
                self._seq_day = key
                mx = 0
                try:
                    for p in Path(day).iterdir():
                        m = re.match(r"^(\d{3,})\.[A-Za-z0-9]+$", p.name)
                        if m:
                            mx = max(mx, int(m.group(1)))
                except Exception:
                    pass
                self._seq_next = mx + 1
            n = self._seq_next
            self._seq_next += 1
            return seq_name(n)

    def find_digest(self, hexdigest):
        """同一张照片重复上传时返回已保存的序号文件名。"""
        with self._lock:
            return self._seen.get(hexdigest, "")

    def remember_digest(self, hexdigest, name):
        with self._lock:
            self._seen[hexdigest] = name

    def note_received(self, path):
        with self._lock:
            self._pending.append(path)
            self.received += 1
            self.last_name = Path(path).name
            if path not in self._all_photos:
                self._all_photos.append(path)
            if path not in self._batch:
                self._batch.append(path)
        if self.notify:
            try:
                self.notify()
            except Exception:
                pass

    def note_duplicate(self, path):
        with self._lock:
            self.duplicates += 1
            self.last_name = Path(path).name

    def drain(self):
        with self._lock:
            out, self._pending = self._pending, []
        return out

    def stats(self):
        with self._lock:
            return {"received": self.received, "duplicates": self.duplicates,
                    "last_name": self.last_name, "pending": len(self._pending)}

    # ---- 手机端导出已上传照片 ----
    def _collect_photos(self, only):
        """返回待导出照片路径列表。only=True 本次会话，否则全部（含历史目录）。"""
        with self._lock:
            if only:
                return list(self._batch)
            picked = list(self._all_photos)
        # 全部：把接收目录里所有日期子目录的图片也纳入（服务重启前上传的历史）
        try:
            seen = set(picked)
            for day in sorted(self.folder.iterdir()):
                if not day.is_dir() or day.name in ("原图",):
                    continue
                for p in sorted(day.iterdir()):
                    if p.is_file() and p.suffix.lower() in (
                            ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff",
                            ".webp", ".gif", ".heic", ".avif"):
                        s = str(p)
                        if s not in seen:
                            seen.add(s)
                            picked.append(s)
        except Exception:
            pass
        return picked

    def export_status(self):
        with self._lock:
            return {"state": self._exp["state"], "msg": self._exp["msg"],
                    "results": list(self._exp["results"])}

    def start_export(self, req):
        import moxiang_core as core
        fmt = str((req or {}).get("fmt", "txt") or "txt").lower()
        only = bool((req or {}).get("only", False))
        if fmt not in core.OUTPUT_KEYS:
            return {"ok": False, "error": "不支持的输出格式：%s" % fmt}
        photos = self._collect_photos(only)
        if not photos:
            return {"ok": False, "error": "还没有上传的照片，请先拍照或从相册选择上传。"}
        with self._lock:
            if self._exp["state"] == "running":
                return {"ok": False, "error": "正在导出中，请稍候。"}
            self._exp = {"state": "running",
                         "msg": "准备识别 %d 张照片…" % len(photos), "results": []}
            self._stop_exp.clear()
        t = threading.Thread(target=self._run_export,
                             args=(photos, fmt), name="MoxiangPhotoExport", daemon=True)
        t.start()
        return {"ok": True, "msg": "已开始识别 %d 张照片，请稍候…" % len(photos)}

    def _run_export(self, photos, fmt):
        """后台：逐张 OCR → 合并文字 → 成书 → 生成下载令牌。"""
        import moxiang_core as core
        try:
            texts, errs = [], 0
            elements = []
            stems = []
            engine = None
            try:
                loaded = core.load_ocr_engine(use_dml=bool(self.gpu_getter()))
                engine = (loaded[0] if isinstance(loaded, tuple) else loaded)
            except Exception:
                engine = None
            total = len(photos)
            for i, p in enumerate(photos):
                if self._stop_exp.is_set():
                    break
                try:
                    txt, err, els = core.read_image(
                        p, ocr_engine=engine, with_elements=True)
                except Exception as e:
                    txt, err, els = "", str(e), []
                if txt and txt.strip():
                    texts.append(txt.strip())
                    if elements:
                        elements.append(("text", ""))
                    elements.extend(els or [("text", txt.strip())])
                else:
                    errs += 1
                stems.append(Path(p).stem)
                with self._lock:
                    self._exp["msg"] = "正在识别第 %d / %d 张…（%d 张无文字）" % (
                        i + 1, total, errs)
            if not texts:
                # 无可识别文字：不是报错，也不静默产出空文档；明确提示并给
                # 「直接下载原图 / 仅导出图片」的路径（一次性令牌指向原图）。
                items = []
                for p in photos:
                    try:
                        pp = Path(p)
                        if not pp.is_file():
                            continue
                        tok = secrets.token_hex(12)
                        with self._lock:
                            self._download_tokens[tok] = str(pp)
                        items.append({"token": tok, "name": pp.name,
                                      "size": pp.stat().st_size})
                    except Exception:
                        pass
                with self._lock:
                    self._exp = {"state": "no_text",
                                 "msg": ("这些照片里没有可识别文字，未生成空文档。"
                                         "可直接下载原图，或换一张带文字的照片再导出。"),
                                 "results": items}
                return
            joined = "\n\n".join(texts)
            base = self.folder / "导出"
            base.mkdir(parents=True, exist_ok=True)
            ext = core.OUTPUT_EXT.get(fmt) or ".txt"
            # 规范名，不带时间戳/批次号；仅重名时加后缀区分。
            out = base / ("照片识别" + ext)
            k = 1
            while out.exists():
                out = base / ("照片识别_%d%s" % (k, ext))
                k += 1
            path, e2 = core.export_text_to(
                joined, out, fmt,
                elements=elements or None, image_stems=stems)
            if e2 or not path or not Path(path).is_file():
                with self._lock:
                    self._exp = {"state": "error",
                                 "msg": _export_reason(e2 or "未生成文件",
                                                       "格式写出（%s）" % fmt),
                                 "results": []}
                return
            import secrets as _sec
            token = _sec.token_hex(12)
            with self._lock:
                self._download_tokens[token] = str(path)
                size = Path(path).stat().st_size
                self._exp = {"state": "done",
                             "msg": "识别 %d 张（%d 张无文字），共 %d 字。" % (
                                 total, errs, len(joined)),
                             "results": [{"token": token, "name": Path(path).name,
                                          "size": size}]}
        except Exception as e:
            with self._lock:
                self._exp = {"state": "error",
                             "msg": _export_reason(e, "识别与导出流程"),
                             "results": []}

    def download(self, handler, token):
        with self._lock:
            path = self._download_tokens.get(token)
        if not path or not Path(path).is_file():
            handler._json({"error": "下载链接已失效，请重新导出"}, 404)
            return
        serve_download(handler, path)

    # ---- 生命周期 ----
    def start(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.ip = local_ipv4()
        last = ""
        for p in range(self.port, self.port + PORT_TRIES):
            try:
                httpd = ThreadingHTTPServer(("0.0.0.0", p), _Handler)
                httpd.daemon_threads = True
                httpd.lan_code = self.code
                httpd.lan_service = self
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
                                        name="MoxiangLanUpload", daemon=True)
        self._thread.start()
        return {"ok": True, "ip": self.ip, "port": self.port, "code": self.code,
                "url": self.url(), "folder": str(self.folder),
                "heif": _register_heif()}

    def url(self):
        return "http://%s:%d/?k=%s" % (self.ip, self.port, self.code)

    def stop(self):
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        self._thread = None

    @property
    def running(self):
        return self._httpd is not None
