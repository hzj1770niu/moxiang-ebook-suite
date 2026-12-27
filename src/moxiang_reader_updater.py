# -*- coding: utf-8 -*-
"""阅读窗口「更新检查与便携版/本地安装」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 10 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 11 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('WM_APP_INSTALL', 'WM_APP_PORTABLE', 'WM_APP_UPDATE', '_diag', '_log_exception', 'data', 'os', 'threading', 'time', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字（更新检查与便携版/本地安装 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderUpdaterMixin:
    """被搬移的 10 个方法（self 仍为 ReaderApp 实例）。"""


    def _auto_check_update(self):
        """启动时静默检查更新；有新版本才弹窗，失败不打扰用户。"""
        if getattr(data, "PORTABLE", False):
            return                       # 便携版不走内置更新，避免被装成安装版
        if not self.settings.get("auto_check_update", False):
            return
        if getattr(self, "_update_prompted", False):
            return

        def work():
            hit = None
            try:
                import moxiang_updater as upd
                hit = upd.check_latest(upd.APP_ID, data.APP_VER)
            except Exception:
                hit = None        # 断网、清单不可用：静默放弃
            if hit:
                self._update_hit = hit
                win32gui.PostMessage(self.hwnd, WM_APP_UPDATE, 0, 0)

        threading.Thread(target=work, daemon=True).start()

    def _show_update_prompt(self):
        """自动检查确实发现「可下载安装」的新版本：弹更新窗口。"""
        if getattr(self, "_update_prompted", False):
            return
        hit = getattr(self, "_update_hit", None) or {}
        # 再核一道：准备中的版本、残留消息完全静默，不播报不弹窗。
        try:
            import moxiang_updater as upd
            if not upd.installable_release(hit.get("release"), data.APP_VER):
                return
        except Exception:
            return
        self._update_prompted = True
        ver = hit.get("latest") or ""
        try:
            self._status("发现新版本 %s，正在打开更新窗口。" % ver)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4562")
        try:
            upd.show_update_dialog(self.hwnd, data.APP_NAME, upd.APP_ID,
                                   data.APP_VER, auto=True,
                                   release=hit.get("release"))
        except Exception as e:
            _log_exception("show_update_prompt")
            self._status("无法打开更新窗口：%s" % str(e)[:80])

    def check_for_updates(self):
        """帮助 → 检查更新：打开在线更新对话框（便携版不更新，提示重新创建）。"""
        if getattr(data, "PORTABLE", False):
            win32gui.MessageBox(
                self.hwnd,
                "当前运行的是绿色便携版，不通过内置更新升级。\n\n"
                "需要新版本时：在正式版或新版里用「设置 → 创建绿色便携版」重新生成，\n"
                "再把它整个拷贝过来替换本文件夹即可，书库与设置都在「便携数据」里不会丢。",
                "检查更新", win32con.MB_OK | win32con.MB_ICONINFORMATION)
            self._status("便携版不自动更新。")
            return
        try:
            import moxiang_updater as upd
            upd.show_update_dialog(
                self.hwnd, data.APP_NAME, upd.APP_ID, data.APP_VER)
            self._status("检查更新已结束。")
        except Exception as e:
            win32gui.MessageBox(
                self.hwnd,
                "无法打开检查更新：%s\n\n可访问项目主页手动下载：\n%s"
                % (e, "https://github.com/hzj1770niu/moxiang-ebook-suite"),
                "检查更新", win32con.MB_OK | win32con.MB_ICONWARNING)

    # ---------------- 设置 → 创建绿色便携版 ----------------
    def create_portable_dialog(self):
        """设置 → 创建绿色便携版：选版本与保存位置后后台复制生成。"""
        try:
            import moxiang_portable as port
            if getattr(data, "PORTABLE", False) or port.is_portable():
                win32gui.MessageBox(
                    self.hwnd,
                    "当前正在便携版中运行，无需再次创建。\n\n"
                    "把整个程序文件夹复制或压缩后发给别人即可，"
                    "书库与设置都在「便携数据」文件夹里。",
                    "创建绿色便携版", win32con.MB_OK | win32con.MB_ICONINFORMATION)
                return
            if getattr(self, "_portable_busy", False):
                self._say("便携版正在创建中，完成后会弹窗提示，请稍候。")
                return
            import moxiang_reader_ui as rui
            dlg = rui.PortableDialog(self)
            opt = dlg.result()
            if opt:
                self._start_portable_build(opt)
        except Exception as e:
            _log_exception("create_portable_dialog")
            self._status("无法打开创建便携版窗口：%s" % str(e)[:80])

    def _start_portable_build(self, opt):
        self._portable_busy = True
        self._portable_result = None
        self._portable_last_t = 0.0
        self._say("开始创建绿色便携版 v%s，正在复制程序文件…" % opt.get("version", ""))

        def work():
            try:
                import moxiang_portable as port
                r = port.build_portable(opt["dest"], root=opt.get("root"),
                                        version=opt.get("version"),
                                        make_zip=bool(opt.get("zip")),
                                        progress=self._portable_progress)
                self._portable_result = ("ok", r)
            except Exception as e:
                self._portable_result = ("err", str(e))
            try:
                win32gui.PostMessage(self.hwnd, WM_APP_PORTABLE, 0, 0)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4638")

        threading.Thread(target=work, daemon=True).start()

    def _portable_progress(self, done, total, name):
        """后台线程进度：节流后写状态栏（跨线程 SetWindowText 安全）。"""
        now = time.monotonic()
        if now - getattr(self, "_portable_last_t", 0.0) < 0.4:
            return
        self._portable_last_t = now
        try:
            pct = int(done * 100 / max(1, total))
            self._status("正在创建便携版：%d%%  %s" % (pct, str(name)[-40:]))
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4652")

    def _portable_finish(self):
        self._portable_busy = False
        res = getattr(self, "_portable_result", None) or ("err", "未知错误")
        kind, payload = res
        if kind == "ok":
            msg = "绿色便携版 v%s 已创建：\n\n%s" % (payload.get("version", ""), payload.get("dir", ""))
            if payload.get("zip"):
                msg += "\n\nZIP 压缩包：\n%s" % payload["zip"]
            msg += ("\n\n共 %d 个文件，约 %.1f MB。\n把文件夹或压缩包拷给别人即可直接运行，"
                    "数据保存在程序目录的「便携数据」文件夹。"
                    % (payload.get("files", 0), payload.get("bytes", 0) / 1048576.0))
            self._say("绿色便携版 v%s 已创建完成。" % payload.get("version", ""))
            self._status("绿色便携版已创建：%s" % payload.get("dir", ""))
            try:
                win32gui.MessageBox(self.hwnd, msg, "创建绿色便携版 - 完成",
                                    win32con.MB_OK | win32con.MB_ICONINFORMATION)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4671")
        else:
            self._say("创建绿色便携版失败。")
            self._status("创建绿色便携版失败：" + str(payload)[:120])
            try:
                win32gui.MessageBox(self.hwnd, "创建绿色便携版失败：\n\n%s" % payload,
                                    "创建绿色便携版", win32con.MB_OK | win32con.MB_ICONWARNING)
            except Exception as _e:
                _diag.swallow(_e, "moxiang_reader.py:4679")

    # ---------------- 设置 → 安装到本机（便携版） ----------------
    def install_to_local_dialog(self):
        """便携版：调用官方安装包把程序装到本机，装完迁移便携数据。"""
        try:
            import moxiang_portable as port
            if not (getattr(data, "PORTABLE", False) or port.is_portable()):
                win32gui.MessageBox(
                    self.hwnd,
                    "当前运行的就是本机安装版，无需再安装。\n\n"
                    "如需重装或修复，请运行安装包，或在「帮助 → 检查更新」里更新。",
                    "安装到本机", win32con.MB_OK | win32con.MB_ICONINFORMATION)
                return
            if getattr(self, "_install_busy", False):
                self._say("正在安装到本机，请稍候。")
                return
            r = win32gui.MessageBox(
                self.hwnd,
                "把当前绿色便携版安装到本机？\n\n"
                "· 程序会使用本文件夹里的官方安装包，没有就自动联网下载；\n"
                "· 随后弹出安装向导；\n"
                "· 安装完成后，自动把「便携数据」里的书库、设置、书签、配对码\n"
                "  迁移到本机（不覆盖本机已有的同名文件）；\n"
                "· 装好后与正常安装的电子书阅读器完全一样：自动更新、文件关联、\n"
                "  开始菜单和桌面快捷方式、卸载程序都齐全；\n"
                "· 安装完成后可以删除本便携文件夹。\n\n"
                "现在开始吗？",
                "安装到本机",
                win32con.MB_YESNO | win32con.MB_ICONQUESTION | win32con.MB_DEFBUTTON1)
            if r != win32con.IDYES:
                return
            self._start_install_local()
        except Exception as e:
            _log_exception("install_to_local_dialog")
            self._status("无法开始安装到本机：%s" % str(e)[:80])

    def _start_install_local(self):
        self._install_busy = True
        self._install_result = None
        self._install_dl_t = 0.0
        self._say("准备安装到本机，正在查找官方安装包…")

        def work():
            import tempfile
            import moxiang_portable as port
            tmp = ""
            try:
                import moxiang_updater as upd
                plan = port.plan_install(version=data.APP_VER)
                path = plan.get("path")
                if plan.get("kind") == "remote":
                    rel = plan["release"]
                    fname = rel.get("file") or (
                        "电子书阅读器_安装包_v%s.exe" % plan.get("version", ""))
                    tmp = os.path.join(tempfile.gettempdir(), fname)
                    self._say("正在下载 v%s 官方安装包，下载完成后自动弹出安装向导。"
                              % plan.get("version", ""))
                    self._install_dl_t = 0.0

                    def progress(done, total, pct):
                        now = time.monotonic()
                        if now - self._install_dl_t < 0.4:
                            return
                        self._install_dl_t = now
                        try:
                            self._status("正在下载官方安装包：%d%%（%.0f / %.0f MB）" % (
                                pct, done / 1048576.0, (total or 0) / 1048576.0))
                        except Exception as _e:
                            _diag.swallow(_e, "moxiang_reader.py:4748")

                    upd.download(rel, tmp, progress=progress,
                                 status=lambda t: self._status("安装包下载：" + str(t)[:60]))
                    path = tmp
                self._status("正在打开安装向导…")
                proc = upd.launch_installer(path)
                code = port.wait_process_exit(proc) if proc else None
                if code != 0:
                    self._install_result = ("cancel", code)
                    return
                self._status("安装完成，正在迁移便携数据…")
                self._say("安装完成，正在把便携数据迁移到本机。")
                mig = port.migrate_portable_data()
                self._install_result = ("ok", {"version": plan.get("version", ""),
                                               "mig": mig, "root": str(port.app_root())})
            except Exception as e:
                self._install_result = ("err", str(e))
            finally:
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError as _e:
                        _diag.swallow(_e, "moxiang_reader.py:4772")
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_INSTALL, 0, 0)
                except Exception as _e:
                    _diag.swallow(_e, "moxiang_reader.py:4776")

        threading.Thread(target=work, daemon=True).start()

    def _install_local_finish(self):
        self._install_busy = False
        res = getattr(self, "_install_result", None) or ("err", "未知错误")
        kind, payload = res
        try:
            if kind == "ok":
                mig = payload.get("mig") or {}
                msg = ("电子书阅读器 v%s 已安装到本机。\n\n"
                       "便携数据迁移：已复制 %d 个文件，跳过 %d 个"
                       "（本机已有同名文件不覆盖）。"
                       % (payload.get("version", ""), mig.get("copied", 0),
                          mig.get("skipped", 0)))
                if mig.get("skipped_items"):
                    msg += "\n未迁移：" + "、".join(mig["skipped_items"])
                msg += ("\n\n现在可以删除便携版文件夹：\n%s\n\n"
                        "本窗口仍是便携版，退出后从开始菜单或桌面打开新安装的"
                        "电子书阅读器即可；它和正常安装版完全一样"
                        "（自动更新、文件关联、卸载程序齐全）。" % payload.get("root", ""))
                self._say("已经安装到本机，便携数据迁移了 %d 个文件。" % mig.get("copied", 0))
                self._status("安装到本机完成。")
                win32gui.MessageBox(self.hwnd, msg, "安装到本机 - 完成",
                                    win32con.MB_OK | win32con.MB_ICONINFORMATION)
            elif kind == "cancel":
                self._say("安装向导没有完成，便携数据没有迁移。")
                self._status("安装到本机未完成（退出码 %s）。" % payload)
                win32gui.MessageBox(
                    self.hwnd,
                    "安装向导没有完成（退出码 %s），可能被取消或中途退出。\n\n"
                    "便携版不受影响，便携数据没有迁移。可以再次点「安装到本机」重试。"
                    % payload, "安装到本机", win32con.MB_OK | win32con.MB_ICONWARNING)
            else:
                self._say("安装到本机失败。")
                self._status("安装到本机失败：" + str(payload)[:120])
                win32gui.MessageBox(
                    self.hwnd,
                    "安装到本机失败：\n\n%s\n\n便携版不受影响。也可以前往项目主页"
                    "手动下载安装包：\n"
                    "https://github.com/hzj1770niu/moxiang-ebook-suite/releases"
                    % payload, "安装到本机", win32con.MB_OK | win32con.MB_ICONWARNING)
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:4820")
