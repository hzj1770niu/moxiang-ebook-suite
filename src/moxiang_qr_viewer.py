# -*- coding: utf-8 -*-
"""全屏二维码查看器（两款软件共用）。

引导页右侧的小二维码现在是一个可聚焦、可点击的按钮：读屏用 Tab 聚焦后按
回车或空格，低视力用户用鼠标点击，都能把二维码全屏放大。放大页是纯白背景
上的黑色大二维码与黑色大字，扫码容错大幅提高；全盲用户还能在放大页里
听读或复制完整访问地址，不必依赖对准二维码。

本模块只做显示与键盘/鼠标交互：不启动、不停止、不改动任何局域网服务，
放大与返回都不影响配对码、识别文字追加与照片接收。
"""
from __future__ import annotations

import moxiang_diag as _diag
import ctypes
import os
from ctypes import wintypes
from pathlib import Path

import win32api
import win32con
import win32gui

u32 = ctypes.windll.user32
g32 = ctypes.windll.gdi32

# 与两款软件各自的 WM_APP_QUIT / 打赏窗口 WM_APP_QUIT 都不冲突
WM_APP_QUIT_QR = 0x8000 + 93
BM_SETIMAGE = 0x00F7
STM_SETIMAGE = 0x0172
IMAGE_BITMAP = 0
EVENT_OBJECT_FOCUS = 0x8005
OBJID_CLIENT = 0xFFFFFFFC

CID_QR_BIG, CID_TITLE, CID_ADDR, CID_TIP = 3101, 3102, 3103, 3104
CID_COPY, CID_BACK = 3105, 3106
# 现成位图（打赏收款码）全屏查看器，控件号与引导页查看器错开。
CID_IMG_BIG, CID_IMG_TITLE, CID_IMG_TIP, CID_IMG_BACK = 3111, 3112, 3113, 3114

_CLASS = "MoxiangQrFullscreen"
_VIEWERS = {}
_REGISTERED = []
_COM_INITED = []


class _MSG(ctypes.Structure):
    # Windows x64 的 MSG 共 48 字节，末尾 lPrivate 不能漏
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


def _wndproc(hwnd, msg, wparam, lparam):
    obj = _VIEWERS.get(hwnd)
    if obj is not None:
        try:
            return obj.on_msg(hwnd, msg, wparam, lparam)
        except Exception:
            import traceback
            traceback.print_exc()
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def _register_class():
    if _REGISTERED:
        return
    g32.GetStockObject.argtypes = [ctypes.c_int]
    g32.GetStockObject.restype = ctypes.c_void_p
    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc = _wndproc
    wc.hInstance = win32gui.GetModuleHandle(None)
    wc.lpszClassName = _CLASS
    wc.hbrBackground = int(g32.GetStockObject(win32con.WHITE_BRUSH) or 0)
    wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
    wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
    try:
        win32gui.RegisterClass(wc)
    except win32gui.error as _e:
        _diag.swallow(_e, "moxiang_qr_viewer.py:78")
    _REGISTERED.append(True)


def _font(px, bold=False):
    """创建大字黑体；白色背景上的黑色文字需要足够字号才便于低视力阅读。"""
    try:
        g32.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.LPCWSTR]
        g32.CreateFontW.restype = ctypes.c_void_p
        h = g32.CreateFontW(-abs(int(px)), 0, 0, 0,
                            700 if bold else 400, 0, 0, 0,
                            win32con.DEFAULT_CHARSET, 0, 0, 0, 0,
                            "微软雅黑")
        return h or 0
    except Exception:
        return 0


def _set_font(hwnd, hfont):
    if hfont:
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, int(hfont), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:105")


def _notify_focus(hwnd):
    try:
        ctypes.windll.user32.NotifyWinEvent.argtypes = [
            wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long]
        ctypes.windll.user32.NotifyWinEvent.restype = None
        ctypes.windll.user32.NotifyWinEvent(
            EVENT_OBJECT_FOCUS, int(hwnd), OBJID_CLIENT, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_qr_viewer.py:116")


def _annotate(hwnd, name=None, help_text=None, shortcut=None):
    """控件名与帮助文本：读屏聚焦时朗读，兼容 NVDA / 争渡 / 讲述人。"""
    try:
        import moxiang_a11y as a11y
        a11y.annotate(hwnd, name=name, help_text=help_text,
                      shortcut=shortcut)
        return
    except Exception as _e:
        _diag.swallow(_e, "moxiang_qr_viewer.py:127")
    try:
        from comtypes import GUID
        from comtypes.client import GetModule, CreateObject
        import pythoncom
        if not _COM_INITED:
            pythoncom.CoInitialize()
            _COM_INITED.append(True)
        GetModule("oleacc.dll")
        from comtypes.gen import Accessibility as A
        svc = CreateObject(A.CAccPropServices, interface=A.IAccPropServices)
        for g, val in (("608D3DF8-8128-4A99-9768-CB8F978B7231", name),
                       ("C831E11F-44DB-4A99-9768-CB8F978B7231", help_text),
                       ("7D9BCEEE-7D1E-4979-9382-5180F4172C34", shortcut)):
            if val:
                svc.SetHwndPropStr(int(hwnd), OBJID_CLIENT, 0,
                                   GUID("{%s}" % g), str(val))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_qr_viewer.py:145")


class QrFullscreenViewer:
    """纯白背景上的黑色大二维码 + 黑色大字说明；Esc / 点击 / 按钮返回。"""

    def __init__(self, parent, caption, url, qr_fn, speak=None,
                 return_focus=None):
        """
        parent       引导页窗口（放大期间禁用）
        caption      窗口标题（任务栏/读屏窗口名）
        url          完整访问地址（含配对码）
        qr_fn        qrcode_bmp(text, path, box) 回调
        speak        (text) -> None，状态播报通道
        return_focus 关闭后归还焦点的控件句柄
        """
        self.parent = parent
        self.caption = caption
        self.url = url
        self.qr_fn = qr_fn
        self.speak = speak
        self.return_focus = return_focus
        self.done = False
        self.hwnd = 0
        self.hwnds = {}
        self._hbmp = 0
        self._fonts = []
        self._acc_bufs = []
        _register_class()

    # ---------- 控件 ----------
    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0,
             tabstop=True, font=0):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y, w, h, self.hwnd, cid,
            win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        if font:
            _set_font(hwnd, font)
        return hwnd

    def _build(self, sw, sh):
        self._fonts.append(_font(34, True))
        self._fonts.append(_font(24))
        self._fonts.append(_font(21))
        f_title, f_addr, f_tip = self._fonts

        # 大二维码：白底黑块，取屏幕短边约 68%，最高 860 像素
        box = max(220, min(int(sh * 0.68), int(sw * 0.50), 860))
        qy = max(76, (sh - box) // 2 - 18)
        qx = (sw - box) // 2
        # 大二维码也允许读屏用 Tab 聚焦朗读（Static 默认无 WS_TABSTOP）
        qr = self._ctl("Static", "", qx, qy, box, box, CID_QR_BIG,
                       win32con.SS_BITMAP | win32con.SS_NOTIFY,
                       tabstop=False)
        try:
            st = win32gui.GetWindowLong(qr, win32con.GWL_STYLE)
            win32gui.SetWindowLong(qr, win32con.GWL_STYLE,
                                   st | win32con.WS_TABSTOP)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:208")

        self._ctl("Static", self.caption + " · 全屏二维码",
                  24, 16, sw - 48, 52, CID_TITLE, win32con.SS_LEFT,
                  tabstop=False, font=f_title)

        st = win32con.ES_AUTOHSCROLL | win32con.ES_READONLY
        addr = self._ctl("Edit", self.url, 40, sh - 146, sw - 80, 38,
                         CID_ADDR, st, win32con.WS_EX_CLIENTEDGE,
                         font=f_addr)
        tip = "按 Esc 或点击二维码返回引导页，连接与配对不变。"
        ptip = self._ctl("Edit", tip, 40, sh - 100, sw - 340, 60,
                         CID_TIP, st | win32con.ES_MULTILINE,
                         win32con.WS_EX_CLIENTEDGE, font=f_tip)
        bw, bh = 130, 42
        c_copy = self._ctl("Button", "复制地址(&C)", sw - 290, sh - 100,
                           bw, bh, CID_COPY, win32con.BS_PUSHBUTTON,
                           font=f_tip)
        c_back = self._ctl("Button", "返回引导页(&B)", sw - 290, sh - 50,
                           bw, bh, CID_BACK, win32con.BS_DEFPUSHBUTTON,
                           font=f_tip)

        _annotate(qr, name="全屏二维码",
                  help_text="手机扫码即可打开上传页面。")
        _annotate(addr, name="访问地址",
                  help_text="完整访问地址，含配对码。")
        _annotate(ptip, name="使用说明")
        _annotate(c_copy, name="复制地址",
                  help_text="把完整地址写入剪贴板。")
        _annotate(c_back, name="返回引导页",
                  help_text="返回引导页，连接与配对不变。")
        self._load_qr(qr, box)
        return addr

    def _load_qr(self, hwnd, box):
        # 每个进程用唯一文件名，避免多开/残留进程共享同一路径时
        # 加载到过期二维码（旧配对码会让手机报「配对码不正确」）。
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_qr_fullscreen_%d.bmp" % os.getpid())
        try:
            ok = self.qr_fn(self.url, p, box)
        except Exception:
            ok = False
        if not ok:
            self._say("二维码生成失败，请返回引导页后使用「复制地址」。")
            return
        try:
            u32.LoadImageW.restype = ctypes.c_void_p
            u32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                       wintypes.UINT, ctypes.c_int,
                                       ctypes.c_int, wintypes.UINT]
            hbmp = u32.LoadImageW(None, str(p), IMAGE_BITMAP, box, box, 0x10)
            if hbmp:
                old = u32.SendMessageW(hwnd, STM_SETIMAGE, IMAGE_BITMAP,
                                       int(hbmp))
                self._hbmp = hbmp
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
        except Exception:
            # 位图加载失败必须留痕，不能被静默吞掉后显示一片空白
            import traceback
            traceback.print_exc()
            self._say("二维码图片加载失败，请返回引导页后使用「复制地址」。")

    def _say(self, text):
        try:
            if self.speak:
                self.speak(text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:276")

    # ---------- 消息 ----------
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            self.on_command(cid, win32api.HIWORD(wparam), lparam)
            return 0
        if msg == win32con.WM_CLOSE:
            self.close()
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.close()
            return 0
        # 白色背景上的黑色文字：静态文字与只读输入框统一刷白底黑字
        if msg in (win32con.WM_CTLCOLORSTATIC, win32con.WM_CTLCOLOREDIT):
            try:
                g32.SetTextColor.argtypes = [ctypes.c_void_p, wintypes.DWORD]
                g32.SetTextColor.restype = wintypes.DWORD
                g32.SetBkColor.argtypes = [ctypes.c_void_p, wintypes.DWORD]
                g32.SetBkColor.restype = wintypes.DWORD
                g32.SetTextColor(ctypes.c_void_p(wparam), 0x000000)
                g32.SetBkColor(ctypes.c_void_p(wparam), 0xFFFFFF)
                return int(g32.GetStockObject(win32con.WHITE_BRUSH) or 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_qr_viewer.py:301")
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _copy_url(self):
        """剪贴板可能被读屏或上传页面短暂占用，重试几次再放弃。"""
        import time
        import win32clipboard
        last = None
        for _ in range(4):
            try:
                win32clipboard.OpenClipboard(None)
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(
                        win32con.CF_UNICODETEXT, self.url)
                finally:
                    # CloseClipboard 偶发 1418（线程没有打开的剪贴板），
                    # 不能让它覆盖真正的复制结果
                    try:
                        win32clipboard.CloseClipboard()
                    except Exception:
                        pass
                return None
            except Exception as e:
                last = e
                time.sleep(0.07)
        return last

    def on_command(self, cid, code, lparam):
        if cid in (2, CID_BACK, CID_QR_BIG):  # IDCANCEL / 返回 / 点击大二维码
            self.close()
        elif cid == CID_COPY:
            err = self._copy_url()
            if err is None:
                self._say("地址已复制到剪贴板：" + self.url)
            else:
                self._say("复制失败：%s，可在地址框里按 Ctrl+C 复制。"
                          % str(err)[:80])

    # ---------- 生命周期 ----------
    def close(self):
        if self.done:
            return
        self.done = True
        try:
            if self._hbmp:
                u32.SendMessageW(self.hwnds[CID_QR_BIG], STM_SETIMAGE,
                                 IMAGE_BITMAP, 0)
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(self._hbmp))
                self._hbmp = 0
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:352")
        for hf in self._fonts:
            try:
                if hf:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(hf))
            except Exception:
                pass
        self._fonts = []
        try:
            win32gui.DestroyWindow(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:363")
        _VIEWERS.pop(self.hwnd, None)
        try:
            win32gui.EnableWindow(self.parent, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:368")
        try:
            if self.return_focus and win32gui.IsWindow(self.return_focus):
                win32gui.SetFocus(self.return_focus)
                _notify_focus(self.return_focus)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:374")
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT_QR, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:379")
        self._say("已返回引导页，二维码恢复原大小，连接与配对码不变。")

    def show(self):
        """嵌套在引导页模态循环里的全屏模态循环；关闭后回到引导页。"""
        if self.done:
            return
        # 清掉上一次关闭可能残留的退出消息，避免一打开就退
        try:
            u32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                         wintypes.UINT, wintypes.UINT,
                                         wintypes.UINT]
            m = _MSG()
            while u32.PeekMessageW(ctypes.byref(m), None,
                                   WM_APP_QUIT_QR, WM_APP_QUIT_QR, 1):
                pass
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:396")
        x = u32.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
        y = u32.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
        sw = u32.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN)
        sh = u32.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN)
        if sw < 400 or sh < 300:
            sw, sh = max(sw, 800), max(sh, 600)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST, _CLASS, self.caption + " · 全屏二维码",
            win32con.WS_POPUP | win32con.WS_VISIBLE,
            x, y, sw, sh, self.parent, 0,
            win32gui.GetModuleHandle(None), None)
        _VIEWERS[self.hwnd] = self
        first = self._build(sw, sh)
        win32gui.EnableWindow(self.parent, False)
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            win32gui.SetFocus(first)
            _notify_focus(first)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:416")
        self._say("二维码已全屏放大。按 Esc 返回。")

        u32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.restype = wintypes.BOOL
        u32.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.c_void_p]
        u32.IsDialogMessageW.restype = wintypes.BOOL
        u32.GetNextDlgTabItem.argtypes = [wintypes.HWND, wintypes.HWND,
                                          wintypes.BOOL]
        u32.GetNextDlgTabItem.restype = wintypes.HWND
        u32.GetKeyState.argtypes = [wintypes.INT]
        u32.GetKeyState.restype = ctypes.c_short
        msg = _MSG()
        try:
            while not self.done:
                r = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_QUIT_QR:
                    break
                # 与两款软件对话框一致：Tab 显式按 WS_TABSTOP 顺序跳，
                # 多行只读说明文字框上 IsDialogMessageW 不会走出来。
                if (msg.message == win32con.WM_KEYDOWN
                        and msg.wParam == win32con.VK_TAB):
                    prev = bool(u32.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                    nxt = u32.GetNextDlgTabItem(self.hwnd, msg.hwnd, prev)
                    if nxt and int(nxt) != int(msg.hwnd or 0):
                        win32gui.SetFocus(int(nxt))
                        _notify_focus(int(nxt))
                    continue
                # 焦点在只读地址/说明文字上按回车不关闭，避免刚放大就被退出
                if (msg.message == win32con.WM_KEYDOWN
                        and msg.wParam == win32con.VK_RETURN
                        and msg.hwnd in (self.hwnds.get(CID_ADDR),
                                         self.hwnds.get(CID_TIP))):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
                    continue
                if not u32.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if not self.done:
                self.close()


class _BITMAP(ctypes.Structure):
    _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG),
                ("bmHeight", wintypes.LONG), ("bmWidthBytes", wintypes.LONG),
                ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
                ("bmBits", ctypes.c_void_p)]


def _scaled_bitmap(path, box):
    """把现成 BMP 等比缩放到 box 内，返回 HBITMAP 与最终宽高。

    打赏码是安装包里分发的固定图片，不是由地址生成的二维码；等比缩放避免
    长方形图片被拉成正方形后影响扫码识别。
    """
    li = u32.LoadImageW
    li.restype = ctypes.c_void_p
    li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                   ctypes.c_int, ctypes.c_int, wintypes.UINT]
    h0 = li(None, str(path), IMAGE_BITMAP, 0, 0, 0x10)  # LR_LOADFROMFILE
    tw = th = box
    if h0:
        try:
            bm = _BITMAP()
            g32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                       ctypes.c_void_p]
            g32.GetObjectW.restype = ctypes.c_int
            if g32.GetObjectW(ctypes.c_void_p(h0), ctypes.sizeof(bm),
                              ctypes.byref(bm)) and bm.bmWidth > 0 \
                    and bm.bmHeight > 0:
                scale = min(float(box) / bm.bmWidth, float(box) / bm.bmHeight)
                tw = max(1, int(bm.bmWidth * scale))
                th = max(1, int(bm.bmHeight * scale))
        finally:
            ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(h0))
    return li(None, str(path), IMAGE_BITMAP, tw, th, 0x10), tw, th


class ImageFullscreenViewer:
    """全屏放大一张现成位图（打赏收款码）：白底黑码黑字，Esc/点击/按钮返回。

    与 QrFullscreenViewer 共用窗口类、消息泵与 WM_APP_QUIT_QR 退出约定，
    区别是不生成二维码、不显示访问地址，直接把 image_path 等比放大到屏幕短边。
    """

    def __init__(self, parent, caption, image_path, speak=None,
                 return_focus=None, tip_text="", open_text="", back_text=""):
        self.parent = parent
        self.caption = caption
        self.image_path = image_path
        self.speak = speak
        self.return_focus = return_focus
        self.tip_text = tip_text or "按 Esc 或点击二维码返回打赏窗口。"
        self.open_text = open_text or (caption + "已全屏放大。")
        self.back_text = back_text or "已返回打赏窗口。"
        self.done = False
        self.hwnd = 0
        self.hwnds = {}
        self._hbmp = 0
        self._fonts = []
        self._sw = self._sh = 0
        _register_class()

    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0,
             tabstop=True, font=0):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y, w, h, self.hwnd, cid,
            win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        if font:
            _set_font(hwnd, font)
        return hwnd

    def _build(self, sw, sh):
        self._sw, self._sh = sw, sh
        self._fonts.append(_font(34, True))
        self._fonts.append(_font(21))
        f_title, f_small = self._fonts
        box = max(220, min(int(sh * 0.68), int(sw * 0.50), 860))
        qy = max(76, (sh - box) // 2 - 18)
        qx = (sw - box) // 2
        qr = self._ctl("Static", "", qx, qy, box, box, CID_IMG_BIG,
                       win32con.SS_BITMAP | win32con.SS_NOTIFY,
                       tabstop=False)
        try:
            st = win32gui.GetWindowLong(qr, win32con.GWL_STYLE)
            win32gui.SetWindowLong(qr, win32con.GWL_STYLE,
                                   st | win32con.WS_TABSTOP)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:553")
        self._ctl("Static", self.caption + " · 全屏放大",
                  24, 16, sw - 48, 52, CID_IMG_TITLE, win32con.SS_LEFT,
                  tabstop=False, font=f_title)
        st = win32con.ES_AUTOHSCROLL | win32con.ES_READONLY | win32con.ES_MULTILINE
        tip = self._ctl("Edit", self.tip_text, 40, sh - 100, sw - 340, 60,
                        CID_IMG_TIP, st, win32con.WS_EX_CLIENTEDGE,
                        font=f_small)
        back = self._ctl("Button", "返回打赏窗口(&B)", sw - 290, sh - 100,
                         200, 42, CID_IMG_BACK, win32con.BS_DEFPUSHBUTTON,
                         font=f_small)
        _annotate(qr, name=self.caption + "：全屏二维码")
        _annotate(tip, name="使用说明")
        _annotate(back, name="返回打赏窗口",
                  help_text="关闭放大页，原窗口状态不变。")
        self._load_image(qr, box)
        return tip

    def _load_image(self, hwnd, box):
        try:
            hbmp, tw, th = _scaled_bitmap(self.image_path, box)
            if not hbmp:
                self._say("收款码图片加载失败，请返回打赏窗口。")
                return
            # 位图可能不是正方形，按等比缩放后的实际宽高重新居中摆放。
            qx = max(0, (self._sw - tw) // 2)
            qy = max(76, (self._sh - th) // 2 - 18)
            win32gui.SetWindowPos(hwnd, 0, qx, qy, tw, th,
                                  win32con.SWP_NOZORDER)
            u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, ctypes.c_void_p]
            u32.SendMessageW.restype = ctypes.c_ssize_t
            old = u32.SendMessageW(hwnd, STM_SETIMAGE, IMAGE_BITMAP,
                                   ctypes.c_void_p(hbmp))
            self._hbmp = hbmp
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
            win32gui.InvalidateRect(hwnd, None, True)
        except Exception:
            import traceback
            traceback.print_exc()
            self._say("收款码图片加载失败，请返回打赏窗口。")

    def _say(self, text):
        try:
            if self.speak:
                self.speak(text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:601")

    # ---------- 消息 ----------
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            if cid in (2, CID_IMG_BACK, CID_IMG_BIG):
                self.close()
            return 0
        if msg == win32con.WM_CLOSE:
            self.close()
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.close()
            return 0
        if msg in (win32con.WM_CTLCOLORSTATIC, win32con.WM_CTLCOLOREDIT):
            try:
                g32.SetTextColor.argtypes = [ctypes.c_void_p, wintypes.DWORD]
                g32.SetTextColor.restype = wintypes.DWORD
                g32.SetBkColor.argtypes = [ctypes.c_void_p, wintypes.DWORD]
                g32.SetBkColor.restype = wintypes.DWORD
                g32.SetTextColor(ctypes.c_void_p(wparam), 0x000000)
                g32.SetBkColor(ctypes.c_void_p(wparam), 0xFFFFFF)
                return int(g32.GetStockObject(win32con.WHITE_BRUSH) or 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_qr_viewer.py:626")
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def close(self):
        if self.done:
            return
        self.done = True
        try:
            if self._hbmp:
                u32.SendMessageW(self.hwnds[CID_IMG_BIG], STM_SETIMAGE,
                                 IMAGE_BITMAP, 0)
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(self._hbmp))
                self._hbmp = 0
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:640")
        for hf in self._fonts:
            try:
                if hf:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(hf))
            except Exception:
                pass
        self._fonts = []
        try:
            win32gui.DestroyWindow(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:651")
        _VIEWERS.pop(self.hwnd, None)
        try:
            win32gui.EnableWindow(self.parent, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:656")
        try:
            if self.return_focus and win32gui.IsWindow(self.return_focus):
                win32gui.SetFocus(self.return_focus)
                _notify_focus(self.return_focus)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:662")
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT_QR, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:667")
        self._say(self.back_text)

    def show(self):
        """嵌套在打赏窗口模态循环里的全屏模态循环；关闭后回到打赏窗口。"""
        if self.done:
            return
        try:
            u32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                         wintypes.UINT, wintypes.UINT,
                                         wintypes.UINT]
            m = _MSG()
            while u32.PeekMessageW(ctypes.byref(m), None,
                                   WM_APP_QUIT_QR, WM_APP_QUIT_QR, 1):
                pass
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:683")
        x = u32.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
        y = u32.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
        sw = u32.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN)
        sh = u32.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN)
        if sw < 400 or sh < 300:
            sw, sh = max(sw, 800), max(sh, 600)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST, _CLASS, self.caption + " · 全屏放大",
            win32con.WS_POPUP | win32con.WS_VISIBLE,
            x, y, sw, sh, self.parent, 0,
            win32gui.GetModuleHandle(None), None)
        _VIEWERS[self.hwnd] = self
        first = self._build(sw, sh)
        win32gui.EnableWindow(self.parent, False)
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            win32gui.SetFocus(first)
            _notify_focus(first)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_qr_viewer.py:703")
        self._say(self.open_text)

        u32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.restype = wintypes.BOOL
        u32.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.c_void_p]
        u32.IsDialogMessageW.restype = wintypes.BOOL
        u32.GetNextDlgTabItem.argtypes = [wintypes.HWND, wintypes.HWND,
                                          wintypes.BOOL]
        u32.GetNextDlgTabItem.restype = wintypes.HWND
        u32.GetKeyState.argtypes = [wintypes.INT]
        u32.GetKeyState.restype = ctypes.c_short
        msg = _MSG()
        try:
            while not self.done:
                r = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_QUIT_QR:
                    break
                if (msg.message == win32con.WM_KEYDOWN
                        and msg.wParam == win32con.VK_TAB):
                    prev = bool(u32.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                    nxt = u32.GetNextDlgTabItem(self.hwnd, msg.hwnd, prev)
                    if nxt and int(nxt) != int(msg.hwnd or 0):
                        win32gui.SetFocus(int(nxt))
                        _notify_focus(int(nxt))
                    continue
                # 焦点在只读说明文字上按回车不关闭，避免刚放大就被退出
                if (msg.message == win32con.WM_KEYDOWN
                        and msg.wParam == win32con.VK_RETURN
                        and msg.hwnd == self.hwnds.get(CID_IMG_TIP)):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
                    continue
                if not u32.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if not self.done:
                self.close()
