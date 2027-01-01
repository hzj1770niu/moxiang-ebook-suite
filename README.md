# 墨香电子书工具套装 / Moxiang Ebook Suite

免费、本机离线处理、完整支持读屏的 Windows 电子书转换与无障碍阅读工具。
Free, offline, screen-reader accessible Windows tools for converting scanned
books and PDFs with OCR, and for reading ebooks with a screen reader.

两款由「站在树上的牛」个人制作、免费公开供个人学习与使用的 Windows 桌面软件：

| 软件 | 用途 | 当前版本 |
| --- | --- | --- |
| 墨香电子书 (Moxiang Ebook Converter) | 把已有电子书、扫描书与 PDF 识别转换成全部 13 种支持格式，供手机、阅读器、听书机等设备使用 | 2.0.63 |
| 电子书阅读器 (Ebook Reader) | 直接在电脑上打开并阅读已有电子书，不改动原文件，可导出全部 13 种支持格式，带内置语音朗读、目录导航 | 1.4.39 |

两款已合并为 suite 单安装包，当前版本 **3.6.27**（版本号只在「关于软件」与安装包文件属性可见）；上表为合并前的历史版本。

两款软件均为本机处理，不上传用户文档；界面全部采用 Windows 原生控件，
完整支持读屏软件（NVDA、争渡、讲述人、JAWS 等）与键盘操作。

## 维护者入口 / For maintainers

- 接手本项目（AI、工程师或作者本人）请先读 [交接卡](docs/交接卡.md) 与 [AGENTS.md](AGENTS.md)。
- 分层、依赖方向与按行号标注的核心文件分区见 [代码结构说明](docs/代码结构说明.md)。
- 交付命名：安装包文件名固定 `墨香电子书.exe`，不带版本号；版本号见文件属性。

## 直接下载 / Download

- 合并版（当前 3.6.27，推荐）：
  https://github.com/hzj1770niu/moxiang-ebook-suite/releases/download/suite-v3.6.19/moxiang-suite-setup.exe
  下载后保存为「墨香电子书.exe」，文件名不带版本号；版本号见 Windows 文件属性。
- 墨香电子书（合并前历史版本 2.0.63）：
  https://github.com/hzj1770niu/moxiang-ebook-suite/releases/download/converter-v2.0.63/moxiang-converter-setup-v2.0.63-x64.exe
- 电子书阅读器 1.4.39：
  https://github.com/hzj1770niu/moxiang-ebook-suite/releases/download/reader-v1.4.39/ebook-reader-setup-v1.4.39-x64.exe
- 全部历史版本：https://github.com/hzj1770niu/moxiang-ebook-suite/releases

安装完成页可勾选「显示本次更新日志」，查看该版本的更新日志。
升级安装会保留原有设置。

## 适用人群与关键词 / Keywords

中文关键词：电子书转换、扫描书识别、PDF 转 TXT、OCR 文字识别、中文 OCR、
EPUB 转换、电子书格式转换、电子书阅读器、读屏软件、无障碍阅读、视障辅助、
NVDA、争渡、讲述人、JAWS、语音朗读、批量转换、离线转换、Windows 桌面软件。

English keywords: ebook converter, ebook reader, PDF OCR, scanned book to text,
Chinese OCR, PDF to TXT, EPUB converter, book converter, screen reader, NVDA,
JAWS, accessibility, assistive technology, visually impaired, text to speech,
Windows OCR software, offline converter, batch conversion, Moxiang.

## English Summary

Moxiang Ebook Suite contains two free Windows desktop applications for
converting and reading ebooks, designed from the ground up for blind and
low-vision users:

- **Moxiang Ebook Converter** batch-converts ebooks, scanned books and PDFs
  with OCR (including Chinese and traditional Chinese text), strips repeated
  running heads / page numbers, and exports 13 formats such as TXT and EPUB.
  It also accepts photos uploaded from a phone over the local network.
- **Ebook Reader** opens ebooks without modifying the original files, with
  built-in text-to-speech reading, table-of-contents navigation and export.

Both use native Win32 controls, are fully keyboard operable, and work with
NVDA, JAWS, Narrator and Zhengdu. All processing happens locally on the
user's computer; documents are never uploaded. The installer is built with
Inno Setup and distributed via GitHub Releases.

## 项目主页与下载

- 项目主页：https://github.com/hzj1770niu/moxiang-ebook-suite
- 发布页（安装包）：https://github.com/hzj1770niu/moxiang-ebook-suite/releases
- 版本清单：https://github.com/hzj1770niu/moxiang-ebook-suite/blob/main/update/manifest.json
- 更新日志：https://github.com/hzj1770niu/moxiang-ebook-suite/blob/main/CHANGELOG.md

## 检查更新（国内网络直连，不需要梯子）

两款软件的「帮助」菜单里都有：

- **检查更新…** — 读取在线版本清单，显示当前版本、最新版本和**每个版本的更新日志**；
  发现可安装的新版本后按「下载更新」下载，下载完成后由用户自行运行安装包；
  「取消更新」不更新并关闭窗口，下载中按它可中止下载。
- **启动时自动检查更新** — 默认关闭，需要时可在「设置」里开启；只有确实存在
  可下载安装的新版本才提示，没有新版本时不弹窗、不播报。
- **项目主页与下载…** — 用浏览器打开项目主页。

版本清单与更新日志走 jsDelivr 国内节点及多个 GitHub 文件转发镜像，安装包走
多个国内可直连的转发镜像并自动回退；任一来源可用即可完成检查与下载。
下载支持断点续传与 SHA256 完整性校验，可随时取消。

清单采用 `update/manifest.json`。安装包尚未上传时 `latest_release.pending` 为
`true` 且 `url` 为空，程序只展示更新日志、不提供下载；上传安装包到 Release 后，
填入 `url` / `size` / `sha256` 并把 `pending` 改为 `false` 即自动生效，
**无需重新发布程序**。

## 目录

```
src/          两款软件的全部 Python 源码与图标资源
docs/         帮助文档、功能介绍与开源声明、许可协议、简介录音稿
installer/    Inno Setup 构建脚本与 SFX 配置（路径需按本机调整）
update/       manifest.json —— 版本清单与逐版本更新日志
CHANGELOG.md  按版本汇总的更新日志
```

安装包（约 700 MB / 个）不在本仓库内，通过 GitHub Release 分发。
仓库 main 分支为开发主线；正式发布版本与下载以 `update/manifest.json` 为准。
构建脚本中的 `D:\墨香电子书工作区` 为作者本机路径，
复现构建时请改成自己的目录，并自备 Python 3.13 运行环境与依赖。

## 更新日志约定

每个发布版本在 `CHANGELOG.md`、`update/manifest.json` 的 `releases` 数组，
以及两款软件帮助文档的「更新日志」章节中都有对应条目，包含版本号、日期、
功能与缺陷修复说明。同一版本内同一功能多次修复合并为一条功能记录，不逐次拆条。
未推送发布前连续迭代的多个小版本，合并为最新版本的一条整合日志。
