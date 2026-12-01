# -*- coding: utf-8 -*-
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
- 用途定位：为了能自己在电脑上直接阅读自己现有的各种电子书，不转换格式、
  不改动原文件。与「墨香电子书转换工坊」不同——转换工具把书转换输出成新文件，
  方便在手机、电子书阅读器、听书机等便携设备上使用；本应用只负责在电脑上读。
"""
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
except Exception:
    pass

def _log_exception(tag):
    """把窗口过程里的 Python 异常写进诊断日志（pythonw 下没有控制台）。"""
    try:
        _fh.write("[%s] %s\n" % (tag, traceback.format_exc()))
        _fh.flush()
    except Exception:
        pass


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
    except Exception:
        pass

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

def rich_set_sel(hwnd, start, end):
    """EM_SETSEL 需要两个独立参数，用 ctypes SendMessageW 传参。"""
    return _user32.SendMessageW(hwnd, EM_SETSEL,
                                ctypes.c_ssize_t(start).value,
                                ctypes.c_ssize_t(end).value)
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
}

# 消息循环层快捷键命令（会以 WM_COMMAND 发给主窗口）
CMD_FIND_FOCUS = 4001   # Ctrl+F
CMD_OPEN_FILE = 4002    # Ctrl+O

# 查找框提示：菜单、快捷键、获得焦点三条路径共用同一句，避免文案分叉。
FIND_HINT = "查找输入框。输入文字后回车查找。"
# 正文使用提示：状态栏、无障碍帮助文本、打开完成提示共用同一措辞。
BODY_HINT = "正文：使用方向键、PageUp、PageDown 阅读，Ctrl+A 全选，Ctrl+C 复制。"

# ---------------- 标准菜单栏命令 ID ----------------
MID_FILE_OPEN      = 5001
MID_FILE_EXIT      = 5004
MID_VIEW_FONTUP    = 5010
MID_VIEW_FONTDOWN  = 5011
MID_VIEW_TOP       = 5012
MID_VIEW_BOTTOM    = 5013
MID_VIEW_FIND      = 5014
MID_VIEW_STOP      = 5016   # 停止后台 OCR（大部头乱码书）
MID_BM_ADD         = 5020
MID_BM_MANAGE      = 5021
MID_LIB_OPEN       = 5030
MID_LIB_ADD        = 5031
MID_LIB_FAVORITES  = 5032
MID_LIB_FOLDER     = 5033
MID_SET_OPTIONS    = 5040
MID_SET_ASSOC      = 5041
MID_SET_UNASSOC    = 5042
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
MID_SPEECH_VOICE_BASE = 5300  # 5300..5399 语音库动态列表
MID_RECENT_BASE    = 5100   # 5100..5119 最近打开
MID_BOOKMARK_BASE  = 5200   # 5200..5219 书签快捷跳转

SC_KEYMENU = 0xF100
MF_POPUP = 0x00000010
MF_SEPARATOR = 0x00000800
MF_STRING = 0x00000000
MF_GRAYED = 0x00000001

INPUT_EXTS = core.INPUT_EXTS
FILE_FILTER = (
    "支持的电子书 (*.pdf;*.epub;*.txt;*.html;*.htm;*.xhtml;*.mobi;*.azw;*.azw3;"
    "*.prc;*.fb2;*.chm;*.doc;*.docx;*.rtf;*.mht;*.odt;*.djvu)|"
    "*.pdf;*.epub;*.txt;*.html;*.htm;*.xhtml;*.mobi;*.azw;*.azw3;*.prc;*.fb2;"
    "*.chm;*.doc;*.docx;*.rtf;*.mht;*.odt;*.djvu|所有文件 (*.*)|*.*"
)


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
    n = win32gui.SendMessage(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 1)
    win32gui.SendMessage(hwnd, win32con.WM_GETTEXT, n + 1, buf)
    return buf.value


class SpeechClient:
    """朗读服务客户端：管理独立朗读子进程，主线程只发指令，不跑 COM/WinRT。

    朗读进程异常退出也不会拖垮阅读器；下次朗读时自动重启。
    """

    # 语速档位：对外 5..50（步长 5），默认 20。映射到 SAPI Rate -10..10。
    RATE_MIN, RATE_MAX, RATE_DEFAULT, RATE_STEP = 5, 50, 20, 5

    @classmethod
    def rate_to_sapi(cls, rate):
        return max(-10, min(10, round((rate - cls.RATE_DEFAULT) / 5 * 2)))

    def __init__(self):
        self.proc = None
        self.voices = []
        self.rate = self.RATE_DEFAULT
        self.voice_id = ""
        self.speaking = False
        self._lock = threading.RLock()
        self._reader = None
        self._events = []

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
            self.proc = subprocess.Popen(
                [python, self._script()],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", bufsize=1,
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
            for line in p.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._events.append(json.loads(line))
                except Exception:
                    pass
        except Exception:
            pass

    def _send(self, obj):
        with self._lock:
            if not self._start():
                return False
            try:
                self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
                return True
            except Exception:
                self.proc = None
                return False

    def refresh_voices(self):
        if not self._send({"cmd": "list"}):
            return []
        got = None
        for _ in range(80):
            for e in self._events:
                if e.get("event") == "voices":
                    got = e.get("voices", [])
            if got is not None:
                break
            time.sleep(0.1)
        self.voices = got or []
        # 持久化里保存的语音库若已被卸载，或首次运行尚未选择，
        # 自动指向第一个可用语音库，避免朗读时落到「默认语音」。
        ids = [v.get("id", "") for v in self.voices]
        if self.voices and self.voice_id not in ids:
            self.voice_id = ids[0]
        return self.voices

    def speak(self, text, on_start=None):
        if not text or not text.strip():
            return False
        voice = next((v for v in self.voices if v.get("id") == self.voice_id),
                     None)
        if voice is None and self.voices:
            voice = self.voices[0]
            self.voice_id = voice.get("id", "")
        ok = self._send({"cmd": "speak", "text": text, "voice": voice or {},
                         "rate": self.rate_to_sapi(self.rate)})
        if ok:
            self.speaking = True
            if on_start:
                on_start()
        return ok

    def stop(self):
        ok = self._send({"cmd": "stop"})
        self.speaking = False
        return ok

    def shutdown(self):
        try:
            self._send({"cmd": "quit"})
        except Exception:
            pass
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def voices_by_id(self):
        return list(self.voices)


class ReaderApp:
    WIN_W, WIN_H = 1000, 840

    def __init__(self):
        self.hwnd = None
        self.hwnds = {}
        self.settings = data.load_settings()
        self.font_size = int(self.settings.get("font_size", 24))  # 半点，24 = 12pt
        self.current_path = ""
        self.meta = {}
        self.loading = False
        self._cancel_loading = False   # 「视图 → 停止后台识别」标志
        self._focus_cid = 0
        self._menuh = 0
        self.hmenu = None
        self._recent_paths = []
        self._menu_bookmarks = []
        self._jump_to = None
        # 朗读：档位/语音库持久化，快捷键可自定义
        self.speech = SpeechClient()
        self.speech.rate = int(self.settings.get("speech_rate", 20))
        self.speech.voice_id = str(self.settings.get("speech_voice", ""))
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
        except win32gui.error:
            pass

        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_CONTROLPARENT, "MoxiangReader",
            "%s v%s" % (data.APP_NAME, data.APP_VER),
            win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
            80, 60, self.WIN_W, self.WIN_H, 0, 0, hInst, None)
        if icon:
            for which in (1, 0):   # ICON_BIG / ICON_SMALL
                _user32.SendMessageW(self.hwnd, win32con.WM_SETICON, which, icon)
        self._build_menu()
        # 菜单栏会吃掉客户区顶部 SM_CYMENU 像素，全部子控件整体下移
        self._menuh = ctypes.windll.user32.GetSystemMetrics(15)  # SM_CYMENU
        self._build_controls()
        self._center()
        ctypes.windll.user32.SetTimer(self.hwnd, 1, 100, None)
        self._register_speech_hotkeys()
        try:
            # 只用 SW_SHOWNORMAL 显示窗口，不调用 SetForegroundWindow：
            # 后者会通过 Shell 激活窗口并涉及 COM，在部分环境下触发
            # RPC_E_CANTCALLOUT_ININPUTSYNCCALL (0x8001010d) 使进程崩溃。
            # 用户点击窗口即可获得前台，且启动时不抢焦点对读屏更友好。
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
        except Exception:
            pass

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
        except Exception:
            pass
        return hwnd

    def _build_controls(self):
        I = ID
        # 顶部工具栏
        self._ctl("Button", "打开(O)", 16, 12, 100, 32, I["open"], win32con.BS_PUSHBUTTON, font=self.f_big)
        self._ctl("Button", "增大字号", 124, 12, 80, 32, I["fontup"], win32con.BS_PUSHBUTTON)
        self._ctl("Button", "减小字号", 212, 12, 80, 32, I["fontdown"], win32con.BS_PUSHBUTTON)
        self._ctl("Static", "查找：", 310, 18, 50, 24, 900, win32con.SS_LEFT, font=self.f_small)
        self._ctl("Edit", "", 362, 14, 300, 28, I["findedit"],
                  win32con.ES_AUTOHSCROLL, win32con.WS_EX_CLIENTEDGE, font=self.f_small)
        self._ctl("Button", "查找下一个", 670, 12, 110, 32, I["findbtn"], win32con.BS_PUSHBUTTON)
        self._ctl("Static", "Alt 菜单栏｜Ctrl+F 查找",
                  790, 18, 196, 24, 901, win32con.SS_LEFT, font=self.f_small, tabstop=False)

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
                  16, 722, 968, 26, I["status"],
                  win32con.SS_LEFT | win32con.SS_NOTIFY,
                  font=self.f_small, tabstop=False)
        self._apply_a11y()

    def _apply_a11y(self):
        """主窗口控件自动化属性：名称、帮助文本、快捷键（标准动态注解）。"""
        import moxiang_a11y as a11y
        I = ID
        rows = (
            (I["open"], None, "按钮：打开电子书。按回车打开文件选择对话框。", "Ctrl+O"),
            (I["fontup"], None, "按钮：增大字号。按回车增大正文字号。", "Ctrl+="),
            (I["fontdown"], None, "按钮：减小字号。按回车减小正文字号。", "Ctrl+-"),
            (900, None, "说明文字：查找。", None),
            (I["findedit"], "查找内容",
             "输入框：查找内容。输入文字后按回车查找下一个。", "Ctrl+F"),
            (I["findbtn"], None, "按钮：查找下一个。按回车定位下一处匹配。", None),
            (901, None, "说明文字：菜单与查找快捷键。", None),
            (I["rich"], "阅读正文", BODY_HINT, None),
            (I["progress"], "识别进度", "进度：显示后台识别进度。", None),
            (I["status"], None, "状态：显示当前操作结果与提示。", None),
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
            except Exception:
                pass
            self.hmenu = None

        def pop():
            return win32gui.CreatePopupMenu()

        def item(menu, mid, text, grayed=False):
            win32gui.AppendMenu(menu, MF_STRING | (MF_GRAYED if grayed else 0),
                                mid, text)

        def sep(menu):
            win32gui.AppendMenu(menu, MF_SEPARATOR, 0, "")

        def submenu(parent, handle, text):
            win32gui.AppendMenu(parent, MF_POPUP, int(handle), text)

        m = win32gui.CreateMenu()

        # 文件(&F)
        fm = pop()
        item(fm, MID_FILE_OPEN, "打开电子书(&O)...\tCtrl+O")
        recent = pop()
        if self._recent_paths:
            for i, p in enumerate(self._recent_paths):
                item(recent, MID_RECENT_BASE + i, "&%d %s" % (i + 1, Path(p).name))
        else:
            item(recent, 0, "（暂无最近打开的书）", grayed=True)
        submenu(fm, recent, "最近打开(&R)")
        sep(fm)
        item(fm, MID_LIB_ADD, "把当前书加入收藏夹(&A)")
        sep(fm)
        item(fm, MID_FILE_EXIT, "退出(&X)\tAlt+F4")
        submenu(m, fm, "文件(&F)")

        # 视图(&V)
        vm = pop()
        item(vm, MID_VIEW_FONTUP, "增大字号(&I)\tCtrl+=")
        item(vm, MID_VIEW_FONTDOWN, "减小字号(&D)\tCtrl+-")
        sep(vm)
        item(vm, MID_VIEW_TOP, "跳到开头(&T)\tCtrl+Home")
        item(vm, MID_VIEW_BOTTOM, "跳到结尾(&E)\tCtrl+End")
        sep(vm)
        item(vm, MID_VIEW_FIND, "查找(&F)...\tCtrl+F")
        sep(vm)
        # 「书签列表」与「书签 → 管理书签」原本是两个入口调用同一个
        # 对话框，属于重复入口；只保留书签菜单中的唯一入口。
        item(vm, MID_VIEW_STOP, "停止后台识别(&S)\tCtrl+Q",
             grayed=not getattr(self, "loading", False))
        submenu(m, vm, "视图(&V)")

        # 朗读(&P)：内置语音朗读，快捷键可在设置中自定义
        pm = pop()
        toggle_key = self.hotkeys.get("toggle", "Ctrl+P")
        item(pm, MID_SPEECH_TOGGLE,
             ("停止朗读(&S)\t" if self.speech.speaking else "朗读正文(&R)\t")
             + toggle_key)
        rateup_key = self.hotkeys.get("rate_up", "Ctrl+Shift+Up")
        ratedn_key = self.hotkeys.get("rate_down", "Ctrl+Shift+Down")
        item(pm, MID_SPEECH_RATEUP, "语速加快(&U)\t" + rateup_key)
        item(pm, MID_SPEECH_RATEDN, "语速减慢(&D)\t" + ratedn_key)
        voicen_key = self.hotkeys.get("voice_next", "Ctrl+Shift+Right")
        voicep_key = self.hotkeys.get("voice_prev", "Ctrl+Shift+Left")
        item(pm, MID_SPEECH_VOICEN, "下一个语音库(&N)\t" + voicen_key)
        item(pm, MID_SPEECH_VOICEP, "上一个语音库(&V)\t" + voicep_key)
        sep(pm)
        # 语音库动态列表（全部已安装语音，含 SAPI 与 OneCore）
        voices = self.speech.voices_by_id()
        if voices:
            for i, v in enumerate(voices):
                mark = "● " if v.get("id") == self.speech.voice_id else "   "
                item(pm, MID_SPEECH_VOICE_BASE + i,
                     mark + v.get("name", "语音"))
        else:
            item(pm, 0, "（未检测到语音库）", grayed=True)
        submenu(m, pm, "朗读(&P)")

        # 书签(&K)
        bm = pop()
        item(bm, MID_BM_ADD, "在此处添加书签(&A)\tCtrl+D")
        item(bm, MID_BM_MANAGE, "管理书签(&M)...\tCtrl+B")
        sep(bm)
        if self._menu_bookmarks:
            for i, (p, pos, label, tm) in enumerate(self._menu_bookmarks):
                item(bm, MID_BOOKMARK_BASE + i,
                     "%s ｜ %d ｜ %s" % (Path(p).name, pos, label[:16]))
        else:
            item(bm, 0, "（还没有书签）", grayed=True)
        submenu(m, bm, "书签(&K)")

        # 书库(&L)
        lm = pop()
        item(lm, MID_LIB_OPEN, "打开书库(&L)...\tCtrl+L")
        item(lm, MID_LIB_FAVORITES, "收藏夹(&F)...")
        item(lm, MID_LIB_FOLDER, "打开书库文件夹(&D)")
        submenu(m, lm, "书库(&L)")

        # 设置(&S)
        sm = pop()
        item(sm, MID_SET_OPTIONS, "选项(&O)...（选项卡）")
        sep(sm)
        item(sm, MID_SET_ASSOC, "注册文件关联(&R)")
        item(sm, MID_SET_UNASSOC, "取消文件关联(&U)")
        submenu(m, sm, "设置(&S)")

        # 帮助(&H)
        hm = pop()
        item(hm, MID_HELP_DOC, "帮助文档(&D)...\tF1")
        item(hm, MID_HELP_KEYS, "快捷键说明(&K)")
        item(hm, MID_HELP_INTRO, "功能介绍与开源声明(&I)...")
        item(hm, MID_HELP_ABOUT, "关于%s(&A)..." % data.APP_NAME)
        sep(hm)
        item(hm, MID_HELP_UPDATE, "检查更新(&U)...")
        item(hm, MID_HELP_HOME, "项目主页与下载(&G)...")
        submenu(m, hm, "帮助(&H)")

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
        except Exception:
            pass

    # ---------------- 全局朗读热键 ----------------
    def _register_speech_hotkeys(self):
        """注册全局热键（后台也可用）；重复或被占用的键记录并提示。"""
        self._hotkey_ids = {}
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
            ok = ctypes.windll.user32.RegisterHotKey(
                self.hwnd, hid, mods | MOD_NOREPEAT, vk)
            if ok:
                self._hotkey_ids[hid] = action
                seen[(mods, vk)] = action
            else:
                failed.append("%s（%s 已被其它程序占用）" % (label, spec))
        self._hotkey_failed = failed

    def _unregister_speech_hotkeys(self):
        for hid in list(self._hotkey_ids):
            try:
                ctypes.windll.user32.UnregisterHotKey(self.hwnd, hid)
            except Exception:
                pass
        self._hotkey_ids = {}

    # ---------------- 窗口过程 ----------------
    def wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == win32con.WM_APP + 1:
                # 语音库列表异步加载完成，刷新朗读菜单
                self._build_menu()
                return 0
            if msg == WM_HOTKEY:
                action = self._hotkey_ids.get(wparam)
                cid = _SPEECH_CIDS.get(action)
                if cid:
                    self._on_menu(cid)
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
                self._poll_pending()
                return 0
            # WM_SYSKEYDOWN / F10 的菜单激活与助记符完全交给系统默认处理
            # （DefWindowProc + 菜单栏），这里不再拦截 Alt+字母。
            if msg == win32con.WM_DESTROY:
                self._save_current_position()
                ctypes.windll.user32.KillTimer(hwnd, 1)
                self._unregister_speech_hotkeys()
                try:
                    self.speech.shutdown()
                except Exception:
                    pass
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
        elif cid == CMD_FIND_FOCUS:
            win32gui.SetFocus(self.hwnds[I["findedit"]])
            notify_a11y(self.hwnds[I["findedit"]], EVENT_OBJECT_FOCUS)
            self._status(FIND_HINT)
        elif cid == CMD_OPEN_FILE:
            self.pick_file()
        elif cid == I["findedit"] and code == win32con.EN_SETFOCUS:
            notify_a11y(self.hwnds[I["findedit"]], EVENT_OBJECT_FOCUS)
            if not self._focus_status_silent():
                self._status(FIND_HINT)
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

    def _progress(self, ratio):
        h = self.hwnds.get(ID["progress"])
        if not h:
            return
        try:
            win32gui.SendMessage(h, 0x0400 + 8, 0, int(max(0, min(100, ratio * 100))))  # PBM_SETPOS
        except Exception:
            pass

    # ---------------- 功能 ----------------
    def pick_file(self):
        if self.loading:
            return
        try:
            path, err = self._get_open_file_name()
            if path:
                self.open_document(path)
        except Exception as e:
            msg = "打开失败：" + str(e)
            self._status(msg)
            _log_exception("pick_file")
            # 状态栏变化读屏不一定播报，出错时给一个原生消息框，
            # 保证读屏用户一定能听到失败原因，而不是「按了没反应」。
            try:
                ctypes.windll.user32.MessageBoxW(
                    self.hwnd, msg, data.APP_NAME, 0x00000010)  # MB_ICONERROR
            except Exception:
                pass

    def _get_open_file_name(self):
        """用原生 OPENFILENAMEW 对话框，标准控件，读屏可读。"""
        import ctypes
        from ctypes import wintypes

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [
                ("lStructSize", wintypes.DWORD),
                ("hwndOwner", wintypes.HWND),
                ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", wintypes.LPCWSTR),
                ("lpstrCustomFilter", wintypes.LPVOID),
                ("nMaxCustFilter", wintypes.DWORD),
                ("nFilterIndex", wintypes.DWORD),
                # 缓冲区字段必须声明为指针类型：LPWSTR(c_wchar_p) 无法直接
                # 接受 create_unicode_buffer 返回的数组，赋值会抛
                # "incompatible types ... c_wchar_Array instead of c_wchar_p"，
                # 导致文件对话框根本弹不出来（表现为菜单/Ctrl+O 无反应）。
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

        buf = ctypes.create_unicode_buffer(4096)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = FILE_FILTER.replace("|", "\0") + "\0"
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = 4096
        ofn.lpstrTitle = "打开电子书"
        # OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST |
        # OFN_HIDEREADONLY | OFN_NOCHANGEDIR
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000004 | 0x00000008
        ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        if ok:
            return buf.value, None
        return None, None

    def open_document(self, path, jump=None):
        if self.loading:
            return
        # 切换书籍前保存上一本的阅读位置
        self._save_current_position()
        self.loading = True
        self._cancel_loading = False
        self.current_path = path
        self._jump_to = jump
        self._status("正在打开：" + Path(path).name)
        self._progress(0.02)
        win32gui.SetWindowText(self.hwnd, "%s - %s" % (Path(path).name, data.APP_NAME))
        if self.settings.get("remember_recent", True):
            data.touch_recent(path, Path(path).name,
                              self.settings.get("max_recent", 12))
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

        def on_text(s):
            with self._stream_lock:
                self._stream_buf.append(s)

        def work():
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
            except Exception:
                pass

            def progress(msg, ratio):
                # 后台线程只写字段，主线程定时器轮询刷新 UI
                self._pending_status = msg
                self._pending_ratio = ratio if ratio is not None else 0.5

            try:
                rtf, meta = reader.load_document(
                    path, progress=progress, font_size=self.font_size,
                    on_text=(on_text if self._stream_on else None),
                    repair_garbled=bool(self.settings.get("repair_garbled", True)),
                    ocr_page_limit=int(self.settings.get("ocr_page_limit", 0) or 0),
                    should_stop=(lambda: self._cancel_loading))
                if rtf is None and isinstance(meta, dict) and "error" not in meta:
                    meta["error"] = "读取失败"
                self._pending = (rtf, meta)
            except Exception as e:
                self._pending = (None, {"error": "%s\n%s" % (e, traceback.format_exc(limit=3))})
            finally:
                if co_init in (0, 1):  # S_OK / S_FALSE，成对反初始化
                    try:
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception:
                        pass

        threading.Thread(target=work, daemon=True).start()

    def _poll_pending(self):
        """主线程定时器：轮询后台加载结果并刷新界面。"""
        s = getattr(self, "_pending_status", None)
        if s:
            self._pending_status = None
            self._status(s)
        r = getattr(self, "_pending_ratio", None)
        if r is not None:
            self._pending_ratio = None
            self._progress(r)
        p = getattr(self, "_pending", None)
        # 边识别边读：增量显示后台已解析出的纯文本（节流，避免频繁重排）
        if getattr(self, "_stream_on", False) and p is None:
            with self._stream_lock:
                if self._stream_buf:
                    self._stream_text += "".join(self._stream_buf)
                    self._stream_buf = []
            txt = self._stream_text
            if txt and (len(txt) - self._stream_shown >= 400 or
                        win32api.GetTickCount() - self._stream_tick >= 800):
                win32gui.SetWindowText(self.hwnds[ID["rich"]], txt)
                self._stream_shown = len(txt)
                self._stream_tick = win32api.GetTickCount()
                self._status("正在边识别边读：已读出 %d 字…" % len(txt))
        if p is not None:
            self._pending = None
            self._stream_on = False
            self._apply_document(p[0], p[1])

    def _apply_document(self, rtf, meta):
        self.loading = False
        # 文档处理完毕，「视图 → 停止后台识别」应恢复为不可用
        try:
            self._refresh_menus()
        except Exception:
            pass
        rich = self.hwnds[ID["rich"]]
        if rtf is None:
            err = meta.get("error", "读取失败") if isinstance(meta, dict) else str(meta)
            win32gui.SendMessage(rich, EM_SETREADONLY, 1, 0)
            self._status("读取失败：" + str(err))
            self._progress(0)
            return
        self._last_rtf = rtf          # 字号调整时无需重新解析源文件
        stream_in_rtf(rich, rtf)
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
        desc += "。" + BODY_HINT
        self.meta = meta
        self._open_tick = win32api.GetTickCount()
        self._status(desc)
        self._progress(1.0)
        notify_a11y(rich, EVENT_OBJECT_NAMECHANGE)
        # 恢复上次阅读位置 / 书签跳转位置
        pos = getattr(self, "_jump_to", None)
        if pos is None and self.settings.get("restore_position", True):
            pos = data.get_position(self.current_path)
        if pos:
            rich_set_sel(rich, pos, pos)
            win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        self._jump_to = None
        # 打开完成后把焦点交给正文区（可在设置里关闭）：读屏用户打开即可朗读
        if self.settings.get("focus_body", True):
            try:
                _user32.SetFocus(rich)
                notify_a11y(rich, EVENT_OBJECT_FOCUS)
            except Exception:
                pass
        # EN_SETFOCUS 可能异步到达；仅在内容确实不同的情况下兜底写回，
        # 避免同一段打开信息被读屏重复朗读两遍。
        if get_text(self.hwnds[ID["status"]]).strip() != desc.strip():
            self._status(desc)

    def change_font(self, delta):
        self.font_size = max(12, min(48, self.font_size + delta))
        rich = self.hwnds[ID["rich"]]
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
    def _on_menu(self, cid):
        I = ID
        if cid == MID_FILE_OPEN:
            self.pick_file()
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
        elif cid == MID_FILE_EXIT:
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
        elif cid == MID_VIEW_FONTUP:
            self.change_font(2)
        elif cid == MID_VIEW_FONTDOWN:
            self.change_font(-2)
        elif cid == MID_VIEW_TOP:
            self.goto_position(0)
        elif cid == MID_VIEW_BOTTOM:
            self.goto_position(self._text_len())
        elif cid == MID_VIEW_FIND:
            win32gui.SetFocus(self.hwnds[I["findedit"]])
            notify_a11y(self.hwnds[I["findedit"]], EVENT_OBJECT_FOCUS)
            self._status(FIND_HINT)
        elif cid == MID_BM_MANAGE:
            self.show_bookmarks()
        elif cid == MID_VIEW_STOP:
            self._cancel_loading = True
            self._status("正在停止后台识别，已识别的内容会保留。")
        elif cid == MID_BM_ADD:
            self.add_bookmark_here()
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
        elif cid == MID_SET_OPTIONS:
            self.show_settings()
        elif cid == MID_SET_ASSOC:
            ok, msg = data.register_assoc()
            self._status(msg)
        elif cid == MID_SET_UNASSOC:
            ok, msg = data.unregister_assoc()
            self._status(msg)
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
        elif MID_SPEECH_VOICE_BASE <= cid < MID_SPEECH_VOICE_BASE + 100:
            self.speech_voice_pick(cid - MID_SPEECH_VOICE_BASE)

    # ---------------- 朗读 ----------------
    def _speech_text(self):
        """从正文区取纯文本（朗读全文）。"""
        try:
            n = win32gui.SendMessage(self.hwnds[ID["rich"]],
                                     win32con.WM_GETTEXTLENGTH, 0, 0)
            buf = ctypes.create_unicode_buffer(n + 1)
            win32gui.SendMessage(self.hwnds[ID["rich"]],
                                 win32con.WM_GETTEXT, n + 1, buf)
            return buf.value
        except Exception:
            return ""

    def _announce_speech(self, text):
        self._status(text)

    def toggle_speech(self):
        if self.speech.speaking:
            self.speech.stop()
            self._announce_speech("朗读已停止。")
            self._build_menu()
            return
        text = self._speech_text()
        if not text.strip():
            self._announce_speech("正文为空，没有可朗读的内容。")
            return
        # 截断超长文本，避免一次合成过大（分段朗读由子进程负责）
        text = text[:6000]
        # 先让客户端选定实际语音库（首次运行自动指向第一个），再取名称
        ok = self.speech.speak(text)
        name = next((v.get("name") for v in self.speech.voices
                     if v.get("id") == self.speech.voice_id), "默认语音")
        if ok:
            self._announce_speech("开始朗读，语音库：%s，语速 %d。"
                                  % (name, self.speech.rate))
        else:
            self._announce_speech("朗读服务启动失败。")
        self._build_menu()

    def speech_rate(self, delta):
        r = self.speech.rate + delta * self.speech.RATE_STEP
        r = max(self.speech.RATE_MIN, min(self.speech.RATE_MAX, r))
        self.speech.rate = r
        self.settings["speech_rate"] = r
        data.save_settings(self.settings)
        if self.speech.speaking:
            # 语速变更即时生效：用新语速重新朗读正文，不再静默停止
            text = self._speech_text()[:6000]
            if text.strip():
                self.speech.speak(text)
                self._announce_speech("语速 %d，已按新语速重新朗读。" % r)
            else:
                self.speech.stop()
                self._announce_speech("语速 %d。" % r)
        else:
            self._announce_speech("语速 %d。" % r)
        self._build_menu()

    def speech_voice(self, delta):
        voices = self.speech.voices_by_id()
        if not voices:
            self._announce_speech("未检测到语音库。")
            return
        idx = next((i for i, v in enumerate(voices)
                    if v.get("id") == self.speech.voice_id), 0)
        idx = (idx + delta) % len(voices)
        v = voices[idx]
        self.speech.voice_id = v.get("id", "")
        self.settings["speech_voice"] = self.speech.voice_id
        data.save_settings(self.settings)
        self._announce_speech("语音库：%s。" % v.get("name", ""))
        # 用新语音库朗读它的名称（即时反馈切换结果）
        probe = v.get("name", "语音库")
        self.speech.speak(probe)
        self._build_menu()

    def speech_voice_pick(self, index):
        voices = self.speech.voices_by_id()
        if 0 <= index < len(voices):
            v = voices[index]
            self.speech.voice_id = v.get("id", "")
            self.settings["speech_voice"] = self.speech.voice_id
            data.save_settings(self.settings)
            self._announce_speech("语音库：%s。" % v.get("name", ""))
            self.speech.speak(v.get("name", "语音库"))
            self._build_menu()

    def check_for_updates(self):
        """帮助 → 检查更新：打开在线更新对话框。"""
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(
                self.hwnd, data.APP_NAME, "reader", data.APP_VER)
            self._status("检查更新已结束。")
        except Exception as e:
            win32gui.MessageBox(
                self.hwnd,
                "无法打开检查更新：%s\n\n可访问项目主页手动下载：\n%s"
                % (e, "https://github.com/hzj1770niu/moxiang-ebook-suite"),
                "检查更新", win32con.MB_OK | win32con.MB_ICONWARNING)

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
            sel = win32gui.SendMessage(self.hwnds[ID["rich"]],
                                       win32con.EM_GETSEL, 0, 0)
            data.save_position(self.current_path, sel & 0xFFFF)
        except Exception:
            pass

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

    # ---------------- 书库 ----------------
    def show_library(self):
        d = data.load_library()
        items = [(str(it.get("path", "")), 0, it.get("title", ""), it.get("time", ""))
                 for it in d.get("recent", [])]
        if not items:
            self._status("书库中暂无书籍。")
            return
        ui.ListDialog(self, data.APP_NAME + " - 书库（最近打开）", items, "library").run()

    def show_favorites(self):
        d = data.load_library()
        items = [(str(it.get("path", "")), 0, it.get("title", ""), "收藏")
                 for it in d.get("favorites", [])]
        if not items:
            self._status("收藏夹还是空的。可在「文件」菜单加入当前书。")
            return
        ui.ListDialog(self, data.APP_NAME + " - 收藏夹", items, "favorite").run()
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

    # ---------------- 设置 / 帮助 ----------------
    def show_settings(self):
        dlg = ui.SettingsDialog(self)
        dlg.run()
        self._refresh_menus()
        # 确定/应用由对话框内给出统一措辞；取消或清除缓存不再误报「设置已保存」。
        if dlg.result_message:
            self._status(dlg.result_message)

    def show_keys(self):
        text = (
            "菜单栏：按 Alt 或 F10 激活；Alt+F / V / K / L / S / H 直接打开对应菜单；"
            "Esc 退出菜单。\n\n"
            "Ctrl+O 打开电子书　Ctrl+F 查找　Ctrl+D 添加书签　Ctrl+B 管理书签　"
            "Ctrl+L 书库\n"
            "Ctrl+= 增大字号　Ctrl+- 减小字号　Ctrl+Q 停止后台识别（仅加载中）\n"
            "Alt+F4 退出程序\n\n"
            "朗读（默认快捷键，均可在设置中自定义，且后台可用）：\n"
            "Ctrl+P 朗读/停止　Ctrl+Shift+↑ 语速加快　Ctrl+Shift+↓ 语速减慢\n"
            "Ctrl+Shift+→ 下一个语音库　Ctrl+Shift+← 上一个语音库\n"
            "语速以 5 为单位调整，范围 5–50；切换语音库时用该库朗读其名称。\n"
            "若快捷键与其它软件冲突，在「设置」→「朗读」页修改后重新注册。\n\n"
            "正文：方向键、Home / End、PageUp / PageDown、Ctrl+Home 开头、"
            "Ctrl+End 结尾、Ctrl+A 全选、Ctrl+C 复制。\n"
            "Tab / Shift+Tab 在工具栏与正文之间轮转。\n\n"
            "管理书签 / 书库（最近打开）/ 收藏夹：上下方向键选择，"
            "Shift+方向键连选，Ctrl+A 全选，Delete 删除选中项，"
            "Shift+F10 或右键打开操作菜单（打开、删除、全选、复制路径）。\n\n"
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
            "已经拥有的各种电子书，不转换格式、不改动原文件。\n\n"
            "与「墨香电子书转换工坊」的区别：转换工具是把书转换并输出成新文件，"
            "方便在手机、电子书阅读器、听书机等便携设备上使用；本阅读器不生成"
            "转换结果，只负责在电脑上把书读出来。两款软件用途不同，介绍不能混用。\n\n"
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
        except Exception:
            pass


class MSGSTRUCT(ctypes.Structure):
    # Windows x64 的 MSG 结构共 48 字节，末尾必须包含 lPrivate 字段；
    # 漏掉它会比系统少 8 字节，GetMessageW 写入时越界破坏栈内存，
    # 在不同启动环境下表现为随机崩溃（0x8001010d）。
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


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


# Tab 顺序：与工具栏从左到右、最后正文区的阅读顺序一致
TAB_ORDER = ("open", "fontup", "fontdown", "findedit", "findbtn", "rich")


def _cycle_tab(app, backward=False):
    """原生 Tab / Shift+Tab 焦点轮转。

    RichEdit 在 WM_GETDLGCODE 里声明 DLGC_WANTTAB，会把 Tab 吃掉当制表符，
    导致 IsDialogMessageW 无法把焦点移出正文区。这里在消息循环层直接接管，
    保证读屏用户只用键盘就能走到每个按钮和输入框。
    """
    try:
        # app.hwnds 以整数控件 ID 为键，TAB_ORDER 存的是名称
        hwnds = [app.hwnds[ID[k]] for k in TAB_ORDER]
        cur = win32gui.GetFocus()
        try:
            i = hwnds.index(cur)
        except ValueError:
            i = -1
        nxt = hwnds[(i + (-1 if backward else 1)) % len(hwnds)]
        win32gui.SetFocus(nxt)
        notify_a11y(nxt, EVENT_OBJECT_FOCUS)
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


def parse_hotkey(spec):
    """把 'Ctrl+Shift+Up' 解析为 (mods, vk)；失败返回 None。"""
    if not spec or not isinstance(spec, str):
        return None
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
    if not ctrl:
        return False
    key = msg.wParam & 0xFF
    table = {
        ord("F"): CMD_FIND_FOCUS,
        ord("O"): CMD_OPEN_FILE,
        ord("D"): MID_BM_ADD,
        ord("B"): MID_BM_MANAGE,   # 唯一书签列表入口，见「书签」菜单
        ord("L"): MID_LIB_OPEN,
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


def main():
    # 主线程初始化为 STA（OleInitialize）。RichEdit 与无障碍（MSAA/UIA）都依赖 COM；
    # 读屏（NVDA/争渡/讲述人）会通过 COM 回调本窗口，必须让消息循环以 STA 方式
    # 处理这些调用，否则会在 input-synchronous 状态触发 0x8001010d 崩溃。
    try:
        ctypes.windll.ole32.OleInitialize(None)
    except Exception:
        pass
    _warmup_modules()
    app = ReaderApp()
    # 后台加载语音库列表，不阻塞窗口启动；加载完刷新朗读菜单
    def _load_voices():
        try:
            app.speech.refresh_voices()
            win32gui.PostMessage(app.hwnd, win32con.WM_APP + 1, 0, 0)
        except Exception:
            pass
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
    # 命令行传入文件路径时自动打开（便于快捷方式/测试；支持 --debug 等开关混用）
    for _a in sys.argv[1:]:
        if os.path.isfile(_a):
            app.open_document(_a)
            break

    # 标准 STA 消息循环：GetMessageW 在等待期间会自动派发 COM 调用，
    # 无需 CoWaitForMultipleHandles 轮询（轮询反而会造成 input-sync 争用）。
    while True:
        r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if r in (0, -1):  # WM_QUIT 或错误
            return
        # Alt 或 F10 激活标准菜单栏：发 SC_KEYMENU 让系统进入菜单模式，
        # 助记符、方向键导航、Esc 退出、读屏朗读全部由 Windows 负责。
        if ((msg.message == win32con.WM_SYSKEYDOWN
             and msg.wParam == win32con.VK_MENU)
                or (msg.message == win32con.WM_KEYDOWN
                    and msg.wParam == win32con.VK_F10)):
            win32gui.PostMessage(app.hwnd, win32con.WM_SYSCOMMAND, SC_KEYMENU, 0)
            continue
        # F1 帮助文档
        if (msg.message == win32con.WM_KEYDOWN
                and msg.wParam == win32con.VK_F1):
            win32gui.PostMessage(app.hwnd, win32con.WM_COMMAND, MID_HELP_DOC, 0)
            continue
        # Ctrl 组合键：键盘消息发给子控件，必须在消息分派前拦截
        if _handle_hotkey(app, msg):
            continue
        # RichEdit 会吞掉 Tab，手动轮转焦点，保证纯键盘可达全部控件
        if (msg.message == win32con.WM_KEYDOWN
                and msg.wParam == win32con.VK_TAB):
            _cycle_tab(app, bool(win32api.GetKeyState(win32con.VK_SHIFT) & 0x8000))
            continue
        # 查找框内回车 = 查找下一个（窗口没有默认按钮，IsDialogMessageW
        # 不会自动发 IDOK，这里显式处理，与界面提示一致）
        if (msg.message == win32con.WM_KEYDOWN
                and msg.wParam == win32con.VK_RETURN
                and win32gui.GetFocus() == app.hwnds[ID["findedit"]]):
            app.find_next()
            continue
        if not user32.IsDialogMessageW(app.hwnd, ctypes.byref(msg)):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
