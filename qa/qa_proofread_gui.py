# -*- coding: utf-8 -*-
"""两个软件的一键校对 GUI 回归，并记录 NVDA 朗读查看器反馈。"""
import ctypes
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import win32con
import win32gui

sys.path.insert(0, r"D:/墨香电子书转换工坊工作区/src")
sys.path.insert(0, r"D:/墨香电子书转换工坊工作区/output")
import moxiang_gui_native as GN
import moxiang_gui_dialogs as GD
import moxiang_reader_ui as RUI
import moxiang_reader_data as RD
import moxiang_proofread as PR
import moxiang_speech as SPEECH
import test_proofread_benchmark as B

OUT = Path(r"D:/墨香电子书转换工坊工作区/output")
RESULT = {"reader": {}, "converter": {}, "errors": []}


def viewer_text():
    try:
        view = win32gui.FindWindow(None, "NVDA 朗读查看器")
        if not view:
            return ""
        kids = []
        win32gui.EnumChildWindows(view, lambda c, _: kids.append(c) or True, None)
        u = ctypes.windll.user32
        for c in kids:
            if win32gui.GetClassName(c) == "RICHEDIT50W":
                buf = ctypes.create_unicode_buffer(65536)
                win32gui.SendMessage(c, win32con.WM_GETTEXT, 65536, buf)
                return buf.value
    except Exception:
        pass
    return ""


def click(dlg, cid):
    win32gui.SendMessage(dlg.hwnds[cid], 0x00F5, 0, 0)  # BM_CLICK


def wait_for(fn, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


class FakeApp:
    def __init__(self, hwnd, font):
        self.hwnd = hwnd
        self.f_base = font
        self.settings = {"gpu": False, "deep_fix": False}
        self.manager = SimpleNamespace(settings={"gpu": False, "deep_fix": False})
        self.messages = []

    def _status(self, text):
        self.messages.append(str(text))

    def _say(self, text):
        self.messages.append(str(text))
        SPEECH.nvda_say(str(text))

    def set_status(self, text, announce=False):
        self.messages.append(str(text))
        if announce:
            SPEECH.nvda_say(str(text))


def make_parent(font):
    h = win32gui.CreateWindowEx(0, "STATIC", "一键校对测试",
                               win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
                               80, 80, 900, 650, 0, 0,
                               win32gui.GetModuleHandle(None), None)
    win32gui.SendMessage(h, win32con.WM_SETFONT, font, True)
    return h


def reader_test(app):
    main_tid = threading.get_ident()
    pages = B.make_book(pages=8)
    noisy = {k: B.corrupt(v, .10, 7000 + k) for k, v in pages.items()}
    expected, _ = PR.proofread_pages(noisy)
    changed_page = next(k for k in sorted(noisy) if expected[k] != noisy[k])
    fake_path = str(OUT / "_gui_proofread_图片样本.txt")
    Path(fake_path).write_text("测试用图片占位文件", encoding="utf-8")
    dlg = RUI.OcrEditDialog(app, fake_path, noisy, "阅读器一键校对测试", start_page=changed_page)
    before = dlg._current_text()
    if changed_page:
        sep = dlg.PAGE_SEP % (changed_page + 1)
        caret = before.find(sep) + len(sep) + 1
    else:
        caret = 0
    nv0 = viewer_text()

    def work():
        try:
            assert wait_for(lambda: bool(dlg._current_text()))
            win32gui.SendMessage(dlg.hwnds[dlg.CID_TEXT], 0x00B1, caret, caret)
            click(dlg, dlg.CID_PROOF_PAGE)
            assert wait_for(lambda: not dlg._proof_busy and "校对完成" in dlg.edit_text(dlg.CID_PROOF_INFO), 30), repr((dlg._proof_busy, dlg.edit_text(dlg.CID_PROOF_INFO)))
            after_page = dlg._current_text()
            assert after_page != before
            assert dlg._selection() == caret
            bp = dlg._split_pages(before)
            ap = dlg._split_pages(after_page)
            assert sum(ap[k] != bp.get(k) for k in bp) == 1
            nv1 = viewer_text()
            click(dlg, dlg.CID_SAVE)
            assert wait_for(lambda: dlg._orig == dlg._current_text())
            click(dlg, dlg.CID_PROOF_ALL)
            assert wait_for(lambda: not dlg._proof_busy and "校对完成" in dlg.edit_text(dlg.CID_PROOF_INFO), 30), repr((dlg._proof_busy, dlg.edit_text(dlg.CID_PROOF_INFO)))
            after_all = dlg._current_text()
            assert after_all != after_page
            click(dlg, dlg.CID_SAVE)
            assert RD.ocr_edit_get_page(fake_path, 0) is not None
            RESULT["reader"] = {"当前页按钮": True, "整本按钮": True, "保存": True,
                                "改动字符数": sum(a != b for a, b in zip(before, after_all)),
                                "NVDA新增": (nv1[len(nv0):] if nv1.startswith(nv0) else nv1)[-1200:]}
            ctypes.windll.user32.PostThreadMessageW(main_tid, 0x8001, 0, 0)
        except Exception as e:
            RESULT["errors"].append("reader: " + traceback.format_exc())
            (OUT / "_gui_proofread_result.json").write_text(
                json.dumps(RESULT, ensure_ascii=False, indent=2), encoding="utf-8")
            ctypes.windll.user32.PostThreadMessageW(main_tid, 0x8001, 0, 0)

    threading.Thread(target=work, daemon=True).start()
    dlg.run()
    try:
        win32gui.DestroyWindow(dlg.hwnd)
    except Exception:
        pass
    RD.ocr_edit_clear(fake_path)


def converter_test(app):
    main_tid = threading.get_ident()
    import fitz
    pdf = OUT / "_gui_proofread_样本.pdf"
    doc = fitz.open()
    clean = B.make_book(pages=3)
    for k in sorted(clean):
        pg = doc.new_page()
        pg.insert_textbox(pg.rect, clean[k], fontsize=10, fontname="china-s")
    doc.save(str(pdf))
    doc.close()
    # 先写入一批模拟识别错字，确保窗口加载后确有可校对内容。
    noisy = {k: B.corrupt(v, .10, 8000 + k) for k, v in clean.items()}
    expected, _ = PR.proofread_pages(noisy)
    changed_page = next(k for k in sorted(noisy) if expected[k] != noisy[k])
    PR.save_cache(str(pdf), noisy)
    dlg = GD.OcrProofreadDialog(app, str(pdf))
    nv0 = viewer_text()

    def work():
        try:
            assert wait_for(lambda: bool(dlg.pages) and not dlg._busy, 30)
            before = dlg._current()
            # 先测取消：用测试专用延时确保取消按钮确实可点，再验证原文不变。
            win32gui.SendMessage(dlg.hwnds[dlg.CID_DEEP], 0x00F1, 1, 0)
            original_proof = PR.proofread_pages
            def slow_proof(*args, **kwargs):
                time.sleep(0.8)
                return original_proof(*args, **kwargs)
            PR.proofread_pages = slow_proof
            click(dlg, dlg.CID_ALL)
            assert wait_for(lambda: dlg._busy, 10)
            assert win32gui.IsWindowEnabled(dlg.hwnds[dlg.CID_PROOF_CANCEL])
            click(dlg, dlg.CID_PROOF_CANCEL)
            assert wait_for(lambda: not dlg._busy and "已取消" in dlg.edit_text(dlg.CID_INFO), 30), repr((dlg._busy, dlg.edit_text(dlg.CID_INFO)))
            PR.proofread_pages = original_proof
            assert dlg._current() == before
            win32gui.SendMessage(dlg.hwnds[dlg.CID_DEEP], 0x00F1, 0, 0)
            if changed_page:
                sep = dlg.PAGE_SEP % (changed_page + 1)
                caret = before.find(sep) + len(sep) + 1
            else:
                caret = 0
            win32gui.SendMessage(dlg.hwnds[dlg.CID_TEXT], 0x00B1, caret, caret)
            click(dlg, dlg.CID_PAGE)
            assert wait_for(lambda: not dlg._busy and "校对完成" in dlg.edit_text(dlg.CID_INFO), 30), dlg.edit_text(dlg.CID_INFO)
            after_page = dlg._current()
            assert after_page != before
            assert dlg._selection() == caret
            bp = dlg._split_pages(before)
            ap = dlg._split_pages(after_page)
            assert sum(ap[k] != bp.get(k) for k in bp) == 1
            nv1 = viewer_text()
            click(dlg, dlg.CID_ALL)
            assert wait_for(lambda: not dlg._busy and "校对完成" in dlg.edit_text(dlg.CID_INFO), 30), dlg.edit_text(dlg.CID_INFO)
            after_all = dlg._current()
            click(dlg, dlg.CID_SAVE)
            cached = PR.load_cache(str(pdf))
            assert cached and "已校对" not in dlg.edit_text(dlg.CID_INFO)
            RESULT["converter"] = {"取消": True, "当前页按钮": True, "整本按钮": True,
                                   "保存缓存": True,
                                   "改动字符数": sum(a != b for a, b in zip(before, after_all)),
                                   "NVDA新增": (nv1[len(nv0):] if nv1.startswith(nv0) else nv1)[-1200:]}
            ctypes.windll.user32.PostThreadMessageW(main_tid, 0x8001, 0, 0)
        except Exception as e:
            RESULT["errors"].append("converter: " + traceback.format_exc())
            (OUT / "_gui_proofread_result.json").write_text(
                json.dumps(RESULT, ensure_ascii=False, indent=2), encoding="utf-8")
            ctypes.windll.user32.PostThreadMessageW(main_tid, 0x8001, 0, 0)

    threading.Thread(target=work, daemon=True).start()
    dlg.run()
    try:
        win32gui.DestroyWindow(dlg.hwnd)
    except Exception:
        pass
    PR.clear_cache(str(pdf))
    try:
        pdf.unlink()
    except Exception:
        pass


def main():
    font = GN.make_font(18)
    parent = make_parent(font)
    app = FakeApp(parent, font)
    try:
        reader_test(app)
        converter_test(app)
    finally:
        win32gui.DestroyWindow(parent)
    (OUT / "_gui_proofread_result.json").write_text(
        json.dumps(RESULT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(RESULT, ensure_ascii=False, indent=2), flush=True)
    if RESULT["errors"]:
        raise SystemExit(1)
    print("GUI_PROOFREAD_TEST_OK", flush=True)


if __name__ == "__main__":
    main()
