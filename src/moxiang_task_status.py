# -*- coding: utf-8 -*-
"""电脑端转换状态中心（纯内存，进程内单例）。

用途：转换界面 / 系统托盘把「正在转换的文件、单文件时长、整批项目数与总时间、
逐文件完成、整批完成」统一写进这里；网页端（浏览器 / 手机）通过本进程内的
局域网服务读取同一份数据，显示的信息与电脑托盘提示、托盘菜单状态行逐字一致。

重要约定（用户 2026-12-31 要求）：
  * 只存在于内存，绝不写文件、注册表、日志；桌面应用重启 / 下次开启后自然
    清空，网页上所有「正在转换」「转换完成」信息随之消失，如同什么都没发生。
  * 3.6.21 起逐文件完成事件额外记录电脑端输出路径（out）；3.6.22 起网页点击
    单个已完成条目直接下载该输出原格式（不压缩），本批有 >=2 个输出时另可
    打包整批下载；均只读电脑输出文件，网页缓存随重启或清理清除。
  * 不启动线程、不发通知、不读写磁盘，供 GUI 线程与 HTTP 服务线程并发读取。
  * run_id 每次进程启动都不同，网页据此可判断状态是否属于本轮运行。
"""
import copy
import threading
import time
import uuid

APP_NAME = "墨香电子书"
RUN_ID = uuid.uuid4().hex[:12]

_lock = threading.RLock()


def _blank():
    return {
        "app": APP_NAME,
        "run_id": RUN_ID,
        "state": "idle",              # idle | running | batch_done
        "tip": APP_NAME + "｜就绪",    # 与托盘图标提示逐字一致
        "status_line": "就绪",         # 与托盘右键菜单顶部灰显状态行逐字一致
        "updated_at": time.time(),
        "current": {"name": "", "index": 0, "total": 0, "percent": 0,
                    "stage": ""},
        "batch": {"total": 0, "done": 0, "elapsed": None,
                  "estimate_total": None, "remaining": None},
        "task": {"pages": "--", "total_time": None, "elapsed": None,
                 "remaining": None, "stage": ""},
        "batch_done": None,
        "events": [],                 # 最近完成的文件，网页「查看」入口用
        "started_at": 0.0,
    }


_state = _blank()


def _merge(dst, src):
    """浅层按键合并：dict 字段按键覆盖，不丢已有子键。"""
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            dst[k].update(v)
        else:
            dst[k] = v


def publish(**fields):
    """由电脑端转换界面在每次状态变化时调用；字段与托盘同源。"""
    with _lock:
        _merge(_state, fields)
        _state["updated_at"] = time.time()
        _state["app"] = APP_NAME
        _state["run_id"] = RUN_ID


def fmt_dur(seconds):
    """与 core.fmt_duration 同口径：时:分:秒，不足一小时用分:秒。"""
    if seconds is None or seconds < 0:
        return "--:--"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return ("%02d:%02d:%02d" % (h, m, sec)) if h else ("%02d:%02d" % (m, sec))


def _display(s):
    """把时长数字预先格式化成与电脑托盘一致的中文文案，网页直接用。"""
    b, t = s["batch"], s["task"]
    bd = s.get("batch_done") or {}
    ev = s.get("events") or []
    last = ev[-1] if ev else None
    return {
        "batch_elapsed": fmt_dur(b.get("elapsed")),
        "batch_estimate_total": fmt_dur(b.get("estimate_total")),
        "batch_remaining": fmt_dur(b.get("remaining")),
        "task_total_time": fmt_dur(t.get("total_time")),
        "task_elapsed": fmt_dur(t.get("elapsed")),
        "task_remaining": fmt_dur(t.get("remaining")),
        "batch_done_total_time": fmt_dur(bd.get("total_time")),
        "state_text": ("正在转换" if s["state"] == "running"
                       else ("转换完成" if s["state"] == "batch_done" else "暂无转换任务")),
        "last_event_text": ("已完成第 %d/%d 个：%s，%s"
                            % (last.get("index", 0), last.get("total", 0),
                               last.get("name", ""), last.get("result", ""))
                            if last else ""),
    }


def snapshot():
    """返回可 JSON 序列化的状态快照（深拷贝，调用方可随意改）。"""
    with _lock:
        s = copy.deepcopy(_state)
        s["display"] = _display(s)
        return s


def mark_batch_start(total):
    """一批任务开始：重置当前文件与整批计时，保留上次完成信息供查看。"""
    with _lock:
        _state["state"] = "running"
        _state["started_at"] = time.time()
        _state["current"] = {"name": "", "index": 0, "total": int(total or 0),
                             "percent": 0, "stage": ""}
        _state["batch"] = {"total": int(total or 0), "done": 0, "elapsed": 0.0,
                           "estimate_total": None, "remaining": None}
        _state["task"] = {"pages": "--", "total_time": None, "elapsed": None,
                          "remaining": None, "stage": ""}
        _state["events"] = []
        _state["updated_at"] = time.time()


def mark_file_done(name, result, index, total, out_path="", source=""):
    """某个文件转换完成：记录一条「已完成某文件」，整批已完成数 +1。

    3.6.21：out_path 记录电脑端输出文件，网页点「已完成任务」时据此打包 ZIP；
    source 记录电脑端源文件路径（仅作展示/排查，不参与打包）。
    """
    with _lock:
        _state["events"].append({
            "name": str(name or ""), "result": str(result or ""),
            "index": int(index or 0) + 1, "total": int(total or 0),
            "out": str(out_path or ""), "source": str(source or ""),
            "at": time.time(),
        })
        if len(_state["events"]) > 200:
            _state["events"] = _state["events"][-200:]
        _state["batch"]["done"] = max(_state["batch"]["done"],
                                     int(index or 0) + 1)
        _state["updated_at"] = time.time()


def clear_done():
    """网页「清理已完成」：清空已完成文件与完成批次记录（纯内存）。

    只清网页可见的已完成信息，不触碰电脑上的输出文件，也不中断正在进行的
    转换（running 时保留当前进度，只清已完成清单与完成摘要）。返回清掉的
    已完成事件条数。
    """
    with _lock:
        n = len(_state.get("events") or [])
        _state["events"] = []
        _state["batch_done"] = None
        if _state.get("state") != "running":
            _state["state"] = "idle"
            _state["current"] = {"name": "", "index": 0, "total": 0,
                                 "percent": 0, "stage": ""}
            _state["batch"] = {"total": 0, "done": 0, "elapsed": None,
                               "estimate_total": None, "remaining": None}
            _state["task"] = {"pages": "--", "total_time": None,
                              "elapsed": None, "remaining": None, "stage": ""}
            _state["tip"] = APP_NAME + "｜就绪"
            _state["status_line"] = "就绪"
        _state["updated_at"] = time.time()
        return n


def mark_batch_done(success, failed, out_dir, total_time, stopped=False,
                    note=""):
    """整批结束：写完成摘要与已完成文件清单，网页据此显示「查看」入口。"""
    with _lock:
        _state["state"] = "batch_done"
        _state["batch_done"] = {
            "success": int(success or 0), "failed": int(failed or 0),
            "out_dir": str(out_dir or ""), "total_time": float(total_time or 0),
            "total": int(_state["batch"]["total"] or 0),
            "stopped": bool(stopped), "note": str(note or ""),
            "finished_at": time.time(),
            "files": copy.deepcopy(_state["events"]),
        }
        _state["current"] = {"name": "", "index": 0, "total": 0,
                             "percent": 0, "stage": ""}
        _state["updated_at"] = time.time()


def reset():
    """清空全部状态（进程内测试用；应用重启本身即达到同样效果）。"""
    global _state
    with _lock:
        _state = _blank()
