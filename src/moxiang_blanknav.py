# -*- coding: utf-8 -*-
"""阅读器「光标跳过空白行」——纯导航层，零内容改动。

学习类文档常在段落之间留大量空行；读屏用户按上下方向键逐行朗读时，
光标会停在纯空白行上，读屏念「空白」或直接没反应，很影响使用。

本模块只改「上下方向键把插入点放到哪一行」：
  * 完全不改 RTF 渲染、不改文档文字、不改导出 / 增量朗读文本流；
  * 不改目录、书签、朗读位置的字符偏移映射（plain_len 保持原样）；
  * 视觉排版（页内连续 / 书页翻页）完全不变，两种显示方式都生效；
  * 遇到纯空白行就沿同方向继续找下一行，尽量保持原来的列位置；
  * 只在无修饰键的裸上下键、且当前没有选区时生效；Shift 选择 / Ctrl
    按词移动 / Alt 组合 / 读屏浏览模式全部交还原控件，避免破坏选区。

可在「设置 → 阅读 → 光标跳过空白行」关闭，回到原生行为。
"""
import ctypes
from ctypes import wintypes

# 自建函数对象：不改动主模块里 SendMessageW 的 argtypes（x64 下指针不能截断）
_SendMessageW = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
    ctypes.c_ssize_t, ctypes.c_void_p)(("SendMessageW", ctypes.windll.user32))

EM_GETSEL = 0x00B0
EM_SETSEL = 0x00B1
EM_SCROLLCARET = 0x00B7
EM_GETLINECOUNT = 0x00BA
EM_LINEINDEX = 0x00BB
EM_LINELENGTH = 0x00C1
EM_GETLINE = 0x00C4
EM_LINEFROMCHAR = 0x00C9

# 行内视为「空白」的字符：半角空格、Tab、全角空格、不换行空格、段落符
_BLANK = " \t\u3000\u00a0\r\n\v\f"


def _sm(hwnd, msg, wp=0, lp=0):
    """wParam / lParam 都是数值的消息。"""
    return _SendMessageW(hwnd, msg, int(wp), ctypes.c_void_p(int(lp) or 0))


def _sel(hwnd):
    """EM_GETSEL 用两个输出指针，单独调用以拿到超过 64K 的位置。"""
    start = ctypes.c_long(0)
    end = ctypes.c_long(0)
    _SendMessageW(hwnd, EM_GETSEL,
                  ctypes.cast(ctypes.byref(start), ctypes.c_void_p).value,
                  ctypes.cast(ctypes.byref(end), ctypes.c_void_p).value)
    return start.value, end.value


def _set_sel(hwnd, pos):
    _SendMessageW(hwnd, EM_SETSEL, int(pos), ctypes.c_void_p(int(pos)))


def _line_text(hwnd, line):
    """取第 line 个显示行的文本；越界返回 None。"""
    idx = _sm(hwnd, EM_LINEINDEX, line)
    if idx < 0:
        return None
    length = _sm(hwnd, EM_LINELENGTH, idx)
    if length <= 0:
        return ""
    n = int(length) + 2
    buf = ctypes.create_unicode_buffer(n + 2)
    # EM_GETLINE 要求缓冲区头一个 WORD 写入可容纳的字符数
    ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort))[0] = n
    cnt = _sm(hwnd, EM_GETLINE, line, ctypes.addressof(buf))
    if cnt <= 0:
        return ""
    return ctypes.wstring_at(ctypes.addressof(buf), int(cnt))


def _is_blank(text):
    return text is None or text.strip(_BLANK) == ""


def skip_blank_line(hwnd, direction):
    """上下方向键：把插入点移到同方向最近的「有文字」行。

    direction: +1 向下、-1 向上。返回 True 表示已接管（调用方不再分派按键），
    False 表示没有空白行可跳，交还原控件处理（保持其列位置记忆等原生行为）。
    """
    try:
        pos, end = _sel(hwnd)
        if pos != end:          # 有选区时不动，避免破坏复制 / 选择
            return False
        total = _sm(hwnd, EM_GETLINECOUNT)
        if total <= 0:
            return False
        cur_line = _sm(hwnd, EM_LINEFROMCHAR, pos)
        if cur_line < 0:
            return False
        line_start = _sm(hwnd, EM_LINEINDEX, cur_line)
        col = max(0, pos - line_start) if line_start >= 0 else 0

        target = cur_line + direction
        # 连续空白行一次跳完；最多遍历整篇，防止极端文档卡住
        steps = 0
        while 0 <= target < total and steps < total:
            text = _line_text(hwnd, target)
            if text is None:
                break
            if not _is_blank(text):
                break
            target += direction
            steps += 1
        if steps == 0 or not (0 <= target < total):
            # 相邻行本来就有文字，或到头了：交给控件原生处理
            return False

        base = _sm(hwnd, EM_LINEINDEX, target)
        if base < 0:
            return False
        ln = _sm(hwnd, EM_LINELENGTH, base)
        new_pos = base + min(col, max(0, ln))
        _set_sel(hwnd, new_pos)
        _sm(hwnd, EM_SCROLLCARET)
        return True
    except Exception:
        return False
