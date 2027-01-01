# -*- coding: utf-8 -*-
"""阅读窗口「文档打开与正文焦点」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 6 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 32 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('BODY_HINT', 'EM_SCROLLCARET', 'EM_SETREADONLY', 'EVENT_OBJECT_FOCUS', 'EVENT_OBJECT_NAMECHANGE', 'ID', 'Path', 'READER_WINDOW_TITLE', 'WM_APP_FOCUS_BODY', '_diag', '_log_exception', '_reader_perf_labels', '_reader_perf_params', '_user32', 'core', 'ctypes', 'data', 'get_text', 'notify_a11y', 'reader', 'rich_append_text', 'rich_get_sel', 'rich_set_sel', 'stream_in_rtf', 'stream_in_text', 'threading', 'traceback', 'ui', 'win32api', 'win32con', 'win32gui', 'wintypes')

# ---- PDF「边识别边读」增量预览的节流与上限 ----
# RichEdit 每次在末尾追加文本都要在整篇长文档上重排（实测 1.3 万字约
# 2.7ms、8.1 万字约 19ms，百万字会到 200ms 以上），正好把 100ms 的主线程
# 定时器堵满；选区/滚动位置的反复切换又让读屏不断收到光标变化事件。
# 于是「识别后面几页时，前面已有文字和动光标都会变卡」。给预览正文设
# 上限让控件长度恒定，识别完成后 _apply_document 会一次性换成完整 RTF
# 并保留用户翻到的位置（预览文本始终是全文前缀，字符位置一一对应）。
STREAM_PREVIEW_MAX = 20000     # 预览正文最多保留的字符数
STREAM_FLUSH_CHARS = 1500      # 单次至少累积这么多字才追加
STREAM_FLUSH_MS = 1000         # 两次追加的最小间隔（毫秒）
STREAM_FLUSH_IDLE_MS = 2500    # 新增文字一直不足门槛时，最长等多久强制冲刷一次
STREAM_STATUS_MS = 2000        # 状态栏「已读出 N 字」的最小刷新间隔
# 用户正在用读屏/键盘逐行阅读时，暂缓把新识别文字追加进 RichEdit：
# 每次追加都会移动并还原选区、刷新状态栏/进度条，读屏（NVDA/争渡）会不断
# 收到选区变化、名称变化与进度事件，表现为「识别没完就一直卡、读不顺畅」。
# 连续 1.5 秒没有按键或光标移动，视为暂停阅读，立即把积压的新文字一次补上。
STREAM_READ_HOLD_MS = 1500


def stream_flush_plan(new_len, shown, tick_delta,
                      cap=STREAM_PREVIEW_MAX,
                      min_chars=STREAM_FLUSH_CHARS,
                      min_ms=STREAM_FLUSH_MS,
                      idle_ms=STREAM_FLUSH_IDLE_MS):
    """返回本次应追加到 RichEdit 的字符数；0 表示这一轮不追加。纯函数，便于测试。

    正常按「够 1500 字且距上次追加 ≥1000ms」冲刷；若新增文字长时间够不到
    1500 字（小部头扫描 PDF 全书不足 1500 字、或大书识别到最后的尾段），
    距上次追加 ≥idle_ms 时也强制冲刷一次，让读屏有内容可读。冲刷频率上限
    仍由 min_ms 兜住，不会回到「每 100ms 追加一次」把主线程堵满的老路。
    """
    if new_len <= 0:
        return 0
    room = cap - shown
    if room <= 0:
        return 0
    if tick_delta < min_ms:
        return 0
    if new_len < min_chars and tick_delta < idle_ms:
        return 0
    return min(new_len, room)


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字（文档打开与正文焦点 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderDocumentMixin:
    """被搬移的 6 个方法（self 仍为 ReaderApp 实例）。"""


    def open_document(self, path, jump=None):
        if self.loading:
            return
        # 换书即停掉尚未跑完的多图批量识别，旧批文字不许灌进新书。
        self._cancel_batch()
        _iv_reset = getattr(self, '_image_viewer', None)
        if _iv_reset is not None and hasattr(_iv_reset, 'reset_paths'):
            _iv_reset.reset_paths()
        # 朗读中换书：立刻让上一本噤声，新书载入完成后自动接着念新书。
        # 放在最前面，避免旧书的声音还在念、用户却已经在看新书。
        self._resume_speech_after_load = bool(
            self.speech.speaking and self._speech_is_body)
        if self._resume_speech_after_load:
            self.speech.stop()
            self._speech_is_body = False
            # 旧书迟到的进度事件不能挪新书的光标；新书载入完成后
            # _resume_speech_if_needed 会重新开启跟随。
            self._speech_follow = False
            self._announce_speech("已停止朗读上一本，新书打开后自动接着朗读。")
        # 换书即结束上一本的导出（文件已写入的部分保留）
        self._close_export()
        # 新书从零累积纯文本：导出用的是这份与正文完全同步的片段流，
        # 不依赖「边识别边读」开关，EPUB/TXT 等非 PDF 也能导出。
        with self._text_lock:
            self._doc_text_parts = []
            self._doc_text_len = 0
        # 切换书籍前保存上一本的阅读位置
        self._save_current_position()
        # 也存一份「念到第几个字」：朗读中直接换书时，上一本下次能接着念
        if self.speech.speaking:
            try:
                self.speech.query_pos()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2885")
        self._save_speech_pos()
        # 换书时若实时识别会话仍归属别的书：服务继续收手机字、但已不再写入
        # 新书（_drain_live_text 会丢弃），并把换书前堆积的旧书文字立即取走，
        # 避免它们留到下次会话被灌进新书。明确告知，想让识别写到新书，
        # 需先停止再重新开始会话。
        self._on_live_book_changed(path)
        # 换书时清空查找框、结果列表与上次查找词，避免旧书关键词带到新书。
        try:
            self._find_reset()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_document.py:find_reset")
        self.loading = True
        self._cancel_loading = False
        self.current_path = path
        # 图片格式：识别文字的同时把原图显示在屏幕上（F7 可随时开关）。
        self._auto_show_original(path)
        # 一打开就记「当前是哪本书」：即使载入过程中直接关机/强退，
        # 下次启动恢复也能找到它，不会还停留在上一本。
        if self.settings.get("last_book") != str(path):
            self.settings["last_book"] = str(path)
            try:
                data.save_settings(self.settings)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2904")
        self._jump_to = jump
        self._status("正在打开：" + Path(path).name)
        self._progress(0.02)
        win32gui.SetWindowText(self.hwnd, "%s - %s" % (Path(path).name, READER_WINDOW_TITLE))
        if self.settings.get("remember_recent", True):
            # 书库与最近打开是两个独立列表：打开始终记到「最近打开」；
            # 是否同时进书库由设置 ask_add_to_library 决定（默认进书库）。
            data.touch_recent(path, Path(path).name,
                              self.settings.get("max_recent", 12),
                              in_library=bool(
                                  self.settings.get("ask_add_to_library", True)))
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
        # 扫描版 PDF 走「边识别边读」增量追加；MOBI/AZW/AZW3 首次打开要经
        # Calibre 转换，转换期间先显示本地快速提取的开头文字（见 core 的
        # _mobi_quick_text），转换完成后再整体替换为完整正文。
        _suffix = str(path).lower()
        _stream_pdf = _suffix.endswith(".pdf")
        _stream_mobi = _suffix.endswith((".mobi", ".azw", ".azw3", ".prc"))
        self._stream_on = ((_stream_pdf or _stream_mobi)
                           and bool(self.settings.get("stream_preview", True)))
        # 只有 PDF 的 on_text 逐段追加进预览；MOBI 只接受 on_preview 的开头预览，
        # 完整正文等转换完成后一次性替换（否则预览与完整正文会叠在一起）。
        self._stream_plain = _stream_pdf
        # 记录本书是否走过增量预览：整体 RTF 替换时要据此保留用户翻到的位置
        self._stream_used = self._stream_on
        self._stream_lock = threading.Lock()
        self._stream_buf = []
        self._stream_text = ""
        self._stream_shown = 0
        self._stream_tick = 0
        self._stream_status_tick = 0
        self._stream_capped_notice = False
        self._stream_last_sel = None
        self._last_read_tick = 0
        rich = self.hwnds[ID["rich"]]
        # 增量预览期间先解除只读（上一本书结束时是只读），预览用纯文本即可。
        win32gui.SendMessage(rich, EM_SETREADONLY, 0, 0)
        if self._stream_on:
            win32gui.SetWindowText(rich, "")
        # 显示方式与分页参数在主线程算好（读控件尺寸不需要跨线程），
        # 书页翻页的每页行数只影响视觉分页，不影响正文文字。
        _paged = str(self.settings.get("page_view", "flow")) == "page"
        _p_rows, _p_cols = self._page_metrics()

        def on_text(s):
            if not s:
                return
            # 解析线程回调：同步累积全文，并在导出进行中把新识别的
            # 内容直接追加到目标 TXT（与进度上报同一时刻发生）。
            with self._text_lock:
                self._doc_text_parts.append(s)
                self._doc_text_len += len(s)
                exp = self._export
                if (exp is not None and exp.get("doc") == path
                        and exp.get("writing") and not exp.get("error")):
                    try:
                        exp["fh"].write(s)
                        exp["fh"].flush()
                        exp["written"] += len(s)
                    except Exception as e:
                        exp["error"] = str(e)
                        exp["writing"] = False
            if self._stream_on and self._stream_plain:
                with self._stream_lock:
                    self._stream_buf.append(s)

        def on_preview(s):
            # 转换前推送的开头预览（MOBI 等）：只进预览流，不进全文累积
            # （导出、字数、朗读全文仍以转换后的完整正文为准）。
            if not s or not self._stream_on:
                return
            with self._stream_lock:
                self._stream_buf.append(s)

        def work():
            # 整个后台解析/识别线程降为「低于正常」优先级：GPU/CPU 识别再忙，
            # 前台界面、读屏查询与键盘消息也优先拿到 CPU 时间片，识别完成后恢复。
            _k32_pri = None
            _pri_old = 0
            try:
                _k32_pri = ctypes.windll.kernel32
                _k32_pri.GetCurrentThread.restype = wintypes.HANDLE
                _k32_pri.GetThreadPriority.argtypes = [wintypes.HANDLE]
                _k32_pri.GetThreadPriority.restype = ctypes.c_int
                _k32_pri.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
                _k32_pri.SetThreadPriority.restype = wintypes.BOOL
                _cur = _k32_pri.GetCurrentThread()
                _pri_old = _k32_pri.GetThreadPriority(_cur)
                _k32_pri.SetThreadPriority(_cur, -1)   # BELOW_NORMAL
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_document.py:work_pri")
            _r_labels = _reader_perf_labels()
            _r_workers, _r_threads = _reader_perf_params(
                int(self.settings.get("perf", 0) or 0), _r_labels)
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
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2985")

            def progress(msg, ratio):
                # 后台线程只写字段，主线程定时器轮询刷新 UI
                self._pending_status = msg
                self._pending_ratio = ratio if ratio is not None else 0.5

            try:
                rtf, meta = reader.load_document(
                    path, progress=progress, font_size=self.font_size,
                    on_text=on_text, on_preview=on_preview,
                    repair_garbled=bool(self.settings.get("repair_garbled", True)),
                    ocr_page_limit=int(self.settings.get("ocr_page_limit", 0) or 0),
                    should_stop=(lambda: self._cancel_loading),
                    faithful=True,
                    page_mode=_paged,
                    page_rows=_p_rows, page_cols=_p_cols,
                    threads=_r_threads, workers=_r_workers,
                    use_dml=True,  # 强制 GPU
                    web_promo_clean=bool(
                        self.settings.get("web_promo_clean", False)
                        or self.settings.get("ad_filter", False)))
                if rtf is None and isinstance(meta, dict) and "error" not in meta:
                    meta["error"] = "读取失败"
                self._pending = (rtf, meta)
            except Exception as e:
                self._pending = (None, {"error": "%s\n%s" % (e, traceback.format_exc(limit=3))})
            finally:
                if co_init in (0, 1):  # S_OK / S_FALSE，成对反初始化
                    try:
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:3014")
                if _k32_pri is not None:
                    try:
                        _k32_pri.SetThreadPriority(_k32_pri.GetCurrentThread(), _pri_old)
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader_document.py:work_pri_restore")

        threading.Thread(target=work, daemon=True).start()

    def _poll_pending(self):
        """主线程定时器：轮询后台加载结果并刷新界面。"""
        # 超大纯文本分段灌入 RichEdit 时会主动派发消息；此时正文还不完整，
        # 目录定位/朗读进度/阅读位置都不能基于半截文字抢跑。
        if getattr(self, "_streaming_plain", False):
            return
        # 朗读到一段：由 100ms 定时器在主线程同步读屏光标，比自定义窗口
        # 消息更稳妥（消息若被别处吞掉，光标会一直钉在起点）。
        try:
            # 刚停止朗读：不管服务有没有补回应答，先用最后一次已知位置
            # 把光标对齐，避免停在上一整段的段首。
            if (getattr(self, "_speech_follow_final", False)
                    and not self.speech.speaking):
                self._speech_follow_final = False
                last = int(getattr(self.speech, "pos_offset", 0) or 0)
                if last > 0:
                    self._speech_seg_off = last
            off = int(getattr(self, "_speech_seg_off", 0) or 0)
            if off != getattr(self, "_speech_seg_applied", -1):
                self._apply_speech_seg()
        except Exception:
            _log_exception("speech_seg_poll")
        # 阅读时长静默累计：只做时间比较，不弹任何提示，不抢焦点。
        try:
            self._tick_read_time()
        except Exception:
            _log_exception("read_time_tick")
        try:
            self._toc_apply_pending()
        except Exception:
            _log_exception("toc_apply")
        # 朗读进度：定时问朗读进程念到第几个字，并顺手存盘；
        # 深度校对开着时，打开书后在后台把开头正文先校对好。
        try:
            self._speech_pos_tick()
            self._polish_tick()
        except Exception:
            _log_exception("speech_pos_tick")
        # 导出收尾消息优先展示，避免被同一帧的识别进度覆盖。
        done = getattr(self, "_export_done", None)
        if done is not None:
            self._export_done = None
            exp, text, ratio = done
            if self._export is exp:
                self._export = None
                self._say(text)          # 导出结果必须让读屏念出来
                self._progress(ratio)
                try:
                    exp["_monitor_done"] = True
                    self._monitor.finish(not str(text).startswith("导出失败"),
                                         text, chars=exp.get("written"))
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:3066")
        s = getattr(self, "_pending_status", None)
        if s:
            self._pending_status = None
        r = getattr(self, "_pending_ratio", None)
        if r is not None:
            self._pending_ratio = None
        exp = self._export
        if exp is not None and exp.get("dumping"):
            # 首轮导出阶段：显示导出进度，识别进度先暂存不覆盖。
            self._say_progress(exp.get("status") or "正在导出已识别内容…")
            if exp.get("progress") is not None:
                self._progress(exp["progress"])
        else:
            if s:
                if exp is not None and exp.get("writing"):
                    s = "%s｜已续写 %d 字到 TXT" % (s, exp["written"])
                self._say_progress(s)
            exporting = (exp is not None and exp.get("started")
                         and not exp.get("done")
                         and exp.get("progress") is not None
                         and not self.loading)
            if exporting:
                # 其它格式导出：进度条按实际写出比例走，读屏随之播报。
                self._progress(exp["progress"])
                if not s:
                    self._say_progress(exp.get("status") or "正在导出…")
            elif r is not None:
                self._progress(r)
        # 独立进度窗口：页数与时长按最新的「第 x/y 页」和写出比例刷新
        if exp is not None and not exp.get("done"):
            self._update_export_monitor(s, r, exp)
        p = getattr(self, "_pending", None)
        # 边识别边读：只把「新增片段」追加到 RichEdit 末尾。
        # 旧实现用 SetWindowText 整体替换，最迟每 800ms 把插入点和滚动位置
        # 重置到开头，导致扫描版 PDF 加载期间 PageDown / ↓ 看起来毫无反应；
        # 且无新增文本时也会反复重设，读屏会不断重读全文。
        if getattr(self, "_stream_on", False) and p is None:
            self._stream_poll()
        if p is not None:
            self._pending = None
            self._stream_on = False
            self._apply_document(p[0], p[1])

    def _note_read_activity(self):
        """登记一次用户阅读操作（按键、光标移动），用于暂缓正文追加。"""
        try:
            self._last_read_tick = win32api.GetTickCount()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_document.py:note_read")

    def _is_reading_active(self):
        """用户是否正在阅读（最近 1.5 秒内有按键或光标移动）。"""
        try:
            now = win32api.GetTickCount()
            return (now - getattr(self, "_last_read_tick", 0)) \
                < STREAM_READ_HOLD_MS
        except Exception:
            return False

    def _stream_poll(self):
        """主线程定时器每轮调用：把后台识别出的新文字节流追加到预览正文。

        抽成独立方法便于专项测试；RichEdit 里的预览文本始终不超过
        STREAM_PREVIEW_MAX，识别完成后 _apply_document 换成完整正文。
        用户正在阅读（按键或光标移动）时暂缓追加，避免选区/状态/进度事件
        打断读屏；停读 1.5 秒后一次性补上积压的新文字。
        """
        with self._stream_lock:
            buf, self._stream_buf = self._stream_buf, []
        # 预览到上限后不再累积文本，后台识别照常继续，但每轮都把
        # 缓冲取走丢掉，避免百万字的字符串在解析线程里无限增长。
        # 只保留正文前缀到上限长度：暂停阅读期间不能把整本书都攒在内存里。
        if buf and self._stream_shown < STREAM_PREVIEW_MAX:
            room = STREAM_PREVIEW_MAX - len(self._stream_text)
            if room > 0:
                self._stream_text += "".join(buf)[:room]
        rich = self.hwnds[ID["rich"]]
        now = win32api.GetTickCount()
        # 光标/选区变化 = 用户正在用读屏逐行或连续朗读，算阅读活动。
        speak_on = bool(getattr(getattr(self, "speech", None),
                                "speaking", False))
        try:
            sel_now = rich_get_sel(rich)
            _prev_sel = getattr(self, "_stream_last_sel", None)
            if _prev_sel is None:
                self._stream_last_sel = sel_now      # 首次仅记录基线
            elif _prev_sel != sel_now:
                self._stream_last_sel = sel_now
                if not speak_on:
                    self._last_read_tick = now
        except Exception:
            pass
        shown = self._stream_shown
        _act = getattr(self, "_is_reading_active", None)
        _reading = (_act() if _act is not None else
                    (now - getattr(self, "_last_read_tick", 0))
                    < STREAM_READ_HOLD_MS)
        if shown < STREAM_PREVIEW_MAX and _reading:
            # 阅读中：不碰 RichEdit、不刷新状态，稍后一次性补上。
            return
        take = stream_flush_plan(len(self._stream_text) - shown, shown,
                                 now - self._stream_tick)
        if take > 0:
            rich_append_text(rich, self._stream_text[shown:shown + take])
            self._stream_shown = shown + take
            self._stream_tick = now
            try:
                self._stream_last_sel = rich_get_sel(rich)
            except Exception:
                pass
            if now - getattr(self, "_stream_status_tick", 0) >= STREAM_STATUS_MS:
                self._stream_status_tick = now
                if getattr(self, "_stream_plain", True):
                    self._status("正在边识别边读：已读出 %d 字…"
                                 % self._stream_shown)
                else:
                    # MOBI 等转换类预览：不叫「识别」，明确是开头预览
                    self._status("已先显示开头 %d 字，正在转换全书…"
                                 % self._stream_shown)
        elif shown >= STREAM_PREVIEW_MAX:
            # 预览已全部写进控件，后续识别文字不再进 RichEdit；这里把预览
            # 字符串也丢掉，避免整本书的纯文本在识别期间常驻内存。
            if self._stream_text:
                self._stream_text = ""
            # 只提示一次：相同文字每 2 秒重写状态栏会让读屏反复插话，
            # 识别进度本身由 _say_progress 逐页播报，不需要重复提示。
            if not getattr(self, "_stream_capped_notice", False):
                self._stream_capped_notice = True
                if getattr(self, "_stream_plain", True):
                    self._status("已读出前 %d 字，后台继续识别，完成后自动载入全文…"
                                 % shown)
                else:
                    self._status("已先显示开头 %d 字，后台继续转换，完成后自动载入全文…"
                                 % shown)

    # ---------------- 打开文档后焦点交正文 ----------------
    def _is_window_active(self):
        """本窗口是否为前台窗口（焦点只有在前台窗口内才真正生效）。"""
        try:
            u32 = ctypes.windll.user32
            u32.GetForegroundWindow.restype = wintypes.HWND
            return u32.GetForegroundWindow() == self.hwnd
        except Exception:
            return False

    def _request_body_focus(self):
        """文档加载完成后登记待办：焦点应在正文区。

        启动时不抢前台，窗口可能尚未激活；此时直接 SetFocus 只是线程内局部
        焦点，用户切过去会被 Windows 重新分配给工具栏按钮。所以前台时立即
        投递交付消息，非前台时留到 WM_ACTIVATE（窗口首次激活）再交付。
        """
        if not self.settings.get("focus_body", True):
            self._focus_body_pending = False
            return
        self._focus_body_pending = True
        # 无条件投递：文档载入完成的时刻窗口可能尚未激活，无条件 SetFocus
        # 会设好线程内焦点，等用户切过来时自然落在正文区。
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_FOCUS_BODY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3147")

    def _deliver_body_focus(self):
        """把键盘焦点真正交给正文区，并通知读屏软件。

        窗口未激活时 SetFocus 可能失败；这里用 GetFocus 复核，只有确实
        生效才清零 _focus_body_pending，否则保留待办，等 WM_ACTIVATE
        （用户真正切过来）再投递一次。正文区是唯一 WS_TABSTOP 控件，
        激活后系统默认焦点也会落在它上面，不会被工具栏按钮覆盖。
        """
        if not self.settings.get("focus_body", True):
            return
        # 3.6.28：阅读器窗口不可见时（套件里已切到转换界面，或窗口藏进托盘）
        # 绝不能把焦点抢回正文：SetFocus 到隐藏窗口的子控件会把键盘焦点
        # （甚至前台窗口）从正在使用的转换界面拽回隐藏的阅读器，表现为
        # 转换界面按上下光标、Tab 都没反应，输入全送进了看不见的主界面。
        try:
            if not win32gui.IsWindowVisible(self.hwnd):
                return
        except Exception:
            return
        # 有模态对话框（设置/书签/书库等）打开时不要抢焦点：这类消息由
        # 窗口激活或文档加载投递到主窗口，若此时正开着对话框，正文会把
        # 焦点从对话框里拽走，读屏只读到对话框标题、Tab 全落在正文上，
        # 表现为「设置打不开/切不进任何选项」。关窗后对话框自己会交回焦点。
        try:
            if ui.modal_dialog_open:
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3167")
        rich = self.hwnds.get(ID["rich"])
        if not rich:
            return
        try:
            cur = _user32.GetFocus()
            if cur == rich:
                self._focus_body_pending = False
                return
            # 查找结果面板打开时焦点可能停在输入框或结果列表上，激活窗口
            # 不应把焦点抢回正文（用户正在列表里回车阅读）。
            for _k in ("findedit", "findlist"):
                _h = self.hwnds.get(ID.get(_k, -1))
                if _h and cur == _h:
                    self._focus_body_pending = False
                    return
            _user32.SetFocus(rich)
            if _user32.GetFocus() == rich:
                notify_a11y(rich, EVENT_OBJECT_FOCUS)
                self._focus_body_pending = False
            # 仍未生效（窗口未激活）时保留 pending，等激活后再试
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3182")

    def _apply_document(self, rtf, meta):
        self.loading = False
        # 识别结束：若正在导出，关闭文件并播报最终字数（失败/停止同样收尾）
        self._export_load_done()
        # 文档处理完毕，「视图 → 停止后台识别」应恢复为不可用
        try:
            self._refresh_menus()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3192")
        rich = self.hwnds[ID["rich"]]
        if rtf is None:
            self._plain_text = None
            err = meta.get("error", "读取失败") if isinstance(meta, dict) else str(meta)
            kind = (meta.get("error_kind", "") if isinstance(meta, dict) else "")
            win32gui.SendMessage(rich, EM_SETREADONLY, 0, 0)   # 允许写入提示文字
            if kind == "drm_or_corrupt":
                # DRM / 损坏：把中文说明写进正文区，用户和读屏都能看到，
                # 而不是对着空白页发懵。用纯文本写入，避免 RTF 转义。
                try:
                    stream_in_text(rich, str(err))
                except Exception:
                    win32gui.SendMessage(rich, win32con.WM_SETTEXT, 0, str(err))
                self._status("无法打开：文件可能已损坏或带 DRM 加密。")
                self._say("无法打开这本书：文件可能已损坏，或者带有 DRM 加密保护。"
                          "本软件不支持打开或转换 DRM 文件。")
            else:
                # 其它失败：给出简短中文概括，英文异常只留在状态栏后半段
                win32gui.SendMessage(rich, win32con.WM_SETTEXT, 0,
                                     "这本书打开失败。\n%s" % str(err).split("\n")[0])
                self._status("读取失败：" + str(err).split("\n")[0])
                self._say("这本书打开失败，请看屏幕提示。")
            win32gui.SendMessage(rich, EM_SETREADONLY, 1, 0)
            self._progress(0)
            self._resume_speech_after_load = False
            self._focus_body_pending = False   # 打开失败不抢焦点
            return
        self._last_rtf = rtf          # 字号调整时无需重新解析源文件
        # meta 里带着逐页/逐文件的字符位置，目录定位要用，必须先赋值
        if isinstance(meta, dict):
            self.meta = meta
            # 图片来源的「原图原位置插图」元素流：导出为时交给成书引擎，
            # 保证书页照片里的插图按原图、原位置一起输出。
            self._image_elements = list(meta.get("image_elements") or [])
        # 正文就绪后再解析目录：目录要按正文的实际字符位置定位
        try:
            self._toc_reset()
        except Exception:
            _log_exception("toc_reset")
        # 增量预览期间用户可能已用 PageDown / ↓ 翻到正文中段，整体替换前记下，
        # 否则识别一完成就会把读屏位置拉回开头。
        stream_pos = None
        if getattr(self, "_stream_used", False):
            try:
                stream_pos = rich_get_sel(rich)[0]
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3239")
        # 超大文档：core 会给一段与 RTF 逐字相同的纯文本，直接灌进去。
        # 走 RTF 的话 RichEdit 要解析几十 MB 的 \uNNNN 转义，主线程被堵几分钟。
        plain = meta.get("plain_text") if isinstance(meta, dict) else None
        self._plain_text = plain or None
        if plain:
            # 灌入这几百万字期间界面不处理消息，先把提示画出来，
            # 否则读屏用户会只听到「正在加载」，然后几分钟没有任何反馈。
            self._status("正在排版 %d 万字，请稍候…" % (len(plain) // 10000))
            try:
                win32gui.UpdateWindow(rich)
                win32gui.UpdateWindow(self.hwnds[ID["status"]])
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3252")
            self._streaming_plain = True
            try:
                stream_in_text(rich, plain, pump=win32gui.PumpWaitingMessages)
            finally:
                self._streaming_plain = False
        else:
            stream_in_rtf(rich, rtf)
        # 插入点优先级：书签跳转 > 增量预览时用户翻到的位置 > 上次阅读位置 > 开头
        pos = getattr(self, "_jump_to", None)
        if pos is None and stream_pos:
            pos = stream_pos
        if pos is None and self.settings.get("restore_position", True):
            pos = data.get_position(self.current_path)
        # 书库里的书与网页端从书库 / 书签入口打开共用一个进度：网页端刚读过
        # （共享进度比本机上次位置新）时按同一比例换算到电脑端正文，接着读。
        # 书签跳转与增量预览位置优先，不被共享进度覆盖。
        if getattr(self, "_jump_to", None) is None and stream_pos is None:
            try:
                ratio, ts, psrc = data.get_shared_progress(self.current_path)
                if ratio is not None and psrc == "web" and \
                        data.shared_progress_newer_than_positions(self.current_path, ts):
                    n = self._text_len()
                    if n > 0:
                        pos = max(0, min(int(round(ratio * n)), n))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3274")
        if pos:
            n = self._text_len()
            pos = max(0, min(int(pos), n))
            rich_set_sel(rich, pos, pos)
        else:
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
        desc += "。" + ("纯文本模式（本书字数过多，为避免卡顿不保留排版与插图）。"
                        if plain else "")
        # 中断/限页等提示只出现在状态栏，不进正文（正文会进「导出为」的输出文件）
        _notice = str(meta.get("notice") or "")
        if _notice:
            desc += _notice + " "
        # 网文推广清理命中结果只进状态栏与独立报告，绝不写入正文与导出文件
        _promo = meta.get("web_promo") if isinstance(meta, dict) else None
        if isinstance(_promo, dict) and int(_promo.get("count") or 0) > 0:
            desc += "｜" + str(_promo.get("summary")
                              or ("已清理推广 %d 处。" % _promo["count"]))
        desc += BODY_HINT
        self.meta = meta
        # 扫描版/混合 PDF 以及单张图片都允许编辑识别文字；普通文字版不开放。
        _ext = str(meta.get("ext", "") or "").lower()
        self._ocr_editable = bool(_ext in getattr(core, "IMAGE_INPUT_EXTS", ())
                                  or (meta.get("pages") and "ocr" in str(meta.get("mode", "")).lower()))
        self._open_tick = win32api.GetTickCount()
        self._status(desc)
        self._progress(1.0)
        notify_a11y(rich, EVENT_OBJECT_NAMECHANGE)
        self._jump_to = None
        # 打开完成后把焦点交给正文区（可在设置里关闭）：读屏用户打开即可
        # 用下光标 / 读屏「从当前位置朗读」，无需先按 Tab 切过工具栏。
        # 焦点交付走 _request_body_focus：窗口未激活时留待 WM_ACTIVATE，
        # 避免被 Windows 的默认焦点分配覆盖（详见该函数注释）。
        self._request_body_focus()
        # EN_SETFOCUS 可能异步到达；仅在内容确实不同的情况下兜底写回，
        # 避免同一段打开信息被读屏重复朗读两遍。
        if get_text(self.hwnds[ID["status"]]).strip() != desc.strip():
            self._status(desc)
        # 换书前正在朗读正文：新书已就绪，立刻接着念新书（不等用户再按 Ctrl+P）
        self._resume_speech_if_needed()
