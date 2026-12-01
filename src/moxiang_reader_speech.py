# -*- coding: utf-8 -*-
"""墨香电子书阅读器 - 独立朗读服务进程。

设计目的：把 WinRT（OneCore 语音）与 SAPI（桌面语音）的朗读放在独立进程，
与阅读器主窗口的 STA 消息循环彻底隔离。即使朗读进程异常退出，阅读器本身
不受影响（崩溃风险隔离）。

通信协议：主程序通过 stdin 写入一行 JSON 指令，本进程通过 stdout 回一行
JSON 状态。支持的指令：
  {"cmd":"list"}                        列出全部可用语音
  {"cmd":"speak","text":...,"voice":id,"rate":0,"name":...}
  {"cmd":"stop"}
  {"cmd":"quit"}

语音库覆盖范围：
  - SAPI 桌面语音（如 Huihui Desktop、Zira Desktop）：win32com SAPI.SpVoice
  - OneCore / WinRT 语音（如 Huihui、Yaoyao、Kangkang）：SpeechSynthesizer
  两者动态枚举；用户新装任意语音库，重启后自动出现在列表。

语速：统一使用 -10..+10 的档位，对外呈现为 5 的倍数（如 15/20/…），
内部按比例换算：档位 n → SAPI Rate=n，WinRT SSML rate=(n*10)%。
"""

import asyncio
import json
import sys
import threading
import time

# SAPI 桌面语音（同步朗读，独立线程内执行）
try:
    import win32com.client as _client
except Exception:
    _client = None

# WinRT / OneCore 语音（异步合成 + MediaPlayer 播放）
try:
    from winrt.windows.media.speechsynthesis import SpeechSynthesizer as _Synth
    from winrt.windows.media.playback import MediaPlayer as _Player
    from winrt.windows.media.core import MediaSource as _MediaSource
except Exception:
    _Synth = _Player = _MediaSource = None


def sapi_voices():
    out = []
    if _client is None:
        return out
    try:
        v = _client.Dispatch("SAPI.SpVoice")
        for t in v.GetVoices():
            try:
                out.append({"id": "sapi:" + t.GetDescription(),
                            "name": t.GetDescription(),
                            "kind": "sapi"})
            except Exception:
                pass
    except Exception:
        pass
    return out


def winrt_voices():
    out = []
    if _Synth is None:
        return out
    try:
        for v in _Synth.all_voices:
            try:
                out.append({"id": "winrt:" + v.id,
                            "name": v.display_name,
                            "kind": "winrt",
                            "language": v.language,
                            "raw_id": v.id})
            except Exception:
                pass
    except Exception:
        pass
    return out


def all_voices():
    return sapi_voices() + winrt_voices()


def xml_escape(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace('"', "&quot;"))


def build_ssml(text, voice_raw_id, rate_level):
    # rate_level: -10..10；映射为百分比（每档 10%）
    pct = int(rate_level * 10)
    rate_attr = ("+%d%%" % pct) if pct >= 0 else ("%d%%" % pct)
    lang = "zh-CN"
    voice_tag = ('<voice name="%s">' % xml_escape(voice_raw_id)) if voice_raw_id else ""
    return ('<speak version="1.0" '
            'xmlns="http://www.w3.org/2001/10/Synthesis" xml:lang="%s">'
            '%s<prosody rate="%s">%s</prosody>%s</speak>'
            % (lang, voice_tag, rate_attr, xml_escape(text),
               "</voice>" if voice_tag else ""))


class SpeechEngine:
    """在独立 asyncio 循环里串行执行朗读指令。

    每次 speak 分配一个递增代号 _gen：旧任务在每一句/每一轮检查代号是否
    仍然有效，失效即退出。这样快速切换语音库或改语速时不会出现两个任务
    同时发声，也避免旧任务收尾时误把新任务的 player 置空。
    """

    def __init__(self):
        self.stop_flag = threading.Event()
        self.current_kind = None
        self.sapi_voice = None
        self.winrt_synth = None
        self.player = None
        self.loop = None
        self._thread = None
        self._gen = 0
        self._gen_lock = threading.Lock()

    # ---------- SAPI ----------
    def _speak_sapi(self, text, voice_id, rate_level, gen):
        if _client is None:
            return
        v = _client.Dispatch("SAPI.SpVoice")
        try:
            for t in v.GetVoices():
                if "sapi:" + t.GetDescription() == voice_id:
                    v.Voice = t
                    break
        except Exception:
            pass
        try:
            v.Rate = max(-10, min(10, int(rate_level)))
        except Exception:
            pass
        self.stop_flag.clear()
        # SVSFDefault=0 同步朗读；分句缩短到 60 字，停止最多读完一小句
        for seg in _split_text(text, 60):
            if gen != self._gen or self.stop_flag.is_set():
                break
            try:
                v.Speak(seg, 0)
            except Exception:
                break

    # ---------- WinRT ----------
    async def _speak_winrt(self, text, voice_id, rate_level, gen):
        if _Synth is None or _Player is None:
            return
        raw_id = ""
        for item in winrt_voices():
            if item["id"] == voice_id:
                raw_id = item.get("raw_id", "")
                break
        synth = _Synth()
        if raw_id:
            for v in _Synth.all_voices:
                if v.id == raw_id:
                    synth.voice = v
                    break
        ssml = build_ssml(text, raw_id, rate_level)
        stream = await synth.synthesize_ssml_to_stream_async(ssml)
        if gen != self._gen:
            return
        player = _Player()
        self.player = player
        player.source = _MediaSource.create_from_stream(stream, "audio/wav")
        self.stop_flag.clear()
        player.play()
        # 优先用媒体自然时长判断是否播完，避免按字节估算提前截断
        try:
            dur = player.playback_session.natural_duration.total_seconds()
        except Exception:
            dur = 0.0
        total = stream.size
        for _ in range(600):
            if gen != self._gen or self.stop_flag.is_set():
                player.pause()
                break
            await asyncio.sleep(0.1)
            try:
                pos = player.position.total_seconds()
            except Exception:
                try:
                    pos = player.playback_session.position.total_seconds()
                except Exception:
                    break
            if dur > 0.2:
                done = pos >= dur - 0.25
            else:
                done = pos * 32000 >= total
            if done:
                break
        try:
            player.pause()
        except Exception:
            pass
        if gen == self._gen:
            self.player = None

    # ---------- 调度 ----------
    def speak(self, text, voice, rate_level):
        self.stop()
        with self._gen_lock:
            self._gen += 1
            gen = self._gen
        kind = voice.get("kind") if isinstance(voice, dict) else "sapi"
        vid = voice.get("id", "") if isinstance(voice, dict) else ""
        self.current_kind = kind
        if kind == "sapi":
            t = threading.Thread(target=self._speak_sapi,
                                 args=(text, vid, rate_level, gen), daemon=True)
            t.start()
            self._thread = t
        else:
            # WinRT 异步循环放到独立线程，避免阻塞 stdin 指令接收（stop 要即时）
            def runner():
                loop = asyncio.new_event_loop()
                self.loop = loop
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(
                        self._speak_winrt(text, vid, rate_level, gen))
                except Exception:
                    pass
                finally:
                    loop.close()
                    if self.loop is loop:
                        self.loop = None
            t = threading.Thread(target=runner, daemon=True)
            t.start()
            self._thread = t

    def stop(self):
        self.stop_flag.set()
        if self.player is not None:
            try:
                self.player.pause()
            except Exception:
                pass
        # SAPI 的 Speak 是同步阻塞，无法强杀线程；Stop 通过标志阻止下一句，
        # 当前句最多读完 60 字。新任务用代号让旧任务在下一句前自行退出。


def emit(obj):
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _split_text(text, limit=180):
    """按标点与长度切分，便于停止时快速响应。"""
    import re
    parts = re.split(r"(?<=[。！？!?；;\n])", text)
    out = []
    buf = ""
    for p in parts:
        if len(buf) + len(p) > limit and buf:
            out.append(buf)
            buf = ""
        buf += p
    if buf:
        out.append(buf)
    return out or [text]


def main():
    emit({"event": "ready"})
    engine = SpeechEngine()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            emit({"event": "error", "message": "invalid json"})
            continue
        cmd = req.get("cmd")
        if cmd == "list":
            emit({"event": "voices", "voices": all_voices()})
        elif cmd == "speak":
            voice = req.get("voice") or {}
            engine.speak(req.get("text", ""), voice,
                         int(req.get("rate", 0)))
            emit({"event": "speaking", "voice": voice.get("name", "")})
        elif cmd == "stop":
            engine.stop()
            emit({"event": "stopped"})
        elif cmd == "quit":
            engine.stop()
            emit({"event": "bye"})
            break
    try:
        sys.exit(0)
    except SystemExit:
        pass


if __name__ == "__main__":
    main()
