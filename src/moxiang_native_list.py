# -*- coding: utf-8 -*-
"""转换窗口「任务列表拖拽计时与选中播报」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 18 个方法按 3 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 32 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
import moxiang_task_status as task_status

_NEED = ('EVENT_OBJECT_NAMECHANGE', 'EVENT_OBJECT_VALUECHANGE', 'GWLP_WNDPROC', 'ID', 'LB_ADDSTRING', 'LB_GETCOUNT', 'LB_GETCURSEL', 'LB_GETSEL', 'LB_GETSELCOUNT', 'LB_GETSELITEMS', 'LB_GETTEXT', 'LB_GETTEXTLEN', 'LB_ITEMFROMPOINT', 'LB_RESETCONTENT', 'LB_SETCARETINDEX', 'LB_SETSEL', 'WM_LBUTTONDOWN', 'WM_LBUTTONUP', 'WM_MOUSEMOVE', 'WNDPROCTYPE', '_diag', 'a11y', 'core', 'ctypes', 'merge', 'notify_a11y', 'set_text', 'time', 'traceback', 'u32', 'win32api', 'win32gui')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（任务列表拖拽计时与选中播报 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeListMixin:
    """被搬移的 18 个方法（self 仍为 NativeApp 实例）。"""


    def _subclass_queue(self, hwnd):
        """接管列表的鼠标消息，实现拖拽排序（按钮上移下移仍是主路径）。"""
        self._lb_oldproc = 0
        self._drag_from = None
        self._drag_to = None
        self._drag_active = False
        self._drag_down = False
        self._drag_x0 = self._drag_y0 = 0
        self._lb_proc = WNDPROCTYPE(self._lb_proc_impl)
        try:
            old = u32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC,
                                        ctypes.cast(self._lb_proc, ctypes.c_void_p))
            self._lb_oldproc = int(old or 0)
        except Exception:
            self._lb_oldproc = 0
        if not self._lb_oldproc:
            # 极端情况下取不到原过程就直接放弃拖拽，按钮上移下移仍可用
            self._lb_proc = None

    def _item_from_point(self, lp):
        """把客户区坐标换算成列表项序号；落在空白处取最后一项。"""
        h = self.hwnds.get(ID["queue"])
        if not h:
            return -1
        n = int(win32gui.SendMessage(h, LB_GETCOUNT, 0, 0))
        if n <= 0:
            return -1
        res = int(u32.SendMessageW(h, LB_ITEMFROMPOINT, 0, lp))
        idx, outside = res & 0xFFFF, (res >> 16) & 0xFFFF
        if outside or idx >= n:
            return n - 1
        return idx

    def _lb_proc_impl(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_LBUTTONDOWN:
                self._drag_x0, self._drag_y0 = self._pt_from_lparam(lp)
                self._drag_down = True
                self._drag_from = self._item_from_point(lp)
                self._drag_to = self._drag_from
                self._drag_active = False
            elif msg == WM_MOUSEMOVE:
                if (self._drag_from is not None
                        and (self._drag_down
                             or (win32api.GetKeyState(0x01) & 0x8000))):
                    x, y = self._pt_from_lparam(lp)
                    if not self._drag_active:
                        # 真正移动一段距离才进入拖拽，普通单击不受影响
                        if abs(x - self._drag_x0) + abs(y - self._drag_y0) < 8:
                            return u32.CallWindowProcW(self._lb_oldproc, hwnd,
                                                       msg, wp, lp)
                        self._drag_active = True
                    tgt = self._item_from_point(lp)
                    if tgt >= 0 and tgt != self._drag_to:
                        self._drag_to = tgt
                        set_text(self.hwnds[ID["status"]],
                                 "正在拖动：第 %d 项 → 第 %d 项的位置，松开鼠标即生效。"
                                 % (self._drag_from + 1, tgt + 1))
                    # 吞掉移动消息，避免原生列表跟着做框选，读屏被刷屏
                    return 0
            elif msg == WM_LBUTTONUP:
                if self._drag_active and self._drag_from is not None:
                    f = self._drag_from
                    tgt = self._item_from_point(lp)
                    self._drag_active = False
                    self._drag_down = False
                    self._drag_from = None
                    self._move_one(f, tgt)
                    return 0
                self._drag_from = None
                self._drag_active = False
                self._drag_down = False
        except Exception:
            self._crash_log("[drag] " + traceback.format_exc())
        if self._lb_oldproc:
            return u32.CallWindowProcW(self._lb_oldproc, hwnd, msg, wp, lp)
        return 0

    def _move_one(self, from_idx, to_idx):
        """拖拽落点：把 from_idx 移到 to_idx 处并同步序号。"""
        if from_idx < 0 or to_idx < 0 or from_idx == to_idx:
            self._refresh_status_idle()
            return
        if self.manager.move(from_idx, to_idx):
            self.refresh_list()
            self._select_only(to_idx)
            text = ("已把第 %d 项拖到第 %d 位，共 %d 个。"
                    % (from_idx + 1, to_idx + 1, self.manager.count()))
            self.set_status(text, announce=True)
            self.log_msg("[顺序] " + text)
        else:
            self.set_status("顺序无法调整：正在执行或位置未变。",
                            announce=True)

    def _restore_drag_display(self):
        """拖拽结束后把状态栏恢复成队列概况，别停在一句拖拽提示上。"""
        try:
            self._refresh_status_idle()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2716")

    def _refresh_status_idle(self):
        n = self.manager.count()
        if self.executor.running:
            return
        self.set_status("共 %d 个文件。输出方式：%s。" % (
            n, "合并为一个文件" if self._merge_checked() else "逐个文件转换"))

    def _begin_timing(self):
        """队列开跑：重置整队与当前任务的计时基准。"""
        now = time.time()
        self._run_started_at = now
        self._task_started_at = now
        self._last_ratio = 0.0
        self._last_elapsed = None
        self._last_remaining = None
        self._last_timing_text = ""
        self._last_timing_at = 0.0
        self._last_tray_publish_at = 0.0
        # 3.6.20：一批任务开始，状态中心（纯内存）重置整批计时与完成清单；
        # 界面、系统托盘与浏览器接口之后读的都是这一份数据。
        total = self.manager.count()
        task_status.mark_batch_start(total)
        try:
            self._set_batch_detail(
                "整批共 %d 个项目｜已完成 0｜整批已用 0 秒｜预计总时长 估算中"
                % total)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_list.py:_begin_timing")

    def _queue_counts(self):
        st = self.manager.stats()
        done = (st.get("done", 0) + st.get("failed", 0)
                + st.get("skipped", 0) + st.get("cancelled", 0))
        left = st.get("pending", 0) + st.get("encrypted", 0)
        return done, left

    def _task_timing(self, ratio, stats):
        """当前任务的 (已用秒, 预计总时长秒, 剩余秒)。

        stats 由转换函数给出，最准；TXT 直转等没有 stats 的路径按
        「已用 ÷ 进度」线性估算。进度太小时返回 None，避免刚开始就
        显示一个夸张的天文数字。
        """
        if stats and stats.get("elapsed") is not None:
            el = float(stats["elapsed"])
            tot = stats.get("total")
            rem = stats.get("remaining")
            return (el, float(tot) if tot is not None else None,
                    float(rem) if rem is not None else None)
        start = self._task_started_at or 0.0
        if not start:
            return (None, None, None)
        el = max(0.0, time.time() - start)
        if ratio > 0.05:
            tot = el / ratio
            return (el, tot, max(0.0, tot - el))
        return (el, None, None)

    def _set_detail(self, text):
        """更新「任务详情」并让 MSAA/UIA 的 AccName 同步成这段文字。

        只改窗口文字是不够的：这个控件注册过固定 AccName「任务详情」，
        读屏对象浏览读到的会一直是那四个字，看不到时长。这里把 AccName
        一起改成最新内容，争渡小键盘 4/6、NVDA 对象浏览、宝益控件浏览
        都能读到「总时长 / 已用 / 剩余」的实时值。
        """
        h = self.hwnds[ID["detail"]]
        set_text(h, text)
        try:
            a11y.annotate(h, name=text,
                          help_text="任务详情：总页数、总时长、已用时间与剩余时间。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2780")
        if win32gui.GetFocus() != h:
            # 3.6.26：焦点停在「任务详情」上时不逐秒发名称变化事件，防止读屏刷屏。
            notify_a11y(h, EVENT_OBJECT_NAMECHANGE)

    def _set_batch_detail(self, text):
        """更新「整批进度」只读文本并同步 AccName，读屏对象浏览可读到。"""
        h = self.hwnds[ID["batch"]]
        set_text(h, text)
        try:
            a11y.annotate(h, name=text,
                          help_text="整批进度：共几个项目、已完成几个、整批已用时间、预计总时长与剩余时间。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_list.py:_set_batch_detail")
        if win32gui.GetFocus() != h:
            # 3.6.26：焦点停在「整批进度」上时不逐秒发名称变化事件。
            notify_a11y(h, EVENT_OBJECT_NAMECHANGE)

    def _refresh_timing(self, ratio=None, stats=None):
        """刷新「总时长｜已用｜剩余」，任务页与托盘共用同一份结果。

        150ms 轮询也会调这里：Calibre 的百分比回调可能几秒才来一次，
        不轮询的话时间会停住，用户会以为卡死。文本最多每秒更新一次，
        读屏对象浏览随时能读到新值，又不会被逐帧刷新刷屏。
        3.6.20 起同时刷新「整批进度」文本与状态中心的整批计时，
        界面、系统托盘、浏览器接口读的是同一份数据。
        """
        if not self.executor.running:
            return
        if ratio is None:
            ratio = self._last_ratio
        self._last_ratio = max(0.0, min(1.0, float(ratio or 0)))
        el, tot, rem = self._task_timing(self._last_ratio, stats)
        self._last_elapsed, self._last_remaining = el, rem
        if el is None:
            return
        pages = (stats or {}).get("pages_total") or "--"
        if tot is not None:
            text = "总计 %s 页｜总时长 %s｜已用 %s｜剩余 %s" % (
                pages, core.fmt_duration(tot), core.fmt_duration(el),
                core.fmt_duration(rem))
        else:
            text = "总计 %s 页｜已用 %s｜剩余 --:--" % (
                pages, core.fmt_duration(el))
        stage = str(getattr(self, "_progress_msg", "") or "")
        if stage:
            text = stage + "｜" + text
        now = time.monotonic()
        # ---- 整批计时：已完成项目数 + 当前文件进度 => 预计总时长 ----
        try:
            done_b, _left = self._queue_counts()
        except Exception:
            done_b = 0
        snap = task_status.snapshot()
        total_b = int(snap["batch"].get("total") or self.manager.count() or 0)
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        est = rem_b = None
        if total_b > 0 and run_el > 0:
            prog = (done_b + min(1.0, self._last_ratio)) / total_b
            if prog > 0.05:
                est = run_el / prog
                rem_b = max(0.0, est - run_el)
        task_status.publish(
            batch={"total": total_b, "done": done_b, "elapsed": run_el,
                   "estimate_total": est, "remaining": rem_b},
            task={"pages": str(pages), "total_time": tot, "elapsed": el,
                  "remaining": rem, "stage": stage})
        if (text != self._last_timing_text
                and now - self._last_timing_at >= 0.9):
            self._last_timing_text = text
            self._last_timing_at = now
            self._set_detail(text)
            # 整批项目数与总时间：界面新增的独立只读文本，单文件信息不变。
            btext = "整批共 %d 个项目｜已完成 %d｜整批已用 %s" % (
                total_b, done_b, core.fmt_duration(run_el))
            btext += ("｜预计总时长 %s｜整批剩余约 %s"
                      % (core.fmt_duration(est), core.fmt_duration(rem_b))
                      if est is not None else "｜预计总时长 估算中")
            try:
                self._set_batch_detail(btext)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_native_list.py:_refresh_timing.batch")
            # 托盘提示与菜单状态行同步刷新整批时间，网页接口读到同一份文案。
            try:
                if now - getattr(self, "_last_tray_publish_at", 0.0) >= 0.9:
                    self._last_tray_publish_at = now
                    self._tray_update(int(round(self._last_ratio * 100)), stage)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_native_list.py:_refresh_timing.tray")

    def _select_only(self, idx):
        h = self.hwnds[ID["queue"]]
        n = int(win32gui.SendMessage(h, LB_GETCOUNT, 0, 0))
        win32gui.SendMessage(h, LB_SETSEL, 0, -1)
        if 0 <= idx < n:
            win32gui.SendMessage(h, LB_SETSEL, 1, idx)
            win32gui.SendMessage(h, LB_SETCARETINDEX, idx, 0)

    def _announce_order(self, idx, text):
        self.set_status(text + "共 %d 个。" % self.manager.count(),
                        announce=True)
        self.log_msg("[顺序] " + text)

    def move_selected(self, delta):
        """上移 / 下移按钮：多选时整块移动，序号随之更新。"""
        idxs = self._selected_indices()
        if not idxs:
            self.set_status("未选择任务。", announce=True)
            return
        new = self.manager.move_many(idxs, delta)
        if new == idxs:
            self.set_status("已经到%s，无法继续移动。" % ("最前" if delta < 0 else "最后"),
                            announce=True)
            return
        self.refresh_list()
        h = self.hwnds[ID["queue"]]
        win32gui.SendMessage(h, LB_SETSEL, 0, -1)
        for i in new:
            win32gui.SendMessage(h, LB_SETSEL, 1, i)
        word = "上移" if delta < 0 else "下移"
        self._announce_order(new[0], "已%s %d 项，现在位于第 %d 到第 %d 位。"
                             % (word, len(new), new[0] + 1, new[-1] + 1)
                             if len(new) > 1 else
                             "已%s，现为第 %d 位。" % (word, new[0] + 1))

    def refresh_list(self):
        h = self.hwnds[ID["queue"]]
        win32gui.SendMessage(h, LB_RESETCONTENT, 0, 0)
        merge_mode = self._merge_checked()
        for i, t in enumerate(self.manager.snapshot()):
            note = ""
            # 合并只接受 TXT 与图片：其他格式在行内直接标注，用户不用试了才知道
            if merge_mode and not merge.is_mergeable(t.source):
                note = "  （不参与合并）"
            win32gui.SendMessage(h, LB_ADDSTRING, 0, t.label(i + 1, note))
        # 只发一次事件：以前同时发 VALUECHANGE 与 NAMECHANGE，读屏会
        # 把刷新后的列表重复朗读两遍。
        notify_a11y(h, EVENT_OBJECT_VALUECHANGE)
        # 列表空/非空是读屏用户必须能感知的状态：把「空」写进列表控件名称，
        # Tab 到列表或对象浏览时读屏会念出「任务列表为空」，相当于资源管理器
        # 空文件夹的提示。仅在状态翻转时改，避免每次刷新都重复朗读。
        empty = self.manager.count() == 0
        if self._queue_empty is not empty:
            self._queue_empty = empty
            self.set_acc(ID["queue"],
                         name="任务列表为空" if empty else "任务列表")
            notify_a11y(h, EVENT_OBJECT_NAMECHANGE)
        self._auto_fill_merge_name()

    def _selected_indices(self):
        h = self.hwnds[ID["queue"]]
        n = win32gui.SendMessage(h, LB_GETSELCOUNT, 0, 0)
        if n <= 0:
            return []
        arr = (ctypes.c_int * n)()
        got = u32.SendMessageW(h, LB_GETSELITEMS, n,
                               ctypes.cast(arr, ctypes.c_void_p).value)
        return [arr[i] for i in range(min(got, n))]

    def select_all(self):
        win32gui.SendMessage(self.hwnds[ID["queue"]], LB_SETSEL, 1, -1)
        self.set_status("已全选 %d 项任务。" % self.manager.count(), announce=True)

    def _announce_selected(self):
        # 程序自己挪光标（删除后落到下一项）时不念「已选中」，
        # 否则读屏会先念一遍条目、再念删除结果，两句话抢着说。
        if getattr(self, "_quiet_sel", False):
            return
        h = self.hwnds[ID["queue"]]
        sel = win32gui.SendMessage(h, LB_GETCURSEL, 0, 0)
        if sel < 0:
            return
        # 只报「当前光标这项」的状态，不报其它选中项：
        #   按住 Shift 连选时，系统会把连选经过的每项都标成选中，
        #   于是光标每挪一项就念一次「已选中」——006.txt 已选中、007.txt 已选中……
        #   松开 Shift 后，光标挪到未选中的项时 LB_GETSEL 返回假，直接安静，
        #   不念「未选择」，用户听得到自己选到了哪、又退出了选区。
        n = win32gui.SendMessage(h, LB_GETTEXTLEN, sel, 0)
        buf = ctypes.create_unicode_buffer(n + 1)
        win32gui.SendMessage(h, LB_GETTEXT, sel, buf)
        name = buf.value
        selcount = win32gui.SendMessage(h, LB_GETSELCOUNT, 0, 0)
        if not win32gui.SendMessage(h, LB_GETSEL, sel, 0):
            # 光标这项不在选区里：不提示，交给读屏按普通列表项朗读
            return
        set_text(self.hwnds[ID["status"]],
                 "已选中：%s。共 %d 项" % (name, selcount))
        # 念「文件名 已选中」，不再把其它选中项逐个念一遍（太长、冗余）
        if selcount > 1:
            self.announce("%s 已选中。共选中 %d 项。" % (name, selcount))
        else:
            self.announce("%s 已选中。" % name)
