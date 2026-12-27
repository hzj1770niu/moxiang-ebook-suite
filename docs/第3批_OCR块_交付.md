# 第 3 批第 3 块：拆分 ReaderApp「OCR 调用」功能块

## 1. 本批改动清单

| 文件 | 行数变化 | 原因 |
| --- | --- | --- |
| `src/moxiang_reader.py` | 5143 → 4837（-306 行） | 12 个 OCR 相关方法按 6 个连续段整段搬出；类内保留同名同签名薄转发（36 行）；新增 `import moxiang_reader_ocr as _roc` 与 `_roc.bind(globals())` |
| `src/moxiang_reader_ocr.py` | 新增 374 行 | 承载 12 个方法（`_ReaderOcrMixin`，缩进与函数体逐字未改），`bind()` 注入 19 个原模块名字 |
| `docs/第3批_OCR块_交付.md` | 新增 | 本交付记录 |

**6 个连续段**（行号为改动前主文件）：2099-2231、2315-2338、2366-2369、
2864-2898、2999-3090、4222-4276，共 343 行。
含 `_post_batch`、`_drain_batch_ocr`、`open_image_batch`、`_image_doc_active`、
`_accept_image_paths`、`_paste_image`、`_page_metrics`、`_toggle_original_image`、
`set_page_view`、`show_live_ocr`、`_after_live_ocr`、`open_ocr_edit` 共 12 个方法。

**新建模块前检查**（沿用误伤修复的防止再犯规则）：`src/` 同名文件无、
`git ls-tree` 无、payload / github repo / gh_clone / 安装目录四副本均无同名。

**本批删除项 / 新增或改动项一一对应**：

| 删除项 | 新增或改动项 |
| --- | --- |
| ReaderApp 内 6 段共 343 行方法体 | `_ReaderOcrMixin` 内同名同序 12 个方法体（逐字一致） |
| 无 | ReaderApp 内 12 个薄转发方法（36 行，签名逐字一致） |
| 无 | `import moxiang_reader_ocr as _roc` 1 行 |
| 无 | `_roc.bind(globals())` 1 行 + `bind()`（注入 `EM_SETREADONLY`、`ID`、`WM_APP_BATCH_OCR`、`WM_APP_LIVE_TEXT`、`_diag`、`_dib_to_png`、`_is_image_path`、`_log_exception`、`_user32`、`core`、`ctypes`、`data`、`get_text`、`os`、`reader`、`rich_get_sel`、`threading`、`ui`、`win32gui`） |

**未改动**：菜单项名称与顺序、快捷键、控件类型与读屏名字/帮助文本、焦点顺序、
播报文案与时机、导出结果、朗读服务进程与网页网关。

## 2. 自测记录

- **等价性验证 42/42**：12 个方法源码逐字一致 + AST 函数体一致 + 转发签名/调用目标一致 +
  主文件「逆向还原」与改动前逐行一致 + bind 注入名字与原地一致 + 2 组运行时新旧对照
  （`_image_doc_active`、`_page_metrics`）一致。`_batch3_verify_block.py` 的过期断言
  `>=20 个方法` 改为按块期望数（朗读 30 / OCR 12），属验证工具口径修正。
- **打包护栏** `check_payload.py` 通过（8 个必需模块齐全、禁用产物 0、清理规则 281 条保留）。
- **真机两窗口**：标题「阅读窗口」「转换窗口」；阅读窗口 9 顶层菜单 / **97 项**、
  朗读子菜单 **28 项**，转换窗口 6/38 项不变，与零号前置基线逐项一致。
- **79 项 / 朗读 10 项波动的专项对照**：本批首次启动后曾出现「（未检测到语音库）」
  （97→79）；用 `temp/_batch3_ocr_live_compare.py` 把**改动前备份源码**装入安装目录、
  同样启动时长对照，改动前 97/28、本批 97/28，两版一致，判定为朗读服务启动时序波动，
  与本批无关（朗读服务 `SpeechEngine._start`、`_refresh_menus`、`voices_by_id` 均在主文件
  未被搬移处）。触发「重新扫描语音库」命令后复查亦排除了功能失效。
- **菜单静态** 64/64、48/48 名称与顺序一致；**键位清单 63 条不变**。
- **GUI 逐控件自测 56 项全过**（15 菜单入口 / 14 标题与焦点 / 12 tooltip / 15 更新窗口），
  NVDA 控制器可用。
- **网页端真机 7/7**；**导出四格式正文逐字比对**：TXT/EPUB/PDF/Word 全部一致，差异 0。
- **质量护栏**：文件 54、总行数 56,073→56,142、函数 2,090→2,103；
  吞异常 86、超百行函数 55、循环依赖 0、诊断点 646 均无变化；
  重复滑窗 246→247、独立重复区域 126→128。逐窗定位新增的 1 个滑窗是
  `bind()` 模板头在 `moxiang_reader_ocr.py` 与 `moxiang_reader_speech_parts.py`
  之间重复（8 行完全一致），属拆分模板同构，**业务代码零重复、函数体未复制**。
- **回归测试脚本配套适配**（不改变断言口径，只读源码集合改为「主文件 + 主文件 import 的功能块」）：
  `output/test_live_restore_last_book.py`、`test_batch_image_ocr.py`、
  `test_image_no_title.py`、`test_reader_drop_paste.py` 共 4 个静态断言脚本单跑 4/4 通过。
  另修 `test_merge_export_clean.py`：epub 元数据 `moxiang-merge-<毫秒时间戳>` 随机 uid
  可能恰好含 "001" 导致偶发误报，只剔除 uid 本身，`ncx` 的 `navLabel`（章名）仍参与检测。
- **回归**：定向 46（与第 3 批第 2 块基线比对，静态断言适配后新增 0）+
  全量 119 两次；最终 `temp/regression_regression_batch3_ocr_final.json`
  119 脚本 / 94 通过 / 25 异常，与上批基线（37 异常）比对**新增代码回归 0**，
  消失 13 项为网关启动后环境改善。
- **五副本一致**：`test_guide_notes.py` 55/55，54 个 py 零差异；
  payload / github repo / gh_clone / 安装目录与主源码逐字节一致。

## 3. 回滚点

- 改动前提交：`e4d41ef 2026-12-26 13:08:20 +0800 test: 第3批朗读块 回归测试脚本兼容 mixin 拆分并补最终全量回归结论`。
- 源码备份：`temp/quality_backup_pre_batch3_ocr_20261226/moxiang_reader.py`（与主源码改动前逐字节一致）。
- 安装包回滚点：`电子书阅读器_安装包_v3.6.6.exe`（SHA256 `793366d3111da45e…`）。
- 本块单独提交：见 `git log` 最新一条。

## 4. 下一块

按既定顺序继续拆 ReaderApp / NativeApp 的剩余连续段，仍整段搬移加转发、
函数体不改；每块单独提交、单独自测、留回滚点。
