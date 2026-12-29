# -*- coding: utf-8 -*-
"""阅读窗口「朗读」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 30 个方法按 11 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 27 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('DEFAULT_SPEECH_HOTKEYS', 'EM_GETFIRSTVISIBLELINE', 'EM_LINEINDEX', 'EM_SCROLLCARET', 'ID', 'MOD_ALT', 'MOD_CONTROL', 'MOD_NOREPEAT', 'MOD_SHIFT', 'SPEECH_POLISH_LIMIT', 'WM_APP_SPEECH_NOTICE', '_HOTKEY_NAMES', '_SPEECH_CIDS', '_diag', '_log_exception', '_user32', 'ctypes', 'data', 'get_text', 'parse_hotkey', 'rich_get_sel', 'rich_set_sel', 'threading', 'time', 'ui', 'uia_notify', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderSpeechMixin:
    """被搬移的 30 个方法（self 仍为 ReaderApp 实例）。"""


    def _register_speech_hotkeys(self):
        """注册全局热键（后台也可用）；失败的在窗口内兜底，保证按键始终有效。"""
        self._unregister_speech_hotkeys()
        self._hotkey_ids = {}
        # 窗口内兜底表：(Ctrl/Shift/Alt 状态, 虚拟键) -> 命令。
        # 只在「全局热键注册失败」时才登记。以前把 Ctrl+P 无条件登记进
        # 这张表，而 RegisterHotKey 成功时 Ctrl+P 的 WM_KEYDOWN 仍然会
        # 到达前台窗口 —— 一次按键被处理两遍，朗读刚打开就被第二次关掉，
        # 表现就是「按 Ctrl+P 没反应，点菜单才正常」。
        # 其余组合同样只在注册失败时登记，避免抢走 RichEdit 的
        # Ctrl+Shift+方向键选择文本功能。
        self._key_fallback = {}
        failed = []
        seen = {}
        for i, action in enumerate(DEFAULT_SPEECH_HOTKEYS):
            label = _HOTKEY_NAMES.get(action, action)
            spec = self.hotkeys.get(action, DEFAULT_SPEECH_HOTKEYS[action])
            parsed = parse_hotkey(spec)
            if not parsed:
                failed.append("%s（%s 格式无效）" % (label, spec))
                continue
            mods, vk = parsed
            if (mods, vk) in seen:
                failed.append("%s（与%s重复）" % (
                    label, _HOTKEY_NAMES.get(seen[(mods, vk)], "其它功能")))
                continue
            hid = 0xC100 + i
            ok = _user32.RegisterHotKey(
                self.hwnd, hid, mods | MOD_NOREPEAT, vk)
            if ok:
                self._hotkey_ids[hid] = action
                seen[(mods, vk)] = action
            else:
                # 被其它程序（或另一个本程序实例）占用：本窗口聚焦时仍然可用
                fallback_mods = mods & (MOD_ALT | MOD_CONTROL | MOD_SHIFT)
                self._key_fallback[(fallback_mods, vk)] = _SPEECH_CIDS[action]
                failed.append("%s（%s 已被其它程序占用）" % (label, spec))
        # 已成功注册为全局朗读热键的组合：窗口内兜底遇到这些组合时不再
        # 走下面的硬编码表（Ctrl+D 添加书签、Ctrl+F 查找等），否则一次按键
        # 会同时触发「朗读」和那个硬编码动作。全局 WM_HOTKEY 会独占处理。
        self._hotkey_registered = set(seen)
        self._hotkey_failed = failed
        if failed:
            # 常见原因是刚退出的实例还没被系统回收、或其它程序的全局热键
            # 暂时占着。6 秒后重试，最多 6 次；期间 Ctrl+P 在窗口内仍可用。
            if getattr(self, "_hotkey_retries", 0) < 6:
                self._hotkey_retries = getattr(self, "_hotkey_retries", 0) + 1
                try:
                    ctypes.windll.user32.SetTimer(self.hwnd, 3, 6000, None)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:1765")
            if not getattr(self, "_hotkey_warned", False):
                self._hotkey_warned = True
                self._status("朗读快捷键暂时不可用：%s。已在窗口内保留 Ctrl+P。"
                             % "；".join(failed))
        else:
            self._hotkey_retries = 0
            if getattr(self, "_hotkey_warned", False):
                self._hotkey_warned = False
                self._status("朗读快捷键已恢复：Ctrl+P 朗读/停止等全部可用。")

    def _unregister_speech_hotkeys(self):
        for hid in list(getattr(self, "_hotkey_ids", {})):
            try:
                _user32.UnregisterHotKey(self.hwnd, hid)
            except Exception:
                pass
        self._hotkey_ids = {}

    def _say(self, text, force=True):
        """状态栏文字 + UIA 通知：读屏会真正把这句话念出来。

        只写状态栏时读屏默认不播报（焦点不在状态栏）。导出、打开这类
        需要让用户「听见结果」的信息必须走 UIA 通知。
        同一条文字短时间内重复出现时只念一次，避免定时器逐帧刷屏。
        """
        text = (text or "").strip()
        if not text:
            return
        self._status(text)
        now = time.monotonic()
        if not force and now - getattr(self, "_say_tick", 0.0) < 1.0:
            return
        # 同一句话只在 3 秒内去重（连续导出同一本书时文案完全相同，
        # 不能因为「上次说过」就永远不再播报）。
        if (text == getattr(self, "_say_last", "")
                and now - getattr(self, "_say_last_at", 0.0) < 3.0):
            return
        self._say_tick = now
        self._say_last = text
        self._say_last_at = now
        uia_notify(self.hwnd, text)

    def _say_progress(self, text, interval=5.0):
        """后台任务进度播报：按时间节流，避免 100 毫秒一次的刷新读成结巴。"""
        text = (text or "").strip()
        if not text:
            return
        self._status(text)
        now = time.monotonic()
        if (now - getattr(self, "_say_prog_tick", 0.0) < interval
                or text == getattr(self, "_say_prog_last", "")):
            return
        # 识别期间用户正在阅读（按键/光标移动）时，暂不插播进度语音：
        # 读屏用户逐行朗读时每 5 秒被「识别 第 x/y 页」打断会无法正常阅读。
        # 暂停阅读后的下一轮进度会继续播报，完成提示走 _say 不受影响。
        try:
            _act = getattr(self, "_is_reading_active", None)
            if (getattr(self, "loading", False) and _act is not None
                    and _act()):
                return
        except Exception:
            pass
        self._say_prog_tick = now
        self._say_prog_last = text
        uia_notify(self.hwnd, text)

    def _resume_speech_if_needed(self):
        """朗读中按 Ctrl+O 换书：新书载入完成后自动接着朗读新书正文。

        以前换书只是把旧书的声音留在后台继续念，或者干脆停掉要用户自己
        再按一次朗读键。现在旧书在打开动作开始时立刻噤声，新书一载入就
        用同一个语音库从新书开头继续念，状态栏也会说明。
        """
        if not getattr(self, "_resume_speech_after_load", False):
            return
        self._resume_speech_after_load = False
        text = self._speech_body()
        if not text.strip():
            self._announce_speech("新书正文为空，未继续朗读。")
            return
        # 新书从开头念：把旧书留下的绝对偏移一起清掉，否则段事件会
        # 把新书光标挪到旧书的字数位置上去。
        self.speech.pos_offset = 0
        self._speech_seg_off = 0
        self._speech_seg_applied = -1
        self._speech_follow = True
        self._speech_follow_final = False
        ok = self.speech.speak(text, abs_base=0)
        if ok:
            self._speech_is_body = True
            self._announce_speech("已切换到新书，继续朗读。")
        else:
            self._announce_speech("新书已打开，但朗读服务未能启动。")
        self._build_menu()

    def _say_live_text(self, text):
        """电脑上立刻播报识别到的文字；短片段合并，避免逐帧念成结巴。"""
        now = time.monotonic()
        pending = getattr(self, "_live_pending_say", "")
        if now - getattr(self, "_live_last_say_at", 0.0) < 1.0:
            self._live_pending_say = (pending + " " + text).strip()[:1200]
            return
        full = (pending + " " + text).strip() if pending else text
        self._live_pending_say = ""
        self._live_last_say_at = now
        self._speak_live(full)

    def _flush_live_say(self, force=False):
        p = getattr(self, "_live_pending_say", "")
        if not p:
            return
        now = time.monotonic()
        if not force and now - getattr(self, "_live_last_say_at", 0.0) < 1.0:
            return
        self._live_pending_say = ""
        self._live_last_say_at = now
        self._speak_live(p)

    def _speak_live(self, text):
        if not text:
            return
        try:
            import moxiang_speech
            if moxiang_speech.nvda_say(text):
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:3706")
        # 没有 NVDA 时退到标准 UIA 通知，读屏一样会把这句话念出来。
        uia_notify(self.hwnd, text)

    def _speech_text(self):
        """从正文区取纯文本（朗读全文），复用可靠的 WM_GETTEXT 实现。"""
        try:
            return get_text(self.hwnds[ID["rich"]])
        except Exception:
            return ""

    def _announce_speech(self, text):
        self._status(text)

    def _on_speech_notice(self, message):
        """朗读服务发来的提示：在后台线程里只能投递，状态栏由主线程改。"""
        if not message:
            return
        self._speech_notice = message
        try:
            win32gui.PostMessage(self.hwnd, WM_APP_SPEECH_NOTICE, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4072")

    def _on_speech_seg(self, off):
        """朗读服务在后台线程报「念到全书第几个字」：只投递，不碰控件。"""
        try:
            off = max(0, int(off or 0))
        except Exception:
            return
        if off <= 0:
            return
        # 只记数，真正的控件操作交给主线程 100ms 定时器（_poll_pending）。
        # 后台线程绝不碰 RichEdit，避免跨线程操作控件。
        self._speech_seg_off = off

    def _apply_speech_seg(self):
        """主线程：让读屏光标跟着朗读走，并把两份进度一起落盘。

        用户反馈：内置朗读念了一页、两页、十页，插入点还钉在最后一次
        手动停留的地方，按停止后用读屏接着读就完全对不上。这里每念到
        一段就刷新一次插入点与视图（不改焦点、不抢前台、不朗读提示），
        并同时把「光标位置」与「语音库续读位置」写成同一个数。
        """
        self._speech_seg_applied = int(getattr(self, "_speech_seg_off", 0) or 0)
        # 只在「正在朗读正文（或刚停止在等最后一次位置应答）」时跟随。
        # 语音库试听、切库提示这类短朗读也会发 seg 事件，绝不能把正文
        # 光标拖到它们的位置上去。
        if not getattr(self, "_speech_follow", False):
            return
        off = int(getattr(self, "_speech_seg_off", 0) or 0)
        if off <= 0 or self.loading:
            return
        body_len = int(getattr(self, "_speech_src_len", 0) or 0)
        if body_len <= 0:
            return
        off = min(off, body_len)
        try:
            caret = self._speech_caret_for(off)
            rich = self.hwnds[ID["rich"]]
            rich_set_sel(rich, caret, caret)
            win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        except Exception:
            _log_exception("speech_seg_caret")
            return
        # 两份位置用同一个绝对偏移：关机、断电、直接关窗口后，
        # 下次打开书时光标和 Ctrl+P 的朗读起点都不会各说各话。
        self.speech.pos_offset = off
        try:
            self._save_speech_pos(force=True)
            self._save_current_position()
        except Exception:
            _log_exception("speech_seg_save")

    def _speech_body(self, start_off=0):
        """取从 start_off 开始到结尾的正文（跳过书名标题）。

        内置朗读以前写死取「开头 6000 字」，不管用户翻到第几页、光标在哪
        一行，Ctrl+P 都从第一页念起。现在以当前位置为起点，并且一路念到
        全书结尾（朗读进程本来就是分段合成，长文也没有压力）。

        朗读前的纠错只过开头一段：词库纠正是毫秒级、深度模型只缓存开头
        6000 字，后面的正文原样拼接，保证按下朗读键立刻出声。
        """
        full = self._speech_text()
        body = self._skip_book_title(full)
        self._speech_src_len = len(body)          # 全书正文总长
        self._speech_base_off = max(0, min(int(start_off), len(body)))
        rest = body[self._speech_base_off:]
        head = rest[:SPEECH_POLISH_LIMIT]
        return self._polish_speech(head) + rest[SPEECH_POLISH_LIMIT:]

    def _speech_start_from_view(self, full, body):
        """当前该从正文第几个字开始念：读屏的「当前页/当前行」位置。

        两个来源都取，偏大的那个：
        - 插入点（方向键、PageDown、查找、书签、跳转后与读屏一致）；
        - 首个可见行的字符位置（只用滚轮/翻页滚到某页、插入点没动时）。
        取偏大的能覆盖「读屏从当前行开始读」的两种常见用法；两个消息在
        这个 RichEdit 上都实测有效，读不到就退回 0（从头念）。
        """
        title_len = max(0, len(full) - len(body))
        caret, visible = 0, 0
        try:
            rich = self.hwnds[ID["rich"]]
            caret = rich_get_sel(rich)[0]
            line = _user32.SendMessageW(rich, EM_GETFIRSTVISIBLELINE, 0, 0)
            if line and line > 0:
                idx = _user32.SendMessageW(rich, EM_LINEINDEX, int(line), 0)
                if idx and idx > 0:
                    visible = int(idx)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4165")
        off = max(0, max(caret, visible) - title_len)
        if off < 20:                  # 还在书名标题或开头几行，视为从头
            return 0
        return min(off, max(0, len(body) - 1))

    def _polish_speech(self, text):
        """把待朗读的文本过一遍纠错；只换单字，长度不变，光标映射不受影响。"""
        if not text:
            return text
        key = (len(text), text[:64], text[-64:])
        if getattr(self, "_polish_cache", (None, None))[0] == key:
            return self._polish_cache[1]
        plain = text
        try:
            import moxiang_lexicon as LX
            fixed, _n, _d = LX.context_repair(text)
            if fixed and len(fixed) == len(text):
                plain = fixed
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4186")
        deep = getattr(self, "_polish_deep", None)
        if deep and deep[0] == key and deep[1]:
            plain = deep[1]
        self._polish_cache = (key, plain)
        return plain

    def _speech_pos_key(self):
        return str(getattr(self, "current_path", "") or "")

    def _save_speech_pos(self, force=False):
        """把「念到第几个字」写盘。朗读中定时保存，退出时再存一次。

        读屏用户按 Esc 或 Alt+F4 退出时，内置语音库可能还在念；这时要把
        当前位置留下，下次打开按 Ctrl+P 就从那儿接着念，不再从头开始。
        """
        sp = self.speech
        key = self._speech_pos_key()
        if not key or not key.strip():
            return
        try:
            # pos_offset 现在就是「全书正文里读到第几个字」：朗读服务把
            # 本次任务文本（含切库提示语）的偏移统一换算成全书绝对坐标
            # 后，经 seg / pos 事件送过来，续读与读屏光标共用这一个数。
            off = int(getattr(sp, "pos_offset", 0) or 0)
            total = int(getattr(self, "_speech_src_len", 0) or 0)
            if off <= 0 or total <= 0:
                return
            data.save_speech_pos(key, min(off, total), total)
        except Exception:
            _log_exception("save_speech_pos")

    def _resume_speech_offset(self, body):
        """上次念到哪儿：返回全书正文里应当跳过的字数（0 = 从当前位置念）。

        正文长度和上次差太多（重新识别过、换了版本）就不硬套，宁可从头。
        body 必须是**全书正文**（不是从某页起的片段），否则绝对坐标会错。
        """
        key = self._speech_pos_key()
        if not key:
            return 0
        try:
            off, total = data.get_speech_pos(key)
        except Exception:
            return 0
        if off < 30 or total <= 0:
            return 0
        # 旧版本朗读只取开头 6000 字，存的 total 也是片段长度；那时从
        # 第一页念起，off 本身就是全书绝对偏移，可以直接沿用，别把用户
        # 上次听到的位置白白丢掉。
        old_fragment = (abs(total - SPEECH_POLISH_LIMIT) <= 20 and
                        len(body) > total + 200)
        if (not old_fragment and
                abs(len(body) - total) > max(200, int(total * 0.25))):
            return 0
        if off >= len(body) - 20:      # 上次已经念到结尾，这次从头
            return 0
        return min(off, max(0, len(body) - 20))

    def _speech_caret_for(self, body_off):
        """把「正文里第 N 个字」换算成控件里的字符位置（书名标题长度）。"""
        full = self._speech_text()
        body = self._skip_book_title(full)
        return max(0, len(full) - len(body)) + int(body_off)

    def _speech_pos_tick(self):
        """朗读中每两秒问一次「念到第几个字」，退出时才有准确位置。"""
        if not (self.speech.speaking and self._speech_is_body):
            return
        self._speech_pos_count += 1
        if self._speech_pos_count % 20 == 0:      # 定时器 100ms → 约 2 秒
            try:
                self.speech.query_pos()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4294")
            self._save_speech_pos()

    def _speech_switch_now(self, announce):
        """切换语音库/语速的统一入口。

        正在朗读正文时：一条 retune 指令把「提示 + 剩余正文」交给朗读进程，
        先用**新的**语音库/语速念这句提示（「云希。」「语速 30。」），紧接
        着从原来读到的地方继续念正文。提示与正文在同一个任务里排队，中间
        不会出现「先等提示念完、再重新朗读全文」的空档，也不会重念书名。
        没有在朗读时：用新语音库念一句短提示，让用户确认切换结果。
        """
        was_body = self.speech.speaking and self._speech_is_body
        if was_body:
            self.speech.retune(announce)
            self._announce_speech(announce)
        else:
            self._announce_speech(announce)
            # 短提示不是正文：这段朗读的进度不能去挪正文光标。
            self._speech_follow = False
            self.speech.speak(announce.rstrip("。"))
            self._speech_is_body = False
        self._queue_menu_refresh()

    def toggle_speech(self):
        # 自愈：朗读服务若已退出但 done 事件丢失，speaking 会卡在 True，
        # 按朗读键会永远只执行「停止」。按子进程实际存活状态校正一次。
        if self.speech.speaking and (self.speech.proc is None or
                                     self.speech.proc.poll() is not None):
            self.speech.speaking = False
            self._speech_is_body = False
        self._cancel_switch_timer()
        if self.speech.speaking:
            # 停之前先问一句「念到哪」，把位置留住——这是下次接着念的依据。
            # 应答回到主线程时 _apply_speech_seg 会把光标停在刚听到的地方。
            self._speech_follow_final = True
            try:
                self.speech.query_pos()
                self._save_speech_pos()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4384")
            self.speech.stop()
            self._speech_is_body = False
            self._announce_speech("朗读已停止。")
            self._build_menu()
            return
        full = self._speech_text()
        body = self._skip_book_title(full)
        if not body.strip():
            self._announce_speech("正文为空，没有可朗读的内容。")
            return
        # 起点优先级：读屏当前所在的页/行 > 上次没念完的续读位置 > 开头。
        # 用户翻到任意一页再按 Ctrl+P，内置语音库就从那一页念起，
        # 与读屏「从当前位置朗读」完全一致，不再固定从第一页开始。
        start = self._speech_start_from_view(full, body)
        resume_used = False
        if not start:
            start = self._resume_speech_offset(body)
            resume_used = bool(start)
        text = self._speech_body(start)
        if not text.strip():          # 起点已到书尾：退回开头，别让按键没反应
            start, resume_used = 0, False
            text = self._speech_body(0)
        if resume_used:
            # 续读时把插入点同步过去，读屏位置与朗读内容一致；
            # 从当前页开始时不动光标，避免破坏用户已有的选区。
            try:
                caret = self._speech_caret_for(start)
                rich_set_sel(self.hwnds[ID["rich"]], caret, caret)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4414")
            start_note = "从上次位置第 %d 字继续朗读，" % start
        elif start:
            start_note = "从当前位置第 %d 字开始朗读，" % start
        else:
            start_note = "开始朗读，"
        # 朗读起点告知朗读服务：它据此把每段进度换算成全书绝对偏移，
        # 主程序才能把插入点一步步跟着声音挪过去。
        self.speech.pos_offset = start
        self._speech_seg_off = start
        self._speech_seg_applied = -1
        self._speech_follow = True
        self._speech_follow_final = False
        # 先让客户端选定实际语音库（首次运行自动指向第一个），再取名称
        ok = self.speech.speak(text, abs_base=start)
        name = next((v.get("name") for v in self.speech.voices
                     if v.get("id") == self.speech.voice_id), "默认语音")
        if ok:
            self._speech_is_body = True
            self._speech_pos_count = 0
            self._announce_speech("%s语音库：%s，语速 %d。"
                                  % (start_note, name, self.speech.rate))
        else:
            self._announce_speech("朗读服务启动失败。")
        self._build_menu()

    def _current_voice(self):
        return next((v for v in self.speech.voices
                     if v.get("id") == self.speech.voice_id), None)

    def speech_rate(self, delta):
        old = int(self.speech.rate)
        r = old + delta * self.speech.RATE_STEP
        r = max(self.speech.RATE_MIN, min(self.speech.RATE_MAX, r))
        self.speech.rate = r
        self.settings["speech_rate"] = r
        data.save_settings(self.settings)
        # 正在朗读时：先用新语速念「语速 30。」，紧接正文；不重读标题。
        # 已经到顶/到底是常事（用户连按），这时不再重复报同一个数字，
        # 直接说「已经最快。」，一听就知道上限到了。
        if r == old:
            tip = "已经%s。" % ("最快" if delta > 0 else "最慢")
        elif r in (self.speech.RATE_MIN, self.speech.RATE_MAX):
            tip = "语速 %d，%s。" % (r, "最慢" if delta < 0 else "最快")
        else:
            tip = "语速 %d。" % r
        self._speech_switch_now(tip)

    def _switch_voice(self, v):
        """切换语音库：正在朗读时立即用新库从当前位置续读，不重读标题。"""
        # 兜底：万一切到一个没检测到争渡的条目，直接跳过，绝不停在没声音
        # 的语音库上（用户 2026-12-09 明确要求「经过争渡接口就直接跳过」）。
        if v.get("kind") == "zdsr" and not self.speech.zdsr_ok:
            self._announce_speech("未检测到争渡读屏，已跳过争渡语音库。")
            return
        self.speech.voice_id = v.get("id", "")
        self.settings["speech_voice"] = self.speech.voice_id
        data.save_settings(self.settings)
        name = v.get("name", "") or "语音库"
        # 列表里的名字已经是「慧慧」「微软晓晓（女声，通用）」这种中文名，
        # 念的时候去掉括号里的说明，避免「微软晓晓（女声，通用）」这样的
        # 长串拖慢确认；状态栏仍写全名，读屏需要细节时可查。
        short = name
        for sep in ("（", " (", " - "):
            i = short.find(sep)
            if i > 0:
                short = short[:i]
                break
        short = short.strip() or "语音库"
        if len(short) > 14:
            short = short[:14]
        # 正在朗读正文时：由**新语音库**先把名字念出来（「云希。」），紧接着
        # 从原来读到的地方继续念正文；未朗读时就用新库念一句作确认。
        # 以前是「停在旧声音上等新任务重建」，中间一段空白听起来像卡住。
        self._speech_switch_now("%s。" % short)

    def speech_voice(self, delta):
        voices = self.speech.voices_by_id()
        if not voices:
            self._announce_speech("未检测到语音库。")
            return
        idx = next((i for i, v in enumerate(voices)
                    if v.get("id") == self.speech.voice_id), 0)
        idx = (idx + delta) % len(voices)
        self._switch_voice(voices[idx])

    def speech_voice_pick(self, index):
        voices = self.speech.voices_by_id()
        if 0 <= index < len(voices):
            self._switch_voice(voices[index])

    def reload_voices(self):
        """重新扫描语音库（装/删语音包、改在线语音后使用，无需重启）。"""
        self._status("正在重新扫描语音库…")

        def work():
            try:
                voices = self.speech.refresh_voices()
            except Exception:
                voices = []
            self._speech_notice = "语音库已刷新，共 %d 个。" % len(voices)
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_SPEECH_NOTICE, 0, 0)
                win32gui.PostMessage(self.hwnd, win32con.WM_APP + 1, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4519")

        threading.Thread(target=work, daemon=True).start()

    def show_voice_test(self):
        """语音库试听：把争渡读屏、微软在线、系统语音库摆在同一原生窗口实测。"""
        dlg = ui.VoiceTestDialog(self)
        dlg.run()
        self._refresh_menus()
