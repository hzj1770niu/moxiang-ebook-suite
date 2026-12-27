# -*- coding: utf-8 -*-
"""转换窗口「手机连接与局域网文件」功能块（第 3 批：拆分 NativeApp 大类）。

NativeApp 的 6 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
NativeApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_gui_native 调用 bind(globals()) 注入 5 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('Path', 'PhoneConnectDialog', 'PhoneConvertDialog', 'PhoneUploadDialog', 'WM_APP_LAN_FILES', 'win32gui')


def bind(namespace):
    """由 moxiang_gui_native 在其模块级名字就绪后调用，注入原模块名字（手机连接与局域网文件 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _NativePhoneMixin:
    """被搬移的 6 个方法（self 仍为 NativeApp 实例）。"""


    def open_phone_connect(self):
        """统一「连接手机」入口：一个二维码/地址涵盖当前全部功能。

        两个应用的二维码与地址已合并到 8765 网关；本窗口只展示统一入口，
        手机扫码进首页后按当前运行的程序自动列出所有能力，无需再分
        「手机上传 / 手机传文件 / 连接相机」。后台服务由 binding 常驻，
        本窗口打开关闭都不启停服务。
        """
        binding = getattr(self, "_gw_binding", None)
        if binding is None:
            self.set_status("手机网关尚未就绪，请稍候重试。", announce=True)
            return
        dlg = PhoneConnectDialog(self, binding=binding)
        dlg.run()

    def open_phone_upload(self):
        """「手机上传」旧入口（保留兼容，主界面已合并到连接手机）。打开或唤醒连接引导页。

        引导页可隐藏但不断联：隐藏期间接收服务继续，手机上传的照片继续
        自动加入列表；从本入口再次进入会直接唤醒隐藏的窗口，不重启服务、
        不换配对码。
        """
        dlg = getattr(self, "_lan_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._lan_dlg = None
                self._lan_service = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_phone_upload(dlg)
                return
        if dlg is not None:
            self.set_status("手机拍照上传窗口已经打开。", announce=True)
            return
        binding = getattr(self, "_gw_binding", None)
        dlg = PhoneUploadDialog(self, svc=(binding.photo if binding else None))
        self.WM_APP_LAN_FILES = WM_APP_LAN_FILES
        self._lan_service = dlg.svc
        self._lan_dlg = dlg
        self._lan_added = 0
        try:
            dlg.run()
        finally:
            self._after_phone_upload(dlg)

    def _after_phone_upload(self, dlg):
        """一轮模态循环结束：隐藏则保留服务与窗口，真正关闭才清理。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            self.set_status("连接引导页已隐藏，手机拍照上传仍在继续；在列表里调整顺序后"
                            "再开始转换，从「手机上传」入口可重新唤醒引导页。")
            return
        self._lan_service = None
        self._lan_dlg = None
        self.set_status("手机照片接收服务已停止，本次共收到并加入列表 %d 张照片；"
                        "照片不会自动开始识别，请在列表里调整顺序后再开始转换。"
                        % self._lan_added, announce=True)

    def open_phone_convert(self):
        """「手机传文件」入口：打开或唤醒传文件转换引导页。

        与「手机拍照上传」互不干扰（不同服务、端口、配对码）。引导页可隐藏但
        服务继续运行；再次进入直接唤醒，不重启服务、不换配对码。
        """
        dlg = getattr(self, "_convert_dlg", None)
        if dlg is not None and getattr(dlg, "_hidden", False):
            if not win32gui.IsWindow(dlg.hwnd):
                self._convert_dlg = None
            else:
                dlg.resume()
                try:
                    dlg.run()
                finally:
                    self._after_phone_convert(dlg)
                return
        if dlg is not None:
            self.set_status("手机传文件转换窗口已经打开。", announce=True)
            return
        binding = getattr(self, "_gw_binding", None)
        dlg = PhoneConvertDialog(self, svc=(binding.conv if binding else None))
        self._convert_dlg = dlg
        try:
            dlg.run()
        finally:
            self._after_phone_convert(dlg)

    def _after_phone_convert(self, dlg):
        """一轮模态循环结束：隐藏则保留服务，真正关闭才清理引用。"""
        keep = (getattr(dlg, "_hidden", False)
                and getattr(dlg.svc, "running", False)
                and win32gui.IsWindow(dlg.hwnd))
        if keep:
            self.set_status("连接引导页已隐藏，手机传文件转换服务仍在运行；"
                            "从「手机传文件」入口可重新唤醒。")
            return
        self._convert_dlg = None
        self.set_status("手机传文件转换服务已停止。", announce=True)

    def _on_lan_files(self):
        """服务线程 PostMessage 过来：把新照片在主线程加入任务列表。"""
        svc = getattr(self, "_lan_service", None)
        if svc is None:
            return
        paths = svc.drain()
        if not paths:
            return
        # 列表顺序与自动编号一致：按接收序号排序，避免并发上传时错序。
        def _seq_key(p):
            stem = Path(p).stem
            return (0, int(stem)) if stem.isdigit() else (1, stem)
        paths.sort(key=_seq_key)
        self._add(paths)
        self._lan_added = int(getattr(self, "_lan_added", 0)) + len(paths)
        self.set_status("已收到 %d 张手机照片并加入列表，未自动开始识别。" % len(paths),
                        announce=True)
        self.log_msg("[手机照片] 收到 %d 张，已加入列表" % len(paths))
