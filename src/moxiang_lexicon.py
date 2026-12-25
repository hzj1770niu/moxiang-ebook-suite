# -*- coding: utf-8 -*-
"""上下文纠错：不依赖外部大词库，用「书自身的词汇」纠正 OCR 形近字。

设计原则（为什么不下载几十 MB 的词库）：
  ① 通用大词库对专业书几乎没用：医书里的「茯苓」「山茱萸」「炙甘草汤」
     在通用词频表里排不上号，反而会被"纠正"成常用词；
  ② 一本书里同一个专业词会重复出现几十次，书自己就是最好的词库；
  ③ 只改「形近易混字」这一个很小的集合，其余一个不动，所以永远不会
     把正文改写成另一种说法。

做法：
  1) 内置小词表（几十 KB，随程序打包）：古籍书名、医家、常用药名、方剂后缀、
     通用虚词搭配。用于冷启动和《》书名核验。
  2) 书内学习：把全文里「含易混字」的 2~4 字片段全部统计一遍。
     正确写法在本子里出现几十次，错认写法往往只出现 1 次——这就是证据。
  3) 上下文投票：某个位置的易混字换成候选字后，若该位置所在的 3~4 字片段
     在本子里反复出现（≥3 次），而原字的片段几乎不出现（≤1 次），才判为错字。
  4) 安全阀：单字只在「差异 ≥3 倍」且「有长片段支撑」时改；全篇改动比例
     超过 0.5% 视为模型异常，整体放弃，一个字都不改。

对外只有一个入口：context_repair(text) -> (新文本, 改动数, 改动明细)
"""
import moxiang_diag as _diag
import os
import re
import ctypes
from ctypes import wintypes
from collections import Counter

# Windows 自带 LCMapStringEx：简体↔繁体，纯本地、零联网、零额外体积。
_LCMAP_TRADITIONAL_CHINESE = 0x04000000
_k32 = None


def _s2t(s):
    """简体转繁体；非 Windows 或调用失败时原样返回，绝不抛异常。"""
    global _k32
    if not s:
        return s
    try:
        if _k32 is None:
            _k32 = ctypes.windll.kernel32
            _k32.LCMapStringEx.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                         wintypes.LPCWSTR, ctypes.c_int,
                                         wintypes.LPWSTR, ctypes.c_int,
                                         ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_void_p]
            _k32.LCMapStringEx.restype = ctypes.c_int
        n = _k32.LCMapStringEx("zh-CN", _LCMAP_TRADITIONAL_CHINESE,
                              s, -1, None, 0, None, None, None)
        if n <= 0:
            return s
        buf = ctypes.create_unicode_buffer(n)
        _k32.LCMapStringEx("zh-CN", _LCMAP_TRADITIONAL_CHINESE,
                           s, -1, buf, n, None, None, None)
        return buf.value
    except Exception:
        return s


def _t2s(s):
    """繁体转简体（LCMAP_SIMPLIFIED_CHINESE）；非 Windows 或失败时原样返回。"""
    global _k32
    if not s:
        return s
    try:
        if _k32 is None:
            _k32 = ctypes.windll.kernel32
            _k32.LCMapStringEx.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                         wintypes.LPCWSTR, ctypes.c_int,
                                         wintypes.LPWSTR, ctypes.c_int,
                                         ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_void_p]
            _k32.LCMapStringEx.restype = ctypes.c_int
        n = _k32.LCMapStringEx("zh-CN", 0x02000000, s, -1, None, 0, None, None, None)
        if n <= 0:
            return s
        buf = ctypes.create_unicode_buffer(n)
        _k32.LCMapStringEx("zh-CN", 0x02000000, s, -1, buf, n, None, None, None)
        return buf.value
    except Exception:
        return s


# 简体转繁体存在一对多语境的字：机械回转会把「太后→太後」「头发→頭發」改错。
# 这些字在繁体里有多个合法写法，靠单字映射选错的风险高，一律跳过、保留原字。
# （宁可漏改几个，绝不把对的改错——与词库纠错同一安全原则。）
# 岩：台湾正体「岩」通用，地名「岩帥」（云南沧源）会被机械回转成「巖帥」，
#     实测《金三角國軍血淚史》繁体书出现 27 处误改，故跳过保留原字。
_AMBIGUOUS_S2T = set("后里发面松干系只斗郁范准钟复台云丑升扑占余旋岩")


def restore_traditional(text, min_trad=30, ratio=1.5, force=False):
    """繁体书 OCR 把繁体字认成简体写法时，回转成繁体。

    - 先按「繁体专有字 / 简体专有字」比例判定是不是繁体书；比例不足一律不动，
      简体书、简繁均衡的书零改动。
    - force=True 用于整本已判定为繁体书的逐页/分段处理：短页或一段内简繁
      样本不足时不再重复比例判定，直接回转，避免同一本书有的页转、有的页
      不转。简体书不会走到 force 分支。
    - 只回转「简体专有字」（s2t 后变成不同字），繁简同形字不动。
    - 一对多语境字（后/里/发/面…）跳过，绝不把「太后」改成「太後」。
    - 逐字映射，仅作用于汉字，不动英文/数字/标点/空白。
    返回 (新文本, 回转字数, 是否判定为繁体书)。
    """

    if not text:
        return text, 0, False
    try:
        cn = re.findall(r"[\u4e00-\u9fff]", text)
        if not cn:
            return text, 0, False
        # 性能：LCMapStringEx 是逐字映射，整串一次调用与逐字调用结果相同。
        # 以前每个汉字都要两次 ctypes/Win32 调用，百万字长文要几百万次，
        # 是导出校对里最重的一段；这里改成「汉字串批量映射 + 纯 Python 比对」，
        # 判定与回转规则一字未改。映射长度异常时回退到原来的逐字实现。
        joined = "".join(cn)
        s2t_all = _s2t(joined)
        t2s_all = _t2s(joined)
        if len(s2t_all) != len(joined) or len(t2s_all) != len(joined):
            raise ValueError("LCMapStringEx 改变了字符串长度")
        simp_chars = [c for c, m in zip(joined, s2t_all) if m != c]
        trad_chars = [c for c, m, r in zip(joined, t2s_all, s2t_all)
                      if m != c and r == c]
        is_trad = (len(trad_chars) >= min_trad
                   and len(trad_chars) >= len(simp_chars) * ratio)
        if force and trad_chars:
            is_trad = True
        if not is_trad or not simp_chars:
            return text, 0, is_trad
        whole = _s2t(text)
        if len(whole) != len(text):
            raise ValueError("LCMapStringEx 改变了字符串长度")
        changed = 0
        out = []
        for ch, f in zip(text, whole):
            if ("\u4e00" <= ch <= "\u9fff" and ch not in _AMBIGUOUS_S2T
                    and f != ch):
                out.append(f)
                changed += 1
            else:
                out.append(ch)
        return "".join(out), changed, True
    except Exception:
        return _restore_traditional_slow(text, min_trad, ratio, force)


def _restore_traditional_slow(text, min_trad, ratio, force):
    """逐字映射的兜底实现（仅在系统映射结果异常时使用），规则与快速路径一致。"""
    try:
        cn = re.findall(r"[\u4e00-\u9fff]", text)
        if not cn:
            return text, 0, False
        simp_chars = [c for c in cn if _s2t(c) != c]
        trad_chars = [c for c in cn if _t2s(c) != c and _s2t(c) == c]
        is_trad = (len(trad_chars) >= min_trad
                   and len(trad_chars) >= len(simp_chars) * ratio)
        if force and trad_chars:
            is_trad = True
        if not is_trad or not simp_chars:
            return text, 0, is_trad
        changed = 0
        out = []
        for ch in text:
            f = ch
            if "\u4e00" <= ch <= "\u9fff" and ch not in _AMBIGUOUS_S2T:
                f = _s2t(ch)
            if f != ch:
                out.append(f)
                changed += 1
            else:
                out.append(ch)
        return "".join(out), changed, True
    except Exception:
        return text, 0, False


def is_simp_trad_pair(a, b):
    """a、b 是否互为简繁异体。纠错层必须拦住这类替换：
    繁体书里一个字都不能被「顺手」改成简体，反之亦然。"""
    if not a or not b or a == b:
        return False
    return _s2t(a) == b or _s2t(b) == a

# ---------------------------------------------------------------------------
# 形近易混字组（只收中文 OCR 里真正高发的组，宁少勿滥）
# ---------------------------------------------------------------------------
CONFUSE_GROUPS = [
    ("己", "已", "巳"),      # 已经 / 自己 / 巳时
    ("未", "末"),            # 未来 / 末尾
    ("土", "士"),            # 土 / 士
    ("日", "曰"),            # 日 / 曰（"《素问》曰"）
    ("刺", "剌"),            # 针刺 / 剌
    ("炙", "灸"),            # 炙甘草 / 针灸（医书高发）
    ("苓", "芩"),            # 茯苓 / 黄芩
    ("芎", "穹"),            # 川芎
    ("芪", "茂"),            # 黄芪
    ("菟", "兔"),            # 菟丝子
    ("蛎", "砺"),            # 牡蛎
    ("钩", "钧"),            # 钩藤
    ("析", "折"),            # 分析 / 折断
    ("候", "侯"),            # 时候 / 诸侯
    ("戌", "戍"),            # 戊戌 / 戍边
    ("人", "入"),            # 人 / 入
    ("梗", "粳"),            # 桔梗 / 粳米
    ("汩", "汨"),            # 汩汩 / 汨罗
    ("荼", "茶"),            # 荼 / 茶
    ("亳", "毫"),            # 亳州 / 毫米
    ("赢", "嬴"),            # 赢 / 嬴
    ("问", "间"),            # 追问 / 不可问（斜拍小字里「问」常被认成「间」）
    ("己", "巳"),
]

CONFUSABLE = set()
_ALT = {}
for _g in CONFUSE_GROUPS:
    CONFUSABLE.update(_g)
    for _c in _g:
        _ALT.setdefault(_c, set()).update(x for x in _g if x != _c)

# 「专业字组」：书里写错一次、正确写法出现几十次，可以放心用 3 字片段判据。
# 其余字组（己/已/巳、未/末、日/曰、人/入、土/士、茶/荼…）两边都是常用字，
# 只认 4 字片段完全对上这一档，宁可漏改。
_SAFE_PAIRS = {
    ("炙", "灸"), ("灸", "炙"),
    ("苓", "芩"), ("芩", "苓"),
    ("菟", "兔"), ("兔", "菟"),
    ("蛎", "砺"), ("砺", "蛎"),
    ("钩", "钧"), ("钧", "钩"),
    ("梗", "粳"), ("粳", "梗"),
    ("亳", "毫"), ("毫", "亳"),
    ("刺", "剌"), ("剌", "刺"),
    ("戌", "戍"), ("戍", "戌"),
    ("汩", "汨"), ("汨", "汩"),
    ("芎", "穹"), ("穹", "芎"),
    ("芪", "茂"), ("茂", "芪"),
}

# ---------------------------------------------------------------------------
# 内置小词表：不追求全，只求「专业书冷启动」时能认出书名、医家、常用药
# ---------------------------------------------------------------------------
BUILTIN_TERMS = """
黄帝内经 素问 灵枢 难经 伤寒论 伤寒杂病论 金匮要略 神农本草经 本草纲目 温病条辨
温热论 温热经纬 丹溪心法 丹溪治法心要 格致余论 脾胃论 内外伤辨惑论 景岳全书
医宗金鉴 医林改错 血证论 临证指南医案 叶天士医案 王孟英医案 张锡纯 医学衷中参西录
思考中医 伤寒来苏集 医方集解 汤头歌诀 普济方 太平惠民和剂局方 千金要方 千金翼方
外台秘要 诸病源候论 脉经 针灸甲乙经 针灸大成 铜人腧穴针灸图经 本草纲目拾遗
本草备要 得配本草 雷公炮炙论 炮炙论 药品化义 医学心悟 医门法律 寓意草 尚论篇
尚论后篇 伤寒论条辨 伤寒论浅注 注解伤寒论 金匮要略心典 金匮要略方论 删补名医方论
名医别录 新修本草 证类本草 用药法象 珍珠囊 药性赋 药性歌括四百味 汤液本草
内外伤辨 兰室秘藏 东垣试效方 儒门事亲 素问玄机原病式 宣明论方 三消论 保命集
河间六书 子午流注 十四经发挥 奇经八脉考 濒湖脉学 脉诀汇辨 诊家正眼 四诊抉微
医宗必读 医贯 赵氏医贯 慎柔五书 理虚元鉴 不居集 症因脉治 证治准绳 医宗粹言
张仲景 华佗 扁鹊 仓公 淳于意 孙思邈 王焘 巢元方 王叔和 皇甫谧 钱乙 刘完素
张元素 李东垣 李杲 朱丹溪 朱震亨 张子和 张从正 葛洪 陶弘景 苏恭 陈藏器 寇宗奭
唐容川 唐宗海 王清任 吴鞠通 吴瑭 叶天士 薛生白 薛雪 王孟英 王士雄 雷少逸
俞根初 何廉臣 曹颖甫 恽铁樵 陆渊雷 章次公 赵绍琴 蒲辅周 岳美中 秦伯未 程门雪
黄煌 刘渡舟 胡希恕 邓铁涛 焦树德 朱小南 朱南孙 夏桂成 班秀文 罗元恺 哈荔田
六经辨证 六经 太阳 阳明 少阳 太阴 少阴 厥阴 卫气营血 三焦辨证 脏腑 经络 营卫
气血 津液 阴阳 表里 寒热 虚实 八纲 五行 藏象 卫分 气分 营分 血分 逆传 顺传
伤寒 温病 中风 暑温 湿温 伏暑 秋燥 冬温 春温 风温 瘟疫 戾气 疠气 时行
麻黄 桂枝 白芍 赤芍 甘草 炙甘草 生甘草 大枣 生姜 干姜 炮姜 附子 川乌 草乌
黄芪 人参 党参 太子参 西洋参 白术 苍术 茯苓 猪苓 泽泻 当归 川芎 熟地 生地
阿胶 麦冬 天冬 沙参 玉竹 百合 五味子 山茱萸 山药 菟丝子 枸杞子 女贞子 墨旱莲
杜仲 续断 牛膝 桑寄生 何首乌 龟板 龟甲 鳖甲 龙骨 牡蛎 磁石 代赭石 珍珠母
柴胡 黄芩 黄连 黄柏 栀子 石膏 知母 天花粉 葛根 升麻 薄荷 桑叶 菊花 连翘 银花
金银花 板蓝根 大青叶 蒲公英 紫花地丁 败酱草 鱼腥草 白头翁 秦皮 马齿苋
大黄 芒硝 火麻仁 郁李仁 番泻叶 厚朴 枳实 枳壳 陈皮 青皮 木香 砂仁 白蔻仁
藿香 佩兰 苍术 薏苡仁 滑石 通草 车前子 木通 瞿麦 萹蓄 海金沙 石韦 萆薢
丹参 红花 桃仁 赤芍 三棱 莪术 水蛭 虻虫 土鳖虫 泽兰 益母草 鸡血藤 牛膝
半夏 天南星 白附子 旋覆花 桔梗 川贝母 浙贝母 瓜蒌 竹茹 竹沥 天竺黄 前胡
杏仁 紫苏子 款冬花 紫菀 百部 枇杷叶 桑白皮 葶苈子 马兜铃 白果 苏子
酸枣仁 柏子仁 远志 合欢皮 夜交藤 龙眼肉 磁石 朱砂 琥珀 茯神
天麻 钩藤 石决明 羚羊角 牛黄 全蝎 蜈蚣 僵蚕 地龙 白附子 胆南星
独活 羌活 威灵仙 秦艽 防己 桑枝 木瓜 伸筋草 透骨草 海风藤 络石藤
川芎 延胡索 郁金 姜黄 乳香 没药 五灵脂 蒲黄 降香
麻黄汤 桂枝汤 小青龙汤 大青龙汤 麻杏石甘汤 白虎汤 承气汤 小柴胡汤 大柴胡汤
四逆汤 理中汤 真武汤 五苓散 猪苓汤 乌梅丸 半夏泻心汤 生姜泻心汤 甘草泻心汤
黄连阿胶汤 栀子豉汤 桃核承气汤 抵当汤 炙甘草汤 当归四逆汤 吴茱萸汤 白头翁汤
逍遥散 四物汤 四君子汤 八珍汤 归脾汤 补中益气汤 六味地黄丸 肾气丸 生脉散
玉屏风散 桑菊饮 银翘散 清营汤 犀角地黄汤 安宫牛黄丸 紫雪丹 至宝丹 三仁汤
藿香正气散 平胃散 二陈汤 温胆汤 半夏白术天麻汤 血府逐瘀汤 补阳还五汤
羚角钩藤汤 镇肝熄风汤 天麻钩藤饮 大定风珠 青蒿鳖甲汤 当归六黄汤 玉女煎
独活寄生汤 羌活胜湿汤 蠲痹汤 身痛逐瘀汤 少腹逐瘀汤 膈下逐瘀汤 通窍活血汤
足三里 三阴交 关元 气海 中脘 天枢 内关 外关 合谷 太冲 曲池 尺泽 列缺 神门
委中 承山 昆仑 太溪 涌泉 百会 风池 风府 大椎 命门 肾俞 脾俞 肝俞 心俞 肺俞
胃俞 大肠俞 次髎 秩边 环跳 阳陵泉 阴陵泉 血海 梁丘 犊鼻 支沟 阳池 后溪 中渚
翳风 听宫 迎香 印堂 太阳 四白 地仓 颊车 下关 廉泉 天突 膻中 巨阙 水分 归来
太阳病 阳明病 少阳病 太阴病 少阴病 厥阴病 太阳中风 太阳伤寒 蓄水证 蓄血证
结胸证 痞证 脏结 风湿相搏 寒湿困脾 湿热蕴结 脾肾阳虚 肝肾阴虚 心脾两虚
心肾不交 肝气郁结 肝阳上亢 肝风内动 痰浊中阻 痰热壅肺 肺气不宣 肺阴不足
胃阴不足 脾气虚弱 中气下陷 气不摄血 气滞血瘀 气虚血瘀 阴虚火旺 阳虚水泛
血虚生风 津液亏耗 卫阳不固 营卫不和 表虚 表实 里虚 里实 上热下寒 上寒下热
辛温解表 辛凉解表 清热解毒 清热泻火 清热凉血 清热利湿 通阳散结 温阳利水
温中散寒 回阳救逆 益气健脾 健脾燥湿 补中益气 滋阴降火 养血柔肝 疏肝解郁
活血化瘀 行气止痛 化痰止咳 降逆止呕 消食导滞 攻下逐水 润肠通便 固涩止汗
涩肠止泻 固精缩尿 平肝息风 镇惊安神 开窍醒神 收敛止血 凉血止血 祛风除湿
浮脉 沉脉 迟脉 数脉 虚脉 实脉 滑脉 涩脉 弦脉 紧脉 濡脉 弱脉 细脉 洪脉 芤脉
舌淡 舌红 舌绛 舌紫 舌胖 齿痕 苔薄 苔厚 苔腻 苔黄 苔白 苔燥 少苔 无苔 剥苔
卫气营血辨证 三焦辨证 六经辨证 八纲辨证 脏腑辨证 气血津液辨证 病因辨证
黄帝内经太素 针灸资生经 铜人经 圣济总录 太平圣惠方 医方考 古今名医方论
医宗金鉴外科心法 傅青主女科 济阴纲目 妇人大全良方 小儿药证直诀 幼科发挥
审视瑶函 银海精微 口齿类要 外科正宗 外科理例 疡医大全 正体类要 伤科汇纂
"""


def _parse_builtin(raw):
    out = set()
    for line in raw.splitlines():
        for t in re.split(r"[\s　]+", line.strip()):
            t = t.strip()
            if 2 <= len(t) <= 8 and re.fullmatch(r"[\u4e00-\u9fff·]+", t):
                out.add(t)
    return out


BUILTIN = _parse_builtin(BUILTIN_TERMS)
_TERMS_READY = False


def load_terms_extra():
    """并入安装时可选的专业词库文件（中医/古籍术语），没有就只用内置词表。"""
    global BUILTIN, _TERMS_READY
    if _TERMS_READY:
        return BUILTIN
    _TERMS_READY = True
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "..", "lexicon", "tcm.txt"),
              os.path.join(here, "data", "tcm.txt")):
        try:
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    BUILTIN |= {ln.strip() for ln in f
                                if 2 <= len(ln.strip()) <= 8}
        except Exception:
            continue
    # 繁体竖排/古籍：内置术语同样要能用繁体写法命中
    try:
        BUILTIN |= {t for t in (_s2t(w) for w in BUILTIN)
                   if 2 <= len(t) <= 8}
    except Exception as _e:
        _diag.swallow(_e, "moxiang_lexicon.py:340")
    return BUILTIN

_CJK = re.compile(r"[\u4e00-\u9fff]")
_TERM_SUFFIX = re.compile(
    r"[\u4e00-\u9fff]{1,4}(?:汤|散|丸|饮|煎|丹|膏|露|锭|酒|茶|粥|羹|方|证|症|脉|汤头)$")
_HERB_TAIL = "草木根叶花皮仁子芪参苓术芍归芎味夏姜枣桂附乌黄硝黄蛎蛎"


def learn_terms(text):
    """从书本身学专业词：书名、《》内容、方剂名、药名、高频 4 字术语。

    返回 set；数量控制在几千条，内存几十 KB。
    """
    terms = set()
    # 《》 里的书名/篇名（OCR 把书名号里的字认错的情况最多）
    for m in re.finditer(r"《([^》]{2,24})》", text):
        s = m.group(1).strip()
        if re.fullmatch(r"[\u4e00-\u9fff·]{2,24}", s):
            terms.add(s)
            # 篇名常写成「素问·疟论篇」，取「·」后的部分也当词
            if "·" in s:
                a = s.split("·", 1)[1]
                if 2 <= len(a) <= 12:
                    terms.add(a)
    # 方剂名：X汤 / X散 / X丸 之类，出现两次以上才算本书词汇
    # 性能：原来「每匹配一次就 text.count 扫一遍全书」是 O(匹配次数 × 全文长度)，
    # 长篇小说/大部头会退化成近似二次复杂度。候选去重后每个词只扫一次全文，
    # 判定口径（全书出现 ≥2 次）与结果完全不变。
    for s in {m.group(0) for m in re.finditer(
            r"[\u4e00-\u9fff]{2,6}(?:汤|散|丸|饮|煎|丹|膏)", text)}:
        if text.count(s) >= 2:
            terms.add(s)
    # 药名：以药材常用尾字收尾的三字内短词，出现三次以上
    herbs = Counter()
    for m in re.finditer(r"[\u4e00-\u9fff]{2,4}", text):
        s = m.group(0)
        if s[-1] in _HERB_TAIL:
            herbs[s] += 1
    for s, n in herbs.items():
        if n >= 3:
            terms.add(s)
    return {t for t in terms if 2 <= len(t) <= 8}


def _ngram_votes(text):
    """统计「含易混字」的 2~4 字片段出现次数。

    只统计含易混字的片段，词表规模只有几千条，一本 60 万字的书也能秒级跑完。
    """
    cnt = Counter()
    n = len(text)
    for i, ch in enumerate(text):
        if ch not in CONFUSABLE:
            continue
        for L in (2, 3, 4):
            for off in range(L):
                j = i - off
                if j < 0 or j + L > n:
                    continue
                w = text[j:j + L]
                if L == 4 and not all("\u4e00" <= c <= "\u9fff" for c in w):
                    continue
                cnt[w] += 1
    return cnt


def _score_levels(cnt, text, i, ch):
    """某个位置放 ch 时，2/3/4 字片段在全书出现的次数（分档返回）。

    长片段权重高：4 字片段对上，才说明"整句这个搭配书里就是这么写的"，
    2 字对上可能只是巧合，不能单独当证据。
    """
    out = {2: 0, 3: 0, 4: 0}
    n = len(text)
    for L in (2, 3, 4):
        for off in range(L):
            j = i - off
            if j < 0 or j + L > n:
                continue
            # 必须代入候选字重算片段，否则永远命中原字、候选字恒为 0 分
            w = text[j:j + off] + ch + text[j + off + 1:j + L]
            k = cnt.get(w, 0)
            if k:
                out[L] += k
    return out


def _pair_evidence(cnt, text, i, cur, alt):
    """同一位置、同一片段长度下，「改成 alt」与「保持 cur」两种写法在书里的次数。

    比较必须同长同位置：拿「灸甘草」和「炙甘草」比，不能拿 2 字片段跟 4 字比。
    返回 (alt次数, cur次数, 片段)。
    """
    best = (0, 0, "")
    n = len(text)
    for L in (2, 3, 4):
        for off in range(L):
            j = i - off
            if j < 0 or j + L > n:
                continue
            wa = text[j:j + off] + alt + text[j + off + 1:j + L]
            wc = text[j:j + off] + cur + text[j + off + 1:j + L]
            if not all("\u4e00" <= c <= "\u9fff" for c in wa):
                continue
            a, c = cnt.get(wa, 0), cnt.get(wc, 0)
            if a > best[0] or (a == best[0] and c < best[1]):
                best = (a, c, wa)
    return best


# ---------------------------------------------------------------------------
# 大词库（可选）：jieba 的 35 万词词频表，5 MB，纯文本，不需要联网
# ---------------------------------------------------------------------------
_LEX = {}            # 词 -> 词频（取对数前的原始频次）
_LEX_READY = False


def load_biglex(extra_paths=None):
    """读入 35 万词词频表；找不到就返回 False，只用内置小词表和书内学习。"""
    global _LEX, _LEX_READY
    if _LEX_READY:
        return bool(_LEX)
    _LEX_READY = True
    cands = list(extra_paths or [])
    here = os.path.dirname(os.path.abspath(__file__))
    cands += [
        os.path.join(here, "..", "models", "lexicon", "dict.txt"),
        os.path.join(here, "..", "lexicon", "dict.txt"),
        os.path.join(here, "data", "dict.txt"),
        os.path.join(here, "..", "lexicon", "dict_trad.txt"),
        os.path.join(here, "data", "dict_trad.txt"),
    ]
    try:
        import jieba  # 装了就有，没装就算了
        cands.append(os.path.join(os.path.dirname(jieba.__file__), "dict.txt"))
    except Exception as _e:
        _diag.swallow(_e, "moxiang_lexicon.py:477")
    for p in cands:
        try:
            if not p or not os.path.exists(p):
                continue
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) < 2:
                        continue
                    w, n = parts[0], parts[1]
                    if 2 <= len(w) <= 6 and re.fullmatch(r"[\u4e00-\u9fff]+", w):
                        try:
                            _LEX[w] = max(_LEX.get(w, 0), int(n))
                        except ValueError:
                            continue
        except Exception:
            continue
    return bool(_LEX)


def lex_freq(w):
    return _LEX.get(w, 0)


def _best_word(text, i, ch):
    """以 i 为中心，替入 ch 后能构成的「最长且最常用」的词。返回 (长度, 词频)。"""
    best = (0, 0)
    n = len(text)
    for L in (4, 3, 2):
        for off in range(L):
            j = i - off
            if j < 0 or j + L > n:
                continue
            w = text[j:j + off] + ch + text[j + off + 1:j + L]
            f = _LEX.get(w, 0)
            if f > 0:
                if L > best[0] or (L == best[0] and f > best[1]):
                    best = (L, f)
    return best


def _word_score(text, i, ch):
    """以 i 为中心、长度 2~4 的片段里，在词库中存在的词的词频合计（取 log）。"""
    import math
    total = 0.0
    n = len(text)
    for L in (2, 3, 4):
        for off in range(L):
            j = i - off
            if j < 0 or j + L > n:
                continue
            w = text[j:j + off] + ch + text[j + off + 1:j + L]
            f = _LEX.get(w, 0)
            if f:
                total += math.log1p(f)
    return total


def context_repair(text, max_ratio=0.005, log=None, use_lex=True, reference=None,
                   safe_pairs_only=False):
    """按上下文把疑似形近错字改成书里通行的写法。

    两条独立证据，任一成立才改：
      ① 书内投票：错写法在本子里几乎不出现，正确写法反复出现；
      ② 大词库：替换后构成常用词，原写法构不成词。
    只动 CONFUSE_GROUPS 里的字，其余一个字不动。
    返回 (新文本, 改动数, 明细列表)；明细 [(原, 改, 前后文)] 供核对。
    """
    text = str(text or "")
    if not text:
        return text, 0, []
    # 合并「有没有易混字」与「位置列表」两次全文字符扫描为一次
    hits = [i for i, c in enumerate(text) if c in CONFUSABLE]
    if not hits:
        return text, 0, []
    n = len(text)

    # 当前页校对可传入整本书作为参考：词频、重复专业词都从整本学习，
    # 实际改动仍只落在当前页，避免「单页没有重复证据就一个字也改不了」。
    evidence = str(reference) if reference else text
    cnt = _ngram_votes(evidence)
    have_lex = load_biglex() if use_lex else False
    terms = learn_terms(evidence) | load_terms_extra()
    ccount = Counter(evidence)
    chars = list(text)

    def valid_word(w):
        """只有「词库里的词」或「本书里反复出现的专业词」才算证据。

        这一条挡住了最难的一类误改：方歌里「蒌根蛎芩」的 2 字片段
        「苓甘」碰巧常见，会把正确的「黄芩」改成「茯苓」。
        """
        if len(w) < 2 or not all("\u4e00" <= c <= "\u9fff" for c in w):
            return 0
        f = _LEX.get(w, 0) if have_lex else 0
        if f >= 20:
            return f
        if w in terms:
            return max(f, 1)
        return 0

    changes = []
    for i in hits:
        cur = chars[i]
        if cur not in _ALT:
            continue
        scored = []
        for alt in _ALT[cur]:
            if safe_pairs_only and (cur, alt) not in _SAFE_PAIRS:
                continue
            best = (0, 0, "")
            for L in (4, 3, 2):
                for off in range(L):
                    j = i - off
                    if j < 0 or j + L > n:
                        continue
                    wa = text[j:j + off] + alt + text[j + off + 1:j + L]
                    if not valid_word(wa):
                        continue
                    wc = text[j:j + off] + cur + text[j + off + 1:j + L]
                    a, c = cnt.get(wa, 0), cnt.get(wc, 0)
                    if a > best[0] or (a == best[0] and c < best[1]):
                        best = (a, c, wa)
            scored.append((best[0], best[1], alt, best[2]))
        if not scored:
            continue
        scored.sort(key=lambda t: (-t[0], t[1]))
        a, c, best, w = scored[0]
        if a < 3:
            continue
        # 错字本身在本书几乎不出现 → 5 倍即可；两边都是高频字 → 要 20 倍证据
        rare_cur = ccount[cur] <= max(2, 0.25 * ccount[best])
        th = 5 if rare_cur else 20
        ok = a >= th * max(c, 1)
        if ok and (cur, best) not in _SAFE_PAIRS:
            # 两边都是常用字的字组，必须原写法一次都没出现
            ok = c == 0
        if not ok and have_lex and (cur, best) in _SAFE_PAIRS:
            # 大词库单点判据：书里只错一次、没有第二次可对照时，
            # 靠「换上去是常用词、原写法根本不成词」来定。
            # 只对专业字组开放：人/入、己/已/巳 这类古书里本就有特殊写法，
            # 交给神经模型那条路，规则层不动。
            alt_L, alt_f = _best_word(text, i, best)
            cur_L, cur_f = _best_word(text, i, cur)
            if alt_L >= 2 and alt_f >= 30 and cur_f == 0:
                ok = True
        # 繁体书绝不能被改成简体，简体书也不能被改成繁体
        if ok and is_simp_trad_pair(cur, best):
            ok = False
        if ok:
            changes.append((i, cur, best))
            chars[i] = best

    if not changes:
        return text, 0, []
    # 安全阀：改动比例异常（多半是词表学歪了）就整体放弃。
    # 短文本（单页摘录、测试用例）按 0.5% 只算得出 2 处，正常的 3~4 处纠错
    # 会被误判成异常、整轮一个字不改；给一个绝对下限，长文本仍按原比例封顶。
    limit = max(20, int(len(text) * max_ratio))
    if len(changes) > limit:
        if log:
            log("上下文纠错改动比例异常 %.2f%%，已放弃本轮", 100.0 * len(changes) / len(text))
        return text, 0, []

    out = "".join(chars)
    detail = []
    for i, cur, best in changes[:200]:
        ctx = out[max(0, i - 8):i + 8].replace("\n", " ")
        detail.append((cur, best, ctx))
    return out, len(changes), detail


def context_repair_conservative(text, reference=None, min_support=2, ratio=2):
    """高精度上下文投票：只改「候选写法在书里反复出现、原写法极少出现」的字。

    相比 context_repair 的大词库单点判据，这里不凭一个常见词就改字，专门用于
    用户主动发起的一键校对：优先保证不把对的改错。单页/单图没有重复证据时，
    调用方应退回 safe_pairs_only 的词库纠错。
    """
    text = str(text or "")
    evidence = str(reference) if reference else text
    if not text or not any(c in CONFUSABLE for c in text):
        return text, 0, []
    cnt = _ngram_votes(evidence)
    chars = list(text)
    changes = []
    for i, cur in enumerate(chars):
        if cur not in _ALT:
            continue
        scored = []
        for alt in _ALT[cur]:
            best = (0, 0, "")
            for L in (4, 3, 2):
                for off in range(L):
                    j = i - off
                    if j < 0 or j + L > len(text):
                        continue
                    wa = text[j:j + off] + alt + text[j + off + 1:j + L]
                    wc = text[j:j + off] + cur + text[j + off + 1:j + L]
                    if not all("\u4e00" <= c <= "\u9fff" for c in wa):
                        continue
                    a, c = cnt.get(wa, 0), cnt.get(wc, 0)
                    if a > best[0] or (a == best[0] and c < best[1]):
                        best = (a, c, wa)
            scored.append((best[0], -best[1], alt, best[2]))
        if not scored:
            continue
        scored.sort(reverse=True)
        a, neg_c, alt, word = scored[0]
        c = -neg_c
        if a < min_support or a < ratio * max(c, 1):
            continue
        if (cur, alt) not in _SAFE_PAIRS and c != 0:
            continue
        if is_simp_trad_pair(cur, alt):
            continue
        chars[i] = alt
        changes.append((i, cur, alt))
    out = "".join(chars)
    detail = [(cur, alt, out[max(0, i - 8):i + 8].replace("\n", " "))
              for i, cur, alt in changes[:200]]
    return out, len(changes), detail


def context_repair_prose(text, **kw):
    """对整本书正文跑一遍，附带常用统计，供转换流程调用。"""
    new, n, detail = context_repair(text, **kw)
    return new, n, detail
