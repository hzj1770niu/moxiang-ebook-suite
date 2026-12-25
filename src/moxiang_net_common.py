# -*- coding: utf-8 -*-
"""本地服务共享小工具（消除跨模块的重复 stop 逻辑）。

moxiang_gateway / moxiang_lan_convert / moxiang_lan_server 里原本各有一份
完全相同的「停止 HTTP 服务」片段，这里集中为一处，逻辑逐字不变。
"""
import json
import moxiang_diag as _diag


def stop_http_server(holder):
    """关闭 holder._httpd 并清空 _thread（原各模块 stop/_stop 中重复片段）。"""
    if holder._httpd is not None:
        try:
            holder._httpd.shutdown()
            holder._httpd.server_close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_net_common.stop_http_server")
        holder._httpd = None
    holder._thread = None

import secrets
from pathlib import Path

CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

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

def make_code(n=6):
    return "".join(secrets.choice(CODE_CHARS) for _ in range(n))

def download_mime(name):
    return _DOWNLOAD_MIME.get(Path(str(name or "")).suffix.lower(),
                             "application/octet-stream")

def esc_html(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))

def _enhance_reset_js(field_id):
    """网页勾选是一次性的：页面加载、表单状态恢复、bfcache 返回都复位为默认值。

    浏览器（尤其 Chrome）会在刷新/后退时恢复 checkbox 的表单状态，若不复位，
    上一次的勾选会连带生效到下一次转换；这里用 data-def 记录服务端默认值，
    任何时候回到页面都强制以当时界面上的默认状态为准，且暴露 mxResetOpts
    供「开始转换」提交后立即调用，保证下一次只看当时的选择。
    """
    return ("<script>(function(){"
            "function reset(){document.querySelectorAll('#%s input[data-opt]')"
            ".forEach(function(c){c.checked=c.getAttribute('data-def')==='1';});}"
            "reset();"
            "window.addEventListener('pageshow',function(e){if(e.persisted)reset();});"
            "document.addEventListener('DOMContentLoaded',reset);"
            "window.mxResetOpts=reset;"
            "})();</script>" % field_id)


def serve_file_range(handler, path):
    """统一的文件下载响应：精确 MIME、Range/206/416、HEAD、禁止 MIME 嗅探。

    原实现逐字重复在 moxiang_lan_convert.download 与
    moxiang_lan_server.serve_download；两处只保留各自的 token 校验与异常边界，
    逻辑集中到此处，以后只需维护一份。
    """
    import re as _re
    from urllib.parse import quote as _quote
    p = Path(path)
    n = p.stat().st_size
    name = p.name
    # 精确 MIME：一律返回 application/octet-stream 会被 Chrome/Safari 判成
    # 「不常见内容」并反复弹「继续/取消」确认，导致手机上永远下不了文件；
    # PDF/EPUB/Word/TXT/图片等按真实类型返回才是正常下载体验。
    ctype = download_mime(name)
    # RFC5987 filename*，兼容中文名；同时给 ascii 回退名。
    fallback = _re.sub(r"[^\x20-\x7e]", "_", name) or "download"
    disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
        fallback.replace('"', "_"), _quote(name))
    # 手机浏览器下载管理器普遍用 Range 续传/分段取回；不回 206 会被取消。
    start, end, status = 0, n - 1, 200
    rng = handler.headers.get("Range") or ""
    mt = _re.match(r"bytes=(\d*)-(\d*)", rng.strip())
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
        # 请求整个文件（bytes=0-）时回 200：安卓下载管理器把它当首次
        # 请求，回 206 会被当成续传已有分片，容易直接取消下载。
        if not (start == 0 and end == n - 1):
            status = 206
    length = max(0, end - start + 1)
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(length))
    handler.send_header("Content-Disposition", disp)
    handler.send_header("Accept-Ranges", "bytes")
    if status == 206:
        handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, n))
    # no-store 会让部分手机浏览器下载管理器取回内容失败，改用可缓存但不复用。
    handler.send_header("Cache-Control", "private, max-age=0")
    # 明确禁止 MIME 嗅探：配合上面的精确 Content-Type，避免 Chrome 把
    # 成品当成「内容类型不明」而触发安全浏览深度扫描（继续/取消）。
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


def send_html_response(handler, text, status=200):
    """统一 HTML 响应写出（原两处 _html 的公共实现，逐字未改，仅 self→handler）。"""
    body = text.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if not getattr(handler, "head_only", False):
        handler.wfile.write(body)


def send_json_response(handler, obj, status=200):
    """统一 JSON 响应写出（原两处 _json 的公共实现，逐字未改，仅 self→handler）。"""
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if not getattr(handler, "head_only", False):
        handler.wfile.write(body)


def handle_shutdown_route(handler, path, remote_shutdown, cancel_shutdown):
    """统一 /shutdown 与 /shutdown_cancel 的 POST 处理（原两处路由逐字重复）。

    配对码校验由调用方完成；两个关机函数由调用方传入，避免共享模块
    反向依赖照片服务，也保留实时识别服务的导入降级实现。
    """
    if path == "/shutdown":
        ok, info = remote_shutdown(60)
        handler._json({"ok": ok, "seconds": info} if ok
                      else {"ok": False, "error": info}, 200)
    else:
        ok, info = cancel_shutdown()
        handler._json({"ok": ok, "error": None if ok else info}, 200)
