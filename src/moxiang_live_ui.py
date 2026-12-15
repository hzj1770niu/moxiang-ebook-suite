# -*- coding: utf-8 -*-
"""「手机相机实时识别」窗口：地址、二维码、复制、开关服务、状态与文字保存。

打开窗口即启动局域网服务，关闭窗口即停止监听；手机端每帧识别结果由服务
线程通过窗口消息通知阅读器主线程，不在服务线程里碰任何 Win32 控件。
"""
import ctypes
import os
import time
import win32con
import win32gui
from ctypes import wintypes
from pathlib import Path

from moxiang_reader_ui import ModalDialog, notify_a11y, u32

import moxiang_live_ocr as live


class LiveOcrDialog(ModalDialog):
    W, H = 660, 610
    CID_ADDR, CID_COPY, CID_QR = 2701, 2702, 2703
    CID_STAT, CID_TIP = 2704, 2705
    CID_SAVE, CID_CLEAR, CID_CLOSE = 2706, 2707, 2708
    WM_TIMER_ID = 9

    def __init__(self, app):
        super().__init__(app, "手机相机实时识别")
        self.svc = live.LiveOcrService(notify=self._notify)
        self._last_stat = ""
        self._folder = Path(app.settings.get(
            "live_ocr_dir",
            str(Path(os.environ.get("APPDATA") or Path.home()) /
                "电子书阅读器" / "实时识别文字")))
        self._build()
        info = self.svc.start()
        if not info.get("ok"):
            self.set_text(self.CID_STAT, "服务启动失败：" + info.get("error", ""))
            self._say("实时识别服务启动失败：" + info.get("error", ""), True)
            self._enable(self.CID_COPY, False)
        else:
            # 实时取景必须用加密连接；只有证书不可用时才退回普通连拍地址。
            url = self.svc.best_url()
            self.set_text(self.CID_ADDR, url)
            self._show_qr(url)
            self._say("手机相机实时识别已开启，地址 %s；请复制到手机浏览器或扫码打开。"
                      % url, True)
        self._refresh_stat(force=True)
        u32.SetTimer(self.hwnd, self.WM_TIMER_ID, 700, None)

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
        qr = self.ctl("Static", "", 434, 78, 204, 204, self.CID_QR,
                      win32con.SS_BITMAP, tabstop=False)
        tip = [
            "使用步骤：",
            "一、点「复制地址」，通过微信文件传输助手发给自己，在手机 Safari 或 Chrome 地址栏粘贴打开；也可以直接扫右侧二维码。",
            "二、首次打开若提示证书不安全，点「高级 → 继续访问」即可（局域网自签证书，只用于本机服务）。",
            "三、相机打开后手机会连续取景并中文播报方向提示：把手机向右移一点、向左移一点、再靠近一点、已对准等；若浏览器不给连续取景，会自动降级为连拍模式，显示「拍一张并识别」按钮。",
            "四、认出文字后电脑这边立刻用读屏播报，并直接追加到阅读器正文；手机上只播报方向提示，不重复念文字。",
            "五、识别结果可直接「保存为 TXT」，或点「关闭并停止识别」结束；服务只在本窗口打开期间运行。",
            "注意：手机与电脑需在同一 WiFi，路由器不要开 AP 隔离；首次开启若弹出 Windows 防火墙提示，请点「允许访问网络」。不要在微信内置浏览器里直接点开链接。",
        ]
        ht = self.ctl("Edit", "", 18, 300, 620, 214, self.CID_TIP, st,
                      win32con.WS_EX_CLIENTEDGE)
        self.set_text(self.CID_TIP, "\r\n".join(tip))
        self.button("保存为 TXT", 18, 528, 176, self.CID_SAVE)
        self.button("清空已识别文字", 208, 528, 196, self.CID_CLEAR)
        self.button("关闭并停止识别", 430, 528, 208, self.CID_CLOSE, default=True)
        try:
            import moxiang_a11y as a11y
            a11y.annotate(self.hwnds[self.CID_ADDR], name="访问地址",
                          help_text="手机浏览器要打开的完整地址，含配对码；可 Tab 选中后 Ctrl+C 复制")
            a11y.annotate(self.hwnds[self.CID_COPY], name="复制地址",
                          help_text="把完整地址写入剪贴板，可发到微信文件传输助手再粘贴到手机浏览器")
            a11y.annotate(qr, name="访问二维码",
                          help_text="用手机相机或微信扫一扫直接打开实时识别页面")
            a11y.annotate(hstat, name="实时状态",
                          help_text="服务状态、方向提示、已识别帧数与已追加字数")
            a11y.annotate(ht, name="使用说明",
                          help_text="手机相机实时识别的完整步骤与注意事项")
        except Exception:
            pass

    def _enable(self, cid, on):
        try:
            win32gui.EnableWindow(self.hwnds[cid], 1 if on else 0)
        except Exception:
            pass

    def _show_qr(self, url):
        p = Path(os.environ.get("TEMP", ".")) / "moxiang_live_qr.bmp"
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
                old = u32.SendMessageW(self.hwnds[self.CID_QR], 0x0172, 0, hbmp)
                if old:
                    ctypes.windll.gdi32.DeleteObject(ctypes.c_void_p(old))
        except Exception:
            pass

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
        s = self.svc.stats()
        hint = getattr(self.app, "_live_last_hint", "") or "（等待手机画面）"
        text = ("识别服务：%s\r\n" % ("已开启" if self.svc.running else "已停止")
                + "加密实时取景：%s\r\n" % ("可用" if self.svc.tls_ok else "不可用，自动用连拍")
                + "访问地址：%s\r\n" % (self.svc.best_url() if self.svc.running else "（未开启）")
                + "已识别画面：%d 帧\r\n" % s["frames"]
                + "已追加文字：%d 字\r\n" % s["words"]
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
        return super().on_msg(hwnd, msg, wparam, lparam)

    def _first_focus(self):
        return self.hwnds[self.CID_COPY]

    def on_command(self, cid, code, lparam):
        if cid == self.CID_COPY:
            url = self.svc.best_url() if self.svc.running else ""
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
            self.close(True)

    def close(self, result=None):
        try:
            u32.KillTimer(self.hwnd, self.WM_TIMER_ID)
        except Exception:
            pass
        try:
            self.svc.stop()
        except Exception:
            pass
        try:
            self.app._live_dlg = None
        except Exception:
            pass
        super().close(result)
