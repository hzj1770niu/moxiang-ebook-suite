# -*- coding: utf-8 -*-
"""阅读窗口「书签笔记统计与书架收藏」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 16 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 15 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('EM_SCROLLCARET', 'EVENT_OBJECT_FOCUS', 'ID', 'Path', '_diag', 'data', 'get_text', 'notify_a11y', 'os', 'rich_get_sel', 'rich_set_sel', 'time', 'ui', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字（书签笔记统计与书架收藏 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderNotesMixin:
    """被搬移的 16 个方法（self 仍为 ReaderApp 实例）。"""


    def _text_len(self):
        return win32gui.SendMessage(self.hwnds[ID["rich"]],
                                    win32con.WM_GETTEXTLENGTH, 0, 0)

    def goto_position(self, pos):
        rich = self.hwnds[ID["rich"]]
        n = self._text_len()
        pos = max(0, min(int(pos), n))
        rich_set_sel(rich, pos, pos)
        win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
        win32gui.SetFocus(rich)
        # 焦点交给正文时主动通知，与打开文档、Tab 轮转保持一致。
        notify_a11y(rich, EVENT_OBJECT_FOCUS)
        self._status("已跳到第 %d 字（共 %d 字）。" % (pos, n))
        return pos

    def _save_current_position(self):
        if not self.current_path or self.loading:
            return
        try:
            start, end = rich_get_sel(self.hwnds[ID["rich"]])
            pos = end if end > start else start
            data.save_position(self.current_path, pos)
            # 顺手记下「上一次退出的书」：与阅读位置同一时刻落盘，
            # 下次启动时开关打开就能回到这本书、这个位置。
            p = str(self.current_path)
            if self.settings.get("last_book") != p:
                self.settings["last_book"] = p
                try:
                    data.save_settings(self.settings)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:4863")
            # 同步书库进度百分比（读屏可读「已阅读百分之多少」）；
            # 读到末尾（>=99%）自动标为已读。
            total = self._text_len()
            if total > 0:
                pct = int(round(pos * 100.0 / total))
                data.set_book_percent(self.current_path, pct)
                # 书库里的书与网页端（书库 / 书签入口）共用一个进度：
                # 统一按正文比例写一份，网页端按块数换算后接着读。
                # 不在书库的书（含网页浏览磁盘打开的书）不参与共享。
                if pos > 0:
                    try:
                        data.set_shared_progress(self.current_path,
                                                 pos * 1.0 / total, "pc")
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_reader.py:4878")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4880")

    # ---------------- 书签 ----------------
    def add_bookmark_here(self):
        if not self.current_path:
            self._status("请先打开一本书，再添加书签。")
            return
        rich = self.hwnds[ID["rich"]]
        sel = win32gui.SendMessage(rich, win32con.EM_GETSEL, 0, 0)
        pos = sel & 0xFFFF
        txt = get_text(rich).replace("\r", " ").replace("\n", " ")
        label = txt[max(0, pos - 8):pos + 26].strip() or "（无文字）"
        added, count = data.add_bookmark(self.current_path, pos, label)
        self._refresh_menus()
        self._status("%s书签：第 %d 字「%s」，本书共 %d 个书签。"
                     % ("已添加" if added else "已更新", pos, label[:20], count))

    def show_bookmarks(self):
        items = data.all_bookmarks()
        if not items:
            self._status("还没有书签。按 Ctrl+D 在当前位置添加。")
            return
        ui.ListDialog(self, data.APP_NAME + " - 书签管理", items, "bookmark").run()
        self._refresh_menus()

    # ---------------- 学习笔记 / 摘录 / 阅读统计 ----------------
    def _selected_quote(self):
        """返回 (起点, 终点, 选中文字)；没有选区时朗读提示并返回 None。

        只读取 RichEdit 原生选区（EM_GETSEL 的长文档形式），既不设置也不
        清除选区，鼠标拖选、Shift+方向键、Ctrl+A 的行为完全不变。
        """
        if not self.current_path:
            self._say("请先打开一本书，再使用笔记功能。")
            return None
        rich = self.hwnds[ID["rich"]]
        start, end = rich_get_sel(rich)
        if end <= start:
            self._say("请先用鼠标拖选，或在正文里按住 Shift 加方向键选中一段文字，"
                      "再按 Ctrl+N 写笔记、Ctrl+J 摘录。")
            return None
        full = get_text(rich)
        quote = full[start:end].strip()
        if not quote:
            self._say("选中的区域没有文字，请重新选择。")
            return None
        return start, end, quote[:4000]

    def note_on_selection(self):
        got = self._selected_quote()
        if not got:
            return
        start, end, quote = got
        dlg = ui.NoteEditDialog(self, quote, "",
                                data.APP_NAME + " - 写笔记")
        dlg.run()
        if not dlg.saved:
            self._say("已取消，未保存笔记。")
            return
        _it, count = data.add_note(self.current_path, start, end, quote,
                                   dlg.result_text, "note")
        self._refresh_menus()
        self._say("已保存笔记：第 %d 字，本书共 %d 条笔记与摘录。" %
                  (start, count))

    def excerpt_selection(self):
        got = self._selected_quote()
        if not got:
            return
        start, end, quote = got
        _it, count = data.add_note(self.current_path, start, end, quote,
                                   "", "excerpt")
        self._refresh_menus()
        self._say("已摘录第 %d 到 %d 字，共 %d 字。本书共 %d 条笔记与摘录。" %
                  (start, end, len(quote), count))

    def show_notes(self):
        ui.NotesDialog(self, self.current_path).run()
        self._refresh_menus()

    def export_notes(self):
        items = data.notes_for(None)
        if not items:
            self._say("还没有任何笔记或摘录。先选中一段文字，再按 Ctrl+N 写笔记。")
            return
        out, err = ui.export_notes_file(items)
        if err:
            self._say("导出笔记失败：" + err)
            return
        self._say("已导出 %d 条到 %s，已打开该文件。" % (len(items), out))
        try:
            os.startfile(str(out))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4973")

    def show_reading_stats(self):
        cur, today, total, nn, ne, books = data.reading_summary(self.current_path)

        def fmt(sec):
            h, rem = divmod(int(sec), 3600)
            m, s = divmod(rem, 60)
            return ("%d 小时 %d 分" % (h, m)) if h else ("%d 分 %d 秒" % (m, s))

        lines = [
            data.APP_NAME + " - 阅读统计",
            "=" * 36,
            "本书累计阅读：%s" % fmt(cur),
            "今日阅读：%s" % fmt(today),
            "累计阅读：%s" % fmt(total),
            "有阅读记录的书：%d 本" % books,
            "笔记：%d 条" % nn,
            "摘录：%d 条" % ne,
            "",
            "说明：打开书后自动累计阅读时长，每分钟落盘一次；",
            "全程静默，不弹提示、不抢焦点、不打断朗读。",
            "方向键 / PageUp / PageDown 滚动，Esc 返回阅读。",
        ]
        ui.IntroDialog(self, data.APP_NAME + " - 阅读统计",
                       "\r\n".join(lines),
                       "阅读统计（方向键滚动，Esc 关闭）").run()

    def _tick_read_time(self):
        """每分钟静默累计一次阅读时长；不播报、不抢焦点、不打断朗读。"""
        now = time.monotonic()
        last = getattr(self, "_read_tick", None)
        if last is None:
            self._read_tick = now
            self._read_path = self.current_path
            return
        if now - last < 60.0:
            return
        elapsed = int(min(now - last, 120))
        self._read_tick = now
        path = getattr(self, "_read_path", None) or self.current_path
        if path:
            try:
                data.add_read_time(path, elapsed)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:5018")
        self._read_path = self.current_path

    def _flush_read_time(self):
        """退出时把不足一分钟的尾巴也落盘。"""
        last = getattr(self, "_read_tick", None)
        if last is None:
            return
        elapsed = int(min(time.monotonic() - last, 120))
        self._read_tick = time.monotonic()
        path = getattr(self, "_read_path", None) or self.current_path
        if path and elapsed > 0:
            try:
                data.add_read_time(path, elapsed)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:5033")

    # ---------------- 书库 ----------------
    def show_library(self):
        # 书库：全量展示（含已读/未读/进度/收藏夹），带分类、排序与封面。
        # kind="library" 时 CoverListDialog 自行从 library_items() 构建全量数据，
        # 并按当前分类/排序展示，无需外部传 items。
        ui.CoverListDialog(self, data.APP_NAME + " - 书库", [], "library").run()
        self._refresh_menus()

    def show_favorites(self):
        d = data.load_library()
        items = [(str(it.get("path", "")), 0, it.get("title", ""), "收藏")
                 for it in d.get("favorites", [])]
        if not items:
            self._status("收藏夹还是空的。可在「文件」菜单加入当前书。")
            return
        ui.CoverListDialog(self, data.APP_NAME + " - 收藏夹",
                           items, "favorite").run()
        self._refresh_menus()

    def add_favorite_here(self):
        if not self.current_path:
            self._status("请先打开一本书。")
            return
        ok = data.add_favorite(self.current_path, Path(self.current_path).name)
        self._refresh_menus()
        if ok:
            self._status("已加入收藏夹：%s" % Path(self.current_path).name)
        else:
            self._status("这本书已经在收藏夹里了。")
