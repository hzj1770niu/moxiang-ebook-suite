# -*- coding: utf-8 -*-
"""构造干净的「改动前」基线：当前 src 全量 + 仅把 core.py 换回 236f421 版本。

这样辅助模块（尤其 moxiang_layout_pro.py）与当前交付完全一致，
唯一变量就是「保留原排版 + 朗读顺序修复」这两次 core 改动。
"""
import os, shutil, io

ROOT = r"D:\墨香电子书转换工坊工作区"
SRC = os.path.join(ROOT, "src")
OLD_CORE = os.path.join(ROOT, "temp", "old_2033", "src", "moxiang_core.py")
DST = os.path.join(ROOT, "temp", "baseline_src")

if os.path.isdir(DST):
    shutil.rmtree(DST)
shutil.copytree(SRC, DST, ignore=shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".git", "*.bak*"))
shutil.copyfile(OLD_CORE, os.path.join(DST, "moxiang_core.py"))
print("baseline_src 已生成，py 文件数 =",
      len([f for f in os.listdir(DST) if f.endswith(".py")]))
print("core 版本 =", [l for l in io.open(
    os.path.join(DST, "moxiang_core.py"), encoding="utf-8-sig")
    if l.startswith("APP_VERSION")][:1])
print("layout_pro 存在 =", os.path.exists(os.path.join(DST, "moxiang_layout_pro.py")))
