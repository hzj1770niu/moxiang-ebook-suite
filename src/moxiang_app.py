# -*- coding: utf-8 -*-
"""墨香电子书 3.0 —— 阅读与批量转换合并后的唯一主程序。

3.0 起原「墨香电子书转换工坊」与「墨香电子书」合并为一个应用：
  * 一个进程同时承载阅读器主窗口与转换界面窗口，共用同一个消息循环；
  * 一个快捷方式 / 一个任务栏按钮 / 一个通知区域图标（墨香电子书），
    启动一次就等于原来启动两个程序；
  * Alt 菜单「转换(&C)」是转换界面的唯一入口，转换界面的「文件 → 返回
    阅读器主界面」是阅读器入口，两个界面互斥显示、随时互相切换；
  * 唯一的托盘菜单含「进入主程序」「打开转换界面」「退出」与转换进度控制，
    工具栏进度按当前任务切换（转换时给出暂停 / 继续 / 停止）；
  * 阅读器与转换器的手机服务、网关注册、自动更新全部在这一个进程内完成，
    版本与更新入口统一为 3.0 / suite。
"""
from __future__ import annotations

import moxiang_diag as _diag
import os
import re
import sys
import time
import ctypes
import threading
import traceback
from pathlib import Path
from ctypes import wintypes

import win32gui
import win32con
import win32api

sys.path.insert(0, str(Path(__file__).parent))
import moxiang_core as core
import moxiang_reader as rmod
import moxiang_gui_native as cmod
import moxiang_reader_data as data
import moxiang_tray as tray

SUITE_NAME = core.SUITE_NAME
SUITE_VERSION = core.SUITE_VERSION

u32 = ctypes.windll.user32
u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetAncestor.restype = wintypes.HWND
u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetWindow.restype = wintypes.HWND
u32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                            wintypes.UINT, wintypes.UINT]
u32.GetMessageW.restype = wintypes.BOOL

GA_ROOT = 2
GW_OWNER = 4


def _crash_log(text):
    try:
        p = Path(__file__).parent / "_suite_crash.log"
        with open(p, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_app.py:59")


def _owner_app(msg, reader_app, conv_app):
    """判定一条消息属于哪个界面：顶层窗口或其 owned 对话框。

    托盘消息、线程消息一律归阅读器主窗口（唯一托盘的 hWnd 指向它）。
    """
    h = msg.hwnd
    if not h or conv_app is None:
        return reader_app
    try:
        root = u32.GetAncestor(h, GA_ROOT)
        owner = u32.GetWindow(root, GW_OWNER) if root else 0
        if root == conv_app.hwnd or owner == conv_app.hwnd:
            return conv_app
    except Exception as _e:
        _diag.swallow(_e, "moxiang_app.py:76")
    return reader_app


def _bind(reader_app, conv_app):
    """把两个界面串成一个应用：托盘代理、互入口、进度联动、统一恢复。"""
    # 构造期间一律保持转换界面隐藏：任务栏只出现主程序一个按钮。
    try:
        win32gui.ShowWindow(conv_app.hwnd, win32con.SW_HIDE)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_app.py:86")
    conv_app.tray.attach(reader_app.tray)
    conv_app._suite_reader_hwnd = reader_app.hwnd
    conv_app._suite_progress = reader_app.suite_progress_update
    reader_app._suite_conv_app = conv_app
    reader_app._suite_conv_hwnd = conv_app.hwnd
    reader_app._suite_conv_cmd = rmod.MID_SUITE_CONVERTER

    def _focus_reader():
        # 3.6.28：从转换界面回到主界面时，把键盘焦点还给正文（RichEdit）。
        # 复用阅读器自己的正文焦点交付逻辑（含读屏焦点事件与待办标记）。
        try:
            fn = getattr(reader_app, "_deliver_body_focus", None)
            if callable(fn):
                fn()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_app.py:focus_reader")
    conv_app._suite_focus_reader = _focus_reader

    def _on_restore():
        # 托盘恢复主程序时，转换界面收起，保证任务栏只有一个窗口按钮。
        try:
            win32gui.ShowWindow(conv_app.hwnd, win32con.SW_HIDE)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_app.py:99")
        try:
            reader_app._status("窗口已恢复。")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_app.py:103")

    reader_app.tray.on_restore = _on_restore
    # 唯一托盘的状态行与转换控制状态由转换界面的代理持续同步。
    reader_app.tray.set_state(False)


def _load_voices(reader_app):
    try:
        reader_app.speech.refresh_voices()
        win32gui.PostMessage(reader_app.hwnd, win32con.WM_APP + 1, 0, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_app.py:115")


def main():
    _diag.mark("app.main enter")
    if not rmod._check_os_support():
        return
    # 主线程 STA：RichEdit、MSAA/UIA 依赖 COM，读屏回调必须 STA 派发。
    try:
        ctypes.windll.ole32.OleInitialize(None)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_app.py:125")

    argv_path = ""
    for a in sys.argv[1:]:
        if os.path.isfile(a):
            argv_path = a
            break
    argv_export = any(a.lower() in ("--export", "/export")
                      for a in sys.argv[1:])
    # 已有实例：把书交给它、恢复窗口后退出，绝不启动第二个进程。
    if rmod._forward_to_existing(argv_path, argv_export):
        return

    _diag.mark("app.forward checked")
    try:
        cmod.enable_dpi_awareness()
    except Exception as _e:
        _diag.swallow(_e, "moxiang_app.py:142")

    # 类属性在构造前设置：两个 App 的 __init__ 内用 getattr(self,...) 读取。
    rmod.ReaderApp._suite_mode = True
    cmod.NativeApp._suite_mode = True

    reader_app = rmod.ReaderApp()      # 主界面 + 唯一托盘 + reader 手机服务
    _diag.mark("app.ReaderApp done")
    # 3.6.15：转换界面（隐藏窗口 + 队列 + 网关）延后到消息循环空闲时构造，
    # 冷启动先让主窗口出现并可操作，接近秒开；用户提前点「打开转换界面」
    # 时由 _suite_ensure_converter 立即构造，不改变任何功能。
    conv_app = None

    def _init_converter():
        nonlocal conv_app
        if conv_app is not None:
            return conv_app
        reader_app._suite_ensure_converter = None
        _diag.mark("app.NativeApp start")
        conv_app = cmod.NativeApp()
        _diag.mark("app.NativeApp done")
        _bind(reader_app, conv_app)
        _diag.mark("app.bind done")
        return conv_app

    reader_app._suite_ensure_converter = _init_converter

    threading.Thread(target=_load_voices, args=(reader_app,),
                     daemon=True).start()
    # 3.6.14：已注册文件关联时，后台把注册表里的中文显示名刷新为「墨香电子书」
    # （补丁更新不跑安装包，旧显示名靠这里静默迁移；未注册时不做任何事）
    threading.Thread(target=data.sync_assoc_display, daemon=True).start()

    if argv_path:
        reader_app.open_document(argv_path)
        if argv_export:
            rmod._request_export_later(reader_app)
    elif reader_app.settings.get("reopen_last_book", False):
        last = str(reader_app.settings.get("last_book", "") or "")
        if last and os.path.isfile(last):
            reader_app.open_document(last, jump=data.get_position(last))
        else:
            reader_app._status("上次打开的书已不存在，按 Ctrl+O 打开电子书。")

    # 主窗口出现并进入消息循环 260ms 后创建隐藏的转换界面；
    # 这条定时器只触发一次。
    u32.SetTimer(reader_app.hwnd, 8, 260, None)
    msg = rmod.MSGSTRUCT()
    try:
        while True:
            r = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r in (0, -1):
                break
            if msg.message == win32con.WM_TIMER and msg.wParam == 8:
                u32.KillTimer(reader_app.hwnd, 8)
                try:
                    _init_converter()
                except Exception:
                    _crash_log("[converter] " + traceback.format_exc())
                continue
            app = _owner_app(msg, reader_app, conv_app)
            if app is reader_app:
                if rmod.pump_message(reader_app, msg):
                    break
            else:
                if cmod.pump_message(conv_app, msg):
                    break
    finally:
        # 主窗口退出时进程仍在：显式销毁转换界面窗口，走它自己的 WM_DESTROY
        # 清理路径（保存队列、停执行器、注销网关、停语音），避免残留后台服务。
        if conv_app is not None:
            try:
                conv_app._suite_mode = False
                win32gui.DestroyWindow(conv_app.hwnd)
            except Exception:
                try:
                    conv_app._on_close()
                except Exception:
                    _crash_log("[shutdown] " + traceback.format_exc())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _crash_log("[main] " + traceback.format_exc())
