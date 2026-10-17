[CmdletBinding()]
param([switch]$InstallSmoke)

$ErrorActionPreference = 'Stop'
$buddyProjectRoot = Split-Path -Parent $PSScriptRoot
$buddyPython = Join-Path $buddyProjectRoot '.venv\Scripts\python.exe'
$buddyVersion = (& $buddyPython (Join-Path $buddyProjectRoot 'scripts\build_metadata.py') --version).Trim()
if ($LASTEXITCODE -ne 0 -or -not $buddyVersion) { throw 'Could not read the source version.' }
$buddyAppDirectory = Join-Path $buddyProjectRoot 'dist\Buddy'
$buddyApplication = Join-Path $buddyAppDirectory 'Buddy.exe'
$buddySetup = Join-Path $buddyProjectRoot "dist\Buddy-$buddyVersion-Windows-Setup.exe"
$buddyReleaseManifestPath = Join-Path $buddyProjectRoot "dist\Buddy-$buddyVersion-release.json"
$buddyAppManifestPath = Join-Path $buddyAppDirectory 'version.json'
$buddyManifest = Get-Content -LiteralPath $buddyReleaseManifestPath -Raw | ConvertFrom-Json
$buddyAppManifest = Get-Content -LiteralPath $buddyAppManifestPath -Raw | ConvertFrom-Json
if ($buddyManifest.version -ne $buddyVersion -or $buddyAppManifest.version -ne $buddyVersion) { throw 'Source and build manifest versions differ.' }

function Get-BuddyVersionInfo([string]$buddyPath) {
    $buddyInfo = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($buddyPath)
    $buddyNumeric = "$($buddyInfo.FileMajorPart).$($buddyInfo.FileMinorPart).$($buddyInfo.FileBuildPart)"
    if ($buddyNumeric -ne $buddyVersion) { throw "Windows file version differs from source: $buddyPath" }
    return [ordered]@{ file_version=$buddyInfo.FileVersion; product_version=$buddyInfo.ProductVersion; size_bytes=(Get-Item -LiteralPath $buddyPath).Length }
}

$buddyVerification = [ordered]@{
    source_version = $buddyVersion
    application = Get-BuddyVersionInfo $buddyApplication
    setup = Get-BuddyVersionInfo $buddySetup
    manifest_hashes_verified = $true
}
foreach ($buddyArtifact in @(@{name='Buddy/Buddy.exe';path=$buddyApplication}, @{name="Buddy-$buddyVersion-Windows-Setup.exe";path=$buddySetup})) {
    $buddyRecorded = $buddyManifest.artifacts.PSObject.Properties[$buddyArtifact.name].Value
    if (-not $buddyRecorded) { throw "Release manifest is missing $($buddyArtifact.name)." }
    $buddyHash = (Get-FileHash -LiteralPath $buddyArtifact.path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($buddyHash -ne $buddyRecorded.sha256 -or (Get-Item -LiteralPath $buddyArtifact.path).Length -ne $buddyRecorded.size_bytes) { throw "Release integrity check failed: $($buddyArtifact.name)." }
}
$buddyRuntime = Join-Path $buddyAppDirectory 'runtime\ollama'
$buddyRuntimeExe = Join-Path $buddyRuntime 'ollama.exe'
$buddyProvenance = Get-Content -LiteralPath (Join-Path $buddyRuntime 'provenance.json') -Raw | ConvertFrom-Json
$buddyExpectedArchiveHash = '3623e256762ca89bd6fa99b0cc4106401919ce9df926411673e632e3ea287bb5'
if ($buddyProvenance.asset_sha256 -ne $buddyExpectedArchiveHash -or $buddyProvenance.version -ne '0.40.0') { throw 'Bundled runtime provenance differs from the pinned official release.' }
if ((Get-FileHash -LiteralPath $buddyRuntimeExe -Algorithm SHA256).Hash.ToLowerInvariant() -ne $buddyProvenance.executable_sha256) { throw 'Bundled runtime executable hash differs from its verified provenance.' }
if (-not (Test-Path -LiteralPath (Join-Path $buddyRuntime 'LICENSE-Ollama.txt'))) { throw 'Bundled runtime license is missing.' }
$buddyVerification.runtime = [ordered]@{version=$buddyProvenance.version; archive_sha256=$buddyProvenance.asset_sha256; runtime_executable_hash_verified=$true}

if ($InstallSmoke) {
    $buddyUninstallGuid = '{B2E34B59-5CF0-4B8C-A6B2-6AE950BB22DA}_is1'
    $buddyRegistryPaths = @("HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$buddyUninstallGuid", "HKCU:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\$buddyUninstallGuid", "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$buddyUninstallGuid", "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\$buddyUninstallGuid")
    $buddyShortcutPaths = @((Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Buddy'), (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs\Buddy'), (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Buddy.lnk'))
    if (@($buddyRegistryPaths | Where-Object { Test-Path -LiteralPath $_ }).Count -or @($buddyShortcutPaths | Where-Object { Test-Path -LiteralPath $_ }).Count) {
        throw 'A Buddy installation or shortcut already exists. Smoke installation was skipped to avoid overwriting it.'
    }
    $buddyNonce = [Guid]::NewGuid().ToString('N')
    $buddyTarget = Join-Path $buddyProjectRoot ".cache\installer-smoke-$buddyNonce"
    & $buddyPython -c 'from pathlib import Path; import sys; root=Path(sys.argv[1]).resolve(); cache=(root/".cache").resolve(); target=Path(sys.argv[2]).resolve(); assert cache.is_relative_to(root) and target.is_relative_to(cache) and target!=cache and not target.exists(), "Unsafe installer smoke target"' $buddyProjectRoot $buddyTarget
    if ($LASTEXITCODE -ne 0) { throw 'Installer smoke target containment check failed.' }
    $buddyArtifactDirectory = Join-Path $buddyProjectRoot 'artifacts'
    New-Item -ItemType Directory -Path $buddyArtifactDirectory -Force | Out-Null
    $buddyInstallLog = Join-Path $buddyArtifactDirectory "installer-smoke-$buddyNonce-install.log"
    $buddyUninstallLog = Join-Path $buddyArtifactDirectory "installer-smoke-$buddyNonce-uninstall.log"
    $buddyProtectedModels = Join-Path $env:LOCALAPPDATA 'BuddyMVP\models'
    $buddyBeforeModels = @()
    if (Test-Path -LiteralPath $buddyProtectedModels) {
        $buddyBeforeModels = @(Get-ChildItem -LiteralPath $buddyProtectedModels -File -Recurse | ForEach-Object { @{path=$_.FullName;size=$_.Length} })
    }
    $buddySourceInventory = @(Get-ChildItem -LiteralPath $buddyAppDirectory -File -Recurse | ForEach-Object { @{relative=$_.FullName.Substring($buddyAppDirectory.Length + 1);size=$_.Length} })
    $buddyUninstaller = $null
    $buddyRegisteredKey = $null
    try {
        Write-Host 'Installing the actual Setup into an isolated workspace directory; no shortcuts or application launch...'
        $buddyInstallArguments = @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-','/NOICONS','/TASKS=""',"/DIR=`"$buddyTarget`"", "/LOG=`"$buddyInstallLog`"")
        $buddyInstallProcess = Start-Process -FilePath $buddySetup -ArgumentList $buddyInstallArguments -PassThru -Wait -WindowStyle Hidden
        if ($buddyInstallProcess.ExitCode -ne 0) { throw "Installer failed with exit code $($buddyInstallProcess.ExitCode)." }
        $buddyRegisteredKey = @($buddyRegistryPaths | Where-Object { Test-Path -LiteralPath $_ })
        if ($buddyRegisteredKey.Count -ne 1) { throw 'Installer did not create exactly one owned uninstall registration.' }
        $buddyRegisteredKey = $buddyRegisteredKey[0]
        $buddyRegistration = Get-ItemProperty -LiteralPath $buddyRegisteredKey
        $buddyRegisteredTarget = [IO.Path]::GetFullPath($buddyRegistration.InstallLocation).TrimEnd('\')
        if ($buddyRegisteredTarget -ne [IO.Path]::GetFullPath($buddyTarget).TrimEnd('\')) { throw 'Uninstall registration belongs to another installation; it will not be removed.' }
        $buddyUninstaller = Join-Path $buddyTarget 'unins000.exe'
        if (-not (Test-Path -LiteralPath $buddyUninstaller)) { throw 'Installed uninstaller is missing.' }
        if ($buddyRegistration.DisplayVersion -ne $buddyVersion) { throw 'Installed version registration differs from source.' }
        foreach ($buddySourceFile in $buddySourceInventory) {
            $buddyInstalledFile = Join-Path $buddyTarget $buddySourceFile.relative
            if (-not (Test-Path -LiteralPath $buddyInstalledFile -PathType Leaf) -or (Get-Item -LiteralPath $buddyInstalledFile).Length -ne $buddySourceFile.size) { throw "Installed file inventory differs: $($buddySourceFile.relative)" }
        }
        if ((Get-FileHash -LiteralPath (Join-Path $buddyTarget 'Buddy.exe') -Algorithm SHA256).Hash.ToLowerInvariant() -ne $buddyManifest.artifacts.PSObject.Properties['Buddy/Buddy.exe'].Value.sha256) { throw 'Installed Buddy executable differs from the release.' }
        if ((Get-FileHash -LiteralPath (Join-Path $buddyTarget 'runtime\ollama\ollama.exe') -Algorithm SHA256).Hash.ToLowerInvariant() -ne $buddyProvenance.executable_sha256) { throw 'Installed private runtime differs from its verified release.' }
        $buddyVerification.installed = [ordered]@{directory=$buddyTarget; file_count=$buddySourceInventory.Count; registered_version=$buddyRegistration.DisplayVersion; application=(Get-BuddyVersionInfo (Join-Path $buddyTarget 'Buddy.exe')); runtime_present=$true; license_present=(Test-Path -LiteralPath (Join-Path $buddyTarget 'runtime\ollama\LICENSE-Ollama.txt'))}
    } finally {
        if ($buddyUninstaller) {
            $buddyCurrentRegistration = Get-ItemProperty -LiteralPath $buddyRegisteredKey -ErrorAction SilentlyContinue
            if (-not $buddyCurrentRegistration -or [IO.Path]::GetFullPath($buddyCurrentRegistration.InstallLocation).TrimEnd('\') -ne [IO.Path]::GetFullPath($buddyTarget).TrimEnd('\')) { throw 'Test uninstall registration changed; refusing to remove another installation.' }
            Write-Host 'Uninstalling only the isolated test installation...'
            $buddyUninstallProcess = Start-Process -FilePath $buddyUninstaller -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$buddyUninstallLog`"") -PassThru -Wait -WindowStyle Hidden
            if ($buddyUninstallProcess.ExitCode -ne 0) { throw "Test uninstaller failed with exit code $($buddyUninstallProcess.ExitCode)." }
        }
    }
    if (Test-Path -LiteralPath $buddyRegisteredKey) { throw 'The test uninstall registration remains.' }
    if (Test-Path -LiteralPath (Join-Path $buddyTarget 'Buddy.exe')) { throw 'The uninstaller left the application executable behind.' }
    foreach ($buddyModel in $buddyBeforeModels) {
        if (-not (Test-Path -LiteralPath $buddyModel.path -PathType Leaf) -or (Get-Item -LiteralPath $buddyModel.path).Length -ne $buddyModel.size) { throw 'An existing model file changed or disappeared during installer smoke.' }
    }
    if (@($buddyShortcutPaths | Where-Object { Test-Path -LiteralPath $_ }).Count) { throw 'Shortcut-free smoke unexpectedly changed Buddy shortcuts.' }
    $buddyVerification.uninstalled = $true
    $buddyVerification.model_files_preserved = $buddyBeforeModels.Count
    $buddyVerification.shortcuts_unchanged = $true
    $buddyVerification.application_launched = $false
    $buddyVerification.install_log = $buddyInstallLog
    $buddyVerification.uninstall_log = $buddyUninstallLog
    $buddyResultPath = Join-Path $buddyArtifactDirectory "installer-verification-v$buddyVersion.json"
    $buddyVerification | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $buddyResultPath -Encoding UTF8
}
$buddyVerification | ConvertTo-Json -Depth 8
