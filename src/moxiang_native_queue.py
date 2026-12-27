# -*- coding: utf-8 -*-
"""转换窗口「任务队列消息与完成处理」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 9 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 14 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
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
        cur = "任务 %d 处理结果：%s，文件：%s" % (
            idx + 1, speech.result_text(t), Path(t.source).name)
        text = speech.compose_task_speech(idx, t, self.manager.count(),
                                          self._last_done_desc, nxt, nxt_idx)
        self._last_done_desc = cur
        self.speech.say(text)
        state = ("任务 %d 处理完毕：%s，结果：%s。输出位置：%s。" %
                 (idx + 1, Path(t.source).name, speech.result_text(t),
                  t.output or "无"))
        # 有读屏时内置播报已静音，把完整三步信息交给读屏，保证读屏用户听到
        # 的内容与内置播报一致，且不会两个声音重叠。
        self.set_status(state)
        self.announce(text, builtin=False)
        self.log_msg("[结果] " + state)
        # 每一条任务结束（成功、失败、跳过、取消、需要密码）都发系统通知；
        # 中途完成的每一条单独通知，不必等到整条队列结束。
        self._notify_task(t, idx)
        el = (time.time() - self._task_started_at) if self._task_started_at else 0.0
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        self._set_detail("本任务用时 %s｜整队已用 %s" % (
            core.fmt_duration(el), core.fmt_duration(run_el)))
        self._last_elapsed = None
        self._last_remaining = None
        self._tray_update(100, "任务 %d 完成：%s" % (idx + 1, speech.result_text(t)))
        self._sync_controls()

    def _notify_task(self, t, idx):
        # 合并模式可能一次吞掉上千个文件，逐文件弹通知会刷屏、拖慢合并；
        # 合并只在 merge_done 里统一通知一次，这里直接跳过。
        if self._merge_running:
            return
        name = Path(t.source).name
        total = self.manager.count()
        head = "第 %d/%d 个" % (idx + 1, total)
        status = t.status
        if status == "done":
            title = "转换完成"
            body = "%s %s → %s" % (head, name,
                                   Path(t.output).name if t.output else "已输出")
        elif status == "skipped":
            title = "已跳过"
            body = "%s %s：输出文件已存在，按跳过处理" % (head, name)
        elif status == "cancelled":
            title = "转换已取消"
            body = "%s %s 已取消" % (head, name)
        else:
            title = "转换失败"
            body = "%s %s：%s" % (head, name, t.error or "未知原因")
        self._toast(title, body)
        # 有读屏时系统通知已会被朗读，这里再发一次无障碍通知会读两遍；
        # 没有读屏时补一条通知事件，保证「系统通知 + 无障碍播报」两条通道。
        if not self.speech.external_reader:
            try:
                self.uia_notify("%s：%s" % (title, body), msaa=False)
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
        self.tray.set_tip("电子书阅读器｜转换完成，60 秒后自动关机",
                          "转换完成，60 秒后自动关机；托盘右键可取消")
        msg = "全部转换结束，将在 60 秒后自动关机。要取消，请在通知区域右键点击「转换完成后关机」。"
        self.set_status(msg, announce=True)
        self.log_msg("[关机] " + msg)
        self.tray.balloon(msg, title=core.SUITE_NAME)
        try:
            import subprocess
            subprocess.Popen(
                ["shutdown.exe", "/s", "/t", "60",
                 "/c", "电子书阅读器：转换已完成，60 秒后关机"],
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
        msg = speech.compose_summary_speech(p["success"], p["failed"], p["out_dir"])
        if self.manager.count() > 1:
            self._toast("全部任务结束" if not p.get("stopped") else "队列已停止", msg)
        if p.get("stopped"):
            msg = "队列已停止。" + msg
        if p["success"] > 0:
            # 告诉用户去哪儿拿文件：新加的「打开文件夹」入口
            msg += "按 Ctrl+Shift+O 或点「打开文件夹」可打开保存位置。"
        self.speech.say(msg)
        self.set_status(msg, announce=True)
        self.log_msg("[汇总] " + msg)
        run_el = (time.time() - self._run_started_at) if self._run_started_at else 0.0
        self._set_detail("本次共 %d 个文件｜总用时 %s｜成功 %d｜失败 %d" % (
            self.manager.count(), core.fmt_duration(run_el),
            p["success"], p["failed"]))
        self._tray_idle("队列结束：成功 %d，失败 %d" %
                        (p["success"], p["failed"]))
        # 隐藏状态下任务全部结束，用系统通知告知（读屏也会朗读）。
        if self.tray.hidden:
            self.tray.balloon("转换队列已结束：" + msg,
                              title=core.SUITE_NAME)
        # 用户勾选了「转换完成后关机」：播报完结果后给 60 秒缓冲再关机。
        # 放在最后，确保成功/失败汇总先读给用户听。
        self._shutdown_after_done()
