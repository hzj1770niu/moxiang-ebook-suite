# -*- coding: utf-8 -*-
"""故意生成 OCR 错字样本，测当前页/整本一键校对的准确率。"""
import json
import os
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, r"D:/墨香电子书转换工坊工作区/src")
import moxiang_lexicon as LX
import moxiang_proofread as PR

OUT = Path(r"D:/墨香电子书转换工坊工作区/output")
OUT.mkdir(parents=True, exist_ok=True)

SENTENCES = [
    "黄帝内经记载，桂枝汤可用于调和营卫，服用时应遵照医嘱。",
    "张仲景在伤寒论中论述太阳病，提到麻黄汤与桂枝汤的差别。",
    "甘草炙过之后称为炙甘草，配伍之后可以缓和药性。",
    "黄芩与茯苓是常用药材，采购时需注意产地和干燥程度。",
    "川芎能行气活血，延胡索可以止痛，两药常配伍使用。",
    "菟丝子与枸杞子相须为用，适用于肝肾不足的调养。",
    "牡蛎质地坚硬，入药之前应当依法炮制并研磨。",
    "钩藤有平肝息风的作用，天麻钩藤饮是经典方剂。",
    "桔梗与粳米名称相近，录入时容易把梗字认错。",
    "分析病历不可草率，必须结合脉象与舌苔作出判断。",
    "诸侯时代距今久远，已经二字在古书中出现的频率很高。",
    "戊戌之年发生变革，戍边将士守卫边疆责任重大。",
    "人身气血运行与经络相关，入门学习应从基础概念开始。",
    "未来医学重视预防，末尾的总结往往点明全书主旨。",
    "土地肥沃利于草木生长，士人读书也应讲究循序渐进。",
    "汩汩水流穿过山石，汨罗江畔流传着古老的故事。",
    "荼与茶字形相近，识别时须依据上下文仔细判别。",
    "亳州历史底蕴深厚，毫米刻度则需要精确测量。",
    "赢与嬴用法不同，族谱记录尤其不能混淆。",
    "医者诊病应四诊合参，药方必须随证变化而调整。",
]


def make_book(pages=48):
    rng = random.Random(20261215)
    clean = {}
    for p in range(pages):
        lines = []
        for j in range(7):
            s = SENTENCES[(p * 3 + j) % len(SENTENCES)]
            prefix = "第%d页第%d段：" % (p + 1, j + 1)
            lines.append(prefix + s)
        clean[p] = "\n".join(lines)
    return clean


def corrupt(text, rate, seed):
    rng = random.Random(seed)
    chars = list(text)
    eligible = [i for i, c in enumerate(chars) if c in LX.CONFUSABLE]
    rng.shuffle(eligible)
    n = 0 if rate <= 0 else (max(1, int(round(len(eligible) * rate))) if eligible else 0)
    for i in eligible[:n]:
        alts = sorted(LX._ALT[chars[i]])
        chars[i] = rng.choice(alts)
    return "".join(chars)


def metrics(clean, noisy, fixed):
    assert len(clean) == len(noisy) == len(fixed)
    total = correct_before = correct_after = repaired = harmful = 0
    for i in range(len(clean)):
        c, n, f = clean[i], noisy[i], fixed[i]
        total += len(c)
        correct_before += sum(a == b for a, b in zip(c, n))
        correct_after += sum(a == b for a, b in zip(c, f))
        repaired += sum(a != b and b == c for a, b, c in zip(n, f, c))
        harmful += sum(a != b and b != c for a, b, c in zip(n, f, c))
    errors = total - correct_before
    return {
        "字符数": total,
        "原始错误": errors,
        "已修正": repaired,
        "剩余错误": errors - repaired,
        "错误修正率": round(repaired / errors * 100, 2) if errors else 100.0,
        "字符准确率": round(correct_after / total * 100, 2),
        "改错处数": harmful,
        "修正精确率": round(repaired / (repaired + harmful) * 100, 2)
        if repaired + harmful else 100.0,
    }


def run_rate(rate, deep=False):
    clean = make_book()
    noisy = {k: corrupt(v, rate, 1000 + k) for k, v in clean.items()}
    clean_blob = "\n".join(clean[k] for k in sorted(clean))
    noisy_blob = "\n".join(noisy[k] for k in sorted(noisy))
    rows = {}
    t = time.time()
    whole, ws = PR.proofread_pages(noisy, deep=deep, gpu=False)
    rows["整本"] = metrics(clean_blob, noisy_blob,
                           "\n".join(whole[k] for k in sorted(whole)))
    rows["整本"]["耗时秒"] = round(time.time() - t, 2)
    rows["整本"]["改动"] = ws["changed"]
    t = time.time()
    page_out = dict(noisy)
    for k in sorted(noisy):
        fixed, _ = PR.proofread_pages(noisy, target=k, deep=deep, gpu=False)
        page_out[k] = fixed[k]
    rows["逐页"] = metrics(clean_blob, noisy_blob,
                           "\n".join(page_out[k] for k in sorted(page_out)))
    rows["逐页"]["耗时秒"] = round(time.time() - t, 2)
    return rows


def main():
    LX.load_biglex()
    report = {"说明": "在48页约一万字的中医教材模拟识别结果中，按指定比例随机替换形近易混字；"
                      "逐页模式每页借用整本上下文，整本模式统一统计。",
              "词库条目": len(LX._LEX), "结果": {}}
    for rate in (0.00, 0.02, 0.05, 0.10, 0.15, 0.25):
        report["结果"]["%d%%" % (rate * 100)] = run_rate(rate, deep=False)
        print("RATE", rate, json.dumps(report["结果"]["%d%%" % (rate * 100)],
                                      ensure_ascii=False), flush=True)
    # 神经模型较慢，只用10%错字率各测一次，验证新增语义/形近复核的收益。
    try:
        import moxiang_csc as CSC
        if CSC.available():
            report["结果"]["10%+神经模型"] = run_rate(0.10, deep=True)
            print("DEEP", json.dumps(report["结果"]["10%+神经模型"],
                                    ensure_ascii=False), flush=True)
    except Exception as e:
        report["神经模型测试"] = "跳过：%s" % e
    p = OUT / "一键校对_准确率测试报告.json"
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["一键校对准确率测试", report["说明"], ""]
    for name, rows in report["结果"].items():
        lines.append("【错字率 %s】" % name)
        for mode, r in rows.items():
            lines.append("%s：原始错误%d，修正%d，剩余%d，错误修正率%.2f%%，"
                         "字符准确率%.2f%%，改错%d处，修正精确率%.2f%%，耗时%.2f秒"
                         % (mode, r["原始错误"], r["已修正"], r["剩余错误"],
                            r["错误修正率"], r["字符准确率"], r["改错处数"],
                            r["修正精确率"], r["耗时秒"]))
        lines.append("")
    (OUT / "一键校对_准确率测试报告.txt").write_text("\n".join(lines), encoding="utf-8")
    print("BENCHMARK_OK", p, flush=True)


if __name__ == "__main__":
    main()
