# -*- coding: utf-8 -*-
"""阅读窗口「界面开关设置与快捷键帮助关于」功能块（第 3 批：拆分 ReaderApp 大类）。

ReaderApp 的 10 个方法按 1 个连续段整段搬移到本模块，缩进与函数体逐字未改；
ReaderApp 内保留同名同签名的薄转发方法。

模块加载完成后由 moxiang_reader 调用 bind(globals()) 注入 9 个原模块名字，
这样被搬移的函数体无需改动，也不产生循环导入。
"""
_NEED = ('Path', '__file__', '_diag', '_reader_perf_labels', '_rsp', 'data', 'ui', 'win32con', 'win32gui')


def bind(namespace):
    """由 moxiang_reader 在其模块级名字就绪后调用，注入原模块名字（界面开关设置与快捷键帮助关于 块）。"""
    for k in _NEED:
        v = namespace.get(k)
        if v is None:
            raise RuntimeError("bind: missing " + k)
        globals()[k] = v
    return len(_NEED)


class _ReaderHelpMixin:
    """被搬移的 10 个方法（self 仍为 ReaderApp 实例）。"""


    def toggle_classic_menu(self):
        """切换资源管理器右键菜单样式（新式 / 经典完整菜单）。"""
        on = data.classic_menu_enabled()
        if on:
            ask = ("当前右键菜单是「经典样式」，第三方项目（包括本阅读器）直接显示。\n\n"
                   "要恢复 Windows 11 新式菜单吗？恢复后，这些项目会重新收进"
                   "「显示更多选项」。")
        else:
            ask = ("Windows 11 默认把第三方软件（WinRAR、7-Zip、本阅读器）的右键项目"
                   "收进「显示更多选项」，右键后还要再展开一次才能看到。\n\n"
                   "开启后改为经典完整菜单（和 Windows 10 一样），右键直接显示全部项目。\n"
                   "需要重启一次资源管理器：任务栏会闪一下，已打开的程序不受影响。\n\n"
                   "现在开启吗？")
        r = win32gui.MessageBox(self.hwnd, ask, "右键菜单样式",
                               win32con.MB_YESNO | win32con.MB_ICONQUESTION
                               | win32con.MB_DEFBUTTON1)
        if r != win32con.IDYES:
            self._say("已取消，右键菜单样式没有改动。")
            return
        ok, msg = data.set_classic_menu(not on)
        if not ok:
            self._say(msg)
            return
        self._say(msg + "正在重启资源管理器……")
        ok2, msg2 = data.restart_explorer()
        self._build_menu()
        self._say(msg2)

    def toggle_reopen_last_book(self):
        """设置菜单里的开关：下次启动是否自动打开上次退出的书。"""
        on = bool(self.settings.get("reopen_last_book", False))
        self.settings["reopen_last_book"] = not on
        data.save_settings(self.settings)
        self._build_menu()
        if not on:
            self._status("已开启「启动时自动打开上次的书」：下次启动会自动打开"
                         "上次退出的书，并停在当时的阅读位置。")
        else:
            self._status("已关闭「启动时自动打开上次的书」：下次启动是空白界面，"
                         "按 Ctrl+O 打开电子书。")

    def show_settings(self):
        dlg = ui.SettingsDialog(self, perf_labels=_reader_perf_labels())
        dlg.run()
        self._refresh_menus()
        # 确定/应用由对话框内给出统一措辞；取消或清除缓存不再误报「设置已保存」。
        if dlg.result_message:
            self._status(dlg.result_message)

    def show_voice_test(self):
        return _rsp._ReaderSpeechMixin.show_voice_test(self)


    def show_keys(self):
        text = (
            "菜单栏：按 Alt 或 F10 激活；Alt+F / V / P / K / N / L / S / H "
            "直接打开对应菜单（N 是「笔记」）；"
            "Esc 退出菜单。\n\n"
            "Alt+F 菜单中的「导出为」子菜单：支持 TXT/EPUB/PDF/MOBI/AZW3 等"
            "全部格式，方向键选中后回车，再在保存对话框选择路径。\n"
            "TXT 会先写出已识别内容，若识别尚未完成，后续每页结果自动续写；"
            "其它格式在识别完成后一次写出并朗读结果。\n\n"
            "Ctrl+O 打开电子书　Ctrl+F 查找　Ctrl+D 添加书签　Ctrl+B 管理书签　"
            "Ctrl+L 书库　F5 目录　F6 回到当前章　F7 显示/关闭原图　F8/F9 连接手机\n"
            "F11 隐藏控件全屏阅读（再按显示控件）；显示原图时 F11 是原图全屏。\n"
            "打开图片格式时会自动在屏幕上显示原图；在原图窗口里按加号/减号缩放、"
            "0 适应窗口、方向键平移、Home 回到中央、Esc 关闭；"
            "F11 或窗口内「全屏」按钮可全屏显示，进入时会朗读「已全屏」，"
            "再按 F11、Esc 或「退出全屏」按钮回到并排窗口。\n"
            "Ctrl+N 为选中文本写笔记　Ctrl+J 摘录选中文本　Ctrl+M 管理笔记与摘录\n"
            "Ctrl+= 增大字号　Ctrl+- 减小字号　Ctrl+Q 停止后台识别（仅加载中）\n"
            "「设置 → 阅读」可选择识别性能档与 GPU 加速；GPU 加速用本机显卡，不联网。\n"
            "「朗读 → 语音库试听」可逐个试听争渡读屏、微软在线与系统语音库；"
            "争渡走独立通道，与读屏主通道互不干扰。\n"
            "Esc（主界面）：隐藏窗口到通知区域，后台朗读继续，不需要任何开关。\n"
            "通知区域：Win+B 选中「电子书阅读器」图标，回车或双击恢复窗口；"
            "右键（或 Shift+F10）打开操作菜单，内容与 Alt 菜单一致，"
            "方向键可找到「退出」。\n"
            "Alt+F4 退出程序（行为不变）；目录面板 / 过滤框里的 Esc 仍是"
            "关闭目录或清空过滤，不会被隐藏窗口抢走。\n\n"
            "目录面板（F5 打开）：\n"
            "上下方向键选择章节，回车或空格跳转到该章，Esc 关闭并回到正文。\n"
            "过滤框：输入关键字即时过滤章节并播报匹配条数，向下方向键或回车进入"
            "结果列表，Esc 清空过滤；目录里按 F4 可直接进入过滤框，"
            "Tab 在正文、过滤框、章节树之间轮转。\n"
            "直接打字：在目录里输入一个字，跳到下一个以该字开头的章节，"
            "连续输入继续向后查找。\n"
            "Ctrl+上方向键 / Ctrl+下方向键：跳到上一章 / 下一章（仅在目录里生效）。"
            "列表最上面也有这两条。\n"
            "F6：把目录选中项与焦点同步到正在阅读的章节，并播报章节名。\n"
            "当前正在阅读的章节，标题后带「当前章」，不靠颜色区分。\n\n"
            "朗读（默认快捷键，均可在设置中自定义，且后台可用）：\n"
            "Ctrl+P 朗读/停止　Ctrl+Shift+Up 语速加快　Ctrl+Shift+Down 语速减慢\n"
            "Ctrl+Shift+Right 下一个语音库　Ctrl+Shift+Left 上一个语音库\n"
            "语速以 5 为单位调整，范围 5–100（20 为正常语速）；朗读中切换语音库"
            "或调速，会先用新语音库报出名称/档位，再接着念正文。\n"
            "自定义时按键写英文键名（Up/Down/Left/Right），写箭头 ↑↓←→ 也能识别；"
            "与其它软件冲突时在「设置」→「朗读」页改后重新注册。\n\n"
            "正文：方向键、Home / End、PageUp / PageDown、Ctrl+Home 开头、"
            "Ctrl+End 结尾、Ctrl+A 全选、Ctrl+C 复制。\n"
            "Tab / Shift+Tab 在工具栏与正文之间轮转。\n\n"
            "管理书签 / 书库（最近打开）/ 收藏夹：上下方向键选择，"
            "Shift+方向键连选，Ctrl+A 全选，Delete 删除选中项，"
            "Shift+F10 或右键打开操作菜单（打开、删除、全选、复制路径）。\n\n"
            "笔记 / 摘录：先用鼠标拖选或 Shift+方向键选中正文文字，"
            "Ctrl+N 写笔记、Ctrl+J 直接摘录，不选中文字时会朗读提示。\n"
            "写笔记窗口：Tab 在「选中原文（只读）」与「笔记内容」之间切换，"
            "Ctrl+回车保存，Esc 取消；两个输入框读屏都能逐字朗读。\n"
            "管理笔记与摘录：上下方向键选择，回车跳回原文并朗读笔记内容，"
            "Delete 删除，Shift+F10 或右键打开操作菜单，Ctrl+A 全选；"
            "「显示全部书籍的笔记」复选框用空格切换。\n"
            "阅读统计：显示本书、今日、累计阅读时长与笔记、摘录条数，"
            "方向键滚动，Esc 关闭。统计全程静默，不弹提示、不打断朗读。\n\n"
            "查找：Ctrl+F 聚焦查找框，输入即列出匹配摘要。回车直接跳到第一处开始阅读；"
            "向下方向键进入结果列表，上下选择后回车跳转；跳转后搜索框自动清空并收起面板。"
            "F3 继续查找下一处；Esc 关闭查找。"
            "隐藏控件全屏：工具栏「⛶ 隐藏控件」或「视图 → 隐藏控件全屏阅读」或 F11，"
            "只留正文，按 Esc 或把鼠标移到屏幕顶端恢复控件。窗口内按 F1 打开帮助文档。"
        )
        win32gui.MessageBox(self.hwnd, text, data.APP_NAME + " - 快捷键说明",
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)

    def _doc_path(self, name):
        """随安装包分发的文档：程序同目录 / 安装根目录 / 工作区 installer 目录。"""
        here = Path(__file__).resolve().parent
        for p in (here / name, here.parent / name,
                  here.parent / "installer" / name):
            if p.is_file():
                return p
        return None

    def _intro_path(self):
        return self._doc_path("电子书阅读器_功能介绍与开源声明.txt")

    def show_help_doc(self):
        """帮助文档（F1）：覆盖全部菜单、选项卡与键盘操作。"""
        name = "电子书阅读器_帮助文档.txt"
        p = self._doc_path(name)
        if not p:
            win32gui.MessageBox(self.hwnd, "找不到帮助文档：" + name,
                                data.APP_NAME + " - 帮助文档",
                                win32con.MB_OK | win32con.MB_ICONWARNING)
            self._status("帮助文档缺失。")
            return
        try:
            text = p.read_text(encoding="utf-8-sig")
        except Exception:
            try:
                text = p.read_text(encoding="gb18030", errors="replace")
            except Exception as e:
                self._status("读取帮助文档失败：" + str(e))
                return
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        ui.IntroDialog(self, data.APP_NAME + " - 帮助文档", text,
                       hint="帮助文档").run()
        self._status("已关闭帮助文档。")

    def show_intro(self):
        p = self._intro_path()
        if not p:
            win32gui.MessageBox(
                self.hwnd,
                "找不到功能介绍文件。\n请把《电子书阅读器_功能介绍与开源声明.txt》"
                "放在程序所在目录或其上级目录。",
                data.APP_NAME + " - 功能介绍",
                win32con.MB_OK | win32con.MB_ICONWARNING)
            self._status("功能介绍文件缺失。")
            return
        try:
            text = p.read_text(encoding="utf-8-sig")
        except Exception:
            try:
                text = p.read_text(encoding="gb18030", errors="replace")
            except Exception as e:
                self._status("读取功能介绍失败：" + str(e))
                return
        # 原生 Edit 需要 CRLF 才能正确换行
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        ui.IntroDialog(self, data.APP_NAME + " - 功能介绍与开源声明", text).run()
        self._status("已关闭功能介绍。")

    def show_about(self):
        text = (
            "%s v%s\n\n"
            "这是给自己用的「在电脑上读书」工具：为了能够直接在电脑上阅读自己"
            "已经拥有的各种电子书，不改动原文件。\n\n"
            "3.0 起阅读与转换功能已合并为一个应用：按 Alt 打开菜单即可进入"
            "「转换界面」做批量格式转换，两个界面相互切换，共用一个托盘图标、"
            "一个安装包与一个更新入口。\n\n"
            "本应用主要负责在电脑上把书读出来并做批量格式转换，"
            "方便在手机、电子书阅读器、听书机等便携设备上使用。"
            "另可用「文件 → 导出为」把正文导出为 TXT、EPUB、"
            "PDF（图文重排或原版式）、MOBI、AZW3 等全部支持格式；TXT 支持边识别边续写。\n\n"
            "完全依赖 Windows 原生无障碍（MSAA / UIA），兼容 NVDA、争渡、"
            "讲述人、阳光、JAWS 等任意读屏软件；程序本身不做内置朗读。\n\n"
            "正文为原生 RichEdit 控件，光标可自由移动；插图以 RTF 内联"
            "保留在原文位置；扫描版 PDF 支持边识别边读，MOBI / AZW3 首次转换先显示"
            "开头前文，老式 PDF 的乱码文字层可自动修复。\n\n"
            "支持格式：PDF / EPUB / MOBI / AZW3 / FB2 / DJVU / CHM / TXT / "
            "HTML / DOC / DOCX / RTF / ODT 等。\n\n"
            "完整功能介绍与所采用的开源项目清单，请打开「帮助 → 功能介绍与开源声明」。\n"
            "用户数据：%s"
        ) % (data.APP_NAME, data.APP_VER, data.DATA_DIR)
        try:
            from moxiang_donate import DISCLAIMER
            text += "\n\n" + DISCLAIMER
        except Exception as _e:
            _diag.swallow(_e, "moxiang_reader.py:5327")
        win32gui.MessageBox(self.hwnd, text, "关于" + data.APP_NAME,
                            win32con.MB_OK | win32con.MB_ICONINFORMATION)
