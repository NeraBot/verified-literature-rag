param(
    [Parameter(Mandatory = $true)]
    [string]$SourceDirectory,
    [Parameter(Mandatory = $true)]
    [string]$OutputDirectory,
    [Parameter(Mandatory = $true)]
    [string]$CertificationId,
    [string]$Revision = "0.9.0",
    [string]$Entrypoint = "grobid-service/bin/grobid-service.bat"
)

$ErrorActionPreference = "Stop"
$source = (Resolve-Path -LiteralPath $SourceDirectory).Path
$output = [System.IO.Path]::GetFullPath($OutputDirectory)
$sourcePrefix = $source.TrimEnd(
    [System.IO.Path]::DirectorySeparatorChar
) + [System.IO.Path]::DirectorySeparatorChar
if (
    $output.StartsWith(
        $sourcePrefix,
        [System.StringComparison]::OrdinalIgnoreCase
    )
) {
    throw "The output directory cannot be inside the source directory."
}
if (Test-Path -LiteralPath $output) {
    throw "Refusing to overwrite existing sidecar staging directory: $output"
}
if ([string]::IsNullOrWhiteSpace($CertificationId)) {
    throw "A parser-fidelity certification ID is required."
}

$required = [ordered]@{
    entrypoint = $Entrypoint
    java = "jre/bin/java.exe"
    config = "grobid-home/config/grobid.yaml"
}
foreach ($item in $required.GetEnumerator()) {
    $path = Join-Path $source $item.Value
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "The staged GROBID source is missing $($item.Key): $path"
    }
}

New-Item -ItemType Directory -Path $output | Out-Null
Get-ChildItem -LiteralPath $source -Force |
    Copy-Item -Destination $output -Recurse -Force

$critical = [ordered]@{}
foreach ($relative in $required.Values) {
    $critical[$relative] = (
        Get-FileHash `
            -Algorithm SHA256 `
            -LiteralPath (Join-Path $output $relative)
    ).Hash.ToLowerInvariant()
}

$manifest = [ordered]@{
    format = "verified-rag-grobid-sidecar-v1"
    version = "0.9.0"
    revision = $Revision
    platform = "windows-x64"
    accuracy_contract = "grobid-0.9.0-full-certified-local-service"
    certified = $true
    certification_id = $CertificationId
    entrypoint = $Entrypoint
    java_home = "jre"
    grobid_home = "grobid-home"
    critical_sha256 = $critical
}
$manifestPath = Join-Path $output "sidecar-manifest.json"
$manifest |
    ConvertTo-Json -Depth 6 |
    Set-Content -LiteralPath $manifestPath -Encoding UTF8

[pscustomobject]@{
    format = $manifest.format
    status = "staged"
    output = $output
    version = $manifest.version
    revision = $manifest.revision
    certification_id = $manifest.certification_id
    manifest_sha256 = (
        Get-FileHash -Algorithm SHA256 -LiteralPath $manifestPath
    ).Hash.ToLowerInvariant()
} | ConvertTo-Json
