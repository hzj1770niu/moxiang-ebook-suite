# -*- coding: utf-8 -*-
"""手机网页「直接打开电脑里的书」：把桌面端解析链路流式送到网页。

只读：源文件只被打开读取，绝不写/删/改；插图字节只留在进程内存里。
复用 moxiang_reader_core.load_document 的全部格式分支（PDF 文字层 / 扫描版
OCR、EPUB / HTML / Calibre 系列 / 图片 / WPS），通过 on_block 按原文顺序
拿到文字片段与插图字节，手机网页边识别边显示。
"""
import os
import re
import threading
import time
import uuid

import moxiang_reader_core as rcore

MAX_SESSIONS = 8          # 同时保留的会话数
MAX_IMAGES = 2000
MAX_IMAGE_BYTES = 96 * 1024 * 1024
MAX_BLOCKS = 200000
BATCH = 400               # 单次轮询最多返回的块数


class WebReadSession:
    """一次「打开电脑里的书」的流式阅读会话。"""

    def __init__(self, path, use_dml=False):
        self.path = str(path)
        self.name = os.path.basename(self.path)
        self.use_dml = bool(use_dml)
        self.id = uuid.uuid4().hex[:12]
        self.lock = threading.RLock()
        self.stop_ev = threading.Event()
        self.blocks = []          # {"t":"text","s":...} / {"t":"img","n":...}
        self.images = []          # (bytes, ctype)
        self.image_bytes = 0
        self.chars = 0
        self.state = "pending"    # pending/running/done/stopped/error
        self.msg = "正在准备…"
        self.page = 0
        self.pages = 0
        self._progress_seen = False
        self.ts = time.time()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="WebRead-" + self.id)
        self.thread.start()
        return self.id

    def _progress(self, msg, ratio=None):
        with self.lock:
            self._progress_seen = True
            self.msg = str(msg or "")[:160]
            m = re.search(r"(\d+)\s*/\s*(\d+)", self.msg)
            if m:
                self.page, self.pages = int(m.group(1)), int(m.group(2))
            if self.state == "pending":
                self.state = "running"

    def _on_block(self, kind, data, extra):
        if self.stop_ev.is_set():
            return
        with self.lock:
            if len(self.blocks) >= MAX_BLOCKS:
                return
            if kind == "img":
                b = bytes(data)
                if (len(self.images) >= MAX_IMAGES
                        or self.image_bytes + len(b) > MAX_IMAGE_BYTES):
                    return
                ctype = "image/jpeg" if b[:2] == b"\xff\xd8" else "image/png"
                n = len(self.images)
                self.images.append((b, ctype))
                self.image_bytes += len(b)
                self.blocks.append({"t": "img", "n": n,
                                    "alt": "插图第 %d 张" % (n + 1)})
            else:
                s = str(data)
                if not s:
                    return
                self.chars += len(s)
                self.blocks.append({"t": "text", "s": s})

    def _run(self):
        with self.lock:
            self.state = "running"
            self.msg = "正在打开并识别，请稍候…"
        try:
            _rtf, meta = rcore.load_document(
                self.path, progress=self._progress,
                should_stop=self.stop_ev.is_set,
                use_dml=self.use_dml, on_block=self._on_block)
            err = ""
            if isinstance(meta, dict):
                err = str(meta.get("error") or "")
            elif isinstance(meta, str):
                err = meta
            if self.stop_ev.is_set():
                with self.lock:
                    self.state, self.msg = "stopped", "已停止阅读。"
            elif err and not self.blocks:
                with self.lock:
                    self.state, self.msg = "error", err[:160]
                    self.blocks.append({"t": "text", "s": "无法读取：" + err[:160]})
            else:
                with self.lock:
                    self.state = "done"
                    self.msg = "阅读完成：%d 字、%d 张插图。" % (
                        self.chars, len(self.images))
        except Exception as e:
            with self.lock:
                self.state = "error"
                self.msg = "读取失败：%s" % str(e)[:120]
                if not self.blocks:
                    self.blocks.append({"t": "text", "s": self.msg})
        finally:
            with self.lock:
                self.ts = time.time()

    def status(self, from_idx=0):
        with self.lock:
            i = max(0, int(from_idx or 0))
            batch = self.blocks[i:i + BATCH]
            msg = self.msg
            if self.state == "running":
                if self._progress_seen and self.pages:
                    msg = "第 %d/%d 页，%s" % (self.page, self.pages, self.msg)
                elif not self._progress_seen:
                    # 内核未逐页上报时也要让读屏拿到进度：每 20 字一档，
                    # 文本稳定不变时前端 aria-live 不会重复播报。
                    msg = "正在识别，已出约 %d 字、%d 张插图" % (
                        self.chars // 20 * 20, len(self.images))
            return {"ok": True, "id": self.id, "name": self.name,
                    "state": self.state, "msg": msg,
                    "page": self.page, "pages": self.pages,
                    "chars": self.chars, "images": len(self.images),
                    "next": i + len(batch), "total": len(self.blocks),
                    "blocks": batch}

    def image(self, n):
        with self.lock:
            try:
                b, ct = self.images[int(n)]
                return b, ct
            except Exception:
                return None, ""

    def stop(self):
        self.stop_ev.set()


class SessionHub:
    """多本书并发阅读的会话表；只保留最近若干会话，避免内存堆积。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.sessions = {}

    def start(self, path, use_dml=False):
        with self.lock:
            if len(self.sessions) >= MAX_SESSIONS:
                olds = sorted(self.sessions.values(), key=lambda s: s.ts)
                for s in olds:
                    if len(self.sessions) < MAX_SESSIONS:
                        break
                    if s.state != "running":
                        s.stop()
                        self.sessions.pop(s.id, None)
            if len(self.sessions) >= MAX_SESSIONS:
                return None, "同时阅读的书太多，请先关闭其它阅读页或点停止。"
            s = WebReadSession(path, use_dml=use_dml)
            self.sessions[s.id] = s
        s.start()
        return s.id, ""

    def get(self, jid):
        with self.lock:
            return self.sessions.get(str(jid or ""))

    def stop(self, jid):
        s = self.get(jid)
        if s:
            s.stop()
        return bool(s)
