# -*- coding: utf-8 -*-
"""绿色便携版：从当前已安装版本（或指定的程序目录）一键生成便携版。

设计目标（用户 2026-12-23 要求）：
  · 不单独维护一个便携版分支：每次运行直接从「当前最新版本 / 指定版本」
    的程序目录复制生成，更新正式版后重新创建即可得到最新便携版；
  · 生成的文件夹可以整体拷走、压缩发给别人：里面带「便携版.flag」，
    程序启动后把书库、设置、书签、配对码、网页阅读数据全部写进同目录的
    「便携数据」文件夹，不在别人电脑的 %APPDATA% 留痕，也不需要安装；
  · 启动器、Python 运行库、词库、模型全部随目录带走，目标机器无需任何依赖。

对外接口：
    is_portable(root)         当前/指定目录是否是便携版
    read_marker(root)         读取便携版标识（版本、创建时间）
    default_dest_parent()     默认输出位置（桌面）
    folder_name(version)      便携版文件夹名
    build_portable(...)       创建便携版（可选同时打 ZIP）
"""
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

MARK_NAME = "便携版.flag"
DATA_NAME = "便携数据"
EXCLUDE_DIRS = {DATA_NAME, "__pycache__", ".git", "ocr_cache"}
EXCLUDE_FILES = {"unins000.exe", "unins000.dat"}
EXCLUDE_SUFFIXES = (".log", ".bak", ".tmp", ".pdb")


def app_root():
    """当前运行实例的程序根目录（src 的上一级）。"""
    return Path(__file__).resolve().parent.parent


def marker_path(root=None):
    return (Path(root) if root else app_root()) / MARK_NAME


def is_portable(root=None):
    try:
        return marker_path(root).is_file()
    except Exception:
        return False


def read_marker(root=None):
    try:
        return json.loads(marker_path(root).read_text(encoding="utf-8"))
    except Exception:
        return {}


def portable_data_dir(root=None):
    return (Path(root) if root else app_root()) / DATA_NAME


def _src_version(root):
    p = Path(root) / "src" / "moxiang_core.py"
    try:
        s = p.read_text(encoding="utf-8-sig")
        m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', s, re.M)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def _app_name(root):
    p = Path(root) / "src" / "moxiang_reader_data.py"
    try:
        s = p.read_text(encoding="utf-8-sig")
        m = re.search(r'^APP_NAME\s*=\s*"([^"]+)"', s, re.M)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "电子书阅读器"


def default_dest_parent():
    d = Path(os.path.expanduser("~")) / "Desktop"
    return d if d.is_dir() else Path.home()


def folder_name(version, app_name="电子书阅读器"):
    return "%s_便携版_v%s" % (app_name, version)


def _skip_file(name):
    low = name.lower()
    if name in EXCLUDE_FILES:
        return True
    # 覆盖安装后 Inno Setup 可能留下 unins001.exe / unins001.dat 等多份卸载器，
    # 便携版一律不带（卸载器只属于安装版，且体积大）。
    if low.startswith("unins") and low.endswith((".exe", ".dat")):
        return True
    if name.startswith("_patch_backup_"):
        return True
    return low.endswith(EXCLUDE_SUFFIXES)


def _walk_files(root):
    """按稳定顺序列出要复制的文件（相对路径），并估算总字节数。"""
    root = Path(root)
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in EXCLUDE_DIRS)
        rel_dir = os.path.relpath(dp, root)
        for f in sorted(fn):
            if _skip_file(f):
                continue
            full = os.path.join(dp, f)
            try:
                sz = os.path.getsize(full)
            except OSError:
                continue
            rel = f if rel_dir == "." else os.path.join(rel_dir, f)
            out.append((rel, sz))
    return out


def usage_text(app_name, version):
    return (
        "%s 绿色便携版 v%s 使用说明\n"
        "============================================\n\n"
        "1. 免安装：把整个文件夹拷到任意位置（U 盘、桌面、别的电脑）都能直接运行。\n"
        "2. 启动：双击文件夹里的「启动.bat」（或 src 下的启动器）。\n"
        "3. 数据随盘：书库、设置、书签、朗读配置、手机配对码、网页阅读数据、\n"
        "   转换队列与运行缓存全部保存在本文件夹的「%s」子目录里；拷走文件夹\n"
        "   等于带走全部数据。\n"
        "4. 显卡加速：可用。便携版自带 DirectML 与识别模型，与安装版一样走显卡\n"
        "   （「设置 → 阅读」的「GPU 加速」恒为开启），不需要另装 CUDA；没有可用\n"
        "   显卡时自动回退处理器。双显卡笔记本若只走核显，可在 Windows「设置 →\n"
        "   系统 → 显示 → 图形」把本文件夹的 pythonw.exe 设为高性能。\n"
        "5. 便携版用不了 / 与安装版不同的功能：\n"
        "   · 不能自动检查更新、不能在线打补丁，也不能在便携版里再创建便携版；\n"
        "   · 没有安装、卸载程序，不写开始菜单、桌面快捷方式与「应用和功能」，\n"
        "     删除整个文件夹就是卸载；\n"
        "   · 不注册文件关联：「打开方式」与默认应用归安装版管理，请不要在便携版\n"
        "     里执行注册关联，否则会指向本机安装版或留下注册表残留；\n"
        "   · 不继承本机安装版已有的书库、设置、配对码与缓存，首次启动是全新空白\n"
        "     状态；要带走数据请整体拷贝本文件夹（含「%s」）；\n"
        "   · 系统自身的最近打开记录、防火墙放行提示由 Windows 产生。\n"
        "6. 更新：在任一正式版 / 新版里用「设置 → 创建绿色便携版」重新生成，再整体\n"
        "   替换本文件夹即可。\n"
        "7. 需要系统：Windows 10 1809 及以上，64 位。\n"
    ) % (app_name, version, DATA_NAME, DATA_NAME)


BAT_NAME = "启动.bat"


def _write_launcher(out_dir):
    """便携版双击入口：转交 src\\moxiang_suite_launcher.vbs（带系统版本检查）。"""
    bat = (
        "@echo off\r\n"
        "rem 绿色便携版启动入口：交给自带的启动器，无窗口启动\r\n"
        "start \"\" wscript.exe \"%~dp0src\\moxiang_suite_launcher.vbs\" %*\r\n"
    )
    try:
        (Path(out_dir) / BAT_NAME).write_bytes(bat.encode("gbk", errors="replace"))
    except Exception:
        pass


def build_portable(dest_parent, root=None, version=None, make_zip=True,
                   progress=None, cancel=None, app_name=None):
    """创建便携版文件夹（可选同时打 ZIP）。

    dest_parent  输出到哪个文件夹（该文件夹下新建 <应用名>_便携版_v<版本>）
    root         源程序目录（默认当前运行的安装目录）
    version      版本号（默认读取源目录的 APP_VERSION）
    make_zip     是否同时生成同名 .zip
    progress     progress(done_bytes, total_bytes, text) 进度回调
    cancel       threading.Event，置位后中止并清理半成品
    返回 dict: {"dir", "zip", "version", "files", "bytes"}
    """
    root = Path(root or app_root()).resolve()
    if is_portable(root):
        raise RuntimeError("当前运行的就是便携版，直接复制整个文件夹即可，无需再次创建。")
    if not (root / "src" / "moxiang_app.py").is_file() or not (root / "Python313" / "pythonw.exe").is_file():
        raise RuntimeError("源目录不是完整的程序目录：%s" % root)
    version = str(version or _src_version(root) or "").strip() or "0"
    app_name = app_name or _app_name(root)
    dest_parent = Path(dest_parent)
    dest_parent.mkdir(parents=True, exist_ok=True)
    out = dest_parent / folder_name(version, app_name)
    if out.exists():
        raise FileExistsError("目标文件夹已存在：%s\n请先改名或删除它，或换一个保存位置。" % out)
    zpath = dest_parent / (folder_name(version, app_name) + ".zip")

    files = _walk_files(root)
    total = sum(sz for _r, sz in files) or 1
    done = 0
    t0 = time.time()
    try:
        out.mkdir(parents=True)
        for rel, sz in files:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("已取消。")
            src = root / rel
            dst = out / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            done += sz
            if progress:
                progress(done, total, rel)
        # 便携版标识 + 说明 + 双击启动入口
        mark = {"version": version, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "source": str(root), "data_dir": DATA_NAME}
        (out / MARK_NAME).write_text(json.dumps(mark, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        (out / "便携版使用说明.txt").write_text(usage_text(app_name, version), encoding="utf-8-sig")
        _write_launcher(out)
        zout = ""
        if make_zip:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("已取消。")
            done = 0
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                for dp, dn, fn in os.walk(out):
                    dn.sort()
                    for f in sorted(fn):
                        full = os.path.join(dp, f)
                        arc = os.path.relpath(full, out)
                        z.write(full, arc)
                        try:
                            done += os.path.getsize(full)
                        except OSError:
                            pass
                        if progress:
                            progress(done, total, "压缩 " + f)
            zout = str(zpath)
        return {"dir": str(out), "zip": zout, "version": version,
                "files": len(files), "bytes": total,
                "seconds": round(time.time() - t0, 1)}
    except BaseException:
        # 失败或取消：清掉半成品，不留垃圾
        shutil.rmtree(out, ignore_errors=True)
        try:
            if zpath.exists():
                zpath.unlink()
        except OSError:
            pass
        raise
