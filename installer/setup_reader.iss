; 电子书阅读器 - Inno Setup 安装脚本
; 独立阅读工具：在电脑上直接阅读已有电子书，不转换、不改动原文件
; 许可协议界面播放一次用户录制的产品简介音频（仅临时解压，不安装到目标目录）

#define MyAppName "电子书阅读器"
#define MyAppVersion "1.1.9"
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
MinVersion=10.0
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
; 许可界面语音简介：必须放在 [Files] 最前面并禁用压缩，保证许可页立即发声
Source: "D:\墨香电子书转换工坊工作区\installer\reader_intro.wav"; Flags: dontcopy nocompression
Source: "D:\墨香电子书转换工坊工作区\installer\payload\Python313\*"; DestDir: "{app}\Python313"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "D:\墨香电子书转换工坊工作区\installer\payload\src\*"; DestDir: "{app}\src"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "D:\墨香电子书转换工坊工作区\installer\payload\rapidocr_v6\*"; DestDir: "{app}\rapidocr_v6"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_许可协议.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_功能介绍与开源声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_软件简介_录音稿.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\墨香电子书转换工坊工作区\installer\电子书阅读器_帮助文档.txt"; DestDir: "{app}"; Flags: ignoreversion



[UninstallDelete]
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"
Type: files; Name: "{group}\{#MyAppName}.lnk"
; 历史版本曾使用「墨香电子书阅读器」作为快捷方式名，一并清理避免残留双图标
Type: files; Name: "{autodesktop}\墨香电子书阅读器.lnk"
Type: files; Name: "{group}\墨香电子书阅读器.lnk"
Type: dirifempty; Name: "{group}"

[Run]
Filename: "{app}\Python313\pythonw.exe"; Parameters: """{app}\src\moxiang_reader.py"""; Description: "立即运行 {#MyAppName}"; Flags: postinstall skipifsilent nowait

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
  Target := ExpandConstant('{app}\Python313\pythonw.exe');
  Params := '"' + ExpandConstant('{app}\src\moxiang_reader.py') + '"';
  WorkDir := ExpandConstant('{app}\src');
  IconPath := ExpandConstant('{app}\src\ebook_reader.ico');
  CreateShortcutSafe(ExpandConstant('{group}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
  if WizardIsTaskSelected('desktopicon') then
    CreateShortcutSafe(ExpandConstant('{autodesktop}\{#MyAppName}.lnk'), Target, Params, WorkDir, IconPath);
  { 图标名统一为「电子书阅读器」：清除历史遗留的「墨香电子书阅读器」快捷方式 }
  DeleteFile(ExpandConstant('{autodesktop}\墨香电子书阅读器.lnk'));
  DeleteFile(ExpandConstant('{group}\墨香电子书阅读器.lnk'));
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
