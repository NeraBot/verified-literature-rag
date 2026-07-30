param(
    [string]$OutputDirectory = "dist",
    [string]$PythonExecutable = "python",
    [string]$GrobidSidecarDirectory = ""
)

$ErrorActionPreference = "Stop"
$workspace = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$output = Join-Path $workspace $OutputDirectory
$work = Join-Path $workspace "tmp\pyinstaller-work"
$spec = Join-Path $workspace "tmp\pyinstaller-spec"
$entry = Join-Path $PSScriptRoot "launcher_entry.py"
$sidecarSource = $null

if (-not [string]::IsNullOrWhiteSpace($GrobidSidecarDirectory)) {
    $sidecarSource = (
        Resolve-Path -LiteralPath $GrobidSidecarDirectory
    ).Path
    $manifestPath = Join-Path $sidecarSource "sidecar-manifest.json"
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "The GROBID sidecar manifest is missing: $manifestPath"
    }
    $manifest = Get-Content -Raw -LiteralPath $manifestPath |
        ConvertFrom-Json
    if (
        $manifest.format -ne "verified-rag-grobid-sidecar-v1" -or
        $manifest.version -ne "0.9.0" -or
        $manifest.revision -ne "0.9.0" -or
        $manifest.platform -ne "windows-x64" -or
        $manifest.accuracy_contract -ne (
            "grobid-0.9.0-full-certified-local-service"
        ) -or
        $manifest.certified -ne $true -or
        [string]::IsNullOrWhiteSpace($manifest.certification_id) -or
        $null -eq $manifest.critical_sha256
    ) {
        throw "The supplied GROBID sidecar is not fidelity-certified."
    }
    $sidecarSourcePrefix = $sidecarSource.TrimEnd(
        [System.IO.Path]::DirectorySeparatorChar
    ) + [System.IO.Path]::DirectorySeparatorChar
    foreach ($property in $manifest.critical_sha256.PSObject.Properties) {
        $relative = [string]$property.Name
        $expectedHash = ([string]$property.Value).ToLowerInvariant()
        $artifactPath = [System.IO.Path]::GetFullPath(
            (Join-Path $sidecarSource $relative)
        )
        if (
            -not $artifactPath.StartsWith(
                $sidecarSourcePrefix,
                [System.StringComparison]::OrdinalIgnoreCase
            ) -or
            -not (Test-Path -LiteralPath $artifactPath -PathType Leaf)
        ) {
            throw "A critical GROBID sidecar artifact is invalid: $relative"
        }
        $actualHash = (
            Get-FileHash -Algorithm SHA256 -LiteralPath $artifactPath
        ).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "GROBID sidecar checksum mismatch: $relative"
        }
    }
}

& $PythonExecutable -m PyInstaller `
    --noconfirm `
    --clean `
    --name VerifiedLiteratureRAG `
    --onedir `
    --console `
    --paths (Join-Path $workspace "src") `
    --collect-data verified_rag `
    --hidden-import verified_rag.docling_worker `
    --hidden-import verified_rag.pdf_probe `
    --hidden-import verified_rag.pdf_render `
    --exclude-module docling `
    --exclude-module docling_core `
    --exclude-module cv2 `
    --exclude-module matplotlib `
    --exclude-module openpyxl `
    --exclude-module scipy `
    --exclude-module sentence_transformers `
    --exclude-module sklearn `
    --exclude-module tensorflow `
    --exclude-module torch `
    --exclude-module torchvision `
    --exclude-module transformers `
    --exclude-module pytest `
    --distpath $output `
    --workpath $work `
    --specpath $spec `
    $entry

$executable = Join-Path $output "VerifiedLiteratureRAG\VerifiedLiteratureRAG.exe"
if (-not (Test-Path -LiteralPath $executable)) {
    throw "Launcher build did not produce $executable"
}

& $executable --help

Copy-Item `
    -LiteralPath (Join-Path $PSScriptRoot "README.txt") `
    -Destination (Join-Path $output "VerifiedLiteratureRAG\README.txt") `
    -Force
Copy-Item `
    -LiteralPath (
        Join-Path $workspace "docs\alpha-release-notes-v0.1.0-alpha.2.md"
    ) `
    -Destination (
        Join-Path $output "VerifiedLiteratureRAG\RELEASE_NOTES.md"
    ) `
    -Force
New-Item `
    -ItemType Directory `
    -Path (Join-Path $output "VerifiedLiteratureRAG\runtime") `
    -Force |
    Out-Null
Copy-Item `
    -LiteralPath (Join-Path $workspace "compose.yaml") `
    -Destination (
        Join-Path $output "VerifiedLiteratureRAG\runtime\grobid-compose.yaml"
    ) `
    -Force

if ($null -ne $sidecarSource) {
    $sidecarDestination = Join-Path (
        $output
    ) "VerifiedLiteratureRAG\runtime\grobid"
    New-Item -ItemType Directory -Path $sidecarDestination -Force |
        Out-Null
    Get-ChildItem -LiteralPath $sidecarSource -Force |
        Copy-Item -Destination $sidecarDestination -Recurse -Force
}
