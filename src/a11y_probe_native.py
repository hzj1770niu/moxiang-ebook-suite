# -*- coding: utf-8 -*-
"""原生 Win32 标准控件无障碍测试窗口，供争渡/NVDA/讲述人等读屏实测对象浏览。"""
import sys
import ctypes
import win32gui
import win32con
import win32api
import commctrl
from ctypes import wintypes

# 用 ctypes 初始化 comctl32（pywin32 的 commctrl 无 InitCommonControls）
class _ICC(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("dwICC", ctypes.c_uint32)]
_icc = _ICC(); _icc.dwSize = ctypes.sizeof(_ICC); _icc.dwICC = 0xFFFF
ctypes.windll.comctl32.InitCommonControlsEx(ctypes.byref(_icc))

hInst = win32gui.GetModuleHandle(None)

# 中文微软雅黑字体
def mkfont(size=16, bold=False):
    gdi = ctypes.windll.gdi32
    gdi.CreateFontW.restype = ctypes.c_void_p
    return gdi.CreateFontW(-size, 0, 0, 0, 700 if bold else 400,
                           0, 0, 0, 0x86, 0, 0, 2, 0, "Microsoft YaHei")

FONT = mkfont(16)
FONTB = mkfont(18, True)

IDS = {
    "label_mode": 2001, "combo_mode": 2002,
    "label_path": 2003, "edit_path": 2004, "btn_browse": 2005,
    "label_fmt": 2006, "combo_fmt": 2007,
    "radio_txt": 2008, "radio_epub": 2009,
    "check_img": 2010,
    "label_queue": 2011, "list_queue": 2012,
    "btn_start": 2013, "btn_pause": 2014, "btn_stop": 2015,
    "label_progress": 2016, "progress": 2017, "pct": 2018,
    "status": 2019,
}

hwnds = {}


# NVDA 私有朗读接口（保留原有增强，不影响通用读屏）
class _SR:
    def __init__(self):
        self.fn = None
        try:
            from pathlib import Path
            dll = Path(__file__).parent / "nvdaControllerClient64.dll"
            if dll.exists():
                lib = ctypes.windll.LoadLibrary(str(dll))
                if lib.nvdaController_testIfRunning() == 0:
                    lib.nvdaController_speakText.argtypes = [ctypes.c_wchar_p]
                    self.fn = lib.nvdaController_speakText
        except Exception:
            pass

    def say(self, text):
        if self.fn:
            try:
                self.fn(text)
            except Exception:
                pass


SR = _SR()


def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_COMMAND:
        cid = win32api.LOWORD(wparam)
        code = win32api.HIWORD(wparam)
        if cid in (IDS["btn_start"], IDS["btn_pause"], IDS["btn_stop"], IDS["btn_browse"]):
            if code in (win32con.BN_CLICKED, 0):
                names = {IDS["btn_start"]: "开始转换", IDS["btn_pause"]: "暂停任务",
                         IDS["btn_stop"]: "停止任务", IDS["btn_browse"]: "浏览路径"}
                set_status("已激活按钮：" + names.get(cid, str(cid)))
        elif cid == IDS["combo_mode"] and code == win32con.CBN_SELCHANGE:
            set_status("工作模式：" + combo_text(IDS["combo_mode"]))
        elif cid == IDS["combo_fmt"] and code == win32con.CBN_SELCHANGE:
            set_status("输出格式：" + combo_text(IDS["combo_fmt"]))
        elif cid == IDS["list_queue"] and code == win32con.LBN_SELCHANGE:
            set_status("队列项：" + list_sel_text(IDS["list_queue"]))
        # 焦点通知：控件获得焦点时朗读名称并通知无障碍树
        if code in (win32con.EN_SETFOCUS, win32con.CBN_SETFOCUS, win32con.LBN_SETFOCUS):
            announce_control(cid)
        return 0
    if msg == win32con.WM_CLOSE:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


FOCUS_LABEL = {
    IDS["combo_mode"]: lambda: "工作模式：" + combo_text(IDS["combo_mode"]) + "，组合框",
    IDS["combo_fmt"]: lambda: "输出格式：" + combo_text(IDS["combo_fmt"]) + "，组合框",
    IDS["edit_path"]: lambda: "文件路径，编辑框：" + win32gui.GetWindowText(hwnds[IDS["edit_path"]]),
    IDS["btn_browse"]: lambda: "浏览路径，按钮",
    IDS["radio_txt"]: lambda: "TXT 纯文本，单选按钮",
    IDS["radio_epub"]: lambda: "EPUB 电子书，单选按钮",
    IDS["check_img"]: lambda: "保留插图，复选框",
    IDS["list_queue"]: lambda: "队列预览，列表框",
    IDS["btn_start"]: lambda: "开始转换，按钮",
    IDS["btn_pause"]: lambda: "暂停任务，按钮",
    IDS["btn_stop"]: lambda: "停止任务，按钮",
    IDS["status"]: lambda: "状态栏，只读编辑框",
}


def announce_control(cid):
    """焦点控件朗读：更新状态栏 + 无障碍事件通知 + NVDA 私有朗读。"""
    label = ""
    if cid in FOCUS_LABEL:
        try:
            label = FOCUS_LABEL[cid]()
        except Exception:
            label = str(cid)
    if label:
        set_status(label)
        # 微软规范：发送焦点与名称变化事件，任何读屏均可响应
        h = hwnds.get(cid, 0)
        if h:
            notify_win_event(0x8005, h)   # EVENT_OBJECT_FOCUS
            notify_win_event(0x800C, h)   # EVENT_OBJECT_NAMECHANGE
        # NVDA 私有朗读（保留增强）
        try:
            SR.say(label)
        except Exception:
            pass


def notify_win_event(event, h):
    try:
        ctypes.windll.user32.NotifyWinEvent(event, h, 0xFFFFFFFC, 0)
    except Exception:
        pass


def set_status(text):
    win32gui.SendMessage(hwnds[IDS["status"]], win32con.WM_SETTEXT, 0, text)


def combo_text(cid):
    h = hwnds[cid]
    i = win32gui.SendMessage(h, win32con.CB_GETCURSEL, 0, 0)
    n = win32gui.SendMessage(h, win32con.CB_GETLBTEXTLEN, i, 0)
    buf = ctypes.create_unicode_buffer(n + 1)
    win32gui.SendMessage(h, win32con.CB_GETLBTEXT, i, buf)
    return buf.value


def list_sel_text(cid):
    h = hwnds[cid]
    i = win32gui.SendMessage(h, win32con.LB_GETCURSEL, 0, 0)
    if i < 0:
        return ""
    n = win32gui.SendMessage(h, win32con.LB_GETTEXTLEN, i, 0)
    buf = ctypes.create_unicode_buffer(n + 1)
    win32gui.SendMessage(h, win32con.LB_GETTEXT, i, buf)
    return buf.value


wc = win32gui.WNDCLASS()
wc.hInstance = hInst
wc.lpszClassName = "MoxiangA11yProbe"
wc.lpfnWndProc = wnd_proc
wc.hbrBackground = win32con.COLOR_WINDOW + 1
wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
try:
    win32gui.RegisterClass(wc)
except win32gui.error:
    pass

hwnd = win32gui.CreateWindowEx(
    win32con.WS_EX_CONTROLPARENT, "MoxiangA11yProbe", "原生控件无障碍测试",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    60, 60, 900, 680, 0, 0, hInst, None)


def ctl(cls, text, x, y, w, h, cid, style=0, ex=0, font=None):
    base = win32con.WS_CHILD | win32con.WS_VISIBLE
    # Static 静态文本不参与 Tab 导航；其余可交互控件加 WS_TABSTOP
    if cls != "Static" and not (style & win32con.WS_DISABLED):
        base |= win32con.WS_TABSTOP
    h = win32gui.CreateWindowEx(
        ex, cls, text, style | base,
        x, y, w, h, hwnd, cid, hInst, None)
    win32gui.SendMessage(h, win32con.WM_SETFONT, int(font or FONT), 1)
    hwnds[cid] = h
    return h


def group(text, x, y, w, h):
    hh = win32gui.CreateWindowEx(
        0, "Button", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_GROUPBOX,
        x, y, w, h, hwnd, 0, hInst, None)
    win32gui.SendMessage(hh, win32con.WM_SETFONT, int(FONT), 1)


# 第1组 模式与格式
group(" 转换设置 ", 20, 16, 860, 110)
ctl("Static", "工作模式：", 40, 52, 100, 26, IDS["label_mode"], win32con.SS_LEFT)
c = ctl("ComboBox", "", 145, 50, 220, 26, IDS["combo_mode"],
        win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL | win32con.WS_TABSTOP)
for t in ["单文件转换", "批量转换", "TXT 合并"]:
    win32gui.SendMessage(c, win32con.CB_ADDSTRING, 0, t)
win32gui.SendMessage(c, win32con.CB_SETCURSEL, 0, 0)
ctl("Static", "输出格式：", 400, 52, 100, 26, IDS["label_fmt"], win32con.SS_LEFT)
c = ctl("ComboBox", "", 505, 50, 200, 26, IDS["combo_fmt"],
        win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL | win32con.WS_TABSTOP)
for t in ["TXT 纯文本", "EPUB 电子书", "PDF 文档"]:
    win32gui.SendMessage(c, win32con.CB_ADDSTRING, 0, t)
win32gui.SendMessage(c, win32con.CB_SETCURSEL, 0, 0)

# 第2组 路径
group(" 文件路径 ", 20, 138, 860, 100)
ctl("Static", "文件路径：", 40, 176, 100, 26, IDS["label_path"], win32con.SS_LEFT)
ctl("Edit", "D:\\示例\\测试电子书.epub", 145, 174, 540, 26, IDS["edit_path"],
    win32con.ES_AUTOHSCROLL, win32con.WS_EX_CLIENTEDGE)
ctl("Button", "浏览(B)…", 700, 172, 160, 30, IDS["btn_browse"], win32con.BS_PUSHBUTTON)

# 第3组 选项
group(" 转换选项 ", 20, 250, 860, 90)
ctl("Button", "TXT 纯文本", 45, 288, 150, 28, IDS["radio_txt"],
    win32con.BS_AUTORADIOBUTTON | win32con.WS_GROUP)
ctl("Button", "EPUB 电子书", 210, 288, 150, 28, IDS["radio_epub"], win32con.BS_AUTORADIOBUTTON)
win32gui.SendMessage(hwnds[IDS["radio_txt"]], win32con.BM_SETCHECK, 1, 0)
ctl("Button", "保留插图", 400, 288, 150, 28, IDS["check_img"], win32con.BS_AUTOCHECKBOX)

# 第4组 队列
group(" 队列预览 ", 20, 352, 860, 120)
lb = ctl("ListBox", "", 40, 380, 820, 80, IDS["list_queue"],
         win32con.LBS_STANDARD | win32con.LBS_NOINTEGRALHEIGHT, win32con.WS_EX_CLIENTEDGE)
for t in ["0001  第一本书.epub", "0002  第二本书.pdf", "0010  第十本书.txt"]:
    win32gui.SendMessage(lb, win32con.LB_ADDSTRING, 0, t)

# 按钮行
ctl("Button", "开始转换(G)", 40, 488, 170, 36, IDS["btn_start"], win32con.BS_PUSHBUTTON, font=FONTB)
ctl("Button", "暂停(S)", 225, 488, 140, 36, IDS["btn_pause"], win32con.BS_PUSHBUTTON, font=FONTB)
ctl("Button", "停止(X)", 380, 488, 140, 36, IDS["btn_stop"], win32con.BS_PUSHBUTTON, font=FONTB)

# 进度
ctl("Static", "转换进度：", 40, 548, 100, 26, IDS["label_progress"], win32con.SS_LEFT)
ctl("msctls_progress32", "", 145, 546, 640, 24, IDS["progress"], 0, win32con.WS_EX_CLIENTEDGE)
win32gui.SendMessage(hwnds[IDS["progress"]], commctrl.PBM_SETRANGE32, 0, 100)
win32gui.SendMessage(hwnds[IDS["progress"]], commctrl.PBM_SETPOS, 35, 0)
ctl("Static", "35%", 800, 548, 60, 26, IDS["pct"], win32con.SS_LEFT)

# 状态栏（可编辑只读区域，读屏可读文本）
ctl("Edit", "就绪。请用 Tab 键在各控件间移动，读屏应能朗读每个控件的名称、角色和状态。",
    40, 592, 820, 54, IDS["status"],
    win32con.ES_MULTILINE | win32con.ES_READONLY | win32con.ES_AUTOHSCROLL,
    win32con.WS_EX_CLIENTEDGE)

# 标准对话框消息循环：系统对话框管理器处理 Tab/Shift+Tab 焦点导航
class MSGSTRUCT(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT)]

user32 = ctypes.windll.user32
msg = MSGSTRUCT()
print("原生控件测试窗口已启动，标题：原生控件无障碍测试")
while True:
    ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
    if ret == 0 or ret == -1 or msg.message == 0x0012:  # WM_QUIT
        break
    if not user32.IsDialogMessageW(hwnd, ctypes.byref(msg)):
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
