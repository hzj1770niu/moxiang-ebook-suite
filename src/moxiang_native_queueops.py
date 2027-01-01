# -*- coding: utf-8 -*-
"""转换窗口「队列操作格式设置与合并启动」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 23 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 19 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('CB_SETCURSEL', 'FORMAT_ITEMS', 'FORMAT_KEYS', 'FormatDialog', 'ID', 'LB_SETCARETINDEX', 'LB_SETSEL', 'LB_SETTOPINDEX', 'OcrProofreadDialog', 'Path', '_diag', 'a11y', 'core', 'get_text', 'merge', 'mq', 'set_text', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（队列操作格式设置与合并启动 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeQueueOpsMixin:
    """被搬移的 23 个方法（self 仍为 NativeApp 实例）。"""


    def proofread_selected(self):
        """打开选中图片/PDF 的识别文字校对窗口。"""
        if self.executor.running:
            self.set_status("转换进行中，请先停止或等待完成再校对。", announce=True)
            return
        idxs = self._selected_indices()
        if len(idxs) != 1:
            self.set_status("请先选中一张图片或一份 PDF，再校对识别文字。", announce=True)
            return
        task = self.manager.get(idxs[0])
        if not task:
            self.set_status("没有找到选中的任务。", announce=True)
            return
        ext = Path(task.source).suffix.lower()
        if ext != ".pdf" and ext not in getattr(core, "IMAGE_INPUT_EXTS", ()):
            self.set_status("只有图片或 PDF 能校对识别文字。", announce=True)
            return
        self.set_status("正在打开识别文字校对窗口。", announce=True)
        OcrProofreadDialog(self, task.source).run()
        self.set_status("识别文字校对窗口已关闭。", announce=True)

    def remove_selected(self):
        idxs = self._selected_indices()
        if not idxs:
            # 空列表和未选中分开说，读屏用户按 Delete 后能分清是哪种情况。
            if self.manager.count() == 0:
                self.set_status("列表为空。", announce=True)
            else:
                self.set_status("未选择任务。", announce=True)
            return
        # 只说结果，不加「原文件还在」这类解释——那属于帮助文档的内容，
        # 每次都念一遍太啰嗦。单个文件读出文件名，多个读条数。
        snap = self.manager.snapshot()
        names = [Path(snap[i].source).name for i in idxs
                 if 0 <= i < len(snap)]
        first = min(idxs)
        self.manager.remove(idxs)
        self.refresh_list()
        self._sync_controls()
        left = self.manager.count()
        # 删除后把光标落到原来位置上的那一项，和资源管理器一致：连续按
        # Delete 可以顺着往下删，读屏用户也不用再找刚才删到哪儿了。
        pos = -1
        if left:
            pos = min(first, left - 1)
            h = self.hwnds[ID["queue"]]
            self._quiet_sel = True
            try:
                win32gui.SendMessage(h, LB_SETSEL, 0, -1)
                win32gui.SendMessage(h, LB_SETSEL, 1, pos)
                win32gui.SendMessage(h, LB_SETCARETINDEX, pos, 0)
                win32gui.SendMessage(h, LB_SETTOPINDEX, max(0, pos - 3), 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:3691")
            finally:
                self._quiet_sel = False
        # 只说结果：删了哪个（序号+文件名）、还剩多少或已空。
        if len(idxs) == 1 and names:
            msg = "已删除第 %d 项：%s。" % (first + 1, names[0])
        else:
            msg = "已删除 %d 项。" % len(idxs)
        msg += ("剩余 %d 项。" % left) if left else "列表为空。"
        self.set_status(msg, announce=True)

    def clear_queue(self):
        if self.executor.running:
            self.set_status("队列正在执行，请先停止。", announce=True)
            return
        if self.manager.count() == 0:
            self.set_status("列表为空。", announce=True)
            return
        n = self.manager.count()
        self.manager.clear()
        self.refresh_list()
        self._sync_controls()
        self.set_status("已清空 %d 项。列表为空。" % n, announce=True)

    def choose_mode(self, mode):
        """切换输出方式（files / merge）。不改变列表内容。"""
        if self.executor.running:
            self.set_status("正在执行，请先停止后再切换输出方式。", announce=True)
            return
        merge_on = (mode == "merge")
        ready = self.manager.mergeable_count()
        if merge_on and ready < 2:
            self.set_status("合并至少需要两个 TXT 或图片文件，当前只有 %d 个可合并文件。"
                            % ready, announce=True)
            self._set_radio(ID["mode_files"], True)
            self._set_radio(ID["mode_merge"], False)
            merge_on = False
        else:
            self._set_radio(ID["mode_files"], not merge_on)
            self._set_radio(ID["mode_merge"], merge_on)
        self.manager.settings["output_mode"] = "merge" if merge_on else "files"
        mq.save_settings(self.manager.settings)
        self._apply_page(0, keep_tab_focus=False)
        self.refresh_list()
        self._sync_controls()
        self._last_done_desc = ""
        if merge_on:
            self.set_status("已切换为合并输出：把列表中的 %d 个 TXT 或图片按当前顺序合成一本，"
                            "图片逐张识别文字，书名、作者与封面见下方设置。" % ready,
                            announce=True)
        else:
            self.set_status("已切换为逐个文件转换：每个文件输出一个结果，"
                            "多条文件依次执行。", announce=True)
        self.log_msg("[输出方式] " + ("合并为一个文件" if merge_on else "逐个文件转换"))

    # ---------------- 输出格式 ----------------
    def apply_format_all(self):
        fmt = self._combo_key(ID["fmt"])
        self.manager.set_all_format(fmt)
        self.refresh_list()
        self.set_status("全部任务格式已设为 %s。" % dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    def apply_format_selected(self):
        idxs = self._selected_indices()
        if not idxs:
            # 与「移除」入口区分，读屏用户能听出是哪个操作没做成。
            self.set_status("未选择任务。", announce=True)
            return
        fmt = self._combo_key(ID["fmt"])
        self.manager.set_format(idxs, fmt)
        self.refresh_list()
        self.set_status("已将 %d 项格式设为 %s。" % (len(idxs), fmt.upper()),
                        announce=True)

    def format_dialog(self):
        idxs = self._selected_indices()
        if len(idxs) != 1:
            self.set_status("请选择一项。", announce=True)
            return
        t = self.manager.get(idxs[0])
        if not t:
            return
        fmt = FormatDialog(self, t.fmt).run()
        if fmt:
            self.manager.set_format([idxs[0]], fmt)
            self.refresh_list()
            self.set_status("第 %d 项格式已设为 %s。" % (idxs[0] + 1, fmt.upper()),
                            announce=True)

    def set_default_format(self, fmt):
        self.manager.settings["format"] = fmt
        mq.save_settings(self.manager.settings)
        # 任务页的「输出格式」下拉框同步；原设置页下拉框已取消。
        win32gui.SendMessage(self.hwnds[ID["fmt"]], CB_SETCURSEL,
                             FORMAT_KEYS.index(fmt), 0)
        self.set_status("默认输出格式：" + dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    def set_queue_format(self, fmt):
        win32gui.SendMessage(self.hwnds[ID["fmt"]], CB_SETCURSEL,
                             FORMAT_KEYS.index(fmt), 0)
        self.manager.set_all_format(fmt)
        self.refresh_list()
        self.set_status("全部任务格式已设为 %s。" % dict(zip(FORMAT_KEYS, FORMAT_ITEMS))[fmt],
                        announce=True)

    # ---------------- EPUB 自检 ----------------
    def _confirm_epub_repair(self, fmt):
        """EPUB 转 EPUB 前体检：查出影响旁白朗读的结构问题就问用户是否修复。

        返回 False 只用于「用户点了取消」；其余情况一律继续转换。
        批量时只看第一本，避免几十本书逐个体检把界面卡住；文案里说明
        本次队列会统一按这个选择处理。
        """
        self.manager.epub_repair = False
        if str(fmt).lower() != "epub":
            return True
        same = [t for t in self.manager.tasks
                if str(t.fmt).lower() == "epub" and t.status == "pending"
                and Path(t.source).suffix.lower() == ".epub"]
        if not same:
            return True
        first = same[0]
        try:
            issues, info = core.epub_health(first.source)
        except Exception:
            return True
        if not issues:
            self.log_msg("[自检] %s 结构正常，按原书原样复制。" % Path(first.source).name)
            return True

        lines = ["检测到这本书有影响旁白朗读的结构问题：", "",
                 "《%s》" % Path(first.source).stem, ""]
        for it in issues:
            if it["key"] == "junk":
                lines.append("· 页脚/刊头套话 %d 行（约 %d 字）：每页都念「返回目录」、栏目名、出版日期、责编"
                             % (info["junk_lines"], info["junk_chars"]))
            elif it["key"] == "bad_link":
                lines.append("· 失效的「返回目录」链接 %d 处：旁白读到页尾点不动，会回头重读本页"
                             % it["count"])
            elif it["key"] == "fixed":
                lines.append("· 固定版式排版：旁白只能一页一页手动翻，不会连续读")
        lines += ["", "修复后会：",
                  "· 套话和死链全部去掉，读到页尾不会再重复",
                  "· 按文章重新分文件，生成目录，旁白能一路读下去、能跳章",
                  "· 图片一张不丢（这本 %d 张），正文一个字不少" % info["images"],
                  "", "代价：原书的精细版式（字号、分栏位置）不再保留，改成标准可重排排版。"]
        if len(same) > 1:
            lines += ["", "本次队列共 %d 本同类 EPUB，都按你的选择处理。" % len(same)]
        lines += ["", "点「是」：修复后再转换。", "点「否」：保持原样复制，问题仍然存在。"]

        ans = win32gui.MessageBox(self.hwnd, "\n".join(lines),
                                  "EPUB 自检", win32con.MB_YESNO | win32con.MB_ICONQUESTION)
        self.manager.epub_repair = (ans == win32con.IDYES)
        self.log_msg("[自检] %s：%s（%d 本按此处理）" % (
            Path(first.source).name, "修复" if ans == win32con.IDYES else "原样复制", len(same)))
        return True

    # ---------------- 队列控制 ----------------
    def start_queue(self, retry_only=False, auto=False):
        if self.executor.running:
            return
        self._apply_page(0, keep_tab_focus=False)
        self._merge_running = False
        if self._merge_checked() and not retry_only:
            self.start_merge()
            return
        fmt = self._combo_key(ID["fmt"])
        if any(t.fmt != fmt for t in self.manager.tasks):
            self.manager.set_all_format(fmt)
            self.refresh_list()
        st = self.manager.stats()
        if not (st.get("pending", 0) + st.get("encrypted", 0)) and not retry_only:
            self.set_status("列表中没有待处理的任务。", announce=True)
            return
        # EPUB 转 EPUB：先体检，有问题就问是否修复（批量只问一次）
        # 3.6.29：启动后自动续跑（auto）时不弹任何询问框，按原样继续。
        if not retry_only and not auto and not self._confirm_epub_repair(fmt):
            self.set_status("已取消：未开始转换。", announce=True)
            return
        self._last_done_desc = ""
        set_text(self.hwnds[ID["pct"]], "0%")
        self._begin_timing()
        self._set_detail("总计 -- 页｜总时长 --:--｜已用 00:00｜剩余 --:--")
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3878")
        if self.executor.start(retry_only=retry_only):
            if auto:
                self.set_status("已自动继续上次未完成的转换，共 %d 个文件。"
                                % self.manager.count(), announce=True)
                self.log_msg("[队列] 启动后自动继续上次未完成的转换，共 %d 个文件。"
                             % self.manager.count())
                self._sync_controls()
            else:
                self.set_status("已开始逐个转换，共 %d 个文件。" % self.manager.count(),
                                announce=True)
                self.log_msg("[队列] 开始逐个转换，共 %d 个文件。" % self.manager.count())
                self._sync_controls()
                self._park_focus_after_task_cmd()

    def _auto_resume_pending(self):
        """3.6.29：启动后自动继续上次未完成的转换（排队中 / 被中断的任务）。

        启动时由 NativeApp 记下队列里已存在的待处理任务（_resume_tids），
        窗口就绪后定时器触发这里：只要这些任务还在队列里且执行器空闲，就
        按用户上次的格式 / 输出设置自动开始转换；转换界面此时可能还没打开
        （套件模式在后台运行），进度照常显示在托盘与主界面工具栏上。
        """
        try:
            if self.executor.running:
                return
            tids = getattr(self, "_resume_tids", None) or set()
            if not tids:
                return
            self._resume_tids = None
            tasks = list(self.manager.tasks)
            if not any(t.tid in tids and t.status in ("pending", "encrypted")
                       for t in tasks):
                return
            self.start_queue(auto=True)
        except Exception:
            import traceback as _tb
            self._crash_log("[auto_resume] " + _tb.format_exc())

    # ---------------- 合并输出 ----------------
    def _merge_title(self):
        t = get_text(self.hwnds[ID["title"]]).strip()
        if not t:
            # 书名不允许为空：留空时恢复默认值并提示，不闷着用空标题
            t = merge.DEFAULT_TITLE
            set_text(self.hwnds[ID["title"]], t)
            self.set_status("书名为空，已恢复为「%s」。" % t, announce=True)
        return t

    def _default_merge_name(self):
        """合并输出的默认文件名：列表第一个来源文件名 + 「合并」。"""
        srcs = self.manager.merge_sources()
        if srcs:
            return merge.safe_filename(Path(srcs[0]).stem + "合并")
        return merge.DEFAULT_TITLE

    def _auto_fill_merge_name(self, force=False):
        """刷新输出文件名框：单文件用列表文件名，合并留空由用户填。

        单文件（列表 1 个文件，逐个输出）时：内容应为该文件在列表里看到的
        文件名（源文件 stem），用户可重命名；程序自动挪光标或增删文件时，
        若用户没亲手改过就同步回该文件名，改过就保留。
        合并模式：默认空白（不回填上一次输出的文件名/书名），用户想自定义
        再自己填；留空点「开始合并」会自动用默认名（第一个文件名+「合并」）。
        force=True 只在开始合并那一刻调用，把空框补成实际要输出的名字。
        """
        h = self.hwnds.get(ID["merge_name"])
        if not h:
            return
        if getattr(self, "_name_edited", False):
            # 用户亲手填过：保留，任何时候都不覆盖
            return
        self._name_setting = True
        try:
            if not self._merge_checked() and self.manager.count() == 1:
                # 单文件输出：用列表里那个文件的文件名（源 stem）
                tasks = self.manager.snapshot()
                if tasks:
                    name = merge.safe_filename(Path(tasks[0].source).stem)
                    if get_text(h).strip() != name:
                        set_text(h, name)
                return
            if force and not get_text(h).strip():
                set_text(h, self._default_merge_name())
            elif not force and get_text(h).strip():
                # 列表变动（增删、排序、格式变化）且用户没填过：回到空白
                set_text(h, "")
        finally:
            self._name_setting = False

    def _on_name_changed(self, h):
        """输出文件名被用户改动：记住，不再自动回填默认名。

        输入过程中不改写文本：中文输入法组字期间改写会把组字串打断。
        非法字符在执行前统一清洗，并把清洗后的名字写回框里。
        合并模式：写入 settings["merge_name"]，供 start_merge 使用。
        单文件模式（列表 1 个文件）：写入该任务的 out_name，convert 单文件
        时用 out_name or stem 决定输出名——这样用户重命名真的生效。
        """
        if getattr(self, "_name_setting", False):
            return
        raw = get_text(h).strip()
        self._name_edited = True
        if not self._merge_checked() and self.manager.count() == 1:
            tasks = self.manager.snapshot()
            if tasks:
                tasks[0].out_name = raw
                self.manager.save()
            return
        self.manager.settings["merge_name"] = raw
        self.manager.settings["merge_name_edited"] = True

    def _merge_filename(self):
        h = self.hwnds.get(ID["merge_name"])
        raw = get_text(h).strip() if h else ""
        return merge.safe_filename(raw or self._default_merge_name())

    def _merge_spec(self):
        sources = self.manager.merge_sources()
        fmt = self._combo_key(ID["fmt"])
        image_only = self._image_only_list()
        # 图片没有内嵌书名/作者元数据：用输出文件名当书名，作者留空，
        # 不读隐藏框里可能残留的上一次合并设置。
        title = self._merge_filename() if image_only else self._merge_title()
        out_dir = self.manager.out_dir()
        # 输出扩展名必须按格式表取：docx_tpl 的输出是 .docx，不是 .docx_tpl；
        # pdf_layout 也是 .pdf。用 fmt 直接拼扩展名会让 Calibre / Word 导出报
        # 「No plugin to handle output format: docx_tpl」这类错误。
        ext = core.OUTPUT_EXT.get(fmt, fmt)
        out_path = Path(out_dir) / (self._merge_filename() + ext)
        return {
            "sources": sources,
            "out_path": str(out_path),
            "fmt": fmt,
            "title": title,
            "author": "" if image_only else get_text(self.hwnds[ID["author"]]).strip(),
            "split_mode": self._split_mode(),
            "cover_mode": self._cover_mode(),
            "cover_path": get_text(self.hwnds[ID["coverpath"]]).strip(),
        }

    def start_merge(self):
        sources = self.manager.merge_sources()
        if len(sources) < 2:
            self.set_status("合并至少需要两个 TXT 或图片文件，当前只有 %d 个。"
                            % len(sources), announce=True)
            self._sync_controls()
            return
        # 文件名留空时回填默认名；有非法字符时清洗后写回，
        # 保证界面显示与实际输出的文件一致。
        if not get_text(self.hwnds[ID["merge_name"]]).strip():
            self._name_edited = False
            self._auto_fill_merge_name(force=True)
        clean_name = self._merge_filename()
        if get_text(self.hwnds[ID["merge_name"]]).strip() != clean_name:
            self._name_setting = True
            try:
                set_text(self.hwnds[ID["merge_name"]], clean_name)
            finally:
                self._name_setting = False
        spec = self._merge_spec()
        self._save_merge_settings()
        target = Path(spec["out_path"])
        if target.exists():
            ans = win32gui.MessageBox(
                self.hwnd, "输出文件已存在：\n%s\n\n是否覆盖？" % target.name,
                "合并输出", win32con.MB_YESNO | win32con.MB_ICONQUESTION)
            if ans != win32con.IDYES:
                self.set_status("已取消合并：目标文件已存在，未覆盖。", announce=True)
                return
        skipped = self.manager.unmergeable_count()
        self._last_done_desc = ""
        set_text(self.hwnds[ID["pct"]], "0%")
        set_text(self.hwnds[ID["detail"]], "总计 -- 页｜已用 --:--｜剩余 --:--")
        try:
            a11y.set_progress(self.hwnds[ID["progress"]], 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4023")
        self._begin_timing()
        self._set_detail("总计 -- 页｜总时长 --:--｜已用 00:00｜剩余 --:--")
        if self.executor.start_merge(spec):
            msg = "已开始合并 %d 个文件为《%s》" % (len(sources), spec["title"])
            if skipped:
                msg += "，%d 个不支持合并的文件跳过" % skipped
            # 真正的「开跑」播报交给 merge_begin 事件，这里只写状态栏，
            # 否则同一句开场白会连读两遍。
            self.set_status(msg + "。", announce=False)
            self.log_msg("[合并] " + msg)
            self._sync_controls()
            self._park_focus_after_task_cmd()

    def pause_queue(self):
        self.executor.pause()
        self.set_status("队列已暂停。", announce=True)
        self.log_msg("[状态] 队列已暂停")
        self._sync_controls()
        self._park_focus_after_task_cmd()

    def resume_queue(self):
        self.executor.resume()
        self.set_status("队列已继续。", announce=True)
        self.log_msg("[状态] 队列已继续")
        self._sync_controls()
        self._park_focus_after_task_cmd()

    def stop_queue(self):
        self.executor.stop()
        self.set_status("正在停止当前任务，尚未开始的任务已取消。", announce=True)
        self.log_msg("[状态] 已请求停止，未开始任务已取消")
        self._sync_controls()
        self._park_focus_after_task_cmd()

    def cancel_pending(self):
        self.executor.cancel_pending()
        self.set_status("尚未开始的任务已取消，当前任务继续执行。", announce=True)
        self.log_msg("[状态] 已取消未开始任务")
        self._sync_controls()
        self._park_focus_after_task_cmd()

    # 任务控制按钮：开始 / 暂停 / 继续 / 停止 / 取消 / 重试。这些按钮上按
    # 空格或回车会直接触发对应操作，所以命令执行后不能把焦点留在上面。
    _TASK_BTN_KEYS = ("go", "pause", "resume", "stop", "cancel", "retry")

    def _park_focus_after_task_cmd(self):
        """执行任务控制命令后，把焦点从任务控制按钮收回主窗口本身。

        3.6.25：点「开始转换」后该按钮立即置灰，系统会把焦点顺延给相邻的
        「暂停」「继续」「停止」「取消」；用户接下来按空格（或回车）就会
        误触暂停甚至终止整个任务。这里在命令执行完、按钮状态同步完后，
        只要焦点还停在任务控制按钮上、或落在已置灰/隐藏的控件上，就显式
        SetFocus 回主窗口：此时空格/回车不触发任何任务控制，用户必须按
        Tab 主动切到「暂停」「停止」等按钮后再按键才生效。
        焦点本来就在列表、输入框等其他可用控件上时不动它。
        """
        try:
            hwnd = getattr(self, "hwnd", 0)
            if not hwnd:
                return
            f = win32gui.GetFocus() or 0
            if f == hwnd:
                return
            if f and win32gui.IsChild(hwnd, f):
                cid = win32gui.GetDlgCtrlID(f)
                watch = {ID[k] for k in _NativeQueueOpsMixin._TASK_BTN_KEYS
                         if k in ID}
                if (cid not in watch and win32gui.IsWindowEnabled(f)
                        and win32gui.IsWindowVisible(f)):
                    return
            elif win32gui.GetForegroundWindow() != hwnd:
                # 焦点为 0 或在别的程序窗口上：不抢。
                return
            # 3.6.28：走到这里说明焦点还在任务按钮上、落在已置灰控件上，或者
            # 按钮隐藏后焦点跑出了本窗口（套件模式下会掉回被隐藏的阅读器正文，
            # 导致转换界面上下光标和 Tab 全都不响应）。统一显式拉回本窗口。
            win32gui.SetFocus(hwnd)
            self._focus_cid = 0
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_queueops.py:_park_focus_after_task_cmd")

    def retry_failed(self):
        if self.executor.running:
            return
        if not self.manager.stats().get("failed", 0):
            self.set_status("队列中没有失败任务。", announce=True)
            return
        self.log_msg("[队列] 重试失败任务")
        self.start_queue(retry_only=True)
