# -*- coding: utf-8 -*-
"""通知区域（托盘）支持 —— 转换工坊 / 电子书阅读器共用。

提供：
  * 主界面按 Esc 隐藏窗口（无需开关），后台朗读 / 转换继续运行；
  * 隐藏瞬间通过 UIA 通知通道 + 系统气泡通知朗读提示；
  * 通知区域图标（Win+B 可达），tip 文本即读屏读到的图标名称；
  * 图标回车 / 单击 / 双击恢复窗口；桌面快捷方式再次启动也恢复而非新开实例；
  * 右键上下文菜单 = 主界面 Alt 菜单的完整副本 + 「显示主窗口」+「退出」，
    菜单项沿用原命令号，选中后转发给主窗口的 _on_menu，行为与主菜单完全一致；
  * 顶部灰显状态行 + tip 实时显示转换进度（书名 / 百分比 / 队列），类迅雷；
  * Alt+F4 与「文件 → 退出」路径完全不变。

纯 Win32 + pywin32，不引入新依赖。
"""
import moxiang_diag as _diag
import ctypes
import os
from ctypes import wintypes

import win32gui
import win32con
import win32api

u32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32

# ---- 自定义消息（避开两个软件已占用的 WM_APP+1/2/3/4/7/21）----
WM_TRAY = win32con.WM_APP + 9          # 托盘回调（lparam 低字 = 鼠标/键盘事件）
WM_TRAY_RESTORE = win32con.WM_APP + 10  # 单实例转发：把已有窗口恢复出来

TRAY_CMD_SHOW = 5998
TRAY_CMD_HIDE = 5999
TRAY_CMD_STATUS = 5997                 # 灰显状态行，点击忽略
TRAY_CMD_EXIT = 5004                   # == MID["file_exit"] / MID_FILE_EXIT
# 转换控制：托盘右键直接暂停/继续/停止/取消，不必先恢复主窗口。
TRAY_CMD_PAUSE = 5996
TRAY_CMD_RESUME = 5995
TRAY_CMD_STOP = 5994
TRAY_CMD_CANCEL = 5993
TRAY_CMD_SHUTDOWN_AFTER = 5992  # 转换完成后关机（点击切换勾选；倒计时中点击取消）
TRAY_CMD_CONVERTER = 5991       # 3.0 合并版：打开转换界面（转发主窗口命令号）

# ---- Shell_NotifyIcon 常量 ----
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 1, 2, 4, 16, 0x80
NIIF_NONE, NIIF_INFO = 0, 1

WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
NIN_SELECT = win32con.WM_USER + 0      # 0x0400 键盘回车选中图标
NIN_KEYSELECT = win32con.WM_USER + 1   # 0x0401

# ---- 菜单常量 ----
MF_STRING, MF_GRAYED, MF_CHECKED, MF_POPUP, MF_SEPARATOR = 0, 1, 8, 16, 0x800
MFS_GRAYED, MFS_DISABLED, MFS_CHECKED = 0x3, 0x3, 0x8
MFT_STRING, MFT_SEPARATOR = 0, 0x800
MIIM_STATE, MIIM_ID, MIIM_SUBMENU, MIIM_FTYPE, MIIM_STRING = 1, 2, 4, 0x100, 0x40
TPM_RETURNCMD, TPM_RIGHTBUTTON, TPM_LEFTALIGN, TPM_VERTICAL = 0x100, 0x2, 0, 0x40


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
        ("uTimeout", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class MENUITEMINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT), ("fMask", wintypes.UINT),
        ("fType", wintypes.UINT), ("fState", wintypes.UINT),
        ("wID", wintypes.UINT), ("hSubMenu", wintypes.HMENU),
        ("hbmpChecked", wintypes.HBITMAP), ("hbmpUnchecked", wintypes.HBITMAP),
        ("dwItemData", ctypes.c_size_t), ("dwTypeData", wintypes.LPWSTR),
        ("cch", wintypes.UINT), ("hbmpItem", wintypes.HBITMAP),
    ]


shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL
u32.GetMenuItemCount.argtypes = [wintypes.HMENU]
u32.GetMenuItemCount.restype = ctypes.c_int
u32.GetMenuItemInfoW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                 wintypes.BOOL, ctypes.c_void_p]
u32.GetMenuItemInfoW.restype = wintypes.BOOL
u32.TrackPopupMenuEx.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                 ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
u32.TrackPopupMenuEx.restype = wintypes.UINT


def _menu_item_text(hmenu, index):
    """读取第 index 项的文本、命令号、状态与子菜单句柄。"""
    mii = MENUITEMINFOW()
    mii.cbSize = ctypes.sizeof(MENUITEMINFOW)
    mii.fMask = MIIM_FTYPE | MIIM_ID | MIIM_STATE | MIIM_SUBMENU | MIIM_STRING
    mii.dwTypeData = None
    mii.cch = 0
    if not u32.GetMenuItemInfoW(hmenu, index, True, ctypes.byref(mii)):
        return None
    if mii.fType & MFT_SEPARATOR:
        return ("", 0, 0, 0, True)
    text = ""
    if mii.fType == MFT_STRING or not (mii.fType & (MFT_SEPARATOR | 0x4)):
        n = max(1, int(mii.cch or 0))
        buf = ctypes.create_unicode_buffer(n + 2)
        mii.dwTypeData = ctypes.cast(buf, wintypes.LPWSTR)
        mii.cch = len(buf)
        if u32.GetMenuItemInfoW(hmenu, index, True, ctypes.byref(mii)):
            text = buf.value or ""
    return (text, int(mii.wID), int(mii.fState),
            int(mii.hSubMenu or 0), False)


def _clone_menu(src):
    """深拷贝一份菜单（含子菜单、灰化/勾选状态），不共享句柄。

    必须深拷贝：TrackPopupMenu 之后要销毁弹出菜单，若直接把主菜单的
    子菜单句柄挂进去，DestroyMenu 会连带销毁主菜单，主界面 Alt 菜单就没了。
    """
    dst = win32gui.CreatePopupMenu()
    n = u32.GetMenuItemCount(src)
    for i in range(max(0, n)):
        info = _menu_item_text(src, i)
        if not info:
            continue
        text, cid, state, sub, is_sep = info
        if is_sep:
            win32gui.AppendMenu(dst, MF_SEPARATOR, 0, "")
            continue
        flags = MF_STRING
        if state & MFS_GRAYED:
            flags |= MF_GRAYED
        if state & MFS_CHECKED:
            flags |= MF_CHECKED
        if sub:
            sub_copy = _clone_menu(sub)
            win32gui.AppendMenu(dst, flags | MF_POPUP, int(sub_copy),
                                text or "菜单")
        else:
            win32gui.AppendMenu(dst, flags, cid, text or "")
    return dst


def _load_icon(path):
    """从 .ico 加载 16x16 图标；失败回退系统默认图标。"""
    if path and os.path.isfile(path):
        try:
            h = win32gui.LoadImage(0, path, win32con.IMAGE_ICON, 16, 16,
                                   win32con.LR_LOADFROMFILE)
            if h:
                return h
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:160")
    try:
        return win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
    except Exception:
        return 0


class Tray:
    """托盘控制器。app 需要提供 hwnd、hmenu（主菜单）与 notify(text) 回调。"""

    def __init__(self, hwnd, app, base_tip, icon_path=None,
                 notify=None, on_hide=None, on_restore=None,
                 shutdown_after=False):
        self.hwnd = hwnd
        self.app = app
        self.base_tip = base_tip
        self.tip = base_tip
        self.status_line = ""
        self.hicon = _load_icon(icon_path)
        self.notify = notify or (lambda t: None)
        self.on_hide = on_hide
        self.on_restore = on_restore
        self.added = False
        self.hidden = False
        self.running = False      # 是否正在转换：决定右键菜单是否显示控制项
        self.paused = False       # 已暂停时「暂停」变为「继续」
        # 「转换完成后关机」勾选态。仅转换工坊传 True 启用；阅读器没有队列
        # 完成概念，菜单里不会出现这一项。
        self.shutdown_enabled = bool(shutdown_after)
        self.shutdown_after = False
        self.shutdown_pending = False   # 已发起 60 秒倒计时，此时菜单变「取消自动关机」
        self._host = 0
        self._make_host()
        self.add()

    def set_state(self, running, paused=False):
        """主界面同步「是否在转换、是否已暂停」，右键菜单据此切换文案。"""
        self.running = bool(running)
        self.paused = bool(paused)

    def set_shutdown_after(self, on):
        """同步「转换完成后关机」勾选态；菜单每次弹出都现读这个标志。"""
        if self.shutdown_enabled:
            self.shutdown_after = bool(on)

    def set_shutdown_pending(self, on):
        """同步倒计时状态：倒计时中菜单项变成「取消自动关机」。"""
        if self.shutdown_enabled:
            self.shutdown_pending = bool(on)

    # ---- 菜单宿主：窗口隐藏时也需要一个可见的前台窗口承载弹出菜单 ----
    def _make_host(self):
        try:
            hinst = win32api.GetModuleHandle(None)
            self._host = win32gui.CreateWindowEx(
                win32con.WS_EX_TOOLWINDOW, "Static", "",
                win32con.WS_POPUP, -32000, -32000, 1, 1,
                self.hwnd, 0, hinst, None)
        except Exception:
            self._host = 0

    def _nid(self, flags, tip=None, info=None, title=None, balloon=False):
        n = NOTIFYICONDATAW()
        n.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        n.hWnd = self.hwnd
        n.uID = 0
        n.uFlags = flags
        n.uCallbackMessage = WM_TRAY
        n.hIcon = self.hicon
        n.szTip = (tip if tip is not None else self.tip)[:127]
        if balloon:
            n.szInfo = (info or "")[:255]
            n.szInfoTitle = (title or self.base_tip)[:63]
            n.dwInfoFlags = NIIF_INFO
            n.uTimeout = 4000
        return n

    def add(self):
        try:
            n = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP)
            self.added = bool(shell32.Shell_NotifyIconW(
                NIM_ADD, ctypes.byref(n)))
        except Exception:
            self.added = False
        return self.added

    def set_tip(self, text, status_line=None):
        """更新托盘提示（读屏用户 Win+B 选中图标时会朗读这句话）。"""
        self.tip = str(text or self.base_tip)[:127]
        if status_line is not None:
            self.status_line = str(status_line)[:120]
        if not self.added:
            return
        try:
            n = self._nid(NIF_TIP | NIF_SHOWTIP)
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(n))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:257")

    def balloon(self, text, title=None):
        """系统气泡 / 操作中心通知：读屏也会朗读，用于隐藏与任务节点播报。"""
        if not self.added:
            return
        try:
            n = self._nid(NIF_INFO | NIF_SHOWTIP, info=text,
                          title=title or self.base_tip, balloon=True)
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(n))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:268")

    def remove(self):
        if not self.added:
            return
        try:
            n = self._nid(0)
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(n))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:277")
        self.added = False
        if self._host:
            try:
                win32gui.DestroyWindow(self._host)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_tray.py:283")
            self._host = 0

    # ---- 隐藏 / 恢复 ----
    def hide(self, text=None, balloon=False):
        if self.hidden:
            return
        msg = text or ("窗口已隐藏，可在通知工具栏找相应的操作菜单以及退出选项。"
                       "按回车或双击图标可恢复窗口。")
        # 隐藏前先走 UIA 通知通道：窗口隐藏后 UIA provider 会失效，
        # 读屏就收不到这句话了。这是用户明确要求的「读屏通知通道朗读」。
        # 气泡默认不发，避免与 UIA 通知把同一句话念两遍；需要系统通知时
        # （例如后台任务完成）由调用方显式 balloon()。
        try:
            self.notify(msg)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:299")
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:303")
        self.hidden = True
        self.set_tip(self.base_tip + "（已隐藏到通知区域，后台继续运行）")
        if balloon:
            self.balloon(msg, title=self.base_tip)
        if self.on_hide:
            try:
                self.on_hide()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_tray.py:312")

    def restore(self, announce=True):
        try:
            win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:319")
        was_hidden = self.hidden
        self.hidden = False
        self.set_tip(self.tip.replace("（已隐藏到通知区域，后台继续运行）", ""))
        if was_hidden and announce:
            try:
                self.notify("窗口已恢复。")
            except Exception as _e:
                _diag.swallow(_e, "moxiang_tray.py:327")
        if was_hidden and self.on_restore:
            try:
                self.on_restore()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_tray.py:332")

    def toggle(self):
        if self.hidden:
            self.restore()
        else:
            self.hide()

    # ---- 上下文菜单 ----
    def _build_menu(self):
        m = win32gui.CreatePopupMenu()
        if self.status_line:
            win32gui.AppendMenu(m, MF_STRING | MF_GRAYED, TRAY_CMD_STATUS,
                                self.status_line)
            win32gui.AppendMenu(m, MF_SEPARATOR, 0, "")
        if getattr(self.app, "_suite_conv_cmd", 0):
            win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_SHOW, "进入主程序(&S)")
            win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_CONVERTER,
                                "打开转换界面(&C)")
        else:
            win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_SHOW, "显示主窗口(&S)")
        win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_HIDE, "隐藏窗口(&H)\tEsc")
        win32gui.AppendMenu(m, MF_SEPARATOR, 0, "")
        # 转换控制放顶层：窗口隐藏时右键就能暂停/停止，不用先恢复界面。
        # 未运行时灰显，避免用户点了没反应。
        if not self.running:
            win32gui.AppendMenu(m, MF_STRING | MF_GRAYED, TRAY_CMD_PAUSE,
                                "暂停(&P)")
            win32gui.AppendMenu(m, MF_STRING | MF_GRAYED, TRAY_CMD_STOP,
                                "停止(&T)")
            win32gui.AppendMenu(m, MF_STRING | MF_GRAYED, TRAY_CMD_CANCEL,
                                "仅取消未开始任务(&C)")
        else:
            if self.paused:
                win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_RESUME, "继续(&R)")
            else:
                win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_PAUSE, "暂停(&P)")
            win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_STOP, "停止(&T)")
            win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_CANCEL,
                                "仅取消未开始任务(&C)")
        if self.shutdown_enabled:
            win32gui.AppendMenu(m, MF_SEPARATOR, 0, "")
            # 勾选态直接反映在 Win32 菜单上：NVDA 等读屏会读出「已勾选」，
            # 键盘 Tab/方向键/回车也能切换（与普通菜单项一致）。
            if self.shutdown_pending:
                # 倒计时中：点这一项立即取消关机，而不是再次勾选
                win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_SHUTDOWN_AFTER,
                                    "取消自动关机(&U)")
            else:
                flags = MF_STRING | (MF_CHECKED if self.shutdown_after else 0)
                win32gui.AppendMenu(
                    m, flags, TRAY_CMD_SHUTDOWN_AFTER,
                    "转换完成后关机(&U)" +
                    ("（已开启）" if self.shutdown_after else ""))
        win32gui.AppendMenu(m, MF_SEPARATOR, 0, "")
        # 主界面 Alt 菜单的完整副本：每一个顶层菜单作为一个子菜单挂进来。
        hmenu = 0
        try:
            hmenu = win32gui.GetMenu(self.hwnd)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_tray.py:392")
        if hmenu:
            n = u32.GetMenuItemCount(hmenu)
            for i in range(max(0, n)):
                info = _menu_item_text(hmenu, i)
                if not info or info[4] or not info[3]:
                    continue
                text = info[0] or "菜单"
                sub_copy = _clone_menu(info[3])
                win32gui.AppendMenu(m, MF_STRING | MF_POPUP,
                                    int(sub_copy), text)
        win32gui.AppendMenu(m, MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(m, MF_STRING, TRAY_CMD_EXIT, "退出(&X)")
        return m

    def popup(self):
        m = self._build_menu()
        host = self._host or self.hwnd
        try:
            win32gui.ShowWindow(host, win32con.SW_SHOWNOACTIVATE)
            try:
                win32gui.SetForegroundWindow(host)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_tray.py:415")
            pt = win32gui.GetCursorPos()
            cmd = u32.TrackPopupMenuEx(
                m, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_LEFTALIGN,
                int(pt[0]), int(pt[1]), host, None)
        except Exception:
            cmd = 0
        finally:
            try:
                win32gui.DestroyMenu(m)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_tray.py:426")
            # 宿主窗口只在弹菜单的瞬间短暂显示，无论主窗口是否隐藏，
            # 用完都收起来，避免留下一个不可见窗口挂在桌面线程里。
            if self._host:
                try:
                    win32gui.ShowWindow(self._host, win32con.SW_HIDE)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_tray.py:433")
        self._dispatch(cmd)

    def _dispatch(self, cmd):
        if not cmd:
            return
        if cmd == TRAY_CMD_STATUS:
            return
        if cmd == TRAY_CMD_SHOW:
            self.restore()
            return
        if cmd == TRAY_CMD_CONVERTER:
            # 3.0 合并版：与 Alt → 转换(&C) 完全同一条命令路径
            cid = int(getattr(self.app, "_suite_conv_cmd", 0) or 0)
            if cid:
                win32gui.PostMessage(self.hwnd, win32con.WM_COMMAND, cid, 0)
            return
        if cmd == TRAY_CMD_HIDE:
            self.hide()
            return
        if cmd == TRAY_CMD_EXIT:
            # 与「文件 → 退出」「Alt+F4」完全同一条清理路径
            win32gui.PostMessage(self.hwnd, win32con.WM_CLOSE, 0, 0)
            return
        # 其余都是主菜单原命令号，转发给主窗口，行为与 Alt 菜单一致
        win32gui.PostMessage(self.hwnd, win32con.WM_COMMAND, int(cmd), 0)

    # ---- 在 wnd_proc 里调用 ----
    def handle(self, wparam, lparam):
        ev = int(lparam) & 0xFFFF
        if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
            self.popup()
        elif ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, NIN_SELECT,
                    NIN_KEYSELECT):
            self.restore()
        return 0


def forward_to_existing(class_name, restore_msg=WM_TRAY_RESTORE):
    """再次启动（桌面快捷方式回车）时，恢复已隐藏的窗口而不是新开实例。"""
    try:
        h = win32gui.FindWindow(class_name, None)
    except Exception:
        return False
    if not h:
        return False
    try:
        win32gui.PostMessage(h, restore_msg, 0, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_tray.py:482")
    try:
        win32gui.ShowWindow(h, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(h)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_tray.py:487")
    return True
