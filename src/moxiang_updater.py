# -*- coding: utf-8 -*-
"""墨香系列软件 —— 通用在线更新模块（转换工坊 / 阅读器共用）。

设计要点：
1. 版本清单与更新日志走 jsDelivr CDN，国内无梯子也能直连读取；
   多个 CDN / 镜像自动回退，任一可用即可完成检查。
2. 安装包下载走 GitHub Release + 多个国内可直连的转发镜像，
   支持断点续传、逐块进度回调、SHA256 校验。
3. 默认只下载「补丁包」（仅程序代码，约几百 KB）：下载后校验每个文件的
   SHA256，备份原文件再逐个替换，失败自动回滚；完整安装包只作为兜底。
4. 「下载完整包」按钮直接打开发布页，由用户自己点下载，防止补丁失败后
   无法恢复；补丁失败也会提示走这条路。
5. 更新对话框全部使用 Win32 原生控件，键盘全程可操作，
   焦点与状态变化主动通知读屏软件（NVDA / 争渡 / 讲述人等）。

本模块不依赖任何第三方包，只使用标准库 + pywin32 + ctypes。
"""
from __future__ import annotations

import os
import ssl
import json
import time
import ctypes
import hashlib
import tempfile
import threading
import urllib.request
import urllib.error
from ctypes import wintypes

import win32gui
import win32con
import win32api

# ---------------------------------------------------------------- 仓库配置
# 3.0 合并版：阅读器与转换工坊合为一个应用，日后只维护这一个更新入口。
# 两个界面的「检查更新」「启动时自动检查」都指向 APP_ID，只下载一份安装包/补丁。
APP_ID = "suite"
APP_NAME = "电子书阅读器"
APP_VERSION = "3.6.1"

REPO = "hzj1770niu/moxiang-ebook-suite"
REPO_URL = "https://github.com/" + REPO
RELEASES_URL = REPO_URL + "/releases"
MANIFEST_PATH = "update/manifest.json"
CHANGELOG_URL = REPO_URL + "/blob/main/CHANGELOG.md"

# 清单源：全部并发询问，取「版本最新」的那一份，绝不因为某个 CDN 缓存旧版
# 就把旧清单当成最新。
#
# 背景（真实踩过的坑）：
#   · jsDelivr 的 @main 缓存头是 max-age=604800（7 天）/ s-maxage=43200（12 小时），
#     而且实测给 URL 加 ?t=时间戳 完全无效——带参数与不带参数返回的 Age/ETag
#     一模一样，CDN 直接按路径命中旧对象。
#   · raw.githubusercontent.com 在国内会 SSL 握手中断（UNEXPECTED_EOF）。
#   · api.github.com 未认证限流 60 次/小时，多人共用出口 IP 很容易耗尽。
# 因此旧实现「按顺序取第一个成功源」会长期返回旧清单：只要先命中一个带旧缓存
# 的 CDN，用户就一直刷不到新版本。现在改为并发全部源 + 比较版本号取最新，
# 任何一个源是实时的就能拿到最新版。
_MANIFEST_TEMPLATES = (
    "https://api.github.com/repos/{repo}/contents/{path}?ref=main",
    "https://gh-proxy.com/https://raw.githubusercontent.com/{repo}/main/{path}",
    "https://ghfast.top/https://raw.githubusercontent.com/{repo}/main/{path}",
    "https://raw.githubusercontent.com/{repo}/main/{path}",
    "https://fastly.jsdelivr.net/gh/{repo}@main/{path}",
    "https://testingcf.jsdelivr.net/gh/{repo}@main/{path}",
    "https://cdn.jsdelivr.net/gh/{repo}@main/{path}",
    "https://gcore.jsdelivr.net/gh/{repo}@main/{path}",
)

# 并发询问清单源时单个源的超时（秒）。太大则整体等待久，太小容易误杀可用源。
_MANIFEST_TIMEOUT = 8
# 拿到第一份清单后，再等这么多秒收集其余来源，好挑出最新的一份。
# 实测可用源 0.6~2 秒返回，2.5 秒足够；卡死的镜像不会拖慢检查。
_MANIFEST_GRACE = 2.5
# 并发线程数：与源数量一致，保证一个慢源不拖累其它源。
_MANIFEST_WORKERS = len(_MANIFEST_TEMPLATES)

# 安装包下载镜像前缀（空串表示 GitHub 官方直连）。
# mirror.ghproxy.com 已停止服务，每次都要白等一个连接超时，已移除。
_MIRROR_PREFIXES = (
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "https://ghfast.top/",
    "",
)

_TIMEOUT = 12
_READ_TIMEOUT = 4          # 下载连接与读取超时：镜像卡住时尽快断开重连
_SAME_SOURCE_TRIES = 2     # 同一来源续传重试次数（长连接被挂死时重连常常能取完）
_CHUNK = 64 * 1024
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MoxiangUpdater/1.0"


def _ssl_ctx():
    ctx = ssl.create_default_context()
    # 部分国内网络对 TLS 校验有中间设备，降级校验以保证可达；
    # 下载内容另有 SHA256 校验，不依赖 TLS 保证完整性。
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _http_open(url, timeout=_TIMEOUT, headers=None, no_proxy=False):
    h = {"User-Agent": _UA, "Accept": "*/*", "Cache-Control": "no-cache"}
    if headers:
        h.update(headers)
    if no_proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=_ssl_ctx()),
        )
    else:
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=_ssl_ctx()),
        )
    req = urllib.request.Request(url, headers=h)
    return opener.open(req, timeout=timeout)


def _parse_ver(v):
    try:
        return tuple(int(x) for x in str(v).strip().split("."))
    except Exception:
        return (0,)


def is_newer(latest, current):
    return _parse_ver(latest) > _parse_ver(current)


# ---------------------------------------------------------------- 版本清单
def _manifest_rank(m, url=""):
    """给清单打「新鲜度」分值，用于在多个来源之间挑最新的一份。

    比较依据依次是：
      0. 是否含 apps.suite（3.0 合并版之后的新结构）——旧结构清单即使
         被 CDN 缓存成较新的日期，也不能盖过新结构清单；
      1. 清单 updated 日期（YYYY-MM-DD，字典序即可比较）；
      2. 各应用 latest_release.version 里最高的一个（整数元组）；
      3. 来源可信度：GitHub API 与转发镜像是实时源，排在 jsDelivr 这类
         会缓存的 CDN 之前——版本相同的时候优先用实时源的结果。
    """
    has_suite = 1 if "suite" in (m.get("apps") or {}) else 0
    best_ver = (0,)
    try:
        for app in (m.get("apps") or {}).values():
            v = _parse_ver(((app or {}).get("latest_release") or {}).get("version", "0"))
            if v > best_ver:
                best_ver = v
    except Exception:
        pass
    # 实时源得 1 分，CDN 得 0 分
    live = 1 if ("api.github.com" in url or "gh-proxy" in url
                 or "ghfast" in url or "raw.githubusercontent" in url) else 0
    return (has_suite, str(m.get("updated") or ""), best_ver, live)


def _fetch_manifest_one(url, timeout):
    """从单个来源取清单，返回 dict；失败抛异常。"""
    import base64
    # 时间戳参数对 jsDelivr 无效（实测 Age/ETag 不变），但对部分转发镜像和
    # GitHub API 的中间缓存有效，保留无害。
    sep = "&" if "?" in url else "?"
    candidate = url + sep + "t=" + str(int(time.time()))
    r = _http_open(candidate, timeout=timeout,
                   headers={"Accept": "application/json",
                            "Cache-Control": "no-cache, no-store",
                            "Pragma": "no-cache"})
    try:
        raw = r.read().decode("utf-8-sig", "replace")
    finally:
        try:
            r.close()
        except Exception:
            pass
    data = json.loads(raw)
    if isinstance(data, dict) and data.get("apps"):
        return data
    # GitHub contents API 返回 base64
    if isinstance(data, dict) and data.get("content"):
        data = json.loads(base64.b64decode(data["content"])
                          .decode("utf-8-sig", "replace"))
        if data.get("apps"):
            return data
    raise RuntimeError("内容不是有效清单")


def fetch_manifest(timeout=_MANIFEST_TIMEOUT):
    """并发询问所有更新源，返回 (最新的一份 manifest_dict, 来源 URL)。

    关键点：不是「取第一个成功的源」，而是把成功的结果全部收集起来，
    按 updated 日期与版本号挑最新的一份。这样只要有任意一个源是实时的
    （GitHub API / 转发镜像），用户就一定能刷到最新版本，不会被某个
    缓存了旧清单的 CDN 卡住。
    """
    urls = [tpl.format(repo=REPO, path=MANIFEST_PATH)
            for tpl in _MANIFEST_TEMPLATES]
    errors = []
    results = []
    lock = threading.Lock()

    def work(url):
        try:
            data = _fetch_manifest_one(url, timeout)
        except Exception as e:
            with lock:
                errors.append(url + " -> " + str(e)[:80])
            return
        with lock:
            results.append((data, url))

    threads = [threading.Thread(target=work, args=(u,), daemon=True)
               for u in urls]
    for t in threads:
        t.start()

    # 两段式等待，兼顾「快」与「全」：
    #   第一段：等到有任意一个源返回结果（最多 timeout+1 秒）；
    #   第二段：拿到第一份后再留 _MANIFEST_GRACE 秒收集其余源，
    #           到点就用已拿到的挑最新——卡住的镜像不会拖慢整次检查。
    hard_deadline = time.monotonic() + timeout + 1
    while not results and time.monotonic() < hard_deadline:
        time.sleep(0.05)
    if results:
        grace_deadline = time.monotonic() + _MANIFEST_GRACE
        live_marks = ("api.github.com", "gh-proxy", "ghfast",
                      "raw.githubusercontent")
        while True:
            now = time.monotonic()
            if all(not t.is_alive() for t in threads):
                break
            # 3.1/3.2 客户端曾出现「检查更新到 100% 说已是最新版 3.1」：
            # jsDelivr 的 @main 缓存了几小时前的旧结构清单，而实时源慢于
            # 2.5 秒宽限期。只要当前最佳清单来自 CDN 且实时源还没回来，
            # 就继续等到硬截止，不让旧缓存抢先胜出。
            try:
                best = max(results, key=lambda x: _manifest_rank(x[0], x[1]))
                best_live = any(k in best[1] for k in live_marks)
                await_live = any(t.is_alive() and any(k in u for k in live_marks)
                                 for t, u in zip(threads, urls))
            except Exception:
                best_live, await_live = True, False
            limit = hard_deadline if (await_live and not best_live) \
                else grace_deadline
            if now >= limit:
                break
            time.sleep(0.05)

    if not results:
        raise RuntimeError("所有更新源均不可用：\n" + "\n".join(errors))
    # 最新鲜的一份胜出；版本相同时优先实时源（GitHub API / 转发镜像）。
    results.sort(key=lambda x: _manifest_rank(x[0], x[1]), reverse=True)
    return results[0]


def app_release(manifest, app_id):
    """返回该应用最新发布条目 dict，找不到返回 None。

    3.0 合并版统一用 "suite"；若线上清单还是旧结构（只有 reader / converter），
    回退到旧阅读器条目，保证「检查更新」仍能正常给出「已是最新版本」，
    不会弹「清单中未找到本软件的发布信息」。
    """
    try:
        apps = manifest["apps"]
        if app_id in apps:
            return apps[app_id].get("latest_release")
        if app_id == APP_ID:
            for old in ("reader", "converter"):
                if old in apps:
                    return apps[old].get("latest_release")
    except Exception:
        pass
    return None


def collect_notes(manifest, app_id, current_ver):
    """汇集当前版本之后所有版本的更新日志（从新到旧）。"""
    try:
        releases = manifest["apps"][app_id].get("releases", [])
    except Exception:
        return []
    cur = _parse_ver(current_ver)
    out = []
    for r in releases:
        if _parse_ver(r.get("version", "0")) > cur:
            out.append(r)
    return out


def format_notes(releases, limit=12):
    """把更新日志格式化为纯文本，供只读编辑框与读屏朗读。"""
    if not releases:
        return "暂无更新日志。"
    lines = []
    for r in releases[:limit]:
        lines.append("版本 %s（%s）" % (r.get("version", "?"),
                                      r.get("date", "")))
        for n in r.get("notes", []) or []:
            lines.append("  · " + str(n))
        lines.append("")
    return "\r\n".join(lines).strip()


def installable_release(rel, current_ver):
    """判断「确实能下载安装」的新版本；准备中的版本一律不算。

    清单会先把下一版写成 pending: true（版本号已定、安装包还没上传），
    旧逻辑 check_latest 只比版本号大小，于是明明没有版本更新也会弹
    「发现新版本」窗口并播报，对开启自动检查的用户造成打扰。
    自动检查必须靠这里保持静默：pending、没有下载地址、没有包大小
    都视为「暂无可用更新」；断网/清单异常同理不会弹窗。
    """
    if not isinstance(rel, dict):
        return False
    latest = rel.get("version", "")
    if not latest or not is_newer(latest, current_ver):
        return False
    if rel.get("pending"):
        return False
    if not ((rel.get("url") or "").strip() or rel.get("mirrors")):
        return False
    try:
        if int(rel.get("size") or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    return True


def check_latest(app_id, current_ver, timeout=_TIMEOUT):
    """静默检查更新（启动时自动检查用）。

    返回 {"release", "notes", "latest"}；只有确实有可下载安装的新版本才返回，
    清单里 pending / 无包 / 已是最新 / 没有本软件时一律返回 None，
    保证开启自动检查也不会在无版本更新时打扰用户。
    网络异常照常抛出，由调用方决定是否提示（自动检查应静默失败）。
    """
    m, _src = fetch_manifest(timeout=timeout)
    rel = app_release(m, app_id)
    if not installable_release(rel, current_ver):
        return None
    return {"release": rel, "notes": collect_notes(m, app_id, current_ver),
            "latest": rel.get("version", "")}


# ---------------------------------------------------------------- 下载引擎
def _candidate_urls(release):
    """构造下载 URL 列表：GitHub 原链优先，再清单镜像，最后转发镜像。

    实测（2026-12-08）：本机访问 github.com/releases 原链正常（上传 700MB
    全程满速），但 gh-proxy / ghfast / mirror.ghproxy 三个代理同时超时。
    旧顺序把原链排在最后，用户要等 6 个代理各超时一遍（约 90 秒）才轮到
    真正能用的原链，极易误判为「下载失败」。现在原链第一，代理只作兜底。
    """
    urls = []
    base = release.get("url", "")
    if base:
        urls.append(base)          # GitHub 原链优先：直连通常最快也最稳
    for u in release.get("mirrors", []) or []:
        if u and u not in urls:
            urls.append(u)
    if base:
        for p in _MIRROR_PREFIXES:
            u = (p + base) if p else base
            if u not in urls:
                urls.append(u)
    return urls


def _part_size(part):
    try:
        return os.path.getsize(part) if os.path.isfile(part) else 0
    except Exception:
        return 0


# 记住「上次真正取到过数据的下载源」：多个代理镜像经常同时不通，
# 每次都从原链开始逐个白等超时，用户会看到进度长时间不动。下次直接
# 先试这个源，能续传就一路用下去。
_GOOD_SOURCE_FILE = os.path.join(tempfile.gettempdir(),
                                 "moxiang_update_source.txt")


def _good_host():
    try:
        with open(_GOOD_SOURCE_FILE, "r", encoding="utf-8") as f:
            return f.read().strip().lower()
    except Exception:
        return ""


def _save_good_host(url):
    try:
        host = str(url).split("/")[2].lower().split(":")[0]
        if host and host != _good_host():
            with open(_GOOD_SOURCE_FILE, "w", encoding="utf-8") as f:
                f.write(host)
    except Exception:
        pass


def _prefer_good_source(urls):
    host = _good_host()
    if not host:
        return urls
    good = [u for u in urls if host in u.lower()]
    return good + [u for u in urls if u not in good]


def _fetch_once(url, part, base_total, progress=None, status=None, cancel=None):
    """用一个来源取一次（支持断点续传），返回 (已取字节数, 总字节数)。

    读取异常原样抛出，由调用方决定是同源重连还是换源。
    """
    done = _part_size(part)
    start_done = done
    total = base_total
    if base_total and done > base_total:
        # 残留文件比清单还大，说明不是同一个文件，丢掉重下
        try:
            os.remove(part)
        except Exception:
            pass
        done = 0
    headers = {"Range": "bytes=%d-" % done} if done > 0 else {}
    if status:
        tail = ("，已下载 %d%%" % (done * 100 // base_total)) if (done and base_total) else ""
        status("正在连接下载源：%s%s" % (url.split("/")[2], tail))
    r = _http_open(url, timeout=_READ_TIMEOUT, headers=headers)
    try:
        # 断点保护：已有续传数据但服务器忽略 Range（只回 200）时，绝不能用
        # "wb" 覆盖 .part。旧实现会把已下的几百 MB 清空、进度条归零重跑，
        # 用户看到的就是「跑到 100% 又回 0，再跑一段就不动了」。
        # 这里当作失败抛出，保留断点让 download() 换下一个源继续。
        if done > 0 and getattr(r, "status", None) != 206:
            raise RuntimeError("下载源不支持断点续传，已保留已下载部分")
        mode = "ab" if done > 0 else "wb"
        cr = r.headers.get("Content-Range")
        if cr and "/" in cr:
            try:
                total = int(cr.rsplit("/", 1)[1]) or total
            except Exception:
                pass
        if not total:
            try:
                total = int(r.headers.get("Content-Length") or 0) + done
            except Exception:
                total = 0
        with open(part, mode) as f:
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("已取消下载")
                buf = r.read(_CHUNK)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if progress:
                    pct = (done * 100 // total) if total else 0
                    progress(done, total, min(100, pct))
    finally:
        try:
            r.close()
        except Exception:
            pass
    if done > start_done:
        _save_good_host(url)
    return done, total


def download(release, dest, progress=None, status=None, cancel=None):
    """多镜像 + 断点续传下载。

    progress(done, total, percent) 逐块回调；
    status(text) 文本状态回调；cancel 为 threading.Event，置位则中止。
    成功返回 dest，失败抛 RuntimeError。

    镜像常在最后几十 KB 上把长连接挂死（不再发数据也不断开）：旧实现要等到
    20 秒读超时、再逐个换源各等十几秒，界面最长五十多秒一动不动，用户以为
    卡死在 92%。现在读超时 8 秒，且同一来源先重连续传两次——重新发一个
    Range 请求通常就能把尾块取完，不必换源。
    """
    urls = _prefer_good_source(_candidate_urls(release))
    if not urls:
        raise RuntimeError("清单中没有可用的下载地址")
    base_total = int(release.get("size") or 0)
    expected = (release.get("sha256") or "").strip().lower()
    errors = []
    part = dest + ".part"

    # 目标文件已经存在且校验通过（用户手动放好了安装包、或上次已下完只是
    # 没来得及安装）：直接复用，不再走网络。避免 700MB 包重复下载。
    if os.path.isfile(dest) and expected:
        try:
            h0 = hashlib.sha256()
            with open(dest, "rb") as f0:
                for chunk in iter(lambda: f0.read(1024 * 1024), b""):
                    h0.update(chunk)
            if h0.hexdigest().lower() == expected:
                if progress:
                    progress(os.path.getsize(dest), base_total or os.path.getsize(dest), 100)
                return dest
        except Exception:
            pass

    for idx, url in enumerate(urls):
        if cancel is not None and cancel.is_set():
            raise RuntimeError("已取消下载")
        host = url.split("/")[2]
        for attempt in range(_SAME_SOURCE_TRIES + 1):
            if cancel is not None and cancel.is_set():
                raise RuntimeError("已取消下载")
            try:
                done, total = _fetch_once(url, part, base_total, progress=progress,
                                          status=status, cancel=cancel)
            except Exception as e:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("已取消下载")
                errors.append(host + " -> " + str(e)[:70])
                got = _part_size(part)
                if base_total and 0 < got < base_total and attempt < _SAME_SOURCE_TRIES:
                    if status:
                        status("连接中断（已收到 %d%%），正在用同一来源续传…"
                               % (got * 100 // base_total))
                    time.sleep(0.6)
                    continue
                if status and base_total and 0 < got < base_total:
                    status("已下载 %d%%，正在换用备用下载源续传（不会从头开始）…"
                           % (got * 100 // base_total))
                break

            if done <= 0:
                errors.append(host + " -> 空文件")
                break
            if base_total and done < base_total and attempt < _SAME_SOURCE_TRIES:
                # 连接被对端掐断时 read 会正常返回 EOF、不抛异常，此时绝不能
                # 直接进校验（校验必然失败、丢弃 .part、换源从头重下）。
                # 先在同一来源重连续传，把缺的尾巴取回来。
                if status:
                    status("文件不完整（已收到 %d%%），正在用同一来源续传…"
                           % (done * 100 // base_total))
                time.sleep(0.6)
                continue
            if base_total and done < base_total:
                # 同源续传用尽仍未下完：换源接着续传，绝不进 SHA 校验。
                # 旧实现会拿不完整的 .part 算校验和（必然不匹配）再删掉它，
                # 几百 MB 断点白白丢失、进度条归零从头再来。
                errors.append(host + " -> 未下完（%d%%）"
                              % (done * 100 // base_total))
                if status:
                    status("已下载 %d%%，正在换用备用下载源续传（不会从头开始）…"
                           % (done * 100 // base_total))
                break
            if expected:
                if status:
                    status("下载完成，正在校验文件完整性…")
                h = hashlib.sha256()
                with open(part, "rb") as f:
                    for b in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(b)
                if h.hexdigest().lower() != expected:
                    # 长度够了但内容不对，才是真的损坏：丢弃重下并说清楚
                    try:
                        os.remove(part)
                    except Exception:
                        pass
                    errors.append(host + " -> 校验和不匹配")
                    if status:
                        status("文件校验不通过，已清除损坏缓存，正在换源重新下载…")
                    break
            elif base_total and done < base_total:
                # 清单没给校验和时只能看长度，明显不足就是没下完
                if attempt < _SAME_SOURCE_TRIES:
                    if status:
                        status("文件不完整（%d%%），正在续传…"
                               % (done * 100 // base_total))
                    time.sleep(0.6)
                    continue
                errors.append(host + " -> 长度不足")
                break
            try:
                if os.path.exists(dest):
                    os.remove(dest)
                os.replace(part, dest)
            except Exception as e:
                raise RuntimeError("保存安装包失败：%s" % e)
            if progress:
                progress(done, total or done, 100)
            return dest

    raise RuntimeError("下载失败，已尝试 %d 个来源：\n%s"
                       % (len(urls), "\n".join(errors)))


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest().lower()


def patch_of(release):
    """取出补丁包信息；没有或标记 pending 时返回 None。"""
    if not release:
        return None
    pat = release.get("patch") or {}
    if not pat or pat.get("pending"):
        return None
    if not (pat.get("url") or "").strip():
        return None
    return pat


def apply_patch(zip_path, target_dir, progress=None):
    """把补丁包里的文件替换进程序目录，任何一步失败整体回滚。

    补丁包内必须带 patch.json：
      {"version": "...", "files": [{"name": "moxiang_core.py",
                                    "size": 1234, "sha256": "..."}]}
    只接受纯文件名，禁止子目录与路径穿越；每个文件单独校验 SHA256。
    被替换的原文件先备份到 _patch_backup_<版本> 目录，失败时逐份还原。
    """
    import zipfile
    import shutil

    base = os.path.abspath(target_dir)
    if not os.path.isdir(base):
        raise RuntimeError("找不到程序目录：%s" % base)

    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if "patch.json" not in names:
            raise RuntimeError("补丁包不完整：缺少 patch.json")
        meta = json.loads(z.read("patch.json").decode("utf-8"))
        files = meta.get("files") or []
        if not files:
            raise RuntimeError("补丁包里没有要更新的文件")
        ver = str(meta.get("version") or "new")
        backup_dir = os.path.join(base, "_patch_backup_" + ver)
        try:
            os.makedirs(backup_dir, exist_ok=True)
        except Exception:
            backup_dir = os.path.join(tempfile.gettempdir(),
                                      "moxiang_patch_backup_" + ver)
            os.makedirs(backup_dir, exist_ok=True)

        done = []
        total = len(files)
        try:
            for i, item in enumerate(files):
                name = str(item.get("name") or "")
                # 只允许 src 目录下的纯文件名，杜绝 "../" 之类的路径穿越
                if (not name or os.path.basename(name) != name
                        or name.startswith(".") or ":" in name):
                    raise RuntimeError("补丁包内含非法文件名：%s" % name)
                if name not in names:
                    raise RuntimeError("补丁包缺少文件：%s" % name)
                # 二进制资源（DLL/PYD/EXE）不随补丁更新：运行时会被本进程或
                # 其它进程加载并锁住，os.replace 必然 WinError 5（拒绝访问），
                # 进而导致整包回滚。这类文件由安装程序 onlyifdoesntexist
                # 单独管理，各版本一致；显式跳过，杜绝「无法替换」提示。
                if name.lower().endswith((".dll", ".pyd", ".exe")):
                    if progress:
                        progress(i + 1, total, name)
                    continue
                data = z.read(name)
                want = str(item.get("sha256") or "").lower()
                got = hashlib.sha256(data).hexdigest().lower()
                if want and got != want:
                    raise RuntimeError("补丁文件校验失败：%s" % name)
                dst = os.path.join(base, name)
                if os.path.isfile(dst):
                    # 内容完全相同的文件直接跳过。补丁包是全量代码包，
                    # 其中 nvdaControllerClient64.dll 等资源几乎每个版本都一样，
                    # 而它正被本进程加载（更新对话框就在程序里打开），
                    # 强行 os.replace 会 WinError 5 导致整包回滚。
                    try:
                        same = (got == _file_sha256(dst))
                    except Exception:
                        same = False
                    if same:
                        if progress:
                            progress(i + 1, total, name)
                        continue
                    shutil.copy2(dst, os.path.join(backup_dir, name))
                tmp = dst + ".new"
                with open(tmp, "wb") as f:
                    f.write(data)
                try:
                    os.replace(tmp, dst)
                except PermissionError:
                    raise RuntimeError(
                        "文件正被占用，无法替换：%s（请先关闭本软件再更新，"
                        "或改用「下载完整包」）" % name)
                done.append(name)
                if progress:
                    progress(i + 1, total, name)
        except Exception:
            # 回滚：把已经替换掉的文件逐个还原
            for name in done:
                bak = os.path.join(backup_dir, name)
                try:
                    if os.path.isfile(bak):
                        shutil.copy2(bak, os.path.join(base, name))
                except Exception:
                    pass
            raise

    # 删掉旧的字节码缓存，免得重启后仍加载改动前的 .pyc
    # 注意：必须连 mtime/size 一起失效。之前只删 moxiang_*.pyc，若同秒改写
    # 且大小不变，Python 的基于时间戳的 .pyc 仍会被判为有效，重启后加载到
    # 改动前字节码（表现为「关了重开还是旧版本号，要等很久才变新」）。
    # 这里把整个 __pycache__ 清空，并写 .py 的 mtime 往前推 2 秒，双保险。
    try:
        cache = os.path.join(base, "__pycache__")
        if os.path.isdir(cache):
            for f in os.listdir(cache):
                try:
                    os.remove(os.path.join(cache, f))
                except Exception:
                    pass
    except Exception:
        pass
    # mtime 双保险：确保 .py 一定比任何旧 .pyc 新，避免秒级同时间戳误判。
    try:
        now = os.path.getmtime(os.path.join(base, files[0]["name"]))
        for item in files:
            p = os.path.join(base, str(item.get("name") or ""))
            if os.path.isfile(p):
                os.utime(p, (now + 2, now + 2))
    except Exception:
        pass

    # 更新已成功：删除本次备份，并清理历史遗留的备份目录。
    # 用户诉求：更新成功即正常，不该留旧文件/备份让用户自己删。
    # 失败回滚走上面的 except 分支，那时备份仍在，安全。
    try:
        shutil.rmtree(backup_dir, ignore_errors=True)
    except Exception:
        pass
    try:
        for d in os.listdir(base):
            if d.startswith("_patch_backup_"):
                shutil.rmtree(os.path.join(base, d), ignore_errors=True)
    except Exception:
        pass
    # 程序目录不可写时的临时兜底备份也一并清理
    try:
        td = tempfile.gettempdir()
        for d in os.listdir(td):
            if d.startswith("moxiang_patch_backup_"):
                shutil.rmtree(os.path.join(td, d), ignore_errors=True)
    except Exception:
        pass
    return len(files)


def open_link(url):
    """用系统默认浏览器打开链接。"""
    try:
        ctypes.windll.shell32.ShellExecuteW(None, "open", url,
                                            None, None, 1)
        return True
    except Exception:
        return False


class _ShellExecuteInfoW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hKeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


SEE_MASK_NOCLOSEPROCESS = 0x00000040


def launch_installer(path):
    """拉起安装程序，返回可等待的进程句柄（失败返回 None）。"""
    try:
        info = _ShellExecuteInfoW()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = SEE_MASK_NOCLOSEPROCESS
        info.lpVerb = "open"
        info.lpFile = str(path)
        info.nShow = 1
        if ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
            return int(info.hProcess) if info.hProcess else None
    except Exception:
        pass
    return None


# 本程序下载目录里可能出现的文件名前缀；只清理这些确切名字，不碰其他文件。
_CLEAN_PREFIXES = (
    "ebook-reader-setup-", "ebook-converter-setup-",
    "ebook-reader-patch-", "ebook-converter-patch-",
    "电子书阅读器_安装包_v", "墨香电子书转换工坊_安装包_v",
    "电子书阅读器_补丁包_v", "墨香电子书转换工坊_补丁包_v",
)


def cleanup_downloads(keep=None):
    """清除临时目录中本程序遗留的安装包与 .part 缓存，返回被删文件名列表。"""
    keep = os.path.abspath(keep) if keep else None
    removed = []
    try:
        folder = tempfile.gettempdir()
        for name in os.listdir(folder):
            if not name.startswith(_CLEAN_PREFIXES):
                continue
            # 补丁包是 .zip：以前只删 .exe/.part，导致每次补丁更新下载的
            # zip 永久堆积在临时目录（本机曾残留 2.0.26~2.0.69、
            # 1.4.9~1.4.45 十几个包）。成功后必须一并清掉。
            if not (name.endswith(".exe") or name.endswith(".part")
                    or name.endswith(".zip")):
                continue
            path = os.path.join(folder, name)
            # 本次要用的目标文件与它的 .part 续传文件都要留着，
            # 否则下载中断后「继续下载」会丢掉断点、从头再来。
            if keep and os.path.abspath(path) in (keep, keep + ".part"):
                continue
            try:
                os.remove(path)
                removed.append(name)
            except Exception:
                pass
    except Exception:
        pass
    return removed


# ---------------------------------------------------------------- 无障碍常量
u32 = ctypes.windll.user32
_notify = u32.NotifyWinEvent
_notify.argtypes = [wintypes.DWORD, wintypes.HWND,
                    ctypes.c_long, ctypes.c_long]
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_NAMECHANGE = 0x800C
# 进度条值变化的标准事件号是 0x800E；以前错写 0x8005（＝获得焦点），
# 读屏收不到值变化，所以既不朗读百分比也没有随进度升高的提示音。
EVENT_OBJECT_VALUECHANGE = 0x800E
OBJID_CLIENT = 0xFFFFFFFC

WM_APP_PROGRESS = 0x8000 + 11
WM_APP_STATUS = 0x8000 + 12
WM_APP_DONE = 0x8000 + 13
WM_APP_PATCH_DONE = 0x8000 + 16
WM_APP_DLGMODAL = 0x8000 + 14
WM_APP_CLEANED = 0x8000 + 15
WM_APP_RETRY = 0x8000 + 17       # 网络中断后由界面线程自动续传
WM_APP_FOCUS = 0x8000 + 18       # 检查结束后由界面线程把焦点交到该用的按钮
# 更新日志是只读多行 Edit：这些键必须直接派发给它，交给
# IsDialogMessageW 会被当作对话框导航键吞掉（读屏就翻不了更新日志）。
_EDIT_NAV_KEYS = frozenset((
    win32con.VK_UP, win32con.VK_DOWN, win32con.VK_LEFT, win32con.VK_RIGHT,
    win32con.VK_HOME, win32con.VK_END, win32con.VK_PRIOR, win32con.VK_NEXT,
))
PBM_SETRANGE = 0x0401
PBM_SETPOS = 0x0402
PBM_SETSTEP = 0x0404

CID_INFO = 2001
CID_NOTES = 2002
CID_STATE = 2003
CID_BAR = 2004
CID_UPDATE = 2005
CID_LATER = 2006
CID_HOME = 2007
CID_CANCEL = 2008
CID_RELEASE = 2009
CID_RECHECK = 2010

_DLGS = {}
_CLASS = "MoxiangUpdateDialog"
_REGISTERED = []
# 同一进程里只允许一个更新窗口：自动检查弹窗与「帮助 → 检查更新」
# 同时存在会嵌套两个模态循环，退出消息互相串台，正是 Tab 失效的温床。
_ACTIVE = []


def _active_dialog():
    for d in list(_ACTIVE):
        try:
            if win32gui.IsWindow(d.hwnd):
                return d
        except Exception:
            pass
        try:
            _ACTIVE.remove(d)
        except Exception:
            pass
    return None


def _send_timeout(hwnd, msg, wparam=0, timeout_ms=1500):
    """从工作线程安全地给控件发同步消息，带超时，绝不把工作线程挂死。

    更新窗口若曾经出现「窗口还在、消息循环已退出」的僵尸状态，
    普通 SendMessage 会永久阻塞调用它的后台线程，界面连带不响应。
    """
    u = ctypes.windll.user32
    res = wintypes.DWORD()
    u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM,
                                      wintypes.UINT, wintypes.UINT,
                                      ctypes.POINTER(wintypes.DWORD)]
    u.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    try:
        r = u.SendMessageTimeoutW(hwnd, msg, wparam, 0, 0x0002,
                                  timeout_ms, ctypes.byref(res))
        return int(res.value) if r else 0
    except Exception:
        return 0


def _set_text_timeout(hwnd, s, timeout_ms=1500):
    u = ctypes.windll.user32
    res = wintypes.DWORD()
    buf = ctypes.create_unicode_buffer(str(s))
    u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, ctypes.c_void_p,
                                      wintypes.UINT, wintypes.UINT,
                                      ctypes.POINTER(wintypes.DWORD)]
    u.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    try:
        return bool(u.SendMessageTimeoutW(
            hwnd, win32con.WM_SETTEXT, 0,
            ctypes.cast(buf, ctypes.c_void_p), 0x0002,
            timeout_ms, ctypes.byref(res)))
    except Exception:
        return False


def _notify_win(hwnd, event=EVENT_OBJECT_FOCUS):
    try:
        _notify(event, hwnd, OBJID_CLIENT, 0)
    except Exception:
        pass


def _annotate(hwnd, name, help_text=""):
    try:
        import moxiang_a11y as a11y
        a11y.annotate(hwnd, name=name, help_text=help_text)
    except Exception:
        pass


def _say(text):
    """关键节点主动朗读一句话，优先 NVDA 官方控制器接口。

    以前只给状态静态文本发 EVENT_OBJECT_NAMECHANGE：部分读屏环境会静默
    丢弃这条事件，用户看到下载跑到 100% 之后一句提示也听不到、按回车也
    没反应，就以为「更新死在 100%」。这里显式请求朗读，读屏不在时退回
    标准 WinEvent，界面文字仍照常更新，两条通道互不冲突。
    """
    if not text:
        return
    try:
        import moxiang_speech
        if moxiang_speech.nvda_say(text):
            return
    except Exception:
        pass
    try:
        d = _active_dialog()
        if d and d.hwnds.get(CID_STATE):
            _notify_win(d.hwnds[CID_STATE], EVENT_OBJECT_NAMECHANGE)
    except Exception:
        pass


def _wndproc(hwnd, msg, wparam, lparam):
    d = _DLGS.get(hwnd)
    if d is not None:
        try:
            return d.on_msg(hwnd, msg, wparam, lparam)
        except Exception:
            import traceback
            try:
                p = os.path.join(tempfile.gettempdir(), "moxiang_update_err.log")
                with open(p, "a", encoding="utf-8") as f:
                    f.write(traceback.format_exc() + "\n")
            except Exception:
                pass
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def _register_class():
    if _REGISTERED:
        return
    try:
        wc = win32gui.WNDCLASS()
        wc.lpfnWndProc = _wndproc
        wc.hInstance = win32gui.GetModuleHandle(None)
        wc.lpszClassName = _CLASS
        wc.hbrBackground = win32con.COLOR_BTNFACE + 1
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        win32gui.RegisterClass(wc)
    except win32gui.error:
        pass
    _REGISTERED.append(True)
    try:
        # 进度条等公共控件
        ctypes.windll.comctl32.InitCommonControls()
    except Exception:
        pass


class UpdateDialog:
    """检查更新对话框（自包含，不依赖各程序自己的对话框框架）。"""

    W, H = 660, 500

    def __init__(self, parent, app_name, app_id, current_ver, auto=False):
        _register_class()
        self.auto = bool(auto)
        self.parent = parent
        self.app_name = app_name
        self.app_id = app_id
        self.current_ver = current_ver
        self.done = False
        self.result = "later"
        self.manifest = None
        self.release = None
        self.notes = []
        self.cancel = threading.Event()
        self.hwnds = {}
        self.dest = ""
        self._font = 0
        self._last_speak_pct = -1
        self._last_bar_pct = -1
        self._last_dl_pct = 0
        self._last_bar_time = 0.0
        self._use_patch = False
        self._bar_name = "下载进度"
        self._ready_install = False    # 安装包已下载完，等待用户主动确认启动向导
        self._install_launched = False
        self._finished = False        # 补丁已替换完成，主按钮改为「关闭」
        self._patching = False        # 100% 之后正在校验并替换程序文件
        # 进度/错误文本必须在这里就存在：下载线程可能在 start_update 里
        # 设置它们之前就 Post 了进度消息，窗口过程早到时会 AttributeError
        # 把整个更新窗口打崩（实测下载完成→打开安装器那一步触发）。
        self._progress_text = ""
        self._status_text = ""
        self._err = ""

        try:
            r = win32gui.GetWindowRect(parent)
            px, py = (r[0] + r[2]) // 2, (r[1] + r[3]) // 2
        except Exception:
            # 自动检查是异步的：父窗口可能已经关闭，或调用方传 0。
            # 不能让 GetWindowRect 抛 1400 把整个更新窗口打崩，退回屏幕居中。
            r = win32gui.GetWindowRect(win32gui.GetDesktopWindow())
            px, py = (r[0] + r[2]) // 2, (r[1] + r[3]) // 2
            parent = 0
        ex = win32con.WS_EX_DLGMODALFRAME | win32con.WS_EX_CONTROLPARENT
        style = (win32con.WS_POPUP | win32con.WS_CAPTION |
                 win32con.WS_SYSMENU | win32con.WS_VISIBLE)
        self.hwnd = win32gui.CreateWindowEx(
            ex, _CLASS,
            ("发现新版本 - " if auto else "检查更新 - ") + app_name, style,
            px - self.W // 2, py - self.H // 2, self.W, self.H,
            parent, 0, win32gui.GetModuleHandle(None), None)
        _DLGS[self.hwnd] = self
        self._build()

    # ------------------------------------------------------------ 控件
    def _font_handle(self, size=13):
        if self._font:
            return self._font
        lf = win32gui.LOGFONT()
        lf.lfFaceName = "微软雅黑"
        lf.lfHeight = -size * 96 // 72
        self._font = win32gui.CreateFontIndirect(lf)
        return self._font

    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0, tab=True):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tab and cls != "Static":
            base |= win32con.WS_TABSTOP
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y, w, h, self.hwnd, cid,
            win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT,
                                 int(self._font_handle()), 1)
        except Exception:
            pass
        return hwnd

    def _set(self, cid, text, speak=False):
        h = self.hwnds.get(cid)
        if not h:
            return
        text = str(text)
        # 状态文本以最后一次 _set 为准，避免早先排队的 WM_APP_STATUS
        # 在下载快速失败后把「可点发布页」的提示覆盖掉。
        if cid == CID_STATE:
            self._status_text = text
        win32gui.SendMessage(h, win32con.WM_SETTEXT, 0, text)
        if speak:
            _notify_win(h, EVENT_OBJECT_NAMECHANGE)

    def _build(self):
        f = self._font_handle()
        # 版本信息
        h = self._ctl("Static",
                      "当前版本：%s    正在检查是否有新版本…" % self.current_ver,
                      16, 14, 620, 24, CID_INFO, win32con.SS_LEFT, tab=False)
        _annotate(h, "版本信息", "显示当前版本与最新版本信息。")
        # 更新日志（只读多行，可聚焦、可方向键滚动）
        h = self._ctl("Edit", "正在获取更新日志…", 16, 46, 620, 236, CID_NOTES,
                      win32con.ES_MULTILINE | win32con.ES_READONLY |
                      win32con.ES_AUTOVSCROLL | win32con.WS_VSCROLL,
                      win32con.WS_EX_CLIENTEDGE)
        _annotate(h, "更新日志",
                  "只读编辑框：列出每个版本的更新内容，使用方向键与翻页键阅读。")
        # 状态文本
        h = self._ctl("Static", "正在检查更新：连接更新服务器…",
                      16, 292, 620, 24, CID_STATE,
                      win32con.SS_LEFT, tab=False)
        _annotate(h, "下载状态", "显示当前进度与提示信息，状态变化会主动朗读。")
        # 原生进度条
        h = self._ctl("msctls_progress32", "", 16, 320, 620, 22, CID_BAR,
                      0, 0, tab=False)
        win32gui.SendMessage(h, PBM_SETRANGE, 0, 100 << 16)
        win32gui.SendMessage(h, PBM_SETPOS, 0, 0)
        _annotate(h, "检查进度",
                  "进度条分两个阶段：先显示检查更新进度到 100%，点下载更新后"
                  "归零重新显示下载百分比，这是正常的阶段切换，不是重新更新；"
                  "数值变化会发标准事件，读屏会朗读百分比并发出随进度升高的提示音。")
        # 进度条一开始就显示：检查阶段按「连接、读取清单、解析」分段推进，
        # 读屏能听到 20%、55%、90% 与逐渐升高的提示音，不至于面对 0% 干等。
        win32gui.ShowWindow(h, win32con.SW_SHOW)
        # 按钮行（五个按钮等高排开，Tab 顺序与从左到右一致）
        y = 360
        self._ctl("Button", "下载更新(&D)", 16, y, 140, 34, CID_UPDATE,
                  win32con.BS_DEFPUSHBUTTON)
        _annotate(self.hwnds[CID_UPDATE], "立即更新（下载更新）",
                  "按钮：按回车立即开始更新，优先只下载补丁包（几百 KB），"
                  "校验后自动替换程序文件；没有补丁包时才下载完整安装包。"
                  "发现新版本后检查结束会自动把焦点放在这里；"
                  "按 Tab 可到下载完整包、重新检查、取消更新、项目主页。")
        self._ctl("Button", "下载完整包(&F)", 164, y, 140, 34, CID_RELEASE)
        _annotate(self.hwnds[CID_RELEASE], "下载完整包",
                  "按钮：用浏览器打开发布页，由你自己点下载完整安装包；"
                  "补丁下载或安装失败时走这条最稳。")
        self._ctl("Button", "重新检查(&R)", 312, y, 110, 34, CID_RECHECK)
        _annotate(self.hwnds[CID_RECHECK], "重新检查",
                  "按钮：立即重新联网查询最新版本，不需重启软件；"
                  "刚才显示「已是最新」但你怀疑有新版本时点它。")
        self._ctl("Button", "取消更新(&C)", 430, y, 100, 34, CID_CANCEL)
        _annotate(self.hwnds[CID_CANCEL], "取消更新",
                  "按钮：不更新，关闭本窗口；下载过程中按它会中止下载。")
        self._ctl("Button", "项目主页(&H)", 538, y, 98, 34, CID_HOME)
        _annotate(self.hwnds[CID_HOME], "项目主页",
                  "按钮：用浏览器打开 GitHub 项目主页。")
        # 说明
        h = self._ctl("Static",
                      "提示：默认只下载补丁包（仅程序代码，几百 KB），不再下 400 多 MB 的完整包；"
                      "补丁失败可点「下载完整包」到发布页手动下载。",
                      16, 410, 620, 44, 2099, win32con.SS_LEFT, tab=False)
        _annotate(h, "更新说明", "说明更新通道与安装流程。")

    # ------------------------------------------------------------ 消息
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND:
            cid = wparam & 0xFFFF
            if cid == CID_UPDATE:
                if getattr(self, "_finished", False):
                    # 补丁已替换完成：按钮已改名「关闭」，按回车只关窗口，
                    # 绝不再触发一次下载（旧版 100% 后按回车会重下补丁）。
                    self.close()
                elif getattr(self, "_ready_install", False):
                    self._launch_install_async()
                else:
                    self.start_update()
                return 0
            if cid == CID_LATER:
                self.result = "later"
                self.close()
                return 0
            if cid == CID_HOME:
                open_link(REPO_URL)
                self._set(CID_STATE, "已在浏览器中打开项目主页。", True)
                return 0
            if cid == CID_RELEASE:
                url = (self.release or {}).get("page") or RELEASES_URL
                open_link(url)
                self._set(CID_STATE,
                          "已在浏览器中打开发布页，请点页面里的完整安装包下载。", True)
                return 0
            if cid == CID_RECHECK:
                self.recheck()
                return 0
            if cid == CID_CANCEL:
                if self._downloading:
                    self.cancel.set()
                    self._set(CID_STATE, "正在取消下载…", True)
                else:
                    # 未开始下载：直接关闭，不更新
                    self.result = "cancel"
                    self.close()
                return 0
        elif msg == WM_APP_STATUS:
            self._set(CID_STATE, self._status_text, True)
            return 0
        elif msg == WM_APP_PROGRESS:
            pct = wparam & 0xFFFF
            h = self.hwnds.get(CID_BAR)
            if pct == 0xFFFF:
                # 总大小未知：进度条没有意义，藏起来，只更新文字状态
                if h and win32gui.IsWindowVisible(h):
                    win32gui.ShowWindow(h, win32con.SW_HIDE)
                self._set(CID_STATE, self._progress_text, False)
                _notify_win(self.hwnds[CID_STATE], EVENT_OBJECT_NAMECHANGE)
                return 0
            self._last_dl_pct = pct
            if h:
                # 换源后重新拿到总长度时，把先前藏起来的进度条再显示出来，
                # 否则进度条会一直隐身，用户只剩一行文字可看。
                if not win32gui.IsWindowVisible(h):
                    win32gui.ShowWindow(h, win32con.SW_SHOW)
                # 先设值再发标准值变化事件：读屏据此播报百分比或发出
                # 随进度升高的提示音；系统进度条本身不会主动发这个事件。
                if int(win32gui.SendMessage(h, 0x0408, 0, 0)) != pct:   # PBM_GETPOS
                    win32gui.SendMessage(h, PBM_SETPOS, pct, 0)
                    _notify_win(h, EVENT_OBJECT_VALUECHANGE)
            self._set(CID_STATE, self._progress_text, False)
            _notify_win(self.hwnds[CID_STATE], EVENT_OBJECT_NAMECHANGE)
            # 每 20% 朗读一次，避免刷屏
            if pct // 20 > self._last_speak_pct // 20 or pct == 100:
                self._last_speak_pct = pct
            return 0
        elif msg == WM_APP_DONE:
            self._on_done(wparam == 1)
            return 0
        elif msg == WM_APP_PATCH_DONE:
            self._on_patch_done(wparam == 1, lparam)
            return 0
        elif msg == WM_APP_CLEANED:
            self._set(CID_STATE,
                      "安装完成，已清除下载缓存与安装包（%d 个）。" % int(wparam),
                      True)
            return 0
        elif msg == WM_APP_RETRY:
            # 自动续传必须在界面线程启动（要动控件、发消息）
            if not self.done and not self._downloading:
                self.start_update()
            return 0
        elif msg == WM_APP_FOCUS:
            self._focus_control(wparam & 0xFFFF)
            return 0
        elif msg == win32con.WM_CLOSE:
            if self._downloading:
                self.cancel.set()
                self._set(CID_STATE, "正在取消下载…", True)
                return 0
            self.close()
            return 0
        elif msg == win32con.WM_DESTROY:
            _DLGS.pop(hwnd, None)
            # 用户按 Alt+F4 / 系统销毁窗口时也要结束模态循环，
            # 不能让 run() 空转在一个已经不存在的窗口上。
            if not self.done:
                self.done = True
                try:
                    u32.PostThreadMessageW(
                        ctypes.windll.kernel32.GetCurrentThreadId(),
                        WM_APP_DLGMODAL, 0, 0)
                except Exception:
                    pass
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _focus_control(self, cid):
        """在界面线程里设置焦点并通知读屏（跨线程 SetFocus 无效）。"""
        h = self.hwnds.get(cid)
        if not h:
            return
        try:
            if not win32gui.IsWindowEnabled(h):
                return
            win32gui.SetFocus(h)
            _notify_win(h, EVENT_OBJECT_FOCUS)
        except Exception:
            pass

    def _tab_target_from_notes(self, shift=False):
        """从更新日志按 Tab / Shift+Tab 时该聚焦的可用按钮。

        没有新版本时「立即更新」会被禁用，SetFocus 对禁用控件无效，
        焦点会退回更新日志；这里按 Tab 顺序挑一个确实可用的控件。
        """
        order = ((CID_HOME, CID_LATER, CID_CANCEL, CID_RECHECK,
                  CID_RELEASE, CID_UPDATE) if shift else
                 (CID_UPDATE, CID_LATER, CID_HOME, CID_RELEASE,
                  CID_RECHECK, CID_CANCEL))
        for cid in order:
            h = self.hwnds.get(cid)
            if h and win32gui.IsWindowEnabled(h):
                return cid
        return 0

    # ------------------------------------------------------------ 流程
    def _bar(self, pct, name=None, force=False):
        """设置进度条数值并发标准值变化事件（带节流）。

        读屏据此朗读百分比、发出随进度升高的提示音；节流是为了不刷屏。
        """
        h = self.hwnds.get(CID_BAR)
        if not h:
            return
        pct = max(0, min(100, int(pct)))
        now = time.monotonic()
        if not force:
            if pct == self._last_bar_pct:
                return
            if now - self._last_bar_time < 0.25 and pct - self._last_bar_pct < 5:
                return
        self._last_bar_pct = pct
        self._last_bar_time = now
        if name and name != self._bar_name:
            self._bar_name = name
            _annotate(h, name, "进度条：数值变化会主动朗读，并发出升高的提示音。")
        _send_timeout(h, PBM_SETPOS, pct)
        _notify_win(h, EVENT_OBJECT_VALUECHANGE)

    _checking = False

    def recheck(self):
        """「重新检查」按钮：立即重新联网拉取最新清单并刷新界面。

        不需要重启软件；正在下载时不允许重查，避免把下载状态覆盖掉。
        """
        if self._downloading:
            self._set(CID_STATE, "正在下载更新，暂时不能重新检查。", True)
            return
        if self._checking:
            self._set(CID_STATE, "正在检查更新，请稍候…", True)
            return
        self.manifest = None
        self.release = None
        self.notes = []
        self._finished = False
        self._ready_install = False
        self._patching = False
        # 上次检查若是「已是最新版本」已把下载按钮隐藏，重新检查先恢复显示；
        # 检查结果出来后若仍是最新版本，check() 会再次隐藏它。
        self._set_visible(CID_UPDATE, True)
        self._set_enabled(CID_UPDATE, True)
        try:
            win32gui.SetWindowText(self.hwnds[CID_UPDATE], "下载更新(&D)")
        except Exception:
            pass
        win32gui.SendMessage(
            self.hwnds[CID_INFO], win32con.WM_SETTEXT, 0,
            "当前版本：%s    正在重新检查是否有新版本…" % self.current_ver)
        win32gui.SendMessage(
            self.hwnds[CID_NOTES], win32con.WM_SETTEXT, 0,
            "正在重新获取更新日志…")
        self._set(CID_STATE, "正在重新检查更新：连接更新服务器…", True)
        self.check()

    def check(self):
        """后台拉取清单并回填 UI。"""
        if self._checking:
            return
        self._checking = True
        self._bar(4, "检查进度", force=True)

        def worker():
            try:
                self._bar(20, "检查进度", force=True)
                m, src = fetch_manifest()
                self._bar(70, "检查进度", force=True)
                self.manifest = m
                rel = app_release(m, self.app_id)
                self.release = rel
                self.notes = collect_notes(m, self.app_id, self.current_ver)
                self._bar(90, "检查进度", force=True)
                if not rel:
                    self._post_status("清单中未找到本软件的发布信息。")
                    self._bar(100, "检查进度已完成", force=True)
                    return
                latest = rel.get("version", "?")
                if not is_newer(latest, self.current_ver):
                    # 明确告诉用户「查的是哪一天的清单、从哪个源查的」，
                    # 避免用户怀疑看到的是旧缓存。
                    host = ""
                    try:
                        host = (src or "").split("/")[2]
                    except Exception:
                        host = ""
                    # 旧结构清单（无 apps.suite）或 jsDelivr 缓存源读到的
                    # 结果不能当成权威结论；明确提示再查一次，避免把缓存
                    # 里的 1.4.74 当成「已是最新版 3.1」误导用户。
                    stale = ("suite" not in (m.get("apps") or {})
                             or "jsdelivr" in host.lower())
                    self._post_status(
                        ("注意：本次读到的更新清单可能来自旧缓存，"
                         "建议点「重新检查」再确认一次，也可访问项目主页查看最新版本。"
                         if stale else "")
                        + "已是最新版本 %s，无需更新。（清单日期 %s%s）"
                        "焦点已放在「取消更新」按钮，按回车关闭本窗口。"
                        % (self.current_ver, m.get("updated") or "未知",
                           ("，来源 %s" % host) if host else ""))
                    _set_text_timeout(
                        self.hwnds[CID_INFO],
                        "当前版本：%s    已是最新版本（清单日期 %s）"
                        % (self.current_ver, m.get("updated") or "未知"))
                    # 已是最新版本：明确告知用户，不再显示「暂无更新日志」
                    # 这种容易被误读成「没查到东西」的措辞。
                    _set_text_timeout(
                        self.hwnds[CID_NOTES],
                        "当前已是最新版本 %s，无需更新。\r\n\r\n"
                        "你安装的已是最新可用版本，没有新的更新内容。"
                        % self.current_ver)
                    # 最新版本下「下载更新」根本不该出现，隐藏按钮而不只是禁用变灰。
                    self._set_visible(CID_UPDATE, False)
                    self._set_enabled(CID_UPDATE, False)
                    self._set_enabled(CID_RELEASE, True)
                    self._bar(100, "检查进度已完成", force=True)
                    return
                self._bar(100, "检查进度已完成", force=True)
                _set_text_timeout(
                    self.hwnds[CID_INFO],
                    "当前版本：%s    发现新版本：%s（%s）"
                    % (self.current_ver, latest, rel.get("date", "")))
                # 更新日志：先单独列出本版的更新内容，再附上中间漏掉的版本，
                # 用户一眼能看到「这次更新了什么」，读屏也从第一行开始念。
                mine = ([r for r in self.notes
                         if str(r.get("version")) == str(latest)] or self.notes)
                head = "新版本 %s（%s）更新内容：\r\n\r\n" % (
                    latest, rel.get("date", ""))
                body = head + "\r\n".join(
                    "· " + str(n) for n in ((mine[0].get("notes") if mine else []) or []))
                others = [r for r in self.notes
                          if str(r.get("version")) != str(latest)]
                if others:
                    body += ("\r\n\r\n在此之前还更新过以下版本：\r\n\r\n"
                             + format_notes(others))
                _set_text_timeout(self.hwnds[CID_NOTES], body)
                # 安装包尚未上传到下载服务器：只看日志，不提供下载按钮。
                # 与自动检查用同一判定，避免「发现新版本」误导用户。
                if not installable_release(rel, self.current_ver):
                    self._post_status(
                        "当前已是最新可用版本 %s；%s 的安装包正在准备、暂未提供下载，"
                        "无需更新。可点「发布页」查看下载进度。"
                        % (self.current_ver, latest))
                    _set_text_timeout(
                        self.hwnds[CID_INFO],
                        "当前版本：%s    已是最新可用版本（%s 正在准备）"
                        % (self.current_ver, latest))
                    _set_text_timeout(
                        self.hwnds[CID_NOTES],
                        format_notes(self.notes) + "\r\n\r\n"
                        "提示：%s 的安装包尚未上传，暂时不能在线安装；"
                        "您现在使用的已是最新可用版本，无需操作。"
                        % latest)
                    self._set_enabled(CID_UPDATE, False)
                    _notify_win(self.hwnds[CID_INFO], EVENT_OBJECT_NAMECHANGE)
                    return
                pat = patch_of(rel)
                # 有补丁时按钮直接说明只下补丁，没有就下完整安装包
                _set_text_timeout(
                    self.hwnds[CID_UPDATE],
                    ("下载补丁更新(&D)" if pat else "下载安装包(&D)"))
                if pat:
                    psz = int(pat.get("size") or 0)
                    sz = ("，补丁包约 %.2f MB" % (psz / 1048576.0)) if psz else ""
                    self._post_status(
                        "发现新版本 %s，可用补丁包更新%s。"
                        "焦点已放在「立即更新」按钮，按回车开始下载；"
                        "完整包请点「下载完整包」到发布页。" % (latest, sz))
                else:
                    size = int(rel.get("size") or 0)
                    sz = ("（约 %.1f MB）" % (size / 1048576.0)) if size else ""
                    self._post_status(
                        "发现新版本 %s%s。焦点已放在「立即更新」按钮，"
                        "按回车开始下载，按 Tab 可到其他按钮。"
                        % (latest, sz))
                _notify_win(self.hwnds[CID_INFO], EVENT_OBJECT_NAMECHANGE)
            except Exception as e:
                self._post_status("检查更新失败：%s" % str(e)[:160])
                _set_text_timeout(
                    self.hwnds[CID_NOTES],
                    "无法获取更新清单，可能是网络暂时不可用。\r\n\r\n"
                    "可点击「重新检查」再试一次，或点「项目主页」"
                    "在浏览器中查看并手动下载最新版。\r\n\r\n"
                    "错误详情：%s" % str(e)[:500])
            finally:
                self._checking = False
                # 焦点只能在界面线程设置，后台线程里 SetFocus 无效。
                # 检查完毕把焦点交到最该用的按钮并通知读屏，用户不必再
                # 用对象导航去找「立即更新」，按回车就能直接开始。
                rel = self.release or {}
                can_update = installable_release(rel, self.current_ver)
                cid = CID_UPDATE if can_update else CID_CANCEL
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_FOCUS, cid, 0)
                except Exception:
                    pass
        threading.Thread(target=worker, daemon=True).start()

    def _post_status(self, text):
        self._status_text = text
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_STATUS, 0, 0)
        except Exception:
            pass

    def _set_enabled(self, cid, on):
        try:
            win32gui.EnableWindow(self.hwnds[cid], bool(on))
        except Exception:
            pass

    def _set_visible(self, cid, on):
        """显示/隐藏按钮。已是最新版本时「下载更新」应根本不出现，
        而不是变灰留在那儿（读屏 Tab/控件导航仍会读到）。"""
        try:
            win32gui.ShowWindow(self.hwnds[cid],
                                win32con.SW_SHOW if on else win32con.SW_HIDE)
        except Exception:
            pass

    _downloading = False

    def start_update(self):
        if not self.release or self._downloading:
            if not self.release:
                self._set(CID_STATE, "尚未获取到更新信息，请稍候重试。", True)
            return
        if not installable_release(self.release, self.current_ver):
            self._set(CID_STATE,
                      "本版本安装包尚未上传，暂时不能在线安装；"
                      "请稍后再检查更新，或前往项目主页查看。", True)
            return
        self._downloading = True
        self.cancel.clear()
        self._set_enabled(CID_UPDATE, False)
        # 禁用按钮会让焦点掉到窗口本身（读屏只剩窗口标题，按 Tab/回车
        # 都没反应）。下载全程把焦点交给「取消更新」并主动说一句。
        self._focus_control(CID_CANCEL)
        _say("开始下载更新，进度到 100% 后会自动继续校验和安装，请稍候。")
        pat = patch_of(self.release)
        self._use_patch = bool(pat)
        target = pat or self.release
        fname = target.get("file") or ("%s_%s_v%s.exe"
                                       % (self.app_name,
                                          "补丁包" if pat else "安装包",
                                          self.release.get("version", "")))
        self.dest = os.path.join(tempfile.gettempdir(), fname)
        rel = self.release
        # 断点百分比：自动续传/用户点「继续下载」时，进度条从这里接着走，
        # 不能先归零再慢慢爬回去，否则读屏会以为又从头开始了一次更新。
        want_size = int(target.get("size") or 0)
        have = _part_size(self.dest + ".part")
        pct0 = (have * 100 // want_size) if (want_size and have < want_size) else 0

        def progress(done, total, pct):
            self._last_progress_at = time.monotonic()
            mb = done / 1048576.0
            if total:
                tmb = total / 1048576.0
                self._progress_text = ("正在下载：%.1f MB / %.1f MB   %d%%"
                                       % (mb, tmb, pct))
                win32gui.PostMessage(self.hwnd, WM_APP_PROGRESS, pct, 0)
            else:
                # 镜像没给总长度时，历史上会一直报 0%，看起来像卡死。
                # 这里改成只说已下载多少，并让进度条隐藏，不让读屏读 0%。
                self._progress_text = ("正在下载：已下载 %.1f MB（"
                                       "下载源没提供总大小，不显示百分比）" % mb)
                win32gui.PostMessage(self.hwnd, WM_APP_PROGRESS, 0xFFFF, 0)

        def status(text):
            self._post_status(text)

        def worker():
            try:
                # 清理历史安装包/续传缓存可能要扫整个临时目录并删掉几百 MB，
                # 放在界面线程（WM_COMMAND 调用栈里）会让窗口短暂无响应，
                # 点击「立即更新」时正好表现为「点一下就卡住」。
                cleanup_downloads(keep=self.dest)
                download(target, self.dest, progress=progress,
                         status=status, cancel=self.cancel)
                if self._use_patch:
                    self._apply_patch_now()
                    return
                win32gui.PostMessage(self.hwnd, WM_APP_DONE, 1, 0)
            except Exception as e:
                self._err = str(e)[:400]
                win32gui.PostMessage(self.hwnd, WM_APP_DONE, 0, 0)

        self._last_bar_pct = -1
        self._last_dl_pct = pct0
        self._err = ""
        self._last_progress_at = time.monotonic()
        self._progress_text = ("正在从 %d%% 断点续传…" % pct0) if pct0 else ""
        self._bar(pct0, "下载进度", force=True)
        if pct0:
            self._set(CID_STATE,
                      "检查已完成（100%%），现在从 %d%% 接着下载，已下好的部分不会丢失。"
                      % pct0, True)
        elif self._use_patch:
            self._set(CID_STATE,
                      "检查已完成（100%）。下面从 0% 开始的是补丁包下载进度，"
                      "不是重新检查。", True)
        else:
            self._set(CID_STATE,
                      "检查已完成（100%）。下面从 0% 开始的是安装包下载进度，"
                      "不是重新检查。", True)
        threading.Thread(target=worker, daemon=True).start()
        self._start_watchdog()

    def _start_watchdog(self):
        """长时间没有新数据时主动播报，不让用户以为程序死在半路。"""
        def watch():
            while not self.done and self._downloading:
                time.sleep(3)
                if self.done or not self._downloading:
                    return
                idle = time.monotonic() - getattr(
                    self, "_last_progress_at", time.monotonic())
                if idle > 8:
                    pct = max(0, min(100, getattr(self, "_last_dl_pct", 0)))
                    if getattr(self, "_patching", False):
                        # 100% 之后正在替换程序文件，不能误报「仍在连接下载源」，
                        # 否则用户听到「已下载 100% 仍在连接」更以为卡死。
                        self._post_status(
                            "下载已完成（100%%），正在校验并替换程序文件"
                            "（已等待 %d 秒），请稍候，不要关闭窗口。" % int(idle))
                        _say("正在替换程序文件，请稍候。")
                    else:
                        self._post_status(
                            "仍在连接下载源（已等待 %d 秒）：已下载 %d%%，"
                            "正在自动续传或换备用源，已下载的部分不会丢失。"
                            % (int(idle), pct))
        threading.Thread(target=watch, daemon=True).start()

    def _apply_patch_now(self):
        """下载完成后立刻把补丁替换进程序目录；失败给出完整包入口。

        100% 之后这段是「静默期」：以前只有一行状态文字，读屏不播报、
        焦点也不在按钮上，用户就报告「下载到 100% 以后没任何反应」。
        现在进入阶段就主动播报，并让 watchdog 说对阶段。
        """
        self._patching = True
        self._last_progress_at = time.monotonic()
        msg = "下载完成（100%），正在校验并替换程序文件，请稍候。"
        self._post_status(msg)
        _say(msg)
        try:
            n = apply_patch(self.dest, os.path.dirname(os.path.abspath(__file__)))
            win32gui.PostMessage(self.hwnd, WM_APP_PATCH_DONE, 1, n)
        except Exception as e:
            self._err = str(e)[:300]
            win32gui.PostMessage(self.hwnd, WM_APP_PATCH_DONE, 0, 0)

    def _on_patch_done(self, ok, count=0):
        self._downloading = False
        self._patching = False
        self._set_enabled(CID_UPDATE, True)
        self._set_enabled(CID_RELEASE, True)
        if not ok:
            err = getattr(self, "_err", "未知错误")
            tip = "补丁更新失败：%s。请点「下载完整包」到发布页手动下载。" % err
            self._set(CID_STATE, tip, True)
            _say(tip)
            self._focus_control(CID_RELEASE)
            _annotate(self.hwnds[CID_RELEASE], "下载完整包",
                      "补丁更新没有完成，按回车打开发布页手动下载完整安装包。")
            self._set(CID_NOTES,
                      "补丁更新没有完成，程序文件已保持原样（替换前都做了备份，"
                      "失败会自动还原）。\r\n\r\n"
                      "建议点「下载完整包」：会在浏览器里打开发布页，"
                      "由你手动下载完整安装包，装上后一切照旧。\r\n\r\n"
                      "失败原因：%s" % err)
            return
        self._bar(100, "下载进度", force=True)
        self._finished = True
        self._ready_install = False
        # 完成后主按钮改名「关闭」，焦点也交给它：读屏会念出「关闭，
        # 更新已完成」，按回车直接关窗口，不会再触发一次补丁下载。
        try:
            win32gui.SetWindowText(self.hwnds[CID_UPDATE], "关闭(&X)")
        except Exception:
            pass
        tip = ("更新完成：已替换 %d 个程序文件。请按回车关闭本窗口，"
               "再重新打开软件即完成更新。" % count)
        self._set(CID_STATE,
                  "补丁已替换 %d 个文件，下载的补丁包已自动清理。"
                  "请关闭本窗口，再重新打开软件即完成更新。"
                  % count, True)
        _say(tip)
        _annotate(self.hwnds[CID_UPDATE], "关闭，更新已完成",
                  tip)
        self._focus_control(CID_UPDATE)
        self._set(CID_NOTES,
                  "更新完成：已替换 %d 个程序文件。旧文件、备份、下载的补丁包与"
                  "断点缓存都已自动清理，电脑上不留残留，无需你手动删除。\r\n\r\n"
                  "接下来请关闭本窗口，再重新打开软件即可使用新版本；"
                  "重开后标题栏版本号应立即变为 %s，不会滞后。"
                  % (count, self.release.get("version", "")))
        # 补丁已经落盘：清理下载缓存，不让临时目录堆积 zip
        cleanup_downloads()
        self.result = "patched"

    def _on_done(self, ok):
        self._downloading = False
        self._set_enabled(CID_UPDATE, True)
        if not ok:
            err = getattr(self, "_err", "已取消")
            pct = max(0, min(100, getattr(self, "_last_dl_pct", 0)))
            # 网络中断时不要只把按钮改成「继续下载」就干等：有限次数内自动
            # 从断点接着下，用户不必盯着不动的进度条猜是不是死机。
            cancelled = "取消" in err
            retry = int(getattr(self, "_auto_retry", 0))
            if (not cancelled and retry < 2 and not self.done
                    and _part_size(self.dest + ".part") > 0):
                self._auto_retry = retry + 1
                self._set(CID_STATE,
                          "网络中断（已 %d%%），正在自动续传（第 %d 次），"
                          "已下载部分不会丢失…" % (pct, self._auto_retry), True)

                def later():
                    time.sleep(1.2)
                    if not self.done:
                        try:
                            win32gui.PostMessage(self.hwnd, WM_APP_RETRY, 0, 0)
                        except Exception:
                            pass
                threading.Thread(target=later, daemon=True).start()
                return
            # 进度条保持已下载的位置，不清零；重点是说清楚「不是死机，
            # 是网络中断，可以从断点接着下」，否则用户只看到 92% 不动。
            self._set(CID_STATE,
                      "下载中断：%s。已收到 %d%%，点「继续下载」可从断点接着下。"
                      % (err, pct), True)
            _say("下载中断，已收到 %d%%，可点「继续下载」从断点接着下。" % pct)
            self._set(CID_NOTES,
                      "下载中断：%s\r\n\r\n"
                      "已经下载的部分保留着，点「继续下载」会从 %d%% 处接着下，"
                      "不用从头再来。\r\n\r\n"
                      "若多次中断，点「下载完整包」到发布页手动下载安装包。"
                      % (err, pct))
            try:
                win32gui.SetWindowText(self.hwnds[CID_UPDATE], "继续下载(&R)")
            except Exception:
                pass
            return
        self._auto_retry = 0
        bar = self.hwnds.get(CID_BAR)
        if bar:
            win32gui.SendMessage(bar, PBM_SETPOS, 100, 0)
            _notify_win(bar, EVENT_OBJECT_VALUECHANGE)
        # 不再在下载完成的瞬间自动拉起安装向导：Inno Setup 请求管理员权限
        # 会切到 UAC 安全桌面，屏幕变暗、桌面图标点不开、读屏也像死机，
        # 用户完全不知道发生了什么。改成下载完先把焦点交到「立即安装」，
        # 由用户主动按回车，且提前把即将发生的事说清楚。
        self._ready_install = True
        _say("下载完成（100%）。已把焦点放在「立即安装」按钮，按回车打开安装向导。")
        self._set(CID_STATE,
                  "下载完成（100%）。已把焦点放在「立即安装」按钮，"
                  "按回车打开安装向导；届时会弹出管理员确认、屏幕变暗、"
                  "桌面暂时不能点击，确认后会自动恢复。", True)
        self._set(CID_NOTES,
                  "下载已完成，安装包已校验。\r\n\r\n"
                  "按「立即安装」后会出现管理员确认：屏幕变暗、"
                  "桌面图标暂时点不动是正常现象，请按 Alt+Y 或按读屏提示确认，"
                  "确认后桌面自动恢复，再在安装向导里点「下一步」。\r\n\r\n"
                  "安装前建议先关闭本程序；安装完成后会自动清除本次下载的"
                  "安装包与续传缓存，不会留下多个安装包。")
        try:
            win32gui.SetWindowText(self.hwnds[CID_UPDATE], "立即安装(&I)")
        except Exception:
            pass
        _annotate(self.hwnds[CID_UPDATE], "立即安装",
                  "按钮：按回车打开安装向导。会出现管理员确认，"
                  "屏幕变暗、桌面暂时不能点击，确认后自动恢复。")
        self._focus_control(CID_UPDATE)
        _notify_win(self.hwnds[CID_STATE], EVENT_OBJECT_NAMECHANGE)
        self.result = "downloaded"

    def _launch_install_async(self):
        """用户确认后才在后台线程拉起安装向导，不阻塞界面消息循环。"""
        if self._install_launched:
            self._set(CID_STATE,
                      "安装向导已经在启动，请按屏幕提示确认管理员权限；"
                      "屏幕变暗、桌面暂时不能点击是正常的，确认后会自动恢复。",
                      True)
            return
        self._install_launched = True
        self._set(CID_STATE,
                  "正在打开安装向导：屏幕可能变暗并弹出管理员确认，"
                  "桌面暂时不能点击；请按 Alt+Y 或按读屏提示确认，"
                  "确认后桌面会自动恢复。", True)
        dest = self.dest

        def watch_installer():
            # ShellExecuteExW 在 UAC 提示期间会阻塞，必须放在后台线程，
            # 否则窗口过程被占住，整个界面线程都不再处理消息。
            proc = launch_installer(dest)
            # 安装向导退出后清理；拿不到进程句柄时短暂等待，仍保证缓存不堆积。
            try:
                if proc:
                    k32 = ctypes.windll.kernel32
                    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                    h = wintypes.HANDLE(proc)
                    k32.WaitForSingleObject(h, 0xFFFFFFFF)
                    k32.CloseHandle(h)
                else:
                    time.sleep(5)
            except Exception:
                pass
            n = len(cleanup_downloads())
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_CLEANED, n, 0)
            except Exception:
                pass

        threading.Thread(target=watch_installer, daemon=True).start()
        self.result = "installed"

    def close(self):
        if self.done:
            return
        self.done = True
        self.cancel.set()
        # 唤醒模态循环用「发给窗口」的消息：窗口销毁时系统会自动清掉
        # 这条投递消息，不会像 PostThreadMessageW 那样在线程队列里留下
        # 残渣，被下一次打开的更新窗口当成退出信号（僵尸窗口的根因）。
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_DLGMODAL, 0, 0)
        except Exception:
            pass
        try:
            win32gui.DestroyWindow(self.hwnd)
        except Exception:
            pass
        _DLGS.pop(self.hwnd, None)
        try:
            _ACTIVE.remove(self)
        except Exception:
            pass

    def run(self):
        win32gui.EnableWindow(self.parent, False)
        u = ctypes.windll.user32
        msg = wintypes.MSG()
        # 兼容旧版本留下来的线程级退出消息：不精确清掉，本次循环会
        # 一进来就退出，留下「窗口还亮着、Tab 永远到不了按钮」的僵尸窗口。
        u.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT, wintypes.UINT]
        while u.PeekMessageW(ctypes.byref(msg), None,
                             WM_APP_DLGMODAL, WM_APP_DLGMODAL, 1):
            pass
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            try:
                win32gui.SetForegroundWindow(self.hwnd)
            except Exception:
                pass
            win32gui.SetFocus(self.hwnds[CID_CANCEL])
            u.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                      wintypes.UINT, wintypes.UINT]
            u.GetMessageW.restype = wintypes.BOOL
            u.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.c_void_p]
            u.IsDialogMessageW.restype = wintypes.BOOL
            u.TranslateMessage.argtypes = [ctypes.c_void_p]
            u.DispatchMessageW.argtypes = [ctypes.c_void_p]
            notes = int(self.hwnds.get(CID_NOTES) or 0)
            while not self.done and win32gui.IsWindow(self.hwnd):
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_DLGMODAL:
                    # 只有真正要关闭时才退出；历史残留/误投的消息忽略掉。
                    if self.done:
                        break
                    continue
                if msg.message == WM_APP_FOCUS:
                    self._focus_control(msg.wParam & 0xFFFF)
                    continue
                # 更新日志是只读多行 Edit，方向键/翻页键要直接派给它，
                # 否则 IsDialogMessageW 会当对话框导航键吞掉，读屏翻不了日志。
                if (msg.message == win32con.WM_KEYDOWN
                        and int(msg.wParam or 0) in _EDIT_NAV_KEYS
                        and int(msg.hWnd or 0) == notes):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                    continue
                if (msg.message == win32con.WM_KEYDOWN
                        and int(msg.wParam or 0) == win32con.VK_TAB
                        and int(msg.hWnd or 0) == notes):
                    # 只读多行 Edit 上的 Tab 在部分系统上不会被
                    # IsDialogMessageW 移走焦点，读屏用户会卡在更新日志里。
                    # 直接把焦点交到主操作按钮：Tab → 立即更新，
                    # Shift+Tab → 项目主页（按钮行末尾）。
                    u.GetKeyState.argtypes = [ctypes.c_int]
                    u.GetKeyState.restype = ctypes.c_short
                    shift = bool(u.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                    cid = self._tab_target_from_notes(shift)
                    if cid:
                        self._focus_control(cid)
                    continue
                if u.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    continue
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            win32gui.EnableWindow(self.parent, True)
            # 任何异常退出都不留僵尸窗口：窗口若还在，主动销毁并恢复父窗口。
            if win32gui.IsWindow(self.hwnd):
                self.done = True
                try:
                    win32gui.DestroyWindow(self.hwnd)
                except Exception:
                    pass
            _DLGS.pop(self.hwnd, None)
            try:
                _ACTIVE.remove(self)
            except Exception:
                pass
            try:
                win32gui.SetForegroundWindow(self.parent)
            except Exception:
                pass
        return self.result


def show_update_dialog(parent, app_name, app_id, current_ver, auto=False,
                       release=None):
    """两款软件统一入口：打开检查更新对话框。

    auto=True 表示由启动时的自动检查触发：调用方把 check_latest 拿到的
    release 传进来，这里再核一次「确实能下载安装」，准备中的版本直接
    返回 no_update，绝不创建窗口、绝不抢焦点、绝不播报。
    """
    if auto and not installable_release(release, current_ver):
        return "no_update"
    cur = _active_dialog()
    if cur is not None:
        # 已经有更新窗口了：不再嵌套第二个模态循环。
        if auto:
            return "already_open"   # 自动检查不抢用户正在看的窗口焦点
        try:
            win32gui.SetForegroundWindow(cur.hwnd)
            cur._focus_control(CID_CANCEL)
            _notify_win(cur.hwnds[CID_CANCEL], EVENT_OBJECT_NAMECHANGE)
        except Exception:
            pass
        return "already_open"
    d = UpdateDialog(parent, app_name, app_id, current_ver, auto=auto)
    _ACTIVE.append(d)
    try:
        d.check()
        return d.run()
    finally:
        try:
            _ACTIVE.remove(d)
        except Exception:
            pass
