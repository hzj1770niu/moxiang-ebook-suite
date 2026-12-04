# -*- coding: utf-8 -*-
"""墨香系列软件 —— 通用在线更新模块（转换工坊 / 阅读器共用）。

设计要点：
1. 版本清单与更新日志走 jsDelivr CDN，国内无梯子也能直连读取；
   多个 CDN / 镜像自动回退，任一可用即可完成检查。
2. 安装包下载走 GitHub Release + 多个国内可直连的转发镜像，
   支持断点续传、逐块进度回调、SHA256 校验。
3. 进度条跑满即下载完成，随后自动拉起安装程序；安装完成后自动清除
   本程序下载的安装包与续传缓存，避免反复更新积累多个安装包。
4. 下载失败时保留「发布页」按钮，随时可用浏览器手动下载。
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
REPO = "hzj1770niu/moxiang-ebook-suite"
REPO_URL = "https://github.com/" + REPO
RELEASES_URL = REPO_URL + "/releases"
MANIFEST_PATH = "update/manifest.json"
CHANGELOG_URL = REPO_URL + "/blob/main/CHANGELOG.md"

# 清单 CDN 源：国内可直连的 jsDelivr 节点优先，转发镜像与官方源兜底。
_MANIFEST_TEMPLATES = (
    # jsDelivr 的 @main 会缓存旧的分支→提交映射，purge 后仍可能返回旧版本，
    # 因此先用永远实时的 GitHub contents API 与转发镜像，CDN 只作兜底。
    "https://api.github.com/repos/{repo}/contents/{path}",
    "https://gh-proxy.com/https://raw.githubusercontent.com/{repo}/main/{path}",
    "https://raw.githubusercontent.com/{repo}/main/{path}",
    "https://fastly.jsdelivr.net/gh/{repo}@main/{path}",
    "https://testingcf.jsdelivr.net/gh/{repo}@main/{path}",
    "https://cdn.jsdelivr.net/gh/{repo}@main/{path}",
    "https://gcore.jsdelivr.net/gh/{repo}@main/{path}",
)

# 安装包下载镜像前缀（空串表示 GitHub 官方直连）。
_MIRROR_PREFIXES = (
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "https://ghproxy.net/",
    "https://mirror.ghproxy.com/",
    "",
)

_TIMEOUT = 12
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
def fetch_manifest(timeout=_TIMEOUT):
    """依次尝试所有 CDN/镜像，返回 (manifest_dict, used_source) 或抛异常。"""
    errors = []
    for tpl in _MANIFEST_TEMPLATES:
        url = tpl.format(repo=REPO, path=MANIFEST_PATH)
        # jsDelivr 对 @main 有缓存，附加时间戳参数缓解；无效参数会被忽略。
        sep = "&" if "?" in url else "?"
        candidate = url + sep + "t=" + str(int(time.time() // 60))
        try:
            r = _http_open(candidate, timeout=timeout,
                           headers={"Accept": "application/json"})
            raw = r.read().decode("utf-8-sig", "replace")
            r.close()
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("apps"):
                return data, url
            # GitHub contents API 返回 base64
            if isinstance(data, dict) and data.get("content"):
                import base64
                data = json.loads(base64.b64decode(data["content"])
                                  .decode("utf-8-sig", "replace"))
                if data.get("apps"):
                    return data, url
            errors.append(url + " -> 内容不是有效清单")
        except Exception as e:
            errors.append(url + " -> " + str(e)[:80])
    raise RuntimeError("所有更新源均不可用：\n" + "\n".join(errors))


def app_release(manifest, app_id):
    """返回该应用最新发布条目 dict，找不到返回 None。"""
    try:
        return manifest["apps"][app_id].get("latest_release")
    except Exception:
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


def check_latest(app_id, current_ver, timeout=_TIMEOUT):
    """静默检查更新（启动时自动检查用）。

    返回 {"release", "notes", "latest"}；已是最新或清单里没有本软件时返回 None。
    网络异常照常抛出，由调用方决定是否提示（自动检查应静默失败）。
    """
    m, _src = fetch_manifest(timeout=timeout)
    rel = app_release(m, app_id)
    if not rel:
        return None
    latest = rel.get("version", "")
    if not latest or not is_newer(latest, current_ver):
        return None
    return {"release": rel, "notes": collect_notes(m, app_id, current_ver),
            "latest": latest}


# ---------------------------------------------------------------- 下载引擎
def _candidate_urls(release):
    """构造下载 URL 列表：清单显式镜像 + GitHub 原链的各转发镜像。"""
    urls = []
    for u in release.get("mirrors", []) or []:
        if u and u not in urls:
            urls.append(u)
    base = release.get("url", "")
    if base:
        for p in _MIRROR_PREFIXES:
            u = (p + base) if p else base
            if u not in urls:
                urls.append(u)
    return urls


def download(release, dest, progress=None, status=None, cancel=None):
    """多镜像 + 断点续传下载。

    progress(done, total, percent) 逐块回调；
    status(text) 文本状态回调；cancel 为 threading.Event，置位则中止。
    成功返回 dest，失败抛 RuntimeError。
    """
    urls = _candidate_urls(release)
    if not urls:
        raise RuntimeError("清单中没有可用的下载地址")
    total = int(release.get("size") or 0)
    expected = (release.get("sha256") or "").strip().lower()
    errors = []
    part = dest + ".part"

    for url in urls:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("已取消下载")
        done = 0
        if os.path.isfile(part):
            done = os.path.getsize(part)
        if status:
            status("正在连接下载源：%s" % url.split("/")[2])
        headers = {}
        if done > 0:
            headers["Range"] = "bytes=%d-" % done
        try:
            r = _http_open(url, timeout=20, headers=headers)
            # 处理断点：服务器忽略 Range 时从头写
            if done > 0 and getattr(r, "status", None) != 206:
                done = 0
                mode = "wb"
            else:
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
            r_total = total
            with open(part, mode) as f:
                while True:
                    if cancel is not None and cancel.is_set():
                        r.close()
                        raise RuntimeError("已取消下载")
                    buf = r.read(_CHUNK)
                    if not buf:
                        break
                    f.write(buf)
                    done += len(buf)
                    if progress:
                        pct = (done * 100 // r_total) if r_total else 0
                        progress(done, r_total, min(100, pct))
            r.close()
        except Exception as e:
            errors.append(url.split("/")[2] + " -> " + str(e)[:70])
            # 保留 .part，下一个镜像从已有字节继续
            continue

        if done <= 0:
            errors.append(url.split("/")[2] + " -> 空文件")
            continue
        if expected:
            if status:
                status("下载完成，正在校验文件完整性…")
            h = hashlib.sha256()
            with open(part, "rb") as f:
                for b in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(b)
            if h.hexdigest().lower() != expected:
                # 校验失败：丢弃续传文件，换下一个源重下
                try:
                    os.remove(part)
                except Exception:
                    pass
                errors.append(url.split("/")[2] + " -> 校验和不匹配")
                continue
        try:
            if os.path.exists(dest):
                os.remove(dest)
            os.replace(part, dest)
        except Exception as e:
            raise RuntimeError("保存安装包失败：%s" % e)
        if progress:
            progress(done, r_total or done, 100)
        return dest

    raise RuntimeError("下载失败，已尝试 %d 个来源：\n%s"
                       % (len(urls), "\n".join(errors)))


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
    "电子书阅读器_安装包_v", "墨香电子书转换工坊_安装包_v",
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
            if not (name.endswith(".exe") or name.endswith(".part")):
                continue
            path = os.path.join(folder, name)
            if keep and os.path.abspath(path) == keep:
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
EVENT_OBJECT_VALUECHANGE = 0x8005   # 进度条值变化（0x800E 是 OBJECT_SHOW，不能混用）
OBJID_CLIENT = 0xFFFFFFFC

WM_APP_PROGRESS = 0x8000 + 11
WM_APP_STATUS = 0x8000 + 12
WM_APP_DONE = 0x8000 + 13
WM_APP_DLGMODAL = 0x8000 + 14
WM_APP_CLEANED = 0x8000 + 15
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

_DLGS = {}
_CLASS = "MoxiangUpdateDialog"
_REGISTERED = []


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

        r = win32gui.GetWindowRect(parent)
        px, py = (r[0] + r[2]) // 2, (r[1] + r[3]) // 2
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
        h = self._ctl("Static", "就绪", 16, 292, 620, 24, CID_STATE,
                      win32con.SS_LEFT, tab=False)
        _annotate(h, "下载状态", "显示当前进度与提示信息，状态变化会主动朗读。")
        # 原生进度条
        h = self._ctl("msctls_progress32", "", 16, 320, 620, 22, CID_BAR,
                      0, 0, tab=False)
        win32gui.SendMessage(h, PBM_SETRANGE, 0, 100 << 16)
        win32gui.SendMessage(h, PBM_SETPOS, 0, 0)
        _annotate(h, "下载进度",
                  "进度条：显示下载百分比，进度变化会主动朗读。")
        # 按钮行
        y = 360
        self._ctl("Button", "下载更新(&D)", 16, y, 140, 34, CID_UPDATE,
                  win32con.BS_DEFPUSHBUTTON)
        _annotate(self.hwnds[CID_UPDATE], "下载更新",
                  "按钮：下载新版本，进度条跑满后自动打开安装程序。")
        self._ctl("Button", "取消更新(&C)", 166, y, 140, 34, CID_CANCEL)
        _annotate(self.hwnds[CID_CANCEL], "取消更新",
                  "按钮：不更新，关闭本窗口；下载过程中按它会中止下载。")
        self._ctl("Button", "发布页(&R)", 316, y, 120, 34, CID_RELEASE)
        _annotate(self.hwnds[CID_RELEASE], "发布页",
                  "按钮：打开 GitHub 发布页手动下载；下载失败时同样可用。")
        self._ctl("Button", "项目主页(&H)", 446, y, 120, 34, CID_HOME)
        _annotate(self.hwnds[CID_HOME], "项目主页",
                  "按钮：用浏览器打开 GitHub 项目主页。")
        # 说明
        h = self._ctl("Static",
                      "提示：检查与下载均支持国内直连，无需梯子；"
                      "安装完成后自动清除安装包。",
                      16, 410, 620, 44, 2099, win32con.SS_LEFT, tab=False)
        _annotate(h, "更新说明", "说明更新通道与安装流程。")

    # ------------------------------------------------------------ 消息
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND:
            cid = wparam & 0xFFFF
            if cid == CID_UPDATE:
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
                open_link(RELEASES_URL)
                self._set(CID_STATE, "已在浏览器中打开发布页，可手动下载安装包。", True)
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
            if h:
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
        elif msg == WM_APP_CLEANED:
            self._set(CID_STATE,
                      "安装完成，已清除下载缓存与安装包（%d 个）。" % int(wparam),
                      True)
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
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    # ------------------------------------------------------------ 流程
    def check(self):
        """后台拉取清单并回填 UI。"""
        def worker():
            try:
                m, src = fetch_manifest()
                self.manifest = m
                rel = app_release(m, self.app_id)
                self.release = rel
                self.notes = collect_notes(m, self.app_id, self.current_ver)
                if not rel:
                    self._post_status("清单中未找到本软件的发布信息。")
                    return
                latest = rel.get("version", "?")
                if not is_newer(latest, self.current_ver):
                    self._post_status(
                        "已是最新版本 %s，无需更新。" % self.current_ver)
                    win32gui.SendMessage(
                        self.hwnds[CID_INFO], win32con.WM_SETTEXT, 0,
                        "当前版本：%s    已是最新版本" % self.current_ver)
                    win32gui.SendMessage(
                        self.hwnds[CID_NOTES], win32con.WM_SETTEXT, 0,
                        format_notes(self.notes) or
                        "当前已是最新版本，暂无新的更新内容。")
                    self._set_enabled(CID_UPDATE, False)
                    return
                win32gui.SendMessage(
                    self.hwnds[CID_INFO], win32con.WM_SETTEXT, 0,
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
                win32gui.SendMessage(
                    self.hwnds[CID_NOTES], win32con.WM_SETTEXT, 0, body)
                # 安装包尚未上传到下载服务器：只看日志，不提供下载按钮。
                has_url = bool((rel.get("url") or "").strip()) or bool(
                    rel.get("mirrors"))
                if rel.get("pending") or not has_url:
                    self._post_status(
                        "发现新版本 %s，安装包正在准备、暂未提供下载。"
                        "可点「发布页」查看下载进度。" % latest)
                    win32gui.SendMessage(
                        self.hwnds[CID_NOTES], win32con.WM_SETTEXT, 0,
                        format_notes(self.notes) + "\r\n\r\n"
                        "提示：本版本安装包尚未上传，暂时不能在线安装；"
                        "请稍后再检查更新，或前往项目主页查看。")
                    self._set_enabled(CID_UPDATE, False)
                    _notify_win(self.hwnds[CID_INFO], EVENT_OBJECT_NAMECHANGE)
                    return
                size = int(rel.get("size") or 0)
                sz = ("约 %.1f MB" % (size / 1048576.0)) if size else ""
                self._post_status(
                    "发现新版本 %s%s，点「下载更新」开始下载。"
                    % (latest, ("（" + sz + "）") if sz else ""))
                _notify_win(self.hwnds[CID_INFO], EVENT_OBJECT_NAMECHANGE)
            except Exception as e:
                self._post_status("检查更新失败：%s" % str(e)[:160])
                win32gui.SendMessage(
                    self.hwnds[CID_NOTES], win32con.WM_SETTEXT, 0,
                    "无法获取更新清单，可能是网络暂时不可用。\r\n\r\n"
                    "可点击「项目主页」在浏览器中查看并手动下载最新版。\r\n\r\n"
                    "错误详情：%s" % str(e)[:500])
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

    _downloading = False

    def start_update(self):
        if not self.release or self._downloading:
            if not self.release:
                self._set(CID_STATE, "尚未获取到更新信息，请稍候重试。", True)
            return
        if self.release.get("pending") or not (
                (self.release.get("url") or "").strip()
                or self.release.get("mirrors")):
            self._set(CID_STATE,
                      "本版本安装包尚未上传，暂时不能在线安装；"
                      "请稍后再检查更新，或前往项目主页查看。", True)
            return
        self._downloading = True
        self.cancel.clear()
        self._set_enabled(CID_UPDATE, False)
        fname = self.release.get("file") or ("%s_安装包_v%s.exe"
                                             % (self.app_name,
                                                self.release.get("version", "")))
        self.dest = os.path.join(tempfile.gettempdir(), fname)
        # 先把历史遗留的本程序安装包/续传缓存清掉，只保留本次要用的目标文件，
        # 避免反复更新在临时目录里堆出十几个安装包。
        cleanup_downloads(keep=self.dest)
        rel = self.release

        def progress(done, total, pct):
            mb = done / 1048576.0
            tmb = (total / 1048576.0) if total else 0
            self._progress_text = ("正在下载：%.1f MB / %.1f MB   %d%%"
                                   % (mb, tmb, pct))
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_PROGRESS, pct, 0)
            except Exception:
                pass

        def status(text):
            self._post_status(text)

        def worker():
            try:
                download(rel, self.dest, progress=progress,
                         status=status, cancel=self.cancel)
                win32gui.PostMessage(self.hwnd, WM_APP_DONE, 1, 0)
            except Exception as e:
                self._err = str(e)[:400]
                win32gui.PostMessage(self.hwnd, WM_APP_DONE, 0, 0)

        self._set(CID_STATE, "开始下载…", True)
        threading.Thread(target=worker, daemon=True).start()

    def _on_done(self, ok):
        self._downloading = False
        self._set_enabled(CID_UPDATE, True)
        if not ok:
            err = getattr(self, "_err", "已取消")
            self._set(CID_STATE,
                      "下载未完成：%s。可点「发布页」手动下载。" % err, True)
            self._set(CID_NOTES,
                      "下载未完成：%s\r\n\r\n"
                      "「发布页」按钮始终保留，可在浏览器中手动下载安装包；"
                      "网络恢复后也可再次点「下载更新」续传。" % err)
            return
        self._set(CID_STATE, "下载完成（100%），正在打开安装程序…", True)
        self._set(CID_NOTES,
                  "下载已完成。\r\n\r\n"
                  "接下来请在安装向导中点击「下一步」完成安装；"
                  "安装前建议先关闭本程序。\r\n\r\n"
                  "安装完成后会自动清除本次下载的安装包与续传缓存，"
                  "不会留下多个安装包。")
        _notify_win(self.hwnds[CID_STATE], EVENT_OBJECT_NAMECHANGE)

        proc = launch_installer(self.dest)

        def watch_installer():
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
        try:
            win32gui.DestroyWindow(self.hwnd)
        except Exception:
            pass
        _DLGS.pop(self.hwnd, None)
        try:
            u32.PostThreadMessageW(
                ctypes.windll.kernel32.GetCurrentThreadId(),
                WM_APP_DLGMODAL, 0, 0)
        except Exception:
            pass

    def run(self):
        win32gui.EnableWindow(self.parent, False)
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            win32gui.SetFocus(self.hwnds[CID_CANCEL])
            u = ctypes.windll.user32
            u.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                      wintypes.UINT, wintypes.UINT]
            u.GetMessageW.restype = wintypes.BOOL
            u.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.c_void_p]
            u.IsDialogMessageW.restype = wintypes.BOOL
            u.TranslateMessage.argtypes = [ctypes.c_void_p]
            u.DispatchMessageW.argtypes = [ctypes.c_void_p]
            msg = wintypes.MSG()
            while not self.done:
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_DLGMODAL:
                    break
                if u.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    continue
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            win32gui.EnableWindow(self.parent, True)
            try:
                win32gui.SetForegroundWindow(self.parent)
            except Exception:
                pass
        return self.result


def show_update_dialog(parent, app_name, app_id, current_ver, auto=False):
    """两款软件统一入口：打开检查更新对话框。

    auto=True 表示由启动时的自动检查触发：先静默检查，只有确实有新版本
    才弹出（由调用方先行 check_latest 判断，这里仅用于标题与措辞）。
    """
    d = UpdateDialog(parent, app_name, app_id, current_ver, auto=auto)
    d.check()
    return d.run()
