# -*- coding: utf-8 -*-
"""阅读窗口：隐藏控件 / 全屏纯净阅读。

挂在 ReaderApp 上的方法，由 moxiang_reader 调用 install(ReaderApp) 注入。
入口：
    · 工具栏「隐藏控件」按钮、视图菜单「隐藏控件全屏阅读」、F11 快捷键
退出：
    · 再按 F11、或按 Esc、或把鼠标移到屏幕最顶端（面向只方便用鼠标的低视力用户）

实现要点：
    · 保存原窗口样式/位置、全部子控件可见状态、正文区原位置；
    · 窗口切 WS_POPUP 并铺满当前显示器（HWND_TOPMOST），菜单栏临时 SetMenu(0)；
    · 隐藏工具栏/状态栏/进度条等所有子控件，只留正文 RichEdit 填满窗口；
    · 退出时原样恢复，不丢目录/查找面板状态（进入前会先收起面板）；
    · 读屏通知用 _say（UIA 通知），读屏用户能立刻听到进入/退出状态。
"""
import ctypes
import time
from ctypes import wintypes

import win32api
import win32con
import win32gui

import moxiang_diag as _diag

EVENT_OBJECT_FOCUS = 0x8005
MONITOR_DEFAULTTONEAREST = 2
IMM_MARGIN = 16


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _monitor_rect(hwnd):
    """当前窗口所在显示器的整屏区域（含任务栏）；失败回退主屏。"""
    try:
        u = ctypes.windll.user32
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.MonitorFromWindow.restype = wintypes.HANDLE
        u.GetMonitorInfoW.argtypes = [wintypes.HANDLE,
                                      ctypes.POINTER(_MONITORINFO)]
        u.GetMonitorInfoW.restype = wintypes.BOOL
        hmon = u.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if hmon and u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            rc = mi.rcMonitor
            return rc.left, rc.top, rc.right, rc.bottom
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:_monitor_rect")
    return (0, 0, win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1))


def _imm_enter(self, announce=True):
    """隐藏全部操作控件，全屏显示正文。"""
    if getattr(self, "_immersive", False):
        return
    if not getattr(self, "current_path", ""):
        self._say("请先打开一本书，再隐藏控件全屏阅读。")
        return
    # 进入前收起目录/查找面板，避免隐藏后残留半开面板影响恢复。
    try:
        if getattr(self, "_toc_open", False):
            self._toc_close(focus=False, announce=False)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:enter_toc")
    try:
        if getattr(self, "_find_open", False):
            self._find_close_panel(focus_body=False, announce=False)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:enter_find")
    self._find_pending = False

    hwnd = self.hwnd
    rich = self.hwnds.get(self._ID["rich"])
    if not hwnd or not rich:
        return
    try:
        self._imm_style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        self._imm_placement = win32gui.GetWindowPlacement(hwnd)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:save_style")
        self._imm_style = None
        self._imm_placement = None
    try:
        self._imm_win_rect = win32gui.GetWindowRect(hwnd)
    except Exception:
        self._imm_win_rect = None
    try:
        l, t, r, b = win32gui.GetWindowRect(rich)
        cx, cy = win32gui.ClientToScreen(hwnd, (0, 0))
        self._imm_rich_rect = (l - cx, t - cy, r - l, b - t)
    except Exception:
        self._imm_rich_rect = None

    # 记录每个子控件原本是否可见，退出时照原样恢复（转换进度等不会错乱）。
    kids = []
    try:
        win32gui.EnumChildWindows(hwnd, lambda h, _p: kids.append(h) or True,
                                  None)
    except Exception:
        kids = list(self.hwnds.values())
    vis = {}
    for h in kids:
        if h == rich or not win32gui.IsWindow(h):
            continue
        try:
            vis[h] = bool(win32gui.IsWindowVisible(h))
        except Exception:
            pass
    self._imm_vis = vis
    self._immersive = True

    # 菜单栏先摘掉（句柄仍保留在 self.hmenu，退出时重建挂回）。
    try:
        win32gui.SetMenu(hwnd, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:detach_menu")

    style = self._imm_style
    if style is not None:
        try:
            new_style = ((style & ~win32con.WS_OVERLAPPEDWINDOW)
                         | win32con.WS_POPUP | win32con.WS_VISIBLE)
            win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, new_style)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_immersive.py:set_style")

    l, t, r, b = _monitor_rect(hwnd)
    try:
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_TOPMOST, l, t, r - l, b - t,
            win32con.SWP_FRAMECHANGED | win32con.SWP_SHOWWINDOW)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:set_pos")

    for h in list(vis.keys()):
        if win32gui.IsWindow(h):
            try:
                win32gui.ShowWindow(h, win32con.SW_HIDE)
            except Exception:
                pass

    try:
        cw, ch = win32gui.GetClientRect(hwnd)[2:4]
        win32gui.SetWindowPos(
            rich, 0, IMM_MARGIN, IMM_MARGIN,
            max(120, cw - IMM_MARGIN * 2),
            max(120, ch - IMM_MARGIN * 2),
            win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        win32gui.InvalidateRect(hwnd, None, True)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:resize_rich")

    try:
        win32gui.SetFocus(rich)
        self._notify_focus(rich)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:focus")
    # 进入后 450ms 内不响应「鼠标在屏幕顶端」恢复，避免点击按钮的手势误触。
    self._imm_arm_tick = win32api.GetTickCount() + 450
    if announce:
        self._say("已隐藏控件，全屏阅读中。按 Esc 或 F11 显示控件。")


def _imm_exit(self, announce=True):
    """恢复控件、菜单栏与窗口原位置。"""
    if not getattr(self, "_immersive", False):
        return
    self._immersive = False
    hwnd = self.hwnd
    style = getattr(self, "_imm_style", None)
    placement = getattr(self, "_imm_placement", None)
    rect = getattr(self, "_imm_win_rect", None)
    try:
        if style is not None:
            win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, style)
        if placement is not None:
            win32gui.SetWindowPlacement(hwnd, placement)
        elif rect:
            win32gui.SetWindowPos(
                hwnd, win32con.HWND_NOTOPMOST, rect[0], rect[1],
                rect[2] - rect[0], rect[3] - rect[1],
                win32con.SWP_FRAMECHANGED)
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
            | win32con.SWP_NOZORDER | win32con.SWP_FRAMECHANGED)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:restore_window")

    # 重建菜单并挂回窗口（含菜单项勾选状态刷新）。
    try:
        self._refresh_menus()
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:refresh_menu")

    vis = getattr(self, "_imm_vis", {}) or {}
    for h, on in vis.items():
        if win32gui.IsWindow(h):
            try:
                win32gui.ShowWindow(h, win32con.SW_SHOW if on
                                    else win32con.SW_HIDE)
            except Exception:
                pass

    rich = self.hwnds.get(self._ID["rich"])
    rr = getattr(self, "_imm_rich_rect", None)
    if rich and rr:
        try:
            x, y, w, h = rr
            win32gui.SetWindowPos(rich, 0, x, y, w, h,
                                  win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_immersive.py:restore_rich")
    try:
        win32gui.InvalidateRect(hwnd, None, True)
    except Exception:
        pass
    if rich:
        try:
            win32gui.SetFocus(rich)
            self._notify_focus(rich)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_immersive.py:focus_back")
    if announce:
        self._say("已显示控件。")


def _imm_toggle(self):
    if getattr(self, "_immersive", False):
        self._imm_exit()
    else:
        self._imm_enter()


def _imm_tick(self):
    """100ms 定时器：隐藏控件时，鼠标移到屏幕顶端即恢复控件，方便鼠标用户。"""
    if not getattr(self, "_immersive", False):
        return
    now = win32api.GetTickCount()
    if now < getattr(self, "_imm_arm_tick", 0):
        return
    try:
        # 模态对话框/其他程序在前台时不响应，避免误触。
        if win32gui.GetForegroundWindow() != self.hwnd:
            return
        x, y = win32api.GetCursorPos()
        l, t, r, b = win32gui.GetWindowRect(self.hwnd)
        if l <= x <= r and y <= t + 4:
            self._imm_exit()
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_immersive.py:tick")


def _notify_focus(self, hwnd):
    from moxiang_reader_ui import notify_a11y
    notify_a11y(hwnd, EVENT_OBJECT_FOCUS)


_METHODS = {
    "_imm_enter": _imm_enter,
    "_imm_exit": _imm_exit,
    "_imm_toggle": _imm_toggle,
    "_imm_tick": _imm_tick,
    "_notify_focus": _notify_focus,
}


def install(cls):
    import moxiang_reader as R
    cls._ID = R.ID
    for name, fn in _METHODS.items():
        setattr(cls, name, fn)
    return cls
