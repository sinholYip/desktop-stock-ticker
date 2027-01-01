; 看盘小助手 Inno Setup 安装包脚本
; 使用方式：运行 packaging\build_exe.bat（会自动调用 ISCC.exe 编译）
; 产出单个安装包至项目最顶层：看盘小助手_Setup.exe（免管理员权限安装，装完零解压秒开，卸载零残留）

#define MyAppName "看盘小助手"
#define MyAppVersion "1.3.2"
#define MyAppPublisher "KanpanHelper"
#define MyAppExeName "看盘小助手.exe"

[Setup]
AppId={{8E2C4F6B-7C1D-4B8F-9A45-61E93A7D2026}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}.0
AppPublisher={#MyAppPublisher}
; 免管理员权限，默认安装到 %LocalAppData%\Programs\看盘小助手（同目录可直接写 config.json）
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..
OutputBaseFilename=看盘小助手_Setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式(&D)"; GroupDescription: "附加任务:"
Name: "autostart"; Description: "开机自动启动看盘小助手(&A)"; GroupDescription: "附加任务:"; Flags: unchecked

[Files]
Source: "..\dist\看盘小助手\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "KanpanHelper"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: autostart

[UninstallDelete]
; 彻底删除安装目录内所有运行时生成的文件（config.json、临时文件、缓存等）及目录本身
Type: filesandordirs; Name: "{app}"
; 彻底删除可能回退创建的 %APPDATA%\看盘小助手 配置目录
Type: filesandordirs; Name: "{userappdata}\{#MyAppName}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
  { 覆盖安装前先关闭正在运行的托盘实例，避免旧文件被占用 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := True;
end;

function InitializeUninstall(): Boolean;
var
  ResultCode: Integer;
begin
  { 卸载前先关闭正在运行的看盘小助手，避免 DLL/EXE 被占用导致文件夹残留 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { 无论是否通过安装器勾选自启，都清理开机自启注册表项 }
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'KanpanHelper');
    { 兜底清理备用配置目录与安装目录，确保零残留 }
    DelTree(ExpandConstant('{userappdata}\{#MyAppName}'), True, True, True);
    DelTree(ExpandConstant('{app}'), True, True, True);
  end;
end;
