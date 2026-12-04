# -*- coding: utf-8 -*-
"""公开在线语音（免密钥）：百度翻译 TTS。

为什么是百度
------------
用户没有火山引擎 / 阿里云百炼的密钥，微软 Edge 自然语音已经接入。实测了
一圈「不需要密钥就能用的中文在线语音」，只有百度这条现在稳定可用：

  * 百度翻译 TTS   https://fanyi.baidu.com/gettts     → 可用，mp3，单次约 600 字
  * 搜狗翻译 TTS   https://fanyi.sogou.com/...        → 返回网页，已失效
  * 有道词典 TTS   https://dict.youdao.com/dictvoice   → 500
  * 腾讯翻译君     https://transmart.qq.com/api/imt    → 网络不可达
  * Google 翻译    https://translate.google.com/tts    → 网络不可达（502）
  * tts.baidu.com/text2audio（官方 Web 接口）          → 需要 token，返回错误 JSON

火山引擎（豆包音色）、阿里 Qwen-TTS、讯飞、腾讯云虽然音质更好，但都必须
自备 appid / api-key，因此不接入。

实现要点
--------
1. 只用标准库（urllib）：不增加安装包依赖。
2. 单次请求控制在 300 字以内（实测 600 字可以，但 1000 字直接 503；
   留足余量，且短段能更快出声）。
3. 接口返回 HTML/JSON 而不带 Content-Type: audio/* 时一律当作失败并抛出，
   由朗读进程回退到系统语音并在状态栏说明，绝不静默。
4. 语速：-10..10 档映射到百度 spd 1..7（5 为正常）。
"""

import urllib.parse
import urllib.request

URL = "https://fanyi.baidu.com/gettts"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
MAX_CHARS = 300            # 单次请求上限（接口实测约 600 字，留一半余量）

VOICES = [
    {"id": "baidu:zh", "kind": "baidu", "name": "百度在线（女声）"},
]


def voices():
    """公开在线语音列表：不需要任何配置，永远可用。"""
    return [dict(v) for v in VOICES]


def load():
    """保持与旧云端接口一致的签名；公开语音不需要配置。"""
    return {}


def save(cfg):
    return True


def _spd(rate_level):
    """界面档位 5..100（20 正常）→ 百度 spd 1..7（5 正常）。

    百度只有 7 档，20~100 用满 5→7；再往上按档位线性放大就饱和了，
    但这是接口本身的限制，不是我们丢参数。
    """
    try:
        level = float(rate_level or 20)
    except Exception:
        level = 20.0
    spd = 5 + (level - 20) * 0.025
    return int(max(1, min(7, round(spd))))


def synthesize(text, voice_id="", rate_level=0, cfg=None):
    """合成一段文本，返回 mp3 字节。失败抛异常（含服务端返回的错误原因）。

    超过单次上限时按句切块分别请求再拼接（都是同码率 mp3，MCI 能连续播放），
    绝不静默丢字。
    """
    text = (text or "").strip()
    if not text:
        return b""
    out = []
    for chunk in _chunks(text, MAX_CHARS):
        out.append(_fetch(chunk, rate_level))
    return b"".join(out)


def _chunks(text, limit):
    """按标点优先切块，避免把一句话从中间劈开。"""
    if len(text) <= limit:
        return [text]
    out, buf = [], ""
    for ch in text:
        buf += ch
        if len(buf) >= limit:
            cut = max(buf.rfind("。"), buf.rfind("！"), buf.rfind("？"),
                      buf.rfind("；"), buf.rfind("\n"))
            if cut >= limit // 2:          # 找到靠后的句末标点就断开
                out.append(buf[:cut + 1])
                buf = buf[cut + 1:]
            else:
                out.append(buf)
                buf = ""
    if buf.strip():
        out.append(buf)
    return [c for c in out if c.strip()]


def _fetch(text, rate_level):
    spd = _spd(rate_level)
    url = "%s?lan=zh&text=%s&spd=%d&source=web" % (
        URL, urllib.parse.quote(text), spd)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://fanyi.baidu.com/",
        "Accept": "audio/mpeg,audio/*;q=0.9,*/*;q=0.8",
    })
    last = None
    for _ in range(2):          # 偶发 5xx / 断流重试一次
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                body = r.read()
            if "audio" in ctype and (body[:1] == b"\xff" or body[:3] == b"ID3"):
                return body
            raise RuntimeError("接口返回的不是音频（%s）" % (ctype or "未知类型"))
        except Exception as e:
            last = e
    raise RuntimeError(str(last) or "百度在线语音请求失败")
