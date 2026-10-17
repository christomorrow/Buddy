param(
    [string]$CacheRoot = (Join-Path (Split-Path -Parent $PSScriptRoot) '.cache\build-tools')
)

$ErrorActionPreference = 'Stop'
$buddyInnoVersion = '6.7.3'
$buddyInnoUrl = 'https://github.com/jrsoftware/issrc/releases/download/is-6_7_3/innosetup-6.7.3.exe'
# GitHub's immutable upstream release asset digest, checked 2026-10-06.
$buddyInnoSha256 = '9c73c3bae7ed48d44112a0f48e66742c00090bdb5bef71d9d3c056c66e97b732'
$buddyCacheRoot = [System.IO.Path]::GetFullPath($CacheRoot)
$buddyCompilerDir = Join-Path $buddyCacheRoot "inno-$buddyInnoVersion"
$buddyDownloadDir = Join-Path $buddyCacheRoot 'downloads'
$buddyInstallerPath = Join-Path $buddyDownloadDir "innosetup-$buddyInnoVersion.exe"
$buddyCompilerPath = Join-Path $buddyCompilerDir 'ISCC.exe'
$buddyProvenancePath = Join-Path $buddyCompilerDir 'provenance.json'
New-Item -ItemType Directory -Path $buddyDownloadDir -Force | Out-Null

if (-not (Test-Path -LiteralPath $buddyInstallerPath -PathType Leaf)) {
    Write-Host "Downloading official Inno Setup $buddyInnoVersion to the workspace cache..."
    $buddyPartialPath = "$buddyInstallerPath.download"
    Invoke-WebRequest -Uri $buddyInnoUrl -OutFile $buddyPartialPath -UseBasicParsing
    $buddyDownloadedHash = (Get-FileHash -LiteralPath $buddyPartialPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($buddyDownloadedHash -ne $buddyInnoSha256) {
        throw 'Inno Setup download does not match the pinned official SHA256. It will not be executed.'
    }
    Move-Item -LiteralPath $buddyPartialPath -Destination $buddyInstallerPath -Force
}

$buddyActualHash = (Get-FileHash -LiteralPath $buddyInstallerPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($buddyActualHash -ne $buddyInnoSha256) {
    throw "Cached Inno Setup does not match the pinned SHA256: $buddyInstallerPath"
}
$buddySignature = Get-AuthenticodeSignature -LiteralPath $buddyInstallerPath
if ($buddySignature.Status -ne 'Valid' -or $buddySignature.SignerCertificate.Subject -notmatch '(^|,\s*)CN=Pyrsys B\.V\.(,|$)') {
    throw "The official Inno Setup Authenticode signature is not valid for Pyrsys B.V.: $($buddySignature.Status)"
}

if ((Test-Path -LiteralPath $buddyCompilerPath -PathType Leaf) -and (Test-Path -LiteralPath $buddyProvenancePath -PathType Leaf)) {
    $buddyProvenance = Get-Content -LiteralPath $buddyProvenancePath -Raw | ConvertFrom-Json
    if ($buddyProvenance.sha256 -ne $buddyInnoSha256 -or $buddyProvenance.version -ne $buddyInnoVersion -or @($buddyProvenance.files).Count -eq 0) {
        throw "Inno Setup cache provenance is invalid: $buddyProvenancePath"
    }
    foreach ($buddyCachedFile in $buddyProvenance.files) {
        $buddyCachedFilePath = [System.IO.Path]::GetFullPath((Join-Path $buddyCompilerDir $buddyCachedFile.path))
        if (-not $buddyCachedFilePath.StartsWith($buddyCompilerDir + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw 'Inno Setup cache provenance contains a path outside its compiler directory.'
        }
        if (-not (Test-Path -LiteralPath $buddyCachedFilePath -PathType Leaf) -or (Get-FileHash -LiteralPath $buddyCachedFilePath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $buddyCachedFile.sha256) {
            throw "An Inno Setup compiler file changed after extraction: $($buddyCachedFile.path)"
        }
    }
} else {
    Write-Host 'Extracting the verified compiler in portable mode (no shortcuts, file associations, or uninstall entry)...'
    New-Item -ItemType Directory -Path $buddyCompilerDir -Force | Out-Null
    # Upstream setup.iss and isportable.iss implement /PORTABLE=1 explicitly.
    # /CURRENTUSER prevents UAC; /NOICONS and /TASKS disable shell integration.
    $buddyInnoArguments = @('/PORTABLE=1', '/CURRENTUSER', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/NOICONS', '/TASKS=""', "/DIR=`"$buddyCompilerDir`"")
    $buddyInnoProcess = Start-Process -FilePath $buddyInstallerPath -ArgumentList $buddyInnoArguments -PassThru -Wait -WindowStyle Hidden
    if ($buddyInnoProcess.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $buddyCompilerPath -PathType Leaf)) {
        throw "Portable Inno Setup extraction failed with exit code $($buddyInnoProcess.ExitCode)."
    }
    $buddyCompilerFiles = @(Get-ChildItem -LiteralPath $buddyCompilerDir -File -Recurse | Sort-Object FullName | ForEach-Object {
        [ordered]@{
            path = $_.FullName.Substring($buddyCompilerDir.Length + 1).Replace('\', '/')
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
    $buddyProvenance = [ordered]@{
        name = 'Inno Setup'
        version = $buddyInnoVersion
        source_url = $buddyInnoUrl
        release_url = 'https://github.com/jrsoftware/issrc/releases/tag/is-6_7_3'
        sha256 = $buddyInnoSha256
        verification = 'Pinned immutable upstream release SHA256 and valid Windows Authenticode signature'
        signer = $buddySignature.SignerCertificate.Subject
        signer_thumbprint = $buddySignature.SignerCertificate.Thumbprint
        extraction_mode = 'portable-current-user-workspace-cache'
        files = $buddyCompilerFiles
    }
    $buddyProvenance | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $buddyProvenancePath -Encoding UTF8
}

# Emit only the path on the success stream, so the build can capture it.
Write-Output $buddyCompilerPath
