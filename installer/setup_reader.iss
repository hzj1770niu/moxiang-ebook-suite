; 电子书阅读器 - Inno Setup 安装脚本
; 独立阅读工具：在电脑上直接阅读已有电子书，不转换、不改动原文件
; 许可协议界面播放一次用户录制的产品简介音频（仅临时解压，不安装到目标目录）

#define MyAppName "电子书阅读器"
#define MyAppVersion "1.4.59"
#define MyAppPublisher "站在树上的牛"
#define MyAppDir "电子书阅读器"

[Setup]
AppId={{12BB25F3-96C9-4B32-BE88-6CF027F27808}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppDir}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=no
OutputDir=D:\墨香电子书转换工坊工作区\installer\output
OutputBaseFilename=电子书阅读器_安装包_v{#MyAppVersion}
Compression=lzma2/max
SolidCompression=no
WizardStyle=modern
LicenseFile=D:\墨香电子书转换工坊工作区\installer\电子书阅读器_许可协议.txt
UninstallDisplayIcon={app}\src\ebook_reader.ico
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
Name: "fileassoc"; Description: "注册文件关联：右键「通过电子书阅读器打开 / 转换」"; GroupDescription: "文件关联:"
Name: "defaultassoc"; Description: "设为所有支持格式的默认打开程序（可随时在设置中改回）"; GroupDescription: "文件关联:"; Flags: unchecked

[Types]
Name: "full"; Description: "一键安装（全部功能）"
Name: "custom"; Description: "自定义安装（只装基础程序；以后运行安装包选一键安装即可补齐）"; Flags: iscustom

[Components]
Name: "core"; Description: "基础程序（必需，约 200 MB）：阅读器、OCR 识别、格式解析"; Types: full custom; Flags: fixed
Name: "lex"; Description: "通用词库 5 MB，35 万词：朗读前自动改形近错字（灸→炙、己→已），几乎不占内存"; Types: full
Name: "tcm"; Description: "专业词库 8 KB，620 条：中医、古籍、方剂、药名好认不误改"; Types: full
Name: "csc"; Description: "神经纠错模型 115 MB：朗读前语义复核，适合老旧、模糊、扫描件的书（吃 CPU）"; Types: full

[Files]
; 许可界面语音简介：必须放在 [Files] 最前面并禁用压缩，保证许可页立即发声
Source: "D:\墨香电子书转换工坊工作区\installer\reader_intro.wav"; Flags: dontcopy nocompression
Source: "D:\墨香电子书转换工坊工作区\installer\payload\Python313\*"; DestDir: "{app}\Python313"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs; Excludes: "Doc\*"
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\*"; DestDir: "{app}\src"; Excludes: "data\dict.txt, data\dict_trad.txt, nvdaControllerClient64.dll, _patch_backup_*.py"; Flags: ignoreversion recursesubdirs createallsubdirs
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
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_功能介绍与开源声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_软件简介_录音稿.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion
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
; 历史版本曾使用「墨香电子书阅读器」作为快捷方式名，一并清理避免残留双图标
Type: files; Name: "{autodesktop}\墨香电子书阅读器.lnk"
Type: files; Name: "{group}\墨香电子书阅读器.lnk"
Type: dirifempty; Name: "{group}"

[Run]
; 通过启动器运行：它先检查系统版本（低于 Windows 10 1809 给出中文提示并退出），
; 再拉起 pythonw；直接指向 pythonw 在老系统上只会弹系统的 DLL 缺失错误。
Filename: "{sys}\wscript.exe"; Parameters: """{app}\src\moxiang_launcher.vbs"""; Description: "立即运行 {#MyAppName}"; Flags: postinstall skipifsilent nowait
; 完成页复选框：勾选后点「完成」即显示本版本更新日志；默认不勾选，不打扰用户
Filename: "{sys}\notepad.exe"; Parameters: """{app}\更新日志_v{#MyAppVersion}.txt"""; Description: "显示本次更新日志（v{#MyAppVersion}）"; Flags: postinstall skipifsilent nowait unchecked

[Code]
procedure RegisterAssocs; forward;
procedure UnregisterAssocs; forward;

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
  Params := '"' + ExpandConstant('{app}\src\moxiang_launcher.vbs') + '"';
  WorkDir := ExpandConstant('{app}\src');
  IconPath := ExpandConstant('{app}\src\ebook_reader.ico');
  CreateShortcutSafe(ExpandConstant('{group}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
  if WizardIsTaskSelected('desktopicon') then
    CreateShortcutSafe(ExpandConstant('{autodesktop}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
  { 图标名统一为「电子书阅读器」：清除历史遗留的「墨香电子书阅读器」快捷方式 }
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
  AssocLabels[0] := '通过电子书阅读器打开';
  AssocLabels[1] := '通过电子书阅读器转换';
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
  Result := '"' + ExpandConstant('{sys}\wscript.exe') + '" "' +
            ExpandConstant('{app}\src\moxiang_launcher.vbs') + '" "%1"';
end;

function ConverterCommand: String;
begin
  { 单本书的「转换」直接用阅读器自己的「导出为」完成（选格式 → 保存），
    不依赖转换工坊：工坊只负责批量，装在别的地方，没装工坊的电脑点这一项
    也必须能用。--export 让阅读器打开书后直接弹出「导出为」对话框。 }
  Result := '"' + ExpandConstant('{sys}\wscript.exe') + '" "' +
            ExpandConstant('{app}\src\moxiang_launcher.vbs') + '" --export "%1"';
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
  RegWriteStringValue(HKCU, Base, '', '电子书阅读器文档');
  RegWriteStringValue(HKCU, Base + '\DefaultIcon', '',
    ExpandConstant('{app}\src\ebook_reader.ico') + ',0');
  RegWriteStringValue(HKCU, Base + '\shell\open', '', '通过电子书阅读器打开');
  RegWriteStringValue(HKCU, Base + '\shell\open\command', '', ReaderCommand);
  RegWriteStringValue(HKCU, Base + '\shell\convert', '', '通过电子书阅读器转换');
  RegWriteStringValue(HKCU, Base + '\shell\convert\command', '', ConverterCommand);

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
  ExtractTemporaryFile('reader_intro.wav');
  IntroAudioPath := ExpandConstant('{tmp}\reader_intro.wav');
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
