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
  - 微软在线自然语音（edge-tts）、公开在线语音（cloud）
  - SAPI 桌面语音（如 Huihui Desktop、Zira Desktop）：win32com SAPI.SpVoice
  - OneCore / WinRT 语音（如 Huihui、Yaoyao、Kangkang）：SpeechSynthesizer
  - 争渡读屏语音库：走争渡官方 ZDSRAPI / Web API 的「独立通道」
  前四者动态枚举；用户新装任意语音库，重启后自动出现在列表。原有接口一律保留。
  争渡仅在检测到其正在运行且独立通道可用时才列入；没安装 / 没检测到一律跳过，
  避免用户切换到一个不会出声的语音库。

语速：统一使用 -10..+10 的档位，对外呈现为 5 的倍数（如 15/20/…），
内部按比例换算：档位 n → SAPI Rate=n，WinRT SSML rate=(n*10)%。
"""

import moxiang_diag as _diag
import asyncio
import ctypes
import json
import os
import queue
import sys
import threading
import time

# 微软自然语音（在线）：不依赖读屏软件，也不要求装语音包
try:
    import moxiang_edge_tts as _edge
except Exception:
    _edge = None

# 第三方云端语音（火山引擎 / 豆包、阿里云百炼）：只在用户填了密钥后出现
try:
    import moxiang_cloud_tts as _cloud
except Exception:
    _cloud = None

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


# 系统语音库在注册表里的英文代号 → 中文名。SAPI 与 OneCore 会各自枚举出
# 同一个声音（如 Huihui 既在 SAPI 的 Desktop 版里，也在 OneCore 里），
# 名称还不一样（"Microsoft Huihui Desktop - Chinese (Simplified)" 与
# "Microsoft Huihui"），列表看起来像两套重复的库，念出来的名字也和菜单
# 显示的英文对不上。这里统一成中文短名，并按同一个代号去重。
_ALIAS = {
    "huihui": "慧慧", "yaoyao": "瑶瑶", "kangkang": "康康",
    "hanhan": "涵涵", "xiaoxiao": "晓晓", "xiaoyi": "晓伊",
    "yunxi": "云希", "yunjian": "云健", "yunyang": "云扬",
    "yunxia": "云夏", "xiaobei": "晓北", "xiaoni": "晓妮",
    "zira": "Zira", "david": "David", "mark": "Mark",
    "hazel": "Hazel", "george": "George", "susan": "Susan",
}


def _core_token(name):
    """从完整语音名里取出核心代号：Microsoft Huihui Desktop - ... → Huihui。"""
    s = (name or "").replace("Microsoft", "").strip()
    for sep in (" Desktop", " - ", "(", "（", "-", "，", ","):
        i = s.find(sep)
        if i > 0:
            s = s[:i]
    return s.strip()


def _pretty(kind, desc, lang=""):
    """返回 (中文显示名, 去重键)。"""
    token = _core_token(desc)
    key = token.lower().replace(" ", "")
    label = _ALIAS.get(key, "") or token or "语音"
    # 只能念英文的库留在列表里但标明，免得用户选中后听到一串怪音
    if kind in ("sapi", "winrt") and lang and not lang.lower().startswith("zh"):
        label += "（英文）"
    elif kind in ("sapi", "winrt") and not lang:
        low = (desc or "").lower()
        if "english" in low or key in ("zira", "david", "mark", "hazel",
                                       "george", "susan"):
            label += "（英文）"
    return label, key


def sapi_voices():
    out = []
    if _client is None:
        return out
    try:
        v = _client.Dispatch("SAPI.SpVoice")
        for t in v.GetVoices():
            try:
                desc = t.GetDescription()
                label, key = _pretty("sapi", desc)
                out.append({"id": "sapi:" + desc,
                            "name": label,
                            "kind": "sapi",
                            "_key": key})
            except Exception:
                pass
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_speech.py:121")
    return out


def winrt_voices():
    out = []
    if _Synth is None:
        return out
    try:
        for v in _Synth.all_voices:
            try:
                raw = v.id
                label, key = _pretty("winrt", v.display_name,
                                     getattr(v, "language", "") or "")
                out.append({"id": "winrt:" + raw,
                            "name": label,
                            "kind": "winrt",
                            "language": v.language,
                            "raw_id": raw,
                            "_key": key})
            except Exception:
                pass
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_speech.py:144")
    return out


def edge_voices():
    """在线微软自然语音。列在最前，阅读器默认优先用它。"""
    if _edge is None:
        return []
    out = []
    try:
        listing = _edge.voices()
    except Exception:
        listing = list(_edge.CHINESE_VOICES)
    for short, label in listing:
        key = short.split("-")[-1].replace("Neural", "").lower()
        out.append({"id": "edge:" + short, "kind": "edge",
                    "name": label, "raw_id": short, "_key": key})
    return out


def cloud_voices():
    """公开在线语音（免密钥，目前是百度）：永远出现在语音库里。"""
    if _cloud is None:
        return []
    try:
        return _cloud.voices()
    except Exception:
        return []


def all_voices():
    """全部语音库：在线优先，其次系统新版（OneCore）/ SAPI，末尾争渡接口。

    原有微软在线（edge）、公开在线（cloud）、OneCore（winrt）、SAPI 一律保留、
    顺序不变、不删减；新增「争渡读屏语音库（独立通道）」放在列表末尾，不抢
    默认语音。争渡只列一条：实际音色由争渡里给独立通道选定的语音方案决定，
    争渡里换任意已装语音库，这里立即跟着换，等价于「接口有的库都能调用」。
    """
    raw = (edge_voices() + cloud_voices() + winrt_voices() +
           sapi_voices() + zdsr_voices())
    out, seen = [], set()
    for v in raw:
        key = v.pop("_key", "") or _core_token(v.get("name")).lower()
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(v)
    return out


# ---------------------------------------------------------------------------
# 争渡读屏语音库接口（ZDSRAPI / Web API，独立通道）
#
# 争渡读屏把已安装的语音库（Vocalizer、微软自然语音、讯飞、天声等）通过
# 两组官方接口开放给第三方应用：
#   · ZDSRAPI.dll / ZDSRAPI_x64.dll：InitTTS / Speak / GetSpeakState / StopSpeak
#   · Web API：http://127.0.0.1:26516/api（GET / POST / WebSocket，本机回环）
# 两组接口都支持 channel=1「独立通道」。争渡官方文档明确：独立通道
# 「与其他通道互不干扰」——阅读器走独立通道、读屏主通道照常播报，两者可以
# 用不同的语音库，不会互相打断，正是用户说的「不是同一个语音库就不会打架」。
#
# 实际音色由争渡里给独立通道选定的「通道语音方案」决定：在争渡读屏设置 →
# 通道设置 → 通道语音方案设置里，给 API / 墨香阅读器 通道选任意一套已安装的
# 语音库，阅读器立刻跟着用那套库。所以「只要争渡接口有的语音库」都能调用，
# 本程序不需要（也不应该）逐个去适配那些语音库。
#
# 优先走 Web API（本机回环、纯标准库、不看 DLL 位数、不碰 COM 套间），端口
# 不通时自动回退到 ZDSRAPI_x64.dll。全程不联网、不上传任何文字。
#
# 实测坑（2026-12-09，争渡 1.7.3.0）：InitTTS(1, ...) 返回 0 之后，独立通道
# 是「异步就绪」的，立刻 GetSpeakState 会返回 9（独立通道尚未就绪），约
# 0.3~0.5 秒后才变成 4（空闲）。旧实现一看 9 就判定不可用直接放弃，导致
# 选中争渡语音库却一声不响；这里改成最多等 2 秒轮询就绪。
# ---------------------------------------------------------------------------
_ZDSR_CHANNEL_NAME = "墨香阅读器"
_ZDSR_WEB = "http://127.0.0.1:26516/api"
_ZDSR_CACHE = {"path": None, "checked": False,
               "installed": None, "installed_checked": False}


def _zdsr_dll_path():
    if _ZDSR_CACHE["checked"]:
        return _ZDSR_CACHE["path"]
    _ZDSR_CACHE["checked"] = True
    names = (("ZDSRAPI_x64.dll", "ZDSRAPI.dll") if sys.maxsize > 2 ** 32
             else ("ZDSRAPI.dll", "ZDSRAPI_x64.dll"))
    cands = []
    env = os.environ.get("MOXIANG_ZDSR_DLL")
    if env:
        cands.append(env)
    for base in (os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("ProgramFiles"),
                 r"C:\Program Files (x86)", r"C:\Program Files"):
        if base:
            for name in names:
                cands.append(os.path.join(base, "zdsr", "zdsr", name))
    for p in cands:
        if p and os.path.isfile(p):
            _ZDSR_CACHE["path"] = p
            return p
    # 兜底：从卸载信息里找争渡安装目录（自定义安装路径时）
    try:
        import winreg
        roots = ((winreg.HKEY_LOCAL_MACHINE,
                  r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                 (winreg.HKEY_LOCAL_MACHINE,
                  r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                 (winreg.HKEY_CURRENT_USER,
                  r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"))
        for root, ksub in roots:
            try:
                key = winreg.OpenKey(root, ksub)
            except Exception:
                continue
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    name = winreg.EnumKey(key, i)
                    sk = winreg.OpenKey(key, name)
                    disp = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                    if "争渡" not in disp and "zdsr" not in disp.lower():
                        continue
                    loc = str(winreg.QueryValueEx(sk, "InstallLocation")[0] or "")
                    for tail in (r"zdsr\ZDSRAPI_x64.dll", r"zdsr\ZDSRAPI.dll",
                                 "ZDSRAPI_x64.dll", "ZDSRAPI.dll"):
                        p = os.path.join(loc, tail)
                        if os.path.isfile(p):
                            _ZDSR_CACHE["path"] = p
                            return p
                except Exception:
                    continue
    except Exception as _e:
        _diag.swallow(_e, "moxiang_reader_speech.py:276")
    return None


def _zdsr_web(action, timeout=2.0, **params):
    """调用争渡 Web API（本机回环）。返回 (是否连通, 返回码整数或 None)。

    返回体是纯数字且带 UTF-8 BOM，必须用 utf-8-sig 解码后取整数。
    """
    import urllib.parse
    import urllib.request
    q = {"action": action}
    q.update(params)
    url = _ZDSR_WEB + "?" + urllib.parse.urlencode(q, encoding="utf-8")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            raw = r.read(64).decode("utf-8-sig", "replace").strip()
        try:
            return True, int(raw)
        except Exception:
            return True, None
    except Exception:
        return False, None


_ZDSR_LIB_NAMES = {
    "Vocalizer_Expressive1_MNC": "Vocalizer Expressive 1",
    "Vocalizer_Expressive2_MNC": "Vocalizer Expressive 2",
    "ZDMSNaturalTTS_zh-cn": "微软自然语音（中文）",
    "ZDMSNaturalTTS_en-us": "微软自然语音（英文）",
    "IFlyTTS": "讯飞语音",
    "SkyVoice": "天声语音",
}


def zdsr_installed_voices():
    """只读枚举争渡接口目录下已安装的语音库，供界面如实提示。

    这些是争渡「接口有的语音库」；真正用哪一套由争渡里的通道语音方案决定，
    所以这里只列名字给用户看，不冒充成阅读器里可逐项选择的语音源。
    """
    if _ZDSR_CACHE["installed_checked"]:
        return list(_ZDSR_CACHE["installed"] or [])
    _ZDSR_CACHE["installed_checked"] = True
    out = []
    for base in (os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("ProgramFiles"),
                 r"C:\Program Files (x86)", r"C:\Program Files"):
        if not base:
            continue
        root = os.path.join(base, "zdsr", "common")
        for ksub in ("opentts", "tts"):
            d = os.path.join(root, ksub)
            if not os.path.isdir(d):
                continue
            try:
                names = sorted(os.listdir(d))
            except Exception:
                continue
            for n in names:
                if not os.path.isdir(os.path.join(d, n)):
                    continue
                label = _ZDSR_LIB_NAMES.get(n, n)
                if label not in out:
                    out.append(label)
        if out:
            break
    _ZDSR_CACHE["installed"] = out
    return list(out)


# ---------------------------------------------------------------------------
# 争渡可用性实时探测（2026-12-09 用户要求）
#
# 旧实现只看「ZDSRAPI DLL 文件存在」就把争渡语音库放进列表：争渡装了但
# 没运行、Web 接口没开、独立通道没启用时，用户按上下键切到这一条会一声
# 不响（只能靠朗读时的 SAPI 兜底），体验上就是「切到一个坏语音库」。
# 现在改为：只有确实检测到争渡在运行、且独立通道可用（或可就绪）才把
# 争渡语音库列入；没安装 / 没检测到一律跳过，切换时根本不会停在那里。
# ---------------------------------------------------------------------------
_ZDSR_AVAIL_CACHE = {"at": 0.0, "ok": False}
_ZDSR_DLL_COOKIES = []


def _zdsr_dll_probe():
    """Web 接口没开时，用官方 DLL 真正初始化一次独立通道来判定争渡在不在跑。

    只看 DLL 文件存在不算数：装了争渡但没启动，InitTTS 会返回 2（未运行/
    未授权）。探测完立刻 FreeLibrary，避免锁住争渡安装目录里的 DLL 文件。
    """
    path = _zdsr_dll_path()
    if not path:
        return False
    dll = None
    try:
        if hasattr(os, "add_dll_directory"):
            _ZDSR_DLL_COOKIES.append(
                os.add_dll_directory(os.path.dirname(path)))
        dll = ctypes.WinDLL(path)
        dll.InitTTS.argtypes = [ctypes.c_int, ctypes.c_wchar_p,
                                ctypes.c_int]
        dll.InitTTS.restype = ctypes.c_int
        dll.Speak.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        dll.Speak.restype = ctypes.c_int
        dll.GetSpeakState.argtypes = []
        dll.GetSpeakState.restype = ctypes.c_int
        rc = dll.InitTTS(1, _ZDSR_CHANNEL_NAME, 0)
        if rc not in (0, 3):
            return False
        deadline = time.time() + 1.5
        while time.time() < deadline:
            try:
                last = dll.GetSpeakState()
            except Exception:
                last = 0
            if last in (3, 4):
                return True
            if last == 2:
                return False
            time.sleep(0.1)
        return False
    except Exception:
        return False
    finally:
        if dll is not None:
            try:
                k32 = ctypes.windll.kernel32
                k32.FreeLibrary.argtypes = [ctypes.c_void_p]
                k32.FreeLibrary.restype = ctypes.c_int
                k32.FreeLibrary(ctypes.c_void_p(dll._handle))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_speech.py:407")


def _zdsr_probe():
    """实时探测一次：争渡读屏是否在运行且独立通道可用。"""
    ok, code = _zdsr_web("getspeakstate", channel=1, timeout=0.5)
    if ok:
        # 2 = 未运行 / 未授权；3/4 = 空闲或正在朗读；9 = 通道异步就绪中
        return code in (3, 4, 9)
    # Web 接口没开（老版本 / 端口被改）：只有 DLL 真能初始化成功才算可用
    return _zdsr_dll_probe()


def zdsr_available(force=False):
    """争渡当前是否可用；结果缓存 4 秒，兼顾「争渡中途退出能及时发现」。"""
    now = time.time()
    if not force and now - _ZDSR_AVAIL_CACHE["at"] < 4.0:
        return _ZDSR_AVAIL_CACHE["ok"]
    ok = bool(_zdsr_probe())
    _ZDSR_AVAIL_CACHE["at"] = now
    _ZDSR_AVAIL_CACHE["ok"] = ok
    return ok


def zdsr_voices():
    """争渡语音库作为一个语音源（独立通道）。

    只列一条：实际音色由争渡里给独立通道选的语音方案决定。把争渡里装着的
    每个库都列成条目会误导用户——选中哪一个，听到的都是同一个通道的声音。
    用户在争渡里换库，这里立即生效，等价于「争渡接口有的库都能直接调用」。

    没安装 / 没检测到争渡时直接返回空列表：争渡条目不会出现在下拉框、
    动态菜单和上下切换键里，用户不会停在一个不出声的语音库上。
    """
    if not zdsr_available():
        return []
    return [{"id": "zdsr:independent",
             "name": "争渡读屏语音库（独立通道）",
             "kind": "zdsr", "raw_id": "independent", "_key": "zdsr"}]


class ZdsrEngine:
    """争渡读屏独立通道朗读封装：Web API 优先，DLL 兜底。"""

    def __init__(self):
        self.mode = ""            # "web" / "dll" / ""
        self.dll = None
        self.ready = False
        self.message = ""
        self._lock = threading.Lock()

    def ensure(self):
        with self._lock:
            if self.ready:
                return True
            # 1) Web API：本机回环、纯标准库、不与 SAPI 抢 COM 套间
            ok, code = _zdsr_web("getspeakstate", channel=1, timeout=0.8)
            if ok:
                if code == 2:
                    self.message = "争渡读屏未运行或未授权"
                    return False
                deadline = time.time() + 2.0
                last = code
                while time.time() < deadline:
                    ok2, st = _zdsr_web("getspeakstate", channel=1,
                                        timeout=1.0)
                    last = st
                    if ok2 and st in (3, 4):
                        self.mode = "web"
                        self.ready = True
                        self.message = ""
                        return True
                    if ok2 and st == 2:
                        self.message = "争渡读屏未运行或未授权"
                        return False
                    time.sleep(0.1)
                self.message = ("争渡独立通道尚未就绪（代码 %s）；"
                                "请在争渡读屏设置 → 通道设置里启用独立通道" % last)
                return False
            # 2) Web API 未开启（老版本 / 端口被改）→ 回退到官方 DLL
            path = _zdsr_dll_path()
            if not path:
                self.message = "未找到争渡读屏的语音接口"
                return False
            if self.dll is None:
                try:
                    if hasattr(os, "add_dll_directory"):
                        os.add_dll_directory(os.path.dirname(path))
                    dll = ctypes.WinDLL(path)
                except Exception as e:
                    self.message = "加载争渡语音接口失败：%s" % e
                    return False
                dll.InitTTS.argtypes = [ctypes.c_int, ctypes.c_wchar_p,
                                        ctypes.c_int]
                dll.InitTTS.restype = ctypes.c_int
                dll.Speak.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
                dll.Speak.restype = ctypes.c_int
                dll.GetSpeakState.argtypes = []
                dll.GetSpeakState.restype = ctypes.c_int
                dll.StopSpeak.argtypes = []
                dll.StopSpeak.restype = None
                self.dll = dll
            try:
                rc = self.dll.InitTTS(1, _ZDSR_CHANNEL_NAME, 0)
            except Exception as e:
                self.message = "初始化争渡语音通道失败：%s" % e
                return False
            if rc not in (0, 3):      # 3 = 已初始化，无需重复调用
                self.message = ("争渡读屏未运行或未授权" if rc == 2 else
                                "争渡语音通道不可用（代码 %s）" % rc)
                return False
            # 独立通道异步就绪，不能立刻判 9 就放弃
            deadline = time.time() + 2.0
            last = None
            while time.time() < deadline:
                try:
                    last = self.dll.GetSpeakState()
                except Exception:
                    last = 0
                if last in (3, 4):
                    self.mode = "dll"
                    self.ready = True
                    self.message = ""
                    return True
                if last == 2:
                    self.message = "争渡读屏未运行或未授权"
                    return False
                time.sleep(0.1)
            self.message = ("争渡独立通道尚未就绪（代码 %s）；"
                            "请在争渡读屏设置 → 通道设置里启用独立通道" % last)
            return False

    def speak(self, text, gen, current_gen, stop_flag, note):
        """逐段交给争渡独立通道朗读；轮询状态，切换/停止即时生效。"""
        if not self.ensure():
            return False
        dll = self.dll
        off = 0
        spoken = False
        # GET 请求有 URL 长度上限，中文按 100 字一段（编码后约 900 字符）。
        for seg in _split_text(text, 100):
            if gen != current_gen() or stop_flag.is_set():
                break
            note(off, len(seg))
            off += len(seg)
            try:
                if self.mode == "web":
                    ok, rc = _zdsr_web("speak", channel=1, text=seg,
                                       interrupt=0, timeout=3.0)
                    rc = 0 if (ok and rc in (0, None)) else (rc or 8)
                else:
                    rc = dll.Speak(seg, 0)   # 0 = 排队，不打断已在念的句子
            except Exception:
                rc = 8
            if rc != 0:
                if rc == 2:
                    self.ready = False
                    self.mode = ""
                    self.message = "争渡读屏已退出或未授权"
                elif rc == 9:
                    self.ready = False
                    self.message = "争渡读屏的独立通道尚未就绪"
                else:
                    self.message = "争渡语音接口未响应（代码 %s）" % rc
                return spoken
            spoken = True
            idle = 0
            while True:
                if gen != current_gen() or stop_flag.is_set():
                    self.stop()
                    return spoken
                try:
                    if self.mode == "web":
                        ok, st = _zdsr_web("getspeakstate", channel=1,
                                           timeout=1.0)
                        st = st if ok else 8
                    else:
                        st = dll.GetSpeakState()
                except Exception:
                    st = 4
                if st == 3:
                    idle = 0
                elif st == 4:
                    idle += 1
                    if idle >= 3:
                        break
                else:
                    return spoken   # 通道异常：交给主程序兜底回退
                time.sleep(0.10)
        return spoken

    def stop(self):
        """只停独立通道，绝不影响读屏主通道的播报。"""
        try:
            if self.mode == "web":
                _zdsr_web("stop", channel=1, timeout=1.0)
            elif self.dll is not None:
                self.dll.StopSpeak()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_speech.py:606")

    def status(self):
        """给「语音库试听」窗口用的只读状态，不发声。"""
        ok, code = _zdsr_web("getspeakstate", channel=1, timeout=0.8)
        return {"web": ok, "code": code, "ready": self.ready,
                "mode": self.mode, "message": self.message,
                "available": zdsr_available(),
                "channel": "独立通道（与读屏主通道互不干扰）",
                "installed": zdsr_installed_voices()}


_ZDSR = ZdsrEngine()


def _preferred_sapi_id():
    """在线/新版语音不可用时兜底：优先挑中文 SAPI 语音，避免念出英文库。"""
    for item in sapi_voices():
        n = item.get("name", "")
        if any(k in n for k in ("Huihui", "Chinese", "中文", "Yaoyao",
                                "Kangkang")):
            return item["id"]
    return ""


def xml_escape(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace('"', "&quot;"))


# 界面语速档位：5..100（20 为正常）。各引擎的「百分比语速」都以 0 为正常，
# 必须减去中性档再缩放；旧代码直接拿档位当 -10..10 用，20 档等于 +200%，
# 后来又在主进程先换成 SAPI 的 -10..10 再发过来，结果 20 档只剩 -60%。
#
# 上限按各引擎的**实测**能力给，不虚标：档位调到 100 就是该引擎的最快，
# 而且从 20 到 100 每一档都有可听变化（不然用户会觉得「按了没反应」）。
#   · 微软在线（edge）：服务端硬上限 +100%（2 倍），再高返回的音频字节数不变
#   · 系统语音（SAPI / WinRT）：约 +200%（3 倍），再高同样饱和
RATE_NEUTRAL = 20
RATE_PCT_SLOW = 3          # 20 档以下每档 3%：5 档 -45%，听慢速/逐字听够用
RATE_PCT_ONLINE = 1.25     # 20→100 档每档 1.25%：100 档 +100%（在线上限）
RATE_PCT_LOCAL = 2.5       # 20→100 档每档 2.5%：100 档 +200%（本地上限）
RATE_PCT_MIN = -50


def _as_level(rate_level):
    try:
        return float(rate_level)
    except Exception:
        return float(RATE_NEUTRAL)


def _ramp(level, fast_per_step):
    if level <= RATE_NEUTRAL:
        return (level - RATE_NEUTRAL) * RATE_PCT_SLOW
    return (level - RATE_NEUTRAL) * fast_per_step


def rate_to_pct(rate_level):
    """在线语音档位 → 百分比。20 → 0%，5 → -45%，50 → +37%，100 → +100%。"""
    pct = _ramp(_as_level(rate_level), RATE_PCT_ONLINE)
    return int(max(RATE_PCT_MIN, min(100, round(pct))))


def rate_to_pct_local(rate_level):
    """系统语音档位 → 百分比。20 → 0%，50 → +75%，100 → +200%。"""
    pct = _ramp(_as_level(rate_level), RATE_PCT_LOCAL)
    return int(max(RATE_PCT_MIN, min(200, round(pct))))


def rate_to_sapi(rate_level):
    """档位 → SAPI 的 -10..10 档（20 → 0，100 → 10，约 3 倍）。

    SAPI 只有 21 个档位，20 以上每 8 档换一级，恰好 100 档到顶；
    旧代码按 `/3` 算，50 档就到顶，100 档毫无变化。
    """
    level = _as_level(rate_level)
    val = (level - RATE_NEUTRAL) / 3.0 if level <= RATE_NEUTRAL \
        else (level - RATE_NEUTRAL) / 8.0
    return int(max(-10, min(10, round(val))))


def build_ssml(text, voice_raw_id, rate_level, online=False):
    pct = rate_to_pct(rate_level) if online else rate_to_pct_local(rate_level)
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
        # 本次任务的正文起点在 _job_text 里的下标。切换语音库/语速时
        # _job_text = 「提示语 + 剩余正文」，正文从 len(提示语) 开始；
        # 没有它时任务刚启动（还没播完第一段）算出的当前位置是 0，
        # 下一次切换就会把整段（含上一条提示语）当成剩余正文再念一遍，
        # 连按加快键听到的便是「语速 35。」「语速 30。」「语速 25。」
        # 一路往回退——即用户说的「语速反弹、往下减」。
        self._job_resume = 0
        # 本次任务正文起点（_job_resume 处）在「全书正文」里的绝对字偏移。
        # 朗读服务自己知道任务文本的拼接方式，由它统一换算后把绝对偏移
        # 报给阅读器，阅读器直接拿这个数去挪插入点 / 存续读位置，
        # 语音库朗读进度与读屏光标停留的位置因此永远一致。
        self._job_abs_base = 0
        self._job_active = False
        self._job_seq = None
        self._job_seg_len = 0
        self._job_seg_dur = 0.0
        self._job_seg_start = time.time()
        self._job_lock = threading.Lock()
        # SAPI 只有一个 SpVoice 实例：新旧任务的异步朗读必须串行，
        # 否则旧任务收尾时的清空会误打断刚启动的新语速句子。
        self._sapi_lock = threading.Lock()
        # 交接式切换：_cut_gen 之前的任务一旦开始新一段就停。新任务在
        # 「首段马上要出声」时把自己的代号写进来，旧语音正好在这一刻让位，
        # 中间不留静音空档（见 _start_job 的 handover 说明）。
        self._cut_gen = 0

    # ---------- SAPI ----------
    def _speak_sapi(self, text, voice_id, rate_level, gen):
        if _client is None:
            return
        # 每个线程各自初始化 COM。争渡的 ZDSRAPI 会在调用线程里收尾 COM
        # 套间，之后同一线程再 Dispatch("SAPI.SpVoice") 会报「尚未调用
        # CoInitialize」；这里显式初始化，SAPI 直属线程与兜底路径都可靠。
        inited = False
        try:
            import pythoncom
            pythoncom.CoInitialize()
            inited = True
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_speech.py:761")
        v = _client.Dispatch("SAPI.SpVoice")
        self.sapi_voice = v          # stop() 用 SVSFPurgeBeforeSpeak 即时打断
        try:
            for t in v.GetVoices():
                if "sapi:" + t.GetDescription() == voice_id:
                    v.Voice = t
                    break
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_speech.py:770")
        try:
            v.Rate = rate_to_sapi(rate_level)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_speech.py:774")
        # 接管 SpVoice：先清空上一个任务残留在队列里的语音。旧实现用同步
        # Speak 且不能中断，连按加速键时每一档都留下半句慢速语音在队列里，
        # 听到的声音要好几秒才追上当前档位，主观上就是「语速反弹、往下减」。
        # 清空只由**最新任务**做（旧任务退出时不清），否则会误打断刚启动的
        # 新语速句子。
        with self._sapi_lock:
            try:
                v.Speak("", 2)          # SVSFPurgeBeforeSpeak
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_speech.py:784")
        # 分句压到 25 字，异步朗读 + 40 毫秒轮询：被新任务取代时能立刻
        # 收手，不再把当前这句慢速念完。
        off = self._job_resume
        for seg in _split_fast(text, 25, 12):
            if gen != self._gen:
                break
            with self._job_lock:
                if gen != self._gen:
                    break
                self._job_offset = off
                self._job_seg_len = len(seg)
                self._job_seg_dur = len(seg) / 5.0
                self._job_seg_start = time.time()
            off += len(seg)
            with self._sapi_lock:
                if gen != self._gen:
                    break
                try:
                    v.Speak(seg, 1)     # SVSFlagsAsync
                except Exception:
                    break
            while True:
                if gen != self._gen:
                    break
                try:
                    if v.WaitUntilDone(40):
                        break
                except Exception:
                    break
        if inited:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_speech.py:819")

    # ---------- 争渡读屏独立通道 ----------
    def _speak_zdsr(self, text, rate_level, gen):
        """交给争渡朗读：语速、音色由争渡的通道语音方案决定，这里只切段与停止。"""
        self.stop_flag.clear()

        def note(off, seg_len):
            with self._job_lock:
                self._job_offset = off
                self._job_seg_len = seg_len
                # 争渡语速不可见，按每秒约 6 字估时长，仅用于「切换参数后续读」
                self._job_seg_dur = max(0.2, seg_len / 6.0)
                self._job_seg_start = time.time()

        ok = _ZDSR.speak(text, gen, lambda: self._gen, self.stop_flag, note)
        if not ok:
            # 首段就没出声：把争渡给的原因带到主程序，回退系统语音并如实提示
            self.message = _ZDSR.message or "争渡语音库不可用"
        return ok

    # ---------- 微软自然语音（在线） ----------
    def _speak_edge(self, text, voice_id, rate_level, gen):
        """边合成边播放：后台预取下一段，段间不留空档。

        在线合成首段约 1.5~2 秒（含握手），若串行「合成一段播一段」，每段
        之间都会停两秒。这里用一个小队列提前合成下一段，实际听起来只在前
        面等一次。返回值：首段就没出声 → False，上层回退系统语音并提示；
        中途失败或被中断 → True/False 由 interrupted 区分。
        """
        if _edge is None:
            return False
        short = (voice_id or "").split(":", 1)[-1] or "zh-CN-XiaoxiaoNeural"
        pct = rate_to_pct(rate_level)
        self.stop_flag.clear()
        segs = _split_fast(text, 200, getattr(self, "_first_seg", 40))
        # 正文起点：text 可能以「提示语」开头（切库/调速），段偏移要加上它。
        base = self._job_resume
        offsets = []
        acc = 0
        for seg in segs:
            offsets.append(acc)
            acc += len(seg)
        q = queue.Queue(maxsize=2)
        error = {"msg": ""}

        def producer():
            for idx, seg in enumerate(segs):
                if gen != self._gen or self.stop_flag.is_set():
                    q.put((idx, None))
                    return
                try:
                    audio = _edge.synthesize(seg, short, pct)
                except Exception as e:
                    error["msg"] = str(e) or e.__class__.__name__
                    q.put((idx, None))
                    return
                q.put((idx, audio))

        threading.Thread(target=producer, daemon=True).start()
        spoken = False
        for idx in range(len(segs)):
            if gen != self._gen or self.stop_flag.is_set():
                return True
            item = q.get()
            if item[1] is None:
                if not spoken and error["msg"]:
                    self.message = "在线语音不可用：%s" % error["msg"]
                    return False
                break
            with self._job_lock:
                if not self._alive(gen):
                    return True
                self._job_offset = base + offsets[idx]
                self._job_seg_len = len(segs[idx])
                self._job_seg_dur = 0.0
                self._job_seg_start = time.time()

            def on_start(length_ms, idx=idx):
                if not self._alive(gen):
                    return
                with self._job_lock:
                    if gen == self._gen:
                        self._job_seg_dur = max(0.2, length_ms / 1000.0)
                        self._job_seg_start = time.time()

            # 新语音的首段已经合成好、马上要出声：这一刻才让旧语音让位。
            # 之前的 0.5~2 秒静音空档就此消失，听起来是「旧句尾 → 新声音」
            # 直接接上。若新语音迟迟出不来（断网/失败），旧声音最多再撑
            # 3 秒就停，不会两条声音叠着念。
            if gen > self._cut_gen:
                self._cut_gen = gen
            hard_deadline = time.time() + 3.0
            ok = _edge.play_with_mci(
                item[1], on_start=on_start,
                should_stop=lambda: gen < self._cut_gen or (
                    gen != self._gen and time.time() > hard_deadline))
            if not ok:
                if gen != self._gen or self.stop_flag.is_set():
                    return True
                if not spoken:
                    self.message = "微软在线语音播放失败"
                    return False
                break
            spoken = True
        return spoken

    # ---------- 公开在线语音（免密钥：百度） ----------
    def _speak_cloud(self, text, voice_id, rate_level, gen):
        """公开在线语音合成：与微软在线语音同样的「预取下一段 + MCI 播放」。

        百度接口单次往返约 0.3~1 秒，因此第一段只发 40 字：按下朗读键后
        先出声，后续 200 字一段在后台预取，段与段之间不留空档。
        失败时返回 False，由上层回退系统语音并说明原因。
        """
        if _cloud is None:
            return False
        self.stop_flag.clear()
        segs = _split_fast(text, 200, getattr(self, "_first_seg", 40))
        # 正文起点：text 可能以「提示语」开头（切库/调速），段偏移要加上它。
        base = self._job_resume
        offsets = []
        acc = 0
        for seg in segs:
            offsets.append(acc)
            acc += len(seg)
        q = queue.Queue(maxsize=2)
        error = {"msg": ""}

        def producer():
            for idx, seg in enumerate(segs):
                if gen != self._gen or self.stop_flag.is_set():
                    q.put((idx, None))
                    return
                try:
                    audio = _cloud.synthesize(seg, voice_id, rate_level)
                except Exception as e:
                    error["msg"] = str(e) or e.__class__.__name__
                    q.put((idx, None))
                    return
                q.put((idx, audio))

        threading.Thread(target=producer, daemon=True).start()
        spoken = False
        for idx in range(len(segs)):
            if gen != self._gen or self.stop_flag.is_set():
                return True
            item = q.get()
            if item[1] is None:
                if not spoken and error["msg"]:
                    self.message = "百度在线语音不可用：%s" % error["msg"]
                    return False
                break
            with self._job_lock:
                if not self._alive(gen):
                    return True
                self._job_offset = base + offsets[idx]
                self._job_seg_len = len(segs[idx])
                self._job_seg_dur = 0.0
                self._job_seg_start = time.time()

            def on_start(length_ms):
                if not self._alive(gen):
                    return
                with self._job_lock:
                    if gen == self._gen:
                        self._job_seg_dur = max(0.2, length_ms / 1000.0)
                        self._job_seg_start = time.time()

            # 同微软在线语音：新首段就绪的那一刻才让旧语音让位。
            if gen > self._cut_gen:
                self._cut_gen = gen
            hard_deadline = time.time() + 3.0
            ok = _edge.play_with_mci(
                item[1], on_start=on_start,
                should_stop=lambda: gen < self._cut_gen or (
                    gen != self._gen and time.time() > hard_deadline))
            if not ok:
                if gen != self._gen or self.stop_flag.is_set():
                    return True
                if not spoken:
                    self.message = "百度在线语音播放失败"
                    return False
                break
            spoken = True
        return spoken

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
        off = self._job_resume
        for seg in _split_fast(text, 200, 80):
            if gen != self._gen or self.stop_flag.is_set():
                break
            with self._job_lock:
                if gen != self._gen:
                    break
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
                if gen != self._gen:
                    break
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
    def _start_job(self, text, voice, rate_level, seq=None, first_seg=40,
                   resume=0, handover=False, abs_base=0):
        """启动一次朗读任务，并记录全文与进度供参数热切换续读。

        first_seg：第一段的最大字数。首段越短越早出声（在线合成耗时随字数
        近似线性）。正常朗读用 40 字（一整句，衔接自然）；切库/调速时用
        8 字，因为首段里还塞着「云希。」「语速 100。」这种提示，短一点
        才能做到「按下键就出声」。

        resume：正文在 text 里的起始下标。切库/调速时 text 由「提示语 +
        剩余正文」拼成，必须把正文起点记下来，否则任务刚启动、还没来得及
        播放第一段时，_current_pos() 会算成 0，下一次切换就把提示语连同
        正文重新念一遍（连按加速键听到语速往回退的根因）。

        handover：交接式切换。旧任务是「先停掉声音、再等新语音合成」，
        中间有一段 0.5~2 秒的纯静音，听起来就是「停顿很久才切过去」。
        交接式反着来：旧语音继续响着，等新语音的第一段合成好、马上就要
        出声的那一刻才切掉旧的（见 _cut_gen），用户听不到静音空档。
        """
        self._first_seg = max(8, int(first_seg or 40))
        # 语音库列表尚未加载时主程序会传空 dict；必须回退到 SAPI 默认语音，
        # 否则 kind=None 会误落进 WinRT 分支，而 WinRT 不可用时完全不发声。
        kind = ((voice.get("kind") or "sapi")
                if isinstance(voice, dict) else "sapi")
        vid = voice.get("id", "") if isinstance(voice, dict) else ""
        self.current_kind = kind
        # 系统语音（SAPI/WinRT）切换本来就在 0.1~0.3 秒内，且共用同一个
        # 合成设备，交接反而会叠音；只有在线语音（MCI 播放）做交接。
        if not (handover and kind in ("edge", "cloud")):
            self.stop()
        self.stop_flag.clear()
        # 取任务代号必须放在 stop() 之后：stop() 自己会把代号加一（让旧任务
        # 的 finish 失效），早取一步的话新任务拿到的是「已被作废」的代号，
        # 于是每段开头的 gen 校验立刻判定过期——系统语音会一声不响地
        # 直接退出（只听得到清空队列的那一下），表现为「选了慧慧却没有声音」。
        with self._gen_lock:
            self._gen += 1
            gen = self._gen
        with self._job_lock:
            self._job_text = text
            self._job_seq = seq
            self._job_offset = 0
            self._job_resume = max(0, min(int(resume or 0), len(text)))
            self._job_abs_base = max(0, int(abs_base or 0))
            self._job_seg_len = 0
            self._job_seg_dur = 0.0
            self._job_seg_start = time.time()
            self._job_active = True
        # 逐段上报「念到全书第几个字」，阅读器据此刷新插入点。
        # 放在服务侧：所有语音库（在线 / SAPI / WinRT / 争渡）的段循环
        # 都只更新 _job_offset，一处监视即可全覆盖，不必改动各播放实现。
        threading.Thread(target=self._seg_reporter, args=(gen,),
                         daemon=True).start()

        def finish():
            # 朗读自然结束时回报主程序，让 speaking 状态复位。
            # 只有「当前最新任务」才算数：被 stop 或新任务取代的旧任务
            # gen 已失效，不会误把新任务的 speaking 清成 False。
            if gen == self._gen:
                with self._job_lock:
                    self._job_active = False
                emit({"event": "done", "seq": seq})

        if kind == "zdsr":
            def zdsr_runner():
                try:
                    try:
                        ok = self._speak_zdsr(text, rate_level, gen)
                    except Exception as e:
                        self.message = "争渡语音库异常：%s" % e
                        ok = False
                    if not ok and gen == self._gen and not self.stop_flag.is_set():
                        # 争渡没运行 / 独立通道没就绪时不能静默：一句话说明后
                        # 立刻用系统语音把这段念出来，用户不会觉得「按下没反应」。
                        emit({"event": "notice",
                              "message": "%s，本次改用系统语音朗读。"
                                         % (self.message or "争渡语音库不可用")})
                        self._speak_sapi(text, _preferred_sapi_id(),
                                         rate_level, gen)
                finally:
                    finish()
            t = threading.Thread(target=zdsr_runner, daemon=True)
            t.start()
            self._thread = t
            return
        if kind == "edge":
            def edge_runner():
                try:
                    try:
                        ok = self._speak_edge(text, vid, rate_level, gen)
                    except Exception as e:
                        self.message = "在线语音异常：%s" % e
                        ok = False
                    if not ok and gen == self._gen and not self.stop_flag.is_set():
                        # 网络不通/服务变更时不能静默：一句话说明后立刻用
                        # 系统语音把这段念出来，用户不会觉得「按下没反应」。
                        emit({"event": "notice",
                              "message": "%s，本次改用系统语音朗读。"
                                         % (self.message or "在线语音不可用")})
                        self._speak_sapi(text, _preferred_sapi_id(),
                                         rate_level, gen)
                finally:
                    finish()
            t = threading.Thread(target=edge_runner, daemon=True)
            t.start()
            self._thread = t
            return
        if kind in ("baidu", "cloud"):
            def cloud_runner():
                try:
                    try:
                        ok = self._speak_cloud(text, vid, rate_level, gen)
                    except Exception as e:
                        self.message = "百度在线语音异常：%s" % e
                        ok = False
                    if not ok and gen == self._gen and not self.stop_flag.is_set():
                        emit({"event": "notice",
                              "message": "%s，本次改用系统语音朗读。"
                                         % (self.message or "百度在线语音不可用")})
                        self._speak_sapi(text, _preferred_sapi_id(),
                                         rate_level, gen)
                finally:
                    finish()
            t = threading.Thread(target=cloud_runner, daemon=True)
            t.start()
            self._thread = t
            return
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
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader_speech.py:1254")
                finally:
                    loop.close()
                    if self.loop is loop:
                        self.loop = None
                    finish()
            t = threading.Thread(target=runner, daemon=True)
            t.start()
            self._thread = t

    def speak(self, text, voice, rate_level, seq=None, abs_base=0):
        self._start_job(text, voice, rate_level, seq, abs_base=abs_base)

    def _alive(self, gen):
        """本任务是否仍是「最新任务」。切库/调速连按时，旧任务必须在
        写进度、播下一段之前用这个判定让位，否则旧任务算出来的字符位置
        会盖掉新任务的，下一次切换就从更早的地方续读——用户听到提示语
        数字往回退（语速「反弹」）。"""
        return gen == self._gen and not self.stop_flag.is_set()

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
        # 本段还没开始出声（合成中 / 刚切过来）：当前位置就是正文起点，
        # 不能返回 0——否则连按切换键会把提示语当成正文反复重念。
        return max(0, min(self._job_resume, len(text)))

    def _abs_pos(self, task_off):
        """把「本次任务文本里的字偏移」换算成全书正文绝对字偏移。"""
        with self._job_lock:
            base = self._job_abs_base
            resume = self._job_resume
        off = int(task_off or 0)
        return max(base, base + (off - resume))

    def _seg_reporter(self, gen):
        """朗读到一段就上报一次进度，供阅读器把读屏光标同步过去。

        段循环只更新 _job_offset；这里盯着段起点变化，并在长段里按
        「前进 60 字、间隔 2.5 秒」补点，避免 200 字长段念半分钟光标
        都不动。上报的是全书正文绝对偏移，切库/调速的拼接文本也不会
        把位置算错。旧任务失效立刻退出，不会覆盖新任务的光标。
        """
        last_off, last_at, last_seg = -1, 0.0, -1
        while self._alive(gen):
            with self._job_lock:
                seg_off = self._job_offset
                seg_len = self._job_seg_len
                active = self._job_active
                seq = self._job_seq
            if not active:
                time.sleep(0.12)
                continue
            est = self._current_pos()
            abs_off = self._abs_pos(est)
            now = time.time()
            seg_changed = (seg_off != last_seg and seg_len > 0)
            # 长段里按「前进 30 字 / 1.5 秒」补点：在线语音一段 200 字
            # 可能念十几秒，只靠段起点会让光标长时间钉住不动。
            enough = (abs_off - last_off >= 30 and now - last_at >= 1.5)
            if seg_changed or enough:
                last_seg = seg_off
                last_off = abs_off
                last_at = now
                emit({"event": "seg", "off": int(abs_off), "seq": seq})
            time.sleep(0.15)

    def retune(self, voice, rate_level, prefix=""):
        """切换语音库/语速：从当前位置用新参数续读，可选先念一句提示。

        prefix：用**新语音库/新语速**念的一句短提示（「云希。」「语速 30。」）。
        提示与正文拼成同一个任务交给朗读线程：提示是一段很短的文字，几十
        毫秒就能合成出声，念完立刻接正文，中间没有「等提示播完再重建任务」
        的空档，所以用户按下切换键听到的是「云希——接着念」，而不是先静音
        一两秒再用新声音从下一句开始。
        """
        with self._job_lock:
            if not self._job_active or not self._job_text:
                return 0
            seq = self._job_seq
        # 用户按下切库键后往往一两秒内还要再切：立刻把在线语音的连接池
        # 补满，别等下一次切换时才发现池空（池空就要重新握手 1.4 秒）。
        if _edge is not None:
            try:
                _edge.prewarm()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_speech.py:1356")
        pos = self._current_pos()
        with self._job_lock:
            text = self._job_text
        pos = _snap_resume(text, pos)
        rest = text[pos:]
        if not rest.strip() and not prefix:
            return 0
        new_text = (prefix + rest) if prefix else rest
        # 新任务正文起点在全书里的绝对位置：旧任务基准 + 本次续读偏移。
        # 必须在 _start_job 覆盖 _job_abs_base 之前算好。
        new_abs = self._abs_pos(pos)
        # 正文起点 = 提示语长度：连按时下一次从这里继续，提示语不会被
        # 当成正文再念一遍（语速「反弹」的直接原因）。
        self._start_job(new_text, voice, rate_level, seq, first_seg=8,
                        resume=len(prefix) if prefix else 0, handover=True,
                        abs_base=new_abs)
        return pos

    def stop(self):
        # 争渡独立通道：主动发停止命令，避免朗读线程卡在 HTTP 轮询里时声音
        # 还在继续。只停独立通道，读屏主通道的播报完全不受影响。
        if getattr(self, "current_kind", None) == "zdsr":
            try:
                _ZDSR.stop()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_speech.py:1382")
        self.stop_flag.set()
        # 递增代号使当前任务的 finish() 失效：被主动停止的任务不应再发
        # done（done 表示「自然读完」），否则主程序会误以为朗读结束。
        with self._gen_lock:
            self._gen += 1
            # 让正在播的那一段也立刻让位（交接机制里旧任务只认 _cut_gen）
            self._cut_gen = self._gen
        with self._job_lock:
            self._job_active = False
        if self.player is not None:
            try:
                self.player.pause()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader_speech.py:1396")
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
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_speech.py:1420")


_SENT_END = "。！？!?…\n"
_CLAUSE_END = "，、；;,:： "


def _snap_resume(text, pos, back=60):
    """把「估算出来的续读位置」往前退到最近的句号/逗号之后。

    `_current_pos()` 是按「当前段已播时长 / 段总时长」推算字数的，误差
    半句话很正常，直接续读就会出现「云希。，像是有人在数」这种从半个
    标点开始的句子。续读位置往前退一句，听感上是「重说这半句」，比从
    破句中缝开始自然得多。
    """
    if pos <= 0:
        return 0
    start = max(0, pos - back)
    window = text[start:pos]
    for i in range(len(window) - 1, -1, -1):
        if window[i] in _SENT_END:
            return start + i + 1
    for i in range(len(window) - 1, -1, -1):
        if window[i] in _CLAUSE_END:
            return start + i + 1
    return pos


def _split_fast(text, limit=200, first=40):
    """切段，并让**第一段**更短。

    在线合成耗时差不多随字数线性增长：本机实测 200 字约 1.3 秒、40 字约
    0.6 秒。切换语音库/语速时用户最在意的是「按下键多久听到新声音」，
    所以第一段压到 40 字，后续仍按 200 字走，兼顾跟手与吞吐。
    第一段尽量在标点处断开，避免把词切碎。
    """
    segs = _split_text(text, limit)
    if not segs or len(segs[0]) <= first:
        return segs
    head = segs[0][:first]
    for sep in ("，", "、", "；", ",", " "):
        i = head.rfind(sep)
        if i >= max(6, first // 2):
            head = head[:i + 1]
            break
    rest = segs[0][len(head):]
    out = [head]
    if rest.strip():
        out.append(rest)
    return out + segs[1:]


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
    # 先把在线语音的连接握手做掉：冷连接约 1.4 秒，正好是「按下 Ctrl+Shift+
    # 方向键要等一下才出声」的那段停顿。这里在朗读进程起来时就后台握手，
    # 之后每次合成都复用连接并自动补一条，切库基本点完就出声。
    if _edge is not None:
        try:
            _edge.prewarm()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader_speech.py:1524")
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
            emit({"event": "voices", "voices": all_voices(),
                  "zdsr": zdsr_available()})
        elif cmd == "prewarm":
            # 主进程打开语音菜单 / 启动时预留热连接，切库时不用再等握手。
            if _edge is not None:
                try:
                    _edge.prewarm()
                except Exception:
                    pass
            emit({"event": "warmed"})
        elif cmd == "speak":
            voice = req.get("voice") or {}
            engine.speak(req.get("text", ""), voice,
                         int(req.get("rate", 20)), seq=req.get("seq"),
                         abs_base=int(req.get("abs_base", 0) or 0))
            emit({"event": "speaking", "voice": voice.get("name", "")})
        elif cmd == "retune":
            # 切换语音库/语速：就地从当前位置用新参数续读，先用新库念一句
            # 提示（prefix），再接着念正文；不重发全文、不回到标题。
            voice = req.get("voice") or {}
            pos = engine.retune(voice, int(req.get("rate", 20)),
                                prefix=str(req.get("prefix") or ""))
            emit({"event": "retuned", "offset": pos,
                  "voice": voice.get("name", "")})
        elif cmd == "pos":
            # 「当前读到全书正文第几个字」：阅读器定时来问，用来记住朗读
            # 位置 / 停止时把光标对齐。返回的是全书绝对偏移，与 seg 事件
            # 同一套坐标，读屏光标与语音库进度因此不会各记一套。
            try:
                off = engine._abs_pos(engine._current_pos())
                total = int(getattr(engine, "_job_abs_base", 0) or 0) + \
                        len(getattr(engine, "_job_text", "") or "") - \
                        int(getattr(engine, "_job_resume", 0) or 0)
            except Exception:
                off, total = 0, 0
            emit({"event": "pos", "offset": int(off), "length": int(max(0, total))})
        elif cmd == "zdsr_status":
            # 「语音库试听」窗口查询争渡接口状态，只读、不发声。
            emit({"event": "zdsr_status", "status": _ZDSR.status()})
        elif cmd == "stop":
            engine.stop()
            emit({"event": "stopped"})
        elif cmd == "quit":
            engine.stop()
            emit({"event": "bye"})
            break
    try:
        sys.exit(0)
    except SystemExit as _e:
        _diag.swallow(_e, "moxiang_reader_speech.py:1586")


if __name__ == "__main__":
    main()
