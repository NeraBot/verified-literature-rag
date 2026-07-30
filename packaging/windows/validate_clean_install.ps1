param(
    [string]$LauncherDirectory = "dist\VerifiedLiteratureRAG",
    [string]$OutputReport = "artifacts\clean-windows-validation.json",
    [int]$Port = 8765,
    [string]$PythonExecutable = "python"
)

$ErrorActionPreference = "Stop"
$workspace = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$launcherCandidate = if (
    [System.IO.Path]::IsPathRooted($LauncherDirectory)
) {
    $LauncherDirectory
}
else {
    Join-Path $workspace $LauncherDirectory
}
$launcherRoot = (Resolve-Path -LiteralPath $launcherCandidate).Path
$executable = Join-Path $launcherRoot "VerifiedLiteratureRAG.exe"
if (-not (Test-Path -LiteralPath $executable)) {
    throw "Clean validation could not find $executable"
}

$validationRoot = Join-Path $env:TEMP (
    "vrc-" + [guid]::NewGuid().ToString("N").Substring(0, 8)
)
$dataDirectory = Join-Path $validationRoot "data"
$pdfPath = Join-Path $validationRoot "clean-validation.pdf"
New-Item -ItemType Directory -Path $validationRoot | Out-Null

# Build a valid one-page PDF without relying on a machine-wide Python package.
# A clean installer test must depend only on Windows and the installed artifact.
$pdfEncoding = [System.Text.Encoding]::ASCII
$pdfBody = "%PDF-1.4`n"
$pdfOffsets = @()
$pdfObjects = @(
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
    "<< /Length 0 >>`nstream`n`nendstream"
)
for ($index = 0; $index -lt $pdfObjects.Count; $index++) {
    $pdfOffsets += $pdfEncoding.GetByteCount($pdfBody)
    $objectNumber = $index + 1
    $pdfBody += "$objectNumber 0 obj`n$($pdfObjects[$index])`nendobj`n"
}
$xrefOffset = $pdfEncoding.GetByteCount($pdfBody)
$pdfBody += "xref`n0 5`n0000000000 65535 f `n"
foreach ($offset in $pdfOffsets) {
    $pdfBody += ("{0:D10} 00000 n `n" -f $offset)
}
$pdfBody += (
    "trailer`n<< /Size 5 /Root 1 0 R >>`nstartxref`n" +
    "$xrefOffset`n%%EOF`n"
)
[System.IO.File]::WriteAllBytes($pdfPath, $pdfEncoding.GetBytes($pdfBody))
if (-not (Test-Path -LiteralPath $pdfPath)) {
    throw "Could not create the clean validation PDF"
}

function Start-Launcher {
    param([string]$DataPath)

    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $executable
    $startInfo.Arguments = (
        "--no-browser --port $Port --poll-seconds 60 --data-dir " +
        '"' + $DataPath + '"'
    )
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    return [System.Diagnostics.Process]::Start($startInfo)
}

function Wait-ForHealth {
    for ($attempt = 0; $attempt -lt 80; $attempt++) {
        try {
            $health = Invoke-RestMethod `
                -Uri "http://127.0.0.1:$Port/api/health" `
                -TimeoutSec 1
            if ($health.status -eq "ok") {
                return $health
            }
        }
        catch {
            Start-Sleep -Milliseconds 250
        }
    }
    throw "Packaged application did not become healthy"
}

function Stop-Launcher {
    param([System.Diagnostics.Process]$Process)

    if (-not $Process.HasExited) {
        $Process.Kill()
    }
    $Process.WaitForExit()
}

$first = $null
$second = $null
try {
    $first = Start-Launcher -DataPath $dataDirectory
    $firstHealth = Wait-ForHealth
    if ($firstHealth.schema_version -ne 21) {
        throw "Expected schema 21, got $($firstHealth.schema_version)"
    }

    $setup = Invoke-RestMethod `
        -Uri "http://127.0.0.1:$Port/api/setup/dependencies" `
        -TimeoutSec 5
    if ($setup.format -ne "verified-rag-dependency-bootstrap-v1") {
        throw "Dependency bootstrap returned an unexpected format"
    }
    if ($setup.managed_docker_grobid_supported -ne $true) {
        throw "Managed Docker GROBID support is not active"
    }
    $dockerDependency = $setup.dependencies |
        Where-Object { $_.dependency_id -eq "docker" } |
        Select-Object -First 1
    if ($null -eq $dockerDependency) {
        throw "Dependency bootstrap did not report Docker Desktop"
    }
    $grobidDependency = $setup.dependencies |
        Where-Object { $_.dependency_id -eq "grobid" } |
        Select-Object -First 1
    if ($null -eq $grobidDependency) {
        throw "Dependency bootstrap did not report GROBID"
    }

    $uploadJson = & curl.exe `
        --silent `
        --show-error `
        --fail-with-body `
        -X POST `
        -F "file=@$pdfPath;type=application/pdf" `
        -F "title=Clean Windows validation" `
        "http://127.0.0.1:$Port/api/uploads"
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged PDF upload failed: $uploadJson"
    }
    $upload = $uploadJson | ConvertFrom-Json
    if ($upload.status -ne "queued" -or $upload.current_step -ne "I1_parse") {
        throw "Packaged upload did not create an I1_parse run"
    }

    $cancelled = Invoke-RestMethod `
        -Method Post `
        -Uri "http://127.0.0.1:$Port/api/runs/$($upload.run_id)/cancel" `
        -TimeoutSec 5
    if ($cancelled.status -ne "cancelled") {
        throw "Packaged run could not be cancelled"
    }
    Stop-Launcher -Process $first
    $first = $null

    $second = Start-Launcher -DataPath $dataDirectory
    $secondHealth = Wait-ForHealth
    $restarted = Invoke-RestMethod `
        -Uri "http://127.0.0.1:$Port/api/runs/$($upload.run_id)" `
        -TimeoutSec 5
    if ($restarted.run.status -ne "cancelled") {
        throw "Cancelled run was not durable across restart"
    }
    $resumed = Invoke-RestMethod `
        -Method Post `
        -Uri "http://127.0.0.1:$Port/api/runs/$($upload.run_id)/resume" `
        -TimeoutSec 5
    if ($resumed.status -ne "queued") {
        throw "Cancelled run could not be resumed after restart"
    }
    Invoke-RestMethod `
        -Method Post `
        -Uri "http://127.0.0.1:$Port/api/runs/$($upload.run_id)/cancel" `
        -TimeoutSec 5 |
        Out-Null

    $report = [ordered]@{
        format = "verified-rag-clean-windows-validation-v1"
        status = "passed"
        launcher_sha256 = (
            Get-FileHash -LiteralPath $executable -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        schema_version = $secondHealth.schema_version
        dependency_bootstrap_format = $setup.format
        dependency_ready = [bool]$setup.ready
        dependency_blockers = @($setup.blockers)
        docker_desktop_required = $true
        docker_desktop_installed = [bool]$dockerDependency.installed
        docker_engine_reachable = [bool]$dockerDependency.reachable
        docker_engine_version = $dockerDependency.version
        managed_docker_grobid_supported = (
            [bool]$setup.managed_docker_grobid_supported
        )
        grobid_docker_image = $setup.grobid_docker_image
        managed_grobid_image_installed = (
            [bool]$grobidDependency.managed_installation
        )
        managed_grobid_container_running = [bool]$grobidDependency.managed
        grobid_ownership = $grobidDependency.ownership
        upload_status = $upload.status
        upload_page_count = $upload.page_count
        run_id = $upload.run_id
        restart_status = $restarted.run.status
        resume_status = $resumed.status
        local_only = [bool]$setup.local_only
    }
    $reportPath = if ([System.IO.Path]::IsPathRooted($OutputReport)) {
        [System.IO.Path]::GetFullPath($OutputReport)
    }
    else {
        [System.IO.Path]::GetFullPath((Join-Path $workspace $OutputReport))
    }
    New-Item -ItemType Directory -Path (Split-Path $reportPath) -Force |
        Out-Null
    $report |
        ConvertTo-Json -Depth 6 |
        Set-Content -LiteralPath $reportPath
    $report | ConvertTo-Json -Depth 6
}
finally {
    if ($null -ne $first) {
        Stop-Launcher -Process $first
    }
    if ($null -ne $second) {
        Stop-Launcher -Process $second
    }
}
