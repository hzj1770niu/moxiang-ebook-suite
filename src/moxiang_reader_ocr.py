# -*- coding: utf-8 -*-
"""阅读窗口「OCR 调用」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 12 个方法按 6 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 19 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('EM_SETREADONLY', 'ID', 'WM_APP_BATCH_OCR', 'WM_APP_LIVE_TEXT', '_diag', '_dib_to_png', '_is_image_path', '_log_exception', '_user32', 'core', 'ctypes', 'data', 'get_text', 'os', 'reader', 'rich_get_sel', 'threading', 'ui', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderOcrMixin:
    """被搬移的 12 个方法（self 仍为 ReaderApp 实例）。"""


    def _post_batch(self, kind, payload=None):
        """后台线程投递事件，主线程收到 WM_APP_BATCH_OCR 后统一处理。"""
        try:
            with self._batch_lock:
                self._batch_events.append((kind, payload))
            win32gui.PostMessage(self.hwnd, WM_APP_BATCH_OCR, 0, 0)
        except Exception:
            _log_exception("batch_post")

    def _drain_batch_ocr(self):
        evs = []
        with self._batch_lock:
            evs, self._batch_events = self._batch_events, []
        for kind, payload in evs:
            if kind == "image":
                # 每追加一张图片，原图窗口同步切到这一张（不抢正文焦点）。
                self._auto_show_original(payload)
            elif kind == "text":
                text = payload or ""
                if text.strip():
                    self._append_live_text(text)
                self._batch_done += 1
                self._status("已追加第 %d/%d 张图片文字（%d 字）"
                             % (self._batch_done, self._batch_total,
                                len(text.strip())))
            elif kind == "elements":
                # 逐张图片的原位置图文元素：导出为时用它们内嵌原图，
                # 不改动 RichEdit 正文（读屏与编辑行为完全不变）。
                if payload:
                    cur = getattr(self, "_image_elements", None)
                    if cur is None:
                        cur = []
                        self._image_elements = cur
                    cur.append(("text", ""))
                    cur.extend(payload)
            elif kind == "say":
                self._say(payload or "")
            elif kind == "done":
                self._batch_active = False
                self._say(payload or "批量识别完成")

    def open_image_batch(self, paths):
        """按文件名数字升序逐张追加图片，立刻用现有 OCR 引擎逐张识别并追加文字。

        第一张先走 open_document 建立正文/书库/原图窗口；其余图片在后台线程
        里依次显示原图、识别、把文字追加到正文末尾，全程不阻塞读屏与键盘。
        """
        if self.loading:
            return
        paths = core.image_number_sorted(paths)
        if not paths:
            return
        self._cancel_batch()
        self._image_batch_paths = list(paths)
        self._batch_lock = getattr(self, "_batch_lock", threading.Lock())
        with self._batch_lock:
            self._batch_events = []
        self._batch_total = len(paths)
        self._batch_done = 1          # 第一张由 open_document 负责显示与识别
        self._say("已选择 %d 张图片，按文件名数字从小到大逐张追加并识别。"
                  % len(paths))
        self.open_document(paths[0])
        # open_document 会取消上一批；这里再置位，标记本批正式开始。
        self._batch_active = True
        rest = paths[1:]
        if not rest:
            self._batch_active = False
            return
        threading.Thread(target=self._batch_worker, args=(rest,),
                         daemon=True).start()

    def _image_doc_active(self):
        """当前是不是「正在读一批图片」：决定拖进来的图是开新批还是接末尾。"""
        return (bool(str(getattr(self, "current_path", "") or ""))
                and _is_image_path(self.current_path)
                and not getattr(self, "loading", False))

    def _accept_image_paths(self, paths, source="拖拽"):
        """空白页拖入/粘贴图片：第一张立刻出结果，后续接在第一张文字末尾。

        · 只接图片；非图片一律忽略，不改动任何既有文字。
        · 图片始终保留在原图窗口，PageUp / PageDown 可翻张查看。
        · 文字不含图片文件名，追加顺序按文件名数字从小到大。
        · 已有正文可继续用「文件 → 导出为」另存为任意格式。
        """
        imgs = core.image_number_sorted(
            [str(p) for p in paths if _is_image_path(p) and os.path.isfile(p)])
        if not imgs:
            self._say("只支持把图片拖到阅读器或粘贴图片。")
            return
        self._batch_lock = getattr(self, "_batch_lock", threading.Lock())
        # 记住本批原图，供导出文稿清掉 001 / 002 这类孤立的文件名标记。
        self._image_batch_paths = (list(getattr(self, "_image_batch_paths", []) or [])
                                   + list(imgs))
        if not self._image_doc_active():
            # 空白页：第一张走 open_document 立刻识别出结果，同批其余逐张追加。
            self.open_image_batch(imgs)
            return
        # 已有图片正文：不重新打开文档，直接把新图接到当前识别文字结尾。
        self._cancel_batch()
        with self._batch_lock:
            self._batch_events = []
        self._batch_total = len(imgs)
        self._batch_done = 0
        self._batch_active = True
        self._say("已追加 %d 张图片，正在按顺序识别并接在已有文字末尾。"
                  % len(imgs))
        threading.Thread(target=self._batch_worker, args=(imgs,),
                         daemon=True).start()

    def _paste_image(self):
        """Ctrl+V：资源管理器复制的图片文件（CF_HDROP）或图片数据（CF_DIB）。"""
        paths = []
        try:
            import win32clipboard as clip
            clip.OpenClipboard(self.hwnd)
            try:
                if clip.IsClipboardFormatAvailable(clip.CF_HDROP):
                    got = clip.GetClipboardData(clip.CF_HDROP) or ()
                    paths = [str(p) for p in got]
                elif clip.IsClipboardFormatAvailable(clip.CF_DIB):
                    p = _dib_to_png(clip.GetClipboardData(clip.CF_DIB))
                    if p:
                        paths = [p]
            finally:
                clip.CloseClipboard()
        except Exception as e:
            self._status("剪贴板读取失败：%s" % str(e)[:60])
            return
        if not paths:
            self._say("剪贴板里没有图片，只支持图片。")
            return
        self._accept_image_paths(paths, "粘贴")

    def _page_metrics(self):
        """书页翻页的版面估算：每页行数（固定页高）＋每行字数（按控件宽度）。

        行数按 12 磅时一页 34 行折算，字号变大则行数减少，页高基本稳定。
        这只影响「页界画在哪儿」，正文文字、朗读顺序都与页内连续完全一致。
        """
        try:
            _l, _t, r, _b = win32gui.GetClientRect(self.hwnds[ID["rich"]])
            width_px = max(200, int(r - _l))
        except Exception:
            width_px = 800
        try:
            dpi = int(ctypes.windll.user32.GetDpiForWindow(self.hwnd))
        except Exception:
            dpi = 96
        if not dpi:
            dpi = 96
        pt = max(6.0, self.font_size / 2.0)
        char_px = max(6.0, pt * dpi / 72.0)
        # 扣掉书页左右留白（各 1.6 字宽）与竖向滚动条
        avail = max(160, width_px - int(char_px * 3.2) - 24)
        cols = max(10, int(avail / char_px))
        rows = max(10, int(round(34 * 24.0 / float(self.font_size))))
        return rows, cols

    def _toggle_original_image(self):
        v = self._viewer()
        if v is not None:
            v.toggle()

    def set_page_view(self, mode):
        """显示方式：flow = 页内连续（原书排版，读屏一路连读）；page = 书页翻页。

        两种方式正文文字逐字相同，只差显示：页内连续不分页；书页翻页在正文里
        插入页界分隔行与左右留白。文字始终连续存放在同一个 RichEdit 里，因此
        读屏连续朗读、查找、书签、全选、导出都不受影响，翻页只是视觉与滚动。
        """
        mode = "page" if str(mode) == "page" else "flow"
        if str(self.settings.get("page_view", "flow")) == mode:
            self._say("已经是%s。" % ("书页翻页" if mode == "page" else "页内连续"))
            return
        self.settings["page_view"] = mode
        try:
            data.save_settings(self.settings)
        except Exception:
            _log_exception("save_page_view")
        self._refresh_menus()
        if mode == "page":
            msg = ("书页翻页：开。正文按页分栏，PageDown、PageUp 或滚轮翻页；"
                   "文字仍连续，读屏可照常连读。")
        else:
            msg = "页内连续：开。按原书排版连续显示，方向键一路连读，不再分页。"
        self._say(msg)
        path = getattr(self, "current_path", "")
        if path and os.path.isfile(str(path)):
            if self._export is not None:
                self._status(msg + "（本书正在转换，显示方式在下次打开时生效）")
                return
            try:
                rich = self.hwnds[ID["rich"]]
                pos = rich_get_sel(rich)[0]
            except Exception:
                pos = None
            # 重新按新显示方式渲染；阅读位置沿用当前光标位置，不会跳回开头
            self.open_document(path, jump=pos)

    def show_live_ocr(self):
        """「视图 → 手机相机实时识别」：打开或唤醒连接引导页。

        引导页可隐藏但不断联：隐藏期间服务继续运行，认出的文字继续追加到
        正文；从本入口再次进入会直接唤醒隐藏的窗口，不重启服务、不换配对码。
        """
        dlg = getattr(self, "_live_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._live_dlg = None
                self._live_svc = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_live_ocr(dlg)
                return
        if dlg is not None:
            self._say("手机相机实时识别窗口已经打开。", force=True)
            return
        try:
            from moxiang_live_ui import LiveOcrDialog
        except Exception as e:
            self._say("实时识别功能加载失败：%s" % str(e)[:100], force=True)
            return
        # 对话框的服务线程回调通过窗口对象取这个消息号，挂在 app 上最稳。
        self.WM_APP_LIVE_TEXT = WM_APP_LIVE_TEXT
        try:
            self._live_base_text = get_text(self.hwnds[ID["rich"]])
        except Exception:
            self._live_base_text = ""
        # 记录本次实时识别会话「归属」哪本书。网关常驻服务不会因换书停止，
        # 但识别文字只能追加到启动会话时打开的那本书；换书后继续 drain 会把
        # 手机识别的字串到新书正文里（更糟的是「清空已识别文字」会用旧书的
        # base 覆盖新书）。用归属路径挡住这种跨书串写。
        self._live_owner_path = str(getattr(self, "current_path", "") or "")
        self._live_mismatch_notified = False
        self._live_stopped = False
        self._live_last_hint = ""
        self._live_pending_say = ""
        self._live_last_say_at = 0.0
        # 实时识别会话期间正文保持可编辑：用户可删除误扫/不需要的文字。
        # 注意只解除只读，不清空正文、不动服务端去重历史。
        self._live_body_editable = True
        try:
            _user32.SendMessageW(self.hwnds[ID["rich"]], EM_SETREADONLY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3553")
        binding = getattr(self, "_gw_binding", None)
        dlg = LiveOcrDialog(self, svc=(binding.live if binding else None))
        self._live_dlg = dlg
        self._live_svc = dlg.svc
        self._start_live_session(dlg.svc, external=bool(getattr(dlg, "_external_svc", False)))
        try:
            dlg.run()
        finally:
            self._after_live_ocr(dlg)

    def _after_live_ocr(self, dlg):
        """一轮模态循环结束：隐藏则保留服务与窗口，真正关闭才清理。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            # 【修复：识别后读不到正文 / 感觉窗口消失】
            # 引导页被 SW_HIDE 后，读屏（NVDA）的焦点会停留在已隐藏的引导页上；
            # run() 结束时那次同步 SetFocus 在窗口刚启用、尚未成为前台时并不可靠，
            # 于是 NVDA 不读正文——全盲用户的主观感受就是「窗口消失了、读不到字」。
            # 这里走主窗口的延迟焦点交付机制：消息进主循环后再 SetFocus + 发
            # EVENT_OBJECT_FOCUS，焦点真正落回正文，读屏才会跟着读到新识别的文字。
            self._request_body_focus()
            self._status("连接引导页已隐藏，实时识别仍在继续；焦点已回到正文，"
                         "用光标浏览或编辑追加的文字，从「视图 → 手机相机实时识别」"
                         "可重新唤醒引导页。")
            return
        self._end_live_session_queue()
        self._live_dlg = None
        self._live_svc = None
        self._live_owner_path = None
        self._live_mismatch_notified = False
        # 真正停止：手机页面若还在送帧也不再自动接管，直到页面重连或菜单重开。
        self._live_stopped = True
        # 会话真正结束：正文恢复只读，用户已编辑/删除的文字原样保留在正文中；
        # 服务端去重历史不因删字而清空，重扫旧文字仍不会再送入。
        self._live_body_editable = False
        try:
            _user32.SendMessageW(self.hwnds[ID["rich"]], EM_SETREADONLY, 1, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3594")
        self._flush_live_say(force=True)
        self._status("手机相机实时识别已停止，识别到的文字保留在正文中。")

    def open_ocr_edit(self):
        """打开「编辑识别文字」对话框：显示整本 OCR 文本，定位到当前阅读页。"""
        if not self.current_path:
            self._status("请先打开一本扫描版电子书。")
            return
        path = str(self.current_path)
        # 单张图片作为第 0 页；PDF 则读取整本按页识别文本（应用编辑覆盖）。
        meta = getattr(self, "meta", {}) or {}
        pages = int(meta.get("pages") or 0)
        ext = str(meta.get("ext", "") or "").lower()
        try:
            if ext in getattr(core, "IMAGE_INPUT_EXTS", ()):
                text = data.ocr_edit_get_page(path, 0)
                if text is None:
                    text, err = core.read_image(path)
                    if text:
                        # 与阅读区显示口径一致：未编辑的图片识别文本按统一校对呈现
                        text, _nfix = core.fix_text_block(text)
                else:
                    err = ""
                if not text:
                    self._status(err or "这张图片还没有识别到文字。")
                    return
                page_texts = {0: text}
            elif pages:
                page_texts = reader.ocr_full_text_pages(
                    path, pages=pages,
                    repair_garbled=bool(self.settings.get("repair_garbled", True)))
            else:
                page_texts = {}
        except Exception as e:
            self._status("读取识别文字失败：%s" % e)
            return
        if not page_texts:
            self._status("这本书还没有识别文字。请先在阅读时让 OCR 识别，再编辑。")
            return
        # 定位当前阅读页：用阅读区光标位置匹配 page_marks
        cur_page = 0
        try:
            rich = self.hwnds[ID["rich"]]
            cur_off = rich_get_sel(rich)[0]
            pms = meta.get("page_marks") or []
            best = 0
            for (pg, off) in pms:
                if off <= cur_off:
                    best = int(pg)
            cur_page = best
        except Exception:
            cur_page = 0
        # 把当前页传给对话框：打开即定位到这一页，便于快速改错
        dlg = ui.OcrEditDialog(self, path, page_texts,
                               data.APP_NAME + " - 编辑识别文字",
                               start_page=cur_page)
        dlg.run()
        self._refresh_menus()
