# -*- coding: utf-8 -*-
"""转换窗口「帮助字体与更新托盘」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 17 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 16 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
import moxiang_task_status as task_status

_NEED = ('ABOUT_TEXT', 'BASE_SIZE', 'EVENT_OBJECT_FOCUS', 'EVENT_OBJECT_HIDE', 'EVENT_OBJECT_SHOW', 'HELP_KEYS_TEXT', 'ID', 'Path', 'TextDialog', 'WM_APP_UPDATE', '__file__', '_diag', 'a11y', 'core', 'get_text', 'notify_a11y', 'queue', 'set_text', 'threading', 'traceback', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（帮助字体与更新托盘 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeHelpMixin:
    """被搬移的 17 个方法（self 仍为 NativeApp 实例）。"""


    def change_font(self, delta):
        self.font_scale = min(1.8, max(0.8, self.font_scale + 0.1 * delta))
        self._apply_font_all()
        self.set_status("界面字号：%d。" % max(9, int(BASE_SIZE * self.font_scale)),
                        announce=True)

    # ---------------- 帮助 ----------------
    def _doc_path(self, name):
        here = Path(__file__).resolve().parent
        for p in (here / name, here.parent / name,
                  here.parent / "installer" / name):
            if p.is_file():
                return p
        return None

    def _open_doc(self, name, title):
        p = self._doc_path(name)
        if not p and name.startswith("电子书阅读器_"):
            # 3.0 合并版文档名；老安装目录里仍可能是转换工坊时期的旧文件名。
            p = self._doc_path("墨香电子书转换工坊_" +
                               name[len("电子书阅读器_"):])
        if not p:
            self.set_status("未找到文档：" + name, announce=True)
            win32gui.MessageBox(self.hwnd, "未找到文档：" + name, title,
                                win32con.MB_OK | win32con.MB_ICONWARNING)
            return
        try:
            text = p.read_text(encoding="utf-8-sig")
        except Exception:
            text = p.read_text(encoding="gb18030", errors="replace")
        TextDialog(self, title, text).run()
        self.set_status("已关闭文档：" + title)

    def show_help(self):
        self._open_doc("电子书阅读器_帮助文档.txt",
                       core.SUITE_NAME + " - 帮助文档")

    def show_keys(self):
        win32gui.MessageBox(self.hwnd, HELP_KEYS_TEXT,
                            core.SUITE_NAME + " - 快捷键说明",
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)
        self.set_status("快捷键说明窗口已打开")

    def show_intro(self):
        self._open_doc("电子书阅读器_功能介绍与开源声明.txt",
                       core.SUITE_NAME + " - 功能介绍与开源声明")

    def show_about(self):
        text = ABOUT_TEXT % (core.SUITE_NAME, core.APP_VERSION)
        try:
            from moxiang_donate import DISCLAIMER
            text += "\n\n" + DISCLAIMER
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4417")
        win32gui.MessageBox(self.hwnd, text,
                            "关于 " + core.SUITE_NAME,
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)

    def open_donate(self):
        """帮助 → 打赏作者：打开微信赞赏码与支付宝收款码窗口。"""
        try:
            import moxiang_donate
            moxiang_donate.show_donate_dialog(self.hwnd, core.SUITE_NAME)
            self.set_status("打赏窗口已关闭。")
        except Exception as e:
            self._crash_log("open_donate: %s" % e)

    def _auto_check_update(self):
        """启动时静默检查更新；有新版本才弹窗，失败不打扰用户。"""
        if not self.manager.settings.get("auto_check_update", False):
            return
        # 3.0 合并版：自动检查统一由主窗口（阅读器）执行一次，转换界面不重复检查。
        if getattr(self, "_suite_mode", False):
            return
        if getattr(self, "_update_prompted", False):
            return

        def work():
            hit = None
            try:
                import moxiang_updater as upd
                hit = upd.check_latest(upd.APP_ID, core.APP_VERSION)
            except Exception:
                hit = None
            if hit:
                self._update_hit = hit
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_UPDATE, 0, 0)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:4567")

        threading.Thread(target=work, daemon=True).start()

    def _show_update_prompt(self):
        """自动检查确实发现「可下载安装」的新版本：弹更新窗口。"""
        if getattr(self, "_update_prompted", False):
            return
        hit = getattr(self, "_update_hit", None) or {}
        # 再核一道：清单里准备中的版本、残留消息都完全静默，
        # 连状态播报和窗口都不给，开启自动检查也不打扰用户。
        try:
            import moxiang_updater as upd
            if not upd.installable_release(hit.get("release"), core.APP_VERSION):
                return
        except Exception:
            return
        self._update_prompted = True
        self.set_status("发现新版本 %s，正在打开更新窗口。" % (hit.get("latest") or ""),
                        announce=True)
        try:
            upd.show_update_dialog(self.hwnd, core.SUITE_NAME, upd.APP_ID,
                                   core.APP_VERSION, auto=True,
                                   release=hit.get("release"))
        except Exception as e:
            self._crash_log("show_update_prompt: %s" % e)

    def check_for_updates(self):
        """帮助 → 检查更新：打开在线更新对话框。"""
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(
                self.hwnd, core.SUITE_NAME, upd.APP_ID, core.APP_VERSION)
            self.set_status("检查更新已结束。")
        except Exception as e:
            win32gui.MessageBox(
                self.hwnd,
                "无法打开检查更新：%s\n\n可访问项目主页手动下载：\n%s"
                % (e, "https://github.com/hzj1770niu/moxiang-ebook-suite"),
                "检查更新", win32con.MB_OK | win32con.MB_ICONWARNING)

    # ---------------- 工作线程消息 ----------------
    def _emit(self, kind, **payload):
        self.q.put((kind, payload))

    def _request_conflict(self, task, targets, event, box):
        self._emit("conflict", task=task, targets=targets, event=event, box=box)

    def _heal_executor(self):
        """队列线程已结束但状态还是「正在转换」时自愈。

        用户看到的现象：进度走到 100%，然后列表、添加文件、格式、输出目录
        全灰，键盘也切不到任何控件，只能关掉程序。原因是收尾线程没跑到
        「running = False」这一步（异常、被强停、线程被回收），而界面的
        置灰逻辑认这个标志。这里在每次轮询里校正一次，代价可以忽略。
        """
        ex = self.executor
        try:
            if ex.is_stuck():
                ex.running = False
                ex.pause_ctrl = None
                self.log_msg("[自愈] 转换线程已结束，恢复列表与参数控件。")
                self.refresh_list()
                self._sync_controls()
                set_text(self.hwnds[ID["pct"]], "100%")
                try:
                    self._clear_task_summary()
                except Exception:
                    pass
                self.set_status("转换已结束，可以继续添加文件或修改设置。",
                                announce=True)
        except Exception:
            self._crash_log("[heal] " + traceback.format_exc())

    def _poll(self):
        if self._busy_dialog:
            return
        self._heal_executor()
        # 转换中每 150ms 顺手刷新一次时长：进度回调间隔长时时间也不会停住。
        self._refresh_timing()
        while True:
            try:
                kind, p = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_msg(kind, p)
            except Exception:
                self._crash_log("[poll] " + traceback.format_exc())

    _TASK_SUMMARY_HELP = (
        "任务进度：与托盘提示相同的整行进度摘要，包含正在转换的文件名、百分比、"
        "队列序号、已用与剩余时间、当前处理详情和整批进度。"
        "转换任务进行中可按上下光标键聚焦朗读；没有任务在转换时不显示。")

    def _set_task_summary(self, text):
        """3.6.27：转换进行中，把托盘同款统一摘要写到任务页唯一可聚焦的摘要行。

        与托盘提示同源：_tray_update 每次算出的「正在转换《…》 百分比（序号/总数）
        ｜已用 …｜剩余约 …｜当前处理详情｜整批 已完成/总数」原样写进来。摘要行在
        转换期间显示并进入 Tab 顺序；文字随进度刷新但不发名称变化事件（避免逐秒
        朗读刷屏），聚焦时读最新内容。
        """
        try:
            cid = ID.get("tasksum")
            h = self.hwnds.get(cid) if cid is not None else 0
            txt = str(text or "").strip()
            if not h or not txt:
                return
            changed = (not getattr(self, "_summary_active", False)
                       or getattr(self, "_task_summary_text", "") != txt)
            self._summary_active = True
            self._task_summary_text = txt
            if changed:
                if get_text(h) != txt:
                    set_text(h, txt)
                # 3.6.30：焦点正停在摘要行上时不逐秒改无障碍名称，避免读屏每到
                # 一秒进度就整句重读刷屏；此时按上下光标键由 task_summary_step
                # 重新写入最新名称并触发朗读。焦点不在摘要行时随时同步名称，
                # 保证对象浏览、Tab 进入或随后按上下键读到的都是当前最新摘要。
                try:
                    focused = (win32gui.GetFocus() == h)
                except Exception:
                    focused = False
                if not focused:
                    try:
                        a11y.annotate(h, name="任务进度：" + txt,
                                      help_text=_NativeHelpMixin._TASK_SUMMARY_HELP)
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_native_help.py:_set_task_summary")
            fn = getattr(self, "_sync_task_summary_visibility", None)
            if fn is not None:
                fn()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_help.py:_set_task_summary")

    def _clear_task_summary(self):
        """3.6.27：转换结束或空闲时隐藏统一摘要行，恢复显示任务详情行。"""
        try:
            self._summary_active = False
            self._task_summary_text = ""
            cid = ID.get("tasksum")
            h = self.hwnds.get(cid) if cid is not None else 0
            if h:
                if get_text(h):
                    set_text(h, "")
                try:
                    a11y.annotate(h, name="任务进度", help_text=_NativeHelpMixin._TASK_SUMMARY_HELP)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_native_help.py:_clear_task_summary")
            fn = getattr(self, "_sync_task_summary_visibility", None)
            if fn is not None:
                fn()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_help.py:_clear_task_summary")

    def _sync_task_summary_visibility(self):
        """3.6.27：按转换状态与当前页显隐统一摘要行/任务详情行。

        转换任务进行中（_summary_active=True）且在任务页：显示统一摘要行、
        隐藏原任务详情行，让任务页只有这一个可聚焦的进度读数；空闲时反过来，
        摘要行隐藏（不占 Tab 停靠位），任务详情行按原样显示。
        """
        try:
            if getattr(self, "_cur_page", 0) != 0:
                return
            cid = ID.get("tasksum")
            h = self.hwnds.get(cid) if cid is not None else 0
            hd = self.hwnds.get(ID.get("detail"))
            if not h:
                return
            show = bool(getattr(self, "_summary_active", False))
            # 3.6.28：按控件自身的 WS_VISIBLE 判断（不能用 IsWindowVisible：
            # 套件里转换窗口被隐藏时它恒为 False，会导致后台结束的任务摘要行
            # 没被真正隐藏，回到转换界面后残留一条空摘要盖住任务详情行）。
            was = bool(win32gui.GetWindowLong(h, -16) & win32con.WS_VISIBLE)
            if was != show:
                if not show and win32gui.GetFocus() == h:
                    # 摘要行要隐藏时先把焦点让回主窗口，避免焦点落在隐藏控件上。
                    try:
                        win32gui.SetFocus(self.hwnd)
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_native_help.py:summary_focus")
                    self._focus_cid = 0
                win32gui.ShowWindow(h, win32con.SW_SHOW if show else win32con.SW_HIDE)
                try:
                    notify_a11y(h, EVENT_OBJECT_SHOW if show else EVENT_OBJECT_HIDE)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_native_help.py:summary_show")
            if hd:
                wasd = bool(win32gui.GetWindowLong(hd, -16) & win32con.WS_VISIBLE)
                wantd = not show
                if wasd != wantd:
                    win32gui.ShowWindow(hd, win32con.SW_SHOW if wantd else win32con.SW_HIDE)
                    if not show and not getattr(self, "_row_shift", 0):
                        try:
                            win32gui.InvalidateRect(hd, None, True)
                        except Exception:
                            pass
            if show:
                try:
                    win32gui.InvalidateRect(h, None, True)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_native_help.py:summary_paint")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_help.py:_sync_task_summary_visibility")

    def _tray_update(self, pr, detail=""):
        """把当前书名 / 百分比 / 队列状态写进托盘提示与菜单状态行。

        隐藏窗口时用户不能在界面上看进度条，改用通知区域图标 tip（Win+B
        选中后读屏会朗读）与右键菜单顶部的灰显状态行，效果类似迅雷下载
        悬浮窗：随时能查到「正在转哪本、到百分之几、队列第几个」。
        3.6.20 起菜单状态行额外带「整批项目数 / 整批已用 / 预计总时长 /
        整批剩余」，并把同一份文本写进任务状态中心供浏览器接口读取。
        """
        name = getattr(self, "_tray_name", "") or ""
        idx = getattr(self, "_tray_idx", 0)
        total = getattr(self, "_tray_total", 0)
        if total <= 1:
            queue = ""
        else:
            queue = "（%d/%d）" % (idx, total)
        short = str(detail or "").strip()[:24]
        # 已用 / 剩余：隐藏窗口时把通知区域提示当成下载悬浮窗用，
        # 不用打开主窗口也能判断「还要等多久」。
        el, rem = self._last_elapsed, self._last_remaining
        tpart = ""
        if el is not None:
            tpart = "｜已用 %s" % core.fmt_duration(el)
            if rem is not None:
                tpart += "｜剩余约 %s" % core.fmt_duration(rem)
        if name:
            line = "正在转换《%s》 %d%%%s" % (name[:28], pr, queue)
            tip = line + tpart + ("｜" + short if short else "")
        else:
            line = "正在转换 %d%%%s" % (pr, queue)
            tip = line + tpart
        # 整批总项目数与总时间：托盘菜单灰显状态行完整展示；托盘 tip 有
        # 127 字上限，只附一个简短的「整批 已完成/总数」，完整时长放状态行。
        b = task_status.snapshot()["batch"]
        btotal = int(b.get("total") or total or 0)
        bdone = int(b.get("done") or 0)
        bel, bet, brem = (b.get("elapsed"), b.get("estimate_total"),
                          b.get("remaining"))
        bpart = ""
        if btotal:
            bpart = "｜整批 %d 个，已完成 %d" % (btotal, bdone)
            if bel is not None:
                bpart += "｜整批已用 %s" % core.fmt_duration(bel)
            if bet is not None:
                bpart += "｜预计总时长 %s" % core.fmt_duration(bet)
            if brem is not None:
                bpart += "｜整批剩余约 %s" % core.fmt_duration(brem)
        status_line = (line + bpart)[:120]
        brief = "｜整批 %d/%d" % (bdone, btotal) if btotal else ""
        full_tip = (core.SUITE_NAME + "｜" + tip + brief)[:127]
        # 3.6.27：任务页唯一可聚焦的统一摘要行与托盘提示同源（不带应用名前缀）。
        try:
            self._set_task_summary(tip + brief)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_help.py:_tray_update.summary")
        try:
            self.tray.set_tip(full_tip, status_line)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4685")
        # 与托盘同源：网页接口读到的 tip / status_line 就是上面这两句原文。
        task_status.publish(
            state="running", tip=full_tip, status_line=status_line,
            current={"name": name, "index": idx, "total": total,
                     "percent": int(pr), "stage": short})

    def _tray_idle(self, text="就绪"):
        self._tray_name = ""
        # 3.6.27：空闲/结束：隐藏任务页统一摘要行，恢复显示原任务详情行。
        try:
            self._clear_task_summary()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_help.py:_tray_idle.summary")
        full = core.SUITE_NAME + "｜" + str(text)
        try:
            self.tray.set_tip(full, str(text))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4692")
        # 已完成批次仍可查看；没有完成批次时回到空闲态。
        st = "batch_done" if task_status.snapshot().get("batch_done") else "idle"
        task_status.publish(state=st, tip=full, status_line=str(text),
                            current={"name": "", "index": 0, "total": 0,
                                     "percent": 0, "stage": ""})
