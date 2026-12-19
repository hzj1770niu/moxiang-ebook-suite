# -*- coding: utf-8 -*-
"""「手机相机实时识别」窗口：地址、二维码、复制、开关服务、状态与文字保存。

打开窗口即启动局域网服务；关窗口 / Esc / 叉号 /「隐藏引导页」都只把窗口
藏起来，服务与配对保持、手机可随时重连，识别出的文字继续追加到阅读器正文；
从「视图 → 手机相机实时识别」原入口可重新唤醒。只有退出软件或关机才结束服务。手机端每帧识别结果
由服务线程通过窗口消息通知阅读器主线程，不在服务线程里碰任何 Win32 控件。
"""
import ctypes
import os
import time
import win32con
import win32gui
from ctypes import wintypes
from pathlib import Path

from moxiang_reader_ui import ModalDialog, notify_a11y, u32, WM_APP_QUIT

import moxiang_live_ocr as live


class LiveOcrDialog(ModalDialog):
    W, H = 660, 610
    CID_ADDR, CID_COPY, CID_QR = 2701, 2702, 2703
    CID_STAT, CID_TIP = 2704, 2705
    CID_SAVE, CID_CLEAR, CID_CLOSE = 2706, 2707, 2708
    CID_HIDE = 2709                 # 隐藏引导页（服务与配对保持不变）
    CID_QR_FULL = 2710              # 全屏放大二维码（读屏聚焦 / 鼠标点击）
    WM_TIMER_ID = 9
    WM_APP_LIVE_CONNECT = win32con.WM_APP + 55  # 手机已连上：主线程自动隐藏引导页

    def __init__(self, app, svc=None, url=None):
        super().__init__(app, "手机相机实时识别")
        binding = getattr(app, "_gw_binding", None)
        self._external_svc = svc is not None
        self.svc = svc if svc is not None else live.LiveOcrService(
            notify=self._notify, on_connect=self._on_connected,
            dedup=bool(app.settings.get("live_dedup", True)))
        self._last_stat = ""
        self._hidden = False
        self._folder = Path(app.settings.get(
            "live_ocr_dir",
            str(Path(os.environ.get("APPDATA") or Path.home()) /
                "电子书阅读器" / "实时识别文字")))
        # 手机端「导出识别文字」的结果目录：与「保存为 TXT」同一文件夹。
        self.svc.set_export_folder(self._folder)
        self._build()
        if self._external_svc:
            show_url = url or (binding.url() if binding else self._display_url())
            self.set_text(self.CID_ADDR, show_url)
            self._show_qr(show_url)
            self._say("实时识别已开启。统一手机入口：%s；复制到手机浏览器或扫码访问。"
                      % show_url, True)
        else:
            info = self.svc.start()
            if not info.get("ok"):
                self.set_text(self.CID_STAT, "服务启动失败：" + info.get("error", ""))
                self._say("实时识别服务启动失败：" + info.get("error", ""), True)
                self._enable(self.CID_COPY, False)
            else:
                # 实时取景必须用加密连接；只有证书不可用时才退回普通连拍地址。
                url = self._display_url()
                self.set_text(self.CID_ADDR, url)
                self._show_qr(url)
                self._say("实时识别已开启。地址：%s；复制到手机浏览器或扫码访问。"
                          % url, True)
        self._refresh_stat(force=True)
        u32.SetTimer(self.hwnd, self.WM_TIMER_ID, 700, None)

    def _display_url(self):
        if getattr(self, "_external_svc", False):
            binding = getattr(self.app, "_gw_binding", None)
            if binding:
                return binding.url()
        try:
            return self.svc.best_url()
        except Exception:
            return self.svc.url() if self.svc.running else ""

    # ---- 控件 ----
    def _build(self):
        self.label("用手机浏览器打开下面的地址，或直接用手机扫右侧二维码：",
                   18, 12, 620, 22)
        self.label("访问地址：", 18, 44, 80, 22)
        self.ctl("Edit", "", 98, 40, 372, 26, self.CID_ADDR,
                 win32con.ES_AUTOHSCROLL | win32con.ES_READONLY,
                 win32con.WS_EX_CLIENTEDGE)
        self.button("复制地址", 482, 38, 156, self.CID_COPY)
        st = (win32con.ES_MULTILINE | win32con.ES_READONLY |
              win32con.WS_VSCROLL | win32con.WS_BORDER)
        hstat = self.ctl("Edit", "", 18, 78, 400, 208, self.CID_STAT, st,
                         win32con.WS_EX_CLIENTEDGE)
        # 二维码改成按钮：可 Tab 聚焦（读屏朗读控件名与帮助文本）、有焦点框，
        # 回车 / 空格 / 鼠标点击都能全屏放大，低视力与全盲都好对准。
        qr = self.ctl("Button", "", 434, 78, 204, 204, self.CID_QR,
                      win32con.BS_BITMAP)
        self.button("全屏二维码(&Z)", 434, 286, 204, self.CID_QR_FULL)
        tip = [
            "使用步骤：",
            "一、复制地址（可经文件传输助手发送）到手机 Safari 或 Chrome 打开，或扫右侧二维码；"
            "首次访问点「高级 → 继续访问」接受自签证书。",
            "二、须同一 WiFi，路由器勿开 AP 隔离；防火墙提示选「允许访问网络」，勿用微信内置浏览器。",
            "三、相机连续取景并播报方向提示；浏览器不支持时自动降级为连拍，显示「拍一张并识别」。",
            "四、认出的文字在电脑端播报并追加到阅读器正文；手机播方向提示与扫到的文字。"
            "去重可在设置→阅读里关闭（关闭后每帧文字全部追加）。",
            "五、手机一连上，引导页会自动隐藏并回到正文，可浏览、编辑已追加文字；连接不断，文字继续追加。"
            "按 F8 键可随时重新显示引导页，配对码不变。",
            "六、结果可「保存为 TXT」；关窗口、Esc 或叉号都只隐藏窗口，识别服务继续、手机可随时重连；只有退出软件或关机才停止识别。",
            "七、二维码可放大查看；按 Esc 返回，配对不变。",
        ]
        ht = self.ctl("Edit", "", 18, 320, 620, 194, self.CID_TIP, st,
                      win32con.WS_EX_CLIENTEDGE)
        self.set_text(self.CID_TIP, "\r\n".join(tip))
        self.button("隐藏引导页(&H)", 18, 528, 168, self.CID_HIDE)
        self.button("保存为 TXT", 196, 528, 140, self.CID_SAVE)
        self.button("清空已识别文字", 344, 528, 140, self.CID_CLEAR)
        self.button("关闭窗口(&C)", 492, 528, 150, self.CID_CLOSE, default=True)
        try:
            import moxiang_a11y as a11y
            # 读屏提示：说明框内为精简后的书面语步骤；这里只给出
            # 聚焦时朗读的关键要点，各控件各司其职，不重复播报同一信息。
            a11y.annotate(self.hwnds[self.CID_HIDE], name="隐藏引导页，保持连接",
                          help_text="隐藏引导页并回到正文，连接与配对不变；"
                                    "文字继续追加并播报。按 F8 键或视图 → 手机相机实时识别可重新查看。")
            a11y.annotate(self.hwnds[self.CID_ADDR], name="访问地址",
                          help_text="完整访问地址，含配对码；Ctrl+C 复制。")
            a11y.annotate(self.hwnds[self.CID_COPY], name="复制地址",
                          help_text="把完整地址写入剪贴板，可经文件传输助手转至手机浏览器。")
            a11y.annotate(qr, name="访问二维码",
                          help_text="手机扫码打开实时识别页面。")
            a11y.annotate(self.hwnds[self.CID_QR_FULL], name="全屏二维码",
                          help_text="全屏显示二维码与访问地址，配对状态不变。")
            a11y.annotate(hstat, name="实时状态",
                          help_text="服务状态、方向提示、已识别帧数与已追加字数。")
            a11y.annotate(ht, name="使用说明",
                          help_text="要点：复制到手机浏览器或扫码；首次访问接受自签证书；"
                                    "须同一 WiFi；隐藏引导页不断联，视图菜单唤醒。")
        except Exception:
            pass

    def _enable(self, cid, on):
        try:
            win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
        except Exception:
            pass

    def _show_qr(self, url):
        # 用带 PID 的唯一文件名：多开/残留进程时各写各的，
        # 绝不会读到上一个进程遗留的旧二维码（旧码会报「配对码不正确」）。
        p = Path(os.environ.get("TEMP", ".")) / ("moxiang_live_qr_%d.bmp" % os.getpid())
        if not live.qrcode_bmp(url, p, 204):
            return
        try:
            _li = u32.LoadImageW
            _li.restype = ctypes.c_void_p
            _li.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                            wintypes.UINT, ctypes.c_int, ctypes.c_int,
                            wintypes.UINT]
            hbmp = _li(None, str(p), 0, 204, 204, 0x10)  # LR_LOADFROMFILE
            if hbmp:
                # 按钮位图用 BM_SETIMAGE（Static 才用 STM_SETIMAGE）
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

    def _qr_speak(self, text):
        """放大页播报：优先 NVDA 官方控制器（读屏主通道），失败回退 UIA 通知。

        阅读器状态栏的 UIA 通知在部分环境里会被读屏静默丢弃，全盲用户
        按回车放大后可能一句提示也听不到；这里显式请 NVDA 朗读一次。
        """
        try:
            import moxiang_speech
            if moxiang_speech.nvda_say(text):
                return
        except Exception:
            pass
        self._say(text, True)

    def _open_full_qr(self):
        """读屏聚焦二维码后按回车 / 空格，或鼠标点击二维码 / 全屏按钮。"""
        if self.done or self._hidden:
            return
        url = self._display_url() if self.svc.running else ""
        if not url:
            self._say("服务未开启，无法放大二维码。", True)
            return
        try:
            from moxiang_qr_viewer import QrFullscreenViewer
            QrFullscreenViewer(
                parent=self.hwnd, caption="手机相机实时识别",
                url=url, qr_fn=live.qrcode_bmp,
                speak=self._qr_speak,
                return_focus=self.hwnds[self.CID_QR]).show()
        except Exception as e:
            self._say("全屏二维码打开失败：%s" % str(e)[:80], True)

    def _notify(self):
        """服务线程 → 主线程：只投递消息，不碰任何控件。"""
        try:
            mid = getattr(self.app, "WM_APP_LIVE_TEXT", None)
            if not mid:
                # 常量定义在阅读器主模块里（模块级），窗口对象上没有时回退。
                import moxiang_reader
                mid = moxiang_reader.WM_APP_LIVE_TEXT
            if mid:
                win32gui.PostMessage(self.app.hwnd, mid, 0, 0)
        except Exception:
            pass

    def _on_connected(self):
        """手机浏览器首次打开页面：服务线程只投递消息给引导窗口，不碰控件。"""
        try:
            if win32gui.IsWindow(self.hwnd):
                win32gui.PostMessage(self.hwnd, self.WM_APP_LIVE_CONNECT, 0, 0)
        except Exception:
            pass

    def _screenreader_say(self, text):
        """走读屏主通道朗读提示：优先 NVDA 官方控制器，失败回退 UIA 通知。

        引导页隐藏后焦点已回到正文，仅写状态栏 / UIA 在部分读屏下会被静默
        丢弃；这里显式请 NVDA 念一次，保证全盲用户一定听到"已连接、引导已隐藏"。
        """
        try:
            import moxiang_speech
            if moxiang_speech.nvda_say(text):
                return
        except Exception:
            pass
        self._say(text, True)

    def _say(self, text, announce=False):
        try:
            fn = getattr(self.app, "_say", None)
            if fn:
                fn(text, force=True)
            elif announce and self.app.hwnd:
                from moxiang_reader import uia_notify
                uia_notify(self.app.hwnd, text)
        except Exception:
            pass

    def _refresh_stat(self, force=False):
        # 主路径：对话框定时器在本线程（主线程）里 drain 服务结果。
        # 服务线程只投递窗口消息，某些对话框消息循环会把它吞掉，
        # 因此这里无条件再取一次，保证文字追加与读屏播报不依赖消息派发。
        try:
            self.app._drain_live_text()
            self.app._flush_live_say()
        except Exception:
            pass
        if self._hidden:
            # 引导页隐藏时只做 drain：不刷隐藏控件、不发读屏事件，
            # 让用户安静地在正文里用光标浏览与编辑追加的文字。
            return
        s = self.svc.stats()
        hint = getattr(self.app, "_live_last_hint", "") or "（等待手机画面）"
        text = ("识别服务：%s\r\n" % ("已开启" if self.svc.running else "已停止")
                + "加密实时取景：%s\r\n" % ("可用" if self.svc.tls_ok else "不可用，自动用连拍")
                + "访问地址：%s\r\n" % (self._display_url() if self.svc.running else "（未开启）")
                + "已识别画面：%d 帧\r\n" % s["frames"]
                + "已追加文字：%d 字\r\n" % s["words"]
                + "重复文字过滤：%s\r\n" % (
                    "开启" if s.get("dedup", True) else "关闭（每帧全送）")
                + "最近方向提示：%s\r\n" % hint
                + "引擎状态：%s" % (s["engine_error"] or "正常"))
        if force or text != self._last_stat:
            self._last_stat = text
            self.set_text(self.CID_STAT, text)
            notify_a11y(self.hwnds[self.CID_STAT], 0x800C)  # NAMECHANGE

    # ---- 消息 ----
    def on_msg(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_TIMER and wparam == self.WM_TIMER_ID:
            self._refresh_stat()
            return 0
        if msg == self.WM_APP_LIVE_CONNECT:
            # 手机已连上：连接后引导页已无意义，自动隐藏回到阅读界面。
            # 文字进来时仍会实时刷新到正文（隐藏态 _refresh_stat 只做 drain）。
            if not self.done and not self._hidden:
                self._screenreader_say(
                    "手机已连接电脑，引导界面已隐藏，已回到阅读界面。"
                    "识别到的文字会实时显示在正文中。"
                    "如需重新显示引导界面，请按 F8 键。")
                self.hide(announce=False)
            return 0
        # 点窗口叉号 / 按 Esc 都只隐藏，不断开连接（隐藏窗口 ≠ 断联）。
        if msg == win32con.WM_CLOSE:
            self.hide()
            return 0
        if msg == win32con.WM_KEYDOWN and wparam == win32con.VK_ESCAPE:
            self.hide()
            return 0
        return super().on_msg(hwnd, msg, wparam, lparam)

    def on_key(self, hwnd, vk):
        # 焦点在二维码按钮上按回车/空格直接全屏放大；必须在
        # IsDialogMessageW 之前拦下，否则回车会跳到默认按钮。
        if (vk in (win32con.VK_RETURN, win32con.VK_SPACE)
                and hwnd == self.hwnds.get(self.CID_QR)):
            self._open_full_qr()
            return True
        return super().on_key(hwnd, vk)

    def hide(self, announce=True):
        """隐藏引导页但保持连接：结束本轮模态循环，窗口与服务都留在后台。

        与 close() 的区别：不销毁窗口、不停止服务、不换配对码；阅读器主窗口
        重新启用后，服务线程仍通过 WM_APP_LIVE_TEXT 把文字追加到正文。
        announce=False 用于「手机已连接」自动隐藏：提示语已由读屏主通道念过，
        这里不再重复播报。
        """
        if self.done or self._hidden:
            return
        self._hidden = True
        # 【修复假死】模态循环靠 while not self.done 退出，不能只靠投递
        # WM_APP_QUIT：该线程消息一旦在竞态中丢失/被别处消费，循环就永久
        # 卡住，主窗口被 EnableWindow(False) 后永不恢复——表现为识别后切回
        # 阅读器却点不动、像假死。这里与基类 close() 一样置 done，保证循环
        # 下一次判断必定退出；下方 WM_APP_QUIT 仅用于唤醒阻塞中的 GetMessageW。
        # resume() 会把 done 复位为 False，隐藏后仍能按 F8 叫回引导页。
        self.done = True
        # 定时器故意保留：隐藏窗口的 WM_TIMER 仍由主循环派发回来，
        # _refresh_stat 在隐藏态只负责 drain，作为通知消息的兜底，
        # 保证识别文字一定追加到正文，不依赖 PostMessage 是否送达。
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception:
            pass
        if announce:
            self._say("连接引导页已隐藏，实时识别仍在继续，认出的文字会继续追加到阅读器正文并播报。"
                      "想重新查看引导页，按 F8 键，或从「视图 → 手机相机实时识别」进入。", True)
        try:
            u32.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(),
                                   WM_APP_QUIT, 0, 0)
        except Exception:
            pass

    def resume(self):
        """从原入口重新唤醒隐藏的引导页：服务、地址与配对码都不变。"""
        if not self._hidden or not win32gui.IsWindow(self.hwnd):
            return False
        # hide() 为可靠结束模态循环置过 done=True；唤醒时必须复位为 False，
        # 否则紧接着的 run() 会因 done 已 True 立即退出，引导页刚显示就没了。
        self.done = False
        self._hidden = False
        try:
            self._refresh_stat(force=True)
        except Exception:
            pass
        self._say("连接引导页已重新显示，手机与电脑仍处于配对状态，地址与配对码没有变化。"
                  "再次隐藏可按 F8 键。", True)
        return True

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def on_command(self, cid, code, lparam):
        if cid == 2:  # IsDialogMessageW 把 Esc 转成 IDCANCEL
            self.hide()
        elif cid == self.CID_HIDE:
            self.hide()
        elif cid in (self.CID_QR, self.CID_QR_FULL):
            self._open_full_qr()
        elif cid == self.CID_COPY:
            url = self._display_url() if self.svc.running else ""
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
        elif cid == self.CID_SAVE:
            text = self.svc.appended_text()
            if not text.strip():
                self._say("还没有识别到文字，暂时没有可保存的内容。", True)
                return
            try:
                self._folder.mkdir(parents=True, exist_ok=True)
                p = self._folder / ("实时识别_%s.txt" % time.strftime("%Y%m%d_%H%M%S"))
                p.write_text(text, encoding="utf-8-sig")
                self._say("已保存到 %s，共 %d 字。" % (p, len(text)), True)
                os.startfile(str(self._folder))
            except Exception as e:
                self._say("保存失败：%s" % str(e)[:80], True)
        elif cid == self.CID_CLEAR:
            self.svc.clear_text()
            try:
                self.app._clear_live_text()
            except Exception:
                pass
            self._say("已清空本次实时识别的文字，正文恢复原样。", True)
            self._refresh_stat(force=True)
        elif cid == self.CID_CLOSE:
            # 软件没真正退出前一律只隐藏窗口、服务继续，便于手机随时重连。
            self.hide()

    def close(self, result=None):
        try:
            u32.KillTimer(self.hwnd, self.WM_TIMER_ID)
        except Exception:
            pass
        self._release_qr_bmp()
        # 外部服务由网关接入管理器随程序真退出统一停止，这里不重复 stop。
        if not getattr(self, "_external_svc", False):
            try:
                self.svc.stop()
            except Exception:
                pass
        try:
            self.app._live_dlg = None
        except Exception:
            pass
        super().close(result)
