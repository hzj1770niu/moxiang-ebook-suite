# -*- coding: utf-8 -*-
"""目录面板（从 moxiang_reader.py 抽出，避免主文件继续膨胀）。

挂在 ReaderApp 上的方法，依赖主类里的 hwnds / _say / _status / settings 等。
树控件用系统标准 SysTreeView32：读屏、键盘导航、UIA 无障碍全部由系统提供，
不自绘、不模拟。

面板结构（自上而下）
    过滤框（即时过滤章节，播报匹配条数）
    章节树（前两条固定为「跳到上一章」「跳到下一章」）
交互
    F5            打开/关闭目录
    F6            回到当前章（焦点与正文同步，播报章节名）
    ↑ / ↓         选择章节（读屏朗读「第几章，共几章：标题」）
    回车 / 空格    跳到选中章节并关闭目录
    Ctrl+↑ / ↓    上一章 / 下一章（仅在目录树获得焦点时生效）
    直接打字       跳到下一个以该字开头的章节，连续输入继续向后查找
    Esc           关闭目录（焦点回到正文）
当前章除选中高亮外，标题文字后附加「（当前章）」，读屏按项文字朗读，
不依赖颜色或粗细。
"""
import moxiang_diag as _diag
import ctypes
import os
import threading
import time

import win32api
import win32con
import win32gui

import moxiang_reader_data as rdata
import moxiang_toc as tocm
from moxiang_reader_ui import notify_a11y

EVENT_OBJECT_NAMECHANGE = 0x800C
EVENT_OBJECT_FOCUS = 0x8005
WM_SETREDRAW = 0x000B
TVM_GETITEMW = 0x113E
TVM_SETITEMW = 0x1142

# 过滤框延时：连续按键时只在停顿后重建一次树（大书目录几千项，重建较慢）。
FILTER_DELAY = 0.25

NAV_PREV = -1
NAV_NEXT = 1


# 独立的 SendMessageW 原型：不能复用 ctypes.windll.user32.SendMessageW，
# 它的 argtypes 是全局共享的，一旦别处设成 32 位整型，64 位指针会被截断
# （表现为 TVM_INSERTITEM 一直返回 0，树永远是空的）。
_SM_ADDR = ctypes.cast(ctypes.windll.user32.SendMessageW, ctypes.c_void_p).value
_SendMessageW = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
    ctypes.c_size_t, ctypes.c_void_p)(_SM_ADDR)


def tmsg(hwnd, msg, wparam=0, lparam=0):
    """给树控件发消息（指针按 LPARAM 传递，64 位不截断）。"""
    return int(_SendMessageW(int(hwnd), int(msg), int(wparam), int(lparam)))


def install(cls):
    """把目录面板的方法挂到 ReaderApp 上（保持主文件结构不变）。"""
    import moxiang_reader as R
    cls._ID = R.ID
    cls._ID_TOC = R.ID["toc"]
    cls._TVI_ROOT = R.TVI_ROOT
    cls._TVI_LAST = (-0xFFFE) & ((1 << 64) - 1)
    cls._TVM_INSERTITEMW = R.TVM_INSERTITEMW
    cls._TVM_DELETEITEM = R.TVM_DELETEITEM
    cls._TVM_GETNEXTITEM = R.TVM_GETNEXTITEM
    cls._TVM_SELECTITEM = R.TVM_SELECTITEM
    cls._TVM_EXPAND = R.TVM_EXPAND
    cls._TVM_ENSUREVISIBLE = R.TVM_ENSUREVISIBLE
    cls._TVE_EXPAND = R.TVE_EXPAND
    cls._TVGN_CARET = R.TVGN_CARET
    cls._TVIF_TEXT = R.TVIF_TEXT
    cls._TVIF_PARAM = R.TVIF_PARAM
    cls._TVINSERTSTRUCTW = R.TVINSERTSTRUCTW
    cls._TVITEMW = R.TVITEMW
    for name, fn in _METHODS.items():
        setattr(cls, name, fn)
    return cls


def _norm_handle(v):
    """SendMessage 返回的 HTREEITEM 可能带符号，统一成无符号 64 位。"""
    try:
        return int(v) & ((1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# 显示项（view）：树里真正显示的行
# 前两条固定是「跳到上一章」「跳到下一章」，其后是被过滤后的章节。
# view 的位置与章节索引（_toc_items 下标）分开，章节编号始终按全书算。
# ---------------------------------------------------------------------------
def _toc_view_build(self, keyword=""):
    kw = (keyword or "").strip().lower()
    view = []
    # 过滤时只列匹配的章节：否则列表里会多出「跳到上一章／下一章」两行，
    # 和「匹配 N 章」的播报对不上，读屏用户容易以为过滤出错。
    # 过滤状态下要切章，仍可用 Ctrl+上/下 或清空过滤。
    if not kw:
        view = [{"kind": "nav", "act": NAV_PREV, "level": 1},
                {"kind": "nav", "act": NAV_NEXT, "level": 1}]
    for i, it in enumerate(self._toc_items or []):
        title = it.get("title") or ""
        if kw and kw not in title.lower():
            continue
        view.append({"kind": "ch", "idx": i,
                     "level": max(1, int(it.get("level") or 1))})
    return view


def _toc_view_pos(self, ch_idx):
    """章节索引 -> 显示项位置；被过滤掉时返回 -1。"""
    for pos, e in enumerate(self._toc_view or []):
        if e.get("kind") == "ch" and e.get("idx") == ch_idx:
            return pos
    return -1


def _toc_view_text(self, pos):
    """某个显示行的文字（当前章附加「（当前章）」，供读屏朗读）。"""
    view = self._toc_view or []
    if pos < 0 or pos >= len(view):
        return ""
    e = view[pos]
    if e.get("kind") == "nav":
        if e.get("act") == NAV_PREV:
            return "跳到上一章（Ctrl+上方向键）"
        return "跳到下一章（Ctrl+下方向键）"
    idx = int(e.get("idx") or 0)
    text = self._toc_label(idx)
    if idx == self._toc_cur:
        text += "（当前章）"
    return text


def _toc_chapter_count(self):
    return sum(1 for e in (self._toc_view or []) if e.get("kind") == "ch")


# ---------------------------------------------------------------------------
# 面板开关与布局
# ---------------------------------------------------------------------------
def _toc_toggle(self):
    if self._toc_open:
        self._toc_close()
    else:
        self._toc_open_panel()


def _toc_layout(self, show):
    """展开目录时正文右移收窄；关闭时恢复原样。"""
    I = self._ID
    rich = self.hwnds.get(I["rich"])
    tree = self.hwnds.get(I["toc"])
    lab = self.hwnds.get(I["toclab"])
    edit = self.hwnds.get(I["tocfilter"])
    if not rich or not tree:
        return
    my = int(getattr(self, "_menuh", 0) or 0)
    if show:
        if lab:
            win32gui.SetWindowPos(lab, 0, 16, 54 + my, 50, 28,
                                  win32con.SWP_NOZORDER)
            win32gui.ShowWindow(lab, win32con.SW_SHOW)
        if edit:
            win32gui.SetWindowPos(edit, 0, 68, 52 + my, 248, 28,
                                  win32con.SWP_NOZORDER)
            win32gui.ShowWindow(edit, win32con.SW_SHOW)
        win32gui.SetWindowPos(tree, 0, 16, 88 + my, 300, 606,
                              win32con.SWP_NOZORDER)
        win32gui.SetWindowPos(rich, 0, 324, 54 + my, 660, 640,
                              win32con.SWP_NOZORDER)
        win32gui.ShowWindow(tree, win32con.SW_SHOW)
    else:
        if lab:
            win32gui.ShowWindow(lab, win32con.SW_HIDE)
        if edit:
            win32gui.ShowWindow(edit, win32con.SW_HIDE)
        win32gui.ShowWindow(tree, win32con.SW_HIDE)
        if getattr(self, "_find_open", False):
            # 查找结果面板还开着：正文保持右移，不把版面抢回去。
            self._find_layout(True)
        elif getattr(self, "_immersive", False):
            return
        else:
            win32gui.SetWindowPos(rich, 0, 16, 54 + my, 968, 640,
                                  win32con.SWP_NOZORDER)


def _toc_open_panel(self):
    if getattr(self, "_immersive", False):
        try:
            self._imm_exit(announce=False)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_toc.py:exit_imm")
    if getattr(self, "_find_open", False):
        try:
            self._find_close_panel(focus_body=False, announce=False)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_toc.py:close_find")
    if not self._toc_items:
        # 大书目录在后台线程解析，可能要几秒。这段时间按 F5 不能说
        # 「本书无目录信息」——用户会以为目录丢了，其实解析完会自动补上。
        if getattr(self, "_toc_loading", False):
            self._toc_open_requested = True
            self._say("目录还在解析，解析完会自动打开目录。")
            self._status("目录解析中…")
            return
        self._say("本书无目录信息。")
        self._toc_announced_none = True
        # 入口按「无目录」置灰（菜单重建时按 _toc_items 判断）
        self._refresh_menus()
        return
    self._toc_open = True
    self._toc_layout(True)
    # 每次打开都从「无过滤」开始，避免上次的关键字把目录藏起来
    edit = self.hwnds.get(self._ID["tocfilter"])
    if edit:
        win32gui.SetWindowText(edit, "")
    self._toc_filter = ""
    self._toc_filter_pending = False
    try:
        pos = self._toc_caret_pos()
    except Exception:
        pos = 0
    self._toc_cur = self._toc_index_for_pos(pos)
    self._toc_view = self._toc_view_build("")
    try:
        self._toc_fill()
    except Exception:
        import traceback as _tb
        _dbg("FILL ERROR\n" + _tb.format_exc())
    sel = self._toc_view_pos(self._toc_cur)
    self._toc_select(sel if sel >= 0 else 0, announce=False)
    try:
        win32gui.SetFocus(self.hwnds[self._ID["toc"]])
        notify_a11y(self.hwnds[self._ID["toc"]], EVENT_OBJECT_FOCUS)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_toc.py:219")
    total = len(self._toc_items)
    self._say("目录：共 %d 章。当前第 %d 章，%s。上下键选择，输入一个字可跳到以它"
              "开头的章节，Ctrl 加上下键切换上一章下一章，F6 回到当前章。"
              % (total, self._toc_cur + 1,
                 self._toc_label(self._toc_cur, plain=True)))


def _toc_close(self, focus=True, announce=True):
    if not self._toc_open:
        return
    self._toc_open = False
    self._toc_filter = ""
    self._toc_filter_pending = False
    edit = self.hwnds.get(self._ID["tocfilter"])
    if edit:
        win32gui.SetWindowText(edit, "")
    self._toc_view = self._toc_view_build("")
    self._toc_layout(False)
    if focus:
        try:
            rich = self.hwnds[self._ID["rich"]]
            win32gui.SetFocus(rich)
            notify_a11y(rich, EVENT_OBJECT_FOCUS)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_toc.py:243")
    if announce:
        self._status("已关闭目录，焦点回到正文。")


def _dbg(text):
    """少量调试落盘（只在排查问题时用，正常路径不写）。"""
    try:
        path = r"D:\墨香电子书转换工坊工作区\temp\_toc_dbg.log"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(str(text) + "\n")
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_toc.py:255")


# ---------------------------------------------------------------------------
# 当前章标记
# ---------------------------------------------------------------------------
def _toc_set_text(self, pos):
    """只刷新一个树节点的文字（当前章标记变化时用）。"""
    tree = self.hwnds.get(self._ID["toc"])
    h = (self._toc_nodes or {}).get(pos)
    if not tree or not h:
        return
    it = self._TVITEMW()
    it.mask = self._TVIF_TEXT
    it.hItem = ctypes.c_void_p(int(h))
    it.pszText = self._toc_view_text(pos)
    it.cchTextMax = 0
    tmsg(tree, TVM_SETITEMW, 0, ctypes.addressof(it))


def _toc_set_current(self, idx):
    """更新「当前章」：旧章去掉标记，新章补上标记。"""
    old = getattr(self, "_toc_cur", -1)
    if idx == old:
        return
    self._toc_cur = idx
    for pos, e in enumerate(self._toc_view or []):
        if e.get("kind") == "ch" and e.get("idx") in (old, idx):
            self._toc_set_text(pos)


# ---------------------------------------------------------------------------
# 建树（分块，避免大书一次性插入卡住界面）
# ---------------------------------------------------------------------------
def _toc_fill(self):
    tree = self.hwnds.get(self._ID["toc"])
    if not tree:
        return
    win32gui.SendMessage(tree, self._TVM_DELETEITEM, 0, self._TVI_ROOT)
    self._toc_nodes = {}
    self._toc_index = {}
    self._toc_build = {"i": 0, "stack": []}
    win32gui.SendMessage(tree, WM_SETREDRAW, 0, 0)
    more = self._toc_insert_chunk(3000)
    win32gui.SendMessage(tree, WM_SETREDRAW, 1, 0)
    win32gui.InvalidateRect(tree, None, True)
    if not more:
        self._toc_build = None


def _toc_insert_chunk(self, budget):
    """插入一批节点；返回是否还有剩余。"""
    I = self._ID
    tree = self.hwnds[I["toc"]]
    st = self._toc_build
    if st is None:
        return False
    expand_to = int(self.settings.get("toc_expand_levels", 2) or 2)
    view = self._toc_view or []
    i = st["i"]
    n = 0
    while i < len(view) and n < budget:
        e = view[i]
        level = max(1, int(e.get("level") or 1))
        stack = st["stack"]
        if e.get("kind") == "nav":
            # 两条导航项固定在根、不参与层级：否则会成为后续子章节的父节点
            parent = self._TVI_ROOT
        else:
            while len(stack) >= level:
                stack.pop()
            parent = stack[-1][1] if stack else self._TVI_ROOT
        ins = self._TVINSERTSTRUCTW()
        ins.hParent = parent
        ins.hInsertAfter = self._TVI_LAST
        ins.item.mask = self._TVIF_TEXT | self._TVIF_PARAM
        ins.item.pszText = self._toc_view_text(i)
        ins.item.lParam = i
        r = tmsg(tree, self._TVM_INSERTITEMW, 0, ctypes.addressof(ins))
        h = _norm_handle(r)
        if h:
            self._toc_nodes[i] = h
            self._toc_index[h] = i
            if e.get("kind") == "ch":
                stack.append((level, h))
                if level <= expand_to:
                    win32gui.SendMessage(tree, self._TVM_EXPAND,
                                         self._TVE_EXPAND, h)
        i += 1
        n += 1
    st["i"] = i
    return i < len(view)


def _toc_tick(self):
    """定时器：分块建树 + 过滤延时生效 + 选中项朗读 + 跟随正文更新选中。"""
    # 后台解析结果由这个 100ms 定时器落地，不依赖其它轮询定时器：
    # 大书目录解析完即刻生效，不留「目录一直出不来」的窗口。
    try:
        self._toc_apply_pending()
    except Exception:
        import traceback as _tb
        _dbg("APPLY PENDING ERROR\n" + _tb.format_exc())
    st = self._toc_build
    if st is not None:
        tree = self.hwnds.get(self._ID["toc"])
        if tree:
            win32gui.SendMessage(tree, WM_SETREDRAW, 0, 0)
            more = self._toc_insert_chunk(400)
            win32gui.SendMessage(tree, WM_SETREDRAW, 1, 0)
            win32gui.InvalidateRect(tree, None, True)
            if not more:
                self._toc_build = None
        return
    if not self._toc_open:
        return
    if self._toc_filter_pending and time.monotonic() >= self._toc_filter_due:
        self._toc_filter_pending = False
        try:
            self._toc_apply_filter()
        except Exception:
            import traceback as _tb
            _dbg("FILTER ERROR\n" + _tb.format_exc())
        return
    try:
        tree = self.hwnds[self._ID["toc"]]
        h = _norm_handle(win32gui.SendMessage(tree, self._TVM_GETNEXTITEM,
                                              self._TVGN_CARET, 0))
        pos = self._toc_index.get(h, -1)
    except Exception:
        return
    focused = win32gui.GetFocus() == self.hwnds.get(self._ID["toc"])
    if focused:
        # 用户在用方向键浏览目录：选中变了就朗读「第几章，共几章：标题」
        if pos >= 0 and pos != self._toc_sel:
            self._toc_sel = pos
            e = (self._toc_view or [])[pos] if pos < len(self._toc_view or []) else {}
            if e.get("kind") == "ch":
                idx = int(e.get("idx") or 0)
                self._say("第 %d 章，共 %d 章：%s"
                          % (idx + 1, len(self._toc_items),
                             self._toc_label(idx, True)))
            else:
                self._say(self._toc_view_text(pos))
        return
    # 焦点在正文：正文位置变了就同步目录里的选中项与「当前章」标记
    now = time.monotonic()
    if now - self._toc_sync_tick < 0.4:
        return
    self._toc_sync_tick = now
    want = self._toc_index_for_pos(self._toc_caret_pos())
    self._toc_set_current(want)
    want_pos = self._toc_view_pos(want)
    if want_pos >= 0 and want_pos != pos:
        self._toc_select(want_pos, announce=False)


def _toc_select(self, pos, announce=True):
    """选中某个显示行。"""
    I = self._ID
    tree = self.hwnds.get(I["toc"])
    if not tree or pos < 0:
        return
    # 需要时先把该节点插进去（分块建树未完成）
    guard = 0
    while pos not in self._toc_nodes and self._toc_build and guard < 50:
        self._toc_insert_chunk(2000)
        guard += 1
    h = self._toc_nodes.get(pos)
    if not h:
        return
    win32gui.SendMessage(tree, self._TVM_SELECTITEM, self._TVGN_CARET, h)
    win32gui.SendMessage(tree, self._TVM_ENSUREVISIBLE, 0, h)
    self._toc_sel = pos
    if announce:
        e = (self._toc_view or [])[pos] if pos < len(self._toc_view or []) else {}
        if e.get("kind") == "ch":
            idx = int(e.get("idx") or 0)
            self._say("第 %d 章，共 %d 章：%s"
                      % (idx + 1, len(self._toc_items),
                         self._toc_label(idx, True)))
        else:
            self._say(self._toc_view_text(pos))


def _toc_selected_pos(self):
    tree = self.hwnds.get(self._ID["toc"])
    if not tree:
        return -1
    h = _norm_handle(win32gui.SendMessage(tree, self._TVM_GETNEXTITEM,
                                          self._TVGN_CARET, 0))
    return (self._toc_index or {}).get(h, -1)


# ---------------------------------------------------------------------------
# 定位与跳转
# ---------------------------------------------------------------------------
def _toc_caret_pos(self):
    from moxiang_reader import rich_get_sel
    try:
        return int(rich_get_sel(self.hwnds[self._ID["rich"]])[0])
    except Exception:
        return 0


def _toc_index_for_pos(self, pos):
    """当前位置属于第几章（最后一个起点不晚于 pos 的条目）。"""
    idx = 0
    for i, it in enumerate(self._toc_items):
        p = it.get("pos")
        if p is None:
            continue
        if int(p) <= int(pos):
            idx = i
        else:
            break
    return idx


def _toc_label(self, idx, plain=False):
    """树上显示的文字：按设置决定是否附加页码范围。"""
    if not self._toc_items:
        return ""
    idx = max(0, min(idx, len(self._toc_items) - 1))
    it = self._toc_items[idx]
    title = it.get("title") or ""
    if plain or not self.settings.get("toc_show_pages"):
        return title
    page = it.get("page") or 0
    if not page:
        return title
    end = page
    for j in range(idx + 1, len(self._toc_items)):
        nxt = self._toc_items[j].get("page") or 0
        if nxt > page:
            end = nxt - 1
            break
    if end > page:
        return "%s（第 %d–%d 页）" % (title, page, end)
    return "%s（第 %d 页）" % (title, page)


def _toc_activate(self):
    """回车 / 空格：章节直接跳转；两条导航项则切到上一章 / 下一章。"""
    pos = self._toc_selected_pos()
    view = self._toc_view or []
    if pos < 0 or pos >= len(view):
        return
    e = view[pos]
    if e.get("kind") == "nav":
        self._toc_step(int(e.get("act") or NAV_NEXT), close=True)
        return
    idx = int(e.get("idx") or 0)
    it = self._toc_items[idx]
    p = it.get("pos")
    if p is None:
        self._say("这一章没有可定位的位置：%s" % (it.get("title") or ""))
        return
    self._toc_jump(idx, int(p))


def _toc_jump(self, idx, pos):
    from moxiang_reader import rich_set_sel, EM_SCROLLCARET
    rich = self.hwnds[self._ID["rich"]]
    n = self._text_len()
    pos = max(0, min(int(pos), n))
    rich_set_sel(rich, pos, pos)
    win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
    self._toc_sel = self._toc_view_pos(idx)
    self._toc_cur = idx
    self._toc_close()
    try:
        # 记住本次阅读位置：下次打开同一本书，目录选中项与正文一致
        rdata.save_position(self.current_path, pos)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_toc.py:523")
    self._say("已跳转到第 %d 章，%s"
              % (idx + 1, self._toc_label(idx, True)))


def _toc_step(self, step, close=False):
    """上一章 / 下一章：移动正文位置；目录面板保持打开时选中项跟着走。"""
    if not self._toc_items:
        self._say("本书无目录信息。")
        return
    base = self._toc_cur
    pos = self._toc_selected_pos()
    view = self._toc_view or []
    if 0 <= pos < len(view) and view[pos].get("kind") == "ch":
        base = int(view[pos].get("idx") or 0)
    target = base + (1 if step > 0 else -1)
    if target < 0:
        self._say("已经是第一章。")
        return
    if target >= len(self._toc_items):
        self._say("已经是最后一章。")
        return
    it = self._toc_items[target]
    p = it.get("pos")
    if p is None:
        self._say("这一章没有可定位的位置：%s" % (it.get("title") or ""))
        return
    if close:
        self._toc_jump(target, int(p))
        return
    # 面板保持打开：正文跟着动，选中项与「当前章」同步，方便继续按键
    from moxiang_reader import rich_set_sel, EM_SCROLLCARET
    rich = self.hwnds[self._ID["rich"]]
    n = self._text_len()
    p = max(0, min(int(p), n))
    rich_set_sel(rich, p, p)
    win32gui.SendMessage(rich, EM_SCROLLCARET, 0, 0)
    self._toc_set_current(target)
    vp = self._toc_view_pos(target)
    if vp >= 0:
        self._toc_select(vp, announce=False)
    try:
        rdata.save_position(self.current_path, p)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_toc.py:567")
    self._say("第 %d 章，共 %d 章：%s"
              % (target + 1, len(self._toc_items), self._toc_label(target, True)))


def _toc_goto_current(self):
    """F6：把目录选中项与焦点同步到正在阅读的章节，并播报章节名。"""
    if not self._toc_items:
        self._say("本书无目录信息。")
        return
    idx = self._toc_index_for_pos(self._toc_caret_pos())
    self._toc_set_current(idx)
    if not self._toc_open:
        # 打开面板后本来就会落在当前章，这里只需让它自己播报
        self._toc_open_panel()
        return
    # 过滤把当前章藏起来时先清空过滤，否则选中项落不到书上
    edit = self.hwnds.get(self._ID["tocfilter"])
    if edit and self._toc_filter:
        win32gui.SetWindowText(edit, "")
        self._toc_filter = ""
        self._toc_filter_pending = False
        self._toc_view = self._toc_view_build("")
        self._toc_fill()
    vp = self._toc_view_pos(idx)
    if vp >= 0:
        self._toc_select(vp, announce=False)
    try:
        tree = self.hwnds[self._ID["toc"]]
        win32gui.SetFocus(tree)
        notify_a11y(tree, EVENT_OBJECT_FOCUS)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_toc.py:599")
    self._say("第 %d 章，共 %d 章：%s"
              % (idx + 1, len(self._toc_items), self._toc_label(idx, True)))


# ---------------------------------------------------------------------------
# 过滤框
# ---------------------------------------------------------------------------
def _toc_filter_changed(self):
    """过滤框内容变化：延时 0.25 秒再重建，连续打字只重建一次。"""
    self._toc_filter_pending = True
    self._toc_filter_due = time.monotonic() + FILTER_DELAY


def _toc_apply_filter(self):
    tree = self.hwnds.get(self._ID["toc"])
    edit = self.hwnds.get(self._ID["tocfilter"])
    if not tree or not edit:
        return
    kw = win32gui.GetWindowText(edit).strip()
    before = self._toc_filter
    self._toc_filter = kw
    self._toc_view = self._toc_view_build(kw)
    self._toc_fill()
    # 过滤后默认选中第一条匹配的章节，按回车即可跳转
    first = -1
    for pos, e in enumerate(self._toc_view):
        if e.get("kind") == "ch":
            first = pos
            break
    if first >= 0:
        self._toc_select(first, announce=False)
    elif self._toc_view:
        self._toc_select(0, announce=False)
    count = self._toc_chapter_count()
    if not kw:
        self._say("已清空过滤，共 %d 章。" % len(self._toc_items))
    elif count <= 0:
        self._say("没有匹配「%s」的章节。" % kw)
    else:
        self._say("匹配到 %d 章。按向下方向键进入列表，回车跳转。" % count)
    if before != kw:
        # 焦点仍在过滤框，读屏会自然朗读输入内容
        pass


def _toc_filter_clear(self):
    """Esc：清空过滤，焦点回到章节树。"""
    edit = self.hwnds.get(self._ID["tocfilter"])
    if edit:
        win32gui.SetWindowText(edit, "")
    self._toc_filter = ""
    self._toc_filter_pending = False
    self._toc_view = self._toc_view_build("")
    self._toc_fill()
    self._toc_focus_tree(first=False)


def _toc_focus_filter(self):
    """目录里按 F4：焦点进入过滤框（不靠鼠标也能到）。"""
    edit = self.hwnds.get(self._ID["tocfilter"])
    if not edit:
        return
    win32gui.SetFocus(edit)
    notify_a11y(edit, EVENT_OBJECT_FOCUS)
    self._say("目录过滤框。输入关键字即时过滤章节，向下方向键进入结果列表，"
              "Esc 清空并回到列表。")


def _toc_focus_tree(self, first=False):
    """过滤框按 ↓ / 回车：焦点进入章节树（可选第一条匹配项）。"""
    tree = self.hwnds.get(self._ID["toc"])
    if not tree:
        return
    if first:
        pos = -1
        for i, e in enumerate(self._toc_view or []):
            if e.get("kind") == "ch":
                pos = i
                break
        if pos < 0:
            pos = 0
        self._toc_select(pos, announce=False)
    win32gui.SetFocus(tree)
    notify_a11y(tree, EVENT_OBJECT_FOCUS)
    pos = self._toc_selected_pos()
    if pos >= 0:
        self._toc_sel = -1     # 让定时器再朗读一次当前项
        self._toc_tick()


# ---------------------------------------------------------------------------
# 直接打字定位
# ---------------------------------------------------------------------------
def _toc_typeahead(self, ch):
    """在目录里打一个字：跳到下一个以该字开头的章节（循环向后查找）。

    连续输入不同的字会继续往后找，不占用任何组合键，也不影响正文输入
    （正文有焦点时这些字符照常由 RichEdit 处理）。
    """
    ch = (ch or "").strip()
    if not ch:
        return False
    view = self._toc_view or []
    n = len(view)
    if n <= 0:
        return False
    start = self._toc_sel if self._toc_sel >= 0 else 0
    for k in range(1, n + 1):
        pos = (start + k) % n
        e = view[pos]
        if e.get("kind") != "ch":
            continue
        title = (self._toc_items[int(e.get("idx") or 0)].get("title") or "")
        if title.startswith(ch):
            win32gui.SendMessage(self.hwnds[self._ID["toc"]],
                                 self._TVM_ENSUREVISIBLE, 0,
                                 self._toc_nodes.get(pos) or 0)
            self._toc_select(pos, announce=True)
            return True
    self._say("没有以「%s」开头的章节。" % ch)
    return True


# ---------------------------------------------------------------------------
# 换书
# ---------------------------------------------------------------------------
def _toc_reset(self):
    """换书：清空旧目录，并异步解析新书目录。"""
    self._toc_items = []
    self._toc_source = ""
    self._toc_build = None
    self._toc_sel = -1
    self._toc_cur = 0
    self._toc_view = []
    self._toc_filter = ""
    self._toc_filter_pending = False
    self._toc_loading = False
    self._toc_announced_none = False
    self._toc_open_requested = False
    self._toc_seq += 1
    seq = self._toc_seq
    if self._toc_open:
        self._toc_close()
    if not self.current_path:
        self._refresh_menus()
        return
    self._toc_loading = True
    path = self.current_path
    rule = self.settings.get("toc_rule") or ""

    def work():
        try:
            res = tocm.read(path, rule=rule, meta=dict(self.meta or {}))
        except Exception:
            res = {"items": [], "source": "none"}
        items = res.get("items") or []
        if items:
            try:
                with self._text_lock:
                    text = "".join(self._doc_text_parts)
                meta = self.meta or {}
                tocm.resolve(items, text,
                             page_offsets=meta.get("page_offsets"),
                             spine_offsets=meta.get("spine_offsets"))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_toc.py:761")
        self._toc_pending = (seq, items, res.get("source") or "")

    threading.Thread(target=work, daemon=True).start()


def _toc_apply_pending(self):
    """主线程：把后台解析好的目录落到界面状态。"""
    pending = self._toc_pending
    if pending is None:
        return
    self._toc_pending = None
    seq, items, source = pending
    if seq != self._toc_seq:
        return            # 已经换书，丢弃旧结果
    self._toc_loading = False
    self._toc_items = items
    self._toc_source = source
    self._toc_cur = 0
    self._toc_view = self._toc_view_build("")
    self._refresh_menus()
    if items:
        self._status("目录已就绪：共 %d 章。按 F5 打开目录。" % len(items))
        if self._toc_open:
            # 解析期间用户已经打开了目录面板：当时树里没有章节，必须
            # 补建一次，否则大书会一直只显示开头几条，像目录被截断。
            try:
                self._toc_fill()
                self._toc_cur = self._toc_index_for_pos(self._toc_caret_pos())
                sel = self._toc_view_pos(self._toc_cur)
                self._toc_select(sel if sel >= 0 else 0, announce=False)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_toc.py:apply_fill")
            self._say("目录已解析完成：共 %d 章。" % len(items))
        elif getattr(self, "_toc_open_requested", False):
            # 用户在解析期间按过 F5：解析完自动把目录打开，不用再按一次
            self._toc_open_requested = False
            try:
                self._toc_open_panel()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_toc.py:auto_open")
        elif getattr(self, "_toc_announced_none", False):
            # 之前误报过「本书无目录信息」，这里明确更正，别让用户以为没目录
            self._toc_announced_none = False
            self._say("目录已解析完成：共 %d 章，按 F5 打开。" % len(items))
    else:
        self._status("本书无目录信息。")


_METHODS = {
    "_toc_toggle": _toc_toggle,
    "_toc_layout": _toc_layout,
    "_toc_open_panel": _toc_open_panel,
    "_toc_close": _toc_close,
    "_toc_view_build": _toc_view_build,
    "_toc_view_pos": _toc_view_pos,
    "_toc_view_text": _toc_view_text,
    "_toc_chapter_count": _toc_chapter_count,
    "_toc_set_text": _toc_set_text,
    "_toc_set_current": _toc_set_current,
    "_toc_caret_pos": _toc_caret_pos,
    "_toc_index_for_pos": _toc_index_for_pos,
    "_toc_label": _toc_label,
    "_toc_fill": _toc_fill,
    "_toc_insert_chunk": _toc_insert_chunk,
    "_toc_tick": _toc_tick,
    "_toc_select": _toc_select,
    "_toc_selected_pos": _toc_selected_pos,
    "_toc_activate": _toc_activate,
    "_toc_jump": _toc_jump,
    "_toc_step": _toc_step,
    "_toc_goto_current": _toc_goto_current,
    "_toc_filter_changed": _toc_filter_changed,
    "_toc_apply_filter": _toc_apply_filter,
    "_toc_filter_clear": _toc_filter_clear,
    "_toc_focus_tree": _toc_focus_tree,
    "_toc_focus_filter": _toc_focus_filter,
    "_toc_typeahead": _toc_typeahead,
    "_toc_reset": _toc_reset,
    "_toc_apply_pending": _toc_apply_pending,
}
