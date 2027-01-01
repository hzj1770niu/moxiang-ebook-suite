# -*- coding: utf-8 -*-
"""转换窗口「套件窗口显隐与字体布局辅助」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 9 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 11 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('BASE_SIZE', 'ID', 'RECT', 'WM_APP_LAN_FILES', '_diag', 'ctypes', 'make_font', 'mq', 'u32', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（套件窗口显隐与字体布局辅助 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeWindowMixin:
    """被搬移的 9 个方法（self 仍为 NativeApp 实例）。"""


    def suite_show(self):
        """由阅读器 Alt 菜单 / 托盘菜单调用：显示转换界面，隐藏主界面。"""
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNORMAL)
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:784")
        h = getattr(self, "_suite_reader_hwnd", 0)
        if h:
            try:
                win32gui.ShowWindow(h, win32con.SW_HIDE)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:790")
        # 3.6.28：阅读器窗口隐藏后，键盘焦点不会自动跟到转换窗口（仍停在
        # 已被隐藏的阅读器正文上），上下光标 / Tab 全被送给隐藏窗口，转换
        # 界面的任务进度摘要自然无法聚焦。显示转换界面时显式把焦点交给它。
        try:
            win32gui.SetFocus(self.hwnd)
            self._focus_cid = 0
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:suite_show_focus")

    def _suite_hide(self):
        """转换界面按 Esc / Alt+F4 / 「返回阅读器主界面」：回到主界面。"""
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:797")
        h = getattr(self, "_suite_reader_hwnd", 0)
        if h:
            try:
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(h)
                # 3.6.28：回到主界面时把键盘焦点还给阅读器正文（由套件入口
                # 注入的回调完成），避免焦点留在已隐藏的转换界面上。
                fn = getattr(self, "_suite_focus_reader", None)
                if fn is not None:
                    fn()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:804")

    def _suite_exit_app(self):
        """转换界面的「退出应用」与主界面、托盘的退出是同一条路径。"""
        h = getattr(self, "_suite_reader_hwnd", 0)
        if h:
            try:
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:813")

    def _lan_notify(self):
        """局域网照片服务线程 → 主线程：只投递消息，不碰控件。"""
        try:
            mid = getattr(self, "WM_APP_LAN_FILES", None) or WM_APP_LAN_FILES
            win32gui.PostMessage(self.hwnd, mid, 0, 0)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:821")

    def _rect_visible(self, x, y, w, h):
        """上次的窗口矩形是否还落在某块屏幕里（换显示器后不至于跑到屏幕外）。"""
        try:
            m = u32.MonitorFromRect(
                ctypes.byref(RECT(int(x), int(y), int(x + w), int(y + h))), 2)
            return bool(m)
        except Exception:
            return True

    def _build_fonts(self):
        size = max(9, int(round(BASE_SIZE * self.font_scale * self._dpi_scale)))
        self.f_base = make_font(size)
        self.f_big = make_font(size + 2, True)
        self.f_small = make_font(max(9, size - 1))
        self.f_log = make_font(max(9, size - 1))
        self.f_tab_bold = make_font(size, True)

    def _apply_font_all_reflow(self):
        """DPI 变化：重建字体、重设字体、再按新比例重排一遍。"""
        try:
            for cid, h in self.hwnds.items():
                f = self.f_log if cid == ID["log"] else (
                    self.f_big if cid in (ID["go"], ID["pause"], ID["resume"],
                                          ID["stop"]) else self.f_base)
                win32gui.SendMessage(h, win32con.WM_SETFONT, int(f), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:932")
        self._reflow()

    def _apply_font_all(self):
        self._build_fonts()
        for cid, h in self.hwnds.items():
            try:
                f = self.f_log if cid == ID["log"] else (
                    self.f_big if cid in (ID["go"], ID["pause"],
                                          ID["resume"], ID["stop"]) else self.f_base)
                win32gui.SendMessage(h, win32con.WM_SETFONT, int(f), 1)
            except Exception:
                pass
        self.manager.settings["font_scale"] = self.font_scale
        mq.save_settings(self.manager.settings)

    # ---------------- 控件辅助 ----------------
    def _ctl(self, cls, text, x, y, w, h, cid, style=0, ex=0,
             font=None, tabstop=True, page=None, static_tab=False):
        base = win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_CLIPSIBLINGS
        # 3.6.26：进度详情等只读文本需要接受键盘焦点（Tab / 上下光标朗读）。
        # 静态控件默认不进 Tab 链，只有显式 static_tab=True 的才加 WS_TABSTOP。
        if tabstop and (cls != "Static" or static_tab):
            base |= win32con.WS_TABSTOP
        self._geom[cid] = (x, y, w, h)
        hwnd = win32gui.CreateWindowEx(
            ex, cls, text, base | style, self._s(x),
            self._s(y) + self._menuh + self._yoff, self._s(w), self._s(h),
            self.hwnd, cid, win32gui.GetModuleHandle(None), None)
        self.hwnds[cid] = hwnd
        try:
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT,
                                 int(font or self.f_base), 1)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:964")
        if page is not None:
            self.pages[page].append(hwnd)
            if page != self._cur_page:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        return hwnd
