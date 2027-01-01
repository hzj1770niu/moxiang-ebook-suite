# -*- coding: utf-8 -*-
"""转换窗口「帮助字体与更新托盘」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 17 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 16 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
import moxiang_task_status as task_status

_NEED = ('ABOUT_TEXT', 'BASE_SIZE', 'HELP_KEYS_TEXT', 'ID', 'Path', 'TextDialog', 'WM_APP_UPDATE', '__file__', '_diag', 'core', 'queue', 'set_text', 'threading', 'traceback', 'win32con', 'win32gui')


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
