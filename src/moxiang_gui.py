# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 - 图形界面（单文件 / 批量排队 / 文本合并）"""
import moxiang_diag as _diag
import os
import sys
import re
import time
import threading
import queue
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

sys.path.insert(0, str(Path(__file__).parent))
import moxiang_core as core


# ---------- 读屏朗读层 ----------
class ScreenReader:
    def __init__(self):
        self.dll = None
        self.speak_fn = None
        self.available = False
        try:
            import ctypes
            dll_path = Path(__file__).parent / "nvdaControllerClient64.dll"
            if dll_path.exists():
                dll = ctypes.windll.LoadLibrary(str(dll_path))
                test = dll.nvdaController_testIfRunning
                test.restype = ctypes.c_long
                if test() == 0:
                    fn = dll.nvdaController_speakText
                    fn.argtypes = [ctypes.c_wchar_p]
                    fn.restype = ctypes.c_long
                    self.dll = dll
                    self.speak_fn = fn
                    self.available = True
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui.py:38")

    def say(self, text):
        if not self.available:
            return False
        try:
            return self.speak_fn(text) == 0
        except Exception:
            return False

    def cancel(self):
        if not self.available:
            return
        try:
            self.dll.nvdaController_cancelSpeech()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui.py:54")


SR = ScreenReader()


# ---------- Windows 通知栏 ----------
class ToastNotifier:
    """通过 Windows 原生通知栏播报状态；失败时静默降级，不影响主流程。"""

    def __init__(self):
        self.script = Path(__file__).parent / "show_toast.ps1"

    def show(self, title, body):
        if not self.script.exists():
            return False
        try:
            import subprocess
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(self.script), "-Title", title, "-Body", body],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
            )
            return True
        except Exception:
            return False


TOAST = ToastNotifier()

MODES = ["单文件转换", "批量转换", "TXT 合并"]
MODE_HINTS = {
    "单文件转换": "选择单个电子书，转换为 TXT 纯文本、EPUB 电子书或 PDF 文档。支持 PDF、EPUB、TXT、HTML、MOBI、AZW3、CHM、DOC、DOCX、RTF、MHT 等格式。",
    "批量转换": "选择文件夹，按自然顺序逐本排队转换；同一时刻仅处理一本。支持上述全部输入格式。",
    "TXT 合并": "选择文件夹，按自然顺序合并全部 TXT，输出大 TXT 与 EPUB 电子书。",
}

# 扩展功能书面化说明
EXTENSION_TEXT = (
    "当前功能：单文件转换、批量排队转换、TXT 合并输出。"
    "后续可扩展：章节目录自定义、插图人工校对、任务断点续处理、输出格式配置。"
    "全部识别与转换均在本机完成，不上传文档。"
)


class NativeA11y:
    """叠加原生 Win32 控件，供 NVDA 对象浏览读取状态与日志。"""

    WS_CHILD = 0x40000000
    WS_VISIBLE = 0x10000000
    WS_BORDER = 0x00800000
    WS_VSCROLL = 0x00200000
    SS_LEFT = 0x00000000
    ES_MULTILINE = 0x00000004
    ES_READONLY = 0x00000800
    ES_AUTOVSCROLL = 0x00000040
    WM_SETTEXT = 0x000C
    EM_SETSEL = 0x00B1
    EM_SCROLLCARET = 0x00B7

    def __init__(self, parent_hwnd):
        import ctypes
        from ctypes import wintypes
        self.u = ctypes.windll.user32
        self.u.CreateWindowExW.restype = wintypes.HWND
        self.u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR,
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
            wintypes.HINSTANCE, wintypes.LPVOID]
        self.u.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        self.u.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.BOOL]
        self.u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        self.u.SendMessageW.restype = ctypes.c_ssize_t
        self.u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM]
        self.parent = wintypes.HWND(parent_hwnd)
        self.status = self.u.CreateWindowExW(
            0, "Static", "就绪",
            self.WS_CHILD | self.WS_VISIBLE | self.SS_LEFT | self.WS_BORDER,
            0, 0, 10, 10, self.parent, None, None, None)
        self.log = self.u.CreateWindowExW(
            0, "Edit", "",
            self.WS_CHILD | self.WS_VISIBLE | self.WS_BORDER | self.WS_VSCROLL |
            self.ES_MULTILINE | self.ES_READONLY | self.ES_AUTOVSCROLL,
            0, 0, 10, 10, self.parent, None, None, None)
        self._log_text = ""

    def place(self, status_widget, log_widget):
        import ctypes
        from ctypes import wintypes
        pt = wintypes.POINT(0, 0)
        self.u.ClientToScreen(self.parent, ctypes.byref(pt))
        for hwnd, w in ((self.status, status_widget), (self.log, log_widget)):
            x = w.winfo_rootx() - pt.x + 1
            y = w.winfo_rooty() - pt.y + 1
            width = max(20, w.winfo_width() - 2)
            height = max(20, w.winfo_height() - 2)
            self.u.MoveWindow(hwnd, x, y, width, height, True)
            self.u.SetWindowPos(hwnd, wintypes.HWND(1), 0, 0, 0, 0, 0x0053)

    def set_status(self, text):
        self.u.SetWindowTextW(self.status, str(text))

    def append_log(self, text):
        self._log_text += str(text) + "\r\n"
        if len(self._log_text) > 20000:
            self._log_text = self._log_text[-15000:]
        self.u.SetWindowTextW(self.log, self._log_text)
        self.u.SendMessageW(self.log, self.EM_SETSEL, len(self._log_text), len(self._log_text))
        self.u.SendMessageW(self.log, self.EM_SCROLLCARET, 0, 0)


def system_high_contrast():
    try:
        import ctypes
        from ctypes import wintypes
        class HCF(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                        ("lpszDefaultScheme", wintypes.LPCWSTR)]
        hc = HCF(); hc.cbSize = ctypes.sizeof(HCF)
        ctypes.windll.user32.SystemParametersInfoW(0x001A, hc.cbSize, ctypes.byref(hc), 0)
        return bool(hc.dwFlags & 0x0001)
    except Exception:
        return False


HC = system_high_contrast()
if HC:
    BG, FG, ACCENT, MUTED = "#000000", "#FFFFFF", "#FFFF00", "#DDDDDD"
    ENTRY_BG = "#000000"
else:
    BG, FG, ACCENT, MUTED = "#FFFFFF", "#1A1A1A", "#1D5FA8", "#555555"
    ENTRY_BG = "#FFFFFF"

BASE_SIZE = 12 if not HC else 13
FONT = ("Microsoft YaHei", BASE_SIZE)
FONT_BIG = ("Microsoft YaHei", BASE_SIZE + 3, "bold")
FONT_SMALL = ("Microsoft YaHei", BASE_SIZE - 1)


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(core.APP_NAME)
        self.root.geometry("1020x780")
        self.root.configure(bg=BG)
        self.q = queue.Queue()
        self.running = False
        self.pause_ctrl = None
        self.font_scale = 1.0
        self.a11y = None
        self._last_say_time = 0.0
        self._last_step = -1
        self._last_msg = ""
        self._fmt_on_focus = ""
        self._mode_on_focus = ""
        self._queue_files = []
        self._build()
        self._bind_keys()
        self._apply_mode_quiet()
        self._poll()
        self.root.after(150, self._init_native_a11y)

    def _apply_mode_quiet(self):
        """初次布局时不播报，仅应用当前模式的控件可见性。"""
        mode = self._mode()
        self.path_label.config(text="文件路径：" if mode == "单文件转换" else "文件夹路径：")
        self.mode_hint.config(text=MODE_HINTS[mode])
        opts = self._fmt_options()
        if self.fmt_var.get() not in opts:
            self.fmt_var.set(opts[0])
        # 先全部隐藏，再按目标顺序重新 pack；btn_frame 始终已 pack，可作锚点
        self.queue_frame.pack_forget()
        self.perf_frame.pack_forget()
        if mode != "单文件转换":
            if mode == "批量转换":
                self.perf_frame.pack(fill="x", padx=18, pady=2,
                                     before=self.btn_frame)
            self.queue_frame.pack(fill="both", padx=18, pady=(2, 6),
                                  before=self.btn_frame)
        self.refresh_queue()

    def announce(self, text, speak=None):
        self.status.config(text=text)
        if self.a11y:
            self.a11y.set_status(text)
        SR.say(speak or text)

    def _announce_focus(self, widget, desc):
        def on_focus(event, d=desc):
            self.status.config(text=d)
            if self.a11y:
                self.a11y.set_status(d)
            self.root.after(60, lambda: SR.say(d))
        widget.bind("<FocusIn>", on_focus)

    # ---------- 原生无障碍控件 ----------
    def _init_native_a11y(self):
        try:
            self.a11y = NativeA11y(int(self.root.winfo_id()))
            self._place_native_a11y()
            self.root.bind("<Configure>", self._on_configure)
            self.a11y.set_status(self.status.cget("text"))
        except Exception:
            self.a11y = None

    def _on_configure(self, event=None):
        if event is not None and event.widget is not self.root:
            return
        self.root.after(30, self._place_native_a11y)

    def _place_native_a11y(self):
        if not self.a11y:
            return
        try:
            self.a11y.place(self.status, self.log_frame)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui.py:275")

    # ---------- 工作模式 ----------
    def _mode(self):
        return self.mode_var.get()

    def _fmt_options(self):
        if self._mode() == "单文件转换":
            return ["TXT 纯文本", "EPUB 电子书", "PDF 文档"]
        if self._mode() == "批量转换":
            return ["TXT 纯文本", "EPUB 电子书（带插图）"]
        return ["EPUB 电子书（含大 TXT）"]

    def _on_mode_focus(self, event=None):
        self._mode_on_focus = self._mode()
        self.announce(f"工作模式：{self._mode()}",
                      f"工作模式：{self._mode()}。上下键切换。{MODE_HINTS[self._mode()]}")

    def _on_mode_key(self, event=None):
        i = MODES.index(self._mode()) if self._mode() in MODES else 0
        i = (i - 1) % len(MODES) if event.keysym == "Up" else (i + 1) % len(MODES)
        self.mode_var.set(MODES[i])
        self._apply_mode()
        return "break"

    def _on_mode_focus_out(self, event=None):
        self._mode_on_focus = ""

    def _apply_mode(self):
        mode = self._mode()
        self.path_label.config(text="文件路径：" if mode == "单文件转换" else "文件夹路径：")
        self.mode_hint.config(text=MODE_HINTS[mode])
        opts = self._fmt_options()
        if self.fmt_var.get() not in opts:
            self.fmt_var.set(opts[0])
        self.queue_frame.pack_forget()
        self.perf_frame.pack_forget()
        if mode != "单文件转换":
            if mode == "批量转换":
                self.perf_frame.pack(fill="x", padx=18, pady=2,
                                     before=self.btn_frame)
            self.queue_frame.pack(fill="both", padx=18, pady=(2, 6),
                                  before=self.btn_frame)
        self.refresh_queue()
        self.announce(f"工作模式：{mode}。{MODE_HINTS[mode]}")

    # ---------- 输出格式 ----------
    def current_format(self):
        label = self.fmt_var.get()
        if label.startswith("TXT"):
            return "txt"
        if label.startswith("EPUB"):
            return "epub"
        return "pdf"

    def _on_fmt_focus(self, event=None):
        self._fmt_on_focus = self.fmt_var.get()
        self.announce(f"输出格式：{self.fmt_var.get()}",
                      f"输出格式：{self.fmt_var.get()}。上下键切换。")

    def _on_fmt_key(self, event=None):
        opts = self._fmt_options()
        i = opts.index(self.fmt_var.get()) if self.fmt_var.get() in opts else 0
        i = (i - 1) % len(opts) if event.keysym == "Up" else (i + 1) % len(opts)
        self.fmt_var.set(opts[i])
        self.announce(f"输出格式：{opts[i]}")
        return "break"

    def _on_fmt_focus_out(self, event=None):
        if self._fmt_on_focus and self._fmt_on_focus != self.fmt_var.get():
            self.announce(f"输出格式：{self.fmt_var.get()}")
        self._fmt_on_focus = ""

    # ---------- 性能档位 ----------
    def current_perf(self):
        label = self.worker_var.get()
        if label.startswith("自动"):
            return None, None
        if label.startswith("多进程"):
            return core.HW["max_workers"], 8
        m = re.search(r"(\d+)\s*线程", label)
        return None, (int(m.group(1)) if m else None)

    def _on_worker_focus(self, event=None):
        label = self.worker_var.get()
        self.announce(f"性能档：{label}", f"性能档：{label}。上下键切换。")
        self._worker_on_focus = label

    def _on_worker_key(self, event=None):
        labels = self.worker_labels
        i = labels.index(self.worker_var.get()) if self.worker_var.get() in labels else 0
        i = (i - 1) % len(labels) if event.keysym == "Up" else (i + 1) % len(labels)
        self.worker_var.set(labels[i])
        self.announce(f"性能档：{labels[i]}")
        return "break"

    def _on_worker_focus_out(self, event=None):
        if getattr(self, "_worker_on_focus", "") and self._worker_on_focus != self.worker_var.get():
            self.announce(f"性能档：{self.worker_var.get()}")
        self._worker_on_focus = ""

    # ---------- 队列预览 ----------
    def refresh_queue(self):
        self.queue_list.delete(0, "end")
        self._queue_files = []
        path = self.path_var.get()
        mode = self._mode()
        if not path or mode == "单文件转换":
            return
        if mode == "批量转换":
            files = core.discover_books(path)
        else:
            files = core.sort_paths([p for p in Path(path).rglob("*.txt") if p.is_file()])
        self._queue_files = files
        for i, f in enumerate(files, 1):
            self.queue_list.insert("end", f"{i:04d}  {f.name}")

    def _announce_list_item(self, event=None):
        sel = self.queue_list.curselection()
        if not sel:
            return
        text = self.queue_list.get(sel[0])
        idx = int(sel[0]) + 1
        msg = f"队列第 {idx} 项：{text}"
        self.status.config(text=msg)
        if self.a11y:
            self.a11y.set_status(msg)
        SR.say(msg)

    # ---------- 进度播报 ----------
    def _say_progress(self, msg, ratio):
        step = int(ratio * 10)
        now = time.monotonic()
        changed = (not self._last_msg.startswith(msg.split(" ")[0]))
        if (step != self._last_step or changed) and (now - self._last_say_time > 0.8 or step == 10):
            pct = int(ratio * 100)
            text = f"{pct}%  {msg}"
            self.status.config(text=text)
            if self.a11y:
                self.a11y.set_status(text)
                if step != self._last_step:
                    self.a11y.append_log(text)
            SR.say(f"进度 {pct}%。{msg}")
            self._last_say_time = now
        self._last_step = step
        self._last_msg = msg

    def _build(self):
        r = self.root
        st = ttk.Style()
        st.configure(".", font=FONT, background=BG, foreground=FG)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("TFrame", background=BG)
        st.configure("TLabelframe", background=BG, foreground=FG)
        st.configure("TLabelframe.Label", background=BG, foreground=FG)
        st.configure("TEntry", fieldbackground=ENTRY_BG, foreground=FG)
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.configure("TRadiobutton", background=BG, foreground=FG)
        try:
            st.configure("Accent.TButton", font=("Microsoft YaHei", BASE_SIZE, "bold"),
                         foreground="#FFFFFF" if not HC else "#000000", background=ACCENT)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui.py:437")
        r.option_add("*Font", FONT)

        # 1. 工作模式
        f0 = ttk.LabelFrame(r, text=" 第1步 工作模式 ", padding=10)
        f0.pack(fill="x", padx=18, pady=8)
        self.mode_var = tk.StringVar(value=MODES[0])
        mc = ttk.Entry(f0, textvariable=self.mode_var, state="readonly", width=20, name="mode")
        mc.pack(side="left")
        self._announce_focus(mc, "工作模式。上下键切换。")
        mc.bind("<FocusIn>", self._on_mode_focus)
        mc.bind("<FocusOut>", self._on_mode_focus_out)
        mc.bind("<KeyPress-Up>", self._on_mode_key)
        mc.bind("<KeyPress-Down>", self._on_mode_key)
        tk.Label(f0, text="↑↓", font=FONT_SMALL, bg=BG, fg=MUTED).pack(side="left", padx=6)
        self.mode_hint = tk.Label(f0, text=MODE_HINTS[MODES[0]], font=FONT_SMALL,
                                  bg=BG, fg=MUTED, anchor="w")
        self.mode_hint.pack(side="left", fill="x", expand=True, padx=8)

        # 2. 路径
        f1 = ttk.LabelFrame(r, text=" 第2步 选择路径 ", padding=10)
        f1.pack(fill="x", padx=18, pady=6)
        self.path_label = tk.Label(f1, text="文件路径：", font=FONT, bg=BG, fg=FG)
        self.path_label.pack(side="left")
        self.path_var = tk.StringVar()
        e = ttk.Entry(f1, textvariable=self.path_var, font=FONT, width=62, name="srcpath")
        e.pack(side="left", fill="x", expand=True, padx=(4, 8))
        e.configure(state="readonly")
        self._announce_focus(e, "路径，只读。按 Alt+B 浏览。")
        self.browse_btn = ttk.Button(f1, text="浏览(B)…", command=self.pick_path, name="browse")
        self.browse_btn.pack(side="left")
        self._announce_focus(self.browse_btn, "浏览路径。回车激活。")

        # 3. 转换设置
        f2 = ttk.LabelFrame(r, text=" 第3步 转换设置 ", padding=10)
        f2.pack(fill="x", padx=18, pady=6)
        tk.Label(f2, text="输出格式：", font=FONT, bg=BG, fg=FG).pack(side="left")
        self.fmt_var = tk.StringVar(value=self._fmt_options()[0])
        self.fmt_combo = ttk.Entry(f2, textvariable=self.fmt_var,
                                   state="readonly", width=22, name="fmt")
        self.fmt_combo.pack(side="left", padx=6)
        tk.Label(f2, text="↑↓", font=FONT_SMALL, bg=BG, fg=MUTED).pack(side="left")
        self.fmt_combo.bind("<FocusIn>", self._on_fmt_focus)
        self.fmt_combo.bind("<FocusOut>", self._on_fmt_focus_out)
        self.fmt_combo.bind("<KeyPress-Up>", self._on_fmt_key)
        self.fmt_combo.bind("<KeyPress-Down>", self._on_fmt_key)

        self.perf_frame = tk.Frame(r, bg=BG)
        tk.Label(self.perf_frame, text="性能档：", font=FONT_SMALL, bg=BG, fg=MUTED).pack(side="left", padx=(18, 2))
        maxth = max(2, core.HW["threads"])
        self.worker_labels = ["自动（推荐）"] + [f"{k} 线程" for k in sorted({4, 8, maxth}) if 2 <= k <= maxth]
        if core.HW["max_workers"] > 1:
            self.worker_labels.append("多进程（内存足）")
        self.worker_var = tk.StringVar(value=self.worker_labels[0])
        wc = ttk.Entry(self.perf_frame, textvariable=self.worker_var, state="readonly",
                       width=18, name="workers")
        wc.pack(side="left", padx=3)
        self._announce_focus(wc, "性能档。上下键切换。")
        wc.bind("<FocusIn>", self._on_worker_focus)
        wc.bind("<FocusOut>", self._on_worker_focus_out)
        wc.bind("<KeyPress-Up>", self._on_worker_key)
        wc.bind("<KeyPress-Down>", self._on_worker_key)

        # 4. 输出位置
        f3 = ttk.LabelFrame(r, text=" 第4步 输出位置 ", padding=10)
        f3.pack(fill="x", padx=18, pady=6)
        self.out_var = tk.StringVar(value=str(Path.home() / "Documents" / "墨香转换输出"))
        oe = ttk.Entry(f3, textvariable=self.out_var, font=FONT, width=62, name="outdir")
        oe.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._announce_focus(oe, "输出目录。按 Alt+D 选择。")
        ob = ttk.Button(f3, text="选择(D)…", command=self.pick_out, name="pickout")
        ob.pack(side="left")
        self._announce_focus(ob, "选择输出目录。")

        # 队列预览
        self.queue_frame = ttk.LabelFrame(r, text=" 队列预览（按自然顺序） ", padding=6)
        self.queue_list = tk.Listbox(self.queue_frame, font=FONT_SMALL, height=5,
                                     bg="#FAFAFA" if not HC else "#000000", fg=FG,
                                     relief="flat", name="queue")
        self.queue_list.pack(fill="both", expand=True)
        self._announce_focus(self.queue_list, "队列预览。上下键浏览。")
        self.queue_list.bind("<FocusIn>", self._announce_list_item)
        self.queue_list.bind("<KeyRelease-Up>", self._announce_list_item)
        self.queue_list.bind("<KeyRelease-Down>", self._announce_list_item)
        self.queue_list.bind("<Home>", self._announce_list_item)
        self.queue_list.bind("<End>", self._announce_list_item)

        # 按钮
        self.btn_frame = tk.Frame(r, bg=BG)
        self.btn_frame.pack(fill="x", padx=18, pady=8)
        self.go_btn = ttk.Button(self.btn_frame, text="开始(G)", command=self.start,
                                 style="Accent.TButton", name="go")
        self.go_btn.pack(side="left", padx=(0, 6))
        self._announce_focus(self.go_btn, "开始转换。回车激活。")
        self.pause_btn = ttk.Button(self.btn_frame, text="暂停(S)", command=self.pause,
                                    state="disabled", name="pause")
        self.pause_btn.pack(side="left", padx=3)
        self._announce_focus(self.pause_btn, "暂停任务。回车激活。")
        self.resume_btn = ttk.Button(self.btn_frame, text="继续(R)", command=self.resume,
                                     state="disabled", name="resume")
        self.resume_btn.pack(side="left", padx=3)
        self._announce_focus(self.resume_btn, "继续任务。回车激活。")
        self.stop_btn = ttk.Button(self.btn_frame, text="停止(X)", command=self.stop,
                                   state="disabled", name="stop")
        self.stop_btn.pack(side="left", padx=3)
        self._announce_focus(self.stop_btn, "停止任务。回车激活。")
        hb = ttk.Button(self.btn_frame, text="快捷键(F1)", command=self.show_help, name="help")
        hb.pack(side="left", padx=4)
        self._announce_focus(hb, "快捷键说明。")
        fb = ttk.Button(self.btn_frame, text="字号+", command=self.bigger_font, name="fontup")
        fb.pack(side="left", padx=4)
        self._announce_focus(fb, "增大字号。")

        # 进度条
        pf = tk.Frame(r, bg=BG)
        pf.pack(fill="x", padx=18, pady=2)
        tk.Label(pf, text="转换进度：", font=FONT_SMALL, bg=BG, fg=FG).pack(side="left")
        self.pb = ttk.Progressbar(pf, mode="determinate", length=420, name="progress")
        self.pb.pack(side="left", fill="x", expand=True, padx=6)
        self.pct = tk.Label(pf, text="0%", font=FONT_SMALL, bg=BG, fg=FG, width=5)
        self.pct.pack(side="left")

        # 进度详情：页数、已用时长、剩余时长（书面化字段，无冗余措辞）
        self.detail = tk.Label(
            r, text="总计 -- 页｜已识别 -- 页｜剩余 -- 页｜已用 --:--｜剩余 --:--｜总计 --:--",
            font=FONT_SMALL, bg=BG, fg=FG, anchor="w", name="detail")
        self.detail.pack(fill="x", padx=18)

        # 状态栏
        self.status = tk.Label(r, text="就绪", font=FONT, bg=BG, fg=ACCENT,
                               anchor="w", wraplength=980, justify="left", name="status")
        self.status.pack(fill="x", padx=18, pady=6)

        # 扩展功能说明
        ef = ttk.LabelFrame(r, text=" 功能说明 ", padding=6)
        ef.pack(fill="x", padx=18, pady=(0, 4))
        tk.Label(ef, text=EXTENSION_TEXT, font=FONT_SMALL, bg=BG, fg=MUTED,
                 anchor="w", wraplength=960, justify="left").pack(fill="x")

        # 日志
        lf = ttk.LabelFrame(r, text=" 转换日志 ", padding=6)
        lf.pack(fill="both", expand=True, padx=18, pady=6)
        self.log_frame = lf
        self.log = scrolledtext.ScrolledText(lf, font=("Consolas", BASE_SIZE - 1), wrap="word",
                                             bg="#FAFAFA" if not HC else "#000000",
                                             fg=FG, relief="flat", name="log")
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")
        self._announce_focus(self.log, "转换日志。方向键浏览。")

    def _bind_keys(self):
        r = self.root
        r.bind("<Alt-b>", lambda e: self.pick_path())
        r.bind("<Alt-B>", lambda e: self.pick_path())
        r.bind("<Alt-m>", lambda e: r.nametowidget("mode").focus_set())
        r.bind("<Alt-M>", lambda e: r.nametowidget("mode").focus_set())
        r.bind("<Alt-f>", lambda e: self.fmt_combo.focus_set())
        r.bind("<Alt-F>", lambda e: self.fmt_combo.focus_set())
        r.bind("<Alt-2>", lambda e: r.nametowidget("workers").focus_set())
        r.bind("<Alt-d>", lambda e: self.pick_out())
        r.bind("<Alt-D>", lambda e: self.pick_out())
        r.bind("<Alt-3>", lambda e: r.nametowidget("outdir").focus_set())
        r.bind("<Alt-g>", lambda e: self.start())
        r.bind("<Alt-G>", lambda e: self.start())
        r.bind("<Alt-s>", lambda e: self.pause())
        r.bind("<Alt-S>", lambda e: self.pause())
        r.bind("<Alt-r>", lambda e: self.resume())
        r.bind("<Alt-R>", lambda e: self.resume())
        r.bind("<Alt-x>", lambda e: self.stop())
        r.bind("<Alt-X>", lambda e: self.stop())
        r.bind("<F1>", lambda e: self.show_help())
        r.bind("<Control-o>", lambda e: self.pick_path())
        r.bind("<Control-O>", lambda e: self.pick_path())
        r.bind("<Control-s>", lambda e: self.start())
        r.bind("<Control-S>", lambda e: self.start())
        r.bind("<Control-plus>", lambda e: self.bigger_font())

    def bigger_font(self):
        self.font_scale = min(self.font_scale + 0.1, 1.8)
        size = int(BASE_SIZE * self.font_scale)
        self.status.config(font=("Microsoft YaHei", size))
        self.log.config(font=("Consolas", size - 1))
        self.announce(f"字号：{size}")

    def log_msg(self, msg):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        if self.a11y:
            self.a11y.append_log(msg)

    def pick_path(self):
        mode = self._mode()
        if mode == "单文件转换":
            p = filedialog.askopenfilename(
                title="选择电子书文件",
                filetypes=[("电子书", "*.pdf *.epub *.txt *.mobi *.azw3 *.azw *.prc *.fb2 *.html *.htm *.xhtml"),
                           ("所有文件", "*.*")])
        else:
            p = filedialog.askdirectory(title="选择电子书文件夹")
        if p:
            self.path_var.set(p)
            self.refresh_queue()
            self.announce(f"已选择：{Path(p).name}", f"已选择：{p}。队列 {len(self._queue_files)} 项。")

    def pick_out(self):
        p = filedialog.askdirectory(title="选择输出目录")
        if p:
            self.out_var.set(p)
            self.announce(f"输出目录：{p}")

    def show_help(self):
        messagebox.showinfo("快捷键",
            "Alt+M  工作模式（↑↓ 切换）\n"
            "Alt+B / Ctrl+O  选择路径\n"
            "Alt+F  输出格式（↑↓ 切换）\n"
            "Alt+2  性能档（↑↓ 切换）\n"
            "Alt+D  输出目录\n"
            "Alt+G / Ctrl+S  开始\n"
            "Alt+S  暂停\n"
            "Alt+R  继续\n"
            "Alt+X  停止\n"
            "Ctrl++  增大字号\n"
            "F1  快捷键说明\n"
            "Tab / Shift+Tab  切换控件\n"
            "回车 / 空格  激活控件")

    # ---------- 任务控制 ----------
    def _set_buttons(self, running=False, paused=False):
        self.go_btn.configure(state="disabled" if running else "normal")
        self.pause_btn.configure(state="normal" if (running and not paused) else "disabled")
        self.resume_btn.configure(state="normal" if (running and paused) else "disabled")
        self.stop_btn.configure(state="normal" if running else "disabled")

    def start(self):
        path = self.path_var.get()
        if not path:
            self.announce("请先选择路径", "请先选择路径。按 Alt+B 浏览。")
            messagebox.showwarning("提示", "请先选择路径")
            return
        if self.running:
            return
        mode = self._mode()
        if mode != "单文件转换" and not self._queue_files:
            self.announce("所选文件夹内没有可处理的文件")
            messagebox.showwarning("提示", "所选文件夹内没有可处理的文件")
            return
        self.running = True
        self.pause_ctrl = core.PauseController()
        self._set_buttons(running=True)
        self.pb["value"] = 0
        self.pct.config(text="0%")
        self.detail.config(text="总计 -- 页｜已识别 -- 页｜剩余 -- 页｜已用 --:--｜剩余 --:--｜总计 --:--")
        self._last_step = -1
        self._last_msg = ""
        self._last_say_time = 0.0
        self._last_notify_key = None
        self.announce(f"正在处理：{Path(path).name}")
        self.log_msg(f"\n===== {mode}：{Path(path).name} =====")
        self.log_msg(f"路径：{path}\n输出格式：{self.fmt_var.get()}\n输出目录：{self.out_var.get()}")
        threading.Thread(target=self._work, args=(path, mode), daemon=True).start()

    def pause(self):
        if not self.running or self.pause_ctrl is None or self.pause_ctrl.paused:
            return
        self.pause_ctrl.pause()
        self._set_buttons(running=True, paused=True)
        self.announce("任务已暂停", "任务已暂停。按 Alt+R 继续。")
        self.log_msg("[状态] 任务已暂停")

    def resume(self):
        if not self.running or self.pause_ctrl is None or not self.pause_ctrl.paused:
            return
        self.pause_ctrl.resume()
        self._set_buttons(running=True)
        self.announce("任务已继续", "任务已继续。")
        self.log_msg("[状态] 任务已继续")

    def stop(self):
        if not self.running or self.pause_ctrl is None:
            return
        self.pause_ctrl.request_stop()
        self._set_buttons(running=True, paused=False)
        self.stop_btn.configure(state="disabled")
        self.announce("正在停止任务", "正在停止任务。")
        self.log_msg("[状态] 已请求停止")

    def _progress(self, msg, ratio, stats=None):
        self.q.put(("progress", msg, ratio, stats))

    def _work(self, path, mode):
        try:
            out = self.out_var.get()
            pc = self.pause_ctrl
            w, th = self.current_perf()
            if mode == "单文件转换":
                res = core.convert(path, out, self.current_format(), True,
                                   progress=self._progress, workers=w, threads=th,
                                   pause_ctrl=pc)
            elif mode == "批量转换":
                res = core.batch_convert(path, out, self.current_format(), True,
                                         progress=self._progress, workers=w, threads=th,
                                         pause_ctrl=pc,
                                         keep_images=(self.current_format() == "epub"))
            else:
                res = core.merge_txts(path, out, progress=self._progress, pause_ctrl=pc)
            self.q.put(("result", res, mode))
        except core.TaskStopped:
            self.q.put(("stopped", None, mode))
        except Exception as e:
            import traceback
            self.q.put(("error", str(e), traceback.format_exc()))

    def _result_message(self, res, mode):
        if isinstance(res, core.ConvertResult):
            if res.mode == "stopped":
                return "任务已停止"
            return (f"转换完成：{Path(res.output).name}。"
                    f"{res.chars} 字，{res.paragraphs} 段，耗时 {res.elapsed} 秒。")
        if isinstance(res, core.BatchResult):
            return (f"批量转换完成：共 {res.total} 本，成功 {res.succeeded} 本，"
                    f"失败 {res.failed} 本，耗时 {res.elapsed} 秒。")
        if isinstance(res, core.MergeResult):
            return (f"文本合并完成：{res.files} 个文件，{res.chapters} 章，"
                    f"{res.chars} 字，耗时 {res.elapsed} 秒。")
        return "任务已完成"

    def _update_detail(self, stats):
        """刷新进度详情：页数、已用时长、剩余时长、进度。字段简洁书面化。"""
        if not stats:
            return
        pt = stats.get("pages_total", 0) or 0
        pd = stats.get("pages_done", 0) or 0
        bi = stats.get("book_index", 0) or 0
        bt = stats.get("book_total", 0) or 0
        pages = (f"总计 {pt} 页｜已识别 {pd} 页｜剩余 {max(0, pt-pd)} 页"
                 if pt else "总计 -- 页｜已识别 -- 页｜剩余 -- 页")
        self.detail.config(text=(
            f"第 {bi}/{bt} 本｜{pages}"
            f"｜已用 {core.fmt_duration(stats.get('elapsed'))}"
            f"｜剩余 {core.fmt_duration(stats.get('remaining'))}"
            f"｜总计 {core.fmt_duration(stats.get('total'))}"
        ))

    def _notify_book(self, stats):
        """每本开始与完成时通过读屏与通知栏播报：书名、第几本、共几本。"""
        if not stats:
            return
        name = stats.get("book_name", "")
        bi, bt = stats.get("book_index", 0), stats.get("book_total", 0)
        event = stats.get("event", "")
        if not name or not bt or not event:
            return
        key = f"{event}:{bi}/{bt}:{name}"
        if key == getattr(self, "_last_notify_key", None):
            return
        self._last_notify_key = key
        if event == "book_start":
            body = f"开始识别第 {bi}/{bt} 本：{name}"
            SR.say(body)
            self.log_msg("[通知] " + body)
        elif event == "book_done":
            body = f"识别完成：{name}（第 {bi}/{bt} 本）"
            SR.say(body)
            TOAST.show("墨香电子书", body)
            self.log_msg("[通知] " + body)

    def _poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                if len(item) == 4:
                    kind, a, b, c = item
                else:
                    kind, a, b = item
                    c = None
                if kind == "progress":
                    p = int(b * 100)
                    self.pb["value"] = p
                    self.pct.config(text=f"{p}%")
                    self._update_detail(c)
                    if c and c.get("event") in ("book_start", "book_done"):
                        self._notify_book(c)
                    self._say_progress(a, b)
                elif kind == "result":
                    self.running = False
                    self.pause_ctrl = None
                    self._set_buttons(running=False)
                    self.pb["value"] = 100
                    self.pct.config(text="100%")
                    msg = self._result_message(a, b)
                    self.detail.config(text="处理完成｜" + msg)
                    TOAST.show("墨香电子书", msg)
                    self.announce(msg)
                    self.log_msg("[完成] " + msg)
                    for w in getattr(a, "warnings", []) or []:
                        self.log_msg("[提示] " + w)
                    results = getattr(a, "results", None)
                    if results is None and hasattr(a, "output"):
                        if a.output:
                            self.log_msg("输出路径：" + a.output)
                    elif results:
                        for x in results:
                            self.log_msg(f"  {Path(x.source).name} → "
                                         f"{Path(x.output).name if x.output else '失败'}")
                    if hasattr(a, "txt_output") and a.txt_output:
                        self.log_msg("大 TXT：" + a.txt_output)
                    if hasattr(a, "epub_output") and a.epub_output:
                        self.log_msg("EPUB：" + a.epub_output)
                    messagebox.showinfo("任务完成", msg)
                elif kind == "stopped":
                    self.running = False
                    self.pause_ctrl = None
                    self._set_buttons(running=False)
                    self.announce("任务已停止")
                    self.log_msg("[状态] 任务已停止")
                    messagebox.showinfo("任务已停止", "任务已停止")
                elif kind == "error":
                    self.running = False
                    self.pause_ctrl = None
                    self._set_buttons(running=False)
                    self.announce(f"任务失败：{a}")
                    self.log_msg("[错误] " + a + "\n" + (b or ""))
                    messagebox.showerror("任务失败", a)
        except queue.Empty as _e:
            _diag.swallow(_e, "moxiang_gui.py:863")
        self.root.after(150, self._poll)


def _bring_to_front(root):
    try:
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.after(1000, lambda: root.attributes("-topmost", False))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_gui.py:874")


def main():
    root = tk.Tk()
    app = App(root)
    root.after(200, lambda: _bring_to_front(root))
    root.after(350, lambda: app.browse_btn.focus_set())
    root.mainloop()


if __name__ == "__main__":
    main()
