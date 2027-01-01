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
import moxiang_native_queue as _nqm
import moxiang_native_phone as _nph
import moxiang_native_fileio as _nfi
import moxiang_native_list as _nls
import moxiang_native_controls as _nct
import moxiang_native_queueops as _nqo
import moxiang_native_addfiles as _nad
import moxiang_native_help as _nhp
import moxiang_native_uihelpers as _nui
import moxiang_native_nav as _nnv
import moxiang_native_window as _nwd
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
    "batch": 1020,          # 3.6.20 整批项目数与总时间（只读文本）
    "tasksum": 1021,        # 3.6.27 转换进行中唯一可聚焦的统一进度摘要（对齐托盘）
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

# 3.6.27：任务页只有「任务进度」统一摘要行（tasksum）可聚焦，且仅在转换任务
# 进行中显示并进入 Tab 链；进度百分比/任务详情/状态提示/整批进度恢复为普通
# 只读文本，不占 Tab 停靠位，也不响应上下光标键。
TASK_SUMMARY_KEYS = ("tasksum",)
TASK_SUMMARY_CIDS = frozenset(ID[k] for k in TASK_SUMMARY_KEYS)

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
    "set_promo_dryrun": 5058,   # 网文推广清理干跑核对报告
    "set_promo_result": 5059,   # 查看当前书推广清理结果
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
    "通知区域：Win+B 选中「墨香电子书」图标，回车或双击恢复窗口；"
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
    _uic.notify_a11y(hwnd, event, "moxiang_gui_native.py:334")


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
    _uic.set_text(hwnd, text, "moxiang_gui_native.py:414")


def get_text(hwnd):
    return _uic.get_text(hwnd, "native", "moxiang_gui_native.py:431")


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
    转发到唯一的「墨香电子书」托盘；同时把当前任务进度交给主界面工具栏，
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
            # 3.6.20：托盘菜单状态行已带整批时长，且每秒刷新；主界面工具栏
            # 只拿原来的精简「书名/百分比/队列」句，避免状态栏被逐秒改写、
            # 读屏跟着每秒念一长句（托盘与网页仍显示完整整批信息）。
            line = (self._last_line or self._last_text).split("｜整批")[0]
            try:
                cb(self.running, self.paused, line)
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
    # 3.6.20 底部新增「整批进度」一行，窗口高度相应加 50，避免新行被客户区裁掉。
    WIN_W, WIN_H = 1040, 930
    TXT_HIDE_SHIFT = 134         # TXT 时书名行 + 封面组整块消失，下方行上移这么多

    def __init__(self):
        _diag.mark("native.__init__ start")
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
        # 3.6.26：键盘焦点停在进度详情行时的浅色底高亮；高对比度交还系统。
        if not self._hc:
            _lum = ((self._win_color & 0xFF) + ((self._win_color >> 8) & 0xFF)
                    + ((self._win_color >> 16) & 0xFF))
            self._hl_color = 0x00FFE5CC if _lum > 380 else ACCENT
            self._hl_text = UI_TEXT if _lum > 380 else 0x00FFFFFF
            self._br_hl = _gdi.CreateSolidBrush(self._hl_color) & 0xFFFFFFFF
        else:
            self._hl_color = 0
            self._hl_text = 0
            self._br_hl = 0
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
        _diag.mark("native.before QueueManager")
        self.manager = mq.QueueManager()
        _diag.mark("native.after QueueManager")
        # 上一轮手机中转产物的清理改为随手机网关在后台启动前执行：
        # 大文件删除可能耗时数秒，绝不能阻塞启动（见 start_deferred）。
        self._phone_cleanup = {}
        self.speech = speech.SpeechEngine(self.manager.settings.get("speech", True))
        _diag.mark("native.after speech")
        self.executor = mq.QueueExecutor(self.manager, self._emit,
                                         self._request_conflict,
                                         perf_provider=self.current_perf)
        # 3.6.29：启动时队列里已有的待处理任务（上次退出时没转完 / 被中断的），
        # 记下 tid，窗口就绪后由定时器 4 自动继续转换。
        self._resume_tids = {t.tid for t in self.manager.tasks
                             if t.status in ("pending", "encrypted")}
        _diag.mark("native.after executor")
        self.pages = [[], []]
        self._cur_page = -1
        self.hmenu = None
        self._acc_bufs = []
        self.hwnd_tip = 0
        self._acc_svc = None
        self._tab_text_bufs = []
        self._menuh = 0
        self._focus_cid = 0
        # 3.6.27：统一任务摘要行当前是否显示（仅转换任务进行中为 True）。
        self._summary_active = False
        self._task_summary_text = ""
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
        _diag.mark("native.window done")
        self._build_fonts()
        # 先建立菜单栏，取得菜单栏高度，控件创建时统一下移
        self._refresh_menus()
        self._menuh = u32.GetSystemMetrics(15)   # SM_CYMENU
        self._build_controls()
        _diag.mark("native.controls done")
        self._reflow()
        self._restore_merge_ui()
        self._apply_page(0)
        self.refresh_list()
        self._sync_controls()
        self._center()
        _diag.mark("native.ready done")
        u32.SetTimer(self.hwnd, 1, 150, None)
        u32.SetTimer(self.hwnd, 2, 160, None)
        # 启动后 4 秒再做一次自动检查更新（只查一次，设置里可关闭）
        u32.SetTimer(self.hwnd, 3, 4000, None)
        # 3.6.29：有上次未完成的任务时，稍等窗口就绪后自动继续转换。
        if getattr(self, "_resume_tids", None):
            u32.SetTimer(self.hwnd, 4, 900, None)
        ctypes.windll.shell32.DragAcceptFiles(self.hwnd, True)
        # 通知区域图标：Esc 隐藏窗口后后台继续转换，托盘实时显示进度。
        # 主菜单已由 _refresh_menus 建好，托盘菜单会按当前菜单逐项复制。
        if getattr(self, "_suite_mode", False):
            # 3.0 合并版：只有一个托盘图标（墨香电子书），转换界面用代理转发。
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
            gbind.start_deferred(
                self._gw_binding,
                cleanup=lambda: mq.cleanup_phone_artifacts(self.manager.settings),
                on_error=lambda e: self.log_msg(
                    "[手机网关] 接入失败：%s" % str(e)[:100]))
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
        return _nwd._NativeWindowMixin.suite_show(self)

    def _suite_hide(self):
        return _nwd._NativeWindowMixin._suite_hide(self)

    def _suite_exit_app(self):
        return _nwd._NativeWindowMixin._suite_exit_app(self)

    def _lan_notify(self):
        return _nwd._NativeWindowMixin._lan_notify(self)


    # ---------------- 窗口 ----------------
    def _build_window(self):
        _diag.mark("native._build_window enter")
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
        _diag.mark("native.before CreateWindowEx")
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_CONTROLPARENT, "MoxiangToolNativeGUI",
            CONVERTER_WINDOW_TITLE,
            win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VSCROLL |
            (0 if getattr(self, "_suite_mode", False) else win32con.WS_VISIBLE),
            x, y, w, h, 0, 0, hInst, None)
        # 品牌化标题栏：明眼人一眼识别这是「墨香」软件；高对比度下跳过，
        # 交还系统配色（尊重无障碍设置）。纯视觉、不改控件/焦点/Tab/读屏树。
        _diag.mark("native.after CreateWindowEx")
        try:
            apply_titlebar_brand(self.hwnd, self._hc)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:874")
        _diag.mark("native.after titlebar brand")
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
        return _nwd._NativeWindowMixin._rect_visible(self, x, y, w, h)

    def _build_fonts(self):
        return _nwd._NativeWindowMixin._build_fonts(self)

    def _apply_font_all_reflow(self):
        return _nwd._NativeWindowMixin._apply_font_all_reflow(self)

    def _apply_font_all(self):
        return _nwd._NativeWindowMixin._apply_font_all(self)

    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0, font=None, tabstop=True, page=None,
             static_tab=False):
        return _nwd._NativeWindowMixin._ctl(self, cls, text, x, y, w, h, cid, style, ex, font, tabstop, page,
                                           static_tab)


    def _label(self, text, x, y, w, h=22, page=None, cid=None, focusable=False):
        """只读文本。focusable=True 时进入 Tab 链，可用键盘聚焦朗读（3.6.26）。"""
        if focusable:
            return self._ctl("Static", text, x, y, w, h, cid or _auto_id(),
                             win32con.SS_LEFT, font=self.f_small,
                             tabstop=True, page=page, static_tab=True)
        return self._ctl("Static", text, x, y, w, h, cid or _auto_id(),
                         win32con.SS_LEFT, font=self.f_small,
                         tabstop=False, page=page)

    def _button(self, text, x, y, w, cid, page=None, h=32, big=False):
        return self._ctl("Button", text, x, y, w, h, cid,
                         win32con.BS_PUSHBUTTON,
                         font=self.f_big if big else self.f_base, page=page)

    def _checkbox(self, text, x, y, w, cid, page=None, checked=False):
        return _nui._NativeUiHelpersMixin._checkbox(self, text, x, y, w, cid, page, checked)

    def _combo(self, items, x, y, w, cid, page=None, selected=0, h=180):
        return _nui._NativeUiHelpersMixin._combo(self, items, x, y, w, cid, page, selected, h)

    def _groupbox(self, text, x, y, w, h, cid, page=None):
        return _nui._NativeUiHelpersMixin._groupbox(self, text, x, y, w, h, cid, page)

    def _radio(self, text, x, y, w, cid, page=None, checked=False, group_first=False):
        return _nui._NativeUiHelpersMixin._radio(self, text, x, y, w, cid, page, checked, group_first)

    def _fix_radio_group(self, first_cid, other_cids):
        return _nui._NativeUiHelpersMixin._fix_radio_group(self, first_cid, other_cids)

    def _radio_checked(self, cid):
        return _nui._NativeUiHelpersMixin._radio_checked(self, cid)

    def _set_radio(self, cid, on):
        return _nui._NativeUiHelpersMixin._set_radio(self, cid, on)

    def is_checked(self, cid):
        return _nui._NativeUiHelpersMixin.is_checked(self, cid)


    def _ensure_tip(self):
        return _uic.ensure_tooltip(self, u32)

    def _annotate(self, hwnd, name, help_text, shortcut):
        return _nui._NativeUiHelpersMixin._annotate(self, hwnd, name, help_text, shortcut)

    def set_acc(self, cid, name=None, help_text=None, shortcut=None):
        return _nui._NativeUiHelpersMixin.set_acc(self, cid, name, help_text, shortcut)

    def uia_notify(self, text, msaa=True):
        return _nui._NativeUiHelpersMixin.uia_notify(self, text, msaa)

    def _build_tab(self):
        return _nui._NativeUiHelpersMixin._build_tab(self)

    def _tab_custom_draw(self, lparam):
        return _nui._NativeUiHelpersMixin._tab_custom_draw(self, lparam)

    def _apply_page(self, idx, keep_tab_focus=None):
        return _nui._NativeUiHelpersMixin._apply_page(self, idx, keep_tab_focus)

    def _reflow(self):
        return _nui._NativeUiHelpersMixin._reflow(self)

    def _repaint_tab_strip(self):
        return _nui._NativeUiHelpersMixin._repaint_tab_strip(self)

    def _sync_scrollbar(self, view_h):
        return _nui._NativeUiHelpersMixin._sync_scrollbar(self, view_h)

    def _scroll_to(self, pos):
        return _nui._NativeUiHelpersMixin._scroll_to(self, pos)

    def _ensure_focus_visible(self):
        return _nui._NativeUiHelpersMixin._ensure_focus_visible(self)

    def _radio_group_first(self, h):
        return _nui._NativeUiHelpersMixin._radio_group_first(self, h)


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
        return _nnv._NativeNavMixin._radio_pick(self, h)

    def _tab_anchor(self, focus):
        return _nnv._NativeNavMixin._tab_anchor(self, focus)

    def tab_move(self, delta):
        return _nnv._NativeNavMixin.tab_move(self, delta)

    def tab_key(self, key):
        return _nnv._NativeNavMixin.tab_key(self, key)

    def radio_step(self, h, step):
        return _nnv._NativeNavMixin.radio_step(self, h, step)

    def task_summary_step(self, delta):
        return _nnv._NativeNavMixin.task_summary_step(self, delta)

    def _on_resize(self):
        return _nnv._NativeNavMixin._on_resize(self)

    def _place_tab_bar(self, idx):
        return _nnv._NativeNavMixin._place_tab_bar(self, idx)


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
                     help_text="可直接键入图片路径。")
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
                     help_text="共 %d 种输出格式；" % len(FORMAT_KEYS) +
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
                     help_text="转换结果写入此目录；可直接键入路径。")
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
        # 3.6.27：四行进度详情恢复为普通只读文本，不进入 Tab 链、不接收焦点；
        # 转换任务进行中由单独的「任务进度」统一摘要行（对齐托盘提示）提供唯一
        # 一个可聚焦的进度读数。
        self._label("0%", 834, 656, 80, page=P, cid=I["pct"])
        self._label("总计 -- 页｜已用 --:--｜剩余 --:--", 24, 684, 980,
                    page=P, cid=I["detail"])
        self.set_acc(I["progress"], name="转换进度",
                     help_text="进度条：显示当前任务处理进度百分比。")
        self.set_acc(I["pct"], name="进度百分比",
                     help_text="只读文本：显示当前完成百分比。")
        self.set_acc(I["detail"], name="任务详情",
                     help_text="只读文本：显示总页数、总时长、已用时间与剩余时间。")
        self._ctl("Static", "", 24, 710, 980, 58, I["status"],
                  win32con.SS_LEFT, win32con.WS_EX_STATICEDGE,
                  font=self.f_small, tabstop=False, page=P)
        self.set_acc(I["status"], name="状态提示",
                     help_text="只读状态栏，显示当前操作与执行结果")
        # 3.6.20 整批进度：总项目数、已完成数、整批已用、预计总时长与剩余；
        # 与任务详情分开，单文件「总时长 / 已用 / 剩余」文案原样不变。
        self._label("整批共 0 个项目｜整批已用 0 秒｜预计总时长 估算中",
                    24, 774, 980, 26, page=P, cid=I["batch"])
        self.set_acc(I["batch"], name="整批进度",
                     help_text="只读文本：显示整批共几个项目、已完成几个、整批已用时间、预计总时长与剩余时间。")
        # 3.6.27：转换进行中才显示的唯一可聚焦摘要行，文字与托盘提示同源；
        # 与任务详情行同位置，空闲时隐藏（不占 Tab 停靠位），恢复显示任务详情行。
        self._label("", 24, 684, 980, page=P, cid=I["tasksum"], focusable=True)
        win32gui.ShowWindow(self.hwnds[I["tasksum"]], win32con.SW_HIDE)
        self.set_acc(I["tasksum"], name="任务进度",
                     help_text="只读文本：转换任务进行中显示与托盘提示相同的统一进度摘要"
                               "（正在转换的文件名、百分比、队列序号、已用与剩余时间、"
                               "当前处理详情与整批进度）；此时可按上下光标键聚焦朗读。"
                               "没有任务在转换时不显示，也不进入 Tab 顺序。")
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
        return _nnv._NativeNavMixin._raise_tab_strip(self)

    def _restore_merge_ui(self):
        return _nnv._NativeNavMixin._restore_merge_ui(self)

    def _save_merge_settings(self):
        return _nnv._NativeNavMixin._save_merge_settings(self)

    def _worker_labels(self):
        return _nnv._NativeNavMixin._worker_labels(self)

    def _center(self):
        return _nnv._NativeNavMixin._center(self)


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
        stopping = bool(running and getattr(self.executor, "stop_requested", False))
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
             grayed=not running or stopping or paused)
        item(tm, MID["task_resume"], "继续(&R)",
             grayed=not running or stopping or not paused)
        item(tm, MID["task_stop"], "正在停止…" if stopping else "停止(&T)",
             grayed=not running or stopping)
        item(tm, MID["task_cancel"], "取消未开始任务(&C)",
             grayed=not running or stopping or pending == 0)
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
        item(sm, MID["set_promo_dryrun"], "网文推广清理干跑核对(&N)…")
        item(sm, MID["set_promo_result"], "查看推广清理结果(&R)…")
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
            if msg == win32con.WM_CLOSE:
                if getattr(self, "_suite_mode", False):
                    self._suite_hide()
                    return 0
                # 3.6.27：独立转换窗口退出时，仍有转换任务在进行则先二次确认。
                if (self.is_conversion_active()
                        and not getattr(self, "_exit_confirmed", False)):
                    if not self._confirm_exit_while_converting():
                        return 0
                    self._exit_confirmed = True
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
                    # 3.6.27：键盘焦点停在「任务进度」统一摘要行时，整行用浅色底标出焦点位置。
                    if (msg == WM_CTLCOLORSTATIC_MSG and self._br_hl
                            and ctl == win32gui.GetFocus()
                            and win32gui.GetDlgCtrlID(ctl) in TASK_SUMMARY_CIDS):
                        gdi.SetBkColor(wparam, self._hl_color)
                        gdi.SetTextColor(wparam, self._hl_text)
                        return self._br_hl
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
                elif wparam == 4:
                    u32.KillTimer(hwnd, 4)
                    self._auto_resume_pending()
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
                    u32.KillTimer(hwnd, 4)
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
        return _nad._NativeAddFilesMixin._check_focus(self)

    def _focus(self, cid):
        return _nad._NativeAddFilesMixin._focus(self, cid)

    def _restore_after_tab(self):
        return _nad._NativeAddFilesMixin._restore_after_tab(self)

    def _combo_index(self, cid):
        return _nad._NativeAddFilesMixin._combo_index(self, cid)

    def _combo_text(self, cid):
        return _nad._NativeAddFilesMixin._combo_text(self, cid)

    def _combo_key(self, cid):
        return _nad._NativeAddFilesMixin._combo_key(self, cid)

    def current_perf(self):
        return _nad._NativeAddFilesMixin.current_perf(self)

    def set_status(self, text, announce=False):
        return _nad._NativeAddFilesMixin.set_status(self, text, announce)

    def announce(self, text, builtin=True):
        return _nad._NativeAddFilesMixin.announce(self, text, builtin)

    def log_msg(self, msg):
        return _nad._NativeAddFilesMixin.log_msg(self, msg)


    # ---------------- 任务列表 ----------------
    def _subclass_queue(self, hwnd):
        return _nls._NativeListMixin._subclass_queue(self, hwnd)


    @staticmethod
    def _pt_from_lparam(lp):
        v = int(lp)
        return (v & 0xFFFF, (v >> 16) & 0xFFFF)

    def _item_from_point(self, lp):
        return _nls._NativeListMixin._item_from_point(self, lp)

    def _lb_proc_impl(self, hwnd, msg, wp, lp):
        return _nls._NativeListMixin._lb_proc_impl(self, hwnd, msg, wp, lp)

    def _move_one(self, from_idx, to_idx):
        return _nls._NativeListMixin._move_one(self, from_idx, to_idx)

    def _restore_drag_display(self):
        return _nls._NativeListMixin._restore_drag_display(self)

    def _refresh_status_idle(self):
        return _nls._NativeListMixin._refresh_status_idle(self)


    # ---------------- 时长统计 ----------------
    def _begin_timing(self):
        return _nls._NativeListMixin._begin_timing(self)

    def _queue_counts(self):
        return _nls._NativeListMixin._queue_counts(self)

    def _task_timing(self, ratio, stats):
        return _nls._NativeListMixin._task_timing(self, ratio, stats)

    def _set_detail(self, text):
        return _nls._NativeListMixin._set_detail(self, text)

    def _set_batch_detail(self, text):
        return _nls._NativeListMixin._set_batch_detail(self, text)

    def _refresh_timing(self, ratio=None, stats=None):
        return _nls._NativeListMixin._refresh_timing(self, ratio, stats)

    def _select_only(self, idx):
        return _nls._NativeListMixin._select_only(self, idx)

    def _announce_order(self, idx, text):
        return _nls._NativeListMixin._announce_order(self, idx, text)

    def move_selected(self, delta):
        return _nls._NativeListMixin.move_selected(self, delta)

    def refresh_list(self):
        return _nls._NativeListMixin.refresh_list(self)

    def _selected_indices(self):
        return _nls._NativeListMixin._selected_indices(self)

    def select_all(self):
        return _nls._NativeListMixin.select_all(self)

    def _announce_selected(self):
        return _nls._NativeListMixin._announce_selected(self)


    def _enable(self, cid, on):
        return _nct._NativeControlsMixin._enable(self, cid, on)

    def _merge_checked(self):
        return _nct._NativeControlsMixin._merge_checked(self)

    def _radio_enabled(self, cid):
        return _nct._NativeControlsMixin._radio_enabled(self, cid)

    def _split_mode(self):
        return _nct._NativeControlsMixin._split_mode(self)

    def _cover_mode(self):
        return _nct._NativeControlsMixin._cover_mode(self)

    def _sync_controls(self):
        return _nct._NativeControlsMixin._sync_controls(self)

    def is_conversion_active(self):
        return _nct._NativeControlsMixin.is_conversion_active(self)

    def _confirm_exit_while_converting(self):
        return _nct._NativeControlsMixin._confirm_exit_while_converting(self)

    def _set_task_summary(self, text):
        return _nhp._NativeHelpMixin._set_task_summary(self, text)

    def _clear_task_summary(self):
        return _nhp._NativeHelpMixin._clear_task_summary(self)

    def _sync_task_summary_visibility(self):
        return _nhp._NativeHelpMixin._sync_task_summary_visibility(self)

    def _record_shift_rows(self):
        return _nct._NativeControlsMixin._record_shift_rows(self)

    def _image_only_list(self):
        return _nct._NativeControlsMixin._image_only_list(self)

    def _layout_meta_visibility(self, txt=None, merge_on=None, fmt=None, image_only=None):
        return _nct._NativeControlsMixin._layout_meta_visibility(self, txt, merge_on, fmt, image_only)

    def _sync_merge_controls(self):
        return _nct._NativeControlsMixin._sync_merge_controls(self)


    # ---------------- 合并参数 ----------------
    def _on_split_changed(self, kind):
        return _nct._NativeControlsMixin._on_split_changed(self, kind)

    def _on_cover_changed(self, kind):
        return _nct._NativeControlsMixin._on_cover_changed(self, kind)

    def _get_open_image(self, title):
        return _nct._NativeControlsMixin._get_open_image(self, title)

    def pick_cover(self, silent=False):
        return _nct._NativeControlsMixin.pick_cover(self, silent)

    def _clear_cover_preview(self):
        return _nct._NativeControlsMixin._clear_cover_preview(self)

    def _update_cover_preview(self, path, announce=True):
        return _nct._NativeControlsMixin._update_cover_preview(self, path, announce)


    # ---------------- Windows 系统通知 ----------------
    def _toast(self, title, body):
        return _nad._NativeAddFilesMixin._toast(self, title, body)

    def _toast_worker(self):
        return _nad._NativeAddFilesMixin._toast_worker(self)

    def add_files(self):
        return _nad._NativeAddFilesMixin.add_files(self)

    def add_folder(self):
        return _nad._NativeAddFilesMixin.add_folder(self)

    def paste_paths(self):
        return _nad._NativeAddFilesMixin.paste_paths(self)

    def _on_dropfiles(self, hdrop):
        return _nad._NativeAddFilesMixin._on_dropfiles(self, hdrop)

    def _clipboard_paths(self):
        return _nad._NativeAddFilesMixin._clipboard_paths(self)

    def _insert_at(self):
        return _nad._NativeAddFilesMixin._insert_at(self)

    def _focus_new(self, start, count):
        return _nad._NativeAddFilesMixin._focus_new(self, start, count)

    def _add(self, paths):
        return _nad._NativeAddFilesMixin._add(self, paths)


    def open_phone_connect(self):
        return _nph._NativePhoneMixin.open_phone_connect(self)

    def open_phone_upload(self):
        return _nph._NativePhoneMixin.open_phone_upload(self)

    def _after_phone_upload(self, dlg):
        return _nph._NativePhoneMixin._after_phone_upload(self, dlg)

    def open_phone_convert(self):
        return _nph._NativePhoneMixin.open_phone_convert(self)

    def _after_phone_convert(self, dlg):
        return _nph._NativePhoneMixin._after_phone_convert(self, dlg)

    def _on_lan_files(self):
        return _nph._NativePhoneMixin._on_lan_files(self)


    def proofread_selected(self):
        return _nqo._NativeQueueOpsMixin.proofread_selected(self)

    def remove_selected(self):
        return _nqo._NativeQueueOpsMixin.remove_selected(self)

    def clear_queue(self):
        return _nqo._NativeQueueOpsMixin.clear_queue(self)

    def choose_mode(self, mode):
        return _nqo._NativeQueueOpsMixin.choose_mode(self, mode)

    def apply_format_all(self):
        return _nqo._NativeQueueOpsMixin.apply_format_all(self)

    def apply_format_selected(self):
        return _nqo._NativeQueueOpsMixin.apply_format_selected(self)

    def format_dialog(self):
        return _nqo._NativeQueueOpsMixin.format_dialog(self)

    def set_default_format(self, fmt):
        return _nqo._NativeQueueOpsMixin.set_default_format(self, fmt)

    def set_queue_format(self, fmt):
        return _nqo._NativeQueueOpsMixin.set_queue_format(self, fmt)

    def _confirm_epub_repair(self, fmt):
        return _nqo._NativeQueueOpsMixin._confirm_epub_repair(self, fmt)

    def start_queue(self, retry_only=False, auto=False):
        return _nqo._NativeQueueOpsMixin.start_queue(self, retry_only, auto)

    def _auto_resume_pending(self):
        return _nqo._NativeQueueOpsMixin._auto_resume_pending(self)

    def _merge_title(self):
        return _nqo._NativeQueueOpsMixin._merge_title(self)

    def _default_merge_name(self):
        return _nqo._NativeQueueOpsMixin._default_merge_name(self)

    def _auto_fill_merge_name(self, force=False):
        return _nqo._NativeQueueOpsMixin._auto_fill_merge_name(self, force)

    def _on_name_changed(self, h):
        return _nqo._NativeQueueOpsMixin._on_name_changed(self, h)

    def _merge_filename(self):
        return _nqo._NativeQueueOpsMixin._merge_filename(self)

    def _merge_spec(self):
        return _nqo._NativeQueueOpsMixin._merge_spec(self)

    def start_merge(self):
        return _nqo._NativeQueueOpsMixin.start_merge(self)

    def pause_queue(self):
        return _nqo._NativeQueueOpsMixin.pause_queue(self)

    def resume_queue(self):
        return _nqo._NativeQueueOpsMixin.resume_queue(self)

    def stop_queue(self):
        return _nqo._NativeQueueOpsMixin.stop_queue(self)

    def cancel_pending(self):
        return _nqo._NativeQueueOpsMixin.cancel_pending(self)

    def retry_failed(self):
        return _nqo._NativeQueueOpsMixin.retry_failed(self)

    def _park_focus_after_task_cmd(self):
        return _nqo._NativeQueueOpsMixin._park_focus_after_task_cmd(self)

    def _task_summary_spoken(self, h):
        # 3.6.30：导航模块新增的朗读文本方法必须转发，否则 self 调用会
        # AttributeError 并被无障碍事件里的 try/except 静默吞掉。
        return _nnv._NativeNavMixin._task_summary_spoken(self, h)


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
                    "figure_text": OptionsDialog.CID_FIG,
                    "web_promo": OptionsDialog.CID_WEB_PROMO,
                    "gpu": OptionsDialog.CID_GPU,
                    "fmt": OptionsDialog.CID_FMT}.get(focus)
                   if focus else None),
            lex_fix=s.get("lex_fix", True), deep_fix=s.get("deep_fix", False),
            deep_ready=deep_ready, keep_layout=s.get("keep_layout", False),
            ad_filter=s.get("ad_filter", False), abbyy=s.get("abbyy", False),
            figure_text=s.get("figure_text", False),
            web_promo_clean=s.get("web_promo_clean", False),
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
        s["figure_text"] = bool(res["figure_text"])
        s["web_promo_clean"] = bool(res["web_promo_clean"])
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
        return _nfi._NativeFileioMixin.pick_out(self)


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
        return _nfi._NativeFileioMixin.open_out_dir(self)

    def _openfilename(self, title, filt, multi=False):
        return _nfi._NativeFileioMixin._openfilename(self, title, filt, multi)

    def _get_open_files(self, title):
        return _nfi._NativeFileioMixin._get_open_files(self, title)

    def _get_folder(self, title):
        return _nfi._NativeFileioMixin._get_folder(self, title)

    def open_promo_dryrun(self):
        return _nfi._NativeFileioMixin.open_promo_dryrun(self)

    def open_promo_result(self):
        return _nfi._NativeFileioMixin.open_promo_result(self)


    # ---------------- 视图 / 字号 ----------------
    def change_font(self, delta):
        return _nhp._NativeHelpMixin.change_font(self, delta)

    def _doc_path(self, name):
        return _nhp._NativeHelpMixin._doc_path(self, name)

    def _open_doc(self, name, title):
        return _nhp._NativeHelpMixin._open_doc(self, name, title)

    def show_help(self):
        return _nhp._NativeHelpMixin.show_help(self)

    def show_keys(self):
        return _nhp._NativeHelpMixin.show_keys(self)

    def show_intro(self):
        return _nhp._NativeHelpMixin.show_intro(self)

    def show_about(self):
        return _nhp._NativeHelpMixin.show_about(self)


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
        elif cid == M["set_promo_dryrun"]:
            self.open_promo_dryrun()
        elif cid == M["set_promo_result"]:
            self.open_promo_result()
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
        return _nhp._NativeHelpMixin.open_donate(self)

    def _auto_check_update(self):
        return _nhp._NativeHelpMixin._auto_check_update(self)

    def _show_update_prompt(self):
        return _nhp._NativeHelpMixin._show_update_prompt(self)

    def check_for_updates(self):
        return _nhp._NativeHelpMixin.check_for_updates(self)

    def _emit(self, kind, **payload):
        return _nhp._NativeHelpMixin._emit(self, kind, **payload)

    def _request_conflict(self, task, targets, event, box):
        return _nhp._NativeHelpMixin._request_conflict(self, task, targets, event, box)

    def _heal_executor(self):
        return _nhp._NativeHelpMixin._heal_executor(self)

    def _poll(self):
        return _nhp._NativeHelpMixin._poll(self)

    def _tray_update(self, pr, detail=''):
        return _nhp._NativeHelpMixin._tray_update(self, pr, detail)

    def _tray_idle(self, text='就绪'):
        return _nhp._NativeHelpMixin._tray_idle(self, text)


    def _handle_msg(self, kind, p):
        return _nqm._NativeQueueMixin._handle_msg(self, kind, p)

    def _handle_conflict(self, p):
        return _nqm._NativeQueueMixin._handle_conflict(self, p)

    def _handle_task_done(self, p):
        return _nqm._NativeQueueMixin._handle_task_done(self, p)

    def _handle_merge_done(self, p):
        return _nqm._NativeQueueMixin._handle_merge_done(self, p)

    def _toggle_shutdown_after(self):
        return _nqm._NativeQueueMixin._toggle_shutdown_after(self)

    def _shutdown_after_done(self):
        return _nqm._NativeQueueMixin._shutdown_after_done(self)

    def _cancel_shutdown(self):
        return _nqm._NativeQueueMixin._cancel_shutdown(self)

    def _handle_queue_done(self, p):
        return _nqm._NativeQueueMixin._handle_queue_done(self, p)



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
    # 3.6.27：任务页只有「任务进度」统一摘要行（转换进行中才显示）可聚焦；
    # 上下光标键分派到 task_summary_step，空闲时直接返回 False 恢复原行为。
    if (not ctrl and not alt and not shift
            and key in (win32con.VK_UP, win32con.VK_DOWN)
            and getattr(app, "_cur_page", 0) == 0):
        if app.task_summary_step(1 if key == win32con.VK_DOWN else -1):
            return True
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
    # 资源管理器右键「通过墨香电子书转换」会把文件路径作为命令行参数传入，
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

_nqm.bind(globals())
_nph.bind(globals())
_nfi.bind(globals())
_nls.bind(globals())
_nct.bind(globals())
_nqo.bind(globals())
_nad.bind(globals())
_nhp.bind(globals())
_nui.bind(globals())
_nnv.bind(globals())
_nwd.bind(globals())
if __name__ == "__main__":
    try:
        main()
    except Exception:
        NativeApp._crash_log("[main] " + traceback.format_exc())
