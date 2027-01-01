# -*- coding: utf-8 -*-
"""转换窗口「控件创建辅助与无障碍选项卡布局」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 20 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 44 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('BM_GETCHECK', 'BM_SETCHECK', 'CB_ADDSTRING', 'CB_SETCURSEL', 'CDDS_ITEMPOSTPAINT', 'CDDS_ITEMPREPAINT', 'CDDS_PREPAINT', 'CDRF_DODEFAULT', 'CDRF_NEWFONT', 'CDRF_NOTIFYITEMDRAW', 'CDRF_NOTIFYPOSTPAINT', 'EVENT_OBJECT_HIDE', 'EVENT_OBJECT_NAMECHANGE', 'EVENT_OBJECT_SELECTION', 'EVENT_OBJECT_SHOW', 'EVENT_OBJECT_STATECHANGE', 'ID', 'NMTBCUSTOMDRAW', 'PAGE_NAMES', 'RECT', 'SB_VERT', 'SCROLLINFO', 'SIF_PAGE', 'SIF_POS', 'SIF_RANGE', 'TCIF_TEXT', 'TCITEMW', 'TCM_GETCURSEL', 'TCM_INSERTITEMW', 'TCM_SETCURSEL', 'TOOLINFOW', 'TTF_IDISHWND', 'TTF_SUBCLASS', 'TTM_ADDTOOLW', 'WM_NOTIFY', '_diag', '_uic', 'ctypes', 'notify_a11y', 'traceback', 'u32', 'win32con', 'win32gui', 'wintypes')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（控件创建辅助与无障碍选项卡布局 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeUiHelpersMixin:
    """被搬移的 20 个方法（self 仍为 NativeApp 实例）。"""


    def _checkbox(self, text, x, y, w, cid, page=None, checked=False):
        h = self._ctl("Button", text, x, y, w, 24, cid,
                      win32con.BS_AUTOCHECKBOX, page=page)
        win32gui.SendMessage(h, BM_SETCHECK, 1 if checked else 0, 0)
        return h

    def _combo(self, items, x, y, w, cid, page=None, selected=0, h=180):
        c = self._ctl("ComboBox", "", x, y, w, h, cid,
                      win32con.CBS_DROPDOWNLIST | win32con.WS_VSCROLL,
                      page=page)
        for it in items:
            win32gui.SendMessage(c, CB_ADDSTRING, 0, it)
        win32gui.SendMessage(c, CB_SETCURSEL, selected, 0)
        return c

    def _groupbox(self, text, x, y, w, h, cid, page=None):
        """原生分组框：读屏把组名与组内单选一起朗读。"""
        return self._ctl("Button", text, x, y, w, h, cid,
                         win32con.BS_GROUPBOX, page=page, tabstop=False)

    def _radio(self, text, x, y, w, cid, page=None, checked=False,
               group_first=False):
        """原生单选按钮。

        group_first=True 的项带 WS_TABSTOP | WS_GROUP，表示一组从这里开始；
        对话框管理器按组处理 Tab 与方向键，读屏能读出「第几项 / 共几项」
        与当前是否选中。

        注意：WS_TABSTOP 是 0x00010000，WS_GROUP 是 0x00020000，两者不是
        同一位。只给组首设 TABSTOP 而不设 GROUP，IsDialogMessage 会把相邻
        几个单选组当成同一组，整组只在第一项停一次——「章节划分」因此曾被
        Tab 跳过，只能靠读屏的控件浏览找到。
        """
        style = win32con.BS_AUTORADIOBUTTON
        if group_first:
            style |= win32con.WS_TABSTOP | win32con.WS_GROUP
        h = self._ctl("Button", text, x, y, w, 22, cid, style,
                      font=self.f_base, page=page, tabstop=group_first)
        win32gui.SendMessage(h, BM_SETCHECK, 1 if checked else 0, 0)
        return h

    def _fix_radio_group(self, first_cid, other_cids):
        """校正一组单选的组边界位（WS_TABSTOP | WS_GROUP）。

        组首项两位都带，组内后续项两位都清；否则 Tab 会在每个选项上多停
        一次，或整组被当作延续上一组而直接跳过。
        """
        GWL_STYLE = -16
        MASK = 0x00010000 | 0x00020000      # WS_TABSTOP | WS_GROUP
        try:
            for cid, on in [(first_cid, True)] + [(c, False) for c in other_cids]:
                h = self.hwnds.get(cid)
                if not h:
                    continue
                st = u32.GetWindowLongW(h, GWL_STYLE) & 0xFFFFFFFF
                want = (st | MASK) if on else (st & ~MASK)
                if want != st:
                    u32.SetWindowLongW(h, GWL_STYLE, want)
        except Exception:
            self._crash_log("[radio] 组样式校正失败：" + traceback.format_exc())

    def _radio_checked(self, cid):
        try:
            return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1
        except Exception:
            return False

    def _set_radio(self, cid, on):
        try:
            win32gui.SendMessage(self.hwnds[cid], BM_SETCHECK, 1 if on else 0, 0)
            if on:
                notify_a11y(self.hwnds[cid], EVENT_OBJECT_STATECHANGE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1054")

    def is_checked(self, cid):
        return win32gui.SendMessage(self.hwnds[cid], BM_GETCHECK, 0, 0) == 1

    def _annotate(self, hwnd, name, help_text, shortcut):
        """微软动态注解：通过 IAccPropServices 暴露 MSAA 帮助文本等属性。"""
        try:
            import pythoncom
            pythoncom.CoInitialize()
            from comtypes.client import GetModule, CreateObject
            GetModule("oleacc.dll")
            from comtypes.gen import Accessibility as A
            from comtypes import GUID
            if self._acc_svc is None:
                self._acc_svc = CreateObject(A.CAccPropServices,
                                             interface=A.IAccPropServices)
            props = (("C831E11F-44DB-4A99-9768-CB8F978B7231", help_text),
                     ("608D3DF8-8128-4AA7-A428-F55E49267291", name),
                     ("7D9BCEEE-7D1E-4979-9382-5180F4172C34", shortcut))
            for g, val in props:
                if val:
                    self._acc_svc.SetHwndPropStr(int(hwnd), 0xFFFFFFFC, 0,
                                                GUID("{%s}" % g), str(val))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1096")

    def set_acc(self, cid, name=None, help_text=None, shortcut=None):
        hwnd = self.hwnds[cid]
        self._annotate(hwnd, name, help_text, shortcut)
        for key, val in (("AccName", name), ("AccHelp", help_text),
                         ("AccKeyboardShortcut", shortcut)):
            if val:
                buf = ctypes.create_unicode_buffer(str(val))
                self._acc_bufs.append(buf)
                u32.SetPropW(hwnd, key, ctypes.cast(buf, ctypes.c_void_p))
        # 标准 tooltip：UI Automation 的 HelpText 属性由此提供，读屏软件可读取
        _uic.add_tooltip(self, hwnd, help_text, u32, TOOLINFOW,
                         TTF_IDISHWND, TTF_SUBCLASS, TTM_ADDTOOLW,
                         "moxiang_gui_native.py:1122")

    def uia_notify(self, text, msaa=True):
        """标准 UI Automation 通知事件；读屏软件据此播报状态变化。

        msaa=False 时不再额外发 MSAA 名称变化事件，避免同一次状态更新
        既走 UIA 通知又走 MSAA 事件，导致读屏把同一句话播报两遍。
        """
        try:
            uia = ctypes.windll.uiautomationcore
            uia.UiaHostProviderFromHwnd.argtypes = [wintypes.HWND,
                                                    ctypes.POINTER(ctypes.c_void_p)]
            uia.UiaHostProviderFromHwnd.restype = ctypes.c_long
            p = ctypes.c_void_p()
            if uia.UiaHostProviderFromHwnd(self.hwnd, ctypes.byref(p)) == 0 and p.value:
                uia.UiaRaiseNotificationEvent.argtypes = [
                    ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                    wintypes.LPCWSTR, wintypes.LPCWSTR]
                # NotificationKind_ActionCompleted=2, Processing_All=2
                uia.UiaRaiseNotificationEvent(p, 2, 2, str(text), "")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1143")
        # 单独调用（如进度播报）仍需要 MSAA 事件兜底；
        # set_status 调用时会传 msaa=False，避免重复朗读。
        if msaa:
            notify_a11y(self.hwnds[ID["status"]], EVENT_OBJECT_NAMECHANGE)

    # ---------------- 选项卡 ----------------
    def _build_tab(self):
        # 标签条只留一行高度（原来的大灰框会显得老旧），页面控件放在窗口上
        t = self._ctl("SysTabControl32", "", 12, 0, 1000, 36, ID["tab"])
        # 纯装饰：选中标签下方的强调条，不参与 Tab、不朗读、模型外不占位
        # WS_DISABLED：读屏会跳过禁用且无文字的静态控件，避免多出一个空白项
        self._ctl("Static", "", 22, 60, 100, 3, ID["tabbar"],
                  win32con.SS_LEFT | win32con.WS_DISABLED, 0,
                  tabstop=False, page=None)
        for i, name in enumerate(PAGE_NAMES):
            buf = ctypes.create_unicode_buffer(name)
            self._tab_text_bufs.append(buf)
            item = TCITEMW()
            item.mask = TCIF_TEXT
            item.pszText = ctypes.cast(buf, wintypes.LPWSTR)
            item.cchTextMax = len(name) + 1
            u32.SendMessageW(t, TCM_INSERTITEMW, i,
                             ctypes.cast(ctypes.pointer(item), ctypes.c_void_p).value)
        self.set_acc(ID["tab"], name="功能选项卡",
                     help_text="焦点在此处时左右光标可连续切换标签；"
                               "Ctrl+Tab 或 Ctrl+Shift+Tab 也可切换，或在视图菜单中选择")

    def _tab_custom_draw(self, lparam):
        """标签条只用自绘做强调色与下划线：控件仍是系统原生选项卡，
        朗读角色、Tab 停靠、方向键切换一律不变。高对比度时不接管。"""
        if self._hc or not self._br_accent:
            return win32gui.DefWindowProc(self.hwnd, WM_NOTIFY, 0, lparam)
        try:
            cdr = ctypes.cast(lparam, ctypes.POINTER(NMTBCUSTOMDRAW)).contents
            stage = int(cdr.nmcd.dwDrawStage)
            tab = self.hwnds.get(ID["tab"])
            if stage == CDDS_PREPAINT:
                return CDRF_NOTIFYITEMDRAW
            if not tab:
                return CDRF_DODEFAULT
            cur = int(u32.SendMessageW(tab, TCM_GETCURSEL, 0, 0))
            hdc = cdr.nmcd.hdc
            if stage == CDDS_ITEMPREPAINT:
                if int(cdr.iItem) == cur and self.f_tab_bold:
                    # 主题绘制会忽略自定义文字颜色，但会用 HDC 里选的字体，
                    # 所以选中项用粗体区分，效果稳定。
                    try:
                        ctypes.windll.gdi32.SelectObject(
                            ctypes.c_void_p(hdc), ctypes.c_void_p(self.f_tab_bold))
                    except Exception as _e:
                        _diag.swallow(_e, "moxiang_gui_native.py:1194")
                    return CDRF_NEWFONT | CDRF_NOTIFYPOSTPAINT
                return CDRF_DODEFAULT
            if stage == CDDS_ITEMPOSTPAINT and int(cdr.iItem) == cur:
                r = cdr.nmcd.rc
                bar = RECT(r.l + 6, r.b - 3, r.r - 6, r.b)
                try:
                    _u = ctypes.windll.user32
                    _u.FillRect.argtypes = [ctypes.c_void_p,
                                            ctypes.POINTER(RECT),
                                            ctypes.c_void_p]
                    _u.FillRect(ctypes.c_void_p(hdc), ctypes.byref(bar),
                                ctypes.c_void_p(self._br_accent))
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:1208")
                return CDRF_DODEFAULT
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1211")
        return CDRF_DODEFAULT

    def _apply_page(self, idx, keep_tab_focus=None):
        """切换选项卡。

        keep_tab_focus 为 None 时自动判断：若焦点正在选项卡标题上（用户用
        左右光标连续浏览标签），切页后保持焦点在选项卡上，这样左右键可以继续
        切换标签，不会被页面里的编辑框抢走；否则把焦点落到页面首个控件。
        """
        if idx == self._cur_page or idx >= len(self.pages):
            return
        tab = self.hwnds[ID["tab"]]
        if keep_tab_focus is None:
            keep_tab_focus = (win32gui.GetFocus() == tab)
        self._cur_page = idx
        for i, handles in enumerate(self.pages):
            for h in handles:
                on = (i == idx)
                win32gui.ShowWindow(h, win32con.SW_SHOW if on else win32con.SW_HIDE)
        # 回到任务页时按当前输出格式重新隐藏不支持的入口；之后再发可见性事件，
        # 免得读屏先念一遍又被隐藏的控件。
        if idx == 0:
            self._layout_meta_visibility()
            # 3.6.27：恢复任务页时按「转换是否在进行」重新应用统一任务摘要行与
            # 任务详情行的显隐（切页会把任务页控件全部显示出来）。
            fn = getattr(self, "_sync_task_summary_visibility", None)
            if fn is not None:
                try:
                    fn()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_gui_native.py:apply_page_summary")
        for i, handles in enumerate(self.pages):
            for h in handles:
                on = (i == idx and bool(win32gui.IsWindowVisible(h)))
                notify_a11y(h, EVENT_OBJECT_SHOW if on else EVENT_OBJECT_HIDE)
        u32.SendMessageW(tab, TCM_SETCURSEL, idx, 0)
        self._place_tab_bar(idx)
        notify_a11y(tab, EVENT_OBJECT_SELECTION)
        # 换页时控件大面积显示/隐藏，隐藏后原位置会留下上一页的像素残影
        # （例如任务页那行「任务列表…」的半个字），整窗重画一次最稳。
        try:
            win32gui.InvalidateRect(self.hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1247")
        if keep_tab_focus:
            # 焦点本来就在选项卡标题上，保持不动，允许左右键连续切换标签。
            self._focus(ID["tab"])
            return
        if idx == 0:
            self._focus(ID["queue"])
        elif idx == 1:
            self._focus(ID["log"])

    def _reflow(self):
        """按窗口大小重排：横向铺开、纵向够高时列表变高、不够时纵向滚动。

        只改位置与尺寸，不动控件类型、顺序、Tab 停靠与朗读名称。
        """
        if self._syncing or not getattr(self, "hwnd", 0):
            return
        # 启动早期窗口会先收到 WM_SIZE/WM_DPICHANGED，此时控件还没建好，
        # _list_h 尚未赋值；直接返回，等 _build_controls 建好后再重排。
        if not getattr(self, "_list_h", 0):
            return
        self._syncing = True
        try:
            cr = win32gui.GetClientRect(self.hwnd)
            cw, ch = cr[2] - cr[0], cr[3] - cr[1]
            dw = cw - self._base_client[0]
            dh = ch - self._base_client[1]
            top = self._menuh + self._yoff
            min_list = self._s(64)
            # 列表高度可变：窗口高就长高，窗口矮就压到最小高度为止；
            # 列表以下的整段随列表实际高度一起上下移动，间距永远保持原样。
            base_list = self._s(self._list_h)
            delta = max(int(dh), min_list - base_list)
            shift = self._s(getattr(self, "_row_shift", 0))
            bottom = 0
            for cid, (x, y, w, h) in list(self._geom.items()):
                hwnd = self.hwnds.get(cid)
                if not hwnd:
                    continue
                X, Y, W, H = self._s(x), self._s(y), self._s(w), self._s(h)
                if cid in self._grow_w:
                    # 右边界统一留 12 像素余量，窗口变窄时不会顶出客户区
                    W = max(self._s(40),
                            min(W + dw, cw - X - self._s(12)))
                if cid in self._grow_h:
                    H = max(min_list, H + delta)
                if cid in self._right_x:
                    X += dw
                if cid in self._anchor_b:
                    Y += delta
                if cid in self._shift_ids:
                    Y -= shift
                bottom = max(bottom, Y + H)
                if cid in self._pin_ids:
                    # 固定行：只跟菜单栏下移，不吃滚动偏移，永远停在顶部
                    Y = self._s(y) + top
                else:
                    Y += top - self._scroll_y
                try:
                    win32gui.MoveWindow(hwnd, X, Y, W, H, True)
                except Exception:
                    pass
            self._content_h = bottom + top + self._s(12)
            self._sync_scrollbar(ch - top)
            self._place_tab_bar(self._cur_page if self._cur_page >= 0 else 0)
            # 内容上移时会从标签条底下穿过，标签条本身不动，必须显式重画，
            # 否则旧像素被页面控件刷白，看起来「标签条没了」。
            self._repaint_tab_strip()
            # 标签条上沿到菜单栏之间是主窗口自己的背景，控件滑走后会留残影
            try:
                cw2 = win32gui.GetClientRect(self.hwnd)[2]
                win32gui.InvalidateRect(
                    self.hwnd, (0, 0, cw2, top + self._s(38)), True)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gui_native.py:1321")
        finally:
            self._syncing = False

    def _repaint_tab_strip(self):
        """重画固定在顶部的标签条（滚动/缩放后调用）。"""
        try:
            for cid in (ID["tab"], ID["tabbar"]):
                h = self.hwnds.get(cid)
                if h and win32gui.IsWindowVisible(h):
                    win32gui.InvalidateRect(h, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1333")

    def _sync_scrollbar(self, view_h):
        """内容比可视区高就出现纵向滚动条，够高就隐藏。"""
        si = SCROLLINFO()
        si.cbSize = ctypes.sizeof(si)
        si.fMask = SIF_RANGE | SIF_PAGE | SIF_POS
        si.nMin = 0
        si.nMax = max(0, self._content_h - 1)
        si.nPage = max(1, view_h)
        need = self._content_h > view_h + 1
        maxpos = max(0, self._content_h - view_h)
        if self._scroll_y > maxpos:
            self._scroll_y = maxpos
        si.nPos = self._scroll_y
        try:
            u32.SetScrollInfo(self.hwnd, SB_VERT, ctypes.byref(si), True)
            win32gui.ShowScrollBar(self.hwnd, SB_VERT, need)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1352")

    def _scroll_to(self, pos):
        """滚动到指定位置（自动夹在合法范围），并重排可见控件。"""
        cr = win32gui.GetClientRect(self.hwnd)
        view_h = (cr[3] - cr[1]) - (self._menuh + self._yoff)
        maxpos = max(0, self._content_h - view_h)
        pos = max(0, min(int(pos), maxpos))
        if pos == self._scroll_y:
            return
        self._scroll_y = pos
        self._reflow()
        try:
            win32gui.InvalidateRect(self.hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1367")

    def _ensure_focus_visible(self):
        """焦点控件被滚出视野时自动滚回来，键盘操作不会「看不见焦点」。"""
        cid = getattr(self, "_focus_cid", 0)
        hwnd = self.hwnds.get(cid)
        if not hwnd:
            return
        try:
            r = win32gui.GetWindowRect(hwnd)
            p = win32gui.ScreenToClient(self.hwnd, (r[0], r[1]))
            top = self._menuh + self._yoff
            view_h = win32gui.GetClientRect(self.hwnd)[3] - top
            y0 = p[1] - top
            h = r[3] - r[1]
            if y0 < 0:
                self._scroll_to(self._scroll_y + y0 - self._s(6))
            elif y0 + h > view_h:
                self._scroll_to(self._scroll_y + (y0 + h - view_h) + self._s(6))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1387")

    # ---------------- 键盘焦点导航（Tab 与单选组） ----------------
    def _radio_group_first(self, h):
        """返回 h 所在单选组的组首。

        沿创建顺序向前找，遇到非单选、带 WS_GROUP 的上一组组首、或不可见
        不可用的控件就停。
        """
        first = h
        try:
            prev = win32gui.GetWindow(h, win32con.GW_HWNDPREV)
            while prev:
                st = win32gui.GetWindowLong(prev, -16) & 0xFFFFFFFF
                if (st & 0xF) != win32con.BS_AUTORADIOBUTTON:
                    break
                if st & win32con.WS_GROUP:
                    break
                if (not win32gui.IsWindowVisible(prev)
                        or not win32gui.IsWindowEnabled(prev)):
                    break
                first = prev
                prev = win32gui.GetWindow(prev, win32con.GW_HWNDPREV)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:1411")
        return first
