#define MyAppName "LingCrew 灵伍"
#define MyAppVersion "2.0.0"
#define MyAppPublisher "LingCrew"
#define MyAppExeName "ChoreoNexus.exe"

[Setup]
AppId={{8D6B2A1E-5B7C-4F92-A31B-6C9F7E4D1201}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\ChoreoNexus
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
ChangesAssociations=yes
SetupIconFile=..\assets\brand\LingCrew.ico
UninstallDisplayIcon={app}\LingCrew.ico
OutputDir=..\dist_installer
OutputBaseFilename=ChoreoNexus_Setup_{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\ChoreoNexus\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\assets\brand\LingCrew.ico"; DestDir: "{app}"; DestName: "LingCrew.ico"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\LingCrew.ico"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\LingCrew.ico"; Tasks: desktopicon

[InstallDelete]
Type: files; Name: "{autodesktop}\ChoreoNexus 机器人助手.lnk"
Type: files; Name: "{commondesktop}\ChoreoNexus 机器人助手.lnk"
Type: files; Name: "{userdesktop}\ChoreoNexus 机器人助手.lnk"
Type: files; Name: "{autodesktop}\VSISLAB 机器人助手.lnk"
Type: files; Name: "{commondesktop}\VSISLAB 机器人助手.lnk"
Type: files; Name: "{userdesktop}\VSISLAB 机器人助手.lnk"
Type: files; Name: "{autoprograms}\ChoreoNexus 机器人助手.lnk"
Type: files; Name: "{commonprograms}\ChoreoNexus 机器人助手.lnk"
Type: files; Name: "{userprograms}\ChoreoNexus 机器人助手.lnk"
Type: files; Name: "{autoprograms}\VSISLAB 机器人助手.lnk"
Type: files; Name: "{commonprograms}\VSISLAB 机器人助手.lnk"
Type: files; Name: "{userprograms}\VSISLAB 机器人助手.lnk"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\temp_uploads"

[Code]
procedure SHChangeNotify(wEventId: Longint; uFlags: Cardinal; dwItem1, dwItem2: Longint);
  external 'SHChangeNotify@shell32.dll stdcall';

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    SHChangeNotify($08000000, $0000, 0, 0);
    Exec(ExpandConstant('{sys}\ie4uinit.exe'), '-show', '', SW_HIDE, ewNoWait, ResultCode);
  end;
end;
