[CmdletBinding()]
param(
    [switch]$SkipInstaller,
    [switch]$SkipDependencyInstall
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$buddyPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $buddyPython)) { throw 'Run Start Buddy.cmd once to set up the environment.' }
if (-not $SkipDependencyInstall) {
    & $buddyPython -m pip install --no-cache-dir 'pyinstaller>=6,<7'
    if ($LASTEXITCODE -ne 0) { throw 'Could not install PyInstaller.' }
}
$buddyVersion = (& $buddyPython scripts/build_metadata.py --version).Trim()
if ($LASTEXITCODE -ne 0 -or -not $buddyVersion) { throw 'Could not read the Buddy source version.' }
& $buddyPython scripts/fetch_ollama_runtime.py
if ($LASTEXITCODE -ne 0) { throw 'Could not fetch and verify the bundled local runtime.' }
$buddyRuntimeSource = Join-Path $PSScriptRoot '.cache\runtime\ollama'
$buddyRuntimeProvenance = Join-Path $buddyRuntimeSource 'provenance.json'
$buddyDistPath = Join-Path $PSScriptRoot 'dist\Buddy'
# PyInstaller replaces these directories. Check their resolved paths before
# allowing that recursive operation; every output must stay in this workspace.
& $buddyPython -c 'from pathlib import Path; root=Path.cwd().resolve(); paths=[root/"build",root/"dist"]; assert all(p.resolve().is_relative_to(root) and p.resolve()!=root for p in paths), "Build paths escaped the workspace"'
if ($LASTEXITCODE -ne 0) { throw 'Build output containment check failed.' }
& $buddyPython scripts/build_metadata.py --version-file build/Buddy.version.txt
if ($LASTEXITCODE -ne 0) { throw 'Could not create Windows executable version metadata.' }
$buddyCompilerPath = $null
if (-not $SkipInstaller) {
    $buddyCompilerPath = & (Join-Path $PSScriptRoot 'packaging\Get-InnoCompiler.ps1')
    if (-not (Test-Path -LiteralPath $buddyCompilerPath -PathType Leaf)) { throw 'Could not prepare the verified portable installer compiler.' }
}
$buddyBuildOriginalPath = $env:PATH
$buddyPythonBase = & $buddyPython -c 'import sys; print(sys.base_prefix)'
try {
    # Other tools can add Poppler/ICU directories to PATH. Qt uses Windows ICU;
    # collecting an unrelated icuuc.dll makes the packaged UI fail to import.
    $env:PATH = @((Join-Path $PSScriptRoot '.venv\Scripts'), $buddyPythonBase,
                 (Join-Path $env:SystemRoot 'System32'), $env:SystemRoot) -join ';'
    & $buddyPython -m PyInstaller --clean --noconfirm --onedir --windowed --name Buddy --version-file build/Buddy.version.txt --collect-data faster_whisper --collect-data certifi --copy-metadata hf-xet --collect-all ctranslate2 --hidden-import sounddevice --hidden-import win32com.client --hidden-import win32timezone --hidden-import comtypes.stream run_buddy.py
    if ($LASTEXITCODE -ne 0) { throw 'Packaging failed.' }
} finally {
    $env:PATH = $buddyBuildOriginalPath
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'README.md') -Destination (Join-Path $buddyDistPath 'README.md')
$buddyRuntimeDestination = Join-Path $buddyDistPath 'runtime'
New-Item -ItemType Directory -Path $buddyRuntimeDestination -Force | Out-Null
Copy-Item -LiteralPath $buddyRuntimeSource -Destination $buddyRuntimeDestination -Recurse -Force
$buddyMetadataArgs = @('scripts/build_metadata.py', '--manifest', (Join-Path $buddyDistPath 'version.json'), '--runtime-provenance', $buddyRuntimeProvenance)
if ($buddyCompilerPath) {
    $buddyMetadataArgs += @('--compiler-provenance', (Join-Path $PSScriptRoot '.cache\build-tools\inno-6.7.3\provenance.json'))
}
& $buddyPython @buddyMetadataArgs
if ($LASTEXITCODE -ne 0) { throw 'Could not write application build provenance.' }
if (-not $SkipInstaller) {
    & $buddyCompilerPath /Qp "/DBuddyVersion=$buddyVersion" "/DBuddySourceDir=$buddyDistPath" "/DBuddyOutputDir=$(Join-Path $PSScriptRoot 'dist')" (Join-Path $PSScriptRoot 'packaging\Buddy.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Windows installer compilation failed.' }
    $buddyMetadataArgs[2] = Join-Path $PSScriptRoot "dist\Buddy-$buddyVersion-release.json"
    $buddyMetadataArgs += @('--release-dir', (Join-Path $PSScriptRoot 'dist'))
    & $buddyPython @buddyMetadataArgs
    if ($LASTEXITCODE -ne 0) { throw 'Could not write installer integrity metadata.' }
    Write-Host "Built dist\Buddy-$buddyVersion-Windows-Setup.exe with the private Ollama runtime."
}
Write-Host "Built Buddy $buddyVersion at dist\Buddy\Buddy.exe. Keep the entire portable Buddy folder together."
