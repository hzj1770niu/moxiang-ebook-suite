# -*- coding: utf-8 -*-
"""转换窗口「任务队列消息与完成处理」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 9 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 14 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
import moxiang_task_status as task_status

_NEED = ('ConflictDialog', 'EVENT_OBJECT_NAMECHANGE', 'ID', 'Path', '_diag', 'a11y', 'core', 'get_text', 'merge', 'notify_a11y', 'set_text', 'speech', 'time', 'u32')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeQueueMixin:
    """被搬移的 9 个方法（self 仍为 NativeApp 实例）。"""


    def _handle_msg(self, kind, p):
        if kind == "log":
            self.log_msg(p["text"])
        elif kind == "state":
            self.set_status(p["text"], announce=True)
        elif kind == "conflict":
            self._handle_conflict(p)
        elif kind == "task_begin":
            t, idx = p["task"], p["index"]
            name = Path(t.source).name
            # 托盘状态行：隐藏窗口时也能在通知区域随时看到当前书名与队列进度
            self._tray_name = name
            self._tray_idx = idx + 1
            self._tray_total = max(1, self.manager.count())
            # 每条任务重新起算：已用从 00:00 开始，剩余按本条进度估算
            self._task_started_at = time.time()
            self._last_ratio = 0.0
            self._last_timing_text = ""
            self._refresh_timing(0.0, None)
            self._tray_update(0, "开始处理")
            self._progress_msg = ""
            # 每条任务都从 0% 重新走一遍，读屏能听出「这本开始了」。
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
            set_text(self.hwnds[ID["pct"]], "0%")
            self.set_status("正在处理任务 %d：%s" % (idx + 1, name), announce=True)
            self.log_msg("[开始] 任务 %d：%s ｜ %s" %
                         (idx + 1, name, t.fmt.upper()))
            self.refresh_list()
            self._sync_controls()
        elif kind == "progress":
            ratio = max(0.0, min(1.0, float(p.get("ratio") or 0)))
            pr = int(ratio * 100)
            st = p.get("stats") or {}
            self._progress_msg = str(p.get("msg") or "")
            self._refresh_timing(ratio, st)
            self._tray_update(pr, str(p.get("msg") or ""))
            merging = bool(self._merge_running)
            step = pr // 20
            milestone = merging and step > getattr(self, "_merge_step", -1)
            if merging and not milestone:
                # 合并时多数进度只更新画面，不发无障碍事件：
                # 否则读屏会每几秒念一次百分比，几千个文件一路念下来很吵。
                u32.SendMessageW(self.hwnds[ID["progress"]], 0x0402, pr, 0)
            else:
                # 标准进度条事件：读屏据此播报百分比或发出随进度升高的提示音。
                a11y.set_progress(self.hwnds[ID["progress"]], pr)
            set_text(self.hwnds[ID["pct"]], "%d%%" % pr)
            now = time.monotonic()
            if merging:
                if milestone:
                    self._merge_step = step
                    self._last_progress_say = now
                    if 0 < step < 5:
                        self.uia_notify("正在合并，已完成 %d%%" % (step * 20))
                return
            # 百分比文本变化也发标准事件；与播报同频节流，避免逐帧刷屏。
            if now - self._last_progress_say > 4.0:
                notify_a11y(self.hwnds[ID["pct"]], EVENT_OBJECT_NAMECHANGE)
            # 任务详情（总时长/已用/剩余）由 _refresh_timing 统一刷新，
            # 这里不再重复写一遍，避免同一秒内两次 set_text 触发读屏。
            msg = str(p.get("msg") or "")
            # 文本换了（例如「正在读取第 3/8 个文件」）就尽快报一次，
            # 同一句话持续刷新时仍按 4 秒节流，避免逐帧刷屏。
            gap = 1.6 if (msg and msg != self._last_progress_msg) else 4.0
            self._last_progress_msg = msg
            if now - self._last_progress_say > gap:
                self._last_progress_say = now
                self.uia_notify("进度 %d%%。%s" % (pr, msg))
        elif kind == "task_done":
            self._handle_task_done(p)
        elif kind == "merge_begin":
            total = p.get("total", 0)
            title = p.get("title") or ""
            self._merge_step = -1
            # 用界面侧标志而不是 executor.merge_job 判断：合并很快时进度事件
            # 会在 merge_job 清空后才被处理，误判成逐个模式而逐文件朗读。
            self._merge_running = True
            self.refresh_list()
            self._sync_controls()
            self.set_status("开始合并：%d 个文件合成《%s》。" % (total, title),
                            announce=True)
            self.log_msg("[合并] 开始，共 %d 个文件，书名《%s》" % (total, title))
        elif kind == "merge_done":
            self._handle_merge_done(p)
        elif kind == "queue_done":
            self._handle_queue_done(p)

    def _handle_conflict(self, p):
        self._busy_dialog = True
        try:
            res = ConflictDialog(self, p["task"], p["targets"]).run()
            if res:
                p["box"].update(res)
            else:
                # 取消仅跳过本条，不能替用户决定整批冲突的处理方式。
                p["box"].update({"decision": "skip", "apply_all": False})
        finally:
            p["event"].set()
            self._busy_dialog = False
        self.log_msg("[冲突] 已选择处理方式：" +
                     {"skip": "跳过", "overwrite": "覆盖",
                      "rename": "重命名"}.get(p["box"].get("decision"), "跳过"))

    def _handle_task_done(self, p):
        t, idx = p["task"], p["index"]
        nxt, nxt_idx = p.get("next_task"), p.get("next_index", -1)
        self.refresh_list()
        # 当前任务跑满：读屏读到 100%，紧接着播报本任务结果。
        a11y.set_progress(self.hwnds[ID["progress"]], 100)
        set_text(self.hwnds[ID["pct"]], "100%")
        text = speech.compose_task_speech(idx, t, self.manager.count(),
                                          self._last_done_desc, nxt, nxt_idx)
        self._last_done_desc = text
        # 状态栏只更新精简文字，不再发无障碍事件：逐文件反馈统一由
        # _notify_task 走无障碍通知通道，避免同一句话被读屏念两遍。
        set_text(self.hwnds[ID["status"]], text)
        self.log_msg("[结果] " + text)
        # 逐文件不弹 Windows 系统通知，只走无障碍通知通道；
        # 整批结束由 _handle_queue_done 发一条汇总系统通知。
        self._notify_task(t, idx, text)
        el = (time.time() - self._task_started_at) if self._task_started_at else 0.0
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        self._set_detail("本任务用时 %s｜整队已用 %s" % (
            core.fmt_duration(el), core.fmt_duration(run_el)))
        self._last_elapsed = None
        self._last_remaining = None
        # 3.6.20：记录「已完成某文件」，网页「查看」入口与托盘同源。
        # 3.6.21：同时记录电脑端输出文件，网页点「已完成任务」可打包 ZIP 下载。
        task_status.mark_file_done(Path(t.source).name, speech.result_text(t),
                                  idx, self.manager.count(),
                                  out_path=(getattr(t, "output", "") or ""),
                                  source=(t.source or ""))
        self._tray_update(100, "任务 %d 完成：%s" % (idx + 1, speech.result_text(t)))
        self._sync_controls()

    def _notify_task(self, t, idx, text=None):
        """逐文件完成：只走无障碍通知通道，不弹 Windows 系统通知。

        批量转换几十上百个文件时，逐条弹窗与语音会严重干扰；这里通过
        announce(builtin=False) 优先 NVDA 控制器、再由 UIA 通知事件兜底，
        有读屏时读屏能逐个听到精简结果，没有读屏时不发声、不弹窗。
        合并模式的逐文件回调直接跳过，统一在 merge_done 通知。
        3.6.20：文案明确带「已完成」+ 文件名，并修复主类转发缺 text 形参
        导致本函数从未被成功调用、读屏听不到逐文件完成提示的问题。
        """
        if self._merge_running:
            return
        if not text:
            text = speech.compose_task_speech(idx, t, self.manager.count())
        if not text.startswith("已完成"):
            text = "已完成" + text
        try:
            self.announce(text, builtin=False)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4857")

    def _handle_merge_done(self, p):
        """合并结束：播报输出路径、章节数、封面情况与失败文件。"""
        self._merge_running = False
        res = p.get("result")
        ok = bool(p.get("ok"))
        err = p.get("error") or ""
        stopped = bool(p.get("stopped"))
        a11y.set_progress(self.hwnds[ID["progress"]], 100)
        set_text(self.hwnds[ID["pct"]], "100%")
        if ok and res is not None:
            text = merge.report_text(res)
            text += "按 Ctrl+Shift+O 或点「打开文件夹」可打开保存位置。"
            self.speech.say(text)
            self.set_status(text)
            self.announce(text, builtin=False)
            self.log_msg("[合并结果] " + text)
            # 3.6.21：合并输出也记入已完成文件，网页上同样可以点开打包下载。
            try:
                if getattr(res, "output", ""):
                    task_status.mark_file_done(
                        Path(res.output).name, "成功", 0, 1,
                        out_path=res.output)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_native_queue.py:merge_done")
            for name, why in (res.failed or []):
                self.log_msg("[跳过] %s：%s" % (name, why))
            for w in (res.warnings or [])[:8]:
                self.log_msg("[提示] " + w)
            book = get_text(self.hwnds[ID["title"]]).strip() or merge.DEFAULT_TITLE
            body = "《%s》共 %d 章 → %s" % (
                book, res.chapters,
                Path(res.output).name if res.output else "已输出")
            if res.failed:
                body += "；跳过 %d 个文件" % len(res.failed)
            self._toast("合并完成", body)
        elif stopped:
            text = "合并已停止，未生成输出文件。"
            self.speech.say(text)
            self.set_status(text, announce=True)
            self.log_msg("[合并] " + text)
            self._toast("合并已停止", "未生成输出文件")
        else:
            text = "合并失败：%s" % (err or "未知原因")
            self.speech.say(text)
            self.set_status(text, announce=True)
            self.log_msg("[合并失败] " + text)
            self._toast("合并失败", text)
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        out_name = (Path(res.output).name if (ok and res is not None and res.output)
                    else "未生成")
        self._set_detail("合并总用时 %s｜输出：%s" % (
            core.fmt_duration(run_el), out_name))
        self.refresh_list()
        self._sync_controls()

    def _toggle_shutdown_after(self):
        """托盘右键「转换完成后关机」：切换勾选并朗读，队列结束后真正执行。

        倒计时已发起时菜单文案变成「取消自动关机」，此时点击走取消分支。
        """
        if self.tray.shutdown_pending:
            self._cancel_shutdown()
            return
        on = not self.tray.shutdown_after
        self.tray.set_shutdown_after(on)
        state = "已开启" if on else "已关闭"
        msg = "转换完成后关机%s。" % state
        self.set_status(msg, announce=True)
        self.log_msg("[托盘] " + msg)
        if on:
            self.tray.balloon("全部转换任务结束后将自动关机。"
                              "可在通知区域右键再次点击该项取消。",
                              title=core.SUITE_NAME)

    def _shutdown_after_done(self):
        """队列全部结束后：若勾选了「转换完成后关机」，给 60 秒缓冲再关机。

        缓冲期内任何时刻都能在系统托盘右键再次点该项立即取消，避免
        用户误勾或还要看一眼输出目录就被关机。用 shutdown.exe /s /t 60，
        取消走 shutdown.exe /a（两条命令都不弹控制台）。
        """
        if not self.tray.shutdown_after:
            return
        # 一次性：避免队列里后续消息重复触发关机；转入可取消的倒计时状态
        self.tray.set_shutdown_after(False)
        self.tray.set_shutdown_pending(True)
        self.tray.set_tip("墨香电子书｜转换完成，60 秒后自动关机",
                          "转换完成，60 秒后自动关机；托盘右键可取消")
        task_status.publish(tip="墨香电子书｜转换完成，60 秒后自动关机",
                            status_line="转换完成，60 秒后自动关机；托盘右键可取消")
        msg = "全部转换结束，将在 60 秒后自动关机。要取消，请在通知区域右键点击「转换完成后关机」。"
        self.set_status(msg, announce=True)
        self.log_msg("[关机] " + msg)
        self.tray.balloon(msg, title=core.SUITE_NAME)
        try:
            import subprocess
            subprocess.Popen(
                ["shutdown.exe", "/s", "/t", "60",
                 "/c", "墨香电子书：转换已完成，60 秒后关机"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000)
        except Exception as e:
            self.log_msg("[关机] 发起关机失败：%s" % e)

    def _cancel_shutdown(self):
        """取消已排定的自动关机（托盘项在倒计时期间点击）。"""
        try:
            import subprocess
            subprocess.Popen(
                ["shutdown.exe", "/a"], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=0x08000000)
            msg = "已取消自动关机。"
        except Exception as e:
            msg = "取消关机失败：%s" % e
        self.tray.set_shutdown_pending(False)
        self.set_status(msg, announce=True)
        self.log_msg("[关机] " + msg)
        self._tray_idle("已取消自动关机")

    def _handle_queue_done(self, p):
        if p.get("merge"):
            self._merge_running = False
            # 合并的结束报告已在 merge_done 里播完，这里只收尾控件状态，
            # 不再重复朗读一遍「成功 1 个任务」。
            self.refresh_list()
            self._sync_controls()
            # TXT 合并也算一批转换任务：网页上同样留下可查看的完成信息。
            task_status.mark_batch_done(
                0 if p.get("stopped") else 1, 0, "",
                (time.time() - self._run_started_at) if self._run_started_at else 0.0,
                stopped=bool(p.get("stopped")), note="合并转换")
            # TXT 合并也算一批转换任务：同样尊重「转换完成后关机」勾选。
            self._shutdown_after_done()
            return
        self.refresh_list()
        self._sync_controls()
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 100)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4983")
        set_text(self.hwnds[ID["pct"]], "100%")
        # 整批结束才发一条系统通知；文案精简为成功/失败数量，
        # 详细失败原因留在任务列表与转换日志里。
        stopped = bool(p.get("stopped"))
        msg = speech.compose_summary_speech(p["success"], p["failed"],
                                            p.get("out_dir", ""), stopped=stopped)
        self._toast("队列已停止" if stopped else "转换完成",
                    "成功 %d，失败 %d" % (p["success"], p["failed"]))
        speech_msg = speech.compose_summary_speech(
            p["success"], p["failed"], p.get("out_dir", ""),
            stopped=stopped, with_hint=p["success"] > 0)
        # announce=True 已覆盖 NVDA → 内置语音 → UIA 兜底，只走一条通道，
        # 不再另调 speech.say，避免同一句汇总播报两遍。
        self.set_status(speech_msg, announce=True)
        self.log_msg("[汇总] " + speech_msg)
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        self._set_detail("本次共 %d 个文件｜总用时 %s｜成功 %d｜失败 %d" % (
            self.manager.count(), core.fmt_duration(run_el),
            p["success"], p["failed"]))
        self._tray_idle("队列结束：成功 %d，失败 %d" %
                        (p["success"], p["failed"]))
        # 3.6.20：整批完成摘要 + 已完成文件清单写进状态中心（纯内存），
        # 浏览器上有「查看/显示」入口；重启应用后自然消失。
        task_status.mark_batch_done(
            p["success"], p["failed"], p.get("out_dir", ""), run_el,
            stopped=stopped, note="批量转换")
        # 隐藏状态下任务全部结束，用托盘气泡告知（读屏也会朗读）。
        if self.tray.hidden:
            self.tray.balloon(msg, title=core.SUITE_NAME)
        # 用户勾选了「转换完成后关机」：播报完结果后给 60 秒缓冲再关机。
        # 放在最后，确保成功/失败汇总先读给用户听。
        self._shutdown_after_done()
