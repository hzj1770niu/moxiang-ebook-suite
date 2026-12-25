# -*- coding: utf-8 -*-
"""原图预览窗口：用阅读器打开图片格式时，在识别文字的同时显示原始图片。

用户 2026-12-23 要求：
  「当我们通过电子书阅读器打开任何图片格式，识别出文字的同时也要在屏幕上
    看到原图显示」。

设计要点：
  · 独立伴侣窗口：用 SW_SHOWNOACTIVATE 显示，打开瞬间不抢正文焦点，
    读屏仍从阅读区连读；用户点它或 Alt+Tab 过去后可用键盘操作，
    主窗口右侧有空位就并排放。
  · 只做显示：不改写 OCR 文本、不改变阅读区控件与 RTF 渲染，图片解码
    复用 PIL（含 pillow_heif，与 core.read_image 同一口径）。
  · 读屏无障碍：窗口有中文名称/帮助文本/快捷键动态注解，打开、关闭、
    缩放、平移都通过主程序的 UIA 通知朗读；F7 从菜单/键盘都能呼出，
    Esc / 加减号 / 0 / 方向键全部可用，不需要鼠标。
  · 高对比度模式下背景用系统画刷，不引入硬编码颜色。
"""
from __future__ import annotations

import moxiang_diag as _diag
import ctypes
import os
from ctypes import wintypes
from pathlib import Path

import win32con
import win32gui

# 窗口过程必须是模块级可引用的可调用对象；pywin32 只保存函数指针，
# 这里用字典保活实例，避免 Python 对象被回收后回调崩溃。
_LIVE = {}

SPI_GETWORKAREA = 0x0030
STM_SETIMAGE = 0x0172
GWL_STYLE = -16
SWP_FRAMECHANGED = 0x0020
WM_COMMAND = 0x0111
BN_CLICKED = 0


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


def _work_area():
    try:
        r = _RECT()
        if ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_image_view.py:52")
    import win32api
    return (0, 0, win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1))


class ImageViewer:
    """原图预览窗口（每个阅读器实例一个，复用窗口不重复创建）。"""

    CLASS = "MoxiangImageView"

    def __init__(self, owner):
        self.owner = owner
        self.hwnd = 0
        self.path = ""
        self.img = None
        self.dib = None
        self.zoom = 1.0
        self.pan_x = 0
        self.pan_y = 0
        self.visible = False
        self.fullscreen = False
        self.btn_hwnd = 0
        self._restore_rect = None
        self._registered = False
        # 本批拖入/粘贴/多选的图片，按追加顺序排列；PageUp/PageDown 翻张。
        self.paths = []
        self.index = -1

    # ---------------- 对外接口 ----------------
    def reset_paths(self):
        """换书 / 开新一批时清空图片列表，不让上一批图混进翻页。"""
        self.paths = []
        self.index = -1

    def page(self, delta):
        """翻到上一张 / 下一张；只有一张时给一句简短回执。"""
        if len(self.paths) < 2:
            self._announce("只有一张图片。")
            return True
        i = max(0, min(len(self.paths) - 1, self.index + delta))
        if i == self.index:
            self._announce("已经是第 %d 张，共 %d 张。"
                          % (self.index + 1, len(self.paths)))
            return True
        self.index = i
        self.show(self.paths[i], announce=False)
        self._announce("第 %d 张，共 %d 张。" % (i + 1, len(self.paths)))
        return True

    def show(self, path, announce=True):
        """显示指定图片的原图；失败只播报原因，绝不打断阅读。

        路径已在本批列表里就只更新序号，否则按顺序追加，供翻页使用。
        """
        try:
            im = self._open_image(path)
        except Exception as e:
            self._announce("原图打不开：%s" % str(e)[:60])
            return False
        self.img, self.path = im, str(path)
        try:
            self.index = self.paths.index(str(path))
        except ValueError:
            self.paths.append(str(path))
            self.index = len(self.paths) - 1
        try:
            from PIL import ImageWin
            # Dib 只接受 RGB / L 等常规模式，转换在 _open_image 完成。
            self.dib = ImageWin.Dib(im)
        except Exception as e:
            self._announce("原图无法显示：%s" % str(e)[:60])
            return False
        self.zoom, self.pan_x, self.pan_y = 1.0, 0, 0
        try:
            if not self.hwnd or not win32gui.IsWindow(self.hwnd):
                self._create()
            name = Path(str(path)).name
            win32gui.SetWindowText(self.hwnd, "原图 - %s" % name)
            if not self.fullscreen:
                self._place()
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            self.visible = True
            win32gui.InvalidateRect(self.hwnd, None, True)
            if announce:
                self._announce("已显示原图：%s。按 F7 可再次呼出或关闭，Esc 关闭，加减号缩放。" % name)
        except Exception as e:
            self._announce("原图窗口打开失败：%s" % str(e)[:60])
            return False
        return True

    def hide(self, announce=True):
        if self.fullscreen:
            self.exit_fullscreen(announce=False)
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            try:
                win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_image_view.py:149")
        self.visible = False
        if announce:
            self._announce("已关闭原图窗口，正文阅读不受影响。")

    def toggle(self):
        if self.visible:
            self.hide()
            return
        p = self.path or getattr(self.owner, "current_path", "")
        if not p:
            self._announce("请先打开一张图片。")
            return
        self.show(p)

    def close(self):
        """程序退出时真正销毁窗口。"""
        self.visible = False
        if self.fullscreen:
            self.exit_fullscreen(announce=False)
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            try:
                win32gui.DestroyWindow(self.hwnd)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_image_view.py:173")
        self.hwnd = 0
        self.img = self.dib = None
        _LIVE.pop(id(self), None)

    # ---------------- 内部实现 ----------------
    def _announce(self, text):
        try:
            self.owner._say(text)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:183")

    # ---------------- 全屏（F11 / 全屏按钮 / 读屏对象浏览） ----------------
    def toggle_fullscreen(self):
        """F11、菜单、窗口内「全屏」按钮共用的切换入口。"""
        if not self.visible:
            self._announce("请先打开一张图片。")
            return
        if self.fullscreen:
            self.exit_fullscreen()
        else:
            self._enter_fullscreen()

    def _screen_rect(self):
        import win32api
        return (0, 0, win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1))

    def _enter_fullscreen(self):
        if self.fullscreen or not self.hwnd or not win32gui.IsWindow(self.hwnd):
            return
        try:
            self._restore_rect = win32gui.GetWindowRect(self.hwnd)
            style = win32gui.GetWindowLong(self.hwnd, GWL_STYLE)
            style = (style & ~win32con.WS_OVERLAPPEDWINDOW) | win32con.WS_POPUP
            win32gui.SetWindowLong(self.hwnd, GWL_STYLE, style)
            l, t, r, b = self._screen_rect()
            win32gui.SetWindowPos(
                self.hwnd, win32con.HWND_TOPMOST, l, t, r - l, b - t,
                win32con.SWP_NOACTIVATE | SWP_FRAMECHANGED)
            self.fullscreen = True
            self._layout_button()
            self._sync_button()
            win32gui.InvalidateRect(self.hwnd, None, True)
            # 用户要求：全屏后必须听到「已全屏」提示。
            self._announce("已全屏。按 F11 或 Esc 退出全屏。")
        except Exception as e:
            self._announce("全屏失败：%s" % str(e)[:60])

    def exit_fullscreen(self, announce=True):
        if not self.fullscreen or not self.hwnd or not win32gui.IsWindow(self.hwnd):
            self.fullscreen = False
            return
        try:
            style = win32gui.GetWindowLong(self.hwnd, GWL_STYLE)
            style = (style & ~win32con.WS_POPUP) | win32con.WS_OVERLAPPEDWINDOW
            win32gui.SetWindowLong(self.hwnd, GWL_STYLE, style)
            rect = self._restore_rect or (100, 100, 740, 820)
            win32gui.SetWindowPos(
                self.hwnd, win32con.HWND_NOTOPMOST,
                rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1],
                win32con.SWP_NOACTIVATE | SWP_FRAMECHANGED)
            self.fullscreen = False
            self._layout_button()
            self._sync_button()
            win32gui.InvalidateRect(self.hwnd, None, True)
            if announce:
                self._announce("已退出全屏。")
        except Exception as e:
            self.fullscreen = False
            if announce:
                self._announce("退出全屏失败：%s" % str(e)[:60])

    def _layout_button(self):
        """把「全屏 / 退出全屏」按钮摆在窗口角落；读屏对象浏览可到达。"""
        if not self.btn_hwnd or not win32gui.IsWindow(self.btn_hwnd):
            return
        try:
            _l, _t, r, _b = win32gui.GetClientRect(self.hwnd)
            w, h = 100, 28
            x, y = (8, 8) if self.fullscreen else (max(0, r - w - 8), 8)
            win32gui.SetWindowPos(self.btn_hwnd, 0, x, y, w, h,
                                  win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:256")

    def _sync_button(self):
        """按钮文字与 UIA 动态注解随全屏状态同步，NVDA 对象导航能读到。"""
        if not self.btn_hwnd or not win32gui.IsWindow(self.btn_hwnd):
            return
        name = "退出全屏" if self.fullscreen else "全屏"
        try:
            win32gui.SetWindowText(self.btn_hwnd, name)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:266")
        try:
            import moxiang_a11y as a11y
            a11y.annotate(
                self.btn_hwnd, name=name,
                help_text=("退出全屏，回到并排原图窗口。" if self.fullscreen else
                           "把原图放大到整个屏幕显示；按 F11 也可全屏。"),
                shortcut="F11")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:275")

    @staticmethod
    def _open_image(path):
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:284")
        im = Image.open(str(path))
        try:
            im = ImageOps.exif_transpose(im)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:289")
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        # 超大图（扫描图 6000×8000）先按显示上限缩小，避免 DIB 占几百 MB；
        # 显示窗口最大不过一屏，缩到 2400 像素足够清晰且不影响 OCR 原图。
        try:
            w, h = im.size
            if max(w, h) > 2400:
                k = 2400.0 / max(w, h)
                im = im.resize((max(1, int(w * k)), max(1, int(h * k))),
                               Image.LANCZOS)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:301")
        return im.copy()

    def _create(self):
        hInst = win32gui.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hInst
        wc.lpszClassName = self.CLASS
        wc.lpfnWndProc = self.wnd_proc
        wc.hbrBackground = win32con.COLOR_WINDOW + 1
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error as _e:
            _diag.swallow(_e, "moxiang_image_view.py:316")
        self._registered = True
        parent = getattr(self.owner, "hwnd", 0)
        self.hwnd = win32gui.CreateWindowEx(
            0, self.CLASS, "原图",
            win32con.WS_OVERLAPPEDWINDOW | win32con.WS_CLIPCHILDREN,
            100, 100, 640, 720, parent, 0, hInst, None)
        _LIVE[id(self)] = self
        try:
            import moxiang_a11y as a11y
            a11y.annotate(self.hwnd,
                          name="原图预览",
                          help_text="显示当前打开图片的原始画面。按加号放大、减号缩小、"
                                    "0 适应窗口、方向键平移、Home 回到中央、"
                                    "PageUp 上一张、PageDown 下一张、"
                                    "F11 全屏、Esc 关闭窗口。",
                          shortcut="F7")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:334")
        # 真实按钮控件：读屏对象浏览 / Tab 可直接到达「全屏」「退出全屏」，
        # 不依赖只能靠快捷键的操作，满足读屏无障碍要求。
        try:
            self.btn_hwnd = win32gui.CreateWindowEx(
                0, "Button", "全屏",
                win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_TABSTOP,
                0, 0, 10, 10, self.hwnd, 1001, hInst, None)
        except Exception:
            self.btn_hwnd = 0
        self._layout_button()
        self._sync_button()
        return self.hwnd

    def _place(self):
        """主窗口右侧有空间就并排放，否则落在屏幕右侧并略微重叠。"""
        wl, wt, wr, wb = _work_area()
        try:
            ml, mt, mr, mb = win32gui.GetWindowRect(self.owner.hwnd)
        except Exception:
            ml, mt, mr, mb = wl, wt, wl + 1000, wb
        avail = wr - mr - 12
        w = max(360, min(720, avail if avail >= 360 else int((wr - wl) * 0.42)))
        max_h = max(420, min(int((wb - wt) * 0.86), 860))
        # 按图片长宽比给窗口定高，避免上下的大片空白；缩放时窗口不跟着变，
        # 仍以客户区居中绘制。
        try:
            _cl, _ct, cr0, cb0 = win32gui.GetClientRect(self.hwnd)
            _wl, _wt, _wr, _wb = win32gui.GetWindowRect(self.hwnd)
            ov_w = (_wr - _wl) - cr0
            ov_h = (_wb - _wt) - cb0
            iw, ih = self.img.size if self.img else (1, 1)
            ch = int(w * float(ih) / max(1, float(iw)))
            h = max(360, min(max_h, ch + ov_h))
            w = min(w, max(360, int((h - ov_h) * float(iw) / max(1, float(ih))) + ov_w))
        except Exception:
            h, ov_w, ov_h = max_h, 0, 0
        x = mr + 12 if avail >= 360 else max(wl, wr - w - 10)
        y = max(wt, mt)
        if y + h > wb:
            y = max(wt, wb - h)
        x = min(x, max(wl, wr - w))
        win32gui.SetWindowPos(self.hwnd, 0, x, y, int(w), int(h),
                              win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)

    def _paint(self, hwnd):
        try:
            hdc, ps = win32gui.BeginPaint(hwnd)
        except Exception:
            return 0
        try:
            _l, _t, r, b = win32gui.GetClientRect(hwnd)
            cw, ch = max(1, r), max(1, b)
            try:
                win32gui.FillRect(hdc, (0, 0, cw, ch),
                                  win32gui.GetSysColorBrush(win32con.COLOR_WINDOW))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_image_view.py:391")
            if self.dib is not None and self.img is not None:
                iw, ih = self.img.size
                scale = min(cw / float(iw), ch / float(ih)) * self.zoom
                dw, dh = max(1, int(iw * scale)), max(1, int(ih * scale))
                x = (cw - dw) // 2 + self.pan_x
                y = (ch - dh) // 2 + self.pan_y
                self.dib.draw(hdc, (x, y, x + dw, y + dh))
        finally:
            try:
                win32gui.EndPaint(hwnd, ps)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_image_view.py:403")
        return 0

    def handle_key(self, vk):
        """键盘操作；返回 True 表示这条消息已消费（供消息循环提前拦截）。"""
        if vk == win32con.VK_ESCAPE:
            if self.fullscreen:
                self.exit_fullscreen()
            else:
                self.hide()
            return True
        if vk == 0x7A:   # F11：全屏 / 退出全屏
            self.toggle_fullscreen()
            return True
        if vk in (win32con.VK_PRIOR, 0xDB):   # PageUp / [ ：上一张
            return self.page(-1)
        if vk in (win32con.VK_NEXT, 0xDD):    # PageDown / ] ：下一张
            return self.page(1)
        if vk in (win32con.VK_ADD, 0xBB):   # 小键盘 + / 主键盘 =
            self.zoom = min(4.0, self.zoom * 1.25)
            self._announce("原图放大到 %d%%。" % int(self.zoom * 100))
        elif vk in (win32con.VK_SUBTRACT, 0xBD):   # 小键盘 - / 主键盘 -
            self.zoom = max(0.25, self.zoom / 1.25)
            self._announce("原图缩小到 %d%%。" % int(self.zoom * 100))
        elif vk == ord("0"):
            self.zoom, self.pan_x, self.pan_y = 1.0, 0, 0
            self._announce("原图已适应窗口。")
        elif vk == win32con.VK_HOME:
            self.pan_x = self.pan_y = 0
            self._announce("原图回到中央。")
        elif vk in (win32con.VK_LEFT, win32con.VK_RIGHT,
                    win32con.VK_UP, win32con.VK_DOWN):
            step = 60
            if vk == win32con.VK_LEFT:
                self.pan_x += step
            elif vk == win32con.VK_RIGHT:
                self.pan_x -= step
            elif vk == win32con.VK_UP:
                self.pan_y += step
            else:
                self.pan_y -= step
        else:
            return False
        try:
            win32gui.InvalidateRect(self.hwnd, None, True)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:449")
        return True

    def wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == win32con.WM_PAINT:
                return self._paint(hwnd)
            if msg == WM_COMMAND and lparam == self.btn_hwnd:
                self.toggle_fullscreen()
                return 0
            if msg == win32con.WM_SIZE:
                self._layout_button()
                win32gui.InvalidateRect(hwnd, None, True)
                return 0
            if msg == win32con.WM_CLOSE:
                self.hide()
                return 0
            if msg == win32con.WM_DESTROY:
                self.visible = False
                _LIVE.pop(id(self), None)
                return 0
        except Exception as _e:
            _diag.swallow(_e, "moxiang_image_view.py:471")
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
