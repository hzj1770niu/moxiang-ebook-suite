# -*- coding: utf-8 -*-
"""电子书阅读器 启动引导（由 Python313\\电子书阅读器.exe 调用）。

为什么需要它（2026-12-23 用户反馈「打开方式里还是 Windows Based Script Host」）：
  以前「打开方式」命令行是 wscript.exe + moxiang_suite_launcher.vbs，资源管理器
  按命令行里的可执行文件显示名字，于是中文应用名怎么登记都会显示成脚本宿主。
  现在命令行改为 Python313\\电子书阅读器.exe —— 它是 pythonw.exe 的改名副本，
  版本资源里的程序名与图标都换成了中文「电子书阅读器」。本脚本负责原来 VBS
  启动器的那点工作：检查系统版本与文件完整性，然后用原来的 pythonw.exe 启动
  moxiang_app.py，自己立即退出（真正干活的进程仍是 pythonw.exe，与旧版一致）。

只依赖标准库，pythonw 下不弹黑框。
"""
from __future__ import annotations

import moxiang_diag as _diag
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PYW = ROOT / "Python313" / "pythonw.exe"
APP = HERE / "moxiang_app.py"
MIN_MAJOR = 10
MIN_BUILD = 17763        # Windows 10 1809


def _msg(title, text, icon=0x30):
    """MessageBoxW：icon 0x30 警告、0x10 错误。只依赖 user32，随时可用。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(text), str(title), 0x40000 | icon)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_boot.py:34")


def _reg(root, path, name):
    try:
        import winreg
        with winreg.OpenKey(root, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except Exception:
        return None


def check_os():
    """返回 (是否满足最低要求, 系统显示名, 版本字符串)。逻辑与原 VBS 启动器一致。"""
    import winreg
    hklm = winreg.HKEY_LOCAL_MACHINE
    base = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    wow = r"SOFTWARE\WOW6432Node\Microsoft\Windows NT\CurrentVersion"
    major = _reg(hklm, base, "CurrentMajorVersionNumber")
    s = _reg(hklm, base, "CurrentBuildNumber")
    cv = _reg(hklm, base, "CurrentVersion")
    pname = _reg(hklm, base, "ProductName")
    if major is None:
        major = _reg(hklm, wow, "CurrentMajorVersionNumber")
        if s is None:
            s = _reg(hklm, wow, "CurrentBuildNumber")
        if cv is None:
            cv = _reg(hklm, wow, "CurrentVersion")
    if pname is None:
        pname = _reg(hklm, wow, "ProductName")
    caption = str(pname) if pname else "Windows"
    if major is not None:
        # Windows 10 / 11（11 的 ProductName 仍写 Windows 10，按内部版本号纠正）
        try:
            build = int(s) if s is not None else 0
        except (TypeError, ValueError):
            build = 0
        ver = "10.0.%d" % build
        if pname and build >= 22000:
            caption = str(pname).replace("Windows 10", "Windows 11")
        try:
            ok = int(major) >= MIN_MAJOR and build >= MIN_BUILD
        except (TypeError, ValueError):
            ok = False
        return ok, caption, ver
    # Windows 8.1 及更早
    v = str(cv) if cv is not None else "6.1"
    if s is not None:
        v = "%s.%s" % (v, s)
    return False, caption, v


def main():
    ok, caption, ver = check_os()
    if not ok:
        _msg("电子书阅读器 - 系统版本不支持",
             "本程序最低需要 Windows 10 1809（内部版本 17763）或更高版本。\n\n"
             "当前系统：%s，版本 %s。\n\n"
             "Windows 7、Windows 8、Windows 8.1 以及 Windows 10 的早期版本\n"
             "缺少本程序运行所需的系统组件，无法启动。\n\n"
             "请升级到 Windows 10 1809 或 Windows 11 后再打开本程序。" % (caption, ver),
             0x10)
        return 1
    if not PYW.is_file() or not APP.is_file():
        _msg("电子书阅读器 - 文件缺失",
             "程序文件不完整，找不到：\n\n%s\n%s\n\n请重新安装「电子书阅读器」。"
             % (PYW, APP), 0x10)
        return 2
    try:
        subprocess.Popen([str(PYW), str(APP)] + sys.argv[1:], cwd=str(HERE),
                         close_fds=True)
    except OSError as e:
        _msg("电子书阅读器 - 启动失败", "启动失败：%s" % e, 0x10)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
