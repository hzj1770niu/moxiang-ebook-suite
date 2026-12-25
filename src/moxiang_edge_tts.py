# -*- coding: utf-8 -*-
"""电子书阅读器 - 微软自然语音（在线，晓晓/云希等）。

不依赖任何读屏软件，也不需要额外安装语音包：直接调用微软 Edge 的在线
朗读服务合成 MP3，再用 Windows MCI 播放。断网或服务异常时由上层回退到
系统语音（SAPI）。

这里只做三件事：
  1. 生成服务要求的 Sec-MS-GEC 校验令牌（纯标准库实现）；
  2. 用最小 WebSocket 客户端取回 MP3 音频；
  3. 用 MCI（winmm）播放 MP3，支持随时停止。

注意：Sec-MS-GEC 算法由微软定义，随版本变化；若将来出现 401/403，
需要按微软 Edge 新版算法更新 TOKEN / 版本号 / 令牌生成逻辑。
"""

import moxiang_diag as _diag
import base64
import os
import socket
import ssl
import struct
import tempfile
import threading
import time
import uuid

TOKEN = "6A5AA1D4EAFF4E9FB37E23D68491D6F4"
CHROMIUM_VERSION = "143.0.3650.75"
HOST = "speech.platform.bing.com"
WS_PATH = "/consumer/speech/synthesize/readaloud/edge/v1"
AUDIO_FORMAT = "audio-24khz-48kbitrate-mono-mp3"

# 音色中文名与地区名。名称是朗读时念出来的条目，id 里带原始短名。
# 固定顺序：先列老用户熟悉的八个，再列中国香港、中国台湾的音色，
# 这样语音菜单的序号不会因为上线新音色而整体错位。
VOICE_NAMES = {
    "zh-CN-XiaoxiaoNeural": "微软晓晓（女声，通用）",
    "zh-CN-XiaoyiNeural": "微软晓伊（女声，活泼）",
    "zh-CN-YunxiNeural": "微软云希（男声，通用）",
    "zh-CN-YunjianNeural": "微软云健（男声，浑厚）",
    "zh-CN-YunyangNeural": "微软云扬（男声，播报）",
    "zh-CN-YunxiaNeural": "微软云夏（男声，少年）",
    "zh-CN-liaoning-XiaobeiNeural": "微软晓北（女声，东北）",
    "zh-CN-shaanxi-XiaoniNeural": "微软晓妮（女声，陕西）",
    "zh-HK-HiuGaaiNeural": "微软晓佳（女声，中国香港）",
    "zh-HK-HiuMaanNeural": "微软晓曼（女声，中国香港）",
    "zh-HK-WanLungNeural": "微软云龙（男声，中国香港）",
    "zh-TW-HsiaoChenNeural": "微软晓臻（女声，中国台湾）",
    "zh-TW-HsiaoYuNeural": "微软晓雨（女声，中国台湾）",
    "zh-TW-YunJheNeural": "微软云哲（男声，中国台湾）",
}

# 断网、接口变更时的内置清单（与当前线上中文音色一致，不联网也能用）
CHINESE_VOICES = [(k, v) for k, v in VOICE_NAMES.items()]

# 语音清单接口：与朗读接口同源、同一 trustedclienttoken，不需要密钥。
VOICE_LIST_URL = ("https://speech.platform.bing.com/consumer/speech/synthesize/"
                  "readaloud/voices/list?trustedclienttoken=" + TOKEN)
VOICE_CACHE_HOURS = 24 * 7      # 清单缓存一周：新音色上线一周内可见
_LOCALES = {
    "zh-CN": "通用", "zh-CN-liaoning": "东北", "zh-CN-shaanxi": "陕西",
    "zh-HK": "中国香港", "zh-TW": "中国台湾", "zh-SG": "新加坡",
}
_voice_cache_lock = threading.Lock()
_voice_cache = None        # [(short, label), ...]，进程内只算一次


def _cache_path():
    base = os.environ.get("MOXIANG_PORTABLE_DATA")
    if base:
        return os.path.join(base, "缓存", "edge_voices.json")
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "电子书阅读器", "edge_voices.json")


def _label_of(short, gender="", locale=""):
    """音色的中文标签：已知音色用固定中文名，新音色按性别与地区拼。"""
    if short in VOICE_NAMES:
        return VOICE_NAMES[short]
    sex = {"Female": "女声", "Male": "男声"}.get(gender, "语音")
    region = _LOCALES.get(locale, locale or "中文")
    stem = short.split("-")[-1].replace("Neural", "")
    return "微软%s（%s，%s）" % (stem, sex, region)


def _read_cache():
    try:
        import json
        with open(_cache_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        ts = float(d.get("ts") or 0)
        items = [(str(a), str(b)) for a, b in d.get("voices") or [] if a and b]
        if items:
            return ts, items
    except Exception as _e:
        _diag.swallow(_e, "moxiang_edge_tts.py:95")
    return 0.0, []


def _write_cache(items):
    try:
        import json
        path = _cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "voices": [list(x) for x in items]},
                      f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_edge_tts.py:110")


def _fetch_voices(timeout=3.5):
    """向微软取中文音色清单。先直连再走系统代理，失败返回空列表。

    只收 Locale 以 zh 开头的音色——本程序面向中文书，别的语种列进去
    只会让语音菜单变长、Tab 次数变多。
    """
    import json
    import urllib.request
    req = urllib.request.Request(VOICE_LIST_URL, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/%s Safari/537.36 Edg/%s"
                       % (CHROMIUM_VERSION, CHROMIUM_VERSION)),
        "Accept": "*/*",
    })
    openers = [urllib.request.build_opener(urllib.request.ProxyHandler({})),
               urllib.request.build_opener()]
    for opener in openers:
        try:
            raw = opener.open(req, timeout=timeout).read()
            data = json.loads(raw.decode("utf-8", "ignore"))
        except Exception:
            continue
        got = []
        for v in data if isinstance(data, list) else []:
            short = str(v.get("ShortName") or "")
            locale = str(v.get("Locale") or "")
            if not short or not locale.startswith("zh"):
                continue
            got.append((short, _label_of(short, v.get("Gender") or "", locale)))
        if got:
            known = [(k, VOICE_NAMES[k]) for k in VOICE_NAMES
                     if any(k == g[0] for g in got)]
            rest = sorted([g for g in got if g[0] not in VOICE_NAMES],
                          key=lambda x: x[0])
            return known + rest
    return []


def voices(force=False):
    """中文在线音色清单：动态获取 + 本地缓存 + 内置清单兜底。

    返回值 [(ShortName, 中文标签), ...]，顺序稳定（老音色在前），
    语音菜单的序号因此不会因为线上新增音色而整体错位。
    """
    global _voice_cache
    with _voice_cache_lock:
        if _voice_cache is not None and not force:
            return list(_voice_cache)
        ts, cached = _read_cache()
        fresh = cached and (time.time() - ts) < VOICE_CACHE_HOURS * 3600
        items = list(cached) if fresh else []
        if not items:
            items = _fetch_voices()
            if items:
                _write_cache(items)
        if not items:
            items = list(cached) or list(CHINESE_VOICES)
        _voice_cache = items
        return list(_voice_cache)


from functools import lru_cache
from typing import Optional


WIN_EPOCH = 11644473600
S_TO_NS = 1e9

# FIPS 180-4:
# https://nvlpubs.nist.gov/nistpubs/FIPS/NIST.FIPS.180-4.pdf
_SHA256_INITIAL = (
    0x6A09E667,
    0xBB67AE85,
    0x3C6EF372,
    0xA54FF53A,
    0x510E527F,
    0x9B05688C,
    0x1F83D9AB,
    0x5BE0CD19,
)
_SHA256_STATE = (
    0xFD9FBEA2,
    0x91243CE7,
    0xBE499094,
    0xCD2E1E0A,
    0x6C006F49,
    0x04BD35AB,
    0xFEB0A7E4,
    0x03EFFBD2,
)
_SHA256_SCHEDULE = (
    0xEB24BF9E,
    0x1558691F,
    0xA0C09EE2,
    0x0CFA32BA,
    0xA622EE8C,
    0xD1DD9491,
    0xC0DD25A0,
    0xF9E70AB6,
    0xF0C31573,
    0x7058CE4E,
    0x7188E606,
    0x00E5AB33,
    0xD258B060,
    0x72766564,
)
_SHA256_ROUND_CONSTANTS = (
    0x428A2F98,
    0x71374491,
    0xB5C0FBCF,
    0xE9B5DBA5,
    0x3956C25B,
    0x59F111F1,
    0x923F82A4,
    0xAB1C5ED5,
    0xD807AA98,
    0x12835B01,
    0x243185BE,
    0x550C7DC3,
    0x72BE5D74,
    0x80DEB1FE,
    0x9BDC06A7,
    0xC19BF174,
    0xE49B69C1,
    0xEFBE4786,
    0x0FC19DC6,
    0x240CA1CC,
    0x2DE92C6F,
    0x4A7484AA,
    0x5CB0A9DC,
    0x76F988DA,
    0x983E5152,
    0xA831C66D,
    0xB00327C8,
    0xBF597FC7,
    0xC6E00BF3,
    0xD5A79147,
    0x06CA6351,
    0x14292967,
    0x27B70A85,
    0x2E1B2138,
    0x4D2C6DFC,
    0x53380D13,
    0x650A7354,
    0x766A0ABB,
    0x81C2C92E,
    0x92722C85,
    0xA2BFE8A1,
    0xA81A664B,
    0xC24B8B70,
    0xC76C51A3,
    0xD192E819,
    0xD6990624,
    0xF40E3585,
    0x106AA070,
    0x19A4C116,
    0x1E376C08,
    0x2748774C,
    0x34B0BCB5,
    0x391C0CB3,
    0x4ED8AA4A,
    0x5B9CCA4F,
    0x682E6FF3,
    0x748F82EE,
    0x78A5636F,
    0x84C87814,
    0x8CC70208,
    0x90BEFFFA,
    0xA4506CEB,
    0xBEF9A3F7,
    0xC67178F2,
)
_SHA256_ADJUSTMENT = 0xC9DC06A7
_SHA256_BLOCK_CONSTANTS = (
    *_SHA256_ROUND_CONSTANTS[:14],
    _SHA256_ADJUSTMENT,
    *_SHA256_ROUND_CONSTANTS[15:],
)
_SHA256_SIGMA0_ADJUSTMENT = 0x059C0B80
_SHA256_SIGMA1_ADJUSTMENT = 0x000B92C0

_CS64_COEFFICIENTS = (
    (0xE82E91B1, 0xB32700D0),
    (0x44DE24C6, 0x88DFF51D),
    (0x3BEB65BC, 0x29514038),
    (0xC89C5933, 0xB328CBDF),
    (0x8D1EC211, 0xD405B4D5),
    (0x314EF5D5, 0x26E55F3C),
    (0xE92491B1, 0x607801C6),
    (0xF0A5B9D5, 0x82B2C1FB),
    (0x06064CF3, 0xFA51A3DA),
    (0xDA79FA60, 0x207CC464),
    (0xBED20560, 0x3C3C74F3),
    (0x89F9C9F8, 0xD2D14B61),
    (0x35FA38C6, 0xBB04A2C1),
    (0xCB49E3C6, 0xC5626167),
)
_CS64_FACTOR = 0x82893933
_CS64_ADJUSTMENT0 = 0xF2F90B1A
_CS64_ADJUSTMENT1 = 0x0B1A0000

_U32_MASK = 0xFFFFFFFF


def _rol16(value: int) -> int:
    """Rotate a 32-bit value left by 16 bits."""
    value &= _U32_MASK
    return ((value << 16) | (value >> 16)) & _U32_MASK


def _words_le4_even(data: bytes) -> list[int]:
    """Split data into little-endian 32-bit words, zero-padded to an even count."""
    padded = data + b"\x00" * ((-len(data)) % 4)
    if not padded:
        return []
    words = list(struct.unpack(f"<{len(padded) // 4}I", padded))
    if len(words) % 2:
        words.append(0)
    return words


def _sigma0(value: int) -> int:
    """SHA-256 small sigma zero, truncating the combined rotations once."""
    return (
        (value >> 7) ^ (value << 25) ^ (value >> 18) ^ (value << 14) ^ (value >> 3)
    ) & _U32_MASK


def _sigma1(value: int) -> int:
    """SHA-256 small sigma one, truncating the combined rotations once."""
    return (
        (value >> 17) ^ (value << 15) ^ (value >> 19) ^ (value << 13) ^ (value >> 10)
    ) & _U32_MASK


def _sha256_rounds(
    state: tuple[int, ...], words: list[int], first_round: int = 0
) -> tuple[int, ...]:
    """Run SHA-256 rounds, optionally resuming inside the first block."""
    a, b, c, d, e, f, g, h = state
    mask = _U32_MASK
    constants = (
        _SHA256_BLOCK_CONSTANTS if first_round == 14 else _SHA256_ROUND_CONSTANTS
    )
    # Multiplying a 32-bit word by 2**32 + 1 repeats it in 64 bits.
    # A right shift then has ROTR's low 32 bits, with no separate left shift.
    # The final additions mask off the unused high bits.
    aligned = min(64, ((first_round + 7) // 8) * 8)
    for index in range(first_round, aligned):
        rot_e = e * 0x100000001
        rot_a = a * 0x100000001
        t1 = (
            h
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (g ^ (e & (f ^ g)))
            + constants[index]
            + words[index]
        )
        t2 = ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22)) + ((a & b) | (c & (a | b)))
        a, b, c, d, e, f, g, h = (t1 + t2) & mask, a, b, c, (d + t1) & mask, e, f, g
    # Eight rounds return the working-register names to their original order.
    # Rotate their roles in the expressions instead of moving eight values
    # after every round; only the two updated registers need assignments.
    for index in range(aligned, 64, 8):
        rot_e = e * 0x100000001
        rot_a = a * 0x100000001
        t1 = (
            h
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (g ^ (e & (f ^ g)))
            + constants[index]
            + words[index]
        )
        d = (d + t1) & mask
        h = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((a & b) | (c & (a | b)))
        ) & mask
        rot_e = d * 0x100000001
        rot_a = h * 0x100000001
        t1 = (
            g
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (f ^ (d & (e ^ f)))
            + constants[index + 1]
            + words[index + 1]
        )
        c = (c + t1) & mask
        g = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((h & a) | (b & (h | a)))
        ) & mask
        rot_e = c * 0x100000001
        rot_a = g * 0x100000001
        t1 = (
            f
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (e ^ (c & (d ^ e)))
            + constants[index + 2]
            + words[index + 2]
        )
        b = (b + t1) & mask
        f = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((g & h) | (a & (g | h)))
        ) & mask
        rot_e = b * 0x100000001
        rot_a = f * 0x100000001
        t1 = (
            e
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (d ^ (b & (c ^ d)))
            + constants[index + 3]
            + words[index + 3]
        )
        a = (a + t1) & mask
        e = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((f & g) | (h & (f | g)))
        ) & mask
        rot_e = a * 0x100000001
        rot_a = e * 0x100000001
        t1 = (
            d
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (c ^ (a & (b ^ c)))
            + constants[index + 4]
            + words[index + 4]
        )
        h = (h + t1) & mask
        d = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((e & f) | (g & (e | f)))
        ) & mask
        rot_e = h * 0x100000001
        rot_a = d * 0x100000001
        t1 = (
            c
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (b ^ (h & (a ^ b)))
            + constants[index + 5]
            + words[index + 5]
        )
        g = (g + t1) & mask
        c = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((d & e) | (f & (d | e)))
        ) & mask
        rot_e = g * 0x100000001
        rot_a = c * 0x100000001
        t1 = (
            b
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (a ^ (g & (h ^ a)))
            + constants[index + 6]
            + words[index + 6]
        )
        f = (f + t1) & mask
        b = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((c & d) | (e & (c | d)))
        ) & mask
        rot_e = f * 0x100000001
        rot_a = b * 0x100000001
        t1 = (
            a
            + ((rot_e >> 6) ^ (rot_e >> 11) ^ (rot_e >> 25))
            + (h ^ (f & (g ^ h)))
            + constants[index + 7]
            + words[index + 7]
        )
        e = (e + t1) & mask
        a = (
            t1
            + ((rot_a >> 2) ^ (rot_a >> 13) ^ (rot_a >> 22))
            + ((b & c) | (d & (b | c)))
        ) & mask
    return a, b, c, d, e, f, g, h


def _expand_sha256_schedule(words: list[int], first_word: int = 16) -> None:
    """Expand SHA-256 words, combining rotations before modular addition."""
    mask = _U32_MASK
    for index in range(first_word, 64):
        x, y = words[index - 2], words[index - 15]
        # Rotations can retain their high bits until the final sum is masked.
        sigma1 = (x >> 17) ^ (x << 15) ^ (x >> 19) ^ (x << 13) ^ (x >> 10)
        sigma0 = (y >> 7) ^ (y << 25) ^ (y >> 18) ^ (y << 14) ^ (y >> 3)
        words.append((sigma1 + words[index - 7] + sigma0 + words[index - 16]) & mask)


@lru_cache(maxsize=1)
def _sha256_init(data: bytes) -> tuple[int, ...]:
    """Compute the initial SHA-256 state for token data."""
    mask = _U32_MASK
    words = [0] * 14 + [int.from_bytes(data[:3], "big")]
    words.append(int.from_bytes(data[3:7], "big"))
    for index in range(16, 30):
        value = _SHA256_SCHEDULE[index - 16]
        if index - 2 >= 14:
            value += (
                (_sigma1(words[index - 2]) ^ _SHA256_SIGMA1_ADJUSTMENT)
                if index == 16
                else _sigma1(words[index - 2])
            )
        if index - 7 >= 14:
            value += words[index - 7]
        if index - 15 >= 14:
            value += (
                (_sigma0(words[index - 15]) ^ _SHA256_SIGMA0_ADJUSTMENT)
                if index == 29
                else _sigma0(words[index - 15])
            )
        words.append(value & mask)
    words.append(
        (
            _sigma1(words[28])
            + words[23]
            + _sigma0(words[15])
            + words[14]
            + _SHA256_ADJUSTMENT
            - _SHA256_ROUND_CONSTANTS[14]
        )
        & mask
    )
    _expand_sha256_schedule(words, 31)
    working = _sha256_rounds(_SHA256_STATE, words, 14)
    return tuple((x + y) & mask for x, y in zip(_SHA256_INITIAL, working))


def _sha256_digest(data: bytes) -> bytes:
    """Compute the SHA-256 digest for token data."""
    if len(data) < 7:
        raise ValueError("Token salt must contain at least seven bytes")
    mask = _U32_MASK
    length = 57 + len(data)
    padded = data[7:] + b"\x80" + b"\x00" * ((55 - length) % 64)
    padded += struct.pack(">Q", length * 8)
    state = _sha256_init(data[:7])
    for offset in range(0, len(padded), 64):
        words = list(struct.unpack(">16I", padded[offset : offset + 64]))
        _expand_sha256_schedule(words)
        working = _sha256_rounds(state, words)
        state = tuple((x + y) & mask for x, y in zip(state, working))
    return struct.pack(">8I", *state)


def _cs64_digest(data: bytes, digest: bytes) -> tuple[int, int]:
    """Compute the CS64 digest words for token data."""
    mask = _U32_MASK
    key_a, key_b = struct.unpack_from("<II", digest)
    key_a |= 1
    key_b |= 1
    factors = (
        (key_a * _CS64_FACTOR) & mask,
        (key_b * _CS64_FACTOR) & mask,
    )
    terms = [
        (coefficient * factors[index % 2]) & mask
        for index, (coefficient, _) in enumerate(_CS64_COEFFICIENTS)
    ]
    offsets = [offset for _, offset in _CS64_COEFFICIENTS]
    for index, word in enumerate(_words_le4_even(b"\x00" + data)):
        term = word * (key_a if index % 2 == 0 else key_b)
        offset = _rol16(word) * (0xEF0569FB if index % 2 == 0 else 0xC31713DB)
        if index == 0:
            term += _CS64_ADJUSTMENT0 * factors[0]
            offset += _CS64_ADJUSTMENT1
        terms.append(term & mask)
        offsets.append(offset & mask)
    swap_acc = swap_last = state = acc = 0
    for index in range(0, len(terms), 2):
        x, y = terms[index], terms[index + 1]
        t = _rol16((offsets[index] + x) & mask)
        q = (t * 0x76F50F34) & mask
        swap_acc += (_rol16(q) * 0xC3EFEA97 + q) & mask
        t = _rol16((offsets[index + 1] + y) & mask)
        q = (t * 0x1881CE3C) & mask
        swap_last = (_rol16(q) * 0x35BD1EC9 + q) & mask
        swap_acc = (swap_acc + swap_last) & mask

        state = (state * key_a + x) & mask
        state = (_rol16(state) * 0xCF98B111) & mask
        state = (_rol16(state) * 0x87085B9F) & mask
        state = (_rol16(state) * 0x12CEB96D) & mask
        state = (_rol16(state) * 0x257E1D83) & mask
        acc += state
        t = (state * key_b + y) & mask
        t = (_rol16(t) * 0xA27416F5) & mask
        t = (_rol16(t) * 0xD38396FF) & mask
        state = (_rol16((_rol16(t) * 0x7C932B89) & mask) * 0xBFA49F69) & mask
        acc = (acc + state) & mask
    return swap_last ^ state, swap_acc ^ acc


@lru_cache(maxsize=1)
def _token_hash(data: bytes) -> tuple[str, str]:
    """Compute the token hash components."""
    digest = _sha256_digest(data)
    cs64 = struct.pack("<II", *_cs64_digest(data, digest)).hex().upper()
    return cs64, digest.hex().upper()


def generate_sec_ms_gec(unix_timestamp: Optional[float] = None) -> str:
    """
    Generates a v2 Sec-MS-GEC token value.

    The token combines CS64 and SHA256 digests in the format
    "<16 hex>-<64 hex>".

    Args:
        unix_timestamp (float): Value to use instead of the current time, for
            testing.

    Returns:
        str: The generated v2 token value.
    """
    if unix_timestamp is None:
        ticks = time.time()
    else:
        ticks = float(unix_timestamp)
    ticks += WIN_EPOCH
    ticks -= ticks % 300
    ticks *= S_TO_NS / 100
    str_to_hash = f"{ticks:.0f}{TOKEN}".encode("ascii")
    cs64, sha256 = _token_hash(str_to_hash)
    return f"{cs64}-{sha256}"




class _WS:
    """够用就好的 WebSocket 客户端：只发文本帧、只收文本/二进制帧。"""

    def __init__(self, timeout=20):
        self.sock = None
        self.buf = b""
        self.timeout = timeout

    def connect(self, query, connect_timeout=10):
        ctx = ssl.create_default_context()
        raw = socket.create_connection((HOST, 443), timeout=connect_timeout)
        self.sock = ctx.wrap_socket(raw, server_hostname=HOST)
        self.sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET %s?%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Pragma: no-cache\r\nCache-Control: no-cache\r\n"
            "Origin: chrome-extension://jdiccldimpdaibmpdkjnbmckianbfold\r\n"
            "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 "
            "Safari/537.36 Edg/143.0.0.0\r\n"
            "Accept-Encoding: gzip, deflate, br, zstd\r\n"
            "Accept-Language: en-US,en;q=0.9\r\n"
            "Cookie: muid=%s;\r\n\r\n" % (WS_PATH, query, HOST, key,
                                          uuid.uuid4().hex.upper())
        )
        self.sock.sendall(req.encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        status = head.split(b"\r\n")[0].decode("latin-1", "ignore")
        if "101" not in status:
            raise RuntimeError("语音服务握手失败：%s" % status)
        self.buf = rest

    def send_text(self, text):
        payload = text.encode("utf-8")
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("连接已关闭")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self):
        while True:
            b1, b2 = self._read(2)
            opcode = b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if b2 & 0x80:
                self._read(4)          # 服务端不会发掩码帧，兜底跳过
            payload = self._read(n)
            if opcode == 0x8:
                return "close", payload
            if opcode == 0x9:
                continue
            return ("text" if opcode == 1 else "bin"), payload

    def close(self):
        try:
            self.sock.sendall(b"\x88\x82\x00\x00\x00\x00\x03\xe8")
        except Exception as _e:
            _diag.swallow(_e, "moxiang_edge_tts.py:741")
        try:
            self.sock.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_edge_tts.py:745")


def _json_headers(ts):
    t = time.strftime("%a %b %d %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)",
                      time.gmtime(ts))
    return t


# ---------------- 连接复用：切换语音库「跟手」的关键 ----------------
# 实测本机：一次冷连接（TCP+TLS+WebSocket 握手 + speech.config）约 1.4 秒，
# 而同一连接上再来一轮合成只要 0.5 秒。所以按下 Ctrl+Shift+方向键时那一下
# 迟滞，七成是在等握手，不是等合成。这里保留几条已握手的空闲连接，并在每次
# 合成结束后立刻在后台补上，保证下一次开口（尤其是刚切库就要念库名）不用等。
_POOL = []
_POOL_LOCK = threading.Lock()
# 三条：一条正在合成、一条留给「切库/切语速」立即使用、一条备用。
# 旧值 2 条时，切换瞬间旧任务还占着唯一的热连接，新任务只能现连（约
# 1.4 秒），这就是「按了切换键要等两秒才出声」的真正原因。
_POOL_MAX = 6
_POOL_TTL = 120.0          # 摸过的连接最多闲置两分钟；服务端先断也没关系，会重连
_PREFETCHING = [0]


def _open_conn(connect_timeout=8, receive_timeout=20):
    """建一条已完成握手、且已发过 speech.config 的连接。"""
    query = (
        "TrustedClientToken=%s&ConnectionId=%s&Sec-MS-GEC=%s"
        "&Sec-MS-GEC-Version=2-%s"
        % (TOKEN, uuid.uuid4().hex, generate_sec_ms_gec(), CHROMIUM_VERSION)
    )
    ws = _WS(timeout=receive_timeout)
    try:
        ws.connect(query, connect_timeout=connect_timeout)
        # 同一连接上的多轮合成都用这一份配置，只需发一次。
        ws.send_text(
            "X-Timestamp:%s\r\nContent-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":'
            '{"sentenceBoundaryEnabled":"true","wordBoundaryEnabled":"false"},'
            '"outputFormat":"%s"}}}}\r\n'
            % (_json_headers(time.time()), AUDIO_FORMAT)
        )
    except Exception:
        try:
            ws.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_edge_tts.py:792")
        raise
    ws.idle_at = time.time()
    return ws


def _take_conn():
    now = time.time()
    with _POOL_LOCK:
        while _POOL:
            ws = _POOL.pop()
            if now - getattr(ws, "idle_at", 0.0) <= _POOL_TTL:
                return ws
            try:
                ws.close()
            except Exception:
                pass
    return None


def _put_conn(ws):
    ws.idle_at = time.time()
    with _POOL_LOCK:
        keep = len(_POOL) < _POOL_MAX
        if keep:
            _POOL.append(ws)
    if not keep:
        try:
            ws.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_edge_tts.py:822")
    prewarm()


def prewarm(want=None):
    """后台把连接池补满（不阻塞调用方，重复调用无副作用）。

    连接是「一次握手约 1.4 秒」的重资源，池空时才去握手，用户听到的就是
    切库前那一段停顿。这里一次就把缺的几条**并行**补齐（旧实现逐条递归，
    补满 6 条要八九秒，连续切库仍然会撞上空池）。断网时每条都失败即自然
    停下，不会无休止重连。
    """
    with _POOL_LOCK:
        need = _POOL_MAX - len(_POOL) - _PREFETCHING[0]
        if want is not None:
            need = min(need, max(0, int(want)))
        if need <= 0:
            return
        _PREFETCHING[0] += need

    def work():
        ws = None
        try:
            ws = _open_conn()
        except Exception:
            ws = None
        finally:
            with _POOL_LOCK:
                _PREFETCHING[0] -= 1
        if ws is None:
            return
        with _POOL_LOCK:
            if len(_POOL) < _POOL_MAX:
                ws.idle_at = time.time()
                _POOL.append(ws)
                return
        try:
            ws.close()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_edge_tts.py:861")

    for _ in range(need):
        threading.Thread(target=work, daemon=True).start()


def _synth_on(ws, text, voice, rate_pct):
    """在已握手的连接上跑一轮合成，返回 MP3 字节。"""
    audio = bytearray()
    rate = ("+%d%%" % rate_pct) if rate_pct >= 0 else ("%d%%" % rate_pct)
    ssml = (
        "<speak version='1.0' "
        "xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='zh-CN'>"
        "<voice name='%s'><prosody pitch='+0Hz' rate='%s' volume='+0%%'>"
        "%s</prosody></voice></speak>" % (voice, rate, text)
    )
    ws.send_text(
        "X-RequestId:%s\r\nContent-Type:application/ssml+xml\r\n"
        "X-Timestamp:%sZ\r\nPath:ssml\r\n\r\n%s"
        % (uuid.uuid4().hex, time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
           ssml)
    )
    while True:
        kind, payload = ws.recv()
        if kind == "close":
            raise EOFError("连接已关闭")
        if kind == "text":
            path = b""
            head = payload.split(b"\r\n\r\n", 1)[0]
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"path:"):
                    path = line.split(b":", 1)[1].strip()
            if path == b"turn.end":
                break
        else:
            if len(payload) < 2:
                continue
            n = struct.unpack(">H", payload[:2])[0]
            audio += payload[2 + n:]
    if not audio:
        raise RuntimeError("语音服务没有返回音频")
    return bytes(audio)


def synthesize(text, voice="zh-CN-XiaoxiaoNeural", rate_pct=0,
               connect_timeout=8, receive_timeout=20):
    """把一段文字合成成 MP3 字节串。失败抛异常，由上层回退系统语音。"""
    if os.environ.get("MOXIANG_EDGE_OFFLINE"):
        # 排障开关：设为 1 即当作断网处理，用来验证回退路径。
        raise RuntimeError("在线语音已禁用（MOXIANG_EDGE_OFFLINE）")
    text = "".join(ch for ch in (text or "") if ch >= " " or ch in "\n\t")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    ws = _take_conn()
    if ws is None:
        # 池里没有热连接：现连（约 1.4 秒），不留退路，失败直接抛给上层。
        ws = _open_conn(connect_timeout, receive_timeout)
        try:
            audio = _synth_on(ws, text, voice, rate_pct)
        except Exception:
            try:
                ws.close()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_edge_tts.py:923")
            raise
    else:
        try:
            audio = _synth_on(ws, text, voice, rate_pct)
        except Exception:
            # 热连接被服务端闲置关闭是正常现象：换新连接重试一次即可。
            try:
                ws.close()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_edge_tts.py:933")
            ws = _open_conn(connect_timeout, receive_timeout)
            try:
                audio = _synth_on(ws, text, voice, rate_pct)
            except Exception:
                try:
                    ws.close()
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_edge_tts.py:941")
                raise
    _put_conn(ws)
    return audio


class MciPlayer:
    """用 Windows MCI 播放 MP3。

    选 MCI 而不是第三方音频库：系统自带、无需额外依赖、能查播放进度与时长，
    停止是即时的（mciSendString 的 stop 不受解码线程阻塞）。
    """

    _lock = threading.Lock()

    def __init__(self):
        self.alias = "moxiang_tts_%d_%s" % (os.getpid(), uuid.uuid4().hex[:6])
        self.path = None
        self.opened = False

    def _cmd(self, cmd, get=False):
        import ctypes
        buf = ctypes.create_unicode_buffer(256) if get else None
        try:
            rc = ctypes.windll.winmm.mciSendStringW(
                cmd, buf, 256 if get else 0, None)
        except Exception:
            return -1, ""
        return rc, (buf.value if get else "")

    def play_file(self, path):
        self.path = path
        with self._lock:
            rc, _ = self._cmd('open "%s" type mpegvideo alias %s'
                              % (path, self.alias))
            if rc != 0:
                rc, _ = self._cmd('open "%s" alias %s' % (path, self.alias))
            if rc != 0:
                return False
            self.opened = True
            rc, _ = self._cmd("play %s" % self.alias)
            return rc == 0

    def mode(self):
        if not self.opened:
            return ""
        with self._lock:
            return self._cmd("status %s mode" % self.alias, True)[1]

    def length_ms(self):
        if not self.opened:
            return 0
        with self._lock:
            try:
                return int(self._cmd("status %s length" % self.alias, True)[1])
            except Exception:
                return 0

    def position_ms(self):
        if not self.opened:
            return 0
        with self._lock:
            try:
                return int(self._cmd("status %s position" % self.alias, True)[1])
            except Exception:
                return 0

    def close(self):
        with self._lock:
            if self.opened:
                self._cmd("stop %s" % self.alias)
                self._cmd("close %s" % self.alias)
                self.opened = False
        if self.path:
            try:
                os.unlink(self.path)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_edge_tts.py:1018")
            self.path = None


def play_with_mci(audio, on_start=None, should_stop=None):
    """播放一段 MP3 并等待播完；should_stop() 返回 True 时立刻中断。

    on_start(length_ms) 用来把段时长告诉上层，便于切换参数时估算续读位置。
    返回 True 表示正常播完，False 表示被中断或播放失败。
    """
    fd, path = tempfile.mkstemp(prefix="moxiang_tts_", suffix=".mp3")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(audio)
        player = MciPlayer()
        try:
            if not player.play_file(path):
                return False
            length = player.length_ms() or 0
            if not length:
                # MCI 偶尔读不到长度（返回 0），此时 position 判据全部失效，
                # 短句（如「康康」）会在声卡缓冲还没放完时就被 close，
                # 听起来像只念了半个字。按 48kbit/s 码率从字节数估时长兜底。
                length = int(len(audio) / 6.0)
            if on_start:
                try:
                    on_start(length)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_edge_tts.py:1046")
            started = time.time()
            idle = 0
            while True:
                if should_stop and should_stop():
                    return False
                mode = player.mode()
                if mode == "playing":
                    idle = 0
                elif mode in ("stopped", "paused"):
                    idle += 1
                    if idle >= 2:
                        # MCI 报 stopped 时声卡缓冲里还压着一两百毫秒音频，
                        # 立刻 close 会把最后一个字切掉——短句最明显，
                        # 例如「康康」被念成「康」。位置没到末尾就先等，
                        # 到了末尾再留一段缓冲余量才释放设备。
                        elapsed = time.time() - started
                        pos = player.position_ms()
                        too_early = (length and elapsed
                                     < length / 1000.0 - 0.15)
                        if too_early or (length and pos
                                         and pos < length - 150):
                            idle = 0
                        else:
                            time.sleep(0.25)
                            return True
                else:
                    # 状态查不到时按已知时长兜底，避免卡死
                    if length and (time.time() - started) * 1000 > length + 600:
                        return True
                    if not length and time.time() - started > 30:
                        return True
                time.sleep(0.05)
        finally:
            player.close()
    finally:
        try:
            os.unlink(path)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_edge_tts.py:1085")
