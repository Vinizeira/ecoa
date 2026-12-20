; Ecoa - Inno Setup 6 script.   Build: ISCC packaging\ecoa.iss   (or packaging\build.ps1)
; Input : dist\Ecoa\            (PyInstaller onedir output)
; Output: dist\installer\Ecoa-Setup-0.1.12.exe

#define AppName      "Ecoa"
#define AppVersion   "0.1.12"
#define AppPublisher "Vinizeira"
#define AppURL       "https://github.com/Vinizeira/ecoa"
#define AppExe       "Ecoa.exe"
#define AppMutex     "EcoaSingleInstance"

[Setup]
; Fixed GUID: identifies the app across versions (upgrades, uninstall entry). Never change it.
AppId={{B6B63182-BFF7-4EE0-8B37-787295551057}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
AppCopyright=Copyright (c) 2026 {#AppPublisher}
VersionInfoVersion={#AppVersion}.0
VersionInfoCompany={#AppPublisher}
VersionInfoDescription={#AppName} Setup
VersionInfoProductName={#AppName}

; Per-user install without admin (like VS Code's user setup); the dialog lets admins pick "all users".
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#AppName}
; {autopf} = %LOCALAPPDATA%\Programs\Ecoa for a per-user install, C:\Program Files\Ecoa for all users.
DefaultGroupName={#AppName}
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

; Wizard: Welcome -> License -> Folder -> Start-menu folder -> Tasks -> Ready -> Install -> Finish
WizardStyle=modern
DisableWelcomePage=no
LicenseFile=..\LICENSE
DisableDirPage=no
DisableProgramGroupPage=no
DisableReadyPage=no
WizardImageFile=assets\wizard-large.bmp,assets\wizard-large-2x.bmp
WizardSmallImageFile=assets\wizard-small.bmp,assets\wizard-small-2x.bmp
SetupIconFile=assets\ecoa.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

; Close a running Ecoa before installing / uninstalling (named mutex created by ecoa/main.py).
AppMutex={#AppMutex}
CloseApplications=yes
CloseApplicationsFilter={#AppExe}
RestartApplications=no

Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
OutputDir=..\dist\installer
OutputBaseFilename=Ecoa-Setup-{#AppVersion}

; English first: it is the fallback when the Windows UI language is neither listed.
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[CustomMessages]
english.TaskStartup=Start Ecoa with Windows
english.TaskGpu=Download NVIDIA GPU acceleration (optional, ~1.2 GB)
english.TaskGroupExtra=Additional options:
english.RunGpuStatus=Downloading NVIDIA acceleration (this can take a few minutes)...
english.LaunchEcoa=Run Ecoa
english.UninstallIcon=Uninstall Ecoa
english.AskDeleteData=Do you also want to delete your Ecoa data?%n%nThis removes your history, settings and logs (%1) and the speech models downloaded by Ecoa.%n%nChoose No to keep them for a future installation.
brazilianportuguese.TaskStartup=Iniciar o Ecoa com o Windows
brazilianportuguese.TaskGpu=Baixar aceleração para placas NVIDIA (opcional, ~1,2 GB)
brazilianportuguese.TaskGroupExtra=Opções adicionais:
brazilianportuguese.RunGpuStatus=Baixando a aceleração NVIDIA (pode levar alguns minutos)...
brazilianportuguese.LaunchEcoa=Executar o Ecoa
brazilianportuguese.UninstallIcon=Desinstalar o Ecoa
brazilianportuguese.AskDeleteData=Deseja também apagar os dados do Ecoa?%n%nIsso remove seu histórico, configurações e logs (%1) e os modelos de voz baixados pelo Ecoa.%n%nEscolha Não para mantê-los em uma futura instalação.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startup"; Description: "{cm:TaskStartup}"; GroupDescription: "{cm:TaskGroupExtra}"; Flags: unchecked
Name: "gpu"; Description: "{cm:TaskGpu}"; GroupDescription: "{cm:TaskGroupExtra}"; Flags: unchecked; Check: HasNvidiaGpu

[Files]
Source: "..\dist\Ecoa\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\{cm:UninstallIcon}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; HKA = HKCU for per-user installs, HKLM for all-users installs.
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppName}"; ValueData: """{app}\{#AppExe}"" --background"; Flags: uninsdeletevalue; Tasks: startup

[Run]
; Optional GPU libraries: run as the original user so they land in *their* %LOCALAPPDATA%\Ecoa\cuda.
; Skipped by in-app updates: the libraries from the first install stay in %LOCALAPPDATA%\Ecoa\cuda.
Filename: "{app}\{#AppExe}"; Parameters: "--setup-gpu"; StatusMsg: "{cm:RunGpuStatus}"; Flags: runasoriginaluser waituntilterminated; Tasks: gpu; Check: not IsEcoaUpdate
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchEcoa}"; Flags: nowait postinstall skipifsilent
; In-app update (Ecoa runs this installer with /SILENT ... /ECOAUPDATE and quits): reopen Ecoa.
Filename: "{app}\{#AppExe}"; Flags: nowait runasoriginaluser; Check: IsEcoaUpdate

[UninstallDelete]
; CUDA libraries downloaded on demand are part of the app, not user data.
Type: filesandordirs; Name: "{localappdata}\Ecoa"

[Code]
{ True when started by Ecoa's own updater (ecoa/updater.py passes /ECOAUPDATE). }
function IsEcoaUpdate: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/ECOAUPDATE') = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

{ In-app update: give the Ecoa that launched us up to 20 s to quit before the AppMutex check. }
function InitializeSetup: Boolean;
var
  Waited: Integer;
begin
  Result := True;
  if not IsEcoaUpdate then Exit;
  Waited := 0;
  while CheckForMutexes('{#AppMutex}') and (Waited < 20000) do
  begin
    Sleep(250);
    Waited := Waited + 250;
  end;
end;

{ True when an NVIDIA driver is installed (64-bit nvcuda.dll or the display-driver service). }
function HasNvidiaGpu: Boolean;
begin
  Result := FileExists(ExpandConstant('{sys}\nvcuda.dll'))
         or RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\nvlddmkm');
end;

{ Delete every Hugging Face cache folder of a faster-whisper model (models--*faster*whisper*). }
procedure DeleteDownloadedModels;
var
  Hub: String;
  FindRec: TFindRec;
begin
  Hub := ExpandConstant('{%USERPROFILE}\.cache\huggingface\hub');
  if FindFirst(Hub + '\models--*faster*whisper*', FindRec) then
  try
    repeat
      if FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0 then
        DelTree(Hub + '\' + FindRec.Name, True, True, True);
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep <> usPostUninstall then Exit;
  { Silent uninstalls never touch user data. Default answer is No. }
  if UninstallSilent then Exit;
  DataDir := ExpandConstant('{%USERPROFILE}\.ecoa');
  if MsgBox(FmtMessage(CustomMessage('AskDeleteData'), [DataDir]),
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
  begin
    DelTree(DataDir, True, True, True);
    DeleteDownloadedModels;
  end;
end;
