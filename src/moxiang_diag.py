# -*- coding: utf-8 -*-
"""统一「静默忽略异常」诊断点（不改变原有行为）。

历史上各模块里有大量 ``except Exception: pass``，出问题时无从查起。
现在把这些点统一改为 ``except Exception as _e: _diag.swallow(_e, "位置")``：

* 默认**完全静默**：``swallow`` 只做一次布尔判断就返回，与原 pass 等价；
* 需要排查时设环境变量 ``MOXIANG_DIAG_SWALLOW=1``，被忽略的异常会写入日志，
  日志路径可用 ``MOXIANG_DIAG_LOG`` 指定，默认是系统临时目录下的
  ``moxiang_swallow.log``；
* 日志写入自身永远不会再抛异常，因此不会给调用方引入新的失败点。

这样既不改变功能、也不拖慢正常运行，同时让「哪里吞了异常」一目了然。
"""
import os
import time

_ENABLED = os.environ.get("MOXIANG_DIAG_SWALLOW", "") == "1"
_LOG_PATH = os.environ.get("MOXIANG_DIAG_LOG") or os.path.join(
    os.environ.get("TEMP", os.getcwd()), "moxiang_swallow.log")
_PROFILE = os.environ.get("MOXIANG_START_PROFILE", "") == "1"
_T0 = time.perf_counter()


def mark(name):
    """启动阶段耗时打点；仅设 MOXIANG_START_PROFILE=1 时写日志，默认零开销。"""
    if not _PROFILE:
        return
    try:
        p = os.environ.get("MOXIANG_START_PROFILE_LOG") or os.path.join(
            os.environ.get("TEMP", os.getcwd()), "moxiang_start_profile.log")
        with open(p, "a", encoding="utf-8") as _f:
            _f.write("%7.1f ms | %s\n" % ((time.perf_counter() - _T0) * 1000, name))
    except BaseException:
        return


def swallow(exc, where=""):
    """记录一次被有意忽略的异常；默认静默返回。"""
    if not _ENABLED:
        return
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as _f:
            _f.write("%s | %s | %s\n" % (where, type(exc).__name__, str(exc)[:300]))
    except BaseException:
        return
