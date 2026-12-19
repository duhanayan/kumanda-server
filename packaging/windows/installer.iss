; Windows installer for League Remote (Inno Setup 6). Built by CI after PyInstaller:
;
;     iscc /DAppVersion=1.6.4 packaging\windows\installer.iss
;
; Installs for the current user only, into %LOCALAPPDATA%\Programs\League Remote: no administrator rights, no
; "downloaded from the internet" marks on the files (only the setup exe carries one), and the folder stays writable,
; so the built-in updater can replace the app in place. The layout is the PyInstaller folder as is
; (Kumanda.exe + _internal), which is what the updater expects.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "League Remote"
#define AppExe "Kumanda.exe"
#define Root "..\.."

[Setup]
; Never change AppId: it ties upgrades and the uninstaller to earlier installs.
AppId={{6F1D3C2A-9B4E-4E7A-A5C1-3D8B2F0E7C41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
AppPublisherURL=https://leagueremote.com
AppSupportURL=https://github.com/duhanayan/kumanda-server/issues
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
; A folder picker could lead to Program Files, which a normal user cannot write and the updater cannot update.
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
; No pages to click through: setup installs, then opens League Remote. It is in the Start menu for later.
DisableFinishedPage=yes
; The setup language follows Windows (Turkish or English) without asking.
ShowLanguageDialog=no
OutputDir={#Root}\dist
OutputBaseFilename=Kumanda-windows-setup
; The app icon with a download badge, so the installer is told apart from the app (scripts/make_setup_icon.py).
SetupIconFile={#Root}\assets\icon\kumanda-setup.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; A running League Remote is closed before its files are replaced, and not restarted by setup (the last page does).
CloseApplications=force
RestartApplications=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"

[InstallDelete]
; An older version's libraries must not stay next to the new ones.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Root}\dist\Kumanda\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"

[Run]
; Always opened after setup (not a checkbox on a last page). Not in silent installs (CI).
Filename: "{app}\{#AppExe}"; Flags: nowait skipifsilent

[UninstallRun]
; The app keeps running in the tray after its window closes: stop it so its files can be removed.
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM {#AppExe}"; Flags: runhidden; RunOnceId: "StopApp"

[UninstallDelete]
; Anything else left in the app folder.
Type: filesandordirs; Name: "{app}"

[Code]
// "Start at login" is a Run value the app writes itself; remove it so Windows does not try to start a removed app.
// The data folder (%APPDATA%\Kumanda, with the pairing key) stays: reinstalling keeps the phone paired.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Kumanda');
end;
