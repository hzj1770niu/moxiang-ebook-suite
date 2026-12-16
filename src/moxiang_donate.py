# -*- coding: utf-8 -*-
"""墨香系列软件 —— 共用「打赏作者」窗口（转换工坊 / 阅读器）。

设计要点：
1. 打开即并排显示微信赞赏码与支付宝收款码，两张码都随安装包分发，
   不联网、不弹浏览器、不收集任何信息，纯本地图片。
2. 两张收款码各是一个独立的 Tab 停靠点（位图按钮）：Tab 聚焦后按回车或
   空格、或用鼠标点击，都把对应的码全屏放大，微信与支付宝行为一致；
   另有微信 / 支付宝入口按钮在窗口内放大显示，「两张并排」回到默认视图。
3. 全部 Win32 原生控件，走 IsDialogMessageW 保证 Tab / Shift+Tab / 回车，
   控件名与帮助文本用标准动态注解暴露给 NVDA / 争渡 / 讲述人。
4. 模态循环自带残留消息清理与兜底销毁，不会留下「窗口还在却没人处理按键」
   的僵尸窗口（与更新窗口同一套防卡死约定）。

本模块不依赖两个软件各自的对话框框架，两款软件都直接调用
show_donate_dialog(parent, app_name)。
"""
from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import traceback
import win32con
import win32gui
from ctypes import wintypes
from pathlib import Path

u32 = ctypes.windll.user32

# 与阅读器 / 工坊 / 更新模块的 WM_APP 消息号错开，避免模态循环误判退出。
WM_APP_QUIT = 0x8000 + 91
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_NAMECHANGE = 0x800C
OBJID_CLIENT = 0xFFFFFFFC
STM_SETIMAGE = 0x0172
STM_GETIMAGE = 0x0173
BM_SETIMAGE = 0x00F7
BM_GETIMAGE = 0x00F6
IMAGE_BITMAP = 0
LR_LOADFROMFILE = 0x10
# 与全屏查看器一致：放大页关闭后投递的线程消息，外层模态循环直接跳过。
WM_APP_QUIT_QR = 0x8000 + 93

CID_WECHAT = 3001
CID_ALIPAY = 3002
CID_BOTH = 3003
CID_OPEN = 3004
CID_CLOSE = 3005
CID_QR_WX = 3011
CID_QR_ZFB = 3012
CID_INFO = 3020
CID_TITLE = 3021

_CLASS = "MoxiangDonateDialog"
_REGISTERED = []
_DLGS = {}
_ACTIVE = []

W, H = 780, 680
DATA = Path(__file__).resolve().parent / "data"

# 打赏性质声明：两款软件的打赏窗口、入口按钮、关于窗口、帮助文档统一引用，
# 避免各处措辞漂移；读屏用户打开打赏窗口时会整段主动播报一次。
DISCLAIMER = ("本软件免费开放使用。赞赏纯属自愿，不解锁任何功能，"
              "不提供服务承诺。您的支持，是持续维护更新的动力。")
DISCLAIMER_LINES = ("本软件免费开放使用。赞赏纯属自愿，\r\n"
                    "不解锁任何功能，不提供服务承诺。\r\n"
                    "您的支持，是持续维护更新的动力。")
BRIEF = "本软件免费开放使用，赞赏纯属自愿，不解锁任何功能，也不提供服务承诺。"
# 可聚焦的声明文字：做成只读多行文字框，读屏焦点能落上去、方向键逐行逐字朗读，
# 而不是只能靠一次性播报或对象导航去找的静态文本。措辞包含用户指定的
# 「赞赏纯属自愿，不解锁任何功能」与「感谢支持。」。
FOCUS_LINES = ("本软件免费开放使用。赞赏纯属自愿，不解锁任何功能，\r\n"
               "不提供服务承诺。您的支持，是持续维护更新的动力。\r\n"
               "感谢支持。")
FOCUS_TEXT = FOCUS_LINES.replace("\r\n", "")
# 只读文字框的方向/翻页键必须直接派发，交给 IsDialogMessageW 会被当作
# 对话框导航键吞掉，读屏就翻不了这几行文字（与更新窗口同一套约定）。
_EDIT_NAV_KEYS = frozenset((
    win32con.VK_UP, win32con.VK_DOWN, win32con.VK_LEFT, win32con.VK_RIGHT,
    win32con.VK_HOME, win32con.VK_END, win32con.VK_PRIOR, win32con.VK_NEXT,
))
WX_SMALL = DATA / "donate_wechat_small.bmp"
WX_LARGE = DATA / "donate_wechat_large.bmp"
ZFB_SMALL = DATA / "donate_alipay_small.bmp"
ZFB_LARGE = DATA / "donate_alipay_large.bmp"


def _say(text):
    """主动播报：优先 NVDA 控制器，退回标准 WinEvent。"""
    try:
        import moxiang_speech
        if moxiang_speech.nvda_say(text):
            return True
    except Exception:
        pass
    try:
        d = _active_dialog()
        if d:
            u32.NotifyWinEvent(EVENT_OBJECT_NAMECHANGE, d.hwnds[CID_INFO],
                               OBJID_CLIENT, 0)
    except Exception:
        pass
    return False


def _notify_focus(hwnd):
    """SetFocus 后主动发一次焦点事件，读屏会立刻朗读该只读文字框的内容。"""
    try:
        u32.NotifyWinEvent.argtypes = [wintypes.DWORD, wintypes.HWND,
                                       ctypes.c_long, ctypes.c_long]
        u32.NotifyWinEvent(EVENT_OBJECT_FOCUS, hwnd, OBJID_CLIENT, 0)
    except Exception:
        pass


def _annotate(hwnd, name, help_text=""):
    try:
        import moxiang_a11y as a11y
        a11y.annotate(hwnd, name=name, help_text=help_text)
    except Exception:
        pass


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


def _wndproc(hwnd, msg, wparam, lparam):
    d = _DLGS.get(hwnd)
    if d is not None:
        try:
            return d.on_msg(hwnd, msg, wparam, lparam)
        except Exception:
            try:
                with open(Path(tempfile.gettempdir()) / "moxiang_donate_err.log",
                          "a", encoding="utf-8") as f:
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


class DonateDialog:
    """打赏作者窗口：两张收款码 + Tab 可达的微信 / 支付宝入口按钮。"""

    def __init__(self, parent, app_name="墨香系列软件"):
        _register_class()
        self.parent = parent
        self.app_name = app_name
        self.done = False
        self.result = None
        self.mode = "both"
        self.hwnds = {}
        self._bitmaps = {}          # cid -> HBITMAP，关闭时逐个释放
        self._font = 0
        r = win32gui.GetWindowRect(parent)
        px, py = (r[0] + r[2]) // 2, (r[1] + r[3]) // 2
        ex = win32con.WS_EX_DLGMODALFRAME | win32con.WS_EX_CONTROLPARENT
        style = (win32con.WS_POPUP | win32con.WS_CAPTION |
                 win32con.WS_SYSMENU | win32con.WS_VISIBLE)
        self.hwnd = win32gui.CreateWindowEx(
            ex, _CLASS, "打赏作者 - " + app_name, style,
            px - W // 2, py - H // 2, W, H, parent, 0,
            win32gui.GetModuleHandle(None), None)
        _DLGS[self.hwnd] = self
        self._build()
        self._mode("both", speak=False)

    # ------------------------------------------------------------ 控件
    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0, tab=True):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tab and cls != "Static":
            base |= win32con.WS_TABSTOP
        h = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y, w, h, self.hwnd, cid,
            win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = h
        try:
            if not self._font:
                lf = win32gui.LOGFONT()
                lf.lfFaceName = "微软雅黑"
                lf.lfHeight = -13 * 96 // 72
                self._font = win32gui.CreateFontIndirect(lf)
            win32gui.SendMessage(h, win32con.WM_SETFONT, int(self._font), 1)
        except Exception:
            pass
        return h

    def _button(self, text, x, y, w, cid, default=False):
        return self._ctl("Button", text, x, y, w, 34, cid,
                         win32con.BS_DEFPUSHBUTTON if default
                         else win32con.BS_PUSHBUTTON)

    def _build(self):
        # 声明与状态都做成「只读文字框」而不是 Static：Static 无法获得系统
        # 焦点，读屏只能靠对象导航去找；只读 Edit 有 WS_TABSTOP，Tab 能走到、
        # 方向键能逐行逐字朗读，正好满足「打开二维码后读屏能聚焦到这些文字」。
        self._ctl("Edit", FOCUS_LINES,
                  20, 12, 740, 68, CID_TITLE,
                  win32con.ES_READONLY | win32con.ES_MULTILINE)
        self._ctl("Edit", "", 20, 84, 740, 26, CID_INFO,
                  win32con.ES_READONLY | win32con.ES_AUTOHSCROLL)
        # 位图按钮而不是静态框：WS_TABSTOP + 系统焦点，两张码各占一个独立
        # Tab 停靠点；回车 / 空格 / 鼠标点击都发 WM_COMMAND 走全屏放大。
        wx = self._ctl("Button", "", 40, 116, 300, 300, CID_QR_WX,
                       win32con.BS_BITMAP)
        zfb = self._ctl("Button", "", 420, 116, 300, 309, CID_QR_ZFB,
                        win32con.BS_BITMAP)
        y = 606
        self._button("微信赞赏(&W)", 20, y, 130, CID_WECHAT, default=True)
        self._button("支付宝打赏(&Z)", 158, y, 140, CID_ALIPAY)
        self._button("两张并排(&B)", 306, y, 120, CID_BOTH)
        self._button("用图片查看器打开(&V)", 434, y, 180, CID_OPEN)
        self._button("关闭(&C)", 622, y, 138, CID_CLOSE)
        _annotate(self.hwnds[CID_TITLE], "打赏声明文字：免费与自愿，可逐行朗读",
                  DISCLAIMER + " 感谢支持。这是一个只读文字框，"
                  "用上下左右方向键可逐行逐字朗读；按 Tab 依次到打赏状态、"
                  "微信赞赏码、支付宝收款码与各按钮。收款码上按回车全屏放大。")
        _annotate(self.hwnds[CID_INFO], "打赏状态文字：可聚焦朗读",
                  "只读文字框，显示当前收款码与扫码方法；切换时主动朗读，"
                  "按 Tab 到微信赞赏码。")
        _annotate(wx, "微信赞赏码，按回车全屏放大",
                  "独立 Tab 停靠点；回车或空格全屏放大，白底黑色大码便于扫码；"
                  "鼠标点击同样生效。微信『扫一扫』或长按识别。")
        _annotate(zfb, "支付宝收款码，按回车全屏放大",
                  "独立 Tab 停靠点；回车或空格全屏放大，白底黑色大码便于扫码；"
                  "鼠标点击同样生效。支付宝『扫一扫』或『相册』识别。")
        for cid, name, help_text in (
                (CID_WECHAT, "微信赞赏入口",
                 "按钮：按回车在窗口内放大微信赞赏码，并播报扫码方法；"
                 "全屏放大请 Tab 到微信赞赏码。" + BRIEF),
                (CID_ALIPAY, "支付宝打赏入口",
                 "按钮：按回车在窗口内放大支付宝收款码，并播报扫码方法；"
                 "全屏放大请 Tab 到支付宝收款码。" + BRIEF),
                (CID_BOTH, "两张并排",
                 "按钮：按回车恢复默认视图，同时显示微信赞赏码与支付宝收款码。"),
                (CID_OPEN, "用图片查看器打开",
                 "按钮：按回车用系统图片查看器打开当前收款码，方便放大或另存到手机。"),
                (CID_CLOSE, "关闭",
                 "按钮：按回车或按 Esc 关闭打赏窗口，回到软件主界面。")):
            _annotate(self.hwnds[cid], name, help_text)

    # ------------------------------------------------------------ 位图
    def _load_bitmap(self, cid, path, x, y, w, h):
        hwnd = self.hwnds[cid]
        win32gui.SetWindowPos(hwnd, 0, x, y, w, h,
                              win32con.SWP_NOZORDER | win32con.SWP_SHOWWINDOW)
        if not path.is_file():
            return False
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(path), IMAGE_BITMAP, 0, 0, LR_LOADFROMFILE)
            if not hbmp:
                return False
            u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, ctypes.c_void_p]
            u32.SendMessageW.restype = ctypes.c_ssize_t
            # 按钮位图用 BM_SETIMAGE（静态框才用 STM_SETIMAGE）
            set_msg = (BM_SETIMAGE if win32gui.GetClassName(hwnd) == "Button"
                       else STM_SETIMAGE)
            old = u32.SendMessageW(hwnd, set_msg, IMAGE_BITMAP,
                                   ctypes.c_void_p(hbmp))
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
            self._bitmaps[cid] = hbmp
            win32gui.InvalidateRect(hwnd, None, True)
            return True
        except Exception:
            return False

    def _release_bitmaps(self):
        for cid in (CID_QR_WX, CID_QR_ZFB):
            try:
                hwnd = self.hwnds[cid]
                is_btn = win32gui.GetClassName(hwnd) == "Button"
                get_msg = BM_GETIMAGE if is_btn else STM_GETIMAGE
                set_msg = BM_SETIMAGE if is_btn else STM_SETIMAGE
                u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                            wintypes.WPARAM, wintypes.LPARAM]
                u32.SendMessageW.restype = ctypes.c_ssize_t
                old = u32.SendMessageW(hwnd, get_msg, IMAGE_BITMAP, 0)
                if old:
                    u32.SendMessageW(hwnd, set_msg, IMAGE_BITMAP, 0)
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
            except Exception:
                pass
        self._bitmaps.clear()

    def _set_info(self, text, speak=True):
        try:
            win32gui.SendMessage(self.hwnds[CID_INFO], win32con.WM_SETTEXT, 0,
                                 text)
        except Exception:
            pass
        if speak:
            _say(text)

    def _mode(self, mode, speak=True):
        self.mode = mode
        if mode == "wechat":
            win32gui.ShowWindow(self.hwnds[CID_QR_ZFB], win32con.SW_HIDE)
            ok = self._load_bitmap(CID_QR_WX, WX_LARGE, 160, 116, 440, 440)
            text = ("已放大微信赞赏码：请用微信『扫一扫』对准屏幕，"
                    "或长按识别这张小程序码给作者赞赏。"
                    "点「两张并排」可同时看到支付宝收款码。")
        elif mode == "alipay":
            win32gui.ShowWindow(self.hwnds[CID_QR_WX], win32con.SW_HIDE)
            ok = self._load_bitmap(CID_QR_ZFB, ZFB_LARGE, 160, 116, 440, 453)
            text = ("已放大支付宝收款码：请打开支付宝『扫一扫』，"
                    "或点「用图片查看器打开」保存后从『相册』识别。"
                    "点「两张并排」可同时看到微信赞赏码。")
        else:
            ok1 = self._load_bitmap(CID_QR_WX, WX_SMALL, 40, 116, 300, 300)
            ok2 = self._load_bitmap(CID_QR_ZFB, ZFB_SMALL, 420, 116, 300, 309)
            ok = ok1 and ok2
            text = ("两张收款码并排：左微信赞赏码，右支付宝收款码。"
                    "Tab 到任一收款码按回车可全屏放大。")
        if not ok:
            text = ("收款码图片没有找到，可能安装不完整。"
                    "可点「用图片查看器打开」查看程序目录 data 下的图片，"
                    "或到项目主页留言联系作者。")
        self._set_info(text, speak=speak)

    # ------------------------------------------------------------ 焦点
    # 与窗口创建顺序一致：声明文字 → 状态文字 → 微信赞赏码 → 支付宝收款码 →
    # 微信赞赏 → 支付宝打赏 → …；两张码各占一个独立 Tab 停靠点。
    _TAB_ORDER = (CID_TITLE, CID_INFO, CID_QR_WX, CID_QR_ZFB,
                  CID_WECHAT, CID_ALIPAY, CID_BOTH, CID_OPEN, CID_CLOSE)

    def _tab_target(self, cid, shift=False):
        try:
            i = self._TAB_ORDER.index(cid)
        except ValueError:
            return CID_QR_WX
        n = len(self._TAB_ORDER)
        for k in range(1, n + 1):
            j = (i - k if shift else i + k) % n
            h = self.hwnds.get(self._TAB_ORDER[j])
            # 单张放大视图里另一张码被隐藏，隐藏控件不能成为 Tab 目标。
            if (h and win32gui.IsWindowEnabled(h)
                    and win32gui.IsWindowVisible(h)):
                return self._TAB_ORDER[j]
        return 0

    def _focus_control(self, cid):
        h = self.hwnds.get(cid)
        if not h:
            return False
        try:
            win32gui.SetFocus(h)
            _notify_focus(h)
            return True
        except Exception:
            return False

    # ------------------------------------------------------------ 消息
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_CTLCOLORSTATIC:
            # 只读文字框默认画成白色输入框，容易被误认为「整页被框住」；
            # 把背景刷成对话框底色，视觉上就是普通文字，但焦点/朗读能力不变。
            if int(lparam or 0) in (int(self.hwnds.get(CID_TITLE) or 0),
                                    int(self.hwnds.get(CID_INFO) or 0)):
                try:
                    gdi = ctypes.windll.gdi32
                    gdi.SetBkColor(int(wparam),
                                   u32.GetSysColor(win32con.COLOR_BTNFACE))
                    u32.GetSysColorBrush.restype = ctypes.c_void_p
                    return int(u32.GetSysColorBrush(win32con.COLOR_BTNFACE) or 0)
                except Exception:
                    pass
        if msg == win32con.WM_COMMAND:
            cid = wparam & 0xFFFF
            if cid in (CID_QR_WX, CID_QR_ZFB):
                self._open_full_qr(cid)
                return 0
            if cid == CID_WECHAT:
                self._mode("wechat")
                return 0
            if cid == CID_ALIPAY:
                self._mode("alipay")
                return 0
            if cid == CID_BOTH:
                self._mode("both")
                return 0
            if cid == CID_OPEN:
                self._open_viewer()
                return 0
            if cid in (CID_CLOSE, 2):   # 2 = IDCANCEL（Esc 经 IsDialogMessageW 转换）
                self.close()
                return 0
        elif msg == win32con.WM_KEYDOWN and (wparam & 0xFFFF) == win32con.VK_ESCAPE:
            self.close()
            return 0
        elif msg == win32con.WM_CLOSE:
            self.close()
            return 0
        elif msg == win32con.WM_DESTROY:
            _DLGS.pop(hwnd, None)
            if not self.done:
                self.done = True
                try:
                    u32.PostThreadMessageW(
                        ctypes.windll.kernel32.GetCurrentThreadId(),
                        WM_APP_QUIT, 0, 0)
                except Exception:
                    pass
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _qr_speak(self, text):
        """全屏放大页播报：优先 NVDA 控制器，失败回退标准 WinEvent。"""
        try:
            import moxiang_speech
            if moxiang_speech.nvda_say(text):
                return
        except Exception:
            pass
        _say(text)

    def _open_full_qr(self, cid):
        """Tab 聚焦任一收款码后按回车 / 空格，或鼠标点击，全屏放大该码。

        微信与支付宝走完全相同的查看器：白底黑色大码与大字，Esc、点击大码
        或「返回打赏窗口」按钮都能关闭，关闭后焦点归还到刚才那张码。
        """
        if self.done:
            return
        wechat = (cid == CID_QR_WX)
        path = WX_LARGE if wechat else ZFB_LARGE
        if not path.is_file():
            path = WX_SMALL if wechat else ZFB_SMALL
        if not path.is_file():
            self._set_info("收款码图片没有找到，可能安装不完整。")
            return
        name = "微信赞赏码" if wechat else "支付宝收款码"
        try:
            from moxiang_qr_viewer import ImageFullscreenViewer
            ImageFullscreenViewer(
                parent=self.hwnd, caption=name, image_path=path,
                speak=self._qr_speak,
                return_focus=self.hwnds[cid],
                tip_text="白底黑字：按 Esc 返回打赏窗口；Tab 可到返回按钮；"
                         "点击大二维码亦可返回。",
                open_text=(name + "已全屏放大：白底黑色大码与大字。"
                           "扫码对准屏幕中央；按 Esc 返回打赏窗口。"),
                back_text="已返回打赏窗口，二维码恢复原大小。",
            ).show()
        except Exception as e:
            self._set_info("全屏放大失败：%s" % str(e)[:80])

    def _open_viewer(self):
        p = (WX_LARGE if self.mode != "alipay" else ZFB_LARGE)
        if not p.is_file():
            p = (WX_SMALL if self.mode != "alipay" else ZFB_SMALL)
        try:
            ctypes.windll.shell32.ShellExecuteW(None, "open", str(p),
                                                None, None, 1)
            self._set_info("已用系统图片查看器打开当前收款码，"
                           "可放大或另存到手机后用微信 / 支付宝的『相册』识别。")
        except Exception:
            self._set_info("打开图片查看器失败，收款码图片在程序目录的 data 文件夹里。")

    def close(self, result=None):
        if self.done:
            return
        self.done = True
        self.result = result
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_QUIT, 0, 0)
        except Exception:
            pass
        try:
            self._release_bitmaps()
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
        # 清掉上一次关闭可能残留的线程级退出消息，避免模态循环提前退出。
        u.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT, wintypes.UINT]
        while u.PeekMessageW(ctypes.byref(msg), None,
                             WM_APP_QUIT, WM_APP_QUIT, 1):
            pass
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            try:
                win32gui.SetForegroundWindow(self.hwnd)
            except Exception:
                pass
            # 二维码显示以后，焦点先落在「赞赏纯属自愿，不解锁任何功能」
            # 这段声明文字上：读屏一打开就朗读它，方向键可逐行逐字读。
            self._focus_control(CID_TITLE)
            _say(DISCLAIMER + " 感谢支持。打赏窗口已打开，焦点在打赏声明文字上，"
                 "用方向键可逐行朗读；按 Tab 依次到打赏状态、微信赞赏码、"
                 "支付宝收款码，收款码上按回车全屏放大；按 Esc 关闭。")
            u.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                      wintypes.UINT, wintypes.UINT]
            u.GetMessageW.restype = wintypes.BOOL
            u.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.c_void_p]
            u.IsDialogMessageW.restype = wintypes.BOOL
            u.TranslateMessage.argtypes = [ctypes.c_void_p]
            u.DispatchMessageW.argtypes = [ctypes.c_void_p]
            text_ctrls = (int(self.hwnds.get(CID_TITLE) or 0),
                          int(self.hwnds.get(CID_INFO) or 0))
            qr_btns = (int(self.hwnds.get(CID_QR_WX) or 0),
                       int(self.hwnds.get(CID_QR_ZFB) or 0))
            while not self.done and win32gui.IsWindow(self.hwnd):
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_QUIT:
                    if self.done:
                        break
                    continue
                if msg.message == WM_APP_QUIT_QR:
                    # 全屏放大页关闭后留下的线程消息，直接丢弃。
                    continue
                kh = int(msg.hWnd or 0)
                kv = int(msg.wParam or 0)
                # 收款码按钮上的回车 / 空格必须在 IsDialogMessageW 之前拦下，
                # 否则回车会被默认按钮「微信赞赏」吞掉，放大不了二维码。
                if (msg.message == win32con.WM_KEYDOWN
                        and kv in (win32con.VK_RETURN, win32con.VK_SPACE)
                        and kh in qr_btns):
                    self._open_full_qr(win32gui.GetDlgCtrlID(kh))
                    continue
                # 只读文字框的方向/翻页键直接派发，别让 IsDialogMessageW
                # 当对话框导航键吞掉，否则读屏无法逐行朗读声明文字。
                if (msg.message == win32con.WM_KEYDOWN
                        and kv in _EDIT_NAV_KEYS and kh in text_ctrls):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                    continue
                # 只读多行 Edit 上的 Tab 在部分系统不会被移走焦点，
                # 显式按声明→状态→微信→支付宝→…的顺序切换。
                if (msg.message == win32con.WM_KEYDOWN
                        and kv == win32con.VK_TAB and kh in text_ctrls):
                    u.GetKeyState.argtypes = [ctypes.c_int]
                    u.GetKeyState.restype = ctypes.c_short
                    shift = bool(u.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                    self._focus_control(
                        self._tab_target(win32gui.GetDlgCtrlID(kh), shift))
                    continue
                if u.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    continue
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            win32gui.EnableWindow(self.parent, True)
            if win32gui.IsWindow(self.hwnd):
                self.done = True
                try:
                    self._release_bitmaps()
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


def show_donate_dialog(parent, app_name="墨香系列软件"):
    """两款软件统一入口；已有窗口时只把焦点还给它，不重复弹窗。"""
    cur = _active_dialog()
    if cur is not None:
        try:
            win32gui.SetForegroundWindow(cur.hwnd)
            cur._focus_control(CID_TITLE)
        except Exception:
            pass
        return "already_open"
    d = DonateDialog(parent, app_name)
    _ACTIVE.append(d)
    try:
        return d.run()
    finally:
        try:
            _ACTIVE.remove(d)
        except Exception:
            pass
