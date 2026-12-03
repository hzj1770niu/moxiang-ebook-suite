# 墨香电子书工具套装

两款由「站在树上的牛」个人制作、免费公开供个人学习与使用的 Windows 桌面软件：

| 软件 | 用途 | 当前版本 |
| --- | --- | --- |
| 墨香电子书转换工坊 | 把已有电子书识别、转换并输出为全部 12 种支持格式，供手机、阅读器、听书机等设备使用 | 2.0.10 |
| 电子书阅读器 | 直接在电脑上打开并阅读已有电子书，不改动原文件，可导出全部 12 种支持格式，带内置语音朗读 | 1.2.3 |

两款软件均为本机处理，不上传用户文档；界面全部采用 Windows 原生控件，
完整支持读屏软件（NVDA、争渡、讲述人、JAWS 等）与键盘操作。

## 项目主页与下载

- 项目主页：https://github.com/hzj1770niu/moxiang-ebook-suite
- 发布页（安装包）：https://github.com/hzj1770niu/moxiang-ebook-suite/releases
- 版本清单：https://github.com/hzj1770niu/moxiang-ebook-suite/blob/main/update/manifest.json
- 更新日志：https://github.com/hzj1770niu/moxiang-ebook-suite/blob/main/CHANGELOG.md

## 检查更新（国内网络直连，不需要梯子）

两款软件的「帮助」菜单里都有：

- **检查更新…** — 读取在线版本清单，显示当前版本、最新版本和**每个版本的更新日志**；
  发现新版后按「立即更新」下载，**进度条跑满即下载完成，随后自动打开安装程序**。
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

安装包（约 440 MB / 个）不在本仓库内，通过 GitHub Release 分发。
构建脚本中的 `D:\墨香电子书转换工坊工作区` 为作者本机路径，
复现构建时请改成自己的目录，并自备 Python 3.13 运行环境与依赖。

## 更新日志约定

每个发布版本在 `CHANGELOG.md`、`update/manifest.json` 的 `releases` 数组，
以及两款软件帮助文档的「更新日志」章节中都有对应条目，包含版本号、日期、
功能与缺陷修复说明。

## 开源声明

采用的开源组件及其许可证见 `docs/` 下的「功能介绍与开源声明」与许可协议文档。
各组件版权与许可归其原作者所有。
