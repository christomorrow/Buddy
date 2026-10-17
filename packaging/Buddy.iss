; Compile with /DBuddyVersion, /DBuddySourceDir and /DBuddyOutputDir.
; Build-Buddy.ps1 obtains the version from buddy/__init__.py.
#ifndef BuddyVersion
  #error BuddyVersion must be supplied by the build script
#endif
#ifndef BuddySourceDir
  #define BuddySourceDir SourcePath + "..\dist\Buddy"
#endif
#ifndef BuddyOutputDir
  #define BuddyOutputDir SourcePath + "..\dist"
#endif

[Setup]
AppId={{B2E34B59-5CF0-4B8C-A6B2-6AE950BB22DA}
AppName=Buddy
AppVersion={#BuddyVersion}
AppVerName=Buddy {#BuddyVersion}
AppPublisher=Buddy
VersionInfoVersion={#BuddyVersion}
VersionInfoProductVersion={#BuddyVersion}
VersionInfoDescription=Buddy Windows Installer
VersionInfoProductName=Buddy
DefaultDirName={localappdata}\Programs\Buddy
DefaultGroupName=Buddy
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#BuddyOutputDir}
OutputBaseFilename=Buddy-{#BuddyVersion}-Windows-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
UninstallDisplayName=Buddy {#BuddyVersion}
UninstallDisplayIcon={app}\Buddy.exe
SetupLogging=yes
CloseApplications=yes
RestartApplications=no
Uninstallable=yes
CreateUninstallRegKey=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#BuddySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Buddy\Buddy"; Filename: "{app}\Buddy.exe"; WorkingDir: "{app}"
Name: "{userprograms}\Buddy\Uninstall Buddy"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Buddy"; Filename: "{app}\Buddy.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\Buddy.exe"; Description: "Launch Buddy"; Flags: nowait postinstall skipifsilent unchecked
