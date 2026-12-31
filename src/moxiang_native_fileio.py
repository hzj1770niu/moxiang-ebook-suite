# -*- coding: utf-8 -*-
"""转换窗口「文件选择与输出目录」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 5 个方法按 2 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 13 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('ID', 'OFN_ALLOWMULTISELECT', 'OFN_EXPLORER', 'OFN_FILEMUSTEXIST', 'OFN_HIDEREADONLY', 'OFN_PATHMUSTEXIST', 'Path', '_diag', 'core', 'ctypes', 'os', 'set_text', 'wintypes')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（文件选择与输出目录 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativeFileioMixin:
    """被搬移的 5 个方法（self 仍为 NativeApp 实例）。"""


    def pick_out(self):
        path = self._get_folder("选择转换结果保存到哪个文件夹")
        if path:
            self._out_setting = True
            try:
                set_text(self.hwnds[ID["out"]], path)
            finally:
                self._out_setting = False
            self.manager.set_out_dir(path, user=True)
            self.set_status("输出目录已改为：" + path, announce=True)
        elif getattr(self, "_folder_pick_error", ""):
            self.set_status("打开文件夹选择窗口失败：%s。可直接在「输出目录」输入框中"
                            "键入完整路径。" % self._folder_pick_error, announce=True)
        else:
            self.set_status("已取消选择输出目录；也可直接在「输出目录」输入框中"
                            "键入完整路径。", announce=True)

    def open_out_dir(self):
        """用资源管理器打开「转换完成后保存文件的所在文件夹」。

        列表里选中了已生成文件的任务时，直接定位并选中那个文件，省得用户
        在一堆同名文件里自己找；没有选中或文件还没生成时，只打开文件夹。
        """
        try:
            out = self.manager.out_dir()
        except Exception as e:
            self.set_status("无法确定输出文件夹：%s" % e, announce=True)
            return
        target = None
        try:
            with self.manager.lock:
                tasks = list(self.manager.tasks)
            for i in self._selected_indices():
                if 0 <= i < len(tasks):
                    o = str(getattr(tasks[i], "output", "") or "").strip()
                    if o and Path(o).is_file():
                        target = Path(o)
                        break
        except Exception:
            target = None
        try:
            if not out.is_dir():
                out.mkdir(parents=True, exist_ok=True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gui_native.py:4230")
        msg = ""
        try:
            if target is not None and self._select_in_explorer(target):
                msg = "已打开输出文件夹，并定位到文件：%s" % target.name
            else:
                os.startfile(str(out))
                msg = "已打开输出文件夹：%s" % out
        except Exception as e:
            msg = "打开输出文件夹失败：%s。文件夹位置：%s" % (e, out)
        self.set_status(msg, announce=True)
        self.log_msg("[输出文件夹] " + msg)

    def _openfilename(self, title, filt, multi=False):
        """调用系统文件对话框；multi=True 返回路径列表，否则返回单个路径。"""
        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND),
                        ("hInstance", wintypes.HINSTANCE), ("lpstrFilter", wintypes.LPCWSTR),
                        ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD),
                        ("nFilterIndex", wintypes.DWORD), ("lpstrFile", ctypes.c_void_p),
                        ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR),
                        ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
                        ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
                        ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD),
                        ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", wintypes.LPARAM),
                        ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR),
                        ("pvReserved", ctypes.c_void_p), ("dwReserved", wintypes.DWORD),
                        ("FlagsEx", wintypes.DWORD)]
        buf = ctypes.create_unicode_buffer(65536)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filt
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = 65536
        ofn.lpstrTitle = title
        ofn.Flags = (OFN_EXPLORER | OFN_FILEMUSTEXIST |
                     OFN_PATHMUSTEXIST | OFN_HIDEREADONLY)
        if multi:
            ofn.Flags |= OFN_ALLOWMULTISELECT
        if not ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return [] if multi else None
        # c_wchar_Array 没有 .raw 属性；用 string_at 读取整块缓冲区，
        # 并在双 NUL 结束符处截断，避免读到未初始化的残留内容。
        raw = ctypes.string_at(ctypes.cast(buf, ctypes.c_void_p),
                               65536 * ctypes.sizeof(ctypes.c_wchar))
        raw = raw.decode("utf-16-le", errors="ignore").split("\x00\x00", 1)[0]
        parts = [p for p in raw.split("\x00") if p]
        if not multi:
            return parts[0] if parts else None
        if len(parts) <= 1:
            return parts
        folder = parts[0]
        return [str(Path(folder) / p) for p in parts[1:]]

    def _get_open_files(self, title):
        filt = ("电子书\0" + ";".join("*" + e for e in core.INPUT_EXTS) + "\0"
                "所有文件\0*.*\0\0")
        return self._openfilename(title, filt, multi=True)

    def open_promo_dryrun(self):
        """网文推广清理干跑核对：只统计不删，导出可供读屏逐条朗读的 TXT 报告。"""
        import time as _time
        import moxiang_web_promo as wp
        paths = self._get_open_files("选择要核对的电子书（网文推广清理干跑）")
        if not paths:
            return
        out_dir = Path(r"D:\墨香电子书转换工坊工作区\output\干跑核对")
        out_dir.mkdir(parents=True, exist_ok=True)
        files, total = [], 0
        for p in paths:
            ext = Path(p).suffix.lower()
            try:
                if ext == ".txt":
                    raw, err = core.read_txt(p)
                    if err or raw is None:
                        continue
                    _old, rep = wp.analyze_text(raw, source=p)
                elif ext == ".epub":
                    rep = wp.clean_epub_file(p, None, source=p, apply=False)
                elif ext in (".html", ".htm", ".xhtml"):
                    data, err = core.read_html(p)
                    if err or not data:
                        continue
                    _old, rep = wp.clean_html_data(data, source=p, apply=False)
                else:
                    continue
                stamp = _time.strftime("%Y%m%d_%H%M%S")
                fn = out_dir / ("干跑核对_%s_%s.txt" % (stamp, Path(p).stem[:24]))
                rep.export_txt(fn)
                files.append(str(fn))
                total += len(rep.items)
            except Exception as e:
                _diag.swallow(e, "moxiang_native_fileio.py:promo_dryrun")
        if not files:
            self.set_status("干跑核对未完成：所选文件没有可核对的文本内容。", announce=True)
            return
        try:
            os.startfile(files[0])
        except Exception as e:
            _diag.swallow(e, "moxiang_native_fileio.py:promo_open")
        self.set_status("干跑核对完成，只统计未删除。共拟清理 %d 处，报告已保存并打开：%s。"
                        % (total, Path(files[0]).name), announce=True)
        if len(files) > 1:
            self.log_msg("[干跑核对] 共 %d 份报告：%s" % (len(files), "；".join(files)))

    def open_promo_result(self):
        """查看当前书的网文推广清理结果（独立 TXT 报告，绝不并入正文）。"""
        import moxiang_web_promo as wp
        from pathlib import Path
        info = (getattr(self, "meta", None) or {}).get("web_promo") or {}
        summary = str(info.get("summary") or "未发现推广内容。")
        rp = str(info.get("report_path") or "")
        if rp and Path(rp).is_file():
            try:
                os.startfile(rp)
            except Exception as e:
                _diag.swallow(e, "moxiang_native_fileio.py:promo_result_open")
            self.set_status("推广清理结果：" + summary + "明细已打开："
                            + Path(rp).name + "。", announce=True)
        else:
            self.set_status("推广清理结果：" + summary, announce=True)
        return summary

    def _get_folder(self, title):
        """打开系统「选择文件夹」窗口，返回绝对路径；取消或失败返回 None。

        三个必须同时做对的 Win32/ctypes 细节（任何一个错都会「点了没反应」）：
        1. SHBrowseForFolderW 返回 64 位 PIDL 指针，必须显式声明 restype 为
           c_void_p；SHGetPathFromIDListW 也必须声明 argtypes，否则指针被
           按 c_long（32 位）截断，路径永远取不回来。
        2. BROWSEINFOW 的指针字段一律用 c_void_p + ctypes.cast 赋值：把
           create_unicode_buffer 返回的数组直接赋给 c_wchar_p 字段，ctypes
           会抛「incompatible types, c_wchar_Array_260 instance instead of
           c_wchar_p instance」，异常被吞掉后按钮同样毫无反应。
        3. BIF_NEWDIALOGSTYLE 要求调用线程已初始化 STA COM；若线程是 MTA
           （OleInitialize 返回 RPC_E_CHANGED_MODE），自动退回旧式对话框，
           保证窗口一定能弹出来。
        失败原因写进 _folder_pick_error，由调用方朗读出来，不再静默吞掉。
        """
        self._folder_pick_error = ""
        try:
            class BROWSEINFOW(ctypes.Structure):
                _fields_ = [("hwndOwner", wintypes.HWND),
                            ("pidlRoot", ctypes.c_void_p),
                            ("pszDisplayName", ctypes.c_void_p),
                            ("lpszTitle", ctypes.c_void_p),
                            ("ulFlags", wintypes.UINT),
                            ("lpfn", ctypes.c_void_p),
                            ("lParam", wintypes.LPARAM),
                            ("iImage", ctypes.c_int)]
            sh = ctypes.windll.shell32
            ole = ctypes.windll.ole32
            sh.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
            sh.SHBrowseForFolderW.restype = ctypes.c_void_p
            sh.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            sh.SHGetPathFromIDListW.restype = wintypes.BOOL
            ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole.OleInitialize.argtypes = [ctypes.c_void_p]
            ole.OleInitialize.restype = ctypes.c_long
            hr = ole.OleInitialize(None) & 0xFFFFFFFF
            com_ok = hr in (0x00000000, 0x00000001)   # S_OK / S_FALSE
            try:
                namebuf = ctypes.create_unicode_buffer(260)
                titlebuf = ctypes.create_unicode_buffer(title)
                bi = BROWSEINFOW()
                bi.hwndOwner = self.hwnd
                bi.pszDisplayName = ctypes.cast(namebuf, ctypes.c_void_p)
                bi.lpszTitle = ctypes.cast(titlebuf, ctypes.c_void_p)
                # BIF_RETURNONLYFSDIRS | BIF_EDITBOX (+ BIF_NEWDIALOGSTYLE)
                # 加 EDITBOX：读屏用户可直接键入完整路径，不必逐层翻树。
                bi.ulFlags = 0x0001 | 0x0010 | (0x0040 if com_ok else 0)
                pidl = sh.SHBrowseForFolderW(ctypes.byref(bi))
                if not pidl:
                    if not com_ok:
                        self._folder_pick_error = "系统文件夹窗口未能打开（COM 初始化失败）"
                    return None            # 用户按了「取消」
                try:
                    pathbuf = ctypes.create_unicode_buffer(4096)
                    if not sh.SHGetPathFromIDListW(ctypes.c_void_p(pidl),
                                                   ctypes.cast(pathbuf, ctypes.c_void_p)):
                        self._folder_pick_error = "系统未返回所选文件夹路径"
                        return None
                    p = pathbuf.value
                    if not p:
                        self._folder_pick_error = "系统未返回所选文件夹路径"
                        return None
                    return p
                finally:
                    ole.CoTaskMemFree(ctypes.c_void_p(pidl))
            finally:
                if com_ok:
                    ole.OleUninitialize()
        except Exception as e:
            self._folder_pick_error = "%s: %s" % (type(e).__name__, e)
            return None
