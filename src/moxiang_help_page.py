# -*- coding: utf-8 -*-
"""网页端通用功能说明页 /help 的渲染。

一个入口、一份内容：把主程序 3.0 帮助文档与转换界面附录的全部章节合成同一页，
按「转换界面功能说明 / 电子书阅读器 3.0」分组做目录与可展开章节。内容来自
moxiang_help_content.py 内嵌快照，与当前运行的是哪个程序无关，
也不改动电脑端原有的 F1 帮助文档入口。
"""
import html
import re

from moxiang_help_content import (WORKSHOP_HELP, READER_HELP,
                                  WORKSHOP_TITLE, READER_TITLE)

CHAPTER_RE = re.compile(r"(?m)^第\s*\d+\s*章\s+\S.*$")

CSS = """<style>
body{margin:0;padding:16px 14px 60px;font:16px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1b1b1f}
main{max-width:820px;margin:0 auto}
h1{font-size:22px;margin:0 0 6px}h2{font-size:19px;margin:22px 0 8px}h3{font-size:17px;margin:14px 0 6px}
.tip{color:#666;font-size:14px;margin:0 0 14px}
.card{background:#fff;border-radius:14px;padding:14px 16px;margin:0 0 14px;box-shadow:0 2px 10px rgba(0,0,0,.05)}
nav ol{margin:0 0 8px;padding-left:26px}nav li{margin:5px 0}
a{color:#0a63c9}a:focus-visible,summary:focus-visible{outline:3px solid #0b63c5;outline-offset:2px}
.tohome{display:inline-block;padding:8px 14px;border-radius:9px;background:#0a7a3f;color:#fff;text-decoration:none;font-size:15px}
details{background:#fff;border-radius:12px;padding:0 14px;margin:0 0 10px;box-shadow:0 2px 8px rgba(0,0,0,.04)}
summary{cursor:pointer;padding:12px 2px;font-weight:600;font-size:16px}
pre.doc{white-space:pre-wrap;word-break:break-word;font:15px/1.75 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;margin:0 0 14px;color:#222}
.back{display:inline-block;margin:0 0 12px;font-size:14px}
</style>"""

JS = """<script>
(function(){
  function open(id){var d=document.getElementById(id);if(d&&!d.open)d.open=true;}
  function go(){if(location.hash)open(location.hash.slice(1));}
  Array.prototype.forEach.call(document.querySelectorAll('a[data-open]'),function(a){
    a.addEventListener('click',function(){open(this.getAttribute('data-open'));});
  });
  go();window.addEventListener('hashchange',go);
})();
</script>"""


def _esc(s):
    return html.escape(s, quote=False)


def _chapters(text):
    """返回 [(章节标题, 正文), ...] 与前言文本。"""
    heads = CHAPTER_RE.findall(text)
    parts = CHAPTER_RE.split(text)
    out = []
    for i, h in enumerate(heads):
        out.append((h.strip(), (parts[i + 1] if i + 1 < len(parts) else "").strip("\n")))
    return (parts[0].strip("\n") if parts else ""), out


def _group(title, key, text, toc, body):
    preface, chapters = _chapters(text)
    toc.append('<h3>%s</h3><ol>' % _esc(title))
    for i, (h, _) in enumerate(chapters, 1):
        cid = "%s%d" % (key, i)
        toc.append('<li><a href="#%s" data-open="%s">%s</a></li>' % (cid, cid, _esc(h)))
    toc.append('</ol>')
    body.append('<h2 id="grp-%s">%s</h2>' % (key, _esc(title)))
    if preface:
        body.append('<div class="card"><h3>文档前言</h3><pre class="doc">%s</pre></div>'
                    % _esc(preface))
    for i, (h, txt) in enumerate(chapters, 1):
        cid = "%s%d" % (key, i)
        body.append('<details id="%s"><summary>%s</summary>' % (cid, _esc(h)))
        body.append('<pre class="doc">%s</pre>' % _esc(txt))
        body.append('<a class="back" href="#mxHelpToc">返回目录</a></details>')
    return len(chapters)


def render_help_html():
    """生成完整的 /help 页面 HTML（utf-8 文本）。"""
    toc = ['<nav class="card" id="mxHelpToc" aria-label="功能说明目录"><h2>目录</h2>']
    body = []
    n1 = _group(WORKSHOP_TITLE, "w", WORKSHOP_HELP, toc, body)
    n2 = _group(READER_TITLE, "r", READER_HELP, toc, body)
    toc.append('</nav>')
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>功能说明</title>' + CSS + '</head><body><main>'
        '<h1>功能说明</h1>'
        '<p class="tip">电子书阅读器 3.0 全部功能模块的说明：主程序与转换界面，与电脑端 F1 帮助文档一致。</p>'
        '<p><a class="tohome" href="/">返回首页</a></p>'
        + "".join(toc) + "".join(body)
        + '</main>' + JS + '</body></html>'
    )


def chapter_titles():
    """供回归脚本核对：返回 (工坊章节数, 阅读器章节数, 全部标题列表)。"""
    _, a = _chapters(WORKSHOP_HELP)
    _, b = _chapters(READER_HELP)
    return len(a), len(b), [h for h, _ in a] + [h for h, _ in b]
