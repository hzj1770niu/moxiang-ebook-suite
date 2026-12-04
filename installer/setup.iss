; 墨香电子书转换工坊 - Inno Setup 标准安装脚本
; 生成真正的 Windows 安装向导（许可协议 / 选择路径 / 快捷方式 / 控制面板卸载）

#define MyAppName "墨香电子书转换工坊"
#define MyAppVersion "2.0.16"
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

[Files]
; 许可界面语音简介：仅在安装期间提取到临时目录，不安装到目标目录
; 关键：必须放在 [Files] 最前面并禁用压缩。SolidCompression 下 ExtractTemporaryFile
; 会解压此文件之前的全部数据，放最后会导致启动时先解压约 400MB 而卡住。
Source: "D:\墨香电子书转换工坊工作区\installer\moxiang_intro.wav"; Flags: dontcopy nocompression
Source: "D:\墨香电子书转换工坊工作区\installer\payload\Python313\*"; DestDir: "{app}\Python313"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs; Excludes: "Doc\*"
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\*"; DestDir: "{app}\src"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "D:\墨香电子书转换工坊工作区\installer\payload\rapidocr_v6\*"; DestDir: "{app}\rapidocr_v6"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs
Source: "D:\墨香电子书转换工坊工作区\installer\许可协议.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书转换工坊_功能介绍与开源声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\墨香电子书转换工坊_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion



[UninstallDelete]
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"
Type: files; Name: "{group}\{#MyAppName}.lnk"
Type: dirifempty; Name: "{group}"

[Run]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\src\moxiang_gui_launcher.vbs"""; Description: "立即运行 {#MyAppName}"; Flags: postinstall skipifsilent nowait

[Code]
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
