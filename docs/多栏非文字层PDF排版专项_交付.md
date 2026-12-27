# 多栏非文字层 PDF 排版逻辑专项 + 格式/进度/朗读专项收尾（2026-12-27）

## 一、本批任务来源

- 用户上一轮交办：全部整理完成后，测试「所有支持格式能否打开（硬盘找，缺的自己造）」「阅读进度：拖到中间退出重进是否还在」「Ctrl+P 朗读光标是否随朗读走；读一部分退出重进后朗读位置与光标位置是否一致」。
- 本轮用户补充：「可以在硬盘上抽取一些多栏的非文字层的 PDF 看它的排版逻辑是否也会因为我们这些代码以及函数的改变而破坏。如果发现了也要顺带把它修复，也是这一测试上面。」
- 因此把「多栏扫描版 PDF 排版逻辑核查」并入同一轮专项测试，不另起发布批次；未升版、未出安装包、未发布 GitHub。

## 二、样本抽取（只读扫描 G 盘，不改任何书）

- 工具：`temp/_fmt_pdf_scan_probe.py`（广撒网粗筛）、`temp/_fmt_pdf_multi_probe.py`（期刊杂志定向严筛）、`temp/_fmt_pdf_contact.py`（样页联络表目视复核）。
- 规模：G 盘共 29181 个 PDF；广筛 23060 个候选、定向筛 3347 本期刊杂志。
- 判据：
  - 非文字层：页面 `page.get_text()` 文字层字符数近零（命中样本 `avg_text_chars=0.0`），整页图像覆盖率 `1.00`；
  - 多栏：页面灰度二值化垂直投影，在页面中部 35%~65% 存在连续低覆盖竖带，且带两侧墨迹密度对称（sym 0.51~0.95），命中页再出联络表目视确认（读者、民间故事选刊、青年文摘彩版、电脑爱好者等双栏/多栏图文混排）。
- 结果：`output/格式专项_20261226/多栏PDF样本_定向.json` 收录 10 本真·多栏扫描版 PDF；联络表 `多栏PDF联络表_定向.png`、`多栏PDF联络表.png`。

## 三、静态核对：整理是否动过排版逻辑

基线 `6419bc3`（release 3.6.6，整理前）→ 当前 `97ced40`（第 3 批 20 块 + 冗余提示剔除后）：

| 文件 | diff |
| --- | --- |
| `src/moxiang_core.py`（版面排序 `layout_order_lines`、扫描页 OCR、文字层 PDF、原版式输出） | 0 |
| `src/moxiang_layout_pro.py`（`split_columns`/`build_page` 版面重建） | 0 |
| `src/moxiang_reader_core.py`（阅读器/网页端共用的扫描页识别链路） | 0 |
| `src/moxiang_web_read.py`（网页流式阅读会话） | 0 |
| `src/moxiang_lan_convert.py`（网页阅读页、原版视图、此前网页 PDF 飘位修复所在文件） | 0 |
| `src/moxiang_gateway.py` / `moxiang_gateway_binding.py`（网关/配对码） | 0 |
| `src/moxiang_abbyy.py` / `moxiang_page_dewarp.py` / `moxiang_image_view.py` / `moxiang_toc.py` | 0 |

整理只动了 29 个文件，全部是 ReaderApp/NativeApp 方法整段搬移加薄转发、以及只读文案；排版与网页端链路一字未改。

## 四、动态等价：整理前 vs 整理后，同一真实多栏扫描页

- 工具：`temp/_fmt_layout_equiv.py`；基线源码导出到 `temp/_baseline_6419bc3/src`（`git archive 6419bc3 src`）。
- 方法：`now` 侧用真实扫描页做 OCR，把 `(lines, tables)` 落成两版**共同输入**；两版分别以各自 `sys.path` 导入 `moxiang_core` / `moxiang_layout_pro`，跑 `layout_order_lines`（含 `return_elements`）、`LAY.build_page` + `page_text`、`LAY.split_columns`，结果逐字比对。
- 覆盖：5 本杂志 × 2 页 = **10 页**，每页 30~119 个 OCR 文字行，栏数 2~11（图文混排按横条切带），共约 12000 字有序输出。
- 结果：**逐字差异项 0**，`ordered` / `ordered_s` / `elements` / `build_page` / `columns` / 行数 / 文字层字数全部一致。
- 明细：`output/格式专项_20261226/多栏排版等价/`（`result_now.json`、`result_base.json`、每页 `input_*.json`）。

## 五、真机验证（GUI 可见 + 网页端同源）

- 工具：`temp/_fmt_pdf_gui_check.py`。单实例转交协议真实打开「阅读窗口」，窗口内容可见；网页端走 `POST /read_start`（带持久配对码 `k=`）与 `GET /read_status`。
- 测试期间临时把 `ocr_page_limit` 设为 2 避免整本大杂志全量识别，测完恢复。

| 样本 | 阅读窗口 | 正文 | 状态栏/错误窗口 | 网页端 |
| --- | --- | --- | --- | --- |
| 《民间故事选刊》2020年第18期.pdf | OK | 1831 字 | 正常、无错误窗口 | done，2687 字 / 151 块 / 8 图 |
| 《读者》2021年第21期.pdf | OK | 587 字 | 正常、无错误窗口 | done，1828 字 / 150 块 / 2 图 |
| 读者2022年04期.pdf | OK | 605 字 | 正常、无错误窗口 | done，2105 字 / 165 块 / 2 图 |

- 网页端首批块文字与桌面端正文首段同序（书名 → 页数/ocr → 期刊信息 → 正文），无串栏、无飘位、插图块正常。
- 明细：`output/格式专项_20261226/多栏PDF真机结果.json`。

## 六、顺带自查修复（本轮发现问题）

1. **3 个图标格式样本无字导致超时**：`.ico`（32×32 真图标）、`.cur`（光标）、`.heic`（测试空图）经 `read_image` 只识别出 0~3 字，格式专项脚本等「正文 ≥10 字」超时。经与基线同函数比对，确认是样本问题，非格式不支持、非整理破坏。
   - 修复：新增 `temp/_fmt_make_icon_samples.py`，造带中文文字的合法 `.ico`（ICO 容器）、`.cur`（手写 CUR 头 + BITMAPINFOHEADER + BGRA + AND 掩码，Pillow 识别为 CUR）、`.heic`（pillow_heif 编码），三者 OCR 均得 36 字；更新 `temp/fmt_samples.json`（原清单备份 `fmt_samples.json.bak_before_icon`）。
   - 复测 `--only=.ico,.cur,.heic --tag=round2c`：**3/3 通过**。
2. **`_fmt_pdf_gui_check.py` 首跑 403**：`/read_start` 需带持久配对码；修复 `http()` 自动附加 `k=moxiang_gateway.persistent_code()`，复测网页端 3/3 done。
3. **配置残留自查修复**：首跑异常退出时 `ocr_page_limit` 留在 2 且备份被覆盖；已用 `output/格式专项_20261226/_config_backup` 的 9 个 json 逐字恢复（当前 `ocr_page_limit=0`、`reopen_last_book=False`，与测试前逐字一致），并重启套件确认在线。

## 七、格式打开专项汇总（37 格式）

- 通过 **35/37**：`.pdf .epub .txt .html .htm .xhtml .mobi .azw .azw3 .prc .fb2 .lit .pdb .chm .doc .docx .rtf .mht .odt .djvu .png .jpg .jpeg .jpe .jfif .bmp .gif .tif .tiff .webp .avif .heif .ico .cur .heic`。
- `.wps` / `.wpt` FAIL：本机未装 WPS Office / LibreOffice，私有二进制格式无转换器，软件状态栏明确提示「这本书打开失败，请看屏幕提示」，属环境依赖，与整理无关。
- `.fb2` / `.lit` 首轮超时是自制样本正文仅 38/24 字被旧 50 字门槛挡住；脚本口径修正（10 字门槛、状态栏「打开失败」判 FAIL、`--only`/`--tag`）后复测通过。

## 八、结论

1. 从硬盘抽取的多栏非文字层 PDF，其排版逻辑（栏间隙检测、按栏阅读顺序、版面重建、网页端原版视图）**没有因本轮代码整理与函数搬移而破坏**：整理前后核心文件 0 diff，10 页真实扫描页的版面输出逐字一致，桌面端与网页端真机打开全部正常。
2. 本轮无需修复排版逻辑（未发现破坏）；顺带修好的只有测试样本口径与脚本鉴权，均为测试侧问题。
3. 未升版、未出新安装包、未发布；工作区源码保持 `97ced40` 状态。

## 九、阅读进度 / Ctrl+P 朗读光标专项（`temp/_fmt_progress_speech_check.py`）

修复后完整跑通（脚本修：启动瞬间转交被「回到上次书」覆盖 → 周期重发 handoff；中途失败会残留配置 → `try/finally` 恢复现场 + 启动稳定 2 秒）：

| 检查项 | 结果 |
| --- | --- |
| 阅读进度退出重进 | PASS：光标设到 2052（3732 字的 55%），退出后 `positions.json=2052`，重进光标 2052，差 0 |
| Ctrl+P 朗读光标跟随 | PASS：20 秒 8 次采样 2052→2084→2114，随朗读前进 |
| 朗读位置与光标一致 | PASS：朗读 off=2130 换算光标 2142，实测 2142，差 0 |
| 读一部分退出重进后位置一致 | PASS：朗读 off=2130、阅读位置 2142 均保留，再 Ctrl+P 续读光标 2142（未回开头） |

明细：`output/格式专项_20261226/进度朗读专项结果.txt`。

## 十、交付前复核

- 9 个配置 json 与测试前备份逐字一致（`ocr_page_limit=0`、`reopen_last_book=False`）。
- 套件在线：阅读窗口 + 端口 8765/8768/8771 全部就绪。
- 未升版、未出新安装包、未发布 GitHub；git 工作区除本交付文档外洁净。
