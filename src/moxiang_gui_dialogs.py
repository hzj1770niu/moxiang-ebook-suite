# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 - 原生控件对话框。

全部为 Windows 原生控件，由 IsDialogMessageW 提供 Tab / 方向键 / 回车 /
Esc 的标准键盘行为；任何遵循微软 UI Automation 规范的读屏软件均可读取。
"""
from __future__ import annotations

import ctypes
import queue
import re
import threading
from ctypes import wintypes
from pathlib import Path

import win32gui
import win32con
import win32api

import moxiang_core as core

u32 = ctypes.windll.user32
u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM]
u32.SendMessageW.restype = ctypes.c_ssize_t

WM_NOTIFY = 0x004E
WM_APP_QUIT = 0x8001
TCM_GETCURSEL = 0x130B
BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
CB_ADDSTRING = 0x0143
CB_GETCURSEL = 0x0147
CB_SETCURSEL = 0x014E
CB_RESETCONTENT = 0x014B
EM_LIMITTEXT = 0x00C5
EM_SETSEL = 0x00B1
# 多行编辑框内部导航键：直接派发给 Edit，不交给 IsDialogMessageW 当对话框导航键
_EDIT_NAV_KEYS = frozenset((
    win32con.VK_UP, win32con.VK_DOWN, win32con.VK_LEFT, win32con.VK_RIGHT,
    win32con.VK_HOME, win32con.VK_END,
    win32con.VK_PRIOR, win32con.VK_NEXT, win32con.VK_RETURN))
EVENT_OBJECT_FOCUS = 0x8005
OBJID_CLIENT = 0xFFFFFFFC
_notify_win = ctypes.windll.user32.NotifyWinEvent
_notify_win.argtypes = [wintypes.DWORD, wintypes.HWND,
                        ctypes.c_long, ctypes.c_long]
_notify_win.restype = None


def notify_a11y(hwnd, event=EVENT_OBJECT_FOCUS):
    try:
        _notify_win(event, int(hwnd), OBJID_CLIENT, 0)
    except Exception:
        pass
_TOOLTIPS_CLASS = "tooltips_class32"
TTS_ALWAYSTIP = 0x01
TTS_NOPREFIX = 0x02
TTF_IDISHWND = 0x0001
TTF_SUBCLASS = 0x0010
TTM_ADDTOOLW = 0x0432
TTM_ACTIVATE = 0x0401
TTM_SETMAXTIPWIDTH = 0x0418


class TOOLINFOW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("hwnd", wintypes.HWND), ("uId", ctypes.c_size_t),
                ("rect", wintypes.RECT), ("hinst", wintypes.HINSTANCE),
                ("lpszText", wintypes.LPWSTR), ("lParam", wintypes.LPARAM),
                ("lpReserved", ctypes.c_void_p)]


class MSGSTRUCT(ctypes.Structure):
    # Windows x64 的 MSG 共 48 字节，末尾 lPrivate 不能漏
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


class NMHDR(ctypes.Structure):
    _fields_ = [("hwndFrom", wintypes.HWND),
                ("idFrom", ctypes.c_size_t),
                ("code", ctypes.c_uint)]


_DLG_BY_HWND = {}
_CLASS_REGISTERED = []
_AUTO_ID = [9000]


def _auto_id():
    _AUTO_ID[0] += 1
    return _AUTO_ID[0]


def _dlg_wndproc(hwnd, msg, wparam, lparam):
    obj = _DLG_BY_HWND.get(hwnd)
    if obj is not None:
        try:
            return obj.on_msg(hwnd, msg, wparam, lparam)
        except Exception:
            import traceback
            traceback.print_exc()
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def _register_class():
    if _CLASS_REGISTERED:
        return
    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc = _dlg_wndproc
    wc.hInstance = win32gui.GetModuleHandle(None)
    wc.lpszClassName = "MoxiangToolDialog"
    wc.hbrBackground = win32con.COLOR_BTNFACE + 1
    wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
    wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
    try:
        win32gui.RegisterClass(wc)
    except win32gui.error:
        pass
    _CLASS_REGISTERED.append(True)


class ModalDialog:
    """模态对话框基类：禁用父窗口 + 本线程消息循环 + 退出消息。"""

    def __init__(self, app, title, width=560, height=300):
        _register_class()
        self.app = app
        self.title = title
        self.W, self.H = width, height
        self.done = False
        self.result = None
        self.hwnds = {}
        self._acc_bufs = []
        self.hwnd_tip = 0
        self._acc_svc = None
        left, top, right, bottom = win32gui.GetWindowRect(app.hwnd)
        px, py = (left + right) // 2, (top + bottom) // 2
        ex = win32con.WS_EX_DLGMODALFRAME | win32con.WS_EX_CONTROLPARENT
        style = (win32con.WS_POPUP | win32con.WS_CAPTION |
                 win32con.WS_SYSMENU | win32con.WS_VISIBLE)
        self.hwnd = win32gui.CreateWindowEx(
            ex, "MoxiangToolDialog", title, style,
            px - width // 2, py - height // 2, width, height,
            app.hwnd, 0, win32gui.GetModuleHandle(None), None)
        _DLG_BY_HWND[self.hwnd] = self

    # ---------- 控件 ----------
    def ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0,
            tabstop=True, font=None):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y, w, h, self.hwnd, cid,
            win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT,
                                 int(font or getattr(self.app, "f_base", 0)), 1)
        except Exception:
            pass
        return hwnd

    def label(self, text, x, y, w, h=22, cid=None):
        return self.ctl("Static", text, x, y, w, h, cid or _auto_id(),
                        win32con.SS_LEFT, tabstop=False)

    def button(self, text, x, y, w, cid, default=False, h=32):
        st = win32con.BS_DEFPUSHBUTTON if default else win32con.BS_PUSHBUTTON
        return self.ctl("Button", text, x, y, w, h, cid, st)

    def checkbox(self, text, x, y, w, cid, checked=True):
        h = self.ctl("Button", text, x, y, w, 24, cid, win32con.BS_AUTOCHECKBOX)
        win32gui.SendMessage(h, BM_SETCHECK, 1 if checked else 0, 0)
        return h

    def is_checked(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1

    def combo(self, items, x, y, w, cid, selected=0, h=200):
        c = self.ctl("ComboBox", "", x, y, w, h, cid,
                     win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL)
        for it in items:
            win32gui.SendMessage(c, CB_ADDSTRING, 0, it)
        win32gui.SendMessage(c, CB_SETCURSEL, selected, 0)
        return c

    def combo_index(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], CB_GETCURSEL, 0, 0)

    def set_text(self, cid, text):
        win32gui.SendMessage(self.hwnds[cid], win32con.WM_SETTEXT, 0, str(text))

    # ---------- 无障碍属性 ----------
    def _ensure_tip(self):
        if self.hwnd_tip:
            return self.hwnd_tip
        try:
            h = win32gui.CreateWindowEx(
                0, _TOOLTIPS_CLASS, "",
                win32con.WS_POPUP | TTS_ALWAYSTIP | TTS_NOPREFIX,
                0, 0, 0, 0, self.hwnd, 0,
                win32gui.GetModuleHandle(None), None)
            if h:
                u32.SendMessageW(h, TTM_ACTIVATE, 1, 0)
                u32.SendMessageW(h, TTM_SETMAXTIPWIDTH, 0, 320)
            self.hwnd_tip = h
        except Exception:
            self.hwnd_tip = 0
        return self.hwnd_tip

    def _annotate(self, hwnd, name, help_text, shortcut):
        """微软动态注解：通过 IAccPropServices 暴露帮助文本等自动化属性。"""
        try:
            import pythoncom
            pythoncom.CoInitialize()
            from comtypes.client import GetModule, CreateObject
            GetModule("oleacc.dll")
            from comtypes.gen import Accessibility as A
            from comtypes import GUID
            if self._acc_svc is None:
                self._acc_svc = CreateObject(A.CAccPropServices,
                                             interface=A.IAccPropServices)
            props = (("C831E11F-44DB-4A99-9768-CB8F978B7231", help_text),
                     ("608D3DF8-8128-4AA7-A428-F55E49267291", name),
                     ("7D9BCEEE-7D1E-4979-9382-5180F4172C34", shortcut))
            for g, val in props:
                if val:
                    self._acc_svc.SetHwndPropStr(int(hwnd), 0xFFFFFFFC, 0,
                                                GUID("{%s}" % g), str(val))
        except Exception:
            pass

    def set_acc(self, hwnd, name=None, help_text=None, shortcut=None):
        self._annotate(hwnd, name, help_text, shortcut)
        for key, val in (("AccName", name), ("AccHelp", help_text),
                         ("AccKeyboardShortcut", shortcut)):
            if val:
                buf = ctypes.create_unicode_buffer(str(val))
                self._acc_bufs.append(buf)
                u32.SetPropW(hwnd, key, ctypes.cast(buf, ctypes.c_void_p))
        if help_text and self._ensure_tip():
            try:
                buf = ctypes.create_unicode_buffer(str(help_text))
                self._acc_bufs.append(buf)
                ti = TOOLINFOW()
                ti.cbSize = ctypes.sizeof(TOOLINFOW)
                ti.uFlags = TTF_IDISHWND | TTF_SUBCLASS
                ti.hwnd = self.hwnd
                ti.uId = hwnd
                ti.lpszText = ctypes.cast(buf, wintypes.LPWSTR)
                u32.SendMessageW(self.hwnd_tip, TTM_ADDTOOLW, 0,
                                 ctypes.cast(ctypes.pointer(ti),
                                             ctypes.c_void_p).value)
            except Exception:
                pass

    # ---------- 消息 ----------
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            code = win32api.HIWORD(wparam)
            self.on_command(cid, code, lparam)
            return 0
        if msg == win32con.WM_CLOSE:
            self.close(self.result)
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.close(self.result)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def on_command(self, cid, code, lparam):
        pass

    def on_key(self, hwnd, vk):
        return False

    def close(self, result=None):
        if self.done:
            return
        self.done = True
        self.result = result
        try:
            win32gui.DestroyWindow(self.hwnd)
        except Exception:
            pass
        _DLG_BY_HWND.pop(self.hwnd, None)
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT, 0, 0)
        except Exception:
            pass

    def _first_focus(self):
        return None

    def _is_multiline_edit(self, hwnd):
        """判断消息目标是否多行 Edit 控件（用于放行其内部导航键）。"""
        try:
            if not hwnd or not win32gui.IsWindow(hwnd):
                return False
            if win32gui.GetClassName(hwnd).lower() != "edit":
                return False
            st = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
            return bool(st & win32con.ES_MULTILINE)
        except Exception:
            return False

    def run(self):
        parent = self.app.hwnd
        # 上一轮 close()/hide() 用 PostThreadMessage 投递的退出消息可能还留在
        # 线程队列里；先按消息号精确清掉，避免唤醒隐藏的引导页时一打开就退。
        try:
            _pu = ctypes.windll.user32
            _pu.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                         wintypes.UINT, wintypes.UINT,
                                         wintypes.UINT]
            _m = MSGSTRUCT()
            while _pu.PeekMessageW(ctypes.byref(_m), None,
                                   WM_APP_QUIT, WM_APP_QUIT, 1):
                pass
        except Exception:
            pass
        # 记录打开对话框前的焦点控件，关闭后原位归还；统一丢给父窗口
        # 会让读屏用户失去位置感（主窗口 hwnd 不在 hwnds 里，不会被朗读）。
        prev_focus = win32gui.GetFocus()
        win32gui.EnableWindow(parent, False)
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            first = self._first_focus()
            if first:
                win32gui.SetFocus(first)
            u = ctypes.windll.user32
            u.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                      wintypes.UINT, wintypes.UINT]
            u.GetMessageW.restype = wintypes.BOOL
            u.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.c_void_p]
            u.IsDialogMessageW.restype = wintypes.BOOL
            u.GetNextDlgTabItem.argtypes = [wintypes.HWND, wintypes.HWND,
                                            wintypes.BOOL]
            u.GetNextDlgTabItem.restype = wintypes.HWND
            u.GetKeyState.argtypes = [wintypes.INT]
            u.GetKeyState.restype = ctypes.c_short
            msg = MSGSTRUCT()
            # 双保险：done 由 close()/hide() 可靠置位；_hidden 是引导页隐藏
            # 时的额外标志。任一成立即退出模态循环、走 finally 恢复主窗口，
            # 保证「关闭/自动隐藏/唤醒后再关」任何切换都能切回工坊窗口。
            while not self.done and not getattr(self, "_hidden", False):
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r in (0, -1):
                    break
                if msg.message == WM_APP_QUIT:
                    break
                if self.done or getattr(self, "_hidden", False):
                    break
                # 多行编辑框上的 Tab：IsDialogMessageW 在部分多行 Edit 上
                # 不会走出来（实测焦点一直卡在框里），显式按 WS_TABSTOP
                # 顺序跳到下一个控件，保证纯键盘能到达窗口里每个按钮。
                if (msg.message == win32con.WM_KEYDOWN
                        and msg.wParam == win32con.VK_TAB
                        and self._is_multiline_edit(msg.hwnd)):
                    prev = bool(u.GetKeyState(win32con.VK_SHIFT) & 0x8000)
                    nxt = u.GetNextDlgTabItem(self.hwnd, msg.hwnd, prev)
                    if nxt and int(nxt) != int(msg.hwnd or 0):
                        win32gui.SetFocus(int(nxt))
                        notify_a11y(int(nxt), EVENT_OBJECT_FOCUS)
                    continue
                if (msg.message in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN)
                        and self.on_key(msg.hwnd, msg.wParam)):
                    continue
                # 多行编辑框（例如校对识别文字的文本框）的方向键、Home/End、
                # 翻页、回车直接派发给 Edit 自己处理，避免被 IsDialogMessageW
                # 当成对话框导航键吞掉；Tab 仍用于切换焦点。
                if (msg.message == win32con.WM_KEYDOWN
                        and msg.wParam in _EDIT_NAV_KEYS
                        and self._is_multiline_edit(msg.hwnd)):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                    continue
                if not u.IsDialogMessageW(self.hwnd, ctypes.byref(msg)):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
        finally:
            win32gui.EnableWindow(parent, True)
            try:
                target = (prev_focus if (win32gui.IsWindow(prev_focus)
                                         and win32gui.IsWindowEnabled(prev_focus)
                                         and win32gui.IsWindowVisible(prev_focus))
                          else parent)
                u32.SetFocus(target)
            except Exception:
                pass
        return self.result


# ==================== 目标文件冲突提示 ====================
class ConflictDialog(ModalDialog):
    CID_SKIP, CID_OVERWRITE, CID_RENAME = 1, 2, 3
    CID_APPLY_ALL = 4

    def __init__(self, app, task, targets):
        super().__init__(app, "目标文件已存在", 620, 300)
        self.task = task
        self.targets = targets
        self._build()

    def _build(self):
        names = "、".join(p.name for p in self.targets[:4])
        self.label("以下目标文件已存在：", 20, 18, 560, 22)
        self.label(names, 20, 44, 560, 44)
        self.label("请选择处理方式。", 20, 96, 560, 22)
        self.button("跳过", 20, 134, 150, self.CID_SKIP)
        self.button("覆盖", 186, 134, 150, self.CID_OVERWRITE)
        self.button("重命名", 352, 134, 150, self.CID_RENAME, default=True)
        self.checkbox("对后续冲突应用同一处理", 20, 186, 400,
                      self.CID_APPLY_ALL, True)
        for cid, h in ((self.CID_SKIP, "跳过本条任务，不写入输出文件"),
                       (self.CID_OVERWRITE, "覆盖已存在的目标文件"),
                       (self.CID_RENAME, "自动改用新文件名，保留原文件"),
                       (self.CID_APPLY_ALL, "勾选后，后续冲突不再重复提示")):
            self.set_acc(self.hwnds[cid], help_text=h)

    def _first_focus(self):
        return self.hwnds[self.CID_RENAME]

    def on_command(self, cid, code, lparam):
        if cid in (self.CID_SKIP, self.CID_OVERWRITE, self.CID_RENAME):
            self.close({"decision": {self.CID_SKIP: "skip",
                                     self.CID_OVERWRITE: "overwrite",
                                     self.CID_RENAME: "rename"}[cid],
                        "apply_all": self.is_checked(self.CID_APPLY_ALL)})


# ==================== 全文阅读（帮助文档 / 功能介绍） ====================
class TextDialog(ModalDialog):
    CID_TEXT, CID_CLOSE = 2101, 2

    def __init__(self, app, title, text):
        super().__init__(app, title, 820, 660)
        self.text = text
        self._build()

    def _build(self):
        self.label("方向键 / PageUp / PageDown 滚动，Esc 关闭：",
                   16, 12, 780, 22)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        h = self.ctl("Edit", "", 16, 40, 780, 546, self.CID_TEXT, st,
                     win32con.WS_EX_CLIENTEDGE)
        win32gui.SendMessage(h, EM_LIMITTEXT, 0, 400000)
        self.set_text(self.CID_TEXT, self.text.replace("\r\n", "\n").replace("\n", "\r\n"))
        win32gui.SendMessage(h, EM_SETSEL, 0, 0)
        self.button("关闭", 700, 596, 96, self.CID_CLOSE, default=True)
        self.set_acc(h, name="文档正文",
                     help_text="只读全文，使用方向键或翻页键滚动浏览")

    def _first_focus(self):
        return self.hwnds[self.CID_TEXT]

    def on_command(self, cid, code, lparam):
        if cid == self.CID_CLOSE:
            self.close(True)


# ==================== 图片 / 扫描 PDF 的识别文字校对 ====================
class OcrProofreadDialog(ModalDialog):
    """转换工坊：查看并校对选中图片或 PDF 的识别文字，保存后转换自动应用。"""
    WM_APP_PROOF = win32con.WM_APP + 3
    CID_TEXT, CID_INFO = 2201, 2202
    CID_PAGE, CID_ALL, CID_DEEP = 2203, 2204, 2205
    CID_PROOF_CANCEL = 2206
    CID_SAVE, CID_CLOSE = 1, 2
    PAGE_SEP = "────── 第%d页 ──────"

    def __init__(self, app, path):
        super().__init__(app, "校对识别文字 - " + Path(path).name, 860, 640)
        self.path = str(path)
        self.pages = {}
        self._orig = ""
        self._q = queue.Queue()
        self._busy = False
        self._cancel = None
        self._build()
        self._load_pages()

    def _build(self):
        self.label("识别文字（可直接修改；保存后，下次转换自动应用校对结果）：",
                   16, 12, 820, 22)
        st = (win32con.ES_MULTILINE | win32con.ES_WANTRETURN |
              win32con.WS_VSCROLL | win32con.WS_HSCROLL |
              win32con.WS_BORDER | win32con.ES_AUTOVSCROLL)
        h = self.ctl("Edit", "", 16, 40, 820, 420, self.CID_TEXT, st,
                     win32con.WS_EX_CLIENTEDGE)
        win32gui.SendMessage(h, EM_LIMITTEXT, 0, 4000000)
        self.set_acc(h, name="识别文字内容",
                     help_text="可修改；Ctrl加S保存，Esc关闭。每页用第N页标记分隔。")
        self.button("校对当前页", 16, 470, 130, self.CID_PAGE)
        self.button("校对整本书", 154, 470, 130, self.CID_ALL)
        self.button("取消校对", 530, 470, 110, self.CID_PROOF_CANCEL)
        self.checkbox("神经模型复核（较慢）", 292, 472, 220, self.CID_DEEP,
                      bool(getattr(self.app, "manager", None) and
                           self.app.manager.settings.get("deep_fix", False)))
        self.label("正在读取识别文字…", 16, 506, 820, 30, self.CID_INFO)
        self.button("保存更改", 590, 548, 110, self.CID_SAVE, default=True)
        self.button("关闭", 714, 548, 110, self.CID_CLOSE)
        self.set_acc(self.hwnds[self.CID_PAGE], name="一键校对当前页",
                     help_text="只修改光标所在页，利用整本书上下文纠错")
        self.set_acc(self.hwnds[self.CID_ALL], name="一键校对整本书",
                     help_text="统一统计并校对整本书")
        self.set_acc(self.hwnds[self.CID_DEEP], name="神经模型复核",
                     help_text="勾选后额外运行本地神经纠错模型，较慢且不联网")
        self.set_acc(self.hwnds[self.CID_PROOF_CANCEL], name="取消校对",
                     help_text="停止正在运行的校对，已修改文字保持不变")
        self._set_proof_busy(False)
        self._enable_edit(False)

    def _enable_edit(self, on):
        for cid in (self.CID_TEXT, self.CID_PAGE, self.CID_ALL,
                    self.CID_DEEP, self.CID_SAVE):
            try:
                win32gui.EnableWindow(self.hwnds[cid], bool(on))
            except Exception:
                pass

    def _set_proof_busy(self, busy):
        self._busy = bool(busy)
        self._enable_edit(not self._busy)
        try:
            win32gui.EnableWindow(self.hwnds[self.CID_PROOF_CANCEL], self._busy)
        except Exception:
            pass
        self.set_text(self.CID_PAGE, "校对当前页")

    def _first_focus(self):
        try:
            if win32gui.IsWindowEnabled(self.hwnds[self.CID_TEXT]):
                return self.hwnds[self.CID_TEXT]
        except Exception:
            pass
        return self.hwnds[self.CID_CLOSE]

    def _focus_edit(self):
        """校对结束或读取完成后，把键盘焦点还给编辑框，用户不必再按 Tab。"""
        try:
            t = self.hwnds[self.CID_TEXT]
            if win32gui.IsWindowEnabled(t):
                win32gui.SetFocus(t)
                notify_a11y(t, EVENT_OBJECT_FOCUS)
        except Exception:
            pass

    def _announce(self, text):
        """主动播报校对状态：主窗口 announce 优先走 NVDA 控制器接口。"""
        text = (text or "").strip()
        if not text:
            return
        try:
            self.app.set_status(text, announce=True)
        except Exception:
            try:
                self.app.announce(text)
            except Exception:
                pass

    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == self.WM_APP_PROOF:
            self._drain()
            return 0
        if msg == win32con.WM_CLOSE:
            self._maybe_close()
            return 0
        if msg == win32con.WM_KEYDOWN and self.on_key(hwnd, wparam):
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    def _post(self, kind, payload=None):
        self._q.put((kind, payload))
        try:
            win32gui.PostMessage(self.hwnd, self.WM_APP_PROOF, 0, 0)
        except Exception:
            pass

    def _load_pages(self):
        def work():
            try:
                import moxiang_proofread as PR
                pages = PR.load_cache(self.path)
                if pages is None:
                    pages = PR.read_ocr_pages(
                        self.path, gpu=bool(self.app.manager.settings.get("gpu", True)),
                        progress=lambda m, r=None: self._post("load_progress", (m, r)))
                self._post("loaded", pages)
            except Exception as e:
                self._post("error", "读取识别文字失败：%s" % e)
        threading.Thread(target=work, daemon=True).start()

    def edit_text(self, cid):
        h = self.hwnds[cid]
        n = int(u32.SendMessageW(h, win32con.WM_GETTEXTLENGTH, 0, 0))
        buf = ctypes.create_unicode_buffer(n + 2)
        u32.SendMessageW(h, win32con.WM_GETTEXT, n + 2, ctypes.addressof(buf))
        return buf.value

    def _current(self):
        return self.edit_text(self.CID_TEXT).replace("\r\n", "\n")

    def _selection(self):
        """返回编辑框光标位置（整本可能超过 65535 字，用指针方式取完整值）。"""
        try:
            h = self.hwnds[self.CID_TEXT]
            a = wintypes.DWORD(0)
            b = wintypes.DWORD(0)
            u32.SendMessageW(h, 0x00B0, ctypes.addressof(a), ctypes.addressof(b))
            return int(a.value)
        except Exception:
            return 0

    def _set_pages(self, pages, reset_orig=True, caret=None):
        self.pages = {int(k): str(v or "") for k, v in pages.items()}
        lines = []
        for idx, pg in enumerate(sorted(self.pages)):
            if idx:
                lines.extend(["", self.PAGE_SEP % (pg + 1), ""])
            txt = self.pages[pg].rstrip("\n")
            if txt:
                lines.append(txt)
        self._set_edit_text("\n".join(lines))
        if reset_orig:
            self._orig = self._current()
        self._enable_edit(True)
        pos = max(0, int(caret or 0))
        u32.SendMessageW(self.hwnds[self.CID_TEXT], EM_SETSEL, pos, pos)

    def _set_edit_text(self, text):
        """写入多行编辑框：Windows Edit 只把 CRLF 当换行，仅 LF 会被当成
        一整行（按上下方向键时不能逐行移动），所以统一转成 \\r\\n 再写入。"""
        s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        self.set_text(self.CID_TEXT, s.replace("\n", "\r\n"))

    def _split_pages(self, text):
        out = {}
        pat = re.compile(r"^\s*%s\s*$" % self.PAGE_SEP.replace("%d", r"(\d+)"),
                         re.MULTILINE)
        marks = [(m.start(), m.end(), int(m.group(1)) - 1) for m in pat.finditer(text)]
        if not marks:
            return {0: text.strip("\n")}
        out[0] = text[:marks[0][0]].strip("\n")
        for j, (_s, e, pg) in enumerate(marks):
            end = marks[j + 1][0] if j + 1 < len(marks) else len(text)
            if pg >= 0:
                out[pg] = text[e:end].strip("\n")
        return out

    def _caret_page(self):
        try:
            pos = self._selection()
            # 用控件原始文本（含 \r\n）取页标记偏移，和光标位置同一坐标系
            text = self.edit_text(self.CID_TEXT)
            pg = 0
            for m in re.finditer(self.PAGE_SEP.replace("%d", r"(\d+)"), text):
                if m.start() <= pos:
                    pg = int(m.group(1)) - 1
                else:
                    break
            return max(0, pg)
        except Exception:
            return 0

    def cancel_proof(self):
        if not self._busy:
            return
        self._cancel = True
        self.set_text(self.CID_INFO, "正在取消校对…")
        self.app.set_status("正在取消校对。", announce=True)

    def start_proof(self, whole):
        if self._busy:
            self.cancel_proof()
            return
        pages = self._split_pages(self._current())
        target = None if whole else self._caret_page()
        deep = self.is_checked(self.CID_DEEP)
        self._proof_caret = self._selection()
        self._cancel = False
        self._set_proof_busy(True)
        start_msg = "开始%s校对，请稍候…" % ("整本" if whole else "当前页")
        self.set_text(self.CID_INFO, start_msg)
        self._announce(start_msg)
        # 校对期间文本框与校对按钮都被禁用，把焦点交给「取消校对」按钮：
        # 不让焦点掉到空处（用户不必按 Tab 找回来），还能直接按空格取消。
        try:
            cancel_btn = self.hwnds[self.CID_PROOF_CANCEL]
            if win32gui.IsWindowEnabled(cancel_btn):
                win32gui.SetFocus(cancel_btn)
                notify_a11y(cancel_btn, EVENT_OBJECT_FOCUS)
        except Exception:
            pass

        def work():
            try:
                import moxiang_proofread as PR
                fixed, stats = PR.proofread_pages(
                    pages, target=target, deep=deep,
                    gpu=bool(self.app.manager.settings.get("gpu", True)),
                    progress=lambda m, r=None: self._post("progress", (m, r)),
                    should_stop=lambda: bool(self._cancel))
                self._post("done", (fixed, stats))
            except Exception as e:
                if "cancelled" in str(e).lower() or "cancel" in e.__class__.__name__.lower():
                    self._post("cancelled")
                else:
                    self._post("error", "校对失败：%s" % e)
        threading.Thread(target=work, daemon=True).start()

    def _drain(self):
        import time as _time
        while True:
            try:
                kind, payload = self._q.get_nowait()
            except queue.Empty:
                break
            if kind == "load_progress":
                msg = str(payload[0]) if payload else ""
                self.set_text(self.CID_INFO, msg)
                now = _time.monotonic()
                if msg and now - getattr(self, "_last_load_say", 0.0) >= 2.0:
                    self._last_load_say = now
                    self._announce(msg)
            elif kind == "loaded":
                self._busy = False
                self._set_pages(payload)
                msg = ("读取完成，共 %d 页。可校对当前页或整本书。"
                       % len(self.pages))
                self.set_text(self.CID_INFO, msg)
                self._focus_edit()
                self._announce(msg)
            elif kind == "progress":
                msg = str(payload[0]) if payload else ""
                self.set_text(self.CID_INFO, msg)
                now = _time.monotonic()
                if msg and now - getattr(self, "_last_prog_say", 0.0) >= 1.5:
                    self._last_prog_say = now
                    self._announce(msg)
            elif kind == "done":
                fixed, stats = payload
                self._set_pages(fixed, reset_orig=False,
                                caret=getattr(self, "_proof_caret", 0))
                self._set_proof_busy(False)
                msg = "校对完成：词库与上下文修正 %d 处" % stats.get("lex_changed", 0)
                if stats.get("deep_used"):
                    msg += "，神经模型修正 %d 处" % stats.get("deep_changed", 0)
                self.set_text(self.CID_INFO, msg + "。请检查后保存更改。")
                self._focus_edit()
                self._announce(msg)
            elif kind == "cancelled":
                self._set_proof_busy(False)
                self._enable_edit(bool(self.pages))
                self.set_text(self.CID_INFO, "已取消校对，原文未改动。")
                self._focus_edit()
                self._announce("已取消校对，原文未改动。")
            elif kind == "error":
                self._set_proof_busy(False)
                self._enable_edit(bool(self.pages))
                self.set_text(self.CID_INFO, str(payload))
                self._focus_edit()
                self._announce(str(payload))

    def _save(self):
        if self._busy:
            self.app.set_status("正在校对，请先等待完成或取消。", announce=True)
            return False
        pages = self._split_pages(self._current())
        import moxiang_proofread as PR
        if PR.save_cache(self.path, pages):
            self._orig = self._current()
            self.set_text(self.CID_INFO, "已保存。下次转换这本图片或 PDF 时自动应用。")
            self.app.set_status("识别文字校对结果已保存。", announce=True)
            return True
        self.set_text(self.CID_INFO, "保存失败：无法写入校对缓存。")
        return False

    def _maybe_close(self):
        if self._busy:
            self.app.set_status("正在校对，请先等待完成或取消。", announce=True)
            return
        if self._current() != self._orig:
            res = ctypes.windll.user32.MessageBoxW(
                self.hwnd, "识别文字已修改，尚未保存。是否保存更改？",
                "未保存更改", 0x00000003 | 0x00000040)
            if res == 6:
                if not self._save():
                    return
            elif res != 7:
                return
        self.close(True)

    def on_key(self, hwnd, vk):
        if win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000 and vk == ord("S"):
            self._save()
            return True
        if vk == win32con.VK_ESCAPE:
            self._maybe_close()
            return True
        return False

    def on_command(self, cid, code, lparam):
        if cid == self.CID_PAGE:
            self.start_proof(False)
        elif cid == self.CID_ALL:
            self.start_proof(True)
        elif cid == self.CID_PROOF_CANCEL:
            self.cancel_proof()
        elif cid == self.CID_SAVE:
            self._save()
        elif cid == self.CID_CLOSE:
            self._maybe_close()


# ==================== 选项（原「设置」选项卡内容） ====================
class OptionsDialog(ModalDialog):
    """默认输出格式、性能档、语音播报、子文件夹等集中设置。

    原「设置」选项卡去掉后，这些设置改由菜单「设置 → 选项…」打开本对话框；
    全部为原生控件，Tab / 方向键 / 空格 / 回车 / Esc 均可操作，读屏可读。
    """
    CID_FMT, CID_PERF, CID_SPEECH, CID_RECURSIVE = 2301, 2302, 2303, 2304
    CID_LEX, CID_DEEP, CID_KEEP, CID_AD, CID_ABYY = 2305, 2306, 2307, 2308, 2309
    CID_GPU = 2310
    CID_OK, CID_CANCEL = 1, 2

    def __init__(self, app, fmt_items, fmt_index, perf_items, perf_index,
                 speech, recursive, focus=None, lex_fix=True, deep_fix=False,
                 deep_ready=True, keep_layout=False, ad_filter=False, abbyy=False,
                 gpu=False):
        super().__init__(app, "选项", 540, 512)
        self.fmt_items = fmt_items
        self.perf_items = perf_items
        self.fmt_index = max(0, fmt_index)
        self.perf_index = max(0, perf_index)
        self.speech = bool(speech)
        self.recursive = bool(recursive)
        self.lex_fix = bool(lex_fix)
        self.deep_fix = bool(deep_fix)
        self.deep_ready = bool(deep_ready)
        self.keep_layout = bool(keep_layout)
        self.ad_filter = bool(ad_filter)
        self.abbyy = bool(abbyy)
        self.gpu = bool(gpu)
        self.focus = focus
        self._build()

    def _build(self):
        self.label("默认输出格式：", 20, 20, 140, 22)
        self.combo(self.fmt_items, 180, 16, 320, self.CID_FMT, self.fmt_index)
        self.label("性能档：", 20, 58, 140, 22)
        self.combo(self.perf_items, 180, 54, 320, self.CID_PERF, self.perf_index)
        self.checkbox("启用语音播报", 20, 100, 300, self.CID_SPEECH, self.speech)
        self.checkbox("添加文件夹时包含子文件夹", 20, 134, 440,
                      self.CID_RECURSIVE, self.recursive)
        self.checkbox("词库纠错：自动修正形近错字（推荐）", 20, 168, 460,
                      self.CID_LEX, self.lex_fix)
        hint = "深度校对：神经模型逐段复核" + ("" if self.deep_ready else "（首次需下载 120MB）")
        self.checkbox(hint, 20, 202, 460, self.CID_DEEP, self.deep_fix)
        self.checkbox("保留原排版：另存一份原页画面保真副本（默认关闭）", 20, 236, 500,
                      self.CID_KEEP, self.keep_layout)
        self.checkbox("广告与水印过滤：滤除每页重复的引流广告（默认关闭）", 20, 266, 500,
                      self.CID_AD, self.ad_filter)
        self.checkbox("ABBYY 文档结构分析：滤除递增页码/页眉/装饰线（默认关闭）", 20, 296, 500,
                      self.CID_ABYY, self.abbyy)
        self.checkbox("GPU 加速：调用显卡识别文字，不联网（默认关闭）", 20, 326, 500,
                      self.CID_GPU, self.gpu)
        self.button("确定", 320, 390, 90, self.CID_OK, default=True)
        self.button("取消", 424, 390, 90, self.CID_CANCEL)
        for cid, name, h in (
                (self.CID_FMT, "默认输出格式",
                 "新建任务时使用的输出格式；上下方向键选择"),
                (self.CID_PERF, "性能档", "识别与转换时的并行线程数"),
                (self.CID_SPEECH, "启用语音播报", "关闭后只保留界面文字提示"),
                (self.CID_RECURSIVE, "包含子文件夹",
                 "添加文件夹时是否递归加入子文件夹中的电子书"),
                (self.CID_LEX, "词库纠错",
                 "按词库和上下文修形近错字，只换字不换说法；默认开启"),
                (self.CID_DEEP, "深度校对",
                 "用神经网络逐段复核，适合老旧模糊扫描件；速度较慢，默认关闭"),
                (self.CID_KEEP, "保留原排版",
                 "另存一份原页画面原封不动的保真副本：不重排、不过滤广告、不合并段落、"
                 "不重建目录、不纠错；扫描页只补可朗读隐藏文字。默认关闭，"
                 "开启后每本书多出一个（原排版保真）文件。按空格键切换勾选状态"),
                (self.CID_AD, "广告与水印过滤",
                 "滤除每页重复的引流广告和推广水印，例如「获取资料加微信」、扫码关注、"
                 "QQ群、重复的页眉页脚与装饰图。默认关闭：关闭时一行不删、原文照留；"
                 "担心误删正文时关掉即可拿回未过滤版本。长句、完整句、章节标题一律不删。"
                 "按空格键切换勾选状态"),
                (self.CID_GPU, "GPU 加速",
                 "按空格键切换勾选状态。勾选后文字识别的神经网络在显卡上运行，"
                 "CPU 占用大幅下降；没有可用显卡时自动回退 CPU，识别正常继续。"
                 "使用 Windows 自带的 DirectML，不需要 CUDA，全程离线不上传文档"),
                (self.CID_ABYY, "ABBYY 文档结构分析",
                 "按 ABBYY 公开文档的整本文档级判定思想，补滤随页递增的页码、位置带内"
                 "跨页重复的页眉页脚、纯符号装饰线；首末页单独识别、目录点线明确保护。"
                 "与广告过滤互相独立、可叠加。默认关闭，担心误删页码或页眉时关掉即可。"
                 "按空格键切换勾选状态"),
                (self.CID_OK, "确定", "保存设置并关闭对话框"),
                (self.CID_CANCEL, "取消", "放弃修改并关闭对话框")):
            self.set_acc(self.hwnds[cid], name=name, help_text=h)

    def _first_focus(self):
        return self.hwnds.get(self.focus or self.CID_FMT)

    def on_command(self, cid, code, lparam):
        if cid in (self.CID_SPEECH, self.CID_RECURSIVE, self.CID_LEX,
                   self.CID_DEEP, self.CID_KEEP, self.CID_AD, self.CID_ABYY,
                   self.CID_GPU):
            # 复选框状态变化要主动朗读：读屏用户按空格后必须立刻听到
            # 「已勾选／未勾选」，不能只靠焦点名称。外部读屏软件（NVDA）
            # 自己会播报标准复选框状态，这里避免重复发声。
            names = {self.CID_SPEECH: "启用语音播报",
                     self.CID_RECURSIVE: "添加文件夹时包含子文件夹",
                     self.CID_LEX: "词库纠错",
                     self.CID_DEEP: "深度校对",
                     self.CID_KEEP: "保留原排版",
                     self.CID_AD: "广告与水印过滤",
                     self.CID_ABYY: "ABBYY 文档结构分析",
                     self.CID_GPU: "GPU 加速"}
            try:
                sp = getattr(self.app, "speech", None)
                if sp is not None and not getattr(sp, "external_reader", False):
                    sp.say("%s，%s" % (names[cid],
                                      "已勾选" if self.is_checked(cid) else "未勾选"))
            except Exception:
                pass
            return 0
        if cid == self.CID_OK:
            self.close({"fmt": self.combo_index(self.CID_FMT),
                        "perf": self.combo_index(self.CID_PERF),
                        "speech": self.is_checked(self.CID_SPEECH),
                        "recursive": self.is_checked(self.CID_RECURSIVE),
                        "lex_fix": self.is_checked(self.CID_LEX),
                        "deep_fix": self.is_checked(self.CID_DEEP),
                        "keep_layout": self.is_checked(self.CID_KEEP),
                        "ad_filter": self.is_checked(self.CID_AD),
                        "abbyy": self.is_checked(self.CID_ABYY),
                        "gpu": self.is_checked(self.CID_GPU)})
        elif cid == self.CID_CANCEL:
            self.close(None)

# ==================== 单条任务输出格式 ====================
class FormatDialog(ModalDialog):
    CID_COMBO, CID_OK, CID_CANCEL = 2201, 1, 2

    def __init__(self, app, current="txt", allow_pdf=True):
        super().__init__(app, "设置选中任务输出格式", 460, 220)
        # 全部受支持格式由核心统一定义；allow_pdf 参数仅为旧调用兼容保留。
        self.items = list(core.OUTPUT_LABELS)
        self.keys = list(core.OUTPUT_KEYS)
        self.current = current
        self._build()

    def _build(self):
        self.label("输出格式：", 24, 30, 120, 22)
        sel = self.keys.index(self.current) if self.current in self.keys else 0
        self.combo(self.items, 24, 58, 390, self.CID_COMBO, sel)
        self.button("确定", 214, 130, 100, self.CID_OK, default=True)
        self.button("取消", 324, 130, 90, self.CID_CANCEL)
        self.set_acc(self.hwnds[self.CID_COMBO], name="输出格式",
                     help_text="使用上下方向键选择任意支持的输出格式，共 %d 种"
                               % len(self.keys))

    def _first_focus(self):
        return self.hwnds[self.CID_COMBO]

    def on_command(self, cid, code, lparam):
        if cid == self.CID_OK:
            i = self.combo_index(self.CID_COMBO)
            self.close(self.keys[max(0, i)])
        elif cid == self.CID_CANCEL:
            self.close(None)


# ==================== 手机照片 · 局域网接收 ====================
class PhoneUploadDialog(ModalDialog):
    """「手机拍照上传」入口：显示地址、复制、二维码，开关局域网接收服务。

    打开窗口即启动服务；关窗口 / Esc / 叉号 /「隐藏引导页」都只把窗口藏起来，
    服务与配对保持、手机可随时重连，收到的照片继续加入任务列表；从「手机上传」
    原入口可重新唤醒。只有退出软件或关机才结束监听。收到的照片由
    服务线程通过 PostMessage 通知主窗口加入任务列表，不跨线程碰控件。
    """
    CID_ADDR, CID_COPY, CID_QR = 2401, 2402, 2403
    CID_STAT, CID_TIP = 2404, 2405
    CID_FOLDER, CID_CLOSE = 2406, 2407
    CID_HIDE = 2408                 # 隐藏引导页（服务与配对保持不变）
    CID_QR_FULL = 2409              # 全屏放大二维码（读屏聚焦 / 鼠标点击）
    WM_TIMER_ID = 7

    def __init__(self, app, folder=None, svc=None, url=None):
        super().__init__(app, "手机拍照上传", 640, 560)
        import os
        import moxiang_lan_server as lan
        self.lan = lan
        self._hidden = False
        mgr = getattr(app, "manager", None)
        default_folder = mgr.settings.get("lan_photo_dir") if mgr is not None else None
        self.folder = Path(folder or default_folder or
                           (Path(os.environ.get("USERPROFILE", ".")) / "手机照片"))
        binding = getattr(app, "_gw_binding", None)
        self._external_svc = svc is not None
        self.svc = svc if svc is not None else lan.LanUploadService(
            self.folder, notify=self._notify)
        self._last_stat = ""
        self._build()
        if self._external_svc:
            # 服务由网关接入管理器常驻启动，这里只展示统一网关地址。
            show_url = url or (binding.url() if binding else self.svc.url())
            self.set_text(self.CID_ADDR, show_url)
            self._show_qr(show_url)
            self.set_status("照片接收已开启。统一手机入口：%s；复制到手机浏览器或扫码访问。"
                            % show_url, announce=True)
        else:
            info = self.svc.start()
            if not info.get("ok"):
                self.set_text(self.CID_STAT, "服务启动失败：" + info.get("error", ""))
                self._enable(self.CID_COPY, False)
                self.set_status("手机照片接收服务启动失败：" + info.get("error", ""),
                                announce=True)
            else:
                self.set_text(self.CID_ADDR, info["url"])
                self._show_qr(info["url"])
                self.set_status("照片接收已开启。地址：%s；复制到手机浏览器或扫码访问。"
                                % info["url"], announce=True)
        self._refresh_stat(force=True)
        u32.SetTimer(self.hwnd, self.WM_TIMER_ID, 600, None)

    def _display_url(self):
        """统一入口地址：外部服务时返回网关地址，兼容旧直连模式。"""
        if getattr(self, "_external_svc", False):
            binding = getattr(self.app, "_gw_binding", None)
            if binding:
                return binding.url()
        return self.svc.url() if self.svc.running else ""

    # ---- 控件 ----
    def _build(self):
        self.label("用手机浏览器打开下面的地址，或直接用手机扫右侧二维码：",
                   20, 14, 600, 22)
        self.label("访问地址：", 20, 46, 80, 22)
        self.ctl("Edit", "", 100, 42, 380, 26, self.CID_ADDR,
                 win32con.ES_AUTOHSCROLL | win32con.ES_READONLY,
                 win32con.WS_EX_CLIENTEDGE)
        self.button("复制地址", 492, 40, 128, self.CID_COPY)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        h = self.ctl("Edit", "", 20, 84, 390, 200, self.CID_STAT, st,
                     win32con.WS_EX_CLIENTEDGE)
        # 二维码改成按钮：可 Tab 聚焦（读屏会朗读控件名与帮助文本）、有焦点框，
        # 回车 / 空格 / 鼠标点击都能全屏放大，低视力与全盲都好对准。
        qr = self.ctl("Button", "", 430, 84, 190, 190, self.CID_QR,
                      win32con.BS_BITMAP)
        self.button("全屏二维码(&Z)", 430, 280, 190, self.CID_QR_FULL)
        t = self.ctl("Edit", "", 20, 320, 600, 158, self.CID_TIP, st,
                     win32con.WS_EX_CLIENTEDGE)
        tip = [
            "使用步骤：",
            "一、复制地址（可经文件传输助手发送）到手机 Safari 或 Chrome 打开，或扫右侧二维码；"
            "勿用微信内置浏览器，拍照按钮可能失效。",
            "二、须同一 WiFi；防火墙提示选「允许访问网络」。",
            "三、网页「拍照」调用系统相机；「从相册批量选择」可一次选多张逐张上传，页面显示成功与失败张数。",
            "四、照片按接收顺序编号 001、002、003……（与手机端原名无关），存入按日期分目录的默认文件夹"
            "并加入工坊列表；不自动识别，调整顺序后再转换。",
            "五、HEIC 自动转高质量 JPEG（尺寸、方向、拍摄信息不变），原图存「原图」子目录；其他格式原样保存。",
            "六、配对后点「隐藏引导页」回到列表，连接不断、照片继续入列；从「手机上传」入口唤醒，配对码不变。",
            "七、关窗口、Esc 或叉号都只隐藏窗口，服务继续、手机可随时重连；只有退出软件或关机才停止接收。",
            "八、二维码可放大查看；按 Esc 返回，配对不变。",
        ]
        self.set_text(self.CID_TIP, "\r\n".join(tip))
        self.button("打开照片文件夹", 20, 492, 170, self.CID_FOLDER)
        self.button("隐藏引导页(&H)", 200, 492, 170, self.CID_HIDE)
        self.button("关闭窗口(&C)", 430, 492, 190, self.CID_CLOSE, default=True)
        # 读屏提示：说明框内为精简后的书面语步骤；这里只给出
        # 聚焦时朗读的关键要点，各控件各司其职，不重复播报同一信息。
        self.set_acc(self.hwnds[self.CID_ADDR], name="访问地址",
                     help_text="完整访问地址，含配对码；Ctrl+C 复制。")
        self.set_acc(self.hwnds[self.CID_COPY], name="复制地址",
                     help_text="把完整地址写入剪贴板，可经文件传输助手转至手机浏览器。")
        self.set_acc(qr, name="访问二维码",
                     help_text="手机扫码打开上传页面。")
        self.set_acc(self.hwnds[self.CID_QR_FULL], name="全屏二维码",
                     help_text="全屏显示二维码与访问地址，配对状态不变。")
        self.set_acc(h, name="接收状态",
                     help_text="已收到照片数、已加入列表数与最近文件名。")
        self.set_acc(t, name="使用说明",
                     help_text="要点：拍照或相册批量上传；须同一 WiFi；"
                               "照片按序编号入列、不自动识别；HEIC 自动转 JPEG；"
                               "隐藏引导页不断联，手机上传入口唤醒。")
        self.set_acc(self.hwnds[self.CID_FOLDER], name="打开照片文件夹",
                     help_text="在资源管理器中打开接收照片的默认文件夹")
        self.set_acc(self.hwnds[self.CID_HIDE], name="隐藏引导页，保持连接",
                     help_text="隐藏引导页并回到列表，连接与配对不变；"
                               "照片继续入列。重新查看：手机上传入口。")
        self.set_acc(self.hwnds[self.CID_CLOSE], name="关闭窗口，服务继续",
                     help_text="只关闭本窗口，局域网服务继续运行、手机可随时重连；"
                               "只有退出软件或关机才停止服务，已收到的照片不受影响")

    def _enable(self, cid, on):
        try:
            win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
        except Exception:
            pass

    def _show_qr(self, url):
        import os
        # 带 PID 的唯一文件名：多开/残留进程互不覆盖，
        # 避免加载到过期二维码导致手机报「配对码不正确」。
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_lan_qr_%d.bmp" % os.getpid())
        if not self.lan.qrcode_bmp(url, p, 190):
            self.set_acc(self.hwnds[self.CID_QR],
                         name="二维码生成失败，请使用复制地址")
            return
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(p), 0, 190, 190, 0x10)  # LR_LOADFROMFILE
            if hbmp:
                # 按钮位图用 BM_SETIMAGE（Static 才用 STM_SETIMAGE）
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0, hbmp)
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = hbmp
        except Exception:
            pass

    def _release_qr_bmp(self):
        try:
            if getattr(self, "_qr_bmp", 0):
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0,
                                       ctypes.c_void_p(0))
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = 0
        except Exception:
            pass

    def _open_full_qr(self):
        """读屏聚焦二维码后按回车 / 空格，或鼠标点击二维码 / 全屏按钮。"""
        if self.done or self._hidden:
            return
        url = self._display_url()
        if not url:
            self.set_status("服务未开启，无法放大二维码。", announce=True)
            return
        try:
            from moxiang_qr_viewer import QrFullscreenViewer
            QrFullscreenViewer(
                parent=self.hwnd, caption="手机拍照上传",
                url=url, qr_fn=self.lan.qrcode_bmp,
                speak=lambda text: self.set_status(text, announce=True),
                return_focus=self.hwnds[self.CID_QR]).show()
        except Exception as e:
            self.set_status("全屏二维码打开失败：%s" % str(e)[:80],
                            announce=True)

    # ---- 服务通知 ----
    def _notify(self):
        try:
            mid = getattr(self.app, "WM_APP_LAN_FILES", None)
            if not mid:
                # 常量定义在主模块里（模块级），窗口对象上没有时回退；
                # 取不到消息号时不能静默丢通知，否则隐藏引导页后照片不会入列。
                import moxiang_gui_native
                mid = moxiang_gui_native.WM_APP_LAN_FILES
            if mid:
                win32gui.PostMessage(self.app.hwnd, mid, 0, 0)
        except Exception:
            pass

    def set_status(self, text, announce=False):
        """借用主窗口的状态播报通道（对话框自己没有状态栏）。"""
        try:
            fn = getattr(self.app, "set_status", None)
            if fn:
                fn(text, announce=announce)
        except Exception:
            pass

    def _refresh_stat(self, force=False):
        # 定时器兜底：通知消息被任何消息循环吞掉时，这里仍把新照片取出来
        # 交给主线程加入列表；隐藏引导页期间这是主路径。
        try:
            self.app._on_lan_files()
        except Exception:
            pass
        if self._hidden:
            # 隐藏时不刷隐藏控件、不发读屏事件，安静地继续接收照片。
            return
        s = self.svc.stats()
        added = int(getattr(self.app, "_lan_added", 0) or 0)
        text = ("接收服务：%s\r\n" % ("已开启" if self.svc.running else "已停止")
                + "访问地址：%s\r\n" % (self._display_url() or "（未开启）")
                + "已收到照片：%d 张\r\n" % s["received"]
                + "已加入列表：%d 张\r\n" % added
                + "重复跳过：%d 张\r\n" % s["duplicates"]
                + "最近文件：%s\r\n" % (s["last_name"] or "（暂无）")
                + "保存文件夹：%s\r\n" % self.svc.folder
                + "端口：%d" % self.svc.port)
        if force or text != self._last_stat:
            self._last_stat = text
            self.set_text(self.CID_STAT, text)
            notify_a11y(self.hwnds[self.CID_STAT], 0x800C)  # NAMECHANGE

    # ---- 消息 ----
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_TIMER and wparam == self.WM_TIMER_ID:
            self._refresh_stat()
            return 0
        # 点窗口叉号 / 按 Esc 都只隐藏，不断开连接（隐藏窗口 ≠ 断联）。
        if msg == win32con.WM_CLOSE:
            self.hide()
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.hide()
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    def on_key(self, hwnd, vk):
        # 焦点在二维码按钮上按回车/空格直接全屏放大；必须在
        # IsDialogMessageW 之前拦下，否则回车会跳到默认按钮。
        if (vk in (win32con.VK_RETURN, win32con.VK_SPACE)
                and hwnd == self.hwnds.get(self.CID_QR)):
            self._open_full_qr()
            return True
        return super().on_key(hwnd, vk)

    def hide(self):
        """隐藏引导页但保持连接：结束本轮模态循环，窗口与服务都留在后台。"""
        if self.done or self._hidden:
            return
        self._hidden = True
        # 【修复假死】模态循环靠 while not self.done 退出，不能只靠投递
        # WM_APP_QUIT：该线程消息一旦在竞态中丢失/被别处消费，循环就永久
        # 卡住，主窗口被 EnableWindow(False) 后永不恢复——表现为切回工坊
        # 却点不动、像假死。这里与基类 close() 一样置 done，保证循环必定
        # 退出；下方 WM_APP_QUIT 仅用于唤醒阻塞中的 GetMessageW。
        # resume() 会把 done 复位为 False，隐藏后仍能唤醒引导页。
        self.done = True
        # 定时器故意保留：隐藏窗口的 WM_TIMER 仍由主循环派发回来，
        # _refresh_stat 在隐藏态只负责把新照片 drain 进列表，作为兜底。
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception:
            pass
        self.set_status("连接引导页已隐藏，手机拍照上传仍在继续，收到的照片会自动加入列表。"
                        "想重新查看引导页，从「手机上传」入口进入即可。", announce=True)
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT, 0, 0)
        except Exception:
            pass

    def resume(self):
        """从原入口重新唤醒隐藏的引导页：服务、地址与配对码都不变。"""
        if not self._hidden or not win32gui.IsWindow(self.hwnd):
            return False
        # hide() 为可靠结束模态循环置过 done=True；唤醒时必须复位为 False，
        # 否则紧接着的 run() 会因 done 已 True 立即退出，引导页刚显示就没了。
        self.done = False
        self._hidden = False
        try:
            self._refresh_stat(force=True)
        except Exception:
            pass
        self.set_status("连接引导页已重新显示，手机与电脑仍处于配对状态，"
                        "地址与配对码没有变化。", announce=True)
        return True

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def on_command(self, cid, code, lparam):
        import os
        if cid == 2:  # IsDialogMessageW 把 Esc 转成 IDCANCEL
            self.hide()
        elif cid == self.CID_HIDE:
            self.hide()
        elif cid in (self.CID_QR, self.CID_QR_FULL):
            self._open_full_qr()
        elif cid == self.CID_COPY:
            url = self._display_url()
            if not url:
                self.set_status("服务未开启，没有可复制的地址。", announce=True)
                return
            try:
                import win32clipboard
                win32clipboard.OpenClipboard(None)
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, url)
                finally:
                    win32clipboard.CloseClipboard()
                self.set_status("地址已复制到剪贴板：" + url, announce=True)
                notify_a11y(self.hwnds[self.CID_COPY], 0x800C)
            except Exception as e:
                self.set_status("复制失败：%s，可在地址框里按 Ctrl+C 复制。"
                                % str(e)[:80], announce=True)
        elif cid == self.CID_FOLDER:
            try:
                self.svc.folder.mkdir(parents=True, exist_ok=True)
                os.startfile(str(self.svc.folder))
                self.set_status("已打开照片文件夹：" + str(self.svc.folder),
                                announce=True)
            except Exception as e:
                self.set_status("打开文件夹失败：%s" % str(e)[:80], announce=True)
        elif cid == self.CID_CLOSE:
            # 软件没真正退出前一律只隐藏窗口、服务继续，便于手机随时重连。
            # 只有退出主程序（Alt+F4 / 文件→退出 / 关机）才真正停服务。
            self.hide()

    def close(self, result=None):
        try:
            u32.KillTimer(self.hwnd, self.WM_TIMER_ID)
        except Exception:
            pass
        self._release_qr_bmp()
        # 外部服务由网关接入管理器统一随程序真退出停止，这里不重复 stop。
        if not getattr(self, "_external_svc", False):
            try:
                self.svc.stop()
            except Exception:
                pass
        super().close(result)


# ==================== 手机传文件 · 局域网转换 ====================
class PhoneConvertDialog(ModalDialog):
    """「手机传文件转换」引导页：显示地址/复制/二维码，开关局域网转换服务。

    与「手机拍照上传」是两个彼此独立的服务（不同端口、不同配对码、不同用途）：
      拍照上传(8765) = 把照片加入工坊任务列表，仍需回电脑点开始转换；
      传文件转换(8768) = 手机上传任意格式→选输出格式/合并→手机点转换→
                        完成后手机点下载链接存回手机，全程不用碰电脑。
    打开窗口即启动服务；关窗口 / Esc / 叉号 /「隐藏引导页」都只把窗口藏起来，
    服务与配对保持、手机可随时重连；只有退出软件或关机才结束监听。转换进度与下载都在网页上，
    本窗口只负责展示连接信息与接收状态，不需要 PostMessage 给主窗口。
    """
    CID_ADDR, CID_COPY, CID_QR = 2411, 2412, 2413
    CID_STAT, CID_TIP = 2414, 2415
    CID_FOLDER, CID_CLOSE = 2416, 2417
    CID_HIDE = 2418
    CID_QR_FULL = 2419
    WM_TIMER_ID = 8

    def __init__(self, app, folder=None, svc=None, url=None):
        super().__init__(app, "手机传文件转换", 640, 560)
        import os
        import moxiang_lan_convert as conv
        self.conv = conv
        self._hidden = False
        mgr = getattr(app, "manager", None)
        default_folder = mgr.settings.get("lan_convert_dir") if mgr is not None else None
        self.folder = Path(folder or default_folder or
                           (Path(os.environ.get("USERPROFILE", ".")) / "手机传文件转换"))
        binding = getattr(app, "_gw_binding", None)
        self._external_svc = svc is not None
        self.svc = svc if svc is not None else conv.LanConvertService(self.folder)
        self._last_stat = ""
        self._build()
        if self._external_svc:
            show_url = url or (binding.url() if binding else self.svc.url())
            self.set_text(self.CID_ADDR, show_url)
            self._show_qr(show_url)
            self.set_status("手机传文件转换已开启。统一手机入口：%s；复制到手机浏览器或扫码访问。"
                            % show_url, announce=True)
        else:
            info = self.svc.start()
            if not info.get("ok"):
                self.set_text(self.CID_STAT, "服务启动失败：" + info.get("error", ""))
                self._enable(self.CID_COPY, False)
                self.set_status("手机传文件转换服务启动失败：" + info.get("error", ""),
                                announce=True)
            else:
                self.set_text(self.CID_ADDR, info["url"])
                self._show_qr(info["url"])
                self.set_status("手机传文件转换已开启。地址：%s；复制到手机浏览器或扫码访问。"
                                % info["url"], announce=True)
        self._refresh_stat(force=True)
        u32.SetTimer(self.hwnd, self.WM_TIMER_ID, 600, None)

    def _display_url(self):
        """统一入口地址：外部服务时返回网关地址，兼容旧直连模式。"""
        if getattr(self, "_external_svc", False):
            binding = getattr(self.app, "_gw_binding", None)
            if binding:
                return binding.url()
        return self.svc.url() if self.svc.running else ""

    def _build(self):
        self.label("用手机浏览器打开下面的地址，或直接用手机扫右侧二维码：",
                   20, 14, 600, 22)
        self.label("访问地址：", 20, 46, 80, 22)
        self.ctl("Edit", "", 100, 42, 380, 26, self.CID_ADDR,
                 win32con.ES_AUTOHSCROLL | win32con.ES_READONLY,
                 win32con.WS_EX_CLIENTEDGE)
        self.button("复制地址", 492, 40, 128, self.CID_COPY)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        h = self.ctl("Edit", "", 20, 84, 390, 200, self.CID_STAT, st,
                     win32con.WS_EX_CLIENTEDGE)
        qr = self.ctl("Button", "", 430, 84, 190, 190, self.CID_QR,
                      win32con.BS_BITMAP)
        self.button("全屏二维码(&Z)", 430, 280, 190, self.CID_QR_FULL)
        t = self.ctl("Edit", "", 20, 320, 600, 158, self.CID_TIP, st,
                     win32con.WS_EX_CLIENTEDGE)
        tip = [
            "使用步骤：",
            "一、复制地址（可经文件传输助手发送）到手机 Safari 或 Chrome 打开，或扫右侧二维码；"
            "勿用微信内置浏览器。",
            "二、须同一 WiFi；防火墙提示选「允许访问网络」。",
            "三、网页「从文件 APP 选择」可一次勾选 PDF、EPUB、TXT、Word、图片等多种格式，逐份上传。",
            "四、选输出格式（TXT/EPUB/PDF/Word 等），选「逐文件分别导出」或「合并成一本导出」，点开始转换。",
            "五、转换在电脑后台进行，可锁屏等待；完成后回网页点下载链接，把文件存进手机「文件」APP。",
            "六、配对后点「隐藏引导页」回到列表，连接不断；从「手机传文件」入口唤醒，配对码不变。",
            "七、关窗口、Esc 或叉号都只隐藏窗口，服务继续、手机可随时重连；只有退出软件或关机才停止监听。",
        ]
        self.set_text(self.CID_TIP, "\r\n".join(tip))
        self.button("打开结果文件夹", 20, 492, 170, self.CID_FOLDER)
        self.button("隐藏引导页(&H)", 200, 492, 170, self.CID_HIDE)
        self.button("关闭窗口(&C)", 430, 492, 190, self.CID_CLOSE, default=True)
        self.set_acc(self.hwnds[self.CID_ADDR], name="访问地址",
                     help_text="完整访问地址，含配对码；Ctrl+C 复制。")
        self.set_acc(self.hwnds[self.CID_COPY], name="复制地址",
                     help_text="把完整地址写入剪贴板，可经文件传输助手转至手机浏览器。")
        self.set_acc(qr, name="访问二维码", help_text="手机扫码打开传文件转换页面。")
        self.set_acc(self.hwnds[self.CID_QR_FULL], name="全屏二维码",
                     help_text="全屏显示二维码与访问地址，配对状态不变。")
        self.set_acc(h, name="接收状态",
                     help_text="接收服务状态、访问地址、已上传文件数与保存文件夹。")
        self.set_acc(t, name="使用说明",
                     help_text="要点：手机选任意格式上传；选输出格式与是否合并；"
                               "点转换后后台处理；完成后点链接下载回手机。")
        self.set_acc(self.hwnds[self.CID_FOLDER], name="打开结果文件夹",
                     help_text="在资源管理器中打开接收与转换结果的文件夹")
        self.set_acc(self.hwnds[self.CID_HIDE], name="隐藏引导页，保持连接",
                     help_text="隐藏引导页并回到列表，连接与配对不变；从「手机传文件」入口唤醒。")
        self.set_acc(self.hwnds[self.CID_CLOSE], name="关闭窗口，服务继续",
                     help_text="只关闭本窗口，局域网服务继续运行、手机可随时重连；"
                               "只有退出软件或关机才停止服务，已上传文件与转换结果不受影响")

    def _enable(self, cid, on):
        try:
            win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
        except Exception:
            pass

    def _show_qr(self, url):
        import os
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_convert_qr_%d.bmp" % os.getpid())
        if not self.conv.qrcode_bmp(url, p, 190):
            self.set_acc(self.hwnds[self.CID_QR], name="二维码生成失败，请使用复制地址")
            return
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(p), 0, 190, 190, 0x10)
            if hbmp:
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0, hbmp)
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = hbmp
        except Exception:
            pass

    def _release_qr_bmp(self):
        try:
            if getattr(self, "_qr_bmp", 0):
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0,
                                       ctypes.c_void_p(0))
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = 0
        except Exception:
            pass

    def _open_full_qr(self):
        if self.done or self._hidden:
            return
        url = self._display_url()
        if not url:
            self.set_status("服务未开启，无法放大二维码。", announce=True)
            return
        try:
            from moxiang_qr_viewer import QrFullscreenViewer
            QrFullscreenViewer(
                parent=self.hwnd, caption="手机传文件转换",
                url=url, qr_fn=self.conv.qrcode_bmp,
                speak=lambda text: self.set_status(text, announce=True),
                return_focus=self.hwnds[self.CID_QR]).show()
        except Exception as e:
            self.set_status("全屏二维码打开失败：%s" % str(e)[:80], announce=True)

    def set_status(self, text, announce=False):
        try:
            fn = getattr(self.app, "set_status", None)
            if fn:
                fn(text, announce=announce)
        except Exception:
            pass

    def _refresh_stat(self, force=False):
        if self._hidden:
            return
        s = dict(getattr(self.svc, "_uploads", {}))
        text = ("接收服务：%s\r\n"
                "访问地址：%s\r\n"
                "已上传文件：%d 个\r\n"
                "保存文件夹：%s\r\n"
                "结果文件夹：%s\r\n"
                "端口：%d" % (
                    "已开启" if self.svc.running else "已停止",
                    self._display_url() or "（未开启）",
                    len(s), self.folder,
                    getattr(self.svc, "results", ""), self.svc.port))
        if force or text != self._last_stat:
            self._last_stat = text
            self.set_text(self.CID_STAT, text)
            notify_a11y(self.hwnds[self.CID_STAT], 0x800C)

    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_TIMER and wparam == self.WM_TIMER_ID:
            self._refresh_stat()
            return 0
        if msg == win32con.WM_CLOSE:
            self.hide()
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.hide()
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    def on_key(self, hwnd, vk):
        if (vk in (win32con.VK_RETURN, win32con.VK_SPACE)
                and hwnd == self.hwnds.get(self.CID_QR)):
            self._open_full_qr()
            return True
        return super().on_key(hwnd, vk)

    def hide(self):
        if self.done or self._hidden:
            return
        self._hidden = True
        self.done = True
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception:
            pass
        self.set_status("连接引导页已隐藏，手机传文件转换仍在继续。"
                        "从「手机传文件」入口可重新唤醒。", announce=True)
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT, 0, 0)
        except Exception:
            pass

    def resume(self):
        if not self._hidden or not win32gui.IsWindow(self.hwnd):
            return False
        self.done = False
        self._hidden = False
        try:
            self._refresh_stat(force=True)
        except Exception:
            pass
        self.set_status("连接引导页已重新显示，手机与电脑仍处于配对状态，"
                        "地址与配对码没有变化。", announce=True)
        return True

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def on_command(self, cid, code, lparam):
        import os
        if cid == 2:
            self.hide()
        elif cid == self.CID_HIDE:
            self.hide()
        elif cid in (self.CID_QR, self.CID_QR_FULL):
            self._open_full_qr()
        elif cid == self.CID_COPY:
            url = self._display_url()
            if not url:
                self.set_status("服务未开启，没有可复制的地址。", announce=True)
                return
            try:
                import win32clipboard
                win32clipboard.OpenClipboard(None)
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, url)
                finally:
                    win32clipboard.CloseClipboard()
                self.set_status("地址已复制到剪贴板：" + url, announce=True)
                notify_a11y(self.hwnds[self.CID_COPY], 0x800C)
            except Exception as e:
                self.set_status("复制失败：%s，可在地址框里按 Ctrl+C 复制。"
                                % str(e)[:80], announce=True)
        elif cid == self.CID_FOLDER:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                os.startfile(str(self.folder))
                self.set_status("已打开文件夹：" + str(self.folder), announce=True)
            except Exception as e:
                self.set_status("打开文件夹失败：%s" % str(e)[:80], announce=True)
        elif cid == self.CID_CLOSE:
            # 软件没真正退出前一律只隐藏窗口、服务继续，便于手机随时重连。
            # 只有退出主程序（Alt+F4 / 文件→退出 / 关机）才真正停服务。
            self.hide()

    def close(self, result=None):
        try:
            u32.KillTimer(self.hwnd, self.WM_TIMER_ID)
        except Exception:
            pass
        self._release_qr_bmp()
        if not getattr(self, "_external_svc", False):
            try:
                self.svc.stop()
            except Exception:
                pass
        super().close(result)


# ==================== 统一「连接手机」入口 ====================
class PhoneConnectDialog(ModalDialog):
    """统一手机入口引导页：一个地址 + 一张二维码，涵盖当前全部功能。

    两个应用的二维码与访问地址已合并到 8765 统一网关；本窗口只展示网关
    地址与二维码，不再区分「手机上传 / 手机传文件 / 连接相机」。手机扫码
    进入首页后，网关按当前运行的程序自动列出可用功能（选文件、相册、批量
    转换与打包下载、相机实时识别等），用户无需关心背后是哪个程序。

    后台服务由 GatewayBinding 常驻，本窗口打开/关闭都不启停服务；关窗口只
    是收起引导页，手机随时可连。
    """
    CID_ADDR, CID_COPY, CID_QR, CID_QR_FULL = 2501, 2502, 2503, 2504
    CID_STAT, CID_TIP, CID_CLOSE = 2505, 2506, 2507

    def __init__(self, app, binding=None):
        super().__init__(app, "连接手机", 660, 560)
        self.binding = binding or getattr(app, "_gw_binding", None)
        self._hidden = False
        self._url = self.binding.url() if self.binding else ""
        stat = ("当前可用功能：\r\n· 选文件 / 相册上传\r\n· 批量转换与打包下载\r\n"
                "· 单文件转换导出\r\n· 相机实时识别（需启动电子书阅读器）")
        try:
            if self.binding:
                names = []
                for c in self.binding.caps():
                    lab = str(c.get("label", ""))
                    if lab and lab not in names:
                        names.append(lab)
                if names:
                    stat = "当前可用功能：\r\n" + "\r\n".join("· " + n for n in names)
            else:
                stat = "手机网关尚未就绪，请稍候或重新启动程序。"
        except Exception:
            pass
        self._build(stat)
        try:
            self._show_qr(self._url)
        except Exception:
            pass
        try:
            self.app.set_status("连接手机：%s；复制到手机浏览器或扫二维码访问，"
                                "一个地址涵盖全部功能。" % self._url, announce=True)
        except Exception:
            pass

    def _build(self, stat=""):
        self.label("用手机扫下方二维码，或复制地址到手机浏览器打开：",
                   20, 14, 620, 22)
        self.label("访问地址：", 20, 46, 80, 22)
        self.ctl("Edit", self._url, 100, 42, 400, 26, self.CID_ADDR,
                 win32con.ES_AUTOHSCROLL | win32con.ES_READONLY,
                 win32con.WS_EX_CLIENTEDGE)
        self.button("复制地址", 508, 40, 130, self.CID_COPY)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        h = self.ctl("Edit", stat, 20, 84, 400, 200, self.CID_STAT, st,
                     win32con.WS_EX_CLIENTEDGE)
        qr = self.ctl("Button", "", 430, 84, 208, 208, self.CID_QR,
                      win32con.BS_BITMAP)
        self.button("全屏二维码(&Z)", 430, 300, 208, self.CID_QR_FULL)
        t = self.ctl("Edit", "", 20, 320, 618, 158, self.CID_TIP, st,
                     win32con.WS_EX_CLIENTEDGE)
        tip = [
            "使用步骤：",
            "一、用手机 Safari 或 Chrome 扫二维码，或复制地址到手机浏览器打开；勿用微信内置浏览器。",
            "二、手机与电脑须连同一个 WiFi；首次连接核对页面上的配对码。",
            "三、进入首页后，按当前运行的程序自动提供功能：选文件 / 相册上传、"
            "批量转换与打包下载、相机实时识别（文字进阅读器正文），无需选择入口。",
            "四、只启动了电子书阅读器时，批量转换与打包下载需再启动「墨香电子书转换工坊」。",
            "五、关闭本窗口不影响连接，手机随时可重新扫码访问；只有退出软件或关机才停止服务。",
            "六、局域网 IP 不变时地址与连接码固定，手机存为书签即可长期直接打开；换网络后请重新从电脑复制地址。",
            "七、iPhone/iPad 首次使用：点首页「安装本地根证书（只需一次）」，按引导装描述文件并在「证书信任设置」开启完全信任，之后 Safari 不再弹非私人连接。",
        ]
        self.set_text(self.CID_TIP, "\r\n".join(tip))
        self.button("关闭窗口(&C)", 430, 492, 208, self.CID_CLOSE, default=True)
        self.set_acc(self.hwnds[self.CID_ADDR], name="访问地址",
                     help_text="统一手机入口完整地址，含配对码；Ctrl加C复制。")
        self.set_acc(self.hwnds[self.CID_COPY], name="复制地址",
                     help_text="把完整地址写入剪贴板，可经文件传输助手转到手机浏览器。")
        self.set_acc(qr, name="访问二维码", help_text="手机扫码打开统一入口首页。")
        self.set_acc(self.hwnds[self.CID_QR_FULL], name="全屏二维码",
                     help_text="全屏显示二维码与地址，便于手机对准。")
        self.set_acc(h, name="当前可用功能",
                     help_text="按当前运行的程序列出可用的手机功能。")
        self.set_acc(t, name="使用说明",
                     help_text="要点：同一WiFi；扫一次码进首页，全部功能都在里面；"
                               "关窗口不断联；IP不变地址固定，可存书签；iOS首次装一次根证书。")

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def _show_qr(self, url):
        import os
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_connect_qr_%d.bmp" % os.getpid())
        if not self.binding or not self.binding.qrcode(str(p), 208):
            self.set_acc(self.hwnds[self.CID_QR],
                         name="二维码生成失败，请使用复制地址")
            return
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(p), 0, 208, 208, 0x10)
            if hbmp:
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0, hbmp)
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = hbmp
        except Exception:
            pass

    def _release_qr_bmp(self):
        try:
            if getattr(self, "_qr_bmp", 0):
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0,
                                       ctypes.c_void_p(0))
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = 0
        except Exception:
            pass

    def _display_url(self):
        return self._url

    def on_command(self, cid, code, lparam):
        if cid == self.CID_COPY:
            try:
                import win32clipboard
                win32clipboard.OpenClipboard(None)
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, self._url)
                finally:
                    win32clipboard.CloseClipboard()
                self.app.set_status("地址已复制，可发送到手机浏览器打开。", announce=True)
            except Exception as e:
                self.app.set_status("复制失败：%s" % str(e)[:60], announce=True)
        elif cid == self.CID_QR_FULL:
            if not self._url:
                return
            try:
                from moxiang_qr_viewer import QrFullscreenViewer
                QrFullscreenViewer(
                    parent=self.hwnd, caption="连接手机",
                    url=self._url, qr_fn=(self.binding.qrcode if self.binding else None),
                    speak=lambda tx: self.app.set_status(tx, announce=True),
                    return_focus=self.hwnds[self.CID_QR]).show()
            except Exception as e:
                self.app.set_status("全屏二维码打开失败：%s" % str(e)[:80], announce=True)
        elif cid == self.CID_CLOSE:
            self.close(None)

    def close(self, result=None):
        self._release_qr_bmp()
        super().close(result)
