param(
    [string]$LauncherDirectory = "dist\VerifiedLiteratureRAG",
    [string]$OutputDirectory = "dist\installer",
    [string]$Version = "0.1.0-alpha.4.1",
    [string]$InnoCompiler = ""
)

$ErrorActionPreference = "Stop"
$workspace = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

function Resolve-WorkspacePath {
    param([string]$Path)

    if ([System.IO.Path]::IsPathRooted($Path)) {
        return (Resolve-Path -LiteralPath $Path).Path
    }
    return (Resolve-Path -LiteralPath (Join-Path $workspace $Path)).Path
}

$launcher = Resolve-WorkspacePath -Path $LauncherDirectory
$executable = Join-Path $launcher "VerifiedLiteratureRAG.exe"
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Installer build could not find the launcher: $executable"
}

$compilerCandidates = @()
if (-not [string]::IsNullOrWhiteSpace($InnoCompiler)) {
    $compilerCandidates += $InnoCompiler
}
if (-not [string]::IsNullOrWhiteSpace($env:INNO_SETUP_COMPILER)) {
    $compilerCandidates += $env:INNO_SETUP_COMPILER
}
$compilerCandidates += @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
)
$command = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
if ($null -ne $command) {
    $compilerCandidates += $command.Source
}
$compiler = $compilerCandidates |
    Where-Object {
        -not [string]::IsNullOrWhiteSpace($_) -and
        (Test-Path -LiteralPath $_ -PathType Leaf)
    } |
    Select-Object -First 1
if ($null -eq $compiler) {
    throw (
        "Inno Setup 6 is required. Install JRSoftware.InnoSetup or pass " +
        "-InnoCompiler."
    )
}

$output = if ([System.IO.Path]::IsPathRooted($OutputDirectory)) {
    [System.IO.Path]::GetFullPath($OutputDirectory)
}
else {
    [System.IO.Path]::GetFullPath((Join-Path $workspace $OutputDirectory))
}
New-Item -ItemType Directory -Path $output -Force | Out-Null

$previousSource = $env:VRAG_INSTALLER_SOURCE
$previousOutput = $env:VRAG_INSTALLER_OUTPUT
$previousVersion = $env:VRAG_INSTALLER_VERSION
try {
    $env:VRAG_INSTALLER_SOURCE = $launcher
    $env:VRAG_INSTALLER_OUTPUT = $output
    $env:VRAG_INSTALLER_VERSION = $Version
    & $compiler (Join-Path $PSScriptRoot "VerifiedLiteratureRAG.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup exited with code $LASTEXITCODE."
    }
}
finally {
    $env:VRAG_INSTALLER_SOURCE = $previousSource
    $env:VRAG_INSTALLER_OUTPUT = $previousOutput
    $env:VRAG_INSTALLER_VERSION = $previousVersion
}

$installer = Get-ChildItem -LiteralPath $output -File |
    Where-Object {
        $_.Name -eq "VerifiedLiteratureRAG-$Version-win-x64-unsigned.exe"
    } |
    Select-Object -First 1
if ($null -eq $installer) {
    throw "Inno Setup did not produce the expected unsigned installer."
}
$signature = Get-AuthenticodeSignature -LiteralPath $installer.FullName
if ($signature.Status -ne "NotSigned") {
    throw (
        "Unsigned alpha expected Authenticode status NotSigned, got " +
        "$($signature.Status)."
    )
}
$manifest = [ordered]@{
    format = "verified-literature-rag-windows-installer-v1"
    version = $Version
    platform = "windows-x64"
    signed = $false
    installer = $installer.Name
    installer_sha256 = (
        Get-FileHash -LiteralPath $installer.FullName -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    launcher_sha256 = (
        Get-FileHash -LiteralPath $executable -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    docker_desktop_required = $true
    docker_installation_user_consent_required = $true
    grobid_runtime = "managed-docker"
    grobid_docker_image = (
        "grobid/grobid:0.9.0-full@" +
        "sha256:52774a8375b30a9bd541936964b48600c65afdb2e9120ae4764322478ab0ca0d"
    )
    grobid_image_bundled = $false
    grobid_image_downloaded_on_first_setup = $true
}
$manifestPath = Join-Path $output "installer-manifest.json"
$manifest |
    ConvertTo-Json -Depth 5 |
    Set-Content -LiteralPath $manifestPath -Encoding UTF8
$manifest | ConvertTo-Json -Depth 5
