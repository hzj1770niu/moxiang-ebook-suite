# -*- coding: utf-8 -*-
"""导出进度窗口（独立进程）。

阅读器 / 转换工坊在导出时把进度写进一个 JSON 状态文件，本程序在**单独的
进程、单独的窗口**里读它并显示：
    书名与目标格式
    总页数 / 已导出页数 / 剩余页数
    预计总时长 / 已用时长 / 剩余时长
导出结束（done=true）后显示结果，8 秒后自动关闭。

用法：pythonw moxiang_export_progress.py <状态文件路径>
"""
import moxiang_diag as _diag
import json
import os
import sys
import time

import tkinter as tk
from tkinter import ttk

POLL_MS = 400          # 读状态文件间隔
AUTO_CLOSE_MS = 8000   # 完成后自动关闭
STALE_SEC = 40         # 多久没更新视为导出进程已退出

FONT = ("Microsoft YaHei UI", 13)
FONT_BIG = ("Microsoft YaHei UI", 15, "bold")
FONT_SMALL = ("Microsoft YaHei UI", 11)


def fmt_dur(sec):
    """秒 -> 中文时长；None 表示还在估算。"""
    if sec is None:
        return "估算中"
    try:
        sec = max(0, int(round(float(sec))))
    except (TypeError, ValueError):
        return "估算中"
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return "%d 小时 %d 分" % (h, m) if m else "%d 小时" % h
    if m:
        return "%d 分 %d 秒" % (m, s)
    return "%d 秒" % s


def fmt_num(n):
    try:
        return "{:,}".format(int(n))
    except (TypeError, ValueError):
        return "0"


class ProgressWindow:
    def __init__(self, root, state_path):
        self.root = root
        self.path = state_path
        self.last_change = time.time()
        self.done_at = None
        self.closed = False

        root.title("导出进度")
        root.geometry("620x300+%d+%d" % (260, 180))
        root.minsize(560, 290)
        root.configure(bg="#ffffff")
        try:
            root.attributes("-topmost", False)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_export_progress.py:68")

        self.v_title = tk.StringVar(value="正在准备导出…")
        self.v_fmt = tk.StringVar(value="")
        self.v_pages = tk.StringVar(value="页数：统计中…")
        self.v_time = tk.StringVar(value="时长：统计中…")
        self.v_chars = tk.StringVar(value="")
        self.v_status = tk.StringVar(value="正在准备导出…")

        pad = {"padx": 22}
        ttk.Label(root, textvariable=self.v_title, font=FONT_BIG).pack(
            anchor="w", pady=(18, 2), **pad)
        ttk.Label(root, textvariable=self.v_fmt, font=FONT_SMALL,
                  foreground="#444444").pack(anchor="w", **pad)

        self.bar = ttk.Progressbar(root, orient="horizontal", mode="determinate",
                                   maximum=100.0, length=560)
        self.bar.pack(fill="x", pady=(14, 10), **pad)

        ttk.Label(root, textvariable=self.v_pages, font=FONT).pack(anchor="w", **pad)
        ttk.Label(root, textvariable=self.v_time, font=FONT).pack(anchor="w", pady=(6, 0), **pad)
        ttk.Label(root, textvariable=self.v_chars, font=FONT_SMALL,
                  foreground="#444444").pack(anchor="w", pady=(6, 0), **pad)

        ttk.Separator(root, orient="horizontal").pack(fill="x", pady=14, **pad)
        ttk.Label(root, textvariable=self.v_status, font=FONT,
                  wraplength=560).pack(anchor="w", **pad)

        self.after_id = root.after(120, self.poll)

    # ---------------- 状态文件 ----------------
    def read_state(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def poll(self):
        if self.closed:
            return
        st = self.read_state()
        now = time.time()
        if st:
            self.apply(st)
            if st.get("done"):
                if self.done_at is None:
                    self.done_at = now
                elif (now - self.done_at) * 1000 >= AUTO_CLOSE_MS:
                    self.close()
                    return
            else:
                self.last_change = now
                self.done_at = None
        elif now - self.last_change > STALE_SEC:
            # 状态文件不再更新：导出进程可能已被关闭
            self.v_status.set("导出进程已结束，未收到完成结果。")
            if self.done_at is None:
                self.done_at = now
        self.after_id = self.root.after(POLL_MS, self.poll)

    def apply(self, st):
        title = str(st.get("title") or "导出")
        fmt = str(st.get("fmt") or "")
        out = str(st.get("out") or "")
        self.v_title.set(title)
        self.v_fmt.set(("导出为 %s" % fmt if fmt else "") +
                       ("    →  %s" % os.path.basename(out) if out else ""))

        total = int(st.get("pages_total") or 0)
        done = int(st.get("pages_done") or 0)
        if total > 0:
            done = max(0, min(done, total))
            self.v_pages.set("总页数 %s 页 ｜ 已导出 %s 页 ｜ 剩余 %s 页"
                             % (fmt_num(total), fmt_num(done), fmt_num(total - done)))
        else:
            self.v_pages.set("页数：本书不按页统计")

        self.v_time.set("总时长 %s ｜ 已用 %s ｜ 剩余 %s"
                        % (fmt_dur(st.get("total")), fmt_dur(st.get("elapsed")),
                           fmt_dur(st.get("remaining"))))
        chars = int(st.get("chars") or 0)
        self.v_chars.set("已导出 %s 字" % fmt_num(chars) if chars else "")

        try:
            pct = float(st.get("percent") or 0.0)
        except (TypeError, ValueError):
            pct = 0.0
        pct = max(0.0, min(100.0, pct))
        self.bar["value"] = pct

        status = str(st.get("status") or "")
        if st.get("done"):
            if st.get("ok"):
                if not status.startswith("导出完成"):
                    status = "导出完成。" + status
                self.bar["value"] = 100.0
            else:
                if not status.startswith("导出失败"):
                    status = "导出失败：" + (status or "未知错误")
        self.v_status.set(status or "正在导出…")
        try:
            self.root.title("导出进度 %d%% - %s" % (int(round(pct)), title))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_export_progress.py:172")

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.root.after_cancel(self.after_id)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_export_progress.py:181")
        try:
            self.root.destroy()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_export_progress.py:185")


def main():
    if len(sys.argv) < 2:
        return
    path = sys.argv[1]
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_export_progress.py:196")
    win = ProgressWindow(root, path)
    try:
        root.lift()
        root.focus_force()
    except Exception as _e:
        _diag.swallow(_e, "moxiang_export_progress.py:202")
    try:
        root.mainloop()
    finally:
        win.closed = True


if __name__ == "__main__":
    main()
