# -*- coding: utf-8 -*-
"""WPS 文字文档（.wps / .wpt）读取。

.wps 有两种完全不同的内核，靠 OLE 复合文档里的流名区分：

* **Word 内核**：含 ``WordDocument`` + ``0Table``/``1Table``。这类文件其实
  是 Word 97 二进制文档改了扩展名（早年 WPS 的兼容存盘、或用户手动改名），
  复制成 .doc 交给现有 .doc 流程即可完整读出，插图、表格、标题层级都在。

* **WPS 私有内核**：含 ``WPSDoc`` + ``WpsPlusExt``。金山自有二进制格式，
  没有公开规范、正文也不以明文存储（实测 30 万字节里搜不到连续中文），
  无法自行解析，只能借本机 WPS Office 的自动化接口另存为 .docx。

对外只暴露两个函数：``wps_kind()`` 判内核、``to_docx()`` 转成可读文档。
两个软件（转换工坊 / 阅读器）都走这里，格式支持与排版因此保持一致。
"""
import moxiang_diag as _diag
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

WPS_EXTS = (".wps", ".wpt")
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# WPS Office 各版本的 ProgID（文字组件）。COM 里大小写不敏感，但不同年代
# 的版本注册名不一样，逐个试比只试一个稳。
_WPS_PROGIDS = ("KWps.Application", "Kwps.Application", "WPS.Application",
                "wps.Application", "Kingsoft.WPS.Application")


# ---------------------------------------------------------------------------
# OLE 复合文档：只用标准库读目录，不依赖 olefile
# ---------------------------------------------------------------------------
def ole_stream_names(path):
    """列出 OLE 复合文档里的顶层流/存储名，失败返回空集合。"""
    try:
        b = Path(path).read_bytes()
    except Exception:
        return set()
    if b[:8] != OLE_MAGIC:
        return set()
    try:
        ssz = 1 << struct.unpack_from("<H", b, 30)[0]
        nfat = struct.unpack_from("<I", b, 44)[0]
        dir_start = struct.unpack_from("<I", b, 48)[0]
        difat = list(struct.unpack_from("<109I", b, 76))
        fat = []
        for s in difat[:nfat]:
            if s >= 0xFFFFFFF0:
                break
            fat.extend(struct.unpack_from("<%dI" % (ssz // 4), b, 512 + s * ssz))
        names, sec, guard = set(), dir_start, 0
        while sec < 0xFFFFFFF0 and guard < 256:
            off = 512 + sec * ssz
            for i in range(ssz // 128):
                e = b[off + i * 128: off + (i + 1) * 128]
                if len(e) < 128:
                    break
                nlen = struct.unpack_from("<H", e, 64)[0]
                if 2 <= nlen <= 64:
                    names.add(e[:nlen - 2].decode("utf-16-le", "ignore"))
            sec = fat[sec] if sec < len(fat) else 0xFFFFFFFE
            guard += 1
        return names
    except Exception:
        return set()


def wps_kind(path):
    """判 .wps 的内核：``word`` / ``wpsdoc`` / None（不是 OLE 或看不懂）。"""
    names = ole_stream_names(path)
    if not names:
        return None
    if "WordDocument" in names and ({"0Table", "1Table"} & names):
        return "word"
    if "WPSDoc" in names:
        return "wpsdoc"
    return None


# ---------------------------------------------------------------------------
# 转成 .docx / .doc，交给上层现有流程
# ---------------------------------------------------------------------------
def _save_as_docx_via_word(src, dst, progress=None):
    """Word 自动化另存为 docx。FileValidation=1 必须设，否则 Word 会因为
    「扩展名与内容不符」直接拒绝打开（报「Office 检测到此文件存在一个问题」）。"""
    app = None
    try:
        import win32com.client
        app = win32com.client.Dispatch("Word.Application")
        for attr, val in (("Visible", False), ("DisplayAlerts", 0), ("FileValidation", 1)):
            try:
                setattr(app, attr, val)
            except Exception:
                pass
        doc = app.Documents.Open(str(src), ReadOnly=True, ConfirmConversions=False,
                                 AddToRecentFiles=False)
        try:
            doc.SaveAs(str(dst), FileFormat=12)      # 12 = wdFormatXMLDocument
        finally:
            doc.Close(False)
        return (str(dst), None) if os.path.exists(str(dst)) else (None, "Word 未生成文件")
    except Exception as e:
        return None, _brief(e)
    finally:
        if app is not None:
            try:
                app.Quit()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_wps.py:111")
            del app


def _save_as_docx_via_wps(src, dst, progress=None):
    """WPS Office 自动化另存为 docx（与 Word 对象模型兼容）。"""
    try:
        import win32com.client
    except Exception as e:
        return None, "缺少 pywin32：%s" % e
    last = "未找到已安装的 WPS Office"
    for progid in _WPS_PROGIDS:
        app = None
        try:
            app = win32com.client.Dispatch(progid)
        except Exception as e:
            last = _brief(e)
            continue
        try:
            if progress:
                progress("用 WPS Office 打开 .wps 文档...", 0.15)
            for attr, val in (("Visible", False), ("DisplayAlerts", 0)):
                try:
                    setattr(app, attr, val)
                except Exception:
                    pass
            doc = app.Documents.Open(str(src), ReadOnly=True)
            try:
                try:
                    doc.SaveAs2(str(dst), FileFormat=12)
                except Exception:
                    doc.SaveAs(str(dst), FileFormat=12)
            finally:
                doc.Close(0)
            if os.path.exists(str(dst)):
                return str(dst), None
            last = "WPS 未生成文件"
        except Exception as e:
            last = _brief(e)
        finally:
            if app is not None:
                try:
                    app.Quit()
                except Exception:
                    pass
                del app
    return None, last


def _save_as_docx_via_soffice(src, dst, progress=None, timeout=180):
    """LibreOffice 兜底（部分用户装了）。命令行为准，不依赖 COM。"""
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    for cand in (r"C:\Program Files\LibreOffice\program\soffice.exe",
                 r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if not exe and os.path.exists(cand):
            exe = cand
    if not exe:
        return None, "未安装 LibreOffice"
    outdir = os.path.dirname(os.path.abspath(dst))
    try:
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        r = subprocess.run([exe, "--headless", "--norestore",
                            "--convert-to", "docx", "--outdir", outdir, str(src)],
                           capture_output=True, timeout=timeout, **kw)
        made = os.path.join(outdir, os.path.splitext(os.path.basename(str(src)))[0] + ".docx")
        if os.path.exists(made):
            if os.path.abspath(made) != os.path.abspath(str(dst)):
                shutil.move(made, str(dst))
            return str(dst), None
        return None, "LibreOffice 转换失败：%s" % _brief(r.stderr.decode("utf-8", "ignore"))
    except Exception as e:
        return None, _brief(e)


def _brief(e, limit=160):
    s = str(e).replace("\r", " ").replace("\n", " ")
    return s[:limit]


def _docx_text(path):
    """取 .docx 里的正文纯文字（只读 document.xml，够用来判断质量）。"""
    try:
        import re as _re
        import zipfile
        with zipfile.ZipFile(str(path)) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
        xml = _re.sub(r"</w:p>", "\n", xml)
        return _re.sub(r"<[^>]+>", "", xml)
    except Exception:
        return ""


def garbage_reason(path):
    """判断转出来的文档是不是一堆二进制乱码。

    Word 会把不认识的二进制当成文本硬打开（「恢复任意文件文字」），另存成
    .docx 也「成功」，可正文全是 ĞÏà¡± 这种字符——实测金山私有内核的 .wps
    被 Word 这样转出 6.6 万字，异常字符占 48.8%，正常文档是 0.0%。
    这种必须当成失败，不能让用户拿到一堆乱码还以为转换成功了。
    """
    text = _docx_text(path)
    if not text.strip():
        return "转出的文档是空的"
    bad = 0
    for ch in text:
        if (ch < " " and ch not in "\t\r\n") or "\ue000" <= ch <= "\uf8ff" \
                or ch == "\ufffd" or "\u0080" <= ch <= "\u00ff":
            bad += 1
    ratio = bad / float(len(text))
    if ratio > 0.05:
        return "转出的内容是一堆乱码（异常字符占 %.0f%%）" % (ratio * 100)
    return None


def to_docx(src, out_dir, progress=None):
    """把 .wps/.wpt 转成可继续读取的文档。

    返回 ``(路径, 说明, 错误)``：

    * Word 内核 → 优先返回转出来的 ``.docx``（实在没有 Word/WPS 时返回 ``.doc`` 副本）；
    * WPS 私有内核 → 返回 WPS 另存出来的 ``.docx``，说明「WPS 私有内核」；
    * 都失败 → 路径为 None，错误里给出可操作的建议。

    每个引擎转出来的文件都要过一遍乱码检查：Word 会把不认识的二进制当纯文本
    硬读，另存 .docx 也「成功」，正文却是 ĞÏà¡± 一堆符号。这种必须当失败。
    """
    src = os.path.abspath(str(src))
    out_dir = os.path.abspath(str(out_dir))
    os.makedirs(out_dir, exist_ok=True)
    stem = Path(src).stem
    safe = "".join(ch if ch not in '\\/:*?"<>|' else "_" for ch in stem)
    tmp_dir = os.path.join(out_dir, ".moxiang_wps")
    os.makedirs(tmp_dir, exist_ok=True)
    stamp = "%d_%d" % (os.getpid(), int(time.time() * 1000) % 100000)

    def accept(path, note, errs):
        """通过质量检查就返回结果，乱码就删掉并记为失败原因。"""
        bad = garbage_reason(path)
        if not bad:
            return path, note, None
        try:
            os.remove(path)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_wps.py:256")
        errs.append(bad)
        return None

    kind = wps_kind(src)
    docx_path = os.path.join(tmp_dir, "%s_%s.docx" % (safe, stamp))

    # 1) Word 内核：内容和 Word 97 文档一模一样，让 Word 另存成 .docx 最省事，
    #    Calibre / 两个软件后续都直接认 .docx，不再依赖 Word 每次打开。
    if kind == "word":
        errs = []
        if progress:
            progress("这是 Word 内核的 .wps，正在转成 Word 文档...", 0.05)
        for fn, note in ((_save_as_docx_via_word, "Word 内核（已转出 .docx）"),
                         (_save_as_docx_via_wps, "Word 内核（已用 WPS 转出 .docx）")):
            p, err = fn(src, docx_path, progress)
            if p:
                got = accept(p, note, errs)
                if got:
                    return got
            elif err:
                errs.append(err)
        # 没有 Word/WPS 时退回「改名成 .doc」，交给上层现成的 .doc 兜底流程
        doc_path = os.path.join(tmp_dir, "%s_%s.doc" % (safe, stamp))
        try:
            shutil.copyfile(src, doc_path)
            return doc_path, "Word 内核（已按 .doc 读取）", None
        except Exception as e:
            return None, None, "复制 .wps 失败：%s" % _brief(e)

    errs = []
    # 2) WPS 私有内核：只有 WPS Office 认识，走自动化另存 .docx
    wps_path, wps_err = _save_as_docx_via_wps(src, docx_path, progress)
    if wps_path:
        got = accept(wps_path, "WPS 私有内核（已用 WPS Office 转出 .docx）", errs)
        if got:
            return got
    else:
        errs.append("WPS Office：%s" % wps_err)
    # 3) Word 兜底：有些 .wps 虽标 WPSDoc，实际 Word 能识别
    if progress:
        progress("尝试用 Word 打开...", 0.3)
    word_path, word_err = _save_as_docx_via_word(src, docx_path)
    if word_path:
        got = accept(word_path, "已用 Word 转出 .docx", errs)
        if got:
            return got
    else:
        errs.append("Word：%s" % word_err)
    # 4) LibreOffice 兜底
    lo_path, lo_err = _save_as_docx_via_soffice(src, docx_path, progress)
    if lo_path:
        got = accept(lo_path, "已用 LibreOffice 转出 .docx", errs)
        if got:
            return got
    else:
        errs.append("LibreOffice：%s" % lo_err)

    if kind is None:
        hint = ("这个 .wps 不是标准 WPS 文档（可能是别的软件的同名格式），"
                "或文件已损坏。")
    else:
        hint = ("这是 WPS 文字的私有二进制格式，只有本机的 WPS Office 能正确打开。"
                "请二选一：① 安装 WPS Office 后重试；"
                "② 在任意有 WPS 的电脑上打开它，「另存为」.docx 后再来转换。")
    return None, None, hint + "（诊断：%s）" % "；".join(errs)
