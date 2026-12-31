# -*- coding: utf-8 -*-
"""网文推广清理（仅文本通路：TXT / EPUB / 网页抓取来源；转换与阅读同样生效）。

设计口径
--------
1. 本模块只处理从第三方书源、盗版站抓取时夹带的站外引流文字，不处理 PDF
   识别、图片 OCR 与转换进度，也不改动原有跨页水印过滤。转换任务与阅读界面
   共用这套规则；清理结果只进 meta / 状态栏 / 独立报告，绝不进入正文与导出。
2. 四层判定，白名单优先级最高：
   - 第四层白名单：整行超过 40 字、带句末标点、带书名号或引用、章节标题，
     一律不整行删除。唯一例外是固定词表里的推广短句本身以「！」「）」结尾
     （如「最快更新！无广告！」「（本章完）」），按整条固定推广语全行精确
     匹配后豁免句末标点保护，避免与「带句末标点不删」互相抵消。
   - 第一层固定词表 + 正则：采用形近字/同音字组与可插入干扰符的字符位泛化
     写法，不写死单个字。写法思路参考开源阅读（Legado）替换净化规则与
     tickmao/Novel 净化规则库（MIT 许可）中的字符位泛化与网址净化做法，
     仅借鉴规则组织思路，规则表为本模块独立编写。
   - 第二层网址类：只做局部片段删除，不删整行；保留前后正文与句末标点；
     网址后紧跟的推销尾巴一并清除；书名号/引号内的网址不删。
   - 第三层跨章重复：同一行在全书 30% 以上章节出现且不足 40 字，判为站点头。
3. 先干跑核对、后真删：analyze() 只产出报告与待删清单，apply=True 时才改写。
   报告为纯中文短句、逐条编号，便于读屏完整朗读，不播报页数或进度。
"""
import re
from dataclasses import dataclass, field

MAX_LINE_LEN = 40                 # 白名单长度门槛：整行超过 40 字不删
REPEAT_CHAPTER_RATIO = 0.30       # 第三层：出现章节占全书章节比例门槛
MIN_REPEAT_CHAPTERS = 2           # 至少 2 章才算「跨章重复」
MIN_REPEAT_BOOK_CHAPTERS = 3      # 全书不足 3 章时不启用跨章统计，防误删

# 干扰符：站点常在广告字之间插空格、特殊 Unicode 字符规避检测
_G = r"[\Wꁘꔷ_]{0,2}"
_END_PUNCT = "。！？…；!?;”』」》】）)"
_QUOTE_CHARS = "《》「」『』“”‘’\"'"


def _g(groups):
    """把形近字组按字符位拼成带干扰符容忍的正则片段。"""
    return _G.join(groups)


# ---------------------------------------------------------------------------
# 第一层：固定词表（22 项全部覆盖）+ 形近字组泛化
# ---------------------------------------------------------------------------
PROMO_RULES = [
    ("L1-01", "请记住本站域名",
     re.compile(_g([r"[请亲]?", r"[记计纪]", r"[住注助]", r"[本夲]",
                    r"[站占]", r"[域网]", r"[名址]"]))),
    ("L1-02", "天才一秒记住本站地址",
     re.compile(_g([r"[天大]?[才材]", r"[一壹1三3]", r"秒?", r"[记计纪]",
                    r"[住注助]?", r"[本夲]", r"[站占]", r"[地网]", r"址"]))),
    ("L1-03", "首发",
     re.compile(r"(?:^[\s（(\[【|/]*[首手]发[\s！!。.,，:：）)\]】|/]*$)"
                 r"|[记首本一]" + _G + r"[住发书秒]" + _G + r"[域网记]" + _G + r"[名址站住]"
                 r"|[本本书籍独最全新]{1,3}" + _G + r"[首手]发"
                 r"|[首手]发" + _G + r"(?:网[址站]?|地[址]|更[新亲])")),
    ("L1-04", "手机版访问",
     re.compile(_g([r"手", r"[机极]", r"版?", r"[访阅登]", r"[问读录]"]))),
    ("L1-05", "本章未完，点击下一页继续阅读",
     re.compile(r"本" + _G + r"[章张]" + _G + r"未" + _G + r"[完元]"
                r"[^。！？\n]{0,12}" + _G + r"下" + _G + r"[一壹1]" + _G +
                r"[页章][^。！？\n]{0,10}(?:继[续读]|阅[读览])"
                r"|本[章张]未[完元][，,、：:\s]{0,4}点[击激][下]?[一壹1][页章]")),
    ("L1-06", "最快更新！无广告！",
     re.compile(_g([r"最", r"[快块]", r"更", r"[新亲]",
                    r"[\s！!，,·\-]{0,4}", r"[无元]", r"[广厂]", r"告"]))),
    ("L1-07", "请收藏本站",
     re.compile(_g([r"[请亲]?", r"[收受]", r"[藏臧]", r"[本夲]", r"[站占]", r"(?:[网书])?"]))),
    ("L1-08", "加入书签",
     re.compile(_g([r"加", r"[入人]", r"[书夲]", r"[签鉴铨](?:[架]?)"]))),
    ("L1-09", "投推荐票",
     re.compile(_g([r"[投头]", r"推", r"[荐]", r"[票]"]))),
    ("L1-10", "QQ群",
     re.compile(r"(?:[QqＱ]{2}|[扣][扣]|企[鹅娥])" + _G + r"[群裙]")),
    ("L1-11", "微信",
     re.compile(r"[微薇威]" + _G + r"[信言]|(?i:\bv?x\b|\bv信\b|\bweixin\b|\bwx\b)")),
    ("L1-12", "公众号",
     re.compile(_g([r"[公工]", r"[众重]", r"[号號]"]))),
    ("L1-13", "（本章完）",
     re.compile(r"[（(\[【]\s*本" + _G + r"[章张]完\s*[）)\]】]?")),
    ("L1-14", "检测到你的最新阅读",
     re.compile(_g([r"[检捡]", r"测", r"到", r"你", r"的?", r"最",
                    r"[新亲]", r"[阅阀]", r"读"]))),
    ("L1-15", "正文卷",
     re.compile(_g([r"[正政]", r"文", r"[卷券]"]))),
    ("L1-16", "作者有话要说",
     re.compile(r"[作做]" + _G + r"者" + _G + r"[有又]话"
                r"(?:" + _G + r"要?说|" + _G + r"的话|[：:])")),
    ("L1-17", "求月票",
     re.compile(_g([r"[求球]", r"月", r"[票]"]))),
    ("L1-18", "求订阅",
     re.compile(_g([r"[求球]", r"[订]", r"[阅阀]"]))),
    ("L1-19", "码字",
     re.compile(_g([r"[码马]", r"字"]))),
    ("L1-20", "存稿",
     re.compile(_g([r"[存]", r"[稿搞]"]))),
    ("L1-21", "支持正版",
     re.compile(_g([r"[支知]", r"[持]", r"[正政]", r"[版板]"]))),
    ("L1-22", "明天更新",
     re.compile(_g([r"[明名]", r"天", r"更", r"[新亲]"]))),

    # 补充：公开净化规则库常见站外引导语（来源见模块说明）；仅收短促固定套话，
    # 仍受 40 字 / 句末标点 / 书名号引用白名单约束，并在干跑报告里逐条可核。
    ("L1-S1", "站点引流套话",
     re.compile(r"请记住本书首发|请牢记本站|本站最新地址|网站最新地址|域名更换为"
                r"|永久地址|阅读网址|最新网址|记住网址|首发网址|无弹窗免费"
                r"|全文字无广告|请百度搜索|百度搜索|下载APP|手机阅读"
                r"|请退出转码|本章尚未结束|下一页更精彩|推荐本书|求收藏")),
]

# 整条固定推广语的严格全行匹配：只给以「！」「）」等结尾的 L1 条目做白名单豁免
_EXACT_PROMO = re.compile(
    r"^[\s（(\[【]*(?:"
    + r"|".join((
        r"[请亲]?[记计纪][住注助][本夲][站占][域网][名址]",
        r"[天大]?[才材][一壹1三3]秒?[记计纪][住注助][本夲][站占][地网]址",
        r"[首手]发",
        r"手[机极]版?[访阅登][问读录]",
        r"本[章张]未[完元][，,、：:\s]*点[击激][下]?[一壹1][页章][^。！？\n]{0,10}(?:继[续读]|阅[读览])",
        r"最[快块]更[新亲][\s！!，,·\-]*[无元][广厂]告[！!]?",
        r"[请亲]?[收受][藏臧][本夲][站占][网书]?",
        r"加[入人][书夲][签鉴铨]",
        r"[投头]推[荐][票]",
        r"(?:[QqＱ]{2}|[扣扣]|企[鹅娥])[群裙]",
        r"[微薇威][信言]",
        r"[公工][众重][号號]",
        r"[（(\[【]本[章张]完[）)\]】]",
        r"[检捡]测到你?的最[新亲][阅阀]读",
        r"[正政]文[卷券]",
        r"[作做]者[有又]话(?:要?说|的话)",
        r"[求球]月[票]",
        r"[求球][订][阅阀]",
        r"[码马]字",
        r"[存][稿搞]",
        r"[支知][持][正政][版板]",
        r"[明名]天更[新亲]",
    ))
    + r")[\s！!。.,，:：）)\]】|]*$")


# ---------------------------------------------------------------------------
# 第二层：网址类（局部片段删除，不切断正文句子）
# ---------------------------------------------------------------------------
_TLD = (r"com|net|org|cn|cc|top|xyz|info|me|io|edu|gov|app|vip|club|site"
        r"|wang|blog|pro|co|io|tm|hk|tw|us|uk")
_URL_TOKEN = re.compile(
    r"(?i)(?:"
    r"\b(?:https?|ftp)://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+"
    r"|(?<![A-Za-z0-9@._\-])(?:[wωщш]{3}\s*\.\s*)?"
    r"[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?"
    r"(?:\s*\.\s*[A-Za-z0-9\-]+)*\s*\.\s*(?:" + _TLD + r")\b"
    r"(?:/[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]*)?"
    r"|(?<![A-Za-z0-9@._\-])[wωщш]{3}\s*\.\s*"
    r"|[A-Za-z0-9_\-]{2,}@?[A-Za-z0-9_\-]+\s*\.\s*"
    r"c[\Wꁘꔷ_]?o[\Wꁘꔷ_]?m\b"
    r")")
_PROMO_TAIL_WORDS = (r"请记住|牢记|收藏|首发|网址|域名|更新|阅读|广告"
                     r"|书友|群|微信|公众号|APP|手机版|下一页|无弹窗|书站|本站")
# 网址后的推广尾巴只在同一短句内识别，绝不跨逗号/句号吞掉后面的正文句子
_URL_TAIL_PROMO = re.compile(
    r"^\s*[,，、：:；;\s|/]*(?:[（(\[【]?"
    r"[^，,。！？!?；;\n]{0,20}(?:" + _PROMO_TAIL_WORDS + r")[^，,。！？!?；;\n]{0,20}"
    r"[）)\]】]?)")


def _normalized(s):
    """第三层跨章重复用的行签名：去空白与标点、保留字母数字和汉字。"""
    s = re.sub(r"\s+", "", str(s or "").strip()).lower()
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s)


def is_whitelisted(line, *, allow_exact_promo=False):
    """第四层白名单：整行删除前必须过这一关，优先级高于前三层的整行判定。"""
    s = str(line or "").strip()
    if not s:
        return True
    if len(s) > MAX_LINE_LEN:
        return True
    if any(c in s for c in _QUOTE_CHARS):
        return True
    if re.match(r"^第[一二三四五六七八九十百千零〇\d]+[章节回卷篇部]", s):
        return True
    if s[-1] in _END_PUNCT:
        if not (allow_exact_promo and _EXACT_PROMO.match(s)):
            return True
    return False


def _in_quotes(line, start, end):
    """网址片段是否落在书名号或引号内（引用内容受白名单保护）。"""
    before = str(line or "")[:start]
    pairs = [("《", "》"), ("「", "」"), ("『", "』"), ("“", "”"), ("\"", "\"")]
    for left, right in pairs:
        if left == right:
            if before.count(left) % 2 == 1:
                return True
        elif before.count(left) > before.count(right):
            return True
    return False


def _l1_rules(line):
    """返回第一层命中的规则列表 [(编号, 名称)]。"""
    hits = []
    for code, name, rx in PROMO_RULES:
        if rx.search(line):
            hits.append((code, name))
    return hits


def _url_spans(line):
    """返回本行应删除的网址片段 [(start, end, 是否含推广尾巴)]。"""
    spans = []
    for m in _URL_TOKEN.finditer(line):
        s, e = m.start(), m.end()
        if _in_quotes(line, s, e):
            continue
        # 去掉结尾孤立标点，防止把句末标点一起吞掉
        while e > s and line[e - 1] in ".,;:!?，。；：！？、）】]”’\"'":
            e -= 1
        if e <= s:
            continue
        tail = line[e:]
        tail_hit = False
        if tail.strip():
            tm = _URL_TAIL_PROMO.match(tail)
            if tm:
                tail_hit = True
                e += tm.end()
                # 同行尾部若以句末标点收束，句末标点保留给正文
                if e > s and line[e - 1] in "。！？…；!?;":
                    e -= 1
        spans.append((s, e, tail_hit))
    # 合并重叠片段
    merged = []
    for s, e, t in spans:
        if merged and s <= merged[-1][1]:
            prev = merged[-1]
            merged[-1] = (prev[0], max(prev[1], e), prev[2] or t)
        else:
            merged.append((s, e, t))
    return merged


@dataclass
class DryRunItem:
    chapter_no: int
    chapter_title: str
    line_no: int
    text: str
    rule: str
    hits: int
    action: str


@dataclass
class DryRunReport:
    source: str = ""
    chapters: int = 0
    lines: int = 0
    items: list = field(default_factory=list)
    protected: int = 0
    by_rule: dict = field(default_factory=dict)
    removed_lines: int = 0
    url_spans: int = 0
    applied: bool = False
    keep_masks: list = field(default_factory=list, repr=False)
    new_lines: list = field(default_factory=list, repr=False)

    def to_txt(self):
        """生成便于读屏逐条朗读的纯文本核对报告（无表格、无页码进度）。"""
        out = []
        if self.applied:
            out.append("网文推广清理 结果报告")
            out.append("以下内容已从正文清除，原文文件未被修改。")
        else:
            out.append("网文推广清理 干跑核对报告")
            out.append("本报告只统计，没有删除任何内容。")
        if self.source:
            out.append("文件：" + str(self.source))
        out.append("全书共 %d 章，%d 行。" % (self.chapters, self.lines))
        out.append("%s %d 处，其中整行删除 %d 行，网址局部清除 %d 处。"
                   % ("已清理" if self.applied else "拟清理",
                      len(self.items), self.removed_lines, self.url_spans))
        out.append("白名单保护 %d 行。" % self.protected)
        out.append("规则命中统计：")
        if self.by_rule:
            for name, cnt in sorted(self.by_rule.items(), key=lambda x: -x[1]):
                out.append("%s：%d 处。" % (name, cnt))
        else:
            out.append("没有命中任何清理规则，本书无需清理。")
        out.append("")
        out.append("以下逐条列出%s内容：" % ("已清理" if self.applied else "拟清理"))
        for i, it in enumerate(self.items, 1):
            out.append("")
            out.append("第 %d 条。" % i)
            out.append("所在章节：第 %d 章，标题：%s。" % (it.chapter_no, it.chapter_title or "无标题"))
            out.append("章内行号：第 %d 行。" % it.line_no)
            out.append("处理方式：%s。" % it.action)
            out.append("命中规则：%s。" % it.rule)
            out.append("全书命中次数：%d 次。" % it.hits)
            out.append("%s：%s" % ("已删内容" if self.applied else "将删内容", it.text))
        out.append("")
        out.append("清理完成。原文文件未作改动；如需恢复，可重新打开原始文件并关闭推广清理开关。"
                   if self.applied else
                   "核对完毕。确认上述内容均为站点推广后，再启用「网文推广清理」开关。")
        return "\n".join(out) + "\n"

    def export_txt(self, path):
        from pathlib import Path
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\xef\xbb\xbf" + self.to_txt().encode("utf-8"))
        return str(p)

    def summary_text(self):
        """一句精简结果，供状态栏与读屏播报；不含页数、进度等无关信息。"""
        n = len(self.items)
        if not n:
            return "未发现推广内容。"
        parts = ["已清理推广 %d 处" % n]
        if self.removed_lines:
            parts.append("整行 %d" % self.removed_lines)
        if self.url_spans:
            parts.append("网址 %d" % self.url_spans)
        if self.by_rule:
            top = "、".join("%s %d" % (k, v) for k, v in
                           sorted(self.by_rule.items(), key=lambda x: -x[1])[:3])
            parts.append("规则：" + top)
        return "，".join(parts) + "。"

    def result_meta(self, report_path=""):
        """可序列化的清理结果，供阅读器状态栏、菜单查看与读屏朗读。"""
        return {
            "count": len(self.items),
            "removed_lines": self.removed_lines,
            "url_spans": self.url_spans,
            "protected": self.protected,
            "by_rule": dict(self.by_rule),
            "summary": self.summary_text(),
            "report_path": str(report_path or ""),
            "report": self.to_txt() if len(self.items) <= 300 else
                      self.to_txt().split("以下逐条列出拟清理内容：")[0]
                      + "命中条目较多，完整明细见报告文件：" + str(report_path or "未导出") + "\n",
        }


def promo_result_dir():
    """推广清理/干跑核对报告的保存目录（统一落 D 盘工作区 output）。"""
    from pathlib import Path
    p = Path(r"D:\墨香电子书转换工坊工作区\output\推广清理结果")
    if not p.is_dir():
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            import moxiang_reader_data as _rd
            p = Path(_rd.DATA_DIR) / "推广清理结果"
            p.mkdir(parents=True, exist_ok=True)
    return p


def save_result_report(report, stem, prefix="推广清理结果"):
    """把清理结果或干跑核对报告导出为独立 TXT（绝不并入书本正文）。"""
    import time as _time
    from pathlib import Path
    stamp = _time.strftime("%Y%m%d_%H%M%S")
    safe = "".join(c for c in str(stem or "book")[:32]
                   if c not in '\\/:*?"<>|') or "book"
    p = promo_result_dir() / ("%s_%s_%s.txt" % (prefix, stamp, safe))
    return report.export_txt(p)


def _analyze_lines(chapters, source="", apply=False):
    """核心分析：chapters 为 [(标题, 行列表), ...]，行列表不含换行符。

    返回 (新章节行列表 或 None, DryRunReport)。apply=False 时不改动输入。
    """
    ch_list = []
    for idx, (title, lines) in enumerate(chapters or [], 1):
        ch_list.append((idx, str(title or "").strip(), [str(x) for x in (lines or [])]))

    report = DryRunReport(source=source, chapters=len(ch_list),
                          lines=sum(len(x[2]) for x in ch_list), applied=bool(apply))
    if not ch_list:
        return ([] if apply else None), report

    # 第三层：先按全书汇总跨章重复签名（按章去重，按全书统计命中次数）
    sig_chapters, sig_counts, sig_sample = {}, {}, {}
    for ci, _title, lines in ch_list:
        seen = set()
        for raw in lines:
            s = raw.strip()
            if not s or len(s) >= MAX_LINE_LEN:
                continue
            sig = _normalized(s)
            if not sig:
                continue
            if sig not in seen:
                seen.add(sig)
                sig_chapters.setdefault(sig, set()).add(ci)
            sig_counts[sig] = sig_counts.get(sig, 0) + 1
            sig_sample.setdefault(sig, s)

    repeat_sigs = set()
    n_ch = len(ch_list)
    if n_ch >= MIN_REPEAT_BOOK_CHAPTERS:
        for sig, chs in sig_chapters.items():
            if len(chs) < MIN_REPEAT_CHAPTERS:
                continue
            if len(chs) / n_ch <= REPEAT_CHAPTER_RATIO:
                continue
            sample = sig_sample[sig]
            if len(sample) >= MAX_LINE_LEN or is_whitelisted(sample):
                continue
            repeat_sigs.add(sig)

    # 逐行判定：白名单优先 -> L1 固定词表 -> L2 网址局部 -> L3 跨章重复
    out_chapters = []
    for ci, title, lines in ch_list:
        kept = []
        mask = [True] * len(lines)
        new_lines = list(lines)
        for li, line in enumerate(lines, 1):
            s = line.strip()
            protected = is_whitelisted(s, allow_exact_promo=True)
            if protected:
                report.protected += 1
            l1 = [] if protected else _l1_rules(s)
            if l1:
                rule = "%s %s" % (l1[0][0], l1[0][1])
                if len(l1) > 1:
                    rule += " 等%d项" % len(l1)
                sig = _normalized(s)
                hits = (sig_counts.get(sig, 1) if sig and n_ch >= MIN_REPEAT_BOOK_CHAPTERS
                        and sig in repeat_sigs else sig_counts.get(sig, 1))
                report.items.append(DryRunItem(ci, title, li, s, rule, hits, "删除整行"))
                report.removed_lines += 1
                report.by_rule["固定词表"] = report.by_rule.get("固定词表", 0) + 1
                mask[li - 1] = False
                continue

            # 第四层白名单：带书名号或引用的行，网址层同样不碰
            spans = [] if any(c in s for c in _QUOTE_CHARS) else _url_spans(line)
            if spans:
                removed = "".join(line[a:b] for a, b, _t in spans)
                rule = "L2 网址类"
                if any(t for _, _, t in spans):
                    rule += "（含推广尾巴）"
                sig = _normalized(s)
                hits = sig_counts.get(sig, 1)
                report.items.append(DryRunItem(ci, title, li, removed.strip(), rule,
                                               hits, "清除网址及推广尾巴"))
                report.url_spans += len(spans)
                report.by_rule["网址类"] = report.by_rule.get("网址类", 0) + 1
                buf, pos = [], 0
                for a, b, _t in spans:
                    buf.append(line[pos:a])
                    pos = b
                buf.append(line[pos:])
                new_line = re.sub(r"[ \t]{2,}", " ", "".join(buf))
                new_lines[li - 1] = new_line
                # 整行只剩网址/推广尾巴：连空行一起清掉，避免正文留出空洞
                if not new_line.strip() and line.strip():
                    mask[li - 1] = False
                    report.removed_lines += 1
                if apply and mask[li - 1]:
                    kept.append(new_line)
                continue

            sig = _normalized(s)
            if sig and sig in repeat_sigs and not protected:
                report.items.append(DryRunItem(ci, title, li, s,
                                               "L3 跨章重复（%d 章以上）" % MIN_REPEAT_CHAPTERS,
                                               sig_counts.get(sig, 1), "删除整行"))
                report.removed_lines += 1
                report.by_rule["跨章重复"] = report.by_rule.get("跨章重复", 0) + 1
                mask[li - 1] = False
                continue
            kept.append(new_lines[li - 1])
        report.keep_masks.append(mask)
        report.new_lines.append(new_lines)
        if apply:
            out_chapters.append((title, kept))
    return (out_chapters if apply else None), report


def chapters_from_text(text):
    """把整本纯文本切为 [(章节标题, 行列表)]，供干跑与真删共用。

    只用于统计章节与定位行号，不据此重建正文；正文重建始终按原始行进行，
    保证除命中项外一字不改、不断句。
    """
    body = str(text or "")
    lines = body.splitlines()
    marks = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if (re.match(r"^第[一二三四五六七八九十百千零〇\d]{1,8}[章节回卷篇部]", s)
                or re.match(r"^(?:序|楔子|引子|尾声|番外)(?:[\s：:].{0,30})?$", s)):
            marks.append(i)
    # 目录页判定：连续标题间几乎无正文时，这些是目录条目，不当作正文章节
    if len(marks) >= 3:
        dense = [m for k, m in enumerate(marks)
                 if k + 1 < len(marks) and marks[k + 1] - m <= 2]
        if len(dense) >= len(marks) * 0.7:
            marks = []
    if len(marks) >= 2:
        out = [("序", lines[:marks[0]])] if marks[0] > 0 else []
        for k, start in enumerate(marks):
            end = marks[k + 1] if k + 1 < len(marks) else len(lines)
            # 章节标题行本身也留在行列表中：受白名单保护，重建正文时一字不丢
            out.append((lines[start].strip(), lines[start:end]))
        return out
    if len(body) > 9000:
        # 无章节结构：按篇幅分块，仅作跨章统计口径
        size = 9000
        out = []
        pos = 0
        n = 1
        while pos < len(body):
            seg = body[pos:pos + size]
            out.append(("第 %d 部分" % n, seg.splitlines()))
            n += 1
            pos += size
        return out
    return [("正文", lines)]


def clean_text(text, source="", apply=True):
    """纯文本清理入口，返回 (新文本, DryRunReport)。apply=False 为干跑。"""
    original = str(text or "")
    chapters = chapters_from_text(original)
    cleaned_chapters, report = _analyze_lines(chapters, source=source, apply=apply)
    if not apply:
        return original, report
    # 逐行重建必须保留「序」等所有原始行；_analyze_lines 的标题已随章节返回，
    # 因此直接顺序拼回各章行列表即可（标题行本身也在其所属章节首行之前）。
    out = []
    for (_title, lines) in cleaned_chapters:
        out.extend(lines)
    nl = "\r\n" if "\r\n" in original else "\n"
    new_text = nl.join(out)
    if original.endswith(("\n", "\r")) and not new_text.endswith(("\n", "\r")):
        new_text += nl
    return new_text, report


def analyze_text(text, source=""):
    """干跑入口：只统计，不改动文本。"""
    return clean_text(text, source=source, apply=False)


# ---------------------------------------------------------------------------
# EPUB / HTML 保结构清理：只改正文文本节点，图片、目录、元数据原样保留
# ---------------------------------------------------------------------------
def _soup():
    from bs4 import BeautifulSoup, NavigableString
    return BeautifulSoup, NavigableString


def _block_lines(soup, blk, NavigableString):
    """取单个块元素的文本行：<br> 视为换行，不改断句与内联词序。"""
    for br in blk.find_all("br"):
        br.replace_with(NavigableString("\n"))
    return blk.get_text("").split("\n")


def _write_block_lines(soup, blk, lines, NavigableString):
    """把保留行写回块元素，原来的 <br> 位置还原为 <br> 标签。"""
    for s in list(blk.strings):
        s.extract()
    for i, ln in enumerate(lines):
        if i:
            blk.append(soup.new_tag("br"))
        if ln:
            blk.append(NavigableString(ln))


def _clean_html_fragments(fragments, titles=None, source="", apply=True):
    """对 HTML 片段列表做逐章清理，保留标签结构。"""
    BeautifulSoup, NavigableString = _soup()
    chapters = []
    nodes_map = []
    for idx, frag in enumerate(fragments or []):
        soup = BeautifulSoup(str(frag or ""), "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        lines, node_refs = [], []
        # 以块级元素为单位，保证正文段落与句读不被打散
        blocks = soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
                                "li", "blockquote", "td"])
        if not blocks:
            blocks = [soup]
        for blk in blocks:
            if blk.find(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
                continue
            for ln in _block_lines(soup, blk, NavigableString):
                lines.append(ln)
                node_refs.append((blk, ln))
        title = (titles[idx] if titles and idx < len(titles) else "")
        chapters.append((title or "第%d篇" % (idx + 1), lines))
        nodes_map.append((soup, node_refs))
    cleaned, report = _analyze_lines(chapters, source=source, apply=apply)
    if not apply:
        return list(fragments or []), report
    out_frags = []
    for ci, (soup, node_refs) in enumerate(nodes_map):
        mask = report.keep_masks[ci]
        new_lines = report.new_lines[ci]
        by_blk = {}
        for idx, (blk, _ln) in enumerate(node_refs):
            by_blk.setdefault(id(blk), []).append((blk, idx, mask[idx]))
        for lst in by_blk.values():
            blk = lst[0][0]
            keep_set = [new_lines[idx] for _b, idx, ok in lst if ok]
            orig = [_ln for _b, _idx, _ok in lst]
            if keep_set != orig:
                _write_block_lines(soup, blk, keep_set, NavigableString)
        out_frags.append(str(soup))
    return out_frags, report


def clean_html_data(html_data, source="", apply=True):
    """清理 read_html 的结构化数据（含章节片段与书名/标题）。"""
    if not html_data:
        return html_data, DryRunReport(source=source)
    chs = html_data.get("chapters") or []
    if not chs:
        return html_data, DryRunReport(source=source)
    titles = [t for t, _f in chs]
    frags = [f for _t, f in chs]
    clean_frags, report = _clean_html_fragments(frags, titles=titles,
                                                source=source, apply=apply)
    if not apply:
        return html_data, report
    out = dict(html_data)
    out["chapters"] = [(t, f) for (t, _old), f in zip(chs, clean_frags)]
    return out, report


def clean_epub_file(src, dst, source="", apply=True):
    """保结构清理 EPUB：仅改写 spine 正文 XHTML 的文本节点。

    图片、样式、导航目录（nav/ncx）、元数据文件逐字节复制，章节标题（h1-h6）
    受白名单保护。返回 DryRunReport。
    """
    import zipfile
    import posixpath
    BeautifulSoup, NavigableString = _soup()
    with zipfile.ZipFile(str(src), "r") as zin:
        names = zin.namelist()
        # 找 OPF 与 spine 文档顺序
        opf_name = ""
        if "META-INF/container.xml" in names:
            c = zin.read("META-INF/container.xml").decode("utf-8", "ignore")
            m = re.search(r'full-path=["\']([^"\']+\.opf)["\']', c, re.I)
            if m:
                opf_name = m.group(1)
        spine_names = []
        if opf_name and opf_name in names:
            opf = zin.read(opf_name).decode("utf-8", "ignore")
            manifest = dict(re.findall(r'<item\b[^>]*\bid=["\']([^"\']+)["\']'
                                       r'[^>]*\bhref=["\']([^"\']+)["\']', opf, re.I))
            manifest2 = dict(re.findall(r'<item\b[^>]*\bhref=["\']([^"\']+)["\']'
                                        r'[^>]*\bid=["\']([^"\']+)["\']', opf, re.I))
            manifest.update(manifest2)
            body = re.search(r"<spine\b[^>]*>(.*?)</spine>", opf, re.S | re.I)
            if body:
                for idref in re.findall(r'<itemref\b[^>]*\bidref=["\']([^"\']+)["\']',
                                        body.group(1), re.I):
                    href = manifest.get(idref)
                    if href:
                        full = posixpath.normpath(posixpath.join(
                            posixpath.dirname(opf_name), href))
                        if full in names:
                            spine_names.append(full)
        if not spine_names:
            spine_names = [n for n in names
                           if n.lower().endswith((".xhtml", ".html", ".htm"))
                           and not re.search(r"(nav|toc)", n, re.I)]
        spine_names = list(dict.fromkeys(spine_names))

        docs = []
        for name in spine_names:
            raw = zin.read(name)
            try:
                html = raw.decode("utf-8")
                enc = "utf-8"
            except UnicodeDecodeError:
                html = raw.decode("gb18030", "ignore")
                enc = "gb18030"
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            blocks = soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
                                    "li", "blockquote", "td"])
            if not blocks:
                blocks = [soup.body or soup]
            lines, refs = [], []
            for blk in blocks:
                if blk.find(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
                    continue
                for ln in _block_lines(soup, blk, NavigableString):
                    lines.append(ln)
                    refs.append((blk, ln))
            title = ""
            h = soup.find(["h1", "h2", "h3"])
            if h:
                title = " ".join(h.get_text(" ", strip=True).split())[:60]
            docs.append((name, raw, enc, soup, title, lines, refs))

        chapters = [(d[4] or ("第%d篇" % (i + 1)), d[5]) for i, d in enumerate(docs)]
        cleaned, report = _analyze_lines(chapters, source=source, apply=apply)
        if not apply:
            return report

        replacement = {}
        for i, d in enumerate(docs):
            name, raw, enc, soup, title, lines, refs = d
            mask = report.keep_masks[i]
            new_lines = report.new_lines[i]
            by_blk = {}
            for idx, (blk, _ln) in enumerate(refs):
                by_blk.setdefault(id(blk), []).append((blk, idx, mask[idx]))
            changed = False
            for lst in by_blk.values():
                blk = lst[0][0]
                orig = [lines[idx] for _b, idx, _ok in lst]
                keep_set = [new_lines[idx] for _b, idx, ok in lst if ok]
                if keep_set != orig:
                    changed = True
                    _write_block_lines(soup, blk, keep_set, NavigableString)
            if changed:
                replacement[name] = str(soup).encode(enc, "ignore")

        from pathlib import Path
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(str(dst), "w") as zout:
            for info in zin.infolist():
                data = replacement.get(info.filename, zin.read(info.filename))
                zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                zi.compress_type = info.compress_type
                zi.external_attr = info.external_attr
                zout.writestr(zi, data)
    return report
