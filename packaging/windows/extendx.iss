; ExtendX for Windows. Built by packaging/windows/build.py, which stages the files and
; passes /DVersion and /DSource. Installs for the current user only: no Administrator
; prompt, nothing outside the user's own folders, and a plain uninstall.

#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef Source
  #define Source "..\..\dist\windows\ExtendX"
#endif

[Setup]
AppId={{B21C3ED5-0154-4C7E-9D45-F0CEF999353F}
AppName=ExtendX
AppVersion={#Version}
AppVerName=ExtendX {#Version}
AppPublisher=ExtendX
AppPublisherURL=https://github.com/Rahulbeniwal26119/extendx
AppSupportURL=https://github.com/Rahulbeniwal26119/extendx/issues
AppUpdatesURL=https://github.com/Rahulbeniwal26119/extendx/releases/latest
VersionInfoVersion={#Version}
DefaultDirName={localappdata}\Programs\ExtendX
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=ExtendX-Setup-{#Version}
SetupIconFile=extendx.ico
UninstallDisplayIcon={app}\packaging\windows\extendx.ico
UninstallDisplayName=ExtendX
LicenseFile=..\..\LICENSE
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; ExtendX may be running during an update or uninstall: close it first.
CloseApplications=force
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Add a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; An update replaces the app; files a newer version dropped must not linger.
Type: filesandordirs; Name: "{app}\host"
Type: filesandordirs; Name: "{app}\runtime"

[Icons]
Name: "{userprograms}\ExtendX"; Filename: "{app}\runtime\pythonw.exe"; \
  Parameters: """{app}\host\extendx_ui.py"""; WorkingDir: "{app}"; \
  IconFilename: "{app}\packaging\windows\extendx.ico"; \
  Comment: "Use a phone or tablet as a screen for this computer"
Name: "{userdesktop}\ExtendX"; Filename: "{app}\runtime\pythonw.exe"; \
  Parameters: """{app}\host\extendx_ui.py"""; WorkingDir: "{app}"; \
  IconFilename: "{app}\packaging\windows\extendx.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\host\extendx_ui.py"""; \
  WorkingDir: "{app}"; Description: "Open ExtendX"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Python's caches, written beside the code at run time.
Type: filesandordirs; Name: "{app}\host\__pycache__"
Type: filesandordirs; Name: "{app}\runtime"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  // "Start When I Log In" writes this value; it would point at removed files.
  if CurUninstallStep = usUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'ExtendX');
end;
