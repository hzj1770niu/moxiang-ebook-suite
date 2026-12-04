# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 - Windows 原生控件界面（菜单栏 + 选项卡 + 任务队列）。

全部控件均为 Windows 原生控件（SysTabControl32 / ListBox / Button / ComboBox /
Edit / Static / msctls_progress32），由系统生成标准 MSAA / UI Automation
无障碍树。菜单用 CreateMenu / AppendMenu，Alt 或 F10 激活、方向键遍历、
回车执行、Esc 退出全部由 Windows 负责，程序不做自绘。

无障碍：控件名称、控件类型、状态、可用性、帮助文本通过标准控件语义与
窗口属性提供；焦点、状态、结构变化通过 NotifyWinEvent 与
UiaRaiseNotificationEvent 标准事件通知；不依赖任何特定读屏软件。
"""
from __future__ import annotations

import os
import re
import sys
import time
import ctypes
import queue
import threading
import traceback
from pathlib import Path
from ctypes import wintypes

import win32gui
import win32con
import win32api

sys.path.insert(0, str(Path(__file__).parent))
import moxiang_core as core
import moxiang_queue as mq
import moxiang_speech as speech
import moxiang_a11y as a11y
from moxiang_gui_dialogs import (ConflictDialog, TextDialog, FormatDialog,
                                 OptionsDialog)


class _ICC(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("dwICC", ctypes.c_uint32)]


_icc = _ICC()
_icc.dwSize = ctypes.sizeof(_ICC)
_icc.dwICC = 0xFFFF
ctypes.windll.comctl32.InitCommonControlsEx(ctypes.byref(_icc))

u32 = ctypes.windll.user32
u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM]
u32.SendMessageW.restype = ctypes.c_ssize_t

# ---------------- 常量 ----------------
OBJID_CLIENT = 0xFFFFFFFC
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_SELECTION = 0x8006
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_HIDE = 0x8003
EVENT_OBJECT_STATECHANGE = 0x800A
EVENT_OBJECT_NAMECHANGE = 0x800C
EVENT_OBJECT_VALUECHANGE = 0x800E
WM_NOTIFY = 0x004E
WM_DROPFILES = 0x0233
WM_SYSCOMMAND = 0x0112
WM_ENTERMENULOOP = 0x0211
WM_EXITMENULOOP = 0x0212
WM_APP_UPDATE = 0x8000 + 21   # 启动时自动检查更新，发现新版本后提示
SC_KEYMENU = 0xF100

TCM_INSERTITEMW = 0x133E
TCM_GETCURSEL = 0x130B
TCM_SETCURSEL = 0x130C
TCIF_TEXT = 0x0001
TCN_SELCHANGE = -551

LB_ADDSTRING = 0x0180
LB_RESETCONTENT = 0x0184
LB_SETSEL = 0x0185
LB_GETCURSEL = 0x0188
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
LB_GETCOUNT = 0x018B
LB_GETSELCOUNT = 0x0190
LB_GETSELITEMS = 0x0191
LBN_SELCHANGE = 1
LBN_DBLCLK = 2

BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
CB_ADDSTRING = 0x0143
CB_GETCURSEL = 0x0147
CB_SETCURSEL = 0x014E
CB_RESETCONTENT = 0x014B
CB_GETLBTEXT = 0x0148
CB_GETLBTEXTLEN = 0x0149

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_POPUP = 0x00000010
MF_SEPARATOR = 0x00000800

OFN_ALLOWMULTISELECT = 0x00000200
OFN_EXPLORER = 0x00080000
OFN_FILEMUSTEXIST = 0x00001000
OFN_PATHMUSTEXIST = 0x00000800
OFN_HIDEREADONLY = 0x00000004

PAGE_NAMES = ["任务队列", "转换日志"]
# 单文件与批量共用一条转换入口：加入几条文件就生成几条任务。
MODE_KEYS = {ord("1"): "转换文件", ord("3"): "TXT 文件合并"}
# 输出格式与阅读器「导出为」共用核心表，两端始终一致
FORMAT_ITEMS = list(core.OUTPUT_LABELS)
FORMAT_KEYS = list(core.OUTPUT_KEYS)

ID = {
    "tab": 1000,
    "queue": 1001,
    "add_files": 1002, "add_folder": 1003, "remove": 1004, "clear": 1005,
    "fmt": 1006, "fmt_all": 1007, "fmt_sel": 1008, "fmt_dlg": 1009,
    "go": 1010, "pause": 1011, "resume": 1012, "stop": 1013,
    "cancel": 1014, "retry": 1015,
    "progress": 1016, "pct": 1017, "detail": 1018, "status": 1019,
    "out": 1101, "pickout": 1102, "set_fmt": 1103, "perf": 1104,
    "speech": 1105, "recursive": 1106,
    "fontup": 1107, "fontdown": 1108,
    "log": 1201, "clearlog": 1202,
}

MID = {
    "file_add": 5001, "file_folder": 5002, "file_paste": 5003, "file_exit": 5004,
    "conv_files": 5010, "conv_merge": 5012,
    "task_start": 5020, "task_pause": 5021, "task_resume": 5022,
    "task_stop": 5023, "task_cancel": 5024, "task_retry": 5025,
    "task_remove": 5026, "task_clear": 5027,
    "task_fmt_txt": 5028, "task_fmt_epub": 5029, "task_fmt_pdf": 5030,
    "task_fmt_sel": 5031,
    # 全格式菜单项：基址 + 格式序号（预留 20 个，足够后续扩展）
    "task_fmt_base": 5200,
    "view_queue": 5040, "view_settings": 5041, "view_log": 5042,
    "view_fontup": 5043, "view_fontdown": 5044,
    "set_options": 5049, "set_outdir": 5050, "set_perf": 5051, "set_speech": 5052,
    "set_autoupdate": 5056,
    "set_fmt_txt": 5053, "set_fmt_epub": 5054, "set_fmt_pdf": 5055,
    "set_fmt_base": 5300,
    "help_doc": 5060, "help_keys": 5061, "help_intro": 5062, "help_about": 5063,
    "help_update": 5064, "help_home": 5065,
}

HELP_KEYS_TEXT = (
    "Alt 或 F10 激活菜单栏；方向键遍历菜单项；回车执行；Esc 退出菜单。\n"
    "Ctrl+1 转换文件　Ctrl+3 TXT 文件合并\n"
    "Ctrl+O 添加文件　Ctrl+V 粘贴文件路径（任务列表获得焦点时）\n"
    "Ctrl+A 全选任务　Delete 移除选中任务　Ctrl+S 开始队列\n"
    "Tab / Shift+Tab 顺次遍历当前选项卡内控件；Ctrl+Tab / Ctrl+Shift+Tab 切换选项卡。\n"
    "焦点在选项卡标题上时，左右光标可连续切换标签，焦点不会跳进编辑框。\n"
    "F1 打开帮助文档。\n"
    "任务列表：上下方向键浏览，Shift 连选，Ctrl 点选，Ctrl+A 全选。\n"
    "帮助文档窗口：方向键、PageUp、PageDown 滚动，Esc 关闭。"
)

ABOUT_TEXT = (
    "%s v%s\n\n"
    "在电脑上把已有电子书转换并输出为新文件，供手机、电子书阅读器、"
    "听书机等便携设备使用。全部处理在本机完成，不上传文档。\n\n"
    "界面为 Windows 原生控件，遵循微软 Windows 无障碍指南与 "
    "UI Automation 规范；不针对任何特定读屏软件定制。\n\n"
    "任务队列采用单任务并发，支持暂停、继续、停止、取消、失败重试与"
    "关闭后恢复未完成任务。"
)

_notify = u32.NotifyWinEvent
# NotifyWinEvent(DWORD event, HWND hwnd, LONG idObject, LONG idChild)：共 4 个参数。
# 之前误写成 5 个并多传一个 0，ctypes 会按 C 调用约定把多余参数忽略掉，
# 在 x64 上虽不至于崩溃，但属错误声明；统一为标准的 4 参数形式。
_notify.argtypes = [wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long]


def notify_a11y(hwnd, event=EVENT_OBJECT_NAMECHANGE):
    try:
        _notify(event, hwnd, OBJID_CLIENT, 0)
    except Exception:
        pass


def make_font(size, bold=False):
    gdi = ctypes.windll.gdi32
    gdi.CreateFontW.restype = ctypes.c_void_p
    return gdi.CreateFontW(-size, 0, 0, 0, 700 if bold else 400,
                           0, 0, 0, 0x86, 0, 0, 2, 0, "Microsoft YaHei")


def system_high_contrast():
    try:
        class HCF(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                        ("lpszDefaultScheme", wintypes.LPCWSTR)]
        hc = HCF()
        hc.cbSize = ctypes.sizeof(HCF)
        u32.SystemParametersInfoW(0x001A, hc.cbSize, ctypes.byref(hc), 0)
        return bool(hc.dwFlags & 0x0001)
    except Exception:
        return False


HC = system_high_contrast()
BASE_SIZE = 13 if HC else 12


def set_text(hwnd, text):
    try:
        win32gui.SendMessage(hwnd, win32con.WM_SETTEXT, 0, str(text))
    except Exception:
        pass


def get_text(hwnd):
    try:
        return win32gui.GetWindowText(hwnd)
    except Exception:
        return ""


class TCITEMW(ctypes.Structure):
    _fields_ = [("mask", wintypes.UINT), ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD), ("pszText", wintypes.LPWSTR),
                ("cchTextMax", ctypes.c_int), ("iImage", ctypes.c_int),
                ("lParam", wintypes.LPARAM)]


class NMHDR(ctypes.Structure):
    _fields_ = [("hwndFrom", wintypes.HWND),
                ("idFrom", ctypes.c_size_t), ("code", ctypes.c_uint)]


class MSGSTRUCT(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


class GUITHREADINFO(ctypes.Structure):
    """GetGUIThreadInfo：用于判定系统菜单循环是否处于激活状态。"""
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]


GUI_INMENUMODE = 0x00000004
u32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.c_void_p]
u32.GetGUIThreadInfo.restype = wintypes.BOOL
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                         ctypes.POINTER(wintypes.DWORD)]
u32.GetWindowThreadProcessId.restype = wintypes.DWORD


def in_menu_mode(hwnd):
    """系统菜单循环期间为 True；此时键盘消息必须交给菜单管理器。"""
    g = GUITHREADINFO()
    g.cbSize = ctypes.sizeof(g)
    pid = wintypes.DWORD()
    tid = u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not tid:
        return False
    if u32.GetGUIThreadInfo(tid, ctypes.byref(g)):
        return bool(g.flags & GUI_INMENUMODE)
    return False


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


_AUTO_ID = [3000]


def _auto_id():
    _AUTO_ID[0] += 1
    return _AUTO_ID[0]


class NativeApp:
    WIN_W, WIN_H = 1040, 880

    def __init__(self):
        self.hwnds = {}
        self.q = queue.Queue()
        self.manager = mq.QueueManager()
        self.speech = speech.SpeechEngine(self.manager.settings.get("speech", True))
        self.executor = mq.QueueExecutor(self.manager, self._emit,
                                         self._request_conflict,
                                         perf_provider=self.current_perf)
        self.pages = [[], []]
        self._cur_page = -1
        self.hmenu = None
        self._acc_bufs = []
        self.hwnd_tip = 0
        self._acc_svc = None
        self._tab_text_bufs = []
        self._menuh = 0
        self._focus_cid = 0
        self._last_status_time = 0.0
        self._last_done_desc = ""
        self._busy_dialog = False
        self._menu_active = False
        self._last_progress_say = 0.0
        self.f_base = self.f_big = self.f_small = self.f_log = 0
        self.font_scale = float(self.manager.settings.get("font_scale", 1.0))
        self._build_window()
        self._build_fonts()
        # 先建立菜单栏，取得菜单栏高度，控件创建时统一下移
        self._refresh_menus()
        self._menuh = u32.GetSystemMetrics(15)   # SM_CYMENU
        self._build_controls()
        self._apply_page(0)
        self.refresh_list()
        self._sync_controls()
        self._center()
        u32.SetTimer(self.hwnd, 1, 150, None)
        u32.SetTimer(self.hwnd, 2, 160, None)
        # 启动后 4 秒再做一次自动检查更新（只查一次，设置里可关闭）
        u32.SetTimer(self.hwnd, 3, 4000, None)
        ctypes.windll.shell32.DragAcceptFiles(self.hwnd, True)
        self.set_status("就绪。按 Alt 键或 F10 打开菜单，F1 打开帮助文档。")

    # ---------------- 窗口 ----------------
    def _build_window(self):
        hInst = win32gui.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hInst
        wc.lpszClassName = "MoxiangToolNativeGUI"
        wc.lpfnWndProc = self.wnd_proc
        wc.hbrBackground = win32con.COLOR_BTNFACE + 1
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error:
            pass
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_CONTROLPARENT, "MoxiangToolNativeGUI",
            "%s v%s" % (core.APP_NAME, core.APP_VERSION),
            win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
            100, 50, self.WIN_W, self.WIN_H, 0, 0, hInst, None)

    def _build_fonts(self):
        size = max(9, int(BASE_SIZE * self.font_scale))
        self.f_base = make_font(size)
        self.f_big = make_font(size + 2, True)
        self.f_small = make_font(max(9, size - 1))
        self.f_log = make_font(max(9, size - 1))

    def _apply_font_all(self):
        self._build_fonts()
        for cid, h in self.hwnds.items():
            try:
                f = self.f_log if cid == ID["log"] else (
                    self.f_big if cid in (ID["go"], ID["pause"],
                                          ID["resume"], ID["stop"]) else self.f_base)
                win32gui.SendMessage(h, win32con.WM_SETFONT, int(f), 1)
            except Exception:
                pass
        self.manager.settings["font_scale"] = self.font_scale
        mq.save_settings(self.manager.settings)

    # ---------------- 控件辅助 ----------------
    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0,
             font=None, tabstop=True, page=None):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, x, y + self._menuh, w, h,
            self.hwnd, cid, win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT,
                                 int(font or self.f_base), 1)
        except Exception:
            pass
        if page is not None:
            self.pages[page].append(hwnd)
            if page != self._cur_page:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        return hwnd

    def _label(self, text, x, y, w, h=22, page=None, cid=None):
        return self._ctl("Static", text, x, y, w, h, cid or _auto_id(),
                         win32con.SS_LEFT, font=self.f_small,
                         tabstop=False, page=page)

    def _button(self, text, x, y, w, cid, page=None, h=32, big=False):
        return self._ctl("Button", text, x, y, w, h, cid,
                         win32con.BS_PUSHBUTTON,
                         font=self.f_big if big else self.f_base, page=page)

    def _checkbox(self, text, x, y, w, cid, page=None, checked=False):
        h = self._ctl("Button", text, x, y, w, 24, cid,
                      win32con.BS_AUTOCHECKBOX, page=page)
        win32gui.SendMessage(h, BM_SETCHECK, 1 if checked else 0, 0)
        return h

    def _combo(self, items, x, y, w, cid, page=None, selected=0, h=180):
        c = self._ctl("ComboBox", "", x, y, w, h, cid,
                      win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL,
                      page=page)
        for it in items:
            win32gui.SendMessage(c, CB_ADDSTRING, 0, it)
        win32gui.SendMessage(c, CB_SETCURSEL, selected, 0)
        return c

    def is_checked(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1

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
        """微软动态注解：通过 IAccPropServices 暴露 MSAA 帮助文本等属性。"""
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

    def set_acc(self, cid, name=None, help_text=None, shortcut=None):
        hwnd = self.hwnds[cid]
        self._annotate(hwnd, name, help_text, shortcut)
        for key, val in (("AccName", name), ("AccHelp", help_text),
                         ("AccKeyboardShortcut", shortcut)):
            if val:
                buf = ctypes.create_unicode_buffer(str(val))
                self._acc_bufs.append(buf)
                u32.SetPropW(hwnd, key, ctypes.cast(buf, ctypes.c_void_p))
        # 标准 tooltip：UI Automation 的 HelpText 属性由此提供，读屏软件可读取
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

    def uia_notify(self, text, msaa=True):
        """标准 UI Automation 通知事件；读屏软件据此播报状态变化。

        msaa=False 时不再额外发 MSAA 名称变化事件，避免同一次状态更新
        既走 UIA 通知又走 MSAA 事件，导致读屏把同一句话播报两遍。
        """
        try:
            uia = ctypes.windll.uiautomationcore
            uia.UiaHostProviderFromHwnd.argtypes = [wintypes.HWND,
                                                    ctypes.POINTER(ctypes.c_void_p)]
            uia.UiaHostProviderFromHwnd.restype = ctypes.c_long
            p = ctypes.c_void_p()
            if uia.UiaHostProviderFromHwnd(self.hwnd, ctypes.byref(p)) == 0 and p.value:
                uia.UiaRaiseNotificationEvent.argtypes = [
                    ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                    wintypes.LPCWSTR, wintypes.LPCWSTR]
                # NotificationKind_ActionCompleted=2, Processing_All=2
                uia.UiaRaiseNotificationEvent(p, 2, 2, str(text), "")
        except Exception:
            pass
        # 单独调用（如进度播报）仍需要 MSAA 事件兜底；
        # set_status 调用时会传 msaa=False，避免重复朗读。
        if msaa:
            notify_a11y(self.hwnds[ID["status"]], EVENT_OBJECT_NAMECHANGE)

    # ---------------- 选项卡 ----------------
    def _build_tab(self):
        t = self._ctl("SysTabControl32", "", 12, 8, 1000, 790, ID["tab"])
        for i, name in enumerate(PAGE_NAMES):
            buf = ctypes.create_unicode_buffer(name)
            self._tab_text_bufs.append(buf)
            item = TCITEMW()
            item.mask = TCIF_TEXT
            item.pszText = ctypes.cast(buf, wintypes.LPWSTR)
            item.cchTextMax = len(name) + 1
            u32.SendMessageW(t, TCM_INSERTITEMW, i,
                             ctypes.cast(ctypes.pointer(item), ctypes.c_void_p).value)
        self.set_acc(ID["tab"], name="功能选项卡",
                     help_text="焦点在此处时左右光标可连续切换标签；"
                               "Ctrl+Tab 或 Ctrl+Shift+Tab 也可切换，或在视图菜单中选择")

    def _apply_page(self, idx, keep_tab_focus=None):
        """切换选项卡。

        keep_tab_focus 为 None 时自动判断：若焦点正在选项卡标题上（用户用
        左右光标连续浏览标签），切页后保持焦点在选项卡上，这样左右键可以继续
        切换标签，不会被页面里的编辑框抢走；否则把焦点落到页面首个控件。
        """
        if idx == self._cur_page or idx >= len(self.pages):
            return
        tab = self.hwnds[ID["tab"]]
        if keep_tab_focus is None:
            keep_tab_focus = (win32gui.GetFocus() == tab)
        self._cur_page = idx
        for i, handles in enumerate(self.pages):
            for h in handles:
                on = (i == idx)
                win32gui.ShowWindow(h, win32con.SW_SHOW if on else win32con.SW_HIDE)
                notify_a11y(h, EVENT_OBJECT_SHOW if on else EVENT_OBJECT_HIDE)
        u32.SendMessageW(tab, TCM_SETCURSEL, idx, 0)
        notify_a11y(tab, EVENT_OBJECT_SELECTION)
        if keep_tab_focus:
            # 焦点本来就在选项卡标题上，保持不动，允许左右键连续切换标签。
            self._focus(ID["tab"])
            return
        if idx == 0:
            self._focus(ID["queue"])
        elif idx == 1:
            self._focus(ID["log"])

    # ---------------- 控件布局 ----------------
    def _build_controls(self):
        I = ID
        self._build_tab()

        # ===== 第 0 页：任务队列 =====
        P = 0
        self._label("任务队列：", 24, 38, 160, page=P)
        lb = self._ctl("ListBox", "", 24, 60, 980, 230, I["queue"],
                       win32con.LBS_NOTIFY | win32con.LBS_HASSTRINGS |
                       win32con.LBS_EXTENDEDSEL | win32con.WS_VSCROLL |
                       win32con.WS_HSCROLL | win32con.WS_BORDER,
                       win32con.WS_EX_CLIENTEDGE, page=P)
        self.set_acc(I["queue"], name="任务队列",
                     help_text="任务列表。上下方向键浏览，Shift 连选，Ctrl 点选，Ctrl+A 全选，Delete 移除。",
                     shortcut="Ctrl+V 粘贴，Ctrl+A 全选，Delete 移除")

        self._button("添加文件…", 24, 300, 140, I["add_files"], P)
        self._button("添加文件夹…", 172, 300, 140, I["add_folder"], P)
        # 输出目录与「浏览」按钮直接在转换页：选好文件后按 Tab 即到当前
        # 输出目录，再按 Tab 到浏览按钮，可像常规转换工具那样改换文件夹。
        self._label("输出目录：", 324, 306, 90, page=P)
        self._ctl("Edit", self.manager.settings.get("out_dir", str(mq.DEFAULT_OUT_DIR)),
                  414, 296, 380, 26, I["out"], win32con.ES_AUTOHSCROLL,
                  win32con.WS_EX_CLIENTEDGE, page=P)
        self._button("浏览…", 804, 295, 140, I["pickout"], P, h=30)
        self.set_acc(I["add_files"], help_text="打开多选文件对话框，添加为独立任务", shortcut="Ctrl+O")
        self.set_acc(I["add_folder"], help_text="选择文件夹，将其中的电子书加入队列")
        self.set_acc(I["out"], name="输出目录",
                     help_text="转换结果写入此目录；可直接键入路径，或按 Tab 后选择浏览按钮")
        self.set_acc(I["pickout"], name="浏览输出目录",
                     help_text="打开文件夹选择窗口，更换输出目录")

        self._button("移除选中项", 24, 340, 140, I["remove"], P)
        self._button("清空队列", 172, 340, 120, I["clear"], P)
        self._label("输出格式：", 320, 344, 90, page=P)
        _def_fmt = self.manager.settings.get("format", "txt")
        self._combo(FORMAT_ITEMS, 414, 336, 180, I["fmt"], P,
                    FORMAT_KEYS.index(_def_fmt) if _def_fmt in FORMAT_KEYS else 0)
        self.set_acc(I["remove"], help_text="移除任务列表中选中的任务", shortcut="Delete")
        self.set_acc(I["clear"], help_text="清空全部任务")
        self.set_acc(I["fmt"], name="输出格式",
                     help_text="共 %d 种输出格式，用上下方向键切换；" % len(FORMAT_KEYS) +
                               "切换后自动应用到整条队列")

        y = 380
        self._button("开始转换", 24, y, 130, I["go"], P, h=34, big=True)
        self._button("暂停", 162, y, 100, I["pause"], P, h=34, big=True)
        self._button("继续", 270, y, 100, I["resume"], P, h=34, big=True)
        self._button("停止", 378, y, 100, I["stop"], P, h=34, big=True)
        self._button("取消", 486, y, 100, I["cancel"], P, h=34, big=True)
        self._button("重试失败项", 594, y, 140, I["retry"], P, h=34)
        for cid, htxt in ((I["go"], "按当前输出格式开始执行队列中的任务", ),
                          (I["pause"], "暂停当前任务"),
                          (I["resume"], "继续当前任务"),
                          (I["stop"], "停止当前任务并取消尚未开始的任务"),
                          (I["cancel"], "仅取消尚未开始的任务，当前任务继续执行"),
                          (I["retry"], "仅重新执行失败的任务")):
            self.set_acc(cid, help_text=htxt)

        self._ctl("msctls_progress32", "", 24, 426, 800, 20, I["progress"],
                  ex=win32con.WS_EX_CLIENTEDGE, tabstop=False, page=P)
        try:
            import commctrl as _cc
            u32.SendMessageW(self.hwnds[I["progress"]], _cc.PBM_SETRANGE32, 0, 100)
        except Exception:
            pass
        self._label("0%", 834, 426, 80, page=P, cid=I["pct"])
        self._label("总计 -- 页｜已用 --:--｜剩余 --:--", 24, 452, 980,
                    page=P, cid=I["detail"])
        # 进度条、百分比、详情行原本没有任何无障碍注解，读屏既读不到
        # 进度条角色，也读不到更新的百分比；补上与阅读器一致的说明。
        self.set_acc(I["progress"], name="转换进度",
                     help_text="进度条：显示当前任务处理进度百分比。")
        self.set_acc(I["pct"], name="进度百分比",
                     help_text="只读文本：显示当前完成百分比。")
        self.set_acc(I["detail"], name="任务详情",
                     help_text="只读文本：显示总页数、已用时间与剩余时间。")
        # 状态提示改为不可聚焦的 Static：只读文本本就不该占用 Tab 焦点，
        # 否则 Tab 遍历很容易停在这里，读屏用户要离开窗口再回来才能继续操作。
        self._ctl("Static", "", 24, 480, 980, 62, I["status"],
                  win32con.SS_LEFT, win32con.WS_EX_CLIENTEDGE,
                  font=self.f_small, tabstop=False, page=P)
        self.set_acc(I["status"], name="状态提示",
                     help_text="只读状态栏，显示当前操作与执行结果；不占用 Tab 焦点")

        # ===== 第 1 页：转换日志 =====
        # 原「设置」选项卡已取消：输出目录/浏览按钮放进任务页，其余设置项
        # （默认格式、性能档、语音播报、子文件夹）走「设置 → 选项…」对话框；
        # 字号仍在「视图」菜单调整。
        P = 1
        self._ctl("Edit", "", 24, 60, 980, 500, I["log"],
                  win32con.ES_MULTILINE | win32con.ES_READONLY |
                  win32con.ES_AUTOVSCROLL | win32con.WS_VSCROLL |
                  win32con.ES_AUTOHSCROLL | win32con.WS_HSCROLL,
                  win32con.WS_EX_CLIENTEDGE, font=self.f_log, page=P)
        self._button("清空日志", 24, 572, 140, I["clearlog"], P)
        self.set_acc(I["log"], name="转换日志",
                     help_text="只读日志，使用方向键与翻页键浏览")
        self.set_acc(I["clearlog"], help_text="清空转换日志")

    def _worker_labels(self):
        maxth = max(2, core.HW["threads"])
        labels = ["自动（推荐）"] + [f"{k} 线程" for k in sorted({4, 8, maxth})
                                   if 2 <= k <= maxth]
        if core.HW["max_workers"] > 1:
            labels.append("多进程（内存足）")
        return labels

    def _center(self):
        try:
            sw = win32gui.GetSystemMetrics(0)
            sh = win32gui.GetSystemMetrics(1)
            win32gui.MoveWindow(self.hwnd, max(0, (sw - self.WIN_W) // 2),
                                max(0, (sh - self.WIN_H) // 2),
                                self.WIN_W, self.WIN_H, True)
        except Exception:
            pass
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
        except Exception:
            pass

    # ---------------- 标准菜单栏 ----------------
    def _refresh_menus(self):
        if self.hmenu:
            try:
                win32gui.SetMenu(self.hwnd, 0)
                win32gui.DestroyMenu(self.hmenu)
            except Exception:
                pass
            self.hmenu = None

        def pop():
            return win32gui.CreatePopupMenu()

        def item(menu, mid, text, grayed=False, checked=False):
            flags = MF_STRING | (MF_GRAYED if grayed else 0) | (MF_CHECKED if checked else 0)
            win32gui.AppendMenu(menu, flags, mid, text)

        def sep(menu):
            win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")

        def submenu(parent, handle, text):
            win32gui.AppendMenu(parent, MF_POPUP, int(handle), text)

        # 菜单项可用性与队列状态保持一致，与按钮行行为相同；空闲时不再
        # 允许点「暂停/继续/停止/重试」并产生与状态不符的播报。
        st = self.manager.stats()
        has = self.manager.count() > 0
        running = self.executor.running
        paused = self.executor.paused
        pending = st.get("pending", 0) + st.get("encrypted", 0)
        failed = st.get("failed", 0)
        m = win32gui.CreateMenu()

        # 文件(&F)
        fm = pop()
        item(fm, MID["file_add"], "添加文件(&A)…\tCtrl+O")
        item(fm, MID["file_folder"], "添加文件夹(&D)…")
        item(fm, MID["file_paste"], "粘贴文件路径(&V)\tCtrl+V")
        sep(fm)
        item(fm, MID["file_exit"], "退出(&X)\tAlt+F4")
        submenu(m, fm, "文件(&F)")

        # 转换(&C)
        cm = pop()
        item(cm, MID["conv_files"], "转换文件(&F)…\tCtrl+1")
        item(cm, MID["conv_merge"], "TXT 文件合并(&M)…\tCtrl+3")
        submenu(m, cm, "转换(&C)")

        # 任务(&T)
        tm = pop()
        item(tm, MID["task_start"], "开始(&S)\tCtrl+S",
             grayed=running or pending == 0)
        item(tm, MID["task_pause"], "暂停(&P)",
             grayed=not running or paused)
        item(tm, MID["task_resume"], "继续(&R)",
             grayed=not running or not paused)
        item(tm, MID["task_stop"], "停止(&T)", grayed=not running)
        item(tm, MID["task_cancel"], "取消未开始任务(&C)",
             grayed=not running or pending == 0)
        sep(tm)
        item(tm, MID["task_retry"], "重试失败项(&E)",
             grayed=running or failed == 0)
        sep(tm)
        item(tm, MID["task_remove"], "移除选中项(&M)\tDelete", grayed=not has)
        item(tm, MID["task_clear"], "清空队列(&L)", grayed=not has)
        sep(tm)
        fmtm = pop()
        # 与「设置 → 默认输出格式」的子项加前缀区分，避免两个菜单里
        # 出现完全相同、却作用不同的三项，读屏和视觉都容易混淆。
        for i, label in enumerate(FORMAT_ITEMS):
            item(fmtm, MID["task_fmt_base"] + i,
                 "&%d 整队列设为 %s" % (i + 1, label))
        submenu(tm, fmtm, "整队列输出格式(&U)")
        item(tm, MID["task_fmt_sel"], "选中任务输出格式(&I)…")
        submenu(m, tm, "任务(&T)")

        # 视图(&V)
        vm = pop()
        item(vm, MID["view_queue"], "任务队列(&Q)")
        item(vm, MID["view_log"], "转换日志(&L)")
        sep(vm)
        item(vm, MID["view_fontup"], "增大字号(&I)")
        item(vm, MID["view_fontdown"], "减小字号(&D)")
        submenu(m, vm, "视图(&V)")

        # 设置(&S)：原「设置」选项卡已取消，集中到「选项…」对话框
        sm = pop()
        item(sm, MID["set_options"], "选项(&O)…")
        item(sm, MID["set_outdir"], "输出目录(&D)…")
        item(sm, MID["set_perf"], "性能档(&P)…")
        item(sm, MID["set_speech"], "语音播报(&V)",
             checked=self.manager.settings.get("speech", True))
        item(sm, MID["set_autoupdate"], "启动时自动检查更新(&U)",
             checked=self.manager.settings.get("auto_check_update", True))
        sep(sm)
        dfmt = pop()
        for i, label in enumerate(FORMAT_ITEMS):
            item(dfmt, MID["set_fmt_base"] + i,
                 "&%d 默认设为 %s" % (i + 1, label))
        submenu(sm, dfmt, "默认输出格式(&F)")
        submenu(m, sm, "设置(&S)")

        # 帮助(&H)
        hm = pop()
        item(hm, MID["help_doc"], "帮助文档(&D)…\tF1")
        item(hm, MID["help_keys"], "快捷键说明(&K)")
        item(hm, MID["help_intro"], "功能介绍与开源声明(&I)…")
        item(hm, MID["help_about"], "关于(&A)…")
        sep(hm)
        item(hm, MID["help_update"], "检查更新(&U)…")
        item(hm, MID["help_home"], "项目主页与下载(&G)…")
        submenu(m, hm, "帮助(&H)")

        win32gui.SetMenu(self.hwnd, m)
        win32gui.DrawMenuBar(self.hwnd)
        self.hmenu = m

    # ---------------- 窗口过程 ----------------
    def wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == win32con.WM_COMMAND:
                cid = win32api.LOWORD(wparam)
                code = win32api.HIWORD(wparam)
                if cid >= 5000:
                    self._on_menu(cid)
                else:
                    self._on_command(cid, code, lparam)
                return 0
            if msg == WM_NOTIFY:
                try:
                    nh = ctypes.cast(lparam, ctypes.POINTER(NMHDR)).contents
                    if int(nh.code) == (TCN_SELCHANGE & 0xFFFFFFFF):
                        cur = u32.SendMessageW(self.hwnds[ID["tab"]],
                                               TCM_GETCURSEL, 0, 0)
                        # 标签由左右键或鼠标选中：保持焦点在选项卡本身，
                        # 不把焦点塞进编辑框，否则左右键会变成文本光标移动。
                        self._apply_page(cur, keep_tab_focus=True)
                        self.set_status("当前选项卡：" + PAGE_NAMES[cur])
                        return 0
                except Exception:
                    pass
            if msg == WM_ENTERMENULOOP:
                # 菜单激活期间，方向键、回车、Esc 必须交给系统菜单管理器，
                # 不能让 IsDialogMessageW 当作对话框焦点导航消费掉。
                self._menu_active = True
                notify_a11y(hwnd, EVENT_OBJECT_STATECHANGE)
                return 0
            if msg == WM_EXITMENULOOP:
                self._menu_active = False
                notify_a11y(hwnd, EVENT_OBJECT_STATECHANGE)
                return 0
            if msg == WM_DROPFILES:
                self._on_dropfiles(wparam)
                return 0
            if msg == win32con.WM_TIMER:
                if wparam == 1:
                    self._poll()
                elif wparam == 2:
                    self._check_focus()
                elif wparam == 3:
                    u32.KillTimer(hwnd, 3)
                    self._auto_check_update()
                return 0
            if msg == WM_APP_UPDATE:
                self._show_update_prompt()
                return 0
            if msg == win32con.WM_SETTINGCHANGE:
                # 系统高对比度 / 字体缩放等设置变化：交由系统颜色与字体响应
                notify_a11y(hwnd, EVENT_OBJECT_STATECHANGE)
                return 0
            if msg == win32con.WM_DESTROY:
                # 保存队列等清理异常也不能挡住 WM_QUIT，否则进程残留后台
                try:
                    u32.KillTimer(hwnd, 1)
                    u32.KillTimer(hwnd, 2)
                    self._on_close()
                except Exception:
                    self._crash_log(traceback.format_exc())
                win32gui.PostQuitMessage(0)
                return 0
        except Exception:
            self._crash_log(traceback.format_exc())
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    @staticmethod
    def _crash_log(text):
        try:
            p = mq.WORKSPACE / "output" / "_tool_crash.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), text))
        except Exception:
            pass

    def _on_close(self):
        if self.executor.running:
            # 关闭程序只中断当前任务；未开始任务保留，下次启动继续恢复。
            self.executor.shutdown()
        with self.manager.lock:
            for t in self.manager.tasks:
                if t.status == "running":
                    t.status = "pending"
        self.manager.save()
        self.speech.shutdown()

    # ---------------- 控件命令 ----------------
    def _on_command(self, cid, code, lparam):
        I = ID
        buttons = {
            I["add_files"]: lambda: self.add_files(),
            I["add_folder"]: lambda: self.add_folder(),
            I["remove"]: lambda: self.remove_selected(),
            I["clear"]: lambda: self.clear_queue(),
            I["fmt_all"]: lambda: self.apply_format_all(),
            I["fmt_sel"]: lambda: self.apply_format_selected(),
            I["fmt_dlg"]: lambda: self.format_dialog(),
            I["go"]: lambda: self.start_queue(),
            I["pause"]: lambda: self.pause_queue(),
            I["resume"]: lambda: self.resume_queue(),
            I["stop"]: lambda: self.stop_queue(),
            I["cancel"]: lambda: self.cancel_pending(),
            I["retry"]: lambda: self.retry_failed(),
            I["pickout"]: lambda: self.pick_out(),
            I["clearlog"]: lambda: set_text(self.hwnds[I["log"]], ""),
        }
        if cid in buttons:
            if code in (win32con.BN_CLICKED, 0):
                buttons[cid]()
            return
        if cid == I["queue"] and code == LBN_SELCHANGE:
            self._announce_selected()
            return
        if cid == I["queue"] and code == LBN_DBLCLK:
            self.format_dialog()
            return
        if cid == I["out"] and code == win32con.EN_CHANGE:
            # 创建期也会同步派发 EN_CHANGE，此时 self.hwnds 尚未登记该控件
            h = lparam or self.hwnds.get(I["out"])
            if h:
                self.manager.set_out_dir(get_text(h))
            return
        if cid == I["fmt"] and code == win32con.CBN_SELCHANGE:
            # 下拉是输出格式的唯一入口：切换后自动应用到整条队列，
            # 无需单独的「应用」按钮。
            self.apply_format_all()
            return

    def _check_focus(self):
        """记录当前焦点控件，供切页/按钮隐藏时判断。

        不再把焦点名称写进状态栏、也不再发 NAMECHANGE：原生控件自身
        已由系统发送焦点事件并朗读（且有 set_acc 注解），这里重复通知
        会让读屏把同一控件读两遍；对编辑框还会把整条路径当名称念出来。
        """
        try:
            if win32gui.GetForegroundWindow() != self.hwnd:
                return
            f = win32gui.GetFocus()
            for k, h in self.hwnds.items():
                if h == f:
                    self._focus_cid = k
                    break
        except Exception:
            pass

    def _focus(self, cid):
        h = self.hwnds.get(cid)
        if h and win32gui.IsWindowEnabled(h) and win32gui.IsWindowVisible(h):
            try:
                win32gui.SetFocus(h)
                self._focus_cid = cid
            except Exception:
                pass

    # ---------------- 通用工具 ----------------
    def _combo_index(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], CB_GETCURSEL, 0, 0)

    def _combo_text(self, cid):
        h = self.hwnds[cid]
        i = self._combo_index(cid)
        if i < 0:
            return get_text(h)
        n = win32gui.SendMessage(h, CB_GETLBTEXTLEN, i, 0)
        buf = ctypes.create_unicode_buffer(n + 1)
        win32gui.SendMessage(h, CB_GETLBTEXT, i, buf)
        return buf.value

    def _combo_key(self, cid):
        i = self._combo_index(cid)
        return FORMAT_KEYS[i] if 0 <= i < len(FORMAT_KEYS) else "txt"

    def current_perf(self):
        # 性能档现在存于设置项（由「设置 → 选项…」维护），不再依赖控件。
        idx = int(self.manager.settings.get("perf", 0) or 0)
        labels = self._worker_labels()
        label = labels[idx] if 0 <= idx < len(labels) else (labels[0] if labels else "")
        if not label or label.startswith("自动"):
            return None, None
        if label.startswith("多进程"):
            return core.HW["max_workers"], 8
        m = re.search(r"(\d+)\s*线程", label)
        return None, (int(m.group(1)) if m else None)

    def set_status(self, text, announce=False):
        set_text(self.hwnds[ID["status"]], text)
        self._last_status_time = time.monotonic()
        if announce:
            # UIA 通知本身就会让读屏播报，不要再叠加 MSAA 事件，
            # 否则同一条状态提示会被朗读两到三遍。
            self.uia_notify(text, msaa=False)
        else:
            notify_a11y(self.hwnds[ID["status"]], EVENT_OBJECT_NAMECHANGE)

    def log_msg(self, msg):
        h = self.hwnds[ID["log"]]
        try:
            n = win32gui.SendMessage(h, win32con.WM_GETTEXTLENGTH, 0, 0)
            win32gui.SendMessage(h, win32con.EM_SETSEL, n, n)
            win32gui.SendMessage(h, win32con.EM_REPLACESEL, 1, str(msg) + "\r\n")
            win32gui.SendMessage(h, win32con.EM_SCROLLCARET, 0, 0)
            notify_a11y(h, EVENT_OBJECT_VALUECHANGE)
        except Exception:
            pass

    # ---------------- 任务列表 ----------------
    def refresh_list(self):
        h = self.hwnds[ID["queue"]]
        win32gui.SendMessage(h, LB_RESETCONTENT, 0, 0)
        for i, t in enumerate(self.manager.snapshot()):
            win32gui.SendMessage(h, LB_ADDSTRING, 0, t.label(i + 1))
        # 只发一次事件：以前同时发 VALUECHANGE 与 NAMECHANGE，读屏会
        # 把刷新后的列表重复朗读两遍。
        notify_a11y(h, EVENT_OBJECT_VALUECHANGE)

    def _selected_indices(self):
        h = self.hwnds[ID["queue"]]
        n = win32gui.SendMessage(h, LB_GETSELCOUNT, 0, 0)
        if n <= 0:
            return []
        arr = (ctypes.c_int * n)()
        got = u32.SendMessageW(h, LB_GETSELITEMS, n,
                               ctypes.cast(arr, ctypes.c_void_p).value)
        return [arr[i] for i in range(min(got, n))]

    def select_all(self):
        win32gui.SendMessage(self.hwnds[ID["queue"]], LB_SETSEL, 1, -1)
        self.set_status("已全选 %d 项任务。" % self.manager.count(), announce=True)

    def _announce_selected(self):
        h = self.hwnds[ID["queue"]]
        sel = win32gui.SendMessage(h, LB_GETCURSEL, 0, 0)
        if sel < 0:
            return
        n = win32gui.SendMessage(h, LB_GETTEXTLEN, sel, 0)
        buf = ctypes.create_unicode_buffer(n + 1)
        win32gui.SendMessage(h, LB_GETTEXT, sel, buf)
        set_text(self.hwnds[ID["status"]], "已选中：" + buf.value)
        notify_a11y(self.hwnds[ID["status"]], EVENT_OBJECT_NAMECHANGE)

    def _sync_controls(self):
        has = self.manager.count() > 0
        running = self.executor.running
        st = self.manager.stats()
        pending = st.get("pending", 0) + st.get("encrypted", 0)
        failed = st.get("failed", 0)
        # 队列中有待处理任务或正在执行时显示控制按钮；全部结束后隐藏，
        # 仅在存在失败项时保留「重试失败项」。
        active = bool(running or pending or st.get("running", 0))
        show = {ID["go"]: has and active, ID["pause"]: has and active,
                ID["resume"]: has and active, ID["stop"]: has and active,
                ID["cancel"]: has and active,
                ID["retry"]: has and failed > 0 and not running}
        for cid, on in show.items():
            h = self.hwnds[cid]
            was = win32gui.IsWindowVisible(h)
            win32gui.ShowWindow(h, win32con.SW_SHOW if on else win32con.SW_HIDE)
            if bool(was) != bool(on):
                notify_a11y(h, EVENT_OBJECT_SHOW if on else EVENT_OBJECT_HIDE)
                notify_a11y(h, EVENT_OBJECT_STATECHANGE)
        en = {ID["go"]: has and not running and pending > 0,
              ID["pause"]: running and not self.executor.paused,
              ID["resume"]: running and self.executor.paused,
              ID["stop"]: running,
              ID["cancel"]: running and pending > 0,
              ID["retry"]: not running and failed > 0}
        for cid, on in en.items():
            try:
                win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
                notify_a11y(self.hwnds[cid], EVENT_OBJECT_STATECHANGE)
            except Exception:
                pass
        # 菜单项的灰化状态与按钮行同步，避免菜单可执行但界面按钮不可执行。
        if not getattr(self, "_menu_active", False):
            self._refresh_menus()

    # ---------------- 添加任务 ----------------
    def add_files(self):
        paths = self._get_open_files("添加文件到任务队列")
        if paths:
            self._add(paths)

    def add_folder(self):
        path = self._get_folder("选择文件夹")
        if path:
            self._add([path])

    def paste_paths(self):
        paths = self._clipboard_paths()
        if not paths:
            self.set_status("剪贴板中没有文件路径。", announce=True)
            return
        self._add(paths)

    def _on_dropfiles(self, hdrop):
        shell32 = ctypes.windll.shell32
        try:
            shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                               wintypes.LPWSTR, wintypes.UINT]
            n = shell32.DragQueryFileW(ctypes.c_void_p(hdrop), 0xFFFFFFFF,
                                       None, 0)
            paths = []
            buf = ctypes.create_unicode_buffer(4096)
            for i in range(n):
                shell32.DragQueryFileW(ctypes.c_void_p(hdrop), i, buf, 4096)
                paths.append(buf.value)
            if paths:
                self._add(paths)
        finally:
            shell32.DragFinish(ctypes.c_void_p(hdrop))

    def _clipboard_paths(self):
        try:
            import win32clipboard
            win32clipboard.OpenClipboard(self.hwnd)
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                    data = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
                    return [str(p) for p in data] if data else []
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
        return []

    def _add(self, paths):
        mode = self.manager.batch_mode
        recursive = bool(self.manager.settings.get("recursive", True))
        if mode == "TXT 文件合并":
            folders = []
            for p in paths:
                pp = Path(str(p))
                folders.append(pp if pp.is_dir() else pp.parent)
            res = self.manager.add_paths(folders, fmt="txt", kind="merge")
        else:
            res = self.manager.add_paths(
                paths, fmt=self._combo_key(ID["fmt"]), kind="convert",
                recursive=recursive)
        self.refresh_list()
        self._sync_controls()
        parts = ["新增 %d 条任务" % len(res["added"])]
        if res["duplicate"]:
            parts.append("重复路径已略过 %d 条" % res["duplicate"])
        if res["unsupported"]:
            parts.append("不支持的格式 %d 条" % res["unsupported"])
        if res["encrypted"]:
            parts.append("需要密码 %d 条" % len(res["encrypted"]))
        msg = "；".join(parts) + "。当前队列共 %d 条。" % self.manager.count()
        self.set_status(msg, announce=True)
        self.log_msg("[队列] " + msg)
        if res["encrypted"]:
            names = "、".join(Path(t.source).name for t in res["encrypted"][:3])
            self.uia_notify("以下文件需要密码，已单独标记：" + names)
        if mode == "TXT 文件合并":
            self.manager.settings["recursive"] = recursive
            mq.save_settings(self.manager.settings)

    def remove_selected(self):
        idxs = self._selected_indices()
        if not idxs:
            self.set_status("请先选择任务。", announce=True)
            return
        self.manager.remove(idxs)
        self.refresh_list()
        self._sync_controls()
        self.set_status("已移除 %d 条任务。" % len(idxs), announce=True)

    def clear_queue(self):
        if self.executor.running:
            self.set_status("队列正在执行，请先停止。", announce=True)
            return
        self.manager.clear()
        self.refresh_list()
        self._sync_controls()
        self.set_status("队列已清空。", announce=True)

    def choose_mode(self, mode):
        if self.executor.running:
            self.set_status("队列正在执行，请先停止后再选择转换功能。", announce=True)
            return
        self.manager.set_batch_mode(mode)
        self._apply_page(0, keep_tab_focus=False)
        self.refresh_list()
        self._sync_controls()
        self._last_done_desc = ""
        if mode == "转换文件":
            self.set_status("已选择转换文件。任务列表为空，请添加文件；"
                            "加入一条生成一条任务，多条依次排队执行。", announce=True)
        else:
            self.set_status("已选择%s。任务列表为空，请添加文件夹或 TXT 文件。"
                            % mode, announce=True)
        self.log_msg("[功能] " + mode)

    # ---------------- 输出格式 ----------------
    def apply_format_all(self):
        fmt = self._combo_key(ID["fmt"])
        self.manager.set_all_format(fmt)
        self.refresh_list()
        self.set_status("整队列输出格式已设为 %s。" % dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    def apply_format_selected(self):
        idxs = self._selected_indices()
        if not idxs:
            # 与「移除」入口区分，读屏用户能听出是哪个操作没做成。
            self.set_status("请先选择要设置格式的任务。", announce=True)
            return
        fmt = self._combo_key(ID["fmt"])
        self.manager.set_format(idxs, fmt)
        self.refresh_list()
        self.set_status("已为 %d 条任务设置 %s 格式。" % (len(idxs), fmt.upper()),
                        announce=True)

    def format_dialog(self):
        idxs = self._selected_indices()
        if len(idxs) != 1:
            self.set_status("请选择一条任务。", announce=True)
            return
        t = self.manager.get(idxs[0])
        if not t:
            return
        fmt = FormatDialog(self, t.fmt).run()
        if fmt:
            self.manager.set_format([idxs[0]], fmt)
            self.refresh_list()
            self.set_status("任务 %d 输出格式已设为 %s。" % (idxs[0] + 1, fmt.upper()),
                            announce=True)

    def set_default_format(self, fmt):
        self.manager.settings["format"] = fmt
        mq.save_settings(self.manager.settings)
        # 任务页的「输出格式」下拉框同步；原设置页下拉框已取消。
        win32gui.SendMessage(self.hwnds[ID["fmt"]], CB_SETCURSEL,
                             FORMAT_KEYS.index(fmt), 0)
        self.set_status("默认输出格式：" + dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    def set_queue_format(self, fmt):
        win32gui.SendMessage(self.hwnds[ID["fmt"]], CB_SETCURSEL,
                             FORMAT_KEYS.index(fmt), 0)
        self.manager.set_all_format(fmt)
        self.refresh_list()
        self.set_status("整队列输出格式已设为 %s。" % dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    # ---------------- 队列控制 ----------------
    def start_queue(self, retry_only=False):
        if self.executor.running:
            return
        fmt = self._combo_key(ID["fmt"])
        if any(t.fmt != fmt for t in self.manager.tasks):
            self.manager.set_all_format(fmt)
            self.refresh_list()
        st = self.manager.stats()
        if not (st.get("pending", 0) + st.get("encrypted", 0)) and not retry_only:
            self.set_status("队列中没有待处理任务。", announce=True)
            return
        self._last_done_desc = ""
        set_text(self.hwnds[ID["pct"]], "0%")
        set_text(self.hwnds[ID["detail"]], "总计 -- 页｜已用 --:--｜剩余 --:--")
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
        except Exception:
            pass
        if self.executor.start(retry_only=retry_only):
            self.set_status("队列已开始执行。", announce=True)
            self.log_msg("[队列] 开始执行，共 %d 条任务。" % self.manager.count())
            self._sync_controls()

    def pause_queue(self):
        self.executor.pause()
        self.set_status("队列已暂停。", announce=True)
        self.log_msg("[状态] 队列已暂停")
        self._sync_controls()

    def resume_queue(self):
        self.executor.resume()
        self.set_status("队列已继续。", announce=True)
        self.log_msg("[状态] 队列已继续")
        self._sync_controls()

    def stop_queue(self):
        self.executor.stop()
        self.set_status("正在停止当前任务，尚未开始的任务已取消。", announce=True)
        self.log_msg("[状态] 已请求停止，未开始任务已取消")
        self._sync_controls()

    def cancel_pending(self):
        self.executor.cancel_pending()
        self.set_status("尚未开始的任务已取消，当前任务继续执行。", announce=True)
        self.log_msg("[状态] 已取消未开始任务")
        self._sync_controls()

    def retry_failed(self):
        if self.executor.running:
            return
        if not self.manager.stats().get("failed", 0):
            self.set_status("队列中没有失败任务。", announce=True)
            return
        self.log_msg("[队列] 重试失败任务")
        self.start_queue(retry_only=True)

    # ---------------- 选项对话框 ----------------
    def open_options(self, focus=None):
        s = self.manager.settings
        perf_labels = self._worker_labels()
        perf = int(s.get("perf", 0) or 0)
        fmt = s.get("format", "txt")
        dlg = OptionsDialog(
            self, FORMAT_ITEMS,
            FORMAT_KEYS.index(fmt) if fmt in FORMAT_KEYS else 0,
            perf_labels, perf if 0 <= perf < len(perf_labels) else 0,
            s.get("speech", True), s.get("recursive", True),
            focus=({"perf": OptionsDialog.CID_PERF,
                    "speech": OptionsDialog.CID_SPEECH,
                    "recursive": OptionsDialog.CID_RECURSIVE,
                    "fmt": OptionsDialog.CID_FMT}.get(focus)
                   if focus else None))
        res = dlg.run()
        if not res:
            return
        self.set_default_format(FORMAT_KEYS[max(0, min(len(FORMAT_KEYS) - 1,
                                                       res["fmt"]))])
        s["perf"] = max(0, min(len(perf_labels) - 1, res["perf"]))
        s["speech"] = bool(res["speech"])
        s["recursive"] = bool(res["recursive"])
        mq.save_settings(s)
        self.speech.set_enabled(s["speech"])
        self._refresh_menus()
        self.set_status("选项已保存。", announce=True)

    # ---------------- 文件与目录选择 ----------------
    def pick_out(self):
        path = self._get_folder("选择输出目录")
        if path:
            set_text(self.hwnds[ID["out"]], path)
            self.manager.set_out_dir(path)
            self.set_status("输出目录：" + path, announce=True)

    def _get_open_files(self, title):
        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND),
                        ("hInstance", wintypes.HINSTANCE), ("lpstrFilter", wintypes.LPCWSTR),
                        ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD),
                        ("nFilterIndex", wintypes.DWORD), ("lpstrFile", ctypes.c_void_p),
                        ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR),
                        ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
                        ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
                        ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD),
                        ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", wintypes.LPARAM),
                        ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR),
                        ("pvReserved", ctypes.c_void_p), ("dwReserved", wintypes.DWORD),
                        ("FlagsEx", wintypes.DWORD)]
        buf = ctypes.create_unicode_buffer(65536)
        filt = ("电子书\0" + ";".join("*" + e for e in core.INPUT_EXTS) + "\0"
                "所有文件\0*.*\0\0")
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filt
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = 65536
        ofn.lpstrTitle = title
        ofn.Flags = (OFN_ALLOWMULTISELECT | OFN_EXPLORER |
                     OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_HIDEREADONLY)
        if not ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return []
        # c_wchar_Array 没有 .raw 属性；用 string_at 读取整块缓冲区，
        # 并在双 NUL 结束符处截断，避免读到未初始化的残留内容。
        raw = ctypes.string_at(ctypes.cast(buf, ctypes.c_void_p),
                               65536 * ctypes.sizeof(ctypes.c_wchar))
        raw = raw.decode("utf-16-le", errors="ignore").split("\x00\x00", 1)[0]
        parts = [p for p in raw.split("\x00") if p]
        if len(parts) <= 1:
            return parts
        folder = parts[0]
        return [str(Path(folder) / p) for p in parts[1:]]

    def _get_folder(self, title):
        try:
            class BROWSEINFOW(ctypes.Structure):
                _fields_ = [("hwndOwner", wintypes.HWND), ("pidlRoot", ctypes.c_void_p),
                            ("pszDisplayName", wintypes.LPWSTR),
                            ("lpszTitle", wintypes.LPCWSTR),
                            ("ulFlags", wintypes.UINT), ("lpfn", ctypes.c_void_p),
                            ("lParam", wintypes.LPARAM), ("iImage", ctypes.c_int)]
            namebuf = ctypes.create_unicode_buffer(260)
            bi = BROWSEINFOW()
            bi.hwndOwner = self.hwnd
            bi.pszDisplayName = namebuf
            bi.lpszTitle = title
            bi.ulFlags = 0x00000040
            pidl = ctypes.windll.shell32.SHBrowseForFolderW(ctypes.byref(bi))
            if pidl:
                pathbuf = ctypes.create_unicode_buffer(4096)
                ctypes.windll.shell32.SHGetPathFromIDListW(pidl, pathbuf)
                ctypes.windll.ole32.CoTaskMemFree(pidl)
                return pathbuf.value or None
        except Exception:
            pass
        return None

    # ---------------- 视图 / 字号 ----------------
    def change_font(self, delta):
        self.font_scale = min(1.8, max(0.8, self.font_scale + 0.1 * delta))
        self._apply_font_all()
        self.set_status("界面字号：%d。" % max(9, int(BASE_SIZE * self.font_scale)),
                        announce=True)

    # ---------------- 帮助 ----------------
    def _doc_path(self, name):
        here = Path(__file__).resolve().parent
        for p in (here / name, here.parent / name,
                  here.parent / "installer" / name):
            if p.is_file():
                return p
        return None

    def _open_doc(self, name, title):
        p = self._doc_path(name)
        if not p:
            self.set_status("未找到文档：" + name, announce=True)
            win32gui.MessageBox(self.hwnd, "未找到文档：" + name, title,
                                win32con.MB_OK | win32con.MB_ICONWARNING)
            return
        try:
            text = p.read_text(encoding="utf-8-sig")
        except Exception:
            text = p.read_text(encoding="gb18030", errors="replace")
        TextDialog(self, title, text).run()
        self.set_status("已关闭文档：" + title)

    def show_help(self):
        self._open_doc("墨香电子书转换工坊_帮助文档.txt",
                       core.APP_NAME + " - 帮助文档")

    def show_keys(self):
        win32gui.MessageBox(self.hwnd, HELP_KEYS_TEXT,
                            core.APP_NAME + " - 快捷键说明",
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)
        self.set_status("快捷键说明窗口已打开")

    def show_intro(self):
        self._open_doc("墨香电子书转换工坊_功能介绍与开源声明.txt",
                       core.APP_NAME + " - 功能介绍与开源声明")

    def show_about(self):
        win32gui.MessageBox(self.hwnd, ABOUT_TEXT % (core.APP_NAME, core.APP_VERSION),
                            "关于 " + core.APP_NAME,
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)

    # ---------------- 菜单命令 ----------------
    def _on_menu(self, cid):
        M = MID
        if cid == M["file_add"]:
            self.add_files()
        elif cid == M["file_folder"]:
            self.add_folder()
        elif cid == M["file_paste"]:
            self.paste_paths()
        elif cid == M["file_exit"]:
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
        elif cid == M["conv_files"]:
            self.choose_mode("转换文件")
        elif cid == M["conv_merge"]:
            self.choose_mode("TXT 文件合并")
        elif cid == M["task_start"]:
            self.start_queue()
        elif cid == M["task_pause"]:
            self.pause_queue()
        elif cid == M["task_resume"]:
            self.resume_queue()
        elif cid == M["task_stop"]:
            self.stop_queue()
        elif cid == M["task_cancel"]:
            self.cancel_pending()
        elif cid == M["task_retry"]:
            self.retry_failed()
        elif cid == M["task_remove"]:
            self.remove_selected()
        elif cid == M["task_clear"]:
            self.clear_queue()
        elif M["task_fmt_base"] <= cid < M["task_fmt_base"] + len(FORMAT_KEYS):
            self.set_queue_format(FORMAT_KEYS[cid - M["task_fmt_base"]])
        elif cid == M["task_fmt_sel"]:
            self.format_dialog()
        elif cid == M["view_queue"]:
            self._apply_page(0, keep_tab_focus=False)
            self.set_status("当前选项卡：任务队列")
        elif cid == M["view_settings"]:
            self.open_options()
        elif cid == M["view_log"]:
            self._apply_page(1, keep_tab_focus=False)
            self.set_status("当前选项卡：转换日志")
        elif cid == M["view_fontup"]:
            self.change_font(1)
        elif cid == M["view_fontdown"]:
            self.change_font(-1)
        elif cid == M["set_options"]:
            self.open_options()
        elif cid == M["set_outdir"]:
            self._apply_page(0, keep_tab_focus=False)
            self._focus(ID["out"])
            self.set_status("输出目录：可直接在输入框中修改，或按 Tab 到浏览按钮选择文件夹。")
        elif cid == M["set_perf"]:
            self.open_options(focus="perf")
        elif cid == M["set_autoupdate"]:
            on = not self.manager.settings.get("auto_check_update", True)
            self.manager.settings["auto_check_update"] = on
            mq.save_settings(self.manager.settings)
            self._refresh_menus()
            self.set_status("启动时自动检查更新已开启。" if on else
                            "启动时自动检查更新已关闭。", announce=True)
        elif cid == M["set_speech"]:
            on = not self.manager.settings.get("speech", True)
            self.manager.settings["speech"] = on
            mq.save_settings(self.manager.settings)
            self.speech.set_enabled(on)
            self._refresh_menus()
            self.set_status("语音播报已启用。" if on else "语音播报已关闭。",
                            announce=True)
        elif M["set_fmt_base"] <= cid < M["set_fmt_base"] + len(FORMAT_KEYS):
            self.set_default_format(FORMAT_KEYS[cid - M["set_fmt_base"]])
        elif cid == M["help_doc"]:
            self.show_help()
        elif cid == M["help_keys"]:
            self.show_keys()
        elif cid == M["help_intro"]:
            self.show_intro()
        elif cid == M["help_about"]:
            self.show_about()
        elif cid == M["help_update"]:
            self.check_for_updates()
        elif cid == M["help_home"]:
            from moxiang_updater import REPO_URL, open_link
            open_link(REPO_URL)
            self.set_status("已在浏览器中打开项目主页。")

    def _auto_check_update(self):
        """启动时静默检查更新；有新版本才弹窗，失败不打扰用户。"""
        if not self.manager.settings.get("auto_check_update", True):
            return
        if getattr(self, "_update_prompted", False):
            return

        def work():
            hit = None
            try:
                import moxiang_updater as upd
                hit = upd.check_latest("converter", core.APP_VERSION)
            except Exception:
                hit = None
            if hit:
                self._update_hit = hit
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_UPDATE, 0, 0)
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _show_update_prompt(self):
        """自动检查确实发现新版本：弹更新窗口（含本版更新日志与下载/取消）。"""
        if getattr(self, "_update_prompted", False):
            return
        self._update_prompted = True
        hit = getattr(self, "_update_hit", None) or {}
        self.set_status("发现新版本 %s，正在打开更新窗口。" % (hit.get("latest") or ""),
                        announce=True)
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(self.hwnd, core.APP_NAME, "converter",
                                   core.APP_VERSION, auto=True)
        except Exception as e:
            self._crash_log("show_update_prompt: %s" % e)

    def check_for_updates(self):
        """帮助 → 检查更新：打开在线更新对话框。"""
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(
                self.hwnd, core.APP_NAME, "converter", core.APP_VERSION)
            self.set_status("检查更新已结束。")
        except Exception as e:
            win32gui.MessageBox(
                self.hwnd,
                "无法打开检查更新：%s\n\n可访问项目主页手动下载：\n%s"
                % (e, "https://github.com/hzj1770niu/moxiang-ebook-suite"),
                "检查更新", win32con.MB_OK | win32con.MB_ICONWARNING)

    # ---------------- 工作线程消息 ----------------
    def _emit(self, kind, **payload):
        self.q.put((kind, payload))

    def _request_conflict(self, task, targets, event, box):
        self._emit("conflict", task=task, targets=targets, event=event, box=box)

    def _poll(self):
        if self._busy_dialog:
            return
        while True:
            try:
                kind, p = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_msg(kind, p)
            except Exception:
                self._crash_log("[poll] " + traceback.format_exc())

    def _handle_msg(self, kind, p):
        if kind == "log":
            self.log_msg(p["text"])
        elif kind == "state":
            self.set_status(p["text"], announce=True)
        elif kind == "conflict":
            self._handle_conflict(p)
        elif kind == "task_begin":
            t, idx = p["task"], p["index"]
            name = Path(t.source).name
            # 每条任务都从 0% 重新走一遍，读屏能听出「这本开始了」。
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
            set_text(self.hwnds[ID["pct"]], "0%")
            self.set_status("正在处理任务 %d：%s" % (idx + 1, name), announce=True)
            self.log_msg("[开始] 任务 %d：%s ｜ %s" %
                         (idx + 1, name, t.fmt.upper()))
            self.refresh_list()
            self._sync_controls()
        elif kind == "progress":
            ratio = max(0.0, min(1.0, float(p.get("ratio") or 0)))
            pr = int(ratio * 100)
            # 标准进度条事件：读屏据此播报百分比或发出随进度升高的提示音。
            a11y.set_progress(self.hwnds[ID["progress"]], pr)
            set_text(self.hwnds[ID["pct"]], "%d%%" % pr)
            # 百分比文本变化也发标准事件；与播报同频节流，避免逐帧刷屏。
            if time.monotonic() - self._last_progress_say > 4.0:
                notify_a11y(self.hwnds[ID["pct"]], EVENT_OBJECT_NAMECHANGE)
            st = p.get("stats") or {}
            if st:
                set_text(self.hwnds[ID["detail"]],
                         "总计 %s 页｜已用 %s｜剩余 %s" %
                         (st.get("pages_total") or "--",
                          core.fmt_duration(st.get("elapsed")),
                          core.fmt_duration(st.get("remaining"))))
                notify_a11y(self.hwnds[ID["detail"]], EVENT_OBJECT_NAMECHANGE)
            now = time.monotonic()
            if now - self._last_progress_say > 4.0:
                self._last_progress_say = now
                self.uia_notify("进度 %d%%。%s" % (pr, p.get("msg", "")))
        elif kind == "task_done":
            self._handle_task_done(p)
        elif kind == "queue_done":
            self._handle_queue_done(p)

    def _handle_conflict(self, p):
        self._busy_dialog = True
        try:
            res = ConflictDialog(self, p["task"], p["targets"]).run()
            if res:
                p["box"].update(res)
            else:
                # 取消仅跳过本条，不能替用户决定整批冲突的处理方式。
                p["box"].update({"decision": "skip", "apply_all": False})
        finally:
            p["event"].set()
            self._busy_dialog = False
        self.log_msg("[冲突] 已选择处理方式：" +
                     {"skip": "跳过", "overwrite": "覆盖",
                      "rename": "重命名"}.get(p["box"].get("decision"), "跳过"))

    def _handle_task_done(self, p):
        t, idx = p["task"], p["index"]
        nxt, nxt_idx = p.get("next_task"), p.get("next_index", -1)
        self.refresh_list()
        # 当前任务跑满：读屏读到 100%，紧接着播报本任务结果。
        a11y.set_progress(self.hwnds[ID["progress"]], 100)
        set_text(self.hwnds[ID["pct"]], "100%")
        cur = "任务 %d 处理结果：%s，文件：%s" % (
            idx + 1, speech.result_text(t), Path(t.source).name)
        text = speech.compose_task_speech(idx, t, self.manager.count(),
                                          self._last_done_desc, nxt, nxt_idx)
        self._last_done_desc = cur
        self.speech.say(text)
        state = ("任务 %d 处理完毕：%s，结果：%s。输出位置：%s。" %
                 (idx + 1, Path(t.source).name, speech.result_text(t),
                  t.output or "无"))
        # 有读屏时 built-in 播报已静音，把完整三步信息交给 UIA 通知，
        # 保证读屏用户听到的内容与内置播报一致，且不会两个声音重叠。
        self.set_status(state, announce=not self.speech.external_reader)
        if self.speech.external_reader:
            self.uia_notify(text, msaa=False)
        self.log_msg("[结果] " + state)
        self._sync_controls()

    def _handle_queue_done(self, p):
        self.refresh_list()
        self._sync_controls()
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 100)
        except Exception:
            pass
        set_text(self.hwnds[ID["pct"]], "100%")
        msg = speech.compose_summary_speech(p["success"], p["failed"], p["out_dir"])
        if p.get("stopped"):
            msg = "队列已停止。" + msg
        self.speech.say(msg)
        self.set_status(msg, announce=True)
        self.log_msg("[汇总] " + msg)


def _handle_hotkey(app, msg):
    """Ctrl 组合键与列表专用键：在消息分派前拦截。"""
    if msg.message not in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
        return False
    ctrl = bool(win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
    shift = bool(win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000)
    key = msg.wParam
    focus = win32gui.GetFocus()
    on_list = (focus == app.hwnds[ID["queue"]])
    if ctrl:
        if key == win32con.VK_TAB:
            # Ctrl+Tab / Ctrl+Shift+Tab 循环切换选项卡；切页后把焦点送入
            # 页面主控件，便于读屏用户直接用方向键操作。
            delta = -1 if shift else 1
            idx = (app._cur_page + delta) % len(PAGE_NAMES)
            app._apply_page(idx, keep_tab_focus=False)
            app.set_status("当前选项卡：" + PAGE_NAMES[idx], announce=True)
            return True
        if key == ord("O"):
            app.add_files()
            return True
        if key == ord("S") and not win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000:
            app.start_queue()
            return True
        if key == ord("V") and on_list:
            app.paste_paths()
            return True
        if key == ord("A") and on_list:
            app.select_all()
            return True
        if key in MODE_KEYS and on_list:
            # 切换模式会清空队列。焦点在编辑框时误触会把任务全清掉，
            # 因此与 Ctrl+V / Ctrl+A 一样限定只在任务列表有焦点时生效。
            app.choose_mode(MODE_KEYS[key])
            return True
    if key == win32con.VK_DELETE and on_list and not ctrl:
        app.remove_selected()
        return True
    return False


def _check_os_support():
    """最低 Windows 10 1809（内部版本 17763）。低于此版本中文提示后退出。

    启动器 moxiang_gui_launcher.vbs 已在前一步拦截；这里兜住直接运行脚本、
    旧快捷方式指向 pythonw 的情况，避免出现系统级 DLL 缺失错误。
    """
    try:
        v = sys.getwindowsversion()
        major, minor, build = int(v.major), int(v.minor), int(v.build)
    except Exception:
        return True
    if major > 10 or (major == 10 and build >= 17763):
        return True
    try:
        ctypes.windll.user32.MessageBoxW(
            None,
            "本程序最低需要 Windows 10 1809（内部版本 17763）或更高版本。\n\n"
            "当前系统版本：%d.%d（内部版本 %d）。\n\n"
            "Windows 7、Windows 8、Windows 8.1 以及 Windows 10 的早期版本\n"
            "缺少本程序运行所需的系统组件，无法启动。\n\n"
            "请升级到 Windows 10 1809 或 Windows 11 后再打开本程序。"
            % (major, minor, build),
            "墨香电子书转换工坊 - 系统版本不支持",
            0x00000000 | 0x00000030)
    except Exception:
        pass
    return False


def main():
    if not _check_os_support():
        return
    app = NativeApp()
    # 资源管理器右键「通过电子书阅读器转换」会把文件路径作为命令行参数传入，
    # 启动时直接加入任务队列，无需用户再手动添加。
    incoming = [a for a in sys.argv[1:]
                if a and os.path.isfile(a) and Path(a).suffix.lower() in core.INPUT_EXTS]
    if incoming:
        app._add(incoming)
    user32 = ctypes.windll.user32
    msg = MSGSTRUCT()
    while True:
        r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if r in (0, -1):
            break
        # Alt+F4 是系统级关闭快捷键，必须在菜单模式判断之前处理：菜单模式
        # 的嵌套消息循环会吞掉 F4。显式投递 WM_CLOSE 走与「文件 → 退出」
        # 相同的清理路径（保存队列、取消未开始任务、释放资源）。
        if (msg.message == win32con.WM_SYSKEYDOWN
                and msg.wParam == win32con.VK_F4
                and (win32api.GetKeyState(win32con.VK_MENU) & 0x8000)):
            win32gui.PostMessage(app.hwnd, win32con.WM_CLOSE, 0, 0)
            continue
        # 菜单模式：跳过对话框管理器，由系统菜单处理方向键、回车与 Esc。
        # 除窗口过程记录的标志外，再按系统线程状态判定，避免标志残留或漏收。
        if app._menu_active or in_menu_mode(app.hwnd):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
            continue
        # Alt / F10 交给系统默认窗口过程：DefWindowProc 自行激活标准菜单栏
        # 并维护 Alt 键状态，Alt+F4 才能由系统生成 SC_CLOSE 正常退出。
        # 跳过 IsDialogMessageW（会消费该消息），不再手动注入 SC_KEYMENU。
        if ((msg.message == win32con.WM_SYSKEYDOWN
             and msg.wParam == win32con.VK_MENU)
                or (msg.message == win32con.WM_KEYDOWN
                    and msg.wParam == win32con.VK_F10)):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
            continue
        if (msg.message == win32con.WM_KEYDOWN
                and msg.wParam == win32con.VK_F1):
            win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND, MID["help_doc"], 0)
            continue
        if _handle_hotkey(app, msg):
            continue
        if not user32.IsDialogMessageW(app.hwnd, ctypes.byref(msg)):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        NativeApp._crash_log("[main] " + traceback.format_exc())
