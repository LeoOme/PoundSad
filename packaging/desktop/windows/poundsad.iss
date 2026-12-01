; Inno Setup 6 script (UTF-8 with BOM: the Italian messages) of the PoundSad installer for Windows (x64).
;
;   iscc /DAppVersion=0.2.0 /DSourceDir=..\..\..\dist\PoundSad /DOutputDir=..\..\..\dist ^
;        /DIconFile=..\..\..\build\desktop\icons\poundsad.ico packaging\desktop\windows\poundsad.iss
;
; Usually run by packaging/desktop/build.py, which passes every define. Defines (all optional):
;   AppVersion     shown version, e.g. 0.2.0 or 0.3.0-rc1       (default 0.0.0)
;   VersionNumeric file version, four numbers, e.g. 0.2.0.0     (default 0.0.0.0)
;   Publisher      publisher name in "Installed apps"            (default PoundSad contributors)
;   SourceDir      PyInstaller output: PoundSad.exe + _internal\ (default <repo>\dist\PoundSad)
;   OutputDir      where the setup .exe goes                     (default <repo>\dist)
;   IconFile       setup icon (make_icons.py)                    (default <repo>\build\desktop\icons\poundsad.ico)
;
; What it does:
;   * per-user install by default (no admin): %LOCALAPPDATA%\Programs\PoundSad; the first page
;     offers "install for all users" (admin, C:\Program Files\PoundSad);
;   * Start menu shortcut; optional desktop shortcut;
;   * optional "start at login": HKCU\Software\Microsoft\Windows\CurrentVersion\Run\PoundSad =
;     "<exe>" --minimized, the same value the app's own setting writes
;     (soundboard/platform_support.py: WINDOWS_RUN_VALUE). The checkbox shows what is set now
;     (the app may have changed it since the last installation); unchecking it removes the
;     value. A silent upgrade keeps the current setting;
;   * soundpad:// links: HKA\Software\Classes\soundpad (URL Protocol) -> "<exe>" "%1", plus a
;     registered-application entry so PoundSad is listed in Settings > Default apps; the task is
;     offered unchecked when another app (Soundpad) already opens soundpad:// links;
;   * closes a running PoundSad before installing/uninstalling ("--quit"). If it is still open
;     after 10 s (usually the editor asking about unsaved changes) the user is asked to answer
;     it and retry, or cancel; only a silent (un)install ends it with taskkill;
;   * uninstall removes the Run value and the soundpad handler when they point to this
;     installation; it asks (default: keep) before deleting the user's data
;     (%APPDATA%\soundboard: settings, sound library, shortcuts).
; Keep the identifiers in sync with soundboard/platform_support.py.

#define AppName "PoundSad"
#define AppExeName "PoundSad.exe"
#define UrlScheme "soundpad"
#define RunValue "PoundSad"
; = SetCurrentProcessExplicitAppUserModelID() in soundboard/app.py (taskbar pinning, grouping)
#define AppUserModelID "LeoOme.PoundSad"
#define RepoRoot AddBackslash(SourcePath) + "..\..\.."

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef VersionNumeric
  #define VersionNumeric "0.0.0.0"
#endif
#ifndef Publisher
  #define Publisher "PoundSad contributors"
#endif
#ifndef SourceDir
  #define SourceDir RepoRoot + "\dist\PoundSad"
#endif
#ifndef OutputDir
  #define OutputDir RepoRoot + "\dist"
#endif
#ifndef IconFile
  #define IconFile RepoRoot + "\build\desktop\icons\poundsad.ico"
#endif

[Setup]
; AppId identifies the installation for upgrades and uninstall: never change it.
AppId={{9FF5C139-9261-4084-8854-DD97897AD84D}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#Publisher}
AppPublisherURL=https://github.com/LeoOme/PoundSad
AppSupportURL=https://github.com/LeoOme/PoundSad/issues
AppUpdatesURL=https://github.com/LeoOme/PoundSad/releases
AppCopyright=MIT License
VersionInfoVersion={#VersionNumeric}
VersionInfoProductName={#AppName}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription={#AppName} setup
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
; HKCU entries (start at login) are wanted even in an all-users install
UsedUserAreasWarning=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Qt 6 / PySide6 6.12: Windows 10 (1809) or later
MinVersion=10.0.17763
OutputDir={#OutputDir}
OutputBaseFilename={#AppName}-{#AppVersion}-windows-x64-setup
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Restart Manager: anything still using the files after [Code] closed PoundSad (e.g. an
; orphaned ffmpeg) is listed and closed with the user's consent.
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=auto

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "it"; MessagesFile: "compiler:Languages\Italian.isl"

[CustomMessages]
en.TaskStartAtLogin=Start {#AppName} when I sign in (in the notification area)
it.TaskStartAtLogin=Avvia {#AppName} all'accesso (nell'area di notifica)
en.TaskUrlHandler=Open soundpad:// links (the "add" buttons of sound websites) with {#AppName}
it.TaskUrlHandler=Apri i link soundpad:// (i pulsanti "aggiungi" dei siti di suoni) con {#AppName}
en.GroupIntegration=Integration:
it.GroupIntegration=Integrazione:
en.UrlDescription=URL:{#AppName} sound link
it.UrlDescription=URL:link di suoni {#AppName}
en.AppDescription=Soundboard that plays sounds into your microphone
it.AppDescription=Soundboard che riproduce suoni nel microfono
en.AppRunning={#AppName} is running. Setup will close it to continue.
it.AppRunning={#AppName} è in esecuzione. L'installazione lo chiuderà per continuare.
en.AppRunningUninstall={#AppName} is running. It will be closed to uninstall it.
it.AppRunningUninstall={#AppName} è in esecuzione. Verrà chiuso per disinstallarlo.
en.AppStillRunning={#AppName} could not be closed. Close it from its tray icon (Quit) and try again.
it.AppStillRunning=Impossibile chiudere {#AppName}. Chiudilo dall'icona nell'area di notifica (Esci) e riprova.
en.Canceled=Canceled: {#AppName} is still running.
it.Canceled=Annullato: {#AppName} è ancora in esecuzione.
en.AppNotClosing={#AppName} is still open: it may be asking whether to save changes in the sound editor.%n%nAnswer it, or close {#AppName} from its tray icon (Quit), then choose Retry.
it.AppNotClosing={#AppName} è ancora aperto: forse sta chiedendo se salvare le modifiche nell'editor dei suoni.%n%nRispondi, oppure chiudi {#AppName} dall'icona nell'area di notifica (Esci), poi scegli Riprova.
en.RemoveUserData=Also delete your {#AppName} data?%n%n%1%n%nIt holds your settings, sound library and shortcuts. Choose No to keep them for a later installation.
it.RemoveUserData=Eliminare anche i tuoi dati di {#AppName}?%n%n%1%n%nContiene impostazioni, libreria dei suoni e scorciatoie. Scegli No per conservarli per una futura installazione.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startatlogin"; Description: "{cm:TaskStartAtLogin}"; GroupDescription: "{cm:GroupIntegration}"; Flags: unchecked
Name: "urlhandler"; Description: "{cm:TaskUrlHandler}"; GroupDescription: "{cm:GroupIntegration}"

[InstallDelete]
; PyInstaller bundle of the previous version: no stale DLLs/modules mixed with the new ones
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Comment: "{cm:AppDescription}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Comment: "{cm:AppDescription}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Registry]
; start at login (the app's "Start at login" setting toggles the same value)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#RunValue}"; ValueData: """{app}\{#AppExeName}"" --minimized"; Tasks: startatlogin; Check: WriteStartAtLogin; Flags: uninsdeletevalue
; soundpad:// handler. Not uninsdeletekey: another app (Soundpad) may own the key; [Code]
; removes it at uninstall only while it still points to this installation.
Root: HKA; Subkey: "Software\Classes\{#UrlScheme}"; ValueType: string; ValueName: ""; ValueData: "{cm:UrlDescription}"; Tasks: urlhandler
Root: HKA; Subkey: "Software\Classes\{#UrlScheme}"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""; Tasks: urlhandler
Root: HKA; Subkey: "Software\Classes\{#UrlScheme}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"",0"; Tasks: urlhandler
Root: HKA; Subkey: "Software\Classes\{#UrlScheme}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"" ""%1"""; Tasks: urlhandler
; registered application (Settings > Default apps lists PoundSad for soundpad links)
Root: HKA; Subkey: "Software\Classes\{#AppName}.{#UrlScheme}"; ValueType: string; ValueName: ""; ValueData: "{cm:UrlDescription}"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\{#AppName}.{#UrlScheme}"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKA; Subkey: "Software\Classes\{#AppName}.{#UrlScheme}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"",0"
Root: HKA; Subkey: "Software\Classes\{#AppName}.{#UrlScheme}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"" ""%1"""
Root: HKA; Subkey: "Software\{#AppName}"; Flags: uninsdeletekeyifempty
Root: HKA; Subkey: "Software\{#AppName}\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\{#AppName}\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "{cm:AppDescription}"
Root: HKA; Subkey: "Software\{#AppName}\Capabilities\URLAssociations"; ValueType: string; ValueName: "{#UrlScheme}"; ValueData: "{#AppName}.{#UrlScheme}"
Root: HKA; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "{#AppName}"; ValueData: "Software\{#AppName}\Capabilities"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  UrlKey = 'Software\Classes\{#UrlScheme}';

function AppExe(): String;
begin
  Result := ExpandConstant('{app}\{#AppExeName}');
end;

function PointsToThisInstall(const Value: String): Boolean;
begin
  Result := Pos(Lowercase(AppExe()), Lowercase(Value)) > 0;
end;

{ ' /pid N' for every PoundSad.exe started from this installation folder ('' = none).
  Processes whose path can't be read (other users', without admin rights) are left alone. }
function RunningAppPids(): String;
var
  Locator, Service, Procs, Proc: Variant;
  I, Pid: Integer;
  Path: String;
begin
  Result := '';
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    Procs := Service.ExecQuery('SELECT ProcessId, ExecutablePath FROM Win32_Process WHERE Name = ''{#AppExeName}''');
    for I := 0 to Procs.Count - 1 do
    begin
      Proc := Procs.ItemIndex(I);
      Path := '';
      if not VarIsNull(Proc.ExecutablePath) then
        Path := Proc.ExecutablePath;
      if (Path <> '') and (CompareText(Path, AppExe()) = 0) then
      begin
        Pid := Proc.ProcessId;
        Result := Result + ' /pid ' + IntToStr(Pid);
      end;
    end;
  except
    Log('Process query failed: ' + GetExceptionMessage);
  end;
end;

function IsSilent(): Boolean;
begin
  if IsUninstaller() then
    Result := UninstallSilent()
  else
    Result := WizardSilent();
end;

{ Ask the running PoundSad to quit cleanly: "--quit" reaches it through its single-instance
  socket; it saves and exits, unless a window refuses (the editor asks about unsaved changes). }
procedure SendQuit();
var
  ResultCode: Integer;
begin
  if not FileExists(AppExe()) then
    exit;
  { as the user who started Setup (not the elevated admin): the running instance listens on a
    per-user socket, and "--quit" must reach it, not start a new instance as another user }
  if IsUninstaller() then
    Exec(AppExe(), '--quit', '', SW_HIDE, ewNoWait, ResultCode)
  else
    ExecAsOriginalUser(AppExe(), '--quit', '', SW_HIDE, ewNoWait, ResultCode);
end;

{ True as soon as no PoundSad of this installation runs; Steps x 250 ms at most. }
function WaitUntilClosed(Steps: Integer): Boolean;
var
  I: Integer;
begin
  Result := True;
  for I := 1 to Steps do
  begin
    Sleep(250);
    if RunningAppPids() = '' then
      exit;
  end;
  Result := RunningAppPids() = '';
end;

{ Close the running PoundSad. True when it is no longer running. Still open after 10 s usually
  means the editor is asking whether to save changes: ending it would lose them, so the user
  answers and retries (or cancels). Only a silent (un)install, where nobody can answer, ends it
  (and its ffmpeg children) with taskkill. }
function CloseRunningApp(): Boolean;
var
  Pids: String;
  ResultCode: Integer;
begin
  Result := True;
  Pids := RunningAppPids();
  if Pids = '' then
    exit;
  Log('Closing ' + AppExe() + ':' + Pids);
  SendQuit();
  if WaitUntilClosed(40) then
    exit;
  if not IsSilent() then
  begin
    while MsgBox(CustomMessage('AppNotClosing'), mbError, MB_RETRYCANCEL) = IDRETRY do
    begin
      if RunningAppPids() = '' then
        exit;
      SendQuit();
      if WaitUntilClosed(40) then
        exit;
    end;
    Log('Still running: the user canceled');
    Result := False;
    exit;
  end;
  Log('Still running after --quit (silent): taskkill');
  Pids := RunningAppPids();
  if Pids = '' then
    exit;
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /t' + Pids, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := WaitUntilClosed(20);
end;

{ Another app already opens soundpad:// links (Soundpad itself uses this scheme): the task is
  then offered unchecked, so PoundSad never takes the links over without being asked. Our own
  earlier installation does not count. }
function ForeignUrlHandler(): Boolean;
var
  Value: String;
begin
  Result := RegQueryStringValue(HKCR, '{#UrlScheme}\shell\open\command', '', Value)
            and (Value <> '') and (Pos(Lowercase('{#AppExeName}'), Lowercase(Value)) = 0);
  if Result then
    Log('soundpad:// is opened by another app: ' + Value);
end;

{ The Run value the app's setting (or an earlier installation) wrote for this installation. }
function OurRunValueSet(): Boolean;
var
  Value: String;
begin
  Result := RegQueryStringValue(HKCU, RunKey, '{#RunValue}', Value) and PointsToThisInstall(Value);
end;

var
  UrlTaskDefaultSet: Boolean;
  StartTaskShown: Boolean;     { the user saw the "start at login" checkbox, preset to the current state }

procedure CurPageChanged(CurPageID: Integer);
begin
  { Inno also runs this in a silent install (it clicks through the pages): there /TASKS and the
    WriteStartAtLogin check decide, so the presets below are for a user who sees the page. }
  if (CurPageID = wpSelectTasks) and not UrlTaskDefaultSet and not WizardSilent() then
  begin
    UrlTaskDefaultSet := True;
    if ForeignUrlHandler() then
      WizardSelectTasks('!urlhandler');
    { Inno brings back the previous installation's tasks, but the app's own setting may have
      changed start at login since then: show what is set now. }
    StartTaskShown := True;
    if OurRunValueSet() then
      WizardSelectTasks('startatlogin')
    else
      WizardSelectTasks('!startatlogin');
  end;
end;

{ Check of the Run value entry. Interactive: the checkbox showed the current state, the user's
  choice stands. A silent upgrade only has the remembered task of the last installation, not a
  choice made now: it keeps the current setting (writes the value only if it is already set). }
function WriteStartAtLogin(): Boolean;
begin
  Result := StartTaskShown or (WizardForm.PrevAppDir = '') or OurRunValueSet();
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { unchecked on purpose (the box showed it set): the user turned start at login off }
  if (CurStep = ssPostInstall) and StartTaskShown and not WizardIsTaskSelected('startatlogin')
     and OurRunValueSet() then
    RegDeleteValue(HKCU, RunKey, '{#RunValue}');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if RunningAppPids() = '' then
    exit;
  if not WizardSilent() then
    if SuppressibleMsgBox(CustomMessage('AppRunning'), mbInformation, MB_OKCANCEL, IDOK) <> IDOK then
    begin
      Result := CustomMessage('Canceled');
      exit;
    end;
  if not CloseRunningApp() then
    Result := CustomMessage('AppStillRunning');
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  if RunningAppPids() = '' then
    exit;
  if not UninstallSilent() then
    if MsgBox(CustomMessage('AppRunningUninstall'), mbInformation, MB_OKCANCEL) <> IDOK then
    begin
      Result := False;
      exit;
    end;
  Result := CloseRunningApp();
  if not Result then
    MsgBox(CustomMessage('AppStillRunning'), mbError, MB_OK);
end;

procedure RemoveIntegration();
var
  Value: String;
begin
  { start at login written by the app itself (the [Registry] entry covers the task) }
  if RegQueryStringValue(HKCU, RunKey, '{#RunValue}', Value) and PointsToThisInstall(Value) then
    RegDeleteValue(HKCU, RunKey, '{#RunValue}');
  { soundpad:// handler, only while it is ours }
  if RegQueryStringValue(HKA, UrlKey + '\shell\open\command', '', Value) and PointsToThisInstall(Value) then
    RegDeleteKeyIncludingSubkeys(HKA, UrlKey);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usUninstall then
    RemoveIntegration();
  if CurUninstallStep = usPostUninstall then
  begin
    { the user's data: kept unless the user says otherwise (silent uninstall: kept) }
    DataDir := ExpandConstant('{userappdata}\soundboard');
    if DirExists(DataDir) and not UninstallSilent() then
      if MsgBox(FmtMessage(CustomMessage('RemoveUserData'), [DataDir]), mbConfirmation,
                MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
