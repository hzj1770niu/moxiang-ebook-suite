# -*- coding: utf-8 -*-
"""原生界面共享小工具（消除跨对话框的重复实现）。

以下代码原先在 moxiang_gui_dialogs / moxiang_live_ui / moxiang_reader_phone
里逐字重复多份。逻辑保持原样，只把 self / u32 改为参数，以后只需维护一处。
"""
import sys
import win32gui
import ctypes
import win32con
from ctypes import wintypes

import moxiang_diag as _diag
_user32 = ctypes.windll.user32
OBJID_CLIENT = 0xFFFFFFFC
_notify = ctypes.windll.user32.NotifyWinEvent
_notify.argtypes = [wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long]


def release_qr_bmp(win, u32):
    """释放二维码按钮上的位图句柄（原各对话框 _release_qr_bmp 方法体）。"""
    try:
        if getattr(win, "_qr_bmp", 0):
            old = u32.SendMessageW(win.hwnds[win.CID_QR], 0x00F7, 0,
                                   ctypes.c_void_p(0))
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
            win._qr_bmp = 0
    except Exception as _e:
        _diag.swallow(_e, "moxiang_ui_common.release_qr_bmp")


def copy_text_to_clipboard(text):
    """把文本放进剪贴板；异常原样抛给调用方决定提示方式。"""
    import win32clipboard
    win32clipboard.OpenClipboard(None)
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


def active_dialog(active_list):
    """返回当前仍有效的顶层模态对话框；顺手清掉已失效的句柄。

    原实现逐字重复在 moxiang_donate / moxiang_updater；状态列表由调用方传入，
    各模块仍维护自己的 _ACTIVE，互不影响。
    """
    for d in list(active_list):
        try:
            if win32gui.IsWindow(d.hwnd):
                return d
        except Exception:
            pass
        try:
            active_list.remove(d)
        except Exception:
            pass
    return None


def next_auto_id(counter):
    """自增控件 ID 计数器；计数器由各模块自己持有（起始值不同）。"""
    counter[0] += 1
    return counter[0]


def check_os_support():
    """最低 Windows 10 1809（内部版本 17763）；低于此版本中文提示后退出。"""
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
            "电子书阅读器 - 系统版本不支持",
            0x00000000 | 0x00000030)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_ui_common.check_os_support")
    return False


def setup_dialog_msg_prototypes(u):
    """设置模态消息循环用到的 user32 函数原型（原两处逐字重复）。"""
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


def is_multiline_edit(hwnd):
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


def drain_dialog_quit_messages(msg_struct, quit_msg, tag):
    """清掉线程队列里残留的退出消息（原两处 run() 中逐字重复）。

    quit_msg / msg_struct 由调用方传入：两个对话框的 WM_APP_QUIT 取值不同，
    不能写死；tag 沿用原诊断标记，保持可观测性输出不变。
    """
    try:
        _pu = ctypes.windll.user32
        _pu.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                     wintypes.UINT, wintypes.UINT,
                                     wintypes.UINT]
        _m = msg_struct()
        while _pu.PeekMessageW(ctypes.byref(_m), None,
                               quit_msg, quit_msg, 1):
            pass
    except Exception as _e:
        _diag.swallow(_e, tag)


_TOOLTIPS_CLASS = "tooltips_class32"
TTS_ALWAYSTIP = 0x01
TTS_NOPREFIX = 0x02
TTM_ACTIVATE = 0x0401
TTM_SETMAXTIPWIDTH = 0x0418


def ensure_tooltip(win, u32):
    """创建并激活 tooltip 控件（原两处 _ensure_tip 方法体，逐字未改）。"""
    if win.hwnd_tip:
        return win.hwnd_tip
    try:
        h = win32gui.CreateWindowEx(
            0, _TOOLTIPS_CLASS, "",
            win32con.WS_POPUP | TTS_ALWAYSTIP | TTS_NOPREFIX,
            0, 0, 0, 0, win.hwnd, 0,
            win32gui.GetModuleHandle(None), None)
        if h:
            u32.SendMessageW(h, TTM_ACTIVATE, 1, 0)
            u32.SendMessageW(h, TTM_SETMAXTIPWIDTH, 0, 320)
        win.hwnd_tip = h
    except Exception:
        win.hwnd_tip = 0
    return win.hwnd_tip


def refresh_upload_stat(win, force, notify_a11y):
    """刷新上传服务状态文本（原两处 _refresh_stat 方法体，逐字未改，仅 self→win）。"""
    if win._hidden:
        return
    s = dict(getattr(win.svc, "_uploads", {}))
    text = ("接收服务：%s\r\n"
            "访问地址：%s\r\n"
            "已上传文件：%d 个\r\n"
            "保存文件夹：%s\r\n"
            "结果文件夹：%s\r\n"
            "端口：%d" % (
                "已开启" if win.svc.running else "已停止",
                win._display_url() or "（未开启）",
                len(s), win.folder,
                getattr(win.svc, "results", ""), win.svc.port))
    if force or text != win._last_stat:
        win._last_stat = text
        win.set_text(win.CID_STAT, text)
        notify_a11y(win.hwnds[win.CID_STAT], 0x800C)


def add_tooltip(win, hwnd, help_text, u32, toolinfo_cls, ttf_idishwnd,
                ttf_subclass, ttm_addtoolw, tag):
    """注册标准 tooltip 帮助文本（原两处 _annotate 尾部，逻辑逐字未改）。"""
    if help_text and win._ensure_tip():
        try:
            buf = ctypes.create_unicode_buffer(str(help_text))
            win._acc_bufs.append(buf)
            ti = toolinfo_cls()
            ti.cbSize = ctypes.sizeof(toolinfo_cls)
            ti.uFlags = ttf_idishwnd | ttf_subclass
            ti.hwnd = win.hwnd
            ti.uId = hwnd
            ti.lpszText = ctypes.cast(buf, wintypes.LPWSTR)
            u32.SendMessageW(win.hwnd_tip, ttm_addtoolw, 0,
                             ctypes.cast(ctypes.pointer(ti),
                                         ctypes.c_void_p).value)
        except Exception as _e:
            _diag.swallow(_e, tag)


def notify_a11y(hwnd, event, tag):
    """两入口共用的 NotifyWinEvent 通知（诊断标记由调用方传，行为不变）。"""
    try:
        _notify(event, hwnd, OBJID_CLIENT, 0)
    except Exception as _e:
        _diag.swallow(_e, tag)


def set_text(hwnd, text, tag=None):
    """两入口共用的 WM_SETTEXT；tag=None 时异常原样抛出（阅读窗口语义），
    传 tag 时记录并吞掉异常（转换窗口语义）。"""
    if tag is None:
        win32gui.SendMessage(hwnd, win32con.WM_SETTEXT, 0, str(text))
        return
    try:
        win32gui.SendMessage(hwnd, win32con.WM_SETTEXT, 0, str(text))
    except Exception as _e:
        _diag.swallow(_e, tag)


def get_text(hwnd, mode, tag=None):
    """两入口共用的控件取字；mode 选择原有两套逐字等价实现。

    mode="reader"：无异常保护、缓冲 n+2、lParam 用 c_void_p.value（阅读窗口）；
    mode="native"：异常保护、缓冲 n+1、lParam 用 addressof、n>0 才读，
                   异常或空结果回退 GetWindowText（转换窗口）。
    """
    if mode == "reader":
        n = _user32.SendMessageW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
        buf = ctypes.create_unicode_buffer(n + 2)
        _user32.SendMessageW(hwnd, win32con.WM_GETTEXT, n + 2,
                             ctypes.cast(buf, ctypes.c_void_p).value)
        return buf.value
    try:
        n = int(_user32.SendMessageW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0))
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            _user32.SendMessageW(hwnd, win32con.WM_GETTEXT, n + 1,
                                 ctypes.addressof(buf))
            return buf.value
    except Exception as _e:
        _diag.swallow(_e, tag)
    try:
        return win32gui.GetWindowText(hwnd)
    except Exception:
        return ""
