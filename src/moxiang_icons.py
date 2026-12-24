# -*- coding: utf-8 -*-
"""桌面端与网页端统一的按钮图标形状。

用户 2026-12-24 要求：低视力 / 视力健全用户看到的按钮不能只有文字，
要有通用、按语义统一的图标形状（打开=文件夹、书库=书本、编辑=笔、
剪切=剪刀等），桌面客户端与网页端对齐；**不动任何无障碍描述**。

做法：
· 同一份语义映射表供桌面 Win32 按钮与网页端共用；
· 网页端注入一段纯视觉脚本，给按钮插入 aria-hidden 的图标 span，
  不改按钮文字、aria-label、help_text、朗读文案，读屏名称计算会忽略
  aria-hidden 内容，无障碍描述完全不变；
· MutationObserver 覆盖动态生成的按钮（转换结果、书库操作等）。
"""
from __future__ import annotations

import re

# (语义关键词正则, 统一图标形状)。顺序靠前的优先，兜底用中性方块。
ICON_MAP = (
    (r"打开|浏览磁盘|选择文件|添加文件|上传文件", "📂"),
    (r"书库|收藏夹|书本", "📚"),
    (r"剪切", "✂"),
    (r"编辑|修改|重命名|改错", "✎"),
    (r"删除|移除|清空|移出|取消关机", "🗑"),
    (r"导出|下载|保存|另存|打包", "💾"),
    (r"关机", "⏻"),
    (r"全屏|放大|预览", "⛶"),
    (r"拍照|拍一张|相机|取景", "📷"),
    (r"相册|照片|图片|原图", "🖼️"),
    (r"PDF|文档|章节目录|目录", "📄"),
    (r"书页|阅读|已读|未读", "📖"),
    (r"书签", "🔖"),
    (r"查找|搜索|过滤|检索", "🔍"),
    (r"发送|上传|加入|追加", "📤"),
    (r"暂停", "⏸"),
    (r"开始|继续|转换|识别|批量", "▶"),
    (r"停止|取消|关闭|返回|上一层", "⏹"),
    (r"刷新|重试", "🔄"),
    (r"多选|全选|选择|勾选", "☑"),
    (r"上移|向上", "⬆"),
    (r"下移|向下", "⬇"),
    (r"字号|字体|设置|选项", "⚙"),
    (r"帮助|说明|关于", "❓"),
    (r"打赏|赞赏|收款码", "🎁"),
    (r"手机|连接|配对", "📱"),
    (r"二维码|证书|配置", "🔳"),
)
FALLBACK_ICON = "▪"


def icon_for(text):
    """按按钮文字 / aria-label / id 给出统一图标形状。"""
    t = str(text or "")
    for pattern, icon in ICON_MAP:
        if re.search(pattern, t):
            return icon
    return FALLBACK_ICON


def desktop_label(text, hint=""):
    """桌面 Win32 按钮文字：统一图标 + 原文案；无障碍名称由调用方单独保护。"""
    return icon_for(hint or text) + " " + str(text)


# 网页端注入：纯视觉，不触碰任何无障碍属性与文案。
WEB_ICONS_JS = r"""<script>
(function(){
  var MAP = __MAP__;
  var CSS = '.mx-ic{display:inline-block;min-width:1.5em;margin-right:.4em;'
          + 'text-align:center;font-style:normal;font-weight:400;'
          + 'font-family:"Segoe UI Emoji","Apple Color Emoji","Noto Color Emoji",sans-serif}';
  var SEL = 'button, a.btn, label.btn, .qbtn, .mx-help, .mxpvbtn, .origbtn, .primary';
  function pick(el){
    var t = (el.getAttribute('aria-label')||'') + ' ' + (el.textContent||'')
          + ' ' + (el.id||'');
    for (var i=0;i<MAP.length;i++){
      if (new RegExp(MAP[i][0]).test(t)) return MAP[i][1];
    }
    return '__FALLBACK__';
  }
  function apply(root){
    var list;
    try { list = (root||document).querySelectorAll(SEL); } catch(e){ return; }
    for (var i=0;i<list.length;i++){
      var el = list[i];
      if (!el || el.getAttribute('data-mx-ic')) continue;
      if (el.querySelector && el.querySelector('.mx-ic')) continue;
      var sp = document.createElement('span');
      sp.className = 'mx-ic'; sp.setAttribute('aria-hidden','true');
      sp.textContent = pick(el);
      try { el.insertBefore(sp, el.firstChild); } catch(e){ continue; }
      try { el.setAttribute('data-mx-ic','1'); } catch(e){}
    }
  }
  try {
    var st = document.createElement('style'); st.textContent = CSS;
    (document.head||document.body).appendChild(st);
  } catch(e){}
  try { apply(document); } catch(e){}
  try {
    if (window.MutationObserver){
      var mo = new MutationObserver(function(recs){
        for (var i=0;i<recs.length;i++){
          var ns = recs[i].addedNodes;
          for (var j=0;j<ns.length;j++){
            if (ns[j].nodeType===1) apply(ns[j]);
          }
        }
      });
      mo.observe(document.documentElement||document.body,
                 {childList:true, subtree:true});
    }
  } catch(e){}
})();
</script>
"""


def web_icons_script():
    """返回可直接插入 </body> 前的网页统一图标脚本。"""
    import json
    js_map = json.dumps([[p, i] for p, i in ICON_MAP], ensure_ascii=False)
    return (WEB_ICONS_JS.replace("__MAP__", js_map)
            .replace("__FALLBACK__", FALLBACK_ICON))


def inject(html):
    """把统一图标脚本插到 </body> 前；任何异常都原样返回，绝不弄坏页面。"""
    try:
        s = str(html or "")
        if "mx-ic" in s and "data-mx-ic" in s:
            return s
        script = web_icons_script()
        low = s.lower()
        i = low.rfind("</body>")
        return (s[:i] + script + s[i:]) if i >= 0 else (s + script)
    except Exception:
        return html
