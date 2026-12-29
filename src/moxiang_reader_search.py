# -*- coding: utf-8 -*-
"""阅读窗口：正文查找结果列表（类似记事本 / 苹果图书的查找列表）。

交互设计：
    Ctrl+F / 视图→查找         聚焦查找输入框（已有文字全选，可直接改写）
    输入关键词                 停顿 220ms 自动查找，左侧显示结果列表（处数 + 摘录）
    输入框回车                 直接跳到第一处并开始阅读；随后清空输入框、收起列表
    输入框 ↓ / ↑               进入结果列表（第一项 / 最后一项）
    结果列表 ↑↓                选择结果（标准 ListBox，读屏逐项朗读）
    结果列表回车 / 双击        跳到该处开始阅读；随后清空输入框、收起列表
    结果列表 / 输入框 Esc      关闭查找面板，焦点回到正文（同时清空输入框）
    F3 / 查找下一个            用刚才的关键词找下一处；输入框保持清空，
                               但内部记住关键词，可连续按 F3 / 点按钮。

结果读写全部通过 RichEdit 原生消息 EM_FINDTEXTEX / EM_GETTEXTRANGE，
字符位置与选区、目录、书签完全同一坐标系，长文档也不截断。
"""
import ctypes
import re
import time

import win32con
import win32gui

import moxiang_diag as _diag

SEARCH_LIMIT = 400          # 结果列表最多列出的条数（避免大书里常见字刷屏）
SEARCH_DELAY = 0.22         # 输入停顿多久后自动更新结果（秒）
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_NAMECHANGE = 0x800C

# RichEdit 消息（与 moxiang_reader 一致）
EM_FINDTEXTEX = win32con.WM_USER + 79
EM_GETTEXTRANGE = win32con.WM_USER + 75
EM_SCROLLCARET = win32con.EM_SCROLLCARET
MAP_FR_DOWN = 0x00000001

# ListBox 消息 / 通知
LB_ADDSTRING = 0x0180
LB_RESETCONTENT = 0x0184
LB_SETCURSEL = 0x0186
LB_GETCURSEL = 0x0188
LB_GETCOUNT = 0x018B
LB_ERR = -1
LBN_SELCHANGE = 1
LBN_DBLCLK = 2
WM_SETREDRAW = 0x000B

SNIPPET_BEFORE = 8
SNIPPET_AFTER = 14
SNIPPET_MAX = 36


class _CHARRANGE(ctypes.Structure):
    _fields_ = [("cpMin", ctypes.c_long), ("cpMax", ctypes.c_long)]


class _TEXTRANGE(ctypes.Structure):
    _fields_ = [("chrg", _CHARRANGE), ("lpstrText", ctypes.c_void_p)]


class _FINDTEXTEX(ctypes.Structure):
    _fields_ = [("chrg", _CHARRANGE), ("lpstrText", ctypes.c_wchar_p),
                ("chrgText", _CHARRANGE)]


def _range_text(rich, start, end):
    """取 RichEdit 指定字符区间文本（位置与 EM_SETSEL 同坐标系）。"""
    n = int(end) - int(start)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 2)
    tr = _TEXTRANGE()
    tr.chrg.cpMin = int(start)
    tr.chrg.cpMax = int(end)
    tr.lpstrText = ctypes.cast(buf, ctypes.c_void_p).value
    try:
        win32gui.SendMessage(rich, EM_GETTEXTRANGE, 0, ctypes.addressof(tr))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:_range_text")
        return ""
    return buf.value


def _find_one(rich, term, start):
    """从 start 起找一处；返回 (pos, end) 或 None。"""
    if not rich or not term:
        return None
    ft = _FINDTEXTEX()
    ft.chrg.cpMin = int(start)
    ft.chrg.cpMax = -1
    ft.lpstrText = term
    try:
        res = win32gui.SendMessage(rich, EM_FINDTEXTEX, MAP_FR_DOWN,
                                   ctypes.addressof(ft))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:_find_one")
        return None
    try:
        res = int(res)
    except Exception:
        return None
    if res < 0:
        return None
    pos = int(ft.chrgText.cpMin)
    end = int(ft.chrgText.cpMax)
    if pos < 0:
        return None
    if end <= pos:
        end = pos + max(1, len(term))
    return pos, end


def _make_snippet(rich, pos, end, total):
    a = max(0, pos - SNIPPET_BEFORE)
    b = min(total, end + SNIPPET_AFTER)
    raw = _range_text(rich, a, b)
    raw = re.sub(r"\s+", " ", raw).strip()
    if a > 0:
        raw = "…" + raw
    if b < total:
        raw = raw + "…"
    if len(raw) > SNIPPET_MAX:
        raw = raw[:SNIPPET_MAX - 1] + "…"
    return raw


def _collect(self, term):
    """返回 (results, capped)。每项 {pos, end, text}。"""
    rich = self.hwnds.get(self._ID["rich"])
    if not rich or not term:
        return [], False
    total = int(win32gui.SendMessage(rich, win32con.WM_GETTEXTLENGTH, 0, 0))
    if total <= 0:
        return [], False
    results = []
    pos = 0
    while len(results) < SEARCH_LIMIT:
        hit = _find_one(rich, term, pos)
        if not hit:
            break
        s, e = hit
        e = min(total, max(e, s))
        results.append({"pos": s, "end": e,
                        "text": _make_snippet(rich, s, e, total)})
        nxt = e if e > s else s + 1
        if nxt <= pos:
            nxt = pos + 1
        pos = nxt
    capped = False
    if len(results) >= SEARCH_LIMIT:
        capped = _find_one(rich, term, pos) is not None
    return results, capped


def _find_next(self):
    """F3 / 查找下一个 / 查找按钮：用当前框内词或上次关键词找下一处。"""
    from moxiang_reader import rich_get_sel, rich_set_sel
    I = self._ID
    rich = self.hwnds.get(I["rich"])
    edit = self.hwnds.get(I["findedit"])
    if not rich:
        return
    term = win32gui.GetWindowText(edit).strip() if edit else ""
    if not term:
        term = getattr(self, "_find_last_term", "")
    if not term:
        self._status("请先输入要查找的文字。")
        return
    self._find_last_term = term
    try:
        start, end = rich_get_sel(rich)
    except Exception:
        start, end = 0, 0
    total = self._text_len()
    hit = None
    for begin in (end, 0):
        h = _find_one(rich, term, begin)
        if h:
            hit = h
            break
    if not hit:
        self._say("未找到：%s" % term)
        return
    pos, e = hit
    pos = max(0, min(int(pos), total))
    e = max(pos, min(int(e), total))
    rich_set_sel(rich, pos, e)
    win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
    # 选定结果开始阅读：清空搜索框并收起面板，但保留关键词供 F3 继续查。
    self._find_clear_edit()
    self._find_pending = False
    self._find_term = ""
    self._find_results = []
    self._find_capped = False
    if getattr(self, "_find_open", False):
        self._find_close_panel(focus_body=False, announce=False)
    else:
        self._find_clear_list_widget()
    try:
        win32gui.SetFocus(rich)
        self._notify_focus(rich)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:next_focus")
    self._status("已找到：%s" % term)


def _find_clear_edit(self):
    edit = self.hwnds.get(self._ID["findedit"])
    if not edit:
        return
    self._find_suppress = int(getattr(self, "_find_suppress", 0)) + 1
    try:
        win32gui.SetWindowText(edit, "")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:clear_edit")
    finally:
        self._find_suppress = max(0, int(getattr(self, "_find_suppress", 1)) - 1)


def _find_clear_list_widget(self):
    lb = self.hwnds.get(self._ID["findlist"])
    if not lb:
        return
    try:
        win32gui.SendMessage(lb, LB_RESETCONTENT, 0, 0)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:clear_list")


def _find_set_label(self, text):
    lab = self.hwnds.get(self._ID["findlab"])
    if not lab:
        return
    try:
        win32gui.SetWindowText(lab, text)
        from moxiang_reader_ui import notify_a11y
        notify_a11y(lab, EVENT_OBJECT_NAMECHANGE)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:set_label")


def _find_fill_list(self, term, results, capped):
    lb = self.hwnds.get(self._ID["findlist"])
    if not lb:
        return
    try:
        win32gui.SendMessage(lb, WM_SETREDRAW, 0, 0)
        win32gui.SendMessage(lb, LB_RESETCONTENT, 0, 0)
        for i, r in enumerate(results):
            txt = r.get("text") or term
            item = "%d. %s" % (i + 1, txt)
            win32gui.SendMessage(lb, LB_ADDSTRING, 0, item)
        win32gui.SendMessage(lb, LB_SETCURSEL, LB_ERR, 0)
        win32gui.SendMessage(lb, WM_SETREDRAW, 1, 0)
        win32gui.InvalidateRect(lb, None, True)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:fill_list")
    if not results:
        text = "查找结果：没有匹配"
    elif capped:
        text = "查找结果：前 %d 处（回车阅读）" % len(results)
    else:
        text = "查找结果：共 %d 处（回车阅读）" % len(results)
    _find_set_label(self, text)


def _find_layout(self, show):
    """切换查找面板布局。"""
    I = self._ID
    rich = self.hwnds.get(I["rich"])
    lab = self.hwnds.get(I["findlab"])
    lb = self.hwnds.get(I["findlist"])
    if not rich:
        return
    my = int(getattr(self, "_menuh", 0) or 0)
    if show:
        if lab:
            win32gui.SetWindowPos(lab, 0, 16, 54 + my, 300, 28,
                                  win32con.SWP_NOZORDER)
            win32gui.ShowWindow(lab, win32con.SW_SHOW)
        if lb:
            win32gui.SetWindowPos(lb, 0, 16, 88 + my, 300, 606,
                                  win32con.SWP_NOZORDER)
            win32gui.ShowWindow(lb, win32con.SW_SHOW)
        win32gui.SetWindowPos(rich, 0, 324, 54 + my, 660, 640,
                              win32con.SWP_NOZORDER)
        return
    if lab:
        win32gui.ShowWindow(lab, win32con.SW_HIDE)
    if lb:
        win32gui.ShowWindow(lb, win32con.SW_HIDE)
    if getattr(self, "_immersive", False):
        return
    if getattr(self, "_toc_open", False):
        self._toc_layout(True)
    else:
        win32gui.SetWindowPos(rich, 0, 16, 54 + my, 968, 640,
                              win32con.SWP_NOZORDER)


def _find_open_panel(self):
    if getattr(self, "_immersive", False):
        return
    if getattr(self, "_toc_open", False):
        try:
            self._toc_close(focus=False, announce=False)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_search.py:open_close_toc")
    if not getattr(self, "_find_open", False):
        self._find_open = True
        _find_layout(self, True)


def _find_close_panel(self, focus_body=True, announce=True, clear_edit=False):
    if clear_edit:
        _find_clear_edit(self)
    if getattr(self, "_find_open", False):
        self._find_open = False
        _find_layout(self, False)
        _find_clear_list_widget(self)
    if focus_body:
        rich = self.hwnds.get(self._ID["rich"])
        if rich:
            try:
                win32gui.SetFocus(rich)
                self._notify_focus(rich)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_search.py:close_focus")
    if announce:
        self._status("已关闭查找，焦点回到正文。")


def _find_changed(self):
    """查找框内容变化：延时自动搜索。"""
    if getattr(self, "_find_suppress", 0):
        return
    edit = self.hwnds.get(self._ID["findedit"])
    term = win32gui.GetWindowText(edit).strip() if edit else ""
    if not term:
        self._find_pending = False
        self._find_term = ""
        self._find_results = []
        self._find_capped = False
        if getattr(self, "_find_open", False):
            self._find_close_panel(focus_body=False, announce=False)
        return
    self._find_pending = True
    self._find_due = time.monotonic() + SEARCH_DELAY


def _find_tick(self):
    """100ms 定时器：输入停顿后执行搜索并刷新结果列表。"""
    if not getattr(self, "_find_pending", False):
        return
    if time.monotonic() < getattr(self, "_find_due", 0.0):
        return
    self._find_pending = False
    _find_apply(self, say=True, open_panel=True)


def _find_apply(self, term=None, say=True, open_panel=True):
    edit = self.hwnds.get(self._ID["findedit"])
    if term is None:
        term = win32gui.GetWindowText(edit).strip() if edit else ""
    term = str(term or "").strip()
    self._find_term = term
    self._find_pending = False
    if not term:
        self._find_results = []
        self._find_capped = False
        if getattr(self, "_find_open", False):
            _find_close_panel(self, focus_body=False, announce=False)
        return
    results, capped = _collect(self, term)
    self._find_results = results
    self._find_capped = capped
    if not getattr(self, "_immersive", False) and open_panel:
        _find_open_panel(self)
        _find_fill_list(self, term, results, capped)
    if say:
        if results:
            more = "（只显示前 %d 处）" % SEARCH_LIMIT if capped else ""
            self._say("找到 %d 处%s。" % (len(results), more))
        else:
            self._say("没有找到「%s」。" % term)
    else:
        if results:
            self._status("找到 %d 处。" % len(results))
        else:
            self._status("没有找到「%s」。" % term)


def _find_ensure_current(self, open_panel=True, say=False):
    edit = self.hwnds.get(self._ID["findedit"])
    term = win32gui.GetWindowText(edit).strip() if edit else ""
    if not term:
        return []
    if (getattr(self, "_find_pending", False)
            or term != getattr(self, "_find_term", "")
            or (not getattr(self, "_find_results", None)
                and getattr(self, "_find_capped", False))):
        _find_apply(self, term=term, say=say, open_panel=open_panel)
    elif open_panel and not getattr(self, "_find_open", False):
        _find_open_panel(self)
        _find_fill_list(self, term, self._find_results or [],
                        bool(getattr(self, "_find_capped", False)))
    return list(getattr(self, "_find_results", []) or [])


def _find_jump(self, idx):
    """跳到第 idx 条结果并开始阅读：清空搜索框、收起结果面板、焦点回正文。"""
    from moxiang_reader import rich_set_sel
    results = list(getattr(self, "_find_results", []) or [])
    if idx < 0 or idx >= len(results):
        return False
    r = results[idx]
    term = getattr(self, "_find_term", "") or getattr(self, "_find_last_term", "")
    rich = self.hwnds.get(self._ID["rich"])
    if not rich:
        return False
    total = self._text_len()
    pos = max(0, min(int(r.get("pos", 0)), total))
    end = max(pos, min(int(r.get("end", pos)), total))
    rich_set_sel(rich, pos, end)
    win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
    self._find_last_term = term
    # 选定结果即阅读：自动清理之前的搜索编辑框与结果列表。
    _find_clear_edit(self)
    self._find_pending = False
    self._find_term = ""
    self._find_results = []
    self._find_capped = False
    if getattr(self, "_find_open", False):
        _find_close_panel(self, focus_body=False, announce=False)
    else:
        _find_clear_list_widget(self)
    try:
        win32gui.SetFocus(rich)
        self._notify_focus(rich)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:jump_focus")
    extra = "（至少）" if len(results) >= SEARCH_LIMIT else ""
    self._status("已定位到第 %d 处，共 %s%d 处：%s"
                 % (idx + 1, extra, len(results), term))
    return True


def _find_enter(self):
    """查找框回车：直接跳到第一处结果开始阅读。"""
    edit = self.hwnds.get(self._ID["findedit"])
    term = win32gui.GetWindowText(edit).strip() if edit else ""
    if not term:
        self._say("请先输入要查找的文字。")
        return
    results = _find_ensure_current(self, open_panel=False, say=False)
    if not results:
        self._say("没有找到「%s」。" % term)
        return
    _find_jump(self, 0)


def _find_focus(self):
    """Ctrl+F / 菜单 查找：聚焦查找框。"""
    if getattr(self, "_immersive", False):
        try:
            self._imm_exit(announce=False)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_search.py:focus_exit_imm")
    edit = self.hwnds.get(self._ID["findedit"])
    if not edit:
        return
    try:
        win32gui.ShowWindow(edit, win32con.SW_SHOW)
        win32gui.SetFocus(edit)
        # 已有文字全选，用户直接输入即可改写，不必先退格清空。
        win32gui.SendMessage(edit, win32con.EM_SETSEL, 0, -1)
        self._notify_focus(edit)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:focus")
    self._status(getattr(self, "_find_hint", "") or "查找输入框。")


def _find_focus_list(self, last=False):
    """从查找框进入结果列表：先确保结果已生成，再选第一项/最后一项。"""
    results = _find_ensure_current(self, open_panel=True, say=False)
    lb = self.hwnds.get(self._ID["findlist"])
    if not lb or not getattr(self, "_find_open", False):
        return
    count = int(win32gui.SendMessage(lb, LB_GETCOUNT, 0, 0))
    if count <= 0:
        self._status("没有可选择的查找结果。")
        return
    sel = int(win32gui.SendMessage(lb, LB_GETCURSEL, 0, 0))
    if last:
        idx = count - 1
    elif sel < 0 or sel >= count:
        idx = 0
    else:
        idx = sel
    win32gui.SendMessage(lb, LB_SETCURSEL, idx, 0)
    try:
        win32gui.SetFocus(lb)
        self._notify_focus(lb)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_search.py:focus_list")
    self._status("查找结果，共 %d 处。上下键选择，回车阅读，Esc 关闭。" % count)


def _find_activate_selected(self):
    lb = self.hwnds.get(self._ID["findlist"])
    if not lb:
        return
    sel = int(win32gui.SendMessage(lb, LB_GETCURSEL, 0, 0))
    results = getattr(self, "_find_results", []) or []
    if sel < 0:
        if results:
            sel = 0
        else:
            return
    _find_jump(self, sel)


def _find_on_list_sel(self):
    """鼠标/键盘在列表里选择变化时，状态栏同步第几处（不抢读屏）。"""
    lb = self.hwnds.get(self._ID["findlist"])
    if not lb:
        return
    sel = int(win32gui.SendMessage(lb, LB_GETCURSEL, 0, 0))
    results = getattr(self, "_find_results", []) or []
    if 0 <= sel < len(results):
        self._status("第 %d 处，共 %d 处：%s"
                     % (sel + 1, len(results),
                        results[sel].get("text") or ""))


def _find_escape(self):
    """Esc：关闭查找面板、清空搜索框、焦点回正文。"""
    _find_clear_edit(self)
    self._find_pending = False
    self._find_term = ""
    self._find_results = []
    self._find_capped = False
    _find_close_panel(self, focus_body=True, announce=False)
    self._status("已关闭查找，焦点回到正文。")


def _find_reset(self):
    """换书：清空搜索框、结果与上次查找词，收起面板。"""
    self._find_pending = False
    self._find_term = ""
    self._find_results = []
    self._find_capped = False
    self._find_last_term = ""
    _find_clear_edit(self)
    if getattr(self, "_find_open", False):
        self._find_open = False
        _find_layout(self, False)
        _find_clear_list_widget(self)


# 供安装到 ReaderApp 的方法表；find_next 覆盖原单次查找入口。
_METHODS = {
    "find_next": _find_next,
    "_find_next": _find_next,
    "_find_changed": _find_changed,
    "_find_tick": _find_tick,
    "_find_apply": _find_apply,
    "_find_open_panel": _find_open_panel,
    "_find_close_panel": _find_close_panel,
    "_find_layout": _find_layout,
    "_find_clear_edit": _find_clear_edit,
    "_find_clear_list_widget": _find_clear_list_widget,
    "_find_jump": _find_jump,
    "_find_enter": _find_enter,
    "_find_focus": _find_focus,
    "_find_focus_list": _find_focus_list,
    "_find_activate_selected": _find_activate_selected,
    "_find_on_list_sel": _find_on_list_sel,
    "_find_escape": _find_escape,
    "_find_reset": _find_reset,
    "_find_ensure_current": _find_ensure_current,
}


def install(cls):
    import moxiang_reader as R
    cls._ID = R.ID
    for name, fn in _METHODS.items():
        setattr(cls, name, fn)
    return cls
