; Per-user installer, no admin rights (D12: user session, never a Windows service).
; Build after PyInstaller: ISCC /DAppVersion=0.1.0 packaging\aiswap.iss
#ifndef AppVersion
  #error Pass the version: ISCC /DAppVersion=x.y.z packaging\aiswap.iss
#endif
#ifndef AppFiles
  #define AppFiles "..\dist\aiswap"
#endif
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"

[Setup]
AppId={{7E0B5C2A-9C1D-4B7E-9C53-2B8F6A41D7E9}
AppName=AI Provider Router
AppVersion={#AppVersion}
AppPublisher=aiswap
DefaultDirName={localappdata}\Programs\aiswap
DefaultGroupName=AI Provider Router
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=ai-provider-router-setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ChangesEnvironment=yes
AppMutex=aiswap-app
UninstallDisplayIcon={app}\aiswap.exe

[Tasks]
Name: autostart; Description: "Start aiswap when I sign in to Windows"
Name: addtopath; Description: "Add the aiswap command to my PATH"

[InstallDelete]
; files of an older version must not mix with the new ones
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#AppFiles}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\AI Provider Router"; Filename: "{app}\aiswapw.exe"; Parameters: "tray"
Name: "{group}\AI Provider Router setup"; Filename: "{cmd}"; Parameters: "/k """"{app}\aiswap.exe"" init"""

[Registry]
Root: HKCU; Subkey: "{#RunKey}"; ValueType: string; ValueName: "aiswap"; ValueData: """{app}\aiswapw.exe"" tray"; Tasks: autostart

[Run]
Filename: "{app}\aiswapw.exe"; Parameters: "tray"; Description: "Start aiswap now"; Flags: nowait postinstall skipifsilent
Filename: "{cmd}"; Parameters: "/k """"{app}\aiswap.exe"" init"""; Description: "Add a first account in a terminal"; Flags: nowait postinstall skipifsilent unchecked

[Code]
function NotOnPath: Boolean;
var
  Path: String;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Path) then
    Path := '';
  Result := Pos(';' + Lowercase(ExpandConstant('{app}')) + ';', ';' + Lowercase(Path) + ';') = 0;
end;

// RegWriteStringValue keeps the type PATH already has (plain or expandable).
procedure CurStepChanged(CurStep: TSetupStep);
var
  Path: String;
begin
  if (CurStep <> ssPostInstall) or not WizardIsTaskSelected('addtopath') or not NotOnPath then
    exit;
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Path) then
    Path := '';
  if Path = '' then
    RegWriteExpandStringValue(HKCU, 'Environment', 'Path', ExpandConstant('{app}'))
  else
    RegWriteStringValue(HKCU, 'Environment', 'Path', Path + ';' + ExpandConstant('{app}'));
end;

procedure RemoveFromPath;
var
  Path, Padded, Dir: String;
  Start: Integer;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Path) then
    exit;
  Dir := ExpandConstant('{app}');
  Padded := ';' + Path + ';';
  Start := Pos(';' + Lowercase(Dir) + ';', Lowercase(Padded));
  if Start = 0 then
    exit;
  Delete(Padded, Start, Length(Dir) + 1);
  RegWriteStringValue(HKCU, 'Environment', 'Path', Copy(Padded, 2, Length(Padded) - 2));
end;

// Only an autostart entry that starts this installation; one made by a Python install stays.
procedure RemoveOwnAutostart;
var
  Command: String;
begin
  if RegQueryStringValue(HKCU, '{#RunKey}', 'aiswap', Command) then
    if Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Command)) > 0 then
      RegDeleteValue(HKCU, '{#RunKey}', 'aiswap');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  if CurUninstallStep <> usUninstall then
    exit;
  // never in a silent uninstall: deleting keys cannot be undone
  if not UninstallSilent then
    if SuppressibleMsgBox('Also delete the API keys, sign-ins and proxy token that aiswap stored on this PC?'
        + #13#10#13#10 + 'This applies to every aiswap installation of your Windows account and cannot be undone.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      if not Exec(ExpandConstant('{app}\aiswap.exe'), 'service uninstall --purge-keys', '', SW_HIDE,
          ewWaitUntilTerminated, Code) or (Code <> 0) then
        MsgBox('The stored keys could not be deleted. Remove them in Windows Credential Manager (aiswap).',
          mbError, MB_OK);
  RemoveOwnAutostart;
  RemoveFromPath;
end;
