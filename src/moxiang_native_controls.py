# -*- coding: utf-8 -*-
"""转换窗口「控件同步合并布局与封面预览」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 16 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 20 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('COVERABLE_KEYS', 'EVENT_OBJECT_HIDE', 'EVENT_OBJECT_NAMECHANGE', 'EVENT_OBJECT_SHOW', 'EVENT_OBJECT_STATECHANGE', 'ID', 'Path', 'STM_SETIMAGE', '_diag', 'core', 'ctypes', 'get_text', 'merge', 'mq', 'notify_a11y', 'set_text', 'traceback', 'u32', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（控件同步合并布局与封面预览 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeControlsMixin:
    """被搬移的 16 个方法（self 仍为 NativeApp 实例）。"""


    def _enable(self, cid, on):
        """按条件置灰/恢复控件，并把状态变化通知读屏（读屏会读「不可用」）。"""
        h = self.hwnds.get(cid)
        if not h:
            return
        try:
            if bool(win32gui.IsWindowEnabled(h)) != bool(on):
                win32gui.EnableWindow(h, 1 if on else 0)
                notify_a11y(h, EVENT_OBJECT_STATECHANGE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:2928")

    def _merge_checked(self):
        return self._radio_checked(ID["mode_merge"])

    def _radio_enabled(self, cid):
        """当前模式是否可用：被置灰（单本模式下的「按文件分章」）或隐藏时
        不能当作真实选择，否则残留的选中态会让 _split_mode 误判成按文件分章，
        TXT→EPUB 就会切错章节规则。"""
        h = self.hwnds.get(cid)
        if not h:
            return False
        try:
            return bool(win32gui.IsWindowEnabled(h)) and bool(win32gui.IsWindowVisible(h))
        except Exception:
            return True

    def _split_mode(self):
        # 只在可用且可见的选项上判断：单本模式「按文件分章」被置灰，
        # 残留的 checked 不能让它成为真实选择，必须回退到按内置规则。
        if self._radio_enabled(ID["split_file"]) and self._radio_checked(ID["split_file"]):
            return merge.SPLIT_FILE
        return merge.SPLIT_RULE

    def _cover_mode(self):
        if self._radio_checked(ID["cover_image"]):
            return merge.COVER_IMAGE
        if self._radio_checked(ID["cover_first"]):
            return merge.COVER_FIRST
        return merge.COVER_NONE

    def _sync_controls(self):
        has = self.manager.count() > 0
        # 线程已经结束却还标着「正在转换」时按已结束算：否则列表、添加、
        # 格式全被置灰，进度停在 100% 又什么都点不了（用户反馈的就是这个）。
        running = self.executor.running and not self.executor.is_stuck()
        # 3.6.28：已点击停止、执行线程还在收尾时进入「正在停止」状态。
        # 暂停 / 继续 / 停止 / 取消立即置灰，停止按钮文字改为「正在停止…」，
        # 不再出现点了停止按钮却看不出任何变化、像卡住一样的情况。
        stopping = bool(running and getattr(self.executor, "stop_requested", False))
        st = self.manager.stats()
        pending = st.get("pending", 0) + st.get("encrypted", 0)
        failed = st.get("failed", 0)
        # 队列中有待处理任务或正在执行时显示控制按钮；全部结束后隐藏，
        # 仅在存在失败项时保留「重试失败项」。
        active = bool(running or pending or st.get("running", 0))
        show = {ID["go"]: has and active, ID["pause"]: has and active,
                ID["resume"]: has and active, ID["stop"]: has and active,
                ID["cancel"]: has and active,
                ID["retry"]: has and failed > 0 and not running}
        for cid, on in show.items():
            h = self.hwnds[cid]
            was = win32gui.IsWindowVisible(h)
            win32gui.ShowWindow(h, win32con.SW_SHOW if on else win32con.SW_HIDE)
            if bool(was) != bool(on):
                notify_a11y(h, EVENT_OBJECT_SHOW if on else EVENT_OBJECT_HIDE)
                notify_a11y(h, EVENT_OBJECT_STATECHANGE)
        en = {ID["go"]: has and not running and pending > 0,
              ID["pause"]: running and not stopping and not self.executor.paused,
              ID["resume"]: running and not stopping and self.executor.paused,
              ID["stop"]: running and not stopping,
              ID["cancel"]: running and not stopping and pending > 0,
              ID["retry"]: not running and failed > 0}
        for cid, on in en.items():
            try:
                win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
                notify_a11y(self.hwnds[cid], EVENT_OBJECT_STATECHANGE)
            except Exception:
                pass
        try:
            set_text(self.hwnds[ID["stop"]], "正在停止…" if stopping else "停止")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_native_controls.py:sync_stop_text")

        # 转换中禁止改动列表与参数：这些控件一并置灰，避免中途改顺序
        # 或改书名，导致输出与界面显示不一致。
        editable = not running
        for cid in (ID["queue"], ID["up"], ID["down"], ID["add_files"],
                    ID["add_folder"], ID["remove"], ID["clear"],                     ID["proofread"],
                    ID["phone_connect"],
                    ID["mode_files"], ID["mode_merge"], ID["out"],
                    ID["pickout"], ID["fmt"]):
            self._enable(cid, editable)

        # 合并至少要有两个可合并的 TXT 或图片：不足时置灰并切回逐个转换
        ready = self.manager.mergeable_count()
        can_merge = ready >= 2
        self._enable(ID["mode_merge"], can_merge and editable)
        if not can_merge and self._merge_checked():
            self._set_radio(ID["mode_files"], True)
            self._set_radio(ID["mode_merge"], False)
            self.set_status("可合并的 TXT 或图片不足两个，已切回逐个文件转换。",
                            announce=True)

        merge_on = self._merge_checked()
        set_text(self.hwnds[ID["go"]], "开始合并" if merge_on else "开始转换")
        self._sync_merge_controls()
        # 菜单项的灰化状态与按钮行同步，避免菜单可执行但界面按钮不可执行。
        if not getattr(self, "_menu_active", False):
            self._refresh_menus()
        # 托盘右键菜单的「暂停/继续」文案与灰显跟着运行状态实时切换
        t = getattr(self, "tray", None)
        if t is not None:
            try:
                t.set_state(running, self.executor.paused)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:3026")

    def is_conversion_active(self):
        """3.6.27：是否还有转换/合并任务正在进行（暂停中也算进行中）。

        与 _sync_controls 同一判定口径：执行器仍在跑且不是「线程结束却未收尾」
        的假运行状态。供退出确认（Alt+F4、托盘退出、文件→退出）与网页接口用。
        """
        try:
            ex = getattr(self, "executor", None)
            if ex is None:
                return False
            return bool(ex.running and not ex.is_stuck())
        except Exception:
            return False

    def _confirm_exit_while_converting(self):
        """3.6.27：转换任务进行中退出：原生确认框（读屏可直接朗读，默认「否」）。"""
        try:
            # 3.6.29：文案精简——只说明正在转换什么、强制退出会中断、
            # 下次启动后会继续（启动时自动续跑队列中的未完成任务）。
            name = str(getattr(self, "_tray_name", "") or "").strip()
            if name:
                what = "正在转换《%s》。" % name
            else:
                what = "正在转换。"
            msg = (what + "\n\n"
                   "强制退出会中断当前转换，下次启动后会继续。\n\n"
                   "确定要退出吗？")
            r = win32gui.MessageBox(
                self.hwnd, msg, "墨香电子书",
                win32con.MB_YESNO | win32con.MB_ICONQUESTION |
                win32con.MB_DEFBUTTON2 | win32con.MB_SETFOREGROUND)
            return r == win32con.IDYES
        except Exception:
            return True

    def _record_shift_rows(self):
        """登记「整行上移」涉及的控件。位置由 _reflow 统一按设计坐标算。"""
        self._shift_ids = {
            ID["name_lab"], ID["merge_name"], ID["name_hint"], ID["tip"],
            ID["fmt_lab"], ID["fmt"], ID["out_lab"], ID["out"],
            ID["pickout"], ID["openout"], ID["go"], ID["pause"], ID["resume"],
            ID["stop"], ID["cancel"], ID["retry"],
            ID["progress"], ID["pct"], ID["detail"], ID["status"],
            ID["tasksum"]}
        # 能拉伸的控件与右对齐、底部吸附：窗口放大时内容跟着铺开，
        # 不再出现「控件挤在左上角、右下角一大片空白」的老式固定界面。
        self._grow_w = {ID["tab"], ID["queue"], ID["tip"], ID["out"],
                        ID["progress"], ID["detail"], ID["status"],
                        ID["tasksum"],
                        ID["log"]}
        self._grow_h = {ID["queue"], ID["log"]}
        self._list_h = (self._geom.get(ID["queue"]) or (0, 0, 0, 196))[3]
        self._right_x = {ID["pickout"], ID["openout"], ID["pct"]}
        # 列表以下的整段（按钮行、三组单选、书名作者、封面、格式、进度、状态）
        # 一起做「底部吸附」：窗口变矮时它们整体上移，只压缩上面的列表，
        # 顺序与间距保持不变。只把进度和状态吸附会出现进度跑到按钮上方。
        self._anchor_b = {cid for cid, (x, y, w, h) in self._geom.items()
                          if y >= 256 and cid not in (ID["log"],)}
        # 选项卡条与强调条固定在客户区顶部：窗口变矮出现滚动条后，标签条
        # 必须像标题栏一样定住。否则滚一下标签就跑到客户区外面，页面里的
        # 编辑框正好盖在原来的位置上——用鼠标点「标签」实际点进编辑框，
        # 用键盘切页时焦点还停在看不见的标签上，读屏用户会以为被编辑框锁死。
        self._pin_ids = {ID["tab"], ID["tabbar"]}

    def _image_only_list(self):
        """列表里是否全是图片（照片 / 扫描图）。

        图片本身只是一页画面，没有内嵌书名、作者，也没有「封面」这个
        概念；把封面图片、作者、书名这些填写项留给图片任务，用户填了也
        不会写进结果，反而会以为程序出错。这类入口整块隐藏，Tab 也切不到。
        """
        tasks = self.manager.snapshot()
        if not tasks:
            return False
        return all(Path(t.source).suffix.lower() in core.IMAGE_INPUT_EXTS
                   for t in tasks)

    def _layout_meta_visibility(self, txt=None, merge_on=None, fmt=None,
                                image_only=None):
        """按输出格式、输出方式与输入类型决定参数入口是否存在。

        TXT 没有作者、章节和封面，这些入口整块隐藏，Tab 也切不到；
        不支持封面的格式（PDF 图文重排 / PDF 原版式 / Word 样式模板）
        只隐藏封面组，书名作者与章节划分仍然可用——导出 PDF 或 Word
        时填书名照样有意义。列表全是图片时同样隐藏封面与书名作者：
        图片没有封面也没有元数据，但章节划分是输出排版规则，仍然保留。
        EPUB、AZW3、MOBI 等支持封面的格式切换回来后自动恢复。
        输出文件名只在合并模式有意义，逐个文件转换时隐藏。
        """
        if not getattr(self, "_shift_ids", None):
            return
        if txt is None:
            txt = (self._combo_key(ID["fmt"]) == "txt")
        if merge_on is None:
            merge_on = self._merge_checked()
        if fmt is None:
            fmt = self._combo_key(ID["fmt"])
        if image_only is None:
            image_only = self._image_only_list()
        # 封面组在「输出格式不支持封面」时整块隐藏：TXT 属于此列，
        # PDF 图文重排 / 原版式 / Word 样式模板的写出函数也没有封面参数，
        # 留着选项用户勾了也不生效，不如不给。
        no_cover = txt or image_only or (fmt not in COVERABLE_KEYS)
        hide = set()
        if txt:
            hide.update((ID["title_lab"], ID["title"],
                         ID["author_lab"], ID["author"],
                         ID["split_box"], ID["split_rule"], ID["split_file"]))
        if image_only:
            # 章节划分仍然可用（它决定输出怎么分章，与源文件有无元数据无关）
            hide.update((ID["title_lab"], ID["title"],
                         ID["author_lab"], ID["author"]))
        if no_cover:
            hide.update((ID["cover_box"], ID["cover_none"], ID["cover_image"],
                         ID["cover_first"], ID["coverpath_lab"],
                         ID["coverpath"], ID["pickcover"],
                         ID["coverprev"], ID["cover_hint"]))
        if not merge_on:
            # 单文件（逐个）转换：每个文件用各自源文件名作书名/输出名，
            # 不需要统一的「书名」「作者」框——填了也不会生效（convert 不读），
            # 留着只会显示上次合并的书名误导人。整块隐藏。
            hide.update((ID["title_lab"], ID["title"],
                         ID["author_lab"], ID["author"]))
            # 列表只有 1 个文件时保留「输出文件名」框：内容为该文件在列表里
            # 看到的文件名，用户可重命名（改后写进该任务的 out_name）；
            # 多个文件排队输出时各自用自己文件名，不需要统一文件名框。
            if self.manager.count() != 1:
                hide.update((ID["name_lab"], ID["merge_name"], ID["name_hint"]))
        if self._cur_page != 0:
            return
        hidden_hwnds = []
        for cid in (ID["title_lab"], ID["title"],
                    ID["author_lab"], ID["author"], ID["split_box"],
                    ID["split_rule"], ID["split_file"], ID["cover_box"],
                    ID["cover_none"], ID["cover_image"], ID["cover_first"],
                    ID["coverpath_lab"], ID["coverpath"], ID["pickcover"],
                    ID["coverprev"], ID["cover_hint"],
                    ID["name_lab"], ID["merge_name"], ID["name_hint"]):
            h = self.hwnds.get(cid)
            if not h:
                continue
            want = cid not in hide
            if bool(win32gui.IsWindowVisible(h)) != want:
                win32gui.ShowWindow(h, win32con.SW_SHOW if want else win32con.SW_HIDE)
            if not want:
                hidden_hwnds.append(h)
        # 焦点若停在刚隐藏的控件上，按 Tab 顺序前移到输出格式下拉。
        try:
            if win32gui.GetFocus() in hidden_hwnds:
                self._focus(ID["fmt"])
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3142")
        # 封面组整块不存在时，把下面的行整体上移，避免大片空白。
        # 不只 TXT：PDF 等不支持封面的格式同样要上移。
        shift = self.TXT_HIDE_SHIFT if no_cover else 0
        if getattr(self, "_row_shift", 0) != shift:
            self._row_shift = shift
            self._reflow()

    def _sync_merge_controls(self):
        """合并参数区的可用性与可见性：不支持的入口整块隐藏，不参与的置灰。

        书名、作者、章节规则（内置规则）与封面在单本转换时同样有意义：
        单本导 EPUB 也要能填作者、按内置规则分章、设封面，所以只要不是
        TXT 就可用，不绑在合并模式上。
        「按文件分章」只在合并时有意义（单本是按文件逐个转换，没有
        「每个文件成一章」的概念），单本时置灰。
        封面只在支持封面的输出格式（EPUB 及 Calibre 系列）下提供：TXT、
        PDF 图文重排 / 原版式 / Word 样式模板的写出函数没有封面参数，
        勾了也不生效，因此整组隐藏。
        合并输出文件名只在合并模式有意义，逐个文件转换时隐藏。
        """
        merge_on = self._merge_checked()
        running = self.executor.running
        fmt = self._combo_key(ID["fmt"])
        txt = (fmt == "txt")
        image_only = self._image_only_list()
        meta_on = (not txt) and not running
        # 图片没有书名/作者/封面元数据：这些框隐藏并置灰，避免残留值被写入
        meta_edit_on = meta_on and not image_only
        # 封面只在支持封面的输出格式（EPUB + Calibre 系列）且不是纯图片输入时提供
        cover_on = meta_edit_on and (fmt in COVERABLE_KEYS)
        split_file_on = meta_on and merge_on
        self._layout_meta_visibility(txt=txt, merge_on=merge_on, fmt=fmt,
                                    image_only=image_only)
        self._enable(ID["title"], meta_edit_on)
        self._enable(ID["author"], meta_edit_on)
        self._enable(ID["split_rule"], meta_on)
        self._enable(ID["split_file"], split_file_on)
        # 「按文件分章」被置灰时（单本模式）若残留选中态，自动切回「按内置
        # 规则」，否则界面显示与实际分章方式（_split_mode 只看可用项）不一致，
        # 用户看到选中了「按文件分章」但实际按内置规则分章。
        if (not split_file_on and self._radio_checked(ID["split_file"])
                and self._radio_enabled(ID["split_rule"])):
            self._set_radio(ID["split_file"], False)
            self._set_radio(ID["split_rule"], True)
        for cid in (ID["cover_none"], ID["cover_image"], ID["cover_first"]):
            self._enable(cid, cover_on)
        img = cover_on and self._radio_checked(ID["cover_image"])
        self._enable(ID["coverpath"], img)
        self._enable(ID["pickcover"], img)
        # 封面被整体隐藏（格式不支持）时，若残留选中「使用图片/首页」，
        # 自动切回「无封面」，否则 _cover_mode 会返回一个无效封面模式。
        if not cover_on and not self._radio_checked(ID["cover_none"]):
            self._set_radio(ID["cover_none"], True)
            self._set_radio(ID["cover_image"], False)
            self._set_radio(ID["cover_first"], False)
        # 输出文件名框：合并模式始终启用；单文件且列表只有 1 个文件时也启用
        # （用户可重命名该文件的输出名），多文件排队输出时隐藏且不用。
        name_on = (merge_on and not running) or (not merge_on and self.manager.count() == 1)
        self._enable(ID["merge_name"], name_on)

        ready = self.manager.mergeable_count()
        total = self.manager.count()
        skip = total - ready
        if not merge_on:
            tip = ("当前为逐个文件转换：每个文件输出一个结果，文件名沿用各自的原名；"
                   "要合并成一本书，请选「合并为一个文件后转换」。")
        elif total < 2:
            tip = "合并至少需要两个 TXT 或图片文件，当前不足，合并选项已置灰。"
        elif txt:
            tip = ("输出 TXT 没有书名、作者、章节和封面，这些入口已隐藏；"
                   "可合并 %d 个 TXT 或图片" % ready + ("，另有 %d 个不支持合并的文件会被跳过。" % skip
                                                 if skip else "。"))
        else:
            tip = ("可合并 %d 个 TXT 或图片" % ready
                   + ("，另有 %d 个不支持合并的文件会被跳过。" % skip if skip else "。")
                   + " 按列表当前顺序合并，图片逐张识别并即时写出，"
                     "可用拖拽或上移下移调整。")
        # 纯图片列表的说明在任何输出方式/格式下都追加，读屏用户切到提示
        # 行就能知道「为什么封面和作者不见了、格式却还能任选」。
        if image_only:
            tip += ("列表全是图片：图片本身没有封面、书名和作者，这些填写项已隐藏；"
                    "输出格式仍可任选全部格式，图片逐张识别并即时写出。")
        if get_text(self.hwnds[ID["tip"]]) != tip:
            set_text(self.hwnds[ID["tip"]], tip)
            notify_a11y(self.hwnds[ID["tip"]], EVENT_OBJECT_NAMECHANGE)
        # 组的可用状态会影响系统对 Tab 停靠的处理，这里顺手校正组边界位
        self._fix_radio_group(ID["mode_files"], (ID["mode_merge"],))
        self._fix_radio_group(ID["split_rule"], (ID["split_file"],))
        self._fix_radio_group(ID["cover_none"],
                              (ID["cover_image"], ID["cover_first"]))

    def _on_split_changed(self, kind):
        if kind == "file":
            self.set_status("章节划分：按文件分章，每个文件成一章，章名是序号加文件名，"
                            "顺序与列表一致，读一个文件写一章。", announce=True)
        else:
            self.set_status("章节划分：按内置规则识别章节，先把全部文件合并成一整篇，"
                            "再统一识别「第一章」等标题分章。", announce=True)

    def _on_cover_changed(self, kind):
        if kind == "image":
            path = get_text(self.hwnds[ID["coverpath"]]).strip()
            if not path or not Path(path).is_file():
                path = self.pick_cover()
                if not path:
                    # 取消选择时回到「无封面」，不让单选停在一个空选项上
                    self._set_radio(ID["cover_none"], True)
                    self._set_radio(ID["cover_image"], False)
                    self.set_status("未选择封面图片，封面为无封面。", announce=True)
            else:
                self._update_cover_preview(path)
        elif kind == "first":
            self._clear_cover_preview()
            self.set_status("封面：使用正文首页。", announce=True)
        else:
            self._clear_cover_preview()
            self.set_status("封面：无封面。", announce=True)
        self._sync_merge_controls()

    def _get_open_image(self, title):
        """单选图片文件（封面）：与 core 图片格式表同步。"""
        _imgs = ";".join("*" + e for e in core.IMAGE_INPUT_EXTS
                         if e in (".jpg", ".jpeg", ".jpe", ".jfif", ".png",
                                  ".webp", ".bmp", ".gif", ".tif", ".tiff"))
        filt = ("图片文件\0%s\0" % _imgs + "所有文件\0*.*\0\0")
        ofn = self._openfilename(title, filt)
        if ofn is None:
            return ""
        return ofn

    def pick_cover(self, silent=False):
        path = self._get_open_image("选择封面图片")
        if not path:
            return ""
        set_text(self.hwnds[ID["coverpath"]], path)
        self._set_radio(ID["cover_none"], False)
        self._set_radio(ID["cover_image"], True)
        self._set_radio(ID["cover_first"], False)
        self._update_cover_preview(path)
        self._sync_merge_controls()
        return path

    def _clear_cover_preview(self):
        h = self.hwnds.get(ID["coverprev"])
        if not h:
            return
        try:
            old = u32.SendMessageW(h, STM_SETIMAGE, 0, 0)
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:3295")

    def _update_cover_preview(self, path, announce=True):
        """校验封面并显示缩略图；不合格时说明原因并按无封面处理。"""
        try:
            im = merge.load_cover(path)
        except merge.CoverError as e:
            self._clear_cover_preview()
            self._set_radio(ID["cover_none"], True)
            self._set_radio(ID["cover_image"], False)
            self.set_status("封面不可用：%s。将按无封面输出。" % e, announce=True)
            self.log_msg("[封面] 不可用：%s（%s）" % (e, Path(path).name))
            return False
        except Exception as e:
            self._clear_cover_preview()
            self.set_status("封面处理失败：%s。将按无封面输出。" % str(e)[:80],
                            announce=True)
            return False
        desc = merge.describe_cover(path, im)
        try:
            from PIL import Image
            tw, th = 64, 66
            thumb = im.convert("RGB")
            thumb.thumbnail((tw, th))
            bg = Image.new("RGB", (tw, th), "white")
            bg.paste(thumb, ((tw - thumb.width) // 2, (th - thumb.height) // 2))
            # LoadImage 只认 BMP/ICO，PNG 会返回空句柄，缩略图存 BMP
            out = mq.DATA_DIR / "cover_thumb.bmp"
            out.parent.mkdir(parents=True, exist_ok=True)
            bg.save(str(out), "BMP")
            hbmp = u32.LoadImageW(None, str(out), 0, tw, th, 0x10)
            if not hbmp:
                self._crash_log("[cover preview] LoadImage 失败：%s" % out)
            h = self.hwnds[ID["coverprev"]]
            old = u32.SendMessageW(h, STM_SETIMAGE, 0, hbmp or 0)
            if old:
                ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
        except Exception as e:
            self._crash_log("[cover preview] " + traceback.format_exc())
        # 缩略图旁边必须给出可读的文字描述：文件名、像素、长宽比
        self.set_acc(ID["coverprev"], name=desc, help_text=desc + "，缩略预览")
        notify_a11y(self.hwnds[ID["coverprev"]], EVENT_OBJECT_NAMECHANGE)
        if announce:
            self.set_status(desc + "，已设为封面。", announce=True)
        return True
