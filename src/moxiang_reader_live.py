# -*- coding: utf-8 -*-
"""阅读窗口「手机连接实时会话与实时文本」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 17 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 12 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('EM_SETREADONLY', 'ID', 'WM_APP_LIVE_SESSION', 'WM_APP_LIVE_TEXT', '_diag', '_roc', '_rsp', '_user32', 'rich_append_text', 'stream_in_text', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字（手机连接实时会话与实时文本 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderLiveMixin:
    """被搬移的 17 个方法（self 仍为 ReaderApp 实例）。"""


    def _live_notify(self):
        """网关常驻的实时识别服务线程 → 主线程：只投递消息，不碰控件。"""
        try:
            mid = getattr(self, "WM_APP_LIVE_TEXT", 0) or WM_APP_LIVE_TEXT
            win32gui.PostMessage(self.hwnd, mid, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3438")

    def _live_connected(self):
        """手机浏览器首次打开实时识别页：只投递消息，会话建立交给主线程。

        合并统一入口后，手机是从首页「相机实时识别」链接直接进 /r/live/，
        不会再打开阅读器的引导页；此前本回调直接调用 _status(..., announce=True)
        会抛 TypeError（_status 只收 text）被吞掉，且没有任何地方把常驻 live
        服务绑定成电脑端会话，导致「手机在朗读、电脑没反应」。
        """
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_LIVE_SESSION, 1, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3451")

    def _ensure_live_session(self):
        """把网关常驻 live 服务绑定为主线程的实时识别会话（幂等，仅主线程调用）。

        统一入口合并后 _live_svc 只在 show_live_ocr()（打开引导页）里设置，
        而手机走首页链接时引导页从未打开：_drain_live_text() 直接 return，
        识别文字堆在 _pending 无限积压、正文一片空白；同时常驻服务的去重
        历史 _appended 自程序启动一直累积，新扫到的文字被判重，手机端也
        几乎不再朗读。这里补上自动接管：绑定当前打开的书为归属、丢弃会话
        前堆积、重置去重历史、正文转为可编辑；换书/清空的防串写逻辑沿用。
        """
        binding = getattr(self, "_gw_binding", None)
        svc = getattr(binding, "live", None) if binding else None
        if svc is None or getattr(self, "_live_stopped", False):
            return False
        cur = getattr(self, "_live_svc", None)
        if cur is not None and getattr(self, "_live_owner_path", None) is not None:
            return False
        self._live_svc = svc
        self._live_owner_path = str(getattr(self, "current_path", "") or "")
        self._live_mismatch_notified = False
        self._live_last_hint = ""
        self._live_pending_say = ""
        self._live_last_say_at = 0.0
        self._live_body_editable = True
        self._start_live_session(svc, external=True)
        try:
            _user32.SendMessageW(self.hwnds[ID["rich"]], EM_SETREADONLY, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3481")
        self._say("手机已连接实时识别，识别文字会追加到当前正文。", force=True)
        return True

    # ---------------- 统一「连接手机」入口 ----------------
    def show_phone_connect(self):
        """统一手机入口：一个二维码/地址涵盖当前全部功能。

        两个应用二维码与地址已合并到 8765 网关。本窗口只展示统一入口，
        手机扫码进首页后按当前运行的程序自动列出能力，无需分「传文件 /
        连接相机」。后台服务由 binding 常驻，本窗口开关都不启停服务。
        """
        binding = getattr(self, "_gw_binding", None)
        if binding is None:
            self._say("手机网关尚未就绪，请稍候重试。", force=True)
            return
        try:
            from moxiang_reader_phone import ReaderPhoneConnectDialog
            dlg = ReaderPhoneConnectDialog(self, binding=binding)
            dlg.run()
        except Exception as e:
            self._say("连接手机窗口打开失败：%s" % str(e)[:80], force=True)

    # ---------------- 手机相机实时识别 ----------------
    def show_live_ocr(self):
        return _roc._ReaderOcrMixin.show_live_ocr(self)

    def _after_live_ocr(self, dlg):
        return _roc._ReaderOcrMixin._after_live_ocr(self, dlg)


    # ---------------- 手机传文件转换 ----------------
    def show_phone_convert(self):
        """「文件 → 手机传文件转换」：打开或唤醒传文件转换引导页。

        与「手机相机实时识别」互不干扰（不同服务、端口、配对码）。引导页可
        隐藏但不断联：隐藏期间服务继续运行，从本入口或 F9 再次进入会直接
        唤醒隐藏的窗口，不重启服务、不换配对码。
        """
        dlg = getattr(self, "_convert_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._convert_dlg = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_phone_convert(dlg)
                return
        if dlg is not None:
            self._say("手机传文件转换窗口已经打开。", force=True)
            return
        try:
            from moxiang_reader_phone import ReaderPhoneConvertDialog
        except Exception as e:
            self._say("手机传文件转换功能加载失败：%s" % str(e)[:100], force=True)
            return
        binding = getattr(self, "_gw_binding", None)
        dlg = ReaderPhoneConvertDialog(self, svc=(binding.read_conv if binding else None))
        self._convert_dlg = dlg
        try:
            dlg.run()
        finally:
            self._after_phone_convert(dlg)

    def _after_phone_convert(self, dlg):
        """一轮模态循环结束：隐藏则保留服务，真正关闭才清理引用。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            self._request_body_focus()
            self._status("连接引导页已隐藏，手机传文件转换仍在继续；"
                         "从「文件 → 手机传文件转换」或按 F9 可重新唤醒。")
            return
        self._convert_dlg = None
        self._status("手机传文件转换服务已停止。")

    def _append_live_text(self, s):
        """把新增识别文字追加到正文 RichEdit 末尾（不改原文件、保住光标）。"""
        if not s:
            return
        rich = self.hwnds[ID["rich"]]
        prefix = ""
        try:
            n = _user32.SendMessageW(rich, win32con.WM_GETTEXTLENGTH, 0, 0)
            if n:
                prefix = "\r\n"
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3657")
        # 正文平时是只读的：临时解除再恢复，追加后光标不动。
        # 但手机实时识别会话期间要保持可编辑，让用户能删除误扫/不需要的文字，
        # 所以这种场景下追加后不锁回只读。
        _user32.SendMessageW(rich, EM_SETREADONLY, 0, 0)
        try:
            rich_append_text(rich, prefix + s)
        finally:
            if not getattr(self, "_live_body_editable", False):
                _user32.SendMessageW(rich, EM_SETREADONLY, 1, 0)
        # 导出为 TXT 用的累积文本同步跟上，避免追加的文字导出时丢失。
        try:
            with self._text_lock:
                self._doc_text_parts.append(prefix + s)
                self._doc_text_len += len(prefix + s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3673")

    def _say_live_text(self, text):
        return _rsp._ReaderSpeechMixin._say_live_text(self, text)

    def _flush_live_say(self, force=False):
        return _rsp._ReaderSpeechMixin._flush_live_say(self, force)

    def _speak_live(self, text):
        return _rsp._ReaderSpeechMixin._speak_live(self, text)


    def _start_live_session(self, svc, external=False):
        """新建实时识别会话：绑定服务前先清掉会话建立前的残留。

        网关常驻服务在程序启动即运行，引导页未打开时手机送来的帧会堆在
        svc 的待取队列里；常驻服务的去重历史也可能属于上一本书或上一次
        会话。启动自动恢复上次的书、或换书后重新开会话时若直接 drain，
        堆积文字会被一次性灌进新书；去重历史不重置则会让新书里与旧书
        相同的文字被判重而漏字。故：一律丢弃堆积队列，复用常驻服务时
        再重置去重历史与统计（自建服务本来就是全新对象，无需重置）。
        """
        if svc is None:
            return
        try:
            svc.drain()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3725")
        if external:
            try:
                svc.clear_text()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3730")

    def _on_live_book_changed(self, new_path):
        """换书：常驻服务继续收手机字，但旧书文字立即丢弃并只提示一次。"""
        try:
            owner = getattr(self, "_live_owner_path", None)
            svc = getattr(self, "_live_svc", None)
            if owner is None or owner == str(new_path) or svc is None:
                return
            try:
                svc.drain()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3742")
            self._status("已换书；正在进行的实时识别仍属于原来那本书，"
                         "识别文字不会写入这本新书。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3746")

    def _end_live_session_queue(self):
        """真正关闭会话（常驻服务不停）：丢弃关闭期间堆积的识别文字。"""
        svc = getattr(self, "_live_svc", None)
        if svc is None:
            return
        try:
            svc.drain()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3756")

    def _drain_live_text(self):
        svc = getattr(self, "_live_svc", None)
        if svc is None:
            # 兜底：手机页面已连接但 on_connect 未触发（重连/服务重启等），
            # 第一帧文字到达时就地接管常驻服务，仍在主线程执行。
            if not self._ensure_live_session():
                return
            svc = self._live_svc
        # 会话归属的书已被换掉：手机识别文字不再写入新书，直接丢弃，
        # 只提示一次，避免识别内容串进另一本书、也避免刷屏。
        owner = getattr(self, "_live_owner_path", None)
        current = str(getattr(self, "current_path", "") or "")
        if owner is not None and current != owner:
            try:
                drained = list(svc.drain())  # 仍要取走，避免服务队列无限堆积
            except Exception:
                drained = []
            if drained and not getattr(self, "_live_mismatch_notified", False):
                self._live_mismatch_notified = True
                self._status("实时识别仍在继续，但已换书，识别文字不再写入新书。"
                             "如需把字写到这本书，请先停止实时识别再重新开始。")
            return
        for r in svc.drain():
            hint = r.get("hint") or ""
            if hint:
                self._live_last_hint = hint
                self._status("对准提示：%s（已追加 %d 字）"
                             % (hint, int(r.get("total", 0)) or 0))
            added = r.get("added") or ""
            if added:
                self._append_live_text(added)
                self._say_live_text(added)
        self._flush_live_say()

    def _clear_live_text(self):
        """「清空已识别文字」：把正文恢复成实时识别开始前的样子。"""
        # 换书后不能用旧书的 base 覆盖当前新书正文，否则新书内容被抹成旧书。
        owner = getattr(self, "_live_owner_path", None)
        current = str(getattr(self, "current_path", "") or "")
        if owner is not None and current != owner:
            self._status("实时识别属于另一本书，已跳过清空，避免覆盖当前书的正文。")
            return
        base = getattr(self, "_live_base_text", "") or ""
        # 与 _apply_document 保持一致：超大 base 也必须分段灌入并让出消息泵，
        # 否则「清空已识别文字」会把近百万字一次性灌回 RichEdit，读屏的
        # MSAA/UIA 同步查询被主线程阻塞，同样触发 watchdog 死机恢复。
        self._streaming_plain = True
        try:
            stream_in_text(self.hwnds[ID["rich"]], base,
                           pump=win32gui.PumpWaitingMessages)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3804")
        finally:
            self._streaming_plain = False
        try:
            with self._text_lock:
                self._doc_text_parts = [base] if base else []
                self._doc_text_len = len(base)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3810")
