; Windows installer for League Remote (Inno Setup 6). Built by CI after PyInstaller:
;
;     iscc /DAppVersion=1.7.3 packaging\windows\installer.iss
;
; Installs for the current user only, into %LOCALAPPDATA%\Programs\League Remote: no administrator rights, no
; "downloaded from the internet" marks on the files (only the setup exe carries one), and the folder stays writable,
; so the built-in updater can replace the app in place. The layout is the PyInstaller folder as is
; (League Remote.exe + _internal), which is what the updater expects.
;
; Over an install from before 1.7.3 (Kumanda.exe, same AppId, so the same folder): Kumanda.exe and its .config are
; deleted, the firewall rules for Kumanda.exe are replaced by one for League Remote.exe, and the old "Kumanda"
; start-at-login value becomes a "League Remote" one. Shortcuts are rewritten by [Icons]. The data folder is moved by
; the app itself at its first start (kumanda_paths).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "League Remote"
#define AppExe "League Remote.exe"
#define LegacyExe "Kumanda.exe"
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
OutputBaseFilename=LeagueRemote-Setup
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

[CustomMessages]
en.FirewallStatus=Allowing League Remote through Windows Firewall...
tr.FirewallStatus=League Remote için Windows Güvenlik Duvarı izni veriliyor...

[InstallDelete]
; An older version's libraries must not stay next to the new ones.
Type: filesandordirs; Name: "{app}\_internal"
; The exe of versions before 1.7.3 (the app is League Remote.exe now).
Type: files; Name: "{app}\{#LegacyExe}"
Type: files; Name: "{app}\{#LegacyExe}.config"

[Files]
Source: "{#Root}\dist\League Remote\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "LeagueRemote.App"

[Run]
; Always opened after setup (not a checkbox on a last page). Not in silent installs (CI).
Filename: "{app}\{#AppExe}"; Flags: nowait skipifsilent

[UninstallRun]
; The app keeps running in the tray after its window closes: stop it so its files can be removed.
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM ""{#AppExe}"""; Flags: runhidden; RunOnceId: "StopApp"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM {#LegacyExe}"; Flags: runhidden; RunOnceId: "StopLegacyApp"

[UninstallDelete]
; Anything else left in the app folder.
Type: filesandordirs; Name: "{app}"

[Code]
const
  FirewallRule = 'League Remote';

// Windows Firewall: the phone connects to the app (TCP 8765). The network announcement goes out, so the phone lists
// the computer even when the firewall blocks the connection ("Couldn't reach the computer"). Windows asks only once,
// on first start, and a dismissed prompt or a Cancel leaves a block rule that wins over any allow rule. So setup
// removes every rule for League Remote.exe and for Kumanda.exe (the name before 1.7.3; including prompt-made blocks)
// and adds one allow rule for League Remote.exe for all network profiles
// (the network's own Private / Public setting is left as the user has it; the phone still needs the access key). Needs administrator rights: one UAC prompt, for this step only; the install itself stays
// per-user. Skipped in silent installs (CI) and if the user declines the prompt (then Windows asks on first start
// as before). The built-in updater replaces files from the zip and does not run setup, so updates keep the rule.
procedure AllowThroughFirewall;
var
  Exe, Params: String;
  Code: Integer;
begin
  Exe := ExpandConstant('{app}\{#AppExe}');
  Params := '/c netsh advfirewall firewall delete rule name=all program="' + ExpandConstant('{app}\{#LegacyExe}') + '"' +
    ' & netsh advfirewall firewall delete rule name=all program="' + Exe + '"' +
    ' & netsh advfirewall firewall add rule name="' + FirewallRule + '" dir=in action=allow' +
    ' program="' + Exe + '" enable=yes profile=any';
  WizardForm.StatusLabel.Caption := CustomMessage('FirewallStatus');
  if not ShellExec('runas', ExpandConstant('{cmd}'), Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Log('Firewall rule not added (code ' + IntToStr(Code) + ')');
end;

// Start at login of versions before 1.7.3: a "Kumanda" Run value that starts the deleted Kumanda.exe. If it was there
// (the user wanted the app at login), it becomes the "League Remote" value the app itself writes (kumanda_tray).
procedure MoveLoginItem;
var
  Old: String;
begin
  if RegQueryStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Kumanda', Old) then begin
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Kumanda');
    RegWriteStringValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#AppName}',
      '"' + ExpandConstant('{app}\{#AppExe}') + '" --background');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then begin
    MoveLoginItem;
    if not WizardSilent then
      AllowThroughFirewall;
  end;
end;

// Our allow rule, if setup added one (reading rules needs no administrator rights).
function FirewallRuleExists: Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\netsh.exe'),
    'advfirewall firewall show rule name="' + FirewallRule + '"', '', SW_HIDE, ewWaitUntilTerminated, Code)
    and (Code = 0);
end;

// "Start at login" is a Run value the app writes itself; remove it so Windows does not try to start a removed app.
// The firewall rule goes too (one UAC prompt, only if it exists).
// The data folder (%APPDATA%\League Remote, with the pairing key) stays: reinstalling keeps the phone paired.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  if CurUninstallStep = usUninstall then begin
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#AppName}');
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Kumanda');
    // Notification identity the app registers at start (kumanda_winid).
    RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\Classes\AppUserModelId\LeagueRemote.App');
    RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\Classes\AppUserModelId\LeagueRemote.Desktop');
    if not UninstallSilent and FirewallRuleExists then
      ShellExec('runas', ExpandConstant('{sys}\netsh.exe'),
        'advfirewall firewall delete rule name="' + FirewallRule + '"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  end;
end;
