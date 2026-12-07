#ifndef MyAppDisplayVersion
#define MyAppDisplayVersion "4.2"
#endif
#ifndef MyAppVersion
#define MyAppVersion "4.2.3"
#endif
#ifndef MyAppFileVersion
#define MyAppFileVersion "4.2.3.0"
#endif
#define MyAppName "AI日译中(EPUB) V" + MyAppDisplayVersion
#define MyAppPublisher "EPUB Translator"
#define MyAppExeName "AI日译中(EPUB)V" + MyAppVersion + ".exe"
#define MyAppSourceDir "..\dist\AI日译中(EPUB)V" + MyAppVersion + "_slim"

[Setup]
AppId={{9A4E7C3B-155C-49D3-8D8C-A9B8A7423C40}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\AI日译中(EPUB) V{#MyAppDisplayVersion}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename=AI日译中(EPUB)V{#MyAppVersion} 安装程序
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=..\experimental\qml_v4\assets\app_icon.ico
VersionInfoVersion={#MyAppFileVersion}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoTextVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "{#MyAppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 面向使用者的操作说明（纯文本，记事本可直接打开）。
; README.md 是开发者文档（架构、打包流程等），保留但排在后面。
Source: "..\readme.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\使用说明"; Filename: "{app}\readme.txt"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
