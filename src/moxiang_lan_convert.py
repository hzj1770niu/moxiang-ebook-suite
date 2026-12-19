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

import hashlib
import json
import os
import queue
import re
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import moxiang_core as core
import moxiang_web_read as webread

DEFAULT_PORT = 8768
PORT_TRIES = 12
MAX_UPLOAD = 512 * 1024 * 1024        # 单文件上限 512MB（扫描 PDF 可能较大）

# 复用照片服务里的配对码 / 二维码 / 局域网 IP 实现，保持两端一致。
from moxiang_lan_server import (local_ipv4, make_code, qrcode_bmp,  # noqa: F401
                                safe_name, remote_shutdown, cancel_shutdown)

# 网页文件选择框 accept 串与服务端校验同源，新增格式只改 core.INPUT_EXTS。
_ACCEPT = ",".join(core.INPUT_EXTS + (".docx", ".wps"))
_ALLOWED = tuple(e.lower() for e in set(core.INPUT_EXTS) | {".docx", ".wps"})


# ---------------------------------------------------------------------------
# 网页
# ---------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>墨香 · 手机传文件转换</title>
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
.brread{flex:none;padding:7px 10px;border-radius:9px;border:1px solid #0b63c5;background:#eaf2fd;color:#0b63c5;font-size:13px;cursor:pointer}
.bracts{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0 4px}
.bracts .btn{flex:1;min-width:130px;margin:0;font-size:15px;padding:12px 6px}
#brDown{margin-top:8px}
#brDown .dl{font-size:15px;padding:12px}
.brhint{font-size:12px;color:#8a90a0;margin:10px 0 0}
.brhint.hide{display:none}
</style>
</head>
<body>
<h1>墨香 · 手机传文件转换</h1>
<p class="tip">从手机「文件」APP 选书上传，选好输出格式点转换，完成后点下载链接存回手机。全程不用装 APP。</p>
<div class="card">
  <label class="btn" for="pick">📂 __PICK_LABEL__</label>
  <input id="pick" type="file" accept="__ACCEPT__" __MULTIPLE__>
  <button class="btn ghost" id="clear">清空已上传</button>
  <button class="btn sec" id="brToggle">🖥️ 浏览电脑磁盘选书（只读）</button>
  <div class="browser single hide" id="browser">
    <div class="brbar">
      <button id="brUp" class="primary" aria-label="返回上一层文件夹">⬅ 上一层</button>
      <button id="brHome" aria-label="回到根目录">🖥 根目录</button>
      <button id="brRefresh" aria-label="刷新当前文件夹">🔄 刷新</button>
      <button id="brMode" aria-pressed="false" aria-label="切换单选或多选模式">☑ 多选</button>
    </div>
    <div class="brpath" id="brPath">正在加载…</div>
    <div class="brnav" id="brRoots"></div>
    <div class="brlist" id="brList"></div>
    <div class="bracts">
      <button class="btn sec" id="brPick">加入转换列表</button>
      <button class="btn ghost" id="brOnly">仅下载（不转换）</button>
      <button class="btn ghost" id="brZip">打包下载</button>
    </div>
    <div id="brDown" aria-live="polite"></div>
    <p class="brhint" id="brHint">只读浏览：不会修改、删除或重命名电脑里的任何文件。仅下载与打包下载只复制副本，退出软件后会自动丢弃，原文件保持不动。</p>
  </div>
  <div id="stat" aria-live="polite">准备就绪，请先选择文件。</div>
  <div id="list"></div>
</div>
<div class="card">
  <label class="lb" for="fmt">输出格式</label>
  <select id="fmt">__FMTS__</select>
  <div class="radio" __MERGE_HIDE__><input type="radio" name="mode" id="m_single" value="single" checked><label for="m_single">逐文件分别导出（每个文件各出一份）</label></div>
  <div class="radio __MERGE_HIDE__"><input type="radio" name="mode" id="m_merge" value="merge"><label for="m_merge">合并成一本导出（多文件按顺序合订）</label></div>
  <div class="radio" id="zipRow" __ZIP_ROW_HIDE__><input type="checkbox" id="zipAll" checked><label for="zipAll">打包成 ZIP 一次下载全部成品（多选逐文件时）</label></div>
  <button class="btn" id="go">开始转换</button>
  <button class="btn warn hide" id="stop">停止转换</button>
</div>
<div class="card">
  <div id="results"></div>
</div>
<div class="card" id="shutCard" __SHUT_HIDE__>
  <h2 style="font-size:17px;margin:0 0 4px">关闭电脑</h2>
  <p class="tip" style="margin:0 0 8px">确实不需要时，可从这里远程关掉这台电脑。点了以后有 60 秒缓冲，可在电脑上取消。</p>
  <button class="btn ghost" id="shutBtn">⏻ 关闭电脑（60 秒后）</button>
  <button class="btn ghost hide" id="shutCancel">取消关机</button>
  <div id="shutStat" aria-live="polite" style="font-size:14px;margin-top:8px"></div>
</div>
<div class="card">
  <p class="tip" style="margin:0">须与电脑在同一 WiFi；请用 Safari 或 Chrome 打开，勿用微信内置浏览器。转换在电脑上后台进行，可锁屏等待，完成后回到本页点下载。</p>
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
function say(s){stat.textContent=s;}
function esc(s){var d=document.createElement('div');d.textContent=s;return d.innerHTML;}
function render(){
  list.innerHTML='';
  if(!files.length){say('准备就绪，请先选择文件。');return;}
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
  if(SINGLE&&arr.length>1){say('一次只处理一个文件，已取第一个：'+arr[0].name);arr=arr.slice(0,1);}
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
        say('上传完成：成功 '+files.length+' 个，失败 '+failed+' 个。'+(failed?'可重新选择失败文件。':'选好格式点开始转换。'));
      }
    });
  });
});
document.getElementById('clear').addEventListener('click',function(){
  if(job&&!job.done){say('转换进行中，不能清空。');return;}
  api('/clear',{method:'POST'}).then(function(r){return r.json();}).then(function(){
    files=[];job=null;list.innerHTML='';results.innerHTML='';say('已清空。');
  });
});
// ---- 只读磁盘浏览器（正常文件管理器式：返回上一层 / 根目录 / 完整列表）----
var brBox=document.getElementById('browser'), brRoots=document.getElementById('brRoots'),
    brPath=document.getElementById('brPath'), brList=document.getElementById('brList'),
    brDown=document.getElementById('brDown'), brHint=document.getElementById('brHint'),
    brCur='', brParent='', brChecked={}, brSingle='', brMulti=false;
function brChrome(isRoot){
  brRoots.classList.toggle('hide',!isRoot);
  brHint.classList.toggle('hide',!isRoot);
}
function brClearSel(){
  brChecked={};brSingle='';
  brList.querySelectorAll('.brrow.sel').forEach(function(r){r.classList.remove('sel');});
  brList.querySelectorAll('input[type=checkbox]').forEach(function(c){c.checked=false;});
}
function selectedPaths(){
  return brMulti?Object.keys(brChecked):(brSingle?[brSingle]:[]);
}
function brSelect(row,cb,p){
  if(brMulti){
    if(brChecked[p])delete brChecked[p];else brChecked[p]=1;
    row.classList.toggle('sel',!!brChecked[p]);
    if(cb)cb.checked=!!brChecked[p];
  }else{
    brSingle=p;
    brList.querySelectorAll('.brrow.sel').forEach(function(r){r.classList.remove('sel');});
    row.classList.add('sel');
  }
}
document.getElementById('brToggle').addEventListener('click',function(){
  brBox.classList.toggle('hide');
  if(!brBox.classList.contains('hide')&&!brCur)loadRoots();
});
function loadRoots(){
  brCur='';brParent='';brClearSel();brDown.innerHTML='';brChrome(true);
  brPath.textContent='根目录 · 选择磁盘或常用文件夹';
  brList.innerHTML='';
  say('正在读取磁盘列表，请稍候…');
  api('/browse_roots').then(function(r){return r.json();}).then(function(j){
    brRoots.innerHTML='';
    (j.roots||[]).forEach(function(rt){
      var b=document.createElement('button');b.textContent=rt.name;b.dataset.p=rt.path;
      b.addEventListener('click',function(){browse(rt.path);});brRoots.appendChild(b);
    });
    say('已进入根目录，共 '+(j.roots||[]).length+' 个磁盘或常用文件夹。');
  }).catch(function(){brPath.textContent='加载磁盘列表失败。';say('加载磁盘列表失败。');});
}
function browse(path){
  brChrome(false);
  brPath.textContent='正在读取目录…';
  say('正在读取目录，请稍候…');
  api('/browse?p='+encodeURIComponent(path)).then(function(r){return r.json();}).then(function(j){
    if(!j.ok){brPath.textContent=j.error||'读取失败';say('读取失败：'+(j.error||'未知错误'));return;}
    brCur=j.path;brParent=j.parent||'';brClearSel();brDown.innerHTML='';
    brPath.textContent=j.path;
    say('已进入目录 '+j.path+'，共 '+((j.dirs||[]).length)+' 个子目录、'+((j.files||[]).length)+' 个文件。');
    brList.innerHTML='';
    (j.dirs||[]).forEach(function(d){
      var row=document.createElement('div');row.className='brrow';
      var ico=document.createElement('span');ico.className='brico';ico.textContent='📁';
      var nm=document.createElement('span');nm.className='brname dir';nm.textContent=d.name;
      nm.setAttribute('aria-label','打开文件夹 '+d.name);
      nm.addEventListener('click',function(){browse(d.path);});
      row.appendChild(ico);row.appendChild(nm);brList.appendChild(row);
    });
    (j.files||[]).forEach(function(f){
      var row=document.createElement('div');row.className='brrow';
      var cb=document.createElement('input');cb.type='checkbox';
      cb.setAttribute('aria-label','选择 '+f.name);
      cb.addEventListener('change',function(){
        if(cb.checked){brChecked[f.path]=1;row.classList.add('sel');}
        else{delete brChecked[f.path];row.classList.remove('sel');}
      });
      var ico=document.createElement('span');ico.className='brico';ico.textContent=f.kind==='book'?'📖':'📄';
      var nm=document.createElement('span');nm.className='brname';nm.textContent=f.name;
      nm.setAttribute('aria-label','选中文件 '+f.name);
      nm.addEventListener('click',function(){brSelect(row,cb,f.path);});
      var sz=document.createElement('span');sz.className='brsize';sz.textContent=(f.size/1048576).toFixed(1)+'MB';
      row.appendChild(cb);row.appendChild(ico);row.appendChild(nm);row.appendChild(sz);
      if(f.kind==='book'){
        var rd=document.createElement('button');rd.className='brread';rd.textContent='在手机上阅读';
        rd.setAttribute('aria-label','在手机上阅读 '+f.name);
        rd.addEventListener('click',function(){
          say('正在打开 '+f.name+'，识别出的文字会逐步显示…');
          location.href='/read?p='+encodeURIComponent(f.path)+'&k='+encodeURIComponent(CODE);
        });
        row.appendChild(rd);
      }
      brList.appendChild(row);
    });
    if(!(j.dirs||[]).length&&!(j.files||[]).length){
      var e=document.createElement('div');e.className='brpath';e.textContent='（此文件夹是空的）';brList.appendChild(e);
    }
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
  var b=document.getElementById('brMode');
  b.textContent=brMulti?'☑ 多选':'☐ 单选';
  b.setAttribute('aria-pressed',brMulti?'true':'false');
  b.setAttribute('aria-label',brMulti?'当前多选模式，点此切换到单选模式':'当前单选模式，点此切换到多选模式');
  say(brMulti?'已切换到多选模式，可勾选多个文件，再点下方的操作按钮。':'已切换到单选模式，点文件名选中一个文件。');
});
function showDownloads(items,zip){
  brDown.innerHTML='';job=null;results.innerHTML='';
  var h=document.createElement('div');h.className='brpath';
  h.textContent=(zip?'打包下载':'仅下载')+'（源文件副本，未转换）：共 '+items.length+' 项，退出软件后自动丢弃，原文件不动。';
  brDown.appendChild(h);
  items.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');
    a.href='/download?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);
    a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name+'（'+(r.size/1048576).toFixed(1)+'MB）';
    brDown.appendChild(a);
  });
  say((zip?'打包下载':'仅下载')+'已准备好 '+items.length+' 个源文件，没有做转换，点链接即可存回手机。');
}
function doDownload(zip){
  var paths=selectedPaths();
  if(!paths.length){say('请先选择文件，再点'+(zip?'打包下载':'仅下载（不转换）')+'。');return;}
  if(zip&&paths.length<2){say('打包下载需要至少两个文件，请切到多选模式勾选多个，或改用仅下载。');return;}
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
    say('已从电脑复制 '+files.length+' 本书到转换区（原文件未改动），选好格式点开始转换。');
    brBox.classList.add('hide');
  }).catch(function(e){say('导入失败：'+e);});
});
function mode(){return document.querySelector('input[name=mode]:checked').value;}
go.addEventListener('click',function(){
  var sel=selected();
  if(!sel.length){say('请先勾选要转换的文件。');return;}
  if(sel.length<2&&mode()==='merge'){say('合并至少需要 2 个文件，请改选「逐文件分别导出」或再加文件。');return;}
  go.disabled=true;stop.classList.remove('hide');results.innerHTML='';
  api('/convert',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({fmt:fmt.value,mode:mode(),files:sel,zip:document.getElementById('zipAll').checked})})
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('启动失败：'+(j.error||'未知错误'));go.disabled=false;stop.classList.add('hide');return;}
      job={id:j.id,done:false};poll();
    }).catch(function(e){say('启动失败：'+e);go.disabled=false;stop.classList.add('hide');});
});
stop.addEventListener('click',function(){
  if(!job)return;
  api('/stop',{method:'POST'}).then(function(r){return r.json();}).then(function(){poll();});
});
function poll(){
  if(!job)return;
  api('/status?job='+encodeURIComponent(job.id)).then(function(r){return r.json();}).then(function(s){
    if(s.error){say(s.error);return;}
    say(s.state==='running'?('正在转换：'+(s.msg||'')+' '+Math.round((s.ratio||0)*100)+'%'):
        (s.state==='done'?'转换完成。':s.state==='stopped'?'已停止。':'失败：'+(s.msg||'')));
    job.done=(s.state!=='running'&&s.state!=='pending');
    if(job.done){go.disabled=false;stop.classList.add('hide');showResults(s.results||[]);}
    else setTimeout(poll,900);
  }).catch(function(){setTimeout(poll,1500);});
}
function showResults(rs){
  results.innerHTML='';
  if(!rs.length){say('转换结束，但没有生成文件。');return;}
  rs.forEach(function(r){
    var a=document.createElement('a');a.className='dl'+(r.zip?' zip':'');a.href='/download?k='+encodeURIComponent(CODE)+'&f='+encodeURIComponent(r.token);
    a.setAttribute('download',r.name);a.textContent=(r.zip?'📦 打包下载 ':'⬇ 下载 ')+r.name+'（'+(r.size/1048576).toFixed(1)+'MB）';
    results.appendChild(a);
  });
}
fetch('/ping?k='+encodeURIComponent(CODE)).then(function(r){return r.json();}).then(function(j){
  if(!j.ok)say('配对码不正确，请重新从电脑复制地址或扫码。');
});
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 手机网页「直接打开电脑里的书」：只读、边识别边显示、插图原位
# ---------------------------------------------------------------------------
READ_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>墨香 · 手机阅读电脑里的书</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:16px 14px 60px;font:18px/1.9 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;background:#f7f7f5;color:#1b1b1f}
h1{font-size:20px;margin:0 0 8px;word-break:break-all}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
.bar button,.bar a{flex:1;min-width:110px;padding:12px;border-radius:10px;border:1px solid #c9ced8;background:#fff;color:#0b63c5;font-size:16px;text-align:center;text-decoration:none;cursor:pointer}
.bar button:disabled{opacity:.45}
#stat{font-size:15px;color:#0b63c5;white-space:pre-wrap;margin:8px 0;padding:10px;border-radius:10px;background:#eaf2fd}
#count{font-size:14px;color:#5c6270;margin:0 0 8px}
#body{background:#fff;border-radius:14px;padding:18px 16px;box-shadow:0 2px 10px rgba(0,0,0,.06);min-height:200px}
#body p{margin:0 0 14px;white-space:pre-wrap;word-break:break-word}
#body img{display:block;max-width:100%;height:auto;margin:14px auto;border-radius:8px}
.tip{font-size:14px;color:#5c6270}
</style>
</head>
<body>
<h1 id="title">正在打开…</h1>
<div class="bar">
  <a id="back">← 返回电脑文件浏览</a>
  <button id="stop">停止阅读</button>
  <button id="reload">重新载入</button>
</div>
<div id="stat" aria-live="polite">正在准备…</div>
<div id="count">已显示 0 段文字、0 张插图。</div>
<div id="body" role="document" aria-label="正文"></div>
<p class="tip">只读阅读：不会修改、删除或重命名电脑里的任何文件。扫描版 PDF 在电脑上边识别边显示，前面识别好的文字先出现；插图按原位置显示。</p>
<script>
var CODE="__CODE__", JID="", NEXT=0, TIMER=null, LAST="", CURP=null, IMGS=0, PARAS=0, BASE=location.pathname.replace(/\/[^\/]*$/,'/');
var STS='/read_status?j=', IMG='/read_img?j=', START='/read_start', STOP='/read_stop';
function api(path,opt){return fetch(path+(path.indexOf('?')<0?'?':'&')+'k='+encodeURIComponent(CODE),opt);}
function qs(n){var m=new RegExp('[?&]'+n+'=([^&]*)').exec(location.search);return m?decodeURIComponent(m[1].replace(/\+/g,' ')):'';}
function say(s){if(s===LAST)return;LAST=s;document.getElementById('stat').textContent=s;}
function count(){document.getElementById('count').textContent='已显示 '+PARAS+' 段文字、'+IMGS+' 张插图。';}
function addText(s){
  var body=document.getElementById('body'), parts=String(s).split('\n');
  for(var i=0;i<parts.length;i++){
    if(parts[i]){if(!CURP){CURP=document.createElement('p');body.appendChild(CURP);PARAS++;}CURP.appendChild(document.createTextNode(parts[i]));}
    if(i<parts.length-1)CURP=null;
  }
  if(s.charAt(s.length-1)==='\n')CURP=null;
}
function addImg(b){
  var im=document.createElement('img');
  im.src=IMG+JID+'&n='+b.n+'&k='+encodeURIComponent(CODE);
  im.alt=b.alt||'插图';im.loading='lazy';
  document.getElementById('body').appendChild(im);IMGS++;CURP=null;
}
function render(j){
  (j.blocks||[]).forEach(function(b){if(b.t==='img')addImg(b);else addText(b.s||'');});
  NEXT=j.next||NEXT;count();
  var s=j.msg||'';
  if(j.state==='running'){
    say('正在打开识别…'+(j.pages?('第 '+j.page+'/'+j.pages+' 页'):'')+(s?'：'+s:''));
    TIMER=setTimeout(poll,900);
  }else{
    say((j.state==='done'?(s||'阅读完成。'):j.state==='stopped'?'已停止。':j.state==='error'?'读取失败。':'正在准备…'));
    document.getElementById('stop').disabled=true;
  }
}
function poll(){
  api(STS+encodeURIComponent(JID)+'&from='+NEXT).then(function(r){return r.json();}).then(function(j){
    if(j.error){say('出错：'+j.error);return;}render(j);
  }).catch(function(){TIMER=setTimeout(poll,1500);});
}
function begin(){
  var p=qs('p');
  if(!p){say('没有指定要打开的文件，请返回浏览页重新选择。');return;}
  document.getElementById('title').textContent=p.split(/[\\\/]/).pop();
  say('正在打开并识别，请稍候…');
  api(START,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({p:p})})
    .then(function(r){return r.json();}).then(function(j){
      if(!j.ok){say('启动失败：'+(j.error||'未知错误'));return;}
      JID=j.id;poll();
    }).catch(function(e){say('启动失败：'+e);});
}
document.getElementById('back').href=BASE+'?k='+encodeURIComponent(CODE);
document.getElementById('stop').addEventListener('click',function(){
  if(!JID)return;
  api(STOP,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({j:JID})}).then(function(){say('正在停止…');});
});
document.getElementById('reload').addEventListener('click',function(){location.reload();});
begin();
</script>
</body>
</html>
"""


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
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, status=200):
        self._send(json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8", status)

    def _html(self, text, status=200):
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
                                 "📂 从文件 APP 选择一个文件" if single
                                 else "📂 从文件 APP 选择（可多选）")
                        .replace("__MULTIPLE__", "" if single else "multiple")
                        .replace("__MERGE_HIDE__", "hide" if single else "")
                        .replace("__ZIP_ROW_HIDE__", "hide" if single else "")
                        .replace("__SHUT_HIDE__", "")   # 关机入口两种模式都显示
                        .replace("__SINGLE__", "true" if single else "false"))
            self._html(page)
            return
        if u.path == "/read":
            if not self._ok(q):
                self._html("<!doctype html><meta charset=utf-8><p>配对码不正确，请重新从电脑复制地址或扫码。</p>", 403)
                return
            self._html(READ_PAGE.replace("__CODE__", self.server.lan_code))
            return
        if u.path == "/read_status":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.read_status(q.get("j", [""])[0],
                                                   q.get("from", ["0"])[0]))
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
        if u.path == "/ping":
            self._json({"ok": self._ok(q)})
            return
        if u.path == "/status":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self._json(self.server.svc.status(q.get("job", [""])[0]))
            return
        if u.path == "/download":
            if not self._ok(q):
                self._json({"error": "配对码不正确"}, 403)
                return
            self.server.svc.download(self, q.get("f", [""])[0])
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
        self._json({"error": "Not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._ok(q):
            self._json({"error": "配对码不正确，请重新复制地址"}, 403)
            return
        svc = self.server.svc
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
            svc.clear()
            self._json({"ok": True})
            return
        if u.path == "/read_start":
            raw, _n = self._body(1024 * 1024)
            if raw is None:
                self._json({"error": "请求无效"}, 400)
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                p = str(req.get("p") or "")
            except Exception:
                self._json({"error": "请求格式错误"}, 400)
                return
            jid, err = svc.start_read(p)
            self._json({"ok": bool(jid), "id": jid, "error": err or None},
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


def esc_html(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# ---------------------------------------------------------------------------
# 只读磁盘浏览（严格只读：只列目录、只复制副本，绝不删/改/写用户磁盘）
# ---------------------------------------------------------------------------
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
        dirs.sort(key=lambda x: x["name"].lower())
        files.sort(key=lambda x: x["name"].lower())
        return {"path": str(p), "parent": parent, "dirs": dirs, "files": files}
    except Exception:
        return None


class LanConvertService:
    """局域网手机传文件转换服务（后台线程 + 单worker转换 + 主线程无关）。"""

    def __init__(self, folder, notify=None, port=DEFAULT_PORT, code=None,
                 single_file=False, gpu_getter=None):
        self.folder = Path(folder)
        self.single_file = bool(single_file)
        # GPU 开关动态读取：用户在设置里改「GPU 加速」后，手机转换下次即生效，
        # 不用重启服务。getter 从程序当前 settings 读，兼容设置整体替换的阅读器。
        self.gpu_getter = gpu_getter if callable(gpu_getter) else (lambda: False)
        self.notify = notify
        self.port = int(port or DEFAULT_PORT)
        self.code = code or make_code()
        self._httpd = None
        self._thread = None
        self._lock = threading.RLock()
        self._uploads = {}          # token -> {name, path}
        self._tokens = {}           # 下载令牌 -> 结果路径
        self._jobs = {}             # job id -> 状态 dict
        self.read_hub = webread.SessionHub()  # 手机网页直接阅读的流式会话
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
                    stem = re.sub(r'[^\w\u4e00-\u9fff.-]', "_", src.stem)[:60] or "文件"
                    dest = self.uploads / (stem + ext)
                    k = 1
                    while dest.exists():
                        dest = self.uploads / ("%s_%d%s" % (stem, k, ext))
                        k += 1
                    shutil.copy2(str(src), str(dest))   # 只读源 → 写中转副本
                    token = secrets.token_hex(12)
                    realname = dest.name
                    self._uploads[token] = {"name": realname, "path": str(dest)}
                    items.append({"token": token, "name": realname,
                                  "size": dest.stat().st_size,
                                  "origin": src.name})
                except Exception:
                    continue
        return items

    def download(self, handler, token):
        with self._lock:
            path = self._tokens.get(token)
        if not path or not Path(path).is_file():
            handler._json({"error": "下载链接已失效，请重新转换"}, 404)
            return
        p = Path(path)
        try:
            n = p.stat().st_size
            name = p.name
            # RFC5987 filename*，兼容中文名；同时给 ascii 回退名。
            from urllib.parse import quote as _quote
            fallback = re.sub(r"[^\x20-\x7e]", "_", name) or "download"
            disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
                fallback.replace('"', "_"), _quote(name))
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Content-Length", str(n))
            handler.send_header("Content-Disposition", disp)
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            with open(p, "rb") as f:
                while True:
                    c = f.read(1024 * 256)
                    if not c:
                        break
                    handler.wfile.write(c)
        except Exception:
            pass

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
            except Exception:
                pass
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
            self._tokens.clear()
            # 保留历史 job 状态但不再指向有效文件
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
                               "paths": paths, "want_zip": want_zip}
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
                j["ratio"] = max(0.0, min(1.0, float(ratio or 0)))

    def _run(self, jid):
        with self._lock:
            j = self._jobs[jid]
            fmt, mode, paths = j["fmt"], j["mode"], list(j["paths"])
            j["state"] = "running"
        merge_tmp = None
        try:
            self.results.mkdir(parents=True, exist_ok=True)
            out = []
            if mode == "single":
                total = len(paths)
                for i, src in enumerate(paths):
                    if self._stop.is_set():
                        break
                    self._progress(jid, "正在转换第 %d/%d 个" % (i + 1, total),
                                   i / max(1, total))
                    def cb(msg, ratio, _st=None, i=i):
                        self._progress(jid, "第 %d/%d：%s" % (i + 1, total, msg),
                                       (i + max(0, float(ratio or 0))) / max(1, total))
                    res = core.convert(src, self.results, fmt, progress=cb,
                                       pause_ctrl=_StopCtrl(self._stop),
                                       use_dml=bool(self.gpu_getter()))
                    if res.output and Path(res.output).is_file():
                        out.append(res.output)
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
                                       use_dml=bool(self.gpu_getter()))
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
                                       use_dml=bool(self.gpu_getter()))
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
                                      pause_ctrl=_StopCtrl(self._stop))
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
                j["state"] = "stopped" if self._stop.is_set() else "done"
                j["msg"] = "已停止" if self._stop.is_set() else "完成"
                j["ratio"] = 1.0
        except Exception as e:
            with self._lock:
                j = self._jobs[jid]
                j["state"] = "error"
                j["msg"] = str(e)[:200] or traceback.format_exc().splitlines()[-1][:200]
        finally:
            # 合并用的中间 TXT 不留垃圾；逐份转换结果已在 results 里。
            if merge_tmp is not None and merge_tmp.exists():
                try:
                    import shutil
                    shutil.rmtree(merge_tmp, ignore_errors=True)
                except Exception:
                    pass
            if self.notify:
                try:
                    self.notify()
                except Exception:
                    pass

    def status(self, jid):
        with self._lock:
            j = self._jobs.get(str(jid) or self._cur)
            if j is None:
                return {"state": "none", "msg": "", "ratio": 0, "results": []}
            return {"state": j["state"], "msg": j["msg"], "ratio": j["ratio"],
                    "results": j["results"]}

    # ---- 手机网页直接打开电脑里的书（只读、边识别边显示、含插图） ----
    def start_read(self, path):
        """只读打开：只读取源文件，绝不写/删/改用户磁盘。"""
        try:
            p = Path(str(path or ""))
            if not p.is_file():
                return None, "文件不存在或不是文件"
            if p.suffix.lower() not in _ALLOWED:
                return None, "暂不支持在网页上阅读这个格式"
            use_dml = bool(self.gpu_getter())
        except Exception as e:
            return None, "无法打开文件：%s" % str(e)[:100]
        return self.read_hub.start(str(p), use_dml=use_dml)

    def read_status(self, jid, from_idx):
        s = self.read_hub.get(jid)
        if s is None:
            return {"error": "阅读会话不存在或已结束，请返回浏览页重新打开"}
        try:
            frm = int(from_idx)
        except Exception:
            frm = 0
        return s.status(frm)

    def read_image(self, jid, n):
        s = self.read_hub.get(jid)
        if s is None:
            return None, ""
        return s.image(n)

    def stop_read(self, jid):
        return self.read_hub.stop(jid)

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


class _StopCtrl:
    """把 threading.Event 适配成内核 pause_ctrl（只实现 check()）。"""

    def __init__(self, event):
        self._event = event

    def check(self):
        return not self._event.is_set()
