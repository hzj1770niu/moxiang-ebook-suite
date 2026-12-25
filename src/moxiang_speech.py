# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 - 语音播报。

独立播报线程调用 Windows SAPI 语音引擎，播报期间队列主线程不等待、不阻塞。
措辞统一为规范书面语，只陈述执行对象与结果，不使用口语化表达。
"""
from __future__ import annotations

import moxiang_diag as _diag
import ctypes
import os
import queue
import threading
import time
from ctypes import wintypes
from pathlib import Path

_SENTINEL = object()

# 读屏检测缓存：NVDA 可能在本程序启动之后才启动，缓存 10 秒即可兼顾
# 「迟早能发现」与「不必每条播报都去调一次 DLL」。
_SR_CACHE = {"at": 0.0, "on": False}


def _nvda_test_if_running() -> bool:
    """探测 NVDA 是否在运行，用完立刻 FreeLibrary 释放 DLL。

    这里绝不能用 ctypes.WinDLL / LoadLibrary 之后就把句柄留在进程里：
    Windows 会把已载入的 DLL 文件锁到进程退出，导致覆盖安装或补丁更新时
    「无法复制文件 / 拒绝访问 / 错误 5」。这个错误跟用户用不用 NVDA 无关，
    只要程序启动过就会发生——因为探测本身就会加载这个 DLL。
    """
    k32 = ctypes.windll.kernel32
    k32.LoadLibraryW.argtypes = [wintypes.LPCWSTR]
    k32.LoadLibraryW.restype = wintypes.HMODULE
    k32.GetProcAddress.argtypes = [wintypes.HMODULE, wintypes.LPCSTR]
    k32.GetProcAddress.restype = ctypes.c_void_p
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]
    k32.FreeLibrary.restype = wintypes.BOOL

    path = str(Path(__file__).with_name("nvdaControllerClient64.dll"))
    if not os.path.isfile(path):
        return False
    h = k32.LoadLibraryW(path)
    if not h:
        return False
    try:
        p = k32.GetProcAddress(h, b"nvdaController_testIfRunning")
        if not p:
            return False
        fn = ctypes.CFUNCTYPE(ctypes.c_long)(p)
        return fn() == 0
    finally:
        # 无论探测成功失败，都必须释放；否则 DLL 会一直锁住文件。
        try:
            k32.FreeLibrary(h)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_speech.py:56")


def nvda_say(text: str) -> bool:
    """请 NVDA 直接朗读一句话；已经交给 NVDA 朗读时返回 True。

    为什么不能只靠 UIA 通知：UIA 的 Notification 事件要不要朗读，取决于
    读屏软件的实现和用户的设置，实测有的环境里被静默丢弃——用户按 Delete
    删除任务后一句提示也听不到。NVDA 官方控制器接口是「请你朗读这句话」的
    显式请求，返回值就是已排进朗读队列的确认，界面反馈以它为主通道。

    与探测函数一样，DLL 用完立刻 FreeLibrary：句柄留在进程里会锁住文件，
    导致覆盖安装时「无法复制文件 / 拒绝访问」。
    """
    if not text:
        return False
    # 先看缓存：NVDA 没在跑就不必每次去加载 DLL
    if not screen_reader_running():
        return False
    k32 = ctypes.windll.kernel32
    k32.LoadLibraryW.argtypes = [wintypes.LPCWSTR]
    k32.LoadLibraryW.restype = wintypes.HMODULE
    k32.GetProcAddress.argtypes = [wintypes.HMODULE, wintypes.LPCSTR]
    k32.GetProcAddress.restype = ctypes.c_void_p
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]
    k32.FreeLibrary.restype = wintypes.BOOL

    path = str(Path(__file__).with_name("nvdaControllerClient64.dll"))
    if not os.path.isfile(path):
        return False
    h = k32.LoadLibraryW(path)
    if not h:
        return False
    try:
        p = k32.GetProcAddress(h, b"nvdaController_speakText")
        if not p:
            return False
        fn = ctypes.CFUNCTYPE(ctypes.c_long, wintypes.LPCWSTR)(p)
        return fn(str(text)) == 0
    except Exception:
        return False
    finally:
        try:
            k32.FreeLibrary(h)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_speech.py:101")


def screen_reader_running() -> bool:
    """当前是否有 NVDA 在运行。

    有读屏时，界面上的状态变化通过 UIA 通知直接交给读屏播报；如果内置
    SAPI 播报同时开口，两套声音会重叠、互相打断，用户听到的是半句话。
    因此检测到读屏就把内置播报静音，把播报权完全让给读屏。
    """
    now = time.monotonic()
    if now - _SR_CACHE["at"] < 10.0:
        return _SR_CACHE["on"]
    try:
        on = _nvda_test_if_running()
    except Exception:
        on = False
    _SR_CACHE["at"] = now
    _SR_CACHE["on"] = bool(on)
    return _SR_CACHE["on"]


class SpeechEngine:
    def __init__(self, enabled: bool = True):
        self.enabled = bool(enabled)
        # 读屏在跑：内置播报让位，避免两个声音重叠。
        self.external_reader = screen_reader_running()
        self.q: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="MoxiangSpeech")
        self.thread.start()

    def set_enabled(self, on: bool):
        self.enabled = bool(on)
        if not on:
            self._clear()

    def _clear(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty as _e:
            _diag.swallow(_e, "moxiang_speech.py:143")

    def say(self, text: str) -> bool:
        """把一句话交给内置语音；真的排进朗读队列时返回 True。"""
        if not self.enabled or not text:
            return False
        # 读屏在运行：读屏会朗读同一句，这里让位，避免两个声音重叠。
        if screen_reader_running():
            self.external_reader = True
            return False
        self.external_reader = False
        self.q.put(str(text))
        return True

    def shutdown(self):
        self.q.put(_SENTINEL)

    def _run(self):
        voice = None
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            # 优先选择中文语音；未安装中文语音时使用系统默认语音
            try:
                for v in voice.GetVoices():
                    desc = str(v.GetDescription())
                    if ("Huihui" in desc or "Chinese" in desc
                            or "中文" in desc or "Yaoyao" in desc
                            or "Kangkang" in desc):
                        voice.Voice = v
                        break
            except Exception as _e:
                _diag.swallow(_e, "moxiang_speech.py:177")
        except Exception:
            voice = None
        while True:
            item = self.q.get()
            if item is _SENTINEL:
                break
            if voice is None:
                continue
            try:
                voice.Speak(str(item), 0)      # SVSFDefault：在播报线程内同步朗读
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 播报文案：文件名、处理结果、输出位置 + 上一步 / 当前 / 下一步三步状态
# ---------------------------------------------------------------------------
def result_text(task) -> str:
    from moxiang_queue import STATUS_TEXT
    st = STATUS_TEXT.get(task.status, task.status)
    m = {"done": "成功", "failed": "失败", "skipped": "已跳过",
         "cancelled": "已取消", "encrypted": "需要密码"}
    base = m.get(task.status, st)
    if task.status == "failed" and task.error:
        base += "，原因：" + task.error
    return base


def compose_task_speech(index: int, task, total: int, prev_desc: str,
                        next_task, next_index: int = -1) -> str:
    name = Path(task.source).name if task.kind == "convert" else (task.title or Path(task.source).name)
    cur = "任务 %d 处理结果：%s，文件：%s" % (index + 1, result_text(task), name)
    prev = prev_desc or "尚无已处理任务"
    next_no = (next_index + 1) if next_index >= 0 else (index + 2)
    nxt = ("开始处理任务 %d：%s" % (next_no,
           Path(next_task.source).name if next_task.kind == "convert"
           else (next_task.title or Path(next_task.source).name))
           if next_task is not None else "队列中已无待处理任务")
    loc = task.output if task.output else "无"
    return ("任务 %d 处理完毕。文件：%s。处理结果：%s。输出文件位置：%s。"
            "上一步：%s。当前：%s。下一步：%s。"
            % (index + 1, name, result_text(task), loc, prev, cur, nxt))


def compose_summary_speech(success: int, failed: int, out_dir: str) -> str:
    return ("队列执行完毕。成功 %d 条，失败 %d 条。输出目录：%s。"
            % (success, failed, out_dir))
