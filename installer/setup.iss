; 墨香电子书转换工坊 - Inno Setup 标准安装脚本
; 生成真正的 Windows 安装向导（许可协议 / 选择路径 / 快捷方式 / 控制面板卸载）

#define MyAppName "墨香电子书转换工坊"
#define MyAppVersion "2.0.82"
#define MyAppPublisher "站在树上的牛"
#define MyAppDir "墨香电子书转换工坊"

[Setup]
AppId={{8F3C2A1E-6D4B-4C7A-9E2F-1A5B3D8C7E60}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppDir}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=no
OutputDir=D:\墨香电子书转换工坊工作区\installer\output
OutputBaseFilename=墨香电子书转换工坊_安装包_v{#MyAppVersion}
Compression=lzma2/max
SolidCompression=no
WizardStyle=modern
LicenseFile=D:\墨香电子书转换工坊工作区\installer\许可协议.txt
UninstallDisplayIcon={app}\Python313\pythonw.exe
UninstallDisplayName={#MyAppName} {#MyAppVersion}
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0.17763
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
CloseApplications=no
ShowLanguageDialog=no
DirExistsWarning=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "其他任务:"

[Types]
Name: "full"; Description: "一键安装（全部功能）"
Name: "custom"; Description: "自定义安装（只装基础程序）"; Flags: iscustom

[Components]
Name: "core"; Description: "基础程序（必需，约 200 MB）：转换引擎、OCR 识别、阅读器"; Types: full custom; Flags: fixed
Name: "lex"; Description: "通用词库 5 MB，35 万词：成书前自动改形近错字，几乎不占内存"; Types: full
Name: "tcm"; Description: "专业词库 8 KB，620 条：中医、古籍、方剂、药名好认不误改"; Types: full
Name: "csc"; Description: "神经纠错模型 115 MB：逐段语义复核，适合老旧、模糊、排版乱的扫描件（吃 CPU，速度较慢）"; Types: full

[Files]
; 许可界面语音简介：仅在安装期间提取到临时目录，不安装到目标目录
; 关键：必须放在 [Files] 最前面并禁用压缩。SolidCompression 下 ExtractTemporaryFile
; 会解压此文件之前的全部数据，放最后会导致启动时先解压约 400MB 而卡住。
Source: "D:\墨香电子书转换工坊工作区\installer\moxiang_intro.wav"; Flags: dontcopy nocompression
Source: "D:\墨香电子书转换工坊工作区\installer\payload\Python313\*"; DestDir: "{app}\Python313"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs; Excludes: "Doc\*"
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\*"; DestDir: "{app}\src"; Excludes: "data\dict.txt, data\dict_trad.txt, nvdaControllerClient64.dll, _patch_backup_*.py"; Flags: ignoreversion recursesubdirs createallsubdirs
; nvdaControllerClient64.dll 会被运行中的程序用 LoadLibrary 加载并锁住。
; 旧脚本每次升级都覆盖它，只要用户没关软件就报「无法复制 / 拒绝访问 / 错误 5」，
; 与是否安装 NVDA 完全无关。此 DLL 是 NVDA 官方 controller client，各版本字节一致，
; 因此从通配复制中排除，只在首次安装（文件不存在）时复制一次，升级时完全不碰。
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\nvdaControllerClient64.dll"; DestDir: "{app}\src"; Flags: onlyifdoesntexist
Source: "D:\墨香电子书转换工坊工作区\installer\payload\rapidocr_v6\*"; DestDir: "{app}\rapidocr_v6"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs
; 以下三项是「自定义安装」里的可选组件，用户不勾就不装
Source: "D:\墨香电子书转换工坊工作区\installer\payload\lexicon\dict.txt"; DestDir: "{app}\lexicon"; Components: lex; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\payload\lexicon\tcm.txt"; DestDir: "{app}\lexicon"; Components: tcm; Flags: ignoreversion
; 繁体词库无条件安装：老用户升级会沿用旧组件选择，挂在可选 lex 下可能永不补齐
Source: "D:\墨香电子书转换工坊工作区\installer\payload\lexicon\dict_trad.txt"; DestDir: "{app}\lexicon"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\payload\models\zh_jiaodui\model_quantized.onnx"; DestDir: "{app}\models\zh_jiaodui"; Components: csc; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\payload\models\zh_jiaodui\vocab.txt"; DestDir: "{app}\models\zh_jiaodui"; Components: csc; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\许可协议.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书转换工坊_功能介绍与开源声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书转换工坊_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion
; 安装完成页「显示本次更新日志」复选框打开的文本，由 output/_gen_release_notes.py 按版本号生成
Source: "D:\墨香电子书转换工坊工作区\installer\更新日志_v{#MyAppVersion}.txt"; DestDir: "{app}"; Flags: ignoreversion



[Registry]
; 强制本程序的 pythonw.exe 使用高性能 GPU（独立显卡）。
; 等价于「设置 → 系统 → 显示 → 显示卡 → 高性能」，值名必须是 exe 完整路径。
; 仅对双显卡笔记本有意义；单显卡机器无影响。卸载时只删本值，不动其他程序。
Root: HKCU; Subkey: "SOFTWARE\Microsoft\DirectX\UserGpuPreferences"; ValueType: string; ValueName: "{app}\Python313\pythonw.exe"; ValueData: "GpuPreference=2;"; Flags: uninsdeletevalue

[InstallDelete]
; 升级安装时先清掉旧版 CPU 版 onnxruntime（含 dist-info），否则
; Python313 的 onlyifdoesntexist 不会覆盖，新版的 DirectML 执行器不生效。
; 这些是纯运行库文件，不含任何用户数据；全新安装时此段为空操作。
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\onnxruntime"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\onnxruntime-1.32.0.dist-info"
Type: filesandordirs; Name: "{app}\Python313\Lib\site-packages\onnxruntime-*.dist-info"

[UninstallDelete]
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"
Type: files; Name: "{group}\{#MyAppName}.lnk"
Type: dirifempty; Name: "{group}"

[Run]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\src\moxiang_gui_launcher.vbs"""; Description: "立即运行 {#MyAppName}"; Flags: postinstall skipifsilent nowait
; 完成页复选框：勾选后点「完成」即显示本版本更新日志；默认不勾选，不打扰用户
Filename: "{sys}\notepad.exe"; Parameters: """{app}\更新日志_v{#MyAppVersion}.txt"""; Description: "显示本次更新日志（v{#MyAppVersion}）"; Flags: postinstall skipifsilent nowait unchecked

[Code]
var
  ModePage: TInputOptionWizardPage;

procedure InitializeWizard;
begin
  { 安装方式：一键 = 全装；自定义 = 默认一个都不勾，只装基础程序 }
  ModePage := CreateInputOptionPage(wpLicense,
    '选择安装方式',
    '一键安装会把转换引擎、词库、神经纠错模型一次装好；' +
    '自定义安装默认不勾任何附加组件，只装基础程序，适合配置较低或只需要基本转换的电脑。',
    '选好后点「下一步」继续。后面随时可以在程序里通过「设置 → 选项」打开或关闭这些功能。',
    True, False);
  ModePage.Add('一键安装（推荐）：全部功能 —— 含 5 MB 通用词库、专业词库、115 MB 神经纠错模型');
  ModePage.Add('自定义安装：只装基础程序 —— 词库和模型由你在下一步自己勾选');
  ModePage.Values[0] := True;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  { 一键安装不需要挑组件，直接跳过组件页 }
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

procedure CreateShortcutSafe(LnkPath, Target, Params, WorkDir, IconPath: String);
var
  WshShell: Variant;
  lnk: Variant;
begin
  if FileExists(LnkPath) then Exit;
  try
    WshShell := CreateOleObject('WScript.Shell');
    lnk := WshShell.CreateShortcut(LnkPath);
    lnk.TargetPath := Target;
    lnk.Arguments := Params;
    lnk.WorkingDirectory := WorkDir;
    if IconPath <> '' then lnk.IconLocation := IconPath;
    lnk.Save;
  except
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Target, Params, WorkDir, IconPath: String;
begin
  if CurStep <> ssPostInstall then Exit;
  Target := ExpandConstant('{sys}\wscript.exe');
  Params := '"' + ExpandConstant('{app}\src\moxiang_gui_launcher.vbs') + '"';
  WorkDir := ExpandConstant('{app}\src');
  IconPath := '';
  CreateShortcutSafe(ExpandConstant('{group}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
  if WizardIsTaskSelected('desktopicon') then
    CreateShortcutSafe(ExpandConstant('{autodesktop}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
end;

const
  SND_ASYNC     = $0001;
  SND_NODEFAULT = $0002;
  SND_PURGE     = $0040;
  SND_FILENAME  = $00020000;

var
  IntroAudioPlaying: Boolean;
  IntroAudioPath: String;

function PlaySound(lpszSound: String; hmod: Integer; fdwSound: LongWord): Boolean;
  external 'PlaySoundW@winmm.dll stdcall';

procedure StopIntroAudio;
begin
  if IntroAudioPlaying then
  begin
    PlaySound('', 0, SND_PURGE);
    IntroAudioPlaying := False;
  end;
end;

procedure PlayIntroAudio;
begin
  if IntroAudioPlaying then
    Exit;
  { 静默安装（/VERYSILENT）时一律不出声 }
  if WizardSilent then
    Exit;
  ExtractTemporaryFile('moxiang_intro.wav');
  IntroAudioPath := ExpandConstant('{tmp}\moxiang_intro.wav');
  PlaySound(IntroAudioPath, 0,
            SND_ASYNC or SND_FILENAME or SND_NODEFAULT);
  IntroAudioPlaying := True;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpLicense then
    PlayIntroAudio
  else
    StopIntroAudio;
end;

procedure DeinitializeSetup;
begin
  StopIntroAudio;
end;
