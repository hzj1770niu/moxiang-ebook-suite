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
<title>墨香 · 手机照片上传</title>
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
</style>
</head>
<body>
<h1>墨香 · 手机照片上传</h1>
<p class="tip">拍好的照片会传到电脑的固定文件夹，并自动加入转换工坊的列表；<b>不会自动开始识别</b>，请回到电脑调整顺序后再运行。</p>
<div class="card">
  <label class="btn" for="cam">📷 拍照（打开相机）</label>
  <input id="cam" type="file" accept="image/*" capture="environment">
  <label class="btn sec" for="lib">🖼 从相册批量选择（可多选）</label>
  <input id="lib" type="file" accept="image/*" multiple>
  <button class="btn ghost" id="stop">停止上传</button>
  <button class="btn ghost" id="retry">重试失败的照片</button>
  <div id="stat" aria-live="polite">准备就绪。</div>
  <div id="list"></div>
</div>
<div class="card">
  <p class="tip" style="margin:0">提示：iPhone 若弹出「拍照 / 照片图库 / 选取文件」菜单，点「拍照」即可；多选时可在照片选择器里逐张勾选。请保持本页打开直到上传完成。请勿在微信内置浏览器中打开，用 Safari 或 Chrome。</p>
</div>
<script>
var CODE = "__CODE__";
var files = [], failed = [], idx = 0, done = 0, ok = 0, stop = false, busy = false;
var stat = document.getElementById('stat'), list = document.getElementById('list');
function say(s){ stat.textContent = s; }
function log(s, cls){ var d=document.createElement('div'); if(cls) d.className=cls; d.textContent=s; list.appendChild(d); list.scrollTop=list.scrollHeight; }
function render(){ say('共 '+files.length+' 张，已完成 '+done+' 张，成功 '+ok+' 张，失败 '+failed.length+' 张。'+(busy?' 正在上传第 '+(idx+1)+' 张…':'')); }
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
  else if(!busy && done+failed.length >= files.length && files.length){ say('上传完成：共 '+files.length+' 张，成功 '+ok+' 张，失败 '+failed.length+' 张。'+(failed.length?'可点「重试失败的照片」。':'')); } }
function start(fs){ if(!fs.length) return; reset(fs); next(); }
document.getElementById('cam').addEventListener('change',function(e){ start(Array.prototype.slice.call(e.target.files||[])); e.target.value=''; });
document.getElementById('lib').addEventListener('change',function(e){ start(Array.prototype.slice.call(e.target.files||[])); e.target.value=''; });
document.getElementById('stop').addEventListener('click',function(){ stop=true; say('已停止。'+(failed.length?'可点「重试失败的照片」。':'')); });
document.getElementById('retry').addEventListener('click',function(){ if(!failed.length){ say('没有失败的照片。'); return; } start(failed.slice(0)); });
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
            self._html(PAGE.replace("__CODE__", self.server.lan_code))
            return
        if u.path == "/ping":
            self._json({"ok": self._ok_code(q),
                        "received": self.server.lan_service.stats()["received"]})
            return
        self._json({"error": "Not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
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

    def __init__(self, folder, notify=None, port=DEFAULT_PORT, code=None):
        self.folder = Path(folder)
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
