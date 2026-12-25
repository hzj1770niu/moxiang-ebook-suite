# -*- coding: utf-8 -*-
"""标准动态注解：通过 IAccPropServices 暴露控件名称、帮助文本与快捷键。

依据微软 Windows 无障碍指南与 UI Automation 规范实现，不依赖任何特定读屏
软件。属性由系统 MSAA/UIA 提供，遵循规范的辅助技术均可读取。
"""
from __future__ import annotations

import moxiang_diag as _diag
from comtypes import GUID
from comtypes.client import GetModule, CreateObject

_SVC = None
_COM_INITED = False
_OBJID_CLIENT = 0xFFFFFFFC

PROPID_ACC_NAME = "608D3DF8-8128-4AA7-A428-F55E49267291"
PROPID_ACC_HELP = "C831E11F-44DB-4A99-9768-CB8F978B7231"
PROPID_ACC_KEYBOARDSHORTCUT = "7D9BCEEE-7D1E-4979-9382-5180F4172C34"


def annotate(hwnd, name=None, help_text=None, shortcut=None):
    """向系统注册控件的动态注解属性；失败时静默返回，不影响界面功能。"""
    global _SVC, _COM_INITED
    try:
        import pythoncom
        # CoInitialize 必须与 CoUninitialize 成对：此前每个控件注解都
        # 初始化一次却从不释放，线程结束前会累积引用。改为只初始化一次，
        # 全局服务缓存沿用同一个 COM 套间。
        if not _COM_INITED:
            pythoncom.CoInitialize()
            _COM_INITED = True
        GetModule("oleacc.dll")
        from comtypes.gen import Accessibility as A
        if _SVC is None:
            _SVC = CreateObject(A.CAccPropServices,
                                interface=A.IAccPropServices)
        for g, val in ((PROPID_ACC_NAME, name),
                       (PROPID_ACC_HELP, help_text),
                       (PROPID_ACC_KEYBOARDSHORTCUT, shortcut)):
            if val:
                _SVC.SetHwndPropStr(int(hwnd), _OBJID_CLIENT, 0,
                                    GUID("{%s}" % g), str(val))
        return True
    except Exception:
        return False


PBM_SETPOS = 0x0400 + 2
PBM_GETPOS = 0x0400 + 8
EVENT_OBJECT_VALUECHANGE = 0x8005
_PROGRESS_LAST = {}


def set_progress(hwnd, percent):
    """刷新标准进度条，并把「值变化」事件通知所有辅助技术。

    这是 Windows 上让读屏软件识别进度的标准做法，不依赖某个品牌：

    * 控件本身是系统进度条（msctls_progress32），MSAA 角色为
      ROLE_SYSTEM_PROGRESSBAR、UIA 控件类型为 ProgressBar，值范围 0-100；
    * 每次值变化后发 EVENT_OBJECT_VALUECHANGE（OBJID_CLIENT）。NVDA 收到
      该事件后会按用户设置播报百分比或发出随进度升高的提示音，讲述人、
      争渡、阳光等也据此读取当前值；
    * 系统进度条在 PBM_SETPOS 时并不主动发这个事件（实测无事件），
      只更新画面，所以必须由程序补发，否则读屏只能手动去查控件。

    返回实际写入的百分比；值没有变化时不重复发事件，避免读屏刷屏。
    """
    try:
        pct = int(round(float(percent)))
    except (TypeError, ValueError):
        pct = 0
    pct = max(0, min(100, pct))
    try:
        import win32api
        if int(win32api.SendMessage(hwnd, PBM_GETPOS, 0, 0)) == pct:
            return pct
        win32api.SendMessage(hwnd, PBM_SETPOS, pct, 0)
    except Exception:
        return pct
    # 事件限速：进度条可能每几十毫秒刷新一次，全部转发会让读屏反复播报；
    # 0.1 秒一次既能跟上进度，又与 NVDA 自带的进度音间隔相当。
    # 起点 0% 与终点 100% 不受限速，保证读屏一定听到开始与完成。
    import time as _time
    now = _time.monotonic()
    key = int(hwnd)
    if pct not in (0, 100) and now - _PROGRESS_LAST.get(key, 0.0) < 0.1:
        return pct
    _PROGRESS_LAST[key] = now
    try:
        import ctypes
        ctypes.windll.user32.NotifyWinEvent(
            EVENT_OBJECT_VALUECHANGE, key, _OBJID_CLIENT, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_a11y.py:94")
    return pct


def auto_props(cls, text, style=0):
    """按标准控件语义生成规范书面语的名称与帮助文本。"""
    t = (text or "").replace("&", "").strip()
    if cls == "Button":
        if (style & 0x000F) in (2, 3, 4, 5, 6, 9):
            return (t or "复选框"), ("复选框：%s。按空格切换状态。"
                                    % (t or "此选项"))
        return (t or "按钮"), ("按钮：%s。按回车执行。" % (t or "此操作"))
    if cls == "Edit":
        return (t or "输入框"), ("输入框：%s。输入或修改内容。"
                                 % (t or "内容"))
    if cls == "ComboBox":
        return (t or "下拉列表"), ("下拉列表：%s。使用上下方向键选择。"
                                   % (t or "选项"))
    if cls == "ListBox":
        return (t or "列表"), ("列表：%s。使用上下方向键浏览，回车执行。"
                               % (t or "条目"))
    if cls == "SysTabControl32":
        # 通用帮助只写所有选项卡都支持的左右方向键。转换工坊主界面
        # 额外支持 Ctrl+Tab，由它自己的 set_acc 单独补充说明。
        return "功能选项卡", "选项卡：使用左右方向键切换页面。"
    if cls and "RICHEDIT" in cls.upper():
        return "正文", "正文：使用方向键、PageUp、PageDown 滚动。"
    if cls == "msctls_progress32":
        return "进度", "进度：显示当前处理进度。"
    return (t or "说明文字"), ("说明文字：%s。" % (t or "界面提示"))
