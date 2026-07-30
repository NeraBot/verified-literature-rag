#define AppName "Verified Literature RAG"
#define AppPublisher "NeraBot"
#define AppUrl "https://github.com/NeraBot/verified-literature-rag"
#define AppExecutable "VerifiedLiteratureRAG.exe"
#define AppId "{{2ddae4d9-2410-42ad-99ea-be897edee515}"
#define SourceRoot GetEnv("VRAG_INSTALLER_SOURCE")
#define BuildOutput GetEnv("VRAG_INSTALLER_OUTPUT")
#define AppVersion GetEnv("VRAG_INSTALLER_VERSION")

#if SourceRoot == ""
  #error "VRAG_INSTALLER_SOURCE is required"
#endif
#if BuildOutput == ""
  #error "VRAG_INSTALLER_OUTPUT is required"
#endif
#if AppVersion == ""
  #error "VRAG_INSTALLER_VERSION is required"
#endif

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl + "/issues"}
AppUpdatesURL={#AppUrl + "/releases"}
DefaultDirName={localappdata}\Programs\Verified Literature RAG
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir={#BuildOutput}
OutputBaseFilename=VerifiedLiteratureRAG-{#AppVersion}-win-x64-unsigned
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#AppExecutable}
CloseApplications=force
RestartApplications=no
SetupLogging=yes
VersionInfoVersion=0.1.0.3
VersionInfoCompany={#AppPublisher}
VersionInfoDescription={#AppName + " unsigned alpha installer"}
VersionInfoProductName={#AppName}
VersionInfoProductVersion=0.1.0.3

[Files]
Source: "{#SourceRoot}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExecutable}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExecutable}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked
Name: "dockerdesktop"; Description: "Open the official Docker Desktop installer page (required for PDF ingestion)"; GroupDescription: "Local parser prerequisite:"; Check: not IsDockerDesktopInstalled

[Run]
Filename: "https://docs.docker.com/desktop/setup/install/windows-install/"; Description: "Install Docker Desktop for the local GROBID parser"; Flags: shellexec postinstall skipifsilent; Tasks: dockerdesktop; Check: not IsDockerDesktopInstalled
Filename: "{app}\{#AppExecutable}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
function IsDockerDesktopInstalled: Boolean;
begin
  Result :=
    FileExists(ExpandConstant('{pf}\Docker\Docker\Docker Desktop.exe')) or
    FileExists(
      ExpandConstant(
        '{localappdata}\Programs\DockerDesktop\Docker Desktop.exe'
      )
    ) or
    FileExists(
      ExpandConstant(
        '{localappdata}\Programs\Docker\Docker\Docker Desktop.exe'
      )
    );
end;
