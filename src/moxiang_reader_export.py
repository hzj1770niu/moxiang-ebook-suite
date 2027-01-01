# -*- coding: utf-8 -*-
"""阅读窗口「导出为」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 16 个导出方法整段搬移到本模块，函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 5 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
import ctypes
import re
import threading
from pathlib import Path
import moxiang_diag as _diag
import moxiang_core as core
import moxiang_reader_data as data

_NEED = ("OPENFILENAMEW", "filter_ptr", "resolve_export_target",
         "_log_exception", "_is_image_path")


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("moxiang_reader_export.bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderExportMixin:
    """被搬移的 16 个导出方法（缩进与函数体逐字未改，self 仍为 ReaderApp 实例）。"""


    def _save_filter(self):
        """「保存类型」下拉：核心表里的全部输出格式 + 所有文件。

        注意结尾必须是双 NUL：单 NUL 会被 Win32 当成「过滤器到此为止」，
        对话框就干脆不显示保存类型下拉（旧实现用双 NUL 才是对的）。
        """
        parts = []
        for _k, label, ext in core.OUTPUT_FORMATS:
            parts.append("%s (*%s)" % (label, ext))
            parts.append("*" + ext)
        parts.append("所有文件 (*.*)")
        parts.append("*.*")
        return "\0".join(parts) + "\0\0"

    def _get_save_file_name(self, default_name, default_fmt="epub"):
        """原生「另存为」对话框（标准控件，读屏可读）。

        返回 (路径, 格式键)，取消返回 (None, None)。保存类型里列出全部支持
        格式，选哪个就按哪个扩展名保存；用户手打了别的扩展名时以所选类型为准，
        避免出现「.pdf 里装着 EPUB」这种名实不符的文件。
        """
        keys = list(core.OUTPUT_KEYS)
        if default_fmt not in keys:
            default_fmt = keys[0]
        buf = ctypes.create_unicode_buffer(default_name or "", 4096)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = filter_ptr(self._save_filter())
        ofn.nFilterIndex = keys.index(default_fmt) + 1
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = 4096
        try:
            base_d = Path(self.current_path).parent if self.current_path else None
            ofn.lpstrInitialDir = str(base_d) if base_d else None
        except Exception:
            ofn.lpstrInitialDir = None
        ofn.lpstrTitle = "导出为"
        ofn.lpstrDefExt = core.OUTPUT_EXT[default_fmt].lstrip(".")
        # OFN_EXPLORER | OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST |
        # OFN_HIDEREADONLY | OFN_NOCHANGEDIR
        ofn.Flags = 0x00080000 | 0x00000002 | 0x00000800 | 0x00000004 | 0x00000008
        if not ctypes.windll.comdlg32.GetSaveFileNameW(ctypes.byref(ofn)):
            return None, None
        path = buf.value
        try:
            idx = int(ofn.nFilterIndex or 1) - 1
        except Exception:
            idx = 0
        path, fmt = resolve_export_target(path, idx, default_fmt)
        return path, fmt

    def export_as_dialog(self):
        """文件 → 导出为：默认 EPUB，可在保存类型里改成任意格式。"""
        self.export_as("epub")

    def export_as(self, fmt="epub"):
        """按指定格式导出：先弹另存为对话框，再按所选格式写出。"""
        if not self.current_path and not getattr(self, "_last_rtf", None):
            self._say("请先打开一本书，再选择「文件 → 导出为」。")
            return
        fmt = fmt if fmt in core.OUTPUT_KEYS else "epub"
        stem = Path(self.current_path).stem if self.current_path else "导出电子书"
        try:
            path, chosen = self._get_save_file_name(
                stem + core.OUTPUT_EXT[fmt], fmt)
        except Exception as e:
            self._say("无法打开保存对话框：" + str(e))
            _log_exception("export_as_dialog")
            return
        if not path:
            self._say("已取消导出。")
            return
        self._begin_export(chosen, path)

    def export_txt(self):
        """兼容旧入口：等同「导出为」并默认 TXT。"""
        self.export_as("txt")

    def _begin_export(self, fmt, path):
        """建立一次导出任务：TXT 边识别边写，其它格式识别完成后一次写出。"""
        self._close_export()
        label = core.OUTPUT_LABEL.get(fmt, fmt.upper())
        is_txt = fmt == "txt"
        with self._text_lock:
            have = self._doc_text_len
            parts = list(self._doc_text_parts) if is_txt else []
        # 图片来源（单张 / 多选批量）：记下这批原图的 stem，导出文稿时用来
        # 清掉孤立成行的 001、002 这类原文件名标记；普通书不受影响。
        img_paths = list(getattr(self, "_image_batch_paths", []) or [])
        try:
            if self.current_path and _is_image_path(self.current_path):
                img_paths.append(self.current_path)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2454")
        stems = []
        for p in img_paths:
            s = Path(p).stem
            if s and s not in stems:
                stems.append(s)
        if is_txt:
            exp = {
                "path": path, "fmt": "txt", "doc": self.current_path, "fh": None,
                "written": 0, "initial": have, "writing": False, "dumping": True,
                "load_done": not self.loading, "started": False, "done": False,
                "error": "", "status": "正在导出已识别内容：0/%d 字" % have,
                "progress": 0.02, "image_stems": stems,
            }
        else:
            exp = {
                "path": path, "fmt": fmt, "doc": self.current_path, "fh": None,
                "written": 0, "initial": 0, "dumping": False, "writing": False,
                "load_done": not self.loading, "started": False, "done": False,
                "error": "", "status": "正在导出为 %s…" % label, "progress": 0.05,
                "image_stems": stems,
            }
        self._export = exp
        self._say_last = ""          # 新一次导出：同文案也要重新播报
        self._say("开始导出为 %s：%s" % (label, Path(path).name))
        self._progress(0.02 if is_txt else 0.05)
        if self.loading and have == 0:
            # 识别刚起步、还没有任何文字：记住目标，收尾后自动导出全书。
            self._start_export_monitor(exp, label)
            self._say("正在识别，完成后自动导出为 %s。" % label)
            return
        if not self.loading and have == 0 and self.current_path:
            # 扫描版还没识别出文字：先按正常识别流程跑完，再按识别排版写出；
            # 否则只会导出一份空文件。
            self._say("正在识别本书内容，识别完成后自动导出为 %s。" % label)
            # 先摘掉任务再走打开流程：open_document 内部的 _close_export
            # 会把任务标成已结束，重设回来后导出就再也不会启动。
            self._export = None
            self.open_document(self.current_path)
            exp["done"] = False
            exp["writing"] = False
            exp["started"] = False
            self._export = exp          # open_document 内部会清空导出状态
            self._start_export_monitor(exp, label)
            return
        self._start_export_monitor(exp, label)
        if is_txt:
            # TXT：无论是否仍在识别，立刻把已识别的内容写出，后续页续写。
            threading.Thread(target=self._export_work, args=(exp, parts, have),
                             daemon=True).start()
        elif self.loading and have > 0:
            # 扫描版还在识别：先把已有的识别结果按所选格式写出一份，
            # 用户马上就能打开看；识别收尾后再整本重写补齐（见 _export_load_done）。
            self._say("正在识别；先按已识别的 %d 字导出，完成后自动补齐。" % have)
            self._start_other_export(exp, partial=True)
        else:
            self._start_other_export(exp)

    # ---------------- 导出进度独立窗口 ----------------
    def _start_export_monitor(self, exp, label):
        """为本次导出打开独立进度窗口（单独进程），并写入初始状态。"""
        try:
            title = Path(str(exp.get("doc") or "")).stem or "导出"
            pages = int((self.meta or {}).get("pages") or 0)
            self._monitor.start(title, label, exp.get("path") or "",
                                pages_total=pages)
        except Exception:
            _log_exception("export_monitor_start")

    def _update_export_monitor(self, status, ratio, exp):
        """把「第 x/y 页」与实际写出进度同步到独立窗口。"""
        mon = getattr(self, "_monitor", None)
        if mon is None or not mon.path:
            return
        pages_done = pages_total = None
        if status:
            m = re.search(r"第\s*(\d+)\s*/\s*(\d+)\s*页", str(status))
            if m:
                pages_done, pages_total = int(m.group(1)), int(m.group(2))
        if pages_total is None:
            try:
                pages_total = int((self.meta or {}).get("pages") or 0) or None
            except (TypeError, ValueError):
                pages_total = None
        r = ratio
        if r is None and exp is not None:
            r = exp.get("progress")
        # 没有逐页状态时（文字层 PDF 一次读完、EPUB 一次写出），按总进度折算
        # 已导出页数，否则整本导出期间「已导出」永远停在 0，看着像没动。
        if pages_done is None and pages_total and r:
            try:
                pages_done = int(round(max(0.0, min(1.0, float(r))) * pages_total))
            except (TypeError, ValueError):
                pages_done = None
        try:
            mon.update(ratio=r, pages_done=pages_done, pages_total=pages_total,
                       status=status or (exp or {}).get("status") or "",
                       chars=int((exp or {}).get("written") or 0))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2553")

    def _start_other_export(self, exp, partial=False):
        """非 TXT 格式：以当前已识别全文为源，后台写出，不阻塞读屏。

        partial=True 表示识别尚未结束：先写一份当前内容，收尾后重写全书。
        """
        # 上一次写出可能还没结束（识别收尾重写紧接阶段导出）：串行化，
        # 避免两个线程同时写同一个文件导致内容错乱。
        prev = exp.get("_write_done")
        if prev is not None and not prev.is_set():
            prev.wait(60)
        done_ev = threading.Event()
        exp["_write_done"] = done_ev
        with self._text_lock:
            text = "".join(self._doc_text_parts)
        # 阅读器把插图内联在 RTF 里（\pict）。导出其它格式时若只用纯文本，
        # 图片会全部丢失；这里按原出现位置还原成元素流，交给 core 写带图版本。
        els = None
        try:
            rtf = getattr(self, "_last_rtf", None)
            if rtf:
                cand = core.rtf_to_elements(rtf)
                if any(k == "img" for k, _ in cand):
                    els = cand
                    exp["images"] = sum(1 for k, _ in cand if k == "img")
        except Exception:
            els = None
        # 图片来源（单张 / 多选批量）：优先用按原图原位置采集的图文元素流，
        # 让书页里的插图连同识别文字一起进导出文稿。
        try:
            img_els = getattr(self, "_image_elements", None) or []
            if any(k == "img" for k, _ in img_els):
                els = list(img_els)
                exp["images"] = sum(1 for k, _ in img_els if k == "img")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2589")
        exp["started"] = True
        exp["partial"] = bool(partial)
        label = core.OUTPUT_LABEL.get(exp["fmt"], exp["fmt"].upper())

        def work():
            try:
                doc = exp.get("doc")
                if exp["fmt"] == "pdf_layout":
                    # 原版式导出：页面上一个字都不重排；扫描页补不可见文字层，
                    # 否则复制出来的 PDF 版式原样、读屏却读不出任何字。
                    if str(doc or "").lower().endswith(".pdf"):
                        ret, err, n = core.ensure_pdf_text_layer(doc, exp["path"])
                        exp["ocr_pages"] = n
                    else:
                        ret, err = core.export_pdf_layout(text, doc, exp["path"])
                else:
                    # 把写出进度回传给主线程：进度条与读屏事件因此连续更新，
                    # 而不是从 5% 直接跳到 100%。
                    def report(msg, ratio=None):
                        if msg:
                            exp["status"] = str(msg)
                        if ratio is not None:
                            try:
                                exp["progress"] = max(
                                    float(exp.get("progress") or 0.0),
                                    min(0.99, float(ratio)))
                            except (TypeError, ValueError) as _e:
                                _diag.swallow(_e, "moxiang_reader.py:2617")
                    ret, err = core.export_text_to(
                        text, exp["path"], fmt=exp["fmt"],
                        title=(Path(doc).stem if doc else None),
                        elements=els, progress=report,
                        image_stems=exp.get("image_stems") or None)
                exp["error"] = err
                if ret:
                    exp["written"] = len(text)
            except Exception as e:
                exp["error"] = str(e)
                _log_exception("export_as_work")
            if partial and not exp.get("error"):
                # 只是阶段成果：不落 done，等识别结束再整本重写。
                self._pending_status = (
                    "已按已识别内容导出 %d 字，仍在识别，完成后自动补齐。"
                    % exp["written"])
                done_ev.set()
                return
            exp["done"] = True
            note = ""
            if (not exp.get("error") and exp.get("fmt") == "pdf_layout"
                    and str(exp.get("doc") or "").lower().endswith(".pdf")):
                n = int(exp.get("ocr_pages") or 0)
                note = ("（原版式，页面未重排；%d 个扫描页已补文字层，可朗读）" % n
                        if n else "（原版式，页面未重排，文字层原样保留）")
            if exp.get("error"):
                self._export_done = (exp, "导出失败：%s" % exp["error"], 0.0)
            else:
                self._export_done = (
                    exp, "导出完成：%s，共 %d 字。%s" % (exp["path"], exp["written"], note), 1.0)
            done_ev.set()

        threading.Thread(target=work, daemon=True).start()

    def _export_work(self, exp, parts, total):
        fh = None
        try:
            fh = open(exp["path"], "w", encoding="utf-8", newline="")
            exp["fh"] = fh
            # 先把「选择路径这一刻」之前已识别好的内容顺序写出，带进度。
            for idx, part in enumerate(parts):
                fh.write(part)
                exp["written"] += len(part)
                if idx % 16 == 0:
                    fh.flush()
                    pct = int(min(0.98, exp["written"] / float(total)) * 100) \
                        if total else 2
                    exp["status"] = "正在导出已识别内容：%d/%d 字（%d%%）" % (
                        exp["written"], total, pct)
                    exp["progress"] = pct / 100.0
            fh.flush()
            # 快照之后可能又识别出了新页：在打开写入开关前一并补齐，
            # 之后由 on_text 回调直接续写，做到一页不漏、一页不重。
            with self._text_lock:
                for s in self._doc_text_parts[len(parts):]:
                    fh.write(s)
                    exp["written"] += len(s)
                fh.flush()
                exp["writing"] = True
                exp["dumping"] = False
                exp["status"] = "已写出前 %d 字；后续识别结果将自动续写。" % exp["written"]
        except Exception as e:
            exp["error"] = str(e)
            exp["dumping"] = False
            exp["writing"] = False
            try:
                if fh is not None:
                    fh.close()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2687")
            self._export_done = (exp, "导出失败：" + str(e), 0.0)
            return
        if exp["load_done"]:
            self._finish_export(exp)

    def _export_load_done(self):
        """后台识别结束（含停止/失败）：TXT 收尾，或启动排队的全格式导出。"""
        exp = self._export
        if exp is None or exp.get("done"):
            return
        if exp.get("fmt") and exp.get("fmt") != "txt":
            exp["load_done"] = True
            # partial：识别过程中先写出的那份只是阶段成果，这里整本重写补齐。
            if not exp.get("started") or exp.get("partial"):
                self._start_other_export(exp)
            return
        exp["load_done"] = True
        if not exp.get("dumping"):
            self._finish_export(exp)

    def _clean_exported_txt_markers(self, exp):
        """TXT 是流式写出的：收尾时统一去掉图片来源孤立成行的原文件名标记。"""
        if exp.get("fmt") != "txt" or not exp.get("image_stems"):
            return
        try:
            p = Path(exp["path"])
            if not p.is_file():
                return
            s = p.read_text(encoding="utf-8", errors="ignore")
            s2 = core.strip_image_name_markers(s, exp["image_stems"])
            if s2 != s:
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(s2)
        except Exception:
            _log_exception("clean_export_txt_markers")

    def _finish_export(self, exp):
        if self._export is not exp or exp.get("done"):
            return
        exp["done"] = True
        exp["writing"] = False
        try:
            if exp["fh"]:
                exp["fh"].flush()
                exp["fh"].close()
        except Exception as e:
            exp["error"] = str(e)
        self._clean_exported_txt_markers(exp)
        if exp.get("error"):
            text = "导出失败：%s（已写出 %d 字）" % (exp["error"], exp["written"])
            ratio = 0.0
        else:
            text = "导出完成：%s，共 %d 字。" % (exp["path"], exp["written"])
            ratio = 1.0
        self._export_done = (exp, text, ratio)

    def _close_export(self, reason=""):
        exp = self._export
        if exp is None:
            return
        exp["done"] = True
        exp["writing"] = False
        try:
            if exp["fh"]:
                exp["fh"].flush()
                exp["fh"].close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:2755")
        self._export = None
        if not exp.get("_monitor_done"):
            try:
                self._monitor.finish(False, "导出已中断" +
                                     ("（%s）" % reason if reason else ""),
                                     chars=exp.get("written"))
                exp["_monitor_done"] = True
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:2764")
        if reason:
            self._status("导出已结束（%s），共写出 %d 字。" % (reason, exp["written"]))

    def _export_busy(self):
        """是否还有导出任务在跑（写文件阶段尤其不能直接关窗口）。"""
        exp = self._export
        if exp is None:
            return False
        if exp.get("done"):
            return False
        # 排队中（识别完再写）也算在跑：用户视角「还有书在转换」。
        return True

    def _suite_conversion_active(self):
        """3.6.27：套件里转换任务（转换 / 合并）是否仍在进行（暂停中也算）。"""
        conv = getattr(self, "_suite_conv_app", None)
        if conv is None:
            return False
        try:
            fn = getattr(conv, "is_conversion_active", None)
            if fn is not None:
                return bool(fn())
            ex = getattr(conv, "executor", None)
            return bool(ex is not None and ex.running and not ex.is_stuck())
        except Exception:
            return False

    def _confirm_exit_while_converting(self, also_exporting=False):
        """3.6.27：还有转换任务在进行时关闭窗口：原生确认框（读屏可朗读，默认「否」）。"""
        try:
            # 3.6.29：文案精简——只说明正在转换什么、强制退出会中断、
            # 下次启动后会继续（启动时自动续跑队列中的未完成任务）。
            if also_exporting:
                title = Path(str((self._export or {}).get("doc") or "")).stem
                what = "正在转换（导出）《%s》。" % (title or "当前这本书")
            else:
                conv = getattr(self, "_suite_conv_app", None)
                name = str(getattr(conv, "_tray_name", "")
                           or "").strip() if conv is not None else ""
                what = ("正在转换《%s》。" % name) if name else "正在转换。"
            msg = (what + "\n\n"
                   "强制退出会中断当前转换，下次启动后会继续。\n\n"
                   "确定要退出吗？")
            # 3.6.28：标题用应用名「墨香电子书」，不再出现内部代号「电子书阅读器」。
            r = ctypes.windll.user32.MessageBoxW(
                self.hwnd, msg, core.SUITE_NAME,
                0x00000004 | 0x00000020 | 0x00000100 | 0x00010000)
            # 4=MB_YESNO, 0x20=ICONQUESTION, 0x100=DEFBUTTON2(默认「否」),
            # 0x10000=SETFOREGROUND；返回 6 为 IDYES
            return r == 6
        except Exception:
            _log_exception("confirm_exit_convert")
            return True

    def _confirm_exit_while_exporting(self):
        """导出未完成时关闭窗口：原生确认框（读屏可直接朗读）。"""
        try:
            title = Path(str((self._export or {}).get("doc") or "")).stem
            msg = ("还有书正在转换（导出），尚未完成。\n\n"
                   "%s\n\n"
                   "现在退出会中断这次导出；已经写出的部分会保留。\n"
                   "确定要退出吗？" % (title or "当前这本书"))
            r = ctypes.windll.user32.MessageBoxW(
                self.hwnd, msg, data.APP_NAME,
                0x00000004 | 0x00000020 | 0x00000100 | 0x00010000)
            # 4=MB_YESNO, 0x20=ICONQUESTION, 0x100=DEFBUTTON2(默认「否」),
            # 0x10000=SETFOREGROUND；返回 6 为 IDYES
            return r == 6
        except Exception:
            _log_exception("confirm_exit_export")
            return True
