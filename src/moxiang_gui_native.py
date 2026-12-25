# -*- coding: utf-8 -*-
# 维护索引：模块分层、依赖方向与长函数地图见 github/repo/docs/代码结构说明.md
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

import moxiang_diag as _diag
import moxiang_ui_common as _uic
import os
import re
import sys
import time
import ctypes
import queue
import subprocess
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
import moxiang_merge as merge
import moxiang_speech as speech
import moxiang_a11y as a11y
import moxiang_tray as tray
from moxiang_gui_dialogs import (ConflictDialog, TextDialog, FormatDialog,
                                 OptionsDialog, OcrProofreadDialog,
                                 PhoneUploadDialog, PhoneConvertDialog,
                                 PhoneConnectDialog)

# 2026-12-25 用户要求：两个主窗口标题简洁化。
CONVERTER_WINDOW_TITLE = "转换窗口"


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

# 需要传结构体指针时用这个原型：上面的 LPARAM 是整数类型，传 byref 会报错
_sendmsg_ptr = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, ctypes.c_uint,
    ctypes.c_size_t, ctypes.c_void_p)(("SendMessageW", ctypes.windll.user32))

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
# win32con 的部分版本没有 WM_DPICHANGED，直接引用会让窗口过程对每条消息
# 都抛 AttributeError（连带 WM_DESTROY 清理与退出全部失效）。用标准消息值
# 定义本地常量，兼容所有 pywin32 版本。
WM_DPICHANGED = 0x02E0
WM_APP_UPDATE = 0x8000 + 21   # 启动时自动检查更新，发现新版本后提示
WM_RESTORE_FOCUS = 0x8000 + 22  # Alt+Tab 切回后恢复切走前的控件焦点
WM_APP_LAN_FILES = 0x8000 + 23  # 局域网手机照片已收到，主线程加入列表
SC_KEYMENU = 0xF100

NM_CUSTOMDRAW = 0xFFFFFFF4
WM_VSCROLL_MSG = 0x0115
WM_MOUSEWHEEL_MSG = 0x020A
SB_VERT = 1
SB_LINEUP_, SB_LINEDOWN_ = 0, 1
SB_PAGEUP_, SB_PAGEDOWN_ = 2, 3
SB_THUMBTRACK_, SB_THUMBPOSITION_ = 5, 4
SB_TOP_, SB_BOTTOM_ = 6, 7
SIF_RANGE, SIF_PAGE, SIF_POS, SIF_TRACKPOS = 0x1, 0x2, 0x4, 0x10


class SCROLLINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("fMask", ctypes.c_uint),
                ("nMin", ctypes.c_int), ("nMax", ctypes.c_int),
                ("nPage", ctypes.c_uint), ("nPos", ctypes.c_int),
                ("nTrackPos", ctypes.c_int)]
CDDS_PREPAINT = 0x00000001
CDDS_ITEM = 0x00010000
CDDS_ITEMPREPAINT = CDDS_ITEM | 0x00000001
CDDS_ITEMPOSTPAINT = CDDS_ITEM | 0x00000002
CDRF_DODEFAULT = 0x00000000
CDRF_NEWFONT = 0x00000002
CDRF_NOTIFYPOSTPAINT = 0x00000010
CDRF_NOTIFYITEMDRAW = 0x00000020
ACCENT = 0x00C0630F          # COLORREF：标签选中时的强调蓝


def apply_titlebar_brand(hwnd, high_contrast=False):
    """给窗口标题栏上品牌色，让明眼人一眼认出这是「墨香」软件。

    仅用 DWM 的标题栏颜色属性（Win10 1809+），不改任何控件、焦点、Tab
    顺序或无障碍树，读屏用户完全不受影响。高对比度模式下直接跳过，
    交还系统配色——尊重用户的无障碍设置。
    """
    if high_contrast:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_CAPTION_COLOR=35, DWMWA_TEXT_COLOR=36（Win11 22H2+）
        # COLORREF 是 0x00BBGGRR；用与标签选中一致的强调蓝。
        cap = ctypes.c_uint32(ACCENT)
        dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 35,
                                     ctypes.byref(cap), ctypes.sizeof(cap))
        # 标题文字改白色，保证与强调蓝的对比（WCAG 非文本 3:1 精神）
        white = ctypes.c_uint32(0x00FFFFFF)
        dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 36,
                                     ctypes.byref(white), ctypes.sizeof(white))
        return True
    except Exception:
        return False


TCM_INSERTITEMW = 0x133E
TCM_GETCURSEL = 0x130B
TCM_GETITEMRECT = 0x130A
TCM_SETCURSEL = 0x130C
TCIF_TEXT = 0x0001
TCN_SELCHANGE = -551

LB_ADDSTRING = 0x0180
LB_RESETCONTENT = 0x0184
LB_SETSEL = 0x0185
LB_GETSEL = 0x0187
LB_GETCURSEL = 0x0188
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
LB_GETCOUNT = 0x018B
LB_GETSELCOUNT = 0x0190
LB_GETSELITEMS = 0x0191
LB_ITEMFROMPOINT = 0x01A9
LBN_SELCHANGE = 1
LBN_DBLCLK = 2

# 列表拖拽排序：原生 ListBox 不支持，子类化后自行处理鼠标消息
GWLP_WNDPROC = -4
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
LB_SETCARETINDEX = 0x019E
LB_SETTOPINDEX = 0x0197
STM_SETIMAGE = 0x0172
LRESULT = ctypes.c_ssize_t
WNDPROCTYPE = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)
u32.CallWindowProcW.restype = LRESULT
u32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                                wintypes.WPARAM, wintypes.LPARAM]
u32.SetWindowLongPtrW.restype = ctypes.c_void_p
u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
u32.SetWindowLongW.restype = ctypes.c_long
u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
u32.GetWindowLongW.restype = ctypes.c_long
u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
# Tab 顺序交给系统算：IsDialogMessage 在自绘主窗口上会跳过部分原生单选组，
# 这里用同一个 API 自己取下一个可停留控件。
u32.GetNextDlgTabItem.restype = wintypes.HWND
u32.GetNextDlgTabItem.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.BOOL]
u32.LoadImageW.restype = ctypes.c_void_p
u32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                          wintypes.UINT, ctypes.c_int, ctypes.c_int,
                          wintypes.UINT]

BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
EM_GETSEL = 0x00B0          # 取编辑框选区，高/低字分别是起止位置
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
# Ctrl+1 回到「逐个文件转换」，Ctrl+3 切换到「合并为一个文件后转换」；
# 两者只是同一份文件列表的两种输出方式，切换时不清空列表。
MODE_KEYS = {ord("1"): "files", ord("3"): "merge"}
# 输出格式与阅读器「导出为」共用核心表，两端始终一致
FORMAT_ITEMS = list(core.OUTPUT_LABELS)
FORMAT_KEYS = list(core.OUTPUT_KEYS)

# 哪些输出格式真正会把封面写进成品：EPUB 本体写入 cover-image，
# Calibre 转出的 mobi/azw3/fb2/docx/rtf/lit/pdb/snb/lrf 从 EPUB 中间文件
# 继承封面。其余三种（TXT 纯文本、PDF 图文重排、PDF 原版式、Word 样式模板）
# 的写出函数根本没有封面参数，选了也不会生效——界面就应当不给这个选项。
COVERABLE_KEYS = frozenset(["epub"]) | core.CALIBRE_OUTPUT_KEYS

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
    "fontup": 1107, "fontdown": 1108, "openout": 1109,
    "log": 1201, "clearlog": 1202,
    # ---- 列表排序
    "up": 1030, "down": 1031, "proofread": 1034,
    "phone_upload": 1035, "phone_convert": 1036,
    "phone_connect": 1037,       # 统一「连接手机」入口（一个地址涵盖全部功能）
    # ---- 输出方式（单选）
    "mode_box": 1040, "mode_files": 1041, "mode_merge": 1042,
    # ---- 章节划分（单选）
    "split_box": 1050, "split_rule": 1051, "split_file": 1052,
    # ---- 封面（单选）+ 图片
    "cover_box": 1060, "cover_none": 1061, "cover_image": 1062,
    "cover_first": 1063, "coverpath": 1064, "pickcover": 1065,
    "coverprev": 1066, "coverlab": 1067,
    # ---- 合并元数据与提示
    "title": 1070, "author": 1071, "tip": 1072,
    "merge_name": 1073, "name_lab": 1074,
    "fmt_lab": 1075, "out_lab": 1076,
    "author_lab": 1077, "coverpath_lab": 1078, "cover_hint": 1079,
    "name_hint": 1080, "title_lab": 1081, "tabbar": 1090,
}

MID = {
    "file_add": 5001, "file_folder": 5002, "file_paste": 5003, "file_exit": 5004,
    "conv_files": 5010, "conv_merge": 5012,
    "task_start": 5020, "task_pause": 5021, "task_resume": 5022,
    "task_stop": 5023, "task_cancel": 5024, "task_retry": 5025,
    "task_remove": 5026, "task_clear": 5027,
    "task_fmt_txt": 5028, "task_fmt_epub": 5029, "task_fmt_pdf": 5030,
    "task_fmt_sel": 5031,
    "task_up": 5032, "task_down": 5033, "task_proof": 5034,
    # 全格式菜单项：基址 + 格式序号（预留 20 个，足够后续扩展）
    "task_fmt_base": 5200,
    "view_queue": 5040, "view_settings": 5041, "view_log": 5042,
    "view_fontup": 5043, "view_fontdown": 5044,
    "set_options": 5049, "set_outdir": 5050, "set_perf": 5051, "set_speech": 5052,
    "set_autoupdate": 5056, "set_openout": 5057,
    "set_fmt_txt": 5053, "set_fmt_epub": 5054, "set_fmt_pdf": 5055,
    "set_fmt_base": 5300,
    "help_doc": 5060, "help_keys": 5061, "help_intro": 5062, "help_about": 5063,
    "help_update": 5064, "help_home": 5065,
    "tool_phone": 5066,          # 手机拍照上传（旧入口，保留兼容）
    "tool_phone_convert": 5068,  # 手机传文件转换（旧入口，保留兼容）
    "tool_phone_connect": 5069,  # 统一「连接手机」入口
    "help_donate": 5067,         # 帮助 → 打赏作者（微信/支付宝收款码）
    "suite_reader": 5070,        # 3.0 合并版：文件 → 返回阅读器主界面
}

HELP_KEYS_TEXT = (
    "Alt 或 F10 激活菜单栏；方向键遍历菜单项；回车执行；Esc 退出菜单。\n"
    "Ctrl+1 逐个文件转换　Ctrl+3 合并为一个文件后转换\n"
    "Ctrl+O 添加文件　Ctrl+V 粘贴文件路径（任务列表获得焦点时）\n"
    "添加文件时按光标位置插入：新文件排在当前光标所在文件之后，"
    "光标之后的旧文件依次顺移；列表为空或没有选中时排在末尾。\n"
    "Ctrl+Shift+O 打开转换完成后保存文件的所在文件夹（选中已完成任务时直接定位到该文件）\n"
    "Ctrl+A 全选任务　Delete 移除选中任务　Ctrl+S 开始队列\n"
    "Tab / Shift+Tab 顺次遍历当前选项卡内控件；Ctrl+Tab / Ctrl+Shift+Tab 切换选项卡。\n"
    "焦点在选项卡标题上时，左右光标可连续切换标签，焦点不会跳进编辑框。\n"
    "F1 打开帮助文档。\n"
    "任务列表：上下方向键浏览，Shift 连选，Ctrl 点选，Ctrl+A 全选。\n"
    "任务列表：Alt+向上 / Alt+向下 上移、下移选中项；也可以直接用鼠标拖拽，"
    "列表序号会随顺序同步更新。\n"
    "Esc 隐藏窗口到通知区域：转换继续在后台运行，不需要任何开关。\n"
    "通知区域：Win+B 选中「电子书阅读器」图标，回车或双击恢复窗口；"
    "右键（或 Shift+F10）打开操作菜单，顶部可直接「暂停 / 继续 / 停止 / 仅取消未开始任务」，"
    "不用先恢复窗口；再往下是与 Alt 菜单一致的完整副本，方向键可找到「退出」。\n"
    "托盘图标的提示文字与菜单顶部状态行会实时显示当前书名、百分比、已用时间与剩余时间。\n"
    "任务页「任务详情」实时显示总时长、已用时间与剩余时间；读屏对象浏览"
    "（争渡小键盘 4/6、NVDA 对象浏览、宝益控件浏览）可直接读到这段文字。\n"
    "3.0 合并版：按 Alt 打开阅读器主界面的「转换(&C)」菜单即可进入本转换界面；"
    "本界面「文件 → 返回阅读器主界面」、Esc 或 Alt+F4 都回到主界面，"
    "「文件 → 退出应用」、主界面与通知区域的「退出」才是真正退出整个应用。\n"
    "转换进行中，通知区域与主界面工具栏会显示转换进度，"
    "并提供暂停、继续、停止等操作；没有转换任务时工具栏显示阅读相关操作。\n"
    "帮助文档窗口：方向键、PageUp、PageDown 滚动，Esc 关闭。"
)

ABOUT_TEXT = (
    "%s v%s\n\n"
    "3.0 起阅读与批量转换合并为同一个应用：主界面读书，按 Alt 打开菜单进入"
    "「转换界面」，两个界面可随时互相切换，共用一个托盘、一个安装包与一个更新入口。\n\n"
    "在电脑上把已有电子书转换并输出为新文件，供手机、电子书阅读器、"
    "听书机等便携设备使用。全部处理在本机完成，不上传文档。\n\n"
    "界面为 Windows 原生控件，遵循微软 Windows 无障碍指南与 "
    "UI Automation 规范；不针对任何特定读屏软件定制。\n\n"
    "任务队列采用单任务并发，支持暂停、继续、停止、取消、失败重试与"
    "关闭后恢复未完成任务；转换进度可在托盘与主界面工具栏上查看和操作。"
)

_notify = u32.NotifyWinEvent
# NotifyWinEvent(DWORD event, HWND hwnd, LONG idObject, LONG idChild)：共 4 个参数。
# 之前误写成 5 个并多传一个 0，ctypes 会按 C 调用约定把多余参数忽略掉，
# 在 x64 上虽不至于崩溃，但属错误声明；统一为标准的 4 参数形式。
_notify.argtypes = [wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long]


def notify_a11y(hwnd, event=EVENT_OBJECT_NAMECHANGE):
    try:
        _notify(event, hwnd, OBJID_CLIENT, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gui_native.py:334")


def make_font(size, bold=False, face="Microsoft YaHei UI"):
    gdi = ctypes.windll.gdi32
    gdi.CreateFontW.restype = ctypes.c_void_p
    # 返回值高 32 位会被符号扩展成 0xFFFFFFFF，必须只保留低 32 位，
    # 否则 WM_SETFONT 拿着无效句柄静默失败，字体根本不生效。
    return gdi.CreateFontW(-size, 0, 0, 0, 700 if bold else 400,
                           0, 0, 0, 0x86, 0, 0, 2, 0, face) & 0xFFFFFFFF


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


def enable_dpi_awareness():
    """声明进程 DPI 感知，避免 125%/150% 缩放下整窗被位图拉伸发虚。

    优先 Per-Monitor V2（Win10 1703+），退而求其次 Per-Monitor，
    再不行用系统级 DPI 感知；都不支持也不影响运行。
    """
    # 只做「系统级 DPI 感知」：界面按主屏比例一次算好，不会在窗口移动时
    # 反复收到 WM_DPICHANGED 导致尺寸被重复放大。高 DPI 下文字清晰不模糊；
    # 拖到缩放比例不同的第二块屏时，由 Windows 的「修复应用缩放」兜底。
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "none"


def system_dpi():
    """取系统 DPI；拿不到时按 96 处理（100%）。"""
    try:
        d = ctypes.windll.user32.GetDpiForSystem()
        if 72 <= d <= 480:
            return int(d)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gui_native.py:386")
    try:
        dc = ctypes.windll.user32.GetDC(0)
        d = ctypes.windll.gdi32.GetDeviceCaps(dc, 88)      # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, dc)
        if 72 <= d <= 480:
            return int(d)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gui_native.py:394")
    return 96

# ---- 现代浅色外观：整窗白底、单线边框。高对比度开启时全部交还系统绘制。
UI_BG = 0x00FFFFFF           # COLORREF（BGR）：纯白
# Win11 主题/高对比度跟随：文字与输入框底色取系统色，不再硬编码。
# 浅色下观感基本一致，深色与高对比度自动获得足够对比度；纯颜色变化，
# 不新增/替换任何控件，MSAA 名称、Tab 顺序与键盘焦点完全不受影响。
UI_TEXT = ctypes.windll.user32.GetSysColor(8)      # COLOR_WINDOWTEXT
UI_TEXT_OFF = ctypes.windll.user32.GetSysColor(17) # COLOR_GRAYTEXT
WM_CTLCOLOREDIT_MSG = 0x0133
WM_CTLCOLORLISTBOX_MSG = 0x0134
WM_CTLCOLORSTATIC_MSG = 0x0138
WM_CTLCOLORBTN_MSG = 0x0139


def set_text(hwnd, text):
    try:
        win32gui.SendMessage(hwnd, win32con.WM_SETTEXT, 0, str(text))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gui_native.py:414")


def get_text(hwnd):
    """读取控件文字。

    Edit 等控件没有窗口标题缓存，必须发 WM_GETTEXT 取编辑内容；
    这里直接用缓冲区读，避免部分情况下 GetWindowText 返回空串。
    """
    try:
        n = int(u32.SendMessageW(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0))
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.SendMessageW(hwnd, win32con.WM_GETTEXT, n + 1,
                             ctypes.addressof(buf))
            return buf.value
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gui_native.py:431")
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


class RECT(ctypes.Structure):
    _fields_ = [("l", wintypes.LONG), ("t", wintypes.LONG),
                ("r", wintypes.LONG), ("b", wintypes.LONG)]


class NMCUSTOMDRAW(ctypes.Structure):
    _fields_ = [("hdr", NMHDR), ("hdc", ctypes.c_void_p), ("rc", RECT),
                ("dwItemSpec", ctypes.c_size_t),
                ("uItemState", ctypes.c_uint),
                ("lItemlParam", ctypes.c_ssize_t)]


class NMTBCUSTOMDRAW(ctypes.Structure):
    _fields_ = [("nmcd", NMCUSTOMDRAW),
                ("clrText", wintypes.COLORREF),
                ("clrTextBk", wintypes.COLORREF),
                ("clrFace", wintypes.COLORREF),
                ("iItem", ctypes.c_int)]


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
    return _uic.next_auto_id(_AUTO_ID)


class _SuiteTrayProxy:
    """3.0 合并版：转换界面不再单独占用一个托盘图标。

    把转换界面对托盘的全部调用（提示文字、进度状态、气泡、转换完成后关机）
    转发到唯一的「电子书阅读器」托盘；同时把当前任务进度交给主界面工具栏，
    实现「工具栏显示的进度取决于正在进行的任务」。
    """
    def __init__(self, app):
        self.app = app
        self.main = None
        self.hidden = False
        self.shutdown_after = False
        self.shutdown_pending = False
        self.running = False
        self.paused = False
        self._last_text = ""
        self._last_line = ""

    def attach(self, main_tray):
        self.main = main_tray

    def set_tip(self, text, status_line=None):
        self._last_text = str(text or "")
        if status_line is not None:
            self._last_line = str(status_line)
        if self.main:
            try:
                self.main.set_tip(self._last_text, status_line)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:563")
        self._notify_toolbar()

    def set_state(self, running, paused=False):
        self.running = bool(running)
        self.paused = bool(paused)
        if self.main:
            try:
                self.main.set_state(self.running, self.paused)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:573")
        self._notify_toolbar()

    def set_shutdown_after(self, on):
        self.shutdown_after = bool(on)
        if self.main:
            try:
                self.main.set_shutdown_after(self.shutdown_after)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:582")

    def set_shutdown_pending(self, on):
        self.shutdown_pending = bool(on)
        if self.main:
            try:
                self.main.set_shutdown_pending(self.shutdown_pending)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:590")

    def balloon(self, text, title=None):
        if self.main:
            try:
                self.main.balloon(text, title)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:597")

    def _notify_toolbar(self):
        cb = getattr(self.app, "_suite_progress", None)
        if cb:
            try:
                cb(self.running, self.paused,
                   self._last_line or self._last_text)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:606")

    def remove(self):
        # 唯一托盘由主窗口销毁时移除；转换界面退出不能把它一起删掉。
        pass

    def restore(self):
        try:
            win32gui.ShowWindow(self.app.hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(self.app.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:617")

    def hide(self, text=None, balloon=False):
        try:
            self.app._suite_hide()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:623")

    def handle(self, wparam, lparam):
        if self.main:
            return self.main.handle(wparam, lparam)
        return 0


class NativeApp:
    WIN_W, WIN_H = 1040, 880
    TXT_HIDE_SHIFT = 134         # TXT 时书名行 + 封面组整块消失，下方行上移这么多

    def __init__(self):
        # 高对比度开启时不接管颜色，全部交还系统；否则用浅色现代外观。
        self._hc = system_high_contrast()
        _gdi = ctypes.windll.gdi32
        _gdi.CreateSolidBrush.restype = ctypes.c_void_p
        _gdi.CreateSolidBrush.argtypes = [ctypes.c_uint32]
        _gdi.SetBkColor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        _gdi.SetBkColor.restype = ctypes.c_uint32
        _gdi.SetTextColor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        _gdi.SetTextColor.restype = ctypes.c_uint32
        # 页面底色取系统按钮面颜色：原生单选、组框自带这个底色，
        # 用它当窗口背景能消除灰白色块；输入框另用纯白区分。
        self._bg_color = u32.GetSysColor(15) if not self._hc else 0
        self._br_bg = (_gdi.CreateSolidBrush(self._bg_color) & 0xFFFFFFFF
                       ) if not self._hc else 0
        self._win_color = u32.GetSysColor(5) if not self._hc else 0  # COLOR_WINDOW
        self._br_white = (_gdi.CreateSolidBrush(self._win_color) & 0xFFFFFFFF
                          ) if not self._hc else 0
        self._br_accent = (_gdi.CreateSolidBrush(ACCENT) & 0xFFFFFFFF
                           ) if not self._hc else 0
        # DPI 缩放：布局按 96 DPI 的设计坐标写，实际像素按比例放大，
        # 这样 125%/150%/200% 下字体与控件一起变大，不会模糊也不会挤在一起。
        self._dpi_scale = system_dpi() / 96.0
        self._yoff = self._s(8)   # 标签条改窄后页面整体下移的像素
        self._geom = {}           # cid -> 设计坐标 (x, y, w, h)
        self._grow_w = set()      # 窗口变宽时跟着变宽的控件
        self._grow_h = set()      # 窗口变高时跟着变高的控件
        self._right_x = set()     # 右对齐：窗口变宽时整体右移
        self._anchor_b = set()    # 底部吸附：窗口变高时整体下移
        self._shift_ids = set()   # 输出 TXT / 合并模式下需要整行上移的控件
        self._base_client = (0, 0)
        self._syncing = False
        self._scroll_y = 0       # 纵向滚动偏移（像素）
        self._content_h = 0
        self.hwnds = {}
        self.q = queue.Queue()
        self.manager = mq.QueueManager()
        # 启动时清理上一轮手机发来的文件/图片及转换产物：原文件只在手机上，
        # 电脑端这些中转目录里的副本成书没有保留价值。服务尚未启动，清理安全。
        try:
            self._phone_cleanup = mq.cleanup_phone_artifacts(
                self.manager.settings)
        except Exception:
            self._phone_cleanup = {}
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
        # Tab / Shift+Tab 导航atomic标记：IsDialogMessageW 处理 Tab 时会把焦点
        # 落到单选组首，BS_AUTORADIOBUTTON 随即自动勾选组首并发 BN_CLICKED，
        # 把用户用左右光标选好的项覆盖（详见 _restore_radio_after_tab）。
        self._tab_nav_active = False
        self._tab_radio_before = {}
        self._radio_cids = frozenset(
            ID[k] for k in ("mode_files", "mode_merge",
                            "split_rule", "split_file",
                            "cover_none", "cover_image", "cover_first"))
        self._last_status_time = 0.0
        self._last_done_desc = ""
        self._busy_dialog = False
        self._menu_active = False
        self._last_progress_say = 0.0
        self._last_progress_msg = ""
        self._queue_empty = None   # 列表空状态缓存：仅在变化时更新无障碍名称
        self._name_edited = False
        self._name_setting = False
        self._out_setting = False
        self._row_shift = 0
        self._merge_running = False
        self._lan_service = None      # 手机照片局域网接收服务（仅窗口打开期间存在）
        self._lan_added = 0           # 本次上传已加入列表的照片数
        self._convert_dlg = None      # 手机传文件转换引导页（独立服务，端口 8768）
        # 时长统计：整队开始、当前任务开始，以及最近一次算出的已用/剩余，
        # 供任务页「任务详情」与托盘提示共用。
        self._run_started_at = 0.0
        self._task_started_at = 0.0
        self._last_ratio = 0.0
        self._last_elapsed = None
        self._last_remaining = None
        self._last_timing_text = ""
        self._last_timing_at = 0.0
        self.f_base = self.f_big = self.f_small = self.f_log = 0
        self.f_tab_bold = 0
        self.font_scale = float(self.manager.settings.get("font_scale", 1.0))
        self._build_window()
        self._build_fonts()
        # 先建立菜单栏，取得菜单栏高度，控件创建时统一下移
        self._refresh_menus()
        self._menuh = u32.GetSystemMetrics(15)   # SM_CYMENU
        self._build_controls()
        self._reflow()
        self._restore_merge_ui()
        self._apply_page(0)
        self.refresh_list()
        self._sync_controls()
        self._center()
        u32.SetTimer(self.hwnd, 1, 150, None)
        u32.SetTimer(self.hwnd, 2, 160, None)
        # 启动后 4 秒再做一次自动检查更新（只查一次，设置里可关闭）
        u32.SetTimer(self.hwnd, 3, 4000, None)
        ctypes.windll.shell32.DragAcceptFiles(self.hwnd, True)
        # 通知区域图标：Esc 隐藏窗口后后台继续转换，托盘实时显示进度。
        # 主菜单已由 _refresh_menus 建好，托盘菜单会按当前菜单逐项复制。
        if getattr(self, "_suite_mode", False):
            # 3.0 合并版：只有一个托盘图标（电子书阅读器），转换界面用代理转发。
            self.tray = _SuiteTrayProxy(self)
        else:
            self.tray = tray.Tray(
                self.hwnd, self, "墨香电子书",
                icon_path=str(Path(__file__).parent / "ebook_reader.ico"),
                notify=lambda t: self.uia_notify(t, msaa=False),
                on_hide=lambda: self.log_msg("[托盘] 窗口已隐藏，转换继续在后台运行。"),
                on_restore=lambda: self.log_msg("[托盘] 窗口已恢复。"),
                shutdown_after=True)
        # 统一手机入口网关：程序启动即常驻局域网服务 + 注册 + 心跳 + 尝试绑定
        # 8765 网关。托盘隐藏 / 关引导页都不影响；仅真退出时 stop()。
        self.WM_APP_LAN_FILES = WM_APP_LAN_FILES
        try:
            import moxiang_gateway_binding as gbind
            self._gw_binding = gbind.GatewayBinding(
                self, "converter", notify_photo=self._lan_notify)
            self._gw_binding.start()
        except Exception as e:
            self._gw_binding = None
            self.log_msg("[手机网关] 接入失败：%s" % str(e)[:100])
        if getattr(self, "_suite_mode", False):
            self.set_status("就绪。按 Alt 或 F10 打开菜单，F1 打开帮助文档；"
                            "「文件 → 返回阅读器主界面」或按 Esc 回到主界面；"
                            "转换进度在通知区域与主界面工具栏上显示。")
        else:
            self.set_status("就绪。按 Alt 键或 F10 打开菜单，F1 打开帮助文档；"
                            "按 Esc 隐藏窗口到通知区域，后台继续转换。")

    # ---------------- 3.0 合并版：界面互斥切换与统一退出 ----------------
    def suite_show(self):
        """由阅读器 Alt 菜单 / 托盘菜单调用：显示转换界面，隐藏主界面。"""
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:784")
        h = getattr(self, "_suite_reader_hwnd", 0)
        if h:
            try:
                win32gui.ShowWindow(h, win32con.SW_HIDE)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:790")

    def _suite_hide(self):
        """转换界面按 Esc / Alt+F4 / 「返回阅读器主界面」：回到主界面。"""
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:797")
        h = getattr(self, "_suite_reader_hwnd", 0)
        if h:
            try:
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(h)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:804")

    def _suite_exit_app(self):
        """转换界面的「退出应用」与主界面、托盘的退出是同一条路径。"""
        h = getattr(self, "_suite_reader_hwnd", 0)
        if h:
            try:
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:813")

    def _lan_notify(self):
        """局域网照片服务线程 → 主线程：只投递消息，不碰控件。"""
        try:
            mid = getattr(self, "WM_APP_LAN_FILES", None) or WM_APP_LAN_FILES
            win32gui.PostMessage(self.hwnd, mid, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:821")

    # ---------------- 窗口 ----------------
    def _build_window(self):
        hInst = win32gui.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hInst
        wc.lpszClassName = "MoxiangToolNativeGUI"
        wc.lpfnWndProc = self.wnd_proc
        wc.hbrBackground = (self._br_bg or (win32con.COLOR_WINDOW + 1))
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:836")
        w = self._s(self.WIN_W)
        h = self._s(self.WIN_H)
        x, y = self._s(100), self._s(50)
        # 上次的窗口位置只在「尺寸仍是设计尺寸、且还在屏幕里」时沿用：
        # 缩放比例变过、换过显示器时旧的像素尺寸会不合适，一律回到设计尺寸，
        # 保证一打开就是完整界面，不会只剩半截。
        saved = self.manager.settings.get("window_rect")
        if isinstance(saved, (list, tuple)) and len(saved) == 4:
            try:
                sx, sy, sw, sh = (int(v) for v in saved)
                if (self._rect_visible(sx, sy, sw, sh)
                        and sw >= self._s(self.WIN_W) * 0.95
                        and sh >= self._s(self.WIN_H) * 0.95):
                    x, y = sx, sy
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:852")
        # 屏幕比设计尺寸小时不能整窗超出去，否则底部按钮与状态栏会被切掉
        wa = self._work_area()
        limit = None
        if wa:
            cw = min(w, max(self._s(820), wa[2] - self._s(24)))
            chh = min(h, max(self._s(600), wa[3] - self._s(48)))
            cx = max(wa[0] + self._s(8), min(x, wa[0] + wa[2] - cw - self._s(8)))
            cy = max(wa[1] + self._s(4), min(y, wa[1] + wa[3] - chh - self._s(8)))
            if (cw, chh) != (w, h):
                limit = (cx, cy, cw, chh)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_CONTROLPARENT, "MoxiangToolNativeGUI",
            CONVERTER_WINDOW_TITLE,
            win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VSCROLL |
            (0 if getattr(self, "_suite_mode", False) else win32con.WS_VISIBLE),
            x, y, w, h, 0, 0, hInst, None)
        # 品牌化标题栏：明眼人一眼识别这是「墨香」软件；高对比度下跳过，
        # 交还系统配色（尊重无障碍设置）。纯视觉、不改控件/焦点/Tab/读屏树。
        try:
            apply_titlebar_brand(self.hwnd, self._hc)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:874")
        # 记录「设计尺寸」下的客户区，之后窗口怎么缩放都以它为基准算增量。
        # 必须先取基准再缩小窗口，否则小屏幕上增量永远是 0，底部会被切掉。
        cr = win32gui.GetClientRect(self.hwnd)
        self._base_client = (cr[2] - cr[0], cr[3] - cr[1])
        if limit:
            win32gui.SetWindowPos(self.hwnd, 0, limit[0], limit[1],
                                  limit[2], limit[3],
                                  win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)

    def _s(self, v):
        """设计坐标（96 DPI）换算成当前 DPI 的像素。"""
        return int(round(float(v) * self._dpi_scale))

    @staticmethod
    def _work_area():
        """主显示器工作区（去掉任务栏），失败返回 None。"""
        try:
            class R(ctypes.Structure):
                _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                            ("r", ctypes.c_long), ("b", ctypes.c_long)]
            r = R()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0,
                                                          ctypes.byref(r), 0):
                return (r.l, r.t, r.r - r.l, r.b - r.t)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:900")
        try:
            return (0, 0, u32.GetSystemMetrics(0), u32.GetSystemMetrics(1))
        except Exception:
            return None

    def _rect_visible(self, x, y, w, h):
        """上次的窗口矩形是否还落在某块屏幕里（换显示器后不至于跑到屏幕外）。"""
        try:
            m = u32.MonitorFromRect(
                ctypes.byref(RECT(int(x), int(y), int(x + w), int(y + h))), 2)
            return bool(m)
        except Exception:
            return True

    def _build_fonts(self):
        size = max(9, int(round(BASE_SIZE * self.font_scale * self._dpi_scale)))
        self.f_base = make_font(size)
        self.f_big = make_font(size + 2, True)
        self.f_small = make_font(max(9, size - 1))
        self.f_log = make_font(max(9, size - 1))
        self.f_tab_bold = make_font(size, True)

    def _apply_font_all_reflow(self):
        """DPI 变化：重建字体、重设字体、再按新比例重排一遍。"""
        try:
            for cid, h in self.hwnds.items():
                f = self.f_log if cid == ID["log"] else (
                    self.f_big if cid in (ID["go"], ID["pause"], ID["resume"],
                                          ID["stop"]) else self.f_base)
                win32gui.SendMessage(h, win32con.WM_SETFONT, int(f), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:932")
        self._reflow()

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
        base = win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_CLIPSIBLINGS
        if tabstop and cls != "Static":
            base |= win32con.WS_TABSTOP
        self._geom[cid] = (x, y, w, h)
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, self._s(x),
            self._s(y) + self._menuh + self._yoff, self._s(w), self._s(h),
            self.hwnd, cid, win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT,
                                 int(font or self.f_base), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:964")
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

    def _groupbox(self, text, x, y, w, h, cid, page=None):
        """原生分组框：读屏把组名与组内单选一起朗读。"""
        return self._ctl("Button", text, x, y, w, h, cid,
                         win32con.BS_GROUPBOX, page=page, tabstop=False)

    def _radio(self, text, x, y, w, cid, page=None, checked=False,
               group_first=False):
        """原生单选按钮。

        group_first=True 的项带 WS_TABSTOP | WS_GROUP，表示一组从这里开始；
        对话框管理器按组处理 Tab 与方向键，读屏能读出「第几项 / 共几项」
        与当前是否选中。

        注意：WS_TABSTOP 是 0x00010000，WS_GROUP 是 0x00020000，两者不是
        同一位。只给组首设 TABSTOP 而不设 GROUP，IsDialogMessage 会把相邻
        几个单选组当成同一组，整组只在第一项停一次——「章节划分」因此曾被
        Tab 跳过，只能靠读屏的控件浏览找到。
        """
        style = win32con.BS_AUTORADIOBUTTON
        if group_first:
            style |= win32con.WS_TABSTOP | win32con.WS_GROUP
        h = self._ctl("Button", text, x, y, w, 22, cid, style,
                      font=self.f_base, page=page, tabstop=group_first)
        win32gui.SendMessage(h, BM_SETCHECK, 1 if checked else 0, 0)
        return h

    def _fix_radio_group(self, first_cid, other_cids):
        """校正一组单选的组边界位（WS_TABSTOP | WS_GROUP）。

        组首项两位都带，组内后续项两位都清；否则 Tab 会在每个选项上多停
        一次，或整组被当作延续上一组而直接跳过。
        """
        GWL_STYLE = -16
        MASK = 0x00010000 | 0x00020000      # WS_TABSTOP | WS_GROUP
        try:
            for cid, on in [(first_cid, True)] + [(c, False) for c in other_cids]:
                h = self.hwnds.get(cid)
                if not h:
                    continue
                st = u32.GetWindowLongW(h, GWL_STYLE) & 0xFFFFFFFF
                want = (st | MASK) if on else (st & ~MASK)
                if want != st:
                    u32.SetWindowLongW(h, GWL_STYLE, want)
        except Exception:
            self._crash_log("[radio] 组样式校正失败：" + traceback.format_exc())

    def _radio_checked(self, cid):
        try:
            return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1
        except Exception:
            return False

    def _set_radio(self, cid, on):
        try:
            win32gui.SendMessage(self.hwnds[cid], BM_SETCHECK, 1 if on else 0, 0)
            if on:
                notify_a11y(self.hwnds[cid], EVENT_OBJECT_STATECHANGE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1054")

    def is_checked(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1

    def _ensure_tip(self):
        return _uic.ensure_tooltip(self, u32)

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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1096")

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
        _uic.add_tooltip(self, hwnd, help_text, u32, TOOLINFOW,
                         TTF_IDISHWND, TTF_SUBCLASS, TTM_ADDTOOLW,
                         "moxiang_gui_native.py:1122")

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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1143")
        # 单独调用（如进度播报）仍需要 MSAA 事件兜底；
        # set_status 调用时会传 msaa=False，避免重复朗读。
        if msaa:
            notify_a11y(self.hwnds[ID["status"]], EVENT_OBJECT_NAMECHANGE)

    # ---------------- 选项卡 ----------------
    def _build_tab(self):
        # 标签条只留一行高度（原来的大灰框会显得老旧），页面控件放在窗口上
        t = self._ctl("SysTabControl32", "", 12, 0, 1000, 36, ID["tab"])
        # 纯装饰：选中标签下方的强调条，不参与 Tab、不朗读、模型外不占位
        # WS_DISABLED：读屏会跳过禁用且无文字的静态控件，避免多出一个空白项
        self._ctl("Static", "", 22, 60, 100, 3, ID["tabbar"],
                  win32con.SS_LEFT | win32con.WS_DISABLED, 0,
                  tabstop=False, page=None)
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

    def _tab_custom_draw(self, lparam):
        """标签条只用自绘做强调色与下划线：控件仍是系统原生选项卡，
        朗读角色、Tab 停靠、方向键切换一律不变。高对比度时不接管。"""
        if self._hc or not self._br_accent:
            return win32gui.DefWindowProc(self.hwnd, WM_NOTIFY, 0, lparam)
        try:
            cdr = ctypes.cast(lparam, ctypes.POINTER(NMTBCUSTOMDRAW)).contents
            stage = int(cdr.nmcd.dwDrawStage)
            tab = self.hwnds.get(ID["tab"])
            if stage == CDDS_PREPAINT:
                return CDRF_NOTIFYITEMDRAW
            if not tab:
                return CDRF_DODEFAULT
            cur = int(u32.SendMessageW(tab, TCM_GETCURSEL, 0, 0))
            hdc = cdr.nmcd.hdc
            if stage == CDDS_ITEMPREPAINT:
                if int(cdr.iItem) == cur and self.f_tab_bold:
                    # 主题绘制会忽略自定义文字颜色，但会用 HDC 里选的字体，
                    # 所以选中项用粗体区分，效果稳定。
                    try:
                        ctypes.windll.gdi32.SelectObject(
                            ctypes.c_void_p(hdc), ctypes.c_void_p(self.f_tab_bold))
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_gui_native.py:1194")
                    return CDRF_NEWFONT | CDRF_NOTIFYPOSTPAINT
                return CDRF_DODEFAULT
            if stage == CDDS_ITEMPOSTPAINT and int(cdr.iItem) == cur:
                r = cdr.nmcd.rc
                bar = RECT(r.l + 6, r.b - 3, r.r - 6, r.b)
                try:
                    _u = ctypes.windll.user32
                    _u.FillRect.argtypes = [ctypes.c_void_p,
                                            ctypes.POINTER(RECT),
                                            ctypes.c_void_p]
                    _u.FillRect(ctypes.c_void_p(hdc), ctypes.byref(bar),
                                ctypes.c_void_p(self._br_accent))
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:1208")
                return CDRF_DODEFAULT
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1211")
        return CDRF_DODEFAULT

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
        # 回到任务页时按当前输出格式重新隐藏不支持的入口；之后再发可见性事件，
        # 免得读屏先念一遍又被隐藏的控件。
        if idx == 0:
            self._layout_meta_visibility()
        for i, handles in enumerate(self.pages):
            for h in handles:
                on = (i == idx and bool(win32gui.IsWindowVisible(h)))
                notify_a11y(h, EVENT_OBJECT_SHOW if on else EVENT_OBJECT_HIDE)
        u32.SendMessageW(tab, TCM_SETCURSEL, idx, 0)
        self._place_tab_bar(idx)
        notify_a11y(tab, EVENT_OBJECT_SELECTION)
        # 换页时控件大面积显示/隐藏，隐藏后原位置会留下上一页的像素残影
        # （例如任务页那行「任务列表…」的半个字），整窗重画一次最稳。
        try:
            win32gui.InvalidateRect(self.hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1247")
        if keep_tab_focus:
            # 焦点本来就在选项卡标题上，保持不动，允许左右键连续切换标签。
            self._focus(ID["tab"])
            return
        if idx == 0:
            self._focus(ID["queue"])
        elif idx == 1:
            self._focus(ID["log"])

    def _reflow(self):
        """按窗口大小重排：横向铺开、纵向够高时列表变高、不够时纵向滚动。

        只改位置与尺寸，不动控件类型、顺序、Tab 停靠与朗读名称。
        """
        if self._syncing or not getattr(self, "hwnd", 0):
            return
        # 启动早期窗口会先收到 WM_SIZE/WM_DPICHANGED，此时控件还没建好，
        # _list_h 尚未赋值；直接返回，等 _build_controls 建好后再重排。
        if not getattr(self, "_list_h", 0):
            return
        self._syncing = True
        try:
            cr = win32gui.GetClientRect(self.hwnd)
            cw, ch = cr[2] - cr[0], cr[3] - cr[1]
            dw = cw - self._base_client[0]
            dh = ch - self._base_client[1]
            top = self._menuh + self._yoff
            min_list = self._s(64)
            # 列表高度可变：窗口高就长高，窗口矮就压到最小高度为止；
            # 列表以下的整段随列表实际高度一起上下移动，间距永远保持原样。
            base_list = self._s(self._list_h)
            delta = max(int(dh), min_list - base_list)
            shift = self._s(getattr(self, "_row_shift", 0))
            bottom = 0
            for cid, (x, y, w, h) in list(self._geom.items()):
                hwnd = self.hwnds.get(cid)
                if not hwnd:
                    continue
                X, Y, W, H = self._s(x), self._s(y), self._s(w), self._s(h)
                if cid in self._grow_w:
                    # 右边界统一留 12 像素余量，窗口变窄时不会顶出客户区
                    W = max(self._s(40),
                            min(W + dw, cw - X - self._s(12)))
                if cid in self._grow_h:
                    H = max(min_list, H + delta)
                if cid in self._right_x:
                    X += dw
                if cid in self._anchor_b:
                    Y += delta
                if cid in self._shift_ids:
                    Y -= shift
                bottom = max(bottom, Y + H)
                if cid in self._pin_ids:
                    # 固定行：只跟菜单栏下移，不吃滚动偏移，永远停在顶部
                    Y = self._s(y) + top
                else:
                    Y += top - self._scroll_y
                try:
                    win32gui.MoveWindow(hwnd, X, Y, W, H, True)
                except Exception:
                    pass
            self._content_h = bottom + top + self._s(12)
            self._sync_scrollbar(ch - top)
            self._place_tab_bar(self._cur_page if self._cur_page >= 0 else 0)
            # 内容上移时会从标签条底下穿过，标签条本身不动，必须显式重画，
            # 否则旧像素被页面控件刷白，看起来「标签条没了」。
            self._repaint_tab_strip()
            # 标签条上沿到菜单栏之间是主窗口自己的背景，控件滑走后会留残影
            try:
                cw2 = win32gui.GetClientRect(self.hwnd)[2]
                win32gui.InvalidateRect(
                    self.hwnd, (0, 0, cw2, top + self._s(38)), True)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1321")
        finally:
            self._syncing = False

    def _repaint_tab_strip(self):
        """重画固定在顶部的标签条（滚动/缩放后调用）。"""
        try:
            for cid in (ID["tab"], ID["tabbar"]):
                h = self.hwnds.get(cid)
                if h and win32gui.IsWindowVisible(h):
                    win32gui.InvalidateRect(h, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1333")

    def _sync_scrollbar(self, view_h):
        """内容比可视区高就出现纵向滚动条，够高就隐藏。"""
        si = SCROLLINFO()
        si.cbSize = ctypes.sizeof(si)
        si.fMask = SIF_RANGE | SIF_PAGE | SIF_POS
        si.nMin = 0
        si.nMax = max(0, self._content_h - 1)
        si.nPage = max(1, view_h)
        need = self._content_h > view_h + 1
        maxpos = max(0, self._content_h - view_h)
        if self._scroll_y > maxpos:
            self._scroll_y = maxpos
        si.nPos = self._scroll_y
        try:
            u32.SetScrollInfo(self.hwnd, SB_VERT, ctypes.byref(si), True)
            win32gui.ShowScrollBar(self.hwnd, SB_VERT, need)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1352")

    def _scroll_to(self, pos):
        """滚动到指定位置（自动夹在合法范围），并重排可见控件。"""
        cr = win32gui.GetClientRect(self.hwnd)
        view_h = (cr[3] - cr[1]) - (self._menuh + self._yoff)
        maxpos = max(0, self._content_h - view_h)
        pos = max(0, min(int(pos), maxpos))
        if pos == self._scroll_y:
            return
        self._scroll_y = pos
        self._reflow()
        try:
            win32gui.InvalidateRect(self.hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1367")

    def _ensure_focus_visible(self):
        """焦点控件被滚出视野时自动滚回来，键盘操作不会「看不见焦点」。"""
        cid = getattr(self, "_focus_cid", 0)
        hwnd = self.hwnds.get(cid)
        if not hwnd:
            return
        try:
            r = win32gui.GetWindowRect(hwnd)
            p = win32gui.ScreenToClient(self.hwnd, (r[0], r[1]))
            top = self._menuh + self._yoff
            view_h = win32gui.GetClientRect(self.hwnd)[3] - top
            y0 = p[1] - top
            h = r[3] - r[1]
            if y0 < 0:
                self._scroll_to(self._scroll_y + y0 - self._s(6))
            elif y0 + h > view_h:
                self._scroll_to(self._scroll_y + (y0 + h - view_h) + self._s(6))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1387")

    # ---------------- 键盘焦点导航（Tab 与单选组） ----------------
    def _radio_group_first(self, h):
        """返回 h 所在单选组的组首。

        沿创建顺序向前找，遇到非单选、带 WS_GROUP 的上一组组首、或不可见
        不可用的控件就停。
        """
        first = h
        try:
            prev = win32gui.GetWindow(h, win32con.GW_HWNDPREV)
            while prev:
                st = win32gui.GetWindowLong(prev, -16) & 0xFFFFFFFF
                if (st & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if st & win32con.WS_GROUP:
                    break
                if (not win32gui.IsWindowVisible(prev)
                        or not win32gui.IsWindowEnabled(prev)):
                    break
                first = prev
                prev = win32gui.GetWindow(prev, win32con.GW_HWNDPREV)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1411")
        return first

    @staticmethod
    def _radio_stops(h):
        """焦点能否真的落到 h：必须可见且可用。

        单本模式把「按文件分章」置灰后它仍是组的当前选中项；若把焦点送到
        这个被禁用的控件上，SetFocus 会报「参数错误」，Tab 就永远卡在前一个
        控件上（读屏用户只能靠对象浏览才能找到后面的选项）。
        """
        try:
            return (bool(win32gui.IsWindowVisible(h))
                    and bool(win32gui.IsWindowEnabled(h)))
        except Exception:
            return False

    def _radio_pick(self, h):
        """Tab 落到单选组时，停在该组当前选中项；组内没选中项就停组首。

        选中项被置灰或隐藏时（例如单本模式下「按文件分章」不可用）不能返回
        它——SetFocus 会失败、焦点卡在原地；改退到组内第一个可用且可见的项，
        也就是组首，与标准对话框在禁用项上的行为一致。
        """
        try:
            st = win32gui.GetWindowLong(h, -16) & 0xFFFFFFFF
            if (st & 0xF) != win32con.BS_AUTORADIOBUTTON:
                return h
            first = self._radio_group_first(h)
            cur = first
            while cur:
                cst = win32gui.GetWindowLong(cur, -16) & 0xFFFFFFFF
                if (cst & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if cur != first and (cst & win32con.WS_GROUP):
                    break
                if (win32gui.SendMessage(cur, BM_GETCHECK, 0, 0) == 1
                        and self._radio_stops(cur)):
                    return cur
                cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
            # 选中项不可落：退回组内第一个可用且可见的项（优先组首）
            cur = first
            while cur:
                cst = win32gui.GetWindowLong(cur, -16) & 0xFFFFFFFF
                if (cst & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if cur != first and (cst & win32con.WS_GROUP):
                    break
                if self._radio_stops(cur):
                    return cur
                cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
            return first
        except Exception:
            return h

    def _tab_anchor(self, focus):
        """把「组内非停靠项」折算成该单选组的 Tab 停靠点（组首）。

        _fix_radio_group 只给组首留 WS_TABSTOP | WS_GROUP；组内选中项没有
        停靠位，GetNextDlgTabItem 以它为起点在不同系统上可能返回 0 或组首，
        导航基准因此不稳定。统一折算到组首后，正反切都按同一条 Tab 链算。
        """
        try:
            if not focus:
                return focus
            st = win32gui.GetWindowLong(focus, -16) & 0xFFFFFFFF
            if ((st & 0xF) != win32con.BS_AUTORADIOBUTTON
                    or (st & win32con.WS_TABSTOP)):
                return focus
            cur = focus
            for _ in range(64):
                prev = win32gui.GetWindow(cur, win32con.GW_HWNDPREV)
                if not prev:
                    break
                pst = win32gui.GetWindowLong(prev, -16) & 0xFFFFFFFF
                if (pst & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if pst & win32con.WS_GROUP:
                    return prev
                cur = prev
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1492")
        return focus

    def tab_move(self, delta):
        """Tab（delta=1）/ Shift+Tab（delta=-1）移动焦点。

        IsDialogMessage 在这套自绘主窗口上会跳过「章节划分」与书名、作者
        三处控件（实测 Tab 与方向键都进不去，只能靠读屏对象浏览），所以
        用系统的 GetNextDlgTabItem 自己算下一个可停留控件，并对单选组落到
        组内选中项——与标准对话框的语义一致。

        单选组只有组首是停靠点，_radio_pick 会把落点映到组内选中项；若
        焦点本来就在该选中项上（例如「输出方式」选了合并），映射结果等于
        自身，旧实现 SetFocus 到原地，就成了「Shift+Tab 反切没任何反应」，
        而且每改一次 Tab 导航都可能复发。这里沿 Tab 链继续找下一个「可停留
        且与当前焦点不同」的落点，一次性把这类自锁堵死。
        """
        try:
            focus = win32gui.GetFocus() or 0
            if focus == self.hwnd:
                focus = 0
            # 下拉框展开时先收起，再移动焦点，和标准对话框一致。
            # 注意：CB_GETDROPPEDSTATE 在部分自绘组合框上恒为真，不能拿它
            # 去枚举所有下拉并改导航基准，否则 Tab 会永远卡在同一处。
            if focus and win32gui.GetClassName(focus) == "ComboBox":
                win32gui.SendMessage(focus, 0x014F, 0, 0)   # CB_SHOWDROPDOWN(0)
            # 读屏/鼠标点开下拉时，鼠标捕获可能落在下拉列表这个独立窗口上，
            # 按键会被它的捕获循环吞掉，表现为「Shift+Tab 反切没任何反应」。
            # 只在确有外部捕获时释放，正常状态一律不干预。
            try:
                g = GUITHREADINFO()
                g.cbSize = ctypes.sizeof(GUITHREADINFO)
                pid = wintypes.DWORD()
                tid = u32.GetWindowThreadProcessId(self.hwnd, ctypes.byref(pid))
                if (tid and u32.GetGUIThreadInfo(tid, ctypes.byref(g))
                        and int(g.hwndCapture or 0)):
                    cap = int(g.hwndCapture)
                    if cap != self.hwnd and not win32gui.IsChild(self.hwnd, cap):
                        u32.ReleaseCapture()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1532")

            # 沿 Tab 链逐步找落点：跳过置灰/隐藏项，也跳过映射回自身的项。
            # seen 记录停靠点防止绕圈，步数上限防极端情况下的空转。
            cur = self._tab_anchor(focus)
            seen = set()
            prev_flag = 1 if delta < 0 else 0
            for _ in range(128):
                nxt = u32.GetNextDlgTabItem(self.hwnd, cur, prev_flag)
                if not nxt or nxt in seen:
                    break
                seen.add(nxt)
                cur = nxt
                target = self._radio_pick(nxt)
                if not self._radio_stops(target) or target == focus:
                    continue
                win32gui.SetFocus(target)
                self._focus_cid = win32gui.GetDlgCtrlID(target)
                # 自绘主窗口不走 IsDialogMessageW 的焦点导航，SetFocus 之后必须
                # 显式发一次焦点事件，读屏（NVDA/争渡/讲述人）才会播报新控件；
                # 否则用户按 Tab / Shift+Tab 焦点其实变了却「听不到任何反应」。
                notify_a11y(target, EVENT_OBJECT_FOCUS)
                self._ensure_focus_visible()
                break
        except Exception:
            self._crash_log("[tab] 焦点移动失败：" + traceback.format_exc())
        return True

    def tab_key(self, key):
        """标签条上的方向键：自己切页，焦点始终留在标签条上。

        以前依赖原生标签条自己处理左右键，切页后偶尔把焦点送进页面里的
        编辑框（读屏会立刻跳到日志正文，用户感觉被编辑框锁住），上下键也
        可能被对话框管理器当成「组内跳转」。这里全部接管：
        左右/上下切换上一个、下一个标签，Home/End 到首尾，切不动就什么
        都不做。切页由 _apply_page(keep_tab_focus=True) 完成，不移动焦点。
        """
        try:
            tab = self.hwnds[ID["tab"]]
            idx = int(u32.SendMessageW(tab, TCM_GETCURSEL, 0, 0))
        except Exception:
            tab, idx = 0, self._cur_page
        n = len(PAGE_NAMES)
        if idx < 0:
            idx = 0
        if key in (win32con.VK_LEFT, win32con.VK_UP):
            new = idx - 1
        elif key in (win32con.VK_RIGHT, win32con.VK_DOWN):
            new = idx + 1
        elif key == win32con.VK_HOME:
            new = 0
        elif key == win32con.VK_END:
            new = n - 1
        else:
            return True
        if new < 0 or new >= n or new == idx:
            # 到头了：保持原样，但把焦点按回标签条，绝不让它掉进编辑框
            self._focus(ID["tab"])
            return True
        self._apply_page(new, keep_tab_focus=True)
        self.set_status("当前选项卡：" + PAGE_NAMES[new])
        return True

    def radio_step(self, h, step):
        """方向键在单选组内切换，效果与点击下一项相同。

        与标准对话框一致：正向（→/↓）到组末后循环回组首，反向（←/↑）
        到组首后循环到组末；禁用/不可见的项跳过。找不到可用的下一项
        才返回 False。
        """
        first = self._radio_group_first(h)
        if not first:
            return False
        # 收集本组内所有可见可用的单选按钮（沿创建顺序）
        members = []
        cur = first
        while cur:
            st = win32gui.GetWindowLong(cur, -16) & 0x0FFFFFFFF
            if (st & 0xF) != win32con.BS_AUTORADIOBUTTON:
                break
            if cur != first and (st & win32con.WS_GROUP):
                break
            if (win32gui.IsWindowVisible(cur)
                    and win32gui.IsWindowEnabled(cur)):
                members.append(cur)
            cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
        if not members:
            return False
        # 找到当前项在 members 中的位置
        try:
            idx = members.index(h)
        except ValueError:
            idx = 0
        new_idx = (idx + step) % len(members)
        if new_idx == idx:
            return False
        target = members[new_idx]
        try:
            win32gui.SetFocus(target)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1632")
        win32gui.SendMessage(target, win32con.BM_CLICK, 0, 0)
        self._focus_cid = win32gui.GetDlgCtrlID(target)
        return True

    def _on_resize(self):
        """窗口尺寸变化：重排并记住新尺寸（下次启动原样恢复）。"""
        self._reflow()
        try:
            r = win32gui.GetWindowRect(self.hwnd)
            self.manager.settings["window_rect"] = list(r)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1644")

    def _place_tab_bar(self, idx):
        """把强调条移到选中标签下方。纯装饰，失败不影响功能。"""
        bar = self.hwnds.get(ID["tabbar"])
        tab = self.hwnds.get(ID["tab"])
        if not bar or not tab:
            return
        if self._hc:
            win32gui.ShowWindow(bar, win32con.SW_HIDE)
            return
        try:
            r = RECT()
            _sendmsg_ptr(tab, TCM_GETITEMRECT, idx, ctypes.byref(r))
            tw = win32gui.GetWindowRect(tab)
            left = win32gui.ScreenToClient(self.hwnd, (tw[0], tw[1]))[0]
            top = win32gui.ScreenToClient(self.hwnd, (tw[0], tw[1]))[1]
            x = left + r.l + 6
            w = max(12, (r.r - r.l) - 12)
            y = top + r.b - 3
            win32gui.MoveWindow(bar, x, y, w, 3, True)
            win32gui.ShowWindow(bar, win32con.SW_SHOW)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1667")

    # ---------------- 控件布局 ----------------
    def _build_controls(self):
        I = ID
        self._build_tab()

        # ===== 第 0 页：任务队列 =====
        P = 0
        self._label("任务列表（可鼠标拖拽，或用「上移 / 下移」调整顺序，序号随顺序同步更新）：",
                    24, 36, 980, page=P)
        lb = self._ctl("ListBox", "", 24, 58, 980, 196, I["queue"],
                       win32con.LBS_NOTIFY | win32con.LBS_HASSTRINGS |
                       win32con.LBS_EXTENDEDSEL | win32con.WS_VSCROLL |
                       win32con.WS_HSCROLL | win32con.WS_BORDER,
                       0, page=P)
        self.set_acc(I["queue"], name="任务列表",
                     help_text="文件列表。同一份列表：一条文件就是单文件转换，多条文件就是批量。"
                               "默认按文件名里的数字由小到大排列，没有数字的按字母排列；"
                               "可鼠标拖拽调整顺序，或用「上移」「下移」按钮。"
                               "添加文件时，新文件插在光标所在项之后，原光标之后的文件顺移。"
                               "上下方向键浏览，Shift 连选，Ctrl 点选，Ctrl+A 全选，Delete 移除。",
                     shortcut="Ctrl+V 粘贴，Ctrl+A 全选，Delete 移除")
        self._subclass_queue(lb)

        self._button("添加文件…", 24, 262, 130, I["add_files"], P, h=30)
        self._button("添加文件夹…", 162, 262, 130, I["add_folder"], P, h=30)
        self._button("移除选中项", 300, 262, 120, I["remove"], P, h=30)
        self._button("清空列表", 428, 262, 100, I["clear"], P, h=30)
        self._button("↑ 上移", 536, 262, 84, I["up"], P, h=30)
        self._button("↓ 下移", 628, 262, 84, I["down"], P, h=30)
        self._button("校对识别文字…", 720, 262, 128, I["proofread"], P, h=30)
        self._button("连接手机", 856, 262, 174, I["phone_connect"], P, h=30)
        self.set_acc(I["phone_connect"], name="连接手机",
                     help_text="打开统一手机入口引导页：一个二维码和地址涵盖全部功能；"
                               "手机扫码进入首页后可选文件、相册、批量转换打包下载、"
                               "相机实时识别，无需区分入口",
                     shortcut="")
        self.set_acc(I["add_files"], help_text="打开多选文件对话框，加入任务列表；"
                     "新文件排在列表光标所在项之后，没有选中时排在末尾",
                     shortcut="Ctrl+O")
        self.set_acc(I["add_folder"], help_text="选择文件夹，把其中的电子书加入任务列表")
        self.set_acc(I["remove"], help_text="移除任务列表中选中的任务", shortcut="Delete")
        self.set_acc(I["clear"], help_text="清空整个任务列表")
        self.set_acc(I["up"], name="上移",
                     help_text="把选中的任务整体上移一格，合并时按这个顺序连贯排列",
                     shortcut="Alt+向上")
        self.set_acc(I["down"], name="下移",
                     help_text="把选中的任务整体下移一格",
                     shortcut="Alt+向下")
        self.set_acc(I["proofread"], name="校对识别文字",
                     help_text="选中一张图片或一份PDF后，查看并一键校对当前页或整本；保存后转换自动应用")

        # ---- 输出方式：三组原生单选中的第一组
        self._groupbox("输出方式", 24, 306, 470, 60, I["mode_box"], page=P)
        self._radio("逐个文件转换", 40, 328, 150, I["mode_files"], P,
                    checked=True, group_first=True)
        self._radio("合并为一个文件后转换", 220, 328, 240, I["mode_merge"], P)
        self.set_acc(I["mode_files"], name="输出方式：逐个文件转换",
                     help_text="每个文件单独输出一个结果文件，多个文件就是批量转换")
        self.set_acc(I["mode_merge"], name="输出方式：合并为一个文件后转换",
                     help_text="把列表中的多个 TXT 或图片按当前顺序合成一本书再输出；"
                               "至少需要两个可合并文件，图片会逐张识别文字")

        # ---- 章节划分：第二组
        self._groupbox("章节划分", 504, 306, 500, 60, I["split_box"], page=P)
        self._radio("按内置规则识别章节", 520, 328, 200, I["split_rule"], P,
                    checked=True, group_first=True)
        self._radio("按文件分章", 740, 328, 130, I["split_file"], P)
        self.set_acc(I["split_rule"], name="章节划分：按内置规则识别章节",
                     help_text="先把全部文件按列表顺序合并成一整篇，再统一识别"
                               "「第一章」「第1卷」等标题来分章；"
                               "同一章被拆在两个文件里也不会被切断；"
                               "多张图片共用逐张识别引擎，识别一张就写出一张")
        self.set_acc(I["split_file"], name="章节划分：按文件分章",
                     help_text="每个文件成一章，章名是序号加文件名，例如 01 风起；"
                               "章节顺序与列表当前顺序一致，含鼠标拖拽和上移下移后的顺序")

        # ---- 书名 / 作者（写入电子书的元数据）
        self._label("书名：", 24, 380, 60, page=P, cid=I["title_lab"])
        self._ctl("Edit", merge.DEFAULT_TITLE, 88, 376, 380, 26, I["title"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_STATICEDGE, page=P)
        self._label("作者：", 504, 380, 60, page=P, cid=I["author_lab"])
        self._ctl("Edit", "", 568, 376, 430, 26, I["author"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_STATICEDGE, page=P)
        self.set_acc(I["title"], name="书名",
                     help_text="合并后这本书的标题，会写进电子书的书名元数据；不能为空",
                     shortcut="")
        self.set_acc(I["author"], name="作者",
                     help_text="可留空；多人用顿号或逗号分隔，会写进作者元数据")

        # ---- 封面：第三组单选 + 图片选择与缩略预览
        self._groupbox("封面", 24, 414, 980, 96, I["cover_box"], page=P)
        self._radio("无封面", 40, 436, 100, I["cover_none"], P,
                    checked=True, group_first=True)
        self._radio("使用图片作为封面", 160, 436, 160, I["cover_image"], P)
        self._radio("使用首页作为封面", 340, 436, 160, I["cover_first"], P)
        self._label("封面图片：", 40, 472, 80, page=P, cid=I["coverpath_lab"])
        self._ctl("Edit", "", 124, 468, 360, 26, I["coverpath"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_STATICEDGE, page=P)
        self._button("浏览…", 492, 467, 80, I["pickcover"], P, h=28)
        prev = self._ctl("Static", "", 600, 434, 64, 70, I["coverprev"],
                         win32con.SS_BITMAP | win32con.SS_CENTERIMAGE |
                         win32con.SS_SUNKEN, page=P, tabstop=False)
        self._label("jpg、png、webp、bmp；短边≥300 像素，≤20 MB。",
                    672, 474, 320, 18, page=P, cid=I["cover_hint"])
        self.set_acc(I["cover_none"], name="封面：无封面",
                     help_text="不写入封面")
        self.set_acc(I["cover_image"], name="封面：使用图片作为封面",
                     help_text="选择一张本地图片作为封面，等比缩放并居中裁切")
        self.set_acc(I["cover_first"], name="封面：使用首页作为封面",
                     help_text="把正文第一页排版成封面图")
        self.set_acc(I["coverpath"], name="封面图片路径",
                     help_text="可直接键入图片路径，或按 Tab 到浏览按钮选择")
        self.set_acc(I["pickcover"], name="浏览封面图片",
                     help_text="打开文件对话框选择封面图片")
        self.set_acc(I["coverprev"], name="封面预览",
                     help_text="选中封面图片后在此显示缩略图，并给出文件名、像素与长宽比")

        # 系统对 AUTORADIOBUTTON 的样式有内部处理，创建后再显式校正一次
        self._fix_radio_group(I["mode_files"], (I["mode_merge"],))
        self._fix_radio_group(I["split_rule"], (I["split_file"],))
        self._fix_radio_group(I["cover_none"],
                              (I["cover_image"], I["cover_first"]))

        # ---- 输出文件名：合并时使用，任何输出格式都可自行改名
        self._label("输出文件名：", 24, 520, 96, page=P, cid=I["name_lab"])
        self._ctl("Edit", "", 124, 516, 420, 26, I["merge_name"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_STATICEDGE, page=P)
        self._label("默认是第一个文件名加「合并」，可删除改写；扩展名按格式自动加。",
                    556, 520, 448, 18, page=P, cid=I["name_hint"])
        self.set_acc(I["merge_name"], name="输出文件名",
                     help_text="合并结果的磁盘文件名，不含扩展名；"
                               "默认取列表第一个文件名加「合并」，可直接删除改写")

        self._label("", 24, 550, 980, 18, page=P, cid=I["tip"])

        # ---- 输出格式 / 输出目录
        self._label("输出格式：", 24, 580, 80, page=P, cid=I["fmt_lab"])
        _def_fmt = self.manager.settings.get("format", "txt")
        self._combo(FORMAT_ITEMS, 108, 574, 200, I["fmt"], P,
                    FORMAT_KEYS.index(_def_fmt) if _def_fmt in FORMAT_KEYS else 0)
        self.set_acc(I["fmt"], name="输出格式",
                     help_text="共 %d 种输出格式，用上下方向键切换；" % len(FORMAT_KEYS) +
                               "切换后自动应用到整条队列")
        self._label("输出目录：", 336, 580, 80, page=P, cid=I["out_lab"])
        # 创建控件本身就会派发一次 EN_CHANGE，必须先挡住，否则会把内置默认
        # 路径当成「用户亲手设置」写进设置文件，升级后再也换不成新默认。
        self._out_setting = True
        try:
            self._ctl("Edit", str(self.manager.out_dir()),
                      420, 574, 300, 26, I["out"], win32con.ES_AUTOHSCROLL,
                      win32con.WS_EX_STATICEDGE, page=P)
        finally:
            self._out_setting = False
        self._button("浏览…", 728, 573, 80, I["pickout"], P, h=28)
        self._button("打开文件夹", 816, 573, 112, I["openout"], P, h=28)
        self.set_acc(I["out"], name="输出目录",
                     help_text="转换结果写入此目录；可直接键入路径，或按 Tab 后选择浏览按钮")
        self.set_acc(I["pickout"], name="浏览输出目录",
                     help_text="打开文件夹选择窗口，更换转换结果保存到哪个文件夹")
        self.set_acc(I["openout"], name="打开输出文件夹",
                     help_text="用资源管理器打开转换完成后保存文件的所在文件夹；"
                               "列表中选中已完成任务时，会直接定位到那个文件")

        y = 612
        self._button("开始转换", 24, y, 130, I["go"], P, h=34, big=True)
        self._button("暂停", 162, y, 100, I["pause"], P, h=34, big=True)
        self._button("继续", 270, y, 100, I["resume"], P, h=34, big=True)
        self._button("停止", 378, y, 100, I["stop"], P, h=34, big=True)
        self._button("取消", 486, y, 100, I["cancel"], P, h=34, big=True)
        self._button("重试失败项", 594, y, 140, I["retry"], P, h=34)
        for cid, htxt in ((I["go"], "按当前输出格式开始执行列表中的任务", ),
                          (I["pause"], "暂停当前任务"),
                          (I["resume"], "继续当前任务"),
                          (I["stop"], "停止当前任务并取消尚未开始的任务"),
                          (I["cancel"], "仅取消尚未开始的任务，当前任务继续执行"),
                          (I["retry"], "仅重新执行失败的任务")):
            self.set_acc(cid, help_text=htxt)

        self._ctl("msctls_progress32", "", 24, 656, 800, 20, I["progress"],
                  ex=win32con.WS_EX_STATICEDGE, tabstop=False, page=P)
        try:
            import commctrl as _cc
            u32.SendMessageW(self.hwnds[I["progress"]], _cc.PBM_SETRANGE32, 0, 100)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1853")
        self._label("0%", 834, 656, 80, page=P, cid=I["pct"])
        self._label("总计 -- 页｜已用 --:--｜剩余 --:--", 24, 684, 980,
                    page=P, cid=I["detail"])
        self.set_acc(I["progress"], name="转换进度",
                     help_text="进度条：显示当前任务处理进度百分比。")
        self.set_acc(I["pct"], name="进度百分比",
                     help_text="只读文本：显示当前完成百分比。")
        self.set_acc(I["detail"], name="任务详情",
                     help_text="只读文本：显示总页数、已用时间与剩余时间。")
        self._ctl("Static", "", 24, 710, 980, 58, I["status"],
                  win32con.SS_LEFT, win32con.WS_EX_STATICEDGE,
                  font=self.f_small, tabstop=False, page=P)
        self.set_acc(I["status"], name="状态提示",
                     help_text="只读状态栏，显示当前操作与执行结果；不占用 Tab 焦点")
        # 卡片组内的静态提示（可合并数量、置灰原因）也给出可读名称
        self.set_acc(I["tip"], name="合并提示",
                     help_text="只读提示：说明当前合并条件是否满足、哪些设置已置灰")
        # 记下封面组以下各行的基准位置，供 TXT 模式隐藏封面后整体上移
        self._record_shift_rows()


        # ===== 第 1 页：转换日志 =====
        # 原「设置」选项卡已取消：输出目录/浏览按钮放进任务页，其余设置项
        # （默认格式、性能档、语音播报、子文件夹）走「设置 → 选项…」对话框；
        # 字号仍在「视图」菜单调整。
        P = 1
        self._ctl("Edit", "", 24, 60, 980, 500, I["log"],
                  win32con.ES_MULTILINE | win32con.ES_READONLY |
                  win32con.ES_AUTOVSCROLL | win32con.WS_VSCROLL |
                  win32con.ES_AUTOHSCROLL | win32con.WS_HSCROLL,
                  win32con.WS_EX_STATICEDGE, font=self.f_log, page=P)
        self._button("清空日志", 24, 572, 140, I["clearlog"], P)
        self.set_acc(I["log"], name="转换日志",
                     help_text="只读日志，使用方向键与翻页键浏览")
        self.set_acc(I["clearlog"], help_text="清空转换日志")
        self._raise_tab_strip()

    def _raise_tab_strip(self):
        """把标签条抬到子窗口最上层。

        页面控件是后创建的，Z 序本来就在标签条之上；内容向上滚动时它们会
        盖住标签条（点标签变成点编辑框）。这里把标签条与强调条重新提到最前，
        先抬标签、再抬强调条，保证强调条仍压在标签上沿可见。
        """
        try:
            s = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
            for cid in (ID["tab"], ID["tabbar"]):
                h = self.hwnds.get(cid)
                if h:
                    win32gui.SetWindowPos(h, win32con.HWND_TOP, 0, 0, 0, 0, s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1905")

    def _restore_merge_ui(self):
        """恢复上次的输出方式与合并参数（队列与界面保持一致）。"""
        st = self.manager.settings
        mode = st.get("output_mode", "files")
        merge_on = (mode == "merge" and self.manager.mergeable_count() >= 2)
        self._set_radio(ID["mode_files"], not merge_on)
        self._set_radio(ID["mode_merge"], merge_on)
        set_text(self.hwnds[ID["title"]], st.get("merge_title") or merge.DEFAULT_TITLE)
        set_text(self.hwnds[ID["author"]], st.get("merge_author", ""))
        # 输出文件名框：合并模式默认空白（不回填上次使用的文件名/书名，
        # 用户要求「文件名应该是空白，而非已填写好上一次输出所用的文件名」）；
        # 单文件（列表 1 个文件）时填该文件在列表里看到的文件名，用户可重命名。
        # 留空时点「开始合并」会回落到默认名（列表第一个文件名+「合并」），
        # 用户想自定义再自己填。_name_edited 置 False 表示未手动改过。
        self._name_edited = False
        self._name_setting = True
        try:
            if not merge_on and self.manager.count() == 1:
                tasks = self.manager.snapshot()
                set_text(self.hwnds[ID["merge_name"]],
                         merge.safe_filename(Path(tasks[0].source).stem)
                         if tasks else "")
            else:
                set_text(self.hwnds[ID["merge_name"]], "")
        finally:
            self._name_setting = False
        # 合并输出默认「按文件分章」：一个 TXT 正好一个目录项，顺序完全
        # 跟随任务列表（拖放 / 上移下移后的顺序）。需要跨文件整篇识别章节时
        # 再手动切到「按内置规则识别章节」。
        split = st.get("merge_split", merge.SPLIT_FILE)
        self._set_radio(ID["split_rule"], split != merge.SPLIT_FILE)
        self._set_radio(ID["split_file"], split == merge.SPLIT_FILE)
        cover = st.get("merge_cover", merge.COVER_NONE)
        self._set_radio(ID["cover_none"], cover == merge.COVER_NONE)
        self._set_radio(ID["cover_image"], cover == merge.COVER_IMAGE)
        self._set_radio(ID["cover_first"], cover == merge.COVER_FIRST)
        cp = st.get("merge_cover_path", "")
        set_text(self.hwnds[ID["coverpath"]], cp)
        if cover == merge.COVER_IMAGE and cp and Path(cp).is_file():
            self._update_cover_preview(cp, announce=False)
        # 选中项会改变系统对单选组 Tab 停靠的处理，恢复设置后再校正一次
        self._fix_radio_group(ID["mode_files"], (ID["mode_merge"],))
        self._fix_radio_group(ID["split_rule"], (ID["split_file"],))
        self._fix_radio_group(ID["cover_none"],
                              (ID["cover_image"], ID["cover_first"]))

    def _save_merge_settings(self):
        st = self.manager.settings
        st["output_mode"] = "merge" if self._merge_checked() else "files"
        st["merge_title"] = get_text(self.hwnds[ID["title"]]).strip() or merge.DEFAULT_TITLE
        st["merge_author"] = get_text(self.hwnds[ID["author"]]).strip()
        st["merge_name"] = get_text(self.hwnds[ID["merge_name"]]).strip()
        st["merge_name_edited"] = bool(getattr(self, "_name_edited", False))
        st["merge_split"] = self._split_mode()
        st["merge_cover"] = self._cover_mode()
        st["merge_cover_path"] = get_text(self.hwnds[ID["coverpath"]]).strip()
        mq.save_settings(st)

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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1981")
        # 3.0 合并版：转换界面由 Alt 菜单按需打开，构造期间不能自己显示。
        if not getattr(self, "_suite_mode", False):
            try:
                win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1987")

    # ---------------- 标准菜单栏 ----------------
    def _refresh_menus(self):
        if self.hmenu:
            try:
                win32gui.SetMenu(self.hwnd, 0)
                win32gui.DestroyMenu(self.hmenu)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1996")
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
        suite = getattr(self, "_suite_mode", False)

        # 文件(&F)
        fm = pop()
        item(fm, MID["file_add"], "添加文件(&A)…\tCtrl+O")
        item(fm, MID["file_folder"], "添加文件夹(&D)…")
        item(fm, MID["file_paste"], "粘贴文件路径(&V)\tCtrl+V")
        item(fm, MID["set_openout"], "打开保存文件夹(&E)…\tCtrl+Shift+O")
        sep(fm)
        if getattr(self, "_suite_mode", False):
            # 3.0 合并版：转换界面上的阅读器入口，符合「两个界面互相给入口」。
            item(fm, MID["suite_reader"], "返回阅读器主界面(&R)…")
            item(fm, MID["file_exit"], "退出应用(&X)\tAlt+F4")
        else:
            item(fm, MID["file_exit"], "退出(&X)\tAlt+F4")
        submenu(m, fm, "文件(&F)")

        # 转换(&C)
        cm = pop()
        item(cm, MID["conv_files"], "逐个文件转换(&F)\tCtrl+1",
             checked=self._radio_checked(ID["mode_files"]) if hasattr(self, "hwnds") and ID["mode_files"] in self.hwnds else False)
        item(cm, MID["conv_merge"], "合并为一个文件后转换(&M)\tCtrl+3",
             checked=self._radio_checked(ID["mode_merge"]) if hasattr(self, "hwnds") and ID["mode_merge"] in self.hwnds else False)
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
        item(tm, MID["task_clear"], "清空列表(&L)", grayed=not has)
        item(tm, MID["task_up"], "选中项上移(&U)\tAlt+向上",
             grayed=not has or running)
        item(tm, MID["task_down"], "选中项下移(&N)\tAlt+向下",
             grayed=not has or running)
        item(tm, MID["task_proof"], "校对选中图片/PDF识别文字(&P)…",
             grayed=not has or running)
        if not suite:
            # 3.0 合并版：统一手机入口已在主界面（文件 F9 / 视图 F8），
            # 转换界面不再重复放一个入口；网关与手机功能完全不受影响。
            item(tm, MID["tool_phone_connect"], "连接手机(&P)…", grayed=running)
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
        item(sm, MID["set_outdir"], "选择保存文件夹(&D)…")
        item(sm, MID["set_openout"], "打开保存文件夹(&E)…")
        item(sm, MID["set_perf"], "性能档(&P)…")
        item(sm, MID["set_speech"], "语音播报(&V)",
             checked=self.manager.settings.get("speech", True))
        if not suite:
            # 3.0 合并版：自动检查更新统一由主界面「设置 → 选项 → 常规」控制，
            # 转换界面的自动检查在 _suite_mode 下不执行；这里不再显示重复且失效的开关。
            item(sm, MID["set_autoupdate"], "启动时自动检查更新(&U)",
                 checked=self.manager.settings.get("auto_check_update", False))
        sep(sm)
        dfmt = pop()
        for i, label in enumerate(FORMAT_ITEMS):
            item(dfmt, MID["set_fmt_base"] + i,
                 "&%d 默认设为 %s" % (i + 1, label))
        submenu(sm, dfmt, "默认输出格式(&F)")
        submenu(m, sm, "设置(&S)")

        # 帮助(&H)
        # 3.0 合并版：与主界面重复的全局功能入口一律只留在主界面 Alt 菜单
        # （帮助文档、功能介绍与开源声明、关于、检查更新、项目主页、打赏作者）。
        # 删掉本界面这几项不影响任何本质功能：打开的是同一个帮助文档/介绍文件、
        # 同一个 APP_ID=suite 的更新对话框、同一个打赏窗口、同一个项目主页；
        # 仅保留转换界面专属的「快捷键说明」，其内容与主界面那份不同。
        hm = pop()
        if suite:
            item(hm, MID["help_keys"], "快捷键说明(&K)")
        else:
            item(hm, MID["help_doc"], "帮助文档(&D)…\tF1")
            item(hm, MID["help_keys"], "快捷键说明(&K)")
            item(hm, MID["help_intro"], "功能介绍与开源声明(&I)…")
            item(hm, MID["help_about"], "关于(&A)…")
            sep(hm)
            item(hm, MID["help_update"], "检查更新(&U)…")
            item(hm, MID["help_home"], "项目主页与下载(&G)…")
            sep(hm)
            item(hm, MID["help_donate"], "打赏作者(&T)…（自愿赞赏 · 微信 / 支付宝收款码）")
        submenu(m, hm, "帮助(&H)")

        win32gui.SetMenu(self.hwnd, m)
        win32gui.DrawMenuBar(self.hwnd)
        self.hmenu = m

    # ---------------- 窗口过程 ----------------
    def wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            # 3.0 合并版：转换界面是应用内的一个窗口，关闭只回主界面，
            # 不销毁窗口、不 PostQuitMessage（否则整个应用会退出）。
            if msg == win32con.WM_CLOSE and getattr(self, "_suite_mode", False):
                self._suite_hide()
                return 0
            if msg == tray.WM_TRAY:
                return self.tray.handle(wparam, lparam)
            if msg == tray.WM_TRAY_RESTORE:
                # 桌面快捷方式 / 第二个实例：恢复已隐藏窗口，不新开实例
                self.tray.restore()
                return 0
            if msg in (WM_CTLCOLORSTATIC_MSG, WM_CTLCOLORBTN_MSG,
                       WM_CTLCOLOREDIT_MSG, WM_CTLCOLORLISTBOX_MSG):
                # 高对比度下不接管配色，交还系统；否则统一白底深字，
                # 禁用控件用灰字，保留「不可用」的视觉提示。
                if self._hc or not self._br_bg:
                    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
                ctl = lparam
                if not ctl:
                    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
                try:
                    gdi = ctypes.windll.gdi32
                    if win32gui.GetDlgCtrlID(ctl) == ID["tabbar"]:
                        gdi.SetBkColor(wparam, ACCENT)
                        gdi.SetTextColor(wparam, ACCENT)
                        return self._br_accent
                    white = (msg in (WM_CTLCOLOREDIT_MSG, WM_CTLCOLORLISTBOX_MSG)
                             or win32gui.GetDlgCtrlID(ctl) == ID["status"])
                    brush = self._br_white if white else self._br_bg
                    gdi.SetBkColor(wparam, self._win_color if white else self._bg_color)
                    gdi.SetTextColor(
                        wparam, UI_TEXT if u32.IsWindowEnabled(ctl) else UI_TEXT_OFF)
                    return brush
                except Exception:
                    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
            if msg == win32con.WM_ACTIVATE:
                # Alt+Tab / 任务栏切回时，原生对话框管理器不会自动把焦点还给
                # 切走前所在的控件（实测焦点落到窗口本身，读屏读不到控件）。
                # 用延时消息恢复 _check_focus 定时记录的焦点控件；激活期间立刻
                # SetFocus 会被系统后续激活流程覆盖，故 PostMessage 延后一拍。
                active = win32api.LOWORD(wparam)
                # 只在键盘激活(Alt+Tab/WA_ACTIVE)时恢复；鼠标点击激活
                # (WA_CLICKACTIVE)时系统会把焦点交给被点控件，程序不干预，
                # 避免延迟恢复覆盖用户刚点的控件。
                if active == win32con.WA_ACTIVE:
                    cid = getattr(self, "_focus_cid", 0)
                    if cid and cid in self.hwnds:
                        h = self.hwnds[cid]
                        if (win32gui.IsWindow(h) and win32gui.IsWindowEnabled(h)
                                and win32gui.IsWindowVisible(h)):
                            win32gui.PostMessage(hwnd, WM_RESTORE_FOCUS, cid, 0)
                return 0
            if msg == WM_RESTORE_FOCUS:
                cid = wparam
                h = self.hwnds.get(cid)
                if (h and win32gui.IsWindow(h) and win32gui.IsWindowEnabled(h)
                        and win32gui.IsWindowVisible(h)):
                    self._focus(cid)
                return 0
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
                    if int(nh.code) == (NM_CUSTOMDRAW & 0xFFFFFFFF):
                        return self._tab_custom_draw(lparam)
                    if int(nh.code) == (TCN_SELCHANGE & 0xFFFFFFFF):
                        cur = u32.SendMessageW(self.hwnds[ID["tab"]],
                                               TCM_GETCURSEL, 0, 0)
                        # 标签由左右键或鼠标选中：保持焦点在选项卡本身，
                        # 不把焦点塞进编辑框，否则左右键会变成文本光标移动。
                        self._apply_page(cur, keep_tab_focus=True)
                        self.set_status("当前选项卡：" + PAGE_NAMES[cur])
                        return 0
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:2223")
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
            if msg == WM_APP_LAN_FILES:
                self._on_lan_files()
                return 0
            if msg == win32con.WM_SETTINGCHANGE:
                # 系统高对比度 / 字体缩放等设置变化：交由系统颜色与字体响应
                notify_a11y(hwnd, EVENT_OBJECT_STATECHANGE)
                return 0
            if msg == WM_VSCROLL_MSG:
                # 滚动条、滚轮、键盘翻页都走这里；只滚画面，不动控件属性
                code = wparam & 0xFFFF
                cr = win32gui.GetClientRect(self.hwnd)
                view_h = (cr[3] - cr[1]) - (self._menuh + self._yoff)
                step = self._s(48)
                pos = self._scroll_y
                if code == SB_LINEUP_:
                    pos -= step
                elif code == SB_LINEDOWN_:
                    pos += step
                elif code == SB_PAGEUP_:
                    pos -= view_h
                elif code == SB_PAGEDOWN_:
                    pos += view_h
                elif code == SB_TOP_:
                    pos = 0
                elif code == SB_BOTTOM_:
                    pos = self._content_h
                elif code in (SB_THUMBTRACK_, SB_THUMBPOSITION_):
                    si = SCROLLINFO()
                    si.cbSize = ctypes.sizeof(si)
                    si.fMask = SIF_TRACKPOS
                    u32.GetScrollInfo(self.hwnd, SB_VERT, ctypes.byref(si))
                    pos = si.nTrackPos
                self._scroll_to(pos)
                return 0
            if msg == WM_MOUSEWHEEL_MSG:
                delta = ctypes.c_short(wparam >> 16).value
                self._scroll_to(self._scroll_y - delta // 120 * self._s(60))
                return 0
            if msg == win32con.WM_SIZE:
                self._on_resize()
                return 0
            if msg == win32con.WM_GETMINMAXINFO:
                # 最小尺寸：再小就把列表、按钮挤在一起，限制一个可用下限
                try:
                    mmi = ctypes.cast(lparam, ctypes.POINTER(
                        ctypes.c_long * 5)).contents
                    wa = self._work_area()
                    mw, mh = self._s(820), self._s(600)
                    if wa:      # 屏幕本身比最小尺寸还小时，不能把窗口定得比屏幕大
                        mw = min(mw, wa[2])
                        mh = min(mh, wa[3])
                    mmi[3] = mw                    # ptMinTrackSize.x
                    mmi[4] = mh                    # ptMinTrackSize.y
                    return 0
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:2304")
            if msg == WM_DPICHANGED:
                # 拖到另一块不同缩放比例的显示器：按系统建议的矩形重建布局
                try:
                    self._dpi_scale = (wparam & 0xFFFF) / 96.0
                    self._yoff = self._s(8)
                    r = ctypes.cast(lparam, ctypes.POINTER(RECT)).contents
                    win32gui.SetWindowPos(
                        hwnd, 0, r.l, r.t, r.r - r.l, r.b - r.t,
                        win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
                    self._build_fonts()
                    self._apply_font_all_reflow()
                except Exception:
                    self._crash_log(traceback.format_exc())
                return 0
            if msg == win32con.WM_DESTROY:
                # 保存队列等清理异常也不能挡住 WM_QUIT，否则进程残留后台
                try:
                    u32.KillTimer(hwnd, 1)
                    u32.KillTimer(hwnd, 2)
                    self.tray.remove()   # 真退出时移除托盘图标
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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2342")

    def _on_close(self):
        if self.executor.running:
            # 关闭程序只中断当前任务；未开始任务保留，下次启动继续恢复。
            self.executor.shutdown()
        with self.manager.lock:
            for t in self.manager.tasks:
                if t.status == "running":
                    t.status = "pending"
        # 关窗时把合并参数（含用户改过的输出文件名）与窗口大小一并落盘
        try:
            self.manager.settings["window_rect"] = list(
                win32gui.GetWindowRect(self.hwnd))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2357")
        self._save_merge_settings()
        self.manager.save()
        # 真退出才停止手机局域网服务；隐藏窗口/托盘时服务常驻、随时可连。
        # 网关接入管理器统一停止常驻服务 + 注销注册 + 停网关。
        binding = getattr(self, "_gw_binding", None)
        if binding:
            try:
                binding.stop()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:2367")
        for _d in (getattr(self, "_lan_dlg", None),
                   getattr(self, "_convert_dlg", None)):
            try:
                if _d is not None and getattr(_d, "svc", None) and not getattr(_d, "_external_svc", False):
                    _d.svc.stop()
            except Exception:
                pass
        self.speech.shutdown()

    # ---------------- 控件命令 ----------------
    def _on_command(self, cid, code, lparam):
        I = ID
        # Tab/Shift+Tab 导航期间，IsDialogMessageW 会把焦点落到单选组首，
        # BS_AUTORADIOBUTTON 随即自动勾选组首并发出 BN_CLICKED。这不是用户
        # 主动选择，直接忽略，交给 _restore_after_tab 在导航结束后恢复勾选
        # 与焦点，避免把的方向键选好的「合并」覆盖成「单文件」。
        if (getattr(self, "_tab_nav_active", False)
                and cid in getattr(self, "_radio_cids", ())):
            return
        # 托盘右键的转换控制：命令号在 tray 模块定义，转发到与界面按钮
        # 完全相同的方法，保证两条路径的状态提示与日志一致。
        if cid in (tray.TRAY_CMD_PAUSE, tray.TRAY_CMD_RESUME,
                   tray.TRAY_CMD_STOP, tray.TRAY_CMD_CANCEL):
            ({tray.TRAY_CMD_PAUSE: self.pause_queue,
              tray.TRAY_CMD_RESUME: self.resume_queue,
              tray.TRAY_CMD_STOP: self.stop_queue,
              tray.TRAY_CMD_CANCEL: self.cancel_pending}[cid])()
            return
        if cid == tray.TRAY_CMD_SHUTDOWN_AFTER:
            self._toggle_shutdown_after()
            return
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
            I["openout"]: lambda: self.open_out_dir(),
            I["clearlog"]: lambda: set_text(self.hwnds[I["log"]], ""),
            I["up"]: lambda: self.move_selected(-1),
            I["down"]: lambda: self.move_selected(1),
            I["proofread"]: lambda: self.proofread_selected(),
            I["phone_connect"]: lambda: self.open_phone_connect(),
            I["mode_files"]: lambda: self.choose_mode("files"),
            I["mode_merge"]: lambda: self.choose_mode("merge"),
            I["split_rule"]: lambda: self._on_split_changed("rule"),
            I["split_file"]: lambda: self._on_split_changed("file"),
            I["cover_none"]: lambda: self._on_cover_changed("none"),
            I["cover_image"]: lambda: self._on_cover_changed("image"),
            I["cover_first"]: lambda: self._on_cover_changed("first"),
            I["pickcover"]: lambda: self.pick_cover(),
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
            # 创建期也会同步派发 EN_CHANGE，此时 self.hwnds 尚未登记该控件；
            # 程序自己写文本（创建控件、恢复设置）时一律不算用户设置。
            if getattr(self, "_out_setting", False):
                return
            h = lparam or self.hwnds.get(I["out"])
            if h:
                self.manager.set_out_dir(get_text(h), user=True)
            return
        if cid == I["merge_name"] and code == win32con.EN_CHANGE:
            h = lparam or self.hwnds.get(I["merge_name"])
            if h:
                self._on_name_changed(h)
            return
        if cid == I["fmt"] and code == win32con.CBN_SELCHANGE:
            # 下拉是输出格式的唯一入口：切换后自动应用到整条队列，
            # 无需单独的「应用」按钮。
            self.apply_format_all()
            # 输出 TXT 时章节划分与封面没有意义，按需求整组置灰并说明原因
            self._sync_merge_controls()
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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2477")

    def _focus(self, cid):
        h = self.hwnds.get(cid)
        if h and win32gui.IsWindowEnabled(h) and win32gui.IsWindowVisible(h):
            try:
                win32gui.SetFocus(h)
                self._focus_cid = cid
                # 焦点落在被滚出视野的控件上时自动滚回来
                self._ensure_focus_visible()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:2488")

    def _restore_after_tab(self):
        """Tab 导航结束后恢复单选勾选与焦点。

        原生对话框管理器在 Tab 回到单选组时把焦点落到「组首」(带 WS_TABSTOP
        的那一项)，BS_AUTORADIOBUTTON 一获得焦点就自我勾选，于是用户用左右
        光标选好的「合并为一个文件后转换」被顶回「逐个文件转换」。
        BN_CLICKED 已在 _on_command 里按 _tab_nav_active 拦下（不改设置、不
        刷新列表），这里再把勾选状态原样恢复，并把焦点送回真正选中的那项，
        这样读屏播报的选中项与视觉一致，来回切也不改变已选模式。
        """
        try:
            for cid, was in self._tab_radio_before.items():
                h = self.hwnds.get(cid)
                if h and win32gui.SendMessage(h, BM_GETCHECK, 0, 0) != was:
                    win32gui.SendMessage(h, BM_SETCHECK, 1 if was else 0, 0)
                    notify_a11y(h, EVENT_OBJECT_STATECHANGE)
            # 焦点若落在单选组内但不是当前选中项，移到真正选中的那一项。
            f = win32gui.GetFocus()
            fid = win32gui.GetDlgCtrlID(f) if f else 0
            if fid in self._radio_cids:
                checked = next((c for c, on in self._tab_radio_before.items()
                                if on and c in self._radio_cids), 0)
                if checked and checked != fid:
                    self._focus(checked)
        except Exception:
            self._crash_log("[radio] Tab 恢复失败：" + traceback.format_exc())
        finally:
            self._tab_nav_active = False
            self._tab_radio_before = {}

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
            self.announce(text)
        else:
            notify_a11y(self.hwnds[ID["status"]], EVENT_OBJECT_NAMECHANGE)

    def announce(self, text, builtin=True):
        """主动播报一句话：保证「说一次」，且只走一条通道，不会重复朗读。

        以前只发 UIA 通知事件，读屏是否朗读完全看它自己的实现与设置，实测有
        环境被静默丢弃——按 Delete 删掉任务后听不到任何反馈，用户以为没生效。
        现在的顺序：
          1. NVDA 在跑 → 官方控制器接口显式请求朗读，返回值即确认；
          2. 没有 NVDA → 内置语音（用户关了语音播报就跳过）；
          3. 两者都没出声（非 NVDA 读屏把语音关掉的情况）→ UIA 通知兜底。
        builtin=False 用于调用方已经自己调过 speech.say 的场合，只走读屏通道。
        """
        if not text:
            return
        try:
            if speech.nvda_say(text):
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2575")
        sp = getattr(self, "speech", None)
        if builtin and sp is not None:
            try:
                if sp.say(text):
                    return
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:2582")
        self.uia_notify(text, msaa=False)

    def log_msg(self, msg):
        """追加一行日志。

        焦点在日志里、且用户已经把光标挪到别处看旧内容时，追加完要把选区
        原样放回去，不能每来一行就把光标拽到末尾（读屏会一直念末尾，用户
        以为被编辑框锁住了）。只有光标本来就在末尾才自动滚到最新一行。
        """
        h = self.hwnds[ID["log"]]
        try:
            n = win32gui.SendMessage(h, win32con.WM_GETTEXTLENGTH, 0, 0)
            keep = None
            if win32gui.GetFocus() == h:
                r = int(win32gui.SendMessage(h, EM_GETSEL, 0, 0))
                s0, s1 = r & 0xFFFF, (r >> 16) & 0xFFFF
                if s0 < n or s1 < n:
                    keep = (s0, s1)
            win32gui.SendMessage(h, win32con.EM_SETSEL, n, n)
            win32gui.SendMessage(h, win32con.EM_REPLACESEL, 1, str(msg) + "\r\n")
            if keep:
                win32gui.SendMessage(h, win32con.EM_SETSEL, keep[0], keep[1])
            else:
                win32gui.SendMessage(h, win32con.EM_SCROLLCARET, 0, 0)
            notify_a11y(h, EVENT_OBJECT_VALUECHANGE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2609")

    # ---------------- 任务列表 ----------------
    def _subclass_queue(self, hwnd):
        """接管列表的鼠标消息，实现拖拽排序（按钮上移下移仍是主路径）。"""
        self._lb_oldproc = 0
        self._drag_from = None
        self._drag_to = None
        self._drag_active = False
        self._drag_down = False
        self._drag_x0 = self._drag_y0 = 0
        self._lb_proc = WNDPROCTYPE(self._lb_proc_impl)
        try:
            old = u32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC,
                                        ctypes.cast(self._lb_proc, ctypes.c_void_p))
            self._lb_oldproc = int(old or 0)
        except Exception:
            self._lb_oldproc = 0
        if not self._lb_oldproc:
            # 极端情况下取不到原过程就直接放弃拖拽，按钮上移下移仍可用
            self._lb_proc = None

    @staticmethod
    def _pt_from_lparam(lp):
        v = int(lp)
        return (v & 0xFFFF, (v >> 16) & 0xFFFF)

    def _item_from_point(self, lp):
        """把客户区坐标换算成列表项序号；落在空白处取最后一项。"""
        h = self.hwnds.get(ID["queue"])
        if not h:
            return -1
        n = int(win32gui.SendMessage(h, LB_GETCOUNT, 0, 0))
        if n <= 0:
            return -1
        res = int(u32.SendMessageW(h, LB_ITEMFROMPOINT, 0, lp))
        idx, outside = res & 0xFFFF, (res >> 16) & 0xFFFF
        if outside or idx >= n:
            return n - 1
        return idx

    def _lb_proc_impl(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_LBUTTONDOWN:
                self._drag_x0, self._drag_y0 = self._pt_from_lparam(lp)
                self._drag_down = True
                self._drag_from = self._item_from_point(lp)
                self._drag_to = self._drag_from
                self._drag_active = False
            elif msg == WM_MOUSEMOVE:
                if (self._drag_from is not None
                        and (self._drag_down
                             or (win32api.GetKeyState(0x01) & 0x8000))):
                    x, y = self._pt_from_lparam(lp)
                    if not self._drag_active:
                        # 真正移动一段距离才进入拖拽，普通单击不受影响
                        if abs(x - self._drag_x0) + abs(y - self._drag_y0) < 8:
                            return u32.CallWindowProcW(self._lb_oldproc, hwnd,
                                                       msg, wp, lp)
                        self._drag_active = True
                    tgt = self._item_from_point(lp)
                    if tgt >= 0 and tgt != self._drag_to:
                        self._drag_to = tgt
                        set_text(self.hwnds[ID["status"]],
                                 "正在拖动：第 %d 项 → 第 %d 项的位置，松开鼠标即生效。"
                                 % (self._drag_from + 1, tgt + 1))
                    # 吞掉移动消息，避免原生列表跟着做框选，读屏被刷屏
                    return 0
            elif msg == WM_LBUTTONUP:
                if self._drag_active and self._drag_from is not None:
                    f = self._drag_from
                    tgt = self._item_from_point(lp)
                    self._drag_active = False
                    self._drag_down = False
                    self._drag_from = None
                    self._move_one(f, tgt)
                    return 0
                self._drag_from = None
                self._drag_active = False
                self._drag_down = False
        except Exception:
            self._crash_log("[drag] " + traceback.format_exc())
        if self._lb_oldproc:
            return u32.CallWindowProcW(self._lb_oldproc, hwnd, msg, wp, lp)
        return 0

    def _move_one(self, from_idx, to_idx):
        """拖拽落点：把 from_idx 移到 to_idx 处并同步序号。"""
        if from_idx < 0 or to_idx < 0 or from_idx == to_idx:
            self._refresh_status_idle()
            return
        if self.manager.move(from_idx, to_idx):
            self.refresh_list()
            self._select_only(to_idx)
            text = ("已把第 %d 项拖到第 %d 位，共 %d 个。"
                    % (from_idx + 1, to_idx + 1, self.manager.count()))
            self.set_status(text, announce=True)
            self.log_msg("[顺序] " + text)
        else:
            self.set_status("顺序无法调整：正在执行或位置未变。",
                            announce=True)

    def _restore_drag_display(self):
        """拖拽结束后把状态栏恢复成队列概况，别停在一句拖拽提示上。"""
        try:
            self._refresh_status_idle()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2716")

    def _refresh_status_idle(self):
        n = self.manager.count()
        if self.executor.running:
            return
        self.set_status("共 %d 个文件。输出方式：%s。" % (
            n, "合并为一个文件" if self._merge_checked() else "逐个文件转换"))

    # ---------------- 时长统计 ----------------
    def _begin_timing(self):
        """队列开跑：重置整队与当前任务的计时基准。"""
        now = time.time()
        self._run_started_at = now
        self._task_started_at = now
        self._last_ratio = 0.0
        self._last_elapsed = None
        self._last_remaining = None
        self._last_timing_text = ""
        self._last_timing_at = 0.0

    def _queue_counts(self):
        st = self.manager.stats()
        done = (st.get("done", 0) + st.get("failed", 0)
                + st.get("skipped", 0) + st.get("cancelled", 0))
        left = st.get("pending", 0) + st.get("encrypted", 0)
        return done, left

    def _task_timing(self, ratio, stats):
        """当前任务的 (已用秒, 预计总时长秒, 剩余秒)。

        stats 由转换函数给出，最准；TXT 直转等没有 stats 的路径按
        「已用 ÷ 进度」线性估算。进度太小时返回 None，避免刚开始就
        显示一个夸张的天文数字。
        """
        if stats and stats.get("elapsed") is not None:
            el = float(stats["elapsed"])
            tot = stats.get("total")
            rem = stats.get("remaining")
            return (el, float(tot) if tot is not None else None,
                    float(rem) if rem is not None else None)
        start = self._task_started_at or 0.0
        if not start:
            return (None, None, None)
        el = max(0.0, time.time() - start)
        if ratio > 0.05:
            tot = el / ratio
            return (el, tot, max(0.0, tot - el))
        return (el, None, None)

    def _set_detail(self, text):
        """更新「任务详情」并让 MSAA/UIA 的 AccName 同步成这段文字。

        只改窗口文字是不够的：这个控件注册过固定 AccName「任务详情」，
        读屏对象浏览读到的会一直是那四个字，看不到时长。这里把 AccName
        一起改成最新内容，争渡小键盘 4/6、NVDA 对象浏览、宝益控件浏览
        都能读到「总时长 / 已用 / 剩余」的实时值。
        """
        h = self.hwnds[ID["detail"]]
        set_text(h, text)
        try:
            a11y.annotate(h, name=text,
                          help_text="任务详情：总页数、总时长、已用时间与剩余时间。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2780")
        notify_a11y(h, EVENT_OBJECT_NAMECHANGE)

    def _refresh_timing(self, ratio=None, stats=None):
        """刷新「总时长｜已用｜剩余」，任务页与托盘共用同一份结果。

        150ms 轮询也会调这里：Calibre 的百分比回调可能几秒才来一次，
        不轮询的话时间会停住，用户会以为卡死。文本最多每秒更新一次，
        读屏对象浏览随时能读到新值，又不会被逐帧刷新刷屏。
        """
        if not self.executor.running:
            return
        if ratio is None:
            ratio = self._last_ratio
        self._last_ratio = max(0.0, min(1.0, float(ratio or 0)))
        el, tot, rem = self._task_timing(self._last_ratio, stats)
        self._last_elapsed, self._last_remaining = el, rem
        if el is None:
            return
        pages = (stats or {}).get("pages_total") or "--"
        if tot is not None:
            text = "总计 %s 页｜总时长 %s｜已用 %s｜剩余 %s" % (
                pages, core.fmt_duration(tot), core.fmt_duration(el),
                core.fmt_duration(rem))
        else:
            text = "总计 %s 页｜已用 %s｜剩余 --:--" % (
                pages, core.fmt_duration(el))
        now = time.monotonic()
        if (text != self._last_timing_text
                and now - self._last_timing_at >= 0.9):
            self._last_timing_text = text
            self._last_timing_at = now
            self._set_detail(text)

    def _select_only(self, idx):
        h = self.hwnds[ID["queue"]]
        n = int(win32gui.SendMessage(h, LB_GETCOUNT, 0, 0))
        win32gui.SendMessage(h, LB_SETSEL, 0, -1)
        if 0 <= idx < n:
            win32gui.SendMessage(h, LB_SETSEL, 1, idx)
            win32gui.SendMessage(h, LB_SETCARETINDEX, idx, 0)

    def _announce_order(self, idx, text):
        self.set_status(text + "共 %d 个。" % self.manager.count(),
                        announce=True)
        self.log_msg("[顺序] " + text)

    def move_selected(self, delta):
        """上移 / 下移按钮：多选时整块移动，序号随之更新。"""
        idxs = self._selected_indices()
        if not idxs:
            self.set_status("未选择任务。", announce=True)
            return
        new = self.manager.move_many(idxs, delta)
        if new == idxs:
            self.set_status("已经到%s，无法继续移动。" % ("最前" if delta < 0 else "最后"),
                            announce=True)
            return
        self.refresh_list()
        h = self.hwnds[ID["queue"]]
        win32gui.SendMessage(h, LB_SETSEL, 0, -1)
        for i in new:
            win32gui.SendMessage(h, LB_SETSEL, 1, i)
        word = "上移" if delta < 0 else "下移"
        self._announce_order(new[0], "已%s %d 项，现在位于第 %d 到第 %d 位。"
                             % (word, len(new), new[0] + 1, new[-1] + 1)
                             if len(new) > 1 else
                             "已%s，现为第 %d 位。" % (word, new[0] + 1))

    def refresh_list(self):
        h = self.hwnds[ID["queue"]]
        win32gui.SendMessage(h, LB_RESETCONTENT, 0, 0)
        merge_mode = self._merge_checked()
        for i, t in enumerate(self.manager.snapshot()):
            note = ""
            # 合并只接受 TXT 与图片：其他格式在行内直接标注，用户不用试了才知道
            if merge_mode and not merge.is_mergeable(t.source):
                note = "  （不参与合并）"
            win32gui.SendMessage(h, LB_ADDSTRING, 0, t.label(i + 1, note))
        # 只发一次事件：以前同时发 VALUECHANGE 与 NAMECHANGE，读屏会
        # 把刷新后的列表重复朗读两遍。
        notify_a11y(h, EVENT_OBJECT_VALUECHANGE)
        # 列表空/非空是读屏用户必须能感知的状态：把「空」写进列表控件名称，
        # Tab 到列表或对象浏览时读屏会念出「任务列表为空」，相当于资源管理器
        # 空文件夹的提示。仅在状态翻转时改，避免每次刷新都重复朗读。
        empty = self.manager.count() == 0
        if self._queue_empty is not empty:
            self._queue_empty = empty
            self.set_acc(ID["queue"],
                         name="任务列表为空，请按 Ctrl+V 粘贴路径或点添加文件"
                         if empty else "任务列表")
            notify_a11y(h, EVENT_OBJECT_NAMECHANGE)
        self._auto_fill_merge_name()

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
        # 程序自己挪光标（删除后落到下一项）时不念「已选中」，
        # 否则读屏会先念一遍条目、再念删除结果，两句话抢着说。
        if getattr(self, "_quiet_sel", False):
            return
        h = self.hwnds[ID["queue"]]
        sel = win32gui.SendMessage(h, LB_GETCURSEL, 0, 0)
        if sel < 0:
            return
        # 只报「当前光标这项」的状态，不报其它选中项：
        #   按住 Shift 连选时，系统会把连选经过的每项都标成选中，
        #   于是光标每挪一项就念一次「已选中」——006.txt 已选中、007.txt 已选中……
        #   松开 Shift 后，光标挪到未选中的项时 LB_GETSEL 返回假，直接安静，
        #   不念「未选择」，用户听得到自己选到了哪、又退出了选区。
        n = win32gui.SendMessage(h, LB_GETTEXTLEN, sel, 0)
        buf = ctypes.create_unicode_buffer(n + 1)
        win32gui.SendMessage(h, LB_GETTEXT, sel, buf)
        name = buf.value
        selcount = win32gui.SendMessage(h, LB_GETSELCOUNT, 0, 0)
        if not win32gui.SendMessage(h, LB_GETSEL, sel, 0):
            # 光标这项不在选区里：不提示，交给读屏按普通列表项朗读
            return
        set_text(self.hwnds[ID["status"]],
                 "已选中：%s。共 %d 项" % (name, selcount))
        # 念「文件名 已选中」，不再把其它选中项逐个念一遍（太长、冗余）
        if selcount > 1:
            self.announce("%s 已选中。共选中 %d 项。" % (name, selcount))
        else:
            self.announce("%s 已选中。" % name)

    def _enable(self, cid, on):
        """按条件置灰/恢复控件，并把状态变化通知读屏（读屏会读「不可用」）。"""
        h = self.hwnds.get(cid)
        if not h:
            return
        try:
            if bool(win32gui.IsWindowEnabled(h)) != bool(on):
                win32gui.EnableWindow(h, 1 if on else 0)
                notify_a11y(h, EVENT_OBJECT_STATECHANGE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2928")

    def _merge_checked(self):
        return self._radio_checked(ID["mode_merge"])

    def _radio_enabled(self, cid):
        """当前模式是否可用：被置灰（单本模式下的「按文件分章」）或隐藏时
        不能当作真实选择，否则残留的选中态会让 _split_mode 误判成按文件分章，
        TXT→EPUB 就会切错章节规则。"""
        h = self.hwnds.get(cid)
        if not h:
            return False
        try:
            return bool(win32gui.IsWindowEnabled(h)) and bool(win32gui.IsWindowVisible(h))
        except Exception:
            return True

    def _split_mode(self):
        # 只在可用且可见的选项上判断：单本模式「按文件分章」被置灰，
        # 残留的 checked 不能让它成为真实选择，必须回退到按内置规则。
        if self._radio_enabled(ID["split_file"]) and self._radio_checked(ID["split_file"]):
            return merge.SPLIT_FILE
        return merge.SPLIT_RULE

    def _cover_mode(self):
        if self._radio_checked(ID["cover_image"]):
            return merge.COVER_IMAGE
        if self._radio_checked(ID["cover_first"]):
            return merge.COVER_FIRST
        return merge.COVER_NONE

    def _sync_controls(self):
        has = self.manager.count() > 0
        # 线程已经结束却还标着「正在转换」时按已结束算：否则列表、添加、
        # 格式全被置灰，进度停在 100% 又什么都点不了（用户反馈的就是这个）。
        running = self.executor.running and not self.executor.is_stuck()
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

        # 转换中禁止改动列表与参数：这些控件一并置灰，避免中途改顺序
        # 或改书名，导致输出与界面显示不一致。
        editable = not running
        for cid in (ID["queue"], ID["up"], ID["down"], ID["add_files"],
                    ID["add_folder"], ID["remove"], ID["clear"],                     ID["proofread"],
                    ID["phone_connect"],
                    ID["mode_files"], ID["mode_merge"], ID["out"],
                    ID["pickout"], ID["fmt"]):
            self._enable(cid, editable)

        # 合并至少要有两个可合并的 TXT 或图片：不足时置灰并切回逐个转换
        ready = self.manager.mergeable_count()
        can_merge = ready >= 2
        self._enable(ID["mode_merge"], can_merge and editable)
        if not can_merge and self._merge_checked():
            self._set_radio(ID["mode_files"], True)
            self._set_radio(ID["mode_merge"], False)
            self.set_status("可合并的 TXT 或图片不足两个，已切回逐个文件转换。",
                            announce=True)

        merge_on = self._merge_checked()
        set_text(self.hwnds[ID["go"]], "开始合并" if merge_on else "开始转换")
        self._sync_merge_controls()
        # 菜单项的灰化状态与按钮行同步，避免菜单可执行但界面按钮不可执行。
        if not getattr(self, "_menu_active", False):
            self._refresh_menus()
        # 托盘右键菜单的「暂停/继续」文案与灰显跟着运行状态实时切换
        t = getattr(self, "tray", None)
        if t is not None:
            try:
                t.set_state(running, self.executor.paused)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:3026")

    def _record_shift_rows(self):
        """登记「整行上移」涉及的控件。位置由 _reflow 统一按设计坐标算。"""
        self._shift_ids = {
            ID["name_lab"], ID["merge_name"], ID["name_hint"], ID["tip"],
            ID["fmt_lab"], ID["fmt"], ID["out_lab"], ID["out"],
            ID["pickout"], ID["openout"], ID["go"], ID["pause"], ID["resume"],
            ID["stop"], ID["cancel"], ID["retry"],
            ID["progress"], ID["pct"], ID["detail"], ID["status"]}
        # 能拉伸的控件与右对齐、底部吸附：窗口放大时内容跟着铺开，
        # 不再出现「控件挤在左上角、右下角一大片空白」的老式固定界面。
        self._grow_w = {ID["tab"], ID["queue"], ID["tip"], ID["out"],
                        ID["progress"], ID["detail"], ID["status"],
                        ID["log"]}
        self._grow_h = {ID["queue"], ID["log"]}
        self._list_h = (self._geom.get(ID["queue"]) or (0, 0, 0, 196))[3]
        self._right_x = {ID["pickout"], ID["openout"], ID["pct"]}
        # 列表以下的整段（按钮行、三组单选、书名作者、封面、格式、进度、状态）
        # 一起做「底部吸附」：窗口变矮时它们整体上移，只压缩上面的列表，
        # 顺序与间距保持不变。只把进度和状态吸附会出现进度跑到按钮上方。
        self._anchor_b = {cid for cid, (x, y, w, h) in self._geom.items()
                          if y >= 256 and cid not in (ID["log"],)}
        # 选项卡条与强调条固定在客户区顶部：窗口变矮出现滚动条后，标签条
        # 必须像标题栏一样定住。否则滚一下标签就跑到客户区外面，页面里的
        # 编辑框正好盖在原来的位置上——用鼠标点「标签」实际点进编辑框，
        # 用键盘切页时焦点还停在看不见的标签上，读屏用户会以为被编辑框锁死。
        self._pin_ids = {ID["tab"], ID["tabbar"]}

    def _image_only_list(self):
        """列表里是否全是图片（照片 / 扫描图）。

        图片本身只是一页画面，没有内嵌书名、作者，也没有「封面」这个
        概念；把封面图片、作者、书名这些填写项留给图片任务，用户填了也
        不会写进结果，反而会以为程序出错。这类入口整块隐藏，Tab 也切不到。
        """
        tasks = self.manager.snapshot()
        if not tasks:
            return False
        return all(Path(t.source).suffix.lower() in core.IMAGE_INPUT_EXTS
                   for t in tasks)

    def _layout_meta_visibility(self, txt=None, merge_on=None, fmt=None,
                                image_only=None):
        """按输出格式、输出方式与输入类型决定参数入口是否存在。

        TXT 没有作者、章节和封面，这些入口整块隐藏，Tab 也切不到；
        不支持封面的格式（PDF 图文重排 / PDF 原版式 / Word 样式模板）
        只隐藏封面组，书名作者与章节划分仍然可用——导出 PDF 或 Word
        时填书名照样有意义。列表全是图片时同样隐藏封面与书名作者：
        图片没有封面也没有元数据，但章节划分是输出排版规则，仍然保留。
        EPUB、AZW3、MOBI 等支持封面的格式切换回来后自动恢复。
        输出文件名只在合并模式有意义，逐个文件转换时隐藏。
        """
        if not getattr(self, "_shift_ids", None):
            return
        if txt is None:
            txt = (self._combo_key(ID["fmt"]) == "txt")
        if merge_on is None:
            merge_on = self._merge_checked()
        if fmt is None:
            fmt = self._combo_key(ID["fmt"])
        if image_only is None:
            image_only = self._image_only_list()
        # 封面组在「输出格式不支持封面」时整块隐藏：TXT 属于此列，
        # PDF 图文重排 / 原版式 / Word 样式模板的写出函数也没有封面参数，
        # 留着选项用户勾了也不生效，不如不给。
        no_cover = txt or image_only or (fmt not in COVERABLE_KEYS)
        hide = set()
        if txt:
            hide.update((ID["title_lab"], ID["title"],
                         ID["author_lab"], ID["author"],
                         ID["split_box"], ID["split_rule"], ID["split_file"]))
        if image_only:
            # 章节划分仍然可用（它决定输出怎么分章，与源文件有无元数据无关）
            hide.update((ID["title_lab"], ID["title"],
                         ID["author_lab"], ID["author"]))
        if no_cover:
            hide.update((ID["cover_box"], ID["cover_none"], ID["cover_image"],
                         ID["cover_first"], ID["coverpath_lab"],
                         ID["coverpath"], ID["pickcover"],
                         ID["coverprev"], ID["cover_hint"]))
        if not merge_on:
            # 单文件（逐个）转换：每个文件用各自源文件名作书名/输出名，
            # 不需要统一的「书名」「作者」框——填了也不会生效（convert 不读），
            # 留着只会显示上次合并的书名误导人。整块隐藏。
            hide.update((ID["title_lab"], ID["title"],
                         ID["author_lab"], ID["author"]))
            # 列表只有 1 个文件时保留「输出文件名」框：内容为该文件在列表里
            # 看到的文件名，用户可重命名（改后写进该任务的 out_name）；
            # 多个文件排队输出时各自用自己文件名，不需要统一文件名框。
            if self.manager.count() != 1:
                hide.update((ID["name_lab"], ID["merge_name"], ID["name_hint"]))
        if self._cur_page != 0:
            return
        hidden_hwnds = []
        for cid in (ID["title_lab"], ID["title"],
                    ID["author_lab"], ID["author"], ID["split_box"],
                    ID["split_rule"], ID["split_file"], ID["cover_box"],
                    ID["cover_none"], ID["cover_image"], ID["cover_first"],
                    ID["coverpath_lab"], ID["coverpath"], ID["pickcover"],
                    ID["coverprev"], ID["cover_hint"],
                    ID["name_lab"], ID["merge_name"], ID["name_hint"]):
            h = self.hwnds.get(cid)
            if not h:
                continue
            want = cid not in hide
            if bool(win32gui.IsWindowVisible(h)) != want:
                win32gui.ShowWindow(h, win32con.SW_SHOW if want else win32con.SW_HIDE)
            if not want:
                hidden_hwnds.append(h)
        # 焦点若停在刚隐藏的控件上，按 Tab 顺序前移到输出格式下拉。
        try:
            if win32gui.GetFocus() in hidden_hwnds:
                self._focus(ID["fmt"])
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3142")
        # 封面组整块不存在时，把下面的行整体上移，避免大片空白。
        # 不只 TXT：PDF 等不支持封面的格式同样要上移。
        shift = self.TXT_HIDE_SHIFT if no_cover else 0
        if getattr(self, "_row_shift", 0) != shift:
            self._row_shift = shift
            self._reflow()

    def _sync_merge_controls(self):
        """合并参数区的可用性与可见性：不支持的入口整块隐藏，不参与的置灰。

        书名、作者、章节规则（内置规则）与封面在单本转换时同样有意义：
        单本导 EPUB 也要能填作者、按内置规则分章、设封面，所以只要不是
        TXT 就可用，不绑在合并模式上。
        「按文件分章」只在合并时有意义（单本是按文件逐个转换，没有
        「每个文件成一章」的概念），单本时置灰。
        封面只在支持封面的输出格式（EPUB 及 Calibre 系列）下提供：TXT、
        PDF 图文重排 / 原版式 / Word 样式模板的写出函数没有封面参数，
        勾了也不生效，因此整组隐藏。
        合并输出文件名只在合并模式有意义，逐个文件转换时隐藏。
        """
        merge_on = self._merge_checked()
        running = self.executor.running
        fmt = self._combo_key(ID["fmt"])
        txt = (fmt == "txt")
        image_only = self._image_only_list()
        meta_on = (not txt) and not running
        # 图片没有书名/作者/封面元数据：这些框隐藏并置灰，避免残留值被写入
        meta_edit_on = meta_on and not image_only
        # 封面只在支持封面的输出格式（EPUB + Calibre 系列）且不是纯图片输入时提供
        cover_on = meta_edit_on and (fmt in COVERABLE_KEYS)
        split_file_on = meta_on and merge_on
        self._layout_meta_visibility(txt=txt, merge_on=merge_on, fmt=fmt,
                                    image_only=image_only)
        self._enable(ID["title"], meta_edit_on)
        self._enable(ID["author"], meta_edit_on)
        self._enable(ID["split_rule"], meta_on)
        self._enable(ID["split_file"], split_file_on)
        # 「按文件分章」被置灰时（单本模式）若残留选中态，自动切回「按内置
        # 规则」，否则界面显示与实际分章方式（_split_mode 只看可用项）不一致，
        # 用户看到选中了「按文件分章」但实际按内置规则分章。
        if (not split_file_on and self._radio_checked(ID["split_file"])
                and self._radio_enabled(ID["split_rule"])):
            self._set_radio(ID["split_file"], False)
            self._set_radio(ID["split_rule"], True)
        for cid in (ID["cover_none"], ID["cover_image"], ID["cover_first"]):
            self._enable(cid, cover_on)
        img = cover_on and self._radio_checked(ID["cover_image"])
        self._enable(ID["coverpath"], img)
        self._enable(ID["pickcover"], img)
        # 封面被整体隐藏（格式不支持）时，若残留选中「使用图片/首页」，
        # 自动切回「无封面」，否则 _cover_mode 会返回一个无效封面模式。
        if not cover_on and not self._radio_checked(ID["cover_none"]):
            self._set_radio(ID["cover_none"], True)
            self._set_radio(ID["cover_image"], False)
            self._set_radio(ID["cover_first"], False)
        # 输出文件名框：合并模式始终启用；单文件且列表只有 1 个文件时也启用
        # （用户可重命名该文件的输出名），多文件排队输出时隐藏且不用。
        name_on = (merge_on and not running) or (not merge_on and self.manager.count() == 1)
        self._enable(ID["merge_name"], name_on)

        ready = self.manager.mergeable_count()
        total = self.manager.count()
        skip = total - ready
        if not merge_on:
            tip = ("当前为逐个文件转换：每个文件输出一个结果，文件名沿用各自的原名；"
                   "要合并成一本书，请选「合并为一个文件后转换」。")
        elif total < 2:
            tip = "合并至少需要两个 TXT 或图片文件，当前不足，合并选项已置灰。"
        elif txt:
            tip = ("输出 TXT 没有书名、作者、章节和封面，这些入口已隐藏；"
                   "可合并 %d 个 TXT 或图片" % ready + ("，另有 %d 个不支持合并的文件会被跳过。" % skip
                                                 if skip else "。"))
        else:
            tip = ("可合并 %d 个 TXT 或图片" % ready
                   + ("，另有 %d 个不支持合并的文件会被跳过。" % skip if skip else "。")
                   + " 按列表当前顺序合并，图片逐张识别并即时写出，"
                     "可用拖拽或上移下移调整。")
        # 纯图片列表的说明在任何输出方式/格式下都追加，读屏用户切到提示
        # 行就能知道「为什么封面和作者不见了、格式却还能任选」。
        if image_only:
            tip += ("列表全是图片：图片本身没有封面、书名和作者，这些填写项已隐藏；"
                    "输出格式仍可任选全部格式，图片逐张识别并即时写出。")
        if get_text(self.hwnds[ID["tip"]]) != tip:
            set_text(self.hwnds[ID["tip"]], tip)
            notify_a11y(self.hwnds[ID["tip"]], EVENT_OBJECT_NAMECHANGE)
        # 组的可用状态会影响系统对 Tab 停靠的处理，这里顺手校正组边界位
        self._fix_radio_group(ID["mode_files"], (ID["mode_merge"],))
        self._fix_radio_group(ID["split_rule"], (ID["split_file"],))
        self._fix_radio_group(ID["cover_none"],
                              (ID["cover_image"], ID["cover_first"]))

    # ---------------- 合并参数 ----------------
    def _on_split_changed(self, kind):
        if kind == "file":
            self.set_status("章节划分：按文件分章，每个文件成一章，章名是序号加文件名，"
                            "顺序与列表一致，读一个文件写一章。", announce=True)
        else:
            self.set_status("章节划分：按内置规则识别章节，先把全部文件合并成一整篇，"
                            "再统一识别「第一章」等标题分章。", announce=True)

    def _on_cover_changed(self, kind):
        if kind == "image":
            path = get_text(self.hwnds[ID["coverpath"]]).strip()
            if not path or not Path(path).is_file():
                path = self.pick_cover()
                if not path:
                    # 取消选择时回到「无封面」，不让单选停在一个空选项上
                    self._set_radio(ID["cover_none"], True)
                    self._set_radio(ID["cover_image"], False)
                    self.set_status("未选择封面图片，封面为无封面。", announce=True)
            else:
                self._update_cover_preview(path)
        elif kind == "first":
            self._clear_cover_preview()
            self.set_status("封面：使用正文首页。", announce=True)
        else:
            self._clear_cover_preview()
            self.set_status("封面：无封面。", announce=True)
        self._sync_merge_controls()

    def _get_open_image(self, title):
        """单选图片文件（封面）：与 core 图片格式表同步。"""
        _imgs = ";".join("*" + e for e in core.IMAGE_INPUT_EXTS
                         if e in (".jpg", ".jpeg", ".jpe", ".jfif", ".png",
                                  ".webp", ".bmp", ".gif", ".tif", ".tiff"))
        filt = ("图片文件\0%s\0" % _imgs + "所有文件\0*.*\0\0")
        ofn = self._openfilename(title, filt)
        if ofn is None:
            return ""
        return ofn

    def pick_cover(self, silent=False):
        path = self._get_open_image("选择封面图片")
        if not path:
            return ""
        set_text(self.hwnds[ID["coverpath"]], path)
        self._set_radio(ID["cover_none"], False)
        self._set_radio(ID["cover_image"], True)
        self._set_radio(ID["cover_first"], False)
        self._update_cover_preview(path)
        self._sync_merge_controls()
        return path

    def _clear_cover_preview(self):
        h = self.hwnds.get(ID["coverprev"])
        if not h:
            return
        try:
            old = u32.SendMessageW(h, STM_SETIMAGE, 0, 0)
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3295")

    def _update_cover_preview(self, path, announce=True):
        """校验封面并显示缩略图；不合格时说明原因并按无封面处理。"""
        try:
            im = merge.load_cover(path)
        except merge.CoverError as e:
            self._clear_cover_preview()
            self._set_radio(ID["cover_none"], True)
            self._set_radio(ID["cover_image"], False)
            self.set_status("封面不可用：%s。将按无封面输出。" % e, announce=True)
            self.log_msg("[封面] 不可用：%s（%s）" % (e, Path(path).name))
            return False
        except Exception as e:
            self._clear_cover_preview()
            self.set_status("封面处理失败：%s。将按无封面输出。" % str(e)[:80],
                            announce=True)
            return False
        desc = merge.describe_cover(path, im)
        try:
            from PIL import Image
            tw, th = 64, 66
            thumb = im.convert("RGB")
            thumb.thumbnail((tw, th))
            bg = Image.new("RGB", (tw, th), "white")
            bg.paste(thumb, ((tw - thumb.width) // 2, (th - thumb.height) // 2))
            # LoadImage 只认 BMP/ICO，PNG 会返回空句柄，缩略图存 BMP
            out = mq.DATA_DIR / "cover_thumb.bmp"
            out.parent.mkdir(parents=True, exist_ok=True)
            bg.save(str(out), "BMP")
            hbmp = u32.LoadImageW(None, str(out), 0, tw, th, 0x10)
            if not hbmp:
                self._crash_log("[cover preview] LoadImage 失败：%s" % out)
            h = self.hwnds[ID["coverprev"]]
            old = u32.SendMessageW(h, STM_SETIMAGE, 0, hbmp or 0)
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
        except Exception as e:
            self._crash_log("[cover preview] " + traceback.format_exc())
        # 缩略图旁边必须给出可读的文字描述：文件名、像素、长宽比
        self.set_acc(ID["coverprev"], name=desc, help_text=desc + "，缩略预览")
        notify_a11y(self.hwnds[ID["coverprev"]], EVENT_OBJECT_NAMECHANGE)
        if announce:
            self.set_status(desc + "，已设为封面。", announce=True)
        return True

    # ---------------- Windows 系统通知 ----------------
    def _toast(self, title, body):
        """发一条 Windows 系统通知（Toast）。

        通知进入发送队列，由单个后台线程顺序送出：批量转换时每个任务都通知，
        但不会同时拉起十几个进程；积压时优先保留失败通知，成功通知只留最近几条。
        """
        try:
            if not self.manager.settings.get("toast", True):
                return
            ps = Path(__file__).parent / "show_toast.ps1"
            if not ps.is_file():
                return
            if not hasattr(self, "_toast_q"):
                import collections
                self._toast_q = collections.deque()
                self._toast_cv = threading.Condition()
                self._toast_proc = ps
                threading.Thread(target=self._toast_worker, daemon=True).start()
            title = str(title)[:80]
            body = str(body)[:240]
            self.log_msg("[通知] %s：%s" % (title, body))
            with self._toast_cv:
                self._toast_q.append((title, body))
                # 积压超过 6 条时丢掉最早的一条成功通知，失败通知尽量保留
                while len(self._toast_q) > 6:
                    for i, (t, _b) in enumerate(self._toast_q):
                        if "失败" not in t:
                            del self._toast_q[i]
                            break
                    else:
                        break
                self._toast_cv.notify()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3375")

    def _toast_worker(self):
        import subprocess
        while True:
            try:
                with self._toast_cv:
                    while not self._toast_q:
                        self._toast_cv.wait()
                    title, body = self._toast_q.popleft()
                subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-File", str(self._toast_proc),
                     "-Title", title, "-Body", body],
                    timeout=20, creationflags=0x08000000,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as e:
                self._crash_log("[toast] %s" % e)
                time.sleep(0.5)

    # ---------------- 添加任务 ----------------
    def add_files(self):
        paths = self._get_open_files("添加文件到任务队列")
        if paths:
            self._add(paths)

    def add_folder(self):
        path = self._get_folder("选择文件夹")
        if path:
            self._add([path])
        elif getattr(self, "_folder_pick_error", ""):
            self.set_status("打开文件夹选择窗口失败：%s。可改用「添加文件」或粘贴路径。" %
                            self._folder_pick_error, announce=True)
        else:
            self.set_status("已取消选择文件夹。", announce=True)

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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3446")
        return []

    def _insert_at(self):
        """新文件插到哪里：选中项之后；列表为空或没有选中时返回 None（末尾）。

        用户在合并 TXT 时常常先放五章、再把光标点回中间，接着又找五章
        加进来。要是照旧一律追加到末尾，就得手动上移五次；这里把「当前
        选中项之后」作为插入点，粘完新文件就紧跟在它下面，原来的后续
        文件整体顺移。

        只看选中项、不看列表的 caret：ListBox 在还没被点过时 caret 默认
        指在第 1 项，若拿它当「用户光标」，第一次添加就会插到最前面。
        """
        n = self.manager.count()
        idxs = self._selected_indices() if n > 0 else []
        if not idxs:
            return None
        # 多选时插在整块之后，块内顺序不动
        return min(max(idxs) + 1, n)

    def _focus_new(self, start, count):
        """把光标停在本批最后一个新文件上，并滚动到可见处。

        光标留在这里，下一次再添加就自然接在后面，符合「六七八九十」
        那样的连续追加；读屏也能立刻读出新增项，不用手动找。
        """
        h = self.hwnds[ID["queue"]]
        n = int(win32gui.SendMessage(h, LB_GETCOUNT, 0, 0))
        last = min(start + count - 1, n - 1)
        if last < 0:
            return
        win32gui.SendMessage(h, LB_SETSEL, 0, -1)
        win32gui.SendMessage(h, LB_SETSEL, 1, last)
        win32gui.SendMessage(h, LB_SETCARETINDEX, last, 0)
        win32gui.SendMessage(h, LB_SETTOPINDEX, max(0, last - 3), 0)

    def _add(self, paths):
        recursive = bool(self.manager.settings.get("recursive", True))
        before = self.manager.count()
        at = self._insert_at()
        res = self.manager.add_paths(
            paths, fmt=self._combo_key(ID["fmt"]), kind="convert",
            recursive=recursive, at=at)
        self.refresh_list()
        self._sync_controls()
        parts = ["新增 %d 个文件" % len(res["added"])]
        if res["duplicate"]:
            parts.append("重复路径已略过 %d 个" % res["duplicate"])
        if res["unsupported"]:
            parts.append("不支持的格式 %d 个" % res["unsupported"])
        if res["encrypted"]:
            parts.append("需要密码 %d 个" % len(res["encrypted"]))
        msg = "；".join(parts)
        # 插在中间时明确说出位置和新的序号范围，否则读屏用户看不到
        # 列表条目的挪动，会以为文件又跑到了最末尾。
        if res["count"] and at is not None and at < before:
            msg += "，已插入到第 %d 项之后（第 %d 到第 %d 位）" % (
                at, res["start"] + 1, res["start"] + res["count"])
        msg += "。共 %d 个。" % self.manager.count()
        if len(res["added"]) > 1:
            msg += "已按文件名中的数字由小到大排列，可拖拽或上移下移调整。"
        self.set_status(msg, announce=True)
        self.log_msg("[列表] " + msg)
        if res["count"]:
            self._focus_new(res["start"], res["count"])
        if res["encrypted"]:
            names = "、".join(Path(t.source).name for t in res["encrypted"][:3])
            self.uia_notify("以下文件需要密码，已单独标记：" + names)

    def open_phone_connect(self):
        """统一「连接手机」入口：一个二维码/地址涵盖当前全部功能。

        两个应用的二维码与地址已合并到 8765 网关；本窗口只展示统一入口，
        手机扫码进首页后按当前运行的程序自动列出所有能力，无需再分
        「手机上传 / 手机传文件 / 连接相机」。后台服务由 binding 常驻，
        本窗口打开关闭都不启停服务。
        """
        binding = getattr(self, "_gw_binding", None)
        if binding is None:
            self.set_status("手机网关尚未就绪，请稍候重试。", announce=True)
            return
        dlg = PhoneConnectDialog(self, binding=binding)
        dlg.run()

    def open_phone_upload(self):
        """「手机上传」旧入口（保留兼容，主界面已合并到连接手机）。打开或唤醒连接引导页。

        引导页可隐藏但不断联：隐藏期间接收服务继续，手机上传的照片继续
        自动加入列表；从本入口再次进入会直接唤醒隐藏的窗口，不重启服务、
        不换配对码。
        """
        dlg = getattr(self, "_lan_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._lan_dlg = None
                self._lan_service = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_phone_upload(dlg)
                return
        if dlg is not None:
            self.set_status("手机拍照上传窗口已经打开。", announce=True)
            return
        binding = getattr(self, "_gw_binding", None)
        dlg = PhoneUploadDialog(self, svc=(binding.photo if binding else None))
        self.WM_APP_LAN_FILES = WM_APP_LAN_FILES
        self._lan_service = dlg.svc
        self._lan_dlg = dlg
        self._lan_added = 0
        try:
            dlg.run()
        finally:
            self._after_phone_upload(dlg)

    def _after_phone_upload(self, dlg):
        """一轮模态循环结束：隐藏则保留服务与窗口，真正关闭才清理。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            self.set_status("连接引导页已隐藏，手机拍照上传仍在继续；在列表里调整顺序后"
                            "再开始转换，从「手机上传」入口可重新唤醒引导页。")
            return
        self._lan_service = None
        self._lan_dlg = None
        self.set_status("手机照片接收服务已停止，本次共收到并加入列表 %d 张照片；"
                        "照片不会自动开始识别，请在列表里调整顺序后再开始转换。"
                        % self._lan_added, announce=True)

    def open_phone_convert(self):
        """「手机传文件」入口：打开或唤醒传文件转换引导页。

        与「手机拍照上传」互不干扰（不同服务、端口、配对码）。引导页可隐藏但
        服务继续运行；再次进入直接唤醒，不重启服务、不换配对码。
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
            self.set_status("手机传文件转换窗口已经打开。", announce=True)
            return
        binding = getattr(self, "_gw_binding", None)
        dlg = PhoneConvertDialog(self, svc=(binding.conv if binding else None))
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
            self.set_status("连接引导页已隐藏，手机传文件转换服务仍在运行；"
                            "从「手机传文件」入口可重新唤醒。")
            return
        self._convert_dlg = None
        self.set_status("手机传文件转换服务已停止。", announce=True)

    def _on_lan_files(self):
        """服务线程 PostMessage 过来：把新照片在主线程加入任务列表。"""
        svc = getattr(self, "_lan_service", None)
        if svc is None:
            return
        paths = svc.drain()
        if not paths:
            return
        # 列表顺序与自动编号一致：按接收序号排序，避免并发上传时错序。
        def _seq_key(p):
            stem = Path(p).stem
            return (0, int(stem)) if stem.isdigit() else (1, stem)
        paths.sort(key=_seq_key)
        self._add(paths)
        self._lan_added = int(getattr(self, "_lan_added", 0)) + len(paths)
        self.set_status("已收到 %d 张手机照片并加入列表，未自动开始识别。" % len(paths),
                        announce=True)
        self.log_msg("[手机照片] 收到 %d 张，已加入列表" % len(paths))

    def proofread_selected(self):
        """打开选中图片/PDF 的识别文字校对窗口。"""
        if self.executor.running:
            self.set_status("转换进行中，请先停止或等待完成再校对。", announce=True)
            return
        idxs = self._selected_indices()
        if len(idxs) != 1:
            self.set_status("请先选中一张图片或一份 PDF，再校对识别文字。", announce=True)
            return
        task = self.manager.get(idxs[0])
        if not task:
            self.set_status("没有找到选中的任务。", announce=True)
            return
        ext = Path(task.source).suffix.lower()
        if ext != ".pdf" and ext not in getattr(core, "IMAGE_INPUT_EXTS", ()):
            self.set_status("只有图片或 PDF 能校对识别文字。", announce=True)
            return
        self.set_status("正在打开识别文字校对窗口。", announce=True)
        OcrProofreadDialog(self, task.source).run()
        self.set_status("识别文字校对窗口已关闭。", announce=True)

    def remove_selected(self):
        idxs = self._selected_indices()
        if not idxs:
            # 空列表和未选中分开说，读屏用户按 Delete 后能分清是哪种情况。
            if self.manager.count() == 0:
                self.set_status("列表为空。", announce=True)
            else:
                self.set_status("未选择任务。", announce=True)
            return
        # 只说结果，不加「原文件还在」这类解释——那属于帮助文档的内容，
        # 每次都念一遍太啰嗦。单个文件读出文件名，多个读条数。
        snap = self.manager.snapshot()
        names = [Path(snap[i].source).name for i in idxs
                 if 0 <= i < len(snap)]
        first = min(idxs)
        self.manager.remove(idxs)
        self.refresh_list()
        self._sync_controls()
        left = self.manager.count()
        # 删除后把光标落到原来位置上的那一项，和资源管理器一致：连续按
        # Delete 可以顺着往下删，读屏用户也不用再找刚才删到哪儿了。
        pos = -1
        if left:
            pos = min(first, left - 1)
            h = self.hwnds[ID["queue"]]
            self._quiet_sel = True
            try:
                win32gui.SendMessage(h, LB_SETSEL, 0, -1)
                win32gui.SendMessage(h, LB_SETSEL, 1, pos)
                win32gui.SendMessage(h, LB_SETCARETINDEX, pos, 0)
                win32gui.SendMessage(h, LB_SETTOPINDEX, max(0, pos - 3), 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:3691")
            finally:
                self._quiet_sel = False
        # 只说结果：删了哪个（序号+文件名）、还剩多少或已空。
        if len(idxs) == 1 and names:
            msg = "已删除第 %d 项：%s。" % (first + 1, names[0])
        else:
            msg = "已删除 %d 项。" % len(idxs)
        msg += ("剩余 %d 项。" % left) if left else "列表为空。"
        self.set_status(msg, announce=True)

    def clear_queue(self):
        if self.executor.running:
            self.set_status("队列正在执行，请先停止。", announce=True)
            return
        if self.manager.count() == 0:
            self.set_status("列表为空。", announce=True)
            return
        n = self.manager.count()
        self.manager.clear()
        self.refresh_list()
        self._sync_controls()
        self.set_status("已清空 %d 项。列表为空。" % n, announce=True)

    def choose_mode(self, mode):
        """切换输出方式（files / merge）。不改变列表内容。"""
        if self.executor.running:
            self.set_status("正在执行，请先停止后再切换输出方式。", announce=True)
            return
        merge_on = (mode == "merge")
        ready = self.manager.mergeable_count()
        if merge_on and ready < 2:
            self.set_status("合并至少需要两个 TXT 或图片文件，当前只有 %d 个可合并文件。"
                            % ready, announce=True)
            self._set_radio(ID["mode_files"], True)
            self._set_radio(ID["mode_merge"], False)
            merge_on = False
        else:
            self._set_radio(ID["mode_files"], not merge_on)
            self._set_radio(ID["mode_merge"], merge_on)
        self.manager.settings["output_mode"] = "merge" if merge_on else "files"
        mq.save_settings(self.manager.settings)
        self._apply_page(0, keep_tab_focus=False)
        self.refresh_list()
        self._sync_controls()
        self._last_done_desc = ""
        if merge_on:
            self.set_status("已切换为合并输出：把列表中的 %d 个 TXT 或图片按当前顺序合成一本，"
                            "图片逐张识别文字，书名、作者与封面见下方设置。" % ready,
                            announce=True)
        else:
            self.set_status("已切换为逐个文件转换：每个文件输出一个结果，"
                            "多条文件依次执行。", announce=True)
        self.log_msg("[输出方式] " + ("合并为一个文件" if merge_on else "逐个文件转换"))

    # ---------------- 输出格式 ----------------
    def apply_format_all(self):
        fmt = self._combo_key(ID["fmt"])
        self.manager.set_all_format(fmt)
        self.refresh_list()
        self.set_status("全部任务格式已设为 %s。" % dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    def apply_format_selected(self):
        idxs = self._selected_indices()
        if not idxs:
            # 与「移除」入口区分，读屏用户能听出是哪个操作没做成。
            self.set_status("未选择任务。", announce=True)
            return
        fmt = self._combo_key(ID["fmt"])
        self.manager.set_format(idxs, fmt)
        self.refresh_list()
        self.set_status("已将 %d 项格式设为 %s。" % (len(idxs), fmt.upper()),
                        announce=True)

    def format_dialog(self):
        idxs = self._selected_indices()
        if len(idxs) != 1:
            self.set_status("请选择一项。", announce=True)
            return
        t = self.manager.get(idxs[0])
        if not t:
            return
        fmt = FormatDialog(self, t.fmt).run()
        if fmt:
            self.manager.set_format([idxs[0]], fmt)
            self.refresh_list()
            self.set_status("第 %d 项格式已设为 %s。" % (idxs[0] + 1, fmt.upper()),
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
        self.set_status("全部任务格式已设为 %s。" % dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    # ---------------- EPUB 自检 ----------------
    def _confirm_epub_repair(self, fmt):
        """EPUB 转 EPUB 前体检：查出影响旁白朗读的结构问题就问用户是否修复。

        返回 False 只用于「用户点了取消」；其余情况一律继续转换。
        批量时只看第一本，避免几十本书逐个体检把界面卡住；文案里说明
        本次队列会统一按这个选择处理。
        """
        self.manager.epub_repair = False
        if str(fmt).lower() != "epub":
            return True
        same = [t for t in self.manager.tasks
                if str(t.fmt).lower() == "epub" and t.status == "pending"
                and Path(t.source).suffix.lower() == ".epub"]
        if not same:
            return True
        first = same[0]
        try:
            issues, info = core.epub_health(first.source)
        except Exception:
            return True
        if not issues:
            self.log_msg("[自检] %s 结构正常，按原书原样复制。" % Path(first.source).name)
            return True

        lines = ["检测到这本书有影响旁白朗读的结构问题：", "",
                 "《%s》" % Path(first.source).stem, ""]
        for it in issues:
            if it["key"] == "junk":
                lines.append("· 页脚/刊头套话 %d 行（约 %d 字）：每页都念「返回目录」、栏目名、出版日期、责编"
                             % (info["junk_lines"], info["junk_chars"]))
            elif it["key"] == "bad_link":
                lines.append("· 失效的「返回目录」链接 %d 处：旁白读到页尾点不动，会回头重读本页"
                             % it["count"])
            elif it["key"] == "fixed":
                lines.append("· 固定版式排版：旁白只能一页一页手动翻，不会连续读")
        lines += ["", "修复后会：",
                  "· 套话和死链全部去掉，读到页尾不会再重复",
                  "· 按文章重新分文件，生成目录，旁白能一路读下去、能跳章",
                  "· 图片一张不丢（这本 %d 张），正文一个字不少" % info["images"],
                  "", "代价：原书的精细版式（字号、分栏位置）不再保留，改成标准可重排排版。"]
        if len(same) > 1:
            lines += ["", "本次队列共 %d 本同类 EPUB，都按你的选择处理。" % len(same)]
        lines += ["", "点「是」：修复后再转换。", "点「否」：保持原样复制，问题仍然存在。"]

        ans = win32gui.MessageBox(self.hwnd, "\n".join(lines),
                                  "EPUB 自检", win32con.MB_YESNO | win32con.MB_ICONQUESTION)
        self.manager.epub_repair = (ans == win32con.IDYES)
        self.log_msg("[自检] %s：%s（%d 本按此处理）" % (
            Path(first.source).name, "修复" if ans == win32con.IDYES else "原样复制", len(same)))
        return True

    # ---------------- 队列控制 ----------------
    def start_queue(self, retry_only=False):
        if self.executor.running:
            return
        self._apply_page(0, keep_tab_focus=False)
        self._merge_running = False
        if self._merge_checked() and not retry_only:
            self.start_merge()
            return
        fmt = self._combo_key(ID["fmt"])
        if any(t.fmt != fmt for t in self.manager.tasks):
            self.manager.set_all_format(fmt)
            self.refresh_list()
        st = self.manager.stats()
        if not (st.get("pending", 0) + st.get("encrypted", 0)) and not retry_only:
            self.set_status("列表中没有待处理的任务。", announce=True)
            return
        # EPUB 转 EPUB：先体检，有问题就问是否修复（批量只问一次）
        if not retry_only and not self._confirm_epub_repair(fmt):
            self.set_status("已取消：未开始转换。", announce=True)
            return
        self._last_done_desc = ""
        set_text(self.hwnds[ID["pct"]], "0%")
        self._begin_timing()
        self._set_detail("总计 -- 页｜总时长 --:--｜已用 00:00｜剩余 --:--")
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3878")
        if self.executor.start(retry_only=retry_only):
            self.set_status("已开始逐个转换，共 %d 个文件。" % self.manager.count(),
                            announce=True)
            self.log_msg("[队列] 开始逐个转换，共 %d 个文件。" % self.manager.count())
            self._sync_controls()

    # ---------------- 合并输出 ----------------
    def _merge_title(self):
        t = get_text(self.hwnds[ID["title"]]).strip()
        if not t:
            # 书名不允许为空：留空时恢复默认值并提示，不闷着用空标题
            t = merge.DEFAULT_TITLE
            set_text(self.hwnds[ID["title"]], t)
            self.set_status("书名为空，已恢复为「%s」。" % t, announce=True)
        return t

    def _default_merge_name(self):
        """合并输出的默认文件名：列表第一个来源文件名 + 「合并」。"""
        srcs = self.manager.merge_sources()
        if srcs:
            return merge.safe_filename(Path(srcs[0]).stem + "合并")
        return merge.DEFAULT_TITLE

    def _auto_fill_merge_name(self, force=False):
        """刷新输出文件名框：单文件用列表文件名，合并留空由用户填。

        单文件（列表 1 个文件，逐个输出）时：内容应为该文件在列表里看到的
        文件名（源文件 stem），用户可重命名；程序自动挪光标或增删文件时，
        若用户没亲手改过就同步回该文件名，改过就保留。
        合并模式：默认空白（不回填上一次输出的文件名/书名），用户想自定义
        再自己填；留空点「开始合并」会自动用默认名（第一个文件名+「合并」）。
        force=True 只在开始合并那一刻调用，把空框补成实际要输出的名字。
        """
        h = self.hwnds.get(ID["merge_name"])
        if not h:
            return
        if getattr(self, "_name_edited", False):
            # 用户亲手填过：保留，任何时候都不覆盖
            return
        self._name_setting = True
        try:
            if not self._merge_checked() and self.manager.count() == 1:
                # 单文件输出：用列表里那个文件的文件名（源 stem）
                tasks = self.manager.snapshot()
                if tasks:
                    name = merge.safe_filename(Path(tasks[0].source).stem)
                    if get_text(h).strip() != name:
                        set_text(h, name)
                return
            if force and not get_text(h).strip():
                set_text(h, self._default_merge_name())
            elif not force and get_text(h).strip():
                # 列表变动（增删、排序、格式变化）且用户没填过：回到空白
                set_text(h, "")
        finally:
            self._name_setting = False

    def _on_name_changed(self, h):
        """输出文件名被用户改动：记住，不再自动回填默认名。

        输入过程中不改写文本：中文输入法组字期间改写会把组字串打断。
        非法字符在执行前统一清洗，并把清洗后的名字写回框里。
        合并模式：写入 settings["merge_name"]，供 start_merge 使用。
        单文件模式（列表 1 个文件）：写入该任务的 out_name，convert 单文件
        时用 out_name or stem 决定输出名——这样用户重命名真的生效。
        """
        if getattr(self, "_name_setting", False):
            return
        raw = get_text(h).strip()
        self._name_edited = True
        if not self._merge_checked() and self.manager.count() == 1:
            tasks = self.manager.snapshot()
            if tasks:
                tasks[0].out_name = raw
                self.manager.save()
            return
        self.manager.settings["merge_name"] = raw
        self.manager.settings["merge_name_edited"] = True

    def _merge_filename(self):
        h = self.hwnds.get(ID["merge_name"])
        raw = get_text(h).strip() if h else ""
        return merge.safe_filename(raw or self._default_merge_name())

    def _merge_spec(self):
        sources = self.manager.merge_sources()
        fmt = self._combo_key(ID["fmt"])
        image_only = self._image_only_list()
        # 图片没有内嵌书名/作者元数据：用输出文件名当书名，作者留空，
        # 不读隐藏框里可能残留的上一次合并设置。
        title = self._merge_filename() if image_only else self._merge_title()
        out_dir = self.manager.out_dir()
        # 输出扩展名必须按格式表取：docx_tpl 的输出是 .docx，不是 .docx_tpl；
        # pdf_layout 也是 .pdf。用 fmt 直接拼扩展名会让 Calibre / Word 导出报
        # 「No plugin to handle output format: docx_tpl」这类错误。
        ext = core.OUTPUT_EXT.get(fmt, fmt)
        out_path = Path(out_dir) / (self._merge_filename() + ext)
        return {
            "sources": sources,
            "out_path": str(out_path),
            "fmt": fmt,
            "title": title,
            "author": "" if image_only else get_text(self.hwnds[ID["author"]]).strip(),
            "split_mode": self._split_mode(),
            "cover_mode": self._cover_mode(),
            "cover_path": get_text(self.hwnds[ID["coverpath"]]).strip(),
        }

    def start_merge(self):
        sources = self.manager.merge_sources()
        if len(sources) < 2:
            self.set_status("合并至少需要两个 TXT 或图片文件，当前只有 %d 个。"
                            % len(sources), announce=True)
            self._sync_controls()
            return
        # 文件名留空时回填默认名；有非法字符时清洗后写回，
        # 保证界面显示与实际输出的文件一致。
        if not get_text(self.hwnds[ID["merge_name"]]).strip():
            self._name_edited = False
            self._auto_fill_merge_name(force=True)
        clean_name = self._merge_filename()
        if get_text(self.hwnds[ID["merge_name"]]).strip() != clean_name:
            self._name_setting = True
            try:
                set_text(self.hwnds[ID["merge_name"]], clean_name)
            finally:
                self._name_setting = False
        spec = self._merge_spec()
        self._save_merge_settings()
        target = Path(spec["out_path"])
        if target.exists():
            ans = win32gui.MessageBox(
                self.hwnd, "输出文件已存在：\n%s\n\n是否覆盖？" % target.name,
                "合并输出", win32con.MB_YESNO | win32con.MB_ICONQUESTION)
            if ans != win32con.IDYES:
                self.set_status("已取消合并：目标文件已存在，未覆盖。", announce=True)
                return
        skipped = self.manager.unmergeable_count()
        self._last_done_desc = ""
        set_text(self.hwnds[ID["pct"]], "0%")
        set_text(self.hwnds[ID["detail"]], "总计 -- 页｜已用 --:--｜剩余 --:--")
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4023")
        self._begin_timing()
        self._set_detail("总计 -- 页｜总时长 --:--｜已用 00:00｜剩余 --:--")
        if self.executor.start_merge(spec):
            msg = "已开始合并 %d 个文件为《%s》" % (len(sources), spec["title"])
            if skipped:
                msg += "，%d 个不支持合并的文件跳过" % skipped
            # 真正的「开跑」播报交给 merge_begin 事件，这里只写状态栏，
            # 否则同一句开场白会连读两遍。
            self.set_status(msg + "。", announce=False)
            self.log_msg("[合并] " + msg)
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
        try:
            import moxiang_csc
            deep_ready = moxiang_csc.available()
        except Exception:
            deep_ready = False
        dlg = OptionsDialog(
            self, FORMAT_ITEMS,
            FORMAT_KEYS.index(fmt) if fmt in FORMAT_KEYS else 0,
            perf_labels, perf if 0 <= perf < len(perf_labels) else 0,
            s.get("speech", True), s.get("recursive", True),
            focus=({"perf": OptionsDialog.CID_PERF,
                    "speech": OptionsDialog.CID_SPEECH,
                    "recursive": OptionsDialog.CID_RECURSIVE,
                    "lex": OptionsDialog.CID_LEX,
                    "deep": OptionsDialog.CID_DEEP,
                    "keep": OptionsDialog.CID_KEEP,
                    "ad": OptionsDialog.CID_AD,
                    "abbyy": OptionsDialog.CID_ABYY,
                    "gpu": OptionsDialog.CID_GPU,
                    "fmt": OptionsDialog.CID_FMT}.get(focus)
                   if focus else None),
            lex_fix=s.get("lex_fix", True), deep_fix=s.get("deep_fix", False),
            deep_ready=deep_ready, keep_layout=s.get("keep_layout", False),
            ad_filter=s.get("ad_filter", False), abbyy=s.get("abbyy", False),
            gpu=True)  # 强制 GPU：设置里恒显示开启
        res = dlg.run()
        if not res:
            return
        self.set_default_format(FORMAT_KEYS[max(0, min(len(FORMAT_KEYS) - 1,
                                                       res["fmt"]))])
        s["perf"] = max(0, min(len(perf_labels) - 1, res["perf"]))
        s["speech"] = bool(res["speech"])
        s["recursive"] = bool(res["recursive"])
        s["lex_fix"] = bool(res["lex_fix"])
        s["deep_fix"] = bool(res["deep_fix"])
        s["keep_layout"] = bool(res["keep_layout"])
        s["ad_filter"] = bool(res["ad_filter"])
        s["abbyy"] = bool(res["abbyy"])
        s["gpu"] = True  # 强制 GPU 加速：设置里取消勾选也不关闭
        mq.save_settings(s)
        self.speech.set_enabled(s["speech"])
        self._refresh_menus()
        if s["deep_fix"] and not deep_ready:
            # 首次开启深度校对：问一次要不要现在下载模型
            ans = win32gui.MessageBox(
                self.hwnd,
                "深度校对需要下载中文纠错模型（约 120 MB）。\n现在下载吗？\n"
                "下载完成后可离线使用，之后无需再下载。",
                "深度校对", win32con.MB_YESNO | win32con.MB_ICONQUESTION)
            if ans == win32con.IDYES:
                self._download_deep_model()
        self.set_status("选项已保存。", announce=True)

    def _download_deep_model(self):
        import threading
        try:
            import moxiang_csc
        except Exception as e:
            self.set_status("深度校对不可用：%s" % e, announce=True)
            return

        def worker():
            def prog(msg, frac):
                # frac=None 表示服务端没给长度：只报「已下载多少 MB」，
                # 不显示一个永远停在 0% 的假进度
                self.set_status(msg if frac is None
                                else "%s %.0f%%" % (msg, frac * 100))
            ok, info = moxiang_csc.download(progress=prog)
            if ok:
                self.set_status("深度校对模型已就绪，下次转换即生效。", announce=True)
            else:
                self.set_status("深度校对模型未下载成功：%s" %
                                str(info).replace("\n", " "), announce=True)

        threading.Thread(target=worker, daemon=True).start()

    # ---------------- 文件与目录选择 ----------------
    def pick_out(self):
        path = self._get_folder("选择转换结果保存到哪个文件夹")
        if path:
            self._out_setting = True
            try:
                set_text(self.hwnds[ID["out"]], path)
            finally:
                self._out_setting = False
            self.manager.set_out_dir(path, user=True)
            self.set_status("输出目录已改为：" + path, announce=True)
        elif getattr(self, "_folder_pick_error", ""):
            self.set_status("打开文件夹选择窗口失败：%s。可直接在「输出目录」输入框中"
                            "键入完整路径。" % self._folder_pick_error, announce=True)
        else:
            self.set_status("已取消选择输出目录；也可直接在「输出目录」输入框中"
                            "键入完整路径。", announce=True)

    @staticmethod
    def _select_in_explorer(path):
        """让资源管理器打开 path 所在文件夹并选中该文件。

        不用 `explorer /select,路径`：文件名里只要带逗号（电子书名很常见，
        例如「(, , )」）就会被 explorer 拆成多个参数，结果打开的是「文档」。
        ILCreateFromPathW + SHOpenFolderAndSelectItems 是系统为此提供的接口，
        路径里有逗号、空格、中文都正确。返回 True 表示已成功定位。
        """
        sh = ctypes.windll.shell32
        ole = ctypes.windll.ole32
        ole.CoInitialize.argtypes = [ctypes.c_void_p]
        ole.CoInitialize.restype = ctypes.c_long
        sh.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        sh.ILCreateFromPathW.restype = ctypes.c_void_p
        sh.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                                  ctypes.c_void_p, wintypes.DWORD]
        sh.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        sh.ILFree.argtypes = [ctypes.c_void_p]
        hr = ole.CoInitialize(None) & 0xFFFFFFFF
        need_uninit = hr == 0x00000000          # S_OK：本次真的初始化了才负责释放
        try:
            pidl = sh.ILCreateFromPathW(str(path))
            if not pidl:
                return False
            try:
                return (sh.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                        & 0xFFFFFFFF) == 0
            finally:
                sh.ILFree(pidl)
        finally:
            if need_uninit:
                ole.CoUninitialize()

    def open_out_dir(self):
        """用资源管理器打开「转换完成后保存文件的所在文件夹」。

        列表里选中了已生成文件的任务时，直接定位并选中那个文件，省得用户
        在一堆同名文件里自己找；没有选中或文件还没生成时，只打开文件夹。
        """
        try:
            out = self.manager.out_dir()
        except Exception as e:
            self.set_status("无法确定输出文件夹：%s" % e, announce=True)
            return
        target = None
        try:
            with self.manager.lock:
                tasks = list(self.manager.tasks)
            for i in self._selected_indices():
                if 0 <= i < len(tasks):
                    o = str(getattr(tasks[i], "output", "") or "").strip()
                    if o and Path(o).is_file():
                        target = Path(o)
                        break
        except Exception:
            target = None
        try:
            if not out.is_dir():
                out.mkdir(parents=True, exist_ok=True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4230")
        msg = ""
        try:
            if target is not None and self._select_in_explorer(target):
                msg = "已打开输出文件夹，并定位到文件：%s" % target.name
            else:
                os.startfile(str(out))
                msg = "已打开输出文件夹：%s" % out
        except Exception as e:
            msg = "打开输出文件夹失败：%s。文件夹位置：%s" % (e, out)
        self.set_status(msg, announce=True)
        self.log_msg("[输出文件夹] " + msg)

    def _openfilename(self, title, filt, multi=False):
        """调用系统文件对话框；multi=True 返回路径列表，否则返回单个路径。"""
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
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filt
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = 65536
        ofn.lpstrTitle = title
        ofn.Flags = (OFN_EXPLORER | OFN_FILEMUSTEXIST |
                     OFN_PATHMUSTEXIST | OFN_HIDEREADONLY)
        if multi:
            ofn.Flags |= OFN_ALLOWMULTISELECT
        if not ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return [] if multi else None
        # c_wchar_Array 没有 .raw 属性；用 string_at 读取整块缓冲区，
        # 并在双 NUL 结束符处截断，避免读到未初始化的残留内容。
        raw = ctypes.string_at(ctypes.cast(buf, ctypes.c_void_p),
                               65536 * ctypes.sizeof(ctypes.c_wchar))
        raw = raw.decode("utf-16-le", errors="ignore").split("\x00\x00", 1)[0]
        parts = [p for p in raw.split("\x00") if p]
        if not multi:
            return parts[0] if parts else None
        if len(parts) <= 1:
            return parts
        folder = parts[0]
        return [str(Path(folder) / p) for p in parts[1:]]

    def _get_open_files(self, title):
        filt = ("电子书\0" + ";".join("*" + e for e in core.INPUT_EXTS) + "\0"
                "所有文件\0*.*\0\0")
        return self._openfilename(title, filt, multi=True)

    def _get_folder(self, title):
        """打开系统「选择文件夹」窗口，返回绝对路径；取消或失败返回 None。

        三个必须同时做对的 Win32/ctypes 细节（任何一个错都会「点了没反应」）：
        1. SHBrowseForFolderW 返回 64 位 PIDL 指针，必须显式声明 restype 为
           c_void_p；SHGetPathFromIDListW 也必须声明 argtypes，否则指针被
           按 c_long（32 位）截断，路径永远取不回来。
        2. BROWSEINFOW 的指针字段一律用 c_void_p + ctypes.cast 赋值：把
           create_unicode_buffer 返回的数组直接赋给 c_wchar_p 字段，ctypes
           会抛「incompatible types, c_wchar_Array_260 instance instead of
           c_wchar_p instance」，异常被吞掉后按钮同样毫无反应。
        3. BIF_NEWDIALOGSTYLE 要求调用线程已初始化 STA COM；若线程是 MTA
           （OleInitialize 返回 RPC_E_CHANGED_MODE），自动退回旧式对话框，
           保证窗口一定能弹出来。
        失败原因写进 _folder_pick_error，由调用方朗读出来，不再静默吞掉。
        """
        self._folder_pick_error = ""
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
            com_ok = hr in (0x00000000, 0x00000001)   # S_OK / S_FALSE
            try:
                namebuf = ctypes.create_unicode_buffer(260)
                titlebuf = ctypes.create_unicode_buffer(title)
                bi = BROWSEINFOW()
                bi.hwndOwner = self.hwnd
                bi.pszDisplayName = ctypes.cast(namebuf, ctypes.c_void_p)
                bi.lpszTitle = ctypes.cast(titlebuf, ctypes.c_void_p)
                # BIF_RETURNONLYFSDIRS | BIF_EDITBOX (+ BIF_NEWDIALOGSTYLE)
                # 加 EDITBOX：读屏用户可直接键入完整路径，不必逐层翻树。
                bi.ulFlags = 0x0001 | 0x0010 | (0x0040 if com_ok else 0)
                pidl = sh.SHBrowseForFolderW(ctypes.byref(bi))
                if not pidl:
                    if not com_ok:
                        self._folder_pick_error = "系统文件夹窗口未能打开（COM 初始化失败）"
                    return None            # 用户按了「取消」
                try:
                    pathbuf = ctypes.create_unicode_buffer(4096)
                    if not sh.SHGetPathFromIDListW(ctypes.c_void_p(pidl),
                                                   ctypes.cast(pathbuf, ctypes.c_void_p)):
                        self._folder_pick_error = "系统未返回所选文件夹路径"
                        return None
                    p = pathbuf.value
                    if not p:
                        self._folder_pick_error = "系统未返回所选文件夹路径"
                        return None
                    return p
                finally:
                    ole.CoTaskMemFree(ctypes.c_void_p(pidl))
            finally:
                if com_ok:
                    ole.OleUninitialize()
        except Exception as e:
            self._folder_pick_error = "%s: %s" % (type(e).__name__, e)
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
        if not p and name.startswith("电子书阅读器_"):
            # 3.0 合并版文档名；老安装目录里仍可能是转换工坊时期的旧文件名。
            p = self._doc_path("墨香电子书转换工坊_" +
                               name[len("电子书阅读器_"):])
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
        self._open_doc("电子书阅读器_帮助文档.txt",
                       core.SUITE_NAME + " - 帮助文档")

    def show_keys(self):
        win32gui.MessageBox(self.hwnd, HELP_KEYS_TEXT,
                            core.SUITE_NAME + " - 快捷键说明",
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)
        self.set_status("快捷键说明窗口已打开")

    def show_intro(self):
        self._open_doc("电子书阅读器_功能介绍与开源声明.txt",
                       core.SUITE_NAME + " - 功能介绍与开源声明")

    def show_about(self):
        text = ABOUT_TEXT % (core.SUITE_NAME, core.APP_VERSION)
        try:
            from moxiang_donate import DISCLAIMER
            text += "\n\n" + DISCLAIMER
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4417")
        win32gui.MessageBox(self.hwnd, text,
                            "关于 " + core.SUITE_NAME,
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)

    # ---------------- 菜单命令 ----------------
    def _on_menu(self, cid):
        M = MID
        # 托盘右键发的命令号（暂停/继续/停止/取消/关机）也是 5000 段，
        # 会先落到本函数；此前只在 _on_command 里处理，导致托盘菜单
        # 点了没反应。这里统一转发到 _on_command 的那张表。
        if cid in (tray.TRAY_CMD_PAUSE, tray.TRAY_CMD_RESUME,
                   tray.TRAY_CMD_STOP, tray.TRAY_CMD_CANCEL,
                   tray.TRAY_CMD_SHUTDOWN_AFTER):
            self._on_command(cid, 0, 0)
            return
        if cid == M["file_add"]:
            self.add_files()
        elif cid == M["file_folder"]:
            self.add_folder()
        elif cid == M["file_paste"]:
            self.paste_paths()
        elif cid == M["file_exit"]:
            if getattr(self, "_suite_mode", False):
                self._suite_exit_app()
            else:
                win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
        elif cid == M["suite_reader"]:
            self._suite_hide()
        elif cid == M["conv_files"]:
            self.choose_mode("files")
        elif cid == M["conv_merge"]:
            self.choose_mode("merge")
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
        elif cid == M["task_up"]:
            self.move_selected(-1)
        elif cid == M["task_down"]:
            self.move_selected(1)
        elif cid == M["task_proof"]:
            self.proofread_selected()
        elif cid == M["tool_phone_connect"]:
            self.open_phone_connect()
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
            # 「设置」里直接选保存到哪个文件夹，不再只是把焦点丢进输入框
            self._apply_page(0, keep_tab_focus=False)
            self.pick_out()
        elif cid == M["set_openout"]:
            self.open_out_dir()
        elif cid == M["set_perf"]:
            self.open_options(focus="perf")
        elif cid == M["set_autoupdate"]:
            on = not self.manager.settings.get("auto_check_update", False)
            self.manager.settings["auto_check_update"] = on
            # 用户亲手改过：以后升级不再把他的选择重置回默认关闭
            self.manager.settings["auto_check_update_user_set"] = True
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
        elif cid == M["help_donate"]:
            self.open_donate()

    def open_donate(self):
        """帮助 → 打赏作者：打开微信赞赏码与支付宝收款码窗口。"""
        try:
            import moxiang_donate
            moxiang_donate.show_donate_dialog(self.hwnd, core.SUITE_NAME)
            self.set_status("打赏窗口已关闭。")
        except Exception as e:
            self._crash_log("open_donate: %s" % e)

    def _auto_check_update(self):
        """启动时静默检查更新；有新版本才弹窗，失败不打扰用户。"""
        if not self.manager.settings.get("auto_check_update", False):
            return
        # 3.0 合并版：自动检查统一由主窗口（阅读器）执行一次，转换界面不重复检查。
        if getattr(self, "_suite_mode", False):
            return
        if getattr(self, "_update_prompted", False):
            return

        def work():
            hit = None
            try:
                import moxiang_updater as upd
                hit = upd.check_latest(upd.APP_ID, core.APP_VERSION)
            except Exception:
                hit = None
            if hit:
                self._update_hit = hit
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_UPDATE, 0, 0)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:4567")

        threading.Thread(target=work, daemon=True).start()

    def _show_update_prompt(self):
        """自动检查确实发现「可下载安装」的新版本：弹更新窗口。"""
        if getattr(self, "_update_prompted", False):
            return
        hit = getattr(self, "_update_hit", None) or {}
        # 再核一道：清单里准备中的版本、残留消息都完全静默，
        # 连状态播报和窗口都不给，开启自动检查也不打扰用户。
        try:
            import moxiang_updater as upd
            if not upd.installable_release(hit.get("release"), core.APP_VERSION):
                return
        except Exception:
            return
        self._update_prompted = True
        self.set_status("发现新版本 %s，正在打开更新窗口。" % (hit.get("latest") or ""),
                        announce=True)
        try:
            upd.show_update_dialog(self.hwnd, core.SUITE_NAME, upd.APP_ID,
                                   core.APP_VERSION, auto=True,
                                   release=hit.get("release"))
        except Exception as e:
            self._crash_log("show_update_prompt: %s" % e)

    def check_for_updates(self):
        """帮助 → 检查更新：打开在线更新对话框。"""
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(
                self.hwnd, core.SUITE_NAME, upd.APP_ID, core.APP_VERSION)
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

    def _heal_executor(self):
        """队列线程已结束但状态还是「正在转换」时自愈。

        用户看到的现象：进度走到 100%，然后列表、添加文件、格式、输出目录
        全灰，键盘也切不到任何控件，只能关掉程序。原因是收尾线程没跑到
        「running = False」这一步（异常、被强停、线程被回收），而界面的
        置灰逻辑认这个标志。这里在每次轮询里校正一次，代价可以忽略。
        """
        ex = self.executor
        try:
            if ex.is_stuck():
                ex.running = False
                ex.pause_ctrl = None
                self.log_msg("[自愈] 转换线程已结束，恢复列表与参数控件。")
                self.refresh_list()
                self._sync_controls()
                set_text(self.hwnds[ID["pct"]], "100%")
                self.set_status("转换已结束，可以继续添加文件或修改设置。",
                                announce=True)
        except Exception:
            self._crash_log("[heal] " + traceback.format_exc())

    def _poll(self):
        if self._busy_dialog:
            return
        self._heal_executor()
        # 转换中每 150ms 顺手刷新一次时长：进度回调间隔长时时间也不会停住。
        self._refresh_timing()
        while True:
            try:
                kind, p = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_msg(kind, p)
            except Exception:
                self._crash_log("[poll] " + traceback.format_exc())

    def _tray_update(self, pr, detail=""):
        """把当前书名 / 百分比 / 队列状态写进托盘提示与菜单状态行。

        隐藏窗口时用户不能在界面上看进度条，改用通知区域图标 tip（Win+B
        选中后读屏会朗读）与右键菜单顶部的灰显状态行，效果类似迅雷下载
        悬浮窗：随时能查到「正在转哪本、到百分之几、队列第几个」。
        """
        name = getattr(self, "_tray_name", "") or ""
        idx = getattr(self, "_tray_idx", 0)
        total = getattr(self, "_tray_total", 0)
        if total <= 1:
            queue = ""
        else:
            queue = "（%d/%d）" % (idx, total)
        short = str(detail or "").strip()[:24]
        # 已用 / 剩余：隐藏窗口时把通知区域提示当成下载悬浮窗用，
        # 不用打开主窗口也能判断「还要等多久」。
        el, rem = self._last_elapsed, self._last_remaining
        tpart = ""
        if el is not None:
            tpart = "｜已用 %s" % core.fmt_duration(el)
            if rem is not None:
                tpart += "｜剩余约 %s" % core.fmt_duration(rem)
        if name:
            line = "正在转换《%s》 %d%%%s" % (name[:28], pr, queue)
            tip = line + tpart + ("｜" + short if short else "")
        else:
            line = "正在转换 %d%%%s" % (pr, queue)
            tip = line + tpart
        try:
            self.tray.set_tip("电子书阅读器｜" + tip, line)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4685")

    def _tray_idle(self, text="就绪"):
        self._tray_name = ""
        try:
            self.tray.set_tip("电子书阅读器｜" + text, text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4692")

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
            # 托盘状态行：隐藏窗口时也能在通知区域随时看到当前书名与队列进度
            self._tray_name = name
            self._tray_idx = idx + 1
            self._tray_total = max(1, self.manager.count())
            # 每条任务重新起算：已用从 00:00 开始，剩余按本条进度估算
            self._task_started_at = time.time()
            self._last_ratio = 0.0
            self._last_timing_text = ""
            self._refresh_timing(0.0, None)
            self._tray_update(0, "开始处理")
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
            st = p.get("stats") or {}
            self._refresh_timing(ratio, st)
            self._tray_update(pr, str(p.get("msg") or ""))
            merging = bool(self._merge_running)
            step = pr // 20
            milestone = merging and step > getattr(self, "_merge_step", -1)
            if merging and not milestone:
                # 合并时多数进度只更新画面，不发无障碍事件：
                # 否则读屏会每几秒念一次百分比，几千个文件一路念下来很吵。
                u32.SendMessageW(self.hwnds[ID["progress"]], 0x0402, pr, 0)
            else:
                # 标准进度条事件：读屏据此播报百分比或发出随进度升高的提示音。
                a11y.set_progress(self.hwnds[ID["progress"]], pr)
            set_text(self.hwnds[ID["pct"]], "%d%%" % pr)
            now = time.monotonic()
            if merging:
                if milestone:
                    self._merge_step = step
                    self._last_progress_say = now
                    if 0 < step < 5:
                        self.uia_notify("正在合并，已完成 %d%%" % (step * 20))
                return
            # 百分比文本变化也发标准事件；与播报同频节流，避免逐帧刷屏。
            if now - self._last_progress_say > 4.0:
                notify_a11y(self.hwnds[ID["pct"]], EVENT_OBJECT_NAMECHANGE)
            # 任务详情（总时长/已用/剩余）由 _refresh_timing 统一刷新，
            # 这里不再重复写一遍，避免同一秒内两次 set_text 触发读屏。
            msg = str(p.get("msg") or "")
            # 文本换了（例如「正在读取第 3/8 个文件」）就尽快报一次，
            # 同一句话持续刷新时仍按 4 秒节流，避免逐帧刷屏。
            gap = 1.6 if (msg and msg != self._last_progress_msg) else 4.0
            self._last_progress_msg = msg
            if now - self._last_progress_say > gap:
                self._last_progress_say = now
                self.uia_notify("进度 %d%%。%s" % (pr, msg))
        elif kind == "task_done":
            self._handle_task_done(p)
        elif kind == "merge_begin":
            total = p.get("total", 0)
            title = p.get("title") or ""
            self._merge_step = -1
            # 用界面侧标志而不是 executor.merge_job 判断：合并很快时进度事件
            # 会在 merge_job 清空后才被处理，误判成逐个模式而逐文件朗读。
            self._merge_running = True
            self.refresh_list()
            self._sync_controls()
            self.set_status("开始合并：%d 个文件合成《%s》。" % (total, title),
                            announce=True)
            self.log_msg("[合并] 开始，共 %d 个文件，书名《%s》" % (total, title))
        elif kind == "merge_done":
            self._handle_merge_done(p)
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
        # 有读屏时内置播报已静音，把完整三步信息交给读屏，保证读屏用户听到
        # 的内容与内置播报一致，且不会两个声音重叠。
        self.set_status(state)
        self.announce(text, builtin=False)
        self.log_msg("[结果] " + state)
        # 每一条任务结束（成功、失败、跳过、取消、需要密码）都发系统通知；
        # 中途完成的每一条单独通知，不必等到整条队列结束。
        self._notify_task(t, idx)
        el = (time.time() - self._task_started_at) if self._task_started_at else 0.0
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        self._set_detail("本任务用时 %s｜整队已用 %s" % (
            core.fmt_duration(el), core.fmt_duration(run_el)))
        self._last_elapsed = None
        self._last_remaining = None
        self._tray_update(100, "任务 %d 完成：%s" % (idx + 1, speech.result_text(t)))
        self._sync_controls()

    def _notify_task(self, t, idx):
        # 合并模式可能一次吞掉上千个文件，逐文件弹通知会刷屏、拖慢合并；
        # 合并只在 merge_done 里统一通知一次，这里直接跳过。
        if self._merge_running:
            return
        name = Path(t.source).name
        total = self.manager.count()
        head = "第 %d/%d 个" % (idx + 1, total)
        status = t.status
        if status == "done":
            title = "转换完成"
            body = "%s %s → %s" % (head, name,
                                   Path(t.output).name if t.output else "已输出")
        elif status == "skipped":
            title = "已跳过"
            body = "%s %s：输出文件已存在，按跳过处理" % (head, name)
        elif status == "cancelled":
            title = "转换已取消"
            body = "%s %s 已取消" % (head, name)
        else:
            title = "转换失败"
            body = "%s %s：%s" % (head, name, t.error or "未知原因")
        self._toast(title, body)
        # 有读屏时系统通知已会被朗读，这里再发一次无障碍通知会读两遍；
        # 没有读屏时补一条通知事件，保证「系统通知 + 无障碍播报」两条通道。
        if not self.speech.external_reader:
            try:
                self.uia_notify("%s：%s" % (title, body), msaa=False)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:4857")

    def _handle_merge_done(self, p):
        """合并结束：播报输出路径、章节数、封面情况与失败文件。"""
        self._merge_running = False
        res = p.get("result")
        ok = bool(p.get("ok"))
        err = p.get("error") or ""
        stopped = bool(p.get("stopped"))
        a11y.set_progress(self.hwnds[ID["progress"]], 100)
        set_text(self.hwnds[ID["pct"]], "100%")
        if ok and res is not None:
            text = merge.report_text(res)
            text += "按 Ctrl+Shift+O 或点「打开文件夹」可打开保存位置。"
            self.speech.say(text)
            self.set_status(text)
            self.announce(text, builtin=False)
            self.log_msg("[合并结果] " + text)
            for name, why in (res.failed or []):
                self.log_msg("[跳过] %s：%s" % (name, why))
            for w in (res.warnings or [])[:8]:
                self.log_msg("[提示] " + w)
            book = get_text(self.hwnds[ID["title"]]).strip() or merge.DEFAULT_TITLE
            body = "《%s》共 %d 章 → %s" % (
                book, res.chapters,
                Path(res.output).name if res.output else "已输出")
            if res.failed:
                body += "；跳过 %d 个文件" % len(res.failed)
            self._toast("合并完成", body)
        elif stopped:
            text = "合并已停止，未生成输出文件。"
            self.speech.say(text)
            self.set_status(text, announce=True)
            self.log_msg("[合并] " + text)
            self._toast("合并已停止", "未生成输出文件")
        else:
            text = "合并失败：%s" % (err or "未知原因")
            self.speech.say(text)
            self.set_status(text, announce=True)
            self.log_msg("[合并失败] " + text)
            self._toast("合并失败", text)
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        out_name = (Path(res.output).name if (ok and res is not None and res.output)
                    else "未生成")
        self._set_detail("合并总用时 %s｜输出：%s" % (
            core.fmt_duration(run_el), out_name))
        self.refresh_list()
        self._sync_controls()

    def _toggle_shutdown_after(self):
        """托盘右键「转换完成后关机」：切换勾选并朗读，队列结束后真正执行。

        倒计时已发起时菜单文案变成「取消自动关机」，此时点击走取消分支。
        """
        if self.tray.shutdown_pending:
            self._cancel_shutdown()
            return
        on = not self.tray.shutdown_after
        self.tray.set_shutdown_after(on)
        state = "已开启" if on else "已关闭"
        msg = "转换完成后关机%s。" % state
        self.set_status(msg, announce=True)
        self.log_msg("[托盘] " + msg)
        if on:
            self.tray.balloon("全部转换任务结束后将自动关机。"
                              "可在通知区域右键再次点击该项取消。",
                              title=core.SUITE_NAME)

    def _shutdown_after_done(self):
        """队列全部结束后：若勾选了「转换完成后关机」，给 60 秒缓冲再关机。

        缓冲期内任何时刻都能在系统托盘右键再次点该项立即取消，避免
        用户误勾或还要看一眼输出目录就被关机。用 shutdown.exe /s /t 60，
        取消走 shutdown.exe /a（两条命令都不弹控制台）。
        """
        if not self.tray.shutdown_after:
            return
        # 一次性：避免队列里后续消息重复触发关机；转入可取消的倒计时状态
        self.tray.set_shutdown_after(False)
        self.tray.set_shutdown_pending(True)
        self.tray.set_tip("电子书阅读器｜转换完成，60 秒后自动关机",
                          "转换完成，60 秒后自动关机；托盘右键可取消")
        msg = "全部转换结束，将在 60 秒后自动关机。要取消，请在通知区域右键点击「转换完成后关机」。"
        self.set_status(msg, announce=True)
        self.log_msg("[关机] " + msg)
        self.tray.balloon(msg, title=core.SUITE_NAME)
        try:
            import subprocess
            subprocess.Popen(
                ["shutdown.exe", "/s", "/t", "60",
                 "/c", "电子书阅读器：转换已完成，60 秒后关机"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000)
        except Exception as e:
            self.log_msg("[关机] 发起关机失败：%s" % e)

    def _cancel_shutdown(self):
        """取消已排定的自动关机（托盘项在倒计时期间点击）。"""
        try:
            import subprocess
            subprocess.Popen(
                ["shutdown.exe", "/a"], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=0x08000000)
            msg = "已取消自动关机。"
        except Exception as e:
            msg = "取消关机失败：%s" % e
        self.tray.set_shutdown_pending(False)
        self.set_status(msg, announce=True)
        self.log_msg("[关机] " + msg)
        self._tray_idle("已取消自动关机")

    def _handle_queue_done(self, p):
        if p.get("merge"):
            self._merge_running = False
            # 合并的结束报告已在 merge_done 里播完，这里只收尾控件状态，
            # 不再重复朗读一遍「成功 1 个任务」。
            self.refresh_list()
            self._sync_controls()
            # TXT 合并也算一批转换任务：同样尊重「转换完成后关机」勾选。
            self._shutdown_after_done()
            return
        self.refresh_list()
        self._sync_controls()
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 100)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4983")
        set_text(self.hwnds[ID["pct"]], "100%")
        msg = speech.compose_summary_speech(p["success"], p["failed"], p["out_dir"])
        if self.manager.count() > 1:
            self._toast("全部任务结束" if not p.get("stopped") else "队列已停止", msg)
        if p.get("stopped"):
            msg = "队列已停止。" + msg
        if p["success"] > 0:
            # 告诉用户去哪儿拿文件：新加的「打开文件夹」入口
            msg += "按 Ctrl+Shift+O 或点「打开文件夹」可打开保存位置。"
        self.speech.say(msg)
        self.set_status(msg, announce=True)
        self.log_msg("[汇总] " + msg)
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        self._set_detail("本次共 %d 个文件｜总用时 %s｜成功 %d｜失败 %d" % (
            self.manager.count(), core.fmt_duration(run_el),
            p["success"], p["failed"]))
        self._tray_idle("队列结束：成功 %d，失败 %d" %
                        (p["success"], p["failed"]))
        # 隐藏状态下任务全部结束，用系统通知告知（读屏也会朗读）。
        if self.tray.hidden:
            self.tray.balloon("转换队列已结束：" + msg,
                              title=core.SUITE_NAME)
        # 用户勾选了「转换完成后关机」：播报完结果后给 60 秒缓冲再关机。
        # 放在最后，确保成功/失败汇总先读给用户听。
        self._shutdown_after_done()


def _handle_hotkey(app, msg):
    """Ctrl 组合键、列表专用键与 Esc 隐藏窗口：在消息分派前拦截。"""
    if msg.message not in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
        return False
    ctrl = bool(win32api.GetKeyState(win32con.VK_CONTROL) & 0x8000)
    shift = bool(win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000)
    alt = bool(win32api.GetKeyState(win32con.VK_MENU) & 0x8000)
    key = msg.wParam
    focus = win32gui.GetFocus()
    on_list = (focus == app.hwnds[ID["queue"]])

    # Esc：主界面随时隐藏窗口到通知区域，后台转换继续，无需开关。
    # Alt+F4、菜单激活、对话框、以及 ComboBox 下拉展开时的 Esc 全部保持原样：
    # 只在主窗口自身收到裸 Esc 时才隐藏。Alt+F4 是 WM_SYSKEYDOWN+VK_F4，
    # 已在消息循环最前面单独处理，这里不会碰到。
    if (key == win32con.VK_ESCAPE and not ctrl and not alt and not shift
            and not app._busy_dialog and not app._menu_active
            and getattr(msg, "hwnd", app.hwnd) == app.hwnd
            and msg.message == win32con.WM_KEYDOWN):
        try:
            # 组合框下拉展开时 Esc 应先收起下拉，不隐藏窗口。
            if focus and win32gui.GetClassName(focus) == "ComboBox":
                if win32gui.SendMessage(focus, 0x0147, 0, 0):  # CB_GETDROPPEDSTATE
                    return False
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:5036")
        app.tray.hide()
        return True
    if ctrl:
        if key == win32con.VK_TAB:
            # Ctrl+Tab / Ctrl+Shift+Tab 循环切换选项卡；切页后把焦点送入
            # 页面主控件，便于读屏用户直接用方向键操作。
            delta = -1 if shift else 1
            idx = (app._cur_page + delta) % len(PAGE_NAMES)
            app._apply_page(idx, keep_tab_focus=False)
            app.set_status("当前选项卡：" + PAGE_NAMES[idx], announce=True)
            return True
        if key == ord("O") and shift:
            app.open_out_dir()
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
    # 标签条上的方向键全部自己处理：切页后焦点留在标签条上，不会被页面里的
    # 编辑框抢走；上下键也不会被对话框管理器当成组内跳转。
    if (not ctrl and not alt and focus
            and focus == app.hwnds[ID["tab"]]
            and key in (win32con.VK_LEFT, win32con.VK_RIGHT,
                        win32con.VK_UP, win32con.VK_DOWN,
                        win32con.VK_HOME, win32con.VK_END)):
        return app.tab_key(key)
    # 裸 Tab / Shift+Tab：自己按系统 Tab 链移动焦点。自绘主窗口上
    # IsDialogMessage 会跳过「章节划分」「书名」「作者」这几处控件，
    # 读屏用户只能靠对象浏览找到它们。
    if key == win32con.VK_TAB and not ctrl and not alt:
        return app.tab_move(-1 if shift else 1)
    # 单选组内的方向键：原生按钮的组切换逻辑在同一批控件上同样失效，
    # 这里补上，与标准对话框一致（←/↑ 上一项，→/↓ 下一项）。
    if (not ctrl and not alt and focus
            and key in (win32con.VK_UP, win32con.VK_DOWN,
                        win32con.VK_LEFT, win32con.VK_RIGHT)):
        try:
            st = win32gui.GetWindowLong(focus, -16) & 0xFFFFFFFF
        except Exception:
            st = 0
        if (st & 0xF) == win32con.BS_AUTORADIOBUTTON:
            step = 1 if key in (win32con.VK_DOWN, win32con.VK_RIGHT) else -1
            if app.radio_step(focus, step):
                return True
    if alt and on_list and key in (win32con.VK_UP, win32con.VK_DOWN):
        # Alt+向上 / Alt+向下：与「上移」「下移」按钮等效，纯键盘也能排序
        app.move_selected(-1 if key == win32con.VK_UP else 1)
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
    return _uic.check_os_support()


def pump_message(app, msg):
    """处理消息队列中的一条消息；返回 True 表示该退出消息循环。

    3.0 合并版在同一个进程里同时跑阅读器与转换界面两个窗口，主循环
    按消息所属窗口把消息交给对应的 pump_message；单独启动本文件时
    main() 仍调用同一个函数，键盘与无障碍行为完全不变。
    """
    user32 = ctypes.windll.user32
    # Alt+F4 是系统级关闭快捷键，必须在菜单模式判断之前处理：菜单模式
    # 的嵌套消息循环会吞掉 F4。显式投递 WM_CLOSE 走与「文件 → 退出」
    # 相同的清理路径（保存队列、取消未开始任务、释放资源）。
    if (msg.message == win32con.WM_SYSKEYDOWN
            and msg.wParam == win32con.VK_F4
            and (win32api.GetKeyState(win32con.VK_MENU) & 0x8000)):
        win32gui.PostMessage(app.hwnd, win32con.WM_CLOSE, 0, 0)
        return False
    # 菜单模式：跳过对话框管理器，由系统菜单处理方向键、回车与 Esc。
    # 除窗口过程记录的标志外，再按系统线程状态判定，避免标志残留或漏收。
    if app._menu_active or in_menu_mode(app.hwnd):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
        return False
    # Alt / F10 交给系统默认窗口过程：DefWindowProc 自行激活标准菜单栏
    # 并维护 Alt 键状态，Alt+F4 才能由系统生成 SC_CLOSE 正常退出。
    # 跳过 IsDialogMessageW（会消费该消息），不再手动注入 SC_KEYMENU。
    if ((msg.message == win32con.WM_SYSKEYDOWN
         and msg.wParam == win32con.VK_MENU)
            or (msg.message == win32con.WM_KEYDOWN
                and msg.wParam == win32con.VK_F10)):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
        return False
    if (msg.message == win32con.WM_KEYDOWN
            and msg.wParam == win32con.VK_F1):
        win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND, MID["help_doc"], 0)
        return False
    if _handle_hotkey(app, msg):
        return False
    # 裸 Tab / Shift+Tab：进入对话框管理器前快照单选状态并标记导航中，
    # 返回后恢复。避免 BS_AUTORADIOBUTTON 在焦点落到组首时自我勾选，
    # 把用户用左右光标选好的模式顶回默认项（详见 _restore_after_tab）。
    tab_key = (msg.message == win32con.WM_KEYDOWN
               and msg.wParam == win32con.VK_TAB)
    if tab_key:
        app._tab_nav_active = True
        app._tab_radio_before = {
            c: (win32gui.SendMessage(app.hwnds[c], BM_GETCHECK, 0, 0) == 1)
            for c in app._radio_cids if c in app.hwnds
        }
    if not user32.IsDialogMessageW(app.hwnd, ctypes.byref(msg)):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    if tab_key:
        app._restore_after_tab()
    return False


def main():
    if not _check_os_support():
        return
    # 桌面快捷方式 / 开始菜单回车：若已有实例（尤其是被 Esc 隐藏到托盘的），
    # 把它的窗口恢复出来并退出本次启动，不新开第二个窗口、不打断后台转换。
    # 带文件路径参数时保持原行为（资源管理器右键「转换」要加入队列）。
    incoming = [a for a in sys.argv[1:]
                if a and os.path.isfile(a) and Path(a).suffix.lower() in core.INPUT_EXTS]
    if not incoming and tray.forward_to_existing("MoxiangToolNativeGUI"):
        return
    enable_dpi_awareness()
    app = NativeApp()
    # 资源管理器右键「通过电子书阅读器转换」会把文件路径作为命令行参数传入，
    # 启动时直接加入任务队列，无需用户再手动添加。
    if incoming:
        app._add(incoming)
    else:
        app._tray_idle("就绪")
    user32 = ctypes.windll.user32
    msg = MSGSTRUCT()
    while True:
        r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if r in (0, -1):
            break
        if pump_message(app, msg):
            break

if __name__ == "__main__":
    try:
        main()
    except Exception:
        NativeApp._crash_log("[main] " + traceback.format_exc())
