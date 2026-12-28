# -*- coding: utf-8 -*-
"""手机网页「直接打开电脑里的书」：把桌面端解析链路流式送到网页。

只读：源文件只被打开读取，绝不写/删/改；插图字节只留在进程内存里。
复用 moxiang_reader_core.load_document 的全部格式分支（PDF 文字层 / 扫描版
OCR、EPUB / HTML / Calibre 系列 / 图片 / WPS），通过 on_block 按原文顺序
拿到文字片段与插图字节，手机网页边识别边显示。

位置坐标统一为「块序号 bi」（与 on_block 产出顺序一致）：书签、目录跳转、
正文定位共用这一套坐标，扫描版边识别边读时也能标记当前位置。
目录规则只复用桌面端 moxiang_toc 与解析链路里的标题层级，不另写规则：
EPUB 用自带 nav/NCX、PDF 用书签大纲、TXT 用统一分章规则，HTML/DOCX 用
解析链路给出的 h1~h6 标题层级；识别不出目录时返回空，前端不显示该区域。
"""
import moxiang_diag as _diag
import bisect
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

import moxiang_reader_core as rcore
import moxiang_toc as tocm

def _desktop_ocr_opts():
    """网页阅读与电脑端阅读器对齐的识别参数：读同一份阅读器设置。

    同一本书在网页端与桌面端必须用同一组 repair_garbled / ocr_page_limit /
    性能档线程数：一是识别口径（含乱码页是否改用 OCR、单次页数上限）与结果
    一致，二是 OCR 缓存索引里的 repair 标志一致——两边若不同，会互判
    「缓存不匹配」并删掉对方刚识别好的缓存。没有设置文件时退回与电脑端
    相同的默认值：修复乱码开、页数不限、自动线程。GPU 始终由调用方强制开启。
    """
    s = {}
    try:
        import moxiang_reader_data as rd
        s = rd.load_settings() or {}
    except Exception:
        s = {}
    repair = bool(s.get("repair_garbled", True))
    try:
        limit = max(0, int(s.get("ocr_page_limit", 0) or 0))
    except Exception:
        limit = 0
    threads = None
    try:
        import moxiang_core as _core
        idx = int(s.get("perf", 0) or 0)
        maxth = max(2, _core.HW["threads"])
        labels = ["自动（推荐）"] + [
            "%d 线程" % k for k in sorted({4, 8, maxth}) if 2 <= k <= maxth]
        if _core.HW["max_workers"] > 1:
            labels.append("多进程（内存足）")
        lab = labels[idx] if 0 <= idx < len(labels) else labels[0]
        if lab.startswith("多进程"):
            threads = 8
        else:
            m = re.search(r"(\d+)\s*线程", lab)
            threads = int(m.group(1)) if m else None
    except Exception:
        threads = None
    return repair, limit, threads


def _desktop_toc_rule():
    """读桌面端阅读器当前使用的章节规则文本，网页端不另写规则。

    桌面端 moxiang_reader_toc 用 settings["toc_rule"] 调 tocm.read；
    这里读同一份设置、传给同一个 tocm.read，保证同一本书章数一致。
    """
    try:
        import moxiang_reader_data as rd
        s = rd.load_settings() or {}
        return str(s.get("toc_rule") or "")
    except Exception:
        return ""


MAX_SESSIONS = 8          # 同时保留的会话数
MAX_IMAGES = 2000
MAX_IMAGE_BYTES = 96 * 1024 * 1024
MAX_BLOCKS = 200000
BATCH = 400               # 单次轮询最多返回的块数（普通书）
LARGE_BATCH = 2500        # 长篇 TXT：块数上万时每批多给一些，减少轮询往返
LARGE_BATCH_MIN = 4000    # 超过这个块数才启用大批次；小书与 OCR 渐进阅读口径不变
TOC_REFRESH = 1.5         # 目录重算节流（秒），避免大书每次轮询都全量匹配


class WebReadSession:
    """一次「打开电脑里的书」的流式阅读会话。"""

    def __init__(self, path, use_dml=True, src=""):  # 强制 GPU
        self.path = str(path)
        self.name = os.path.basename(self.path)
        self.use_dml = bool(use_dml)
        # 打开来源：lib=书库入口、bm=书签入口、空=浏览电脑磁盘。
        # 只有书库 / 书签入口的书与电脑端共用一份阅读进度。
        self.src = str(src or "")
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
        # 位置坐标：每块开始时的累计字符数、纯文本片段，供目录 resolve 与书签定位
        self.block_char_starts = []
        self.plain_parts = []
        self.headings = []        # [(bi, 标题, 层级)]，解析链路 h1~h6 结构化信号
        self._pending_headings = []   # 章首标题：指向下一个即将产出的块
        self.toc_raw = None       # 桌面端 moxiang_toc.read() 的结构化目录
        self.toc_source = "none"
        self.toc_cache = []
        self.toc_at = 0.0
        self._toc_sig = None      # (块数, 状态, 目录版本)：都没变时目录结果必然相同
        # 网页端（on_block）坐标系下的目录定位锚点：从 load_document 的 meta
        # 取 *_offsets_web，与 self.plain_parts 的字符累计完全对齐（不含桌面
        # 正文里的缩进空格/插图占位/页码行）。缺失时退回按标题文本匹配。
        self._spine_offsets = []
        self._page_offsets = []
        self._toc_ver = 0         # 目录原始项/定位坐标更新一次就加一，让缓存失效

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
            if kind in ("h", "hnext"):
                # 标题标签与层级：文字已由解析链路输出，这里只记目录项，
                # 不重复追加正文块。h 指向刚产出的块；hnext 是章首标题，
                # 指向下一个即将产出的块，扫描版边识别边读时同样可用。
                title = str(data or "").strip()
                try:
                    lvl = max(1, min(3, int(extra or 1)))
                except Exception:
                    lvl = 1
                if title and kind == "hnext":
                    self._pending_headings.append((title[:80], lvl))
                elif title and self.blocks:
                    self.headings.append((len(self.blocks) - 1, title[:80], lvl))
                return
            if len(self.blocks) >= MAX_BLOCKS:
                return
            self.block_char_starts.append(self.chars)
            if kind == "img":
                b = bytes(data)
                if (len(self.images) >= MAX_IMAGES
                        or self.image_bytes + len(b) > MAX_IMAGE_BYTES):
                    self.block_char_starts.pop()
                    return
                ctype = "image/jpeg" if b[:2] == b"\xff\xd8" else "image/png"
                n = len(self.images)
                self.images.append((b, ctype))
                self.image_bytes += len(b)
                self.blocks.append({"t": "img", "n": n,
                                    "alt": "插图第 %d 张" % (n + 1)})
                self._bind_pending()
            else:
                s = str(data)
                if not s:
                    self.block_char_starts.pop()
                    return
                self.chars += len(s)
                self.plain_parts.append(s)
                self.blocks.append({"t": "text", "s": s})
                self._bind_pending()

    def _bind_pending(self):
        """章首标题绑定到刚产出的块序号，与目录/书签共用同一套 bi。"""
        if not self._pending_headings:
            return
        bi = len(self.blocks) - 1
        for title, lvl in self._pending_headings:
            self.headings.append((bi, title, lvl))
        self._pending_headings = []

    def _apply_toc_meta(self, meta, rule=""):
        """load_document 完成后补齐目录来源与定位锚点。

        MOBI/AZW3/CHM/DOCX/RTF 等经 Calibre 转出的 EPUB 目录，只在
        meta["toc_source_path"]（转换缓存里的 EPUB）里；解析开始前
        tocm.read 还拿不到它，网页端目录就会是空的。桌面端在
        load_document 返回后读同一份 meta 再解析，这里保持一致。
        坐标用 *_offsets_web（on_block 坐标系），与网页 plain 累计对齐。
        """
        spine = list(meta.get("spine_offsets_web") or [])
        pages = list(meta.get("page_offsets_web") or [])
        src = str(meta.get("toc_source_path") or "")
        raw = None
        if src or not self.toc_raw:
            try:
                d = tocm.read(self.path, rule=rule,
                              meta={"toc_source_path": src})
                items = list(d.get("items") or [])
                if items:
                    raw = (items, str(d.get("source") or "none"))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_web_read.py:toc_reread")
        with self.lock:
            changed = False
            if spine != self._spine_offsets or pages != self._page_offsets:
                changed = True
            self._spine_offsets = spine
            self._page_offsets = pages
            if raw and (raw[0] != self.toc_raw or raw[1] != self.toc_source):
                self.toc_raw, self.toc_source = raw
                changed = True
            if changed:
                self._toc_ver += 1
                self._toc_sig = None

    def _run(self):
        with self.lock:
            self.state = "running"
            self.msg = "正在打开并识别，请稍候…"
        # 结构化目录：只用桌面端唯一的章节规则模块，不另写规则。
        rule = _desktop_toc_rule()
        try:
            d = tocm.read(self.path, rule=rule)
            with self.lock:
                self.toc_raw = list(d.get("items") or [])
                self.toc_source = str(d.get("source") or "none")
                self._toc_ver += 1
        except Exception:
            with self.lock:
                self.toc_raw, self.toc_source = [], "none"
        try:
            # 识别参数与电脑端阅读器同一来源（同一份设置），结果与缓存索引一致；
            # 扫描页 OCR 缓存落在两程序共用的 APPDATA\电子书阅读器\ocr_cache。
            repair, limit, threads = _desktop_ocr_opts()
            _rtf, meta = rcore.load_document(
                self.path, progress=self._progress,
                should_stop=self.stop_ev.is_set,
                repair_garbled=repair, ocr_page_limit=limit,
                threads=threads,
                use_dml=self.use_dml, on_block=self._on_block)
            err = ""
            real_chars = 0
            if isinstance(meta, dict):
                err = str(meta.get("error") or "")
                try:
                    real_chars = int(meta.get("chars") or 0)
                except Exception:
                    real_chars = 0
                try:
                    self._apply_toc_meta(meta, rule)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_web_read.py:toc_meta")
            elif isinstance(meta, str):
                err = meta
            if self.stop_ev.is_set():
                with self.lock:
                    self.state, self.msg = "stopped", "已停止阅读。"
            elif err and real_chars == 0:
                # 读取失败且没有拿到任何正文（例如只剩一个文件名标题）：必须
                # 报错并把错误文字放进正文，不能显示成「阅读完成」的空白页。
                msg = "无法读取：" + err[:160]
                with self.lock:
                    self.state, self.msg = "error", err[:160]
                    self.blocks = [{"t": "text", "s": msg}]
                    self.block_char_starts = [0]
                    self.plain_parts = [msg]
                    self.chars = len(msg)
                    self.images = []
                    self.image_bytes = 0
                    self.headings = []
                    self._pending_headings = []
            else:
                with self.lock:
                    self.state = "done"
                    self.msg = "阅读完成：%d 字、%d 张插图。" % (
                        self.chars, len(self.images))
        except Exception as e:
            msg = "无法读取：%s" % str(e)[:120]
            with self.lock:
                self.state = "error"
                self.msg = "读取失败：%s" % str(e)[:120]
                if len(self.blocks) <= 1 and not self.images:
                    self.blocks = [{"t": "text", "s": msg}]
                    self.block_char_starts = [0]
                    self.plain_parts = [msg]
                    self.chars = len(msg)
                    self.headings = []
                    self._pending_headings = []
        finally:
            with self.lock:
                self.ts = time.time()

    def _toc_items(self):
        """目录项统一带块序号 bi；识别不出目录时返回空列表。"""
        n = len(self.blocks)
        if not n:
            return []
        items = []
        if self.toc_raw:
            # 桌面端规则：EPUB nav/NCX、PDF 书签大纲、TXT 分章规则。
            # resolve 用当前已产出的纯文本换算字符位置（渐进可用）。
            plain = "".join(self.plain_parts)
            try:
                buf = [dict(x) for x in self.toc_raw]
                tocm.resolve(buf, plain,
                             page_offsets=self._page_offsets or None,
                             spine_offsets=self._spine_offsets or None)
                for it in buf:
                    pos = it.get("pos")
                    if pos is None:
                        continue
                    bi = bisect.bisect_right(self.block_char_starts, int(pos)) - 1
                    if bi < 0:
                        bi = 0
                    title = str(it.get("title") or "").strip()
                    if title:
                        items.append({"title": title[:80],
                                      "level": max(1, min(3, int(it.get("level") or 1))),
                                      "bi": bi})
            except Exception:
                items = []
        if not items and self.headings:
            # HTML/DOCX 等：解析链路给出的 h1~h6 标题标签与层级。
            for bi, title, lvl in self.headings:
                if bi < n:
                    items.append({"title": title, "level": lvl, "bi": bi})
        return items[:2000]

    def toc(self):
        with self.lock:
            now = time.time()
            # 块数与状态都没变时，_toc_items() 的输入（正文、目录原始项、
            # 块起点）完全相同，重算只会得到同一份结果；大书打开后前端还要
            # 连续轮询取完所有块，这里直接复用，省掉每次全量拼接正文 +
            # 逐行匹配 1200 章目录。running 期间仍保留 1.5 秒节流口径。
            sig = (len(self.blocks), self.state, self._toc_ver)
            if self._toc_sig == sig:
                return list(self.toc_cache)
            if now - self.toc_at < TOC_REFRESH and self.state == "running":
                return list(self.toc_cache)
            self.toc_cache = self._toc_items()
            self.toc_at = now
            self._toc_sig = sig
            return list(self.toc_cache)

    def search(self, term, limit=200):
        """在当前会话已识别的正文里搜关键词，返回命中块与上下文。

        只搜文字块，块序号 bi 与目录/书签/阅读位置共用同一套坐标，前端据此跳转。
        边识别边搜时也能用：只覆盖已识别到的块，返回 scanned 让前端提示。
        """
        term = str(term or "").strip()
        if not term:
            return {"ok": True, "term": "", "hits": [], "scanned": len(self.blocks)}
        low = term.lower()
        hits = []
        with self.lock:
            total = len(self.blocks)
            for bi, b in enumerate(self.blocks):
                if b.get("t") == "img":
                    continue
                s = str(b.get("s") or "")
                pos = s.lower().find(low)
                if pos < 0:
                    continue
                # 上下文各取一小段，读屏只读结果与位置，不整段复述。
                a = max(0, pos - 18)
                z = min(len(s), pos + len(term) + 24)
                ctx = s[a:z]
                hits.append({"bi": bi, "pos": pos, "text": ctx})
                if len(hits) >= limit:
                    break
        return {"ok": True, "term": term, "hits": hits, "scanned": total}

    def status(self, from_idx=0):
        with self.lock:
            i = max(0, int(from_idx or 0))
            # 长篇 TXT 有上万块，固定 400 一批会让前端来回轮询几十次，
            # 每次 60ms 节流累积好几秒；块数与正文完全不变，只放大批次。
            cap = LARGE_BATCH if len(self.blocks) >= LARGE_BATCH_MIN else BATCH
            batch = self.blocks[i:i + cap]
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
                    "blocks": batch, "toc": self.toc()}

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

    def start(self, path, use_dml=True, src=""):  # 强制 GPU
        with self.lock:
            if len(self.sessions) >= MAX_SESSIONS:
                # 名额满时主动腾位：先淘汰已结束的旧会话，再淘汰最早的运行中
                # 会话（并通知其停止），绝不因为旧会话卡住就让新书打不开。
                olds = sorted(self.sessions.values(),
                              key=lambda s: (s.state == "running", s.ts))
                while len(self.sessions) >= MAX_SESSIONS and olds:
                    s = olds.pop(0)
                    try:
                        s.stop()
                    except Exception:
                        pass
                    self.sessions.pop(s.id, None)
            s = WebReadSession(path, use_dml=use_dml, src=src)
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


class BookmarkStore:
    """网页阅读书签：按「书」为单位保存在电脑端应用数据目录，重开同一本书保留。

    同一台设备内有效（存在提供网页服务的这台电脑上），不做跨设备同步：
    手机只是浏览器，书签随书走而不是随手机走，避免引入账号与同步服务。
    """

    def __init__(self, folder):
        self.dir = Path(folder) / "阅读书签"
        self.lock = threading.RLock()

    @staticmethod
    def key(path):
        p = os.path.normcase(os.path.abspath(str(path)))
        try:
            size = os.path.getsize(p)
        except Exception:
            size = 0
        return hashlib.sha256((p + "|" + str(size)).encode("utf-8")).hexdigest()[:20]

    def _file(self, key):
        return self.dir / (key + ".json")

    def _load(self, key):
        try:
            d = json.loads(self._file(key).read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                return d
        except Exception as _e:
            _diag.swallow(_e, "moxiang_web_read.py:445")
        return {"items": []}

    def list(self, key):
        with self.lock:
            return list(self._load(key)["items"])

    def add(self, key, name, bi, title=""):
        with self.lock:
            d = self._load(key)
            name = str(name or "").strip()[:60] or ("书签 %d" % (len(d["items"]) + 1))
            item = {"id": uuid.uuid4().hex[:10], "name": name,
                    "bi": max(0, int(bi or 0)), "title": str(title or "")[:80],
                    "ts": time.time()}
            d["items"].append(item)
            self.dir.mkdir(parents=True, exist_ok=True)
            f = self._file(key)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(str(tmp), str(f))
            return item

    def delete(self, key, bid):
        with self.lock:
            d = self._load(key)
            n = len(d["items"])
            d["items"] = [x for x in d["items"] if x.get("id") != bid]
            if len(d["items"]) == n:
                return False
            self.dir.mkdir(parents=True, exist_ok=True)
            f = self._file(key)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(str(tmp), str(f))
            return True

    def rename(self, key, bid, name):
        """网页书签改名；返回改名后的条目，找不到返回 None。"""
        name = str(name or "").strip()[:60]
        if not name:
            return None
        with self.lock:
            d = self._load(key)
            hit = None
            for x in d["items"]:
                if x.get("id") == bid:
                    x["name"] = name
                    hit = x
                    break
            if hit is None:
                return None
            self.dir.mkdir(parents=True, exist_ok=True)
            f = self._file(key)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(str(tmp), str(f))
            return hit

    def get_pos(self, key):
        """上次阅读位置（块序号 bi）；没有记录时返回 0。"""
        with self.lock:
            try:
                return max(0, int(self._load(key).get("last_bi", 0) or 0))
            except Exception:
                return 0

    def set_pos(self, key, bi):
        """记录阅读位置，供下次打开同一本书时直接从这里开始读。"""
        with self.lock:
            try:
                d = self._load(key)
                v = max(0, int(bi or 0))
                if d.get("last_bi") == v:
                    return v
                d["last_bi"] = v
                self.dir.mkdir(parents=True, exist_ok=True)
                f = self._file(key)
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                               encoding="utf-8")
                os.replace(str(tmp), str(f))
                return v
            except Exception:
                return 0
