# -*- coding: utf-8 -*-
"""标准动态注解：通过 IAccPropServices 暴露控件名称、帮助文本与快捷键。

依据微软 Windows 无障碍指南与 UI Automation 规范实现，不依赖任何特定读屏
软件。属性由系统 MSAA/UIA 提供，遵循规范的辅助技术均可读取。
"""
from __future__ import annotations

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
