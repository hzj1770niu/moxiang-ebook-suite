; 电子书阅读器 3.6.19 - 合并版 Inno Setup 安装脚本
; 阅读与批量转换合并为一个应用：单一 payload、单一托盘、单一更新入口
; 不播放任何安装引导音频；开始安装的文案为两款软件合并后的一份

#define MyAppName "电子书阅读器"
#define MyAppVersion "3.6.19"
; Windows 文件版本固定四段；与安装包版本号保持一致，不允许 0.0.0.0。
#define MyFileVersion "3.6.19.0"
; 用户 2026-12-25 要求：升级后桌面图标名改为「墨香电子书」。
; 只改桌面快捷方式名，程序名 / 开始菜单组 / 文件关联中文名保持不变。
#define MyShortcutName "墨香电子书"
#define MyAppPublisher "站在树上的牛"
#define MyAppDir "电子书阅读器"
#define MyProgID "MoxiangReader.Assoc"
; 3.6.14：注册表里的中文显示名（应用能力、文件类型、打开方式、右键动词）统一为「墨香电子书」
#define MyAppRegName "墨香电子书"

[Setup]
AppId={{C1E7A9D4-3B58-4F21-9A6E-5D80B2C7F413}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
; 2026-12-25 用户要求：安装包属性里的文件版本不能显示 0.0.0.0，
; 必须是当前安装包的版本号；关于软件里也显示同一个三位版本号。
VersionInfoVersion={#MyFileVersion}
VersionInfoProductVersion={#MyFileVersion}
VersionInfoTextVersion={#MyAppVersion}
VersionInfoProductTextVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoDescription=墨香电子书 阅读与批量转换合并版
VersionInfoCopyright=Copyright (C) 站在树上的牛
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppDir}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=no
OutputDir=D:\墨香电子书转换工坊工作区\installer\output
; 2026-12-27 用户要求：交付文件名固定「墨香电子书」，不带版本号；
; 版本号由文件属性 VersionInfo* 给出（当前 3.6.19 / 3.6.19.0）。
OutputBaseFilename=墨香电子书
Compression=lzma2/max
SolidCompression=no
WizardStyle=modern
LicenseFile=D:\墨香电子书转换工坊工作区\installer\电子书阅读器_许可协议.txt
UninstallDisplayIcon={app}\src\ebook_reader.ico
UninstallDisplayName={#MyAppName} {#MyAppVersion}（阅读 + 转换合并版）
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0.17763
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
CloseApplications=no
ShowLanguageDialog=no
DirExistsWarning=no

[Messages]
; 「开始安装」页文案：两款软件合并成一份，不再分别介绍阅读器与转换工坊
ReadyLabel1=已准备好安装电子书阅读器
ReadyLabel2a=阅读与批量转换已合并为一个应用：一个图标启动、一个任务栏与通知区域图标、一个安装包、一个更新入口。点「安装」即刻开始。
ReadyLabel2b=安装时会自动卸载并清理原来的「墨香电子书转换工坊」与「电子书阅读器」，你的书库、设置与局域网配对码保持不变。
ButtonInstall=开始安装(&I)

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "其他任务:"
Name: "fileassoc"; Description: "注册文件关联：右键「通过墨香电子书打开 / 转换」"; GroupDescription: "文件关联:"
Name: "defaultassoc"; Description: "设为所有支持格式的默认打开程序（可随时在设置中改回）"; GroupDescription: "文件关联:"; Flags: unchecked

[Types]
Name: "full"; Description: "一键安装（全部功能）"
Name: "custom"; Description: "自定义安装（只装基础程序；以后运行本安装包选一键安装即可补齐）"; Flags: iscustom

[Components]
Name: "core"; Description: "基础程序（必需，约 200 MB）：阅读器、转换界面、OCR 识别、格式解析"; Types: full custom; Flags: fixed
Name: "lex"; Description: "通用词库 5 MB，35 万词：朗读前自动改形近错字（灸→炙、己→已），几乎不占内存"; Types: full
Name: "tcm"; Description: "专业词库 8 KB，620 条：中医、古籍、方剂、药名好认不误改"; Types: full
Name: "csc"; Description: "神经纠错模型 115 MB：朗读前语义复核，适合老旧、模糊、扫描件的书（吃 CPU）"; Types: full

[Files]
Source: "D:\墨香电子书转换工坊工作区\installer\payload\Python313\*"; DestDir: "{app}\Python313"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs; Excludes: "Doc\*, Lib\test\*, 中文测试.exe, *\__pycache__\*, *.pyc, *\idle_test\*"
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\*"; DestDir: "{app}\src"; Excludes: "data\dict.txt, data\dict_trad.txt, nvdaControllerClient64.dll, _patch_backup_*.py, *.bak*, __pycache__\*, a11y_probe_native.py, make_icon.py, calibre\calibre-debug.exe, calibre\app\resources\qtwebengine_devtools_resources.pak, calibre\app\resources\builtin_recipes.zip"; Flags: ignoreversion recursesubdirs createallsubdirs
; nvdaControllerClient64.dll 会被运行中的程序用 LoadLibrary 加载并锁住。
; 旧脚本每次升级都覆盖它，只要用户没关软件就报「无法复制 / 拒绝访问 / 错误 5」，
; 与是否安装 NVDA 完全无关。此 DLL 是 NVDA 官方 controller client，各版本字节一致，
; 因此从通配复制中排除，只在首次安装（文件不存在）时复制一次，升级时完全不碰。
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\nvdaControllerClient64.dll"; DestDir: "{app}\src"; Flags: onlyifdoesntexist
Source: "D:\墨香电子书转换工坊工作区\installer\payload\rapidocr_v6\*"; DestDir: "{app}\rapidocr_v6"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs
; 以下三项是可选的词库与模型：不勾就不装，朗读时自动只用基础规则。
Source: "D:\墨香电子书转换工坊工作区\installer\payload\lexicon\dict.txt"; DestDir: "{app}\lexicon"; Components: lex; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\payload\lexicon\tcm.txt"; DestDir: "{app}\lexicon"; Components: tcm; Flags: ignoreversion
; 繁体词库无条件安装：老用户升级会沿用旧组件选择，挂在可选 lex 下可能永不补齐
Source: "D:\墨香电子书转换工坊工作区\installer\payload\lexicon\dict_trad.txt"; DestDir: "{app}\lexicon"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\payload\models\zh_jiaodui\model_quantized.onnx"; DestDir: "{app}\models\zh_jiaodui"; Components: csc; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\payload\models\zh_jiaodui\vocab.txt"; DestDir: "{app}\models\zh_jiaodui"; Components: csc; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_许可协议.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书_功能介绍与开源声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_功能介绍与开源声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion
; 工坊帮助文档也随包安装，保证与仓库/安装包目录里的副本逐字一致
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书转换工坊_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion
; 安装完成页「显示本次更新日志」复选框打开的文本，由 output/_gen_release_notes.py 按版本号生成
Source: "D:\墨香电子书转换工坊工作区\installer\更新日志_v{#MyAppVersion}.txt"; DestDir: "{app}"; Flags: ignoreversion



[Registry]
; 强制本程序的 pythonw.exe 使用高性能 GPU（独立显卡）。
; 等价于「设置 → 系统 → 显示 → 显示卡 → 高性能」，值名必须是 exe 完整路径。
; 仅对双显卡笔记本有意义；单显卡机器无影响。卸载时只删本值，不动其他程序。
Root: HKCU; Subkey: "SOFTWARE\Microsoft\DirectX\UserGpuPreferences"; ValueType: string; ValueName: "{app}\Python313\pythonw.exe"; ValueData: "GpuPreference=2;"; Flags: uninsdeletevalue

; 3.5 中文「打开方式」/ 默认应用登记：设置→默认应用与打开方式列表按这里的 ApplicationName 显示中文名
Root: HKCU; Subkey: "Software\{#MyAppRegName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#MyAppRegName}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "阅读与批量转换合并版：打开电子书与图片、扫描识别、格式转换"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".*"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".epub"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".mobi"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".azw"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".azw3"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".prc"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".fb2"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".djvu"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".chm"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".pdf"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".txt"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".rtf"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".html"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".htm"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".xhtml"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".mht"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".odt"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".doc"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".docx"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".png"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpg"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpeg"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpe"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jfif"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".bmp"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".gif"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tif"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tiff"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".webp"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ico"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".cur"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".avif"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".heic"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\{#MyAppRegName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".heif"; ValueData: "{#MyProgID}"
Root: HKCU; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "{#MyAppRegName}"; ValueData: "Software\{#MyAppRegName}\Capabilities"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "SOFTWARE\Microsoft\DirectX\UserGpuPreferences"; ValueType: string; ValueName: "{app}\Python313\电子书阅读器.exe"; ValueData: "GpuPreference=2;"; Flags: uninsdeletevalue

[InstallDelete]
; 升级安装时先清掉旧版 CPU 版 onnxruntime（含 dist-info），否则
; Python313 的 onlyifdoesntexist 不会覆盖，新版的 DirectML 执行器不生效。
; 这些是纯运行库文件，不含任何用户数据；全新安装时此段为空操作。
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\onnxruntime"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\onnxruntime-1.32.0.dist-info"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\onnxruntime-*.dist-info"
; 3.6.4 起安装包不再打入测试/调试产物。旧版用户覆盖安装时
; Python313 的 onlyifdoesntexist 不会移除已有文件，故在此显式清掉残留；
; 这些全是标准库测试、调试入口、字节码缓存与源码备份，不含任何用户数据。
Type: filesandordirs; Name: "{app}\Python313\Lib\test"
Type: files; Name: "{app}\Python313\中文测试.exe"
Type: files; Name: "{app}\Python313\DLLs\_test*.pyd"
Type: filesandordirs; Name: "{app}\src\__pycache__"
Type: files; Name: "{app}\src\*.bak*"
Type: files; Name: "{app}\src\a11y_probe_native.py"
Type: files; Name: "{app}\src\make_icon.py"
Type: files; Name: "{app}\src\calibre\calibre-debug.exe"
Type: files; Name: "{app}\src\calibre\app\bin\_test*.pyd"
Type: files; Name: "{app}\src\calibre\app\bin\*_test_*.dll"
Type: files; Name: "{app}\src\calibre\app\bin\pyqt6.QtTest.pyd"
Type: files; Name: "{app}\src\calibre\app\bin\_remote_debugging.pyd"
Type: files; Name: "{app}\src\calibre\app\plugins\platforms\qoffscreen.dll"
Type: files; Name: "{app}\src\calibre\app\resources\qtwebengine_devtools_resources.pak"
Type: files; Name: "{app}\src\calibre\app\resources\builtin_recipes.zip"

; 3.6.5 打包产物护栏（缓存/测试目录一律不进包、覆盖安装清残留）
; 这些路径来自打包前护栏清单，全部为字节码缓存或第三方自带测试，
; 不含用户数据；新装时不复存在，覆盖安装时用于清掉 3.6.4 及更早版本残留。
Type: filesandordirs; Name: "{app}\Python313\Lib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\idlelib\idle_test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\adodbapi\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\comtypes\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\dml\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\drawing\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\enum\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\image\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\opc\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\opc\parts\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\oxml\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\oxml\text\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\parts\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\styles\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\docx\text\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\isapi\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\approximation\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\assortativity\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\bipartite\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\centrality\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\coloring\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\community\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\components\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\connectivity\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\flow\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\isomorphism\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\link_analysis\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\minors\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\operators\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\shortest_paths\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\traversal\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\algorithms\tree\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\classes\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\drawing\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\generators\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\linalg\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\readwrite\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\readwrite\json_graph\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\networkx\utils\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\f2py\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\fft\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\lib\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\linalg\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\ma\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\matrixlib\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\matrixlib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\polynomial\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\polynomial\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\random\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\random\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\random\_examples\cffi\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\random\_examples\numba\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\rec\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\strings\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\testing\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\testing\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\testing\_private\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\typing\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\typing\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\_core\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\_core\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\_pyinstaller\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\_pyinstaller\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\_typing\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\numpy\_utils\__pycache__"
Type: files; Name: "{app}\Python313\Lib\site-packages\onnxruntime\tools\onnxruntime_test.py"
Type: files; Name: "{app}\Python313\Lib\site-packages\onnxruntime\transformers\bert_perf_test.py"
Type: files; Name: "{app}\Python313\Lib\site-packages\onnxruntime\transformers\bert_test_data.py"
Type: files; Name: "{app}\Python313\Lib\site-packages\onnxruntime\transformers\models\longformer\generate_test_data.py"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\packaging\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\packaging\licenses\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\PIL\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\cli\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\commands\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\distributions\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\index\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\locations\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\metadata\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\metadata\importlib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\models\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\network\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\operations\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\operations\build\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\operations\install\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\req\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\resolution\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\resolution\legacy\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\resolution\resolvelib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\utils\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_internal\vcs\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\cachecontrol\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\cachecontrol\caches\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\certifi\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\distlib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\distro\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\idna\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\msgpack\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\packaging\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pkg_resources\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\platformdirs\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pygments\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pygments\filters\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pygments\formatters\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pygments\lexers\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pygments\styles\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pyproject_hooks\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\pyproject_hooks\_in_process\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\requests\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\resolvelib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\resolvelib\compat\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\rich\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\tomli\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\truststore\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\urllib3\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\urllib3\contrib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\urllib3\contrib\_securetransport\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\urllib3\packages\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\urllib3\packages\backports\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pip\_vendor\urllib3\util\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\psutil\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pyclipper\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf\layout\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf\layout\onnx\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf\layout\presidio\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf4llm\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf4llm\helpers\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf4llm\helpers\chunking\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf4llm\helpers\table_html\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf4llm\llama\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pymupdf4llm\ocr\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\debugger\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\Demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\Demos\app\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\Demos\ocx\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\dialogs\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\docking\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\framework\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\framework\editor\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\framework\editor\color\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\idle\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\mfc\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\scintilla\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pythonwin\pywin\tools\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pyttsx3\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\pyttsx3\drivers\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\rapidocr_onnxruntime\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\rapidocr_onnxruntime\ch_ppocr_v2_cls\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\rapidocr_onnxruntime\ch_ppocr_v3_det\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\rapidocr_onnxruntime\ch_ppocr_v3_rec\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\graphics\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\graphics\barcode\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\graphics\charts\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\graphics\samples\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\graphics\widgets\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\lib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\pdfbase\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\pdfgen\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\reportlab\platypus\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\shapely\tests"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\shapely\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\shapely\algorithms\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\shapely\geometry\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\shapely\vectorized\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\soupsieve\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\tabulate\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\c_extension\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\dde\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\pipes\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\security\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\security\sspi\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\service\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\Demos\win32wnet\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\lib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\scripts\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32\scripts\VersionStamp\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\client\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\makegw\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\server\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32com\servers\__pycache__"
Type: files; Name: "{app}\Python313\Lib\site-packages\win32com\servers\test_pycomtest.py"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\adsi\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\adsi\demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\authorization\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\authorization\demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\axcontrol\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\axdebug\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\axscript\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\axscript\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\axscript\client\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\axscript\server\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\bits\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\bits\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\directsound\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\directsound\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\ifilter\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\ifilter\demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\internet\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\mapi\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\mapi\demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\propsys\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\propsys\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\shell\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\shell\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\shell\demos\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\shell\demos\servers\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\taskscheduler\test"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\win32comext\taskscheduler\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\runtime\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\system\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\windows\foundation\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\windows\foundation\collections\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\windows\media\core\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\windows\media\playback\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\windows\media\speechsynthesis\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\winrt\windows\storage\streams\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\yaml\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\_yaml\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\sqlite3\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\sysconfig\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\tkinter\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\tomllib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\turtledemo\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\unittest\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\urllib\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\venv\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\wsgiref\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\xml\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\xml\dom\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\xml\etree\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\xml\parsers\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\xml\sax\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\xmlrpc\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\zipfile\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\zipfile\_path\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\zoneinfo\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\_pyrepl\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\__phello__\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Lib\__phello__\ham\__pycache__"
Type: filesandordirs; Name: "{app}\Python313\Scripts\__pycache__"
Type: filesandordirs; Name: "{app}\src\calibre\app\resources\__pycache__"

[UninstallDelete]
Type: files; Name: "{autodesktop}\{#MyShortcutName}.lnk"
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"
Type: files; Name: "{group}\{#MyAppName}.lnk"
; 历史版本曾使用「墨香电子书阅读器」作为快捷方式名，一并清理避免残留双图标
Type: files; Name: "{autodesktop}\墨香电子书阅读器.lnk"
Type: files; Name: "{group}\墨香电子书阅读器.lnk"
Type: dirifempty; Name: "{group}"

[Run]
; 通过启动器运行：它先检查系统版本（低于 Windows 10 1809 给出中文提示并退出），
; 再拉起 pythonw；直接指向 pythonw 在老系统上只会弹系统的 DLL 缺失错误。
Filename: "{app}\Python313\电子书阅读器.exe"; Parameters: """{app}\src\moxiang_boot.py"""; Description: "立即运行 {#MyAppName} {#MyAppVersion}（阅读 + 转换）"; Flags: postinstall skipifsilent nowait
; 完成页复选框：勾选后点「完成」即显示本版本更新日志；默认不勾选，不打扰用户
Filename: "{sys}\notepad.exe"; Parameters: """{app}\更新日志_v{#MyAppVersion}.txt"""; Description: "显示本次更新日志（v{#MyAppVersion}）"; Flags: postinstall skipifsilent nowait unchecked

[Code]
procedure CurStepChangedMerge(CurStep: TSetupStep); forward;
procedure CleanLegacyAssoc; forward;
procedure RegisterAssocs; forward;
procedure UnregisterAssocs; forward;

procedure CreateShortcutSafe(LnkPath, Target, Params, WorkDir, IconPath: String);
var
  WshShell: Variant;
  lnk: Variant;
begin
  { 旧快捷方式要覆盖：启动器改为 电子书阅读器.exe 后，升级安装时若保留旧 lnk，
    点图标仍会走旧启动器 }
  if FileExists(LnkPath) then DeleteFile(LnkPath);
  ForceDirectories(ExtractFileDir(LnkPath));
  try
    WshShell := CreateOleObject('WScript.Shell');
    lnk := WshShell.CreateShortcut(LnkPath);
    lnk.TargetPath := Target;
    lnk.Arguments := Params;
    lnk.WorkingDirectory := WorkDir;
    if IconPath <> '' then lnk.IconLocation := IconPath;
    lnk.Save;
  except
    Log('CreateShortcutSafe failed: ' + LnkPath);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Target, Params, WorkDir, IconPath: String;
begin
  CurStepChangedMerge(CurStep);
  if CurStep <> ssPostInstall then Exit;
  Target := ExpandConstant('{app}\Python313\电子书阅读器.exe');
  Params := '"' + ExpandConstant('{app}\src\moxiang_boot.py') + '"';
  WorkDir := ExpandConstant('{app}\src');
  IconPath := ExpandConstant('{app}\src\ebook_reader.ico');
  CreateShortcutSafe(ExpandConstant('{group}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
  if WizardIsTaskSelected('desktopicon') then
    CreateShortcutSafe(ExpandConstant('{autodesktop}\{#MyShortcutName}.lnk'), Target, Params, WorkDir, IconPath);
  { 桌面图标统一为「墨香电子书」：清掉旧名与历史遗留名，避免留下双图标 }
  DeleteFile(ExpandConstant('{autodesktop}\{#MyAppName}.lnk'));
  DeleteFile(ExpandConstant('{autodesktop}\墨香电子书阅读器.lnk'));
  DeleteFile(ExpandConstant('{group}\墨香电子书阅读器.lnk'));
  { 资源管理器文件关联：右键打开 / 转换，全部支持格式 }
  if WizardIsTaskSelected('fileassoc') then
    RegisterAssocs;
end;

{ ==================== 资源管理器文件关联 ====================
  全部写在 HKCU\Software\Classes，无需管理员权限；卸载时删除我们建的
  右键动词，默认关联则恢复安装前的原值，不留下垃圾。 }
const
  AssocProgID = 'MoxiangReader.Assoc';
  AssocRoot = 'Software\Classes\SystemFileAssociations\';

var
  AssocVerbs: array[0..1] of String;
  AssocLabels: array[0..1] of String;
  AssocExts: array[0..21] of String;
  AssocInited: Boolean;

procedure InitAssocTables;
begin
  if AssocInited then Exit;
  AssocVerbs[0] := 'MoxiangReader.Open';
  AssocVerbs[1] := 'MoxiangReader.Convert';
  AssocLabels[0] := '通过墨香电子书打开';
  AssocLabels[1] := '通过墨香电子书转换';
  AssocExts[0] := '.pdf';   AssocExts[1] := '.epub';  AssocExts[2] := '.txt';
  AssocExts[3] := '.html';  AssocExts[4] := '.htm';   AssocExts[5] := '.xhtml';
  AssocExts[6] := '.mobi';  AssocExts[7] := '.azw';   AssocExts[8] := '.azw3';
  AssocExts[9] := '.prc';   AssocExts[10] := '.fb2';  AssocExts[11] := '.lit';
  AssocExts[12] := '.pdb';  AssocExts[13] := '.chm';  AssocExts[14] := '.doc';
  AssocExts[15] := '.docx'; AssocExts[16] := '.rtf';  AssocExts[17] := '.mht';
  AssocExts[18] := '.odt';  AssocExts[19] := '.djvu';
  { WPS 文字文档：阅读器能打开（Word 内核直接转、私有内核借本机 WPS 转） }
  AssocExts[20] := '.wps';  AssocExts[21] := '.wpt';
  AssocInited := True;
end;

procedure SHChangeNotify(wEventId: Integer; uFlags: Cardinal; dwItem1, dwItem2: LongWord);
  external 'SHChangeNotify@shell32.dll stdcall';

function ReaderCommand: String;
begin
  { 一律经启动器：它在老系统上给出中文「最低要求 Windows 10 1809」提示后退出，
    不会出现系统级的 DLL 缺失错误。 }
  Result := '"' + ExpandConstant('{app}\Python313\电子书阅读器.exe') + '" "' +
            ExpandConstant('{app}\src\moxiang_boot.py') + '" "%1"';
end;

function ConverterCommand: String;
begin
  { 单本书的「转换」用「导出为」完成（选格式 → 保存）；批量转换在
    Alt → 转换(&C) 的转换界面里。--export 让主界面打开书后直接弹「导出为」。 }
  Result := '"' + ExpandConstant('{app}\Python313\电子书阅读器.exe') + '" "' +
            ExpandConstant('{app}\src\moxiang_boot.py') + '" --export "%1"';
end;

procedure RefreshAssocs;
begin
  SHChangeNotify($08000000, 0, 0, 0);  { SHCNE_ASSOCCHANGED }
end;

procedure RegisterAssocs;
var
  I, J: Integer;
  Base, Old: String;
begin
  InitAssocTables;
  Base := 'Software\Classes\' + AssocProgID;
  RegWriteStringValue(HKCU, Base, '', '墨香电子书文档');
  RegWriteStringValue(HKCU, Base + '\DefaultIcon', '',
    ExpandConstant('{app}\src\ebook_reader.ico') + ',0');
  RegWriteStringValue(HKCU, Base + '\shell\open', '', '通过墨香电子书打开');
  RegWriteStringValue(HKCU, Base + '\shell\open\command', '', ReaderCommand);
  RegWriteStringValue(HKCU, Base + '\shell\convert', '', '通过墨香电子书转换');
  RegWriteStringValue(HKCU, Base + '\shell\convert\command', '', ConverterCommand);
  { 打开方式列表里的中文应用名：升级安装也重写一遍，保证旧版留下的
    「电子书阅读器」不再显示 }
  RegWriteStringValue(HKCU, 'Software\Classes\Applications\' + '电子书阅读器.exe',
    'FriendlyAppName', '墨香电子书');
  RegWriteStringValue(HKCU, 'Software\Classes\Applications\' + '电子书阅读器.exe',
    'ApplicationName', '墨香电子书');
  RegWriteStringValue(HKCU, 'Software\Classes\Applications\' + '电子书阅读器.exe' +
    '\shell\open\command', '', ReaderCommand);

  for I := 0 to High(AssocExts) do
  begin
    for J := 0 to High(AssocVerbs) do
    begin
      { 动词必须写在 SystemFileAssociations\.扩展名\shell 下。
        Windows 11 24H2 起，资源管理器不再读取「Software\Classes\.扩展名\shell」
        里第三方注册的动词（实测写了也不显示，连经典菜单都不出现），
        只认 SystemFileAssociations 与 *；WinRAR、7-Zip 能显示也是因为写在
        这两处。SystemFileAssociations 从 Vista 起就支持，Win10 同样有效。 }
      RegWriteStringValue(HKCU, AssocRoot + AssocExts[I] + '\shell\' + AssocVerbs[J],
        '', AssocLabels[J]);
      if J = 0 then
        RegWriteStringValue(HKCU, AssocRoot + AssocExts[I] + '\shell\' + AssocVerbs[J] + '\command',
          '', ReaderCommand)
      else
        RegWriteStringValue(HKCU, AssocRoot + AssocExts[I] + '\shell\' + AssocVerbs[J] + '\command',
          '', ConverterCommand);
      { 旧版本把动词写在 .扩展名\shell 下，新版资源管理器已忽略；
        升级时清掉，避免在仍认旧位置的系统上出现两份。 }
      RegDeleteKeyIncludingSubkeys(HKCU,
        'Software\Classes\' + AssocExts[I] + '\shell\' + AssocVerbs[J]);
    end;
    { 默认打开程序：先备份原值，卸载时还原 }
    if WizardIsTaskSelected('defaultassoc') then
    begin
      Old := '';
      if RegQueryStringValue(HKCU, 'Software\Classes\' + AssocExts[I], '', Old) then
        RegWriteStringValue(HKCU, Base + '\Backup', Copy(AssocExts[I], 2, 999), Old)
      else
        RegWriteStringValue(HKCU, Base + '\Backup', Copy(AssocExts[I], 2, 999), '(none)');
      RegWriteStringValue(HKCU, 'Software\Classes\' + AssocExts[I], '', AssocProgID);
    end;
  end;
  RefreshAssocs;
end;

procedure UnregisterAssocs;
var
  I, J: Integer;
  Base, Old, Ext: String;
begin
  InitAssocTables;
  Base := 'Software\Classes\' + AssocProgID;
  for I := 0 to High(AssocExts) do
  begin
    Ext := AssocExts[I];
    for J := 0 to High(AssocVerbs) do
    begin
      RegDeleteKeyIncludingSubkeys(HKCU, AssocRoot + Ext + '\shell\' + AssocVerbs[J]);
      { 旧版本注册位置，一并清理 }
      RegDeleteKeyIncludingSubkeys(HKCU,
        'Software\Classes\' + Ext + '\shell\' + AssocVerbs[J]);
    end;
    Old := '';
    if RegQueryStringValue(HKCU, Base + '\Backup', Copy(Ext, 2, 999), Old) then
    begin
      if Old = '(none)' then
        RegDeleteValue(HKCU, 'Software\Classes\' + Ext, '')
      else
        RegWriteStringValue(HKCU, 'Software\Classes\' + Ext, '', Old);
    end
    else if RegQueryStringValue(HKCU, 'Software\Classes\' + Ext, '', Old) and
            (Old = AssocProgID) then
      RegDeleteValue(HKCU, 'Software\Classes\' + Ext, '');
  end;
  RegDeleteKeyIncludingSubkeys(HKCU, Base);
  RefreshAssocs;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    UnregisterAssocs;
end;

{ ==================== 3.5 合并版安装流程 ====================
  1) 安装前卸载原来的两款软件并清理快捷方式（合并后只留一个应用）；
  2) 安装后把局域网固定连接码复制到本应用数据目录备份，手机书签继续有效；
  3) 「选择安装方式」页的文案把原来两款软件的介绍合并为一份。 }
var
  ModePage: TInputOptionWizardPage;

procedure UninstallOldApps; forward;

procedure InitializeWizard;
begin
  ModePage := CreateInputOptionPage(wpLicense,
    '选择安装方式',
    '电子书阅读器 3.5 已把阅读与批量转换合并为一个应用：一键安装会把阅读、转换引擎、OCR 识别、通用词库、专业词库与神经纠错模型一次装好；' +
    '自定义安装默认不勾任何附加组件，只装基础程序，适合配置较低或只需要阅读与基本转换的电脑。',
    '选好后点「下一步」继续。以后阅读与转换只保留一个更新入口，共用资源只打包一份。',
    True, False);
  ModePage.Add('一键安装（推荐）：全部功能 —— 含 5 MB 通用词库、专业词库、115 MB 神经纠错模型');
  ModePage.Add('自定义安装：只装基础程序 —— 词库和模型由你在下一步自己勾选');
  ModePage.Values[0] := True;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = wpSelectComponents) and ModePage.Values[0];
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = ModePage.ID then
  begin
    if ModePage.Values[0] then
      WizardSelectComponents('*')
    else
      WizardSelectComponents('');
  end;
end;

procedure UninstallOldApps;
var
  Old: array[0..1] of String;
  I, RC: Integer;
begin
  Old[0] := ExpandConstant('{localappdata}\墨香电子书转换工坊\unins000.exe');
  Old[1] := ExpandConstant('{localappdata}\电子书阅读器\unins000.exe');
  for I := 0 to 1 do
  begin
    if FileExists(Old[I]) then
      Exec(Old[I], '/VERYSILENT /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, RC);
  end;
  { 旧安装目录残留（用户数据都在 %APPDATA%，安装目录里没有个人资料） }
  DelTree(ExpandConstant('{localappdata}\墨香电子书转换工坊'), True, True, True);
  { 旧阅读器目录若仍是「只有旧入口」的残留，删掉让新安装从零开始 }
  if FileExists(ExpandConstant('{localappdata}\电子书阅读器\src\moxiang_reader.py')) and
     (not FileExists(ExpandConstant('{localappdata}\电子书阅读器\src\moxiang_app.py'))) then
    DelTree(ExpandConstant('{localappdata}\电子书阅读器'), True, True, True);
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  UninstallOldApps;
end;

procedure CleanupLegacyShortcuts;
begin
  { group 常量在 InitializeSetup 阶段尚未初始化，只能在安装完成后清理 }
  DeleteFile(ExpandConstant('{group}\墨香电子书转换工坊.lnk'));
  DeleteFile(ExpandConstant('{autodesktop}\墨香电子书转换工坊.lnk'));
  DeleteFile(ExpandConstant('{autodesktop}\{#MyAppName}.lnk'));
  DeleteFile(ExpandConstant('{autodesktop}\墨香电子书阅读器.lnk'));
  DeleteFile(ExpandConstant('{group}\墨香电子书阅读器.lnk'));
  RemoveDir(ExpandConstant('{group}\墨香电子书转换工坊'));
  RemoveDir(ExpandConstant('{group}\墨香电子书阅读器'));
end;

procedure CopyPairCode;
var
  Src, Dst: String;
begin
  { 固定连接码本来就在 %APPDATA%\墨香\pair_code.json，与应用目录无关；
    这里再复制一份到本应用数据目录，保证合并升级后配对码原样可用。 }
  Src := ExpandConstant('{userappdata}\墨香\pair_code.json');
  Dst := ExpandConstant('{userappdata}\电子书阅读器\pair_code.json');
  if FileExists(Src) then
  begin
    ForceDirectories(ExtractFileDir(Dst));
    if not FileExists(Dst) then
      FileCopy(Src, Dst, False);
  end
  else if FileExists(Dst) then
  begin
    ForceDirectories(ExtractFileDir(Src));
    FileCopy(Dst, Src, False);
  end;
end;

procedure CurStepChangedMerge(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    CleanupLegacyShortcuts;
    CopyPairCode;
    CleanLegacyAssoc;
  end;
end;

{ ==================== 3.5 清理旧版英文/失效关联项 ====================
  旧版在「打开方式」里留下过 pythonw.exe（英文解释器名）和旧 ProgID
  EbookReader.Document（指向旧脚本或开发目录的图标）。安装时统一清掉，
  只保留中文应用名。 }
procedure CleanLegacyAssoc;
var
  I, J, K: Integer;
  Ext, Sub, Mru, NewMru, Val, Dat: String;
  Roots: array[0..1] of String;
begin
  InitAssocTables;
  Roots[0] := 'Software\Classes\';
  Roots[1] := 'Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\';
  for I := 0 to High(AssocExts) do
  begin
    Ext := AssocExts[I];
    for J := 0 to 1 do
    begin
      Sub := Roots[J] + Ext + '\OpenWithList';
      RegDeleteValue(HKCU, Sub, 'pythonw.exe');
      RegDeleteValue(HKCU, Sub, 'python.exe');
      RegDeleteValue(HKCU, Sub, 'wscript.exe');
      RegDeleteValue(HKCU, Sub, 'pythonw');
      RegDeleteValue(HKCU, Sub, 'python');
      if RegQueryStringValue(HKCU, Sub, 'MRUList', Mru) then
      begin
        NewMru := '';
        for K := 1 to Length(Mru) do
        begin
          Val := Copy(Mru, K, 1);
          if RegQueryStringValue(HKCU, Sub, Val, Dat) then
          begin
            if (CompareText(Dat, 'pythonw.exe') = 0) or (CompareText(Dat, 'python.exe') = 0) or
               (CompareText(Dat, 'wscript.exe') = 0) or (CompareText(Dat, 'pythonw') = 0) or
               (CompareText(Dat, 'python') = 0) then
              RegDeleteValue(HKCU, Sub, Val)
            else
              NewMru := NewMru + Val;
          end;
        end;
        if NewMru <> Mru then
        begin
          if NewMru <> '' then
            RegWriteStringValue(HKCU, Sub, 'MRUList', NewMru)
          else
            RegDeleteValue(HKCU, Sub, 'MRUList');
        end;
      end;
      RegDeleteValue(HKCU, Roots[J] + Ext + '\OpenWithProgids', 'EbookReader.Document');
    end;
    { 默认打开方式（Win11 24H2 UserChoiceLatest 为嵌套子键 ProgId；旧版 UserChoice
      为值 ProgId）指向已删除的旧 ProgID 时清掉，避免资源管理器显示失效旧项 }
    for J := 0 to 1 do
    begin
      if J = 0 then
        Sub := Roots[1] + Ext + '\UserChoiceLatest'
      else
        Sub := Roots[1] + Ext + '\UserChoice';
      Dat := '';
      if not RegQueryStringValue(HKCU, Sub, 'ProgId', Dat) then
        RegQueryStringValue(HKCU, Sub + '\ProgId', 'ProgId', Dat);
      if (Dat <> '') and ((CompareText(Dat, 'EbookReader.Document') = 0) or
         (Pos('EbookReader', Dat) = 1)) then
        RegDeleteKeyIncludingSubkeys(HKCU, Sub);
    end;
  end;
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\EbookReader.Document');
  { 3.6.14：中文名统一为「墨香电子书」，清掉旧版「电子书阅读器」的能力登记 }
  RegDeleteValue(HKCU, 'Software\RegisteredApplications', '电子书阅读器');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\电子书阅读器');
end;
