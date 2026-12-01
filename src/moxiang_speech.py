# -*- coding: utf-8 -*-
"""墨香电子书转换工坊 - 语音播报。

独立播报线程调用 Windows SAPI 语音引擎，播报期间队列主线程不等待、不阻塞。
措辞统一为规范书面语，只陈述执行对象与结果，不使用口语化表达。
"""
from __future__ import annotations

import queue
import threading
from pathlib import Path

_SENTINEL = object()


class SpeechEngine:
    def __init__(self, enabled: bool = True):
        self.enabled = bool(enabled)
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
        except queue.Empty:
            pass

    def say(self, text: str):
        if not self.enabled or not text:
            return
        self.q.put(str(text))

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
            except Exception:
                pass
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
