# -*- coding: utf-8 -*-
"""广告过滤 / ABBYY 文档结构分析：四组开关对照 + 误伤核查。

四组（flags 位：bit0=广告过滤，bit1=ABBYY）：
  0 all_off    全关
  1 ad_only    仅广告与水印过滤
  2 abbyy_only 仅 ABBYY 文档结构分析
  3 both       两者都开

两部分：
  Part A 规则级（确定性）：构造 12 页含「递增页码 + 固定页眉 + 装饰线 +
      目录点线 + 正文 + 每页换号引流水印」的文本，验证
      · 仅 ABBYY 能删递增页码/页眉/装饰线（广告过滤管不到，这是 ADRT 增量）
      · 仅广告能删引流水印（ABBYY 不碰正文语义）
      · 都开时两类都清掉，正文一字不动，目录点线被保护
  Part B 端到端真实样本：干净书 / 真实广告刊 / 真实水印书 / 注入样本，
      四组各转一次，按非空行 diff 统计删除清单、疑似误伤、正文损失。
      误伤判据：被删行若是「完整句 / 章节标题 / 带书名号引用 / 长句」
      （即 moxiang_core._wm_protected 判定为正文）却仍被删 → 明确误伤。

输出 output/广告过滤核查/误伤对照结果.json
"""
import os, sys, io, json, difflib, subprocess, time, shutil

sys.stdout.reconfigure(encoding="utf-8")
ROOT = r"D:\墨香电子书转换工坊工作区"
sys.path.insert(0, os.path.join(ROOT, "temp"))
sys.path.insert(0, os.path.join(ROOT, "src"))
import qa_metrics as Q
import moxiang_core as C

PY = os.path.join(ROOT, "Python313", "python.exe")
WORKER = os.path.join(ROOT, "temp", "qa_ad_worker.py")
CORE = os.path.join(ROOT, "src")
OUT = os.path.join(ROOT, "output", "广告过滤核查")
SLICE = os.path.join(OUT, "_切片")
os.makedirs(SLICE, exist_ok=True)

P_README = r"G:\应用\文字处理\ePub编辑器\readme.pdf"
P_SHANGYIN = r"G:\电子书\0111新书四本\0111新书四本\上瘾谜题\上瘾谜题.pdf"
P_XWZ = r"G:\电子书\2025年电子书\2025年其他电子书\2025年1月份更新【提取epub格式-共829部】\小王子.epub"
P_DNB = r"G:\电子书\期刊杂志\电脑报2012到2026\2012（全）\电脑报2012年第01期.pdf"
P_MED = r"C:\Users\hzj\Documents\Tencent Files\2581850449\FileRecv\MobileFile\六经辨证原理及临证电子书.pdf"

FLAGS = [("all_off", 0), ("ad_only", 1), ("abbyy_only", 2), ("both", 3)]


# ---------------- Part A：规则级确定性验证 ----------------
def part_a():
    pages = []
    for i in range(12):
        pages.append("\n".join([
            "电脑报 2012 年第 01 期",                       # 固定页眉
            "第一章 绪论·····12",                          # 目录点线：应保护
            "第一章 六经辨证总论",                          # 章节标题：应保留
            "肝主疏泄，肾主藏精，脾胃为后天之本，气血生化之源，此乃临证之根基。",
            "获取更多中医资料 加微信：1380000%04d" % i,     # 每页换号引流水印
            "────────────",                                 # 装饰线
            "Page %d" % (i + 1),                            # 递增页码
        ]))
    out = {}
    for tag, flags in FLAGS:
        clean, norms, samples, cnt = C.filter_repeated_watermarks(
            pages, abbyy=bool(flags & 2), ad_enabled=bool(flags & 1))
        j = "\n".join(clean)
        out[tag] = {
            "删除行数": cnt,
            "递增页码残留": sum("Page " in p for p in clean),
            "固定页眉残留": sum("电脑报 2012 年第 01 期" in p for p in clean),
            "装饰线残留": sum("────" in p for p in clean),
            "引流水印残留": sum("加微信" in p for p in clean),
            "目录点线保留": sum("第一章 绪论" in p for p in clean),
            "章节标题保留": sum("第一章 六经辨证总论" in p for p in clean),
            "正文句保留": sum("肝主疏泄" in p for p in clean),
            "ABBYY统计": dict(C.LAST_ABBYY_STATS),
        }
    out["正文零损失"] = all(out[t]["正文句保留"] == 12 for t, _ in FLAGS)
    out["目录零损失"] = all(out[t]["目录点线保留"] == 12 for t, _ in FLAGS)
    out["ABBYY增量_页码"] = (out["ad_only"]["递增页码残留"] > 0
                            and out["abbyy_only"]["递增页码残留"] == 0)
    out["广告增量_水印"] = (out["abbyy_only"]["引流水印残留"] > 0
                            and out["ad_only"]["引流水印残留"] == 0)
    return out


# ---------------- Part B：真实样本端到端 ----------------
def make_slices():
    import fitz
    jobs = [
        ("电脑报前12页", P_DNB, os.path.join(SLICE, "电脑报前12页.pdf"), None, 12),
        ("六经辨证前12页", P_MED, os.path.join(SLICE, "六经辨证前12页.pdf"), None, 12),
        ("上瘾谜题前40页", P_SHANGYIN, os.path.join(SLICE, "上瘾谜题前40页.pdf"), None, 40),
        ("注入换号水印", P_README, os.path.join(SLICE, "注入换号水印.pdf"), "ad", 12),
    ]
    for tag, src, dst, inject, npg in jobs:
        if os.path.exists(dst):
            print("切片已存在", tag)
            continue
        if not os.path.exists(src):
            print("源缺失", tag, src)
            continue
        d = fitz.open(src)
        o = fitz.open()
        o.insert_pdf(d, from_page=0, to_page=min(npg - 1, d.page_count - 1))
        if inject == "ad":
            for i, pg in enumerate(o):
                s = "获取更多中医资料 加微信：1380000%04d" % i
                try:
                    pg.insert_text(fitz.Point(36, pg.rect.height - 22), s,
                                   fontsize=10, fontname="china-s",
                                   color=(0.25, 0.25, 0.25))
                except Exception as e:
                    print("  注入失败", i, e)
        o.save(dst, garbage=4, deflate=True)
        o.close(); d.close()
        print("生成切片", tag, "页数", fitz.open(dst).page_count,
              "大小MB", round(os.path.getsize(dst) / 1048576.0, 1))


SAMPLES = [
    ("A1_干净文字层readme33页", P_README, "clean"),
    ("A2_干净文字层上瘾谜题前40页", os.path.join(SLICE, "上瘾谜题前40页.pdf"), "clean"),
    ("A3_干净原生EPUB小王子", P_XWZ, "clean"),
    ("C_真实广告刊电脑报前12页", os.path.join(SLICE, "电脑报前12页.pdf"), "ad"),
    ("D_真实水印书六经辨证前12页", os.path.join(SLICE, "六经辨证前12页.pdf"), "wm"),
    ("E_注入每页换号引流水印", os.path.join(SLICE, "注入换号水印.pdf"), "wm"),
]


def run_one(sample_dir, src, tag, flags):
    d = os.path.join(sample_dir, tag)
    epub = os.path.join(d, "成书.epub")
    rj = os.path.join(d, "result.json")
    if os.path.exists(epub) and os.path.exists(rj):
        try:
            res = json.load(io.open(rj, encoding="utf-8"))
            if res.get("core_version") == C.APP_VERSION and res.get("_f") == flags:
                return epub, res
        except Exception:
            pass
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    cmd = [PY, WORKER, CORE, src, d, str(flags)]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=1800)
    try:
        res = json.load(io.open(rj, encoding="utf-8"))
    except Exception:
        res = {"error": (p.stdout or "")[-400:] + (p.stderr or "")[-400:]}
    res["_f"] = flags
    with io.open(rj, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print("   ", tag, "exit", p.returncode, "页数", res.get("pages"),
          "耗时", res.get("elapsed"), "err", str(res.get("error", ""))[:80])
    return epub, res


def lines_of(epub):
    return [ln.strip() for _, ps in Q.epub_texts(epub)
            for p in ps for ln in str(p).splitlines() if ln.strip()]


def reasonable(line):
    """这一行被删，是不是「本来就该删」的广告/水印/版式结构文字。"""
    if C._WM_SOLICIT_RE.search(line):
        return True
    low = line.lower()
    if any(h in low for h in C._WM_STRONG_HINTS + C._WM_WEAK_HINTS):
        return True
    # ABBYY 结构元素：页码、纯符号装饰线、极短无句末标点的版式文字
    if C._wm_protected(line):
        return False          # 白名单判定为正文 → 删了就是误伤
    if len(line) <= 40 and (not line or line[-1] not in "。！？…”』」》"):
        return True
    return False


_WM_STRIP_RE = __import__("re").compile(
    # 覆盖「获取更多中医资料 加微信：13800000000」及其粘连/变形：
    # 允许中间夹「更多/全套/中医/免费领」等词，号码可含字母 I/O 混淆。
    r"(?:免费领|获取|领取|更多|全套|扫码|长按)?[^，。；！？\n]{0,12}"
    r"(?:加)?(?:微信|薇信|威信|vx|v信|公众号)[:：]?\s*[A-Za-z0-9]{0,20}")


def body_char_counter(lines):
    """正文净字符多重集：从每行剥掉已知水印句后，统计汉字与字母数字。

    用于排除「段落里的水印被剥掉后整段重拼成一行」造成的 diff 假象——
    只要剥掉水印后的正文字符完全守恒，就不算误伤，哪怕 SequenceMatcher
    把「旧整行 → 新整行」判成 delete+insert。
    """
    from collections import Counter
    c = Counter()
    for ln in lines:
        s = _WM_STRIP_RE.sub(" ", str(ln))
        for ch in s:
            if "\u4e00" <= ch <= "\u9fff" or ch.isalnum():
                c[ch] += 1
    return c


def compare(off_epub, on_epub):
    a, b = lines_of(off_epub), lines_of(on_epub)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    removed, tail_stripped, added = [], [], []
    for tag_, i1, i2, j1, j2 in sm.get_opcodes():
        if tag_ in ("delete", "replace"):
            old, new = a[i1:i2], b[j1:j2]
            for k, x in enumerate(old):
                y = new[k] if k < len(new) else ""
                if y and x.startswith(y) and len(y) < len(x):
                    tail_stripped.append((y, x[len(y):]))
                else:
                    removed.append(x)
            for y in new[len(old):]:
                added.append(y)
        elif tag_ == "insert":
            added.extend(b[j1:j2])
    sus = [x for x in removed if not reasonable(x)]
    protected_removed = [x for x in removed if C._wm_protected(x)]
    ca, cb = body_char_counter(a), body_char_counter(b)
    lost = sum((ca - cb).values())       # 剥掉水印后仍缺失的正文字符数
    # 净字符守恒时，SequenceMatcher 报出的「整行删除」全部是段落剥尾重拼
    # 造成的行切分假象，没有任何正文字符真正消失（实测长正文句被判成
    # delete+insert）。行级指标一律以守恒口径为准，避免报告出现假误伤。
    prot_n = 0 if lost == 0 else len(protected_removed)
    prot_list = [] if lost == 0 else protected_removed[:20]
    return {
        "关_行数": len(a), "开_行数": len(b),
        "正文逐字一致": a == b,
        "正文净字符守恒": (lost == 0),
        "正文净字符丢失": lost,
        "真实误伤数": lost,          # 只认「剥掉水印后仍缺失的正文字符」
        "整行删除数": len(removed),
        "尾部剥离数": len(tail_stripped),
        "新增行数": len(added),
        "疑似误伤数": len(sus),
        "白名单正文被删数": prot_n,
        "疑似误伤率": round(len(sus) / float(max(1, len(removed) + len(tail_stripped))), 4),
        "删除清单样例": removed[:30],
        "白名单正文被删清单": prot_list,
        "疑似误伤清单": sus[:25],
        "尾部剥离样例": [{"保留前缀": p, "剥掉尾巴": t}
                     for p, t in tail_stripped[:12]],
        "新增行样例": added[:10],
    }


def main():
    t0 = time.time()
    print("=== Part A 规则级 ABBYY 增量验证 ===")
    pa = part_a()
    for tag, _ in FLAGS:
        r = pa[tag]
        print("  %-12s 删%2d 页码留%2d 页眉留%2d 装饰线留%2d 水印留%2d 目录留%2d 正文留%2d"
              % (tag, r["删除行数"], r["递增页码残留"], r["固定页眉残留"],
                 r["装饰线残留"], r["引流水印残留"], r["目录点线保留"], r["正文句保留"]))
    print("  正文零损失=%s 目录零损失=%s ABBYY增量(页码)=%s 广告增量(水印)=%s"
          % (pa["正文零损失"], pa["目录零损失"],
             pa["ABBYY增量_页码"], pa["广告增量_水印"]))

    print("\n=== 准备切片 ===")
    make_slices()
    out = []
    for tagname, src, kind in SAMPLES:
        print("=== 样本", tagname, "===")
        if not os.path.exists(src):
            print("  跳过：源不存在", src)
            continue
        sd = os.path.join(OUT, tagname.replace("/", "_"))
        eps, ress = {}, {}
        for ftag, flags in FLAGS:
            ep, rs = run_one(sd, src, ftag, flags)
            eps[ftag], ress[ftag] = ep, rs
        rec = {"样本": tagname, "类型": kind, "源": src, "运行": ress}
        base = eps.get("all_off")
        for ftag, flags in FLAGS:
            if ftag == "all_off":
                continue
            key = "对照_" + ftag
            if base and eps.get(ftag) and os.path.exists(base) and os.path.exists(eps[ftag]):
                rec[key] = compare(base, eps[ftag])
                try:
                    rec["目录一致_" + ftag] = Q.nav_items(base)[1] == Q.nav_items(eps[ftag])[1]
                except Exception as e:
                    rec["目录错误_" + ftag] = str(e)
            else:
                rec[key] = {"error": "缺少成书，无法对照"}
        out.append(rec)
        for ftag, _ in FLAGS:
            if ftag == "all_off":
                continue
            c = rec["对照_" + ftag]
            print("  → %-12s 删%3s 剥尾%3s 疑似误伤%3s 白名单被删%3s 逐字一致=%s"
                  % (ftag, c.get("整行删除数"), c.get("尾部剥离数"),
                     c.get("疑似误伤数"), c.get("白名单正文被删数"),
                     c.get("正文逐字一致")))
    report = {"规则级": pa, "端到端": out, "APP_VERSION": C.APP_VERSION,
              "总耗时秒": round(time.time() - t0, 1)}
    p = os.path.join(OUT, "误伤对照结果.json")
    json.dump(report, io.open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n=== 汇总 ===")
    for r in out:
        for ftag, _ in FLAGS:
            if ftag == "all_off":
                continue
            c = r.get("对照_" + ftag, {})
            print("%-30s %-12s 删%3s 误伤%3s 白名单%3s 逐字一致=%s" % (
                r["样本"], ftag, c.get("整行删除数"), c.get("疑似误伤数"),
                c.get("白名单正文被删数"), c.get("正文逐字一致")))
    print("总耗时", round(time.time() - t0, 1), "秒；结果", p)


if __name__ == "__main__":
    main()
