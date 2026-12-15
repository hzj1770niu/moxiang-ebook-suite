# -*- coding: utf-8 -*-
"""手机相机实时引导识别（电子书阅读器专用）。

电脑与手机在同一局域网时使用：

* 手机浏览器打开 ``https://<电脑局域网IP>:<端口>/?k=配对码``。
  局域网里的实时取景必须用加密连接，浏览器才肯把摄像头交给网页；
  这里用随程序分发的一张**自签证书**，手机首次点「高级 → 继续访问」即可，
  不需要公网域名、不需要装 App、不需要在手机上装根证书。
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DEFAULT_PORT = 8766          # HTTP：连拍降级 / 状态 / 备用页面
DEFAULT_TLS_PORT = 8767      # HTTPS：实时取景
PORT_TRIES = 12
MAX_FRAME = 8 * 1024 * 1024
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


def guide(lines, width, height, score=1.0):
    """按 OCR 文字块的位置与大小给出「对准文字」的方向提示。

    返回 ``(提示文字, 是否已对准)``。提示说的是**手机该往哪边移**：
    文字块偏画面右侧，说明镜头要往右移才能把它放到中间。
    """
    if not lines:
        return "没有看到文字，请把镜头对准书页", False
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
        return "文字太小了，请把手机再靠近一点", False
    if ratio and ratio > 0.115:
        return "文字太大了，请稍微拿远一点", False
    if abs(dx) > 0.13:
        return "把手机向%s移一点" % ("右" if dx > 0 else "左"), False
    if abs(dy) > 0.13:
        return "把手机向%s移一点" % ("下" if dy > 0 else "上"), False
    if score and score < 0.62:
        return "画面有点糊，请拿稳手机", False
    if chars < 4:
        return "只看到几个字，请再对准整行文字", False
    if (x1 - x0) < width * 0.30:
        return "已对准，正在识别", True
    return "已对准，正在识别", True


def incremental(appended: str, frame_text: str, min_new: int = 3):
    """从一帧文字里挑出「还没追加过」的新增部分。

    连续取景时相邻帧高度重复；用最长「已追加尾部 / 本帧头部」重叠去掉
    重复内容，再对轻微 OCR 抖动做相似度兜底，避免把同一行反复追加。
    """
    f = (frame_text or "").strip()
    if not f:
        return ""
    nf = _norm(f)
    na = _norm(appended)
    if nf in na:
        return ""
    tail = (appended or "")[-400:]
    ntail = _norm(tail)
    best = 0
    # 从长到短找重叠；限制上界避免超大帧时 O(n^2)
    top = min(len(f), 160)
    for k in range(top, 1, -1):
        if ntail.endswith(_norm(f[:k])):
            best = k
            break
    added = f[best:] if best else f
    if len(_norm(added)) < min_new:
        return ""
    # 抖动兜底：新增部分若几乎全是已追加文本里出现过的短碎片，忽略
    nadd = _norm(added)
    if len(nadd) <= 8 and nadd in na:
        return ""
    return added


# ---------------------------------------------------------------------------
# 手机端网页
# ---------------------------------------------------------------------------
LIVE_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>墨香 · 手机相机实时识别</title>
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
input[type=file]{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}
video{width:100%;border-radius:10px;background:#000;display:none;max-height:34vh}
#hint{font-size:20px;font-weight:700;color:#0b63c5;min-height:1.6em;margin:6px 0}
#stat{font-size:14px;color:#5c6270;white-space:pre-wrap}
#text{font-size:15px;white-space:pre-wrap;max-height:38vh;overflow:auto;margin-top:8px;border-top:1px solid #eee;padding-top:8px}
.hide{display:none}
</style>
</head>
<body>
<h1>墨香 · 手机相机实时识别</h1>
<p class="tip">拿稳手机对准书页，手机会提示你往哪边移；认出的文字会立刻在电脑上播报，并追加到阅读器正文。</p>
<div class="card">
  <video id="v" autoplay playsinline muted></video>
  <div id="hint" aria-live="assertive">正在准备相机…</div>
  <label class="btn hide" id="shootLabel" for="cam">📷 拍一张并识别</label>
  <input id="cam" type="file" accept="image/*" capture="environment">
  <button class="btn sec" id="speak">重听方向提示</button>
  <button class="btn ghost" id="stop">暂停 / 继续</button>
  <div id="stat">准备就绪。</div>
  <div id="text" aria-live="polite"></div>
</div>
<div class="card">
  <p class="tip" style="margin:0">实时取景需要本页是加密连接。若浏览器提示证书不安全，点「高级 → 继续访问」；若相机打不开，会自动改为「拍一张并识别」按钮，效果一样。请勿在微信内置浏览器中打开，用 Safari 或 Chrome。</p>
</div>
<script>
var CODE="__CODE__", TLS="__TLS__";
var v=document.getElementById('v'), hintEl=document.getElementById('hint'),
    stat=document.getElementById('stat'), textEl=document.getElementById('text'),
    cam=document.getElementById('cam'), shoot=document.getElementById('shootLabel');
var paused=false, busy=false, stream=null, timer=null, lastHint='', lastHintAt=0,
    frames=0, words=0, mode='init', lastFrameAt=0;
function setHint(s,force){
  var now=Date.now();
  hintEl.textContent=s;
  if(force || (s!==lastHint || now-lastHintAt>2600)){
    lastHint=s; lastHintAt=now;
    try{
      if(window.speechSynthesis){
        speechSynthesis.cancel();
        var u=new SpeechSynthesisUtterance(s); u.lang='zh-CN'; u.rate=1.15;
        speechSynthesis.speak(u);
      }
    }catch(e){}
    if(navigator.vibrate) navigator.vibrate(s.indexOf('已对准')>=0?[40]:[25,60,25]);
  }
}
function render(){ stat.textContent='模式：'+(mode==='live'?'实时取景':mode==='shot'?'连拍':'准备中')+'　已识别 '+frames+' 帧　电脑已收到 '+words+' 字'+(paused?'　（已暂停）':''); }
function frameUrl(){ return '/frame?k='+encodeURIComponent(CODE); }
function handle(j){
  frames++;
  if(j && j.hint) setHint(j.hint,false);
  if(j && j.added){ words+=j.added.length; textEl.textContent+=j.added+'\n'; textEl.scrollTop=textEl.scrollHeight; }
  render();
}
function upload(blob){
  if(paused||busy) return;
  busy=true;
  var fd=new FormData(); // 不用：服务端按裸二进制读，保持与工坊上传一致
  fetch(frameUrl(),{method:'POST',headers:{'Content-Type':'image/jpeg'},body:blob})
   .then(function(r){return r.json();})
   .then(function(j){busy=false;handle(j);})
   .catch(function(e){busy=false;setHint('网络中断，请检查手机和电脑是否在同一 WiFi',true);});
}
function grab(){
  if(paused||!stream||busy) return;
  var w=v.videoWidth||1280, h=v.videoHeight||960;
  var scale=Math.min(1,1280/Math.max(w,h));
  var c=document.createElement('canvas'); c.width=Math.round(w*scale); c.height=Math.round(h*scale);
  c.getContext('2d').drawImage(v,0,0,c.width,c.height);
  if(c.toBlob) c.toBlob(function(b){ if(b) upload(b); },'image/jpeg',0.82);
  else upload(null);
}
function startLive(s){
  stream=s; mode='live'; v.srcObject=s; v.style.display='block';
  shoot.classList.add('hide'); v.play().catch(function(){});
  setHint('相机已打开，请把镜头对准书页',true); render();
  timer=setInterval(grab,700); grab();
}
function fallback(reason){
  mode='shot'; shoot.classList.remove('hide'); v.style.display='none';
  setHint('相机连续取景不可用，已改为拍照识别。点「拍一张并识别」即可',true);
  stat.textContent=(reason||'')+' 每拍一张会自动识别并提示方向。';
}
function init(){
  render();
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia||location.protocol!=='https:'){
    fallback('当前不是加密连接，浏览器不允许网页连续取景。'); return;
  }
  navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1280},height:{ideal:960}}})
   .then(startLive)
   .catch(function(e){ fallback('相机权限被拒绝或浏览器不支持：'+(e&&e.name||e)); });
}
cam.addEventListener('change',function(e){
  var fs=e.target.files||[]; if(fs.length) upload(fs[0]); e.target.value='';
});
document.getElementById('speak').addEventListener('click',function(){setHint(lastHint||'正在准备相机',true);});
document.getElementById('stop').addEventListener('click',function(){
  paused=!paused; setHint(paused?'已暂停，点「暂停 / 继续」恢复':'已继续',true); render();
  if(!paused && mode==='live') grab();
});
init();
</script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MoxiangLiveOCR/1.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text, status=200):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _ok_code(self, q):
        return q.get("k", [""])[0] == self.server.lan_code

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            if not self._ok_code(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑上复制地址或扫码。</p>", 403)
                return
            tls = "1" if getattr(self.server, "is_tls", False) else "0"
            self._html(LIVE_PAGE.replace("__CODE__", self.server.lan_code).replace("__TLS__", tls))
            return
        if u.path == "/status":
            self._json({"ok": self._ok_code(q), "stats": self.server.live.stats()})
            return
        self._json({"error": "Not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path != "/frame":
            self._json({"error": "Not found"}, 404)
            return
        if not self._ok_code(q):
            self._json({"error": "配对码不正确，请重新复制地址"}, 403)
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except Exception:
            n = 0
        if n <= 32 or n > MAX_FRAME:
            self._json({"error": "画面大小不合法或超过 8MB 上限"}, 413)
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
            out = self.server.live.process_frame(data)
            self._json(out)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": "识别失败：%s" % str(e)[:120]}, 500)


class LiveOcrService:
    """手机相机实时引导识别服务（HTTP 后台线程 + 主线程通知回调）。"""

    def __init__(self, notify=None, port=DEFAULT_PORT, tls_port=DEFAULT_TLS_PORT,
                 code=None, cert=None, key=None):
        self.notify = notify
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
            if self._engine is None and not self._engine_error:
                try:
                    import moxiang_core as core
                    eng, _ver = core.load_ocr_engine()
                    if eng is None:
                        raise RuntimeError("OCR 引擎未加载")
                    self._engine = eng
                except Exception as e:
                    self._engine_error = "OCR 引擎加载失败：%s" % str(e)[:120]
            return self._engine

    def process_frame(self, data: bytes):
        """识别一帧画面，返回提示与新增文字，并通过 notify 通知主线程。"""
        import numpy as np
        from PIL import Image, ImageOps
        eng = self._get_engine()
        if eng is None:
            return {"ok": False, "error": self._engine_error or "OCR 引擎不可用"}
        import moxiang_core as core
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        im = im.convert("RGB")
        # 过大的画面先缩到长边 1600，识别更快也更稳（不改变构图）
        if max(im.size) > 1600:
            k = 1600 / max(im.size)
            im = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
        arr = np.asarray(im)
        h, w = arr.shape[:2]
        try:
            res = core.run_ocr(eng, arr)
        except Exception as e:
            return {"ok": False, "error": "识别出错：%s" % str(e)[:100]}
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
        frame_text = "\n".join(str(x).strip() for x in ordered if str(x).strip())
        hint, aligned = guide(lines, w, h, score)
        added = incremental(self._appended, frame_text) if frame_text else ""
        if added:
            with self._lock:
                self._appended = (self._appended + ("\n" if self._appended else "")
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

    # ---- 供主线程调用 ----
    def drain(self):
        with self._lock:
            out, self._pending = self._pending, []
        return out

    def stats(self):
        with self._lock:
            return {"frames": self.frames, "words": self.words,
                    "pending": len(self._pending), "engine_error": self._engine_error}

    def appended_text(self):
        with self._lock:
            return self._appended

    def clear_text(self):
        with self._lock:
            self._appended = ""
            self.words = 0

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
