# -*- coding: utf-8 -*-
"""电子书阅读器 - 独立朗读服务进程。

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
        # 当前朗读任务的全文与「正在播放的段」起始字符偏移。切换语音库/语速
        # 时用它从当前位置续读，而不是回到正文开头重读标题。
        self._job_text = ""
        self._job_offset = 0
        self._job_active = False
        self._job_seq = None
        self._job_seg_len = 0
        self._job_seg_dur = 0.0
        self._job_seg_start = time.time()
        self._job_lock = threading.Lock()

    # ---------- SAPI ----------
    def _speak_sapi(self, text, voice_id, rate_level, gen):
        if _client is None:
            return
        v = _client.Dispatch("SAPI.SpVoice")
        self.sapi_voice = v          # stop() 用 SVSFPurgeBeforeSpeak 即时打断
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
        # SVSFDefault=0 同步朗读；分句压到 25 字，切换时最多等这一小句
        # 念完（约 1 秒）。每句开始前记录全文偏移与本句起点，供参数
        # 热切换时从「当前句」继续，而不是回到正文开头重读标题。
        off = 0
        for seg in _split_text(text, 25):
            if gen != self._gen or self.stop_flag.is_set():
                break
            with self._job_lock:
                self._job_offset = off
                self._job_seg_len = len(seg)
                self._job_seg_dur = len(seg) / 5.0
                self._job_seg_start = time.time()
            off += len(seg)
            try:
                v.Speak(seg, 0)
            except Exception:
                break

    # ---------- WinRT ----------
    async def _speak_winrt(self, text, voice_id, rate_level, gen):
        """分段合成 + 逐段播放，让切换快捷键即时生效。

        旧实现把整篇 6000 字正文一次性 synthesize_ssml_to_stream_async：
        实测 3190 字要 1.1 秒、6000 字约 2 秒，期间 await 无法取消，
        按切换语音库/语速的快捷键必须等整篇合成完才有声音，连按几下
        又堆积多个长任务，表现为「延迟非常大」「按好几下才突然生效」。
        改成 200 字一段后：首段合成约 0.06 秒即可出声；stop() 会立刻
        pause 当前段并让旧代号失效，切换最多等当前这一小段。
        """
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
        self.stop_flag.clear()
        off = 0
        for seg in _split_text(text, 200):
            if gen != self._gen or self.stop_flag.is_set():
                break
            with self._job_lock:
                self._job_offset = off
                self._job_seg_len = len(seg)
                self._job_seg_dur = 0.0
                self._job_seg_start = time.time()
            off += len(seg)
            ssml = build_ssml(seg, raw_id, rate_level)
            try:
                stream = await synth.synthesize_ssml_to_stream_async(ssml)
            except Exception:
                break
            if gen != self._gen or self.stop_flag.is_set():
                break
            player = _Player()
            self.player = player
            try:
                player.source = _MediaSource.create_from_stream(
                    stream, "audio/wav")
                player.play()
            except Exception:
                break
            sess = player.playback_session
            try:
                dur = sess.natural_duration.total_seconds()
            except Exception:
                dur = 0.0
            total = stream.size
            # MediaPlayer.position 在部分 WinRT 版本上恒为 0；若只按位置
            # 判断，这一段播完后朗读线程不会退出：短提示念完 done 不回来，
            # 正文只能等兜底定时器，长正文还会一直空转、speaking 卡死。
            # 这里以「音频字节数估算时长」做硬兜底，并优先读媒体会话位置。
            est = total / 48000.0 if total else 0.0
            limit = dur if dur > 0.2 else est
            seg_start = time.time()
            with self._job_lock:
                self._job_seg_dur = max(0.1, limit)
                self._job_seg_start = seg_start
            deadline = seg_start + max(120.0, (limit or 5) * 2 + 10)
            while time.time() < deadline:
                if gen != self._gen or self.stop_flag.is_set():
                    break
                await asyncio.sleep(0.05)
                # 硬兜底：即使 position 完全不可用，音频播完也退出
                if limit > 0.2 and time.time() - seg_start >= limit + 0.3:
                    break
                pos = 0.0
                try:
                    pos = sess.position.total_seconds()
                except Exception:
                    try:
                        pos = player.position.total_seconds()
                    except Exception:
                        pass
                if limit > 0.2:
                    done = pos >= limit - 0.25
                else:
                    done = pos * 32000 >= total
                if done:
                    break
            try:
                player.pause()
            except Exception:
                pass
            if gen != self._gen or self.stop_flag.is_set():
                break
        if gen == self._gen:
            self.player = None

    # ---------- 调度 ----------
    def _start_job(self, text, voice, rate_level, seq=None):
        """启动一次朗读任务，并记录全文与进度供参数热切换续读。"""
        self.stop()
        with self._gen_lock:
            self._gen += 1
            gen = self._gen
        with self._job_lock:
            self._job_text = text
            self._job_seq = seq
            self._job_offset = 0
            self._job_seg_len = 0
            self._job_seg_dur = 0.0
            self._job_seg_start = time.time()
            self._job_active = True
        # 语音库列表尚未加载时主程序会传空 dict；必须回退到 SAPI 默认语音，
        # 否则 kind=None 会误落进 WinRT 分支，而 WinRT 不可用时完全不发声。
        kind = ((voice.get("kind") or "sapi")
                if isinstance(voice, dict) else "sapi")
        vid = voice.get("id", "") if isinstance(voice, dict) else ""
        self.current_kind = kind

        def finish():
            # 朗读自然结束时回报主程序，让 speaking 状态复位。
            # 只有「当前最新任务」才算数：被 stop 或新任务取代的旧任务
            # gen 已失效，不会误把新任务的 speaking 清成 False。
            if gen == self._gen:
                with self._job_lock:
                    self._job_active = False
                emit({"event": "done", "seq": seq})

        if kind == "sapi":
            def sapi_runner():
                try:
                    self._speak_sapi(text, vid, rate_level, gen)
                finally:
                    finish()
            t = threading.Thread(target=sapi_runner, daemon=True)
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
                    finish()
            t = threading.Thread(target=runner, daemon=True)
            t.start()
            self._thread = t

    def speak(self, text, voice, rate_level, seq=None):
        self._start_job(text, voice, rate_level, seq)

    def _current_pos(self):
        """估算「当前正读到全文的第几个字」。

        用当前段起始偏移 + 段内已播放时间比例推算，避免 WinRT
        MediaPlayer.position 在部分机器上恒为 0 导致续读退回段首。
        """
        with self._job_lock:
            text = self._job_text
            off = self._job_offset
            seg_len = self._job_seg_len
            dur = self._job_seg_dur
            start = self._job_seg_start
            active = self._job_active
        if not active or not text:
            return 0
        if dur > 0.1 and seg_len:
            elapsed = max(0.0, time.time() - start)
            off += int(seg_len * min(1.0, elapsed / dur))
        return max(0, min(off, len(text)))

    def retune(self, voice, rate_level):
        """切换语音库/语速：不读提示、不回标题，立刻从当前位置用新参数续读。

        旧实现每次切换都发一条「语速 25 / 语音库 瑶瑶」短朗读，等它念完或
        2 秒兜底后再从正文开头重新朗读 6000 字，用户听到的是「标题又被念一遍」
        且要等两次朗读串行完成。这里直接按最新朗读进度切出剩余文本，用新的
        语音库与语速重启一次朗读：首段 200 字合成约 0.06 秒即可出声。
        """
        with self._job_lock:
            if not self._job_active or not self._job_text:
                return 0
            seq = self._job_seq
        pos = self._current_pos()
        with self._job_lock:
            text = self._job_text
        rest = text[pos:]
        if not rest.strip():
            return 0
        self._start_job(rest, voice, rate_level, seq)
        return pos

    def stop(self):
        self.stop_flag.set()
        # 递增代号使当前任务的 finish() 失效：被主动停止的任务不应再发
        # done（done 表示「自然读完」），否则主程序会误以为朗读结束。
        with self._gen_lock:
            self._gen += 1
        with self._job_lock:
            self._job_active = False
        if self.player is not None:
            try:
                self.player.pause()
            except Exception:
                pass
        # 注意：绝不能在这里跨线程调用 self.sapi_voice.Speak("", 2)。
        # 该 COM 对象由朗读线程创建，主线程（stdin 指令循环）跨套间调用会
        # 与正在同步朗读的 SpVoice 争用，实测会把整个子进程挂住，导致后续
        # 指令全部收不到（切换快捷键看似毫无反应）。
        # SAPI 改为 25 字短分段 + 朗读线程内自查 stop_flag，切换最多多念
        # 当前这一小句（约 1 秒）；WinRT/OneCore 走 player.pause() 即时中断。


_emit_lock = threading.Lock()


def emit(obj):
    # 关键：管道必须用纯 ASCII 传输（中文转成 \uXXXX 转义）。
    # 阅读器由 pythonw.exe 双击启动时不会带 PYTHONUTF8 / PYTHONIOENCODING，
    # 此时子进程 stdout 默认 GBK，而主进程按 UTF-8 解码；若直接写中文，
    # 主进程会抛 UnicodeDecodeError 并导致事件读取线程退出，
    # 语音库列表拿不到、切换快捷键看似失效。纯 ASCII 可彻底免疫编码错配。
    # done 事件由朗读线程发出，speaking 由主线程发出，需加锁避免行交错。
    with _emit_lock:
        try:
            sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
            sys.stdout.flush()
        except Exception:
            pass


def _split_text(text, limit=180):
    """按标点与长度切分，且保证每段都不超过 limit 字。

    旧实现遇到「整篇没有标点」的长文本时 re.split 只返回一个元素，
    会把 6000 字原样塞进一段，WinRT 一次合成要 1~2 秒且无法中断——
    这是切换语音库/语速快捷键延迟大的主因之一。这里对超长片段按长度
    硬切，确保任何输入都能在约 0.1 秒内合成出首段。
    """
    import re
    parts = re.split(r"(?<=[。！？!?；;\n])", text)
    out = []
    buf = ""
    for p in parts:
        while len(p) > limit:
            if buf:
                out.append(buf)
                buf = ""
            out.append(p[:limit])
            p = p[limit:]
        if len(buf) + len(p) > limit and buf:
            out.append(buf)
            buf = ""
        buf += p
    if buf:
        out.append(buf)
    return out or [text]


def _force_utf8_stdio():
    """双击启动（pythonw.exe）时系统默认编码是 GBK，把管道显式统一到 UTF-8。

    与 ensure_ascii=True 的纯 ASCII JSON 一起构成双保险：即使将来有人在
    管道里写了非 ASCII 字符，也不会再出现 GBK/UTF-8 错配乱码。
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main():
    _force_utf8_stdio()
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
                         int(req.get("rate", 0)), seq=req.get("seq"))
            emit({"event": "speaking", "voice": voice.get("name", "")})
        elif cmd == "retune":
            # 切换语音库/语速：就地从当前位置用新参数续读，不重发全文、
            # 不读提示、不回到标题。主进程的 speaking / 正文标志保持不变。
            voice = req.get("voice") or {}
            pos = engine.retune(voice, int(req.get("rate", 0)))
            emit({"event": "retuned", "offset": pos,
                  "voice": voice.get("name", "")})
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
