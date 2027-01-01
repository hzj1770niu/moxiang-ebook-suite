# -*- coding: utf-8 -*-
"""转换窗口「选项卡键盘导航与布局辅助」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 12 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 23 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_TASK_EVENT_NAMECHANGE = 0x800C   # EVENT_OBJECT_NAMECHANGE
_NEED = ('BM_GETCHECK', 'EVENT_OBJECT_FOCUS', 'GUITHREADINFO', 'ID', 'PAGE_NAMES', 'Path', 'RECT', 'TCM_GETCURSEL', 'TCM_GETITEMRECT', '_diag', '_sendmsg_ptr', 'a11y', 'core', 'ctypes', 'get_text', 'merge', 'mq', 'notify_a11y', 'set_text', 'traceback', 'u32', 'win32con', 'win32gui', 'wintypes')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（选项卡键盘导航与布局辅助 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeNavMixin:
    """被搬移的 12 个方法（self 仍为 NativeApp 实例）。"""


    def _radio_pick(self, h):
        """Tab 落到单选组时，停在该组当前选中项；组内没选中项就停组首。

        选中项被置灰或隐藏时（例如单本模式下「按文件分章」不可用）不能返回
        它——SetFocus 会失败、焦点卡在原地；改退到组内第一个可用且可见的项，
        也就是组首，与标准对话框在禁用项上的行为一致。
        """
        try:
            st = win32gui.GetWindowLong(h, -16) & 0xFFFFFFFF
            if (st & 0xF) != win32con.BS_AUTORADIOBUTTON:
                return h
            first = self._radio_group_first(h)
            cur = first
            while cur:
                cst = win32gui.GetWindowLong(cur, -16) & 0xFFFFFFFF
                if (cst & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if cur != first and (cst & win32con.WS_GROUP):
                    break
                if (win32gui.SendMessage(cur, BM_GETCHECK, 0, 0) == 1
                        and self._radio_stops(cur)):
                    return cur
                cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
            # 选中项不可落：退回组内第一个可用且可见的项（优先组首）
            cur = first
            while cur:
                cst = win32gui.GetWindowLong(cur, -16) & 0xFFFFFFFF
                if (cst & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if cur != first and (cst & win32con.WS_GROUP):
                    break
                if self._radio_stops(cur):
                    return cur
                cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
            return first
        except Exception:
            return h

    def _tab_anchor(self, focus):
        """把「组内非停靠项」折算成该单选组的 Tab 停靠点（组首）。

        _fix_radio_group 只给组首留 WS_TABSTOP | WS_GROUP；组内选中项没有
        停靠位，GetNextDlgTabItem 以它为起点在不同系统上可能返回 0 或组首，
        导航基准因此不稳定。统一折算到组首后，正反切都按同一条 Tab 链算。
        """
        try:
            if not focus:
                return focus
            st = win32gui.GetWindowLong(focus, -16) & 0xFFFFFFFF
            if ((st & 0xF) != win32con.BS_AUTORADIOBUTTON
                    or (st & win32con.WS_TABSTOP)):
                return focus
            cur = focus
            for _ in range(64):
                prev = win32gui.GetWindow(cur, win32con.GW_HWNDPREV)
                if not prev:
                    break
                pst = win32gui.GetWindowLong(prev, -16) & 0xFFFFFFFF
                if (pst & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if pst & win32con.WS_GROUP:
                    return prev
                cur = prev
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1492")
        return focus

    def tab_move(self, delta):
        """Tab（delta=1）/ Shift+Tab（delta=-1）移动焦点。

        IsDialogMessage 在这套自绘主窗口上会跳过「章节划分」与书名、作者
        三处控件（实测 Tab 与方向键都进不去，只能靠读屏对象浏览），所以
        用系统的 GetNextDlgTabItem 自己算下一个可停留控件，并对单选组落到
        组内选中项——与标准对话框的语义一致。

        单选组只有组首是停靠点，_radio_pick 会把落点映到组内选中项；若
        焦点本来就在该选中项上（例如「输出方式」选了合并），映射结果等于
        自身，旧实现 SetFocus 到原地，就成了「Shift+Tab 反切没任何反应」，
        而且每改一次 Tab 导航都可能复发。这里沿 Tab 链继续找下一个「可停留
        且与当前焦点不同」的落点，一次性把这类自锁堵死。
        """
        try:
            focus = win32gui.GetFocus() or 0
            if focus == self.hwnd:
                focus = 0
            # 下拉框展开时先收起，再移动焦点，和标准对话框一致。
            # 注意：CB_GETDROPPEDSTATE 在部分自绘组合框上恒为真，不能拿它
            # 去枚举所有下拉并改导航基准，否则 Tab 会永远卡在同一处。
            if focus and win32gui.GetClassName(focus) == "ComboBox":
                win32gui.SendMessage(focus, 0x014F, 0, 0)   # CB_SHOWDROPDOWN(0)
            # 读屏/鼠标点开下拉时，鼠标捕获可能落在下拉列表这个独立窗口上，
            # 按键会被它的捕获循环吞掉，表现为「Shift+Tab 反切没任何反应」。
            # 只在确有外部捕获时释放，正常状态一律不干预。
            try:
                g = GUITHREADINFO()
                g.cbSize = ctypes.sizeof(GUITHREADINFO)
                pid = wintypes.DWORD()
                tid = u32.GetWindowThreadProcessId(self.hwnd, ctypes.byref(pid))
                if (tid and u32.GetGUIThreadInfo(tid, ctypes.byref(g))
                        and int(g.hwndCapture or 0)):
                    cap = int(g.hwndCapture)
                    if cap != self.hwnd and not win32gui.IsChild(self.hwnd, cap):
                        u32.ReleaseCapture()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1532")

            # 沿 Tab 链逐步找落点：跳过置灰/隐藏项，也跳过映射回自身的项。
            # seen 记录停靠点防止绕圈，步数上限防极端情况下的空转。
            cur = self._tab_anchor(focus)
            seen = set()
            prev_flag = 1 if delta < 0 else 0
            for _ in range(128):
                nxt = u32.GetNextDlgTabItem(self.hwnd, cur, prev_flag)
                if not nxt or nxt in seen:
                    break
                seen.add(nxt)
                cur = nxt
                target = self._radio_pick(nxt)
                if not self._radio_stops(target) or target == focus:
                    continue
                win32gui.SetFocus(target)
                self._focus_cid = win32gui.GetDlgCtrlID(target)
                # 自绘主窗口不走 IsDialogMessageW 的焦点导航，SetFocus 之后必须
                # 显式发一次焦点事件，读屏（NVDA/争渡/讲述人）才会播报新控件；
                # 否则用户按 Tab / Shift+Tab 焦点其实变了却「听不到任何反应」。
                notify_a11y(target, EVENT_OBJECT_FOCUS)
                self._ensure_focus_visible()
                break
        except Exception:
            self._crash_log("[tab] 焦点移动失败：" + traceback.format_exc())
        return True

    def tab_key(self, key):
        """标签条上的方向键：自己切页，焦点始终留在标签条上。

        以前依赖原生标签条自己处理左右键，切页后偶尔把焦点送进页面里的
        编辑框（读屏会立刻跳到日志正文，用户感觉被编辑框锁住），上下键也
        可能被对话框管理器当成「组内跳转」。这里全部接管：
        左右/上下切换上一个、下一个标签，Home/End 到首尾，切不动就什么
        都不做。切页由 _apply_page(keep_tab_focus=True) 完成，不移动焦点。
        """
        try:
            tab = self.hwnds[ID["tab"]]
            idx = int(u32.SendMessageW(tab, TCM_GETCURSEL, 0, 0))
        except Exception:
            tab, idx = 0, self._cur_page
        n = len(PAGE_NAMES)
        if idx < 0:
            idx = 0
        if key in (win32con.VK_LEFT, win32con.VK_UP):
            new = idx - 1
        elif key in (win32con.VK_RIGHT, win32con.VK_DOWN):
            new = idx + 1
        elif key == win32con.VK_HOME:
            new = 0
        elif key == win32con.VK_END:
            new = n - 1
        else:
            return True
        if new < 0 or new >= n or new == idx:
            # 到头了：保持原样，但把焦点按回标签条，绝不让它掉进编辑框
            self._focus(ID["tab"])
            return True
        self._apply_page(new, keep_tab_focus=True)
        self.set_status("当前选项卡：" + PAGE_NAMES[new])
        return True

    def radio_step(self, h, step):
        """方向键在单选组内切换，效果与点击下一项相同。

        与标准对话框一致：正向（→/↓）到组末后循环回组首，反向（←/↑）
        到组首后循环到组末；禁用/不可见的项跳过。找不到可用的下一项
        才返回 False。
        """
        first = self._radio_group_first(h)
        if not first:
            return False
        # 收集本组内所有可见可用的单选按钮（沿创建顺序）
        members = []
        cur = first
        while cur:
            st = win32gui.GetWindowLong(cur, -16) & 0x0FFFFFFFF
            if (st & 0xF) != win32con.BS_AUTORADIOBUTTON:
                break
            if cur != first and (st & win32con.WS_GROUP):
                break
            if (win32gui.IsWindowVisible(cur)
                    and win32gui.IsWindowEnabled(cur)):
                members.append(cur)
            cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
        if not members:
            return False
        # 找到当前项在 members 中的位置
        try:
            idx = members.index(h)
        except ValueError:
            idx = 0
        new_idx = (idx + step) % len(members)
        if new_idx == idx:
            return False
        target = members[new_idx]
        try:
            win32gui.SetFocus(target)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1632")
        win32gui.SendMessage(target, win32con.BM_CLICK, 0, 0)
        self._focus_cid = win32gui.GetDlgCtrlID(target)
        return True

    _TASK_SUMMARY_HELP = (
        "任务进度：与托盘提示相同的整行进度摘要，包含正在转换的文件名、百分比、"
        "队列序号、已用与剩余时间、当前处理详情和整批进度。"
        "转换任务进行中可按上下光标键聚焦朗读。")

    def _task_summary_spoken(self, h):
        """拼出统一任务摘要行聚焦时的一句朗读文本（名称 + 当前内容）。"""
        txt = (get_text(h) or "").strip()
        return ("任务进度：" + txt) if txt else "任务进度：暂无正在进行的转换任务"

    def task_summary_step(self, delta):
        """上下光标键：转换任务进行中聚焦唯一的「任务进度」统一摘要行（3.6.27）。

        3.6.26 曾让进度百分比/任务详情/状态提示/整批进度四行逐项可聚焦；
        3.6.27 起改为：只有转换任务正在进行时，任务页显示一行与托盘提示同源的
        统一摘要（正在转换《文件名》 百分比（序号/总数）｜已用 …｜剩余约 …｜
        当前处理详情｜整批 已完成/总数），并且只有这一行可以聚焦朗读；
        没有任务在转换时该行隐藏，Tab 顺序不经过任何进度详情控件，上下光标键
        也不被拦截（恢复 3.6.25 及以前的行为）。
        焦点在主窗口本身或已在摘要行上时生效；任务列表、输入框、下拉框、单选组
        等其它控件上的上下键保持原行为。
        """
        try:
            if getattr(self, "_cur_page", 0) != 0:
                return False
            cid = ID.get("tasksum")
            h = self.hwnds.get(cid) if cid is not None else 0
            if not (h and win32gui.IsWindow(h) and win32gui.IsWindowVisible(h)
                    and win32gui.IsWindowEnabled(h)):
                return False
            f = win32gui.GetFocus() or 0
            if f == h:
                # 已在唯一摘要行上：3.6.30 起刷新动态名称并重新朗读当前最新摘要。
                # 先更新名称再发名称变化/焦点事件，让读屏按最新摘要重新朗读。
                try:
                    a11y.annotate(h, name=_NativeNavMixin._task_summary_spoken(self, h),
                                  help_text=_NativeNavMixin._TASK_SUMMARY_HELP)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_native_nav.py:task_summary_step.refresh")
                notify_a11y(h, _TASK_EVENT_NAMECHANGE)
                notify_a11y(h, EVENT_OBJECT_FOCUS)
                return True
            if f not in (self.hwnd, 0):
                # 3.6.28：焦点停在普通按钮（开始/暂停/停止…）上时，上下光标
                # 也直接聚焦任务进度摘要行；列表、编辑框、下拉框、标签条、
                # 单选组保留各自的方向键行为（单选组由后面的 radio_step 处理）。
                ok_btn = False
                try:
                    if win32gui.GetClassName(f) == "Button":
                        st = win32gui.GetWindowLong(f, -16) & 0xFFFFFFFF
                        if (st & 0xF) not in (4, 9):   # 非 radio / autoradio
                            ok_btn = True
                except Exception:
                    ok_btn = False
                if not ok_btn:
                    return False
            try:
                a11y.annotate(h, name=_NativeNavMixin._task_summary_spoken(self, h),
                              help_text=_NativeNavMixin._TASK_SUMMARY_HELP)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_native_nav.py:task_summary_step")
            win32gui.SetFocus(h)
            self._focus_cid = cid
            notify_a11y(h, EVENT_OBJECT_FOCUS)
            try:
                win32gui.InvalidateRect(h, None, True)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_native_nav.py:task_summary_step")
            self._ensure_focus_visible()
            return True
        except Exception:
            self._crash_log("[detail] 任务进度摘要焦点移动失败：" + traceback.format_exc())
            return False

    def _on_resize(self):
        """窗口尺寸变化：重排并记住新尺寸（下次启动原样恢复）。"""
        self._reflow()
        try:
            r = win32gui.GetWindowRect(self.hwnd)
            self.manager.settings["window_rect"] = list(r)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1644")

    def _place_tab_bar(self, idx):
        """把强调条移到选中标签下方。纯装饰，失败不影响功能。"""
        bar = self.hwnds.get(ID["tabbar"])
        tab = self.hwnds.get(ID["tab"])
        if not bar or not tab:
            return
        if self._hc:
            win32gui.ShowWindow(bar, win32con.SW_HIDE)
            return
        try:
            r = RECT()
            _sendmsg_ptr(tab, TCM_GETITEMRECT, idx, ctypes.byref(r))
            tw = win32gui.GetWindowRect(tab)
            left = win32gui.ScreenToClient(self.hwnd, (tw[0], tw[1]))[0]
            top = win32gui.ScreenToClient(self.hwnd, (tw[0], tw[1]))[1]
            x = left + r.l + 6
            w = max(12, (r.r - r.l) - 12)
            y = top + r.b - 3
            win32gui.MoveWindow(bar, x, y, w, 3, True)
            win32gui.ShowWindow(bar, win32con.SW_SHOW)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1667")

    def _raise_tab_strip(self):
        """把标签条抬到子窗口最上层。

        页面控件是后创建的，Z 序本来就在标签条之上；内容向上滚动时它们会
        盖住标签条（点标签变成点编辑框）。这里把标签条与强调条重新提到最前，
        先抬标签、再抬强调条，保证强调条仍压在标签上沿可见。
        """
        try:
            s = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
            for cid in (ID["tab"], ID["tabbar"]):
                h = self.hwnds.get(cid)
                if h:
                    win32gui.SetWindowPos(h, win32con.HWND_TOP, 0, 0, 0, 0, s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1905")

    def _restore_merge_ui(self):
        """恢复上次的输出方式与合并参数（队列与界面保持一致）。"""
        st = self.manager.settings
        mode = st.get("output_mode", "files")
        merge_on = (mode == "merge" and self.manager.mergeable_count() >= 2)
        self._set_radio(ID["mode_files"], not merge_on)
        self._set_radio(ID["mode_merge"], merge_on)
        set_text(self.hwnds[ID["title"]], st.get("merge_title") or merge.DEFAULT_TITLE)
        set_text(self.hwnds[ID["author"]], st.get("merge_author", ""))
        # 输出文件名框：合并模式默认空白（不回填上次使用的文件名/书名，
        # 用户要求「文件名应该是空白，而非已填写好上一次输出所用的文件名」）；
        # 单文件（列表 1 个文件）时填该文件在列表里看到的文件名，用户可重命名。
        # 留空时点「开始合并」会回落到默认名（列表第一个文件名+「合并」），
        # 用户想自定义再自己填。_name_edited 置 False 表示未手动改过。
        self._name_edited = False
        self._name_setting = True
        try:
            if not merge_on and self.manager.count() == 1:
                tasks = self.manager.snapshot()
                set_text(self.hwnds[ID["merge_name"]],
                         merge.safe_filename(Path(tasks[0].source).stem)
                         if tasks else "")
            else:
                set_text(self.hwnds[ID["merge_name"]], "")
        finally:
            self._name_setting = False
        # 合并输出默认「按文件分章」：一个 TXT 正好一个目录项，顺序完全
        # 跟随任务列表（拖放 / 上移下移后的顺序）。需要跨文件整篇识别章节时
        # 再手动切到「按内置规则识别章节」。
        split = st.get("merge_split", merge.SPLIT_FILE)
        self._set_radio(ID["split_rule"], split != merge.SPLIT_FILE)
        self._set_radio(ID["split_file"], split == merge.SPLIT_FILE)
        cover = st.get("merge_cover", merge.COVER_NONE)
        self._set_radio(ID["cover_none"], cover == merge.COVER_NONE)
        self._set_radio(ID["cover_image"], cover == merge.COVER_IMAGE)
        self._set_radio(ID["cover_first"], cover == merge.COVER_FIRST)
        cp = st.get("merge_cover_path", "")
        set_text(self.hwnds[ID["coverpath"]], cp)
        if cover == merge.COVER_IMAGE and cp and Path(cp).is_file():
            self._update_cover_preview(cp, announce=False)
        # 选中项会改变系统对单选组 Tab 停靠的处理，恢复设置后再校正一次
        self._fix_radio_group(ID["mode_files"], (ID["mode_merge"],))
        self._fix_radio_group(ID["split_rule"], (ID["split_file"],))
        self._fix_radio_group(ID["cover_none"],
                              (ID["cover_image"], ID["cover_first"]))

    def _save_merge_settings(self):
        st = self.manager.settings
        st["output_mode"] = "merge" if self._merge_checked() else "files"
        st["merge_title"] = get_text(self.hwnds[ID["title"]]).strip() or merge.DEFAULT_TITLE
        st["merge_author"] = get_text(self.hwnds[ID["author"]]).strip()
        st["merge_name"] = get_text(self.hwnds[ID["merge_name"]]).strip()
        st["merge_name_edited"] = bool(getattr(self, "_name_edited", False))
        st["merge_split"] = self._split_mode()
        st["merge_cover"] = self._cover_mode()
        st["merge_cover_path"] = get_text(self.hwnds[ID["coverpath"]]).strip()
        mq.save_settings(st)

    def _worker_labels(self):
        maxth = max(2, core.HW["threads"])
        labels = ["自动（推荐）"] + [f"{k} 线程" for k in sorted({4, 8, maxth})
                                   if 2 <= k <= maxth]
        if core.HW["max_workers"] > 1:
            labels.append("多进程（内存足）")
        return labels

    def _center(self):
        try:
            sw = win32gui.GetSystemMetrics(0)
            sh = win32gui.GetSystemMetrics(1)
            win32gui.MoveWindow(self.hwnd, max(0, (sw - self.WIN_W) // 2),
                                max(0, (sh - self.WIN_H) // 2),
                                self.WIN_W, self.WIN_H, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1981")
        # 3.0 合并版：转换界面由 Alt 菜单按需打开，构造期间不能自己显示。
        if not getattr(self, "_suite_mode", False):
            try:
                win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1987")
