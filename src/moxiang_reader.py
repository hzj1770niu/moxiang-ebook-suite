# -*- coding: utf-8 -*-
# 维护索引：模块分层、依赖方向与长函数地图见 github/repo/docs/代码结构说明.md
"""墨香电子书（独立应用）- Windows 原生控件 + 完全原生无障碍

- 阅读区使用 RichEdit50W（msftedit.dll）只读富文本控件：
  · Windows 原生 MSAA/UIA 无障碍树，任何读屏（NVDA/争渡/讲述人/阳光/JAWS）
    均可朗读正文、移动光标、选中文本、对象导航与像素浏览。
  · 原生支持键盘：方向键/PageUp/PageDown/Home/End/Ctrl+Home/Ctrl+End，
    Ctrl+A 全选，Ctrl+F 查找（RichEdit 宿主消息循环支持）。
  · 图片以 RTF \\pict 内联，保留在原文位置。
- 标准 Windows 菜单栏：按 Alt 或 F10 激活，文件/视图/书签/书库/设置/帮助，
  菜单项带 & 助记符与快捷键提示，读屏可直接逐项朗读。
- 设置使用原生 SysTabControl32 选项卡对话框；书签、书库、收藏夹用原生
  扩展多选 ListBox：Shift+方向键连选、Ctrl+A 全选、Shift+F10 / 右键菜单
  可对选中项打开、删除、复制路径。
- 工具栏、状态栏全部为原生控件，Tab 焦点导航由系统对话框管理器处理。
- 本应用与转换器完全独立：仅通过 moxiang_reader_core 复用已验证的解析方案。
- 用途定位：为了能自己在电脑上直接阅读自己现有的各种电子书，不改动原文件。
  与「墨香电子书转换工坊」不同——转换工具面向批量格式转换；本应用只负责在电脑上读。
  如需另存，可用「文件 → 导出为」：支持 TXT/EPUB/PDF/MOBI/AZW3 等全部格式。
  TXT 已识别内容先写出、未识别完的后续自动追加；其它格式识别完成后一次写出。
"""
import moxiang_diag as _diag
import moxiang_ui_common as _uic
import moxiang_reader_export as _rex
import moxiang_reader_speech_parts as _rsp
import moxiang_reader_ocr as _roc
import moxiang_reader_misc as _rmc
import moxiang_reader_document as _rdoc
import moxiang_reader_help as _rhl
import moxiang_reader_live as _rlv
import moxiang_reader_notes as _rno
import moxiang_reader_updater as _rup
import os
import re
import sys
import time
import json
import ctypes
import threading
import traceback
import subprocess
from pathlib import Path
from ctypes import wintypes

import win32gui
import win32con
import win32api

sys.path.insert(0, str(Path(__file__).parent))
import moxiang_core as core
import moxiang_reader_core as reader
import moxiang_reader_data as data
import moxiang_reader_ui as ui
import moxiang_reader_toc as reader_toc
import moxiang_reader_search as reader_search
import moxiang_reader_immersive as reader_immersive

# 列表控件通知码（部分 win32con 版本不导出，直接按 Win32 常量定义）
LBN_SELCHANGE = 1
LBN_DBLCLK = 2
import moxiang_tray as tray
import moxiang_blanknav as blanknav

# 2026-12-25 用户要求：两个主窗口标题简洁化；版本号只在「关于软件」与安装包属性可见。
READER_WINDOW_TITLE = "阅读窗口"

# pythonw 启动时 sys.stdout / sys.stderr 为 None。pywin32 的窗口过程回调
# 一旦抛出 Python 异常，会尝试写 sys.stderr，此时会在 C 层直接崩溃（进程静默退出）。
# 因此在这里兜底到日志文件 / 空设备，保证回调异常不会导致崩溃。
if sys.stdout is None or sys.stderr is None:
    _devnull = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = _devnull
    if sys.stderr is None:
        sys.stderr = _devnull

# comctl32 初始化
class _ICC(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("dwICC", ctypes.c_uint32)]
_icc = _ICC(); _icc.dwSize = ctypes.sizeof(_ICC); _icc.dwICC = 0xFFFF
ctypes.windll.comctl32.InitCommonControlsEx(ctypes.byref(_icc))

# RichEdit 类：优先 RichEdit50W（msftedit.dll）
try:
    ctypes.windll.LoadLibrary("msftedit.dll")
    RICHEDIT_CLASS = "RichEdit50W"
except Exception:
    RICHEDIT_CLASS = "RichEdit20W"

# 诊断日志：pythonw 下没有控制台，窗口过程里的 Python 异常写到这里留痕。
# faulthandler 只在 --debug 时启用：Windows 上 0x8001010d 常被系统/杀软
# 作为「首次机会异常」抛出（进程并不退出），常开会把日志刷成假的「致命异常」。
_fh = None
try:
    _fh = open(r"D:\墨香电子书转换工坊工作区\output\_reader_crash.log", "a",
               encoding="utf-8", buffering=1)
    _fh.write("\n===== 阅读器启动 %s =====\n" %
              __import__("time").strftime("%Y-%m-%d %H:%M:%S"))
    if "--debug" in sys.argv:
        import faulthandler
        faulthandler.enable(file=_fh, all_threads=True)
except Exception as _e:
    _diag.swallow(_e, "moxiang_reader.py:82")

def _log_exception(tag):
    """把窗口过程里的 Python 异常写进诊断日志（pythonw 下没有控制台）。"""
    try:
        _fh.write("[%s] %s\n" % (tag, traceback.format_exc()))
        _fh.flush()
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:90")


def _apply_titlebar_brand(hwnd):
    """标题栏上品牌色，明眼人一眼识别软件；高对比度交还系统配色。

    纯 DWM 视觉属性，不改控件、焦点、Tab 顺序或无障碍树，读屏不受影响。
    """
    try:
        class _HCF(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                        ("lpszDefaultScheme", wintypes.LPCWSTR)]
        hc = _HCF(); hc.cbSize = ctypes.sizeof(_HCF)
        ctypes.windll.user32.SystemParametersInfoW(0x001A, hc.cbSize,
                                                  ctypes.byref(hc), 0)
        if hc.dwFlags & 0x0001:      # 高对比度：不动
            return False
        dwm = ctypes.windll.dwmapi
        cap = ctypes.c_uint32(0x00C0630F)     # 强调蓝（COLORREF BBGGRR）
        dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 35,
                                  ctypes.byref(cap), ctypes.sizeof(cap))
        white = ctypes.c_uint32(0x00FFFFFF)
        dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 36,
                                  ctypes.byref(white), ctypes.sizeof(white))
        return True
    except Exception:
        return False


# 无障碍事件
OBJID_CLIENT = 0xFFFFFFFC
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_NAMECHANGE = 0x800C
_notify = ctypes.windll.user32.NotifyWinEvent
# NotifyWinEvent(DWORD event, HWND hwnd, LONG idObject, LONG idChild)：共 4 个参数
_notify.argtypes = [wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long]


def notify_a11y(hwnd, event=EVENT_OBJECT_NAMECHANGE):
    """通知无障碍客户端（读屏）对象焦点/名称变化。"""
    _uic.notify_a11y(hwnd, event, "moxiang_reader.py:133")


def uia_notify(hwnd, text):
    """标准 UIA 通知事件：读屏软件会把这句话直接念出来。

    只改状态栏文字、再发 MSAA「名称改变」时，读屏默认不播报——导出这类
    后台任务用户就完全听不到进度。UIA 通知是 Windows 10 及以后各读屏
    （NVDA、讲述人、争渡）都支持的标准通道，失败时静默跳过。
    """
    if not text or not hwnd:
        return
    try:
        uia = ctypes.windll.uiautomationcore
        uia.UiaHostProviderFromHwnd.argtypes = [wintypes.HWND,
                                                ctypes.POINTER(ctypes.c_void_p)]
        uia.UiaHostProviderFromHwnd.restype = ctypes.c_long
        p = ctypes.c_void_p()
        if uia.UiaHostProviderFromHwnd(hwnd, ctypes.byref(p)) == 0 and p.value:
            uia.UiaRaiseNotificationEvent.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                wintypes.LPCWSTR, wintypes.LPCWSTR]
            # NotificationKind_ActionCompleted=2, Processing_All=2
            uia.UiaRaiseNotificationEvent(p, 2, 2, str(text), "")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:158")

# RichEdit 消息
# 注意：EM_SETSEL / EM_SCROLLCARET / EM_SETREADONLY 是标准编辑控件消息
# (0x00B1 / 0x00B7 / 0x00CF)，不是 WM_USER+N。之前误写成 WM_USER+N 后，
# 选区设置、滚动、只读均未真正生效（实测 EM_GETSEL 读回值不变），表现
# 为打开文档后全文被选中、查找不跳转、正文实际可编辑。
# EM_SETTEXTEX / EM_GETTEXTEX / EM_FINDTEXTEX 才是 RichEdit 私有的 WM_USER+N。
EM_SETREADONLY = win32con.EM_SETREADONLY       # 0x00CF
EM_SETTEXTEX = win32con.WM_USER + 97
EM_GETTEXTEX = win32con.WM_USER + 94
EM_SETSEL = win32con.EM_SETSEL                 # 0x00B1
EM_FINDTEXTEX = win32con.WM_USER + 79
EM_SCROLLCARET = win32con.EM_SCROLLCARET       # 0x00B7
WM_USER = win32con.WM_USER

_user32 = ctypes.windll.user32
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM]
# SetFocus 的 HWND 在 64 位下是指针宽度；不声明 argtypes 时 ctypes 默认按
# C int（32 位）传参，句柄会被截断，焦点设置静默失败。
_user32.SetFocus.argtypes = [wintypes.HWND]
_user32.SetFocus.restype = wintypes.HWND
# GetFocus 用来复核 SetFocus 是否真的生效（窗口未激活时会失败）
_user32.GetFocus.argtypes = []
_user32.GetFocus.restype = wintypes.HWND
# 全局热键注册/注销：HWND 在 64 位下是指针宽度，同样必须声明 argtypes，
# 否则句柄高位被截断，注册看似成功却投递不到本窗口（与 SetFocus 同类坑）。
_user32.RegisterHotKey.argtypes = [wintypes.HWND, wintypes.UINT,
                                   wintypes.UINT, wintypes.UINT]
_user32.RegisterHotKey.restype = wintypes.BOOL
_user32.UnregisterHotKey.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.UnregisterHotKey.restype = wintypes.BOOL

def rich_set_sel(hwnd, start, end):
    """EM_SETSEL 需要两个独立参数，用 ctypes SendMessageW 传参。"""
    return _user32.SendMessageW(hwnd, EM_SETSEL,
                                ctypes.c_ssize_t(start).value,
                                ctypes.c_ssize_t(end).value)


# 文档加载完成后请求把焦点交给正文区（自定义消息）
# WM_APP+1 已用于语音库列表刷新，这里用 +2
WM_APP_FOCUS_BODY = win32con.WM_APP + 2
WM_APP_SPEECH_NOTICE = win32con.WM_APP + 3   # 朗读服务提示回主线程写状态栏
WM_APP_OPEN_FILE = win32con.WM_APP + 4       # 另一个实例转交「打开这本书」
WM_APP_UPDATE = win32con.WM_APP + 7          # 启动时自动检查更新，发现新版本后提示
# --voice-test 专用。以前错用了 WM_APP+4，和「转交打开这本书」撞号：双击第二本书
# 时窗口过程先命中试听分支，弹出的模态试听窗挡住主窗口，看着像卡死、书也不换。
WM_APP_VOICE_TEST = win32con.WM_APP + 8      # 语音库加载完后弹出「语音库试听」
# 手机相机实时识别：服务线程只投递本消息，文字与方向提示由主线程 drain 后处理。
# 不能用 WM_APP+9 / +10：那是托盘回调与单实例恢复消息（见 moxiang_tray），
# 撞号时 wnd_proc 会被托盘分支抢先处理，识别文字永远追加不到正文。
WM_APP_LIVE_TEXT = win32con.WM_APP + 40
# 手机从统一首页进入实时识别页：服务线程只投递本消息，主线程建立会话归属。
# 与 +40 分开，避免把「连接」当成「有文字」处理。
WM_APP_LIVE_SESSION = win32con.WM_APP + 41
# 绿色便携版：后台线程创建完成后投递主线程，弹窗告知结果。
WM_APP_PORTABLE = win32con.WM_APP + 42
# 便携版「安装到本机」：后台线程下载/运行安装包/迁移数据完成后通知主线程。
WM_APP_INSTALL = win32con.WM_APP + 43
# Ctrl+O 多选图片批量追加识别：后台线程只投递，主线程切换原图/追加文字/播报。
WM_APP_BATCH_OCR = win32con.WM_APP + 44

# 边识别边读用的滚动位置 / 追加消息（RichEdit 2.0+）
EM_GETSCROLLPOS = getattr(win32con, "EM_GETSCROLLPOS", win32con.WM_USER + 221)
EM_SETSCROLLPOS = getattr(win32con, "EM_SETSCROLLPOS", win32con.WM_USER + 222)
EM_REPLACESEL = getattr(win32con, "EM_REPLACESEL", 0x00C2)
# 取「当前可见的第一行」对应的字符位置：读屏从当前页/行开始读，
# 内置朗读也要以同一位置为起点（RichEdit 上实测这两个 Edit 消息有效）。
EM_GETFIRSTVISIBLELINE = 0x00CE
EM_LINEINDEX = 0x00BB
# 朗读前词库/深度校对只作用于开头这一段；再长的正文原样拼接，
# 保证按下朗读键立刻出声，也不会因为校对整本书卡住。
SPEECH_POLISH_LIMIT = 6000


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def rich_get_sel(hwnd):
    """EM_GETSEL 输出参数形式，支持超过 64K 的长文档。"""
    start = ctypes.c_long(0)
    end = ctypes.c_long(0)
    _user32.SendMessageW(hwnd, win32con.EM_GETSEL,
                         ctypes.addressof(start), ctypes.addressof(end))
    return start.value, end.value


def rich_append_text(hwnd, s):
    """在 RichEdit 末尾追加文本，完整保留用户当前选区与滚动位置。

    扫描版 PDF「边识别边读」时若用 SetWindowText 整体替换正文，最迟每
    800ms 就会把插入点、滚动位置重置到开头，读屏用户按 PageDown / 下光标
    看起来完全没反应。改为只追加新增片段即可根治，也避免读屏重读全文。
    """
    if not s:
        return
    try:
        start, end = rich_get_sel(hwnd)
    except Exception:
        start, end = 0, 0
    pt = POINT()
    try:
        _user32.SendMessageW(hwnd, EM_GETSCROLLPOS, 0, ctypes.addressof(pt))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:266")
    n = _user32.SendMessageW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
    # 插入期间暂时禁止重绘，结束后一次性刷新：长文本下 RichEdit 每追加一次
    # 都会重排+重画整个控件，实测 8 万字单次约 19ms、百万字可达 200ms 以上，
    # 会把 100ms 主线程定时器堵满（PDF 边识别边读时前面文字和光标都卡）。
    _user32.SendMessageW(hwnd, win32con.WM_SETREDRAW, 0, 0)
    try:
        rich_set_sel(hwnd, n, n)
        buf = ctypes.create_unicode_buffer(s)
        _user32.SendMessageW(hwnd, EM_REPLACESEL, 0, ctypes.addressof(buf))
        try:
            rich_set_sel(hwnd, start, end)
            _user32.SendMessageW(hwnd, EM_SETSCROLLPOS, 0, ctypes.addressof(pt))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:275")
    finally:
        _user32.SendMessageW(hwnd, win32con.WM_SETREDRAW, 1, 0)
        try:
            win32gui.InvalidateRect(hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:288")

CP_UTF8 = 65001

class SETTEXTEX(ctypes.Structure):
    _fields_ = [("flags", wintypes.DWORD), ("codepage", wintypes.UINT)]

def stream_in_rtf(hwnd, rtf_text):
    """用 EM_SETTEXTEX + ANSI 字节缓冲把 RTF 载入 RichEdit。
    关键：lParam 必须是 ANSI 字节缓冲区指针（create_string_buffer），
    wParam 是 SETTEXTEX 结构指针；codepage=0 让 RichEdit 按 RTF 自身
    的 \\ansicpg 与 \\uNNNN 转义解析中文。经实测可正确显示中文与 \\pict 图片。

    实测结论（BISECT 对照）：创建时带 ES_READONLY 样式，或在 RTF 载入前
    调用 EM_SETREADONLY(0x00CF) 设只读，都会让 RichEdit 完全不渲染
    \\pict 嵌入图片；而载入完成后再设只读则不影响已渲染的图片。
    因此这里每次载入都先解除只读、载入后恢复只读，保证重复打开文档
    时图片依然可见，同时正文仍不可编辑、光标可自由移动。
    """
    data = rtf_text.encode("ascii", "ignore") + b"\x00"
    buf = ctypes.create_string_buffer(data)
    st = SETTEXTEX()
    st.flags = 0
    st.codepage = 0
    _user32.SendMessageW(hwnd, EM_SETREADONLY, 0, 0)
    _user32.SendMessageW(hwnd, EM_SETTEXTEX,
                         ctypes.addressof(st), ctypes.addressof(buf))
    _user32.SendMessageW(hwnd, EM_SETREADONLY, 1, 0)
    return len(data)


PLAIN_STREAM_CHUNK = 8192


def stream_in_text(hwnd, text, pump=None):
    """用 EM_SETTEXTEX + Unicode(1200) 把纯文本直接灌进 RichEdit。

    超大文档（RTF 超过 core.PLAIN_TEXT_RTF_LIMIT）走这条路：RichEdit 解析
    几千万字节的 RTF（每个汉字都是 \\uNNNN 转义）要几分钟，主线程被占满，
    窗口就成了「未响应」。同样的文字用 UTF-16 缓冲很快，字符位置与 RTF
    渲染结果逐字相同，字数、目录跳转、书签、查找、朗读全都不受影响，
    只是没有粗体标题和插图。

    近百万字时单次 EM_SETTEXTEX 仍会占住主线程约 1 秒；读屏此时向窗口
    发 MSAA/UIA 查询会被同步 SendMessage 卡住，触发 watchdog「死机恢复」，
    表现为「打开后从光标朗读卡死」。改为每 8192 字追加一小段，并在段间
    pump 一次消息，让读屏的查询能在 <10ms 内得到应答；WM_SETREDRAW 抑制
    期间不反复重画。最终控件文本与一次性灌入逐字相同。
    """
    total = len(text)
    _user32.SendMessageW(hwnd, EM_SETREADONLY, 0, 0)
    if total <= PLAIN_STREAM_CHUNK:
        buf = ctypes.create_unicode_buffer(text)
        st = SETTEXTEX()
        st.flags = 0
        st.codepage = 1200      # CP_UNICODE：lParam 指向 UTF-16 缓冲
        _user32.SendMessageW(hwnd, EM_SETTEXTEX, ctypes.addressof(st),
                             ctypes.cast(buf, ctypes.c_void_p).value)
        _user32.SendMessageW(hwnd, EM_SETREADONLY, 1, 0)
        return total
    # 分段期间不重画；否则每个 chunk 都要给近百万字重新排版一次。
    _user32.SendMessageW(hwnd, win32con.WM_SETREDRAW, 0, 0)
    try:
        first = text[:PLAIN_STREAM_CHUNK]
        buf = ctypes.create_unicode_buffer(first)
        st = SETTEXTEX()
        st.flags = 0
        st.codepage = 1200
        _user32.SendMessageW(hwnd, EM_SETTEXTEX, ctypes.addressof(st),
                             ctypes.cast(buf, ctypes.c_void_p).value)
        for begin in range(PLAIN_STREAM_CHUNK, total, PLAIN_STREAM_CHUNK):
            part = text[begin:begin + PLAIN_STREAM_CHUNK]
            n = _user32.SendMessageW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
            rich_set_sel(hwnd, n, n)
            b = ctypes.create_unicode_buffer(part)
            _user32.SendMessageW(hwnd, EM_REPLACESEL, 0, ctypes.addressof(b))
            # 只派发已排队的消息，不等待新消息：主线程每段只让出几毫秒。
            if pump:
                try:
                    pump()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:stream_pump")
    finally:
        _user32.SendMessageW(hwnd, win32con.WM_SETREDRAW, 1, 0)
        try:
            win32gui.InvalidateRect(hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:stream_redraw")
        _user32.SendMessageW(hwnd, EM_SETREADONLY, 1, 0)
    return total


class CHARFORMATW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwMask", wintypes.DWORD),
                ("dwEffects", wintypes.DWORD), ("yHeight", ctypes.c_long),
                ("yOffset", ctypes.c_long), ("crTextColor", wintypes.DWORD),
                ("bCharSet", wintypes.BYTE), ("bPitchAndFamily", wintypes.BYTE),
                ("szFaceName", wintypes.WCHAR * 32)]


def set_all_font_size(hwnd, font_size):
    """把控件里全部文字的字号改成 font_size（半点，24 = 12 磅）。

    纯文本模式没有 \\fs 标记，字号由字符格式决定。整篇设一次字符格式，
    比重新灌一遍文字快得多，几百万字也不会再卡。
    """
    cf = CHARFORMATW()
    cf.cbSize = ctypes.sizeof(CHARFORMATW)
    cf.dwMask = 0x80000000             # CFM_SIZE
    cf.yHeight = int(font_size) * 10   # 半点 -> twips
    _user32.SendMessageW(hwnd, 0x0444, 0x0004,  # EM_SETCHARFORMAT / SCF_ALL
                         ctypes.addressof(cf))


class CHARRANGE(ctypes.Structure):
    _fields_ = [("cpMin", ctypes.c_long), ("cpMax", ctypes.c_long)]

class FINDTEXTEX(ctypes.Structure):
    _fields_ = [("chrg", CHARRANGE), ("lpstrText", ctypes.c_wchar_p),
                ("chrgText", CHARRANGE)]

# 控件 ID
ID = {
    "open": 101, "prev": 102, "next": 103, "fontup": 104, "fontdown": 105,
    "find": 106, "findedit": 107, "findbtn": 108, "immersive": 109,
    "rich": 200, "status": 300, "progress": 400,
    "toc": 210, "toclab": 211, "tocfilter": 212,
    "findlab": 213, "findlist": 214,
    # 3.0 合并版：工具栏「当前任务进度」与转换控制按钮（默认隐藏）
    "tasktext": 902, "btn_pause": 903, "btn_resume": 904, "btn_stop": 905,
}

# ---------------- 树控件（系统标准 SysTreeView32，非自绘）----------------
TVM_INSERTITEMW   = 0x1132
TVM_DELETEITEM    = 0x1101
TVM_GETCOUNT      = 0x1105
TVM_GETNEXTITEM   = 0x110A
TVM_SELECTITEM    = 0x110B
TVM_EXPAND        = 0x1102
TVM_ENSUREVISIBLE = 0x1114
TVE_EXPAND    = 0x0002
TVE_COLLAPSE  = 0x0001
TVGN_CARET    = 0x0009
TVGN_NEXT     = 0x0001
TVGN_CHILD    = 0x0004
TVIF_TEXT     = 0x0001
TVIF_STATE    = 0x0008
TVIF_PARAM    = 0x0004
TVIF_CHILDREN = 0x0040
TVS_HASBUTTONS     = 0x0001
TVS_HASLINES       = 0x0002
TVS_LINESATROOT    = 0x0004
TVS_SHOWSELALWAYS  = 0x0020
TVI_ROOT = 0xFFFF0000 if ctypes.sizeof(ctypes.c_void_p) == 4 else 0xFFFFFFFFFFFF0000


class TVITEMW(ctypes.Structure):
    _fields_ = [("mask", ctypes.c_uint),
                ("hItem", ctypes.c_void_p),
                ("state", ctypes.c_uint),
                ("stateMask", ctypes.c_uint),
                ("pszText", ctypes.c_wchar_p),
                ("cchTextMax", ctypes.c_int),
                ("iImage", ctypes.c_int),
                ("iSelectedImage", ctypes.c_int),
                ("cChildren", ctypes.c_int),
                ("lParam", ctypes.c_ssize_t)]


class TVINSERTSTRUCTW(ctypes.Structure):
    _fields_ = [("hParent", ctypes.c_void_p),
                ("hInsertAfter", ctypes.c_void_p),
                ("item", TVITEMW)]

# 消息循环层快捷键命令（会以 WM_COMMAND 发给主窗口）
CMD_FIND_FOCUS = 4001   # Ctrl+F
CMD_OPEN_FILE = 4002    # Ctrl+O
CMD_PASTE_IMAGE = 4003 # Ctrl+V：把剪贴板里的图片粘贴到空白页
WM_DROPFILES = 0x0233  # 资源管理器把文件拖到窗口

# 查找框提示：菜单、快捷键、获得焦点三条路径共用同一句，避免文案分叉。
FIND_HINT = ("查找输入框。输入文字后显示结果列表；回车阅读第一处，"
             "向下方向键进入结果列表，Esc 关闭查找。")
# 正文使用提示：状态栏、无障碍帮助文本、打开完成提示共用同一措辞。
BODY_HINT = "正文：使用方向键、PageUp、PageDown 阅读，Ctrl+A 全选，Ctrl+C 复制。"

# ---------------- 标准菜单栏命令 ID ----------------
MID_FILE_OPEN      = 5001
MID_FILE_EXPORT_TXT = 5005   # 兼容旧调用；菜单已改为「导出为…」
MID_EXPORT_AS      = 5006   # 文件 → 导出为…（一个另存为对话框里选格式）
# 旧版是「导出为」子菜单，13 个格式各占一个编号。该编号段与「最近打开」
# 完全重叠（都是 5100 起），菜单命令先命中「最近打开」分支，于是点
# 「导出为 EPUB」实际执行了「打开最近第 2 个文件」，窗口直接跳到那本书。
# 现在菜单统一走 MID_EXPORT_AS，这里只保留一个不与任何段冲突的备用基址。
MID_EXPORT_BASE   = 5400     # 5400..5419 备用；不得与 5100/5200/5300 段重叠
MID_FILE_EXIT      = 5004
MID_VIEW_FONTUP    = 5010
MID_VIEW_FONTDOWN  = 5011
MID_VIEW_TOP       = 5012
MID_VIEW_BOTTOM    = 5013
MID_VIEW_FIND      = 5014
MID_VIEW_FINDNEXT  = 5015   # 查找下一个（工具栏按钮的 Alt 菜单入口）
MID_VIEW_STOP      = 5016   # 停止后台 OCR（大部头乱码书）
MID_VIEW_TOC       = 5017   # 查看 → 目录（F5）
MID_VIEW_TOC_CUR   = 5018   # 查看 → 回到当前章（F6）
MID_VIEW_FAITHFUL = 5019   # 查看 → 页内连续（保留原书排版，连续滚动）
MID_VIEW_PAGED    = 5025   # 查看 → 书页翻页（视觉分页，读屏仍可连读）
MID_EDIT_TEXT     = 5026   # 编辑 → 编辑识别文字（OCR 结果编辑，写回缓存）
MID_BM_ADD         = 5020
MID_BM_MANAGE      = 5021
MID_LIB_OPEN       = 5030
MID_LIB_ADD        = 5031
MID_LIB_FAVORITES  = 5032
MID_LIB_FOLDER     = 5033
MID_LIB_TO_LIB     = 5034   # 把当前书加入书库
MID_LIB_UNLIB      = 5035   # 把当前书从书库移除
MID_SET_OPTIONS    = 5040
MID_SET_ASSOC      = 5041
MID_SET_UNASSOC    = 5042
MID_SET_RMENU      = 5043   # 右键菜单直接显示（经典样式）
MID_SET_REOPEN     = 5044   # 启动时自动打开上次的书（勾选开关）
MID_SET_PORTABLE   = 5045   # 设置 → 创建绿色便携版
MID_SET_INSTALL    = 5046   # 设置 → 安装到本机（仅便携版显示）
MID_VIEW_IMAGE     = 5047   # 查看 → 显示原图（图片输入时同屏显示原图）
MID_VIEW_IMAGE_FULL = 5048  # 查看 → 原图全屏（F11）
MID_VIEW_IMMERSIVE = 5056   # 查看 → 隐藏控件全屏阅读（F11）
MID_HELP_KEYS      = 5050
MID_HELP_ABOUT     = 5051
MID_HELP_INTRO     = 5052   # 功能介绍与开源声明
MID_HELP_DOC       = 5053   # 帮助文档（F1）
MID_HELP_UPDATE    = 5054   # 检查更新
MID_HELP_HOME      = 5055   # 项目主页
# 朗读菜单命令
MID_SPEECH_TOGGLE  = 5060   # 朗读/停止
MID_SPEECH_RATEUP  = 5061   # 语速加快
MID_SPEECH_RATEDN  = 5062   # 语速减慢
MID_SPEECH_VOICEN  = 5063   # 下一个语音库
MID_SPEECH_VOICEP  = 5064   # 上一个语音库
MID_SPEECH_RELOAD  = 5071   # 重新扫描语音库（装/删语音包后不用重启）
MID_SPEECH_VOICETEST = 5072  # 语音库试听（含争渡读屏官方接口）
# 学习笔记 / 摘录 / 阅读统计（5080 段，不与 5100/5200/5300/5400 段重叠）
MID_NOTE_ADD       = 5080
MID_NOTE_EXCERPT   = 5081
MID_NOTE_MANAGE    = 5082
MID_NOTE_EXPORT    = 5083
MID_NOTE_STATS     = 5084
MID_LIVE_OCR       = 5085   # 视图 → 手机相机实时识别（旧入口，保留兼容）
MID_PHONE_CONNECT  = 5088   # 统一「连接手机」入口（一个地址涵盖全部功能）
MID_HELP_DONATE    = 5086   # 帮助 → 打赏作者（微信 / 支付宝收款码）
MID_PHONE_CONVERT  = 5087   # 文件 → 手机传文件转换（手机选文件→电脑转换→下载）
# 3.0 合并版：Alt 菜单「转换(&C)」入口与工具栏转换控制命令
MID_SUITE_CONVERTER  = 5090   # 打开转换界面
MID_SUITE_PAUSE      = 5091   # 暂停转换（工具栏按钮同命令号见 ID）
MID_SUITE_RESUME     = 5092   # 继续转换
MID_SUITE_STOP       = 5093   # 停止转换
MID_FILE_PASTE_IMAGE = 5094   # 文件 → 粘贴图片（Ctrl+V）

MID_SPEECH_VOICE_BASE = 5300  # 5300..5399 语音库动态列表
MID_RECENT_BASE    = 5100   # 5100..5119 最近打开
MID_BOOKMARK_BASE  = 5200   # 5200..5219 书签快捷跳转


def resolve_export_target(path, filter_index, default_fmt):
    """把另存为对话框的结果整理成 (路径, 格式键)。

    filter_index：对话框「保存类型」的序号（0 起，全部输出格式 + 所有文件）。
    选「所有文件」时按用户手打的扩展名判断；扩展名未知就退回默认格式。
    最终强制把扩展名改成该格式的扩展名，避免「.pdf 里装 EPUB」。
    """
    keys = list(core.OUTPUT_KEYS)
    suffix = Path(path).suffix.lower().lstrip(".")
    try:
        idx = int(filter_index)
    except Exception:
        idx = -1
    if 0 <= idx < len(keys):
        fmt = keys[idx]
    elif suffix in core.OUTPUT_KEYS:
        fmt = suffix
    else:
        fmt = default_fmt if default_fmt in keys else keys[0]
    ext = core.OUTPUT_EXT[fmt]
    if Path(path).suffix.lower() != ext:
        path = str(Path(path).with_suffix(ext))
    return path, fmt

SC_KEYMENU = 0xF100
MF_POPUP = 0x00000010
MF_SEPARATOR = 0x00000800
MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008   # 菜单项前的勾选标记，读屏会念「已勾选」

# 菜单构建辅助：原 _refresh_menus 内的嵌套函数，无闭包依赖，提到模块级。
def _menu_pop():
        return win32gui.CreatePopupMenu()

def _menu_item(menu, mid, text, grayed=False, checked=False):
        flags = MF_STRING | (MF_GRAYED if grayed else 0) | (MF_CHECKED if checked else 0)
        win32gui.AppendMenu(menu, flags, mid, text)

def _menu_sep(menu):
        win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")

def _menu_submenu(parent, handle, text):
        win32gui.AppendMenu(parent, MF_POPUP, int(handle), text)


INPUT_EXTS = core.INPUT_EXTS
# 打开对话框的过滤器与转换工坊共用同一份，新增格式只改 core.INPUT_EXTS 一处，
# 两个软件不会再出现「一边能打开、另一边看不到」的格式差异。
FILE_FILTER = core.input_file_filter()
TXT_FILTER = "TXT 文本 (*.txt)\0*.txt\0所有文件 (*.*)\0*.*\0\0"


def filter_ptr(filt):
    """把过滤器串（标签\\0通配符\\0…\\0\\0）变成稳定的宽字符指针。

    OPENFILENAMEW.lpstrFilter 是 LPCWSTR：直接赋 Python 字符串，ctypes 会把它
    当成以**第一个 NUL** 结尾的 C 字符串，后面的通配符全部丢掉，Win32 拿到的是
    一个只有标签、没有模式的无效过滤器——表现就是「保存类型」下拉根本不出现
    （用户看不到任何格式可选）。必须用 create_unicode_buffer 保留整块内存，
    再 cast 成指针传进去。返回值同时持有缓冲区，调用处赋给局部变量即可。
    """
    buf = ctypes.create_unicode_buffer(filt, len(filt) + 2)
    _FILTER_REFS.append(buf)     # 保活：缓冲区被回收就成了野指针
    return ctypes.cast(buf, ctypes.c_wchar_p)


_FILTER_REFS = []


def parse_ofn_buffer(buf, nmax):
    """把 GetOpenFileNameW 写回的宽字符缓冲解析成文件路径列表。

    多选格式为 "目录\\0文件1\\0文件2\\0\\0"，单选为 "完整路径\\0\\0"。
    create_unicode_buffer 返回的 c_wchar_Array **没有 .raw 属性**（.raw 是
    create_string_buffer 的 c_char_Array 才有的），必须用 string_at 读整块
    内存；并在双 NUL 结束符处截断，避免读到缓冲区尾部残留内容。
    抽成纯函数是为了能脱离 GUI 直接做回归测试。
    """
    raw = ctypes.string_at(ctypes.cast(buf, ctypes.c_void_p),
                           nmax * ctypes.sizeof(ctypes.c_wchar))
    raw = raw.decode("utf-16-le", errors="ignore").split("\0\0", 1)[0]
    parts = [x for x in raw.split("\0") if x]
    if not parts:
        return []
    if len(parts) == 1:
        return [parts[0]]
    base = parts[0]
    return [p for p in (os.path.join(base, n) for n in parts[1:])
            if os.path.isfile(p)]


class OPENFILENAMEW(ctypes.Structure):
    """原生打开/另存对话框共用结构，字段必须严格匹配 comdlg32。"""
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPVOID),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        # 缓冲区字段必须声明为指针类型：LPWSTR(c_wchar_p) 无法接受
        # create_unicode_buffer 返回的数组，赋值会抛异常导致对话框弹不出来。
        ("lpstrFile", wintypes.LPVOID),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPVOID),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", wintypes.LPVOID),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", wintypes.LPVOID),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


def make_font(size, bold=False):
    gdi = ctypes.windll.gdi32
    gdi.CreateFontW.restype = ctypes.c_void_p
    return gdi.CreateFontW(-size, 0, 0, 0, 700 if bold else 400,
                           0, 0, 0, 0x86, 0, 0, 2, 0, "Microsoft YaHei")


def load_app_icon():
    """从 exe 同目录加载 ebook_reader.ico，返回 HICON（失败返回 0）。"""
    try:
        path = str(Path(__file__).resolve().parent / "ebook_reader.ico")
        if not os.path.isfile(path):
            return 0
        return win32gui.LoadImage(
            0, path, win32con.IMAGE_ICON, 0, 0,
            win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
    except Exception:
        return 0


def set_text(hwnd, text):
    _uic.set_text(hwnd, text)


def get_text(hwnd):
    return _uic.get_text(hwnd, "reader")

class SpeechClient:
    """朗读服务客户端：管理独立朗读子进程，主线程只发指令，不跑 COM/WinRT。

    朗读进程异常退出也不会拖垮阅读器；下次朗读时自动重启。
    """

    # 语速档位：对外 5..100（步长 5），默认 20 为正常语速。
    # 这里只负责「档位」本身；各语音引擎（微软在线 / 系统语音 / 百度在线）
    # 的百分比换算统一在朗读进程里做（moxiang_reader_speech.rate_to_pct 等）。
    # 早期这里先换成 SAPI 的 -10..10 再发给子进程，而子进程按「档位」解释，
    # 于是 20 档发出去是 0、被算成 -60%，100 档也只算到 -30% —— 用户听到的
    # 就是「语速怎么都上不去、越调越慢」。
    RATE_MIN, RATE_MAX, RATE_DEFAULT, RATE_STEP = 5, 100, 20, 5

    @classmethod
    def clamp_rate(cls, rate):
        try:
            r = int(rate)
        except Exception:
            r = cls.RATE_DEFAULT
        return max(cls.RATE_MIN, min(cls.RATE_MAX, r))

    def __init__(self):
        self.proc = None
        self.voices = []
        self.rate = self.RATE_DEFAULT
        self.voice_id = ""
        # 争渡读屏是否检测到可用；不可用时列表与切换一律跳过争渡条目
        self.zdsr_ok = False
        self.speaking = False
        self._lock = threading.RLock()
        self._reader = None
        self._events = []
        self._speak_seq = 0          # 每次朗读的唯一序号，用于匹配 done 事件
        self._on_done = {}           # seq -> 朗读结束回调（切换库后重读正文）
        self._pending_cmds = []      # 进程未就绪时排队的指令
        self._starting = False       # 是否已有线程在启动朗读进程
        self.on_notice = None        # 朗读服务端提示（如争渡未运行）回调
        self.on_seg = None           # 朗读到一段：全书正文绝对偏移回调
        # 朗读进度：pos_offset 是「全书正文里已读到第几个字」，
        # 由朗读进程应答 cmd=pos 时更新，退出时用来记住朗读位置。
        self.pos_offset = 0
        self.pos_length = 0
        self.pos_at = 0.0

    def query_pos(self):
        """问朗读进程「现在读到第几个字」；没在朗读就返回 False。"""
        if not self.speaking:
            return False
        return self._send({"cmd": "pos"})

    def _script(self):
        return str(Path(__file__).resolve().parent / "moxiang_reader_speech.py")

    def _start(self):
        if self.proc is not None and self.proc.poll() is None:
            return True
        try:
            kw = {}
            if sys.executable and sys.executable.lower().endswith("pythonw.exe"):
                python = str(Path(sys.executable).parent / "python.exe")
            else:
                python = sys.executable or "python"
            # 管道全部走二进制 + 纯 ASCII JSON，不依赖任何 locale 编码：
            # 安装版由 pythonw.exe 双击启动时系统默认是 GBK，若用 text=True
            # 的文本管道，中文正文会被按 GBK 解码成乱码。
            # 另外显式注入 UTF-8 环境，给子进程内的语音库名称等留一层保险。
            child_env = dict(os.environ)
            child_env["PYTHONUTF8"] = "1"
            child_env["PYTHONIOENCODING"] = "utf-8"
            self.proc = subprocess.Popen(
                [python, self._script()],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0, env=child_env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            # 后台线程持续读取事件行，避免主线程读管道阻塞
            self._events = []
            self._reader = threading.Thread(target=self._read_loop, daemon=True)
            self._reader.start()
            # 握手：等 ready（最多 8 秒）
            for _ in range(80):
                if any(e.get("event") == "ready" for e in self._events):
                    break
                time.sleep(0.1)
            return self.proc.poll() is None
        except Exception:
            self.proc = None
            return False

    def _read_loop(self):
        p = self.proc
        if p is None:
            return
        try:
            for raw in p.stdout:
                # 逐行独立解码：单行坏数据不能让整个事件读取线程退出。
                try:
                    line = raw.decode("utf-8", errors="replace").strip()
                except Exception:
                    continue
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                self._events.append(ev)
                if ev.get("event") == "done":
                    self._handle_done(ev)
                elif ev.get("event") == "pos":
                    # 朗读进程报「当前读到全书第几个字」：留着退出时写进设置，
                    # 下次打开这本书就能接着上次的位置念。停止后回来的那次
                    # 应答还要把读屏光标停在刚听到的地方。
                    try:
                        self.pos_offset = max(0, int(ev.get("offset") or 0))
                        self.pos_length = max(0, int(ev.get("length") or 0))
                        self.pos_at = time.time()
                    except Exception:
                        pass
                    cb = self.on_seg
                    if cb and not self.speaking:
                        try:
                            cb(self.pos_offset)
                        except Exception:
                            pass
                elif ev.get("event") == "seg":
                    # 每念到一段就报一次全书绝对位置，阅读器据此挪动插入点。
                    cb = self.on_seg
                    if cb:
                        try:
                            cb(max(0, int(ev.get("off") or 0)))
                        except Exception:
                            pass
                elif ev.get("event") == "notice":
                    cb = self.on_notice
                    if cb:
                        try:
                            cb(str(ev.get("message") or ""))
                        except Exception:
                            pass
                # 事件列表只保留最近 100 条，避免长时间朗读后无限增长；
                # voices 事件必须保留，refresh_voices 靠它取语音库列表。
                if len(self._events) > 100:
                    keep_voices = [e for e in self._events
                                   if e.get("event") == "voices"]
                    recent = [e for e in self._events
                              if e.get("event") != "voices"][-80:]
                    self._events[:] = (keep_voices[-1:] if keep_voices
                                       else []) + recent
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:789")

    def _handle_done(self, ev):
        """朗读自然结束：复位 speaking 并执行该次朗读的收尾回调。

        只响应「最新一次朗读」的 done，避免旧任务结束把新任务状态清掉。
        """
        seq = ev.get("seq")
        with self._lock:
            if seq is not None and seq != self._speak_seq:
                return
            self.speaking = False
            cb = self._on_done.pop(self._speak_seq, None)
        if cb:
            try:
                cb()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:806")

    def _send(self, obj):
        """发指令给朗读进程（主线程绝不因「重启进程」卡住）。

        朗读进程活着时直接写管道，几毫秒返回。进程不在（首次朗读、崩溃后）
        时把指令排进队列，由后台线程启动进程并补发：旧实现在这里同步
        subprocess + 等 ready，最长可卡 8 秒，表现为按下切换快捷键后整个
        窗口僵住几秒——这正是「切语音库不跟手」的另一个来源。
        """
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                try:
                    payload = json.dumps(obj, ensure_ascii=True) + "\n"
                    self.proc.stdin.write(payload.encode("ascii"))
                    self.proc.stdin.flush()
                    return True
                except Exception:
                    self.proc = None
            self._pending_cmds.append(obj)
            self._start_async_locked()
            return True

    def _start_async_locked(self):
        """在后台启动朗读进程，就绪后补发排队指令（调用方需持锁）。"""
        if self._starting:
            return
        self._starting = True

        def work():
            ok = self._start()
            with self._lock:
                self._starting = False
                if not ok:
                    return
                cmds, self._pending_cmds = self._pending_cmds, []
                for o in cmds:
                    try:
                        payload = json.dumps(o, ensure_ascii=True) + "\n"
                        self.proc.stdin.write(payload.encode("ascii"))
                        self.proc.stdin.flush()
                    except Exception:
                        self.proc = None
                        break

        threading.Thread(target=work, daemon=True).start()

    def prewarm(self):
        """让朗读进程预留一条已握手的在线语音连接。

        冷连接握手约 1.4 秒，是切换语音库「不跟手」的主要原因；朗读进程
        一起动就预热，之后复用连接，切库点完基本就出声。
        """
        return self._send({"cmd": "prewarm"})

    def refresh_voices(self):
        if not self._send({"cmd": "list"}):
            return []
        got = None
        zdsr_ev = {}
        for _ in range(80):
            for e in self._events:
                if e.get("event") == "voices":
                    got = e.get("voices", [])
                    zdsr_ev = e
            if got is not None:
                break
            time.sleep(0.1)
        self.voices = got or []
        # 争渡读屏未检测到（没安装 / 没运行 / 独立通道不可用）：争渡条目
        # 一律从列表剔除，下拉框、动态菜单、上下切换键都不会停在一个不出声
        # 的语音库上。list 应答里的 zdsr 是朗读服务的实时探测结果。
        self.zdsr_ok = bool(zdsr_ev.get("zdsr", False))
        if not self.zdsr_ok:
            self.voices = [v for v in self.voices
                           if v.get("kind") != "zdsr"]
        # 列表里有在线语音就顺手预热一条连接：真正按下切换快捷键时省掉握手。
        if any(v.get("kind") == "edge" for v in self.voices):
            try:
                self.prewarm()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:887")
        # 持久化里保存的语音库若已被卸载（包括上次在有争渡的机器上选过
        # 争渡、这次没检测到争渡），或首次运行尚未选择，自动指向第一个
        # 可用语音库，避免朗读时落到「默认语音」或停在没声音的条目上。
        ids = [v.get("id", "") for v in self.voices]
        if self.voices and self.voice_id not in ids:
            self.voice_id = ids[0]
        return self.voices

    def speak(self, text, on_start=None, on_done=None, abs_base=0):
        if not text or not text.strip():
            return False
        voice = next((v for v in self.voices if v.get("id") == self.voice_id),
                     None)
        if voice is None and self.voices:
            voice = self.voices[0]
            self.voice_id = voice.get("id", "")
        with self._lock:
            self._speak_seq += 1
            seq = self._speak_seq
            # 新朗读取代旧朗读：旧任务的收尾回调一律作废，
            # 避免连续切换语音库时多个回调叠加、重复重读正文。
            self._on_done.clear()
            if on_done is not None:
                self._on_done[seq] = on_done
        ok = self._send({"cmd": "speak", "text": text, "voice": voice or {},
                         "rate": self.clamp_rate(self.rate), "seq": seq,
                         "abs_base": int(abs_base or 0)})
        if ok:
            self.speaking = True
            if on_start:
                on_start()
        else:
            with self._lock:
                self._on_done.pop(seq, None)
        return ok

    def retune(self, prefix=""):
        """切换语音库/语速后，让朗读子进程就地用新参数从当前位置续读。

        prefix：先用新语音库/新语速念的一句短提示（如「云希。」「语速 30。」），
        念完在同一任务里接正文，中间不插空档、也不回正文开头重念标题。
        不重发正文、不改 speaking / 序号，因此不会打断朗读状态。
        """
        voice = next((v for v in self.voices if v.get("id") == self.voice_id),
                     None)
        if voice is None and self.voices:
            voice = self.voices[0]
            self.voice_id = voice.get("id", "")
        return self._send({"cmd": "retune", "voice": voice or {},
                           "rate": self.clamp_rate(self.rate),
                           "prefix": prefix or ""})

    def preview(self, text, voice, rate=None):
        """用指定语音库朗读一段试听文字，不改变全局当前语音库与朗读位置。

        「语音库试听」窗口用它逐个试听：voice 由窗口直接传入，voice_id /
        settings 里的 speech_voice 保持原样，用户关掉试听窗口后一切照旧。
        """
        if not text or not text.strip():
            return False
        with self._lock:
            self._speak_seq += 1
            seq = self._speak_seq
            self._on_done.clear()
        ok = self._send({"cmd": "speak", "text": text, "voice": voice or {},
                         "rate": self.clamp_rate(rate if rate is not None
                                                 else self.rate),
                         "seq": seq})
        if ok:
            self.speaking = True
        return ok

    def zdsr_status(self):
        """查争渡语音接口状态（只读、不发声），供试听窗口显示。"""
        if not self._send({"cmd": "zdsr_status"}):
            return {}
        got = None
        for _ in range(40):
            for e in self._events:
                if e.get("event") == "zdsr_status":
                    got = e.get("status", {})
            if got is not None:
                break
            time.sleep(0.1)
        return got or {}

    def stop(self):
        ok = self._send({"cmd": "stop"})
        self.speaking = False
        with self._lock:
            self._on_done.clear()
            # 让可能仍在路上的 done 事件失效，避免「停止」后又自动重读正文
            self._speak_seq += 1
        return ok

    def shutdown(self):
        try:
            self._send({"cmd": "quit"})
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:987")
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:997")

    def voices_by_id(self):
        """当前可切换的语音库：争渡未检测到时跳过争渡条目。

        菜单动态列表、上下切换键、语音库试听窗口统一用这个方法取列表，
        索引才能对齐；用户不会切到一个没安装 / 没运行的语音库上。
        """
        if self.zdsr_ok:
            return list(self.voices)
        return [v for v in self.voices if v.get("kind") != "zdsr"]


class ExportMonitor:
    """导出进度独立窗口（单独进程）的数据源。

    阅读器只负责把「书名 / 总页数 / 已导出页数 / 已用时长 / 预计总时长」
    写进一个临时 JSON；真正的窗口由 moxiang_export_progress.py 在另一个
    进程中显示，所以导出时切走阅读器、最小化都不影响它继续报告进度。
    """

    def __init__(self):
        self.proc = None
        self.path = ""
        self.t0 = 0.0
        self.ratio = 0.0
        self.pages_total = 0
        self.pages_done = 0
        self.chars = 0
        self.status = ""
        self.title = ""
        self.fmt = ""
        self.out = ""
        self._last_write = 0.0

    # ---------------- 生命周期 ----------------
    def start(self, title, fmt_label, out_path, pages_total=0):
        self.close()
        try:
            import tempfile
            fd, path = tempfile.mkstemp(prefix="moxiang_export_", suffix=".json")
            os.close(fd)
        except Exception:
            self.path = ""
            return
        self.path = path
        self.t0 = time.time()
        self.ratio = 0.0
        self.pages_total = max(0, int(pages_total or 0))
        self.pages_done = 0
        self.chars = 0
        self.status = "正在准备导出…"
        self.title = str(title or "导出")
        self.fmt = str(fmt_label or "")
        self.out = str(out_path or "")
        self._write(force=True, done=False)
        self._spawn()

    def _spawn(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "moxiang_export_progress.py")
        if not os.path.isfile(script):
            return
        exe = sys.executable or ""
        low = exe.lower()
        if low.endswith("python.exe"):
            cand = exe[:-len("python.exe")] + "pythonw.exe"
            if os.path.isfile(cand):
                exe = cand
        try:
            # CREATE_NO_WINDOW：python.exe 兜底时也不弹黑框；pythonw 本身无控制台。
            flags = 0x08000000 if os.name == "nt" else 0
            self.proc = subprocess.Popen(
                [exe, script, self.path], close_fds=True, creationflags=flags)
        except Exception:
            self.proc = None

    def close(self):
        """阅读器退出 / 新任务开始：结束进度窗口进程并删除状态文件。"""
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                p.terminate()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:1082")
        if self.path:
            try:
                os.unlink(self.path)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:1087")
        self.path = ""

    # ---------------- 状态 ----------------
    def update(self, ratio=None, pages_done=None, pages_total=None,
               status="", chars=None):
        if not self.path:
            return
        if ratio is not None:
            try:
                self.ratio = max(self.ratio, min(0.999, float(ratio)))
            except (TypeError, ValueError) as _e:
                _diag.swallow(_e, "moxiang_reader.py:1099")
        if pages_total is not None and int(pages_total or 0) > 0:
            self.pages_total = int(pages_total)
        if pages_done is not None:
            self.pages_done = max(self.pages_done, int(pages_done))
        if chars is not None:
            self.chars = max(self.chars, int(chars or 0))
        if status:
            self.status = str(status)
        if self.pages_total:
            self.pages_done = min(self.pages_done, self.pages_total)
        self._write(done=False)

    def finish(self, ok, message="", chars=None):
        if not self.path:
            return
        if chars is not None:
            self.chars = max(self.chars, int(chars or 0))
        self.ratio = 1.0
        if ok and self.pages_total:
            self.pages_done = self.pages_total
        self.status = str(message or "")
        self._write(force=True, done=True, ok=bool(ok))

    def _write(self, force=False, done=False, ok=True):
        if not self.path:
            return
        now = time.time()
        if not force and now - self._last_write < 0.4:
            return
        self._last_write = now
        elapsed = max(0.0, now - self.t0)
        total = remaining = None
        # 进度太小时线性外推没有意义（会得到几十小时的假数字），先显示「估算中」
        if self.ratio >= 0.03:
            total = elapsed / self.ratio
            remaining = max(0.0, total - elapsed)
        data = {
            "title": self.title,
            "fmt": self.fmt,
            "out": self.out,
            "pages_total": self.pages_total,
            "pages_done": self.pages_done,
            "chars": self.chars,
            "percent": round(self.ratio * 100.0, 1),
            "elapsed": round(elapsed, 1),
            "total": round(total, 1) if total is not None else None,
            "remaining": round(remaining, 1) if remaining is not None else None,
            "status": self.status,
            "done": bool(done),
            "ok": bool(ok),
        }
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception:
            try:
                with open(self.path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:1161")


class ReaderApp:
    WIN_W, WIN_H = 1000, 840

    def __init__(self):
        _diag.mark("reader.__init__ enter")
        self.hwnd = None
        self.hwnds = {}
        self.settings = data.load_settings()
        _diag.mark("reader.settings done")
        # 上一轮手机中转产物的清理改为随手机网关在后台启动前执行：
        # 删除残留大文件可能耗时数秒，不能挡住主窗口出现（见 start_deferred）。
        self._phone_cleanup = {}
        self.font_size = int(self.settings.get("font_size", 24))  # 半点，24 = 12pt
        self.current_path = ""
        self.meta = {}
        self.loading = False
        self._cancel_loading = False   # 「视图 → 停止后台识别」标志
        # 「导出为 TXT」：解析线程产出纯文本时同步累积，导出先把已有内容写出，
        # 识别未完成时保持文件句柄，后续每页识别结果自动追加到同一文件。
        self._text_lock = threading.Lock()
        self._doc_text_parts = []
        self._doc_text_len = 0
        # 手机相机实时识别会话期间，正文保持可编辑：用户可删除误扫/不需要的
        # 文字。服务端去重历史与之完全独立，删正文不会导致旧文字被重复送入。
        self._live_body_editable = False
        # 实时识别会话归属的书：换书后不再把识别文字写进新书（详见 _drain_live_text）。
        self._live_owner_path = None
        self._live_mismatch_notified = False
        # 用户在阅读器里真正停止会话后置位：手机页面若仍在送帧，也不再自动接管，
        # 直到手机重新连接（WM_APP_LIVE_SESSION wParam=1）或从菜单重开引导页。
        self._live_stopped = False
        self._export = None
        self._export_done_msg = None
        self._export_done_progress = None
        # 导出进度独立窗口（单独进程）：总页数/已导出/剩余页数、总时长/已用/剩余
        self._monitor = ExportMonitor()
        # 目录：items 为空表示本书没有目录（入口置灰）
        self._toc_items = []
        self._toc_source = ""
        self._toc_nodes = {}
        self._toc_open = False
        self._toc_pending = None      # 后台线程解析好的目录
        self._toc_build = None        # 分块插入树的状态
        self._toc_sel = -1            # 上次朗读过的选中项
        self._toc_sync_tick = 0.0
        self._toc_seq = 0             # 换书时递增，丢弃过期结果
        self._toc_view = []           # 显示行：2 条导航 + 过滤后的章节
        self._toc_cur = 0             # 当前阅读的章节（标题后附加「（当前章）」）
        self._toc_filter = ""         # 过滤框当前关键字
        self._toc_filter_pending = False
        self._toc_filter_due = 0.0
        # 隐藏控件全屏阅读 / 查找结果列表状态
        self._immersive = False
        self._find_open = False
        self._find_pending = False
        self._find_due = 0.0
        self._find_term = ""
        self._find_results = []
        self._find_capped = False
        self._find_last_term = ""
        self._find_suppress = 0
        self._focus_cid = 0
        # 文档加载完成后「焦点应交给正文区」的待办。程序启动时不抢前台，
        # 窗口未激活时 SetFocus 只设本线程局部焦点，用户切过去会被 Windows
        # 重新分配给工具栏第一个按钮；等 WM_ACTIVATE 后再交付才能真正生效。
        self._focus_body_pending = False
        self._menuh = 0
        self.hmenu = None
        self._recent_paths = []
        self._menu_bookmarks = []
        self._jump_to = None
        # 朗读：档位/语音库持久化，快捷键可自定义
        self.speech = SpeechClient()
        self.speech.on_notice = self._on_speech_notice
        self.speech.on_seg = self._on_speech_seg
        self._speech_notice = ""
        # 朗读进度（全书正文绝对偏移）：seg 事件回主线程后写入，
        # 退出/停止/定时器都从这里取，保证朗读与读屏光标是同一个位置。
        self._speech_seg_off = 0
        self._speech_seg_applied = -1
        self._speech_follow = False        # 光标是否跟随内置朗读
        self._speech_follow_final = False  # 停止后等最后一次位置应答
        self.speech.rate = self.speech.clamp_rate(
            self.settings.get("speech_rate", 20))
        self.speech.voice_id = str(self.settings.get("speech_voice", ""))
        # 老用户之前选的可能是系统语音。微软自然语音现在内置可用，
        # 首次升级自动切到「微软晓晓」一次；之后用户手动选过就不再干预。
        if (not self.settings.get("speech_edge_default")
                and not self.speech.voice_id.startswith("edge:")):
            self.settings["speech_edge_default"] = True
            self.speech.voice_id = "edge:zh-CN-XiaoxiaoNeural"
            self.settings["speech_voice"] = self.speech.voice_id
        # 是否正在朗读正文（而非短提示）。切换语音库/语速时，只有朗读正文
        # 才需要就地热切换；新版用一条 retune 指令完成，不再有定时器、
        # 提示音、重读全文，因此无需防抖与合并状态。
        self._speech_is_body = False
        # 朗读位置与朗读前校对的状态（详见 _save_speech_pos / _polish_speech）
        self._speech_src_len = 0          # 全书正文长度（不含书名标题，绝对坐标）
        self._speech_base_off = 0         # 本次朗读起点在全书正文里的绝对偏移
        self._speech_pos_count = 0        # 定时器计数，用来每 2 秒问一次位置
        self._polish_cache = (None, None)
        self._polish_deep = None          # (key, 已校对全文)：后台算好后放这里
        self._polish_job_for = ""         # 已经为哪本书起过后台校对
        self._polish_busy = False
        self.hotkeys = dict(self.settings.get("speech_hotkeys", {}))
        self._hotkey_ids = {}
        self.f_base = make_font(13)
        self.f_big = make_font(16, True)
        self.f_small = make_font(12)
        self._build()

    def _build(self):
        _diag.mark("reader._build start")
        hInst = win32gui.GetModuleHandle(None)
        icon = load_app_icon()
        wc = win32gui.WNDCLASS()
        wc.hInstance = hInst
        wc.lpszClassName = "MoxiangReader"
        wc.lpfnWndProc = self.wnd_proc
        wc.hbrBackground = win32con.COLOR_WINDOW + 1
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        if icon:
            wc.hIcon = icon
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error as _e:
            _diag.swallow(_e, "moxiang_reader.py:1281")

        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_CONTROLPARENT, "MoxiangReader",
            # 主窗口标题简洁为「阅读窗口」，不带版本号与品牌名。
            READER_WINDOW_TITLE,
            win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
            80, 60, self.WIN_W, self.WIN_H, 0, 0, hInst, None)
        if icon:
            for which in (1, 0):   # ICON_BIG / ICON_SMALL
                _user32.SendMessageW(self.hwnd, win32con.WM_SETICON, which, icon)
        # 资源管理器把图片拖到空白页：整窗口接受 WM_DROPFILES。
        try:
            _daf = ctypes.windll.shell32.DragAcceptFiles
            _daf.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _daf(self.hwnd, 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:1298")
        # 品牌化标题栏（纯视觉：不改控件/焦点/读屏树；高对比度交还系统）
        _apply_titlebar_brand(self.hwnd)
        self._build_menu()
        _diag.mark("reader.menu done")
        # 菜单栏会吃掉客户区顶部 SM_CYMENU 像素，全部子控件整体下移
        self._menuh = ctypes.windll.user32.GetSystemMetrics(15)  # SM_CYMENU
        self._build_controls()
        _diag.mark("reader.controls done")
        self._center()
        ctypes.windll.user32.SetTimer(self.hwnd, 1, 100, None)
        # 启动后 3.5 秒再自动检查更新：等窗口与正文都就绪，不拖慢启动；
        # 是否检查由「设置 → 常规 → 启动时自动检查更新」决定。
        ctypes.windll.user32.SetTimer(self.hwnd, 5, 3500, None)
        # 阅读进度定时保存：每 5 秒记录一次「已读百分之多少」到书库，
        # 读屏在书库里能实时读到进度（退出/换书时也会再存一次）。
        ctypes.windll.user32.SetTimer(self.hwnd, 6, 5000, None)
        self._register_speech_hotkeys()
        # 通知区域图标：主界面按 Esc 隐藏窗口，内置朗读在后台继续。
        # 托盘菜单按当前主菜单逐项复制，含「文件 → 退出」，光标可找到退出。
        self.tray = tray.Tray(
            self.hwnd, self, "墨香电子书",
            icon_path=str(Path(__file__).parent / "ebook_reader.ico"),
            notify=lambda t: uia_notify(self.hwnd, t),
            on_restore=lambda: self._status("窗口已恢复。"),
            # 3.0 合并版唯一托盘要保留「转换完成后关机」勾选能力。
            shutdown_after=bool(getattr(self, "_suite_mode", False)))
        # 统一手机入口网关：程序启动即常驻实时识别/单文件转换服务 + 注册 +
        # 心跳 + 尝试绑定 8765。托盘隐藏/关引导页不停；仅真退出 stop()。
        self.WM_APP_LIVE_TEXT = WM_APP_LIVE_TEXT
        try:
            import moxiang_gateway_binding as gbind
            self._gw_binding = gbind.GatewayBinding(
                self, "reader",
                notify_live=self._live_notify,
                on_connect=self._live_connected)
            # 合并版由隐藏的转换界面统一清理一次三个中转目录，这里不重复删；
            # 单独启动阅读器时才由自己后台清理。
            _cleanup = (lambda: data.cleanup_phone_artifacts(self.settings)
                        ) if not getattr(self, "_suite_mode", False) else None
            gbind.start_deferred(
                self._gw_binding, cleanup=_cleanup,
                on_error=lambda e: self._status("手机网关接入失败：%s" % str(e)[:80]))
        except Exception as e:
            self._gw_binding = None
            self._status("手机网关接入失败：%s" % str(e)[:80])
        try:
            # 只用 SW_SHOWNORMAL 显示窗口，不调用 SetForegroundWindow：
            # 后者会通过 Shell 激活窗口并涉及 COM，在部分环境下触发
            # RPC_E_CANTCALLOUT_ININPUTSYNCCALL (0x8001010d) 使进程崩溃。
            # 用户点击窗口即可获得前台，且启动时不抢焦点对读屏更友好。
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            # 正文区是唯一的 Tab 停靠控件，窗口一激活 Windows 就会把焦点
            # 交给它；这里再投递一次兜底，覆盖「冷启动窗口尚未成为前台」
            # 的情况，确保打开即位于可阅读的正文区，无需按 Tab 切换。
            self._focus_body_pending = True
            win32gui.PostMessage(self.hwnd, WM_APP_FOCUS_BODY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:1348")
        # 3.6.15：重型解析/网关模块在窗口出现后再热，冷启动先出界面；
        # 定时器 7 在消息循环开始后一次性执行。
        ctypes.windll.user32.SetTimer(self.hwnd, 7, 60, None)

    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0, font=None, tabstop=True):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        y += getattr(self, "_menuh", 0)
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, style | base, x, y, w, h,
            self.hwnd, cid, win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, int(font or self.f_base), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:1362")
        return hwnd

    def _build_controls(self):
        I = ID
        # 顶部工具栏。这些按钮一律不设 WS_TABSTOP：工具栏功能全部收进
        # 标准菜单栏（Alt + 助记符 / 方向键 / 回车）与快捷键，正文区成为
        # 唯一的 Tab 停靠控件。窗口一激活，Windows 就把键盘焦点交给正文区，
        # 读屏「从当前位置开始朗读」无需再按 Tab 切换，也不会被工具栏抢走。
        # 鼠标点击、Ctrl+F 聚焦查找框（直接 SetFocus）均不受影响。
        # 统一图标形状（打开=文件夹、查找=放大镜、暂停/继续/停止等），
        # 纯视觉：_apply_a11y 里同名 name 保持原来的纯中文，读屏描述不变。
        self._ctl("Button", "📂 打开(O)", 16, 12, 100, 32, I["open"], win32con.BS_PUSHBUTTON,
                  font=self.f_big, tabstop=False)
        self._ctl("Button", "➕ 增大字号", 124, 12, 80, 32, I["fontup"],
                  win32con.BS_PUSHBUTTON, tabstop=False)
        self._ctl("Button", "➖ 减小字号", 212, 12, 80, 32, I["fontdown"],
                  win32con.BS_PUSHBUTTON, tabstop=False)
        self._ctl("Static", "查找：", 302, 18, 50, 24, 900, win32con.SS_LEFT, font=self.f_small)
        self._ctl("Edit", "", 354, 14, 190, 28, I["findedit"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_CLIENTEDGE, font=self.f_small,
                  tabstop=False)
        self._ctl("Button", "🔍 查找下一个", 550, 12, 110, 32, I["findbtn"],
                  win32con.BS_PUSHBUTTON, tabstop=False)
        self._ctl("Button", "⛶ 隐藏控件", 666, 12, 118, 32, I["immersive"],
                  win32con.BS_PUSHBUTTON, tabstop=False)
        self._ctl("Static", "Alt 菜单栏｜Ctrl+F 查找",
                  790, 18, 190, 24, 901, win32con.SS_LEFT, font=self.f_small, tabstop=False)
        # 3.0 合并版「当前任务进度」区：没有转换任务时保持阅读界面原样，
        # 转换进行中与 901 同一位置换成转换进度文字，并在状态栏右侧给出
        # 暂停 / 继续 / 停止按钮（键盘等价操作在 Alt → 转换(&C) 菜单里）。
        tk = self._ctl("Static", "转换进度：就绪", 790, 18, 196, 24,
                       I["tasktext"], win32con.SS_LEFT, font=self.f_small,
                       tabstop=False)
        win32gui.ShowWindow(tk, win32con.SW_HIDE)

        # 阅读区：只读 RichEdit。
        # 注意 1：绝不能在创建样式里带 ES_READONLY —— 实测该样式会让 RichEdit
        #         完全不渲染 \pict 嵌入图片。
        # 注意 2：真正生效的 EM_SETREADONLY(0x00CF) 若在 RTF 载入前设置，
        #         同样会让图片消失；载入后设置则不影响。
        # 因此只读完全交给 stream_in_rtf()：载入前解除、载入后设置。
        rich = self._ctl(
            RICHEDIT_CLASS, "", 16, 54, 968, 640, I["rich"],
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_TABSTOP |
            win32con.ES_MULTILINE | win32con.ES_AUTOVSCROLL |
            win32con.WS_VSCROLL | win32con.WS_HSCROLL,
            win32con.WS_EX_CLIENTEDGE, tabstop=False)
        win32gui.SendMessage(rich, win32con.EM_LIMITTEXT, 0x7FFFFFFF, 0)

        # 进度条
        self._ctl("msctls_progress32", "", 16, 702, 700, 16, I["progress"], 0,
                  win32con.WS_EX_CLIENTEDGE, tabstop=False)

        # 状态栏：用 Static 原生控件，WM_SETTEXT 可更新且读屏可读
        self._ctl("Static", "就绪。按 Alt 键或 F10 打开菜单，Ctrl+O 打开电子书。",
                  16, 722, 700, 26, I["status"],
                  win32con.SS_LEFT | win32con.SS_NOTIFY,
                  font=self.f_small, tabstop=False)
        for cid, label, x in ((I["btn_pause"], "⏸ 暂停(&P)", 724),
                              (I["btn_resume"], "▶ 继续(&R)", 812),
                              (I["btn_stop"], "⏹ 停止(&T)", 900)):
            b = self._ctl("Button", label, x, 720, 84, 30, cid,
                          win32con.BS_PUSHBUTTON, font=self.f_small,
                          tabstop=False)
            win32gui.ShowWindow(b, win32con.SW_HIDE)

        # 目录面板：顶部过滤框 + 系统标准 SysTreeView32，默认隐藏
        lab = self._ctl("Static", "过滤：", 16, 54, 50, 28, I["toclab"],
                        win32con.SS_LEFT | win32con.SS_CENTERIMAGE,
                        font=self.f_small, tabstop=False)
        win32gui.ShowWindow(lab, win32con.SW_HIDE)
        flt = self._ctl("Edit", "", 68, 52, 248, 28, I["tocfilter"],
                        win32con.ES_AUTOHSCROLL, win32con.WS_EX_CLIENTEDGE,
                        font=self.f_small, tabstop=True)
        win32gui.ShowWindow(flt, win32con.SW_HIDE)
        toc = self._ctl("SysTreeView32", "", 16, 88, 300, 606, I["toc"],
                        TVS_HASBUTTONS | TVS_HASLINES | TVS_LINESATROOT |
                        TVS_SHOWSELALWAYS,
                        win32con.WS_EX_CLIENTEDGE, font=self.f_base, tabstop=True)
        win32gui.ShowWindow(toc, win32con.SW_HIDE)

        # 查找结果面板：左侧标签 + 系统标准 ListBox，默认隐藏
        flab = self._ctl("Static", "查找结果", 16, 54, 300, 28, I["findlab"],
                         win32con.SS_LEFT | win32con.SS_CENTERIMAGE,
                         font=self.f_small, tabstop=False)
        win32gui.ShowWindow(flab, win32con.SW_HIDE)
        flist = self._ctl("ListBox", "", 16, 88, 300, 606, I["findlist"],
                          win32con.LBS_NOTIFY | win32con.LBS_NOINTEGRALHEIGHT |
                          win32con.WS_VSCROLL,
                          win32con.WS_EX_CLIENTEDGE, font=self.f_small,
                          tabstop=True)
        win32gui.ShowWindow(flist, win32con.SW_HIDE)
        self._apply_a11y()

    def _apply_a11y(self):
        """主窗口控件自动化属性：名称、帮助文本、快捷键（标准动态注解）。"""
        import moxiang_a11y as a11y
        I = ID
        rows = (
            (I["open"], "打开(O)", "打开电子书。", "Ctrl+O"),
            (I["fontup"], "增大字号", "增大字号。", "Ctrl+="),
            (I["fontdown"], "减小字号", "减小字号。", "Ctrl+-"),
            (900, None, "说明文字：查找。", None),
            (I["findedit"], "查找内容",
             "查找内容。输入文字后显示结果列表；回车直接阅读第一处，"
             "向下方向键进入结果列表，Esc 关闭查找。", "Ctrl+F"),
            (I["findbtn"], "查找下一个", "查找下一个匹配处（F3）。", None),
            (I["immersive"], "隐藏控件（全屏阅读）",
             "隐藏工具栏和状态栏，全屏显示正文，便于专注阅读；"
             "按 Esc 或 F11 显示控件，也可把鼠标移到屏幕顶端恢复。", "F11"),
            (901, None, "说明文字：菜单与查找快捷键。", None),
            (I["findlab"], None, "说明文字：查找结果数量。", None),
            (I["findlist"], "查找结果",
             "列表：正文查找结果。上下方向键选择，回车或双击跳到该处开始阅读，"
             "Esc 关闭查找并回到正文；跳到结果后会自动清空查找框。", None),
            (I["tasktext"], "当前任务进度",
             "状态：显示当前正在进行的转换任务进度；没有转换任务时隐藏。", None),
            (I["btn_pause"], "暂停(&P)",
             "按钮：暂停转换。键盘等价操作在 Alt 菜单的转换菜单里。", None),
            (I["btn_resume"], "继续(&R)",
             "按钮：继续转换。键盘等价操作在 Alt 菜单的转换菜单里。", None),
            (I["btn_stop"], "停止(&T)",
             "按钮：停止转换。键盘等价操作在 Alt 菜单的转换菜单里。", None),
            (I["rich"], "阅读正文", BODY_HINT, None),
            (I["progress"], "处理进度",
             "进度条：显示打开、识别、导出等后台任务的完成百分比；"
             "数值随进度更新，读屏可直接读取。", None),
            (I["status"], None, "状态：显示当前操作结果与提示。", None),
            (I["toc"], "目录",
             "树状列表：本书目录。前两条是跳到上一章、跳到下一章。"
             "上下方向键选择章节，左右方向键展开或折叠，回车或空格跳转到该章，"
             "直接输入一个字可跳到下一个以该字开头的章节，F4 进入过滤框，"
             "Ctrl 加上下方向键切换上一章下一章，F6 回到当前章，"
             "Esc 关闭目录并回到正文，Home / End 跳到首尾。"
             "正在阅读的章节标题后带「当前章」。", "F5"),
            (I["toclab"], None, "说明文字：目录过滤。", None),
            (I["tocfilter"], "过滤目录",
             "输入框：输入关键字即时过滤章节列表，并播报匹配条数。"
             "按向下方向键或回车进入结果列表，Esc 清空过滤并回到列表。",
             None),
        )
        for cid, name, help_text, shortcut in rows:
            h = self.hwnds.get(cid)
            if h:
                a11y.annotate(h, name=name, help_text=help_text,
                              shortcut=shortcut)

    # ---------------- 标准 Windows 菜单栏 ----------------
    def _build_menu(self):
        self._refresh_menus()

    def _refresh_menus(self):
        """（重新）构建整个菜单栏，包含动态「最近打开」与「书签」子菜单。

        全部用 CreateMenu / AppendMenu 创建，由系统负责 Alt / F10 激活、
        助记符、方向键导航与读屏朗读，程序不做任何自绘。
        """
        lib = data.load_library()
        self._recent_paths = [str(it.get("path", "")) for it in lib.get("recent", [])][:10]
        self._menu_bookmarks = data.all_bookmarks()[:12]

        if self.hmenu:
            try:
                win32gui.SetMenu(self.hwnd, 0)
                win32gui.DestroyMenu(self.hmenu)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:1507")
            self.hmenu = None

        m = win32gui.CreateMenu()

        # 文件(&F)
        fm = _menu_pop()
        _menu_item(fm, MID_FILE_OPEN, "打开电子书(&O)...\tCtrl+O")
        _menu_item(fm, MID_FILE_PASTE_IMAGE, "粘贴图片(&V)\tCtrl+V")
        if self.settings.get("show_recent", True):
            recent = _menu_pop()
            if self._recent_paths:
                for i, p in enumerate(self._recent_paths):
                    _menu_item(recent, MID_RECENT_BASE + i, "&%d %s" % (i + 1, Path(p).name))
            else:
                _menu_item(recent, 0, "（暂无最近打开的书）", grayed=True)
            _menu_submenu(fm, recent, "最近打开(&R)")
        _menu_sep(fm)
        _menu_item(fm, MID_LIB_ADD, "把当前书加入收藏夹(&A)")
        _menu_sep(fm)
        # 导出：一个「另存为」对话框，保存类型下拉里列出全部 13 种格式。
        # 旧版是 13 项子菜单，既啰嗦又因命令编号与「最近打开」重叠而跳到别的书。
        _menu_item(fm, MID_EXPORT_AS, "导出为(&E)...")
        _menu_item(fm, MID_PHONE_CONNECT, "连接手机(&M)...\tF9")
        _menu_sep(fm)
        _menu_item(fm, MID_FILE_EXIT, "退出(&X)\tAlt+F4")
        _menu_submenu(m, fm, "文件(&F)")

        # 视图(&V)
        vm = _menu_pop()
        _menu_item(vm, MID_VIEW_FONTUP, "增大字号(&I)\tCtrl+=")
        _menu_item(vm, MID_VIEW_FONTDOWN, "减小字号(&D)\tCtrl+-")
        # 显示方式两项互斥单选：页内连续（默认，读屏一路连读）／书页翻页。
        # 旧的「纯文本流」显示已移除，页内连续就是它的替代，只是多了原书排版。
        _paged = str(self.settings.get("page_view", "flow")) == "page"
        _menu_item(vm, MID_VIEW_FAITHFUL, "页内连续(&C)", checked=not _paged)
        _menu_item(vm, MID_VIEW_PAGED, "书页翻页(&P)", checked=_paged)
        _menu_sep(vm)
        _menu_item(vm, MID_VIEW_TOP, "跳到开头(&T)\tCtrl+Home")
        _menu_item(vm, MID_VIEW_BOTTOM, "跳到结尾(&E)\tCtrl+End")
        _menu_sep(vm)
        _menu_item(vm, MID_VIEW_FIND, "查找(&F)...\tCtrl+F")
        _menu_item(vm, MID_VIEW_FINDNEXT, "查找下一个(&N)\tF3")
        _menu_sep(vm)
        # 图片输入：识别文字的同时在屏幕上显示原图，F7 随时呼出/关闭。
        _img_doc = bool(getattr(self, "current_path", None)) and (
            str(self.current_path).lower().endswith(
                tuple(getattr(core, "IMAGE_INPUT_EXTS", ()))))
        _menu_item(vm, MID_VIEW_IMAGE, "显示原图(&G)...\tF7",
             checked=bool(getattr(self, "_image_viewer", None)
                          and self._image_viewer.visible),
             grayed=not _img_doc)
        _iv_full = getattr(self, "_image_viewer", None)
        _menu_item(vm, MID_VIEW_IMAGE_FULL, "原图全屏(&Q)...\tF11",
             checked=bool(_iv_full and _iv_full.fullscreen),
             grayed=not (_img_doc and _iv_full and _iv_full.visible))
        _menu_sep(vm)
        _menu_item(vm, MID_VIEW_TOC, "目录(&C)...\tF5",
             grayed=not getattr(self, "_toc_items", None))
        _menu_item(vm, MID_VIEW_TOC_CUR, "回到当前章(&U)\tF6",
             grayed=not getattr(self, "_toc_items", None))
        _menu_item(vm, MID_VIEW_IMMERSIVE, "隐藏控件全屏阅读(&H)\tF11",
             checked=bool(getattr(self, "_immersive", False)),
             grayed=not bool(getattr(self, "current_path", None)))
        _menu_sep(vm)
        # 编辑识别文字：扫描版 PDF 与单张图片可编辑，结果写入 OCR 编辑覆盖缓存。
        _ocr_editable = bool(getattr(self, "_ocr_editable", False))
        _menu_item(vm, MID_EDIT_TEXT, "编辑识别文字(&E)...\tCtrl+E",
             grayed=not _ocr_editable)
        _menu_item(vm, MID_PHONE_CONNECT, "连接手机(&K)...\tF8")
        _menu_item(vm, MID_VIEW_STOP, "停止后台识别(&S)\tCtrl+Q",
             grayed=not getattr(self, "loading", False))
        _menu_submenu(m, vm, "视图(&V)")

        # 朗读(&P)：内置语音朗读，快捷键可在设置中自定义
        pm = _menu_pop()
        toggle_key = self.hotkeys.get("toggle", "Ctrl+P")
        _menu_item(pm, MID_SPEECH_TOGGLE,
             ("停止朗读(&S)\t" if self.speech.speaking else "朗读正文(&R)\t")
             + toggle_key)
        rateup_key = self.hotkeys.get("rate_up", "Ctrl+Shift+Up")
        ratedn_key = self.hotkeys.get("rate_down", "Ctrl+Shift+Down")
        _menu_item(pm, MID_SPEECH_RATEUP, "语速加快(&U)\t" + rateup_key)
        _menu_item(pm, MID_SPEECH_RATEDN, "语速减慢(&D)\t" + ratedn_key)
        voicen_key = self.hotkeys.get("voice_next", "Ctrl+Shift+Right")
        voicep_key = self.hotkeys.get("voice_prev", "Ctrl+Shift+Left")
        _menu_item(pm, MID_SPEECH_VOICEN, "下一个语音库(&N)\t" + voicen_key)
        _menu_item(pm, MID_SPEECH_VOICEP, "上一个语音库(&V)\t" + voicep_key)
        _menu_sep(pm)
        # 语音库动态列表（全部已安装语音，含 SAPI 与 OneCore）
        voices = self.speech.voices_by_id()
        if voices:
            for i, v in enumerate(voices):
                mark = "● " if v.get("id") == self.speech.voice_id else "   "
                _menu_item(pm, MID_SPEECH_VOICE_BASE + i,
                     mark + v.get("name", "语音"))
        else:
            _menu_item(pm, 0, "（未检测到语音库）", grayed=True)
        _menu_sep(pm)
        _menu_item(pm, MID_SPEECH_RELOAD, "重新扫描语音库(&S)")
        _menu_item(pm, MID_SPEECH_VOICETEST, "语音库试听(&T)…")
        _menu_submenu(m, pm, "朗读(&P)")

        # 书签(&K)
        bm = _menu_pop()
        _menu_item(bm, MID_BM_ADD, "在此处添加书签(&A)\tCtrl+D")
        _menu_item(bm, MID_BM_MANAGE, "管理书签(&M)...\tCtrl+B")
        _menu_sep(bm)
        if self._menu_bookmarks:
            for i, (p, pos, label, tm) in enumerate(self._menu_bookmarks):
                _menu_item(bm, MID_BOOKMARK_BASE + i,
                     "%s ｜ %d ｜ %s" % (Path(p).name, pos, label[:16]))
        else:
            _menu_item(bm, 0, "（还没有书签）", grayed=True)
        _menu_submenu(m, bm, "书签(&K)")

        # 笔记(&N)：全部走原生菜单 + 助记符 + 快捷键，读屏可逐项朗读。
        # 不新增任何自绘控件，也不改动正文 RichEdit 的焦点与选区模型。
        nm = _menu_pop()
        _menu_item(nm, MID_NOTE_ADD, "为选中文本写笔记(&W)...\tCtrl+N")
        _menu_item(nm, MID_NOTE_EXCERPT, "摘录选中文本(&X)\tCtrl+J")
        _menu_sep(nm)
        _menu_item(nm, MID_NOTE_MANAGE, "管理笔记与摘录(&M)...\tCtrl+M")
        _menu_item(nm, MID_NOTE_EXPORT, "导出笔记与摘录(&E)...")
        _menu_sep(nm)
        _menu_item(nm, MID_NOTE_STATS, "阅读统计(&S)...")
        _menu_submenu(m, nm, "笔记(&N)")

        # 书库(&L)
        lm = _menu_pop()
        _menu_item(lm, MID_LIB_OPEN, "打开书库(&L)...\tCtrl+L")
        _menu_item(lm, MID_LIB_FAVORITES, "收藏夹(&F)...")
        _menu_item(lm, MID_LIB_FOLDER, "打开书库文件夹(&D)")
        _menu_sep(lm)
        # 书库与最近打开是两个独立列表：当前书无论是否在书库，都能在这里
        # 手动加入 / 移除，无需改动设置。类似微信读书/苹果图书的收藏语义。
        if self.current_path and data.in_library(self.current_path):
            _menu_item(lm, MID_LIB_UNLIB, "从书库中移除(&M)")
        else:
            _menu_item(lm, MID_LIB_TO_LIB, "加入书库(&I)")
        _menu_submenu(m, lm, "书库(&L)")

        # 3.0 合并版：转换界面入口只放在 Alt 菜单栏上，主界面不放入口按钮。
        # 菜单项同时是工具栏上转换进度控制按钮的键盘等价操作。
        if getattr(self, "_suite_mode", False):
            cm = _menu_pop()
            _menu_item(cm, MID_SUITE_CONVERTER, "打开转换界面(&O)...")
            _menu_sep(cm)
            _menu_item(cm, MID_SUITE_PAUSE, "暂停转换(&P)")
            _menu_item(cm, MID_SUITE_RESUME, "继续转换(&R)")
            _menu_item(cm, MID_SUITE_STOP, "停止转换(&T)")
            _menu_submenu(m, cm, "转换(&C)")

        # 设置(&S)
        sm = _menu_pop()
        _menu_item(sm, MID_SET_OPTIONS, "选项(&O)...（选项卡）")
        _menu_sep(sm)
        _menu_item(sm, MID_SET_ASSOC, "注册文件关联(&R)")
        _menu_item(sm, MID_SET_UNASSOC, "取消文件关联(&U)")
        _menu_item(sm, MID_SET_RMENU, "右键菜单直接显示（经典样式）：%s"
             % ("已开启" if data.classic_menu_enabled() else "已关闭"))
        _menu_sep(sm)
        _menu_item(sm, MID_SET_REOPEN, "启动时自动打开上次的书(&L)",
             checked=bool(self.settings.get("reopen_last_book", False)))
        _menu_sep(sm)
        _menu_item(sm, MID_SET_PORTABLE, "创建绿色便携版(&P)...")
        if getattr(data, "PORTABLE", False):
            _menu_item(sm, MID_SET_INSTALL, "安装到本机(&I)...")
        _menu_submenu(m, sm, "设置(&S)")

        # 帮助(&H)
        hm = _menu_pop()
        _menu_item(hm, MID_HELP_DOC, "帮助文档(&D)...\tF1")
        _menu_item(hm, MID_HELP_KEYS, "快捷键说明(&K)")
        _menu_item(hm, MID_HELP_INTRO, "功能介绍与开源声明(&I)...")
        _menu_item(hm, MID_HELP_ABOUT, "关于%s(&A)..." % data.APP_NAME)
        _menu_sep(hm)
        _menu_item(hm, MID_HELP_UPDATE, "检查更新(&U)...")
        _menu_item(hm, MID_HELP_HOME, "项目主页与下载(&G)...")
        _menu_sep(hm)
        _menu_item(hm, MID_HELP_DONATE, "打赏作者(&T)...（自愿赞赏 · 微信 / 支付宝收款码）")
        _menu_submenu(m, hm, "帮助(&H)")

        self.hmenu = m
        if getattr(self, "_immersive", False):
            # 隐藏控件全屏阅读期间菜单栏保持摘除；退出时重建并挂回。
            try:
                win32gui.SetMenu(self.hwnd, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:immersive_setmenu")
        else:
            win32gui.SetMenu(self.hwnd, m)
            win32gui.DrawMenuBar(self.hwnd)

    def _center(self):
        try:
            sw = win32gui.GetSystemMetrics(0)
            sh = win32gui.GetSystemMetrics(1)
            _, _, w, h = win32gui.GetWindowRect(self.hwnd)
            win32gui.SetWindowPos(self.hwnd, 0, (sw - w) // 2, (sh - h) // 2,
                                  w, h, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:1712")

    # ---------------- 全局朗读热键 ----------------
    def _register_speech_hotkeys(self):
        return _rsp._ReaderSpeechMixin._register_speech_hotkeys(self)


    def _dispatch_hotkey(self, cid):
        """执行朗读快捷键命令，并对同一命令做 120ms 去重。

        全局热键（WM_HOTKEY）与窗口内兜底（WM_KEYDOWN）在部分环境下会
        对同一次按键各触发一次；朗读是「切换」语义，连触发两次等于没按。
        这里以时间为闸门，保证一次物理按键只产生一次效果。
        """
        now = time.time()
        last = getattr(self, "_hotkey_last", {})
        if now - last.get(cid, 0.0) < 0.12:
            return
        last[cid] = now
        self._hotkey_last = last
        self._on_menu(cid)

    def _unregister_speech_hotkeys(self):
        return _rsp._ReaderSpeechMixin._unregister_speech_hotkeys(self)


    # ---------------- 窗口过程 ----------------
    def wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_DROPFILES:
                # 只接图片；文字一律追加到已有识别文字末尾，不写图片文件名。
                try:
                    paths = _drop_paths(wparam)
                    if paths:
                        self._accept_image_paths(paths, '拖拽')
                    ctypes.windll.shell32.DragFinish(ctypes.c_void_p(wparam))
                except Exception:
                    _log_exception('drop_files')
                return 0
            if msg == tray.WM_TRAY:
                return self.tray.handle(wparam, lparam)
            if msg == tray.WM_TRAY_RESTORE:
                # 桌面快捷方式 / 第二个实例：恢复已隐藏窗口，不新开实例
                self.tray.restore()
                return 0
            if msg == win32con.WM_APP + 1:
                # 语音库列表异步加载完成 / 切换快捷键后，刷新朗读菜单。
                # 连续按键只排队一次，避免每次都同步重建整套菜单拖慢热键。
                self._menu_refresh_queued = False
                self._build_menu()
                return 0
            if msg == WM_APP_VOICE_TEST:
                # --voice-test：语音库加载完成后自动弹出试听窗口，供实机测试。
                # 已有实例收到的是同一个消息，单实例语义不变。
                self.show_voice_test()
                return 0
            if msg == WM_APP_LIVE_TEXT:
                # 手机相机实时识别：服务线程认出文字 / 算出方向提示后投递，
                # 只有主线程能碰 RichEdit 与读屏播报。
                try:
                    self._drain_live_text()
                except Exception:
                    _log_exception("live_text")
                return 0
            if msg == WM_APP_LIVE_SESSION:
                # 手机浏览器打开实时识别页：服务线程只投递，会话建立交给主线程。
                try:
                    if wparam:
                        self._live_stopped = False
                    self._ensure_live_session()
                except Exception:
                    _log_exception("live_session")
                return 0
            if msg == WM_APP_BATCH_OCR:
                # 多选图片批量识别：只有主线程能碰 RichEdit、原图窗口与读屏播报。
                try:
                    self._drain_batch_ocr()
                except Exception:
                    _log_exception("batch_ocr")
                return 0
            if msg == WM_APP_SPEECH_NOTICE:
                self._status(getattr(self, "_speech_notice", "") or "")
                return 0
            if msg == WM_APP_FOCUS_BODY:
                # 窗口激活后延迟到消息队列里再交付焦点：此时 Windows 已完成
                # 默认焦点分配，SetFocus 到正文区不会再被覆盖。
                self._deliver_body_focus()
                return 0
            if msg == win32con.WM_ACTIVATE:
                # wParam 低字不为 WA_INACTIVE(0) 表示窗口被激活。启动时不抢
                # 前台，冷启动那次 SetFocus 可能失败；用户真正切过来时无条件
                # 再投递一次焦点交付，此刻系统已完成默认焦点分配，最可靠。
                # 不依赖 _focus_body_pending：它可能在冷启动那次已被清零。
                if (wparam & 0xFFFF) != 0:
                    win32gui.PostMessage(hwnd, WM_APP_FOCUS_BODY, 0, 0)
                return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
            if msg == WM_APP_OPEN_FILE:
                # 另一个实例转交过来的书：读走临时文件并打开，随后删掉。
                try:
                    hp = _handoff_path()
                    path, want_export = "", False
                    if os.path.isfile(hp):
                        with open(hp, "r", encoding="utf-8") as f:
                            raw = f.read().strip()
                        try:
                            os.unlink(hp)
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_reader.py:1880")
                        # 首行是动作（OPEN/EXPORT）；旧版只有一行路径。
                        head, _, rest = raw.partition("\n")
                        if head.strip().upper() in ("OPEN", "EXPORT"):
                            want_export = head.strip().upper() == "EXPORT"
                            raw = rest.strip()
                        path = raw
                    if path and os.path.isfile(path):
                        self.open_document(path)
                        if want_export:
                            # 右键「转换」：打开后弹出「导出为」。
                            _request_export_later(self)
                except Exception:
                    _log_exception("open_from_other_instance")
                return 0
            if msg == WM_APP_UPDATE:
                self._show_update_prompt()
                return 0
            if msg == WM_APP_PORTABLE:
                self._portable_finish()
                return 0
            if msg == WM_APP_INSTALL:
                self._install_local_finish()
                return 0
            if msg == WM_HOTKEY:
                action = self._hotkey_ids.get(wparam)
                cid = _SPEECH_CIDS.get(action)
                if cid:
                    self._dispatch_hotkey(cid)
                return 0
            if msg == win32con.WM_COMMAND:
                cid = win32api.LOWORD(wparam)
                code = win32api.HIWORD(wparam)
                if cid >= 5000:
                    # 标准菜单命令（含动态最近打开 / 书签项）
                    self._on_menu(cid)
                else:
                    # 加速键发来的 WM_COMMAND 的 cid 不是控件 ID，
                    # GetDlgItem 会抛异常并把整个命令吞掉；这里直接用 lParam。
                    self._on_command(cid, code, lparam)
                return 0
            if msg == win32con.WM_TIMER:
                if wparam == 7:      # 主窗口出现后再预加载重型模块（仅一次）
                    ctypes.windll.user32.KillTimer(hwnd, 7)
                    _warmup_modules()
                if wparam == 1:
                    try:
                        self._toc_tick()
                    except Exception:
                        _log_exception("toc_tick")
                    try:
                        self._find_tick()
                    except Exception:
                        _log_exception("find_tick")
                    try:
                        self._imm_tick()
                    except Exception:
                        _log_exception("imm_tick")
                if wparam == 2:      # 延迟合并的菜单刷新
                    ctypes.windll.user32.KillTimer(hwnd, 2)
                    self._menu_refresh_queued = False
                    try:
                        self._build_menu()
                    except Exception:
                        _log_exception("menu_refresh_timer")
                elif wparam == 6:    # 阅读进度定时落盘（书库读屏可读百分比）
                    try:
                        self._save_current_position()
                    except Exception:
                        _log_exception("save_progress_timer")
                elif wparam == 5:    # 启动后自动检查更新（只查一次）
                    ctypes.windll.user32.KillTimer(hwnd, 5)
                    try:
                        self._auto_check_update()
                    except Exception:
                        _log_exception("auto_check_update")
                elif wparam == 3:    # 朗读热键被占用时定时重试注册
                    ctypes.windll.user32.KillTimer(hwnd, 3)
                    try:
                        self._register_speech_hotkeys()
                    except Exception:
                        _log_exception("hotkey_retry")
                else:
                    self._poll_pending()
                return 0
            # WM_SYSKEYDOWN / F10 的菜单激活与助记符完全交给系统默认处理
            # （DefWindowProc + 菜单栏），这里不再拦截 Alt+字母。
            if msg == win32con.WM_CLOSE:
                # 3.6.27：正在导出（转换）或还有转换任务在进行时先二次确认：
                # 直接关掉会中断任务。按程序自身导出 / 套件转换任务 / 两者同时
                # 分别给出对应提示，确认过才继续销毁窗口；选「否」保持原样。
                if not getattr(self, "_exit_confirmed", False):
                    exporting = self._export_busy()
                    converting = self._suite_conversion_active()
                    if exporting and converting:
                        if not self._confirm_exit_while_converting(
                                also_exporting=True):
                            return 0
                        self._exit_confirmed = True
                    elif exporting:
                        if not self._confirm_exit_while_exporting():
                            return 0
                        self._exit_confirmed = True
                    elif converting:
                        if not self._confirm_exit_while_converting():
                            return 0
                        self._exit_confirmed = True
                return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
            if msg == win32con.WM_DESTROY:
                # 清理步骤任一异常都不能挡住退出：否则窗口已销毁、WM_QUIT
                # 却没投递，进程会残留在后台，表现为「Alt+F4 关不掉」。
                try:
                    self._save_current_position()
                    self._flush_read_time()
                    # 朗读中也退出的情况：把「念到第几个字」留下来，
                    # 下次打开按 Ctrl+P 就接着念，不再从头开始。
                    if self.speech.speaking:
                        try:
                            self.speech.query_pos()
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_reader.py:1976")
                    self._save_speech_pos()
                    self._close_export()
                    try:
                        self._monitor.close()
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:1982")
                    self._cancel_switch_timer()
                    # 真退出才停止手机局域网服务（隐藏窗口/托盘时服务一直在）。
                    # 网关接入管理器统一停止常驻服务 + 注销注册 + 停网关。
                    _gb = getattr(self, "_gw_binding", None)
                    if _gb:
                        try:
                            _gb.stop()
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_reader.py:1991")
                    for _d in (getattr(self, "_live_dlg", None),
                               getattr(self, "_convert_dlg", None)):
                        try:
                            if (_d is not None and getattr(_d, "svc", None)
                                    and not getattr(_d, "_external_svc", False)):
                                _d.svc.stop()
                        except Exception:
                            pass
                    ctypes.windll.user32.KillTimer(hwnd, 1)
                    try:
                        _iv = getattr(self, "_image_viewer", None)
                        if _iv:
                            _iv.close()
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:2006")
                    self.tray.remove()   # 真退出时移除托盘图标
                    self._unregister_speech_hotkeys()
                    try:
                        self.speech.shutdown()
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:2012")
                except Exception:
                    _log_exception("wnd_proc_destroy")
                win32gui.PostQuitMessage(0)
                return 0
        except Exception:
            _log_exception("wnd_proc")
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _on_command(self, cid, code, ctrl):
        I = ID
        if cid == I["open"] and code in (win32con.BN_CLICKED, 0):
            self.pick_file()
        elif cid == I["fontup"] and code in (win32con.BN_CLICKED, 0):
            self.change_font(2)
        elif cid == I["fontdown"] and code in (win32con.BN_CLICKED, 0):
            self.change_font(-2)
        elif cid == I["findbtn"] and code in (win32con.BN_CLICKED, 0):
            self.find_next()
        elif cid == I["immersive"] and code in (win32con.BN_CLICKED, 0):
            self._imm_toggle()
        elif cid == I["findlist"] and code == LBN_DBLCLK:
            self._find_activate_selected()
        elif cid == I["findlist"] and code == LBN_SELCHANGE:
            self._find_on_list_sel()
        elif cid in (I["btn_pause"], I["btn_resume"], I["btn_stop"]) \
                and code in (win32con.BN_CLICKED, 0):
            self._suite_conv_cmd({I["btn_pause"]: MID_SUITE_PAUSE,
                                  I["btn_resume"]: MID_SUITE_RESUME,
                                  I["btn_stop"]: MID_SUITE_STOP}[cid])
        elif cid == CMD_FIND_FOCUS:
            self._find_focus()
        elif cid == CMD_OPEN_FILE:
            self.pick_file()
        elif cid == CMD_PASTE_IMAGE:
            self._paste_image()
        elif cid == I["findedit"] and code == win32con.EN_CHANGE:
            self._find_changed()
        elif cid == I["findedit"] and code == win32con.EN_SETFOCUS:
            notify_a11y(self.hwnds[I["findedit"]], EVENT_OBJECT_FOCUS)
            if not self._focus_status_silent():
                self._status(FIND_HINT)
        elif cid == I["tocfilter"] and code == win32con.EN_CHANGE:
            # 输入即过滤：延时合并，连续打字只重建一次树
            self._toc_filter_changed()
        elif cid == I["tocfilter"] and code == win32con.EN_SETFOCUS:
            notify_a11y(self.hwnds[I["tocfilter"]], EVENT_OBJECT_FOCUS)
            self._status("目录过滤框。输入关键字即时过滤章节，"
                         "向下方向键进入结果列表，Esc 清空。")
        elif cid == I["rich"] and code == win32con.EN_SETFOCUS:
            notify_a11y(self.hwnds[I["rich"]], EVENT_OBJECT_FOCUS)
            if not self._focus_status_silent():
                self._status(BODY_HINT)

    def _focus_status_silent(self):
        return _rmc._ReaderMiscMixin._focus_status_silent(self)

    def _status(self, text):
        return _rmc._ReaderMiscMixin._status(self, text)

    def _say(self, text, force=True):
        return _rmc._ReaderMiscMixin._say(self, text, force)

    def _say_progress(self, text, interval=5.0):
        return _rmc._ReaderMiscMixin._say_progress(self, text, interval)

    def _progress(self, ratio):
        return _rmc._ReaderMiscMixin._progress(self, ratio)


    # ---------------- 功能 ----------------
    def pick_file(self):
        return _rmc._ReaderMiscMixin.pick_file(self)

    def _get_open_file_name(self):
        return _rmc._ReaderMiscMixin._get_open_file_name(self)


    # ---------------- Ctrl+O 多选图片：逐张追加 + 立即逐张识别 ----------------
    def _cancel_batch(self):
        """换书 / 重新打开时立刻停掉上一批，避免旧批文字灌进新书。"""
        self._batch_active = False

    def _post_batch(self, kind, payload=None):
        return _roc._ReaderOcrMixin._post_batch(self, kind, payload)

    def _drain_batch_ocr(self):
        return _roc._ReaderOcrMixin._drain_batch_ocr(self)

    def open_image_batch(self, paths):
        return _roc._ReaderOcrMixin.open_image_batch(self, paths)

    def _image_doc_active(self):
        return _roc._ReaderOcrMixin._image_doc_active(self)

    def _accept_image_paths(self, paths, source="拖拽"):
        return _roc._ReaderOcrMixin._accept_image_paths(self, paths, source)

    def _paste_image(self):
        return _roc._ReaderOcrMixin._paste_image(self)


    def _batch_worker(self, paths):
        return _rmc._ReaderMiscMixin._batch_worker(self, paths)


    # ---------------- 导出为（一个另存为对话框，含全部格式） ----------------
    def _save_filter(self):
        return _rex._ReaderExportMixin._save_filter(self)

    def _get_save_file_name(self, default_name, default_fmt="epub"):
        return _rex._ReaderExportMixin._get_save_file_name(self, default_name, default_fmt)

    def export_as_dialog(self):
        return _rex._ReaderExportMixin.export_as_dialog(self)

    def export_as(self, fmt="epub"):
        return _rex._ReaderExportMixin.export_as(self, fmt)

    def export_txt(self):
        return _rex._ReaderExportMixin.export_txt(self)

    def _begin_export(self, fmt, path):
        return _rex._ReaderExportMixin._begin_export(self, fmt, path)

    def _start_export_monitor(self, exp, label):
        return _rex._ReaderExportMixin._start_export_monitor(self, exp, label)

    def _update_export_monitor(self, status, ratio, exp):
        return _rex._ReaderExportMixin._update_export_monitor(self, status, ratio, exp)

    def _start_other_export(self, exp, partial=False):
        return _rex._ReaderExportMixin._start_other_export(self, exp, partial)

    def _export_work(self, exp, parts, total):
        return _rex._ReaderExportMixin._export_work(self, exp, parts, total)

    def _export_load_done(self):
        return _rex._ReaderExportMixin._export_load_done(self)

    def _clean_exported_txt_markers(self, exp):
        return _rex._ReaderExportMixin._clean_exported_txt_markers(self, exp)

    def _finish_export(self, exp):
        return _rex._ReaderExportMixin._finish_export(self, exp)

    def _close_export(self, reason=""):
        return _rex._ReaderExportMixin._close_export(self, reason)

    def _export_busy(self):
        return _rex._ReaderExportMixin._export_busy(self)

    def _confirm_exit_while_exporting(self):
        return _rex._ReaderExportMixin._confirm_exit_while_exporting(self)

    def _suite_conversion_active(self):
        return _rex._ReaderExportMixin._suite_conversion_active(self)

    def _confirm_exit_while_converting(self, also_exporting=False):
        return _rex._ReaderExportMixin._confirm_exit_while_converting(
            self, also_exporting)


    def _page_metrics(self):
        return _roc._ReaderOcrMixin._page_metrics(self)


    # ---------------- 原图同屏显示（图片格式输入） ----------------
    def _viewer(self):
        return _rmc._ReaderMiscMixin._viewer(self)

    def _auto_show_original(self, path):
        return _rmc._ReaderMiscMixin._auto_show_original(self, path)


    def _toggle_original_image(self):
        return _roc._ReaderOcrMixin._toggle_original_image(self)


    def open_document(self, path, jump=None):
        return _rdoc._ReaderDocumentMixin.open_document(self, path, jump)

    def _poll_pending(self):
        return _rdoc._ReaderDocumentMixin._poll_pending(self)

    def _stream_poll(self):
        # ReaderApp 不是 mixin 子类，新加的 mixin 方法必须在这里转发，
        # 否则 _poll_pending 里 self._stream_poll() 会 AttributeError，
        # 定时器轮询后半段（含加载完成后的 _apply_document）永远不执行。
        return _rdoc._ReaderDocumentMixin._stream_poll(self)

    def _is_window_active(self):
        return _rdoc._ReaderDocumentMixin._is_window_active(self)

    def _request_body_focus(self):
        return _rdoc._ReaderDocumentMixin._request_body_focus(self)

    def _deliver_body_focus(self):
        return _rdoc._ReaderDocumentMixin._deliver_body_focus(self)

    def _apply_document(self, rtf, meta):
        return _rdoc._ReaderDocumentMixin._apply_document(self, rtf, meta)


    def _resume_speech_if_needed(self):
        return _rsp._ReaderSpeechMixin._resume_speech_if_needed(self)


    def change_font(self, delta):
        return _rmc._ReaderMiscMixin.change_font(self, delta)

    def set_page_view(self, mode):
        return _rmc._ReaderMiscMixin.set_page_view(self, mode)

    def find_next(self):
        return _rmc._ReaderMiscMixin.find_next(self)


    # ---------------- 标准菜单命令 ----------------
    def _live_notify(self):
        return _rlv._ReaderLiveMixin._live_notify(self)

    def _live_connected(self):
        return _rlv._ReaderLiveMixin._live_connected(self)

    def _ensure_live_session(self):
        return _rlv._ReaderLiveMixin._ensure_live_session(self)

    def show_phone_connect(self):
        return _rlv._ReaderLiveMixin.show_phone_connect(self)

    def show_live_ocr(self):
        return _rlv._ReaderLiveMixin.show_live_ocr(self)

    def _after_live_ocr(self, dlg):
        return _rlv._ReaderLiveMixin._after_live_ocr(self, dlg)

    def show_phone_convert(self):
        return _rlv._ReaderLiveMixin.show_phone_convert(self)

    def _after_phone_convert(self, dlg):
        return _rlv._ReaderLiveMixin._after_phone_convert(self, dlg)

    def _append_live_text(self, s):
        return _rlv._ReaderLiveMixin._append_live_text(self, s)

    def _say_live_text(self, text):
        return _rlv._ReaderLiveMixin._say_live_text(self, text)

    def _flush_live_say(self, force=False):
        return _rlv._ReaderLiveMixin._flush_live_say(self, force)

    def _speak_live(self, text):
        return _rlv._ReaderLiveMixin._speak_live(self, text)

    def _start_live_session(self, svc, external=False):
        return _rlv._ReaderLiveMixin._start_live_session(self, svc, external)

    def _on_live_book_changed(self, new_path):
        return _rlv._ReaderLiveMixin._on_live_book_changed(self, new_path)

    def _end_live_session_queue(self):
        return _rlv._ReaderLiveMixin._end_live_session_queue(self)

    def _drain_live_text(self):
        return _rlv._ReaderLiveMixin._drain_live_text(self)

    def _clear_live_text(self):
        return _rlv._ReaderLiveMixin._clear_live_text(self)


    # ---------------- 3.0 合并版：转换界面入口与当前任务进度 ----------------
    def suite_show_converter(self):
        return _rmc._ReaderMiscMixin.suite_show_converter(self)

    def _suite_conv_cmd(self, cid):
        return _rmc._ReaderMiscMixin._suite_conv_cmd(self, cid)

    def suite_progress_update(self, running, paused, text):
        return _rmc._ReaderMiscMixin.suite_progress_update(self, running, paused, text)


    def _on_menu(self, cid):
        I = ID
        if cid == MID_FILE_OPEN:
            self.pick_file()
        elif cid == MID_FILE_PASTE_IMAGE:
            self._paste_image()
        elif MID_RECENT_BASE <= cid < MID_RECENT_BASE + 20:
            i = cid - MID_RECENT_BASE
            if i < len(self._recent_paths):
                p = self._recent_paths[i]
                if os.path.isfile(p):
                    self.open_document(p)
                else:
                    self._status("文件已不存在：" + p)
        elif MID_BOOKMARK_BASE <= cid < MID_BOOKMARK_BASE + 20:
            i = cid - MID_BOOKMARK_BASE
            if i < len(self._menu_bookmarks):
                p, pos, label, tm = self._menu_bookmarks[i]
                if os.path.isfile(p):
                    if self.current_path != p:
                        self.open_document(p, jump=pos)
                    else:
                        self.goto_position(pos)
                else:
                    self._status("书签对应的书已不存在：" + p)
        elif cid == MID_EXPORT_AS:
            self.export_as_dialog()
        elif cid == MID_PHONE_CONVERT:
            self.show_phone_connect()
        elif MID_EXPORT_BASE <= cid < MID_EXPORT_BASE + len(core.OUTPUT_KEYS):
            # 兼容旧命令号（若旧菜单残留）：直接按该格式导出
            self.export_as(core.OUTPUT_KEYS[cid - MID_EXPORT_BASE])
        elif cid == MID_FILE_EXIT:
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
        elif cid == MID_SUITE_CONVERTER:
            self.suite_show_converter()
        elif cid in (MID_SUITE_PAUSE, MID_SUITE_RESUME, MID_SUITE_STOP):
            self._suite_conv_cmd(cid)
        elif cid == MID_VIEW_FONTUP:
            self.change_font(2)
        elif cid == MID_VIEW_FONTDOWN:
            self.change_font(-2)
        elif cid == MID_VIEW_FAITHFUL:
            self.set_page_view("flow")
        elif cid == MID_VIEW_PAGED:
            self.set_page_view("page")
        elif cid == MID_VIEW_TOP:
            self.goto_position(0)
        elif cid == MID_VIEW_BOTTOM:
            self.goto_position(self._text_len())
        elif cid == MID_VIEW_FIND:
            self._find_focus()
        elif cid == MID_VIEW_FINDNEXT:
            self.find_next()
        elif cid == MID_VIEW_IMMERSIVE:
            self._imm_toggle()
        elif cid == MID_VIEW_IMAGE:
            self._toggle_original_image()
        elif cid == MID_VIEW_IMAGE_FULL:
            v = getattr(self, "_image_viewer", None)
            if v is None or not v.visible:
                # 菜单理论上已置灰；保险起见先把原图显示出来再全屏。
                self._auto_show_original(str(getattr(self, "current_path", "") or ""))
                v = getattr(self, "_image_viewer", None)
            if v is not None and v.visible:
                v.toggle_fullscreen()
        elif cid == MID_BM_MANAGE:
            self.show_bookmarks()
        elif cid == MID_VIEW_STOP:
            self._cancel_loading = True
            self._status("正在停止后台识别，已识别的内容会保留。")
        elif cid == MID_EDIT_TEXT:
            self.open_ocr_edit()
        elif cid in (MID_LIVE_OCR, MID_PHONE_CONNECT):
            self.show_phone_connect()
        elif cid == MID_BM_ADD:
            self.add_bookmark_here()
        elif cid == MID_NOTE_ADD:
            self.note_on_selection()
        elif cid == MID_NOTE_EXCERPT:
            self.excerpt_selection()
        elif cid == MID_NOTE_MANAGE:
            self.show_notes()
        elif cid == MID_NOTE_EXPORT:
            self.export_notes()
        elif cid == MID_NOTE_STATS:
            self.show_reading_stats()
        elif cid == MID_LIB_OPEN:
            self.show_library()
        elif cid == MID_LIB_FAVORITES:
            self.show_favorites()
        elif cid == MID_LIB_ADD:
            self.add_favorite_here()
        elif cid == MID_LIB_FOLDER:
            try:
                data.DATA_DIR.mkdir(parents=True, exist_ok=True)
                os.startfile(str(data.DATA_DIR))
                self._status("已在资源管理器中打开书库文件夹。")
            except Exception as e:
                self._status("打开书库文件夹失败：" + str(e))
        elif cid == MID_LIB_TO_LIB:
            # 把当前书加入书库（与最近打开是两个独立列表）
            if self.current_path:
                d = data.load_library()
                if data.add_to_library(d, self.current_path):
                    data.save_library(d)
                    self._status("已把《%s》加入书库。" % Path(self.current_path).name)
                else:
                    self._status("《%s》已在书库中。" % Path(self.current_path).name)
                self._refresh_menus()
        elif cid == MID_LIB_UNLIB:
            # 把当前书从书库移除（最近打开里仍保留）
            if self.current_path:
                d = data.load_library()
                if data.remove_from_library(d, self.current_path):
                    data.save_library(d)
                    self._status("已把《%s》从书库移除。" % Path(self.current_path).name)
                else:
                    self._status("《%s》不在书库中。" % Path(self.current_path).name)
                self._refresh_menus()
        elif cid == MID_VIEW_TOC:
            self._toc_toggle()
        elif cid == MID_VIEW_TOC_CUR:
            self._toc_goto_current()
        elif cid == MID_SET_OPTIONS:
            self.show_settings()
        elif cid == MID_SET_ASSOC:
            ok, msg = data.register_assoc()
            self._status(msg)
        elif cid == MID_SET_UNASSOC:
            ok, msg = data.unregister_assoc()
            self._status(msg)
        elif cid == MID_SET_RMENU:
            self.toggle_classic_menu()
        elif cid == MID_SET_REOPEN:
            self.toggle_reopen_last_book()
        elif cid == MID_SET_PORTABLE:
            self.create_portable_dialog()
        elif cid == MID_SET_INSTALL:
            self.install_to_local_dialog()
        elif cid == MID_HELP_KEYS:
            self.show_keys()
        elif cid == MID_HELP_INTRO:
            self.show_intro()
        elif cid == MID_HELP_ABOUT:
            self.show_about()
        elif cid == MID_HELP_DOC:
            self.show_help_doc()
        elif cid == MID_HELP_UPDATE:
            self.check_for_updates()
        elif cid == MID_HELP_HOME:
            import webbrowser
            from moxiang_updater import REPO_URL, open_link
            open_link(REPO_URL)
            self._status("已在浏览器中打开项目主页。")
        elif cid == MID_HELP_DONATE:
            self.show_donate()
        elif cid == MID_SPEECH_TOGGLE:
            self.toggle_speech()
        elif cid == MID_SPEECH_RATEUP:
            self.speech_rate(1)
        elif cid == MID_SPEECH_RATEDN:
            self.speech_rate(-1)
        elif cid == MID_SPEECH_VOICEN:
            self.speech_voice(1)
        elif cid == MID_SPEECH_VOICEP:
            self.speech_voice(-1)
        elif cid == MID_SPEECH_RELOAD:
            self.reload_voices()
        elif cid == MID_SPEECH_VOICETEST:
            self.show_voice_test()
        elif MID_SPEECH_VOICE_BASE <= cid < MID_SPEECH_VOICE_BASE + 100:
            self.speech_voice_pick(cid - MID_SPEECH_VOICE_BASE)

    # ---------------- 朗读 ----------------
    def _speech_text(self):
        return _rsp._ReaderSpeechMixin._speech_text(self)

    def _announce_speech(self, text):
        return _rsp._ReaderSpeechMixin._announce_speech(self, text)

    def _on_speech_notice(self, message):
        return _rsp._ReaderSpeechMixin._on_speech_notice(self, message)

    def _on_speech_seg(self, off):
        return _rsp._ReaderSpeechMixin._on_speech_seg(self, off)

    def _apply_speech_seg(self):
        return _rsp._ReaderSpeechMixin._apply_speech_seg(self)

        # 不在这里清 _speech_follow：停止后朗读进程可能还会补一次更精确的
        # 位置应答，那时仍要能把光标对齐过去。下一次非正文朗读 / 换书时
        # 会显式关掉跟随，朗读正文时再打开。

    def _speech_body(self, start_off=0):
        return _rsp._ReaderSpeechMixin._speech_body(self, start_off)

    def _speech_start_from_view(self, full, body):
        return _rsp._ReaderSpeechMixin._speech_start_from_view(self, full, body)


    # ---- 朗读前校对（词库 + 可选模型）----
    def _polish_speech(self, text):
        return _rsp._ReaderSpeechMixin._polish_speech(self, text)


    def _polish_tick(self):
        return _rmc._ReaderMiscMixin._polish_tick(self)


    # ---- 朗读位置：记住内置语音库念到哪 ----
    def _speech_pos_key(self):
        return _rsp._ReaderSpeechMixin._speech_pos_key(self)

    def _save_speech_pos(self, force=False):
        return _rsp._ReaderSpeechMixin._save_speech_pos(self, force)

    def _resume_speech_offset(self, body):
        return _rsp._ReaderSpeechMixin._resume_speech_offset(self, body)

    def _speech_caret_for(self, body_off):
        return _rsp._ReaderSpeechMixin._speech_caret_for(self, body_off)

    def _speech_pos_tick(self):
        return _rsp._ReaderSpeechMixin._speech_pos_tick(self)


    def _skip_book_title(self, text):
        return _rmc._ReaderMiscMixin._skip_book_title(self, text)

    def _cancel_switch_timer(self):
        return _rmc._ReaderMiscMixin._cancel_switch_timer(self)

    def _queue_menu_refresh(self):
        return _rmc._ReaderMiscMixin._queue_menu_refresh(self)


    def _speech_switch_now(self, announce):
        return _rsp._ReaderSpeechMixin._speech_switch_now(self, announce)

    def toggle_speech(self):
        return _rsp._ReaderSpeechMixin.toggle_speech(self)

    def _current_voice(self):
        return _rsp._ReaderSpeechMixin._current_voice(self)

    def speech_rate(self, delta):
        return _rsp._ReaderSpeechMixin.speech_rate(self, delta)

    def _switch_voice(self, v):
        return _rsp._ReaderSpeechMixin._switch_voice(self, v)

    def speech_voice(self, delta):
        return _rsp._ReaderSpeechMixin.speech_voice(self, delta)

    def speech_voice_pick(self, index):
        return _rsp._ReaderSpeechMixin.speech_voice_pick(self, index)

    def reload_voices(self):
        return _rsp._ReaderSpeechMixin.reload_voices(self)


    def _auto_check_update(self):
        return _rup._ReaderUpdaterMixin._auto_check_update(self)

    def _show_update_prompt(self):
        return _rup._ReaderUpdaterMixin._show_update_prompt(self)

    def check_for_updates(self):
        return _rup._ReaderUpdaterMixin.check_for_updates(self)

    def create_portable_dialog(self):
        return _rup._ReaderUpdaterMixin.create_portable_dialog(self)

    def _start_portable_build(self, opt):
        return _rup._ReaderUpdaterMixin._start_portable_build(self, opt)

    def _portable_progress(self, done, total, name):
        return _rup._ReaderUpdaterMixin._portable_progress(self, done, total, name)

    def _portable_finish(self):
        return _rup._ReaderUpdaterMixin._portable_finish(self)

    def install_to_local_dialog(self):
        return _rup._ReaderUpdaterMixin.install_to_local_dialog(self)

    def _start_install_local(self):
        return _rup._ReaderUpdaterMixin._start_install_local(self)

    def _install_local_finish(self):
        return _rup._ReaderUpdaterMixin._install_local_finish(self)


    def show_donate(self):
        """帮助 → 打赏作者：打开微信赞赏码与支付宝收款码窗口。"""
        try:
            import moxiang_donate
            moxiang_donate.show_donate_dialog(self.hwnd, data.APP_NAME)
            self._status("打赏窗口已关闭。")
        except Exception as e:
            _log_exception("show_donate")
            self._status("无法打开打赏窗口：%s" % str(e)[:80])

    def _text_len(self):
        return _rno._ReaderNotesMixin._text_len(self)

    def goto_position(self, pos):
        return _rno._ReaderNotesMixin.goto_position(self, pos)

    def _save_current_position(self):
        return _rno._ReaderNotesMixin._save_current_position(self)

    def add_bookmark_here(self):
        return _rno._ReaderNotesMixin.add_bookmark_here(self)

    def show_bookmarks(self):
        return _rno._ReaderNotesMixin.show_bookmarks(self)

    def _selected_quote(self):
        return _rno._ReaderNotesMixin._selected_quote(self)

    def note_on_selection(self):
        return _rno._ReaderNotesMixin.note_on_selection(self)

    def excerpt_selection(self):
        return _rno._ReaderNotesMixin.excerpt_selection(self)

    def show_notes(self):
        return _rno._ReaderNotesMixin.show_notes(self)

    def export_notes(self):
        return _rno._ReaderNotesMixin.export_notes(self)

    def show_reading_stats(self):
        return _rno._ReaderNotesMixin.show_reading_stats(self)

    def _tick_read_time(self):
        return _rno._ReaderNotesMixin._tick_read_time(self)

    def _flush_read_time(self):
        return _rno._ReaderNotesMixin._flush_read_time(self)

    def show_library(self):
        return _rno._ReaderNotesMixin.show_library(self)

    def show_favorites(self):
        return _rno._ReaderNotesMixin.show_favorites(self)

    def add_favorite_here(self):
        return _rno._ReaderNotesMixin.add_favorite_here(self)


    # ---------------- OCR 编辑识别文字 ----------------
    def open_ocr_edit(self):
        return _roc._ReaderOcrMixin.open_ocr_edit(self)


    # ---------------- 设置 / 帮助 ----------------
    def toggle_classic_menu(self):
        return _rhl._ReaderHelpMixin.toggle_classic_menu(self)

    def toggle_reopen_last_book(self):
        return _rhl._ReaderHelpMixin.toggle_reopen_last_book(self)

    def show_settings(self):
        return _rhl._ReaderHelpMixin.show_settings(self)

    def show_voice_test(self):
        return _rhl._ReaderHelpMixin.show_voice_test(self)

    def show_keys(self):
        return _rhl._ReaderHelpMixin.show_keys(self)

    def _doc_path(self, name):
        return _rhl._ReaderHelpMixin._doc_path(self, name)

    def _intro_path(self):
        return _rhl._ReaderHelpMixin._intro_path(self)

    def show_help_doc(self):
        return _rhl._ReaderHelpMixin.show_help_doc(self)

    def show_intro(self):
        return _rhl._ReaderHelpMixin.show_intro(self)

    def show_about(self):
        return _rhl._ReaderHelpMixin.show_about(self)



# ---------------- 消息循环 ----------------
_TRACE_N = [0]


def _trace_msg(msg):
    """诊断：记录前 80 条窗口消息，用于定位崩溃点。"""
    if _TRACE_N[0] < 80:
        _TRACE_N[0] += 1
        try:
            with open(r"D:\墨香电子书转换工坊工作区\output\_reader_msg.log",
                      "a", encoding="utf-8") as f:
                f.write("msg#%d 0x%04x\n" % (_TRACE_N[0], msg))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:5345")


class MSGSTRUCT(ctypes.Structure):
    # Windows x64 的 MSG 结构共 48 字节，末尾必须包含 lPrivate 字段。
    # 漏掉它会比系统少 8 字节，GetMessageW 写入时越界破坏栈内存，
    # 在不同启动环境下表现为随机崩溃（0x8001010d）。
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


class COPYDATASTRUCT(ctypes.Structure):
    """WM_COPYDATA 载荷：第二个实例把要打开的书转交给已在运行的实例。"""
    _fields_ = [("dwData", ctypes.c_ulong), ("cbData", ctypes.c_ulong),
                ("lpData", ctypes.c_void_p)]


def _warmup_modules():
    """在主线程（STA、窗口尚未建立）预加载全部重型解析模块。

    解析模块内部是延迟导入；若让后台工作线程首次 import，加载 DLL 时
    会与主线程的消息循环争用 COM，触发 0x8001010d。提前在主线程热好，
    后台线程就只剩纯 Python 运算，不再加载任何 DLL。
    """
    for mod, stmt in (
        ("PIL.Image", "from PIL import Image"),
        ("bs4", "from bs4 import BeautifulSoup"),
        ("ebooklib", "import ebooklib; from ebooklib import epub"),
        ("fitz", "import fitz"),
        ("numpy", "import numpy"),
        # 3.6.15：手机网关服务改到后台启动，其依赖模块一并在此主线程热好，
        # 避免工作线程首次加载 DLL 与 COM 争用（0x8001010d）。
        ("gateway", "import moxiang_live_ocr, moxiang_lan_convert, moxiang_lan_server"),
    ):
        try:
            exec(stmt, {})
        except Exception:
            pass


# Tab 顺序：正文区是唯一的 Tab 停靠控件。工具栏按钮/查找框的功能全部
# 由标准菜单栏（Alt + 助记符）、快捷键与鼠标提供，因此不再进入 Tab 链。
# 这样窗口一激活焦点就落在正文区，读屏从当前位置朗读无需先按 Tab。
TAB_ORDER = ("rich",)


def _cycle_tab(app, backward=False):
    """Tab / Shift+Tab：正文区是主停靠点，目录面板打开时在三个区域间轮转。

    RichEdit 在 WM_GETDLGCODE 里声明 DLGC_WANTTAB，会把 Tab 吃掉当制表符，
    导致 IsDialogMessageW 无法把焦点移出正文区。这里在消息循环层直接接管：
    平时无论当前焦点在哪（含被 Ctrl+F 临时移到查找框），按 Tab 都回到正文区；
    目录面板打开时按「正文 → 目录过滤框 → 章节树 → 正文」轮转，
    保证过滤框不靠鼠标也能到达。
    工具栏功能请按 Alt 打开标准菜单栏，用助记符或方向键选择。
    """
    try:
        rich = app.hwnds[ID["rich"]]
        flt = app.hwnds.get(ID.get("tocfilter"))
        tree = app.hwnds.get(ID.get("toc"))
        if getattr(app, "_toc_open", False) and flt and tree:
            order = [rich, flt, tree]
        elif getattr(app, "_find_open", False):
            fedit = app.hwnds.get(ID.get("findedit"))
            flist = app.hwnds.get(ID.get("findlist"))
            order = [rich, fedit, flist] if (fedit and flist) else [rich]
        else:
            order = [rich]
        if len(order) > 1:
            cur = win32gui.GetFocus()
            try:
                i = order.index(cur)
            except ValueError:
                i = 0 if not backward else 1
            i = (i - 1) % len(order) if backward else (i + 1) % len(order)
            target = order[i]
            if target == app.hwnds.get(ID.get("findlist")):
                try:
                    app._find_ensure_current(open_panel=True, say=False)
                except Exception:
                    pass
            win32gui.SetFocus(target)
            notify_a11y(target, EVENT_OBJECT_FOCUS)
            return
        win32gui.SetFocus(rich)
        notify_a11y(rich, EVENT_OBJECT_FOCUS)
    except Exception:
        _log_exception("cycle_tab")


# ---------------- 朗读快捷键（可自定义 + 全局热键）----------------
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

DEFAULT_SPEECH_HOTKEYS = {
    "toggle": "Ctrl+P",
    "rate_up": "Ctrl+Shift+Up",
    "rate_down": "Ctrl+Shift+Down",
    "voice_next": "Ctrl+Shift+Right",
    "voice_prev": "Ctrl+Shift+Left",
}
_HOTKEY_NAMES = {
    "toggle": "朗读/停止", "rate_up": "语速加快",
    "rate_down": "语速减慢", "voice_next": "下一个语音库",
    "voice_prev": "上一个语音库",
}
_VK_NAMES = {
    "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
    "HOME": 0x24, "END": 0x23, "PGUP": 0x21, "PGDN": 0x22,
    "SPACE": 0x20, "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
    "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78,
    "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
}
_SPEECH_CIDS = {
    "toggle": MID_SPEECH_TOGGLE, "rate_up": MID_SPEECH_RATEUP,
    "rate_down": MID_SPEECH_RATEDN, "voice_next": MID_SPEECH_VOICEN,
    "voice_prev": MID_SPEECH_VOICEP,
}


def _reader_perf_labels():
    """与转换工具一致的性能档选项（线程数按本机配置自适应）。"""
    maxth = max(2, core.HW["threads"])
    labels = ["自动（推荐）"] + [
        "%d 线程" % k for k in sorted({4, 8, maxth}) if 2 <= k <= maxth]
    if core.HW["max_workers"] > 1:
        labels.append("多进程（内存足）")
    return labels


def _reader_perf_params(idx, labels):
    """把下拉框索引转成 (workers, threads)，与转换工具 current_perf 一致。"""
    lab = labels[idx] if 0 <= idx < len(labels) else labels[0]
    if lab.startswith("自动"):
        return None, None
    if lab.startswith("多进程"):
        return core.HW["max_workers"], 8
    m = re.search(r"(\d+)\s*线程", lab)
    return None, (int(m.group(1)) if m else None)


def parse_hotkey(spec):
    """把 'Ctrl+Shift+Up' 解析为 (mods, vk)；失败返回 None。

    先经 data.normalize_hotkey 统一写法：帮助文档/菜单里显示的箭头符号
    （Ctrl+Shift+↑）、全角加号、大小写混写都能识别。以前这些写法一律判
    「格式无效」，用户照着菜单抄进设置输入框就表现为「设了不生效」。
    """
    if not spec or not isinstance(spec, str):
        return None
    spec = data.normalize_hotkey(spec)
    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    key = None
    for p in parts:
        up = p.upper()
        if up in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif up == "ALT":
            mods |= MOD_ALT
        elif up == "SHIFT":
            mods |= MOD_SHIFT
        else:
            key = up
    if key is None:
        return None
    if key in _VK_NAMES:
        vk = _VK_NAMES[key]
    elif len(key) == 1 and key.isalnum():
        vk = ord(key)
    else:
        return None
    return (mods, vk)


def _handle_hotkey(app, msg):
    """在消息循环层处理 Ctrl 组合快捷键。

    键盘消息是发给获得焦点的子控件的，主窗口的 wnd_proc 收不到；
    GetMessageW 能取到本线程所有窗口（含子控件）的消息，因此在这里
    用全局物理键状态判断组合键，比 TranslateAcceleratorW 更可靠。
    Alt+字母不再拦截：标准菜单栏的 & 助记符完全交给系统处理。
    """
    if msg.message not in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
        return False
    u = ctypes.windll.user32
    ctrl = bool(u.GetAsyncKeyState(win32con.VK_CONTROL) & 0x8000)
    alt = bool(u.GetAsyncKeyState(win32con.VK_MENU) & 0x8000)
    if not ctrl and not alt:
        return False
    shift = bool(u.GetAsyncKeyState(win32con.VK_SHIFT) & 0x8000)
    key = msg.wParam & 0xFF
    # 朗读热键的窗口内兜底（Ctrl+P 永远走这里；其它组合仅在全局注册失败
    # 时登记）。以前 Ctrl+P 只依赖 RegisterHotKey，一旦被其它程序或另一个
    # 本程序实例占住就完全没有反应，只能去菜单点朗读。
    mods = ((MOD_CONTROL if ctrl else 0) | (MOD_SHIFT if shift else 0)
            | (MOD_ALT if alt else 0))
    fb = getattr(app, "_key_fallback", None) or {}
    cid_fb = fb.get((mods, key))
    if cid_fb is not None:
        app._dispatch_hotkey(cid_fb)
        return True
    # 已是全局朗读热键的组合交给 WM_HOTKEY 独占处理，避免与下面的硬编码
    # 快捷键（Ctrl+D/F/O...）重复触发。
    if (mods, key) in (getattr(app, "_hotkey_registered", None) or set()):
        return False
    if not ctrl:
        return False
    table = {
        ord("F"): CMD_FIND_FOCUS,
        ord("O"): CMD_OPEN_FILE,
        ord("V"): CMD_PASTE_IMAGE,
        ord("D"): MID_BM_ADD,
        ord("B"): MID_BM_MANAGE,   # 唯一书签列表入口，见「书签」菜单
        ord("L"): MID_LIB_OPEN,
        ord("N"): MID_NOTE_ADD,     # 为选中文本写笔记
        ord("J"): MID_NOTE_EXCERPT,  # 摘录选中文本
        ord("M"): MID_NOTE_MANAGE,   # 管理笔记与摘录
        # 菜单项为灰色时快捷键也必须失效，否则会给出「正在停止」的假反馈。
        ord("Q"): (MID_VIEW_STOP if getattr(app, "loading", False) else None),
        0xBB: MID_VIEW_FONTUP,     # VK_OEM_PLUS  Ctrl+=
        0x6B: MID_VIEW_FONTUP,     # 小键盘 +
        0xBD: MID_VIEW_FONTDOWN,   # VK_OEM_MINUS Ctrl+-
        0x6D: MID_VIEW_FONTDOWN,   # 小键盘 -
    }
    cid = table.get(key)
    if cid is None:
        return False
    win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND, cid, 0)
    return True


def _is_image_path(p):
    """只认图片扩展名：拖拽 / 粘贴一律不接其它格式。"""
    return str(p or "").lower().endswith(
        tuple(getattr(core, "IMAGE_INPUT_EXTS", ())))


def _drop_paths(hdrop):
    """把 WM_DROPFILES 的 HDROP 解成路径列表（DragQueryFileW）。"""
    sh = ctypes.windll.shell32
    try:
        q = sh.DragQueryFileW
        q.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p,
                      ctypes.c_uint]
        q.restype = ctypes.c_uint
        n = q(ctypes.c_void_p(hdrop), 0xFFFFFFFF, None, 0)
        out = []
        for i in range(n):
            buf = ctypes.create_unicode_buffer(1024)
            if q(ctypes.c_void_p(hdrop), i, buf, 1024):
                out.append(buf.value)
        return out
    except Exception:
        return []


def _dib_to_png(dib):
    """剪贴板 CF_DIB（没有 BMP 文件头）补 14 字节头后交给 PIL 存成 PNG。

    返回临时 PNG 路径；重启/下次打开时由系统临时目录自行回收，
    不写到用户素材所在的磁盘，也不留中转垃圾。
    """
    import io
    import struct
    import tempfile
    if not dib or len(dib) < 40:
        return ""
    try:
        bi_size = struct.unpack_from("<I", dib, 0)[0]
        if bi_size < 40 or len(dib) < bi_size:
            return ""
        off_bits = 14 + bi_size
        bitcount = struct.unpack_from("<H", dib, 14)[0]
        clr_used = struct.unpack_from("<I", dib, 32)[0]
        if bitcount <= 8 and clr_used:
            off_bits += clr_used * 4
        head = b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, off_bits)
        from PIL import Image
        im = Image.open(io.BytesIO(head + bytes(dib)))
        im.load()
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        fd, path = tempfile.mkstemp(prefix="moxiang_paste_", suffix=".png")
        import os as _os
        with _os.fdopen(fd, "wb") as f:
            im.save(f, "PNG")
        return path
    except Exception:
        return ""


def _handoff_path():
    """第二个实例与已运行实例之间转交“要打开哪本书”的临时文件。"""
    base = os.environ.get("TEMP") or os.environ.get("TMP") or "."
    return os.path.join(base, "moxiang_reader_open.txt")


def _request_export_later(app, delay=None):
    """等主窗口真正可见后，再触发「导出为」。

    启动时立刻 PostMessage 会在 ShowWindow 之前就创建另存为对话框，
    实测对话框虽然建好了却一直不可见（IsWindowVisible=False），
    用户看到的就是「右键转换没反应、窗口像卡住」。等可见后再补一点
    延迟，对话框才会正常出现在前台。
    """
    hwnd = app.hwnd
    try:
        # 仅供排查用；正常路径用下面的默认值。
        delay = float(os.environ.get("MOXIANG_EXPORT_DELAY", "0.9")) \
            if delay is None else float(delay)
    except Exception:
        delay = 0.9

    def work():
        for _ in range(120):
            try:
                if win32gui.IsWindowVisible(hwnd):
                    # 窗口刚显示时可能还没拿到前台：另存为对话框若在
                    # 非前台状态下创建，会以隐藏样式建出来（实测
                    # IsWindowVisible=False），用户什么也看不到。
                    if win32gui.GetForegroundWindow() != hwnd:
                        try:
                            win32gui.SetForegroundWindow(hwnd)
                        except Exception:
                            pass
                    break
            except Exception:
                return
            time.sleep(0.1)
        time.sleep(delay)
        try:
            win32gui.PostMessage(hwnd, win32con.WM_COMMAND, MID_EXPORT_AS, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:5671")

    threading.Thread(target=work, daemon=True).start()


def _forward_to_existing(path, export=False):
    """已有实例在运行时，把书交给它打开并把窗口带到前台。

    单实例是朗读热键可靠的前提：RegisterHotKey 是按窗口+全局注册的，
    第二个实例注册同样的 Ctrl+P 必然失败，表现就是「按 Ctrl+P 没反应，
    点菜单的朗读却正常」。以前没有单实例保护，双击两次就会出现这种
    自相矛盾的状态。

    转交方式用「临时文件 + WM_APP 通知」而不是 WM_COPYDATA：WM_COPYDATA
    在跨进程、跨完整性级别时会被 UIPI 直接吞掉且不报错，实测接收方
    什么也收不到；写文件再通知没有这个限制。
    """
    try:
        h = win32gui.FindWindow("MoxiangReader", None)
    except Exception:
        return False
    if not h:
        return False
    if path:
        try:
            # 首行写明要做的事：EXPORT = 打开后直接进「导出为」。
            # 旧版只有一行路径，接收端按「仅打开」处理，保持兼容。
            with open(_handoff_path(), "w", encoding="utf-8") as f:
                f.write(("EXPORT\n" if export else "OPEN\n")
                        + os.path.abspath(path))
            win32gui.PostMessage(h, WM_APP_OPEN_FILE, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:5703")
    try:
        # 交给已有实例自己恢复：托盘的 hidden 标志、tip 文本、状态栏提示
        # 都走同一条 restore 路径，避免「窗口出来了但托盘还写着已隐藏」。
        win32gui.PostMessage(h, tray.WM_TRAY_RESTORE, 0, 0)
        win32gui.ShowWindow(h, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(h)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:5711")
    return True


def _check_os_support():
    """最低 Windows 10 1809（内部版本 17763）。低于此版本给出中文提示后退出。

    正常情况下由 moxiang_launcher.vbs 在启动前拦截（Windows 7 上 Python 根本
    起不来）；这里再挡一层，覆盖 Windows 8.1 / Windows 10 早期版本直接运行脚本
    或旧快捷方式的情况。
    """
    return _uic.check_os_support()


def pump_message(app, msg):
    """处理消息队列中的一条消息；返回 True 表示该退出消息循环。

    3.0 合并版在同一个进程里同时跑阅读器与转换界面两个窗口，主循环
    按消息所属窗口把消息交给对应的 pump_message；单独启动本文件时
    main() 仍调用同一个函数，键盘与无障碍行为完全不变。
    """
    user32 = ctypes.windll.user32
    # 记录用户最近一次阅读操作：识别期间有按键/滚轮/点击就暂缓向正文追加
    # 预览文字并压住进度播报，让读屏逐行朗读不被打断（见 _stream_poll）。
    if msg.message in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN,
                       win32con.WM_CHAR, win32con.WM_MOUSEWHEEL,
                       win32con.WM_LBUTTONDOWN, win32con.WM_RBUTTONDOWN):
        try:
            _note = getattr(app, "_note_read_activity", None)
            if _note is not None:
                _note()
        except Exception:
            pass
    # 原图窗口的键盘（Esc 关闭、加减号缩放、0 适应、方向键平移、Home 居中）
    # 必须先于主窗口的全局 Esc / 方向键逻辑分派，否则 Esc 会把阅读器藏进托盘。
    _iv = getattr(app, "_image_viewer", None)
    if (_iv is not None and _iv.visible and _iv.hwnd
            and msg.hwnd in (_iv.hwnd, getattr(_iv, "btn_hwnd", 0))
            and msg.message == win32con.WM_KEYDOWN
            and _iv.handle_key(msg.wParam)):
        return False
    # Alt+F4 是系统级关闭快捷键，必须先于菜单激活处理：菜单模式会启动
    # 嵌套消息循环并吞掉后续按键。这里显式投递 WM_CLOSE，走与
    # 「文件 → 退出」相同的清理路径（保存位置、停止朗读、释放热键）。
    if (msg.message == win32con.WM_SYSKEYDOWN
            and msg.wParam == win32con.VK_F4
            and (win32api.GetKeyState(win32con.VK_MENU) & 0x8000)):
        win32gui.PostMessage(app.hwnd, win32con.WM_CLOSE, 0, 0)
        return False
    # Alt / F10 交给系统默认窗口过程：DefWindowProc 会自行激活标准菜单栏
    # 并维护 Alt 键状态，Alt+F4 才能由系统生成 SC_CLOSE 正常退出。
    # 这里跳过 IsDialogMessageW（它会消费该消息），也不再手动注入
    # SC_KEYMENU —— 吞掉原始 Alt 消息会让系统漏记 Alt 按下，导致 Alt+F4 失效。
    if ((msg.message == win32con.WM_SYSKEYDOWN
         and msg.wParam == win32con.VK_MENU)
            or (msg.message == win32con.WM_KEYDOWN
                and msg.wParam == win32con.VK_F10)):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
        return False
    # F1 帮助文档
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F1):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND, MID_HELP_DOC, 0)
        return False
    # 目录树内的回车/空格跳转、Ctrl+上下切章、Esc 关闭：消息循环层处理。
    # 不用 SetWindowLongPtr 替换树控件的窗口过程——那样会把系统控件的
    # 消息处理链打断（TVM_INSERTITEM 全部失败，树永远是空的）。
    if msg.message == win32con.WM_KEYDOWN:
        focus = win32gui.GetFocus()
        if focus and focus == app.hwnds.get(ID.get("toc")):
            if msg.wParam in (win32con.VK_RETURN, win32con.VK_SPACE):
                app._toc_activate()
                return False
            if msg.wParam in (win32con.VK_ESCAPE, win32con.VK_F5):
                app._toc_close()
                return False
            if (msg.wParam in (win32con.VK_UP, win32con.VK_DOWN)
                    and (win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)):
                # 仅在目录面板获得焦点时生效，不干扰正文里的 Ctrl+↑/↓
                app._toc_step(-1 if msg.wParam == win32con.VK_UP else 1)
                return False
            if msg.wParam == win32con.VK_F4:
                app._toc_focus_filter()     # 目录里 F4 进过滤框
                return False
            if win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000:
                return False  # 目录里不响应其它 Ctrl 组合（避免误跳）
        if focus and focus == app.hwnds.get(ID.get("tocfilter")):
            if msg.wParam in (win32con.VK_DOWN, win32con.VK_RETURN):
                # 过滤结果用键盘进入：选中第一条匹配项并朗读
                app._toc_focus_tree(first=True)
                return False
            if msg.wParam == win32con.VK_ESCAPE:
                app._toc_filter_clear()
                return False
    # Esc：隐藏控件全屏阅读时先恢复控件（不能把窗口藏进托盘）。
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_ESCAPE
            and getattr(app, "_immersive", False)
            and not (win32api.GetKeyState(win32con.VK_MENU) & 0x8000)):
        app._imm_exit()
        return False
    # Esc 隐藏窗口到通知区域：后台朗读继续，无需开关。
    # 目录树 / 过滤框里的 Esc 已在上面按原语义处理（关目录、清过滤）；
    # 菜单激活时的 Esc 由系统菜单循环消费，模态对话框有自己的消息循环，
    # 都不会走到这里。Alt+F4 在循环最前面单独处理，保持原退出不变。
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_ESCAPE
            and msg.hwnd == app.hwnd
            and not (win32api.GetKeyState(win32con.VK_MENU) & 0x8000)):
        app.tray.hide()
        return False
    # 目录里直接打字定位（只认可打印字符；Ctrl 组合产生的控制字符跳过）
    if msg.message == win32con.WM_CHAR:
        focus = win32gui.GetFocus()
        if focus and focus == app.hwnds.get(ID.get("toc")):
            w = int(msg.wParam)
            if w >= 0x20 and w != 0x7F:
                try:
                    app._toc_typeahead(chr(w))
                except Exception:
                    _log_exception("toc_typeahead")
                return False
    # F8：显示 / 唤醒「手机相机实时识别」引导页。连接后引导页自动隐藏，
    # 全盲用户按 F8 即可随时把它叫回来（show_live_ocr 已处理唤醒或新建）。
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F8):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                             MID_LIVE_OCR, 0)
        return False
    # F9：显示 / 唤醒「手机传文件转换」引导页（手机选文件→电脑转换→下载）。
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F9):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                             MID_PHONE_CONVERT, 0)
        return False
    # F6 回到当前章：焦点与正文同步到正在阅读的章节
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F6):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                             MID_VIEW_TOC_CUR, 0)
        return False
    # F5 目录：与「查看 → 目录」同一入口
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F5):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND, MID_VIEW_TOC, 0)
        return False
    # F7 显示 / 关闭原图窗口（图片输入时打开即自动显示）
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F7):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                             MID_VIEW_IMAGE, 0)
        return False
    # F11：原图窗口显示时切换原图全屏；否则切换「隐藏控件全屏阅读」。
    _iv_f11 = getattr(app, "_image_viewer", None)
    if msg.message == win32con.WM_KEYDOWN and msg.wParam == 0x7A:
        if _iv_f11 is not None and _iv_f11.visible:
            win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                                 MID_VIEW_IMAGE_FULL, 0)
        else:
            win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                                 MID_VIEW_IMMERSIVE, 0)
        return False
    # F3 查找下一个：工具栏「查找下一个」按钮已退出 Tab 顺序，
    # 其菜单入口（视图 → 查找下一个）与 F3 提供纯键盘访问。
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F3):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                             MID_VIEW_FINDNEXT, 0)
        return False
    # 光标跳过空白行：正文获得焦点、裸上下方向键（无 Ctrl/Shift/Alt）
    # 且设置开启时，遇到纯空白行一次跳到最近的有文字行。放在目录树 /
    # 过滤框处理之后，目录里的上下键仍由各自逻辑处理，不受影响。
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam in (win32con.VK_UP, win32con.VK_DOWN)
            and app.settings.get("skip_blank_lines", True)
            and win32gui.GetFocus() == app.hwnds.get(ID.get("rich"))
            and not (win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
            and not (win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000)
            and not (win32api.GetKeyState(win32con.VK_MENU) & 0x8000)):
        if blanknav.skip_blank_line(
                app.hwnds[ID["rich"]],
                1 if msg.wParam == win32con.VK_DOWN else -1):
            return False
    # Ctrl 组合键：键盘消息发给子控件，必须在消息分派前拦截
    if _handle_hotkey(app, msg):
        return False
    # RichEdit 会吞掉 Tab，手动轮转焦点，保证纯键盘可达全部控件
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_TAB):
        _cycle_tab(app, bool(win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000))
        return False
    # 查找框 / 搜索结果列表键盘：
    #   查找框回车 → 直接阅读第一处结果并清空搜索框；
    #   向下/向上 → 进入结果列表第一项/最后一项；
    #   列表回车 → 阅读选中结果并清空搜索框；Esc → 关闭查找回到正文。
    if msg.message == win32con.WM_KEYDOWN:
        focus = win32gui.GetFocus()
        if focus == app.hwnds.get(ID.get("findedit")):
            if msg.wParam == win32con.VK_RETURN:
                app._find_enter()
                return False
            if msg.wParam == win32con.VK_DOWN:
                app._find_focus_list(last=False)
                return False
            if msg.wParam == win32con.VK_UP:
                app._find_focus_list(last=True)
                return False
            if msg.wParam == win32con.VK_ESCAPE:
                app._find_escape()
                return False
        elif focus == app.hwnds.get(ID.get("findlist")):
            if msg.wParam == win32con.VK_RETURN:
                app._find_activate_selected()
                return False
            if msg.wParam == win32con.VK_ESCAPE:
                app._find_escape()
                return False
    if not user32.IsDialogMessageW(app.hwnd, ctypes.byref(msg)):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    return False


def main():
    if not _check_os_support():
        return
    # 主线程初始化为 STA（OleInitialize）。RichEdit 与无障碍（MSAA/UIA）都依赖 COM；
    # 读屏（NVDA/争渡/讲述人）会通过 COM 回调本窗口，必须让消息循环以 STA 方式
    # 处理这些调用，否则会在 input-synchronous 状态触发 0x8001010d 崩溃。
    try:
        ctypes.windll.ole32.OleInitialize(None)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:5925")
    # 命令行传入文件路径时自动打开（便于快捷方式/测试；支持 --debug 等开关混用）
    _argv_path = ""
    for _a in sys.argv[1:]:
        if os.path.isfile(_a):
            _argv_path = _a
            break
    # --export：打开后直接进「导出为」。资源管理器右键的「通过墨香电子书转换」
    # 就是用它——单本书直接由阅读器导出成指定格式，不需要转换工坊。
    _argv_export = any(a.lower() in ("--export", "/export")
                       for a in sys.argv[1:])
    # --voice-test：启动后自动弹出「语音库试听」，不改任何设置、不打包。
    _argv_voice_test = any(a.lower() in ("--voice-test", "/voice-test")
                           for a in sys.argv[1:])
    if _argv_voice_test:
        # 已有实例：让它自己弹窗，避免第二个实例抢不到朗读热键。
        try:
            h = win32gui.FindWindow("MoxiangReader", None)
        except Exception:
            h = 0
        if h:
            win32gui.PostMessage(h, WM_APP_VOICE_TEST, 0, 0)
            try:
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(h)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:5951")
            return
    # 已有实例：转交文件并退出，避免第二个实例抢不到朗读热键
    if _forward_to_existing(_argv_path, _argv_export):
        return
    _warmup_modules()
    app = ReaderApp()
    # 后台加载语音库列表，不阻塞窗口启动；加载完刷新朗读菜单
    def _load_voices():
        try:
            app.speech.refresh_voices()
            win32gui.PostMessage(app.hwnd, win32con.WM_APP + 1, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:5964")
        if _argv_voice_test:
            win32gui.PostMessage(app.hwnd, WM_APP_VOICE_TEST, 0, 0)
    threading.Thread(target=_load_voices, daemon=True).start()
    # 3.6.14：已注册文件关联时后台刷新中文显示名（见 data.sync_assoc_display）
    threading.Thread(target=data.sync_assoc_display, daemon=True).start()
    user32 = ctypes.windll.user32
    # 全局热键必须在消息循环里派发；RegisterHotKey 把 WM_HOTKEY 投递到窗口，
    # 由 wnd_proc 处理。GetMessage 循环本身无需额外改动。
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSGSTRUCT), wintypes.HWND,
                                   wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    msg = MSGSTRUCT()
    if _argv_path:
        app.open_document(_argv_path)
        if _argv_export:
            _request_export_later(app)
    elif (not _argv_voice_test
          and app.settings.get("reopen_last_book", False)):
        # 开关开启：启动即回到上次退出的那本书、当时的正文位置。
        # 位置与「朗读进度」共用同一份 positions.json，Ctrl+P 也从这里
        # 接着念；书被移动或删掉时退回空白并明确提示，不静默失败。
        _last = str(app.settings.get("last_book", "") or "")
        if _last and os.path.isfile(_last):
            app.open_document(_last, jump=data.get_position(_last))
        else:
            app._status("上次打开的书已不存在，按 Ctrl+O 打开电子书。")

    # 标准 STA 消息循环：GetMessageW 在等待期间会自动派发 COM 调用，
    # 无需 CoWaitForMultipleHandles 轮询（轮询反而会造成 input-sync 争用）。
    while True:
        r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if r in (0, -1):
            break
        if pump_message(app, msg):
            break

_rex.bind(globals())
_rsp.bind(globals())
_roc.bind(globals())
_rup.bind(globals())
_rno.bind(globals())
_rlv.bind(globals())
_rhl.bind(globals())
_rdoc.bind(globals())
_rmc.bind(globals())

reader_toc.install(ReaderApp)
reader_search.install(ReaderApp)
reader_immersive.install(ReaderApp)


if __name__ == "__main__":
    main()
