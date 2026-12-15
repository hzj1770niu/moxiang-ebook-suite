# -*- coding: utf-8 -*-
"""合并输出端到端队列回归：真实 QueueExecutor 线程 + 事件 + 设置传递。"""
import sys
import time
from pathlib import Path

ROOT = Path(r"D:/墨香电子书转换工坊工作区")
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "output" / "_merge_images_test"
OUT.mkdir(parents=True, exist_ok=True)

import moxiang_core as core
import moxiang_merge as merge
import moxiang_queue as mq

mq.QUEUE_FILE = OUT / "e2e_queue_state.json"
mq.SETTINGS_FILE = OUT / "e2e_settings.json"

# 打桩 OCR：验证的是队列管线，不重复跑真实模型
calls = []
core.read_image = lambda src, ocr_engine=None: (
    calls.append((Path(src).name, ocr_engine is not None)) or
    ("图片 %s 的识别正文。\n\n第一章 合并测试" % Path(src).stem, ""))


def run(fmt, sources, perf=(1, 4), gpu=False):
    events = []

    def emit(kind, **payload):
        events.append((kind, payload))

    m = mq.QueueManager()
    m.settings["gpu"] = gpu
    m.set_out_dir(str(OUT), user=True)
    ex = mq.QueueExecutor(m, emit, lambda *a, **k: None,
                          perf_provider=lambda: perf)
    ext = core.OUTPUT_EXT.get(fmt, "." + fmt)
    out_path = OUT / ("队列合并_%s%s" % (fmt, ext))
    if out_path.exists():
        out_path.unlink()
    spec = dict(sources=sources, out_path=str(out_path), fmt=fmt,
                title="队列合并测试", author="", split_mode=merge.SPLIT_RULE,
                cover_mode=merge.COVER_NONE, cover_path="")
    assert ex.start_merge(spec) is True
    for _ in range(200):
        if not ex.running:
            break
        time.sleep(0.05)
    done = [p for k, p in events if k == "merge_done"]
    begin = [p for k, p in events if k == "merge_begin"]
    ok = (len(begin) == 1 and len(done) == 1 and done[0]["ok"]
          and out_path.is_file() and out_path.stat().st_size > 0
          and ex.success == 1 and ex.failed == 0)
    print(fmt, "PASS" if ok else "FAIL", "events", len(events),
          "begin", len(begin), "done_ok", done[0]["ok"] if done else None,
          "size", out_path.stat().st_size if out_path.is_file() else 0,
          "err", done[0]["error"] if done else "")
    return ok


def main():
    imgs = []
    for i in range(3):
        p = OUT / ("队列图%02d.png" % (i + 1))
        p.write_bytes(b"fake")
        imgs.append(str(p))
    results = []
    for fmt in ("txt", "docx_tpl", "epub"):
        calls.clear()
        results.append((fmt, run(fmt, imgs)))
    # 混合 TXT + 图片
    txt = OUT / "队列正文.txt"
    txt.write_text("TXT 正文内容。", encoding="utf-8")
    results.append(("mix_txt", run("txt", [imgs[0], str(txt), imgs[1]])))
    # 停止：中途 stop 后不应卡死
    events = []
    m = mq.QueueManager()
    ex = mq.QueueExecutor(m, lambda k, **p: events.append(k),
                          lambda *a, **k: None)
    spec = dict(sources=imgs, out_path=str(OUT / "队列停止.txt"), fmt="txt",
                title="停止测试", author="", split_mode=merge.SPLIT_RULE,
                cover_mode=merge.COVER_NONE, cover_path="")
    ex.start_merge(spec)
    ex.stop()
    for _ in range(100):
        if not ex.running:
            break
        time.sleep(0.05)
    stop_ok = (not ex.running and "merge_done" in events
               and "queue_done" in events)
    results.append(("stop", stop_ok))
    print("stop", "PASS" if stop_ok else "FAIL", "events", events[-5:])
    bad = [n for n, ok in results if not ok]
    print("E2E_TOTAL", len(results), "PASS", len(results) - len(bad),
          "FAIL", len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
