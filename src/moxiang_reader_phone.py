# -*- coding: utf-8 -*-
"""电子书阅读器「手机传文件转换」引导窗口。

复用转换工坊的局域网转换服务（moxiang_lan_convert.LanConvertService，
端口 8768 起）：手机浏览器从「文件」APP 选任意支持的格式上传，在网页上
选输出格式、逐文件或合并导出，点转换后直接在手机上拿下载链接，全程不用
碰电脑。与「手机相机实时识别」(8766/8767) 完全独立：不同服务、不同端口、
不同配对码，可同时开启互不干扰。

打开窗口即启动服务；关窗口 / Esc / 叉号 /「隐藏引导页」都只把窗口藏起来，
服务与配对保持、手机可随时重连；只有退出软件或关机才结束监听。转换进度与下载都在网页上，本窗口只
负责展示连接信息与接收状态，不在服务线程碰任何 Win32 控件。
"""
import ctypes
import os
from ctypes import wintypes
from pathlib import Path

import win32con
import win32gui

from moxiang_reader_ui import ModalDialog, notify_a11y, u32, WM_APP_QUIT

import moxiang_lan_convert as conv


class ReaderPhoneConvertDialog(ModalDialog):
    W, H = 640, 560
    CID_ADDR, CID_COPY, CID_QR = 2801, 2802, 2803
    CID_STAT, CID_TIP = 2804, 2805
    CID_FOLDER, CID_CLOSE = 2806, 2807
    CID_HIDE = 2808
    CID_QR_FULL = 2809
    WM_TIMER_ID = 11

    def __init__(self, app, svc=None, url=None):
        super().__init__(app, "手机传文件转换")
        self.conv = conv
        self._hidden = False
        _pd = os.environ.get("MOXIANG_PORTABLE_DATA")
        _base = (Path(_pd) if _pd else
                 Path(os.environ.get("APPDATA") or Path.home()) / "电子书阅读器")
        folder = app.settings.get("lan_convert_dir") or str(_base / "手机传文件转换")
        self.folder = Path(folder)
        binding = getattr(app, "_gw_binding", None)
        self._external_svc = svc is not None
        # 阅读器手机页只做单文件导出（工坊才是多文件处理）。
        # 起始端口与工坊(8768)错开，避免两个软件同时开时同端口双监听串台。
        self.svc = svc if svc is not None else conv.LanConvertService(
            self.folder, single_file=True, port=8770)
        self._last_stat = ""
        self._build()
        if self._external_svc:
            show_url = url or (binding.url() if binding else self.svc.url())
            self.set_text(self.CID_ADDR, show_url)
            self._show_qr(show_url)
            self._say("手机传文件转换已开启。统一手机入口：%s；复制到手机浏览器或扫码访问。"
                      % show_url, True)
        else:
            info = self.svc.start()
            if not info.get("ok"):
                self.set_text(self.CID_STAT, "服务启动失败：" + info.get("error", ""))
                self._say("手机传文件转换服务启动失败：" + info.get("error", ""), True)
            else:
                self.set_text(self.CID_ADDR, info["url"])
                self._show_qr(info["url"])
                self._say("手机传文件转换已开启。地址：%s；复制到手机浏览器或扫码访问。"
                          % info["url"], True)
        self._refresh_stat(force=True)
        u32.SetTimer(self.hwnd, self.WM_TIMER_ID, 600, None)

    def _display_url(self):
        if getattr(self, "_external_svc", False):
            binding = getattr(self.app, "_gw_binding", None)
            if binding:
                return binding.url()
        return self.svc.url() if self.svc.running else ""

    # ---- 控件 ----
    def _build(self):
        self.label("用手机浏览器打开下面的地址，或直接用手机扫右侧二维码：",
                   20, 14, 600, 22)
        self.label("访问地址：", 20, 46, 80, 22)
        addr = self.ctl("Edit", "", 100, 42, 380, 26, self.CID_ADDR,
                        win32con.ES_AUTOHSCROLL | win32con.ES_READONLY,
                        win32con.WS_EX_CLIENTEDGE)
        self.button("复制地址", 492, 40, 128, self.CID_COPY)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        stat = self.ctl("Edit", "", 20, 84, 390, 200, self.CID_STAT, st,
                        win32con.WS_EX_CLIENTEDGE)
        qr = self.ctl("Button", "", 430, 84, 190, 190, self.CID_QR,
                      win32con.BS_BITMAP)
        self.button("全屏二维码(&Z)", 430, 280, 190, self.CID_QR_FULL)
        tip = self.ctl("Edit", "", 20, 320, 600, 158, self.CID_TIP, st,
                       win32con.WS_EX_CLIENTEDGE)
        self.set_text(self.CID_TIP, "\r\n".join([
            "使用步骤：",
            "一、复制地址（可经文件传输助手发送）到手机 Safari 或 Chrome 打开，或扫右侧二维码；"
            "勿用微信内置浏览器。",
            "二、须同一 WiFi；防火墙提示选「允许访问网络」。",
            "三、网页「从文件 APP 选择」可一次勾选 PDF、EPUB、TXT、Word、图片等多种格式，逐份上传。",
            "四、选输出格式（TXT/EPUB/PDF/Word 等），选「逐文件分别导出」或「合并成一本导出」，点开始转换。",
            "五、转换在电脑后台进行，可锁屏等待；完成后回网页点下载链接，把文件存进手机「文件」APP。",
            "六、配对后点「隐藏引导页」回到正文，连接不断；从「文件 → 手机传文件转换」或按 F9 唤醒，配对码不变。",
            "七、关窗口、Esc 或叉号都只隐藏窗口，服务继续、手机可随时重连；只有退出软件或关机才停止监听。",
        ]))
        self.button("打开结果文件夹", 20, 492, 170, self.CID_FOLDER)
        self.button("隐藏引导页(&H)", 200, 492, 170, self.CID_HIDE)
        self.button("关闭窗口(&C)", 430, 492, 190, self.CID_CLOSE, default=True)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(addr, name="访问地址",
                          help_text="完整访问地址，含配对码；Ctrl+C 复制。")
            a11y.annotate(self.hwnds[self.CID_COPY], name="复制地址",
                          help_text="把完整地址写入剪贴板，可经文件传输助手转至手机浏览器。")
            a11y.annotate(qr, name="访问二维码",
                          help_text="手机扫码打开传文件转换页面，回车或空格可放大。")
            a11y.annotate(self.hwnds[self.CID_QR_FULL], name="全屏二维码",
                          help_text="全屏显示二维码与访问地址，配对状态不变。")
            a11y.annotate(stat, name="接收状态",
                          help_text="接收服务状态、访问地址、已上传文件数与保存文件夹。")
            a11y.annotate(tip, name="使用说明",
                          help_text="要点：手机选任意格式上传；选输出格式与是否合并；"
                                    "点转换后后台处理；完成后点链接下载回手机。")
            a11y.annotate(self.hwnds[self.CID_FOLDER], name="打开结果文件夹",
                          help_text="在资源管理器中打开接收与转换结果的文件夹")
            a11y.annotate(self.hwnds[self.CID_HIDE], name="隐藏引导页，保持连接",
                          help_text="隐藏引导页并回到正文，连接与配对不变；"
                                    "从文件菜单或按 F9 重新唤醒。")
            a11y.annotate(self.hwnds[self.CID_CLOSE], name="关闭窗口，服务继续",
                          help_text="只关闭本窗口，局域网服务继续运行、手机可随时重连；"
                                    "只有退出软件或关机才停止服务，已上传文件与转换结果不受影响")
        except Exception:
            pass

    def _enable(self, cid, on):
        try:
            win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
        except Exception:
            pass

    def _show_qr(self, url):
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_reader_convert_qr_%d.bmp" % os.getpid())
        if not self.conv.qrcode_bmp(url, p, 190):
            return
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(p), 0, 190, 190, 0x10)
            if hbmp:
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0, hbmp)
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = hbmp
        except Exception:
            pass

    def _release_qr_bmp(self):
        try:
            if getattr(self, "_qr_bmp", 0):
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0,
                                       ctypes.c_void_p(0))
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = 0
        except Exception:
            pass

    def _open_full_qr(self):
        if self.done or self._hidden:
            return
        url = self._display_url()
        if not url:
            self._say("服务未开启，无法放大二维码。", True)
            return
        try:
            from moxiang_qr_viewer import QrFullscreenViewer
            QrFullscreenViewer(
                parent=self.hwnd, caption="手机传文件转换",
                url=url, qr_fn=self.conv.qrcode_bmp,
                speak=lambda text: self._say(text, True),
                return_focus=self.hwnds[self.CID_QR]).show()
        except Exception as e:
            self._say("全屏二维码打开失败：%s" % str(e)[:80], True)

    def _say(self, text, announce=False):
        try:
            fn = getattr(self.app, "_say", None)
            if fn:
                fn(text, force=True)
        except Exception:
            pass

    def _refresh_stat(self, force=False):
        if self._hidden:
            return
        s = dict(getattr(self.svc, "_uploads", {}))
        text = ("接收服务：%s\r\n"
                "访问地址：%s\r\n"
                "已上传文件：%d 个\r\n"
                "保存文件夹：%s\r\n"
                "结果文件夹：%s\r\n"
                "端口：%d" % (
                    "已开启" if self.svc.running else "已停止",
                    self._display_url() or "（未开启）",
                    len(s), self.folder,
                    getattr(self.svc, "results", ""), self.svc.port))
        if force or text != self._last_stat:
            self._last_stat = text
            self.set_text(self.CID_STAT, text)
            notify_a11y(self.hwnds[self.CID_STAT], 0x800C)

    # ---- 消息 ----
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_TIMER and wparam == self.WM_TIMER_ID:
            self._refresh_stat()
            return 0
        if msg == win32con.WM_CLOSE:
            self.hide()
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.hide()
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    def on_key(self, hwnd, vk):
        if (vk in (win32con.VK_RETURN, win32con.VK_SPACE)
                and hwnd == self.hwnds.get(self.CID_QR)):
            self._open_full_qr()
            return True
        return super().on_key(hwnd, vk)

    def hide(self):
        if self.done or self._hidden:
            return
        self._hidden = True
        self.done = True
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception:
            pass
        self._say("连接引导页已隐藏，手机传文件转换仍在继续。"
                  "从「文件 → 手机传文件转换」或按 F9 可重新唤醒。", True)
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT, 0, 0)
        except Exception:
            pass

    def resume(self):
        if not self._hidden or not win32gui.IsWindow(self.hwnd):
            return False
        self.done = False
        self._hidden = False
        try:
            self._refresh_stat(force=True)
        except Exception:
            pass
        self._say("连接引导页已重新显示，手机与电脑仍处于配对状态，"
                  "地址与配对码没有变化。", True)
        return True

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def on_command(self, cid, code, lparam):
        if cid == 2:
            self.hide()
        elif cid == self.CID_HIDE:
            self.hide()
        elif cid in (self.CID_QR, self.CID_QR_FULL):
            self._open_full_qr()
        elif cid == self.CID_COPY:
            url = self._display_url()
            if not url:
                self._say("服务未开启，没有可复制的地址。", True)
                return
            try:
                import win32clipboard
                win32clipboard.OpenClipboard(None)
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, url)
                finally:
                    win32clipboard.CloseClipboard()
                self._say("地址已复制到剪贴板：" + url, True)
                notify_a11y(self.hwnds[self.CID_COPY], 0x800C)
            except Exception as e:
                self._say("复制失败：%s，可在地址框里按 Ctrl+C 复制。"
                          % str(e)[:80], True)
        elif cid == self.CID_FOLDER:
            try:
                d = self.svc.results if self.svc.results.exists() else self.folder
                d.mkdir(parents=True, exist_ok=True)
                os.startfile(str(d))
                self._say("已打开文件夹：" + str(d), True)
            except Exception as e:
                self._say("打开文件夹失败：%s" % str(e)[:80], True)
        elif cid == self.CID_CLOSE:
            # 软件没真正退出前一律只隐藏窗口、服务继续，便于手机随时重连。
            self.hide()

    def close(self, result=None):
        try:
            u32.KillTimer(self.hwnd, self.WM_TIMER_ID)
        except Exception:
            pass
        self._release_qr_bmp()
        if not getattr(self, "_external_svc", False):
            try:
                self.svc.stop()
            except Exception:
                pass
        try:
            self.app._convert_dlg = None
        except Exception:
            pass
        super().close(result)


# ==================== 统一「连接手机」入口 ====================
class ReaderPhoneConnectDialog(ModalDialog):
    """阅读器统一手机入口：一个地址 + 一张二维码涵盖当前全部功能。

    两个应用的二维码与地址已合并到 8765 网关；本窗口只展示统一入口，
    手机扫码进首页后按当前运行的程序自动列出能力（选文件/相册、单文件
    转换、相机实时识别；批量转换需另开工坊）。后台服务由 binding 常驻，
    本窗口开关都不启停服务。
    """
    W, H = 660, 560
    CID_ADDR, CID_COPY, CID_QR, CID_QR_FULL = 2901, 2902, 2903, 2904
    CID_STAT, CID_TIP, CID_CLOSE = 2905, 2906, 2907

    def __init__(self, app, binding=None):
        super().__init__(app, "连接手机")
        self.binding = binding or getattr(app, "_gw_binding", None)
        self._hidden = False
        self._url = self.binding.url() if self.binding else ""
        # 先算功能列表，作为控件初始文本传入（不依赖事后 set_text 的时序）。
        stat = "当前可用功能：\r\n· 选文件 / 相册上传\r\n· 单文件转换导出\r\n· 相机实时识别（文字进正文）\r\n· 批量转换与打包下载需启动转换工坊"
        try:
            if self.binding:
                names = []
                for c in self.binding.caps():
                    lab = str(c.get("label", ""))
                    if lab and lab not in names:
                        names.append(lab)
                if names:
                    stat = "当前可用功能：\r\n" + "\r\n".join("· " + n for n in names)
            else:
                stat = "手机网关尚未就绪，请稍候或重新启动程序。"
        except Exception:
            pass
        self._build(stat)
        try:
            self._show_qr(self._url)
        except Exception:
            pass
        self._say("连接手机：%s；复制到手机浏览器或扫二维码访问，一个地址涵盖全部功能。" % self._url, True)

    def _build(self, stat=""):
        self.label("用手机扫下方二维码，或复制地址到手机浏览器打开：",
                   20, 14, 620, 22)
        self.label("访问地址：", 20, 46, 80, 22)
        self.ctl("Edit", self._url, 100, 42, 400, 26, self.CID_ADDR,
                 win32con.ES_AUTOHSCROLL | win32con.ES_READONLY,
                 win32con.WS_EX_CLIENTEDGE)
        self.button("复制地址", 508, 40, 130, self.CID_COPY)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        h = self.ctl("Edit", stat, 20, 84, 400, 200, self.CID_STAT, st,
                     win32con.WS_EX_CLIENTEDGE)
        qr = self.ctl("Button", "", 430, 84, 208, 208, self.CID_QR,
                      win32con.BS_BITMAP)
        self.button("全屏二维码(&Z)", 430, 300, 208, self.CID_QR_FULL)
        t = self.ctl("Edit", "", 20, 320, 618, 158, self.CID_TIP, st,
                     win32con.WS_EX_CLIENTEDGE)
        tip = [
            "使用步骤：",
            "一、用手机 Safari 或 Chrome 扫二维码，或复制地址到手机浏览器打开；勿用微信内置浏览器。",
            "二、手机与电脑须连同一个 WiFi；首次连接核对页面上的配对码。",
            "三、进入首页后按当前运行的程序自动提供功能：选文件 / 相册上传、"
            "单文件转换、相机实时识别（文字进正文）。",
            "四、批量转换与打包下载需再启动「墨香电子书转换工坊」。",
            "五、关闭本窗口不影响连接，手机随时可重新扫码访问；只有退出软件或关机才停止服务。",
            "六、局域网 IP 不变时地址与连接码固定，手机存为书签即可长期直接打开；换网络后请重新从电脑复制地址。",
            "七、iPhone/iPad 首次使用：点首页「安装本地根证书（只需一次）」，按引导装描述文件并在「证书信任设置」开启完全信任，之后 Safari 不再弹非私人连接。",
        ]
        self.set_text(self.CID_TIP, "\r\n".join(tip))
        self.button("关闭窗口(&C)", 430, 492, 208, self.CID_CLOSE, default=True)
        self._set_acc(self.CID_ADDR, "访问地址", "统一手机入口完整地址，含配对码；Ctrl加C复制。")
        self._set_acc(self.CID_COPY, "复制地址", "把完整地址写入剪贴板，转到手机浏览器打开。")
        self._set_acc(self.CID_QR, "访问二维码", "手机扫码打开统一入口首页。")
        self._set_acc(self.CID_QR_FULL, "全屏二维码", "全屏显示二维码与地址，便于手机对准。")
        self._set_acc(self.CID_STAT, "当前可用功能", "按当前运行的程序列出可用的手机功能。")
        self._set_acc(self.CID_TIP, "使用说明", "同一WiFi；扫一次码进首页，全部功能都在里面；关窗口不断联；IP不变地址固定，可存书签；iOS首次装一次根证书。")

    def _set_acc(self, cid, name, help_text):
        """无障碍标注：本类此前误用了 OcrEditDialog 的方法名，ModalDialog 基类
        并没有 _set_acc，导致 _build 在这里抛 AttributeError、__init__ 失败、
        run() 从未执行——窗口残缺残留且没有模态焦点循环，Tab 焦点跳回主窗口、
        复制地址按钮够不到。改为与同文件 ReaderPhoneConvertDialog 一致的实现。"""
        try:
            import moxiang_a11y as a11y
            a11y.annotate(self.hwnds[cid], name=name, help_text=help_text)
        except Exception:
            pass

    def _say(self, text, announce=False):
        """播报：同样补齐本类缺失的方法（此前 __init__ 末尾调用会抛异常）。"""
        try:
            fn = getattr(self.app, "_say", None)
            if fn:
                fn(text, force=True)
            else:
                fn2 = getattr(self.app, "set_status", None)
                if fn2:
                    fn2(text, announce=True)
        except Exception:
            pass

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def _show_qr(self, url):
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_reader_connect_qr_%d.bmp" % os.getpid())
        if not self.binding or not self.binding.qrcode(str(p), 208):
            self._set_acc(self.CID_QR, "二维码生成失败", "二维码生成失败，请使用复制地址")
            return
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(p), 0, 208, 208, 0x10)
            if hbmp:
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0, hbmp)
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = hbmp
        except Exception:
            pass

    def _release_qr_bmp(self):
        try:
            if getattr(self, "_qr_bmp", 0):
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x00F7, 0,
                                       ctypes.c_void_p(0))
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
                self._qr_bmp = 0
        except Exception:
            pass

    def _display_url(self):
        return self._url

    def on_command(self, cid, code, lparam):
        if cid == self.CID_COPY:
            try:
                import win32clipboard
                win32clipboard.OpenClipboard(None)
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, self._url)
                finally:
                    win32clipboard.CloseClipboard()
                self._say("地址已复制，可发送到手机浏览器打开。", True)
            except Exception as e:
                self._say("复制失败：%s" % str(e)[:60], True)
        elif cid == self.CID_QR_FULL:
            if not self._url:
                return
            try:
                from moxiang_qr_viewer import QrFullscreenViewer
                QrFullscreenViewer(
                    parent=self.hwnd, caption="连接手机",
                    url=self._url, qr_fn=(self.binding.qrcode if self.binding else None),
                    speak=lambda tx: self._say(tx, True),
                    return_focus=self.hwnds[self.CID_QR]).show()
            except Exception as e:
                self._say("全屏二维码打开失败：%s" % str(e)[:80], True)
        elif cid == self.CID_CLOSE:
            self.close()

    def close(self, ok=True):
        self._release_qr_bmp()
        super().close(ok)
