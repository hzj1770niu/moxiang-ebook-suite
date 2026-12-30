# -*- coding: utf-8 -*-
"""程序侧网关接入管理器。

职责：
  * 程序启动时在内部端口常驻启动本程序的手机服务（与 8765 网关解耦）。
  * 依据「实际启用的功能模块」生成能力声明，注册到 services.json 并每 5 秒
    心跳；托盘隐藏 / 关引导页不影响心跳（线程独立，只随程序真退出停止）。
  * 尝试绑定 8765；绑定成功者启动网关服务，失败者仅作客户端注册。
  * 提供统一二维码 URL（永远指向网关地址），供两个引导页与文档共用。
  * 程序真退出时注销注册并停止服务。

网关不认识本模块里的具体功能；能力标识、文案、容量、端口都由本模块
依据程序角色生成，网关只按注册结果渲染与转发。
"""
import moxiang_diag as _diag
import ctypes
import os
import time
import threading
from pathlib import Path

import moxiang_gateway as gw

# 内部端口（网关独占 8765 后，各服务退到内部端口）
PHOTO_PORT = 8771          # 工坊：手机照片上传（原 8765）
CONV_PORT = 8768           # 工坊：手机传文件转换
LIVE_HTTP_PORT = 8766      # 阅读器：实时识别 HTTP 备用
LIVE_TLS_PORT = 8767       # 阅读器：实时识别 HTTPS 实时取景
READ_CONV_PORT = 8770      # 阅读器：单文件转换
GATEWAY_PORT = 8765


def _folder(settings, key, fallback):
    try:
        return Path((settings or {}).get(key) or fallback)
    except Exception:
        return Path(fallback)


class _KeepAwake:
    """手机服务常驻期间阻止系统睡眠，保证锁屏后手机仍能随时操作。

    Windows 锁屏（Win+L）本身不影响网络服务，实测锁屏后网关与转换都正常；
    真正会让手机断线的是「空闲超时进入睡眠」。用
    SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) 让系统在有
    手机服务期间保持运行；不阻止关屏/锁屏，省电与隐私不受影响。

    该状态按线程生效，故用常驻守护线程持有，程序真退出时显式清除。
    """
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._active = False
        self.ok = False              # 执行状态是否成功设置（供诊断/验证）

    def start(self):
        if self._active:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run,
                                        name="moxiang-keepawake", daemon=True)
        self._thread.start()
        self._active = True

    def _run(self):
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.SetThreadExecutionState.argtypes = [wintypes.UINT]
            k32.SetThreadExecutionState.restype = wintypes.UINT
        except Exception:
            return
        flags = self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED
        try:
            prev = k32.SetThreadExecutionState(flags)
            # 返回 0 表示调用失败；非 0 表示设置成功（prev 为之前的标志）
            self.ok = bool(prev)
            # 每分钟刷新，防止某些电源策略/其它程序重置执行状态
            while not self._stop.wait(60):
                k32.SetThreadExecutionState(flags)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway_binding.py:83")
        finally:
            try:
                k32.SetThreadExecutionState(self.ES_CONTINUOUS)  # 清除，恢复默认
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway_binding.py:88")
            self.ok = False

    def stop(self):
        if not self._active:
            return
        self._active = False
        self._stop.set()


def start_deferred(binding, cleanup=None, on_error=None):
    """在后台低优先级线程里先清理上一轮中转产物，再启动手机网关服务。

    冷启动时同步删除上一轮手机上传 / 转换产物可能耗时数秒（实测最多 7 秒），
    会拖住主窗口出现；移到后台后主窗口可先响应，清理仍先于服务启动，
    不会误删新一轮手机上传。模块导入与窗口消息全部留在主线程，避免 COM 争用。
    """
    def work():
        try:
            k32 = ctypes.windll.kernel32
            k32.SetThreadPriority(k32.GetCurrentThread(), -1)  # BELOW_NORMAL
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway_binding.py:work.priority")
        if cleanup is not None:
            try:
                cleanup()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway_binding.py:work.cleanup")
        _diag.mark("gateway.cleanup done")
        try:
            binding.start()
            _diag.mark("gateway.start done")
        except Exception as e:
            if on_error is not None:
                try:
                    on_error(e)
                except Exception as _e2:
                    _diag.swallow(_e2, "moxiang_gateway_binding.py:work.on_error")
            else:
                _diag.swallow(e, "moxiang_gateway_binding.py:work.start")
    threading.Thread(target=work, daemon=True).start()


class GatewayBinding:
    """一个程序对应一个实例。app 提供 hwnd / manager.settings 等。"""

    def __init__(self, app, role, notify_photo=None, notify_live=None,
                 on_connect=None):
        self.app = app
        self.role = role                 # "converter" | "reader"
        self.pid = os.getpid()
        self.gateway = None
        self.heartbeat = None
        self.services = []               # 本程序启动的后台服务实例
        self.photo = None                # LanUploadService（工坊）
        self.conv = None                 # LanConvertService（工坊多文件）
        self.live = None                 # LiveOcrService（阅读器实时）
        self.read_conv = None            # LanConvertService（阅读器单文件）
        self._keepawake = _KeepAwake()   # 服务常驻期间阻止系统睡眠
        # 连接码按局域网 IP 持久化：IP 不变时每次启动都是同一个码，
        # 手机把地址存为书签即可，不必反复扫码；换网络自动用该网络的码。
        # 两个程序读同一份记录，保证首页、各能力卡片与后台服务用同一个码。
        self.code = gw.persistent_code()
        settings = getattr(getattr(app, "manager", None), "settings", None)
        if settings is None:
            settings = getattr(app, "settings", None)  # 阅读器：app.settings
        home = str(Path(os.environ.get("MOXIANG_PORTABLE_DATA")
                        or os.environ.get("USERPROFILE", ".")))
        self._notify_photo = notify_photo
        self._notify_live = notify_live
        self._on_connect = on_connect
        self._settings = settings
        self._app = app
        self._home = home
        self._photo_folder = _folder(settings, "lan_photo_dir", str(Path(home) / "手机照片"))
        self._conv_folder = _folder(settings, "lan_convert_dir", str(Path(home) / "手机传文件转换"))
        self._live_folder = _folder(settings, "live_ocr_dir", str(Path(home) / "实时识别文字"))

    def _gpu_getter(self):
        """网页端 GPU 开关：一律强制开启（DirectML）。

        工坊、阅读器、网页转换/阅读/实时识别全部强制走 GPU，不再读设置里的
        勾选状态；GPU 不可用时 OCR 引擎内部仍会静默回退 CPU，不会中断转换。
        保留 getter 形态，兼容各服务既有接口。
        """
        def getter():
            return True
        return getter

    # ---------- 能力声明（程序侧自行生成，网关不解释） ----------
    def caps(self):
        caps = []
        if self.role == "converter":
            # 网关首页统一走「上传拿 token → 转换 → 下载」流程，因此选文件/相册
            # 与转换必须落在同一个转换服务（8768），token 才能串起来。
            caps.append({"key": "upload", "label": "选文件", "prefix": "/c/form",
                         "port": CONV_PORT, "proto": "http", "capacity": "multi",
                         "kind": "form", "code": self.code})
            caps.append({"key": "album", "label": "相册选照片", "prefix": "/c/form",
                         "port": CONV_PORT, "proto": "http", "capacity": "multi",
                         "kind": "form", "code": self.code})
            # 批量转换 / 打包下载：工坊传文件转换服务，支持合并与分别导出。
            caps.append({"key": "batch", "label": "批量转换与打包下载", "prefix": "/c/convert",
                         "port": CONV_PORT, "proto": "http", "capacity": "multi",
                         "kind": "convert", "code": self.code})
            caps.append({"key": "single", "label": "单文件转换导出", "prefix": "/c/convert",
                         "port": CONV_PORT, "proto": "http", "capacity": "single",
                         "kind": "convert", "code": self.code})
        else:
            caps.append({"key": "live", "label": "相机实时识别", "prefix": "/r/live",
                         "port": LIVE_TLS_PORT, "proto": "https", "capacity": "single",
                         "kind": "live", "code": self.code})
            caps.append({"key": "album", "label": "相册选照片（单文件）", "prefix": "/r/single",
                         "port": READ_CONV_PORT, "proto": "http", "capacity": "single",
                         "kind": "form", "code": self.code})
            caps.append({"key": "upload", "label": "文件管理选文件（单文件）", "prefix": "/r/single",
                         "port": READ_CONV_PORT, "proto": "http", "capacity": "single",
                         "kind": "form", "code": self.code})
            caps.append({"key": "single", "label": "单文件转换导出", "prefix": "/r/single",
                         "port": READ_CONV_PORT, "proto": "http", "capacity": "single",
                         "kind": "convert", "code": self.code})
        return caps

    # ---------- 启动 / 停止 ----------
    def start(self):
        started = []
        gpu_getter = self._gpu_getter()
        if self.role == "converter":
            import moxiang_lan_server as lan
            import moxiang_lan_convert as conv
            self.photo = lan.LanUploadService(self._photo_folder, notify=self._notify_photo,
                                              port=PHOTO_PORT, code=self.code,
                                              gpu_getter=gpu_getter)
            self.conv = conv.LanConvertService(self._conv_folder, notify=None,
                                               port=CONV_PORT, code=self.code,
                                               gpu_getter=gpu_getter)
            for svc, name in ((self.photo, "手机照片接收"), (self.conv, "手机传文件转换")):
                info = svc.start()
                started.append((name, info))
        else:
            import moxiang_live_ocr as live
            import moxiang_lan_convert as conv
            self.live = live.LiveOcrService(notify=self._notify_live,
                                            port=LIVE_HTTP_PORT, tls_port=LIVE_TLS_PORT,
                                            code=self.code, on_connect=self._on_connect,
                                            gpu_getter=gpu_getter)
            self.read_conv = conv.LanConvertService(self._conv_folder, notify=None,
                                                    port=READ_CONV_PORT, code=self.code,
                                                    single_file=True, gpu_getter=gpu_getter)
            # 导出目录注入：复用 live 的默认导出逻辑
            try:
                self.live.set_export_folder(str(self._live_folder))
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway_binding.py:208")
            for svc, name in ((self.live, "相机实时识别"), (self.read_conv, "单文件转换")):
                info = svc.start()
                started.append((name, info))

        # 服务常驻期间阻止系统睡眠：锁屏后手机仍能随时操作，不会因空闲睡眠断网
        # （不阻止关屏/锁屏本身，只挡睡眠；程序真退出时自动清除）
        try:
            self._keepawake.start()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway_binding.py:218")

        # 注册 + 心跳（服务起来后再注册，保证判活时端口已可连）
        gw.register(self.role, self.pid, self.caps())
        self.heartbeat = gw.Heartbeat(self.role, self.pid, self.caps)
        self.heartbeat.start()

        # 尝试绑定 8765：成功者成为网关
        self.gateway = gw.GatewayService(port=GATEWAY_PORT, code=self.code)
        ginfo = gw.try_bind_gateway(self.gateway)
        self.gateway_ok = bool(ginfo.get("ok"))
        if not self.gateway_ok:
            self.gateway = None
        return {"started": started, "gateway": ginfo, "url": self.url()}

    def stop(self):
        # 真退出：停心跳、注销、停服务、停网关、恢复系统睡眠策略
        try:
            self._keepawake.stop()
        except Exception as _e:
            _diag.swallow(_e, "moxiang_gateway_binding.py:238")
        if self.heartbeat:
            try:
                self.heartbeat.stop()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway_binding.py:243")
        gw.unregister(self.role)
        if self.gateway:
            try:
                self.gateway.stop()
            except Exception as _e:
                _diag.swallow(_e, "moxiang_gateway_binding.py:249")
        for svc in (self.photo, self.conv, self.live, self.read_conv):
            if svc is not None:
                try:
                    svc.stop()
                except Exception:
                    pass

    def url(self):
        """统一二维码 / 地址：永远指向网关（网关本程序占有时用自身 IP）。"""
        ip = ""
        if self.gateway is not None:
            ip = getattr(self.gateway, "ip", "")
        if not ip:
            try:
                import moxiang_lan_server as lan
                ip = lan.local_ipv4()
            except Exception:
                ip = "127.0.0.1"
        return "https://%s:%d/?k=%s" % (ip, GATEWAY_PORT, self.code)

    def qrcode(self, path, box=190):
        try:
            import moxiang_lan_server as lan
            return lan.qrcode_bmp(self.url(), path, box)
        except Exception:
            return False
