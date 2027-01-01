# AGENTS.md —— 接手本项目前必读

面向所有 AI 编码助手。**完整交接卡见 [`docs/交接卡.md`](docs/交接卡.md)**，先读它再动手。
配套：`docs/代码结构说明.md`（分层图 + 按行号标注的 core 分区）、`docs/零号前置_自查与功能清单比对.md`。

## 十分钟速查

- 项目：Windows 免费离线电子书转换 + 无障碍阅读工具，两款已合并为 suite 单安装包，当前版本 **3.6.25**。
- 工作根目录：`D:\墨香电子书转换工坊工作区`；唯一改码位置是 `src/`，**测试/转换输出只写 D 盘**。
- 解释器：`D:\墨香电子书转换工坊工作区\Python313\python.exe`（pyttsx3 / pywin32 / pyautogui / Pillow / pymupdf）。
- 五副本（改完必须同步）：`src` → `installer/payload/src`、`github/repo/src`、`temp/gh_clone/src`、
  `C:/Users/hzj/AppData/Local/电子书阅读器/src`；用 `temp/_sync_all_delivery.py` + `temp/_sync_installed.py`。
- 护栏：`python tools/check_payload.py`、`python tools/quality_check.py`（混乱指标只降不升、循环依赖 0）。
- 回归：`python temp/run_regression.py`（全量 119）+ 定向 46，与基线比对新增 0、消失 0。
- 结构整理等价性：`temp/_batch3_verify_block.py`（逐字 / AST / 转发 / 逆向还原 / bind / 透传）。
- 编译：`tools/check_payload.py` 通过后才允许 `ISCC.exe installer/setup_suite.iss`。

## 硬约束（违反即事故）

1. 零行为变化：菜单顺序、快捷键、读屏焦点与朗读、章节规则、导出结果、阅读/朗读位置不得改变。
2. 两个窗口标题固定「阅读窗口」「转换窗口」，不带版本号；版本号只在「关于软件」与安装包属性可见。
3. 全键盘可达 + 中文焦点朗读，NVDA / 争渡 / 讲述人 / JAWS 全支持。
4. 桌面快捷方式名固定「墨香电子书」；程序名、开始菜单组、文件关联中文名不变。
5. 交付必须是**完整安装包 .exe**（补丁包只用于线上「检查更新」）；不许把测试产物、`.bak`、`__pycache__`、日志、第三方自带测试编进包。
6. 完整包必须含当轮最新改动，交付前核对时间戳、hash、`update/manifest.json`。
7. 每批只做一件事：单独提交、单独自测、留回滚点；**禁止一次性大重构**。
8. `git push` 常被代理阻断，走 GitHub REST API 推送（见 `temp/_gh_commit_119.py`）。

## 交付命名规范（2026-12-27 起长期生效）

发布与同步到 G 盘的安装包文件名固定 **`墨香电子书.exe`**，**不带版本号**；
版本号由 Windows 文件属性给出：`VersionInfoVersion` / `VersionInfoProductVersion` = `3.6.25.0`，
文本版本 = `3.6.25`（即当前版本号）。ISS 的 `OutputBaseFilename=墨香电子书`。
G 盘交付目录 `G:\应用\文字处理`，旧包移入 `旧版备份_YYYYMMDD`。

## 不建议动

`docs/代码结构说明.md` §7 的四项后续路线（拆超长函数、core 拆包、清兼容标记、抽重复区域）
只影响读代码的人，不影响用户，且会改变调用栈；除非明确要长期接手维护，否则先补文档与护栏，别动结构。

## 出问题时

先查 `docs/交接卡.md` §9 常见坑表：五副本未同步、网页端缺配对码 `k=`、网关三端口离线、
覆盖安装进程占用、配置被测试污染、ctypes 64 位指针、`except: pass` 吞异常。

## 发版后必须同步源码开发包目录（长期约定，2027-01-01）

`D://墨香电子书_源码开发包` 是交付给用户 / 其他开发者直接开发修改的干净源码包。**每次新版编译、交付 G 盘并发布 GitHub 之后，必须把更新好的干净源码包整体替换进该目录**（`src\`、`installer\` 含 iss / 帮助与许可文档 / 整合后的更新日志 / `payload`、`构建脚本\`、`docs\`、`README_先看这里.md`、`安装包\墨香电子书_v<最新版>.exe`）。

该目录**绝不放入**：测试文件（`test_*.py`、`*_test.py`、tests 目录）、旧版备份（旧安装包、`旧版备份_*`、`.bak`、`_patch_backup*`）、过时文件（旧版本更新日志、旧文档）、`*.log`、`__pycache__`、试编译产物（`installer\output`、`output`）、临时脚本。替换前先清空旧内容，替换后自检：源码与工作区一致、`payload\src` 与 `src` 一致、版本/日志/帮助为最新版、安装包 sha256 与 G 盘交付包一致、包内 `sync_src.py` / `check_payload.py` / `build_help_content.py check` / `compile_installer.py --check-only` 全部通过。此规则适用于任何涉及墨香电子书的工作流（含新建工作流）。
