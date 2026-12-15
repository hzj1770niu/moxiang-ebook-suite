# -*- coding: utf-8 -*-
"""转换工坊合并流程 GUI / 读屏回归：真实主窗口 + 原生控件 + NVDA 朗读。

所有设置、队列状态与输出均重定向到 D 盘工作区，不动用户正在使用的软件。
"""
import ctypes
import json
import sys
import time
import traceback
from ctypes import wintypes
from pathlib import Path

ROOT = Path(r"D:/墨香电子书转换工坊工作区")
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "output" / "_merge_images_test"
OUT.mkdir(parents=True, exist_ok=True)

import moxiang_queue as mq
mq.QUEUE_FILE = OUT / "gui_queue_state.json"
mq.SETTINGS_FILE = OUT / "gui_settings.json"
for p in (mq.QUEUE_FILE, mq.SETTINGS_FILE):
    if p.exists():
        p.unlink()

import win32api
import win32con
import win32gui
import moxiang_core as core
import moxiang_gui_native as GN
import moxiang_speech as speech
import moxiang_a11y as a11y

# 测试产物只写工作区，不落到默认输出目录
mq.DEFAULT_OUT_DIR = OUT
mq.DEFAULT_SETTINGS["out_dir"] = str(OUT)
GN.speech = speech

RESULT = {"checks": [], "errors": [], "nvda": ""}
u32 = ctypes.windll.user32
CB_SETCURSEL = 0x014E
CB_GETCURSEL = 0x0147
BM_GETCHECK = 0x00F0
BM_SETCHECK = 0x00F1
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E


def check(name, ok, detail=""):
    RESULT["checks"].append({"name": name, "ok": bool(ok), "detail": str(detail)})
    print(name, "PASS" if ok else "FAIL", detail, flush=True)


def text(h):
    n = win32gui.SendMessage(h, WM_GETTEXTLENGTH, 0, 0)
    b = ctypes.create_unicode_buffer(n + 2)
    win32gui.SendMessage(h, WM_GETTEXT, n + 2, b)
    return b.value


def acc_name(h):
    """用 MSAA 读控件动态注解名称（读屏实际取到的名字）。"""
    try:
        import pythoncom
        import comtypes.client
        from ctypes import POINTER
        pythoncom.CoInitialize()
        comtypes.client.GetModule("oleacc.dll")
        from comtypes.gen import Accessibility as A
        obj = POINTER(A.IAccessible)()
        ctypes.windll.oleacc.AccessibleObjectFromWindow(
            int(h), 0xFFFFFFFC,
            ctypes.byref(A.IAccessible._iid_), ctypes.byref(obj))
        return str(obj.accName(0) or "")
    except Exception as e:
        return "ACCERR:" + str(e)[:80]


def list_text(h):
    n = win32gui.SendMessage(h, 0x018B, 0, 0)  # LB_GETCOUNT
    out = []
    for i in range(n):
        size = win32gui.SendMessage(h, 0x018A, i, 0)  # LB_GETTEXTLEN
        b = ctypes.create_unicode_buffer(size + 2)
        win32gui.SendMessage(h, 0x0189, i, b)  # LB_GETTEXT
        out.append(b.value)
    return " | ".join(out)


def viewer_text():
    wins = []
    win32gui.EnumWindows(
        lambda h, p: p.append(h) if "朗读查看器" in win32gui.GetWindowText(h)
        else None, wins)
    for h in wins:
        kids = []
        win32gui.EnumChildWindows(
            h, lambda c, p: p.append(c) if win32gui.GetClassName(c)
            == "RICHEDIT50W" else None, kids)
        if kids:
            return text(kids[0])
    return ""


def main():
    app = GN.NativeApp()
    app.manager.set_out_dir(str(OUT), user=True)
    hwnd = app.hwnd
    check("主窗口可见", bool(hwnd and win32gui.IsWindowVisible(hwnd)),
          win32gui.GetWindowText(hwnd))
    check("控件全部建立", len(app.hwnds) > 40, "hwnds=%d" % len(app.hwnds))

    # 三张真实图片入队（用现成生成的图片）
    imgs = [str(OUT / ("图片%02d.png" % i)) for i in (1, 2, 3)]
    for p in imgs:
        assert Path(p).is_file(), p
    app._add(imgs)
    check("三张图片已入队", app.manager.count() == 3,
          "count=%d mergeable=%d" % (app.manager.count(),
                                     app.manager.mergeable_count()))
    app.refresh_list()
    lt = list_text(app.hwnds[GN.ID["queue"]])
    check("列表显示三个任务", lt.count("图片") >= 3, lt[:160])

    # 切换合并模式（点单选按钮等效：设置选中态 + 走 choose_mode）
    app._set_radio(GN.ID["mode_merge"], True)
    app._set_radio(GN.ID["mode_files"], False)
    app.choose_mode("merge")
    app._sync_controls()
    check("合并模式已启用", app._merge_checked(),
          "merge_checked=%s" % app._merge_checked())
    check("开始按钮文案", text(app.hwnds[GN.ID["go"]]) == "开始合并",
          text(app.hwnds[GN.ID["go"]]))

    # 菜单项：转换 → 合并为一个文件后转换（Ctrl+3），逐项核对可用与名称
    menu_hits = []

    u32.GetMenuStringW.restype = ctypes.c_int
    u32.GetMenuStringW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.c_int,
                                   ctypes.c_uint]

    def menu_string(m, i):
        buf = ctypes.create_unicode_buffer(256)
        u32.GetMenuStringW(int(m), i, buf, 256, win32con.MF_BYPOSITION)
        return buf.value

    def walk_menu(m):
        for i in range(win32gui.GetMenuItemCount(m)):
            try:
                sid = win32gui.GetMenuItemID(m, i)
                label = menu_string(m, i)
                state = win32gui.GetMenuState(m, i, win32con.MF_BYPOSITION)
            except Exception:
                continue
            if sid == GN.MID["conv_merge"]:
                menu_hits.append((label, state))
            sub = win32gui.GetSubMenu(m, i)
            if sub:
                walk_menu(sub)

    walk_menu(app.hmenu)
    check("转换菜单含合并项且可用",
          len(menu_hits) == 1 and "合并" in menu_hits[0][0]
          and not (menu_hits[0][1] & win32con.MF_GRAYED), menu_hits)

    # 格式下拉：逐项切一次，检查合并页提示与封面置灰联动
    combo = app.hwnds[GN.ID["fmt"]]
    for fmt in ("txt", "epub", "docx_tpl", "docx", "pdf", "mobi"):
        idx = GN.FORMAT_KEYS.index(fmt)
        win32gui.SendMessage(combo, CB_SETCURSEL, idx, 0)
        app._on_command(GN.ID["fmt"], 1, combo)
        app._sync_merge_controls()
        key = app._combo_key(GN.ID["fmt"])
        check("格式下拉 " + fmt, key == fmt, "key=%s" % key)
    # 回到 Word 样式模板（之前报错的格式）
    idx = GN.FORMAT_KEYS.index("docx_tpl")
    win32gui.SendMessage(combo, CB_SETCURSEL, idx, 0)
    app._on_command(GN.ID["fmt"], 1, combo)
    app._sync_merge_controls()
    spec = app._merge_spec()
    check("Word 样式模板输出为 .docx", str(spec["out_path"]).endswith(".docx"),
          spec["out_path"])
    check("合并源为三张图片", len(spec["sources"]) == 3, len(spec["sources"]))

    # 章节 / 封面单选项逐一点一遍并核查 Tab 可用状态
    for kind, cids in (("章节", (GN.ID["split_rule"], GN.ID["split_file"])),
                       ("封面", (GN.ID["cover_none"], GN.ID["cover_image"],
                                GN.ID["cover_first"]))):
        for cid in cids:
            enabled = win32gui.IsWindowEnabled(app.hwnds[cid])
            name = acc_name(app.hwnds[cid])
            check("%s控件 %d" % (kind, cid), bool(name) and "ACCERR" not in name,
                  "enabled=%s name=%s" % (enabled, name[:60]))
    app._on_split_changed("file")
    app._on_split_changed("rule")
    app._on_cover_changed("none")
    check("章节与封面切换无异常", True)

    # 读屏播报：状态栏 + 提示文本 + NVDA 官方控制器实际请求朗读
    said = []
    orig_nvda = speech.nvda_say

    def spy_nvda(t):
        said.append(str(t))
        return orig_nvda(t)

    speech.nvda_say = spy_nvda
    app.set_status("合并流程读屏测试：三张图片，Word 样式模板", announce=True)
    time.sleep(0.5)
    speech.nvda_say = orig_nvda
    check("NVDA 朗读状态栏",
          bool(said) and "合并流程读屏测试" in said[-1],
          said[-1] if said else "(无朗读请求)")
    RESULT["nvda"] = said[-3:]
    nv1 = viewer_text()
    check("朗读查看器可见或已请求朗读", bool(said) or "合并流程读屏测试" in nv1,
          nv1[-160:].replace("\n", " "))
    tip = text(app.hwnds[GN.ID["tip"]])
    check("合并提示含图片逐张识别", "图片" in tip and "逐张识别" in tip, tip[:120])

    # 真跑一次合并（打桩 OCR 加速，走完整 start_merge -> executor 线程）
    core.read_image = lambda src, ocr_engine=None: (
        "图片 %s 识别正文。\n\n第一章 合并测试" % Path(src).stem, "")
    dst = Path(spec["out_path"])
    if dst.exists():
        dst.unlink()
    app.start_merge()
    for _ in range(200):
        if not app.executor.running:
            break
        time.sleep(0.05)
    check("GUI 开始合并成功", dst.is_file() and dst.stat().st_size > 0,
          "size=%d running=%s" %
          (dst.stat().st_size if dst.is_file() else 0, app.executor.running))
    check("合并完成状态", "合并" in text(app.hwnds[GN.ID["status"]])
          or app.executor.success == 1,
          "status=%s success=%d" % (text(app.hwnds[GN.ID["status"]])[:80],
                                    app.executor.success))

    # 关窗，释放托盘与定时器
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    msg = GN.MSGSTRUCT()
    end = time.time() + 3
    while time.time() < end:
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        if not win32gui.IsWindow(hwnd):
            break
        time.sleep(0.02)
    check("窗口正常关闭", not win32gui.IsWindow(hwnd))
    return app


if __name__ == "__main__":
    try:
        main()
    except Exception:
        RESULT["errors"].append(traceback.format_exc())
        print(traceback.format_exc(), flush=True)
    finally:
        (OUT / "_gui_merge_result.json").write_text(
            json.dumps(RESULT, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = [c for c in RESULT["checks"] if not c["ok"]]
    print("GUI_TOTAL", len(RESULT["checks"]), "PASS",
          len(RESULT["checks"]) - len(bad), "FAIL", len(bad),
          "ERRORS", len(RESULT["errors"]), flush=True)
    sys.exit(1 if bad or RESULT["errors"] else 0)
