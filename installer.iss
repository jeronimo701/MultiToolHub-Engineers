#define EngineersName "MultiTool Hub Engineers"

[Setup]
AppId={{C499EBD6-91A6-4B08-A3C7-D21C7CF57C81}
AppName={#EngineersName}
AppVersion={#EngineersVersion}
AppPublisher=Jeronimo701
DefaultDirName={localappdata}\Programs\MultiToolHubEngineers
DefaultGroupName={#EngineersName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DisableProgramGroupPage=yes
OutputDir={#ReleaseDir}
OutputBaseFilename=MultiToolHub_Engineers_Setup_{#EngineersVersion}
SetupIconFile={#BundleDir}\MultiToolHubEngineers\device_hub_core\data\my_icon.ico
UninstallDisplayIcon={app}\MultiToolHubEngineers\MultiToolHubEngineers.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык Hub на рабочем столе"; Flags: unchecked

[Files]
Source: "{#BundleDir}\MultiToolHubEngineers\*"; DestDir: "{app}\MultiToolHubEngineers"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: "device_hub_core\data\settings.json,device_hub_core\data\logs\*,device_hub_core\data\warranty\*.db"
Source: "{#BundleDir}\EngineersConnect.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\README*.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\MultiTool Hub Engineers"; Filename: "{app}\MultiToolHubEngineers\MultiToolHubEngineers.exe"
Name: "{group}\Engineers Connect"; Filename: "{app}\EngineersConnect.exe"
Name: "{userdesktop}\MultiTool Hub Engineers"; Filename: "{app}\MultiToolHubEngineers\MultiToolHubEngineers.exe"; Tasks: desktopicon
