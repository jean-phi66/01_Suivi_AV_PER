#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef StageDir
  #define StageDir "..\build\stage"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{7D8E9F1A-4B2C-4E5D-9A1B-3C6D8E2F4A90}
AppName=Suivi AV-PER
AppVersion={#AppVersion}
AppPublisher=Avenir-Patrimoine
DefaultDirName={localappdata}\Suivi_AV_PER
DefaultGroupName=Suivi AV-PER
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
SetupIconFile=app_icon.ico
UninstallDisplayIcon={app}\app\windows\app_icon.ico
OutputDir={#OutputDir}
OutputBaseFilename=Setup_Suivi_AV_PER_v{#AppVersion}

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autodesktop}\Suivi AV-PER"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\windows\launcher.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\windows\app_icon.ico"; Tasks: desktopicon
Name: "{group}\Suivi AV-PER"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\windows\launcher.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\app\windows\app_icon.ico"
Name: "{group}\Suivi AV-PER (Mode Démo)"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\windows\launcher.py"" --demo"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\windows\app_icon.ico"
Name: "{group}\Ouvrir le dossier des données"; Filename: "explorer.exe"; Parameters: """{code:GetDataDir}"""; IconFilename: "{sys}\shell32.dll"; IconIndex: 4
Name: "{group}\Mode d'emploi Suivi AV-PER (PDF)"; Filename: "{app}\app\Mode_Emploi_Suivi_AV_PER.pdf"
Name: "{group}\Désinstaller Suivi AV-PER"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\windows\launcher.py"""; Description: "Lancer Suivi AV-PER"; Flags: nowait postinstall skipifsilent
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\windows\launcher.py"""; Check: ShouldRelaunch; Flags: nowait

[Code]
var
  DataDirPage: TInputDirWizardPage;
  DataDirLoadedFromMarker: Boolean;

function LoadSavedDataDir(const AppDir: string): string;
var
  MarkerFile: string;
  Lines: TArrayOfString;
begin
  Result := '';
  MarkerFile := AddBackslash(AppDir) + 'data_dir.txt';
  if FileExists(MarkerFile) then
  begin
    if LoadStringsFromFile(MarkerFile, Lines) and (GetArrayLength(Lines) > 0) then
      Result := Trim(Lines[0]);
  end;
end;

procedure InitializeWizard();
var
  SavedDir: string;
begin
  DataDirLoadedFromMarker := False;
  DataDirPage := CreateInputDirPage(
    wpSelectDir,
    'Dossier des données clients',
    'Où souhaitez-vous conserver vos exports, rapports et réglages ?',
    'Ce dossier reste séparé du programme : il ne sera jamais supprimé ni écrasé lors des mises à jour.',
    False,
    ''
  );
  DataDirPage.Add('Dossier de données :');

  SavedDir := LoadSavedDataDir(WizardDirValue);
  if SavedDir <> '' then
  begin
    DataDirPage.Values[0] := SavedDir;
    DataDirLoadedFromMarker := True;
  end
  else
    DataDirPage.Values[0] := ExpandConstant('{userdocs}\Suivi_AV_PER_Donnees');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  SavedDir: string;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and (not DataDirLoadedFromMarker) then
  begin
    SavedDir := LoadSavedDataDir(WizardDirValue);
    if SavedDir <> '' then
    begin
      DataDirPage.Values[0] := SavedDir;
      DataDirLoadedFromMarker := True;
    end;
  end;
end;

function GetDataDir(Param: string): string;
begin
  if DataDirPage <> nil then
    Result := Trim(DataDirPage.Values[0])
  else
    Result := '';

  if Result = '' then
    Result := ExpandConstant('{userdocs}\Suivi_AV_PER_Donnees');
end;

function ShouldRelaunch(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if CompareText(ParamStr(I), '/RELAUNCH') = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): string;
var
  PythonPattern: string;
  PsCmd: string;
  ResultCode: Integer;
begin
  Result := '';
  PythonPattern := AddBackslash(ExpandConstant('{app}')) + 'python\*';
  PsCmd := '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like ''' + PythonPattern + ''' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"';
  if Exec('powershell.exe', PsCmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Sleep(500);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ChosenDataDir: string;
  MarkerFile: string;
  Lines: TArrayOfString;
begin
  if CurStep = ssPostInstall then
  begin
    ChosenDataDir := GetDataDir('');
    ForceDirectories(ChosenDataDir);
    MarkerFile := AddBackslash(ExpandConstant('{app}')) + 'data_dir.txt';
    SetArrayLength(Lines, 1);
    Lines[0] := ChosenDataDir;
    SaveStringsToUTF8FileWithoutBOM(MarkerFile, Lines, False);
  end;
end;
