# -*- coding: utf-8 -*-
"""电子书阅读器 - 本地数据与 Windows 文件关联。

所有用户数据放在 %APPDATA%\\电子书阅读器\\ 下，纯 JSON，无数据库、无网络。
文件关联只写 HKCU，不需要管理员权限，随时可一键撤销。
"""
import moxiang_diag as _diag
import os
import sys
import json
import time
import hashlib
import shutil
from pathlib import Path

APP_NAME = "电子书阅读器"
# 3.6.14：写入注册表的中文显示名（应用名、文件类型名、打开方式、右键动词）
# 统一为「墨香电子书」；APP_NAME 仍作为历史数据目录（%APPDATA%\电子书阅读器）
# 与安装目录名，避免升级后找不到已有书库、设置与书签。
REG_NAME = "墨香电子书"
# 旧版注册文件关联时用过的中文登记名，注册/撤销时顺带清理，避免残留旧项。
LEGACY_REG_NAMES = ("电子书阅读器",)
APP_VER = "3.6.15"
EXE_NAME = "电子书阅读器.exe"
# 与安装脚本 setup_suite.iss 的 AssocProgID 保持一致，只写一套注册项；
# 旧版用过的 EbookReader.Document 已废弃，注册时自动清理。
PROGID = "MoxiangReader.Assoc"

_HERE = Path(__file__).resolve().parent
ICON_PATH = _HERE / "ebook_reader.ico"
SCRIPT_PATH = _HERE / "moxiang_reader.py"

# 绿色便携版：程序目录里存在「便携版.flag」时，全部用户数据放进同目录的
# 「便携数据」文件夹，整个目录可直接拷贝 / 压缩发给别人，不在本机留痕。
PORTABLE_FLAG = _HERE.parent / "便携版.flag"
PORTABLE = PORTABLE_FLAG.is_file()
PORTABLE_DATA_NAME = "便携数据"
if PORTABLE:
    DATA_DIR = _HERE.parent / PORTABLE_DATA_NAME
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:35")
    os.environ.setdefault("MOXIANG_PORTABLE_DATA", str(DATA_DIR))
else:
    DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
SETTINGS_FILE = DATA_DIR / "settings.json"
BOOKMARK_FILE = DATA_DIR / "bookmarks.json"
LIBRARY_FILE = DATA_DIR / "library.json"
OCR_CACHE_DIR = DATA_DIR / "ocr_cache"

DEFAULT_SETTINGS = {
    "font_size": 24,           # 半点：24 = 12 磅
    "focus_body": True,        # 打开后焦点自动进入正文
    "stream_preview": True,    # 扫描版 PDF 边识别边读
    "faithful_view": True,     # 已固定为原书排版（旧纯文本流显示已移除），保留键仅为兼容
    "page_view": "flow",       # 显示方式：flow = 页内连续（默认）；page = 书页翻页
    # 光标跳过空白行：上下方向键不停在纯空白行上（读屏逐行朗读不再念「空白」）。
    # 只改光标导航，不改文档文字、导出、目录/书签偏移与视觉排版；两种显示方式都生效。
    "skip_blank_lines": True,
    # 相机实时识别去重：默认开启，同一段文字只追加一次；
    # 关闭后每帧识别文字全部送入正文，用于核对被去重误杀的内容（会有大量重复）。
    "live_dedup": True,
    "repair_garbled": True,    # 自动修复老式 PDF 损坏的中文文字层（改用 OCR）
    "ocr_page_limit": 0,       # 单次最多重新识别的页数，0 = 不限（整本）
    "perf": 0,                 # 识别性能档索引（0 = 自动（推荐））
    "gpu": True,               # GPU 加速（Windows DirectML）：强制开启，初始设置即 GPU
    "restore_position": True,  # 恢复上次阅读位置
    "remember_recent": True,
    "max_recent": 12,
    # 从资源管理器打开的书要不要自动加入书库（书库与最近打开是两个独立列表）。
    # 关闭时打开的书只进「最近打开」，不在书库里，可随时用菜单加入书库。
    "ask_add_to_library": True,
    # 是否显示「最近打开」列表：关闭后菜单/列表更干净，书库不受影响。
    "show_recent": True,
    # 目录：TXT 分章规则（留空用默认规则）；目录里是否附页码/页码范围
    "toc_rule": "",
    "toc_show_pages": False,
    "toc_expand_levels": 2,    # 打开目录时默认展开几层
    "auto_check_update": False,  # 启动时自动检查更新：默认关闭，发现新版本才弹窗
    # 用户是否亲手在「设置 → 常规」里改过上面这项；True 时升级迁移不动他的选择
    "auto_check_update_user_set": False,
    # 启动时自动打开上次退出的书，并停在当时正文停留的位置。
    # 关闭时保持空白界面，只提示 Ctrl+O 打开书（原有行为）。
    "reopen_last_book": False,
    # 上一次退出时打开的书（由 _save_current_position 随阅读位置一起落盘）。
    "last_book": "",
}

# 注册到「打开方式」的格式（只添加候选，不强行抢默认程序）
# 图片部分直接取 core.IMAGE_INPUT_EXTS：阅读器能识别的格式才注册右键入口，
# 避免两处各写一份产生「右键有它、点开不识别」的假入口。
# SVG 是矢量图，本地 PIL/OCR 无法识别，不注册。
try:
    import moxiang_core as _core
    _IMAGE_ASSOC_EXTS = list(_core.IMAGE_INPUT_EXTS)
except Exception:
    _IMAGE_ASSOC_EXTS = [
        ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".bmp", ".gif",
        ".tif", ".tiff", ".webp", ".ico", ".cur", ".avif", ".heic", ".heif",
    ]

ASSOC_EXTS = [
    ".epub", ".mobi", ".azw", ".azw3", ".prc", ".fb2", ".djvu", ".chm",
    ".pdf", ".txt", ".rtf", ".html", ".htm", ".xhtml", ".mht",
    ".odt", ".doc", ".docx",
] + _IMAGE_ASSOC_EXTS
# 安装脚本额外登记右键动词的格式（运行时「打开方式」列表之外的）。
# 补丁更新后程序启动时按完整清单刷新中文标签。
_SFA_EXTS = ASSOC_EXTS + [".lit", ".pdb", ".wps", ".wpt"]


# ---------------- 朗读快捷键规范化 ----------------
# 帮助文档 / 菜单里显示的是箭头符号（Ctrl+Shift+↑），而设置输入框以前只认
# 英文键名（Ctrl+Shift+Up）。用户照着界面把箭头抄进输入框，parse_hotkey
# 会判「格式无效」，表现就是「快捷键设了不生效」。这里把两种写法统一成
# 规范的英文键名，既让解析通过，也让菜单/说明显示一致。
_HOTKEY_KEY_ALIAS = {
    "↑": "Up", "↓": "Down", "←": "Left", "→": "Right",
    "上": "Up", "下": "Down", "左": "Left", "右": "Right",
    "上箭头": "Up", "下箭头": "Down", "左箭头": "Left", "右箭头": "Right",
    "方向键上": "Up", "方向键下": "Down", "方向键左": "Left", "方向键右": "Right",
    "PgUp": "PgUp", "PgDn": "PgDn", "PageUp": "PgUp", "PageDown": "PgDn",
    "上翻页": "PgUp", "下翻页": "PgDn",
    "空格": "Space", "回车": "Enter", "退出": "Esc", "取消": "Esc",
    "Del": "Del", "Delete": "Del", "Ins": "Ins", "Insert": "Ins",
    "Esc": "Esc", "Escape": "Esc",
    "加号": "Add", "减号": "Subtract",
}
_HOTKEY_MOD_ALIAS = {
    "Ctrl": "Ctrl", "Control": "Ctrl",
    "Alt": "Alt",
    "Shift": "Shift",
}


def normalize_hotkey(spec):
    """把用户输入的快捷键写法规范成 'Ctrl+Shift+Up' 形式。

    接受箭头符号、中文键名、全角加号、大小写混写；无法识别的原样返回
    （交给 parse_hotkey 判定格式无效）。规范化的目的是让「照着菜单抄」
    的箭头写法与真正的解析/存储写法一致，避免设了却提示无效。
    """
    if not spec or not isinstance(spec, str):
        return spec
    s = spec.strip().replace("＋", "+").replace("﹢", "+")
    parts = [p.strip() for p in s.split("+") if p.strip()]
    if not parts:
        return spec
    out = []
    for p in parts:
        # 修饰键：大小写不敏感
        matched = None
        for k, v in _HOTKEY_MOD_ALIAS.items():
            if p.lower() == k.lower():
                matched = v
                break
        if matched:
            if matched not in out:
                out.append(matched)
            continue
        # 普通键：别名表（大小写不敏感，箭头/中文无大小写）
        matched = None
        for k, v in _HOTKEY_KEY_ALIAS.items():
            if p.lower() == k.lower():
                matched = v
                break
        if matched:
            out.append(matched)
        else:
            # 单字母大写、单数字，或已是 F1-F12 / Up 等规范写法
            if len(p) == 1 and p.isalpha():
                p = p.upper()
            out.append(p)
    # 规范顺序：Ctrl / Alt / Shift / Win + 主键
    order = {"Ctrl": 0, "Alt": 1, "Shift": 2, "Win": 3}
    mods = [x for x in out if x in order]
    keys = [x for x in out if x not in order]
    mods.sort(key=lambda x: order[x])
    return "+".join(mods + keys)


def _ensure_dir():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:176")


def load_json(path, default):
    _ensure_dir()
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
        if isinstance(v, type(default)):
            return v
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:187")
    if isinstance(default, dict):
        return dict(default)
    return type(default)()


def save_json(path, data):
    """原子写 JSON：每次用独立的临时文件名再 os.replace。

    以前固定写 `xxx.json.tmp`：阅读器与网关两个进程（以及多个线程）同时
    保存书库/进度时会同时写同一个临时文件，内容互相覆盖，落盘后变成
    多出一个大括号的损坏 JSON，下次读取直接回退成空书库。改成每次调用
    各自建唯一临时文件，写完整后再原子替换，杜绝并发写坏数据文件。
    """
    _ensure_dir()
    import tempfile
    tmp = None
    try:
        p = str(path)
        folder = os.path.dirname(p) or "."
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(p) + ".",
                                   suffix=".tmp", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        # Windows 上并发替换偶发 PermissionError（另一进程正在读），短暂重试
        for _ in range(25):
            try:
                os.replace(tmp, p)
                tmp = None
                return True
            except PermissionError:
                time.sleep(0.04)
        return False
    except Exception:
        return False
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_data.py:227")


# ---------------- 设置 ----------------
def load_settings():
    s = dict(DEFAULT_SETTINGS)
    s.update(load_json(SETTINGS_FILE, {}))
    # 升级迁移：旧版默认开启「启动时自动检查更新」，新版默认关闭。
    # 旧设置文件里仍为 True 且用户没亲手改过这项时，一次性改成 False 并写回，
    # 免得升级后还被更新提示打扰；之后用户自己开启会置 user_set=True，升级不再重置。
    if not s.get("auto_check_update_user_set") and s.get("auto_check_update"):
        s["auto_check_update"] = False
        try:
            save_settings(s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_data.py:242")
    # ---- 强制 GPU 加速 ----
    # 旧设置文件里哪怕存过 gpu=false，加载后一律按开启处理并写回，
    # 保证新安装和以后每次启动的初始设置都是 GPU 加速。
    if s.get("gpu") is not True:
        s["gpu"] = True
        try:
            save_settings(s)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_data.py:251")
    return s


def save_settings(s):
    # 写盘时同样强制：任何路径保存设置都不会把 GPU 关掉。
    try:
        s["gpu"] = True
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:260")
    return save_json(SETTINGS_FILE, s)


def cleanup_phone_artifacts(settings=None):
    """阅读器启动时清理上一轮手机发来的文件/图片及转换产物。

    只清三个中转目录内的内容（目录本身保留，服务会自行重建），不删目录、
    更不碰用户自己电脑上的原文件——原文件始终只在手机上。返回 {目录: 条数}。
    """
    s = settings if settings is not None else load_settings()
    home = Path(os.environ.get("USERPROFILE") or str(Path.home()))
    _home_conv = Path(os.environ.get("MOXIANG_PORTABLE_DATA") or home)
    roots = [
        Path(s.get("lan_convert_dir") or (_home_conv / "手机传文件转换")),
        Path(s.get("live_ocr_dir") or (DATA_DIR / "实时识别文字")),
        Path(s.get("lan_photo_dir") or (DATA_DIR / "手机照片")),
    ]
    report = {}
    for root in roots:
        n = 0
        try:
            if root.exists():
                for child in list(root.iterdir()):
                    try:
                        if child.is_dir() and not child.is_symlink():
                            shutil.rmtree(child)
                        else:
                            child.unlink()
                        n += 1
                    except Exception:
                        pass
        except Exception:
            pass
        report[str(root)] = n
    return report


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


def rename_bookmark(path, pos, label):
    """电脑端书签改名；书签不存在或名称为空返回 False。"""
    b = load_bookmarks()
    label = str(label or "").strip()[:80]
    if not label:
        return False
    items = b.get(str(path), [])
    for it in items:
        if int(it.get("pos", -1)) == int(pos):
            it["label"] = label
            save_bookmarks(b)
            return True
    return False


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
# 结构：{"recent": [{"path":..,"title":..,"time":..}], "favorites": [..],
#        "collections": [收藏夹名, ...]}
# 每本书的 recent 条目可含：
#   status      "read" / "unread"（缺省 unread）
#   percent     阅读进度百分比（0~100，整数）
#   collections [收藏夹名, ...]（一本书可属多个收藏夹）
# 与苹果图书 / Kindle / 微信读书一致：已读、未读、自定义收藏夹、
# 按名称或按最近打开排序、读屏可读进度。
def load_library():
    d = load_json(LIBRARY_FILE, {})
    if "recent" not in d:
        d["recent"] = []
    if "library" not in d:
        # 兼容旧版本：旧版书库和最近打开共用一个 recent 列表，升级后把
        # 已存在的 recent 视为书库（都是用户打开过的书），最近打开单独维护。
        d["library"] = []
    if "favorites" not in d:
        d["favorites"] = []
    if "collections" not in d:
        d["collections"] = []
    for it in d["recent"]:
        it.setdefault("status", "unread")
        it.setdefault("percent", 0)
        it.setdefault("collections", [])
    for it in d["library"]:
        it.setdefault("status", "unread")
        it.setdefault("percent", 0)
        it.setdefault("collections", [])
    return d


def save_library(d):
    return save_json(LIBRARY_FILE, d)


def touch_recent(path, title=None, max_items=12, in_library=None):
    """打开书时写入「最近打开」表头；保留已有的状态/进度/收藏夹字段。

    in_library 控制这本书是否同时在书库：True=加入书库，False=只在最近打开，
    None=沿用这本书现有的书库状态（打开过的书不动它在书库里的归属）。
    书库与最近打开是两个独立列表：最近打开始终记录打开动作，书库是用户
    明确要保存的书（或按设置自动加入）。
    """
    d = load_library()
    p = str(path)
    old = None
    for it in d["recent"]:
        if str(it.get("path", "")) == p:
            old = it
            break
    lib_old = None
    for it in d.get("library", []):
        if str(it.get("path", "")) == p:
            lib_old = it
            break
    entry = {"path": p, "title": title or Path(p).name,
             "time": time.strftime("%Y-%m-%d %H:%M"),
             "status": (old or lib_old or {}).get("status", "unread"),
             "percent": (old or lib_old or {}).get("percent", 0),
             "collections": list((old or lib_old or {}).get("collections", []))}
    d["recent"] = [it for it in d["recent"] if str(it.get("path", "")) != p]
    d["recent"].insert(0, entry)     # 最后打开的书排最前
    d["recent"] = d["recent"][:max(1, int(max_items))]
    # 书库归属：明确要求加入/移除时同步，否则保持原状
    if in_library is True:
        add_to_library(d, p, entry)
    elif in_library is False:
        remove_from_library(d, p)
    save_library(d)
    return d


def _lib_key(path):
    """书库路径的统一比较键：兼容正/反斜杠、相对写法与大小写差异。

    电脑端书库存的是 Path 字符串（反斜杠），网页浏览磁盘传来的路径可能用
    正斜杠；同一本书若因写法不同匹配不上，就会出现「网页点开的书明明在
    书库里，却没从书库进度接着读、也写不回共用进度」。
    """
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))
    except Exception:
        return os.path.normcase(str(path)).replace("/", "\\")


def _lib_find(d, path):
    """在已加载的库数据里按路径找书库条目；精确匹配优先，其次规范化匹配。"""
    p = str(path)
    lib = d.setdefault("library", [])
    for it in lib:
        if str(it.get("path", "")) == p:
            return it
    k = _lib_key(p)
    for it in lib:
        if _lib_key(it.get("path", "")) == k:
            return it
    return None


def add_to_library(d, path, entry=None):
    """把书加入书库（entry 可传已有条目，否则按 path 构造）。

    d 是已 load 的库数据，直接就地修改，由调用方负责 save_library。
    返回 True 表示真的加进去了（原本不在书库）。
    """
    p = str(path)
    if entry is None:
        entry = {"path": p, "title": Path(p).name,
                 "time": time.strftime("%Y-%m-%d %H:%M"),
                 "status": "unread", "percent": 0, "collections": []}
    lib = d.setdefault("library", [])
    if _lib_find(d, p) is not None:
        return False
    # 用 entry 里已带的状态/进度/收藏夹
    lib.insert(0, dict(entry))
    return True


def remove_from_library(d, path):
    """把书从书库移除（只移书库，最近打开里仍在）。返回 True 表示真移除了。"""
    lib = d.setdefault("library", [])
    n = len(lib)
    k = _lib_key(path)
    p = str(path)
    d["library"] = [it for it in lib
                    if str(it.get("path", "")) != p
                    and _lib_key(it.get("path", "")) != k]
    return len(d["library"]) != n


def in_library(path):
    """这本书当前是否在书库里（兼容正/反斜杠路径写法）。"""
    return library_meta(path) is not None


def library_meta(path):
    """返回书库中某本书的元数据条目；不在书库返回 None。"""
    return _lib_find(load_library(), path)


def add_library_path(path, title=None):
    """网页端「加入到书库」：按路径把一本书加入书库并返回是否真的加入。

    保留最近打开里已有的状态/进度；只写 library.json，不动源文件。
    """
    d = load_library()
    p = str(path)
    hit = None
    for it in d.get("recent", []):
        if _lib_key(it.get("path", "")) == _lib_key(p):
            hit = it
            break
    entry = {"path": p, "title": title or (hit or {}).get("title") or Path(p).name,
             "time": time.strftime("%Y-%m-%d %H:%M"),
             "status": (hit or {}).get("status", "unread"),
             "percent": (hit or {}).get("percent", 0),
             "collections": list((hit or {}).get("collections", []))}
    ok = add_to_library(d, p, entry)
    if ok:
        save_library(d)
    return ok


def remove_library_path(path):
    """网页端「从书库中移除」：只移书库归属，保留最近打开与网页书签。"""
    d = load_library()
    ok = remove_from_library(d, path)
    if ok:
        save_library(d)
    return ok


def set_book_status(path, status):
    """标为已读 / 未读；status 传 "read" 或 "unread"。

    同时更新书库与最近打开里这本书的状态；书库没有这本书就只更新最近打开。
    """
    d = load_library()
    p = str(path)
    hit = False
    for it in d.get("library", []):
        if str(it.get("path", "")) == p:
            it["status"] = "read" if status == "read" else "unread"
            hit = True
            break
    for it in d["recent"]:
        if str(it.get("path", "")) == p:
            it["status"] = "read" if status == "read" else "unread"
            hit = True
            break
    if hit:
        save_library(d)
        return True
    return False


def set_book_percent(path, percent):
    """更新阅读进度百分比（0~100 整数），并联动状态：读到 100% 自动标为已读。

    同时更新书库与最近打开（书库没有这本书就只更新最近打开）。
    """
    d = load_library()
    p = str(path)
    pct = max(0, min(100, int(percent)))
    st = "read" if pct >= 100 else "unread"
    hit = False
    for it in d.get("library", []):
        if str(it.get("path", "")) == p:
            it["percent"] = pct
            if pct >= 100:
                it["status"] = "read"
            hit = True
            break
    for it in d["recent"]:
        if str(it.get("path", "")) == p:
            it["percent"] = pct
            if pct >= 100:
                it["status"] = "read"
            hit = True
            break
    if hit:
        save_library(d)
        return True
    # 不在任何列表里：记到最近打开（供「最近阅读」展示）
    d["recent"].append({"path": p, "title": Path(p).name,
                        "time": time.strftime("%Y-%m-%d %H:%M"),
                        "status": st, "percent": pct, "collections": []})
    save_library(d)
    return True


def add_book_collection(path, name):
    """把书加入一个收藏夹；收藏夹不存在则自动创建。

    同时更新书库与最近打开里这本书的收藏夹（书库没有就只更新最近打开）。
    """
    d = load_library()
    p = str(path)
    name = str(name or "").strip()
    if not name:
        return False
    if name not in d["collections"]:
        d["collections"].append(name)
    hit = False
    for it in d.get("library", []) + d["recent"]:
        if str(it.get("path", "")) == p:
            cols = list(it.get("collections", []))
            if name not in cols:
                cols.append(name)
                it["collections"] = cols
                hit = True
    if hit:
        save_library(d)
        return True
    d["recent"].append({"path": p, "title": Path(p).name,
                        "time": time.strftime("%Y-%m-%d %H:%M"),
                        "status": "unread", "percent": 0,
                        "collections": [name]})
    save_library(d)
    return True


def remove_book_collection(path, name):
    """把书移出一个收藏夹；收藏夹空了也不删（由用户显式删除）。

    同时作用于书库与最近打开里这本书（书库没有就只更新最近打开）。
    """
    d = load_library()
    p = str(path)
    hit = False
    for it in d.get("library", []) + d["recent"]:
        if str(it.get("path", "")) == p:
            it["collections"] = [c for c in it.get("collections", [])
                                 if c != name]
            hit = True
    if hit:
        save_library(d)
        return True
    return False


def list_collections():
    """返回全部自定义收藏夹名（含「全部」「已读」「未读」之外的）。"""
    return list(load_library().get("collections", []))


def add_collection(name):
    """新建一个收藏夹。"""
    d = load_library()
    name = str(name or "").strip()
    if not name:
        return False
    if name in d["collections"]:
        return False
    d["collections"].append(name)
    save_library(d)
    return True


def remove_collection(name):
    """删除一个收藏夹（只删收藏夹名，书本身仍在书库）。"""
    d = load_library()
    if name in d.get("collections", []):
        d["collections"] = [c for c in d["collections"] if c != name]
        for it in d.get("library", []) + d["recent"]:
            it["collections"] = [c for c in it.get("collections", [])
                                 if c != name]
        save_library(d)
        return True
    return False


def add_favorite(path, title=None):
    """旧「收藏夹」兼容：仍写入 favorites 扁平列表。"""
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
    """清空「最近打开的书」，返回清除了多少条（供播报数量使用）。

    只清最近打开，不动书库：书库里收藏的书仍然保留。
    """
    d = load_library()
    n = len(d.get("recent", []))
    d["recent"] = []
    save_library(d)
    return n


# ---------------- 书库条目查询 ----------------
def library_items():
    """把书库展平成条目列表，供 UI 展示。

    书库与最近打开是两个独立列表：这里只返回书库里的书。
    返回 [{"path", "title", "time", "status", "percent", "collections", "pos"}]
    其中 status 为 "read"/"unread"（未标记时按 percent>=95 判为已读）。
    """
    d = load_library()
    out = []
    for it in d.get("library", []):
        p = str(it.get("path", ""))
        percent = int(it.get("percent", 0) or 0)
        st = it.get("status", "unread")
        if st not in ("read", "unread"):
            st = "read" if percent >= 95 else "unread"
        out.append({
            "path": p,
            "title": it.get("title", "") or Path(p).name,
            "time": it.get("time", ""),
            "status": st,
            "percent": percent,
            "collections": list(it.get("collections", [])),
            "pos": 0,
        })
    return out


def recent_items():
    """把「最近打开」展平成条目列表，供 UI 展示。

    返回与 library_items 相同的结构；只读 recent，与书库无关。
    """
    d = load_library()
    out = []
    for it in d.get("recent", []):
        p = str(it.get("path", ""))
        percent = int(it.get("percent", 0) or 0)
        st = it.get("status", "unread")
        if st not in ("read", "unread"):
            st = "read" if percent >= 95 else "unread"
        out.append({
            "path": p,
            "title": it.get("title", "") or Path(p).name,
            "time": it.get("time", ""),
            "status": st,
            "percent": percent,
            "collections": list(it.get("collections", [])),
            "pos": 0,
        })
    return out


# ---------------- 书库 / 网页共用阅读进度 ----------------
# 电脑端书库里的书，与网页端从「书库 / 书签」入口打开的同一本书，共用一个
# 阅读进度。两端坐标系不同（电脑端是正文字符位置、网页端是块序号 bi），
# 因此统一存 0~1 的比例 progress，两端各按自己的正文总长度 / 总块数换算。
# 放在 library.json 的书库条目里：progress / progress_ts / progress_src，
# percent 同步更新（书库列表与读屏读到的「已阅读百分之多少」）。
# 只有书库里的书共享：网页端「浏览电脑磁盘」直接打开的书不写这些字段，
# 它的进度仍按原来方式单独保存在网页书签里，两端互不影响。
def get_shared_progress(path):
    """返回 (ratio, ts, src)；书库里没有这本书或没记过共享进度返回 (None, 0, '')。"""
    it = _lib_find(load_library(), path)
    if it is not None:
        ts = float(it.get("progress_ts") or 0)
        if ts <= 0:
            return None, 0, ""
        try:
            r = max(0.0, min(1.0, float(it.get("progress", 0) or 0)))
        except Exception:
            r = 0.0
        return r, ts, str(it.get("progress_src") or "")
    return None, 0, ""


def set_shared_progress(path, ratio, src="web", web_bi=None, web_total=None,
                        session_ts=0):
    """写入共用阅读进度；只作用于书库里的书，不在书库返回 False。

    比例 progress 是两端的共享坐标；另外记一份网页端块序号 web_bi / 当时
    总块数 web_total，让网页端在会话刚启动、总块数还没产出时也能立刻直达。
    电脑端写入时若已有 web_total，则按新比例同步 web_bi，保证两端一致。
    progress_session_ts 记最后写入者的会话启动时间：离开旧阅读页时迟到的
    位置上报不能把新页面（或电脑端）已写好的共用进度改回去。
    """
    d = load_library()
    p = str(path)
    try:
        r = max(0.0, min(1.0, float(ratio)))
    except Exception:
        return False
    it = _lib_find(d, path)
    if it is not None:
        wt = it.get("web_total")
        if web_bi is not None and web_total:
            it["web_bi"] = max(0, int(web_bi))
            it["web_total"] = max(1, int(web_total))
        elif src == "pc" and wt:
            try:
                it["web_bi"] = max(0, int(round(r * int(wt))))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_data.py:815")
        it["progress"] = round(r, 6)
        it["progress_ts"] = time.time()
        it["progress_session_ts"] = float(session_ts or time.time())
        it["progress_src"] = str(src or "")
        it["percent"] = max(0, min(100, int(round(r * 100))))
        if it["percent"] >= 100:
            it["status"] = "read"
        save_library(d)
        return True
    return False


def shared_progress_newer_than_positions(path, ts):
    """网页端刚写过的共享进度是否比本机 positions.json 更新。

    电脑端自己读过并保存过位置后，仍以本机位置为准；只有网页端从书库 /
    书签入口读过的进度更新时，电脑端才按共享比例接着读。
    """
    try:
        mt = (DATA_DIR / "positions.json").stat().st_mtime
    except Exception:
        mt = 0
    return float(ts or 0) > float(mt)


# ---------------- 阅读位置 ----------------
def save_position(path, pos):
    d = load_json(DATA_DIR / "positions.json", {})
    d[str(path)] = int(pos)
    return save_json(DATA_DIR / "positions.json", d)


def get_position(path):
    d = load_json(DATA_DIR / "positions.json", {})
    return int(d.get(str(path), 0))


# ---------------- 朗读位置 ----------------
# 阅读位置记的是「光标停在第几个字」，那是给眼睛看的；朗读位置记的是
# 「内置语音库念到第几个字」，两者经常不同（朗读时人可能没动光标，或者
# 用读屏听、光标在别处）。所以单独存一份，退出时写入、下次朗读接着念。
#   结构：{ 书籍路径: {"off": 已念字数, "len": 当时正文长度, "time": 时间戳} }
def save_speech_pos(path, off, total):
    d = load_json(DATA_DIR / "speech_positions.json", {})
    d[str(path)] = {"off": int(off), "len": int(total), "time": time.time()}
    return save_json(DATA_DIR / "speech_positions.json", d)


def get_speech_pos(path):
    """返回 (已念字数, 当时正文长度)；没有记录返回 (0, 0)。

    正文长度对不上（换了版本、重新识别过）就只按比例用——位置差太远
    宁可从头念，也不能把用户丢到书中间一个不相干的地方。
    """
    d = load_json(DATA_DIR / "speech_positions.json", {})
    it = d.get(str(path))
    if not isinstance(it, dict):
        return 0, 0
    try:
        return int(it.get("off") or 0), int(it.get("len") or 0)
    except Exception:
        return 0, 0


def clear_speech_pos(path):
    d = load_json(DATA_DIR / "speech_positions.json", {})
    if str(path) in d:
        d.pop(str(path), None)
        return save_json(DATA_DIR / "speech_positions.json", d)
    return True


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
    """缓存键：把路径规范化后再算哈希，网页端与电脑端共用同一份缓存。

    网页端从浏览页拿到的路径是正斜杠（G:/…），电脑端是反斜杠（G:\\…）。
    以前按传入字符串原样拼键，同一本书会长出两个目录、两端互不复用；
    现统一成规范路径（反斜杠、小写、绝对路径）再算，电脑端历史键不变，
    网页端也能直接命中电脑端已有的缓存。
    """
    st = os.stat(path)
    norm = os.path.normcase(os.path.normpath(os.path.abspath(str(path))))
    raw = "%s|%d|%d" % (norm, int(st.st_size), int(st.st_mtime))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _ocr_cache_legacy_keys(path):
    """旧算法（按原始路径字符串）可能产生的键，仅用于迁移历史缓存目录。"""
    st = os.stat(path)
    s = str(path)
    forms = {s.lower(), s.replace("\\", "/").lower(),
             s.replace("/", "\\").lower()}
    out = []
    for v in forms:
        raw = "%s|%d|%d" % (v, int(st.st_size), int(st.st_mtime))
        k = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
        if k not in out:
            out.append(k)
    return out


def ocr_cache_dir(path):
    """同一本书在网页端与电脑端共用一个缓存目录。

    目录名用规范化路径的哈希。若只有按旧算法保存的历史目录（例如网页端
    以前用正斜杠路径建的），顺手把整个目录改名到统一键——同一磁盘内的
    rename，页文件与编辑覆盖全部保留；改名失败（另一进程正占用）就继续
    用旧目录，不影响读取与续读。
    """
    d = OCR_CACHE_DIR / _ocr_cache_key(path)
    if d.exists():
        return d
    for old in _ocr_cache_legacy_keys(path):
        od = OCR_CACHE_DIR / old
        if od != d and od.is_dir():
            try:
                od.rename(d)
                return d
            except Exception:
                return od if od.exists() else d
    return d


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
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:980")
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


# ---------------- OCR 编辑覆盖 ----------------
# 用户编辑识别文字后，把编辑结果作为「覆盖」单独保存，与识别缓存分离：
#   识别缓存 = 引擎识别出来的原文（可能错字）
#   编辑覆盖 = 用户改好的文字（优先显示）
# 这样清空识别缓存不会弄丢用户的编辑成果；用户也能随时用「还原识别结果」
# 丢弃覆盖回到引擎原文。覆盖文件为 ocr_cache/<key>/edit.json：
#   {"pages": {"0": "第0页编辑后文本", "1": "..."}, "updated": "..."}
def ocr_edit_path(path):
    return ocr_cache_dir(path) / "edit.json"


def ocr_edit_load(path):
    """读编辑覆盖；没有则返回空 dict（{"pages": {}}）。"""
    try:
        with open(ocr_edit_path(path), "r", encoding="utf-8") as f:
            v = json.load(f)
        if isinstance(v.get("pages"), dict):
            return v
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:1019")
    return {"pages": {}}


def ocr_edit_has(path):
    """这本书是否已有编辑覆盖。"""
    return bool(ocr_edit_load(path).get("pages"))


def ocr_edit_get_page(path, i):
    """取某页编辑后的文本；无则返回 None。"""
    return ocr_edit_load(path).get("pages", {}).get(str(int(i)))


def ocr_edit_set_pages(path, pages):
    """整本覆盖：pages 为 {页码: 文本}。返回是否成功。"""
    d = ocr_edit_load(path)
    d["pages"] = dict(pages)
    d["updated"] = time.strftime("%Y-%m-%d %H:%M")
    return _write_json_atomic(ocr_edit_path(path), d)


def ocr_edit_clear(path):
    """丢弃编辑覆盖（回到识别原文）。返回是否成功。"""
    try:
        p = ocr_edit_path(path)
        if p.exists():
            p.unlink()
        return True
    except Exception:
        return False


def ocr_cache_save_index(d, path, pages, repair, done, mode, chars, images):
    """每识别完一页就调用：中途退出（关窗口 / Ctrl+Q）也能保留进度。"""
    # 网页阅读（转换工坊进程）与电脑端阅读器共用同一份识别缓存。两边同时打开
    # 同一本书时，后写盘的进度可能比先写盘的少；同一本书（pages/repair 一致）
    # 只前进不后退：旧索引的边界更大且对应页文件都在，就沿用它，避免把进度写退。
    try:
        old = json.loads((d / "index.json").read_text(encoding="utf-8"))
        if (int(old.get("pages", -1)) == int(pages)
                and bool(old.get("repair")) == bool(repair)):
            old_done = int(old.get("done", 0) or 0)
            if old_done > int(done or 0):
                have = all((d / ("page_%d.json" % j)).exists()
                           for j in range(int(done or 0), old_done))
                if have:
                    done = old_done
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:1068")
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
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:1109")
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

    顺序很关键：先找阅读器自己的安装目录。历史版本只认「墨香电子书转换工坊」
    目录，那里面带的是转换工坊打包时附带的**旧版**阅读器脚本，结果右键
    「打开方式」会用旧版打开电子书（甚至打不开新格式）。
    """
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    cands = [local / APP_NAME, local / "墨香电子书转换工坊"]
    here = Path(__file__).resolve().parent.parent
    if str(here).lower().startswith(str(local).lower()):
        cands.insert(0, here)
    for base in cands:
        py = base / "Python313" / "pythonw.exe"
        # 3.0 起阅读与转换合并为一个程序，关联一律指向合并版入口；
        # 只有旧版单独安装的目录才回退到单阅读器脚本。
        sc = base / "src" / "moxiang_app.py"
        if not sc.exists():
            sc = base / "src" / "moxiang_reader.py"
        if py.exists() and sc.exists():
            return py, sc
    return None, None


def _wscript_path():
    """系统自带的 wscript.exe（启动器宿主，任何 Windows 版本都有）。"""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return str(Path(root) / "System32" / "wscript.exe")


def _assoc_launcher_exe():
    """返回中文启动器 (电子书阅读器.exe, moxiang_boot.py)，找不到返回 (None, None)。

    启动器是 Python313\\pythonw.exe 的改名副本（版本信息与图标为中文），由它
    引导 moxiang_boot.py 再拉起真正的 pythonw.exe，运行环境与旧版一致。
    """
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    cands = [local / APP_NAME, local / "墨香电子书转换工坊"]
    here = Path(__file__).resolve().parent.parent
    if str(here).lower().startswith(str(local).lower()):
        cands.insert(0, here)
    for base in cands:
        exe = base / "Python313" / EXE_NAME
        boot = base / "src" / "moxiang_boot.py"
        if exe.exists() and boot.exists():
            return exe, boot
    return None, None


def _launcher_command():
    """构造「打开方式」实际执行的命令行（含 "%1" 占位符）。

    优先经 moxiang_suite_launcher.vbs 启动合并版：它会在 Windows 7/8/8.1 等
    不支持的系统上先给出中文提示再退出，而不是让 pythonw 弹「缺少 DLL」的
    系统错误；同时保证右键打开文件也能一次带起阅读与转换两个界面。
    兼容旧版单独安装时回退 moxiang_launcher.vbs。
    """
    exe, boot = _assoc_launcher_exe()
    if exe:
        # 2026-12-23 用户反馈：经 wscript.exe 调用时资源管理器「打开方式」显示
        # 「Microsoft ® Windows Based Script Host」。改为命令行可执行文件就是
        # 中文名的 电子书阅读器.exe，显示名即中文。
        return '"%s" "%s" "%%1"' % (exe, boot)
    py, sc = _install_launcher()
    if py:
        vbs = sc.parent / "moxiang_suite_launcher.vbs"
        if vbs.exists() and (sc.parent / "moxiang_app.py").exists():
            return '"%s" "%s" "%%1"' % (_wscript_path(), vbs)
        vbs = sc.parent / "moxiang_launcher.vbs"
        if vbs.exists():
            return '"%s" "%s" "%%1"' % (_wscript_path(), vbs)
        return '"%s" "%s" "%%1"' % (py, sc)
    dev_vbs = SCRIPT_PATH.parent / "moxiang_suite_launcher.vbs"
    if dev_vbs.exists() and (SCRIPT_PATH.parent / "moxiang_app.py").exists():
        return '"%s" "%s" "%%1"' % (_wscript_path(), dev_vbs)
    dev_vbs = SCRIPT_PATH.parent / "moxiang_launcher.vbs"
    if dev_vbs.exists():
        return '"%s" "%s" "%%1"' % (_wscript_path(), dev_vbs)
    exe = Path(sys.executable).resolve()
    pw = exe.parent / "pythonw.exe"
    if pw.exists():
        exe = pw
    # 开发目录下若有同层 Python313，也优先用它（稳定、不依赖临时解释器）
    dev = SCRIPT_PATH.parent.parent / "Python313" / "pythonw.exe"
    if dev.exists():
        exe = dev
    return '"%s" "%s" "%%1"' % (exe, SCRIPT_PATH)


# 旧版注册留下的「英文」痕迹：
#   · 旧 ProgID EbookReader.Document（右键动词/图标指向旧脚本或开发目录）；
#   · 「打开方式」列表里的 pythonw.exe / wscript.exe（资源管理器记下的解释器名，
#     显示成英文，用户根本认不出这是本程序）。
LEGACY_PROGIDS = ("EbookReader.Document",)
LEGACY_OPENWITH = ("pythonw.exe", "python.exe", "wscript.exe", "pythonw", "python")


def _clean_openwith_list(ext):
    """从某扩展名的「打开方式」历史列表里删掉英文解释器项，并修正 MRUList。

    两处布局不同：
      · HKCU\\Software\\Classes\\.ext\\OpenWithList：值名就是 exe 文件名；
      · ...\\Explorer\\FileExts\\.ext\\OpenWithList：值名是字母（a/b/c），
        数据才是 exe 文件名，MRUList 记录字母顺序。
    """
    import winreg
    for base in (r"Software\Classes\%s\OpenWithList" % ext,
                 r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\%s\OpenWithList" % ext):
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0,
                               winreg.KEY_READ | winreg.KEY_SET_VALUE)
        except OSError:
            continue
        try:
            removed = False
            for val in LEGACY_OPENWITH:          # 布局 1：值名即 exe 名
                try:
                    winreg.DeleteValue(k, val)
                    removed = True
                except OSError:
                    pass
            mru = None
            dead = []                            # 布局 2：数据是 exe 名的字母项
            i = 0
            while True:
                try:
                    n, d, _t = winreg.EnumValue(k, i)
                    i += 1
                except OSError:
                    break
                if n == "MRUList":
                    mru = str(d)
                elif str(d).strip().lower() in LEGACY_OPENWITH:
                    dead.append(n)
            for n in dead:
                try:
                    winreg.DeleteValue(k, n)
                    removed = True
                except OSError:
                    pass
            if not removed:
                continue
            if mru is None:
                try:
                    mru = str(winreg.QueryValueEx(k, "MRUList")[0])
                except OSError:
                    mru = ""
            keep = ""
            for ch in mru:
                try:
                    winreg.QueryValueEx(k, ch)
                    keep += ch
                except OSError:
                    pass
            if keep:
                winreg.SetValueEx(k, "MRUList", 0, winreg.REG_SZ, keep)
            else:
                try:
                    winreg.DeleteValue(k, "MRUList")
                except OSError:
                    pass
        finally:
            winreg.CloseKey(k)


def _clean_stale_userchoice(ext):
    """清掉指向旧 ProgID 的默认打开方式记录（Win11 24H2 的 UserChoiceLatest
    多为嵌套子键 \\ProgId；旧版 UserChoice 为值 ProgId）。

    旧 ProgID 删除后这些记录仍会残留，资源管理器右键 / 打开方式可能显示失效
    的旧项或英文 ProgID，所以一并清掉；指向其他程序的记录一律不动。
    """
    import winreg
    base = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\%s" % ext
    for sub in ("UserChoiceLatest", "UserChoice"):
        kp = base + "\\" + sub
        prog = ""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, kp) as k:
                try:
                    prog = str(winreg.QueryValueEx(k, "ProgId")[0])
                except OSError:
                    prog = ""
        except OSError:
            continue
        if not prog:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, kp + r"\ProgId") as k:
                    for nm in ("ProgId", ""):
                        try:
                            prog = str(winreg.QueryValueEx(k, nm)[0])
                            break
                        except OSError:
                            pass
            except OSError:
                pass
        if prog and (prog in LEGACY_PROGIDS or prog.lower().startswith("ebookreader")):
            _delete_key_tree(winreg.HKEY_CURRENT_USER, kp)


def _clean_legacy_assoc():
    """清理旧版留下的英文 / 失效关联项，保证「打开方式」里只有中文名称。"""
    import winreg
    for ext in ASSOC_EXTS:
        _clean_openwith_list(ext)
        _clean_stale_userchoice(ext)
        for base in (r"Software\Classes\%s\OpenWithProgids" % ext,
                     r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\%s\OpenWithProgids" % ext):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0,
                                    winreg.KEY_SET_VALUE) as k:
                    for prog in LEGACY_PROGIDS:
                        if prog != PROGID:
                            try:
                                winreg.DeleteValue(k, prog)
                            except OSError:
                                pass
            except OSError:
                pass
    for prog in LEGACY_PROGIDS:
        if prog != PROGID:
            _delete_key_tree(winreg.HKEY_CURRENT_USER, r"Software\Classes\%s" % prog)


def _clean_legacy_reg():
    """清掉旧版以「电子书阅读器」中文名写入的应用能力登记与默认应用条目。

    3.6.14 起显示名统一为「墨香电子书」；旧键不删的话，「默认应用」里会同时
    出现新旧两个应用，旧项还会指向已无对应显示的登记。只动本程序写过的名字。
    """
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\RegisteredApplications", 0,
                            winreg.KEY_SET_VALUE) as k:
            for old in LEGACY_REG_NAMES:
                if old != REG_NAME:
                    try:
                        winreg.DeleteValue(k, old)
                    except OSError:
                        pass
    except OSError:
        pass
    for old in LEGACY_REG_NAMES:
        if old != REG_NAME:
            _delete_key_tree(winreg.HKEY_CURRENT_USER, r"Software\%s" % old)


def _register_capabilities():
    """按 Windows 标准登记「应用能力」：设置 → 默认应用、打开方式列表
    都按 ApplicationName 显示中文应用名，而不是英文 ProgID。"""
    import winreg
    root = r"Software\%s\Capabilities" % REG_NAME
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, root) as k:
        winreg.SetValueEx(k, "ApplicationName", 0, winreg.REG_SZ, REG_NAME)
        winreg.SetValueEx(k, "ApplicationDescription", 0, winreg.REG_SZ,
                          "阅读与批量转换合并版：打开电子书与图片、扫描识别、格式转换")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, root + r"\FileAssociations") as k:
        for ext in ASSOC_EXTS:
            winreg.SetValueEx(k, ext, 0, winreg.REG_SZ, PROGID)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\RegisteredApplications") as k:
        winreg.SetValueEx(k, REG_NAME, 0, winreg.REG_SZ,
                          r"Software\%s\Capabilities" % REG_NAME)


def _unregister_capabilities():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\RegisteredApplications",
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, REG_NAME)
    except OSError as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:1372")
    _delete_key_tree(winreg.HKEY_CURRENT_USER, r"Software\%s" % REG_NAME)
    _clean_legacy_reg()


def _assoc_icon():
    """关联图标：优先取已安装目录里的图标（开发目录运行时也不写开发路径）。"""
    _py, sc = _install_launcher()
    if sc is not None:
        ic = Path(sc).parent / "ebook_reader.ico"
        if ic.exists():
            return str(ic)
    return str(ICON_PATH) if ICON_PATH.exists() else ""


def register_assoc():
    """HKCU 注册为本机「打开方式」候选 + ProgID（不修改默认程序）。

    返回 (是否成功, 说明文字)。
    """
    try:
        import winreg
        cmd = _launcher_command()
        icon = _assoc_icon()
        # 先清掉旧版的英文解释器项与旧 ProgID，再写中文登记
        _clean_legacy_assoc()

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\Applications\%s\shell\open\command" % EXE_NAME) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, cmd)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\Applications\%s" % EXE_NAME) as k:
            # 中文友好名：资源管理器「打开方式」列表显示「墨香电子书」，
            # 而不是英文/ProgID，方便不认识的用户辨认。
            winreg.SetValueEx(k, "FriendlyAppName", 0, winreg.REG_SZ, REG_NAME)
            winreg.SetValueEx(k, "ApplicationName", 0, winreg.REG_SZ, REG_NAME)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\Applications\%s\SupportedTypes" % EXE_NAME) as k:
            for ext in ASSOC_EXTS:
                winreg.SetValueEx(k, ext, 0, winreg.REG_SZ, "")

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, "%s文档" % REG_NAME)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s\shell\open\command" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, cmd)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s\shell\open" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, "通过%s打开" % REG_NAME)
        # 安装包写入的「转换」动词若存在，中文标签同步改为新名称
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Classes\%s\shell\convert" % PROGID,
                                0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "通过%s转换" % REG_NAME)
        except OSError:
            pass
        if icon:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                                  r"Software\Classes\%s\DefaultIcon" % PROGID) as k:
                winreg.SetValue(k, "", winreg.REG_SZ, '"%s",0' % icon)

        for ext in ASSOC_EXTS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                                  r"Software\Classes\%s\OpenWithProgids" % ext) as k:
                winreg.SetValueEx(k, PROGID, 0, winreg.REG_SZ, "")
        # Windows 标准应用能力登记（中文应用名）
        _register_capabilities()
        # 清掉旧版「电子书阅读器」中文登记，避免默认应用里留下失效旧项
        _clean_legacy_reg()
        # 通知 Shell 关联表已变化
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_data.py:1437")
        return True, "已注册 %d 种格式到「打开方式」。右键电子书 → 打开方式 → %s。" % (len(ASSOC_EXTS), REG_NAME)
    except Exception as e:
        return False, "注册失败：%s" % e


def set_default_assoc():
    """把本阅读器设为这些格式的默认打开程序。

    用 IApplicationAssociationRegistration（Win7+）的 SetAppAsDefaultUser。
    该接口由系统处理哈希，比直接写 UserChoice 可靠。
    返回 (是否成功, 说明文字)。
    """
    try:
        ok, msg = register_assoc()
        if not ok:
            return False, msg
    except Exception as e:
        return False, "设为默认失败：%s" % e
    try:
        import ctypes
        from ctypes import wintypes
        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32
        # CLSID_ApplicationAssociationRegistration
        # {591209C7-767B-42B2-9FBA-44EE4615F2C7}
        clsid = (ctypes.c_ubyte * 16)(
            0xC7, 0x09, 0x12, 0x59, 0x7B, 0x76, 0xB2, 0x42,
            0x9F, 0xBA, 0x44, 0xEE, 0x46, 0x15, 0xF2, 0xC7)
        # IID_ApplicationAssociationRegistration 最后一节 9C8
        iid = (ctypes.c_ubyte * 16)(
            0xC8, 0x09, 0x12, 0x59, 0x7B, 0x76, 0xB2, 0x42,
            0x9F, 0xBA, 0x44, 0xEE, 0x46, 0x15, 0xF2, 0xC7)
        p_iface = wintypes.LPVOID()
        ole32.CoInitialize(None)
        hr = ole32.CoCreateInstance(clsid, None, 0x1, iid,
                                    ctypes.byref(p_iface))
        if not p_iface.value:
            ole32.CoUninitialize()
            return False, "设为默认失败：无法创建系统关联接口。"
        # vtable：QueryInterface/AddRef/Release 后第 3 个方法即
        # SetAppAsDefaultUser(pszAppId, pszSet, pszProgress)
        vtbl = ctypes.cast(p_iface.value,
                           ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        SetAppAsDefaultUser = ctypes.WINFUNCTYPE(
            ctypes.HRESULT, ctypes.c_void_p, ctypes.c_wchar_p,
            ctypes.c_wchar_p, ctypes.c_wchar_p)(vtbl[3])
        hr2 = SetAppAsDefaultUser(p_iface.value, PROGID, "Open With", None)
        ctypes.windll.ole32.CoUninitialize()
        shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        if hr2 == 0:
            return True, "已把「%s」设为这些格式的默认打开程序。" % REG_NAME
        return False, "设为默认失败（系统返回码 %d），可手动在「打开方式」里选择。" % hr2
    except Exception as e:
        return False, "设为默认失败：%s" % e


def _assoc_display_current():
    """注册表里的中文显示名是否已是当前 REG_NAME（用来跳过重复写入）。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\%s" % PROGID) as k:
            if str(winreg.QueryValueEx(k, "")[0]) != "%s文档" % REG_NAME:
                return False
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\RegisteredApplications") as k:
            if str(winreg.QueryValueEx(k, REG_NAME)[0]) != r"Software\%s\Capabilities" % REG_NAME:
                return False
            for old in LEGACY_REG_NAMES:
                if old == REG_NAME:
                    continue
                try:
                    winreg.QueryValueEx(k, old)
                    return False
                except OSError:
                    pass
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\Applications\%s" % EXE_NAME) as k:
            if str(winreg.QueryValueEx(k, "FriendlyAppName")[0]) != REG_NAME:
                return False
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\SystemFileAssociations\.epub\shell\MoxiangReader.Open") as k:
            if str(winreg.QueryValueEx(k, "")[0]) != "通过%s打开" % REG_NAME:
                return False
    except OSError:
        return False
    for old in LEGACY_REG_NAMES:
        if old == REG_NAME:
            continue
        try:
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\%s" % old).Close()
            return False
        except OSError:
            pass
    return True


def sync_assoc_display():
    """已注册文件关联时，把注册表里的中文显示名刷新为 REG_NAME。

    补丁更新只替换源码、不运行安装包，旧版写下的「电子书阅读器」显示名不会
    自己变化。程序启动时在后台轻量刷新一次；已一致则立即返回，不重复写。
    未注册过关联（assoc_status 为假）时什么都不做。
    """
    try:
        if not assoc_status():
            return False
        if _assoc_display_current():
            return True
        import winreg
        _register_capabilities()
        _clean_legacy_reg()
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, "%s文档" % REG_NAME)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\%s\shell\open" % PROGID) as k:
            winreg.SetValue(k, "", winreg.REG_SZ, "通过%s打开" % REG_NAME)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Classes\%s\shell\convert" % PROGID,
                                0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "通过%s转换" % REG_NAME)
        except OSError:
            pass
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\Applications\%s" % EXE_NAME) as k:
            winreg.SetValueEx(k, "FriendlyAppName", 0, winreg.REG_SZ, REG_NAME)
            winreg.SetValueEx(k, "ApplicationName", 0, winreg.REG_SZ, REG_NAME)
        for ext in _SFA_EXTS:
            for verb, tail in (("MoxiangReader.Open", "打开"),
                               ("MoxiangReader.Convert", "转换")):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                        r"Software\Classes\SystemFileAssociations\%s\shell\%s"
                                        % (ext, verb), 0, winreg.KEY_SET_VALUE) as k:
                        winreg.SetValueEx(k, "", 0, winreg.REG_SZ,
                                          "通过%s%s" % (REG_NAME, tail))
                except OSError:
                    pass
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_data.py:sync_assoc_display")
        return True
    except Exception as e:
        _diag.swallow(e, "moxiang_reader_data.py:sync_assoc_display")
        return False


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
        _clean_legacy_assoc()
        _unregister_capabilities()
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_data.py:1518")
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
    except OSError as _e:
        _diag.swallow(_e, "moxiang_reader_data.py:1539")


# ---------------- 资源管理器右键菜单样式 ----------------
# Windows 11 的新式右键菜单只显示系统认可的新式菜单项，第三方软件（WinRAR、
# 7-Zip 也一样）注册的传统动词全部收进「显示更多选项」，右键后还要多按一次
# 才能看到。把下面两个 CLSID 指到空组件，资源管理器加载失败就会回退到
# Windows 10 那种完整菜单，第三方动词直接可见。只写 HKCU，随时可撤销。
CLASSIC_MENU_CLSIDS = (
    r"Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}",
    r"Software\Classes\CLSID\{51668040-5e31-4023-bbe3-149163bd80f1}",
)


def classic_menu_enabled():
    """当前是否处于「经典（完整）右键菜单」状态。"""
    import winreg
    for path in CLASSIC_MENU_CLSIDS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                path + r"\InprocServer32") as k:
                if winreg.QueryValueEx(k, "")[0] == "":
                    return True
        except OSError:
            continue
    return False


def set_classic_menu(on):
    """开启/关闭经典右键菜单。返回 (是否成功, 说明文字)。"""
    try:
        import winreg
        import ctypes
        for path in CLASSIC_MENU_CLSIDS:
            if on:
                with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                        path + r"\InprocServer32", 0,
                                        winreg.KEY_WRITE) as k:
                    winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "")
            else:
                _delete_key_tree(winreg.HKEY_CURRENT_USER, path)
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_data.py:1583")
        return True, ("已开启：右键菜单将直接显示全部项目。" if on
                      else "已关闭：恢复 Windows 11 新式右键菜单。")
    except Exception as e:
        return False, "设置失败：%s" % e


def restart_explorer():
    """重启资源管理器让菜单样式生效。返回 (是否成功, 说明)。"""
    import subprocess
    try:
        subprocess.run(["taskkill", "/f", "/im", "explorer.exe"],
                       capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(1.2)
        subprocess.Popen(["explorer.exe"],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for _ in range(40):
            time.sleep(0.25)
            out = subprocess.run(
                ["tasklist", "/fi", "imagename eq explorer.exe"],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            if out and b"explorer.exe" in out.lower():
                return True, "资源管理器已重启。"
        return False, "资源管理器没有自动重启，请按 Ctrl+Shift+Esc 打开任务管理器，运行新任务 explorer.exe。"
    except Exception as e:
        return False, "重启资源管理器失败：%s" % e


def assoc_status():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\%s\shell\open\command" % PROGID) as k:
            winreg.QueryValue(k, "")
        return True
    except Exception:
        return False


# ---------------- 学习笔记 / 摘录 ----------------
# 全部纯本地 JSON，结构与书签一致地按「书籍路径」关联；每条记录带选区
# 起止位置，点击列表即可跳回原文。读屏只接触原生列表项文字，不接触任何
# 自绘标注，所以新增笔记功能不影响原有朗读与键盘操作。
NOTES_FILE = DATA_DIR / "notes.json"
STATS_FILE = DATA_DIR / "reading_stats.json"


def _new_note_id():
    import uuid
    return uuid.uuid4().hex[:16]


def load_notes():
    d = load_json(NOTES_FILE, {})
    if not isinstance(d.get("notes"), list):
        d["notes"] = []
    return d


def save_notes(d):
    return save_json(NOTES_FILE, d)


def add_note(path, pos, end, quote, text, kind="note"):
    """新增一条笔记或摘录，返回 (条目, 本书当前条数)。"""
    d = load_notes()
    it = {
        "id": _new_note_id(),
        "path": str(path),
        "title": Path(str(path)).name,
        "pos": int(pos),
        "end": int(end),
        "quote": str(quote or "")[:4000],
        "text": str(text or "")[:8000],
        "kind": kind if kind in ("note", "excerpt") else "note",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    d["notes"].insert(0, it)
    save_notes(d)
    return it, len([x for x in d["notes"] if x.get("path") == str(path)])


def update_note(note_id, text):
    d = load_notes()
    for it in d["notes"]:
        if str(it.get("id", "")) == str(note_id):
            it["text"] = str(text or "")[:8000]
            it["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_notes(d)
            return True
    return False


def remove_notes(ids):
    d = load_notes()
    s = {str(i) for i in ids}
    before = len(d["notes"])
    d["notes"] = [x for x in d["notes"]
                  if str(x.get("id", "")) not in s]
    save_notes(d)
    return before - len(d["notes"])


def notes_for(path=None):
    items = load_notes()["notes"]
    if path:
        items = [x for x in items if x.get("path") == str(path)]
    return items


# ---------------- 阅读统计 ----------------
def load_stats():
    d = load_json(STATS_FILE, {})
    if not isinstance(d.get("books"), dict):
        d["books"] = {}
    return d


def add_read_time(path, seconds):
    """累计阅读秒数（按天），返回本书累计秒数。"""
    seconds = int(seconds)
    if seconds <= 0 or not path:
        return 0
    d = load_stats()
    key = str(path)
    b = d["books"].setdefault(
        key, {"seconds": 0, "days": {}, "title": Path(key).name})
    b["seconds"] = int(b.get("seconds", 0)) + seconds
    day = time.strftime("%Y-%m-%d")
    days = b.setdefault("days", {})
    days[day] = int(days.get(day, 0)) + seconds
    if len(days) > 400:          # 只保留最近 400 天，避免文件无限增长
        for k in sorted(days)[:-400]:
            days.pop(k, None)
    save_json(STATS_FILE, d)
    return b["seconds"]


def reading_summary(path=None):
    """返回 (本书秒数, 今日秒数, 累计秒数, 笔记数, 摘录数, 有记录书数)。"""
    day = time.strftime("%Y-%m-%d")
    books = load_stats().get("books", {})
    total = sum(int(v.get("seconds", 0)) for v in books.values())
    today = sum(int(v.get("days", {}).get(day, 0)) for v in books.values())
    cur = int(books.get(str(path), {}).get("seconds", 0)) if path else 0
    ns = notes_for(path)
    nn = len([x for x in ns if x.get("kind") == "note"])
    ne = len([x for x in ns if x.get("kind") == "excerpt"])
    return cur, today, total, nn, ne, len(books)
