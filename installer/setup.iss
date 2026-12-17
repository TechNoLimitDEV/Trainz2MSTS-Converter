#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef SourceDir
  #define SourceDir "dist"
#endif

[Setup]
AppId={{A1E6E7E0-7C1B-4C55-A2A4-8E5E7C3A2D10}
AppName=Trainz2MSTS Converter Launcher
AppVersion={#AppVersion}
AppPublisher=TechNoLimitDEV
AppPublisherURL=https://github.com/TechNoLimitDEV/Trainz2MSTS-Converter
DefaultDirName={localappdata}\Programs\Trainz2MSTS Converter
DefaultGroupName=Trainz2MSTS Converter
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
OutputDir={#SourceDir}
OutputBaseFilename=Trainz2MSTS-Launcher-Setup-Windows-x64
UninstallDisplayName=Trainz2MSTS Converter Launcher
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
Uninstallable=yes

[Files]
Source: "{#SourceDir}\Trainz2MSTS-Launcher.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Trainz2MSTS Converter"; Filename: "{app}\Trainz2MSTS-Launcher.exe"
Name: "{autodesktop}\Trainz2MSTS Converter"; Filename: "{app}\Trainz2MSTS-Launcher.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Дополнительные параметры:"

[Run]
Filename: "{app}\Trainz2MSTS-Launcher.exe"; Description: "Запустить Trainz2MSTS Converter"; Flags: nowait postinstall skipifsilent
