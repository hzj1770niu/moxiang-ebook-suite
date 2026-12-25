# -*- coding: utf-8 -*-
"""电子书阅读器 - 原生对话框：选项卡设置、书签列表、书库。

全部使用 Win32 原生控件（SysTabControl32 / ListBox / Button / Edit / Static），
由 IsDialogMessageW 处理 Tab 轮转与默认按钮，MSAA/UIA 无障碍树天然可读，
任何读屏软件都能逐项朗读。设置页用真正的「选项卡」形式切换。
"""
import moxiang_diag as _diag
import moxiang_ui_common as _uic
import os
import sys
import re
import ctypes
import queue
import threading
from ctypes import wintypes
from pathlib import Path

import win32gui
import win32con
import win32api

import moxiang_reader_data as data

u32 = ctypes.windll.user32
u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM]
u32.SendMessageW.restype = ctypes.c_ssize_t
# 64 位下 HWND 是指针宽度，不声明会被截断成 32 位导致 SetFocus 静默失败
u32.SetFocus.argtypes = [wintypes.HWND]
u32.SetFocus.restype = wintypes.HWND
# 对话框关闭后投递「焦点交回正文」消息：HWND 同样是指针宽度，必须声明，
# 否则 64 位句柄被截断，消息投递静默失败、焦点仍停在已关闭的对话框上。
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM]
u32.PostMessageW.restype = wintypes.BOOL

# 列表连选/全选/删除后主动通知读屏，否则用户只能听到状态栏的条数，
# 不知道具体选中了哪些条目。
_notify = u32.NotifyWinEvent
_notify.argtypes = [wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long]
EVENT_OBJECT_SELECTION = 0x8006   # 0x8004 是 EVENT_OBJECT_REORDER
EVENT_OBJECT_FOCUS = 0x8005
_ACTIVATE_TIMER_ID = 0x4D31   # 模态对话框「前台/焦点守卫」定时器
OBJID_CLIENT = 0xFFFFFFFC


def notify_a11y(hwnd, event=EVENT_OBJECT_SELECTION, child=0):
    try:
        _notify(event, hwnd, OBJID_CLIENT, child)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_ui.py:49")

WM_NOTIFY = 0x004E
# 对话框模态循环的退出信号。绝不能用 WM_APP+1（0x8001）：主窗口用它投递
# 「语音库列表加载完成」（见 moxiang_reader.main 的 _load_voices），
# 撞号时模态循环 GetMessageW 一取到这条窗口消息就误判为退出，
# 表现为新对话框刚打开就「已关闭」但窗口还留在屏幕上。
WM_APP_QUIT = 0x8000 + 90
# 主窗口在文档加载/窗口激活时投递的「把焦点交回正文」消息号（WM_APP+2）。
# 模态对话框运行期间必须拦截它：该消息是对父窗口 hwnd 投递的，模态循环
# 的 GetMessageW(None) 会取到并照常派发给父窗口过程，正文随即抢走焦点，
# 表现为「设置对话框开着，读屏只读到标题，Tab 全落在正文里，切不进控件」。
WM_APP_FOCUS_BODY = 0x8000 + 2
# 多行编辑框内部导航键：必须直接派发给 Edit，不能交给 IsDialogMessageW
# 当对话框导航键吃掉，否则按方向键时光标不能逐行移动。
_EDIT_NAV_KEYS = frozenset((
    win32con.VK_UP, win32con.VK_DOWN, win32con.VK_LEFT, win32con.VK_RIGHT,
    win32con.VK_HOME, win32con.VK_END,
    win32con.VK_PRIOR, win32con.VK_NEXT, win32con.VK_RETURN))
TCM_INSERTITEMW = 0x133E
TCM_GETCURSEL = 0x130B
TCM_SETCURSEL = 0x130C
TCIF_TEXT = 0x0001
TCN_SELCHANGE = -551
LBN_DBLCLK = 2
LBN_SELCHANGE = 1
LB_SETTOPINDEX = 0x0197
BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
LB_ADDSTRING = 0x0180
LB_GETCURSEL = 0x0188
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
LB_DELETESTRING = 0x0182
LB_GETCOUNT = 0x018B
LB_SETCURSEL = 0x0186
LB_SETSEL = 0x0185
LB_GETSEL = 0x0187
LB_GETSELCOUNT = 0x0190
LB_GETSELITEMS = 0x0191
WM_CONTEXTMENU = 0x007B
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
MF_STRING = 0x00000000
MF_POPUP = 0x00000010
MF_GRAYED = 0x00000001
MF_SEPARATOR = 0x00000800
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


class TCITEMW(ctypes.Structure):
    _fields_ = [("mask", wintypes.UINT),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("pszText", wintypes.LPWSTR),
                ("cchTextMax", ctypes.c_int),
                ("iImage", ctypes.c_int),
                ("lParam", wintypes.LPARAM)]


class NMHDR(ctypes.Structure):
    _fields_ = [("hwndFrom", wintypes.HWND),
                ("idFrom", ctypes.c_size_t),
                ("code", ctypes.c_uint)]


class MSGSTRUCT(ctypes.Structure):
    # Windows x64 的 MSG 共 48 字节，末尾 lPrivate 不能漏
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


_DLG_BY_HWND = {}
_CLASS_REGISTERED = []
# 当前是否有模态对话框在运行。主窗口的 _deliver_body_focus 会读取它，
# 在对话框打开期间不把焦点抢回正文（详见 ModalDialog.run 的注释）。
modal_dialog_open = False


def _dlg_wndproc(hwnd, msg, wparam, lparam):
    obj = _DLG_BY_HWND.get(hwnd)
    if obj is not None:
        try:
            return obj.on_msg(hwnd, msg, wparam, lparam)
        except Exception:
            import traceback
            try:
                with open(r"D:\墨香电子书转换工坊工作区\output\_reader_crash.log",
                          "a", encoding="utf-8") as f:
                    f.write("[dlg] " + traceback.format_exc() + "\n")
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:143")
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def _register_class():
    if _CLASS_REGISTERED:
        return
    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc = _dlg_wndproc
    wc.hInstance = win32gui.GetModuleHandle(None)
    wc.lpszClassName = "EbookReaderDialog"
    wc.hbrBackground = win32con.COLOR_BTNFACE + 1
    wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
    wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
    try:
        win32gui.RegisterClass(wc)
    except win32gui.error as _e:
        _diag.swallow(_e, "moxiang_reader_ui.py:160")
    _CLASS_REGISTERED.append(True)


class ModalDialog:
    """模态对话框基类：禁用父窗口 + 本线程消息循环 + PostThreadMessage 退出。"""

    W = 640
    H = 500

    def __init__(self, app, title):
        _register_class()
        self.app = app
        self.title = title
        self.done = False
        self.hwnds = {}
        self.pages = []
        self._tab_text_bufs = []
        self._tab = None
        self._cur_page = -1
        # 焦点守卫暂停标志：弹出 MessageBox / 子对话框期间必须让守卫停手，
        # 否则 1.2s 定时器会把前台抢回被 disable 的父对话框，读屏焦点在
        # 两个窗口间来回跳，Tab/回车都落空（12-24 实测的「死循环」）。
        self._suppress_activate = False

        left, top, right, bottom = win32gui.GetWindowRect(app.hwnd)
        px, py = (left + right) // 2, (top + bottom) // 2
        ex = win32con.WS_EX_DLGMODALFRAME | win32con.WS_EX_CONTROLPARENT
        style = (win32con.WS_POPUP | win32con.WS_CAPTION |
                 win32con.WS_SYSMENU | win32con.WS_VISIBLE)
        self.hwnd = win32gui.CreateWindowEx(
            ex, "EbookReaderDialog", title, style,
            px - self.W // 2, py - self.H // 2, self.W, self.H,
            app.hwnd, 0, win32gui.GetModuleHandle(None), None)
        _DLG_BY_HWND[self.hwnd] = self

    # ---------- 控件辅助 ----------
    def ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0, tabstop=True):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y, w, h, self.hwnd, cid,
            win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, int(self.app.f_base), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:208")
        # 标准自动化属性：名称、帮助文本由系统动态注解提供
        try:
            import moxiang_a11y as a11y
            nm, hp = a11y.auto_props(cls, text, style)
            a11y.annotate(hwnd, name=nm, help_text=hp)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:215")
        return hwnd

    def label(self, text, x, y, w, h=22, cid=None):
        return self.ctl("Static", text, x, y, w, h, cid or _auto_id(),
                        win32con.SS_LEFT, tabstop=False)

    def checkbox(self, text, x, y, w, cid, checked=False):
        h = self.ctl("Button", text, x, y, w, 24, cid, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(h, BM_SETCHECK, 1 if checked else 0, 0)
        return h

    def is_checked(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1

    def edit(self, text, x, y, w, cid, number=False):
        st = win32con.ES_AUTOHSCROLL | (win32con.ES_NUMBER if number else 0)
        return self.ctl("Edit", str(text), x, y, w, 26, cid, st,
                        win32con.WS_EX_CLIENTEDGE)

    def button(self, text, x, y, w, cid, default=False):
        st = win32con.BS_DEFPUSHBUTTON if default else win32con.BS_PUSHBUTTON
        return self.ctl("Button", text, x, y, w, 32, cid, st)

    def edit_text(self, cid):
        h = self.hwnds[cid]
        n = win32gui.SendMessage(h, win32con.WM_GETTEXTLENGTH, 0, 0)
        b = ctypes.create_unicode_buffer(n + 2)
        # LPARAM 是整数：必须传缓冲区地址（int），不能传 c_void_p 对象，
        # 否则 ctypes 在 Python 3.13 抛 ArgumentError，导致设置页无法保存。
        u32.SendMessageW(h, win32con.WM_GETTEXT, n + 2, ctypes.addressof(b))
        return b.value

    def set_text(self, cid, text):
        win32gui.SendMessage(self.hwnds[cid], win32con.WM_SETTEXT, 0, str(text))

    # ---------- 选项卡 ----------
    def create_tabs(self, names, x=12, y=12, w=600, h=336):
        self._tab = self.ctl("SysTabControl32", "", x, y, w, h, 900, 0,
                             tabstop=True)
        for i, name in enumerate(names):
            buf = ctypes.create_unicode_buffer(name)
            self._tab_text_bufs.append(buf)   # 防止 GC，pszText 必须持久
            item = TCITEMW()
            item.mask = TCIF_TEXT
            item.pszText = ctypes.cast(buf, wintypes.LPWSTR)
            item.cchTextMax = len(name) + 1
            u32.SendMessageW(self._tab, TCM_INSERTITEMW, i,
                             ctypes.cast(ctypes.pointer(item), ctypes.c_void_p).value)
        self.pages = [[] for _ in names]
        self.show_page(0)

    def page_ctl(self, page, *args, **kw):
        """在指定选项卡页创建控件，创建后立即按当前页隐藏。"""
        h = self.ctl(*args, **kw)
        self.pages[page].append(h)
        if page != self._cur_page:
            win32gui.ShowWindow(h, win32con.SW_HIDE)
        return h

    def show_page(self, idx):
        if idx == self._cur_page or idx >= len(self.pages):
            return
        self._cur_page = idx
        for i, handles in enumerate(self.pages):
            for h in handles:
                win32gui.ShowWindow(h, win32con.SW_SHOW if i == idx else win32con.SW_HIDE)
        if self._tab:
            u32.SendMessageW(self._tab, TCM_SETCURSEL, idx, 0)

    # ---------- 消息 ----------
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            code = win32api.HIWORD(wparam)
            self.on_command(cid, code, lparam)
            return 0
        if msg == WM_NOTIFY:
            try:
                nh = ctypes.cast(lparam, ctypes.POINTER(NMHDR)).contents
                if int(nh.code) == (TCN_SELCHANGE & 0xFFFFFFFF):
                    cur = u32.SendMessageW(self._tab, TCM_GETCURSEL, 0, 0)
                    self.show_page(cur)
                    return 0
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:300")
        if msg == win32con.WM_CLOSE:
            self.close(False)
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.close(False)
            return 0
        if msg == win32con.WM_TIMER and wparam == _ACTIVATE_TIMER_ID:
            # 焦点守卫：读屏/设置类窗口可能短暂抢走前台，等它让出后自动
            # 把对话框重新激活，用户不必关掉重开窗口。
            # 本进程有模态子弹窗（MessageBox 等）时必须暂停，否则会抢走
            # 子弹窗的前台与键盘焦点，造成焦点死循环。
            try:
                if self._activate_allowed():
                    self._activate_dialog()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:316")
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def on_command(self, cid, code, lparam):
        pass

    def on_key(self, hwnd, vk):
        """对话框专用快捷键钩子；返回 True 表示消息已处理。"""
        # Ctrl+Tab / Ctrl+Shift+Tab 切换设置选项卡。原生对话框管理器并不处理
        # 这个组合键，帮助文档承诺了它，读屏用户也靠它在各页间移动；只靠
        # 焦点落在选项卡控件上再用方向键，很容易出现「Tab 切不到目标按钮」。
        if vk == win32con.VK_TAB and getattr(self, "_tab", None):
            if win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000:
                shift = bool(win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                n = len(self.pages)
                if n:
                    cur = int(u32.SendMessageW(self._tab, TCM_GETCURSEL, 0, 0))
                    self.show_page((cur + (-1 if shift else 1)) % n)
                    # 旧页焦点已随控件隐藏，明确交回选项卡控件并通知读屏
                    win32gui.SetFocus(self._tab)
                    notify_a11y(self._tab, EVENT_OBJECT_FOCUS)
                return True
        return False

    def _is_multiline_edit(self, hwnd):
        """判断消息目标是否多行 Edit 控件（用于放行其内部导航键）。"""
        return _uic.is_multiline_edit(hwnd)

    def on_context_menu(self, hwnd, lparam):
        """上下文菜单钩子；返回 True 表示消息已处理。"""
        return False

    def close(self, ok=True):
        if self.done:
            return
        self.done = True
        try:
            win32gui.DestroyWindow(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:364")
        _DLG_BY_HWND.pop(self.hwnd, None)
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:370")

    def _child_dialog_open(self):
        """本对话框上是否压着一个模态子弹窗（MessageBox / 子对话框）。"""
        try:
            if getattr(self, "_suppress_activate", False):
                return True
            # owner=本窗口的 MessageBox 会让 Windows 禁用父窗口
            if not win32gui.IsWindowEnabled(self.hwnd):
                return True
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:381")
        return False

    def _activate_allowed(self):
        """焦点守卫（1.2s 定时器）此刻是否允许抢前台。

        只在本进程压着另一个模态窗口（#32770 确认框 / 子对话框）时停手；
        主窗口或 NVDA 朗读查看器等外部窗口在前台仍照常抢回，否则设置
        对话框会沉在后面、Tab 切不进控件——那正是「切不到按钮」的另一种
        表现，不能靠「本进程一律不抢」来回避。
        """
        if self._child_dialog_open():
            return False
        try:
            u = ctypes.windll.user32
            u.GetForegroundWindow.restype = wintypes.HWND
            fg = u.GetForegroundWindow()
            if fg and fg != self.hwnd and win32gui.GetClassName(fg) in (
                    "#32770", "EbookReaderDialog"):
                u.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                      ctypes.c_void_p]
                u.GetWindowThreadProcessId.restype = wintypes.DWORD
                pid = wintypes.DWORD()
                u.GetWindowThreadProcessId(fg, ctypes.byref(pid))
                if pid.value == ctypes.windll.kernel32.GetCurrentProcessId():
                    return False
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:408")
        return True

    def message_box(self, text, title, flags=0):
        """统一的确认/提示框：弹出期间暂停焦点守卫，关闭后恢复。

        直接调 win32gui.MessageBox 时，1.2s 的 _ACTIVATE_TIMER_ID 会在
        MessageBox 自带的消息循环里继续派发，把前台抢回父对话框，
        读屏就卡在「点确定没反应、焦点来回跳」的死循环。
        """
        self._suppress_activate = True
        try:
            return win32gui.MessageBox(self.hwnd, text, title, flags)
        finally:
            self._suppress_activate = False

    def _activate_dialog(self):
        """让模态对话框真正成为前台窗口并拿到系统键盘焦点。

        只 ShowWindow + SetFocus 时，若当前前台窗口属于别的进程/线程，
        SetFocus 只是本线程内的局部焦点；系统键盘焦点仍在前台窗口，真实
        Tab/方向键会被送过去，表现就是「对话框开着但 Tab 切不进控件、焦点
        像跳回主界面」。用 AttachThreadInput 临时共享前台线程输入队列后再
        BringWindowToTop/SetForegroundWindow，绕过前台激活锁；不走 Shell/COM
        激活，避免启动主窗口时遇到过的 0x8001010d 崩溃。
        """
        try:
            if self._child_dialog_open():
                return True
            hwnd = self.hwnd
            _u = ctypes.windll.user32
            _u.GetForegroundWindow.restype = wintypes.HWND
            _u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
            _u.GetWindowThreadProcessId.restype = wintypes.DWORD
            _u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            _u.AttachThreadInput.restype = wintypes.BOOL
            _u.BringWindowToTop.argtypes = [wintypes.HWND]
            _u.SetForegroundWindow.argtypes = [wintypes.HWND]
            _u.SetActiveWindow.argtypes = [wintypes.HWND]
            _u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                        ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT]
            fg = _u.GetForegroundWindow()
            if fg == hwnd:
                return True
            cur = ctypes.windll.kernel32.GetCurrentThreadId()
            other = _u.GetWindowThreadProcessId(fg, None)
            attached = bool(other and other != cur
                            and _u.AttachThreadInput(cur, other, True))
            SWP = 0x0001 | 0x0002 | 0x0040  # NOSIZE | NOMOVE | SHOWWINDOW
            try:
                _u.BringWindowToTop(hwnd)
                # 「NVDA 朗读查看器」这类常驻窗口可能是「总在最前」：普通
                # SetForegroundWindow 提不上来，真实 Tab 会一直被它吃掉。
                # 先短暂置顶再取消置顶，跨过置顶层级把对话框激活为前台。
                _u.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, SWP)
                # 模拟一次 ALT 按下：Windows 允许「用户最后一次输入为 ALT」
                # 时后台进程设置前台窗口，绕过顽固的前台激活锁。
                _u.keybd_event(0x12, 0, 0, 0)
                try:
                    fg_ret = _u.SetForegroundWindow(hwnd)
                finally:
                    _u.keybd_event(0x12, 0, 2, 0)
                _u.SetActiveWindow(hwnd)
                if _u.GetForegroundWindow() == hwnd:
                    _u.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, SWP)
            finally:
                if attached:
                    _u.AttachThreadInput(cur, other, False)
            return _u.GetForegroundWindow() == hwnd
        except Exception:
            return False

    def run(self):
        """模态循环：父窗口禁用，自身用 IsDialogMessageW 保证键盘可达。"""
        # 上一个对话框 close() 用 PostThreadMessage 投递退出消息，模态循环
        # 退出后可能仍留在线程队列里；先按消息号精确清掉，避免本窗口一开就退。
        _uic.drain_dialog_quit_messages(MSGSTRUCT, WM_APP_QUIT, "moxiang_reader_ui.py:495")
        global modal_dialog_open
        parent = self.app.hwnd
        win32gui.EnableWindow(parent, False)
        modal_dialog_open = True
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            self._activate_dialog()
            try:
                u32.SetTimer(self.hwnd, _ACTIVATE_TIMER_ID, 1200, None)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:506")
            first = self._first_focus()
            if first:
                win32gui.SetFocus(first)
                notify_a11y(first, EVENT_OBJECT_FOCUS)
            u = ctypes.windll.user32
            _uic.setup_dialog_msg_prototypes(u)
            msg = MSGSTRUCT()
            # 双保险：done 由 close()/hide() 可靠置位；_hidden 是引导页隐藏时
            # 的额外标志。两条任一成立就退出模态循环，走 finally 恢复主窗口
            # 启用。这样无论从「关闭」「自动隐藏」「F8 重新打开后再关闭」等
            # 哪条路径切换，主窗口都不会卡在禁用态——即任何时候都能切回来。
            # 隐藏态的引导页定时器仍派发 WM_TIMER，能唤醒这里作下一轮判断。
            while not self.done and not getattr(self, "_hidden", False):
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_QUIT:
                    break
                if self.done or getattr(self, "_hidden", False):
                    break
                # 模态期间截住父窗口的「焦点交回正文」消息：它是对主窗口
                # hwnd 投递的，本循环的 GetMessageW(None) 会取到并派发，
                # 正文把焦点抢走后，读屏只读到对话框标题、Tab 切不进控件。
                # 关窗后的 finally 会统一把焦点交回正文，这里丢弃不影响恢复。
                if msg.message == WM_APP_FOCUS_BODY:
                    continue
                # 有菜单栏的对话框：Alt/F10 交给系统默认过程激活菜单，
                # 必须在 IsDialogMessageW 之前处理，否则会被当导航键吞掉。
                if getattr(self, "_has_menu", False) and (
                        (msg.message == WM_SYSKEYDOWN
                         and msg.wParam == win32con.VK_MENU)
                        or (msg.message == WM_KEYDOWN
                            and msg.wParam == win32con.VK_F10)):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                    continue
                # 快捷键与上下文菜单必须在 IsDialogMessage 之前拦截：
                # 方向键、F10 会被对话框管理器当作导航/菜单键消费掉。
                if (msg.message in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        and self.on_key(msg.hwnd, msg.wParam)):
                    continue
                # 多行编辑框上的 Tab：IsDialogMessageW 在部分多行 Edit 上
                # 不会走出来（实测焦点一直卡在框里），显式按 WS_TABSTOP
                # 顺序跳到下一个控件，保证纯键盘能到达窗口里每个按钮。
                if (msg.message == WM_KEYDOWN
                        and msg.wParam == win32con.VK_TAB
                        and self._is_multiline_edit(msg.hwnd)):
                    prev = bool(u.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                    nxt = u.GetNextDlgTabItem(self.hwnd, msg.hwnd, prev)
                    if nxt and int(nxt) != int(msg.hwnd or 0):
                        win32gui.SetFocus(int(nxt))
                        notify_a11y(int(nxt), EVENT_OBJECT_FOCUS)
                    continue
                # 多行编辑框（例如「编辑识别文字」）的方向键、Home/End、翻页
                # 和回车直接派发给 Edit 自己处理：交给 IsDialogMessageW 会被
                # 当成对话框导航键吞掉，表现就是光标停在整页/整框上、不能
                # 一行一行动。Tab 仍走对话框管理器做焦点切换。
                if (msg.message == WM_KEYDOWN
                        and msg.wParam in _EDIT_NAV_KEYS
                        and self._is_multiline_edit(msg.hwnd)):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                    continue
                if (msg.message == WM_CONTEXTMENU
                        and self.on_context_menu(msg.hwnd, msg.lParam)):
                    continue
                if not u.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                u32.KillTimer(self.hwnd, _ACTIVATE_TIMER_ID)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:589")
            modal_dialog_open = False
            win32gui.EnableWindow(parent, True)
            # 只把键盘焦点交回正文区，不用 SetForegroundWindow：
            # 后者经 Shell 激活窗口并涉及 COM，曾触发 0x8001010d。
            # 尊重「打开后焦点进入正文」设置：用户关掉该项时不要把焦点
            # 强行拽回正文，保持回到主窗口即可。
            try:
                rich = self.app.hwnds.get(200)
                focus_body = getattr(self.app, "settings", {}).get("focus_body", True)
                target = (rich if focus_body else None) or parent
                u32.SetFocus(target)
                notify_a11y(target, EVENT_OBJECT_FOCUS)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:603")
            # 【修复：关闭对话框后读屏焦点丢失】同步 SetFocus 在窗口尚未激活时
            # 只是线程内局部焦点，系统随后会把焦点重新分配，读屏就停在已关闭的
            # 对话框上（表现为「能听到朗读但读不到正文/窗口消失」）。再投递一条
            # 延迟焦点交付消息到主窗口：回到主消息循环、窗口已激活后再 SetFocus
            # 并通知读屏，确保焦点稳定落在正文。_deliver_body_focus 内已有
            # modal_dialog_open 判断，此处 modal_dialog_open 刚置 False，不会抢焦点。
            try:
                u32.PostMessageW(parent, WM_APP_FOCUS_BODY, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:613")
        return self.done

    def _first_focus(self):
        return None


_AUTO_ID = [8000]


def _auto_id():
    return _uic.next_auto_id(_AUTO_ID)


# ==================== 设置（选项卡） ====================
class SettingsDialog(ModalDialog):
    W, H = 640, 560

    CID_FONT = 1101
    CID_FOCUS_BODY = 1102
    CID_REMEMBER = 1103
    CID_MAX_RECENT = 1104
    CID_RESTORE_POS = 1105
    CID_AUTO_UPDATE = 1106
    CID_ASK_LIB = 1107
    CID_SHOW_RECENT = 1108
    CID_REOPEN_LAST = 1109
    CID_STREAM = 1201
    CID_REPAIR = 1202
    CID_OCR_LIMIT = 1203
    CID_SKIP_BLANK = 1204
    CID_PERF = 1205
    CID_GPU = 1206
    CID_LIVE_DEDUP = 1207      # 相机实时识别去重复选框
    CID_LIB_OPEN = 1301
    CID_LIB_CLEAR = 1302
    CID_LIB_INFO = 1303
    CID_CACHE_CLEAR = 1304
    CID_CACHE_INFO = 1305
    CID_ASSOC_REG = 1401
    CID_ASSOC_UNREG = 1402
    CID_ASSOC_INFO = 1403
    # 文件关联页「设为默认打开程序」按钮。2.0.66 加入按钮时漏定义此 ID，
    # 导致 _build() 抛 AttributeError，设置对话框建不完、焦点进不去，
    # 表现为「Alt→设置→选项回车后只读到标题、切不到任何控件」。
    CID_ASSOC_DEFAULT = 1404
    # 朗读页
    CID_SPK_RATE = 1501
    CID_SPK_VOICE = 1502
    CID_SPK_TOGGLE = 1503
    CID_SPK_RATEUP = 1504
    CID_SPK_RATEDN = 1505
    CID_SPK_VNEXT = 1506
    CID_SPK_VPREV = 1507
    CID_SPK_RESET = 1508
    # 3.0 合并版：「转换」选项卡 —— 与转换界面读写同一份设置
    CID_CONV_FORMAT = 1601
    CID_CONV_SPEECH = 1602
    CID_CONV_TOAST = 1603
    CID_CONV_LEXFIX = 1604
    CID_CONV_DEEPFIX = 1605
    CID_CONV_KEEPLAYOUT = 1606
    CID_CONV_OPENOUT = 1607
    CID_CONV_OUTINFO = 1608
    CID_OK, CID_CANCEL, CID_APPLY = 1, 2, 3

    def __init__(self, app, perf_labels=None):
        super().__init__(app, data.APP_NAME + " - 设置")
        self.s = data.load_settings()
        # 3.0：转换设置并入本设置对话框，仍读写转换界面原来那份 settings.json，
        # 老用户的输出目录、格式、词库等选择不会丢。
        import moxiang_queue as mq
        self.cs = mq.load_settings()
        self.perf_labels = perf_labels or ["自动（推荐）"]
        self.result_message = ""
        self._build()

    def _build(self):
        self.create_tabs(["常规", "阅读", "书库", "朗读", "文件关联", "转换"],
                         h=396)
        X, W = 26, 566

        # --- 常规 ---
        self.page_ctl(0, "Static", "默认正文字号（磅）：", X, 56, 180, 22,
                      _auto_id(), win32con.SS_LEFT, tabstop=False)
        self.page_ctl(0, "Edit", str(self.s["font_size"] // 2), X + 186, 52, 70, 26,
                      self.CID_FONT, win32con.ES_AUTOHSCROLL | win32con.ES_NUMBER,
                      win32con.WS_EX_CLIENTEDGE)
        self.page_ctl(0, "Static", "可填 6 - 24，默认 12 磅。也可用工具栏「字号 +/-」临时调整。",
                      X + 264, 56, 300, 22, _auto_id(), tabstop=False)
        self.page_ctl(0, "Button", "打开电子书后，焦点自动进入正文（可直接用方向键阅读）",
                      X, 92, W, 24, self.CID_FOCUS_BODY, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_FOCUS_BODY], BM_SETCHECK,
                             1 if self.s.get("focus_body") else 0, 0)
        self.page_ctl(0, "Button", "记住最近打开的书（书库）",
                      X, 124, W, 24, self.CID_REMEMBER, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_REMEMBER], BM_SETCHECK,
                             1 if self.s.get("remember_recent") else 0, 0)
        # 从资源管理器打开时是否自动加入书库（书库与最近打开是两个独立列表；
        # 关闭时打开的书只进「最近打开」，不在书库里，但可随时用菜单加入书库）
        self.page_ctl(0, "Button",
                      "从资源管理器打开文件时，自动加入书库（关闭则只进最近打开，"
                      "书库需在菜单里手动加入）",
                      X, 156, W, 24, self.CID_ASK_LIB, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_ASK_LIB], BM_SETCHECK,
                             1 if self.s.get("ask_add_to_library", True) else 0, 0)
        # 是否显示「最近打开」列表：关闭后菜单/列表更干净，书库不受影响
        self.page_ctl(0, "Button", "显示「最近打开」列表（关闭后界面更干净，书库不受影响）",
                      X, 188, W, 24, self.CID_SHOW_RECENT, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_SHOW_RECENT], BM_SETCHECK,
                             1 if self.s.get("show_recent", True) else 0, 0)
        self.page_ctl(0, "Button", "打开时恢复到上次阅读位置",
                      X, 220, W, 24, self.CID_RESTORE_POS, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_RESTORE_POS], BM_SETCHECK,
                             1 if self.s.get("restore_position") else 0, 0)
        self.page_ctl(0, "Button", "启动时自动检查更新（发现新版本时弹窗提示）",
                      X, 252, W, 24, self.CID_AUTO_UPDATE,
                      win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_AUTO_UPDATE], BM_SETCHECK,
                             1 if self.s.get("auto_check_update", False) else 0, 0)
        self.page_ctl(0, "Static", "最近记录条数：", X, 290, 110, 22,
                      _auto_id(), tabstop=False)
        self.page_ctl(0, "Edit", str(self.s.get("max_recent", 12)), X + 118, 286, 60, 26,
                      self.CID_MAX_RECENT, win32con.ES_AUTOHSCROLL | win32con.ES_NUMBER,
                      win32con.WS_EX_CLIENTEDGE)
        self.page_ctl(0, "Button", "启动时自动打开上次退出的书，并停在当时的阅读位置",
                      X, 326, W, 24, self.CID_REOPEN_LAST, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_REOPEN_LAST], BM_SETCHECK,
                             1 if self.s.get("reopen_last_book", False) else 0, 0)
        self.page_ctl(0, "Static",
                      "关闭时启动为空白界面，按 Ctrl+O 打开书。Alt 或 F10 进菜单栏，Esc 关闭菜单。",
                      X, 356, W, 22, _auto_id(), tabstop=False)

        # --- 阅读 ---
        self.page_ctl(1, "Button", "扫描版 PDF 边识别边读（识别过程中即可开始朗读）",
                      X, 56, W, 24, self.CID_STREAM, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_STREAM], BM_SETCHECK,
                             1 if self.s.get("stream_preview") else 0, 0)
        # 光标跳过空白行：学习类文档常在段落之间留很多空行，读屏逐行朗读
        # 会一直念「空白」。开启后上下方向键直接跳到最近的有文字行。
        # 只改光标导航，不改文档文字、导出内容、目录/书签偏移与视觉排版。
        self.page_ctl(1, "Button",
                      "光标跳过空白行（上下方向键不停在空行上，读屏不念空白）",
                      X, 92, W, 24, self.CID_SKIP_BLANK,
                      win32con.BS_AUTOCHECKBOX)
        # 相机实时识别去重开关：关闭后每帧识别文字都原样送入正文，
        # 便于核对疑似被去重误杀的内容；代价是同一段文字会反复出现。
        self.page_ctl(1, "Button",
                      "相机实时识别去重复（关闭后每帧文字全部追加，可能大量重复）",
                      X, 116, W, 24, self.CID_LIVE_DEDUP,
                      win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_LIVE_DEDUP], BM_SETCHECK,
                             1 if self.s.get("live_dedup", True) else 0, 0)
        win32gui.SendMessage(self.hwnds[self.CID_SKIP_BLANK], BM_SETCHECK,
                             1 if self.s.get("skip_blank_lines", True) else 0, 0)
        notes = [
            "正文使用 Windows 原生 RichEdit 控件，完全依赖系统 MSAA / UIA 无障碍，",
            "兼容 NVDA、争渡、讲述人、JAWS 等任何读屏软件；内置朗读见「朗读」菜单。",
            "光标可自由移动：方向键、Home / End、PageUp / PageDown；",
            "Ctrl+Home 到开头、Ctrl+End 到结尾、Ctrl+A 全选、Ctrl+C 复制。",
            "图片以 RTF 内联方式保留在原文位置，图文顺序与排版不变。",
            "Tab 轮转控件；Alt 或 F10 进入菜单；Esc 隐藏窗口到通知区域。",
        ]
        for i, line in enumerate(notes):
            self.page_ctl(1, "Static", line, X, 140 + i * 24, W, 22,
                          _auto_id(), tabstop=False)
        # 老式 PDF 乱码文字层修复（必须走 page_ctl 登记进「阅读」页，
        # 否则切换选项卡时不会隐藏，会残影压在其它页的控件上）
        self.page_ctl(1, "Button",
                      "自动修复老式 PDF 的乱码文字层（用 OCR 从页面图像重新识别）",
                      X, 288, W, 24, self.CID_REPAIR, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_REPAIR], BM_SETCHECK,
                             1 if self.s.get("repair_garbled", True) else 0, 0)
        self.page_ctl(1, "Static", "整本识别页数上限（0 = 不限）：",
                      X, 318, 190, 22, _auto_id(), tabstop=False)
        self.page_ctl(1, "Edit", str(self.s.get("ocr_page_limit", 0)),
                      X + 196, 314, 60, 26, self.CID_OCR_LIMIT,
                      win32con.ES_AUTOHSCROLL | win32con.ES_NUMBER,
                      win32con.WS_EX_CLIENTEDGE)
        self.page_ctl(1, "Static", "老期刊合订本上千页时，可设为 100 先看前几期。",
                      X + 264, 318, 300, 22, _auto_id(), tabstop=False)
        # 性能档与 GPU 加速：原生下拉框 + 原生复选框，Tab / 方向键 / 空格 / 读屏全可操作。
        # 只新增 2 个 Tab 停靠点，已有控件的相对顺序与默认焦点一律不变。
        self.page_ctl(1, "Static", "识别性能档：", X, 352, 150, 22,
                      _auto_id(), tabstop=False)
        combo = self.page_ctl(1, "ComboBox", "", X + 156, 348, 260, 200,
                              self.CID_PERF,
                              win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL)
        for lab in self.perf_labels:
            win32gui.SendMessage(combo, win32con.CB_ADDSTRING, 0, lab)
        cur = int(self.s.get("perf", 0) or 0)
        win32gui.SendMessage(combo, win32con.CB_SETCURSEL,
                             max(0, min(len(self.perf_labels) - 1, cur)), 0)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(combo, name="识别性能档",
                          help_text="下拉列表：边阅读边识别时使用的并行线程数。"
                                    "使用上下方向键选择，按 Tab 移到下一个控件。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:813")
        self.page_ctl(1, "Button",
                      "GPU 加速：调用显卡识别文字，不联网（默认开启）",
                      X, 382, W, 24, self.CID_GPU, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(self.hwnds[self.CID_GPU], BM_SETCHECK,
                             1, 0)  # 强制 GPU：复选框恒为选中

        # --- 书库 ---
        self.page_ctl(2, "Static", "书库数据文件夹：", X, 56, W, 22,
                      _auto_id(), tabstop=False)
        self.page_ctl(2, "Static", str(data.DATA_DIR), X, 80, W, 22,
                      _auto_id(), tabstop=False)
        self.page_ctl(2, "Static", "", X, 112, W, 46, self.CID_LIB_INFO,
                      tabstop=False)
        self.page_ctl(2, "Button", "打开书库文件夹", X, 168, 160, 32,
                      self.CID_LIB_OPEN, win32con.BS_PUSHBUTTON)
        self.page_ctl(2, "Button", "清空最近打开", X + 176, 168, 160, 32,
                      self.CID_LIB_CLEAR, win32con.BS_PUSHBUTTON)
        # OCR 识别缓存（断点续读）管理
        self.page_ctl(2, "Static", "", X, 216, W, 40, self.CID_CACHE_INFO,
                      tabstop=False)
        self.page_ctl(2, "Button", "清除识别缓存", X, 262, 160, 32,
                      self.CID_CACHE_CLEAR, win32con.BS_PUSHBUTTON)
        self.page_ctl(2, "Static",
                      "缓存保存已识别的页面文字，未完成识别的书再次打开时自动续读。",
                      X, 300, W, 22, _auto_id(), tabstop=False)
        self.page_ctl(2, "Static",
                      "存在未完成识别书籍时不建议清除；清除后需重新识别并占用系统资源。",
                      X, 322, W, 22, _auto_id(), tabstop=False)
        self._refresh_lib_info()
        self._refresh_cache_info()

        # --- 朗读（page 3）---
        sk = self.app.hotkeys if hasattr(self.app, "hotkeys") else {}
        spk = getattr(self.app, "speech", None)
        self.page_ctl(3, "Static", "内置语音朗读：用 Windows 语音库朗读正文，后台也可用。",
                      X, 48, W, 22, _auto_id(), tabstop=False)
        self.page_ctl(3, "Static", "语速档位（5–100，步长 5，20 为正常）：",
                      X, 80, 220, 22, _auto_id(), tabstop=False)
        self.page_ctl(3, "Edit", str(getattr(spk, "rate", 20)), X + 226, 76, 70, 26,
                      self.CID_SPK_RATE, win32con.ES_AUTOHSCROLL | win32con.ES_NUMBER,
                      win32con.WS_EX_CLIENTEDGE)
        self.page_ctl(3, "Static", "朗读中切换语音库/调速会先报名称或档位，再接着念正文。",
                      X, 110, W, 22, _auto_id(), tabstop=False)
        self.page_ctl(3, "Static", "快捷键（可自定义；格式如 Ctrl+P、Ctrl+Shift+Up）：",
                      X, 142, W, 22, _auto_id(), tabstop=False)
        hk_rows = [
            ("朗读/停止", "toggle", self.CID_SPK_TOGGLE),
            ("语速加快", "rate_up", self.CID_SPK_RATEUP),
            ("语速减慢", "rate_down", self.CID_SPK_RATEDN),
            ("下一个语音库", "voice_next", self.CID_SPK_VNEXT),
            ("上一个语音库", "voice_prev", self.CID_SPK_VPREV),
        ]
        for i, (label, key, cid) in enumerate(hk_rows):
            yy = 172 + i * 34
            self.page_ctl(3, "Static", label + "：", X, yy, 120, 22,
                          _auto_id(), tabstop=False)
            default = {"toggle": "Ctrl+P", "rate_up": "Ctrl+Shift+Up",
                       "rate_down": "Ctrl+Shift+Down",
                       "voice_next": "Ctrl+Shift+Right",
                       "voice_prev": "Ctrl+Shift+Left"}[key]
            self.page_ctl(3, "Edit", sk.get(key, default), X + 126, yy - 4, 220, 26,
                          cid, win32con.ES_AUTOHSCROLL,
                          win32con.WS_EX_CLIENTEDGE)
        self.page_ctl(3, "Button", "恢复默认快捷键", X + 360, 308, 160, 28,
                      self.CID_SPK_RESET, win32con.BS_PUSHBUTTON)
        self.page_ctl(3, "Static", "提示：若快捷键与其它软件冲突，可在此修改；修改后重新注册。",
                      X, 344, W, 22, _auto_id(), tabstop=False)
        # 争渡读屏语音库：只加说明文字（Static，不进 Tab 顺序），入口在
        # 「朗读 → 语音库试听」菜单，避免嵌套模态对话框抢焦点。
        self.page_ctl(3, "Static",
                      "争渡读屏语音库：朗读菜单选「争渡读屏语音库（独立通道）」即可调用其官方接口；",
                      X, 372, W, 22, _auto_id(), tabstop=False)
        self.page_ctl(3, "Static",
                      "在争渡设置 → 通道设置 → 通道语音方案设置里给独立通道选任意已装语音库，与读屏主通道用不同库即互不干扰。",
                      X, 394, W, 22, _auto_id(), tabstop=False)
        self.page_ctl(3, "Static",
                      "原有语音一律保留；未检测到争渡时自动跳过，不会切到没声音的库；「朗读 → 语音库试听」可逐个试听。",
                      X, 416, W, 22, _auto_id(), tabstop=False)

        # --- 文件关联 ---
        self.page_ctl(4, "Static",
                      "把「电子书阅读器」注册到 Windows 的「打开方式」列表。",
                      X, 56, W, 22, _auto_id(), tabstop=False)
        self.page_ctl(4, "Static", "", X, 86, W, 46, self.CID_ASSOC_INFO,
                      tabstop=False)
        self.page_ctl(4, "Button", "注册为打开方式", X, 142, 160, 32,
                      self.CID_ASSOC_REG, win32con.BS_PUSHBUTTON)
        self.page_ctl(4, "Button", "取消注册", X + 176, 142, 160, 32,
                      self.CID_ASSOC_UNREG, win32con.BS_PUSHBUTTON)
        self.page_ctl(4, "Button", "设为默认打开程序", X + 352, 142, 160, 32,
                      self.CID_ASSOC_DEFAULT, win32con.BS_PUSHBUTTON)
        t = [
            "支持 %d 种格式：EPUB / MOBI / AZW3 / FB2 / DJVU / PDF / TXT / DOCX 等。" % len(data.ASSOC_EXTS),
            "只写入当前用户注册表（HKCU），不需要管理员权限。",
            "「注册为打开方式」：右键电子书 → 打开方式 → 电子书阅读器。",
            "「设为默认打开程序」：双击这些格式直接用电子书阅读器打开（可随时改回）。",
        ]
        for i, line in enumerate(t):
            self.page_ctl(4, "Static", line, X, 194 + i * 27, W, 22,
                          _auto_id(), tabstop=False)
        self._refresh_assoc_info()

        # --- 转换（3.0 合并版：转换相关设置并入阅读器设置）---
        import moxiang_core as core
        self._conv_keys = list(core.OUTPUT_KEYS)
        self.page_ctl(5, "Static", "默认输出格式：", X, 56, 160, 22,
                      _auto_id(), win32con.SS_LEFT, tabstop=False)
        cb = self.page_ctl(5, "ComboBox", "", X + 166, 52, 260, 200,
                           self.CID_CONV_FORMAT,
                           win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL)
        for label in core.OUTPUT_LABELS:
            b = ctypes.create_unicode_buffer(str(label))
            u32.SendMessageW(cb, 0x0143, 0, ctypes.addressof(b))  # CB_ADDSTRING
        cur = self._conv_keys.index(self.cs.get("format", "txt")) \
            if self.cs.get("format", "txt") in self._conv_keys else 0
        u32.SendMessageW(cb, 0x014E, cur, 0)                      # CB_SETCURSEL
        rows = (
            (self.CID_CONV_SPEECH, "转换进度语音播报", "speech"),
            (self.CID_CONV_TOAST, "每个任务完成或失败时发系统通知", "toast"),
            (self.CID_CONV_LEXFIX, "词库纠错：形近错字自动改", "lex_fix"),
            (self.CID_CONV_DEEPFIX, "深度校对（神经纠错模型，速度较慢）", "deep_fix"),
            (self.CID_CONV_KEEPLAYOUT, "保留原排版（另存原页画面保真副本）",
             "keep_layout"),
        )
        for i, (cid, label, key) in enumerate(rows):
            self.page_ctl(5, "Button", label, X, 92 + i * 32, W, 24, cid,
                          win32con.BS_AUTOCHECKBOX)
            win32gui.SendMessage(self.hwnds[cid], BM_SETCHECK,
                                 1 if self.cs.get(key, False) else 0, 0)
        self.page_ctl(5, "Static", "", X, 262, W, 22, self.CID_CONV_OUTINFO,
                      tabstop=False)
        self._refresh_conv_outinfo()
        self.page_ctl(5, "Button", "打开转换保存文件夹(&E)", X, 292, 220, 32,
                      self.CID_CONV_OPENOUT, win32con.BS_PUSHBUTTON)
        self.page_ctl(5, "Static",
                      "3.0 起转换界面与阅读器共用一个程序；这里改的设置"
                      "对转换界面立即生效。", X, 336, W, 22, _auto_id(),
                      tabstop=False)

        # --- 底部按钮（始终可见）---
        self.button("确定", 356, 464, 84, self.CID_OK, default=True)
        self.button("取消", 448, 464, 84, self.CID_CANCEL)
        self.button("应用", 540, 464, 84, self.CID_APPLY)

    def _refresh_conv_outinfo(self):
        try:
            self.set_text(self.CID_CONV_OUTINFO,
                          "转换保存文件夹：" + str(self.cs.get("out_dir") or ""))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:963")

    def collect_conv(self):
        """读取「转换」选项卡，返回要写入工坊 settings.json 的键值。"""
        import moxiang_core as core
        keys = getattr(self, "_conv_keys", None) or list(core.OUTPUT_KEYS)
        h = self.hwnds.get(self.CID_CONV_FORMAT)
        try:
            idx = int(win32gui.SendMessage(h, 0x0147, 0, 0))  # CB_GETCURSEL
        except Exception:
            idx = 0
        fmt = keys[idx] if 0 <= idx < len(keys) else "txt"
        return {
            "format": fmt,
            "speech": self.is_checked(self.CID_CONV_SPEECH),
            "toast": self.is_checked(self.CID_CONV_TOAST),
            "lex_fix": self.is_checked(self.CID_CONV_LEXFIX),
            "deep_fix": self.is_checked(self.CID_CONV_DEEPFIX),
            "keep_layout": self.is_checked(self.CID_CONV_KEEPLAYOUT),
        }

    def _first_focus(self):
        return self._tab

    def _refresh_lib_info(self):
        d = data.load_library()
        self.set_text(self.CID_LIB_INFO,
                      "最近打开 %d 本，收藏 %d 本。可在「书库」菜单中打开或管理。"
                      % (len(d["recent"]), len(d["favorites"])))

    def _refresh_cache_info(self):
        st = data.ocr_cache_stats()
        if not st["books"]:
            txt = "OCR 识别缓存：暂无。识别扫描版书籍后自动保存。"
        else:
            txt = "OCR 识别缓存：%d 本，约 %.1f MB" % (st["books"], st["mb"])
            if st["pending"]:
                txt += "，其中 %d 本尚未识别完成。" % st["pending"]
            else:
                txt += "，全部已识别完成。"
        self.set_text(self.CID_CACHE_INFO, txt)

    def _refresh_assoc_info(self):
        ok = data.assoc_status()
        self.set_text(self.CID_ASSOC_INFO,
                      "当前状态：%s" % ("已注册" if ok else "尚未注册"))

    def collect(self):
        try:
            pt = max(6, min(24, int(self.edit_text(self.CID_FONT) or 12)))
        except Exception:
            pt = 12
        try:
            mr = max(1, min(50, int(self.edit_text(self.CID_MAX_RECENT) or 12)))
        except Exception:
            mr = 12
        try:
            lim = max(0, min(5000, int(self.edit_text(self.CID_OCR_LIMIT) or 0)))
        except Exception:
            lim = 0
        try:
            rate = max(5, min(100, int(self.edit_text(self.CID_SPK_RATE) or 20)))
            rate = rate // 5 * 5
        except Exception:
            rate = 20
        try:
            pi = int(win32gui.SendMessage(self.hwnds[self.CID_PERF],
                                          win32con.CB_GETCURSEL, 0, 0))
        except Exception:
            pi = 0
        hotkeys = {
            "toggle": data.normalize_hotkey(
                self.edit_text(self.CID_SPK_TOGGLE).strip()) or "Ctrl+P",
            "rate_up": data.normalize_hotkey(
                self.edit_text(self.CID_SPK_RATEUP).strip()) or "Ctrl+Shift+Up",
            "rate_down": data.normalize_hotkey(
                self.edit_text(self.CID_SPK_RATEDN).strip()) or "Ctrl+Shift+Down",
            "voice_next": data.normalize_hotkey(
                self.edit_text(self.CID_SPK_VNEXT).strip()) or "Ctrl+Shift+Right",
            "voice_prev": data.normalize_hotkey(
                self.edit_text(self.CID_SPK_VPREV).strip()) or "Ctrl+Shift+Left",
        }
        # 以当前完整设置为底本：设置页只覆盖自己管理的项，避免把
        # page_view / toc_rule 等其它键整份写丢（旧行为保存后会丢键）。
        out = dict(self.s)
        out.update({
            "font_size": pt * 2,
            "focus_body": self.is_checked(self.CID_FOCUS_BODY),
            "remember_recent": self.is_checked(self.CID_REMEMBER),
            "ask_add_to_library": self.is_checked(self.CID_ASK_LIB),
            "show_recent": self.is_checked(self.CID_SHOW_RECENT),
            "restore_position": self.is_checked(self.CID_RESTORE_POS),
            "reopen_last_book": self.is_checked(self.CID_REOPEN_LAST),
            # 运行期记下的「上次退出的书」不能被设置面板覆盖掉
            "last_book": self.s.get("last_book", ""),
            "auto_check_update": self.is_checked(self.CID_AUTO_UPDATE),
            # 用户亲手改过这项就记下来：以后升级不再把他的选择重置回默认关闭
            "auto_check_update_user_set": (
                bool(self.s.get("auto_check_update_user_set"))
                or self.is_checked(self.CID_AUTO_UPDATE)
                != bool(self.s.get("auto_check_update", False))),
            "stream_preview": self.is_checked(self.CID_STREAM),
            "skip_blank_lines": self.is_checked(self.CID_SKIP_BLANK),
            "live_dedup": self.is_checked(self.CID_LIVE_DEDUP),
            "repair_garbled": self.is_checked(self.CID_REPAIR),
            "ocr_page_limit": lim,
            "max_recent": mr,
            "speech_rate": rate,
            "speech_hotkeys": hotkeys,
            "perf": max(0, pi),
            "gpu": True,  # 强制 GPU 加速，不受勾选影响
        })
        return out

    def apply(self):
        new_size = self.collect()["font_size"]
        self.s = self.collect()
        data.save_settings(self.s)
        self.app.settings = self.s
        # 3.0：同一份设置对话框也保存转换设置，并即时同步到运行中的转换界面。
        try:
            import moxiang_queue as mq
            cs = dict(self.cs)
            cs.update(self.collect_conv())
            mq.save_settings(cs)
            self.cs = cs
            self._refresh_conv_outinfo()
            conv = getattr(self.app, "_suite_conv_app", None)
            if conv is not None:
                try:
                    conv.manager.settings = cs
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader_ui.py:1095")
                try:
                    conv._sync_controls()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader_ui.py:1099")
        except Exception as exc:
            self.result_message = "转换设置保存失败：%s" % (exc,)
        # 立即应用到正在运行的实时识别会话：改完开关不用重开服务。
        # 失败时明确提示，不能只显示「设置已保存」让用户以为已经生效。
        try:
            svc = getattr(self.app, "_live_svc", None)
            if svc is not None and hasattr(svc, "set_dedup"):
                svc.set_dedup(bool(self.s.get("live_dedup", True)))
        except Exception as exc:
            self.result_message = (
                "设置已保存，但实时识别去重开关应用失败：%s" % (exc,))
        # 把当前文档按新默认字号重排（相对增量，保留标题/正文的字号差）
        delta = new_size - self.app.font_size
        if delta and hasattr(self.app, "_last_rtf"):
            self.app.change_font(delta)
        self.app.font_size = new_size
        # 朗读设置应用到运行中的实例，并重注册全局热键
        try:
            self.app.hotkeys = dict(self.s.get("speech_hotkeys", {}))
            if hasattr(self.app, "speech"):
                self.app.speech.rate = self.s.get("speech_rate", 20)
            self.app._unregister_speech_hotkeys()
            self.app._register_speech_hotkeys()
            self.app._build_menu()
            failed = getattr(self.app, "_hotkey_failed", [])
            if failed:
                self.result_message = (
                    "设置已保存，但以下朗读快捷键未生效：%s；"
                    "请在「朗读」页改用其它组合键。" % "、".join(failed))
        except Exception as exc:
            # 以前这里 except pass：重注册一旦抛异常，界面照旧显示「设置已保存」，
            # 用户以为快捷键生效了，实际一条都没注册上。现在明确报错。
            self.result_message = (
                "设置已保存，但应用朗读快捷键失败：%s；请重试或改用其它组合键。"
                % (exc,))
        if not self.result_message:
            self.result_message = ("设置已保存：默认字号 %d 磅，语速 %d。"
                                   % (new_size // 2, self.s.get("speech_rate", 20)))
        return True

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OK:
            self.apply()
            self.close(True)
        elif cid == self.CID_CANCEL:
            self.close(False)
        elif cid == self.CID_APPLY:
            self.apply()
        elif cid == self.CID_CONV_OPENOUT:
            p = str(self.cs.get("out_dir") or "")
            try:
                if p and os.path.isdir(p):
                    os.startfile(p)
                    self.app._status("已打开转换保存文件夹。")
                else:
                    self.app._status("转换保存文件夹不存在：" + p)
            except Exception as e:
                self.app._status("打开转换保存文件夹失败：" + str(e))
        elif cid == self.CID_SPK_RESET:
            defaults = {"toggle": "Ctrl+P", "rate_up": "Ctrl+Shift+Up",
                        "rate_down": "Ctrl+Shift+Down",
                        "voice_next": "Ctrl+Shift+Right",
                        "voice_prev": "Ctrl+Shift+Left"}
            for key, cid_ in (("toggle", self.CID_SPK_TOGGLE),
                              ("rate_up", self.CID_SPK_RATEUP),
                              ("rate_down", self.CID_SPK_RATEDN),
                              ("voice_next", self.CID_SPK_VNEXT),
                              ("voice_prev", self.CID_SPK_VPREV)):
                win32gui.SetWindowText(self.hwnds[cid_], defaults[key])
        elif cid == self.CID_LIB_OPEN:
            try:
                data.DATA_DIR.mkdir(parents=True, exist_ok=True)
                os.startfile(str(data.DATA_DIR))
            except Exception as e:
                self.app._status("打开书库文件夹失败：" + str(e))
        elif cid == self.CID_LIB_CLEAR:
            n = data.clear_recent()
            self._refresh_lib_info()
            self.app._refresh_menus()
            # 与转换工坊任务列表同一套：念清除数量，与「已清空 N 项」一致。
            if n:
                self.app._status("已清空 %d 条。列表为空。" % n)
            else:
                self.app._status("列表为空。")
        elif cid == self.CID_CACHE_CLEAR:
            st = data.ocr_cache_stats()
            if not st["books"]:
                self.app._status("当前没有 OCR 识别缓存。")
                return
            if getattr(self.app, "loading", False):
                self.message_box("当前正在识别书籍。请先停止后台识别（「视图」菜单或 Ctrl+Q），"
                    "再清除缓存。",
                    "清除识别缓存",
                    win32con.MB_OK | win32con.MB_ICONWARNING)
                return
            pend = "（其中 %d 本尚未完成识别）" % st["pending"] if st["pending"] else ""
            msg = ("将删除全部 OCR 识别缓存：%d 本，约 %.1f MB%s。\n\n"
                   "若书架中仍存在尚未完成识别的扫描版或图片型书籍，不建议清除："
                   "清除后再次打开这些书籍时，需重新执行识别流程，"
                   "并占用系统资源。\n\n是否继续？"
                   % (st["books"], st["mb"], pend))
            if self.message_box(msg, "清除识别缓存",
                                   win32con.MB_OKCANCEL | win32con.MB_ICONWARNING
                                   | win32con.MB_DEFBUTTON2) == win32con.IDOK:
                data.ocr_cache_clear()
                self._refresh_cache_info()
                self.result_message = ("已清除 OCR 识别缓存：%d 本，约 %.1f MB。"
                                       % (st["books"], st["mb"]))
        elif cid == self.CID_ASSOC_REG:
            ok, msg = data.register_assoc()
            self._refresh_assoc_info()
            self.app._status(msg)
        elif cid == self.CID_ASSOC_UNREG:
            ok, msg = data.unregister_assoc()
            self._refresh_assoc_info()
            self.app._status(msg)
        elif cid == self.CID_ASSOC_DEFAULT:
            ok, msg = data.set_default_assoc()
            self._refresh_assoc_info()
            self.app._status(msg)


# ==================== 列表对话框（书签 / 书库） ====================
class ListDialog(ModalDialog):
    W, H = 700, 470
    CID_LIST = 2001
    CID_OPEN, CID_DEL, CID_CLOSE = 1, 2002, 2
    # Shift+F10 / 右键菜单命令
    CID_MENU_OPEN, CID_MENU_DEL, CID_MENU_ALL = 3001, 3002, 3003
    CID_MENU_COPY, CID_MENU_CLOSE = 3004, 3005
    # 书签列表的编辑菜单（与网页端书签选择态同一套动作）
    CID_MENU_RENAME, CID_MENU_BMCOLL = 3006, 3007

    def __init__(self, app, title, items, kind):
        super().__init__(app, title)
        self.items = list(items)      # (path, pos, label, time)
        self.kind = kind              # "bookmark" | "library" | "favorite"
        self._sel_anchor = 0          # Shift+方向键连选的锚点
        # 程序自己挪光标（删除后落回原位）时不念「已选中」：
        # 否则读屏会先念一遍条目、再念删除结果，两句话抢着说。
        # 与转换工坊任务列表同一套口径。
        self._quiet_sel = False
        self._build()

    def _build(self):
        self.ctl("Static",
                 "列表（上下方向键选择，Shift+方向键连选，Ctrl+A 全选，"
                 "回车打开，Delete 删除，Shift+F10 或右键打开操作菜单）：",
                 16, 12, 660, 22, _auto_id(), tabstop=False)
        lb = self.ctl("ListBox", "", 16, 40, 656, 320, self.CID_LIST,
                      win32con.LBS_NOTIFY | win32con.LBS_HASSTRINGS |
                      win32con.LBS_EXTENDEDSEL |
                      win32con.WS_VSCROLL | win32con.WS_BORDER,
                      win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(lb, name="书籍条目列表",
                          help_text="上下方向键浏览，Shift+方向键连选，"
                                    "Ctrl+A 全选，Delete 删除选中项，"
                                    "Shift+F10 或右键打开操作菜单。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:1261")
        self._fill()
        self.button("打开", 366, 376, 100, self.CID_OPEN, default=True)
        if self.kind in ("bookmark", "favorite", "library"):
            self.button("删除选中项", 476, 376, 110, self.CID_DEL)
        self.button("关闭", 596, 376, 76, self.CID_CLOSE)

    def _fill(self):
        lb = self.hwnds[self.CID_LIST]
        win32gui.SendMessage(lb, 0x0184, 0, 0)   # LB_RESETCONTENT
        for p, pos, label, tm in self.items:
            name = Path(p).name
            if self.kind == "bookmark":
                txt = "%s ｜ 位置 %d ｜ %s ｜ %s" % (name, pos, label[:22], tm)
            else:
                txt = "%s ｜ %s ｜ %s" % (name, label[:28], tm)
            win32gui.SendMessage(lb, LB_ADDSTRING, 0, txt)
        if self.items:
            win32gui.SendMessage(lb, LB_SETCURSEL, 0, 0)
            win32gui.SendMessage(lb, LB_SETSEL, 1, 0)

    def _selected_indices(self):
        """返回全部选中项索引；无多选时回退到当前项。"""
        lb = self.hwnds[self.CID_LIST]
        n = win32gui.SendMessage(lb, LB_GETSELCOUNT, 0, 0)
        if n and n != -1:
            arr = (ctypes.c_int * n)()
            got = u32.SendMessageW(lb, LB_GETSELITEMS, n,
                                   ctypes.cast(arr, ctypes.c_void_p).value)
            if got and got != -1:
                return [arr[i] for i in range(min(got, n))]
        i = win32gui.SendMessage(lb, LB_GETCURSEL, 0, 0)
        return [i] if 0 <= i < len(self.items) else []

    def _selected(self):
        idxs = self._selected_indices()
        if not idxs:
            return -1, None
        i = idxs[0]
        return i, self.items[i]

    def select_all(self):
        lb = self.hwnds[self.CID_LIST]
        for i in range(len(self.items)):
            win32gui.SendMessage(lb, LB_SETSEL, 1, i)
        notify_a11y(lb, child=1)
        # 全选播报与转换工坊任务列表口径一致：报项目数。
        self.app._status("已全选 %d 项。" % len(self.items))

    def _move_selection(self, vk, extend=False):
        """方向键移动当前项；按住 Shift 时以锚点为起点扩展选择。

        对话框管理器会吞掉列表的方向键，因此这里自行处理，保证只读列表的
        键盘操作与读屏朗读一致。
        """
        lb = self.hwnds[self.CID_LIST]
        n = win32gui.SendMessage(lb, LB_GETCOUNT, 0, 0)
        if n <= 0:
            return
        cur = win32gui.SendMessage(lb, LB_GETCURSEL, 0, 0)
        if cur < 0:
            cur = 0
        nxt = cur + (-1 if vk == win32con.VK_UP else 1)
        nxt = max(0, min(n - 1, nxt))
        if extend:
            anchor = min(self._sel_anchor, n - 1)
        else:
            anchor = nxt
            self._sel_anchor = nxt
        for i in range(n):
            win32gui.SendMessage(lb, LB_SETSEL, 0, i)
        for i in range(min(anchor, nxt), max(anchor, nxt) + 1):
            win32gui.SendMessage(lb, LB_SETSEL, 1, i)
        win32gui.SendMessage(lb, LB_SETCURSEL, nxt, 0)
        win32gui.SendMessage(lb, LB_SETTOPINDEX, nxt, 0)
        notify_a11y(lb, child=nxt + 1)
        # Shift 连选 / 单选都主动报「已选中」：与转换工坊任务列表一致，
        # 光标每落到一项，读屏就念「文件名 已选中（共选中 N 项）」。
        # 光标落到未选中项时不念（不提示「未选择」）。
        self._announce_selection_state(lb, nxt)

    def _announce_selection_state(self, lb, idx):
        """播报当前项是否已选中：选中念「xx 已选中」，未选中保持安静。

        书库 / 书签 / 收藏夹列表共用。用 LB_GETSEL 判断当前光标项是否在
        选区里——按住 Shift 连选时每项都被系统标为选中，光标每挪一项就念
        一次；松开 Shift 后光标到未选中项自然安静。
        文案与转换工坊任务列表完全一致：单个念「xx 已选中。」，多个念
        「xx 已选中。共选中 N 项。」（句号分隔，不用逗号）。
        """
        # 程序自己挪光标（删除后落回原位）时不念「已选中」，
        # 否则读屏会先念一遍条目、再念删除结果，两句话抢着说。
        if getattr(self, "_quiet_sel", False):
            return
        try:
            if not win32gui.SendMessage(lb, LB_GETSEL, idx, 0):
                # 光标这项不在选区里：不提示，交给读屏按普通列表项朗读
                return
            ln = win32gui.SendMessage(lb, LB_GETTEXTLEN, idx, 0)
            buf = ctypes.create_unicode_buffer(max(1, ln + 1))
            u32.SendMessageW(lb, LB_GETTEXT, idx, ctypes.addressof(buf))
            name = buf.value
            selcount = win32gui.SendMessage(lb, LB_GETSELCOUNT, 0, 0)
            # 念「文件名 已选中」，不再把其它选中项逐个念一遍（太长、冗余）
            if selcount > 1:
                self.app._status("%s 已选中。共选中 %d 项。" % (name, selcount))
            else:
                self.app._status("%s 已选中。" % name)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:1370")

    def copy_paths(self):
        idxs = self._selected_indices()
        if not idxs:
            return
        text = "\r\n".join(self.items[i][0] for i in idxs
                           if 0 <= i < len(self.items))
        try:
            k32 = ctypes.windll.kernel32
            k32.GlobalAlloc.restype = wintypes.HGLOBAL
            k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            k32.GlobalLock.restype = wintypes.LPVOID
            k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            buf = text.encode("utf-16-le") + b"\x00\x00"
            if not u32.OpenClipboard(0):
                return
            try:
                u32.EmptyClipboard()
                h = k32.GlobalAlloc(GMEM_MOVEABLE, len(buf))
                p = k32.GlobalLock(h)
                ctypes.memmove(p, buf, len(buf))
                k32.GlobalUnlock(h)
                u32.SetClipboardData(CF_UNICODETEXT, h)
            finally:
                u32.CloseClipboard()
            self.app._status("已复制 %d 条路径。" % len(idxs))
        except Exception:
            self.app._status("复制路径失败。")

    def rename_bookmark_selected(self):
        """书签列表：改一条书签的名称，与网页端书签重命名读同一份数据。"""
        idxs = self._selected_indices()
        chosen = [i for i in idxs if 0 <= i < len(self.items)]
        if len(chosen) != 1:
            self.app._status("请先选择一条书签。")
            return
        p, pos, label, tm = self.items[chosen[0]]
        dlg = CollectNameDialog(self, "重命名书签",
                               label="书签名称：", preset=label)
        name = dlg.result()
        if not name:
            return
        name = name[:80]
        if data.rename_bookmark(p, pos, name):
            self.items[chosen[0]] = (p, pos, name, tm)
            self._fill()
            notify_a11y(self.hwnds[self.CID_LIST])
            self.app._status("已重命名为：%s" % name)
        else:
            self.app._status("重命名书签未完成。")

    def move_bookmark_book_to_collection(self):
        """书签列表：把书签所在的书移动到收藏夹，名称不存在即新建。"""
        idxs = self._selected_indices()
        chosen = [i for i in idxs if 0 <= i < len(self.items)]
        if not chosen:
            return
        dlg = CollectNameDialog(self, "把书移动到收藏夹")
        name = dlg.result()
        if not name:
            return
        paths = list(dict.fromkeys(str(self.items[i][0]) for i in chosen))
        data.add_collection(name)
        for p in paths:
            data.add_book_collection(p, name)
        self.app._status("已移动 %d 本到收藏夹「%s」。" % (len(paths), name))

    def show_context_menu(self, from_keyboard=False):
        """Shift+F10 / 右键菜单：对选中的书签、书库或收藏条目操作。

        键盘触发时菜单要落在列表上，而不是鼠标光标处——读屏用户按
        Shift+F10 时鼠标可能停在桌面或别的窗口，菜单弹到屏幕角落会
        让人完全找不到焦点。
        """
        has = bool(self._selected_indices())
        flags = MF_STRING | (0 if has else MF_GRAYED)
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, flags, self.CID_MENU_OPEN, "打开选中项(&O)\t回车")
        # 书签模式：改书签名称、把书签所在的书移动到收藏夹（名称不存在即新建）
        if getattr(self, "kind", "") == "bookmark":
            win32gui.AppendMenu(menu, flags, self.CID_MENU_RENAME,
                                "重命名书签(&N)…")
            win32gui.AppendMenu(menu, flags, self.CID_MENU_BMCOLL,
                                "把书移动到收藏夹(&C)…")
        # 书库模式：标为已读 / 未读、加入收藏夹、移出当前收藏夹
        if getattr(self, "kind", "") == "library":
            win32gui.AppendMenu(menu, flags, self.CID_MENU_READ,
                                "标为已读(&R)")
            win32gui.AppendMenu(menu, flags, self.CID_MENU_UNREAD,
                                "标为未读(&U)")
            win32gui.AppendMenu(menu, flags, self.CID_MENU_TOCOLL,
                                "移动到收藏夹(&C)…")
            if self._cat not in (self.CAT_ALL, self.CAT_READ, self.CAT_UNREAD):
                win32gui.AppendMenu(menu, flags, self.CID_MENU_RMCOLL,
                                    "移出「%s」(&M)" % self._cat)
                win32gui.AppendMenu(menu, flags, self.CID_MENU_DELCOLL,
                                    "删除收藏夹「%s」(&K)" % self._cat)
            win32gui.AppendMenu(menu, flags, self.CID_MENU_OPENFOLD,
                                "打开所在文件夹(&F)")
            win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, flags, self.CID_MENU_DEL, "删除选中项(&D)\tDelete")
        win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, MF_STRING, self.CID_MENU_ALL, "全选(&A)\tCtrl+A")
        win32gui.AppendMenu(menu, flags, self.CID_MENU_COPY, "复制完整路径(&C)")
        win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, MF_STRING, self.CID_MENU_CLOSE, "关闭(&X)")
        if from_keyboard:
            # 定位到列表左上角，键盘用户能用方向键接着往下找菜单项。
            lb = self.hwnds.get(self.CID_LIST)
            if lb:
                l, t, _, _ = win32gui.GetWindowRect(lb)
                pt = (l + 120, t + 80)
            else:
                l, t, _, _ = win32gui.GetWindowRect(self.hwnd)
                pt = (l + 120, t + 80)
        else:
            p = wintypes.POINT()
            u32.GetCursorPos(ctypes.byref(p))
            pt = (p.x, p.y)
        try:
            win32gui.TrackPopupMenu(menu, 0x0002, pt[0], pt[1], 0,
                                    self.hwnd, None)
        finally:
            win32gui.DestroyMenu(menu)

    def on_key(self, hwnd, vk):
        lb = self.hwnds.get(self.CID_LIST)
        if hwnd not in (self.hwnd, lb):
            return False
        # 列表操作只在列表真正持有焦点时生效；按钮上时交由对话框管理器处理。
        on_list = win32gui.GetFocus() == lb
        if not on_list:
            return False
        ctrl = bool(win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
        shift = bool(win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000)
        if ctrl and vk == ord("A"):
            self.select_all()
            return True
        if shift and vk == win32con.VK_F10:
            self.show_context_menu(from_keyboard=True)
            return True
        if vk == win32con.VK_DELETE and not ctrl:
            self.delete_selected()
            return True
        if (hwnd in (self.hwnd, lb) and not ctrl
                and vk in (win32con.VK_UP, win32con.VK_DOWN)):
            self._move_selection(vk, shift)
            return True
        return False

    def on_context_menu(self, hwnd, lparam):
        if hwnd not in (self.hwnd, self.hwnds.get(self.CID_LIST)):
            return False
        self.show_context_menu()
        return True

    def _first_focus(self):
        return self.hwnds[self.CID_LIST]

    def open_selected(self):
        i, it = self._selected()
        if not it:
            self.app._status("请先选择一个条目。")
            return
        path, pos = it[0], it[1]
        if not os.path.isfile(path):
            self.app._status("文件已不存在：" + path)
            return
        self.close(True)
        if self.app.current_path != path:
            self.app.open_document(path, jump=pos)
        else:
            self.app.goto_position(pos)
            self.app._status("已跳转：%s ｜ 位置 %d" % (Path(path).name, pos))

    def delete_selected(self):
        idxs = self._selected_indices()
        chosen = {i for i in idxs if 0 <= i < len(self.items)}
        if not chosen:
            return
        # 先在删除前取好名称快照：删完 self.items 里索引会整体前移，
        # 用旧索引去取会把「下一条」当成「刚删的那条」念出来。
        del_names = [Path(self.items[i][0]).name for i in sorted(chosen)
                     if 0 <= i < len(self.items)]
        if self.kind == "bookmark":
            b = data.load_bookmarks()
            pairs = {(str(self.items[i][0]), int(self.items[i][1]))
                     for i in chosen}
            for path, items in list(b.items()):
                keep = [it for it in items
                        if (str(path), int(it.get("pos", -1))) not in pairs]
                if keep:
                    b[str(path)] = keep
                else:
                    b.pop(str(path), None)
            data.save_bookmarks(b)
        else:
            paths = {str(self.items[i][0]) for i in chosen}
            d = data.load_library()
            key = "favorites" if self.kind == "favorite" else "recent"
            d[key] = [it for it in d.get(key, [])
                      if str(it.get("path", "")) not in paths]
            data.save_library(d)
        self.items = [it for i, it in enumerate(self.items) if i not in chosen]
        self._fill()
        notify_a11y(self.hwnds[self.CID_LIST])
        self.app._refresh_menus()
        # 删除后把光标落到原来位置上的那一项，和转换工坊任务列表一致：
        # 连续按 Delete 可以顺着往下删，读屏用户也不用再找刚才删到哪儿了。
        # 用 _quiet_sel 静音这次挪光标，避免抢在删除结果播报之前念「已选中」。
        left = len(self.items)
        if left:
            pos = min(min(chosen), left - 1)
            lb = self.hwnds[self.CID_LIST]
            self._quiet_sel = True
            try:
                win32gui.SendMessage(lb, LB_SETSEL, 0, -1)
                win32gui.SendMessage(lb, LB_SETSEL, 1, pos)
                win32gui.SendMessage(lb, LB_SETCURSEL, pos, 0)
                win32gui.SendMessage(lb, LB_SETTOPINDEX, max(0, pos - 3), 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:1592")
            finally:
                self._quiet_sel = False
        # 只说结果：删了哪个（序号+名称）、还剩多少或已空。与转换工坊
        # 任务列表同一套：单文件念「已删除第N项：文件名」，多文件只念数量。
        first = min(chosen)
        if len(chosen) == 1 and del_names:
            msg = "已删除第 %d 项：%s。" % (first + 1, del_names[0])
        else:
            msg = "已删除 %d 项。" % len(chosen)
        msg += ("剩余 %d 项。" % left) if left else "列表为空。"
        self.app._status(msg)

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OPEN or (cid == self.CID_LIST and code == LBN_DBLCLK):
            self.open_selected()
        elif cid == self.CID_LIST and code == LBN_SELCHANGE:
            # 普通方向键改变当前项时更新连选锚点；Shift 连选期间不更新。
            if not (win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000):
                self._sel_anchor = win32gui.SendMessage(
                    self.hwnds[self.CID_LIST], LB_GETCURSEL, 0, 0)
            # 鼠标点击选中：也报「已选中」（与键盘 Shift 连选一致）。
            # 键盘走 _move_selection 已播报，不重复；这里只补鼠标路径。
            self._announce_selection_state(
                self.hwnds[self.CID_LIST],
                win32gui.SendMessage(self.hwnds[self.CID_LIST],
                                     LB_GETCURSEL, 0, 0))
        elif cid == self.CID_DEL:
            self.delete_selected()
        elif cid == self.CID_CLOSE:
            self.close(False)
        elif cid == self.CID_MENU_OPEN:
            self.open_selected()
        elif cid == self.CID_MENU_DEL:
            self.delete_selected()
        elif cid == self.CID_MENU_RENAME:
            self.rename_bookmark_selected()
        elif cid == self.CID_MENU_BMCOLL:
            self.move_bookmark_book_to_collection()
        elif cid == self.CID_MENU_ALL:
            self.select_all()
        elif cid == self.CID_MENU_COPY:
            self.copy_paths()
        elif cid == self.CID_MENU_CLOSE:
            self.close(False)


# ==================== 功能介绍（纯文本，读屏友好） ====================
class IntroDialog(ModalDialog):
    """显示《功能介绍与开源声明》全文：原生多行只读 Edit，方向键可滚动。"""
    W, H = 780, 640
    CID_TEXT = 2101
    CID_CLOSE = 2

    def __init__(self, app, title, text, hint=None):
        super().__init__(app, title)
        self.text = text
        self.hint = hint or "功能介绍与开源声明"
        self._build()

    def _build(self):
        self.ctl("Static",
                 self.hint + "（方向键 / PageUp / PageDown 滚动，Esc 关闭）：",
                 16, 12, 740, 22, _auto_id(), tabstop=False)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        h = self.ctl("Edit", "", 16, 40, 740, 518, self.CID_TEXT, st,
                     win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(h, name="文档正文",
                          help_text="文档正文：使用方向键、PageUp、"
                                    "PageDown 滚动，Esc 关闭。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:1666")
        # 放开 Edit 默认文本长度上限，保证长文档完整可读
        win32gui.SendMessage(h, 0x00C5, 0, 200000)   # EM_LIMITTEXT
        self.set_text(self.CID_TEXT, self.text)
        # 光标停在开头，读屏从第一行开始朗读
        win32gui.SendMessage(h, 0x00B1, 0, 0)        # EM_SETSEL
        self.button("关闭", 660, 570, 100, self.CID_CLOSE, default=True)

    def _first_focus(self):
        return self.hwnds[self.CID_TEXT]

    def on_command(self, cid, code, lparam):
        if cid == self.CID_CLOSE:
            self.close(False)


# ==================== 学习笔记 / 摘录 ====================
def export_notes_file(items):
    """把笔记/摘录写成固定路径的 UTF-8 BOM 文本，返回 (路径, 错误)。

    用固定文件 + 自动打开，避免再引入一个另存为对话框（那样会多一套
    焦点与读屏状态）；用户可在记事本里另存到任意位置。
    """
    import time as _time
    lines = [data.APP_NAME + " - 笔记与摘录导出",
             "导出时间：" + _time.strftime("%Y-%m-%d %H:%M:%S"),
             "共 %d 条" % len(items), "=" * 40, ""]
    for i, it in enumerate(items, 1):
        kind = "笔记" if it.get("kind") == "note" else "摘录"
        lines.append("第 %d 条 [%s] %s" % (i, kind, it.get("title", "")))
        lines.append("书籍路径：%s" % it.get("path", ""))
        lines.append("位置：第 %d 字　时间：%s" %
                     (int(it.get("pos", 0)), it.get("time", "")))
        lines.append("选中原文：%s" % it.get("quote", ""))
        lines.append("笔记内容：%s" % it.get("text", ""))
        lines.append("-" * 40)
    out = data.DATA_DIR / "笔记与摘录导出.txt"
    try:
        data.DATA_DIR.mkdir(parents=True, exist_ok=True)
        out.write_text("\r\n".join(lines), encoding="utf-8-sig")
        return out, None
    except Exception as e:
        return None, str(e)


class NoteEditDialog(ModalDialog):
    """为选中文本写笔记：原生多行 Edit，Tab / 方向键 / 回车全程可达。

    原文框只读，笔记框可编辑；两个控件都有名称与帮助文本。这里完全不碰
    阅读区的 RichEdit 与它的焦点模型，所以不影响原有读屏与键盘操作。
    """
    W, H = 720, 500
    CID_QUOTE = 2201
    CID_TEXT = 2202
    CID_OK = 1
    CID_CANCEL = 2

    def __init__(self, app, quote, text="", title=None):
        super().__init__(app, title or (data.APP_NAME + " - 写笔记"))
        self.quote = str(quote or "")
        self.result_text = str(text or "")
        self.saved = False
        self._build()

    def _build(self):
        self.label("选中的原文（只读；按 Tab 键切换到笔记输入框）：",
                   16, 12, 680, 22)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER | win32con.ES_AUTOVSCROLL)
        q = self.ctl("Edit", "", 16, 38, 680, 150, self.CID_QUOTE, st,
                     win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(q, name="选中的原文（只读）",
                          help_text="选中的原文，只读；按 Tab 键进入笔记内容输入框。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:1742")
        win32gui.SendMessage(q, 0x00C5, 0, 200000)   # EM_LIMITTEXT
        self.set_text(self.CID_QUOTE, self.quote or "（没有选中文字）")
        win32gui.SendMessage(q, 0x00B1, 0, 0)        # EM_SETSEL 光标在开头

        self.label("笔记内容（可输入多行；Ctrl+回车 或 点「保存」保存，Esc 取消）：",
                   16, 198, 680, 22)
        st2 = (win32con.ES_MULTILINE | win32con.ES_WANTRETURN |
               win32con.WS_VSCROLL | win32con.WS_BORDER | win32con.ES_AUTOVSCROLL)
        t = self.ctl("Edit", "", 16, 224, 680, 190, self.CID_TEXT, st2,
                     win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(t, name="笔记内容",
                          help_text="在这里输入笔记；Ctrl 加回车保存，Esc 取消。"
                                    "可用方向键、PageUp、PageDown 浏览已输入的内容。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:1759")
        win32gui.SendMessage(t, 0x00C5, 0, 200000)
        self.set_text(self.CID_TEXT, self.result_text)
        win32gui.SendMessage(t, 0x00B1, 0, 0)

        self.button("保存(&S)", 470, 424, 110, self.CID_OK, default=True)
        self.button("取消(&C)", 590, 424, 106, self.CID_CANCEL)

    def _first_focus(self):
        return self.hwnds[self.CID_TEXT]

    def _save(self):
        self.result_text = self.edit_text(self.CID_TEXT).strip()
        self.saved = True
        self.close(True)

    def on_key(self, hwnd, vk):
        ctrl = bool(win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
        if ctrl and vk == win32con.VK_RETURN:
            self._save()
            return True
        return False

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OK:
            self._save()
        elif cid == self.CID_CANCEL:
            self.close(False)


class NotesDialog(ListDialog):
    """笔记与摘录管理：直接复用 ListDialog 已验证的键盘、连选、右键菜单
    与读屏通知逻辑，只替换数据来源与条目文字。

    条目文字包含类型、书名、位置、内容摘要与时间，读屏朗读的内容不因
    新增功能而改变；列表仍是原生 ListBox，没有自绘、没有新增 UIA 节点。
    """
    W, H = 700, 520
    CID_EDIT = 3101
    CID_EXPORT = 3102
    CID_ALL = 3103
    CID_MENU_EDIT2 = 3104
    CID_MENU_EXPORT = 3105

    def __init__(self, app, path=None):
        self.book_path = path
        self.show_all = True
        # 传空列表让基类 _build 的首次 _fill 安全跑完，随后换成真实数据。
        super().__init__(app, data.APP_NAME + " - 笔记与摘录管理", [], "note")
        self.items = data.notes_for(None)
        self._build_extra()
        self._fill()

    def _build_extra(self):
        # 基类在 kind 不是 bookmark/favorite/library 时不建删除按钮，这里补上。
        self.button("删除选中项(&D)", 16, 376, 120, self.CID_DEL)
        self.button("编辑内容(&E)", 16, 420, 120, self.CID_EDIT)
        self.button("导出(&X)", 146, 420, 110, self.CID_EXPORT)
        self.checkbox("显示全部书籍的笔记(&A)", 270, 420, 230,
                      self.CID_ALL, True)
        self.label("回车跳转到原文，Delete 删除，Shift+F10 或右键打开操作菜单，Ctrl+A 全选。",
                   16, 458, 660, 22)

    def _fill(self):
        lb = self.hwnds[self.CID_LIST]
        win32gui.SendMessage(lb, 0x0184, 0, 0)      # LB_RESETCONTENT
        for it in self.items:
            kind = "笔记" if it.get("kind") == "note" else "摘录"
            body = (it.get("text") or it.get("quote") or "")
            body = body.replace("\r", " ").replace("\n", " ")
            txt = "[%s] %s ｜ 位置 %d ｜ %s ｜ %s" % (
                kind, it.get("title") or Path(str(it.get("path", ""))).name,
                int(it.get("pos", 0)), body[:36], it.get("time", ""))
            win32gui.SendMessage(lb, LB_ADDSTRING, 0, txt)
        if self.items:
            win32gui.SendMessage(lb, 0x0186, 0, 0)  # LB_SETCURSEL
            win32gui.SendMessage(lb, LB_SETSEL, 1, 0)

    def open_selected(self):
        i, it = self._selected()
        if not it:
            self.app._status("请先选择一条笔记或摘录。")
            return
        path, pos = str(it.get("path", "")), int(it.get("pos", 0))
        if not os.path.isfile(path):
            self.app._status("笔记对应的书已不存在：" + path)
            return
        kind = "笔记" if it.get("kind") == "note" else "摘录"
        self.close(True)
        if self.app.current_path != path:
            self.app.open_document(path, jump=pos)
        else:
            self.app.goto_position(pos)
        detail = (it.get("text") or it.get("quote") or "").strip()
        self.app._say("已跳转到第 %d 字。%s内容：%s" %
                      (pos, kind, detail[:160]))

    def edit_selected(self):
        i, it = self._selected()
        if not it:
            self.app._status("请先选择一条笔记或摘录。")
            return
        dlg = NoteEditDialog(self.app, it.get("quote", ""), it.get("text", ""),
                             data.APP_NAME + " - 编辑笔记")
        dlg.run()
        if dlg.saved:
            data.update_note(it.get("id"), dlg.result_text)
            self.items = data.notes_for(None if self.show_all else self.book_path)
            self._fill()
            notify_a11y(self.hwnds[self.CID_LIST])
            self.app._say("笔记已保存。共 %d 条。" % len(self.items))

    def delete_selected(self):
        idxs = self._selected_indices()
        chosen = {i for i in idxs if 0 <= i < len(self.items)}
        if not chosen:
            return
        ids = [self.items[i].get("id") for i in sorted(chosen)]
        # 删除前取好名称快照：删完 self.items 索引整体前移，旧索引取不到。
        del_labels = [str(self.items[i].get("title") or
                          Path(str(self.items[i].get("path", ""))).name)
                      for i in sorted(chosen)]
        n = data.remove_notes(ids)
        self.items = [it for i, it in enumerate(self.items) if i not in chosen]
        self._fill()
        notify_a11y(self.hwnds[self.CID_LIST])
        # 删除后把光标落到原来位置上的那一项（与工坊/基类一致），
        # 用 _quiet_sel 静音这次挪光标，避免抢在删除结果播报之前念「已选中」。
        left = len(self.items)
        if left:
            pos = min(min(chosen), left - 1)
            lb = self.hwnds[self.CID_LIST]
            self._quiet_sel = True
            try:
                win32gui.SendMessage(lb, LB_SETSEL, 0, -1)
                win32gui.SendMessage(lb, LB_SETSEL, 1, pos)
                win32gui.SendMessage(lb, LB_SETCURSEL, pos, 0)
                win32gui.SendMessage(lb, LB_SETTOPINDEX, max(0, pos - 3), 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:1898")
            finally:
                self._quiet_sel = False
        # 只说结果：单条念「已删除第N项：标题」，多条只念数量，与工坊口径一致。
        first = min(chosen)
        if len(chosen) == 1 and del_labels:
            msg = "已删除第 %d 项：%s。" % (first + 1, del_labels[0])
        else:
            msg = "已删除 %d 项。" % len(chosen)
        msg += ("剩余 %d 项。" % left) if left else "列表为空。"
        self.app._status(msg)

    def toggle_scope(self):
        self.show_all = self.is_checked(self.CID_ALL)
        self.items = data.notes_for(None if self.show_all else self.book_path)
        self._fill()
        notify_a11y(self.hwnds[self.CID_LIST])
        self.app._status("已切换为%s，共 %d 条。" % (
            "显示全部书籍的笔记与摘录" if self.show_all else "仅当前这本书",
            len(self.items)))

    def export_notes(self):
        items = list(self.items)
        if not items:
            self.app._status("当前没有可导出的笔记或摘录。")
            return
        out, err = export_notes_file(items)
        if err:
            self.app._say("导出笔记失败：" + err)
            return
        self.app._say("已导出 %d 条到 %s，已打开该文件。" %
                      (len(items), out))
        try:
            os.startfile(str(out))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:1933")

    def copy_paths(self):
        # 重写为复制笔记内容，避免基类把 dict 当 4 元组解包。
        i, it = self._selected()
        if not it:
            return
        text = ((it.get("text") or "") + "\r\n" +
                (it.get("quote") or ""))
        try:
            k32 = ctypes.windll.kernel32
            k32.GlobalAlloc.restype = wintypes.HGLOBAL
            k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            k32.GlobalLock.restype = wintypes.LPVOID
            k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            buf = text.encode("utf-16-le") + b"\x00\x00"
            if not u32.OpenClipboard(0):
                return
            try:
                u32.EmptyClipboard()
                h = k32.GlobalAlloc(GMEM_MOVEABLE, len(buf))
                p = k32.GlobalLock(h)
                ctypes.memmove(p, buf, len(buf))
                k32.GlobalUnlock(h)
                u32.SetClipboardData(CF_UNICODETEXT, h)
            finally:
                u32.CloseClipboard()
            self.app._status("已复制该条笔记与原文。")
        except Exception:
            self.app._status("复制失败。")

    def show_context_menu(self, from_keyboard=False):
        has = bool(self._selected_indices())
        flags = MF_STRING | (0 if has else MF_GRAYED)
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, flags, self.CID_MENU_OPEN,
                            "跳转到原文(&O)\t回车")
        win32gui.AppendMenu(menu, flags, self.CID_MENU_EDIT2,
                            "编辑笔记内容(&E)")
        win32gui.AppendMenu(menu, flags, self.CID_MENU_DEL,
                            "删除选中项(&D)\tDelete")
        win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, MF_STRING, self.CID_MENU_EXPORT,
                            "导出全部(&X)")
        win32gui.AppendMenu(menu, MF_STRING, self.CID_MENU_ALL,
                            "全选(&A)\tCtrl+A")
        win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, MF_STRING, self.CID_MENU_CLOSE, "关闭(&C)")
        if from_keyboard:
            lb = self.hwnds.get(self.CID_LIST)
            if lb:
                l, t, _, _ = win32gui.GetWindowRect(lb)
                pt = (l + 120, t + 80)
            else:
                l, t, _, _ = win32gui.GetWindowRect(self.hwnd)
                pt = (l + 120, t + 80)
        else:
            p = wintypes.POINT()
            u32.GetCursorPos(ctypes.byref(p))
            pt = (p.x, p.y)
        try:
            win32gui.TrackPopupMenu(menu, 0x0002, pt[0], pt[1], 0,
                                    self.hwnd, None)
        finally:
            win32gui.DestroyMenu(menu)

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OPEN or (cid == self.CID_LIST and code == LBN_DBLCLK):
            self.open_selected()
        elif cid == self.CID_LIST and code == LBN_SELCHANGE:
            if not (win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000):
                self._sel_anchor = win32gui.SendMessage(
                    self.hwnds[self.CID_LIST], LB_GETCURSEL, 0, 0)
            # 鼠标点击选中也报「已选中」：与转换工坊任务列表同一套。
            # 键盘走 _move_selection 已播报，不重复；这里只补鼠标路径。
            self._announce_selection_state(
                self.hwnds[self.CID_LIST],
                win32gui.SendMessage(self.hwnds[self.CID_LIST],
                                     LB_GETCURSEL, 0, 0))
        elif cid == self.CID_DEL or cid == self.CID_MENU_DEL:
            self.delete_selected()
        elif cid == self.CID_CLOSE or cid == self.CID_MENU_CLOSE:
            self.close(False)
        elif cid == self.CID_EDIT or cid == self.CID_MENU_EDIT2:
            self.edit_selected()
        elif cid == self.CID_EXPORT or cid == self.CID_MENU_EXPORT:
            self.export_notes()
        elif cid == self.CID_ALL:
            self.toggle_scope()
        elif cid == self.CID_MENU_OPEN:
            self.open_selected()
        elif cid == self.CID_MENU_ALL:
            self.select_all()
        elif cid == self.CID_MENU_COPY:
            self.copy_paths()


# ==================== 书架封面（装饰性背景，零新增 UIA 节点） ====================
WM_APP_COVER_READY = 0x8000 + 21
SPI_GETHIGHCONTRAST = 0x0042
HCF_HIGHCONTRASTON = 0x0001
COLOR_BTNFACE = 15
COLOR_BTNTEXT = 18
COLOR_WINDOW = 5
COLOR_WINDOWTEXT = 8


def _high_contrast_on():
    """系统是否处于高对比度模式；此时封面一律用系统颜色，不画彩色与图片。"""
    class HIGHCONTRAST(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT),
                    ("dwFlags", wintypes.DWORD),
                    ("lpszDefaultScheme", wintypes.LPWSTR)]
    try:
        hc = HIGHCONTRAST()
        hc.cbSize = ctypes.sizeof(HIGHCONTRAST)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETHIGHCONTRAST, ctypes.sizeof(HIGHCONTRAST),
            ctypes.byref(hc), 0)
        return bool(ok and (hc.dwFlags & HCF_HIGHCONTRASTON))
    except Exception:
        return False


def _epub_cover_bytes(path):
    """EPUB 直接读 zip 里的封面图，纯 Python、毫秒级、不启外部进程。"""
    try:
        import re, zipfile
        with zipfile.ZipFile(str(path)) as z:
            cand = [n for n in z.namelist()
                    if re.search(r"(^|/)cover[^/]*\.(jpe?g|png|webp)$",
                                 n, re.I)]
            if not cand:
                return None
            b = z.read(cand[0])
            return b if len(b) > 1024 else None
    except Exception:
        return None


def _extract_cover_bytes(path, timeout=8):
    """任意格式封面：EPUB 走 zip 快路径，其余交给 Calibre 的 ebook-meta。

    只在后台线程里跑，主线程绝不等待；失败一律返回 None，由界面显示
    「文字封面」，与 Apple Books / 微信读书对无封面书的处理一致。
    """
    if str(path).lower().endswith(".epub"):
        b = _epub_cover_bytes(path)
        if b:
            return b
    try:
        import shutil, subprocess, tempfile, hashlib
        meta = r"C:\Program Files\Calibre2\ebook-meta.exe"
        if not os.path.isfile(meta):
            meta = shutil.which("ebook-meta")
        if not meta:
            return None
        key = hashlib.md5(str(path).encode("utf-8")).hexdigest()[:12]
        tmp = Path(tempfile.gettempdir()) / ("moxiang_cover_%s.jpg" % key)
        try:
            tmp.unlink()
        except OSError as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2095")
        subprocess.run([meta, str(path), "--get-cover", str(tmp)],
                       timeout=timeout,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW",
                                             0x08000000))
        if tmp.exists() and tmp.stat().st_size > 1024:
            return tmp.read_bytes()
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_ui.py:2104")
    return None


def _cover_bmp(data, w, h):
    """把封面字节缩放成精确尺寸的 24 位 BMP，返回 (临时路径, 宽, 高)。"""
    import io, tempfile
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((w, h))
    canvas = Image.new("RGB", (w, h), (240, 240, 240))
    canvas.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    fd, name = tempfile.mkstemp(prefix="moxiang_cv_", suffix=".bmp")
    os.close(fd)
    canvas.save(name, "BMP")
    return Path(name), w, h


class CoverListDialog(ListDialog):
    """书库 / 最近阅读 / 收藏夹：右侧显示封面，左侧列表一字不改。

    无障碍约束（动手前评估结论）：
      · 封面画在父窗口背景上，不新建任何子控件，UIA/MSAA 树零新增节点；
      · 列表位置、宽度、条目文字与 MSAA 名称保持原样，Tab 焦点顺序不变；
      · 选中项仍由原生 ListBox 朗读，封面变化不抢焦点、不发朗读通知；
      · 封面提取放后台线程，主线程绝不等待，读屏键盘响应不受影响；
      · 高对比度模式只用系统颜色，不用硬编码颜色，也不显示图片。
    """
    W, H = 960, 520
    COVER_RECT = (690, 40, 940, 340)
    _cache = {}          # 书籍路径 -> 封面字节 or None
    # 书库模式（kind="library"）的额外控件 ID
    CID_CAT = 2501       # 分类下拉：全部 / 已读 / 未读 / 各收藏夹
    CID_SORT = 2502      # 排序下拉：按名称 / 按最近打开 / 按进度
    CID_CLEAR = 2503     # 清除分类（回到全部）
    CID_SEARCH = 2504    # 搜索框：按书名 / 文件名即时过滤
    # 书库菜单命令（标为已读/未读、移动到收藏夹）
    CID_MENU_READ = 3101
    CID_MENU_UNREAD = 3102
    CID_MENU_TOCOLL = 3103
    CID_MENU_RMCOLL = 3104
    CID_MENU_NEWCOLL = 3105
    CID_MENU_OPENFOLD = 3106
    CID_MENU_DELCOLL = 3107
    # 收藏夹子菜单偏移（CID_MENU_TOCOLL + i）
    # 分类值
    CAT_ALL = "全部"
    CAT_READ = "已读"
    CAT_UNREAD = "未读"
    # 排序值
    SORT_RECENT = "recent"
    SORT_NAME = "name"
    SORT_PROG = "prog"

    def __init__(self, app, title, items, kind):
        self._cover_bytes = None
        self._cover_path = None
        self._cover_seq = 0
        self._cat = self.CAT_ALL          # 当前分类
        self._sort = "recent"             # recent=按最近打开；name=按名称；prog=按进度
        self._keyword = ""                # 搜索关键词（按书名/文件名）
        self._library_meta = {}           # 路径 -> {"status","percent","collections"}
        if kind == "library":
            # 书库模式：保存全量元数据，供分类/排序/已读未读使用
            for it in data.library_items():
                self._library_meta[str(it["path"])] = it
        super().__init__(app, title, items, kind)
        if kind == "library":
            self._add_library_controls()
            self.items = self._filtered_items()   # 按分类/排序填列表
            self._fill()                          # 应用分类与排序
        self._request_cover_for_current()

    # ---------- 书库模式：分类 / 排序控件 ----------
    def _add_library_controls(self):
        """在列表上方加分类下拉、排序下拉与「清除分类」按钮，并把列表下移。

        书库是「书库」菜单的主视图：分类（全部/已读/未读/收藏夹）、
        排序（按名称/按最近打开）都常驻，用户用 Tab 就能到达，读屏逐项朗读。
        """
        lb = self.hwnds[self.CID_LIST]
        win32gui.SetWindowPos(lb, 0, 16, 118, 656, 242,
                              win32con.SWP_NOZORDER)
        # 搜索框：按书名/文件名即时过滤（标准书库都有搜索）
        self.ctl("Static", "搜索：", 16, 86, 52, 22, _auto_id(), tabstop=False)
        self.search = self.ctl("Edit", "", 68, 82, 200, 26, self.CID_SEARCH,
                               win32con.ES_AUTOHSCROLL,
                               win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(self.search, name="搜索书库",
                          help_text="按书名或文件名过滤书库；输入即筛选，"
                                    "按 Tab 移到分类下拉。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2198")
        # 分类：下拉列出「全部 / 已读 / 未读」+ 各收藏夹
        self.ctl("Static", "分类：", 276, 56, 52, 22, _auto_id(), tabstop=False)
        self.cat = self.ctl("ComboBox", "", 328, 52, 200, 200, self.CID_CAT,
                            win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL)
        names = [self.CAT_ALL, self.CAT_READ, self.CAT_UNREAD]
        names += data.list_collections()
        for nm in names:
            win32gui.SendMessage(self.cat, CB_ADDSTRING, 0, nm)
        win32gui.SendMessage(self.cat, CB_SETCURSEL, 0, 0)
        self.button("清除分类(&C)", 536, 52, 110, self.CID_CLEAR)
        # 排序：按名称（ABC）或按最近打开、按进度
        self.ctl("Static", "排序：", 396, 86, 52, 22, _auto_id(), tabstop=False)
        self.sort = self.ctl("ComboBox", "", 448, 82, 200, 200, self.CID_SORT,
                             win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL)
        for nm in ("按最近打开", "按名称", "按进度"):
            win32gui.SendMessage(self.sort, CB_ADDSTRING, 0, nm)
        win32gui.SendMessage(self.sort, CB_SETCURSEL, 0, 0)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(self.cat, name="分类",
                          help_text="筛选书库：全部、已读、未读或某个收藏夹。"
                                    "用上下方向键选择，按 Tab 离开。")
            a11y.annotate(self.sort, name="排序",
                          help_text="书库排序：按最近打开（最后打开的在前）、"
                                    "按名称（字母顺序）、按进度（读得最多的在前）。"
                                    "用上下方向键选择。")
            a11y.annotate(self.hwnds[self.CID_CLEAR], name="清除分类",
                          help_text="清除当前分类筛选，回到显示全部书籍。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2228")

    def _filtered_items(self):
        """按当前分类 + 搜索 + 排序返回要显示的条目 (path, pos, label, time)。"""
        allit = list(getattr(self, "_library_meta", {}).values())
        # 分类过滤
        if self._cat == self.CAT_READ:
            allit = [x for x in allit if x.get("status") == "read"]
        elif self._cat == self.CAT_UNREAD:
            allit = [x for x in allit if x.get("status") != "read"]
        elif self._cat not in (self.CAT_ALL, ""):
            allit = [x for x in allit if self._cat in x.get("collections", [])]
        # 搜索过滤：按书名或文件名（大小写不敏感）
        kw = (getattr(self, "_keyword", "") or "").strip().lower()
        if kw:
            allit = [x for x in allit
                     if kw in str(x.get("title", "")).lower()
                     or kw in str(x.get("path", "")).lower()]
        # 排序：按名称（ABC）或按最近打开、按进度
        if self._sort == self.SORT_NAME:
            allit = sorted(allit, key=lambda x: x.get("title", "").lower())
        elif self._sort == self.SORT_PROG:
            allit = sorted(allit, key=lambda x: int(x.get("percent", 0) or 0),
                           reverse=True)
        else:
            allit = sorted(allit, key=lambda x: x.get("time", ""), reverse=True)
        return [(x["path"], 0, x["title"], x.get("time", "")) for x in allit]

    def _rebuild_library(self):
        """按当前分类/排序重建列表。"""
        self.items = self._filtered_items()
        self._fill()
        self._request_cover_for_current()
        if self.items:
            self.app._status("书库 %s：%d 本。" % (
                self._cat, len(self.items)))
        else:
            self.app._status("书库 %s：暂无书籍。" % self._cat)

    def _fill(self):
        """填充列表；书库模式额外显示「已读 / 未读 + 进度百分比」，
        让读屏念条目文字时就知道这本书读到多少、是否读完。"""
        lb = self.hwnds[self.CID_LIST]
        win32gui.SendMessage(lb, 0x0184, 0, 0)   # LB_RESETCONTENT
        islib = self.kind == "library" and self._library_meta
        for p, pos, label, tm in self.items:
            name = Path(p).name
            if islib:
                m = self._library_meta.get(str(p), {})
                st = m.get("status", "unread")
                pct = int(m.get("percent", 0) or 0)
                mark = "已读" if st == "read" else "未读"
                # 状态（已读/未读）在前，进度百分比随后，读屏一次听全
                txt = "%s ｜ %s ｜ %s ｜ 进度 %d%% ｜ %s" % (
                    name, label[:28], mark, pct, tm)
            elif self.kind == "bookmark":
                txt = "%s ｜ 位置 %d ｜ %s ｜ %s" % (name, pos, label[:22], tm)
            else:
                txt = "%s ｜ %s ｜ %s" % (name, label[:28], tm)
            win32gui.SendMessage(lb, LB_ADDSTRING, 0, txt)
        if self.items:
            win32gui.SendMessage(lb, LB_SETCURSEL, 0, 0)
            win32gui.SendMessage(lb, LB_SETSEL, 1, 0)

    # ---------- 封面请求（后台线程，不阻塞读屏） ----------
    def _request_cover_for_current(self):
        lb = self.hwnds[self.CID_LIST]
        idx = win32gui.SendMessage(lb, LB_GETCURSEL, 0, 0)
        if idx < 0 or idx >= len(self.items):
            self._cover_path = None
            self._cover_bytes = None
            self._invalidate_cover()
            return
        path = str(self.items[idx][0])
        self._cover_path = path
        if path in CoverListDialog._cache:
            self._cover_bytes = CoverListDialog._cache[path]
            self._invalidate_cover()
            return
        self._cover_bytes = None
        self._invalidate_cover()      # 先画文字封面，立即可见
        self._cover_seq += 1
        seq = self._cover_seq

        def work():
            b = _extract_cover_bytes(path)
            CoverListDialog._cache[path] = b
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_COVER_READY, seq, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:2318")

        import threading
        threading.Thread(target=work, daemon=True).start()

    def _invalidate_cover(self):
        x0, y0, x1, y1 = self.COVER_RECT
        try:
            win32gui.InvalidateRect(self.hwnd, (x0, y0, x1, y1), True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2328")

    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == WM_APP_COVER_READY:
            if (int(wparam) == self._cover_seq
                    and self._cover_path in CoverListDialog._cache):
                self._cover_bytes = CoverListDialog._cache[self._cover_path]
                self._invalidate_cover()
            return 0
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                self._paint_cover(hdc)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:2342")
            win32gui.EndPaint(hwnd, ps)
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    def on_command(self, cid, code, lparam):
        super().on_command(cid, code, lparam)
        if cid == self.CID_LIST and code == LBN_SELCHANGE:
            self._request_cover_for_current()
            return
        # ---- 书库模式：分类 / 排序 / 清除分类 ----
        if cid == self.CID_CAT and code == CBN_SELCHANGE:
            n = win32gui.SendMessage(self.hwnds[self.CID_CAT],
                                       CB_GETCURSEL, 0, 0)
            if n >= 0:
                ln = win32gui.SendMessage(self.hwnds[self.CID_CAT],
                                          CB_GETLBTEXTLEN, n, 0)
                buf = ctypes.create_unicode_buffer(max(1, ln + 1))
                # lParam 是指针：必须传缓冲区地址，不能传 buffer 对象
                u32.SendMessageW(self.hwnds[self.CID_CAT], CB_GETLBTEXT, n,
                                 ctypes.addressof(buf))
                self._cat = buf.value or self.CAT_ALL
                self._rebuild_library()
        elif cid == self.CID_SORT and code == CBN_SELCHANGE:
            n = win32gui.SendMessage(self.hwnds[self.CID_SORT],
                                       CB_GETCURSEL, 0, 0)
            if n == 1:
                self._sort = self.SORT_NAME
            elif n == 2:
                self._sort = self.SORT_PROG
            else:
                self._sort = self.SORT_RECENT
            self._rebuild_library()
        elif cid == self.CID_SEARCH and code == win32con.EN_CHANGE:
            # 搜索框即时过滤：按书名/文件名（在 _filtered_items 里做）
            self._keyword = self.edit_text(self.CID_SEARCH)
            self._rebuild_library()
        elif cid == self.CID_CLEAR:
            # 清除分类：回到「全部」；也清空搜索框
            self._cat = self.CAT_ALL
            self._keyword = ""
            try:
                win32gui.SendMessage(self.hwnds[self.CID_CAT], CB_SETCURSEL, 0, 0)
                self.set_text(self.CID_SEARCH, "")
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:2387")
            self._rebuild_library()
            self.app._status("已清除分类与搜索，显示全部书籍。")
        elif cid == self.CID_MENU_READ:
            self._set_read_status(True)
        elif cid == self.CID_MENU_UNREAD:
            self._set_read_status(False)
        elif cid == self.CID_MENU_TOCOLL:
            self._move_to_collection()
        elif cid == self.CID_MENU_RMCOLL:
            self._remove_from_collection()
        elif cid == self.CID_MENU_NEWCOLL:
            self._new_collection_and_add()
        elif cid == self.CID_MENU_OPENFOLD:
            self._open_selected_folder()
        elif cid == self.CID_MENU_DELCOLL:
            self._delete_current_collection()

    # ---------- 书库模式：已读 / 未读 / 收藏夹 ----------
    def _set_read_status(self, read):
        """把选中项标为已读或未读。"""
        idxs = self._selected_indices()
        chosen = [i for i in idxs if 0 <= i < len(self.items)]
        if not chosen:
            return
        for i in chosen:
            data.set_book_status(self.items[i][0],
                                 "read" if read else "unread")
            m = self._library_meta.get(str(self.items[i][0]))
            if m:
                m["status"] = "read" if read else "unread"
        word = "已读" if read else "未读"
        self._rebuild_library()
        self.app._status("已标为%s：%d 本。" % (word, len(chosen)))

    def _move_to_collection(self):
        """把选中项加入一个收藏夹（输入收藏夹名，可新建）。"""
        idxs = self._selected_indices()
        chosen = [i for i in idxs if 0 <= i < len(self.items)]
        if not chosen:
            return
        dlg = CollectNameDialog(self, "把选中书籍加入收藏夹：")
        name = dlg.result()
        if not name:
            return
        n = 0
        for i in chosen:
            p = self.items[i][0]
            data.add_book_collection(p, name)
            m = self._library_meta.get(str(p))
            if m and name not in m.get("collections", []):
                m.setdefault("collections", []).append(name)
            n += 1
        self.app._status("已加入收藏夹「%s」：%d 本。" % (name, n))
        # 分类下拉里补上新收藏夹
        win32gui.SendMessage(self.hwnds[self.CID_CAT], CB_ADDSTRING, 0, name)
        self._rebuild_library()

    def _remove_from_collection(self):
        """把选中项移出当前分类所对应的收藏夹。"""
        if self._cat in (self.CAT_ALL, self.CAT_READ, self.CAT_UNREAD):
            self.app._status("请先选择某个收藏夹作为分类，再移出书籍。")
            return
        idxs = self._selected_indices()
        chosen = [i for i in idxs if 0 <= i < len(self.items)]
        if not chosen:
            return
        n = 0
        for i in chosen:
            p = self.items[i][0]
            data.remove_book_collection(p, self._cat)
            m = self._library_meta.get(str(p))
            if m:
                m["collections"] = [c for c in m.get("collections", [])
                                    if c != self._cat]
            n += 1
        self._rebuild_library()
        self.app._status("已从收藏夹「%s」移出：%d 本。" % (self._cat, n))

    def _new_collection_and_add(self):
        """新建收藏夹并立刻把选中书放进去。"""
        idxs = self._selected_indices()
        chosen = [i for i in idxs if 0 <= i < len(self.items)]
        if not chosen:
            return
        dlg = CollectNameDialog(self, "新建收藏夹并加入选中书籍：")
        name = dlg.result()
        if not name:
            return
        data.add_collection(name)
        n = 0
        for i in chosen:
            p = self.items[i][0]
            data.add_book_collection(p, name)
            m = self._library_meta.get(str(p))
            if m and name not in m.get("collections", []):
                m.setdefault("collections", []).append(name)
            n += 1
        win32gui.SendMessage(self.hwnds[self.CID_CAT], 0x0143, 0, name)
        self._rebuild_library()
        self.app._status("已新建收藏夹「%s」并加入 %d 本。" % (name, n))

    def _open_selected_folder(self):
        """在资源管理器中打开选中书所在的文件夹，并选中该文件。

        标准书库都有这个入口（苹果图书「显示所在文件夹」、Kindle
        「打开所在文件夹」）：用户在书库里找不到文件路径时靠它。
        """
        idxs = self._selected_indices()
        path = None
        for i in idxs:
            if 0 <= i < len(self.items):
                path = str(self.items[i][0])
                break
        if not path:
            return
        folder = str(Path(path).parent)
        try:
            os.startfile(folder)
            self.app._status("已在资源管理器中打开：%s" % Path(path).name)
        except Exception:
            self.app._status("无法打开所在文件夹：" + folder)

    def _delete_current_collection(self):
        """删除当前分类所对应的收藏夹（书本身仍在书库里，不被删除）。"""
        if self._cat in (self.CAT_ALL, self.CAT_READ, self.CAT_UNREAD):
            self.app._status("请先选择某个收藏夹作为分类，再删除它。")
            return
        name = self._cat
        # 确认：删除收藏夹会把它里面的书从这个收藏夹移出，但书还在书库。
        MB_YESNO = 0x00000004
        MB_ICONQUESTION = 0x00000020
        ans = self.message_box("确定删除收藏夹「%s」吗？\n\n收藏夹里的书不会被删除，"
            "只是不再属于这个收藏夹；书库中仍然保留。" % name,
            data.APP_NAME + " - 书库", MB_YESNO | MB_ICONQUESTION)
        if ans != 6:      # IDYES
            return
        data.remove_collection(name)
        # 分类下拉里去掉这一项
        try:
            win32gui.SendMessage(self.hwnds[self.CID_CAT], 0x0145, 0, name)  # CB_DELETESTRING
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2529")
        self._cat = self.CAT_ALL
        win32gui.SendMessage(self.hwnds[self.CID_CAT], CB_SETCURSEL, 0, 0)
        self._rebuild_library()
        self.app._status("已删除收藏夹「%s」。" % name)

    # ---------- 纯背景绘制 ----------
    def _paint_cover(self, hdc):
        x0, y0, x1, y1 = self.COVER_RECT
        w, h = x1 - x0, y1 - y0
        g = ctypes.windll.gdi32
        u = ctypes.windll.user32
        g.CreateSolidBrush.argtypes = [wintypes.DWORD]
        g.CreateSolidBrush.restype = wintypes.HBRUSH
        g.GetSysColorBrush.argtypes = [ctypes.c_int]
        g.GetSysColorBrush.restype = wintypes.HBRUSH
        g.GetSysColor.argtypes = [ctypes.c_int]
        g.GetSysColor.restype = wintypes.DWORD
        g.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        g.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.DeleteDC.argtypes = [wintypes.HDC]
        g.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.HDC,
                             ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        u.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                               wintypes.HBRUSH]
        u.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                                ctypes.POINTER(wintypes.RECT), wintypes.UINT]
        u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                 wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                 wintypes.UINT]
        u.LoadImageW.restype = wintypes.HANDLE

        hc = _high_contrast_on()
        rect = wintypes.RECT(x0, y0, x1, y1)
        if hc:
            # 高对比度：只用系统颜色，不显示图片、不用硬编码颜色。
            u.FillRect(hdc, ctypes.byref(rect),
                       g.GetSysColorBrush(COLOR_BTNFACE))
            g.SetBkMode(hdc, 1)
            g.SetTextColor(hdc, g.GetSysColor(COLOR_BTNTEXT))
        else:
            # 底色/文字取系统窗口色：Win11 浅色、深色与高对比度主题自动跟随；
            # 纯颜色变化，不新增任何控件，读屏名称与键盘焦点不受影响。
            u.FillRect(hdc, ctypes.byref(rect), g.GetSysColorBrush(COLOR_WINDOW))
            g.SetBkMode(hdc, 1)
            g.SetTextColor(hdc, g.GetSysColor(COLOR_WINDOWTEXT))

        # 真实封面：画成功就直接返回
        if self._cover_bytes and not hc:
            tmp = None
            try:
                tmp, bw, bh = _cover_bmp(self._cover_bytes, w - 8, h - 8)
                hbmp = u.LoadImageW(None, str(tmp), win32con.IMAGE_BITMAP,
                                    0, 0, win32con.LR_LOADFROMFILE)
                if hbmp:
                    mem = g.CreateCompatibleDC(hdc)
                    old = g.SelectObject(mem, hbmp)
                    g.BitBlt(hdc, x0 + 4, y0 + 4, bw, bh, mem, 0, 0,
                             0x00CC0020)   # SRCCOPY
                    g.SelectObject(mem, old)
                    g.DeleteDC(mem)
                    g.DeleteObject(hbmp)
                    return
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_ui.py:2599")
            finally:
                if tmp:
                    try:
                        tmp.unlink()
                    except OSError as _e:
                        _diag.swallow(_e, "moxiang_reader_ui.py:2605")

        # 文字封面：无封面 / TXT / 提取失败时，画书名与说明（装饰性，
        # 不进 UIA 树；读屏仍只朗读左侧列表里的书名条目）。
        idx = win32gui.SendMessage(self.hwnds[self.CID_LIST], LB_GETCURSEL, 0, 0)
        if 0 <= idx < len(self.items):
            name = str(self.items[idx][2] or Path(str(self.items[idx][0])).name)
            ext = Path(str(self.items[idx][0])).suffix.upper().lstrip(".") or "未知格式"
        else:
            name, ext = "", ""
        if not name:
            return
        text = "%s\n\n格式：%s\n\n本机未检测到封面，已用文字封面代替。" % (
            name[:60], ext)
        tr = wintypes.RECT(x0 + 18, y0 + 60, x1 - 18, y1 - 60)
        font = int(getattr(self.app, "f_base", 0) or 0)
        oldf = g.SelectObject(hdc, font) if font else 0
        u.DrawTextW(hdc, text, -1, ctypes.byref(tr),
                    win32con.DT_CENTER | win32con.DT_WORDBREAK |
                    win32con.DT_NOPREFIX)
        if oldf:
            g.SelectObject(hdc, oldf)


# ---------------------------------------------------------------------------
# 收藏夹命名输入框
# ---------------------------------------------------------------------------
def _pick_folder_native(owner_hwnd, title):
    """系统「选择文件夹」对话框；返回绝对路径，取消或失败返回 None。

    注意（踩过的坑）：SHBrowseForFolderW 返回 64 位 PIDL 指针必须声明
    restype=c_void_p；BROWSEINFOW 的指针字段用 c_void_p + cast 赋值。
    """
    try:
        class BROWSEINFOW(ctypes.Structure):
            _fields_ = [("hwndOwner", wintypes.HWND),
                        ("pidlRoot", ctypes.c_void_p),
                        ("pszDisplayName", ctypes.c_void_p),
                        ("lpszTitle", ctypes.c_void_p),
                        ("ulFlags", wintypes.UINT),
                        ("lpfn", ctypes.c_void_p),
                        ("lParam", wintypes.LPARAM),
                        ("iImage", ctypes.c_int)]
        sh = ctypes.windll.shell32
        ole = ctypes.windll.ole32
        sh.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
        sh.SHBrowseForFolderW.restype = ctypes.c_void_p
        sh.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        sh.SHGetPathFromIDListW.restype = wintypes.BOOL
        ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole.OleInitialize.argtypes = [ctypes.c_void_p]
        ole.OleInitialize.restype = ctypes.c_long
        hr = ole.OleInitialize(None) & 0xFFFFFFFF
        com_ok = hr in (0x00000000, 0x00000001)
        try:
            namebuf = ctypes.create_unicode_buffer(260)
            titlebuf = ctypes.create_unicode_buffer(title)
            bi = BROWSEINFOW()
            bi.hwndOwner = owner_hwnd
            bi.pszDisplayName = ctypes.cast(namebuf, ctypes.c_void_p)
            bi.lpszTitle = ctypes.cast(titlebuf, ctypes.c_void_p)
            bi.ulFlags = 0x0001 | 0x0010 | (0x0040 if com_ok else 0)
            pidl = sh.SHBrowseForFolderW(ctypes.byref(bi))
            if not pidl:
                return None
            try:
                pathbuf = ctypes.create_unicode_buffer(4096)
                if not sh.SHGetPathFromIDListW(ctypes.c_void_p(pidl),
                                               ctypes.cast(pathbuf, ctypes.c_void_p)):
                    return None
                return pathbuf.value or None
            finally:
                ole.CoTaskMemFree(ctypes.c_void_p(pidl))
        finally:
            if com_ok:
                ole.OleUninitialize()
    except Exception:
        return None


class PortableDialog(ModalDialog):
    """设置 → 创建绿色便携版：选版本、选保存位置、是否同时生成 ZIP。

    全部为原生控件（Edit / Button / Checkbox），中文标签 + 助记符，
    Tab 可达，读屏逐项朗读，回车确认、Esc 取消。
    """
    W, H = 660, 330
    CID_VER = 2611
    CID_DEST = 2612
    CID_BROWSE = 2613
    CID_ZIP = 2614
    CID_OK = 1
    CID_CANCEL = 2

    def __init__(self, parent):
        # parent 可直接传 ReaderApp（没有 .app 属性），也兼容带 .app 的包装对象
        super().__init__(getattr(parent, "app", parent), "创建绿色便携版")
        self.parent = parent
        self.opts = None
        self._build()

    def _build(self):
        import moxiang_portable as port
        cur = data.APP_VER
        self.label("从当前安装的版本创建绿色便携版：整个程序文件夹可直接拷走或压缩发给别人，免安装运行。",
                   16, 14, 620, 22)
        self.label("书库、设置、书签、手机配对码全部保存在程序目录的「便携数据」文件夹，不在本机留痕。",
                   16, 38, 620, 22)
        self.label("版本号（默认当前 v%s；填其他版本号需本机已装有该版本）：" % cur, 16, 78, 620, 20)
        e1 = self.edit(cur, 16, 100, 120, self.CID_VER)
        self.label("保存到文件夹：", 16, 142, 200, 20)
        e2 = self.edit(str(port.default_dest_parent()), 16, 164, 470, self.CID_DEST)
        self.button("浏览(&B)...", 494, 162, 140, self.CID_BROWSE)
        self.checkbox("同时生成 ZIP 压缩包，方便直接发给别人（约 1.7 GB，压缩需要一两分钟）",
                      16, 208, 620, self.CID_ZIP, checked=True)
        self.label("说明：点击「开始创建」后本窗口关闭，主界面状态栏显示进度，完成后弹窗告知保存位置。",
                   16, 240, 620, 22)
        self.button("开始创建(&S)", 404, 282, 116, self.CID_OK, default=True)
        self.button("取消(&C)", 530, 282, 100, self.CID_CANCEL)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(e1, name="版本号", help_text="要创建便携版的版本号，默认当前版本 v%s。" % cur)
            a11y.annotate(e2, name="保存到文件夹",
                          help_text="便携版文件夹与压缩包保存到哪个文件夹；可直接输入路径。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2730")

    def _first_focus(self):
        return self.hwnds[self.CID_VER]

    def result(self):
        self.run()
        return self.opts

    def on_key(self, hwnd, vk):
        if vk == win32con.VK_RETURN:
            # 多行/普通 Edit 的回车在 IsDialogMessage 中默认触发默认按钮，
            # 这里显式确认，保证在输入框里按回车也能开始。
            self._confirm()
            return True
        return False

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OK:
            self._confirm()
        elif cid == self.CID_BROWSE:
            cur = (self.edit_text(self.CID_DEST) or "").strip().strip('"')
            start = cur if os.path.isdir(cur) else str(Path.home())
            p = _pick_folder_native(self.hwnd, "选择便携版保存到哪个文件夹（可直接输入路径）")
            if p:
                self.set_text(self.CID_DEST, p)
                self.app._status("保存位置：" + p)
        elif cid == self.CID_CANCEL:
            self.close(False)

    def _confirm(self):
        import moxiang_portable as port
        ver = (self.edit_text(self.CID_VER) or "").strip()
        dest = (self.edit_text(self.CID_DEST) or "").strip().strip('"')
        if not ver:
            self.app._status("请输入版本号，例如 %s。" % data.APP_VER)
            win32gui.SetFocus(self.hwnds[self.CID_VER])
            return
        if not re.match(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,20}$", ver):
            self.app._status("版本号只能包含数字、字母、点、横线。")
            win32gui.SetFocus(self.hwnds[self.CID_VER])
            return
        if not dest:
            self.app._status("请选择或输入保存到哪个文件夹。")
            win32gui.SetFocus(self.hwnds[self.CID_DEST])
            return
        # 定位该版本的源目录：默认当前目录；不是当前版本时在本机常见安装位置里找
        root = str(port.app_root())
        cur_ver = port._src_version(root) or data.APP_VER
        if ver != cur_ver:
            cands = [Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "电子书阅读器",
                     Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "电子书阅读器测试版"]
            hit = None
            for c in cands:
                if c.resolve() == Path(root).resolve():
                    continue
                if port._src_version(c) == ver and (c / "src" / "moxiang_app.py").is_file():
                    hit = c
                    break
            if hit is None:
                self.app._status("本机只找到版本 %s，没有找到版本 %s 的完整程序目录。" % (cur_ver, ver))
                self.message_box("没有找到版本 %s 的程序目录。\n\n当前安装的是版本 %s。\n"
                    "如需从其他版本创建，请先安装该版本（或把它的程序文件夹装到本机），\n"
                    "再在对应版本里用同一个菜单创建。" % (ver, cur_ver),
                    "创建绿色便携版", win32con.MB_OK | win32con.MB_ICONINFORMATION)
                return
            root = str(hit)
        destp = Path(dest)
        try:
            destp.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self.app._status("保存文件夹无法创建：%s" % str(e)[:60])
            return
        out = destp / port.folder_name(ver, port._app_name(root))
        if out.exists():
            self.message_box("目标文件夹已存在：\n\n%s\n\n请先改名或删除它，或换一个保存位置。" % out,
                "创建绿色便携版", win32con.MB_OK | win32con.MB_ICONWARNING)
            win32gui.SetFocus(self.hwnds[self.CID_DEST])
            return
        self.opts = {"version": ver, "dest": str(destp),
                     "zip": bool(self.is_checked(self.CID_ZIP)), "root": root}
        self.close(True)


class CollectNameDialog(ModalDialog):
    """输入收藏夹名（新建 / 加入时用）。回车确认，Esc 取消。

    原生单行 Edit，Tab / 方向键 / 回车全程可达，读屏逐项朗读。
    """
    W, H = 420, 190
    CID_NAME = 2601
    CID_OK = 1
    CID_CANCEL = 2

    def __init__(self, parent, title, label="收藏夹名称：", preset=""):
        super().__init__(parent.app, title)
        self.parent = parent
        self.name = ""
        self.label_text = label
        self.preset = preset
        self._build()

    def _label_name(self):
        return self.label_text.rstrip("：:")

    def _build(self):
        self.label(self.label_text, 16, 20, 380, 22)
        e = self.ctl("Edit", "", 16, 46, 380, 28, self.CID_NAME,
                     win32con.ES_AUTOHSCROLL, win32con.WS_EX_CLIENTEDGE)
        if self.preset:
            self.set_text(self.CID_NAME, self.preset)
            win32gui.SendMessage(e, 0x00B1, 0, -1)   # EM_SETSEL 全选，便于直接改名
        try:
            import moxiang_a11y as a11y
            a11y.annotate(e, name=self._label_name(),
                          help_text="输入%s；按回车确认，Esc 取消。"
                                    % self._label_name())
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2848")
        self.button("确定(&O)", 200, 92, 100, self.CID_OK, default=True)
        self.button("取消(&C)", 310, 92, 90, self.CID_CANCEL)

    def _first_focus(self):
        return self.hwnds[self.CID_NAME]

    def result(self):
        """运行模态框并返回输入的收藏夹名（取消/空返回空串）。"""
        self.run()
        return (self.name or "").strip()

    def _confirm(self):
        self.name = self.edit_text(self.CID_NAME).strip()
        if not self.name:
            self.app._status("%s不能为空。" % self._label_name())
            return
        self.close(True)

    def on_key(self, hwnd, vk):
        if vk == win32con.VK_RETURN:
            self._confirm()
            return True
        return False

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OK:
            self._confirm()
        elif cid == self.CID_CANCEL:
            self.close(False)


# ---------------------------------------------------------------------------
# 语音库试听（含争渡读屏官方接口）
# ---------------------------------------------------------------------------
def uia_say(hwnd, text):
    """标准 UIA 通知：状态变化时读屏直接念出来，不抢焦点、不打断朗读。"""
    if not text or not hwnd:
        return
    try:
        uia = ctypes.windll.uiautomationcore
        uia.UiaHostProviderFromHwnd.argtypes = [
            wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)]
        uia.UiaHostProviderFromHwnd.restype = ctypes.c_long
        p = ctypes.c_void_p()
        if uia.UiaHostProviderFromHwnd(hwnd, ctypes.byref(p)) == 0 and p.value:
            uia.UiaRaiseNotificationEvent.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                wintypes.LPCWSTR, wintypes.LPCWSTR]
            # NotificationKind_ActionCompleted=2, Processing_All=2
            uia.UiaRaiseNotificationEvent(p, 2, 2, str(text), "")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_ui.py:2900")


CB_ADDSTRING = 0x0143
CB_GETCOUNT = 0x0146
CB_GETCURSEL = 0x0147
CB_GETLBTEXT = 0x0148
CB_GETLBTEXTLEN = 0x0149
CB_RESETCONTENT = 0x014B
CB_SETCURSEL = 0x014E
CBN_SELCHANGE = 1


class VoiceTestDialog(ModalDialog):
    """语音库试听：把争渡读屏、微软在线、系统语音库摆进同一个原生窗口。

    用户按 Tab / 上下方向键 / 空格 / 回车就能逐项试听、停止、重扫与查看
    争渡接口状态；所有控件都是原生控件并带 MSAA 名称与帮助文本，状态变化
    用 UIA 通知主动朗读。全程不碰阅读区 RichEdit、不改主窗口焦点顺序。
    """

    W, H = 720, 476
    CID_VOICE = 2401
    CID_TEXT = 2402
    CID_STATUS = 2403
    CID_PLAY = 2404
    CID_STOP = 2405
    CID_RELOAD = 2406
    CID_ZSTATUS = 2407
    CID_CLOSE = 2408

    DEFAULT_TEXT = (
        "这是一段语音库试听文字。争渡读屏的语音库通过官方接口调用，"
        "使用独立通道朗读，与读屏主通道互不干扰；"
        "微软在线语音和系统语音库也都在列表里，可以随时切换比较。")

    def __init__(self, app):
        super().__init__(app, data.APP_NAME + " - 语音库试听")
        self.voices = []
        self._build()

    def _build(self):
        self.label("语音库试听：用上下方向键选语音库，按「试听」朗读下面的文字。",
                   16, 12, 688, 22)
        self.label("语音库(&V)：", 16, 44, 100, 22)
        combo = self.ctl("ComboBox", "", 116, 40, 576, 220, self.CID_VOICE,
                         win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(
                combo, name="语音库",
                help_text="下拉列表：全部可用语音库，含微软在线语音、系统语音库"
                          "和争渡读屏语音库；未检测到争渡读屏时会自动跳过争渡条目。"
                          "用上下方向键选择，按 Tab 移到试听文本。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2955")

        self.label("试听文本(&X)：", 16, 76, 688, 22)
        st = (win32con.ES_MULTILINE | win32con.ES_WANTRETURN |
              win32con.WS_VSCROLL | win32con.WS_BORDER | win32con.ES_AUTOVSCROLL)
        e = self.ctl("Edit", "", 16, 100, 688, 92, self.CID_TEXT, st,
                     win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(e, name="试听文本",
                          help_text="可编辑多行文本框：输入要用选中语音库朗读的文字。"
                                    "按 Ctrl 加回车立即试听，按 Tab 移到状态框。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2968")
        self.set_text(self.CID_TEXT, self.DEFAULT_TEXT)

        self.label("状态(&S)：", 16, 200, 688, 22)
        st2 = (win32con.ES_MULTILINE | win32con.ES_READONLY |
               win32con.WS_VSCROLL | win32con.WS_BORDER | win32con.ES_AUTOVSCROLL)
        s = self.ctl("Edit", "", 16, 224, 688, 104, self.CID_STATUS, st2,
                     win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(s, name="状态",
                          help_text="只读文本框：显示争渡接口检测结果、已安装语音库"
                                    "与朗读状态。按 Tab 可到达，用方向键浏览内容。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:2982")

        self.button("试听(&T)", 16, 338, 108, self.CID_PLAY, default=True)
        self.button("停止(&P)", 132, 338, 108, self.CID_STOP)
        self.button("重新扫描(&R)", 248, 338, 132, self.CID_RELOAD)
        self.button("争渡状态(&Z)", 388, 338, 132, self.CID_ZSTATUS)
        self.button("关闭(&C)", 528, 338, 108, self.CID_CLOSE)
        self.label("争渡语音库走独立通道，与读屏主通道可用不同语音库，互不干扰；原有语音库一律保留。",
                   16, 380, 688, 22)
        self.label("在争渡设置 → 通道设置 → 通道语音方案设置里，可给独立通道选任意已装语音库。",
                   16, 402, 688, 22)
        self.label("Esc 关闭本窗口；关闭时会停止当前试听，不影响阅读器正文朗读。",
                   16, 424, 688, 22)

        self._fill(self.app.speech.voices_by_id())
        self._show_zdsr_status()

    # ---------- 状态与列表 ----------
    def _status(self, detail, say=None):
        self.set_text(self.CID_STATUS, detail)
        # 状态变化用标准 UIA 通知主动朗读；不发伪造的焦点事件，避免读屏
        # 把「状态更新」误当成「焦点跳到状态框」。
        uia_say(self.hwnd, say or detail.split("\n")[0])

    def _fill(self, voices):
        self.voices = list(voices or [])
        h = self.hwnds[self.CID_VOICE]
        win32gui.SendMessage(h, CB_RESETCONTENT, 0, 0)
        for v in self.voices:
            win32gui.SendMessage(h, win32con.CB_ADDSTRING, 0,
                                 v.get("name", "语音"))
        if not self.voices:
            return
        cur = getattr(self.app.speech, "voice_id", "")
        idx = next((i for i, v in enumerate(self.voices)
                    if v.get("id") == cur), 0)
        win32gui.SendMessage(h, win32con.CB_SETCURSEL, idx, 0)

    def _reload(self):
        self._status("正在重新扫描语音库，请稍候…", "正在重新扫描语音库。")
        try:
            voices = self.app.speech.refresh_voices()
        except Exception:
            voices = []
        self._fill(voices)
        kinds = {}
        for v in self.voices:
            k = v.get("kind", "其它")
            kinds[k] = kinds.get(k, 0) + 1
        zok = bool(getattr(self.app.speech, "zdsr_ok", False))
        detail = ("语音库已刷新，共 %d 个。\n"
                  "微软在线 %d 个、公开在线 %d 个、系统新版 OneCore %d 个、"
                  "系统 SAPI %d 个、争渡读屏 %d 个。\n"
                  "原有语音源全部保留，可直接上下方向键切换比较。\n"
                  "%s" %
                  (len(self.voices), kinds.get("edge", 0),
                   kinds.get("cloud", 0) + kinds.get("baidu", 0),
                   kinds.get("winrt", 0), kinds.get("sapi", 0),
                   kinds.get("zdsr", 0),
                   "争渡读屏已检测到，争渡语音库在列表末尾。" if zok else
                   "未检测到争渡读屏，已自动跳过争渡语音库，切换不会停在没有声音的语音库上。"))
        self._status(detail, "语音库已刷新，共 %d 个。" % len(self.voices))

    def _show_zdsr_status(self):
        try:
            stt = self.app.speech.zdsr_status()
        except Exception:
            stt = {}
        if not stt:
            self._status("朗读服务尚未就绪，按「争渡状态」可重新查询。",
                         "朗读服务尚未就绪。")
            return
        libs = stt.get("installed") or []
        avail = bool(stt.get("available", True))
        lines = [
            "争渡读屏检测：%s" % (
                "已检测到，争渡语音库可用" if avail else
                "未检测到（未安装或未运行），语音库列表已自动跳过争渡条目"),
            "争渡 Web 接口：%s" % ("已连接" if stt.get("web")
                                 else "未开启（自动改用官方接口 DLL）"),
            "朗读通道：%s" % stt.get("channel", "独立通道"),
            "独立通道：%s" % ("就绪" if stt.get("ready") else
                          "待首次朗读时初始化（状态代码 %s）" % stt.get("code")),
            "争渡接口已安装语音库 %d 套：%s" %
            (len(libs), "、".join(libs) if libs else "未检测到"),
            "在争渡里给独立通道选任意一套，本窗口试听立即生效。",
        ]
        if stt.get("message"):
            lines.append("提示：%s" % stt["message"])
        say = ("争渡读屏%s，独立通道%s，检测到 %d 套语音库。" %
               ("已检测到" if avail else "未检测到，已跳过争渡语音库",
                "就绪" if stt.get("ready") else "待初始化", len(libs)))
        self._status("\n".join(lines), say)

    # ---------- 操作 ----------
    def _play(self):
        if not self.voices:
            self._status("还没有语音库，请先按「重新扫描」。",
                         "还没有语音库，请先按重新扫描语音库。")
            return
        idx = win32gui.SendMessage(self.hwnds[self.CID_VOICE],
                                   win32con.CB_GETCURSEL, 0, 0)
        if idx < 0 or idx >= len(self.voices):
            self._status("请先用上下方向键选择一个语音库。",
                         "请先选择一个语音库。")
            return
        v = self.voices[idx]
        if (v.get("kind") == "zdsr"
                and not getattr(self.app.speech, "zdsr_ok", False)):
            self._status("未检测到争渡读屏，已跳过争渡语音库，请改用其它语音库。",
                         "未检测到争渡读屏，已跳过争渡语音库。")
            return
        text = self.edit_text(self.CID_TEXT).strip()
        if not text:
            self._status("试听文本是空的，请输入要朗读的文字。",
                         "试听文本是空的。")
            return
        try:
            # 试听不是正文朗读，它上报的段进度不能挪动主窗口正文光标。
            self.app._speech_follow = False
            ok = self.app.speech.preview(text, v)
        except Exception as e:
            ok = False
            self._status("试听启动失败：%s" % e, "试听启动失败。")
            return
        name = v.get("name", "语音库")
        if ok:
            extra = ("\n争渡语音库走独立通道，读屏主通道的播报不会被打断；"
                     "按「停止」结束试听。" if v.get("kind") == "zdsr" else
                     "\n按「停止」结束试听，或改用其它语音库再试听。")
            self._status("正在用「%s」朗读。%s" % (name, extra),
                         "正在用%s试听。" % name)
        else:
            self._status("朗读服务未就绪，请稍后重试或按「重新扫描」。",
                         "朗读服务未就绪。")

    def _stop(self):
        try:
            self.app.speech.stop()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3122")
        self._status("已停止试听。", "已停止试听。")

    def on_command(self, cid, code, lparam):
        if cid == self.CID_PLAY:
            self._play()
        elif cid == self.CID_STOP:
            self._stop()
        elif cid == self.CID_RELOAD:
            self._reload()
        elif cid == self.CID_ZSTATUS:
            self._show_zdsr_status()
        elif cid == self.CID_CLOSE:
            self.close(False)

    def on_key(self, hwnd, vk):
        ctrl = bool(win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
        if ctrl and vk == win32con.VK_RETURN:
            self._play()
            return True
        return False

    def _first_focus(self):
        return self.hwnds[self.CID_VOICE]

    def close(self, ok=True):
        # 关窗时停掉本次试听，避免窗口消失后声音还在念。
        try:
            self.app.speech.stop()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3152")
        super().close(ok)


class OcrEditDialog(ModalDialog):
    """编辑识别文字（OCR 结果）。

    显示整本 OCR 纯文本，页间用「────── 第N页 ──────」标记分隔。
    保存时按标记把整本切回各页，写入 OCR 编辑覆盖缓存（ocr_edit_set_pages）。
    与识别缓存分离：清识别缓存不丢编辑成果，可随时还原识别结果。

    无障碍：用原生多行 Edit + 读屏注解，Tab / 方向键 / 回车全程可达；
    退出时若有未保存更改，弹「未保存更改」提示（保存 / 放弃 / 取消）。
    """

    W, H = 820, 560
    CID_TEXT = 2301
    CID_SAVE = 1
    CID_CANCEL = 2
    # 菜单命令 ID（用低位段避开文本控件 CID；对话框命令只走自己的 on_command）
    MID_SAVE = 2302
    MID_CLOSE = 2303
    MID_PROOF_PAGE = 2304
    MID_PROOF_ALL = 2305
    CID_PROOF_PAGE = 2306
    CID_PROOF_ALL = 2307
    CID_DEEP = 2308
    CID_PROOF_INFO = 2309
    CID_PROOF_CANCEL = 2310
    # 校对进度/完成/取消消息。绝不能用 WM_APP+2(0x8002)：
    # 它与模块级 WM_APP_FOCUS_BODY 撞号，模态循环会把校对消息当焦点消息
    # 直接 continue 丢弃，导致校对无进度、卡住、取消无反应。用 +25(0x8019)。
    WM_APP_PROOF = win32con.WM_APP + 25
    # 页分隔标记（保存时按它切回各页；正文中出现此串的概率极低）
    PAGE_SEP = "────── 第%d页 ──────"

    def __init__(self, app, path, page_texts, title=None, dirty_note="已修改，尚未保存。",
                 start_page=None):
        """page_texts: {页码: 文本}，编辑前的原文（含缓存识别结果与既有覆盖）。
        start_page: 打开时光标定位到的页码（如用户当前阅读页），便于快速改错。"""
        super().__init__(app, title or (data.APP_NAME + " - 编辑识别文字"))
        self.path = str(path)
        self.page_texts = dict(page_texts)
        self.start_page = start_page
        self.saved = False
        self.dirty_note = str(dirty_note)
        self._dirty = False
        self._proof_q = queue.Queue()
        self._proof_busy = False
        self._proof_cancel = None
        self._build()

    # ---------- 构建 ----------
    def _build(self):
        # 原生菜单栏：Alt+F 打开「文件」，含「保存更改 / 退出」，
        # 满足「菜单当中要有保存」；读屏可逐项朗读并用方向键选择。
        m = win32gui.CreateMenu()
        fm = win32gui.CreateMenu()
        win32gui.AppendMenu(fm, MF_STRING, self.MID_SAVE, "保存更改(&S)\tCtrl+S")
        win32gui.AppendMenu(fm, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(fm, MF_STRING, self.MID_PROOF_PAGE, "一键校对当前页(&P)")
        win32gui.AppendMenu(fm, MF_STRING, self.MID_PROOF_ALL, "一键校对整本书(&A)")
        win32gui.AppendMenu(fm, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(fm, MF_STRING, self.MID_CLOSE, "退出编辑(&E)\tEsc")
        win32gui.AppendMenu(m, MF_POPUP, int(fm), "文件(&F)")
        win32gui.SetMenu(self.hwnd, m)
        self._menu = m
        self._has_menu = True

        self.label(
            "识别出的文字（可直接修改；菜单「文件→保存更改」、Ctrl+S 或点"
            "「保存更改」保存，Esc 退出）。每页之间用「第N页」标记分隔，保存时按它写回各页：",
            16, 12, 780, 22)
        st = (win32con.ES_MULTILINE | win32con.ES_WANTRETURN |
              win32con.WS_VSCROLL | win32con.WS_HSCROLL |
              win32con.WS_BORDER | win32con.ES_AUTOVSCROLL)
        t = self.ctl("Edit", "", 16, 40, 780, 340, self.CID_TEXT, st,
                     win32con.WS_EX_CLIENTEDGE)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(t, name="识别文字内容",
                          help_text="识别出的文字，可修改；Ctrl 加 S 保存，Esc 退出。"
                                    "每页之间用第N页标记分隔。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3236")
        win32gui.SendMessage(t, 0x00C5, 0, 2000000)   # EM_LIMITTEXT
        # 组装整本文本：页间插分隔标记
        lines = []
        pages = sorted(self.page_texts.keys())
        for idx, pg in enumerate(pages):
            if idx:
                lines.append("")
                # 显示给人看的页码用 1-based（第一页=第1页），
                # 内部 page_texts 仍是 0-based；保存时再减回去。
                lines.append(self.PAGE_SEP % (int(pg) + 1))
                lines.append("")
            txt = self.page_texts.get(pg) or ""
            if txt:
                lines.append(str(txt).rstrip("\n"))
        self._set_edit_text("\n".join(lines))
        # 定位到当前页：把光标放到「第N页」分隔符之后，便于立即改这一页
        if self.start_page is not None:
            full = self.edit_text(self.CID_TEXT)
            # start_page 是 0-based，显示标记是 1-based
            sep = (self.PAGE_SEP % (int(self.start_page) + 1))
            idx = full.find(sep)
            if idx >= 0:
                # 文本已转成 \r\n，跳过分隔符后的整个换行（1~2 个字符）到下一行开头
                target = idx + len(sep)
                while target < len(full) and full[target] in "\r\n":
                    target += 1
                win32gui.SendMessage(t, 0x00B1, 0, 0)   # EM_SETSEL 光标在开头
                u32.SendMessageW(t, 0x00B1, target, target)  # EM_SETSEL 定位到页
                u32.SendMessageW(t, 0x00B7, 0, 1)        # EM_SCROLLCARET
            else:
                win32gui.SendMessage(t, 0x00B1, 0, 0)
        else:
            win32gui.SendMessage(t, 0x00B1, 0, 0)   # EM_SETSEL 光标在开头

        self.button("校对当前页(&P)", 16, 388, 130, self.CID_PROOF_PAGE)
        self.button("校对整本书(&A)", 154, 388, 130, self.CID_PROOF_ALL)
        self.button("取消校对", 480, 388, 100, self.CID_PROOF_CANCEL)
        self.checkbox("神经模型复核（较慢）", 292, 390, 180, self.CID_DEEP,
                      bool(getattr(self.app, "settings", {}).get("deep_fix", False)))
        self.label("", 16, 420, 780, 26, self.CID_PROOF_INFO)
        self._set_acc(self.CID_PROOF_PAGE, name="一键校对当前页",
                      help_text="只修改光标所在页，利用整本书的上下文纠正形近错字")
        self._set_acc(self.CID_PROOF_ALL, name="一键校对整本书",
                      help_text="统一统计并纠正整本书的形近错字")
        self._set_acc(self.CID_DEEP, name="神经模型复核",
                     help_text="勾选后额外运行本地神经纠错模型，速度较慢，不联网")
        self._set_acc(self.CID_PROOF_CANCEL, name="取消校对",
                      help_text="停止正在运行的校对，已修改文字保持不变")
        self.button("保存更改(&S)", 600, 456, 100, self.CID_SAVE, default=True)
        self.button("取消(&C)", 706, 456, 96, self.CID_CANCEL)
        self._orig = self.edit_text(self.CID_TEXT).replace("\r\n", "\n")
        self._set_proof_busy(False)

    def _set_acc(self, cid, name, help_text):
        try:
            import moxiang_a11y as a11y
            a11y.annotate(self.hwnds[cid], name=name, help_text=help_text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3295")

    def _proof_status(self, text):
        """播报校对状态：NVDA 优先走控制器接口，其余走程序自己的播报通道。"""
        text = (text or "").strip()
        if not text:
            return
        try:
            self.app._status(text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3305")
        try:
            import moxiang_speech as speech
            if speech.nvda_say(text):
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3311")
        say = getattr(self.app, "_say", None)
        if callable(say):
            say(text)

    def _focus_edit(self):
        """校对结束/取消后把键盘焦点还给编辑框，用户不必再按 Tab。"""
        try:
            t = self.hwnds[self.CID_TEXT]
            if win32gui.IsWindowEnabled(t):
                u32.SetFocus(t)
                notify_a11y(t, EVENT_OBJECT_FOCUS)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3324")

    def _set_edit_text(self, text):
        """写入多行编辑框：Windows Edit 只把 CRLF 当换行，仅 LF 会被当成
        一整行（按上下方向键时不能逐行移动），所以统一转成 \\r\\n 再写入。"""
        s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        self.set_text(self.CID_TEXT, s.replace("\n", "\r\n"))

    def _first_focus(self):
        return self.hwnds[self.CID_TEXT]

    def on_msg(self, hwnd, msg, wparam, lparam):
        # 点窗口 X / Alt+F4 触发 WM_CLOSE，基类会直接 close 掉，
        # 绕过「未保存更改」提示。这里拦截走统一确认流程。
        if msg == win32con.WM_CLOSE:
            self._maybe_close()
            return 0
        if msg == self.WM_APP_PROOF:
            self._drain_proof()
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    # ---------- 保存 ----------
    def _current_text(self):
        # 原生多行 Edit 内部用 \r\n；统一成 \n 再比较/保存，避免写回缓存带 \r。
        return self.edit_text(self.CID_TEXT).replace("\r\n", "\n")

    def _is_dirty(self):
        return self._current_text() != self._orig

    def _split_pages(self, txt):
        """把编辑框中的整本文字按页标记切回 {0-based页码: 文本}。"""
        pages = {}
        sep_pat = re.compile(r"^\s*%s\s*$" % self.PAGE_SEP.replace("%d", r"(\d+)"),
                             re.MULTILINE)
        marks = []
        for m in sep_pat.finditer(txt):
            marks.append((m.start(), m.end(), int(m.group(1)) - 1))
        if marks:
            pages[0] = txt[:marks[0][0]].strip("\n")
            for j, (s, e, pg) in enumerate(marks):
                seg_end = marks[j + 1][0] if j + 1 < len(marks) else len(txt)
                if pg >= 0:
                    pages[pg] = txt[e:seg_end].strip("\n")
        else:
            pages[0] = txt.strip("\n")
        return pages

    def _join_pages(self, pages):
        lines = []
        for idx, pg in enumerate(sorted(pages)):
            if idx:
                lines.extend(["", self.PAGE_SEP % (int(pg) + 1), ""])
            text = str(pages.get(pg) or "").rstrip("\n")
            if text:
                lines.append(text)
        return "\n".join(lines)

    def _caret_page(self):
        try:
            pos = self._selection()
            # 用控件原始文本（含 \r\n）取页标记偏移，和光标位置同一坐标系
            full = self.edit_text(self.CID_TEXT)
            marks = list(re.finditer(self.PAGE_SEP.replace("%d", r"(\d+)"), full))
            page = 0
            for m in marks:
                if m.start() <= pos:
                    page = int(m.group(1)) - 1
                else:
                    break
            return max(0, page)
        except Exception:
            return 0

    def _selection(self):
        """返回编辑框光标位置（整本可能超过 65535 字，用指针方式取完整值）。"""
        try:
            a = wintypes.DWORD(0)
            b = wintypes.DWORD(0)
            u32.SendMessageW(self.hwnds[self.CID_TEXT], 0x00B0,
                             ctypes.addressof(a), ctypes.addressof(b))
            return int(a.value)
        except Exception:
            return 0

    def _save(self):
        if self._proof_busy:
            self._proof_status("正在校对，请先等待完成或取消校对。")
            return False
        txt = self._current_text()
        pages = self._split_pages(txt)
        ok = data.ocr_edit_set_pages(self.path, pages)
        if ok:
            self.saved = True
            self._dirty = False
            self._orig = self._current_text()
            self._proof_status("已保存识别文字的编辑。")
            self.result_message = "已保存识别文字的编辑。"
            # 保持窗口打开，允许继续编辑；用户可随时再次保存或退出
        else:
            self._proof_status("保存失败：无法写入编辑覆盖缓存。")
        return ok

    # ---------- 一键校对 ----------
    def _set_proof_busy(self, busy):
        self._proof_busy = bool(busy)
        for cid in (self.CID_PROOF_PAGE, self.CID_PROOF_ALL, self.CID_DEEP,
                    self.CID_SAVE, self.CID_TEXT):
            try:
                win32gui.EnableWindow(self.hwnds[cid], not self._proof_busy)
            except Exception:
                pass
        try:
            win32gui.EnableWindow(self.hwnds[self.CID_PROOF_CANCEL],
                                  self._proof_busy)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3440")
        self.set_text(self.CID_PROOF_PAGE, "校对当前页(&P)")
        if not busy:
            self._proof_cancel = None

    def cancel_proof(self):
        if not self._proof_busy:
            return
        self._proof_cancel = True
        self.set_text(self.CID_PROOF_INFO, "正在取消校对…")
        self._proof_status("正在取消校对。")

    def _post_proof(self, kind, payload=None):
        self._proof_q.put((kind, payload))
        try:
            win32gui.PostMessage(self.hwnd, self.WM_APP_PROOF, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3457")

    def start_proof(self, whole=False):
        if self._proof_busy:
            self.cancel_proof()
            return
        pages = self._split_pages(self._current_text())
        target = None if whole else self._caret_page()
        if target is not None and target not in pages:
            target = min(pages) if pages else 0
        deep = self.is_checked(self.CID_DEEP)
        self._proof_caret = self._selection()
        self._proof_cancel = False
        self._set_proof_busy(True)
        start_msg = "开始%s校对，请稍候…" % ("整本" if whole else "当前页")
        self.set_text(self.CID_PROOF_INFO, start_msg)
        self._proof_status(start_msg)
        # 校对期间编辑框与校对按钮被禁用，把焦点交给「取消校对」按钮：
        # 既能立刻听到开始提示，也不会丢焦点，用户还能直接按空格取消。
        try:
            cancel_btn = self.hwnds[self.CID_PROOF_CANCEL]
            if win32gui.IsWindowEnabled(cancel_btn):
                u32.SetFocus(cancel_btn)
                notify_a11y(cancel_btn, EVENT_OBJECT_FOCUS)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_ui.py:3482")

        def work():
            try:
                import moxiang_proofread as PR
                fixed, stats = PR.proofread_pages(
                    pages, target=target, deep=deep,
                    gpu=True,  # 强制 GPU
                    progress=lambda msg, ratio=None: self._post_proof(
                        "progress", (msg, ratio)),
                    should_stop=lambda: bool(self._proof_cancel))
                self._post_proof("done", (fixed, stats))
            except PR.ProofreadCancelled:
                self._post_proof("cancelled")
            except Exception as e:
                self._post_proof("error", str(e))

        threading.Thread(target=work, daemon=True).start()

    def _drain_proof(self):
        while True:
            try:
                kind, payload = self._proof_q.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                msg, ratio = payload
                self.set_text(self.CID_PROOF_INFO, str(msg))
                try:
                    import moxiang_a11y as a11y
                    a11y.set_progress(self.hwnds[self.CID_PROOF_INFO],
                                      int((ratio or 0) * 100))
                except Exception:
                    pass
                # 阶段切换（文本变化，如「词库纠错」→「神经模型复核」→
                # 「深度校对 N/M 窗」）必定播报，让用户听得到进度在推进；
                # 同一阶段内的密集进度按 0.9 秒节流，避免刷屏。旧版固定 1.5
                # 秒节流会把短校对（1~3 秒）的中间阶段全吞掉，读屏全程无声，
                # 用户误以为卡住。
                import time as _time
                now = _time.monotonic()
                text = str(msg)
                stage_changed = text != getattr(self, "_proof_last_text", "")
                if stage_changed or now - getattr(self, "_proof_last_say", 0.0) >= 0.9:
                    self._proof_last_say = now
                    self._proof_last_text = text
                    self._proof_status(text)
            elif kind == "done":
                fixed, stats = payload
                self._set_edit_text(self._join_pages(fixed))
                u32.SendMessageW(self.hwnds[self.CID_TEXT], 0x00B1,
                                 getattr(self, "_proof_caret", 0),
                                 getattr(self, "_proof_caret", 0))
                u32.SendMessageW(self.hwnds[self.CID_TEXT], 0x00B7, 0, 1)
                self._set_proof_busy(False)
                msg = "校对完成：词库与上下文修正 %d 处" % stats.get("lex_changed", 0)
                if stats.get("deep_used"):
                    msg += "，神经模型修正 %d 处" % stats.get("deep_changed", 0)
                msg += "。请检查后保存更改。"
                self.set_text(self.CID_PROOF_INFO, msg)
                self._focus_edit()
                self._proof_status(msg)
            elif kind == "cancelled":
                self._set_proof_busy(False)
                self.set_text(self.CID_PROOF_INFO, "已取消校对，原文未改动。")
                self._focus_edit()
                self._proof_status("已取消校对，原文未改动。")
            elif kind == "error":
                self._set_proof_busy(False)
                msg = "校对失败：%s" % payload
                self.set_text(self.CID_PROOF_INFO, msg)
                self._focus_edit()
                self._proof_status(msg)

    # ---------- 键盘 ----------
    def on_key(self, hwnd, vk):
        ctrl = bool(win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
        if ctrl and vk == ord("S"):
            self._save()
            return True
        if vk == win32con.VK_ESCAPE:
            self._maybe_close()
            return True
        return False

    def _maybe_close(self):
        if self._proof_busy:
            self._proof_status("正在校对，请先等待完成或点「取消校对」。")
            return
        if self._is_dirty():
            import ctypes
            res = self.message_box("识别文字已修改，尚未保存。是否保存更改？",
                data.APP_NAME + " - 未保存更改",
                0x00000003 | 0x00000040)   # YESNOCANCEL + ICONWARNING
            if res == 6:      # IDYES：保存
                if self._save():
                    self.close(True)
            elif res == 7:    # IDNO：不保存
                self.close(True)
            # IDCANCEL==2：取消，不关闭
        else:
            self.close(True)

    def on_command(self, cid, code, lparam):
        if cid in (self.CID_SAVE, self.MID_SAVE):
            self._save()
        elif cid in (self.CID_PROOF_PAGE, self.MID_PROOF_PAGE):
            self.start_proof(False)
        elif cid in (self.CID_PROOF_ALL, self.MID_PROOF_ALL):
            self.start_proof(True)
        elif cid == self.CID_PROOF_CANCEL:
            self.cancel_proof()
        elif cid in (self.CID_CANCEL, self.MID_CLOSE):
            self._maybe_close()
