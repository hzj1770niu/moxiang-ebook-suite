# -*- coding: utf-8 -*-
"""电子书阅读器 - 本地数据与 Windows 文件关联。

所有用户数据放在 %APPDATA%\\电子书阅读器\\ 下，纯 JSON，无数据库、无网络。
文件关联只写 HKCU，不需要管理员权限，随时可一键撤销。
"""
import os
import sys
import json
import time
import hashlib
import shutil
from pathlib import Path

APP_NAME = "电子书阅读器"
APP_VER = "1.1.9"
EXE_NAME = "电子书阅读器.exe"
PROGID = "EbookReader.Document"

_HERE = Path(__file__).resolve().parent
ICON_PATH = _HERE / "ebook_reader.ico"
SCRIPT_PATH = _HERE / "moxiang_reader.py"

DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
SETTINGS_FILE = DATA_DIR / "settings.json"
BOOKMARK_FILE = DATA_DIR / "bookmarks.json"
LIBRARY_FILE = DATA_DIR / "library.json"
OCR_CACHE_DIR = DATA_DIR / "ocr_cache"

DEFAULT_SETTINGS = {
    "font_size": 24,           # 半点：24 = 12 磅
    "focus_body": True,        # 打开后焦点自动进入正文
    "stream_preview": True,    # 扫描版 PDF 边识别边读
    "repair_garbled": True,    # 自动修复老式 PDF 损坏的中文文字层（改用 OCR）
    "ocr_page_limit": 0,       # 单次最多重新识别的页数，0 = 不限（整本）
    "restore_position": True,  # 恢复上次阅读位置
    "remember_recent": True,
    "max_recent": 12,
}

# 注册到「打开方式」的格式（只添加候选，不强行抢默认程序）
ASSOC_EXTS = [
    ".epub", ".mobi", ".azw", ".azw3", ".prc", ".fb2", ".djvu", ".chm",
    ".pdf", ".txt", ".rtf", ".html", ".htm", ".xhtml", ".mht",
    ".odt", ".doc", ".docx",
]


def _ensure_dir():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def load_json(path, default):
    _ensure_dir()
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
        if isinstance(v, type(default)):
            return v
    except Exception:
        pass
    if isinstance(default, dict):
        return dict(default)
    return type(default)()


def save_json(path, data):
    _ensure_dir()
    try:
        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


# ---------------- 设置 ----------------
def load_settings():
    s = dict(DEFAULT_SETTINGS)
    s.update(load_json(SETTINGS_FILE, {}))
    return s


def save_settings(s):
    return save_json(SETTINGS_FILE, s)


# ---------------- 书签 ----------------
# 结构：{ 书籍路径: [ {"pos": 字符位置, "label": 摘要, "time": ISO时间}, ... ] }
def load_bookmarks():
    return load_json(BOOKMARK_FILE, {})


def save_bookmarks(b):
    return save_json(BOOKMARK_FILE, b)


def add_bookmark(path, pos, label):
    b = load_bookmarks()
    items = b.setdefault(str(path), [])
    # 同一位置不重复添加
    for it in items:
        if abs(int(it.get("pos", -1)) - int(pos)) < 20:
            it["pos"] = int(pos)
            it["label"] = label
            it["time"] = time.strftime("%Y-%m-%d %H:%M")
            save_bookmarks(b)
            return False, len(items)
    items.append({"pos": int(pos), "label": label,
                  "time": time.strftime("%Y-%m-%d %H:%M")})
    items.sort(key=lambda x: x.get("pos", 0))
    save_bookmarks(b)
    return True, len(items)


def remove_bookmark(path, pos):
    b = load_bookmarks()
    items = b.get(str(path), [])
    keep = [it for it in items if int(it.get("pos", -1)) != int(pos)]
    if len(keep) == len(items):
        return False
    if keep:
        b[str(path)] = keep
    else:
        b.pop(str(path), None)
    save_bookmarks(b)
    return True


def all_bookmarks():
    """展平成 (路径, 位置, 摘要, 时间) 列表，按书籍名排序。"""
    out = []
    for path, items in load_bookmarks().items():
        for it in items:
            out.append((path, int(it.get("pos", 0)),
                        it.get("label", ""), it.get("time", "")))
    out.sort(key=lambda x: (Path(x[0]).name.lower(), x[1]))
    return out


# ---------------- 书库 / 最近打开 ----------------
# 结构：{"recent": [{"path":..,"title":..,"time":..}], "favorites": [..]}
def load_library():
    d = load_json(LIBRARY_FILE, {})
    if "recent" not in d:
        d["recent"] = []
    if "favorites" not in d:
        d["favorites"] = []
    return d


def save_library(d):
    return save_json(LIBRARY_FILE, d)


def touch_recent(path, title=None, max_items=12):
    d = load_library()
    p = str(path)
    d["recent"] = [it for it in d["recent"] if str(it.get("path", "")) != p]
    d["recent"].insert(0, {"path": p, "title": title or Path(p).name,
                           "time": time.strftime("%Y-%m-%d %H:%M")})
    d["recent"] = d["recent"][:max(1, int(max_items))]
    save_library(d)
    return d


def add_favorite(path, title=None):
    d = load_library()
    p = str(path)
    if any(str(it.get("path", "")) == p for it in d["favorites"]):
        return False
    d["favorites"].append({"path": p, "title": title or Path(p).name})
    save_library(d)
    return True


def remove_favorite(path):
    d = load_library()
    p = str(path)
    n = len(d["favorites"])
    d["favorites"] = [it for it in d["favorites"] if str(it.get("path", "")) != p]
    if len(d["favorites"]) == n:
        return False
    save_library(d)
    return True


def clear_recent():
    d = load_library()
    d["recent"] = []
    return save_library(d)


# ---------------- 阅读位置 ----------------
def save_position(path, pos):
    d = load_json(DATA_DIR / "positions.json", {})
    d[str(path)] = int(pos)
    return save_json(DATA_DIR / "positions.json", d)


def get_position(path):
    d = load_json(DATA_DIR / "positions.json", {})
    return int(d.get(str(path), 0))


# ---------------- OCR 识别缓存 ----------------
# 扫描版 / 乱码修复 PDF 逐页 OCR 耗时长（约 3~4 秒/页）。这里把已识别的
# 页面结果（文字 + 插图）落盘为纯 JSON，中途退出不丢进度；下次打开同一本
# 书时直接重放缓存页，只识别剩余部分。缓存按「路径 + 大小 + 修改时间」
# 哈希定位，文件被替换或移动后自动失效。
# 每本书一个目录：
#   ocr_cache/<key>/index.json   进度与元信息
#   ocr_cache/<key>/page_N.json  第 N 页的内容记录
# 页记录格式：[["t", 文本], ["i", base64图片, 宽, 高], ...]
def _ocr_cache_key(path):
    st = os.stat(path)
    raw = "%s|%d|%d" % (str(path).lower(), int(st.st_size), int(st.st_mtime))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def ocr_cache_dir(path):
    return OCR_CACHE_DIR / _ocr_cache_key(path)


def ocr_cache_load_index(path, pages, repair):
    """读缓存索引并做基本校验。返回 (缓存目录, index 或 None)。"""
    d = ocr_cache_dir(path)
    try:
        with open(d / "index.json", "r", encoding="utf-8") as f:
            idx = json.load(f)
    except Exception:
        return d, None
    try:
        if (int(idx.get("pages", -1)) != int(pages)
                or bool(idx.get("repair")) != bool(repair)
                or int(idx.get("done", 0)) < 0
                or int(idx.get("done", 0)) > int(pages)):
            return d, None
    except Exception:
        return d, None
    return d, idx


def ocr_cache_page_path(d, i):
    return d / ("page_%d.json" % int(i))


def ocr_cache_load_page(d, i):
    """读一页内容记录；失败返回 None（调用方按未识别处理）。"""
    try:
        with open(ocr_cache_page_path(d, i), "r", encoding="utf-8") as f:
            v = json.load(f)
        recs = v.get("recs")
        if isinstance(recs, list):
            return recs
    except Exception:
        pass
    return None


def _write_json_atomic(path, obj):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def ocr_cache_save_page(d, i, recs):
    return _write_json_atomic(ocr_cache_page_path(d, i), {"recs": recs})


def ocr_cache_save_index(d, path, pages, repair, done, mode, chars, images):
    """每识别完一页就调用：中途退出（关窗口 / Ctrl+Q）也能保留进度。"""
    return _write_json_atomic(d / "index.json", {
        "path": str(path), "pages": int(pages), "repair": bool(repair),
        "done": int(done), "complete": int(done) >= int(pages),
        "mode": str(mode or ""), "chars": int(chars or 0),
        "images": int(images or 0), "updated": time.strftime("%Y-%m-%d %H:%M"),
    })


def ocr_cache_drop(path):
    """删除某一本书的缓存（缓存失效时调用）。"""
    try:
        shutil.rmtree(ocr_cache_dir(path), ignore_errors=True)
        return True
    except Exception:
        return False


def ocr_cache_stats():
    """统计缓存：{books, mb, pending}。pending = 未完成识别的本数。"""
    books, total, pending = 0, 0, 0
    try:
        if not OCR_CACHE_DIR.is_dir():
            return {"books": 0, "mb": 0.0, "pending": 0}
        for sub in OCR_CACHE_DIR.iterdir():
            if not sub.is_dir():
                continue
            books += 1
            for f in sub.iterdir():
                try:
                    total += f.stat().st_size
                except Exception:
                    pass
            try:
                with open(sub / "index.json", "r", encoding="utf-8") as fh:
                    idx = json.load(fh)
                if not idx.get("complete"):
                    pending += 1
            except Exception:
                pending += 1
    except Exception:
        pass
    return {"books": books, "mb": total / 1048576.0, "pending": pending}


def ocr_cache_clear():
    """清空全部识别缓存，返回删除前的统计。"""
    st = ocr_cache_stats()
    shutil.rmtree(OCR_CACHE_DIR, ignore_errors=True)
    return st


# ---------------- Windows 文件关联 ----------------
def _install_launcher():
    """返回正式安装版路径 (pythonw.exe, 脚本) —— 注册关联时优先写入它们。

    即便用户从开发目录运行本程序点「注册」，关联也应指向已安装的正式版本，
    而不是工作区里的临时脚本。
    """
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "墨香电子书转换工坊"
    py = base / "Python313" / "pythonw.exe"
    sc = base / "src" / "moxiang_reader.py"
    if py.exists() and sc.exists():
        return py, sc
    return None, None


def _launcher_command():
    """构造「打开方式」实际执行的命令行（含 "%1" 占位符）。"""
    py, sc = _install_launcher()
    if py:
        return '"%s" "%s" "%%1"' % (py, sc)
    exe = Path(sys.executable).resolve()
    pw = exe.parent / "pythonw.exe"
    if pw.exists():
        exe = pw
    # 开发目录下若有同层 Python313，也优先用它（稳定、不依赖临时解释器）
    dev = SCRIPT_PATH.parent.parent / "Python313" / "pythonw.exe"
    if dev.exists():
        exe = dev
    return '"%s" "%s" "%%1"' % (exe, SCRIPT_PATH)


def register_assoc():
    """HKCU 注册为本机「打开方式」候选 + ProgID（不修改默认程序）。

    返回 (是否成功, 说明文字)。
    """
    try:
        import winreg
        cmd = _launcher_command()
        icon = str(ICON_PATH) if ICON_PATH.exists() else ""

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\Applications\%s\shell\open\command" % EXE_NAME) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, cmd)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\Applications\%s\SupportedTypes" % EXE_NAME) as k:
            for ext in ASSOC_EXTS:
                winreg.SetValueEx(k, ext, 0, winreg.REG_SZ, "")

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, "电子书阅读器 文档")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s\shell\open\command" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, cmd)
        if icon:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                                  r"Software\Classes\%s\DefaultIcon" % PROGID) as k:
                winreg.SetValue(k, "", winreg.REG_SZ, '"%s",0' % icon)

        for ext in ASSOC_EXTS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                                  r"Software\Classes\%s\OpenWithProgids" % ext) as k:
                winreg.SetValueEx(k, PROGID, 0, winreg.REG_SZ, "")
        # 通知 Shell 关联表已变化
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
        return True, "已注册 %d 种格式到「打开方式」。右键电子书 → 打开方式 → 电子书阅读器。" % len(ASSOC_EXTS)
    except Exception as e:
        return False, "注册失败：%s" % e


def unregister_assoc():
    """撤销 HKCU 中的全部注册项（不动其他程序拥有的默认关联）。"""
    try:
        import winreg
        roots = [
            r"Software\Classes\Applications\%s" % EXE_NAME,
            r"Software\Classes\%s" % PROGID,
        ]
        for root in roots:
            _delete_key_tree(winreg.HKEY_CURRENT_USER, root)
        for ext in ASSOC_EXTS:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Software\Classes\%s\OpenWithProgids" % ext,
                                    0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
                    winreg.DeleteValue(k, PROGID)
            except OSError:
                pass
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
        return True, "已取消文件关联注册。"
    except Exception as e:
        return False, "取消失败：%s" % e


def _delete_key_tree(root, sub):
    import winreg
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
            while True:
                try:
                    name = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_key_tree(k, name)
    except OSError:
        return
    try:
        winreg.DeleteKey(root, sub)
    except OSError:
        pass


def assoc_status():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\%s\shell\open\command" % PROGID) as k:
            winreg.QueryValue(k, "")
        return True
    except Exception:
        return False
