# -*- coding: utf-8 -*-
"""阅读窗口「状态播报文件选择与杂项交互」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 20 个方法按 8 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 32 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('EM_FINDTEXTEX', 'EM_SCROLLCARET', 'EVENT_OBJECT_NAMECHANGE', 'FILE_FILTER', 'FINDTEXTEX', 'ID', 'MID_SUITE_PAUSE', 'MID_SUITE_RESUME', 'MID_SUITE_STOP', 'OPENFILENAMEW', '_diag', '_log_exception', '_roc', '_rsp', 'core', 'ctypes', 'data', 'filter_ptr', 'get_text', 'notify_a11y', 'os', 'parse_ofn_buffer', 're', 'rich_get_sel', 'rich_set_sel', 'set_all_font_size', 'set_text', 'stream_in_rtf', 'threading', 'time', 'win32api', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字（状态播报文件选择与杂项交互 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderMiscMixin:
    """被搬移的 20 个方法（self 仍为 ReaderApp 实例）。"""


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
        # 识别/加载期间状态栏会被逐页进度反复改写。用户正在阅读时不再发
        # 名称变化事件，空闲时也限速到最多每 2 秒一次：文字照常显示，但读屏
        # 不会每隔一页就被拉去查询状态栏而打断朗读/卡顿。
        try:
            if getattr(self, "loading", False):
                _act = getattr(self, "_is_reading_active", None)
                if _act is not None and _act():
                    return
                _now = win32api.GetTickCount()
                if _now - getattr(self, "_status_evt_tick", 0) < 2000:
                    return
                self._status_evt_tick = _now
        except Exception:
            pass
        notify_a11y(h, EVENT_OBJECT_NAMECHANGE)

    def _say(self, text, force=True):
        return _rsp._ReaderSpeechMixin._say(self, text, force)

    def _say_progress(self, text, interval=5.0):
        return _rsp._ReaderSpeechMixin._say_progress(self, text, interval)


    def _progress(self, ratio):
        h = self.hwnds.get(ID["progress"])
        if not h:
            return
        pct = max(0.0, min(1.0, ratio)) * 100
        try:
            # 统一走标准进度条事件：值变化时通知读屏，NVDA 会按用户设置
            # 播报百分比或发出随进度升高的提示音。识别期间用户正在阅读时
            # 只移动进度条画面、不发值变化事件，避免每页都打断阅读；暂停后
            # 的下一帧/完成帧会照常通知。
            import moxiang_a11y as a11y
            _quiet = False
            try:
                _act = getattr(self, "_is_reading_active", None)
                _quiet = bool(getattr(self, "loading", False)
                              and _act is not None and _act())
            except Exception:
                _quiet = False
            a11y.set_progress(h, pct, notify=not _quiet)
        except TypeError:
            try:
                a11y.set_progress(h, pct)
            except Exception:
                pass
        except Exception:
            try:
                win32gui.SendMessage(h, 0x0400 + 2, int(pct), 0)  # PBM_SETPOS
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2129")

    def pick_file(self):
        if self.loading:
            return
        try:
            paths, err = self._get_open_file_name()
            if not paths:
                return
            exts = tuple(getattr(core, "IMAGE_INPUT_EXTS", ()))
            imgs = [p for p in paths
                    if str(p).lower().endswith(exts)]
            if len(paths) > 1 and len(imgs) == len(paths):
                # 文件夹里全是图片、用户 Ctrl+A 全选（或多选）时，按数字升序
                # 逐张追加图片并立即逐张识别，识别结果同步追加到正文。
                self.open_image_batch(imgs)
            else:
                if len(paths) > 1:
                    self._status("多选中含非图片文件，只打开第一项。")
                self.open_document(paths[0])
        except Exception as e:
            msg = "打开失败：" + str(e)
            self._status(msg)
            _log_exception("pick_file")
            # 状态栏变化读屏不一定播报，出错时给一个原生消息框，
            # 保证读屏用户一定能听到失败原因，而不是「按了没反应」。
            try:
                ctypes.windll.user32.MessageBoxW(
                    self.hwnd, msg, data.APP_NAME, 0x00000010)  # MB_ICONERROR
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2160")

    def _get_open_file_name(self):
        """用原生 OPENFILENAMEW 对话框，标准控件，读屏可读；支持多选。

        返回 (路径列表, 错误信息)。单选时列表只有一项；多选（文件对话框内
        Ctrl+A 全选）时 GetOpenFileNameW 把目录与文件名用 NUL 分隔写回缓冲。
        """
        nmax = 65536
        buf = ctypes.create_unicode_buffer(nmax)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filter_ptr(FILE_FILTER.replace("|", "\0") + "\0\0")
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = nmax
        ofn.lpstrTitle = "打开电子书（可 Ctrl+A 全选图片）"
        # OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST |
        # OFN_HIDEREADONLY | OFN_NOCHANGEDIR | OFN_ALLOWMULTISELECT
        ofn.Flags = (0x00080000 | 0x00001000 | 0x00000800 | 0x00000004
                     | 0x00000008 | 0x00000200)
        ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        if not ok:
            return None, None
        # 多选格式为 "目录\0文件1\0文件2\0\0"；单选为 "完整路径\0\0"。
        return (parse_ofn_buffer(buf, nmax) or None), None

    def _batch_worker(self, paths):
        """一次加载 OCR 引擎，逐张复用；每张识别完立刻投递主线程追加。"""
        eng = None
        try:
            loaded = core.load_ocr_engine()
            eng = loaded[0] if isinstance(loaded, tuple) else loaded
        except Exception as e:
            self._post_batch("say", "识别引擎加载失败：%s" % str(e)[:60])
        for i, p in enumerate(paths):
            if not getattr(self, "_batch_active", False):
                return
            # 第一张可能还在加载，等它把正文准备好再追加，避免覆盖。
            while getattr(self, "loading", False) and getattr(
                    self, "_batch_active", False):
                time.sleep(0.1)
            if not getattr(self, "_batch_active", False):
                return
            self._post_batch("image", p)
            text, err, els = "", "", []
            try:
                text, err, els = core.read_image(
                    p, ocr_engine=eng, with_elements=True)
            except Exception as e:
                err = str(e)[:80]
            if err and not text.strip():
                text = ""
            self._post_batch("elements", els or [])
            self._post_batch("text", text)
        if getattr(self, "_batch_active", False):
            self._post_batch("done", "已按顺序追加 %d 张图片及识别文字，共 %d 张。"
                             % (self._batch_total, self._batch_total))

    def _viewer(self):
        """惰性创建原图预览窗口（不影响非图片输入的任何界面）。"""
        v = getattr(self, "_image_viewer", None)
        if v is None:
            try:
                import moxiang_image_view as iv
                v = iv.ImageViewer(self)
                self._image_viewer = v
            except Exception as e:
                self._status("原图窗口不可用：%s" % str(e)[:60])
                return None
        return v

    def _auto_show_original(self, path):
        """打开图片：识别文字的同时把原图放到屏幕上；换回普通书时收起。"""
        is_img = str(path).lower().endswith(
            tuple(getattr(core, "IMAGE_INPUT_EXTS", ())))
        v = getattr(self, "_image_viewer", None)
        if is_img:
            v = self._viewer()
            if v is not None:
                v.show(path)
        elif v is not None and v.visible:
            v.hide(announce=False)

    def change_font(self, delta):
        self.font_size = max(12, min(48, self.font_size + delta))
        rich = self.hwnds[ID["rich"]]
        if getattr(self, "_plain_text", None):
            # 纯文本模式没有 \fs 标记：整篇改一次字符格式即可，不必重新灌文字
            set_all_font_size(rich, self.font_size)
            self._status("字号已调整：%d 磅" % (self.font_size // 2))
            return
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

    def set_page_view(self, mode):
        return _roc._ReaderOcrMixin.set_page_view(self, mode)


    def find_next(self):
        rich = self.hwnds[ID["rich"]]
        term = get_text(self.hwnds[ID["findedit"]]).strip()
        if not term:
            self._status("请先输入要查找的文字。")
            return
        # 从当前选区终点之后查找，找不到则从第 0 字符回绕。
        # 旧口径取选区起点，连续 F3 / 回车会一直命中同一个位置；
        # rich_get_sel 用输出参数取 32 位位置，长文档不会截断。
        start, end = rich_get_sel(rich)
        for begin in (end, 0):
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
                # 命中后把键盘焦点交还正文：读屏立刻朗读命中词，方向键可
                # 从命中处继续阅读，不必先按 Tab。继续查找用 F3，改关键词
                # 用 Ctrl+F 重新聚焦查找框；未找到时焦点仍留在查找框。
                win32gui.SetFocus(rich)
                notify_a11y(rich, 0x8005)   # EVENT_OBJECT_FOCUS
                self._status("已找到：%s" % term)
                return
        self._status("未找到：%s" % term)

    def suite_show_converter(self):
        """Alt → 转换(&C) / 托盘菜单：打开转换界面，主界面暂时隐藏。

        3.6.15 起转换界面延后创建；用户在延迟窗口内点入口时立即补建。
        """
        conv = getattr(self, "_suite_conv_app", None)
        if not conv:
            ensure = getattr(self, "_suite_ensure_converter", None)
            if callable(ensure):
                try:
                    conv = ensure()
                except Exception:
                    _log_exception("suite_ensure_converter")
        if not conv:
            self._status("转换界面尚未就绪。")
            return
        try:
            conv.suite_show()
            self._status("已打开转换界面；按 Alt 打开文件菜单可返回主界面。")
        except Exception:
            _log_exception("suite_show_converter")
            self._status("无法打开转换界面。")

    def _suite_conv_cmd(self, cid):
        """工具栏按钮 / 转换菜单：暂停、继续、停止转换，转发给转换界面。"""
        conv = getattr(self, "_suite_conv_app", None)
        if not conv:
            ensure = getattr(self, "_suite_ensure_converter", None)
            if callable(ensure):
                try:
                    conv = ensure()
                except Exception:
                    _log_exception("suite_ensure_converter")
        if not conv:
            return
        names = {MID_SUITE_PAUSE: ("pause_queue", "已暂停转换。"),
                 MID_SUITE_RESUME: ("resume_queue", "已继续转换。"),
                 MID_SUITE_STOP: ("stop_queue", "已停止转换。")}
        hit = names.get(cid)
        if not hit:
            return
        try:
            getattr(conv, hit[0])()
            self._status(hit[1])
        except Exception:
            _log_exception("suite_conv_cmd")

    def suite_progress_update(self, running, paused, text):
        """由转换界面的托盘代理调用：工具栏按当前任务切换显示内容与操作。"""
        if not getattr(self, "_suite_mode", False):
            return
        I = ID
        text = str(text or "")[:120]
        def show(cid, on):
            h = self.hwnds.get(cid)
            if h:
                try:
                    win32gui.ShowWindow(h, win32con.SW_SHOW if on else win32con.SW_HIDE)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:3855")
        show(901, not running)
        show(I["tasktext"], running)
        show(I["btn_pause"], bool(running and not paused))
        show(I["btn_resume"], bool(running and paused))
        show(I["btn_stop"], bool(running))
        if running:
            try:
                set_text(self.hwnds[I["tasktext"]],
                         "转换进度：" + (text or "准备中")[:40])
                notify_a11y(self.hwnds[I["tasktext"]], EVENT_OBJECT_NAMECHANGE)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:3867")
            m = re.search(r"(\d+)%", text)
            if m:
                self._progress(int(m.group(1)) / 100.0)
            if text and text != getattr(self, "_suite_last_progress_text", ""):
                self._suite_last_progress_text = text
                self._status(text)
        elif getattr(self, "_suite_last_progress_text", ""):
            self._suite_last_progress_text = ""
            self._status("就绪。按 Alt 键或 F10 打开菜单，Ctrl+O 打开电子书；"
                         "Alt → 转换(&C) 可进入转换界面。")

    def _polish_tick(self):
        """装了深度校对模型时，打开书后在后台先把开头 6000 字校对好。

        朗读是即时动作，不能等按下朗读键才跑模型（6000 字要两三秒，用户
        会以为程序卡死）。这里提前算好缓存，按下朗读键立刻用得上。
        没装模型（自定义安装时没勾）就整段跳过，不做任何多余计算。
        """
        if self.loading:
            return
        path = getattr(self, "current_path", None)
        if not path or self._polish_job_for == path or self._polish_busy:
            return
        text = self._skip_book_title(self._speech_text())[:6000]
        if len(text) < 200:
            return
        self._polish_job_for = path
        self._polish_busy = True
        key = (len(text), text[:64], text[-64:])

        def work():
            try:
                import moxiang_csc as CSC
                if CSC.available():
                    fixed, _n, _d = CSC.correct(text)
                    if fixed and len(fixed) == len(text):
                        self._polish_deep = (key, fixed)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4220")
            finally:
                self._polish_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _skip_book_title(self, text):
        """去掉正文开头那段书名。

        文档载入时 `RtfBuilder.heading()` 会先把文件名作为标题写进正文，
        朗读时连它一起念，听起来就是每次朗读都先报一遍书名再念正文。
        用户明确要求只听正文，所以这里把与当前文件名/文件主名一致的开头
        去掉。只比对**开头**，正文中间正常出现的书名不受影响。

        注意：标题和正文之间不一定有换行（RTF 里常常是同段连续文本，
        `WM_GETTEXT` 取出来就是「八段锦.txt您下载的文件来自…」），所以
        不能按「首行」判断，必须按前缀判断。
        """
        if not text:
            return text
        name = str(getattr(self, "current_path", "") or "")
        if not name:
            return text
        base = os.path.basename(name)
        stem = os.path.splitext(base)[0]
        head = text.lstrip("\u3000 \t\r\n")
        # 长的先试（「书名.txt」比「书名」更具体），两者都认
        for cand in sorted({base, stem}, key=len, reverse=True):
            if cand and head.startswith(cand):
                return head[len(cand):].lstrip("\u3000 \t\r\n")
        # 兜底：首行恰好就是书名（部分格式会单独成段）
        first, sep, rest = head.partition("\n")
        if sep and first.strip() in (base, stem):
            return rest.lstrip("\u3000 \t\r\n")
        return text

    def _cancel_switch_timer(self):
        """保留接口：新版切换不再使用定时器与提示音，无待取消任务。"""
        return

    def _queue_menu_refresh(self):
        """把菜单刷新延迟 180 毫秒合并执行，让切换热键立刻返回。

        旧实现直接 PostMessage 立即重建整套菜单（十几个子菜单 + 语音库 +
        最近打开 + 书签），这段时间主线程在处理键序里的下一条消息，用户
        连按切换键时会明显觉得「按键排在菜单后面」。语音库勾选状态晚
        0.18 秒更新，肉眼与读屏都感觉不到。
        """
        if getattr(self, "_menu_refresh_queued", False):
            return
        self._menu_refresh_queued = True
        try:
            ctypes.windll.user32.SetTimer(self.hwnd, 2, 180, None)
        except Exception:
            self._menu_refresh_queued = False
