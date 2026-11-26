; ARMGUARD Local — Windows installer script (Inno Setup 6)
; Built automatically by build_installer.bat. Produces: dist\ARMGUARD_Local_Setup_<version>.exe

#define AppName "ARMGUARD Local"
#define AppVersion "2.0.0"
#define AppExe "ArmGuardLocal.exe"

[Setup]
AppId={{8B5E2A41-7C3D-4E9F-A1B2-0A7A6C0C10CA}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=9531st Supply Support Squadron
DefaultDirName={autopf}\ARMGUARD Local
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=ARMGUARD_Local_Setup_{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile=armguard.ico
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start ARMGUARD Local when anyone signs in to Windows (keeps offline sync running)"; GroupDescription: "Startup:"

[Files]
Source: "dist\ArmGuardLocal\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{commonstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "--no-browser"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName} now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /IM {#AppExe} /F"; Flags: runhidden; RunOnceId: "StopApp"

[Messages]
FinishedLabel=ARMGUARD Local is installed.%n%nOpen it, create a PIN, then go to Settings: register this PC's MAC address and App hash in Django Admin and paste the API key.%n%nOffline data is kept in %LOCALAPPDATA%\ARMGUARD Local and is not deleted when you uninstall.
