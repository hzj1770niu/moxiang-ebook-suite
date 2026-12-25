# -*- coding: utf-8 -*-
# 维护索引：模块分层、依赖方向与长函数地图见 github/repo/docs/代码结构说明.md
"""电子书阅读器（独立应用）- Windows 原生控件 + 完全原生无障碍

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
    try:
        _notify(event, hwnd, OBJID_CLIENT, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:133")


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
    rich_set_sel(hwnd, n, n)
    buf = ctypes.create_unicode_buffer(s)
    _user32.SendMessageW(hwnd, EM_REPLACESEL, 0, ctypes.addressof(buf))
    try:
        rich_set_sel(hwnd, start, end)
        _user32.SendMessageW(hwnd, EM_SETSCROLLPOS, 0, ctypes.addressof(pt))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader.py:275")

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


def stream_in_text(hwnd, text):
    """用 EM_SETTEXTEX + Unicode(1200) 把纯文本直接灌进 RichEdit。

    超大文档（RTF 超过 core.PLAIN_TEXT_RTF_LIMIT）走这条路：RichEdit 解析
    几千万字节的 RTF（每个汉字都是 \\uNNNN 转义）要几分钟，主线程被占满，
    窗口就成了「未响应」。同样的文字用 UTF-16 缓冲基本瞬间完成，字符位置与
    RTF 渲染结果逐字相同，字数、目录跳转、书签、查找、朗读全都不受影响，
    只是没有粗体标题和插图。
    """
    buf = ctypes.create_unicode_buffer(text)
    st = SETTEXTEX()
    st.flags = 0
    st.codepage = 1200          # CP_UNICODE：lParam 指向 UTF-16 缓冲
    _user32.SendMessageW(hwnd, EM_SETREADONLY, 0, 0)
    _user32.SendMessageW(hwnd, EM_SETTEXTEX, ctypes.addressof(st),
                         ctypes.cast(buf, ctypes.c_void_p).value)
    _user32.SendMessageW(hwnd, EM_SETREADONLY, 1, 0)
    return len(text)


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
    "find": 106, "findedit": 107, "findbtn": 108,
    "rich": 200, "status": 300, "progress": 400,
    "toc": 210, "toclab": 211, "tocfilter": 212,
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
FIND_HINT = "查找输入框。输入文字后回车查找。"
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
    win32gui.SendMessage(hwnd, win32con.WM_SETTEXT, 0, str(text))


def get_text(hwnd):
    """WM_GETTEXT 写入宽字符缓冲区：必须把缓冲区地址作为整数 lParam 传入。

    win32gui.SendMessage 对 ctypes 宽字符数组是隐式转换，某些环境下会
    只写一半或取到乱码；显式 SendMessageW + c_void_p.value 更可靠。
    """
    n = _user32.SendMessageW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    _user32.SendMessageW(hwnd, win32con.WM_GETTEXT, n + 2,
                         ctypes.cast(buf, ctypes.c_void_p).value)
    return buf.value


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
        self.hwnd = None
        self.hwnds = {}
        self.settings = data.load_settings()
        # 启动时清理上一轮手机发来的文件/图片及转换产物：原文件只在手机上，
        # 电脑端中转目录里的副本成书没有保留价值。手机服务尚未启动，清理安全。
        try:
            self._phone_cleanup = data.cleanup_phone_artifacts(self.settings)
        except Exception:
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
        # 菜单栏会吃掉客户区顶部 SM_CYMENU 像素，全部子控件整体下移
        self._menuh = ctypes.windll.user32.GetSystemMetrics(15)  # SM_CYMENU
        self._build_controls()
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
            self.hwnd, self, "电子书阅读器",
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
            self._gw_binding.start()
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
        self._ctl("Static", "查找：", 310, 18, 50, 24, 900, win32con.SS_LEFT, font=self.f_small)
        self._ctl("Edit", "", 362, 14, 300, 28, I["findedit"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_CLIENTEDGE, font=self.f_small,
                  tabstop=False)
        self._ctl("Button", "🔍 查找下一个", 670, 12, 110, 32, I["findbtn"],
                  win32con.BS_PUSHBUTTON, tabstop=False)
        self._ctl("Static", "Alt 菜单栏｜Ctrl+F 查找",
                  790, 18, 196, 24, 901, win32con.SS_LEFT, font=self.f_small, tabstop=False)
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
        self._apply_a11y()

    def _apply_a11y(self):
        """主窗口控件自动化属性：名称、帮助文本、快捷键（标准动态注解）。"""
        import moxiang_a11y as a11y
        I = ID
        rows = (
            (I["open"], "打开(O)", "按钮：打开电子书。按回车打开文件选择对话框。", "Ctrl+O"),
            (I["fontup"], "增大字号", "按钮：增大字号。按回车增大正文字号。", "Ctrl+="),
            (I["fontdown"], "减小字号", "按钮：减小字号。按回车减小正文字号。", "Ctrl+-"),
            (900, None, "说明文字：查找。", None),
            (I["findedit"], "查找内容",
             "输入框：查找内容。输入文字后按回车查找下一个。", "Ctrl+F"),
            (I["findbtn"], "查找下一个", "按钮：查找下一个。按回车定位下一处匹配。", None),
            (901, None, "说明文字：菜单与查找快捷键。", None),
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

        win32gui.SetMenu(self.hwnd, m)
        win32gui.DrawMenuBar(self.hwnd)
        self.hmenu = m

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
        """注册全局热键（后台也可用）；失败的在窗口内兜底，保证按键始终有效。"""
        self._unregister_speech_hotkeys()
        self._hotkey_ids = {}
        # 窗口内兜底表：(Ctrl/Shift/Alt 状态, 虚拟键) -> 命令。
        # 只在「全局热键注册失败」时才登记。以前把 Ctrl+P 无条件登记进
        # 这张表，而 RegisterHotKey 成功时 Ctrl+P 的 WM_KEYDOWN 仍然会
        # 到达前台窗口 —— 一次按键被处理两遍，朗读刚打开就被第二次关掉，
        # 表现就是「按 Ctrl+P 没反应，点菜单才正常」。
        # 其余组合同样只在注册失败时登记，避免抢走 RichEdit 的
        # Ctrl+Shift+方向键选择文本功能。
        self._key_fallback = {}
        failed = []
        seen = {}
        for i, action in enumerate(DEFAULT_SPEECH_HOTKEYS):
            label = _HOTKEY_NAMES.get(action, action)
            spec = self.hotkeys.get(action, DEFAULT_SPEECH_HOTKEYS[action])
            parsed = parse_hotkey(spec)
            if not parsed:
                failed.append("%s（%s 格式无效）" % (label, spec))
                continue
            mods, vk = parsed
            if (mods, vk) in seen:
                failed.append("%s（与%s重复）" % (
                    label, _HOTKEY_NAMES.get(seen[(mods, vk)], "其它功能")))
                continue
            hid = 0xC100 + i
            ok = _user32.RegisterHotKey(
                self.hwnd, hid, mods | MOD_NOREPEAT, vk)
            if ok:
                self._hotkey_ids[hid] = action
                seen[(mods, vk)] = action
            else:
                # 被其它程序（或另一个本程序实例）占用：本窗口聚焦时仍然可用
                fallback_mods = mods & (MOD_ALT | MOD_CONTROL | MOD_SHIFT)
                self._key_fallback[(fallback_mods, vk)] = _SPEECH_CIDS[action]
                failed.append("%s（%s 已被其它程序占用）" % (label, spec))
        # 已成功注册为全局朗读热键的组合：窗口内兜底遇到这些组合时不再
        # 走下面的硬编码表（Ctrl+D 添加书签、Ctrl+F 查找等），否则一次按键
        # 会同时触发「朗读」和那个硬编码动作。全局 WM_HOTKEY 会独占处理。
        self._hotkey_registered = set(seen)
        self._hotkey_failed = failed
        if failed:
            # 常见原因是刚退出的实例还没被系统回收、或其它程序的全局热键
            # 暂时占着。6 秒后重试，最多 6 次；期间 Ctrl+P 在窗口内仍可用。
            if getattr(self, "_hotkey_retries", 0) < 6:
                self._hotkey_retries = getattr(self, "_hotkey_retries", 0) + 1
                try:
                    ctypes.windll.user32.SetTimer(self.hwnd, 3, 6000, None)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:1765")
            if not getattr(self, "_hotkey_warned", False):
                self._hotkey_warned = True
                self._status("朗读快捷键暂时不可用：%s。已在窗口内保留 Ctrl+P。"
                             % "；".join(failed))
        else:
            self._hotkey_retries = 0
            if getattr(self, "_hotkey_warned", False):
                self._hotkey_warned = False
                self._status("朗读快捷键已恢复：Ctrl+P 朗读/停止等全部可用。")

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
        for hid in list(getattr(self, "_hotkey_ids", {})):
            try:
                _user32.UnregisterHotKey(self.hwnd, hid)
            except Exception:
                pass
        self._hotkey_ids = {}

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
                if wparam == 1:
                    try:
                        self._toc_tick()
                    except Exception:
                        _log_exception("toc_tick")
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
                # 正在导出（转换）时先确认：直接关掉会中断写文件。
                # 纯识别阶段不拦（进度已落盘，下次打开自动续读）。
                if self._export_busy() and not getattr(self, "_exit_confirmed", False):
                    if not self._confirm_exit_while_exporting():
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
        elif cid in (I["btn_pause"], I["btn_resume"], I["btn_stop"]) \
                and code in (win32con.BN_CLICKED, 0):
            self._suite_conv_cmd({I["btn_pause"]: MID_SUITE_PAUSE,
                                  I["btn_resume"]: MID_SUITE_RESUME,
                                  I["btn_stop"]: MID_SUITE_STOP}[cid])
        elif cid == CMD_FIND_FOCUS:
            win32gui.SetFocus(self.hwnds[I["findedit"]])
            notify_a11y(self.hwnds[I["findedit"]], EVENT_OBJECT_FOCUS)
            self._status(FIND_HINT)
        elif cid == CMD_OPEN_FILE:
            self.pick_file()
        elif cid == CMD_PASTE_IMAGE:
            self._paste_image()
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
        """打开文档后 1.5 秒内，程序自动把焦点设到正文区。

        此时不要用焦点提示覆盖状态栏上的「已打开…N 张插图」信息；
        用户之后手动 Tab 切换控件时仍照常提示。
        """
        try:
            return (win32api.GetTickCount()
                    - getattr(self, "_open_tick", -100000)) < 1500
        except Exception:
            return False

    def _status(self, text):
        h = self.hwnds[ID["status"]]
        set_text(h, text)
        notify_a11y(h, EVENT_OBJECT_NAMECHANGE)

    def _say(self, text, force=True):
        """状态栏文字 + UIA 通知：读屏会真正把这句话念出来。

        只写状态栏时读屏默认不播报（焦点不在状态栏）。导出、打开这类
        需要让用户「听见结果」的信息必须走 UIA 通知。
        同一条文字短时间内重复出现时只念一次，避免定时器逐帧刷屏。
        """
        text = (text or "").strip()
        if not text:
            return
        self._status(text)
        now = time.monotonic()
        if not force and now - getattr(self, "_say_tick", 0.0) < 1.0:
            return
        # 同一句话只在 3 秒内去重（连续导出同一本书时文案完全相同，
        # 不能因为「上次说过」就永远不再播报）。
        if (text == getattr(self, "_say_last", "")
                and now - getattr(self, "_say_last_at", 0.0) < 3.0):
            return
        self._say_tick = now
        self._say_last = text
        self._say_last_at = now
        uia_notify(self.hwnd, text)

    def _say_progress(self, text, interval=5.0):
        """后台任务进度播报：按时间节流，避免 100 毫秒一次的刷新读成结巴。"""
        text = (text or "").strip()
        if not text:
            return
        self._status(text)
        now = time.monotonic()
        if (now - getattr(self, "_say_prog_tick", 0.0) < interval
                or text == getattr(self, "_say_prog_last", "")):
            return
        self._say_prog_tick = now
        self._say_prog_last = text
        uia_notify(self.hwnd, text)

    def _progress(self, ratio):
        h = self.hwnds.get(ID["progress"])
        if not h:
            return
        pct = max(0.0, min(1.0, ratio)) * 100
        try:
            # 统一走标准进度条事件：值变化时通知读屏，NVDA 会按用户设置
            # 播报百分比或发出随进度升高的提示音。
            import moxiang_a11y as a11y
            a11y.set_progress(h, pct)
        except Exception:
            try:
                win32gui.SendMessage(h, 0x0400 + 2, int(pct), 0)  # PBM_SETPOS
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2129")

    # ---------------- 功能 ----------------
    def pick_file(self):
        if self.loading:
            return
        try:
            paths, err = self._get_open_file_name()
            if not paths:
                return
            exts = tuple(getattr(core, "IMAGE_INPUT_EXTS", ()))
            imgs = [p for p in paths
                    if str(p).lower().endswith(exts)]
            if len(paths) > 1 and len(imgs) == len(paths):
                # 文件夹里全是图片、用户 Ctrl+A 全选（或多选）时，按数字升序
                # 逐张追加图片并立即逐张识别，识别结果同步追加到正文。
                self.open_image_batch(imgs)
            else:
                if len(paths) > 1:
                    self._status("多选中含非图片文件，只打开第一项。")
                self.open_document(paths[0])
        except Exception as e:
            msg = "打开失败：" + str(e)
            self._status(msg)
            _log_exception("pick_file")
            # 状态栏变化读屏不一定播报，出错时给一个原生消息框，
            # 保证读屏用户一定能听到失败原因，而不是「按了没反应」。
            try:
                ctypes.windll.user32.MessageBoxW(
                    self.hwnd, msg, data.APP_NAME, 0x00000010)  # MB_ICONERROR
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2160")

    def _get_open_file_name(self):
        """用原生 OPENFILENAMEW 对话框，标准控件，读屏可读；支持多选。

        返回 (路径列表, 错误信息)。单选时列表只有一项；多选（文件对话框内
        Ctrl+A 全选）时 GetOpenFileNameW 把目录与文件名用 NUL 分隔写回缓冲。
        """
        nmax = 65536
        buf = ctypes.create_unicode_buffer(nmax)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filter_ptr(FILE_FILTER.replace("|", "\0") + "\0\0")
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = nmax
        ofn.lpstrTitle = "打开电子书（可 Ctrl+A 全选图片）"
        # OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST |
        # OFN_HIDEREADONLY | OFN_NOCHANGEDIR | OFN_ALLOWMULTISELECT
        ofn.Flags = (0x00080000 | 0x00001000 | 0x00000800 | 0x00000004
                     | 0x00000008 | 0x00000200)
        ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        if not ok:
            return None, None
        # 多选格式为 "目录\0文件1\0文件2\0\0"；单选为 "完整路径\0\0"。
        return (parse_ofn_buffer(buf, nmax) or None), None

    # ---------------- Ctrl+O 多选图片：逐张追加 + 立即逐张识别 ----------------
    def _cancel_batch(self):
        """换书 / 重新打开时立刻停掉上一批，避免旧批文字灌进新书。"""
        self._batch_active = False

    def _post_batch(self, kind, payload=None):
        """后台线程投递事件，主线程收到 WM_APP_BATCH_OCR 后统一处理。"""
        try:
            with self._batch_lock:
                self._batch_events.append((kind, payload))
            win32gui.PostMessage(self.hwnd, WM_APP_BATCH_OCR, 0, 0)
        except Exception:
            _log_exception("batch_post")

    def _drain_batch_ocr(self):
        evs = []
        with self._batch_lock:
            evs, self._batch_events = self._batch_events, []
        for kind, payload in evs:
            if kind == "image":
                # 每追加一张图片，原图窗口同步切到这一张（不抢正文焦点）。
                self._auto_show_original(payload)
            elif kind == "text":
                text = payload or ""
                if text.strip():
                    self._append_live_text(text)
                self._batch_done += 1
                self._status("已追加第 %d/%d 张图片文字（%d 字）"
                             % (self._batch_done, self._batch_total,
                                len(text.strip())))
            elif kind == "elements":
                # 逐张图片的原位置图文元素：导出为时用它们内嵌原图，
                # 不改动 RichEdit 正文（读屏与编辑行为完全不变）。
                if payload:
                    cur = getattr(self, "_image_elements", None)
                    if cur is None:
                        cur = []
                        self._image_elements = cur
                    cur.append(("text", ""))
                    cur.extend(payload)
            elif kind == "say":
                self._say(payload or "")
            elif kind == "done":
                self._batch_active = False
                self._say(payload or "批量识别完成")

    def open_image_batch(self, paths):
        """按文件名数字升序逐张追加图片，立刻用现有 OCR 引擎逐张识别并追加文字。

        第一张先走 open_document 建立正文/书库/原图窗口；其余图片在后台线程
        里依次显示原图、识别、把文字追加到正文末尾，全程不阻塞读屏与键盘。
        """
        if self.loading:
            return
        paths = core.image_number_sorted(paths)
        if not paths:
            return
        self._cancel_batch()
        self._image_batch_paths = list(paths)
        self._batch_lock = getattr(self, "_batch_lock", threading.Lock())
        with self._batch_lock:
            self._batch_events = []
        self._batch_total = len(paths)
        self._batch_done = 1          # 第一张由 open_document 负责显示与识别
        self._say("已选择 %d 张图片，按文件名数字从小到大逐张追加并识别。"
                  % len(paths))
        self.open_document(paths[0])
        # open_document 会取消上一批；这里再置位，标记本批正式开始。
        self._batch_active = True
        rest = paths[1:]
        if not rest:
            self._batch_active = False
            return
        threading.Thread(target=self._batch_worker, args=(rest,),
                         daemon=True).start()

    def _image_doc_active(self):
        """当前是不是「正在读一批图片」：决定拖进来的图是开新批还是接末尾。"""
        return (bool(str(getattr(self, "current_path", "") or ""))
                and _is_image_path(self.current_path)
                and not getattr(self, "loading", False))

    def _accept_image_paths(self, paths, source="拖拽"):
        """空白页拖入/粘贴图片：第一张立刻出结果，后续接在第一张文字末尾。

        · 只接图片；非图片一律忽略，不改动任何既有文字。
        · 图片始终保留在原图窗口，PageUp / PageDown 可翻张查看。
        · 文字不含图片文件名，追加顺序按文件名数字从小到大。
        · 已有正文可继续用「文件 → 导出为」另存为任意格式。
        """
        imgs = core.image_number_sorted(
            [str(p) for p in paths if _is_image_path(p) and os.path.isfile(p)])
        if not imgs:
            self._say("只支持把图片拖到阅读器或粘贴图片。")
            return
        self._batch_lock = getattr(self, "_batch_lock", threading.Lock())
        # 记住本批原图，供导出文稿清掉 001 / 002 这类孤立的文件名标记。
        self._image_batch_paths = (list(getattr(self, "_image_batch_paths", []) or [])
                                   + list(imgs))
        if not self._image_doc_active():
            # 空白页：第一张走 open_document 立刻识别出结果，同批其余逐张追加。
            self.open_image_batch(imgs)
            return
        # 已有图片正文：不重新打开文档，直接把新图接到当前识别文字结尾。
        self._cancel_batch()
        with self._batch_lock:
            self._batch_events = []
        self._batch_total = len(imgs)
        self._batch_done = 0
        self._batch_active = True
        self._say("已追加 %d 张图片，正在按顺序识别并接在已有文字末尾。"
                  % len(imgs))
        threading.Thread(target=self._batch_worker, args=(imgs,),
                         daemon=True).start()

    def _paste_image(self):
        """Ctrl+V：资源管理器复制的图片文件（CF_HDROP）或图片数据（CF_DIB）。"""
        paths = []
        try:
            import win32clipboard as clip
            clip.OpenClipboard(self.hwnd)
            try:
                if clip.IsClipboardFormatAvailable(clip.CF_HDROP):
                    got = clip.GetClipboardData(clip.CF_HDROP) or ()
                    paths = [str(p) for p in got]
                elif clip.IsClipboardFormatAvailable(clip.CF_DIB):
                    p = _dib_to_png(clip.GetClipboardData(clip.CF_DIB))
                    if p:
                        paths = [p]
            finally:
                clip.CloseClipboard()
        except Exception as e:
            self._status("剪贴板读取失败：%s" % str(e)[:60])
            return
        if not paths:
            self._say("剪贴板里没有图片，只支持图片。")
            return
        self._accept_image_paths(paths, "粘贴")

    def _batch_worker(self, paths):
        """一次加载 OCR 引擎，逐张复用；每张识别完立刻投递主线程追加。"""
        eng = None
        try:
            loaded = core.load_ocr_engine()
            eng = loaded[0] if isinstance(loaded, tuple) else loaded
        except Exception as e:
            self._post_batch("say", "识别引擎加载失败：%s" % str(e)[:60])
        for i, p in enumerate(paths):
            if not getattr(self, "_batch_active", False):
                return
            # 第一张可能还在加载，等它把正文准备好再追加，避免覆盖。
            while getattr(self, "loading", False) and getattr(
                    self, "_batch_active", False):
                time.sleep(0.1)
            if not getattr(self, "_batch_active", False):
                return
            self._post_batch("image", p)
            text, err, els = "", "", []
            try:
                text, err, els = core.read_image(
                    p, ocr_engine=eng, with_elements=True)
            except Exception as e:
                err = str(e)[:80]
            if err and not text.strip():
                text = ""
            self._post_batch("elements", els or [])
            self._post_batch("text", text)
        if getattr(self, "_batch_active", False):
            self._post_batch("done", "已按顺序追加 %d 张图片及识别文字，共 %d 张。"
                             % (self._batch_total, self._batch_total))

    # ---------------- 导出为（一个另存为对话框，含全部格式） ----------------
    def _save_filter(self):
        """「保存类型」下拉：核心表里的全部输出格式 + 所有文件。

        注意结尾必须是双 NUL：单 NUL 会被 Win32 当成「过滤器到此为止」，
        对话框就干脆不显示保存类型下拉（旧实现用双 NUL 才是对的）。
        """
        parts = []
        for _k, label, ext in core.OUTPUT_FORMATS:
            parts.append("%s (*%s)" % (label, ext))
            parts.append("*" + ext)
        parts.append("所有文件 (*.*)")
        parts.append("*.*")
        return "\0".join(parts) + "\0\0"

    def _get_save_file_name(self, default_name, default_fmt="epub"):
        """原生「另存为」对话框（标准控件，读屏可读）。

        返回 (路径, 格式键)，取消返回 (None, None)。保存类型里列出全部支持
        格式，选哪个就按哪个扩展名保存；用户手打了别的扩展名时以所选类型为准，
        避免出现「.pdf 里装着 EPUB」这种名实不符的文件。
        """
        keys = list(core.OUTPUT_KEYS)
        if default_fmt not in keys:
            default_fmt = keys[0]
        buf = ctypes.create_unicode_buffer(default_name or "", 4096)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filter_ptr(self._save_filter())
        ofn.nFilterIndex = keys.index(default_fmt) + 1
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = 4096
        try:
            base_d = Path(self.current_path).parent if self.current_path else None
            ofn.lpstrInitialDir = str(base_d) if base_d else None
        except Exception:
            ofn.lpstrInitialDir = None
        ofn.lpstrTitle = "导出为"
        ofn.lpstrDefExt = core.OUTPUT_EXT[default_fmt].lstrip(".")
        # OFN_EXPLORER | OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST |
        # OFN_HIDEREADONLY | OFN_NOCHANGEDIR
        ofn.Flags = 0x00080000 | 0x00000002 | 0x00000800 | 0x00000004 | 0x00000008
        if not ctypes.windll.comdlg32.GetSaveFileNameW(ctypes.byref(ofn)):
            return None, None
        path = buf.value
        try:
            idx = int(ofn.nFilterIndex or 1) - 1
        except Exception:
            idx = 0
        path, fmt = resolve_export_target(path, idx, default_fmt)
        return path, fmt

    def export_as_dialog(self):
        """文件 → 导出为：默认 EPUB，可在保存类型里改成任意格式。"""
        self.export_as("epub")

    def export_as(self, fmt="epub"):
        """按指定格式导出：先弹另存为对话框，再按所选格式写出。"""
        if not self.current_path and not getattr(self, "_last_rtf", None):
            self._say("请先打开一本书，再选择「文件 → 导出为」。")
            return
        fmt = fmt if fmt in core.OUTPUT_KEYS else "epub"
        stem = Path(self.current_path).stem if self.current_path else "导出电子书"
        try:
            path, chosen = self._get_save_file_name(
                stem + core.OUTPUT_EXT[fmt], fmt)
        except Exception as e:
            self._say("无法打开保存对话框：" + str(e))
            _log_exception("export_as_dialog")
            return
        if not path:
            self._say("已取消导出。")
            return
        self._begin_export(chosen, path)

    def export_txt(self):
        """兼容旧入口：等同「导出为」并默认 TXT。"""
        self.export_as("txt")

    def _begin_export(self, fmt, path):
        """建立一次导出任务：TXT 边识别边写，其它格式识别完成后一次写出。"""
        self._close_export()
        label = core.OUTPUT_LABEL.get(fmt, fmt.upper())
        is_txt = fmt == "txt"
        with self._text_lock:
            have = self._doc_text_len
            parts = list(self._doc_text_parts) if is_txt else []
        # 图片来源（单张 / 多选批量）：记下这批原图的 stem，导出文稿时用来
        # 清掉孤立成行的 001、002 这类原文件名标记；普通书不受影响。
        img_paths = list(getattr(self, "_image_batch_paths", []) or [])
        try:
            if self.current_path and _is_image_path(self.current_path):
                img_paths.append(self.current_path)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2454")
        stems = []
        for p in img_paths:
            s = Path(p).stem
            if s and s not in stems:
                stems.append(s)
        if is_txt:
            exp = {
                "path": path, "fmt": "txt", "doc": self.current_path, "fh": None,
                "written": 0, "initial": have, "writing": False, "dumping": True,
                "load_done": not self.loading, "started": False, "done": False,
                "error": "", "status": "正在导出已识别内容：0/%d 字" % have,
                "progress": 0.02, "image_stems": stems,
            }
        else:
            exp = {
                "path": path, "fmt": fmt, "doc": self.current_path, "fh": None,
                "written": 0, "initial": 0, "dumping": False, "writing": False,
                "load_done": not self.loading, "started": False, "done": False,
                "error": "", "status": "正在导出为 %s…" % label, "progress": 0.05,
                "image_stems": stems,
            }
        self._export = exp
        self._say_last = ""          # 新一次导出：同文案也要重新播报
        self._say("开始导出为 %s：%s" % (label, Path(path).name))
        self._progress(0.02 if is_txt else 0.05)
        if self.loading and have == 0:
            # 识别刚起步、还没有任何文字：记住目标，收尾后自动导出全书。
            self._start_export_monitor(exp, label)
            self._say("正在识别，完成后自动导出为 %s。" % label)
            return
        if not self.loading and have == 0 and self.current_path:
            # 扫描版还没识别出文字：先按正常识别流程跑完，再按识别排版写出；
            # 否则只会导出一份空文件。
            self._say("正在识别本书内容，识别完成后自动导出为 %s。" % label)
            # 先摘掉任务再走打开流程：open_document 内部的 _close_export
            # 会把任务标成已结束，重设回来后导出就再也不会启动。
            self._export = None
            self.open_document(self.current_path)
            exp["done"] = False
            exp["writing"] = False
            exp["started"] = False
            self._export = exp          # open_document 内部会清空导出状态
            self._start_export_monitor(exp, label)
            return
        self._start_export_monitor(exp, label)
        if is_txt:
            # TXT：无论是否仍在识别，立刻把已识别的内容写出，后续页续写。
            threading.Thread(target=self._export_work, args=(exp, parts, have),
                             daemon=True).start()
        elif self.loading and have > 0:
            # 扫描版还在识别：先把已有的识别结果按所选格式写出一份，
            # 用户马上就能打开看；识别收尾后再整本重写补齐（见 _export_load_done）。
            self._say("正在识别；先按已识别的 %d 字导出，完成后自动补齐。" % have)
            self._start_other_export(exp, partial=True)
        else:
            self._start_other_export(exp)

    # ---------------- 导出进度独立窗口 ----------------
    def _start_export_monitor(self, exp, label):
        """为本次导出打开独立进度窗口（单独进程），并写入初始状态。"""
        try:
            title = Path(str(exp.get("doc") or "")).stem or "导出"
            pages = int((self.meta or {}).get("pages") or 0)
            self._monitor.start(title, label, exp.get("path") or "",
                                pages_total=pages)
        except Exception:
            _log_exception("export_monitor_start")

    def _update_export_monitor(self, status, ratio, exp):
        """把「第 x/y 页」与实际写出进度同步到独立窗口。"""
        mon = getattr(self, "_monitor", None)
        if mon is None or not mon.path:
            return
        pages_done = pages_total = None
        if status:
            m = re.search(r"第\s*(\d+)\s*/\s*(\d+)\s*页", str(status))
            if m:
                pages_done, pages_total = int(m.group(1)), int(m.group(2))
        if pages_total is None:
            try:
                pages_total = int((self.meta or {}).get("pages") or 0) or None
            except (TypeError, ValueError):
                pages_total = None
        r = ratio
        if r is None and exp is not None:
            r = exp.get("progress")
        # 没有逐页状态时（文字层 PDF 一次读完、EPUB 一次写出），按总进度折算
        # 已导出页数，否则整本导出期间「已导出」永远停在 0，看着像没动。
        if pages_done is None and pages_total and r:
            try:
                pages_done = int(round(max(0.0, min(1.0, float(r))) * pages_total))
            except (TypeError, ValueError):
                pages_done = None
        try:
            mon.update(ratio=r, pages_done=pages_done, pages_total=pages_total,
                       status=status or (exp or {}).get("status") or "",
                       chars=int((exp or {}).get("written") or 0))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2553")

    def _start_other_export(self, exp, partial=False):
        """非 TXT 格式：以当前已识别全文为源，后台写出，不阻塞读屏。

        partial=True 表示识别尚未结束：先写一份当前内容，收尾后重写全书。
        """
        # 上一次写出可能还没结束（识别收尾重写紧接阶段导出）：串行化，
        # 避免两个线程同时写同一个文件导致内容错乱。
        prev = exp.get("_write_done")
        if prev is not None and not prev.is_set():
            prev.wait(60)
        done_ev = threading.Event()
        exp["_write_done"] = done_ev
        with self._text_lock:
            text = "".join(self._doc_text_parts)
        # 阅读器把插图内联在 RTF 里（\pict）。导出其它格式时若只用纯文本，
        # 图片会全部丢失；这里按原出现位置还原成元素流，交给 core 写带图版本。
        els = None
        try:
            rtf = getattr(self, "_last_rtf", None)
            if rtf:
                cand = core.rtf_to_elements(rtf)
                if any(k == "img" for k, _ in cand):
                    els = cand
                    exp["images"] = sum(1 for k, _ in cand if k == "img")
        except Exception:
            els = None
        # 图片来源（单张 / 多选批量）：优先用按原图原位置采集的图文元素流，
        # 让书页里的插图连同识别文字一起进导出文稿。
        try:
            img_els = getattr(self, "_image_elements", None) or []
            if any(k == "img" for k, _ in img_els):
                els = list(img_els)
                exp["images"] = sum(1 for k, _ in img_els if k == "img")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2589")
        exp["started"] = True
        exp["partial"] = bool(partial)
        label = core.OUTPUT_LABEL.get(exp["fmt"], exp["fmt"].upper())

        def work():
            try:
                doc = exp.get("doc")
                if exp["fmt"] == "pdf_layout":
                    # 原版式导出：页面上一个字都不重排；扫描页补不可见文字层，
                    # 否则复制出来的 PDF 版式原样、读屏却读不出任何字。
                    if str(doc or "").lower().endswith(".pdf"):
                        ret, err, n = core.ensure_pdf_text_layer(doc, exp["path"])
                        exp["ocr_pages"] = n
                    else:
                        ret, err = core.export_pdf_layout(text, doc, exp["path"])
                else:
                    # 把写出进度回传给主线程：进度条与读屏事件因此连续更新，
                    # 而不是从 5% 直接跳到 100%。
                    def report(msg, ratio=None):
                        if msg:
                            exp["status"] = str(msg)
                        if ratio is not None:
                            try:
                                exp["progress"] = max(
                                    float(exp.get("progress") or 0.0),
                                    min(0.99, float(ratio)))
                            except (TypeError, ValueError) as _e:
                                _diag.swallow(_e, "moxiang_reader.py:2617")
                    ret, err = core.export_text_to(
                        text, exp["path"], fmt=exp["fmt"],
                        title=(Path(doc).stem if doc else None),
                        elements=els, progress=report,
                        image_stems=exp.get("image_stems") or None)
                exp["error"] = err
                if ret:
                    exp["written"] = len(text)
            except Exception as e:
                exp["error"] = str(e)
                _log_exception("export_as_work")
            if partial and not exp.get("error"):
                # 只是阶段成果：不落 done，等识别结束再整本重写。
                self._pending_status = (
                    "已按已识别内容导出 %d 字，仍在识别，完成后自动补齐。"
                    % exp["written"])
                done_ev.set()
                return
            exp["done"] = True
            note = ""
            if (not exp.get("error") and exp.get("fmt") == "pdf_layout"
                    and str(exp.get("doc") or "").lower().endswith(".pdf")):
                n = int(exp.get("ocr_pages") or 0)
                note = ("（原版式，页面未重排；%d 个扫描页已补文字层，可朗读）" % n
                        if n else "（原版式，页面未重排，文字层原样保留）")
            if exp.get("error"):
                self._export_done = (exp, "导出失败：%s" % exp["error"], 0.0)
            else:
                self._export_done = (
                    exp, "导出完成：%s，共 %d 字。%s" % (exp["path"], exp["written"], note), 1.0)
            done_ev.set()

        threading.Thread(target=work, daemon=True).start()

    def _export_work(self, exp, parts, total):
        fh = None
        try:
            fh = open(exp["path"], "w", encoding="utf-8", newline="")
            exp["fh"] = fh
            # 先把「选择路径这一刻」之前已识别好的内容顺序写出，带进度。
            for idx, part in enumerate(parts):
                fh.write(part)
                exp["written"] += len(part)
                if idx % 16 == 0:
                    fh.flush()
                    pct = int(min(0.98, exp["written"] / float(total)) * 100) \
                        if total else 2
                    exp["status"] = "正在导出已识别内容：%d/%d 字（%d%%）" % (
                        exp["written"], total, pct)
                    exp["progress"] = pct / 100.0
            fh.flush()
            # 快照之后可能又识别出了新页：在打开写入开关前一并补齐，
            # 之后由 on_text 回调直接续写，做到一页不漏、一页不重。
            with self._text_lock:
                for s in self._doc_text_parts[len(parts):]:
                    fh.write(s)
                    exp["written"] += len(s)
                fh.flush()
                exp["writing"] = True
                exp["dumping"] = False
                exp["status"] = "已写出前 %d 字；后续识别结果将自动续写。" % exp["written"]
        except Exception as e:
            exp["error"] = str(e)
            exp["dumping"] = False
            exp["writing"] = False
            try:
                if fh is not None:
                    fh.close()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2687")
            self._export_done = (exp, "导出失败：" + str(e), 0.0)
            return
        if exp["load_done"]:
            self._finish_export(exp)

    def _export_load_done(self):
        """后台识别结束（含停止/失败）：TXT 收尾，或启动排队的全格式导出。"""
        exp = self._export
        if exp is None or exp.get("done"):
            return
        if exp.get("fmt") and exp.get("fmt") != "txt":
            exp["load_done"] = True
            # partial：识别过程中先写出的那份只是阶段成果，这里整本重写补齐。
            if not exp.get("started") or exp.get("partial"):
                self._start_other_export(exp)
            return
        exp["load_done"] = True
        if not exp.get("dumping"):
            self._finish_export(exp)

    def _clean_exported_txt_markers(self, exp):
        """TXT 是流式写出的：收尾时统一去掉图片来源孤立成行的原文件名标记。"""
        if exp.get("fmt") != "txt" or not exp.get("image_stems"):
            return
        try:
            p = Path(exp["path"])
            if not p.is_file():
                return
            s = p.read_text(encoding="utf-8", errors="ignore")
            s2 = core.strip_image_name_markers(s, exp["image_stems"])
            if s2 != s:
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(s2)
        except Exception:
            _log_exception("clean_export_txt_markers")

    def _finish_export(self, exp):
        if self._export is not exp or exp.get("done"):
            return
        exp["done"] = True
        exp["writing"] = False
        try:
            if exp["fh"]:
                exp["fh"].flush()
                exp["fh"].close()
        except Exception as e:
            exp["error"] = str(e)
        self._clean_exported_txt_markers(exp)
        if exp.get("error"):
            text = "导出失败：%s（已写出 %d 字）" % (exp["error"], exp["written"])
            ratio = 0.0
        else:
            text = "导出完成：%s，共 %d 字。" % (exp["path"], exp["written"])
            ratio = 1.0
        self._export_done = (exp, text, ratio)

    def _close_export(self, reason=""):
        exp = self._export
        if exp is None:
            return
        exp["done"] = True
        exp["writing"] = False
        try:
            if exp["fh"]:
                exp["fh"].flush()
                exp["fh"].close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2755")
        self._export = None
        if not exp.get("_monitor_done"):
            try:
                self._monitor.finish(False, "导出已中断" +
                                     ("（%s）" % reason if reason else ""),
                                     chars=exp.get("written"))
                exp["_monitor_done"] = True
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2764")
        if reason:
            self._status("导出已结束（%s），共写出 %d 字。" % (reason, exp["written"]))

    def _export_busy(self):
        """是否还有导出任务在跑（写文件阶段尤其不能直接关窗口）。"""
        exp = self._export
        if exp is None:
            return False
        if exp.get("done"):
            return False
        # 排队中（识别完再写）也算在跑：用户视角「还有书在转换」。
        return True

    def _confirm_exit_while_exporting(self):
        """导出未完成时关闭窗口：原生确认框（读屏可直接朗读）。"""
        try:
            title = Path(str((self._export or {}).get("doc") or "")).stem
            msg = ("还有书正在转换（导出），尚未完成。\n\n"
                   "%s\n\n"
                   "现在退出会中断这次导出；已经写出的部分会保留。\n"
                   "确定要退出吗？" % (title or "当前这本书"))
            r = ctypes.windll.user32.MessageBoxW(
                self.hwnd, msg, data.APP_NAME,
                0x00000004 | 0x00000020 | 0x00000100 | 0x00010000)
            # 4=MB_YESNO, 0x20=ICONQUESTION, 0x100=DEFBUTTON2(默认「否」),
            # 0x10000=SETFOREGROUND；返回 6 为 IDYES
            return r == 6
        except Exception:
            _log_exception("confirm_exit_export")
            return True

    def _page_metrics(self):
        """书页翻页的版面估算：每页行数（固定页高）＋每行字数（按控件宽度）。

        行数按 12 磅时一页 34 行折算，字号变大则行数减少，页高基本稳定。
        这只影响「页界画在哪儿」，正文文字、朗读顺序都与页内连续完全一致。
        """
        try:
            _l, _t, r, _b = win32gui.GetClientRect(self.hwnds[ID["rich"]])
            width_px = max(200, int(r - _l))
        except Exception:
            width_px = 800
        try:
            dpi = int(ctypes.windll.user32.GetDpiForWindow(self.hwnd))
        except Exception:
            dpi = 96
        if not dpi:
            dpi = 96
        pt = max(6.0, self.font_size / 2.0)
        char_px = max(6.0, pt * dpi / 72.0)
        # 扣掉书页左右留白（各 1.6 字宽）与竖向滚动条
        avail = max(160, width_px - int(char_px * 3.2) - 24)
        cols = max(10, int(avail / char_px))
        rows = max(10, int(round(34 * 24.0 / float(self.font_size))))
        return rows, cols

    # ---------------- 原图同屏显示（图片格式输入） ----------------
    def _viewer(self):
        """惰性创建原图预览窗口（不影响非图片输入的任何界面）。"""
        v = getattr(self, "_image_viewer", None)
        if v is None:
            try:
                import moxiang_image_view as iv
                v = iv.ImageViewer(self)
                self._image_viewer = v
            except Exception as e:
                self._status("原图窗口不可用：%s" % str(e)[:60])
                return None
        return v

    def _auto_show_original(self, path):
        """打开图片：识别文字的同时把原图放到屏幕上；换回普通书时收起。"""
        is_img = str(path).lower().endswith(
            tuple(getattr(core, "IMAGE_INPUT_EXTS", ())))
        v = getattr(self, "_image_viewer", None)
        if is_img:
            v = self._viewer()
            if v is not None:
                v.show(path)
        elif v is not None and v.visible:
            v.hide(announce=False)

    def _toggle_original_image(self):
        v = self._viewer()
        if v is not None:
            v.toggle()

    def open_document(self, path, jump=None):
        if self.loading:
            return
        # 换书即停掉尚未跑完的多图批量识别，旧批文字不许灌进新书。
        self._cancel_batch()
        _iv_reset = getattr(self, '_image_viewer', None)
        if _iv_reset is not None and hasattr(_iv_reset, 'reset_paths'):
            _iv_reset.reset_paths()
        # 朗读中换书：立刻让上一本噤声，新书载入完成后自动接着念新书。
        # 放在最前面，避免旧书的声音还在念、用户却已经在看新书。
        self._resume_speech_after_load = bool(
            self.speech.speaking and self._speech_is_body)
        if self._resume_speech_after_load:
            self.speech.stop()
            self._speech_is_body = False
            # 旧书迟到的进度事件不能挪新书的光标；新书载入完成后
            # _resume_speech_if_needed 会重新开启跟随。
            self._speech_follow = False
            self._announce_speech("已停止朗读上一本，新书打开后自动接着朗读。")
        # 换书即结束上一本的导出（文件已写入的部分保留）
        self._close_export()
        # 新书从零累积纯文本：导出用的是这份与正文完全同步的片段流，
        # 不依赖「边识别边读」开关，EPUB/TXT 等非 PDF 也能导出。
        with self._text_lock:
            self._doc_text_parts = []
            self._doc_text_len = 0
        # 切换书籍前保存上一本的阅读位置
        self._save_current_position()
        # 也存一份「念到第几个字」：朗读中直接换书时，上一本下次能接着念
        if self.speech.speaking:
            try:
                self.speech.query_pos()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2885")
        self._save_speech_pos()
        # 换书时若实时识别会话仍归属别的书：服务继续收手机字、但已不再写入
        # 新书（_drain_live_text 会丢弃），并把换书前堆积的旧书文字立即取走，
        # 避免它们留到下次会话被灌进新书。明确告知，想让识别写到新书，
        # 需先停止再重新开始会话。
        self._on_live_book_changed(path)
        self.loading = True
        self._cancel_loading = False
        self.current_path = path
        # 图片格式：识别文字的同时把原图显示在屏幕上（F7 可随时开关）。
        self._auto_show_original(path)
        # 一打开就记「当前是哪本书」：即使载入过程中直接关机/强退，
        # 下次启动恢复也能找到它，不会还停留在上一本。
        if self.settings.get("last_book") != str(path):
            self.settings["last_book"] = str(path)
            try:
                data.save_settings(self.settings)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2904")
        self._jump_to = jump
        self._status("正在打开：" + Path(path).name)
        self._progress(0.02)
        win32gui.SetWindowText(self.hwnd, "%s - %s" % (Path(path).name, READER_WINDOW_TITLE))
        if self.settings.get("remember_recent", True):
            # 书库与最近打开是两个独立列表：打开始终记到「最近打开」；
            # 是否同时进书库由设置 ask_add_to_library 决定（默认进书库）。
            data.touch_recent(path, Path(path).name,
                              self.settings.get("max_recent", 12),
                              in_library=bool(
                                  self.settings.get("ask_add_to_library", True)))
        # 「停止后台识别」的可用性只取决于加载状态，不能放在记住最近打开分支内。
        self._refresh_menus()

        self._pending = None
        self._pending_status = None
        self._pending_ratio = None

        # ---- 边识别边读 ----
        # 扫描版 PDF 的 OCR 可能耗时很久，若等全部解析完才显示正文，读屏用户
        # 会长时间面对空白。这里对 PDF 开启增量预览：解析线程每产出一段纯文本，
        # 主线程定时器就把它写进阅读区，读屏可立即从头朗读；解析完成后再用
        # 完整 RTF（含插图、排版）整体替换。EPUB/TXT 等秒级完成，不必增量。
        # 该行为可在「设置 → 阅读」里关闭。
        self._stream_on = (str(path).lower().endswith(".pdf")
                           and bool(self.settings.get("stream_preview", True)))
        # 记录本书是否走过增量预览：整体 RTF 替换时要据此保留用户翻到的位置
        self._stream_used = self._stream_on
        self._stream_lock = threading.Lock()
        self._stream_buf = []
        self._stream_text = ""
        self._stream_shown = 0
        self._stream_tick = 0
        rich = self.hwnds[ID["rich"]]
        # 增量预览期间先解除只读（上一本书结束时是只读），预览用纯文本即可。
        win32gui.SendMessage(rich, EM_SETREADONLY, 0, 0)
        if self._stream_on:
            win32gui.SetWindowText(rich, "")
        # 显示方式与分页参数在主线程算好（读控件尺寸不需要跨线程），
        # 书页翻页的每页行数只影响视觉分页，不影响正文文字。
        _paged = str(self.settings.get("page_view", "flow")) == "page"
        _p_rows, _p_cols = self._page_metrics()

        def on_text(s):
            if not s:
                return
            # 解析线程回调：同步累积全文，并在导出进行中把新识别的
            # 内容直接追加到目标 TXT（与进度上报同一时刻发生）。
            with self._text_lock:
                self._doc_text_parts.append(s)
                self._doc_text_len += len(s)
                exp = self._export
                if (exp is not None and exp.get("doc") == path
                        and exp.get("writing") and not exp.get("error")):
                    try:
                        exp["fh"].write(s)
                        exp["fh"].flush()
                        exp["written"] += len(s)
                    except Exception as e:
                        exp["error"] = str(e)
                        exp["writing"] = False
            if self._stream_on:
                with self._stream_lock:
                    self._stream_buf.append(s)

        def work():
            _r_labels = _reader_perf_labels()
            _r_workers, _r_threads = _reader_perf_params(
                int(self.settings.get("perf", 0) or 0), _r_labels)
            # 后台线程必须先初始化 COM（STA）。解析过程中会动态加载 PIL/lxml/ebooklib/
            # PyMuPDF 等含 COM 依赖的 DLL，若线程未初始化 COM，Windows 会抛出
            # RPC_E_CANTCALLOUT_ININPUTSYNCCALL (0x8001010d) —— 这正是此前
            # 「打开大文件几秒后进程静默消失」的真正原因。
            co_init = -1
            try:
                # MTA：解析线程只做纯运算，不接收任何 COM 回调。用 STA 会让
                # 读屏/注入式 DLL 的 COM 调用排队打进本线程，在文件读取等
                # 不可重入位置触发 0x8001010d；MTA 把回调交给 RPC 线程池。
                co_init = ctypes.windll.ole32.CoInitializeEx(None, 0x0)  # MULTITHREADED
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2985")

            def progress(msg, ratio):
                # 后台线程只写字段，主线程定时器轮询刷新 UI
                self._pending_status = msg
                self._pending_ratio = ratio if ratio is not None else 0.5

            try:
                rtf, meta = reader.load_document(
                    path, progress=progress, font_size=self.font_size,
                    on_text=on_text,
                    repair_garbled=bool(self.settings.get("repair_garbled", True)),
                    ocr_page_limit=int(self.settings.get("ocr_page_limit", 0) or 0),
                    should_stop=(lambda: self._cancel_loading),
                    faithful=True,
                    page_mode=_paged,
                    page_rows=_p_rows, page_cols=_p_cols,
                    threads=_r_threads, workers=_r_workers,
                    use_dml=True)  # 强制 GPU
                if rtf is None and isinstance(meta, dict) and "error" not in meta:
                    meta["error"] = "读取失败"
                self._pending = (rtf, meta)
            except Exception as e:
                self._pending = (None, {"error": "%s\n%s" % (e, traceback.format_exc(limit=3))})
            finally:
                if co_init in (0, 1):  # S_OK / S_FALSE，成对反初始化
                    try:
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:3014")

        threading.Thread(target=work, daemon=True).start()

    def _poll_pending(self):
        """主线程定时器：轮询后台加载结果并刷新界面。"""
        # 朗读到一段：由 100ms 定时器在主线程同步读屏光标，比自定义窗口
        # 消息更稳妥（消息若被别处吞掉，光标会一直钉在起点）。
        try:
            # 刚停止朗读：不管服务有没有补回应答，先用最后一次已知位置
            # 把光标对齐，避免停在上一整段的段首。
            if (getattr(self, "_speech_follow_final", False)
                    and not self.speech.speaking):
                self._speech_follow_final = False
                last = int(getattr(self.speech, "pos_offset", 0) or 0)
                if last > 0:
                    self._speech_seg_off = last
            off = int(getattr(self, "_speech_seg_off", 0) or 0)
            if off != getattr(self, "_speech_seg_applied", -1):
                self._apply_speech_seg()
        except Exception:
            _log_exception("speech_seg_poll")
        # 阅读时长静默累计：只做时间比较，不弹任何提示，不抢焦点。
        try:
            self._tick_read_time()
        except Exception:
            _log_exception("read_time_tick")
        try:
            self._toc_apply_pending()
        except Exception:
            _log_exception("toc_apply")
        # 朗读进度：定时问朗读进程念到第几个字，并顺手存盘；
        # 深度校对开着时，打开书后在后台把开头正文先校对好。
        try:
            self._speech_pos_tick()
            self._polish_tick()
        except Exception:
            _log_exception("speech_pos_tick")
        # 导出收尾消息优先展示，避免被同一帧的识别进度覆盖。
        done = getattr(self, "_export_done", None)
        if done is not None:
            self._export_done = None
            exp, text, ratio = done
            if self._export is exp:
                self._export = None
                self._say(text)          # 导出结果必须让读屏念出来
                self._progress(ratio)
                try:
                    exp["_monitor_done"] = True
                    self._monitor.finish(not str(text).startswith("导出失败"),
                                         text, chars=exp.get("written"))
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:3066")
        s = getattr(self, "_pending_status", None)
        if s:
            self._pending_status = None
        r = getattr(self, "_pending_ratio", None)
        if r is not None:
            self._pending_ratio = None
        exp = self._export
        if exp is not None and exp.get("dumping"):
            # 首轮导出阶段：显示导出进度，识别进度先暂存不覆盖。
            self._say_progress(exp.get("status") or "正在导出已识别内容…")
            if exp.get("progress") is not None:
                self._progress(exp["progress"])
        else:
            if s:
                if exp is not None and exp.get("writing"):
                    s = "%s｜已续写 %d 字到 TXT" % (s, exp["written"])
                self._say_progress(s)
            exporting = (exp is not None and exp.get("started")
                         and not exp.get("done")
                         and exp.get("progress") is not None
                         and not self.loading)
            if exporting:
                # 其它格式导出：进度条按实际写出比例走，读屏随之播报。
                self._progress(exp["progress"])
                if not s:
                    self._say_progress(exp.get("status") or "正在导出…")
            elif r is not None:
                self._progress(r)
        # 独立进度窗口：页数与时长按最新的「第 x/y 页」和写出比例刷新
        if exp is not None and not exp.get("done"):
            self._update_export_monitor(s, r, exp)
        p = getattr(self, "_pending", None)
        # 边识别边读：只把「新增片段」追加到 RichEdit 末尾。
        # 旧实现用 SetWindowText 整体替换，最迟每 800ms 把插入点和滚动位置
        # 重置到开头，导致扫描版 PDF 加载期间 PageDown / ↓ 看起来毫无反应；
        # 且无新增文本时也会反复重设，读屏会不断重读全文。
        if getattr(self, "_stream_on", False) and p is None:
            with self._stream_lock:
                if self._stream_buf:
                    self._stream_text += "".join(self._stream_buf)
                    self._stream_buf = []
            new_len = len(self._stream_text) - self._stream_shown
            if new_len > 0 and (new_len >= 400 or
                                win32api.GetTickCount() - self._stream_tick >= 800):
                rich_append_text(self.hwnds[ID["rich"]],
                                 self._stream_text[self._stream_shown:])
                self._stream_shown = len(self._stream_text)
                self._stream_tick = win32api.GetTickCount()
                self._status("正在边识别边读：已读出 %d 字…" % self._stream_shown)
        if p is not None:
            self._pending = None
            self._stream_on = False
            self._apply_document(p[0], p[1])

    # ---------------- 打开文档后焦点交正文 ----------------
    def _is_window_active(self):
        """本窗口是否为前台窗口（焦点只有在前台窗口内才真正生效）。"""
        try:
            u32 = ctypes.windll.user32
            u32.GetForegroundWindow.restype = wintypes.HWND
            return u32.GetForegroundWindow() == self.hwnd
        except Exception:
            return False

    def _request_body_focus(self):
        """文档加载完成后登记待办：焦点应在正文区。

        启动时不抢前台，窗口可能尚未激活；此时直接 SetFocus 只是线程内局部
        焦点，用户切过去会被 Windows 重新分配给工具栏按钮。所以前台时立即
        投递交付消息，非前台时留到 WM_ACTIVATE（窗口首次激活）再交付。
        """
        if not self.settings.get("focus_body", True):
            self._focus_body_pending = False
            return
        self._focus_body_pending = True
        # 无条件投递：文档载入完成的时刻窗口可能尚未激活，无条件 SetFocus
        # 会设好线程内焦点，等用户切过来时自然落在正文区。
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_FOCUS_BODY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3147")

    def _deliver_body_focus(self):
        """把键盘焦点真正交给正文区，并通知读屏软件。

        窗口未激活时 SetFocus 可能失败；这里用 GetFocus 复核，只有确实
        生效才清零 _focus_body_pending，否则保留待办，等 WM_ACTIVATE
        （用户真正切过来）再投递一次。正文区是唯一 WS_TABSTOP 控件，
        激活后系统默认焦点也会落在它上面，不会被工具栏按钮覆盖。
        """
        if not self.settings.get("focus_body", True):
            return
        # 有模态对话框（设置/书签/书库等）打开时不要抢焦点：这类消息由
        # 窗口激活或文档加载投递到主窗口，若此时正开着对话框，正文会把
        # 焦点从对话框里拽走，读屏只读到对话框标题、Tab 全落在正文上，
        # 表现为「设置打不开/切不进任何选项」。关窗后对话框自己会交回焦点。
        try:
            if ui.modal_dialog_open:
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3167")
        rich = self.hwnds.get(ID["rich"])
        if not rich:
            return
        try:
            cur = _user32.GetFocus()
            if cur == rich:
                self._focus_body_pending = False
                return
            _user32.SetFocus(rich)
            if _user32.GetFocus() == rich:
                notify_a11y(rich, EVENT_OBJECT_FOCUS)
                self._focus_body_pending = False
            # 仍未生效（窗口未激活）时保留 pending，等激活后再试
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3182")

    def _apply_document(self, rtf, meta):
        self.loading = False
        # 识别结束：若正在导出，关闭文件并播报最终字数（失败/停止同样收尾）
        self._export_load_done()
        # 文档处理完毕，「视图 → 停止后台识别」应恢复为不可用
        try:
            self._refresh_menus()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3192")
        rich = self.hwnds[ID["rich"]]
        if rtf is None:
            self._plain_text = None
            err = meta.get("error", "读取失败") if isinstance(meta, dict) else str(meta)
            kind = (meta.get("error_kind", "") if isinstance(meta, dict) else "")
            win32gui.SendMessage(rich, EM_SETREADONLY, 0, 0)   # 允许写入提示文字
            if kind == "drm_or_corrupt":
                # DRM / 损坏：把中文说明写进正文区，用户和读屏都能看到，
                # 而不是对着空白页发懵。用纯文本写入，避免 RTF 转义。
                try:
                    stream_in_text(rich, str(err))
                except Exception:
                    win32gui.SendMessage(rich, win32con.WM_SETTEXT, 0, str(err))
                self._status("无法打开：文件可能已损坏或带 DRM 加密。")
                self._say("无法打开这本书：文件可能已损坏，或者带有 DRM 加密保护。"
                          "本软件不支持打开或转换 DRM 文件。")
            else:
                # 其它失败：给出简短中文概括，英文异常只留在状态栏后半段
                win32gui.SendMessage(rich, win32con.WM_SETTEXT, 0,
                                     "这本书打开失败。\n%s" % str(err).split("\n")[0])
                self._status("读取失败：" + str(err).split("\n")[0])
                self._say("这本书打开失败，请看屏幕提示。")
            win32gui.SendMessage(rich, EM_SETREADONLY, 1, 0)
            self._progress(0)
            self._resume_speech_after_load = False
            self._focus_body_pending = False   # 打开失败不抢焦点
            return
        self._last_rtf = rtf          # 字号调整时无需重新解析源文件
        # meta 里带着逐页/逐文件的字符位置，目录定位要用，必须先赋值
        if isinstance(meta, dict):
            self.meta = meta
            # 图片来源的「原图原位置插图」元素流：导出为时交给成书引擎，
            # 保证书页照片里的插图按原图、原位置一起输出。
            self._image_elements = list(meta.get("image_elements") or [])
        # 正文就绪后再解析目录：目录要按正文的实际字符位置定位
        try:
            self._toc_reset()
        except Exception:
            _log_exception("toc_reset")
        # 增量预览期间用户可能已用 PageDown / ↓ 翻到正文中段，整体替换前记下，
        # 否则识别一完成就会把读屏位置拉回开头。
        stream_pos = None
        if getattr(self, "_stream_used", False):
            try:
                stream_pos = rich_get_sel(rich)[0]
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3239")
        # 超大文档：core 会给一段与 RTF 逐字相同的纯文本，直接灌进去。
        # 走 RTF 的话 RichEdit 要解析几十 MB 的 \uNNNN 转义，主线程被堵几分钟。
        plain = meta.get("plain_text") if isinstance(meta, dict) else None
        self._plain_text = plain or None
        if plain:
            # 灌入这几百万字期间界面不处理消息，先把提示画出来，
            # 否则读屏用户会只听到「正在加载」，然后几分钟没有任何反馈。
            self._status("正在排版 %d 万字，请稍候…" % (len(plain) // 10000))
            try:
                win32gui.UpdateWindow(rich)
                win32gui.UpdateWindow(self.hwnds[ID["status"]])
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3252")
            stream_in_text(rich, plain)
        else:
            stream_in_rtf(rich, rtf)
        # 插入点优先级：书签跳转 > 增量预览时用户翻到的位置 > 上次阅读位置 > 开头
        pos = getattr(self, "_jump_to", None)
        if pos is None and stream_pos:
            pos = stream_pos
        if pos is None and self.settings.get("restore_position", True):
            pos = data.get_position(self.current_path)
        # 书库里的书与网页端从书库 / 书签入口打开共用一个进度：网页端刚读过
        # （共享进度比本机上次位置新）时按同一比例换算到电脑端正文，接着读。
        # 书签跳转与增量预览位置优先，不被共享进度覆盖。
        if getattr(self, "_jump_to", None) is None and stream_pos is None:
            try:
                ratio, ts, psrc = data.get_shared_progress(self.current_path)
                if ratio is not None and psrc == "web" and \
                        data.shared_progress_newer_than_positions(self.current_path, ts):
                    n = self._text_len()
                    if n > 0:
                        pos = max(0, min(int(round(ratio * n)), n))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3274")
        if pos:
            n = self._text_len()
            pos = max(0, min(int(pos), n))
            rich_set_sel(rich, pos, pos)
        else:
            rich_set_sel(rich, 0, 0)
        win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        mode = meta.get("mode", "")
        pages = meta.get("pages", 0)
        chars = meta.get("chars", 0)
        imgs = meta.get("images", 0)
        desc = "已打开：%s｜%s" % (meta.get("path", ""), mode)
        if pages:
            desc += "｜%d 页" % pages
        desc += "｜%d 字" % chars
        if imgs:
            desc += "｜%d 张插图" % imgs
        desc += "。" + ("纯文本模式（本书字数过多，为避免卡顿不保留排版与插图）。"
                        if plain else "") + BODY_HINT
        self.meta = meta
        # 扫描版/混合 PDF 以及单张图片都允许编辑识别文字；普通文字版不开放。
        _ext = str(meta.get("ext", "") or "").lower()
        self._ocr_editable = bool(_ext in getattr(core, "IMAGE_INPUT_EXTS", ())
                                  or (meta.get("pages") and "ocr" in str(meta.get("mode", "")).lower()))
        self._open_tick = win32api.GetTickCount()
        self._status(desc)
        self._progress(1.0)
        notify_a11y(rich, EVENT_OBJECT_NAMECHANGE)
        self._jump_to = None
        # 打开完成后把焦点交给正文区（可在设置里关闭）：读屏用户打开即可
        # 用下光标 / 读屏「从当前位置朗读」，无需先按 Tab 切过工具栏。
        # 焦点交付走 _request_body_focus：窗口未激活时留待 WM_ACTIVATE，
        # 避免被 Windows 的默认焦点分配覆盖（详见该函数注释）。
        self._request_body_focus()
        # EN_SETFOCUS 可能异步到达；仅在内容确实不同的情况下兜底写回，
        # 避免同一段打开信息被读屏重复朗读两遍。
        if get_text(self.hwnds[ID["status"]]).strip() != desc.strip():
            self._status(desc)
        # 换书前正在朗读正文：新书已就绪，立刻接着念新书（不等用户再按 Ctrl+P）
        self._resume_speech_if_needed()

    def _resume_speech_if_needed(self):
        """朗读中按 Ctrl+O 换书：新书载入完成后自动接着朗读新书正文。

        以前换书只是把旧书的声音留在后台继续念，或者干脆停掉要用户自己
        再按一次朗读键。现在旧书在打开动作开始时立刻噤声，新书一载入就
        用同一个语音库从新书开头继续念，状态栏也会说明。
        """
        if not getattr(self, "_resume_speech_after_load", False):
            return
        self._resume_speech_after_load = False
        text = self._speech_body()
        if not text.strip():
            self._announce_speech("新书正文为空，未继续朗读。")
            return
        # 新书从开头念：把旧书留下的绝对偏移一起清掉，否则段事件会
        # 把新书光标挪到旧书的字数位置上去。
        self.speech.pos_offset = 0
        self._speech_seg_off = 0
        self._speech_seg_applied = -1
        self._speech_follow = True
        self._speech_follow_final = False
        ok = self.speech.speak(text, abs_base=0)
        if ok:
            self._speech_is_body = True
            self._announce_speech("已切换到新书，继续朗读。")
        else:
            self._announce_speech("新书已打开，但朗读服务未能启动。")
        self._build_menu()

    def change_font(self, delta):
        self.font_size = max(12, min(48, self.font_size + delta))
        rich = self.hwnds[ID["rich"]]
        if getattr(self, "_plain_text", None):
            # 纯文本模式没有 \fs 标记：整篇改一次字符格式即可，不必重新灌文字
            set_all_font_size(rich, self.font_size)
            self._status("字号已调整：%d 磅" % (self.font_size // 2))
            return
        rtf = getattr(self, "_last_rtf", None)
        if rtf:
            # 原先用的 EM_SETFONTSIZE(WM_USER+107) 并非 RichEdit 有效消息，
            # 字号调整从未生效。改为在缓存的 RTF 上整体替换 \fs，再走一次
            # 已验证的 stream_in_rtf 路径（自动处理只读切换与图片渲染）。
            sel = win32gui.SendMessage(rich, win32con.EM_GETSEL, None, None)
            start = sel & 0xFFFF
            # 按增量调整每个 \fs，保留标题相对正文的字号差（+6）
            new_rtf = re.sub(
                r"\\fs(\d+)",
                lambda m: "\\fs%d" % (int(m.group(1)) + delta), rtf)
            self._last_rtf = new_rtf
            stream_in_rtf(rich, new_rtf)
            rich_set_sel(rich, start, start)
            win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        self._status("字号已调整：%d 磅" % (self.font_size // 2))

    def set_page_view(self, mode):
        """显示方式：flow = 页内连续（原书排版，读屏一路连读）；page = 书页翻页。

        两种方式正文文字逐字相同，只差显示：页内连续不分页；书页翻页在正文里
        插入页界分隔行与左右留白。文字始终连续存放在同一个 RichEdit 里，因此
        读屏连续朗读、查找、书签、全选、导出都不受影响，翻页只是视觉与滚动。
        """
        mode = "page" if str(mode) == "page" else "flow"
        if str(self.settings.get("page_view", "flow")) == mode:
            self._say("已经是%s。" % ("书页翻页" if mode == "page" else "页内连续"))
            return
        self.settings["page_view"] = mode
        try:
            data.save_settings(self.settings)
        except Exception:
            _log_exception("save_page_view")
        self._refresh_menus()
        if mode == "page":
            msg = ("书页翻页：开。正文按页分栏，PageDown、PageUp 或滚轮翻页；"
                   "文字仍连续，读屏可照常连读。")
        else:
            msg = "页内连续：开。按原书排版连续显示，方向键一路连读，不再分页。"
        self._say(msg)
        path = getattr(self, "current_path", "")
        if path and os.path.isfile(str(path)):
            if self._export is not None:
                self._status(msg + "（本书正在转换，显示方式在下次打开时生效）")
                return
            try:
                rich = self.hwnds[ID["rich"]]
                pos = rich_get_sel(rich)[0]
            except Exception:
                pos = None
            # 重新按新显示方式渲染；阅读位置沿用当前光标位置，不会跳回开头
            self.open_document(path, jump=pos)

    def find_next(self):
        rich = self.hwnds[ID["rich"]]
        term = get_text(self.hwnds[ID["findedit"]]).strip()
        if not term:
            self._status("请先输入要查找的文字。")
            return
        # 从当前光标之后查找，找不到则从第 0 字符回绕
        sel = win32gui.SendMessage(rich, win32con.EM_GETSEL, None, None)
        start = sel & 0xFFFF
        for begin in (start, 0):
            ft = FINDTEXTEX()
            ft.chrg.cpMin = begin
            ft.chrg.cpMax = -1
            ft.lpstrText = term
            # FR_DOWN：从 cpMin 向文档末尾正向查找；不带此标志会反向查找
            res = win32gui.SendMessage(rich, EM_FINDTEXTEX, 0x00000001,
                                       int(ctypes.addressof(ft)))
            if res >= 0:
                pos = ft.chrgText.cpMin
                rich_set_sel(rich, pos, pos + len(term))
                win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
                self._status("已找到：%s" % term)
                return
        self._status("未找到：%s" % term)

    # ---------------- 标准菜单命令 ----------------
    def _live_notify(self):
        """网关常驻的实时识别服务线程 → 主线程：只投递消息，不碰控件。"""
        try:
            mid = getattr(self, "WM_APP_LIVE_TEXT", 0) or WM_APP_LIVE_TEXT
            win32gui.PostMessage(self.hwnd, mid, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3438")

    def _live_connected(self):
        """手机浏览器首次打开实时识别页：只投递消息，会话建立交给主线程。

        合并统一入口后，手机是从首页「相机实时识别」链接直接进 /r/live/，
        不会再打开阅读器的引导页；此前本回调直接调用 _status(..., announce=True)
        会抛 TypeError（_status 只收 text）被吞掉，且没有任何地方把常驻 live
        服务绑定成电脑端会话，导致「手机在朗读、电脑没反应」。
        """
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_LIVE_SESSION, 1, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3451")

    def _ensure_live_session(self):
        """把网关常驻 live 服务绑定为主线程的实时识别会话（幂等，仅主线程调用）。

        统一入口合并后 _live_svc 只在 show_live_ocr()（打开引导页）里设置，
        而手机走首页链接时引导页从未打开：_drain_live_text() 直接 return，
        识别文字堆在 _pending 无限积压、正文一片空白；同时常驻服务的去重
        历史 _appended 自程序启动一直累积，新扫到的文字被判重，手机端也
        几乎不再朗读。这里补上自动接管：绑定当前打开的书为归属、丢弃会话
        前堆积、重置去重历史、正文转为可编辑；换书/清空的防串写逻辑沿用。
        """
        binding = getattr(self, "_gw_binding", None)
        svc = getattr(binding, "live", None) if binding else None
        if svc is None or getattr(self, "_live_stopped", False):
            return False
        cur = getattr(self, "_live_svc", None)
        if cur is not None and getattr(self, "_live_owner_path", None) is not None:
            return False
        self._live_svc = svc
        self._live_owner_path = str(getattr(self, "current_path", "") or "")
        self._live_mismatch_notified = False
        self._live_last_hint = ""
        self._live_pending_say = ""
        self._live_last_say_at = 0.0
        self._live_body_editable = True
        self._start_live_session(svc, external=True)
        try:
            _user32.SendMessageW(self.hwnds[ID["rich"]], EM_SETREADONLY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3481")
        self._say("手机已连接实时识别，识别文字会追加到当前正文。", force=True)
        return True

    # ---------------- 统一「连接手机」入口 ----------------
    def show_phone_connect(self):
        """统一手机入口：一个二维码/地址涵盖当前全部功能。

        两个应用二维码与地址已合并到 8765 网关。本窗口只展示统一入口，
        手机扫码进首页后按当前运行的程序自动列出能力，无需分「传文件 /
        连接相机」。后台服务由 binding 常驻，本窗口开关都不启停服务。
        """
        binding = getattr(self, "_gw_binding", None)
        if binding is None:
            self._say("手机网关尚未就绪，请稍候重试。", force=True)
            return
        try:
            from moxiang_reader_phone import ReaderPhoneConnectDialog
            dlg = ReaderPhoneConnectDialog(self, binding=binding)
            dlg.run()
        except Exception as e:
            self._say("连接手机窗口打开失败：%s" % str(e)[:80], force=True)

    # ---------------- 手机相机实时识别 ----------------
    def show_live_ocr(self):
        """「视图 → 手机相机实时识别」：打开或唤醒连接引导页。

        引导页可隐藏但不断联：隐藏期间服务继续运行，认出的文字继续追加到
        正文；从本入口再次进入会直接唤醒隐藏的窗口，不重启服务、不换配对码。
        """
        dlg = getattr(self, "_live_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._live_dlg = None
                self._live_svc = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_live_ocr(dlg)
                return
        if dlg is not None:
            self._say("手机相机实时识别窗口已经打开。", force=True)
            return
        try:
            from moxiang_live_ui import LiveOcrDialog
        except Exception as e:
            self._say("实时识别功能加载失败：%s" % str(e)[:100], force=True)
            return
        # 对话框的服务线程回调通过窗口对象取这个消息号，挂在 app 上最稳。
        self.WM_APP_LIVE_TEXT = WM_APP_LIVE_TEXT
        try:
            self._live_base_text = get_text(self.hwnds[ID["rich"]])
        except Exception:
            self._live_base_text = ""
        # 记录本次实时识别会话「归属」哪本书。网关常驻服务不会因换书停止，
        # 但识别文字只能追加到启动会话时打开的那本书；换书后继续 drain 会把
        # 手机识别的字串到新书正文里（更糟的是「清空已识别文字」会用旧书的
        # base 覆盖新书）。用归属路径挡住这种跨书串写。
        self._live_owner_path = str(getattr(self, "current_path", "") or "")
        self._live_mismatch_notified = False
        self._live_stopped = False
        self._live_last_hint = ""
        self._live_pending_say = ""
        self._live_last_say_at = 0.0
        # 实时识别会话期间正文保持可编辑：用户可删除误扫/不需要的文字。
        # 注意只解除只读，不清空正文、不动服务端去重历史。
        self._live_body_editable = True
        try:
            _user32.SendMessageW(self.hwnds[ID["rich"]], EM_SETREADONLY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3553")
        binding = getattr(self, "_gw_binding", None)
        dlg = LiveOcrDialog(self, svc=(binding.live if binding else None))
        self._live_dlg = dlg
        self._live_svc = dlg.svc
        self._start_live_session(dlg.svc, external=bool(getattr(dlg, "_external_svc", False)))
        try:
            dlg.run()
        finally:
            self._after_live_ocr(dlg)

    def _after_live_ocr(self, dlg):
        """一轮模态循环结束：隐藏则保留服务与窗口，真正关闭才清理。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            # 【修复：识别后读不到正文 / 感觉窗口消失】
            # 引导页被 SW_HIDE 后，读屏（NVDA）的焦点会停留在已隐藏的引导页上；
            # run() 结束时那次同步 SetFocus 在窗口刚启用、尚未成为前台时并不可靠，
            # 于是 NVDA 不读正文——全盲用户的主观感受就是「窗口消失了、读不到字」。
            # 这里走主窗口的延迟焦点交付机制：消息进主循环后再 SetFocus + 发
            # EVENT_OBJECT_FOCUS，焦点真正落回正文，读屏才会跟着读到新识别的文字。
            self._request_body_focus()
            self._status("连接引导页已隐藏，实时识别仍在继续；焦点已回到正文，"
                         "用光标浏览或编辑追加的文字，从「视图 → 手机相机实时识别」"
                         "可重新唤醒引导页。")
            return
        self._end_live_session_queue()
        self._live_dlg = None
        self._live_svc = None
        self._live_owner_path = None
        self._live_mismatch_notified = False
        # 真正停止：手机页面若还在送帧也不再自动接管，直到页面重连或菜单重开。
        self._live_stopped = True
        # 会话真正结束：正文恢复只读，用户已编辑/删除的文字原样保留在正文中；
        # 服务端去重历史不因删字而清空，重扫旧文字仍不会再送入。
        self._live_body_editable = False
        try:
            _user32.SendMessageW(self.hwnds[ID["rich"]], EM_SETREADONLY, 1, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3594")
        self._flush_live_say(force=True)
        self._status("手机相机实时识别已停止，识别到的文字保留在正文中。")

    # ---------------- 手机传文件转换 ----------------
    def show_phone_convert(self):
        """「文件 → 手机传文件转换」：打开或唤醒传文件转换引导页。

        与「手机相机实时识别」互不干扰（不同服务、端口、配对码）。引导页可
        隐藏但不断联：隐藏期间服务继续运行，从本入口或 F9 再次进入会直接
        唤醒隐藏的窗口，不重启服务、不换配对码。
        """
        dlg = getattr(self, "_convert_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._convert_dlg = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_phone_convert(dlg)
                return
        if dlg is not None:
            self._say("手机传文件转换窗口已经打开。", force=True)
            return
        try:
            from moxiang_reader_phone import ReaderPhoneConvertDialog
        except Exception as e:
            self._say("手机传文件转换功能加载失败：%s" % str(e)[:100], force=True)
            return
        binding = getattr(self, "_gw_binding", None)
        dlg = ReaderPhoneConvertDialog(self, svc=(binding.read_conv if binding else None))
        self._convert_dlg = dlg
        try:
            dlg.run()
        finally:
            self._after_phone_convert(dlg)

    def _after_phone_convert(self, dlg):
        """一轮模态循环结束：隐藏则保留服务，真正关闭才清理引用。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            self._request_body_focus()
            self._status("连接引导页已隐藏，手机传文件转换仍在继续；"
                         "从「文件 → 手机传文件转换」或按 F9 可重新唤醒。")
            return
        self._convert_dlg = None
        self._status("手机传文件转换服务已停止。")

    def _append_live_text(self, s):
        """把新增识别文字追加到正文 RichEdit 末尾（不改原文件、保住光标）。"""
        if not s:
            return
        rich = self.hwnds[ID["rich"]]
        prefix = ""
        try:
            n = _user32.SendMessageW(rich, win32con.WM_GETTEXTLENGTH, 0, 0)
            if n:
                prefix = "\r\n"
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3657")
        # 正文平时是只读的：临时解除再恢复，追加后光标不动。
        # 但手机实时识别会话期间要保持可编辑，让用户能删除误扫/不需要的文字，
        # 所以这种场景下追加后不锁回只读。
        _user32.SendMessageW(rich, EM_SETREADONLY, 0, 0)
        try:
            rich_append_text(rich, prefix + s)
        finally:
            if not getattr(self, "_live_body_editable", False):
                _user32.SendMessageW(rich, EM_SETREADONLY, 1, 0)
        # 导出为 TXT 用的累积文本同步跟上，避免追加的文字导出时丢失。
        try:
            with self._text_lock:
                self._doc_text_parts.append(prefix + s)
                self._doc_text_len += len(prefix + s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3673")

    def _say_live_text(self, text):
        """电脑上立刻播报识别到的文字；短片段合并，避免逐帧念成结巴。"""
        now = time.monotonic()
        pending = getattr(self, "_live_pending_say", "")
        if now - getattr(self, "_live_last_say_at", 0.0) < 1.0:
            self._live_pending_say = (pending + " " + text).strip()[:1200]
            return
        full = (pending + " " + text).strip() if pending else text
        self._live_pending_say = ""
        self._live_last_say_at = now
        self._speak_live(full)

    def _flush_live_say(self, force=False):
        p = getattr(self, "_live_pending_say", "")
        if not p:
            return
        now = time.monotonic()
        if not force and now - getattr(self, "_live_last_say_at", 0.0) < 1.0:
            return
        self._live_pending_say = ""
        self._live_last_say_at = now
        self._speak_live(p)

    def _speak_live(self, text):
        if not text:
            return
        try:
            import moxiang_speech
            if moxiang_speech.nvda_say(text):
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3706")
        # 没有 NVDA 时退到标准 UIA 通知，读屏一样会把这句话念出来。
        uia_notify(self.hwnd, text)

    def _start_live_session(self, svc, external=False):
        """新建实时识别会话：绑定服务前先清掉会话建立前的残留。

        网关常驻服务在程序启动即运行，引导页未打开时手机送来的帧会堆在
        svc 的待取队列里；常驻服务的去重历史也可能属于上一本书或上一次
        会话。启动自动恢复上次的书、或换书后重新开会话时若直接 drain，
        堆积文字会被一次性灌进新书；去重历史不重置则会让新书里与旧书
        相同的文字被判重而漏字。故：一律丢弃堆积队列，复用常驻服务时
        再重置去重历史与统计（自建服务本来就是全新对象，无需重置）。
        """
        if svc is None:
            return
        try:
            svc.drain()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3725")
        if external:
            try:
                svc.clear_text()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3730")

    def _on_live_book_changed(self, new_path):
        """换书：常驻服务继续收手机字，但旧书文字立即丢弃并只提示一次。"""
        try:
            owner = getattr(self, "_live_owner_path", None)
            svc = getattr(self, "_live_svc", None)
            if owner is None or owner == str(new_path) or svc is None:
                return
            try:
                svc.drain()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3742")
            self._status("已换书；正在进行的实时识别仍属于原来那本书，"
                         "识别文字不会写入这本新书。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3746")

    def _end_live_session_queue(self):
        """真正关闭会话（常驻服务不停）：丢弃关闭期间堆积的识别文字。"""
        svc = getattr(self, "_live_svc", None)
        if svc is None:
            return
        try:
            svc.drain()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3756")

    def _drain_live_text(self):
        svc = getattr(self, "_live_svc", None)
        if svc is None:
            # 兜底：手机页面已连接但 on_connect 未触发（重连/服务重启等），
            # 第一帧文字到达时就地接管常驻服务，仍在主线程执行。
            if not self._ensure_live_session():
                return
            svc = self._live_svc
        # 会话归属的书已被换掉：手机识别文字不再写入新书，直接丢弃，
        # 只提示一次，避免识别内容串进另一本书、也避免刷屏。
        owner = getattr(self, "_live_owner_path", None)
        current = str(getattr(self, "current_path", "") or "")
        if owner is not None and current != owner:
            try:
                drained = list(svc.drain())  # 仍要取走，避免服务队列无限堆积
            except Exception:
                drained = []
            if drained and not getattr(self, "_live_mismatch_notified", False):
                self._live_mismatch_notified = True
                self._status("实时识别仍在继续，但已换书，识别文字不再写入新书。"
                             "如需把字写到这本书，请先停止实时识别再重新开始。")
            return
        for r in svc.drain():
            hint = r.get("hint") or ""
            if hint:
                self._live_last_hint = hint
                self._status("对准提示：%s（已追加 %d 字）"
                             % (hint, int(r.get("total", 0)) or 0))
            added = r.get("added") or ""
            if added:
                self._append_live_text(added)
                self._say_live_text(added)
        self._flush_live_say()

    def _clear_live_text(self):
        """「清空已识别文字」：把正文恢复成实时识别开始前的样子。"""
        # 换书后不能用旧书的 base 覆盖当前新书正文，否则新书内容被抹成旧书。
        owner = getattr(self, "_live_owner_path", None)
        current = str(getattr(self, "current_path", "") or "")
        if owner is not None and current != owner:
            self._status("实时识别属于另一本书，已跳过清空，避免覆盖当前书的正文。")
            return
        base = getattr(self, "_live_base_text", "") or ""
        try:
            stream_in_text(self.hwnds[ID["rich"]], base)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3804")
        try:
            with self._text_lock:
                self._doc_text_parts = [base] if base else []
                self._doc_text_len = len(base)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3810")

    # ---------------- 3.0 合并版：转换界面入口与当前任务进度 ----------------
    def suite_show_converter(self):
        """Alt → 转换(&C) / 托盘菜单：打开转换界面，主界面暂时隐藏。"""
        conv = getattr(self, "_suite_conv_app", None)
        if not conv:
            self._status("转换界面尚未就绪。")
            return
        try:
            conv.suite_show()
            self._status("已打开转换界面；按 Alt 打开文件菜单可返回主界面。")
        except Exception:
            _log_exception("suite_show_converter")
            self._status("无法打开转换界面。")

    def _suite_conv_cmd(self, cid):
        """工具栏按钮 / 转换菜单：暂停、继续、停止转换，转发给转换界面。"""
        conv = getattr(self, "_suite_conv_app", None)
        if not conv:
            return
        names = {MID_SUITE_PAUSE: ("pause_queue", "已暂停转换。"),
                 MID_SUITE_RESUME: ("resume_queue", "已继续转换。"),
                 MID_SUITE_STOP: ("stop_queue", "已停止转换。")}
        hit = names.get(cid)
        if not hit:
            return
        try:
            getattr(conv, hit[0])()
            self._status(hit[1])
        except Exception:
            _log_exception("suite_conv_cmd")

    def suite_progress_update(self, running, paused, text):
        """由转换界面的托盘代理调用：工具栏按当前任务切换显示内容与操作。"""
        if not getattr(self, "_suite_mode", False):
            return
        I = ID
        text = str(text or "")[:120]
        def show(cid, on):
            h = self.hwnds.get(cid)
            if h:
                try:
                    win32gui.ShowWindow(h, win32con.SW_SHOW if on else win32con.SW_HIDE)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:3855")
        show(901, not running)
        show(I["tasktext"], running)
        show(I["btn_pause"], bool(running and not paused))
        show(I["btn_resume"], bool(running and paused))
        show(I["btn_stop"], bool(running))
        if running:
            try:
                set_text(self.hwnds[I["tasktext"]],
                         "转换进度：" + (text or "准备中")[:40])
                notify_a11y(self.hwnds[I["tasktext"]], EVENT_OBJECT_NAMECHANGE)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3867")
            m = re.search(r"(\d+)%", text)
            if m:
                self._progress(int(m.group(1)) / 100.0)
            if text and text != getattr(self, "_suite_last_progress_text", ""):
                self._suite_last_progress_text = text
                self._status(text)
        elif getattr(self, "_suite_last_progress_text", ""):
            self._suite_last_progress_text = ""
            self._status("就绪。按 Alt 键或 F10 打开菜单，Ctrl+O 打开电子书；"
                         "Alt → 转换(&C) 可进入转换界面。")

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
            win32gui.SetFocus(self.hwnds[I["findedit"]])
            notify_a11y(self.hwnds[I["findedit"]], EVENT_OBJECT_FOCUS)
            self._status(FIND_HINT)
        elif cid == MID_VIEW_FINDNEXT:
            self.find_next()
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
        """从正文区取纯文本（朗读全文），复用可靠的 WM_GETTEXT 实现。"""
        try:
            return get_text(self.hwnds[ID["rich"]])
        except Exception:
            return ""

    def _announce_speech(self, text):
        self._status(text)

    def _on_speech_notice(self, message):
        """朗读服务发来的提示：在后台线程里只能投递，状态栏由主线程改。"""
        if not message:
            return
        self._speech_notice = message
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_SPEECH_NOTICE, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4072")

    def _on_speech_seg(self, off):
        """朗读服务在后台线程报「念到全书第几个字」：只投递，不碰控件。"""
        try:
            off = max(0, int(off or 0))
        except Exception:
            return
        if off <= 0:
            return
        # 只记数，真正的控件操作交给主线程 100ms 定时器（_poll_pending）。
        # 后台线程绝不碰 RichEdit，避免跨线程操作控件。
        self._speech_seg_off = off

    def _apply_speech_seg(self):
        """主线程：让读屏光标跟着朗读走，并把两份进度一起落盘。

        用户反馈：内置朗读念了一页、两页、十页，插入点还钉在最后一次
        手动停留的地方，按停止后用读屏接着读就完全对不上。这里每念到
        一段就刷新一次插入点与视图（不改焦点、不抢前台、不朗读提示），
        并同时把「光标位置」与「语音库续读位置」写成同一个数。
        """
        self._speech_seg_applied = int(getattr(self, "_speech_seg_off", 0) or 0)
        # 只在「正在朗读正文（或刚停止在等最后一次位置应答）」时跟随。
        # 语音库试听、切库提示这类短朗读也会发 seg 事件，绝不能把正文
        # 光标拖到它们的位置上去。
        if not getattr(self, "_speech_follow", False):
            return
        off = int(getattr(self, "_speech_seg_off", 0) or 0)
        if off <= 0 or self.loading:
            return
        body_len = int(getattr(self, "_speech_src_len", 0) or 0)
        if body_len <= 0:
            return
        off = min(off, body_len)
        try:
            caret = self._speech_caret_for(off)
            rich = self.hwnds[ID["rich"]]
            rich_set_sel(rich, caret, caret)
            win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        except Exception:
            _log_exception("speech_seg_caret")
            return
        # 两份位置用同一个绝对偏移：关机、断电、直接关窗口后，
        # 下次打开书时光标和 Ctrl+P 的朗读起点都不会各说各话。
        self.speech.pos_offset = off
        try:
            self._save_speech_pos(force=True)
            self._save_current_position()
        except Exception:
            _log_exception("speech_seg_save")
        # 不在这里清 _speech_follow：停止后朗读进程可能还会补一次更精确的
        # 位置应答，那时仍要能把光标对齐过去。下一次非正文朗读 / 换书时
        # 会显式关掉跟随，朗读正文时再打开。

    def _speech_body(self, start_off=0):
        """取从 start_off 开始到结尾的正文（跳过书名标题）。

        内置朗读以前写死取「开头 6000 字」，不管用户翻到第几页、光标在哪
        一行，Ctrl+P 都从第一页念起。现在以当前位置为起点，并且一路念到
        全书结尾（朗读进程本来就是分段合成，长文也没有压力）。

        朗读前的纠错只过开头一段：词库纠正是毫秒级、深度模型只缓存开头
        6000 字，后面的正文原样拼接，保证按下朗读键立刻出声。
        """
        full = self._speech_text()
        body = self._skip_book_title(full)
        self._speech_src_len = len(body)          # 全书正文总长
        self._speech_base_off = max(0, min(int(start_off), len(body)))
        rest = body[self._speech_base_off:]
        head = rest[:SPEECH_POLISH_LIMIT]
        return self._polish_speech(head) + rest[SPEECH_POLISH_LIMIT:]

    def _speech_start_from_view(self, full, body):
        """当前该从正文第几个字开始念：读屏的「当前页/当前行」位置。

        两个来源都取，偏大的那个：
        - 插入点（方向键、PageDown、查找、书签、跳转后与读屏一致）；
        - 首个可见行的字符位置（只用滚轮/翻页滚到某页、插入点没动时）。
        取偏大的能覆盖「读屏从当前行开始读」的两种常见用法；两个消息在
        这个 RichEdit 上都实测有效，读不到就退回 0（从头念）。
        """
        title_len = max(0, len(full) - len(body))
        caret, visible = 0, 0
        try:
            rich = self.hwnds[ID["rich"]]
            caret = rich_get_sel(rich)[0]
            line = _user32.SendMessageW(rich, EM_GETFIRSTVISIBLELINE, 0, 0)
            if line and line > 0:
                idx = _user32.SendMessageW(rich, EM_LINEINDEX, int(line), 0)
                if idx and idx > 0:
                    visible = int(idx)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4165")
        off = max(0, max(caret, visible) - title_len)
        if off < 20:                  # 还在书名标题或开头几行，视为从头
            return 0
        return min(off, max(0, len(body) - 1))

    # ---- 朗读前校对（词库 + 可选模型）----
    def _polish_speech(self, text):
        """把待朗读的文本过一遍纠错；只换单字，长度不变，光标映射不受影响。"""
        if not text:
            return text
        key = (len(text), text[:64], text[-64:])
        if getattr(self, "_polish_cache", (None, None))[0] == key:
            return self._polish_cache[1]
        plain = text
        try:
            import moxiang_lexicon as LX
            fixed, _n, _d = LX.context_repair(text)
            if fixed and len(fixed) == len(text):
                plain = fixed
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4186")
        deep = getattr(self, "_polish_deep", None)
        if deep and deep[0] == key and deep[1]:
            plain = deep[1]
        self._polish_cache = (key, plain)
        return plain

    def _polish_tick(self):
        """装了深度校对模型时，打开书后在后台先把开头 6000 字校对好。

        朗读是即时动作，不能等按下朗读键才跑模型（6000 字要两三秒，用户
        会以为程序卡死）。这里提前算好缓存，按下朗读键立刻用得上。
        没装模型（自定义安装时没勾）就整段跳过，不做任何多余计算。
        """
        if self.loading:
            return
        path = getattr(self, "current_path", None)
        if not path or self._polish_job_for == path or self._polish_busy:
            return
        text = self._skip_book_title(self._speech_text())[:6000]
        if len(text) < 200:
            return
        self._polish_job_for = path
        self._polish_busy = True
        key = (len(text), text[:64], text[-64:])

        def work():
            try:
                import moxiang_csc as CSC
                if CSC.available():
                    fixed, _n, _d = CSC.correct(text)
                    if fixed and len(fixed) == len(text):
                        self._polish_deep = (key, fixed)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4220")
            finally:
                self._polish_busy = False

        threading.Thread(target=work, daemon=True).start()

    # ---- 朗读位置：记住内置语音库念到哪 ----
    def _speech_pos_key(self):
        return str(getattr(self, "current_path", "") or "")

    def _save_speech_pos(self, force=False):
        """把「念到第几个字」写盘。朗读中定时保存，退出时再存一次。

        读屏用户按 Esc 或 Alt+F4 退出时，内置语音库可能还在念；这时要把
        当前位置留下，下次打开按 Ctrl+P 就从那儿接着念，不再从头开始。
        """
        sp = self.speech
        key = self._speech_pos_key()
        if not key or not key.strip():
            return
        try:
            # pos_offset 现在就是「全书正文里读到第几个字」：朗读服务把
            # 本次任务文本（含切库提示语）的偏移统一换算成全书绝对坐标
            # 后，经 seg / pos 事件送过来，续读与读屏光标共用这一个数。
            off = int(getattr(sp, "pos_offset", 0) or 0)
            total = int(getattr(self, "_speech_src_len", 0) or 0)
            if off <= 0 or total <= 0:
                return
            data.save_speech_pos(key, min(off, total), total)
        except Exception:
            _log_exception("save_speech_pos")

    def _resume_speech_offset(self, body):
        """上次念到哪儿：返回全书正文里应当跳过的字数（0 = 从当前位置念）。

        正文长度和上次差太多（重新识别过、换了版本）就不硬套，宁可从头。
        body 必须是**全书正文**（不是从某页起的片段），否则绝对坐标会错。
        """
        key = self._speech_pos_key()
        if not key:
            return 0
        try:
            off, total = data.get_speech_pos(key)
        except Exception:
            return 0
        if off < 30 or total <= 0:
            return 0
        # 旧版本朗读只取开头 6000 字，存的 total 也是片段长度；那时从
        # 第一页念起，off 本身就是全书绝对偏移，可以直接沿用，别把用户
        # 上次听到的位置白白丢掉。
        old_fragment = (abs(total - SPEECH_POLISH_LIMIT) <= 20 and
                        len(body) > total + 200)
        if (not old_fragment and
                abs(len(body) - total) > max(200, int(total * 0.25))):
            return 0
        if off >= len(body) - 20:      # 上次已经念到结尾，这次从头
            return 0
        return min(off, max(0, len(body) - 20))

    def _speech_caret_for(self, body_off):
        """把「正文里第 N 个字」换算成控件里的字符位置（书名标题长度）。"""
        full = self._speech_text()
        body = self._skip_book_title(full)
        return max(0, len(full) - len(body)) + int(body_off)

    def _speech_pos_tick(self):
        """朗读中每两秒问一次「念到第几个字」，退出时才有准确位置。"""
        if not (self.speech.speaking and self._speech_is_body):
            return
        self._speech_pos_count += 1
        if self._speech_pos_count % 20 == 0:      # 定时器 100ms → 约 2 秒
            try:
                self.speech.query_pos()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4294")
            self._save_speech_pos()

    def _skip_book_title(self, text):
        """去掉正文开头那段书名。

        文档载入时 `RtfBuilder.heading()` 会先把文件名作为标题写进正文，
        朗读时连它一起念，听起来就是每次朗读都先报一遍书名再念正文。
        用户明确要求只听正文，所以这里把与当前文件名/文件主名一致的开头
        去掉。只比对**开头**，正文中间正常出现的书名不受影响。

        注意：标题和正文之间不一定有换行（RTF 里常常是同段连续文本，
        `WM_GETTEXT` 取出来就是「八段锦.txt您下载的文件来自…」），所以
        不能按「首行」判断，必须按前缀判断。
        """
        if not text:
            return text
        name = str(getattr(self, "current_path", "") or "")
        if not name:
            return text
        base = os.path.basename(name)
        stem = os.path.splitext(base)[0]
        head = text.lstrip("\u3000 \t\r\n")
        # 长的先试（「书名.txt」比「书名」更具体），两者都认
        for cand in sorted({base, stem}, key=len, reverse=True):
            if cand and head.startswith(cand):
                return head[len(cand):].lstrip("\u3000 \t\r\n")
        # 兜底：首行恰好就是书名（部分格式会单独成段）
        first, sep, rest = head.partition("\n")
        if sep and first.strip() in (base, stem):
            return rest.lstrip("\u3000 \t\r\n")
        return text

    def _cancel_switch_timer(self):
        """保留接口：新版切换不再使用定时器与提示音，无待取消任务。"""
        return

    def _queue_menu_refresh(self):
        """把菜单刷新延迟 180 毫秒合并执行，让切换热键立刻返回。

        旧实现直接 PostMessage 立即重建整套菜单（十几个子菜单 + 语音库 +
        最近打开 + 书签），这段时间主线程在处理键序里的下一条消息，用户
        连按切换键时会明显觉得「按键排在菜单后面」。语音库勾选状态晚
        0.18 秒更新，肉眼与读屏都感觉不到。
        """
        if getattr(self, "_menu_refresh_queued", False):
            return
        self._menu_refresh_queued = True
        try:
            ctypes.windll.user32.SetTimer(self.hwnd, 2, 180, None)
        except Exception:
            self._menu_refresh_queued = False

    def _speech_switch_now(self, announce):
        """切换语音库/语速的统一入口。

        正在朗读正文时：一条 retune 指令把「提示 + 剩余正文」交给朗读进程，
        先用**新的**语音库/语速念这句提示（「云希。」「语速 30。」），紧接
        着从原来读到的地方继续念正文。提示与正文在同一个任务里排队，中间
        不会出现「先等提示念完、再重新朗读全文」的空档，也不会重念书名。
        没有在朗读时：用新语音库念一句短提示，让用户确认切换结果。
        """
        was_body = self.speech.speaking and self._speech_is_body
        if was_body:
            self.speech.retune(announce)
            self._announce_speech(announce)
        else:
            self._announce_speech(announce)
            # 短提示不是正文：这段朗读的进度不能去挪正文光标。
            self._speech_follow = False
            self.speech.speak(announce.rstrip("。"))
            self._speech_is_body = False
        self._queue_menu_refresh()

    def toggle_speech(self):
        # 自愈：朗读服务若已退出但 done 事件丢失，speaking 会卡在 True，
        # 按朗读键会永远只执行「停止」。按子进程实际存活状态校正一次。
        if self.speech.speaking and (self.speech.proc is None or
                                     self.speech.proc.poll() is not None):
            self.speech.speaking = False
            self._speech_is_body = False
        self._cancel_switch_timer()
        if self.speech.speaking:
            # 停之前先问一句「念到哪」，把位置留住——这是下次接着念的依据。
            # 应答回到主线程时 _apply_speech_seg 会把光标停在刚听到的地方。
            self._speech_follow_final = True
            try:
                self.speech.query_pos()
                self._save_speech_pos()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4384")
            self.speech.stop()
            self._speech_is_body = False
            self._announce_speech("朗读已停止。")
            self._build_menu()
            return
        full = self._speech_text()
        body = self._skip_book_title(full)
        if not body.strip():
            self._announce_speech("正文为空，没有可朗读的内容。")
            return
        # 起点优先级：读屏当前所在的页/行 > 上次没念完的续读位置 > 开头。
        # 用户翻到任意一页再按 Ctrl+P，内置语音库就从那一页念起，
        # 与读屏「从当前位置朗读」完全一致，不再固定从第一页开始。
        start = self._speech_start_from_view(full, body)
        resume_used = False
        if not start:
            start = self._resume_speech_offset(body)
            resume_used = bool(start)
        text = self._speech_body(start)
        if not text.strip():          # 起点已到书尾：退回开头，别让按键没反应
            start, resume_used = 0, False
            text = self._speech_body(0)
        if resume_used:
            # 续读时把插入点同步过去，读屏位置与朗读内容一致；
            # 从当前页开始时不动光标，避免破坏用户已有的选区。
            try:
                caret = self._speech_caret_for(start)
                rich_set_sel(self.hwnds[ID["rich"]], caret, caret)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4414")
            start_note = "从上次位置第 %d 字继续朗读，" % start
        elif start:
            start_note = "从当前位置第 %d 字开始朗读，" % start
        else:
            start_note = "开始朗读，"
        # 朗读起点告知朗读服务：它据此把每段进度换算成全书绝对偏移，
        # 主程序才能把插入点一步步跟着声音挪过去。
        self.speech.pos_offset = start
        self._speech_seg_off = start
        self._speech_seg_applied = -1
        self._speech_follow = True
        self._speech_follow_final = False
        # 先让客户端选定实际语音库（首次运行自动指向第一个），再取名称
        ok = self.speech.speak(text, abs_base=start)
        name = next((v.get("name") for v in self.speech.voices
                     if v.get("id") == self.speech.voice_id), "默认语音")
        if ok:
            self._speech_is_body = True
            self._speech_pos_count = 0
            self._announce_speech("%s语音库：%s，语速 %d。"
                                  % (start_note, name, self.speech.rate))
        else:
            self._announce_speech("朗读服务启动失败。")
        self._build_menu()

    def _current_voice(self):
        return next((v for v in self.speech.voices
                     if v.get("id") == self.speech.voice_id), None)

    def speech_rate(self, delta):
        old = int(self.speech.rate)
        r = old + delta * self.speech.RATE_STEP
        r = max(self.speech.RATE_MIN, min(self.speech.RATE_MAX, r))
        self.speech.rate = r
        self.settings["speech_rate"] = r
        data.save_settings(self.settings)
        # 正在朗读时：先用新语速念「语速 30。」，紧接正文；不重读标题。
        # 已经到顶/到底是常事（用户连按），这时不再重复报同一个数字，
        # 直接说「已经最快。」，一听就知道上限到了。
        if r == old:
            tip = "已经%s。" % ("最快" if delta > 0 else "最慢")
        elif r in (self.speech.RATE_MIN, self.speech.RATE_MAX):
            tip = "语速 %d，%s。" % (r, "最慢" if delta < 0 else "最快")
        else:
            tip = "语速 %d。" % r
        self._speech_switch_now(tip)

    def _switch_voice(self, v):
        """切换语音库：正在朗读时立即用新库从当前位置续读，不重读标题。"""
        # 兜底：万一切到一个没检测到争渡的条目，直接跳过，绝不停在没声音
        # 的语音库上（用户 2026-12-09 明确要求「经过争渡接口就直接跳过」）。
        if v.get("kind") == "zdsr" and not self.speech.zdsr_ok:
            self._announce_speech("未检测到争渡读屏，已跳过争渡语音库。")
            return
        self.speech.voice_id = v.get("id", "")
        self.settings["speech_voice"] = self.speech.voice_id
        data.save_settings(self.settings)
        name = v.get("name", "") or "语音库"
        # 列表里的名字已经是「慧慧」「微软晓晓（女声，通用）」这种中文名，
        # 念的时候去掉括号里的说明，避免「微软晓晓（女声，通用）」这样的
        # 长串拖慢确认；状态栏仍写全名，读屏需要细节时可查。
        short = name
        for sep in ("（", " (", " - "):
            i = short.find(sep)
            if i > 0:
                short = short[:i]
                break
        short = short.strip() or "语音库"
        if len(short) > 14:
            short = short[:14]
        # 正在朗读正文时：由**新语音库**先把名字念出来（「云希。」），紧接着
        # 从原来读到的地方继续念正文；未朗读时就用新库念一句作确认。
        # 以前是「停在旧声音上等新任务重建」，中间一段空白听起来像卡住。
        self._speech_switch_now("%s。" % short)

    def speech_voice(self, delta):
        voices = self.speech.voices_by_id()
        if not voices:
            self._announce_speech("未检测到语音库。")
            return
        idx = next((i for i, v in enumerate(voices)
                    if v.get("id") == self.speech.voice_id), 0)
        idx = (idx + delta) % len(voices)
        self._switch_voice(voices[idx])

    def speech_voice_pick(self, index):
        voices = self.speech.voices_by_id()
        if 0 <= index < len(voices):
            self._switch_voice(voices[index])

    def reload_voices(self):
        """重新扫描语音库（装/删语音包、改在线语音后使用，无需重启）。"""
        self._status("正在重新扫描语音库…")

        def work():
            try:
                voices = self.speech.refresh_voices()
            except Exception:
                voices = []
            self._speech_notice = "语音库已刷新，共 %d 个。" % len(voices)
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_SPEECH_NOTICE, 0, 0)
                win32gui.PostMessage(self.hwnd, win32con.WM_APP + 1, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4519")

        threading.Thread(target=work, daemon=True).start()

    def _auto_check_update(self):
        """启动时静默检查更新；有新版本才弹窗，失败不打扰用户。"""
        if getattr(data, "PORTABLE", False):
            return                       # 便携版不走内置更新，避免被装成安装版
        if not self.settings.get("auto_check_update", False):
            return
        if getattr(self, "_update_prompted", False):
            return

        def work():
            hit = None
            try:
                import moxiang_updater as upd
                hit = upd.check_latest(upd.APP_ID, data.APP_VER)
            except Exception:
                hit = None        # 断网、清单不可用：静默放弃
            if hit:
                self._update_hit = hit
                win32gui.PostMessage(self.hwnd, WM_APP_UPDATE, 0, 0)

        threading.Thread(target=work, daemon=True).start()

    def _show_update_prompt(self):
        """自动检查确实发现「可下载安装」的新版本：弹更新窗口。"""
        if getattr(self, "_update_prompted", False):
            return
        hit = getattr(self, "_update_hit", None) or {}
        # 再核一道：准备中的版本、残留消息完全静默，不播报不弹窗。
        try:
            import moxiang_updater as upd
            if not upd.installable_release(hit.get("release"), data.APP_VER):
                return
        except Exception:
            return
        self._update_prompted = True
        ver = hit.get("latest") or ""
        try:
            self._status("发现新版本 %s，正在打开更新窗口。" % ver)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4562")
        try:
            upd.show_update_dialog(self.hwnd, data.APP_NAME, upd.APP_ID,
                                   data.APP_VER, auto=True,
                                   release=hit.get("release"))
        except Exception as e:
            _log_exception("show_update_prompt")
            self._status("无法打开更新窗口：%s" % str(e)[:80])

    def check_for_updates(self):
        """帮助 → 检查更新：打开在线更新对话框（便携版不更新，提示重新创建）。"""
        if getattr(data, "PORTABLE", False):
            win32gui.MessageBox(
                self.hwnd,
                "当前运行的是绿色便携版，不通过内置更新升级。\n\n"
                "需要新版本时：在正式版或新版里用「设置 → 创建绿色便携版」重新生成，\n"
                "再把它整个拷贝过来替换本文件夹即可，书库与设置都在「便携数据」里不会丢。",
                "检查更新", win32con.MB_OK | win32con.MB_ICONINFORMATION)
            self._status("便携版不自动更新。")
            return
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(
                self.hwnd, data.APP_NAME, upd.APP_ID, data.APP_VER)
            self._status("检查更新已结束。")
        except Exception as e:
            win32gui.MessageBox(
                self.hwnd,
                "无法打开检查更新：%s\n\n可访问项目主页手动下载：\n%s"
                % (e, "https://github.com/hzj1770niu/moxiang-ebook-suite"),
                "检查更新", win32con.MB_OK | win32con.MB_ICONWARNING)

    # ---------------- 设置 → 创建绿色便携版 ----------------
    def create_portable_dialog(self):
        """设置 → 创建绿色便携版：选版本与保存位置后后台复制生成。"""
        try:
            import moxiang_portable as port
            if getattr(data, "PORTABLE", False) or port.is_portable():
                win32gui.MessageBox(
                    self.hwnd,
                    "当前正在便携版中运行，无需再次创建。\n\n"
                    "把整个程序文件夹复制或压缩后发给别人即可，"
                    "书库与设置都在「便携数据」文件夹里。",
                    "创建绿色便携版", win32con.MB_OK | win32con.MB_ICONINFORMATION)
                return
            if getattr(self, "_portable_busy", False):
                self._say("便携版正在创建中，完成后会弹窗提示，请稍候。")
                return
            import moxiang_reader_ui as rui
            dlg = rui.PortableDialog(self)
            opt = dlg.result()
            if opt:
                self._start_portable_build(opt)
        except Exception as e:
            _log_exception("create_portable_dialog")
            self._status("无法打开创建便携版窗口：%s" % str(e)[:80])

    def _start_portable_build(self, opt):
        self._portable_busy = True
        self._portable_result = None
        self._portable_last_t = 0.0
        self._say("开始创建绿色便携版 v%s，正在复制程序文件…" % opt.get("version", ""))

        def work():
            try:
                import moxiang_portable as port
                r = port.build_portable(opt["dest"], root=opt.get("root"),
                                        version=opt.get("version"),
                                        make_zip=bool(opt.get("zip")),
                                        progress=self._portable_progress)
                self._portable_result = ("ok", r)
            except Exception as e:
                self._portable_result = ("err", str(e))
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_PORTABLE, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4638")

        threading.Thread(target=work, daemon=True).start()

    def _portable_progress(self, done, total, name):
        """后台线程进度：节流后写状态栏（跨线程 SetWindowText 安全）。"""
        now = time.monotonic()
        if now - getattr(self, "_portable_last_t", 0.0) < 0.4:
            return
        self._portable_last_t = now
        try:
            pct = int(done * 100 / max(1, total))
            self._status("正在创建便携版：%d%%  %s" % (pct, str(name)[-40:]))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4652")

    def _portable_finish(self):
        self._portable_busy = False
        res = getattr(self, "_portable_result", None) or ("err", "未知错误")
        kind, payload = res
        if kind == "ok":
            msg = "绿色便携版 v%s 已创建：\n\n%s" % (payload.get("version", ""), payload.get("dir", ""))
            if payload.get("zip"):
                msg += "\n\nZIP 压缩包：\n%s" % payload["zip"]
            msg += ("\n\n共 %d 个文件，约 %.1f MB。\n把文件夹或压缩包拷给别人即可直接运行，"
                    "数据保存在程序目录的「便携数据」文件夹。"
                    % (payload.get("files", 0), payload.get("bytes", 0) / 1048576.0))
            self._say("绿色便携版 v%s 已创建完成。" % payload.get("version", ""))
            self._status("绿色便携版已创建：%s" % payload.get("dir", ""))
            try:
                win32gui.MessageBox(self.hwnd, msg, "创建绿色便携版 - 完成",
                                    win32con.MB_OK | win32con.MB_ICONINFORMATION)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4671")
        else:
            self._say("创建绿色便携版失败。")
            self._status("创建绿色便携版失败：" + str(payload)[:120])
            try:
                win32gui.MessageBox(self.hwnd, "创建绿色便携版失败：\n\n%s" % payload,
                                    "创建绿色便携版", win32con.MB_OK | win32con.MB_ICONWARNING)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4679")

    # ---------------- 设置 → 安装到本机（便携版） ----------------
    def install_to_local_dialog(self):
        """便携版：调用官方安装包把程序装到本机，装完迁移便携数据。"""
        try:
            import moxiang_portable as port
            if not (getattr(data, "PORTABLE", False) or port.is_portable()):
                win32gui.MessageBox(
                    self.hwnd,
                    "当前运行的就是本机安装版，无需再安装。\n\n"
                    "如需重装或修复，请运行安装包，或在「帮助 → 检查更新」里更新。",
                    "安装到本机", win32con.MB_OK | win32con.MB_ICONINFORMATION)
                return
            if getattr(self, "_install_busy", False):
                self._say("正在安装到本机，请稍候。")
                return
            r = win32gui.MessageBox(
                self.hwnd,
                "把当前绿色便携版安装到本机？\n\n"
                "· 程序会使用本文件夹里的官方安装包，没有就自动联网下载；\n"
                "· 随后弹出与平时一样的安装向导，按向导点「下一步」完成安装；\n"
                "· 安装完成后，自动把「便携数据」里的书库、设置、书签、配对码\n"
                "  迁移到本机（不覆盖本机已有的同名文件）；\n"
                "· 装好后与正常安装的电子书阅读器完全一样：自动更新、文件关联、\n"
                "  开始菜单和桌面快捷方式、卸载程序都齐全；\n"
                "· 安装完成后可以删除本便携文件夹。\n\n"
                "现在开始吗？",
                "安装到本机",
                win32con.MB_YESNO | win32con.MB_ICONQUESTION | win32con.MB_DEFBUTTON1)
            if r != win32con.IDYES:
                return
            self._start_install_local()
        except Exception as e:
            _log_exception("install_to_local_dialog")
            self._status("无法开始安装到本机：%s" % str(e)[:80])

    def _start_install_local(self):
        self._install_busy = True
        self._install_result = None
        self._install_dl_t = 0.0
        self._say("准备安装到本机，正在查找官方安装包…")

        def work():
            import tempfile
            import moxiang_portable as port
            tmp = ""
            try:
                import moxiang_updater as upd
                plan = port.plan_install(version=data.APP_VER)
                path = plan.get("path")
                if plan.get("kind") == "remote":
                    rel = plan["release"]
                    fname = rel.get("file") or (
                        "电子书阅读器_安装包_v%s.exe" % plan.get("version", ""))
                    tmp = os.path.join(tempfile.gettempdir(), fname)
                    self._say("正在下载 v%s 官方安装包，下载完成后自动弹出安装向导。"
                              % plan.get("version", ""))
                    self._install_dl_t = 0.0

                    def progress(done, total, pct):
                        now = time.monotonic()
                        if now - self._install_dl_t < 0.4:
                            return
                        self._install_dl_t = now
                        try:
                            self._status("正在下载官方安装包：%d%%（%.0f / %.0f MB）" % (
                                pct, done / 1048576.0, (total or 0) / 1048576.0))
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_reader.py:4748")

                    upd.download(rel, tmp, progress=progress,
                                 status=lambda t: self._status("安装包下载：" + str(t)[:60]))
                    path = tmp
                self._status("正在打开安装向导，请按向导点「下一步」完成安装…")
                self._say("安装向导弹出了，请按向导点下一步完成安装。")
                proc = upd.launch_installer(path)
                code = port.wait_process_exit(proc) if proc else None
                if code != 0:
                    self._install_result = ("cancel", code)
                    return
                self._status("安装完成，正在迁移便携数据…")
                self._say("安装完成，正在把便携数据迁移到本机。")
                mig = port.migrate_portable_data()
                self._install_result = ("ok", {"version": plan.get("version", ""),
                                               "mig": mig, "root": str(port.app_root())})
            except Exception as e:
                self._install_result = ("err", str(e))
            finally:
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError as _e:
                        _diag.swallow(_e, "moxiang_reader.py:4772")
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_INSTALL, 0, 0)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:4776")

        threading.Thread(target=work, daemon=True).start()

    def _install_local_finish(self):
        self._install_busy = False
        res = getattr(self, "_install_result", None) or ("err", "未知错误")
        kind, payload = res
        try:
            if kind == "ok":
                mig = payload.get("mig") or {}
                msg = ("电子书阅读器 v%s 已安装到本机。\n\n"
                       "便携数据迁移：已复制 %d 个文件，跳过 %d 个"
                       "（本机已有同名文件不覆盖）。"
                       % (payload.get("version", ""), mig.get("copied", 0),
                          mig.get("skipped", 0)))
                if mig.get("skipped_items"):
                    msg += "\n未迁移：" + "、".join(mig["skipped_items"])
                msg += ("\n\n现在可以删除便携版文件夹：\n%s\n\n"
                        "本窗口仍是便携版，退出后从开始菜单或桌面打开新安装的"
                        "电子书阅读器即可；它和正常安装版完全一样"
                        "（自动更新、文件关联、卸载程序齐全）。" % payload.get("root", ""))
                self._say("已经安装到本机，便携数据迁移了 %d 个文件。" % mig.get("copied", 0))
                self._status("安装到本机完成。")
                win32gui.MessageBox(self.hwnd, msg, "安装到本机 - 完成",
                                    win32con.MB_OK | win32con.MB_ICONINFORMATION)
            elif kind == "cancel":
                self._say("安装向导没有完成，便携数据没有迁移。")
                self._status("安装到本机未完成（退出码 %s）。" % payload)
                win32gui.MessageBox(
                    self.hwnd,
                    "安装向导没有完成（退出码 %s），可能被取消或中途退出。\n\n"
                    "便携版不受影响，便携数据没有迁移。可以再次点「安装到本机」重试。"
                    % payload, "安装到本机", win32con.MB_OK | win32con.MB_ICONWARNING)
            else:
                self._say("安装到本机失败。")
                self._status("安装到本机失败：" + str(payload)[:120])
                win32gui.MessageBox(
                    self.hwnd,
                    "安装到本机失败：\n\n%s\n\n便携版不受影响。也可以前往项目主页"
                    "手动下载安装包：\n"
                    "https://github.com/hzj1770niu/moxiang-ebook-suite/releases"
                    % payload, "安装到本机", win32con.MB_OK | win32con.MB_ICONWARNING)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4820")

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
        return win32gui.SendMessage(self.hwnds[ID["rich"]],
                                    win32con.WM_GETTEXTLENGTH, 0, 0)

    def goto_position(self, pos):
        rich = self.hwnds[ID["rich"]]
        n = self._text_len()
        pos = max(0, min(int(pos), n))
        rich_set_sel(rich, pos, pos)
        win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        win32gui.SetFocus(rich)
        # 焦点交给正文时主动通知，与打开文档、Tab 轮转保持一致。
        notify_a11y(rich, EVENT_OBJECT_FOCUS)
        self._status("已跳到第 %d 字（共 %d 字）。" % (pos, n))
        return pos

    def _save_current_position(self):
        if not self.current_path or self.loading:
            return
        try:
            start, end = rich_get_sel(self.hwnds[ID["rich"]])
            pos = end if end > start else start
            data.save_position(self.current_path, pos)
            # 顺手记下「上一次退出的书」：与阅读位置同一时刻落盘，
            # 下次启动时开关打开就能回到这本书、这个位置。
            p = str(self.current_path)
            if self.settings.get("last_book") != p:
                self.settings["last_book"] = p
                try:
                    data.save_settings(self.settings)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:4863")
            # 同步书库进度百分比（读屏可读「已阅读百分之多少」）；
            # 读到末尾（>=99%）自动标为已读。
            total = self._text_len()
            if total > 0:
                pct = int(round(pos * 100.0 / total))
                data.set_book_percent(self.current_path, pct)
                # 书库里的书与网页端（书库 / 书签入口）共用一个进度：
                # 统一按正文比例写一份，网页端按块数换算后接着读。
                # 不在书库的书（含网页浏览磁盘打开的书）不参与共享。
                if pos > 0:
                    try:
                        data.set_shared_progress(self.current_path,
                                                 pos * 1.0 / total, "pc")
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:4878")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4880")

    # ---------------- 书签 ----------------
    def add_bookmark_here(self):
        if not self.current_path:
            self._status("请先打开一本书，再添加书签。")
            return
        rich = self.hwnds[ID["rich"]]
        sel = win32gui.SendMessage(rich, win32con.EM_GETSEL, 0, 0)
        pos = sel & 0xFFFF
        txt = get_text(rich).replace("\r", " ").replace("\n", " ")
        label = txt[max(0, pos - 8):pos + 26].strip() or "（无文字）"
        added, count = data.add_bookmark(self.current_path, pos, label)
        self._refresh_menus()
        self._status("%s书签：第 %d 字「%s」，本书共 %d 个书签。"
                     % ("已添加" if added else "已更新", pos, label[:20], count))

    def show_bookmarks(self):
        items = data.all_bookmarks()
        if not items:
            self._status("还没有书签。按 Ctrl+D 在当前位置添加。")
            return
        ui.ListDialog(self, data.APP_NAME + " - 书签管理", items, "bookmark").run()
        self._refresh_menus()

    # ---------------- 学习笔记 / 摘录 / 阅读统计 ----------------
    def _selected_quote(self):
        """返回 (起点, 终点, 选中文字)；没有选区时朗读提示并返回 None。

        只读取 RichEdit 原生选区（EM_GETSEL 的长文档形式），既不设置也不
        清除选区，鼠标拖选、Shift+方向键、Ctrl+A 的行为完全不变。
        """
        if not self.current_path:
            self._say("请先打开一本书，再使用笔记功能。")
            return None
        rich = self.hwnds[ID["rich"]]
        start, end = rich_get_sel(rich)
        if end <= start:
            self._say("请先用鼠标拖选，或在正文里按住 Shift 加方向键选中一段文字，"
                      "再按 Ctrl+N 写笔记、Ctrl+J 摘录。")
            return None
        full = get_text(rich)
        quote = full[start:end].strip()
        if not quote:
            self._say("选中的区域没有文字，请重新选择。")
            return None
        return start, end, quote[:4000]

    def note_on_selection(self):
        got = self._selected_quote()
        if not got:
            return
        start, end, quote = got
        dlg = ui.NoteEditDialog(self, quote, "",
                                data.APP_NAME + " - 写笔记")
        dlg.run()
        if not dlg.saved:
            self._say("已取消，未保存笔记。")
            return
        _it, count = data.add_note(self.current_path, start, end, quote,
                                   dlg.result_text, "note")
        self._refresh_menus()
        self._say("已保存笔记：第 %d 字，本书共 %d 条笔记与摘录。" %
                  (start, count))

    def excerpt_selection(self):
        got = self._selected_quote()
        if not got:
            return
        start, end, quote = got
        _it, count = data.add_note(self.current_path, start, end, quote,
                                   "", "excerpt")
        self._refresh_menus()
        self._say("已摘录第 %d 到 %d 字，共 %d 字。本书共 %d 条笔记与摘录。" %
                  (start, end, len(quote), count))

    def show_notes(self):
        ui.NotesDialog(self, self.current_path).run()
        self._refresh_menus()

    def export_notes(self):
        items = data.notes_for(None)
        if not items:
            self._say("还没有任何笔记或摘录。先选中一段文字，再按 Ctrl+N 写笔记。")
            return
        out, err = ui.export_notes_file(items)
        if err:
            self._say("导出笔记失败：" + err)
            return
        self._say("已导出 %d 条到 %s，已打开该文件。" % (len(items), out))
        try:
            os.startfile(str(out))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4973")

    def show_reading_stats(self):
        cur, today, total, nn, ne, books = data.reading_summary(self.current_path)

        def fmt(sec):
            h, rem = divmod(int(sec), 3600)
            m, s = divmod(rem, 60)
            return ("%d 小时 %d 分" % (h, m)) if h else ("%d 分 %d 秒" % (m, s))

        lines = [
            data.APP_NAME + " - 阅读统计",
            "=" * 36,
            "本书累计阅读：%s" % fmt(cur),
            "今日阅读：%s" % fmt(today),
            "累计阅读：%s" % fmt(total),
            "有阅读记录的书：%d 本" % books,
            "笔记：%d 条" % nn,
            "摘录：%d 条" % ne,
            "",
            "说明：打开书后自动累计阅读时长，每分钟落盘一次；",
            "全程静默，不弹提示、不抢焦点、不打断朗读。",
            "方向键 / PageUp / PageDown 滚动，按 Esc 或点「关闭」返回阅读。",
        ]
        ui.IntroDialog(self, data.APP_NAME + " - 阅读统计",
                       "\r\n".join(lines),
                       "阅读统计（方向键滚动，Esc 关闭）").run()

    def _tick_read_time(self):
        """每分钟静默累计一次阅读时长；不播报、不抢焦点、不打断朗读。"""
        now = time.monotonic()
        last = getattr(self, "_read_tick", None)
        if last is None:
            self._read_tick = now
            self._read_path = self.current_path
            return
        if now - last < 60.0:
            return
        elapsed = int(min(now - last, 120))
        self._read_tick = now
        path = getattr(self, "_read_path", None) or self.current_path
        if path:
            try:
                data.add_read_time(path, elapsed)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:5018")
        self._read_path = self.current_path

    def _flush_read_time(self):
        """退出时把不足一分钟的尾巴也落盘。"""
        last = getattr(self, "_read_tick", None)
        if last is None:
            return
        elapsed = int(min(time.monotonic() - last, 120))
        self._read_tick = time.monotonic()
        path = getattr(self, "_read_path", None) or self.current_path
        if path and elapsed > 0:
            try:
                data.add_read_time(path, elapsed)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:5033")

    # ---------------- 书库 ----------------
    def show_library(self):
        # 书库：全量展示（含已读/未读/进度/收藏夹），带分类、排序与封面。
        # kind="library" 时 CoverListDialog 自行从 library_items() 构建全量数据，
        # 并按当前分类/排序展示，无需外部传 items。
        ui.CoverListDialog(self, data.APP_NAME + " - 书库", [], "library").run()
        self._refresh_menus()

    def show_favorites(self):
        d = data.load_library()
        items = [(str(it.get("path", "")), 0, it.get("title", ""), "收藏")
                 for it in d.get("favorites", [])]
        if not items:
            self._status("收藏夹还是空的。可在「文件」菜单加入当前书。")
            return
        ui.CoverListDialog(self, data.APP_NAME + " - 收藏夹",
                           items, "favorite").run()
        self._refresh_menus()

    def add_favorite_here(self):
        if not self.current_path:
            self._status("请先打开一本书。")
            return
        ok = data.add_favorite(self.current_path, Path(self.current_path).name)
        self._refresh_menus()
        if ok:
            self._status("已加入收藏夹：%s" % Path(self.current_path).name)
        else:
            self._status("这本书已经在收藏夹里了。")

    # ---------------- OCR 编辑识别文字 ----------------
    def open_ocr_edit(self):
        """打开「编辑识别文字」对话框：显示整本 OCR 文本，定位到当前阅读页。"""
        if not self.current_path:
            self._status("请先打开一本扫描版电子书。")
            return
        path = str(self.current_path)
        # 单张图片作为第 0 页；PDF 则读取整本按页识别文本（应用编辑覆盖）。
        meta = getattr(self, "meta", {}) or {}
        pages = int(meta.get("pages") or 0)
        ext = str(meta.get("ext", "") or "").lower()
        try:
            if ext in getattr(core, "IMAGE_INPUT_EXTS", ()):
                text = data.ocr_edit_get_page(path, 0)
                if text is None:
                    text, err = core.read_image(path)
                    if text:
                        # 与阅读区显示口径一致：未编辑的图片识别文本按统一校对呈现
                        text, _nfix = core.fix_text_block(text)
                else:
                    err = ""
                if not text:
                    self._status(err or "这张图片还没有识别到文字。")
                    return
                page_texts = {0: text}
            elif pages:
                page_texts = reader.ocr_full_text_pages(
                    path, pages=pages,
                    repair_garbled=bool(self.settings.get("repair_garbled", True)))
            else:
                page_texts = {}
        except Exception as e:
            self._status("读取识别文字失败：%s" % e)
            return
        if not page_texts:
            self._status("这本书还没有识别文字。请先在阅读时让 OCR 识别，再编辑。")
            return
        # 定位当前阅读页：用阅读区光标位置匹配 page_marks
        cur_page = 0
        try:
            rich = self.hwnds[ID["rich"]]
            cur_off = rich_get_sel(rich)[0]
            pms = meta.get("page_marks") or []
            best = 0
            for (pg, off) in pms:
                if off <= cur_off:
                    best = int(pg)
            cur_page = best
        except Exception:
            cur_page = 0
        # 把当前页传给对话框：打开即定位到这一页，便于快速改错
        dlg = ui.OcrEditDialog(self, path, page_texts,
                               data.APP_NAME + " - 编辑识别文字",
                               start_page=cur_page)
        dlg.run()
        self._refresh_menus()

    # ---------------- 设置 / 帮助 ----------------
    def toggle_classic_menu(self):
        """切换资源管理器右键菜单样式（新式 / 经典完整菜单）。"""
        on = data.classic_menu_enabled()
        if on:
            ask = ("当前右键菜单是「经典样式」，第三方项目（包括本阅读器）直接显示。\n\n"
                   "要恢复 Windows 11 新式菜单吗？恢复后，这些项目会重新收进"
                   "「显示更多选项」。")
        else:
            ask = ("Windows 11 默认把第三方软件（WinRAR、7-Zip、本阅读器）的右键项目"
                   "收进「显示更多选项」，右键后还要再展开一次才能看到。\n\n"
                   "开启后改为经典完整菜单（和 Windows 10 一样），右键直接显示全部项目。\n"
                   "需要重启一次资源管理器：任务栏会闪一下，已打开的程序不受影响。\n\n"
                   "现在开启吗？")
        r = win32gui.MessageBox(self.hwnd, ask, "右键菜单样式",
                               win32con.MB_YESNO | win32con.MB_ICONQUESTION
                               | win32con.MB_DEFBUTTON1)
        if r != win32con.IDYES:
            self._say("已取消，右键菜单样式没有改动。")
            return
        ok, msg = data.set_classic_menu(not on)
        if not ok:
            self._say(msg)
            return
        self._say(msg + "正在重启资源管理器……")
        ok2, msg2 = data.restart_explorer()
        self._build_menu()
        self._say(msg2)

    def toggle_reopen_last_book(self):
        """设置菜单里的开关：下次启动是否自动打开上次退出的书。"""
        on = bool(self.settings.get("reopen_last_book", False))
        self.settings["reopen_last_book"] = not on
        data.save_settings(self.settings)
        self._build_menu()
        if not on:
            self._status("已开启「启动时自动打开上次的书」：下次启动会自动打开"
                         "上次退出的书，并停在当时的阅读位置。")
        else:
            self._status("已关闭「启动时自动打开上次的书」：下次启动是空白界面，"
                         "按 Ctrl+O 打开电子书。")

    def show_settings(self):
        dlg = ui.SettingsDialog(self, perf_labels=_reader_perf_labels())
        dlg.run()
        self._refresh_menus()
        # 确定/应用由对话框内给出统一措辞；取消或清除缓存不再误报「设置已保存」。
        if dlg.result_message:
            self._status(dlg.result_message)

    def show_voice_test(self):
        """语音库试听：把争渡读屏、微软在线、系统语音库摆在同一原生窗口实测。"""
        dlg = ui.VoiceTestDialog(self)
        dlg.run()
        self._refresh_menus()

    def show_keys(self):
        text = (
            "菜单栏：按 Alt 或 F10 激活；Alt+F / V / P / K / N / L / S / H "
            "直接打开对应菜单（N 是「笔记」）；"
            "Esc 退出菜单。\n\n"
            "Alt+F 菜单中的「导出为」子菜单：支持 TXT/EPUB/PDF/MOBI/AZW3 等"
            "全部格式，方向键选中后回车，再在保存对话框选择路径。\n"
            "TXT 会先写出已识别内容，若识别尚未完成，后续每页结果自动续写；"
            "其它格式在识别完成后一次写出并朗读结果。\n\n"
            "Ctrl+O 打开电子书　Ctrl+F 查找　Ctrl+D 添加书签　Ctrl+B 管理书签　"
            "Ctrl+L 书库　F5 目录　F6 回到当前章　F7 显示/关闭原图　F11 原图全屏　F8/F9 连接手机\n"
            "打开图片格式时会自动在屏幕上显示原图；在原图窗口里按加号/减号缩放、"
            "0 适应窗口、方向键平移、Home 回到中央、Esc 关闭；"
            "F11 或窗口内「全屏」按钮可全屏显示，进入时会朗读「已全屏」，"
            "再按 F11、Esc 或「退出全屏」按钮回到并排窗口。\n"
            "Ctrl+N 为选中文本写笔记　Ctrl+J 摘录选中文本　Ctrl+M 管理笔记与摘录\n"
            "Ctrl+= 增大字号　Ctrl+- 减小字号　Ctrl+Q 停止后台识别（仅加载中）\n"
            "「设置 → 阅读」可选择识别性能档与 GPU 加速；GPU 加速用本机显卡，不联网。\n"
            "「朗读 → 语音库试听」可逐个试听争渡读屏、微软在线与系统语音库；"
            "争渡走独立通道，与读屏主通道互不干扰。\n"
            "Esc（主界面）：隐藏窗口到通知区域，后台朗读继续，不需要任何开关。\n"
            "通知区域：Win+B 选中「电子书阅读器」图标，回车或双击恢复窗口；"
            "右键（或 Shift+F10）打开操作菜单，内容与 Alt 菜单一致，"
            "方向键可找到「退出」。\n"
            "Alt+F4 退出程序（行为不变）；目录面板 / 过滤框里的 Esc 仍是"
            "关闭目录或清空过滤，不会被隐藏窗口抢走。\n\n"
            "目录面板（F5 打开）：\n"
            "上下方向键选择章节，回车或空格跳转到该章，Esc 关闭并回到正文。\n"
            "过滤框：输入关键字即时过滤章节并播报匹配条数，向下方向键或回车进入"
            "结果列表，Esc 清空过滤；目录里按 F4 可直接进入过滤框，"
            "Tab 在正文、过滤框、章节树之间轮转。\n"
            "直接打字：在目录里输入一个字，跳到下一个以该字开头的章节，"
            "连续输入继续向后查找。\n"
            "Ctrl+上方向键 / Ctrl+下方向键：跳到上一章 / 下一章（仅在目录里生效）。"
            "列表最上面也有这两条。\n"
            "F6：把目录选中项与焦点同步到正在阅读的章节，并播报章节名。\n"
            "当前正在阅读的章节，标题后带「当前章」，不靠颜色区分。\n\n"
            "朗读（默认快捷键，均可在设置中自定义，且后台可用）：\n"
            "Ctrl+P 朗读/停止　Ctrl+Shift+Up 语速加快　Ctrl+Shift+Down 语速减慢\n"
            "Ctrl+Shift+Right 下一个语音库　Ctrl+Shift+Left 上一个语音库\n"
            "语速以 5 为单位调整，范围 5–100（20 为正常语速）；朗读中切换语音库"
            "或调速，会先用新语音库报出名称/档位，再接着念正文。\n"
            "自定义时按键写英文键名（Up/Down/Left/Right），写箭头 ↑↓←→ 也能识别；"
            "与其它软件冲突时在「设置」→「朗读」页改后重新注册。\n\n"
            "正文：方向键、Home / End、PageUp / PageDown、Ctrl+Home 开头、"
            "Ctrl+End 结尾、Ctrl+A 全选、Ctrl+C 复制。\n"
            "Tab / Shift+Tab 在工具栏与正文之间轮转。\n\n"
            "管理书签 / 书库（最近打开）/ 收藏夹：上下方向键选择，"
            "Shift+方向键连选，Ctrl+A 全选，Delete 删除选中项，"
            "Shift+F10 或右键打开操作菜单（打开、删除、全选、复制路径）。\n\n"
            "笔记 / 摘录：先用鼠标拖选或 Shift+方向键选中正文文字，"
            "Ctrl+N 写笔记、Ctrl+J 直接摘录，不选中文字时会朗读提示。\n"
            "写笔记窗口：Tab 在「选中原文（只读）」与「笔记内容」之间切换，"
            "Ctrl+回车保存，Esc 取消；两个输入框读屏都能逐字朗读。\n"
            "管理笔记与摘录：上下方向键选择，回车跳回原文并朗读笔记内容，"
            "Delete 删除，Shift+F10 或右键打开操作菜单，Ctrl+A 全选；"
            "「显示全部书籍的笔记」复选框用空格切换。\n"
            "阅读统计：显示本书、今日、累计阅读时长与笔记、摘录条数，"
            "方向键滚动，Esc 关闭。统计全程静默，不弹提示、不打断朗读。\n\n"
            "查找框内按回车查找下一个；窗口内按 F1 打开帮助文档。"
        )
        win32gui.MessageBox(self.hwnd, text, data.APP_NAME + " - 快捷键说明",
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)

    def _doc_path(self, name):
        """随安装包分发的文档：程序同目录 / 安装根目录 / 工作区 installer 目录。"""
        here = Path(__file__).resolve().parent
        for p in (here / name, here.parent / name,
                  here.parent / "installer" / name):
            if p.is_file():
                return p
        return None

    def _intro_path(self):
        return self._doc_path("电子书阅读器_功能介绍与开源声明.txt")

    def show_help_doc(self):
        """帮助文档（F1）：覆盖全部菜单、选项卡与键盘操作。"""
        name = "电子书阅读器_帮助文档.txt"
        p = self._doc_path(name)
        if not p:
            win32gui.MessageBox(self.hwnd, "找不到帮助文档：" + name,
                                data.APP_NAME + " - 帮助文档",
                                win32con.MB_OK | win32con.MB_ICONWARNING)
            self._status("帮助文档缺失。")
            return
        try:
            text = p.read_text(encoding="utf-8-sig")
        except Exception:
            try:
                text = p.read_text(encoding="gb18030", errors="replace")
            except Exception as e:
                self._status("读取帮助文档失败：" + str(e))
                return
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        ui.IntroDialog(self, data.APP_NAME + " - 帮助文档", text,
                       hint="帮助文档").run()
        self._status("已关闭帮助文档。")

    def show_intro(self):
        p = self._intro_path()
        if not p:
            win32gui.MessageBox(
                self.hwnd,
                "找不到功能介绍文件。\n请把《电子书阅读器_功能介绍与开源声明.txt》"
                "放在程序所在目录或其上级目录。",
                data.APP_NAME + " - 功能介绍",
                win32con.MB_OK | win32con.MB_ICONWARNING)
            self._status("功能介绍文件缺失。")
            return
        try:
            text = p.read_text(encoding="utf-8-sig")
        except Exception:
            try:
                text = p.read_text(encoding="gb18030", errors="replace")
            except Exception as e:
                self._status("读取功能介绍失败：" + str(e))
                return
        # 原生 Edit 需要 CRLF 才能正确换行
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        ui.IntroDialog(self, data.APP_NAME + " - 功能介绍与开源声明", text).run()
        self._status("已关闭功能介绍。")

    def show_about(self):
        text = (
            "%s v%s\n\n"
            "这是给自己用的「在电脑上读书」工具：为了能够直接在电脑上阅读自己"
            "已经拥有的各种电子书，不改动原文件。\n\n"
            "3.0 起阅读与转换功能已合并为一个应用：按 Alt 打开菜单即可进入"
            "「转换界面」做批量格式转换，两个界面相互切换，共用一个托盘图标、"
            "一个安装包与一个更新入口。\n\n"
            "本应用主要负责在电脑上把书读出来并做批量格式转换，"
            "方便在手机、电子书阅读器、听书机等便携设备上使用。"
            "另可用「文件 → 导出为」把正文导出为 TXT、EPUB、"
            "PDF（图文重排或原版式）、MOBI、AZW3 等全部支持格式；TXT 支持边识别边续写。\n\n"
            "完全依赖 Windows 原生无障碍（MSAA / UIA），兼容 NVDA、争渡、"
            "讲述人、阳光、JAWS 等任意读屏软件；程序本身不做内置朗读。\n\n"
            "正文为原生 RichEdit 控件，光标可自由移动；插图以 RTF 内联"
            "保留在原文位置；扫描版 PDF 支持边识别边读，老式 PDF 的乱码"
            "文字层可自动修复。\n\n"
            "支持格式：PDF / EPUB / MOBI / AZW3 / FB2 / DJVU / CHM / TXT / "
            "HTML / DOC / DOCX / RTF / ODT 等。\n\n"
            "完整功能介绍与所采用的开源项目清单，请打开「帮助 → 功能介绍与开源声明」。\n"
            "用户数据：%s"
        ) % (data.APP_NAME, data.APP_VER, data.DATA_DIR)
        try:
            from moxiang_donate import DISCLAIMER
            text += "\n\n" + DISCLAIMER
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:5327")
        win32gui.MessageBox(self.hwnd, text, "关于" + data.APP_NAME,
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)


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
            cur = win32gui.GetFocus()
            try:
                i = order.index(cur)
            except ValueError:
                i = 0 if not backward else 1
            i = (i - 1) % len(order) if backward else (i + 1) % len(order)
            target = order[i]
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
    # F11 原图全屏 / 退出全屏；仅原图窗口显示时拦截，不影响其它界面。
    _iv_f11 = getattr(app, "_image_viewer", None)
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == 0x7A
            and _iv_f11 is not None and _iv_f11.visible):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND,
                             MID_VIEW_IMAGE_FULL, 0)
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
    # 查找框内回车 = 查找下一个（窗口没有默认按钮，IsDialogMessageW
    # 不会自动发 IDOK，这里显式处理，与界面提示一致）
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_RETURN
            and win32gui.GetFocus() == app.hwnds[ID["findedit"]]):
        app.find_next()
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
    # --export：打开后直接进「导出为」。资源管理器右键的「通过电子书阅读器转换」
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

reader_toc.install(ReaderApp)


if __name__ == "__main__":
    main()
