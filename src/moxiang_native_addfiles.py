# -*- coding: utf-8 -*-
"""转换窗口「焦点状态播报与提示添加文件」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 20 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 31 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('BM_GETCHECK', 'BM_SETCHECK', 'CB_GETCURSEL', 'CB_GETLBTEXT', 'CB_GETLBTEXTLEN', 'EM_GETSEL', 'EVENT_OBJECT_NAMECHANGE', 'EVENT_OBJECT_STATECHANGE', 'EVENT_OBJECT_VALUECHANGE', 'FORMAT_KEYS', 'ID', 'LB_GETCOUNT', 'LB_SETCARETINDEX', 'LB_SETSEL', 'LB_SETTOPINDEX', 'Path', '__file__', '_diag', 'core', 'ctypes', 'get_text', 'notify_a11y', 're', 'set_text', 'speech', 'threading', 'time', 'traceback', 'win32con', 'win32gui', 'wintypes')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（焦点状态播报与提示添加文件 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeAddFilesMixin:
    """被搬移的 20 个方法（self 仍为 NativeApp 实例）。"""


    def _check_focus(self):
        """记录当前焦点控件，供切页/按钮隐藏时判断。

        不再把焦点名称写进状态栏、也不再发 NAMECHANGE：原生控件自身
        已由系统发送焦点事件并朗读（且有 set_acc 注解），这里重复通知
        会让读屏把同一控件读两遍；对编辑框还会把整条路径当名称念出来。
        """
        try:
            if win32gui.GetForegroundWindow() != self.hwnd:
                return
            f = win32gui.GetFocus()
            for k, h in self.hwnds.items():
                if h == f:
                    self._focus_cid = k
                    break
            # 3.6.27：焦点进出统一任务摘要行时重画进度区，行内浅色高亮跟着焦点走。
            if getattr(self, "_last_focus_hwnd", 0) != f:
                self._last_focus_hwnd = f
                for key in ("pct", "detail", "status", "batch", "tasksum"):
                    h = self.hwnds.get(ID.get(key))
                    if h:
                        try:
                            win32gui.InvalidateRect(h, None, True)
                        except Exception:
                            pass
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2477")

    def _focus(self, cid):
        h = self.hwnds.get(cid)
        if h and win32gui.IsWindowEnabled(h) and win32gui.IsWindowVisible(h):
            try:
                win32gui.SetFocus(h)
                self._focus_cid = cid
                # 焦点落在被滚出视野的控件上时自动滚回来
                self._ensure_focus_visible()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:2488")

    def _restore_after_tab(self):
        """Tab 导航结束后恢复单选勾选与焦点。

        原生对话框管理器在 Tab 回到单选组时把焦点落到「组首」(带 WS_TABSTOP
        的那一项)，BS_AUTORADIOBUTTON 一获得焦点就自我勾选，于是用户用左右
        光标选好的「合并为一个文件后转换」被顶回「逐个文件转换」。
        BN_CLICKED 已在 _on_command 里按 _tab_nav_active 拦下（不改设置、不
        刷新列表），这里再把勾选状态原样恢复，并把焦点送回真正选中的那项，
        这样读屏播报的选中项与视觉一致，来回切也不改变已选模式。
        """
        try:
            for cid, was in self._tab_radio_before.items():
                h = self.hwnds.get(cid)
                if h and win32gui.SendMessage(h, BM_GETCHECK, 0, 0) != was:
                    win32gui.SendMessage(h, BM_SETCHECK, 1 if was else 0, 0)
                    notify_a11y(h, EVENT_OBJECT_STATECHANGE)
            # 焦点若落在单选组内但不是当前选中项，移到真正选中的那一项。
            f = win32gui.GetFocus()
            fid = win32gui.GetDlgCtrlID(f) if f else 0
            if fid in self._radio_cids:
                checked = next((c for c, on in self._tab_radio_before.items()
                                if on and c in self._radio_cids), 0)
                if checked and checked != fid:
                    self._focus(checked)
        except Exception:
            self._crash_log("[radio] Tab 恢复失败：" + traceback.format_exc())
        finally:
            self._tab_nav_active = False
            self._tab_radio_before = {}

    # ---------------- 通用工具 ----------------
    def _combo_index(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], CB_GETCURSEL, 0, 0)

    def _combo_text(self, cid):
        h = self.hwnds[cid]
        i = self._combo_index(cid)
        if i < 0:
            return get_text(h)
        n = win32gui.SendMessage(h, CB_GETLBTEXTLEN, i, 0)
        buf = ctypes.create_unicode_buffer(n + 1)
        win32gui.SendMessage(h, CB_GETLBTEXT, i, buf)
        return buf.value

    def _combo_key(self, cid):
        i = self._combo_index(cid)
        return FORMAT_KEYS[i] if 0 <= i < len(FORMAT_KEYS) else "txt"

    def current_perf(self):
        # 性能档现在存于设置项（由「设置 → 选项…」维护），不再依赖控件。
        idx = int(self.manager.settings.get("perf", 0) or 0)
        labels = self._worker_labels()
        label = labels[idx] if 0 <= idx < len(labels) else (labels[0] if labels else "")
        if not label or label.startswith("自动"):
            return None, None
        if label.startswith("多进程"):
            return core.HW["max_workers"], 8
        m = re.search(r"(\d+)\s*线程", label)
        return None, (int(m.group(1)) if m else None)

    def set_status(self, text, announce=False):
        h = self.hwnds[ID["status"]]
        set_text(h, text)
        self._last_status_time = time.monotonic()
        if announce:
            self.announce(text)
        elif win32gui.GetFocus() != h:
            # 进度详情行已不再是 Tab 停靠点（3.6.27），这里仅作兼容保护：
            # 若异常情况下焦点在本控件上，不重复发名称变化事件。
            notify_a11y(h, EVENT_OBJECT_NAMECHANGE)

    def announce(self, text, builtin=True):
        """主动播报一句话：保证「说一次」，且只走一条通道，不会重复朗读。

        以前只发 UIA 通知事件，读屏是否朗读完全看它自己的实现与设置，实测有
        环境被静默丢弃——按 Delete 删掉任务后听不到任何反馈，用户以为没生效。
        现在的顺序：
          1. NVDA 在跑 → 官方控制器接口显式请求朗读，返回值即确认；
          2. 没有 NVDA → 内置语音（用户关了语音播报就跳过）；
          3. 两者都没出声（非 NVDA 读屏把语音关掉的情况）→ UIA 通知兜底。
        builtin=False 用于调用方已经自己调过 speech.say 的场合，只走读屏通道。
        """
        if not text:
            return
        try:
            if speech.nvda_say(text):
                return
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2575")
        sp = getattr(self, "speech", None)
        if builtin and sp is not None:
            try:
                if sp.say(text):
                    return
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:2582")
        self.uia_notify(text, msaa=False)

    def log_msg(self, msg):
        """追加一行日志。

        焦点在日志里、且用户已经把光标挪到别处看旧内容时，追加完要把选区
        原样放回去，不能每来一行就把光标拽到末尾（读屏会一直念末尾，用户
        以为被编辑框锁住了）。只有光标本来就在末尾才自动滚到最新一行。
        """
        h = self.hwnds[ID["log"]]
        try:
            n = win32gui.SendMessage(h, win32con.WM_GETTEXTLENGTH, 0, 0)
            keep = None
            if win32gui.GetFocus() == h:
                r = int(win32gui.SendMessage(h, EM_GETSEL, 0, 0))
                s0, s1 = r & 0xFFFF, (r >> 16) & 0xFFFF
                if s0 < n or s1 < n:
                    keep = (s0, s1)
            win32gui.SendMessage(h, win32con.EM_SETSEL, n, n)
            win32gui.SendMessage(h, win32con.EM_REPLACESEL, 1, str(msg) + "\r\n")
            if keep:
                win32gui.SendMessage(h, win32con.EM_SETSEL, keep[0], keep[1])
            else:
                win32gui.SendMessage(h, win32con.EM_SCROLLCARET, 0, 0)
            notify_a11y(h, EVENT_OBJECT_VALUECHANGE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2609")

    def _toast(self, title, body):
        """发一条 Windows 系统通知（Toast）。

        逐文件转换不再发系统通知，只在整批结束、合并结束等节点发一条汇总通知；
        通知由单个后台线程顺序送出，积压时优先保留失败通知。
        """
        try:
            if not self.manager.settings.get("toast", True):
                return
            ps = Path(__file__).parent / "show_toast.ps1"
            if not ps.is_file():
                return
            if not hasattr(self, "_toast_q"):
                import collections
                self._toast_q = collections.deque()
                self._toast_cv = threading.Condition()
                self._toast_proc = ps
                threading.Thread(target=self._toast_worker, daemon=True).start()
            title = str(title)[:80]
            body = str(body)[:240]
            self.log_msg("[通知] %s：%s" % (title, body))
            with self._toast_cv:
                self._toast_q.append((title, body))
                # 积压超过 6 条时丢掉最早的一条成功通知，失败通知尽量保留
                while len(self._toast_q) > 6:
                    for i, (t, _b) in enumerate(self._toast_q):
                        if "失败" not in t:
                            del self._toast_q[i]
                            break
                    else:
                        break
                self._toast_cv.notify()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3375")

    def _toast_worker(self):
        import subprocess
        while True:
            try:
                with self._toast_cv:
                    while not self._toast_q:
                        self._toast_cv.wait()
                    title, body = self._toast_q.popleft()
                subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-File", str(self._toast_proc),
                     "-Title", title, "-Body", body],
                    timeout=20, creationflags=0x08000000,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as e:
                self._crash_log("[toast] %s" % e)
                time.sleep(0.5)

    # ---------------- 添加任务 ----------------
    def add_files(self):
        paths = self._get_open_files("添加文件到任务队列")
        if paths:
            self._add(paths)

    def add_folder(self):
        path = self._get_folder("选择文件夹")
        if path:
            self._add([path])
        elif getattr(self, "_folder_pick_error", ""):
            self.set_status("打开文件夹选择窗口失败：%s。可改用「添加文件」或粘贴路径。" %
                            self._folder_pick_error, announce=True)
        else:
            self.set_status("已取消选择文件夹。", announce=True)

    def paste_paths(self):
        paths = self._clipboard_paths()
        if not paths:
            self.set_status("剪贴板中没有文件路径。", announce=True)
            return
        self._add(paths)

    def _on_dropfiles(self, hdrop):
        shell32 = ctypes.windll.shell32
        try:
            shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                               wintypes.LPWSTR, wintypes.UINT]
            n = shell32.DragQueryFileW(ctypes.c_void_p(hdrop), 0xFFFFFFFF,
                                       None, 0)
            paths = []
            buf = ctypes.create_unicode_buffer(4096)
            for i in range(n):
                shell32.DragQueryFileW(ctypes.c_void_p(hdrop), i, buf, 4096)
                paths.append(buf.value)
            if paths:
                self._add(paths)
        finally:
            shell32.DragFinish(ctypes.c_void_p(hdrop))

    def _clipboard_paths(self):
        try:
            import win32clipboard
            win32clipboard.OpenClipboard(self.hwnd)
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                    data = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
                    return [str(p) for p in data] if data else []
            finally:
                win32clipboard.CloseClipboard()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3446")
        return []

    def _insert_at(self):
        """新文件插到哪里：选中项之后；列表为空或没有选中时返回 None（末尾）。

        用户在合并 TXT 时常常先放五章、再把光标点回中间，接着又找五章
        加进来。要是照旧一律追加到末尾，就得手动上移五次；这里把「当前
        选中项之后」作为插入点，粘完新文件就紧跟在它下面，原来的后续
        文件整体顺移。

        只看选中项、不看列表的 caret：ListBox 在还没被点过时 caret 默认
        指在第 1 项，若拿它当「用户光标」，第一次添加就会插到最前面。
        """
        n = self.manager.count()
        idxs = self._selected_indices() if n > 0 else []
        if not idxs:
            return None
        # 多选时插在整块之后，块内顺序不动
        return min(max(idxs) + 1, n)

    def _focus_new(self, start, count):
        """把光标停在本批最后一个新文件上，并滚动到可见处。

        光标留在这里，下一次再添加就自然接在后面，符合「六七八九十」
        那样的连续追加；读屏也能立刻读出新增项，不用手动找。
        """
        h = self.hwnds[ID["queue"]]
        n = int(win32gui.SendMessage(h, LB_GETCOUNT, 0, 0))
        last = min(start + count - 1, n - 1)
        if last < 0:
            return
        win32gui.SendMessage(h, LB_SETSEL, 0, -1)
        win32gui.SendMessage(h, LB_SETSEL, 1, last)
        win32gui.SendMessage(h, LB_SETCARETINDEX, last, 0)
        win32gui.SendMessage(h, LB_SETTOPINDEX, max(0, last - 3), 0)

    def _add(self, paths):
        recursive = bool(self.manager.settings.get("recursive", True))
        before = self.manager.count()
        at = self._insert_at()
        res = self.manager.add_paths(
            paths, fmt=self._combo_key(ID["fmt"]), kind="convert",
            recursive=recursive, at=at)
        self.refresh_list()
        self._sync_controls()
        parts = ["新增 %d 个文件" % len(res["added"])]
        if res["duplicate"]:
            parts.append("重复路径已略过 %d 个" % res["duplicate"])
        if res["unsupported"]:
            parts.append("不支持的格式 %d 个" % res["unsupported"])
        if res["encrypted"]:
            parts.append("需要密码 %d 个" % len(res["encrypted"]))
        msg = "；".join(parts)
        # 插在中间时明确说出位置和新的序号范围，否则读屏用户看不到
        # 列表条目的挪动，会以为文件又跑到了最末尾。
        if res["count"] and at is not None and at < before:
            msg += "，已插入到第 %d 项之后（第 %d 到第 %d 位）" % (
                at, res["start"] + 1, res["start"] + res["count"])
        msg += "。共 %d 个。" % self.manager.count()
        if len(res["added"]) > 1:
            msg += "已按文件名中的数字由小到大排列，可拖拽或上移下移调整。"
        self.set_status(msg, announce=True)
        self.log_msg("[列表] " + msg)
        if res["count"]:
            self._focus_new(res["start"], res["count"])
        if res["encrypted"]:
            names = "、".join(Path(t.source).name for t in res["encrypted"][:3])
            self.uia_notify("以下文件需要密码，已单独标记：" + names)
