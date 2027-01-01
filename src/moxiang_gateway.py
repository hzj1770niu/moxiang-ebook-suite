# -*- coding: utf-8 -*-
"""墨香统一手机入口网关。

设计原则（与需求一一对应）：
  * 网关不内置任何具体功能名称，也不内置「哪个程序有哪些功能」的映射。
    功能清单、显示文案、容量声明全部来自各程序运行时上报的注册表。
  * 网关只做两件事：按注册结果渲染入口首页；按路径前缀把请求流式转发到
    对应程序后台。无法识别、未注册、判活失败的一律不渲染、不转发。
  * 唯一对外端口 8765，HTTPS（复用现有自签证书）。谁先绑定到 8765 谁承担
    网关；绑定失败者只作为客户端注册，绝不重复监听 8765。
  * 注册表位于 %APPDATA%\\墨香\\services.json，心跳 5 秒刷新；判活 =
    PID 存在 + 后台端口可 TCP 连接 + 心跳 15 秒内更新，三重校验。

注册表条目结构（程序侧自行上报，网关不解释语义）：
  {
    "converter": {
      "pid": 1234, "beat": 1710000000.0,
      "caps": [
        {"key":"upload","label":"选文件","prefix":"/c/upload",
         "port":8768,"proto":"http","capacity":"multi","kind":"form"},
        ...
      ]
    }
  }
  key 为稳定标识；label/prefix/port/proto/capacity/kind 由程序侧生成。
  网关渲染时仅用 label 显示、用 prefix 做路由、用 capacity 决定可否多选。
"""
import moxiang_net_common as _net
from moxiang_net_common import _enhance_reset_js  # noqa: F401
import moxiang_task_status as task_status
import moxiang_diag as _diag
import os
import re
import json
import time
import socket
import ssl
import threading
import contextlib
import http.client
from pathlib import Path
from urllib.parse import urlparse, parse_qs, urlencode, quote

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GATEWAY_PORT = 8765
TRUST_PORT = 8772        # 纯 HTTP：iOS 首次安装本地根证书的引导页（不弹非私人连接）
BEAT_INTERVAL = 5
BEAT_TIMEOUT = 15

# 网页端「开始转换」之前可勾选的增强型识别/导出选项。必须与
# moxiang_lan_convert.ENHANCE_OPTIONS 逐项一致（回归脚本会断言两处一致）；
# 网关是独立进程，不 import 转换服务模块，避免拉进 OCR 依赖。
ENHANCE_OPTIONS = (
    ("lex_fix", "词库纠错（推荐）", True),
    ("deep_fix", "深度校对", False),
    ("keep_layout", "保留原排版", False),
    ("ad_filter", "广告与水印过滤", False),
    ("abbyy", "ABBYY 文档结构分析", False),
    ("figure_text", "识别插图上的文字并放入正文", False),
)
# 与转换服务里的 _enhance_reset_js 保持一致：网页勾选是一次性的，浏览器在
# 刷新/后退/bfcache 时恢复 checkbox 表单状态会让上次勾选连带生效到下一次，
# 因此页面加载、pageshow(persisted)、DOMContentLoaded 都按 data-def 复位，
# 并暴露 mxResetOpts 供「开始转换」提交后立即调用。两处清单/脚本由回归脚本断言一致。
ENHANCE_HTML = ("<style>"
                ".mxopts{border:1px solid #dfe3ea;border-radius:10px;padding:8px 10px 10px;"
                "margin:10px 0;font-size:14px;text-align:left}"
                ".mxopts legend{padding:0 4px;color:#5c6270;font-size:13px}"
                ".mxopt{display:flex;align-items:center;gap:8px;padding:5px 0;line-height:1.45}"
                ".mxopt input{width:20px;height:20px;flex:none}"
                ".acts .mxopts{flex:1 1 100%;margin:0 0 6px}"
                "</style>"
                '<fieldset class="mxopts" id="gw_opts" autocomplete="off">'
                '<legend>增强型识别与导出选项</legend>'
                # 标签为下面常量里自有的中文文案，不含需转义的 HTML 字符；
                # _esc 定义在文件后半部分，模块级常量不能依赖它。
                + "".join('<label class="mxopt"><input type="checkbox" data-opt="%s" '
                          'id="gw_%s" autocomplete="off" data-def="%s"%s> %s</label>'
                          % (k, k, "1" if d else "0", " checked" if d else "", t)
                          for k, t, d in ENHANCE_OPTIONS)
                + "</fieldset>" + _enhance_reset_js("gw_opts"))

# 全局转换进度小窗：注入到所有经网关的页面与首页。有任务在转换时显示实时
# 进度，完成后在这里直接给出下载链接，超过展示期或没有任务时完全不出现。
# 刻意不拦截 <a download>：安卓 Chrome 必须走浏览器原生下载链路，后端已给出
# 精确 MIME / Content-Disposition / Content-Length / Accept-Ranges / 206 / HEAD，
# 任何 fetch+blob 兜底都会脱离用户手势，反而变成「待下载 → 继续 → 取消」。
TASK_WINDOW_HTML = """<style>
#mxTaskWin{position:fixed;right:12px;bottom:12px;z-index:2147483000;width:min(310px,86vw);
 background:#fff;color:#1b1b1f;border:1px solid #c9ced8;border-radius:12px;
 box-shadow:0 6px 22px rgba(0,0,0,.18);padding:10px 12px 12px;
 font:14px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
#mxTaskWin[hidden]{display:none}
#mxTaskWin .mx-hd{display:flex;align-items:center;gap:8px;justify-content:space-between}
#mxTaskWin .mx-st{font-weight:600;font-size:14px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#mxTaskWin .mx-x{border:1px solid #c9ced8;background:#fff;color:#333;border-radius:8px;
 padding:2px 9px;font-size:18px;line-height:1.3;cursor:pointer;flex:none}
#mxTaskWin .mx-x:focus-visible,#mxTaskWin a:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
#mxTaskWin .mx-bar{height:8px;border-radius:6px;background:#e8ebf1;overflow:hidden;margin:8px 0 6px}
#mxTaskWin .mx-bar i{display:block;height:100%;width:0;background:#0a7a3f;transition:width .3s}
#mxTaskWin .mx-msg{color:#555;font-size:13px;max-height:3em;overflow:hidden}
#mxTaskWin .mx-links{margin-top:8px;max-height:150px;overflow:auto}
#mxTaskWin a.mx-dl{display:block;padding:8px 10px;margin:5px 0;border-radius:9px;
 background:#0a7a3f;color:#fff;text-decoration:none;font-size:14px}
</style>
<div id="mxTaskWin" role="region" aria-label="转换进度" hidden>
 <div class="mx-hd"><span class="mx-st" id="mxTaskState"></span>
 <button type="button" class="mx-x" id="mxTaskClose" aria-label="关闭">×</button></div>
 <div class="mx-bar" id="mxTaskBarBox" role="progressbar" aria-label="转换进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><i id="mxTaskBar"></i></div>
 <div class="mx-msg" id="mxTaskMsg"></div>
 <div class="mx-links" id="mxTaskLinks"></div>
 <div id="mxTaskLive" role="status" aria-live="polite" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)"></div>
</div>
<script>
(function(){
  var BASE=__BASE__, CODE=__CODE__;
  var win=document.getElementById('mxTaskWin');
  if(!win)return;
  var st=document.getElementById('mxTaskState'),bar=document.getElementById('mxTaskBar'),
      box=document.getElementById('mxTaskBarBox'),msg=document.getElementById('mxTaskMsg'),
      links=document.getElementById('mxTaskLinks'),live=document.getElementById('mxTaskLive'),
      close=document.getElementById('mxTaskClose');
  var dismissed='',lastKey='',lastLive='',lastSay=0;
  function setText(el,s){if(el.textContent!==s)el.textContent=s;}
  // 增强型阶段（深度校对逐窗）会频繁更新文案，播报节流到 5 秒一次，避免刷屏
  function say(s,force){
    var now=Date.now();
    if(s!==lastLive&&(force||now-lastSay>=5000)){lastLive=s;lastSay=now;setText(live,s);}
  }
  close.addEventListener('click',function(){
    dismissed=lastKey;win.hidden=true;
  });
  function dlUrl(tok,name){return BASE+'/download/'+encodeURIComponent(name||'download')+'?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(tok);}
  function showLinks(rs){
    links.innerHTML='';
    (rs||[]).forEach(function(r){
      if(!r||!r.token)return;
      var a=document.createElement('a');a.className='mx-dl';
      a.href=dlUrl(r.token,r.name);a.setAttribute('download',r.name||'download');
      a.setAttribute('aria-label','下载 '+(r.name||'成品'));
      a.textContent='⬇ 下载 '+(r.name||'成品');
      links.appendChild(a);
    });
  }
  function render(j){
    var a=j&&j.active, r=j&&j.recent, cur=a||r;
    if(!cur){win.hidden=true;links.innerHTML='';lastKey='';return;}
    var key=(a?'A':'R')+cur.id;
    if(key!==dismissed&&(a||key!==lastKey))win.hidden=false;
    if(key===dismissed)return;
    lastKey=key;
    var pct=Math.max(0,Math.min(100,Math.round((cur.ratio||0)*100)));
    box.setAttribute('aria-valuenow',String(pct));
    box.setAttribute('aria-valuetext',a?('转换进度 '+pct+'%'):('已完成 '+pct+'%'));
    bar.style.width=pct+'%';
    setText(msg,cur.msg||'');
    if(a){
      setText(st,'正在转换 '+pct+'%');
      links.innerHTML='';
      var m=(cur.msg||'').replace(/（仍在处理[^）]*）/g,'');
      say('正在转换 '+pct+'%'+(m?('，'+m):''));
    }else{
      setText(st,'转换完成，可下载');
      showLinks(cur.results||[]);
      say('转换完成，共 '+((cur.results||[]).length)+' 个成品可下载',true);
    }
  }
  function tick(){
    fetch(BASE+'/tasks?k='+encodeURIComponent(CODE),{cache:'no-store'})
      .then(function(x){return x.json();}).then(render)
      .catch(function(){});
  }
  tick();setInterval(tick,600);
})();
</script>
<script>
/* 移动设备的下载管理器只信任系统根证书，不认用户安装的本地根 CA，
   从本网关 HTTPS 取回成品时会反复要求继续或取消。这里在用户点之前把成品
   预取成同源 blob: 并把链接 href 换成 blob:，用户点击仍是同步的原生
   <a download>（用户手势完整），不再发起网络下载请求，绕开证书校验。
   其它浏览器不受影响，预取失败则保留原链接。 */
(function(){
  var ua=navigator.userAgent;
  if(!/Android/i.test(ua)||!/Chrom/.test(ua))return;
  var MAX=120*1024*1024;
  function prep(a){
    if(a.getAttribute('data-mx-prefetch'))return;
    var url=a.getAttribute('href')||'';
    if(url.indexOf('blob:')===0||url.indexOf('/download/')<0)return;
    a.setAttribute('data-mx-prefetch','busy');
    fetch(url,{method:'HEAD'}).then(function(r){
      var n=parseInt(r.headers.get('Content-Length')||'0',10);
      if(!r.ok||n<=0||n>MAX)throw new Error('skip');
      return fetch(url).then(function(x){
        if(!x.ok)throw new Error('HTTP '+x.status);return x.blob();
      });
    }).then(function(b){
      a.href=URL.createObjectURL(b);
      a.setAttribute('data-mx-prefetch','ready');
    }).catch(function(){a.setAttribute('data-mx-prefetch','');});
  }
  function scan(){
    try{document.querySelectorAll('a[download]').forEach(prep);}catch(e){}
  }
  try{
    new MutationObserver(scan).observe(document.body,{childList:true,subtree:true});
  }catch(e){}
  scan();setInterval(scan,1500);
})();
</script>"""


def _task_window_html(pref="", code=""):
    import json as _json
    return (TASK_WINDOW_HTML.replace("__BASE__", _json.dumps(str(pref or "")))
            .replace("__CODE__", _json.dumps(str(code or ""))))


# 网页端唯一的通用帮助入口：所有经网关的页面（首页与各功能页）注入同一个
# 链接，指向同一个 /help 说明页。/help 的内容是内嵌快照，与当前运行的是
# 转换工坊、墨香电子书、还是两者同时运行完全无关；电脑端 F1 帮助文档
# 入口不受影响。放在文档流末尾，不用 fixed 定位，避免遮挡各页已有工具栏。
HELP_LINK_HTML = """<style>
#mxHelpLink{display:block;margin:18px auto 6px;padding:12px 16px;max-width:760px;
 border-radius:10px;background:#fff;color:#0a63c9;border:1px solid #cbd7e6;
 text-align:center;text-decoration:none;font-size:15px}
#mxHelpLink:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
</style>
<a id="mxHelpLink" href="/help">功能说明</a>
"""


# ---------------- 添加到主屏幕（iOS Safari / 安卓 Chrome / 其它 PWA 浏览器） ----------------
# 图标名结合两款电脑端程序的功能特性：手机随身访问电脑上的书房（墨香电子书的
# 书库 / 阅读 / 书签），又能把电脑文件转换后带走（转换工坊的转换 / 下载）。
# 取一个两款程序都涵盖、iOS 主屏幕不会被截断的短名，不出现品牌字样。
PWA_SHORT_NAME = "随身书房"
PWA_FULL_NAME = "随身书房（电脑书库与转换）"
PWA_DESC = "在手机上浏览电脑磁盘、阅读书库、把文件转换成电子书并下载成品。"
PWA_THEME = "#0a7a3f"
PWA_ICON_FILES = {
    "/apple-touch-icon.png": "mx_pwa_180.png",
    "/icon-192.png": "mx_pwa_192.png",
    "/icon-512.png": "mx_pwa_512.png",
    "/icon-maskable-512.png": "mx_pwa_maskable_512.png",
}

# 所有网页统一注入的 head 标签：manifest / 图标 / iOS 全屏与状态栏 / 主题色。
# 这些标签必须在反向代理的路径改写之后再注入，否则 href 会被补上能力前缀。
PWA_HEAD_HTML = """<!-- mx-pwa-head -->
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="随身书房">
<meta name="application-name" content="随身书房">
<meta name="theme-color" content="#0a7a3f">
<meta name="format-detection" content="telephone=no,date=no,address=no,email=no">
<meta http-equiv="Cache-Control" content="no-store, no-cache, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<meta http-equiv="Expires" content="0">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
<link rel="icon" type="image/png" sizes="192x192" href="/icon-192.png">
<link rel="icon" type="image/png" sizes="512x512" href="/icon-512.png">
<style id="mxPwaStyle">
.mx-appbar{display:none}
html.mx-standalone,html.mx-standalone body{overscroll-behavior-y:contain}
html.mx-standalone body{padding-bottom:calc(env(safe-area-inset-bottom,0px) + 16px)}
html.mx-standalone .mx-appbar{display:flex;align-items:center;gap:10px;position:sticky;top:0;z-index:10000;
 padding:calc(env(safe-area-inset-top,0px) + 9px) calc(env(safe-area-inset-right,0px) + 12px) 9px calc(env(safe-area-inset-left,0px) + 12px);
 background:#0a7a3f;color:#fff;font:600 16px/1.4 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
 box-shadow:0 1px 5px rgba(0,0,0,.2);-webkit-user-select:none;user-select:none}
html.mx-standalone .mx-appbar #mxAppTitle{flex:1;text-align:center;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
html.mx-standalone .mx-appbar button,html.mx-standalone .mx-appbar a{
 border:1px solid rgba(255,255,255,.7);border-radius:9px;background:transparent;color:#fff;
 padding:7px 10px;font-size:14px;text-decoration:none;cursor:pointer}
html.mx-standalone .mx-appbar button:focus-visible,html.mx-standalone .mx-appbar a:focus-visible{outline:3px solid #fff;outline-offset:2px}
</style>
"""

# standalone（从主屏幕打开，没有浏览器地址栏）时给每个页面补一条与应用一致的
# 顶部应用栏：返回、当前页标题、回首页。全部可 Tab 聚焦、有中文朗读标签。
PWA_APPBAR_HTML = """<div class="mx-appbar" id="mxAppBar" role="banner" aria-label="随身书房">
<button id="mxAppBack" type="button" aria-label="返回">← 返回</button>
<span id="mxAppTitle">随身书房</span>
<a id="mxAppHome" href="/" aria-label="首页">首页</a>
</div>
<script>(function(){
 var sa=(window.navigator&&navigator.standalone===true)||
   (window.matchMedia&&(matchMedia('(display-mode: standalone)').matches||
                        matchMedia('(display-mode: minimal-ui)').matches));
 if(!sa)return;
 document.documentElement.classList.add('mx-standalone');
 var back=document.getElementById('mxAppBack');
 if(back){
   if(location.pathname==='/'||location.pathname===''||location.pathname==='/index.html')back.style.display='none';
   back.addEventListener('click',function(){
     if(history.length>1)history.back();else location.href='/';
   });
 }
 var t=document.getElementById('mxAppTitle');
 if(t){var d=(document.title||'').trim();
   if(!d||d==='手机入口'||d.length>14)t.textContent='随身书房';else t.textContent=d;}
})();</script>
"""


def pwa_manifest():
    """静态 web app manifest：start_url 用不带配对码的首页，避免码变化后失效。"""
    return json.dumps({
        "id": "/",
        "name": PWA_FULL_NAME,
        "short_name": PWA_SHORT_NAME,
        "description": PWA_DESC,
        "lang": "zh-CN",
        "dir": "ltr",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#f5f6f8",
        "theme_color": PWA_THEME,
        "categories": ["books", "productivity", "utilities"],
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png",
             "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png",
             "purpose": "any"},
            {"src": "/icon-maskable-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ],
    }, ensure_ascii=False).encode("utf-8")


def pwa_icon(name):
    """读取随程序分发的 PNG 图标；文件缺失返回 None。"""
    try:
        return (_HERE / "data" / name).read_bytes()
    except Exception:
        return None


def _inject_page_extras(txt, pref="", code=""):
    """给经过网关的功能页补上进度小窗与主屏幕应用化标签。

    功能说明入口只在首页由 home_html 自己带出；进入文件夹、书库与书签、
    阅读页等任何更深层级都不再注入帮助链接，页面只保留功能按钮入口。
    """
    low = txt.lower()
    if "</body>" not in low:
        return txt
    # 应用栏放在 body 最前面：读屏树与 Tab/Shift+Tab 顺序都按真实应用那样
    # 从「应用名 → 返回 → 首页」开始，视觉上再由 sticky 固定在顶部。
    if "mxAppBar" not in txt:
        m = re.search(r"<body\b[^>]*>", low)
        if m:
            txt = txt[:m.end()] + PWA_APPBAR_HTML + txt[m.end():]
    add = ""
    if "mxTaskWin" not in txt:
        add += _task_window_html(pref, code)
    # 桌面端与网页端统一的按钮图标形状（纯视觉，不动任何无障碍描述）。
    # 与 moxiang_icons.inject 用同一幂等判据：页面已带图标脚本就不再叠加，
    # 否则重复经过网关注入会把脚本插入两遍，破坏「重复注入不叠加」。
    if "mx-ic" not in txt or "data-mx-ic" not in txt:
        try:
            import moxiang_icons
            add += moxiang_icons.web_icons_script()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway.py:376")
    low = txt.lower()
    i = low.rfind("</body>")
    txt = txt[:i] + add + txt[i:]
    # head 标签在路径改写之后注入，保持绝对根路径不被补上能力前缀。
    if "mx-pwa-head" not in txt:
        low = txt.lower()
        if "</head>" in low:
            j = low.rfind("</head>")
            txt = txt[:j] + PWA_HEAD_HTML + txt[j:]
    return txt


_HERE = Path(__file__).resolve().parent
CERT_PEM = _HERE / "data" / "live_ocr_cert.pem"
KEY_PEM = _HERE / "data" / "live_ocr_key.pem"


def registry_path():
    """注册表路径：%APPDATA%\\墨香\\services.json。"""
    base = os.environ.get("MOXIANG_PORTABLE_DATA") or os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    d = Path(base) / "墨香"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gateway.py:401")
    return d / "services.json"


def _read_registry():
    p = registry_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_registry(data):
    p = registry_path()
    tmp = p.with_suffix(".json.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway.py:429")
        return False


# ---------- 固定连接码：IP 不变则地址不变，免反复扫码 ----------
# 字符集与后台服务一致（去掉易混淆的 0/O/1/I），便于读屏与手工输入。
CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def make_code(n=6):
    import secrets
    return "".join(secrets.choice(CODE_CHARS) for _ in range(n))


def code_path():
    """固定连接码文件：%APPDATA%\\墨香\\pair_code.json。

    3.0 合并版安装时会把同一个码复制一份到「电子书阅读器」数据目录；
    万一主文件被清理，这里自动从备份恢复，保证用户手机上的地址与二维码
    升级后原样可用，不需要重新配对。
    """
    base = os.environ.get("MOXIANG_PORTABLE_DATA") or os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    d = Path(base) / "墨香"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gateway.py:455")
    p = d / "pair_code.json"
    if not p.is_file():
        backup = Path(base) / "电子书阅读器" / "pair_code.json"
        try:
            if backup.is_file():
                p.write_bytes(backup.read_bytes())
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway.py:463")
    return p


def _valid_code(c):
    return (isinstance(c, str) and len(c) == 6
            and all(ch in CODE_CHARS for ch in c))


def _read_code_file():
    try:
        with open(Path(code_path()), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_code_file(data):
    """原子写：临时文件 + os.replace，避免多进程读到半截 JSON。"""
    p = Path(code_path())
    # 临时名带 pid/线程号：两程序或多线程同时写码时互不覆盖、互不误删。
    tmp = p.with_name(p.name + ".%d.%d.tmp" % (os.getpid(), threading.get_ident()))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway.py:498")
        return False


def current_lan_ip():
    try:
        from moxiang_lan_server import local_ipv4
        return str(local_ipv4() or "127.0.0.1")
    except Exception:
        return "127.0.0.1"


_CODE_LOCK = threading.Lock()


@contextlib.contextmanager
def _code_exclusive():
    """进程内互斥 + 跨进程文件锁，让码文件的读-改-写真正原子。

    工坊与阅读器可能同时启动，两个进程都要读同一份码记录；只有锁住整个
    读-改-写过程，才能保证两者最终用同一个连接码。拿不到锁时降级为无锁
    （仍可读到合法记录），绝不因为锁异常阻断程序启动。
    """
    with _CODE_LOCK:
        f = None
        try:
            import msvcrt
            p = Path(code_path()).with_suffix(".lock")
            f = open(p, "a+b")
            f.seek(0, 2)
            if f.tell() == 0:
                f.write(b"\0")
                f.flush()
            for _ in range(40):
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.02)
            else:
                f.close()
                f = None
        except Exception:
            if f is not None:
                try:
                    f.close()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gateway.py:546")
            f = None
        try:
            yield
        finally:
            if f is not None:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gateway.py:556")
                f.close()


def _codes_of(d):
    c = d.get("codes")
    return c if isinstance(c, dict) else {}


def read_code(ip=None):
    """查询某 IP 当前固定连接码；不存在返回空串。"""
    return _codes_of(_read_code_file()).get(str(ip or current_lan_ip()), "") or ""


def persistent_code(ip=None, force_new=False):
    """返回与局域网 IP 绑定的固定连接码。

    设计目标（用户诉求「只要 IP 不变，每次都用那一个连接码」）：
      * 同一 IP 无论重启多少次软件，返回的码都不变；地址固定为
        https://IP:8765/?k=CODE，手机存为书签即可，不必反复扫码。
      * 按 IP 分别记码：换到另一个 WiFi 会为该 IP 生成另一个码，
        切回原网络时原书签仍然有效；不同网络互不串用。
      * 两个程序（工坊 / 阅读器）可能同时启动，都读同一文件，写后读回
        以最终落盘记录为准，保证拿到完全相同的码。
      * force_new=True 手动重新生成当前 IP 的码（安全轮换）。
    """
    ip = str(ip or current_lan_ip())
    with _code_exclusive():
        d = _read_code_file()
        codes = _codes_of(d)
        old = codes.get(ip)
        if not force_new and _valid_code(old):
            if d.get("current_ip") != ip:
                d["current_ip"] = ip
                _write_code_file(d)
            return old
        code = make_code()
        while code == old:
            code = make_code()
        codes[ip] = code
        _write_code_file({"v": 1, "current_ip": ip, "codes": codes,
                          "ts": time.time()})
        # 读回采用最终落盘记录：即使锁降级，也尽量与另一进程保持一致
        c2 = _codes_of(_read_code_file()).get(ip)
        if _valid_code(c2) and c2 != old:
            return c2
        return code


def regenerate_code(ip=None):
    """手动重新生成当前（或指定）IP 的连接码，返回新码。"""
    return persistent_code(ip=ip, force_new=True)


def register(app_id, pid, caps):
    """程序侧调用：写入/刷新自身注册项。caps 为该程序实际启用的能力列表。"""
    data = _read_registry()
    data[app_id] = {"pid": int(pid), "beat": time.time(), "caps": list(caps or [])}
    return _write_registry(data)


def unregister(app_id):
    """程序侧调用：真退出时移除自身注册项。"""
    data = _read_registry()
    if app_id in data:
        data.pop(app_id, None)
        _write_registry(data)


def _pid_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        else:
            os.kill(pid, 0)
            return True
    except Exception:
        return False


def _port_open(port, host="127.0.0.1", timeout=0.35):
    try:
        s = socket.create_connection((host, int(port)), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def alive_entries(max_age=BEAT_TIMEOUT):
    """实时读取注册表并判活，返回 {app_id: entry}（仅存活者）。

    判活 = 心跳新鲜 + PID 存在 + 至少一个已声明后台端口可连接。
    不缓存：每次调用都重新读文件，保证功能变更后首页立即可见。
    """
    now = time.time()
    data = _read_registry()
    alive = {}
    for app_id, ent in data.items():
        try:
            beat = float(ent.get("beat", 0))
        except Exception:
            beat = 0
        if now - beat > max_age:
            continue
        if not _pid_alive(ent.get("pid")):
            continue
        caps = ent.get("caps") or []
        ports = set()
        for c in caps:
            try:
                ports.add(int(c.get("port")))
            except Exception:
                pass
        # 若声明了端口，要求至少一个可连；没有端口的能力（纯展示）不因此判死。
        if ports and not any(_port_open(p) for p in ports):
            continue
        alive[app_id] = ent
    return alive


def collect_caps(alive=None):
    """汇总存活程序声明的全部能力，供渲染与路由；按 prefix 长度降序。"""
    if alive is None:
        alive = alive_entries()
    caps = []
    for app_id, ent in alive.items():
        for c in (ent.get("caps") or []):
            if not isinstance(c, dict):
                continue
            if not c.get("key") or not c.get("prefix"):
                continue
            cc = dict(c)
            cc["_app"] = app_id
            caps.append(cc)
    caps.sort(key=lambda x: len(str(x.get("prefix", ""))), reverse=True)
    return caps


class Heartbeat(threading.Thread):
    """程序侧心跳线程：每 5 秒刷新 beat 与 caps，托盘隐藏期间照常运行。"""

    def __init__(self, app_id, pid, caps_getter, interval=BEAT_INTERVAL):
        super().__init__(name="MoxiangGatewayHeartbeat-%s" % app_id, daemon=True)
        self.app_id = app_id
        self.pid = int(pid)
        self.caps_getter = caps_getter
        self.interval = interval
        self._stop = threading.Event()

    def beat(self):
        try:
            caps = self.caps_getter() if callable(self.caps_getter) else []
        except Exception:
            caps = []
        register(self.app_id, self.pid, caps)

    def run(self):
        self.beat()
        while not self._stop.wait(self.interval):
            self.beat()

    def stop(self):
        self._stop.set()


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    """独占端口的网关服务器：禁止第二实例复用同一端口。

    Python 的 HTTPServer 默认 allow_reuse_address=True，Windows 上会让两个
    进程同时绑定 8765，导致「谁绑定失败就只注册」的约定失效、手机配对码串台。
    这里强制关掉端口复用，并在 Windows 上设置 SO_EXCLUSIVEADDRUSE，确保
    第二个绑定者一定失败。
    """
    allow_reuse_address = False
    allow_reuse_port = False

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway.py:756")
        return super().server_bind()


class GatewayService:
    """8765 HTTPS 网关：入口首页 + 按前缀流式反向代理。"""

    def __init__(self, port=GATEWAY_PORT, cert=None, key=None, code=None, trust_port=TRUST_PORT):
        self.port = int(port)
        self.trust_port = int(trust_port)
        self.cert = Path(cert) if cert else CERT_PEM
        self.key = Path(key) if key else KEY_PEM
        self.code = code or "MWXG"
        self.error = ""
        self._httpd = None
        self._thread = None
        self.trust = None
        self.ip = "127.0.0.1"

    def start(self):
        from moxiang_lan_server import local_ipv4
        self.ip = local_ipv4()
        # Safari 严格校验证书：自签叶证书无法被 iOS 信任，且超 398 天会被持续
        # 拒绝。改用本地根 CA 签发的短期叶证书（390 天）+ 证书链，手机安装并
        # 信任根证书一次后不再弹「非私人连接」；同一 IP 证书稳定缓存。
        try:
            import moxiang_tls_cert
            _dyn = moxiang_tls_cert.ensure_lan_cert(self.ip, key_pem=self.key)
            if _dyn and Path(_dyn).is_file():
                self.cert = Path(_dyn)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway.py:787")
        try:
            httpd = _ExclusiveHTTPServer(("0.0.0.0", self.port), _GatewayHandler)
            httpd.daemon_threads = True
            httpd.gateway = self
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(self.cert), str(self.key))
            httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
            self._httpd = httpd
        except OSError as e:
            self.error = "8765 绑定失败：%s" % str(e)[:120]
            return {"ok": False, "error": self.error}
        except Exception as e:
            self.error = "网关启动失败：%s" % str(e)[:120]
            return {"ok": False, "error": self.error}
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.3},
                                        name="MoxiangGateway", daemon=True)
        self._thread.start()
        # 纯 HTTP 引导页：iOS 在「非私人连接」页无法下载描述文件，必须有一个
        # 不弹窗的入口让用户安装根证书。启动失败不影响网关主体。
        try:
            self.trust = TrustService(port=self.trust_port, ip=self.ip, code=self.code)
            self.trust.start()
        except Exception:
            self.trust = None
        return {"ok": True, "ip": self.ip, "port": self.port, "code": self.code,
                "url": self.url()}

    def url(self):
        return "https://%s:%d/?k=%s" % (self.ip, self.port, self.code)

    def stop(self):
        if self.trust is not None:
            try:
                self.trust.stop()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway.py:824")
            self.trust = None
        _net.stop_http_server(self)

    # ---------- 首页 ----------
    def home_html(self, code_ok=True):
        caps = collect_caps()  # 实时读取，不缓存
        alive = alive_entries()
        # 按用途分组（仅用于生成入口，不硬编码功能名）：kind 由程序侧声明
        convert_caps = [c for c in caps if c.get("kind") == "convert"]
        live_caps = [c for c in caps if c.get("kind") == "live"]
        has_converter = any(c.get("_app") == "converter" for c in caps)
        has_reader = any(c.get("_app") == "reader" for c in caps)
        multi_cap = next((c for c in convert_caps
                          if str(c.get("capacity", "")).lower() in ("multi", "batch")), None)

        # 能力数据以 JSON 注入页面，前端据此决定单/多文件路由，不做硬编码。
        caps_json = json.dumps(caps, ensure_ascii=False)
        notice = ""
        if not has_converter and not has_reader:
            notice = "当前没有检测到正在运行的电脑端程序，请先启动程序后刷新本页。"
        elif not has_converter:
            notice = "转换功能尚未启动，多文件排队与打包下载暂不可用。"
        elif not has_reader:
            notice = "墨香电子书尚未启动，相机实时识别暂不可用。"

        cards = []
        if convert_caps:
            # 选文件 / 相册：由程序侧声明的 kind=form 能力提供，合并为一个入口区。
            # 各入口只保留按钮/输入控件本身，不再加大标题与说明文字。
            form_caps = [c for c in caps if c.get("kind") == "form"]
            if form_caps:
                multi_attr = "multiple" if multi_cap is not None else ""
                cards.append(
                    ('<div class="card"><input type="file" id="files" %s accept="*/*"'
                     ' aria-label="选择文件或相册">'
                     '<div id="pick" class="tip" aria-live="polite"></div>'
                     '<div id="gwSet" class="hide">'
                     '<label class="lb">输出格式</label>'
                     '<select id="fmt" aria-label="输出格式">'
                     '<option value="txt">TXT</option>'
                     '<option value="epub">EPUB</option>'
                     '<option value="pdf">PDF</option>'
                     '<option value="docx">DOCX</option>'
                     '</select>'
                     '<label class="chk"><input type="checkbox" id="zipAll"> 打包成 ZIP 下载</label>'
                     % (multi_attr,))
                    + ENHANCE_HTML
                    + '<button class="btn" id="go">开始转换</button>'
                      '</div>'
                      '<div id="prog" class="tip" aria-live="polite"></div>'
                      '<div id="dl"></div></div>')
        # 只读磁盘浏览入口：完整页面在后台转换服务里（磁盘列表 / 目录浏览 /
        # 勾选导入），按当前运行的能力自动生成入口，未启动转换服务则不显示。
        disk_caps = [c for c in caps
                     if c.get("kind") in ("convert", "form") and c.get("prefix")]
        disk_cap = (multi_cap
                    or next((c for c in disk_caps if c.get("_app") == "converter"), None)
                    or (disk_caps[0] if disk_caps else None))
        if disk_cap is not None:
            # 直接进独立文件浏览页：打开即显示所有磁盘与常用文件夹。
            disk_href = "%s/files?k=%s" % (disk_cap.get("prefix"),
                                          quote(str(disk_cap.get("code") or self.code)))
            cards.append(
                '<div class="card"><a class="btn" href="%s" '
                '>浏览电脑磁盘</a></div>' % _esc(disk_href))
            # 书库与书签总入口：点进去再分「书库」与「书签」两页，
            # 数据与电脑端书库、书签、阅读进度共用。
            lib_href = "%s/library?k=%s" % (disk_cap.get("prefix"),
                                           quote(str(disk_cap.get("code") or self.code)))
            cards.append(
                '<div class="card"><a class="btn" href="%s" '
                'aria-label="书库与书签">书库与书签</a></div>' % _esc(lib_href))
            # 3.6.20：浏览器上看电脑上正在转换的任务状态（信息与托盘一致）。
            # 完成了一批之后文案变成「查看已完成批次」，就是显式的查看入口。
            st_href = "%s/desktop_status?k=%s" % (
                disk_cap.get("prefix"),
                quote(str(disk_cap.get("code") or self.code)))
            snap = task_status.snapshot()
            st_label = ("查看已完成批次" if snap.get("batch_done")
                        else "电脑转换状态")
            cards.append(
                '<div class="card"><a class="btn" href="%s" '
                'aria-label="%s">%s</a></div>'
                % (_esc(st_href), _esc(st_label), _esc(st_label)))
        if live_caps:
            c = live_caps[0]
            href = "%s/?k=%s" % (c.get("prefix"), quote(str(c.get("code", ""))))
            cards.append(
                '<div class="card"><a class="btn" href="%s">%s</a></div>'
                % (_esc(href), _esc(c.get("label", "实时识别"))))

        # 3.6.23：统一首页补回「关闭电脑（60 秒后）」入口。经所用后台能力
        # 前缀转发到 /shutdown（转换、阅读器、实时识别三个后台都实现了该接口），
        # 60 秒缓冲期内可点「取消关机」撤销；没有可用后台时首页不显示该按钮。
        shut_cap = (disk_cap
                    or (convert_caps[0] if convert_caps else None)
                    or (live_caps[0] if live_caps else None))
        shut_prefix = str((shut_cap or {}).get("prefix") or "")
        shut_code = str((shut_cap or {}).get("code") or self.code)
        if shut_prefix:
            cards.append(
                '<div class="card" id="shutCard">'
                '<button class="btn ghost" id="shutBtn" type="button">'
                '⏻ 关闭电脑（60 秒后）</button>'
                '<button class="btn ghost hide" id="shutCancel" type="button">'
                '取消关机</button>'
                '<div id="shutStat" class="tip" aria-live="polite"></div>'
                '</div>')

        if not cards:
            cards.append('<div class="card"><p class="tip">%s</p></div>' % _esc(notice))

        banner = ('<div class="card" style="border-left:4px solid #e8a300">%s</div>' % _esc(notice)) if notice else ""

        # 功能说明与证书安装说明统一收进 F1 帮助文档「手机连接与网页功能
        # 说明」章；8772 首次连接引导页保留可展开的一处一次性配置说明。
        # 日常首页只留按钮入口，长描述全部放进帮助文档；帮助入口只在首页出现。
        help_card = ('<div class="card"><a class="mx-help" id="mxHelpLink" href="/help"'
                     ' >功能说明</a></div>')

        if not code_ok:
            body = ('<div class="card"><p class="tip">配对码不正确。请在电脑上的引导页重新扫码，'
                    '或核对网关地址与配对码。</p></div>')
        else:
            body = banner + "".join(cards) + help_card

        return self._HOME_HEAD_HTML + body + self._HOME_TAIL_HTML.replace(
            "__CODE__", _esc(self.code)).replace(
            "__SINGLE__", "false").replace(
            "__SHUT_PREFIX__", _esc(shut_prefix)).replace(
            "__SHUT_CODE__", _esc(shut_code)).replace(
            "__CAPS__", caps_json)

    # 首页 HTML 模板：原 home_html 内联字符串，内容逐字未改，仅提到类属性便于维护。
    _HOME_HEAD_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>手机入口</title>
<style>
body{margin:0;padding:16px 14px 40px;font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
.card{background:#fff;border-radius:14px;padding:16px;margin:0 0 14px;box-shadow:0 2px 10px rgba(0,0,0,.05)}
h1{font-size:20px;margin:0 0 6px}h2{font-size:17px;margin:0 0 8px}
.tip{color:#666;font-size:13px;margin:6px 0}
.hide{display:none!important}
.lb{display:block;margin-top:10px;font-size:14px;color:#444}
select,input[type=file]{width:100%;padding:10px;margin-top:8px;border:1px solid #d5d8df;border-radius:10px;background:#fff;font-size:15px}
.chk{display:block;margin-top:10px;font-size:14px}
.btn{display:block;width:100%;padding:13px;margin-top:12px;border:0;border-radius:10px;background:#0a7a3f;color:#fff;font-weight:600;text-align:center;text-decoration:none;font-size:16px}
.btn.ghost{background:#fff;color:#b3261e;border:1px solid #e0b4b4}
.btn.ghost:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
.dl{display:block;padding:13px;border-radius:10px;background:#0a7a3f;color:#fff;text-decoration:none;font-weight:600;margin:8px 0;text-align:center}
.dl.zip{background:#5b3fa8}
#prog{margin-top:10px;min-height:20px}
.mx-help{display:block;width:100%;padding:13px;border-radius:10px;border:1px solid #c9ced8;background:#fff;color:#0b63c5;text-decoration:none;font-size:16px;font-weight:600;text-align:center;box-sizing:border-box}
.mx-help:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
</style></head><body>"""
    _HOME_TAIL_HTML = """<script>
var CODE="__CODE__", SINGLE=__SINGLE__;
var CAPS=__CAPS__;
var convRouting=CAPS.filter(function(c){return c.kind==='convert';});
var filesEl=document.getElementById('files');
var pick=document.getElementById('pick'), prog=document.getElementById('prog'), dl=document.getElementById('dl');
function $(id){return document.getElementById(id);}
function selectedTokens(){var a=[];if(filesEl)for(var i=0;i<filesEl.files.length;i++)a.push(filesEl.files[i]);return a;}
function hasMulti(){
  return convRouting.some(function(c){var x=String(c.capacity||'').toLowerCase();return x==='multi'||x==='batch';});
}
function api(cap,path,obj){
  var u=cap.prefix+path+'?k='+encodeURIComponent(cap.code||CODE);
  return fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj||{})})
    .then(function(x){return x.json().then(function(j){return {r:x,j:j};});});
}
function uploadOne(cap,f){
  // 两个转换后台的 /upload 都收「二进制 body + name 查询参数」（Python 3.13
  // 无 cgi 模块），用 FormData 会被当成文件内容、且取不到扩展名，直接报
  // 「不支持的格式」，导致首页点了开始转换却永远启动不了。与转换页保持一致。
  var u=cap.prefix+'/upload?k='+encodeURIComponent(cap.code||CODE)+'&name='+encodeURIComponent(f.name);
  return fetch(u,{method:'POST',body:f}).then(function(x){return x.json().then(function(j){return {ok:x.ok,j:j};});});
}
function routeFor(n){
  // n=文件数；单文件优先阅读器 single，多文件必须工坊 multi。
  var singles=convRouting.filter(function(c){return String(c.capacity||'').toLowerCase()==='single';});
  var multis=convRouting.filter(function(c){return String(c.capacity||'').toLowerCase()==='multi'||String(c.capacity||'').toLowerCase()==='batch';});
  var readerSingle=singles.filter(function(c){return c['_app']==='reader';})[0];
  var convSingle=singles.filter(function(c){return c['_app']==='converter';})[0];
  if(n<=1){return readerSingle||convSingle||null;}
  if(multis.length){return multis[0];}
  return null;
}
function showResults(cap,items){
  dl.innerHTML='';
  items.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');
    a.href=cap.prefix+'/download/'+encodeURIComponent(r.name||'download')+'?k='+encodeURIComponent(cap.code||CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);
    a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name+'（'+(r.size/1048576).toFixed(1)+'MB）';
    dl.appendChild(a);
  });
}
function poll(job,cap){
  var u=cap.prefix+'/status?k='+encodeURIComponent(cap.code||CODE)+'&j='+encodeURIComponent(job);
  fetch(u).then(function(x){return x.json();}).then(function(st){
    prog.textContent=st.msg||'处理中…';
    if(st.state==='done'||st.state==='stopped'||st.state==='error'){
      if(st.state==='error'){prog.textContent='转换失败：'+(st.msg||'');return;}
      showResults(cap,st.results||[]);return;
    }
    setTimeout(function(){poll(job,cap);},350);
  }).catch(function(e){prog.textContent='状态查询失败：'+e;});
}
function doConvert(){
  var fs=selectedTokens();if(!fs.length){prog.textContent='请先选择文件';return;}
  // 上传与转换必须用同一个后台服务（token 只在上传的服务里有效）。
  var target=routeFor(fs.length);
  if(!target){
    prog.textContent='多文件处理需要转换功能，请先启动它再刷新本页。';return;
  }
  if(fs.length>1&&String(target.capacity||'').toLowerCase()==='single'){
    prog.textContent='该文件数量超出目标程序处理范围（仅单文件），未执行。';return;
  }
  prog.textContent='正在上传 '+fs.length+' 个文件…';
  var tokens=[];var i=0;
  function next(){
    if(i>=fs.length){
      var mode=fs.length>1?'merge':'single';
      var opts={};document.querySelectorAll('#gw_opts input[data-opt]').forEach(function(c){opts[c.dataset.opt]=c.checked;});
      var obj={fmt:$('fmt').value,mode:mode,files:tokens,opts:opts};
      if($('zipAll').checked&&fs.length>1){obj.zip=true;mode='single';obj.mode='single';}
      if(window.mxResetOpts)mxResetOpts();  // 勾选一次性：本次请求已带走当时的选择
      prog.textContent='正在转换…';
      api(target,'/convert',obj).then(function(x){
        var jid=x.j&&(x.j.job||x.j.id);
        if(!jid){prog.textContent='转换启动失败：'+(x.j&&x.j.error||('HTTP '+x.r.status));return;}
        poll(jid,target);
      }).catch(function(e){prog.textContent='转换请求失败：'+e;});
      return;
    }
    uploadOne(target,fs[i]).then(function(x){
      if(!x.ok||!x.j||!x.j.token){prog.textContent='上传失败：'+(x.j&&x.j.error||('HTTP '+(x.r||{}).status));return;}
      tokens.push(x.j.token);i++;next();
    }).catch(function(e){prog.textContent='上传失败：'+e;});
  }
  next();
}
if($('go'))$('go').addEventListener('click',doConvert);
if(filesEl)filesEl.addEventListener('change',function(){
  var n=selectedTokens().length;var t=routeFor(n);
  var gs=$('gwSet');if(gs)gs.classList.toggle('hide',!n);
  if(!n){pick.textContent='';return;}
  pick.textContent='已选 '+n+' 个文件';
});
// ---- 3.6.23 首页远程关机：二次确认 + 配对码鉴权；60 秒缓冲期内可取消 ----
var SHUT_PREFIX="__SHUT_PREFIX__", SHUT_CODE="__SHUT_CODE__";
function shutApi(path,cb){
  if(!SHUT_PREFIX){cb({ok:false,error:'电脑端程序未运行'});return;}
  fetch(SHUT_PREFIX+path+'?k='+encodeURIComponent(SHUT_CODE||CODE),{method:'POST'})
    .then(function(r){return r.json();}).then(cb)
    .catch(function(e){var s=$('shutStat');if(s)s.textContent='操作失败：'+e;});
}
if($('shutBtn')){
  $('shutBtn').addEventListener('click',function(){
    if(!window.confirm('确定要在 60 秒后关闭这台电脑吗？\\n如误点，可在电脑上或点下面的「取消关机」撤销。'))return;
    shutApi('/shutdown',function(j){
      if(j&&j.ok){$('shutBtn').classList.add('hide');$('shutCancel').classList.remove('hide');
        $('shutStat').textContent='已安排关机，'+j.seconds+' 秒后关闭电脑。';}
      else{$('shutStat').textContent='关机失败：'+((j&&j.error)||'未知错误');}
    });
  });
  $('shutCancel').addEventListener('click',function(){
    shutApi('/shutdown_cancel',function(j){
      $('shutStat').textContent=(j&&j.ok)?'已取消关机。':('取消失败：'+((j&&j.error)||''));
      if(j&&j.ok){$('shutCancel').classList.add('hide');$('shutBtn').classList.remove('hide');}
    });
  });
}
</script></body></html>"""

    def handle(self, handler, method):
        u = urlparse(handler.path)
        q = parse_qs(u.query)
        k = (q.get("k") or [""])[0]
        # 添加到主屏幕所需的静态资源：不校验配对码，iOS Safari 在「共享 →
        # 添加到主屏幕」时会直接抓取 manifest 与 apple-touch-icon。
        if u.path in ("/manifest.webmanifest", "/manifest.json"):
            body = pwa_manifest()
            handler.send_response(200)
            handler.send_header("Content-Type", "application/manifest+json; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(body)
            return
        if u.path in PWA_ICON_FILES:
            body = pwa_icon(PWA_ICON_FILES[u.path])
            if body is None:
                handler._json({"error": "图标文件不存在"}, 404)
                return
            handler.send_response(200)
            handler.send_header("Content-Type", "image/png")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "public, max-age=86400")
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(body)
            return
        # 根证书下载：iOS 可在点一次「访问该网站」后从这里安装描述文件。
        # 纯 HTTP 引导页（8772）也提供同样内容，避免首次就被证书弹窗挡住。
        if u.path in ("/trust", "/trust.mobileconfig", "/moxiang-root.mobileconfig"):
            try:
                import moxiang_tls_cert
                body = moxiang_tls_cert.mobileconfig()
                handler.send_response(200)
                handler.send_header("Content-Type", "application/x-apple-aspen-config")
                handler.send_header("Content-Disposition",
                                    'attachment; filename="moxiang-root.mobileconfig"')
                handler.send_header("Content-Length", str(len(body)))
                handler.send_header("Cache-Control", "no-store")
                handler.end_headers()
                if method != "HEAD":
                    handler.wfile.write(body)
            except Exception as e:
                handler._json({"error": "根证书生成失败：" + str(e)[:100]}, 500)
            return
        if u.path in ("/trust/root.crt", "/root.crt"):
            try:
                import moxiang_tls_cert
                body = moxiang_tls_cert.root_ca_der()
                handler.send_response(200)
                handler.send_header("Content-Type", "application/x-x509-ca-cert")
                handler.send_header("Content-Disposition",
                                    'attachment; filename="moxiang-root.crt"')
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                if method != "HEAD":
                    handler.wfile.write(body)
            except Exception as e:
                handler._json({"error": "根证书生成失败：" + str(e)[:100]}, 500)
            return
        if u.path in ("/help", "/help/", "/help.html", "/docs"):
            # 网页端唯一的通用功能说明页：内容是内嵌快照，与当前运行的是
            # 转换工坊、墨香电子书、还是两者同时运行完全无关；不校验配对码，
            # 也不影响电脑端原有的 F1 帮助文档入口。
            try:
                import moxiang_help_page
                html = moxiang_help_page.render_help_html()
            except Exception as e:
                html = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                        '<title>功能说明</title></head><body><h1>功能说明</h1>'
                        '<p>说明内容暂不可用：%s</p><a href="/">返回首页</a></body></html>'
                        % str(e)[:100])
            # 帮助页同样要能像从主屏幕打开的真实应用一样显示与排版。
            conv_cap = next((c for c in collect_caps()
                             if c.get("kind") == "convert" and c.get("prefix")), None)
            tw_pref = str((conv_cap or {}).get("prefix") or "/c/convert")
            tw_code = str((conv_cap or {}).get("code") or self.code)
            body = _inject_page_extras(html, tw_pref, tw_code).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(body)
            return
        if u.path == "/" or u.path == "":
            # 入口首页是公开的统一入口：无论从哪个程序的二维码进入、或手动
            # 输入地址，都渲染同一份首页。具体的配对码鉴权在各能力代理时按
            # 该程序上报的 code 校验，首页本身不做来源区分。
            conv_cap = next((c for c in collect_caps()
                             if c.get("kind") == "convert" and c.get("prefix")), None)
            tw_pref = str((conv_cap or {}).get("prefix") or "/c/convert")
            tw_code = str((conv_cap or {}).get("code") or self.code)
            body = _inject_page_extras(self.home_html(True), tw_pref, tw_code).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(body)
            return
        # 按注册能力前缀匹配（最长前缀优先）；判活失败或未注册 → 404。
        caps = collect_caps()
        cap = None
        for c in caps:
            pref = str(c.get("prefix", ""))
            if u.path == pref or u.path.startswith(pref + "/"):
                cap = c
                break
        if cap is None:
            handler._json({"error": "功能不存在或程序未运行"}, 404)
            return
        # 配对码校验：用能力自身的 code（程序上报），未设置则用网关码。
        expect = str(cap.get("code") or self.code)
        if k != expect:
            handler._json({"error": "配对码错误"}, 403)
            return
        self._proxy(handler, cap, u, method)

    def _rewrite_html_paths(self, txt, pref):
        """把代理页面内 JS 的根路径 API 调用补上本能力前缀。

        后台页面用 fetch('/reset') 这类绝对路径；经网关访问时这些请求会落到
        网关根路径。统一改写为 fetch('{pref}/reset')，由网关按前缀转发。
        仅匹配引号紧跟 /字母 的字符串字面量（即页面里的 API 路径），跳过
        index.html 与已是 /c/、/r/ 的路径。不动任何其它内容。
        """
        def repl(m):
            q, name = m.group(1), m.group(2)
            if name in ("index.html", "c", "r"):
                return m.group(0)
            return "%s%s/%s" % (q, pref, name)
        return re.sub(r"(['\"])/([a-zA-Z_][a-zA-Z0-9_]*)", repl, txt)

    def _proxy(self, handler, cap, u, method):
        """流式反向代理：不整体读入内存，逐块透传请求体与响应体。"""
        pref = str(cap.get("prefix", ""))
        rest = u.path[len(pref):] or "/"
        target_q = dict(parse_qs(u.query, keep_blank_values=True))
        target_q = {kk: vv[0] for kk, vv in target_q.items()}
        target_path = rest + "?" + urlencode(target_q)
        if u.query:
            pass
        host = "127.0.0.1"
        port = int(cap.get("port"))
        proto = str(cap.get("proto", "http")).lower()
        try:
            if proto == "https":
                ctx = ssl._create_unverified_context()
                conn = http.client.HTTPSConnection(host, port, timeout=180, context=ctx)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=180)
        except Exception as e:
            handler._json({"error": "无法连接后台程序：%s" % str(e)[:100]}, 502)
            return
        length = 0
        try:
            length = int(handler.headers.get("Content-Length", "0") or 0)
        except Exception:
            length = 0
        ctype = handler.headers.get("Content-Type")
        headers = {}
        if ctype:
            headers["Content-Type"] = ctype
        # 手机浏览器下载管理器会用 Range 分段/续传取回文件，必须原样带给后台，
        # 否则后台返回 200 全量，下载会被判定失败并反复弹「继续/取消」。
        rng = handler.headers.get("Range")
        if rng:
            headers["Range"] = rng
        try:
            if method == "POST" and length > 0:
                conn.putrequest("POST", target_path, skip_host=True, skip_accept_encoding=True)
                conn.putheader("Host", "%s:%d" % (host, port))
                conn.putheader("Content-Length", str(length))
                if ctype:
                    conn.putheader("Content-Type", ctype)
                conn.endheaders()
                remain = length
                while remain > 0:
                    chunk = handler.rfile.read(min(65536, remain))
                    if not chunk:
                        break
                    conn.send(chunk)
                    remain -= len(chunk)
            else:
                conn.request(method, target_path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            ctype_out = resp.getheader("Content-Type") or ""
            # 反向代理路径重写：后台页面里的 JS 用根路径 API（如 fetch('/reset')），
            # 经网关访问必须补上本能力前缀，否则请求落到网关根路径而 404。
            # 这是代理的通用 URL 重写职责，不改动后台源码、不硬编码功能名。
            disp_out = resp.getheader("Content-Disposition") or ""
            # 只对「页面」做路径重写；带 attachment 的是下载文件（含 .html 成品、
            # 仅下载的源文件副本），整字节改写会破坏成品内容。
            rewritten = False
            if ("text/html" in ctype_out and pref and body
                    and "attachment" not in disp_out.lower()):
                try:
                    txt = body.decode("utf-8")
                    txt = self._rewrite_html_paths(txt, pref)
                    txt = _inject_page_extras(txt, pref,
                                              str(cap.get("code") or self.code))
                    body = txt.encode("utf-8")
                    rewritten = True
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gateway.py:1255")
            handler.send_response(resp.status)
            # 下载相关响应头全部透传：精确 MIME、attachment 文件名、206 的
            # Content-Range 与 Accept-Ranges 缺一个都会让手机下载卡在确认框。
            got_cache = False
            for key in ("Content-Type", "Content-Disposition", "Accept-Ranges",
                        "Content-Range", "Cache-Control", "X-Content-Type-Options"):
                val = resp.getheader(key)
                if val:
                    handler.send_header(key, val)
                    if key == "Cache-Control":
                        got_cache = True
            # HEAD 没有正文，但 Content-Length 必须等于 GET 会返回的字节数，
            # 否则安卓下载管理器拿不到文件大小，「继续下载」会立刻失败。
            orig_len = resp.getheader("Content-Length")
            if method == "HEAD" and orig_len and not rewritten:
                handler.send_header("Content-Length", orig_len)
            else:
                handler.send_header("Content-Length", str(len(body)))
            if not got_cache:
                handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            if method != "HEAD":
                handler.wfile.write(body)
        except Exception as e:
            try:
                handler._json({"error": "转发失败：%s" % str(e)[:120]}, 502)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway.py:1283")
        finally:
            try:
                conn.close()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway.py:1288")


class _GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self.server.gateway.handle(self, "GET")

    def do_POST(self):
        self.server.gateway.handle(self, "POST")

    def do_HEAD(self):
        self.server.gateway.handle(self, "HEAD")


class _TrustHandler(BaseHTTPRequestHandler):
    """8772 纯 HTTP：iOS 首次安装根证书的引导页与描述文件下载。"""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, ctype, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if filename:
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % filename)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        import moxiang_tls_cert
        u = urlparse(self.path)
        try:
            if u.path in ("/trust", "/trust.mobileconfig", "/moxiang-root.mobileconfig"):
                self._send(moxiang_tls_cert.mobileconfig(),
                           "application/x-apple-aspen-config",
                           "moxiang-root.mobileconfig")
            elif u.path in ("/trust/root.crt", "/root.crt"):
                self._send(moxiang_tls_cert.root_ca_der(),
                           "application/x-x509-ca-cert", "moxiang-root.crt")
            elif u.path in ("/", ""):
                self._send(self.server.trust.page_html().encode("utf-8"),
                           "text/html; charset=utf-8")
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
        except Exception as e:
            self.send_response(500)
            b = ("根证书生成失败：" + str(e)[:100]).encode("utf-8")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b)

    def do_HEAD(self):
        self.do_GET()


class TrustService:
    """8772 纯 HTTP 首次连接引导页与描述文件下载。"""

    def __init__(self, port=TRUST_PORT, ip="127.0.0.1", code=""):
        self.port = int(port)
        self.ip = ip
        self.code = code
        self._httpd = None
        self._thread = None

    def page_html(self):
        url = "https://%s:%d/?k=%s" % (self.ip, GATEWAY_PORT, self.code)
        return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>首次连接引导</title>
<style>body{margin:0;padding:18px 14px 40px;font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
.card{background:#fff;border-radius:14px;padding:16px;margin:0 0 14px;box-shadow:0 2px 10px rgba(0,0,0,.05)}
h1{font-size:20px}h2{font-size:17px}.tip{color:#666;font-size:14px}
summary{font-size:17px;font-weight:600;padding:6px 0;cursor:pointer}
.btn{display:block;padding:13px;margin:12px 0;border-radius:10px;background:#0a7a3f;color:#fff;text-align:center;text-decoration:none;font-weight:600}
li{margin:9px 0}code{word-break:break-all;background:#eef1f5;padding:3px 6px;border-radius:5px}</style></head><body>
<div class="card"><h1>首次连接引导</h1>
<p class="tip">入口地址固定，可在手机浏览器存为书签长期使用。若首次无法正常打开，可展开下方说明完成一次性配置；已能正常访问的用户无需操作。</p></div>
<div class="card"><details><summary>首次连接：一次性配置（可展开）</summary>
<ol>
<li>点下方按钮下载配置描述文件，选择「允许」。</li>
<li>在系统设置的设备管理里安装「墨香本地根证书」。</li>
<li>再到系统设置的证书信任设置，开启对「墨香本地根证书」的完全信任。</li>
<li>回到手机浏览器打开入口地址 <code>%s</code>，之后不再弹窗；建议存为书签。</li>
</ol>
<p class="tip">根证书固定不变，只需配置一次；换到另一个网络后地址会变，但已信任的根证书仍然有效。</p>
<a class="btn" href="/moxiang-root.mobileconfig">下载配置描述文件</a>
<a class="btn" href="/root.crt">下载根证书 .crt</a></details></div>
</body></html>""" % _esc(url)

    def start(self):
        httpd = ThreadingHTTPServer(("0.0.0.0", self.port), _TrustHandler)
        httpd.daemon_threads = True
        httpd.trust = self
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever,
                                        kwargs={"poll_interval": 0.3},
                                        name="MoxiangTrust", daemon=True)
        self._thread.start()
        return True

    def stop(self):
        _net.stop_http_server(self)


# ---------- 便捷入口 ----------
def try_bind_gateway(gateway):
    """谁先绑定 8765 谁当网关；失败者只作为客户端注册。返回 start() 结果。"""
    return gateway.start()
