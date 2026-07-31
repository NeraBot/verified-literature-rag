param(
    [string]$LauncherDirectory = "dist\VerifiedLiteratureRAG",
    [string]$OutputReport = "artifacts\clean-windows-validation.json",
    [int]$Port = 8765,
    [string]$PythonExecutable = "python",
    [switch]$RequireGrobidParse,
    [switch]$RequireColdGrobid,
    [string]$IngestionPdf,
    [int]$GrobidSetupTimeoutSeconds = 2400,
    [int]$ParseTimeoutSeconds = 900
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
if ($RequireColdGrobid -and -not $RequireGrobidParse) {
    throw "-RequireColdGrobid requires -RequireGrobidParse."
}
if ($RequireGrobidParse -and [string]::IsNullOrWhiteSpace($IngestionPdf)) {
    throw "-RequireGrobidParse requires -IngestionPdf with a real test paper."
}
$ingestionPdfPath = $null
if ($RequireGrobidParse) {
    $ingestionPdfPath = (Resolve-Path -LiteralPath $IngestionPdf).Path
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
        "--no-browser --port $Port --poll-seconds " +
        $(if ($RequireGrobidParse) { "1" } else { "60" }) +
        " --data-dir " +
        '"' + $DataPath + '"'
    )
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    # Do not redirect output unless it is actively drained. A real hybrid
    # parse can fill the anonymous pipe buffer and block the frozen server,
    # making a completed I1-I6 run appear unresponsive to the validator.
    $startInfo.RedirectStandardOutput = $false
    $startInfo.RedirectStandardError = $false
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
$grobidParseRun = $null
$grobidParsePassed = $false
$grobidParseTerminalStatus = "not_run"
$grobidSetupPollFailureCount = 0
$grobidParsePollFailureCount = 0
$grobidLastPollError = $null
try {
    $first = Start-Launcher -DataPath $dataDirectory
    $firstHealth = Wait-ForHealth
    if ($firstHealth.schema_version -ne 22) {
        throw "Expected schema 22, got $($firstHealth.schema_version)"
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

    if ($RequireGrobidParse) {
        if ($RequireColdGrobid -and [bool]$grobidDependency.installed) {
            throw (
                "Cold GROBID validation requires a machine without the pinned " +
                "image already installed."
            )
        }
        Invoke-RestMethod `
            -Method Post `
            -Uri "http://127.0.0.1:$Port/api/setup/dependencies/grobid/start" `
            -TimeoutSec 30 |
            Out-Null
        $setupDeadline = (Get-Date).AddSeconds(
            $GrobidSetupTimeoutSeconds
        )
        $setupStatus = $null
        $startedGrobid = $null
        while ((Get-Date) -lt $setupDeadline) {
            try {
                $setupStatus = Invoke-RestMethod `
                    -Uri "http://127.0.0.1:$Port/api/setup/dependencies" `
                    -TimeoutSec 10
                $grobidLastPollError = $null
            }
            catch {
                $grobidSetupPollFailureCount += 1
                $grobidLastPollError = $_.Exception.Message
                Start-Sleep -Seconds 2
                continue
            }
            $setupOperation = $setupStatus.operations.grobid
            $startedGrobid = $setupStatus.dependencies |
                Where-Object { $_.dependency_id -eq "grobid" } |
                Select-Object -First 1
            if ($setupOperation.state -eq "failed") {
                throw (
                    "Pinned GROBID setup failed during " +
                    "$($setupOperation.phase_label): " +
                    "$($setupOperation.phase_detail)"
                )
            }
            if (
                $setupOperation.state -eq "ready" -and
                $null -ne $startedGrobid -and
                [bool]$startedGrobid.reachable -and
                [bool]$startedGrobid.managed
            ) {
                break
            }
            Start-Sleep -Seconds 2
        }
        if (
            $null -eq $setupStatus -or
            $setupStatus.operations.grobid.state -ne "ready" -or
            $null -eq $startedGrobid -or
            -not [bool]$startedGrobid.reachable -or
            -not [bool]$startedGrobid.managed
        ) {
            throw (
                "Pinned GROBID did not pass managed full-text readiness " +
                "inside the $GrobidSetupTimeoutSeconds-second limit. " +
                "Last phase: $($setupStatus.operations.grobid.phase_label)."
            )
        }

        $parseUploadJson = & curl.exe `
            --silent `
            --show-error `
            --fail-with-body `
            -X POST `
            -F "file=@$ingestionPdfPath;type=application/pdf" `
            -F "title=Cold GROBID first-parse validation" `
            "http://127.0.0.1:$Port/api/uploads"
        if ($LASTEXITCODE -ne 0) {
            throw "Cold GROBID validation upload failed: $parseUploadJson"
        }
        $parseUpload = $parseUploadJson | ConvertFrom-Json
        $grobidParseRun = $parseUpload.run_id
        $parseDeadline = (Get-Date).AddSeconds($ParseTimeoutSeconds)
        while ((Get-Date) -lt $parseDeadline) {
            try {
                $parseDetail = Invoke-RestMethod `
                    -Uri "http://127.0.0.1:$Port/api/runs/$grobidParseRun" `
                    -TimeoutSec 10
                $grobidLastPollError = $null
            }
            catch {
                $grobidParsePollFailureCount += 1
                $grobidLastPollError = $_.Exception.Message
                Start-Sleep -Seconds 2
                continue
            }
            $parseRun = $parseDetail.run
            if ($parseRun.status -eq "failed") {
                throw (
                    "Cold first parse failed with $($parseRun.error_code): " +
                    $parseRun.error_message
                )
            }
            if (
                $parseRun.current_step -ne "I1_parse" -or
                $parseRun.status -eq "active"
            ) {
                $grobidParsePassed = $true
                $grobidParseTerminalStatus = $parseRun.status
                break
            }
            Start-Sleep -Seconds 1
        }
        if (-not $grobidParsePassed) {
            throw (
                "Cold first parse did not complete inside the " +
                "$ParseTimeoutSeconds-second limit."
            )
        }
        if ($parseRun.status -ne "active") {
            Invoke-RestMethod `
                -Method Post `
                -Uri "http://127.0.0.1:$Port/api/runs/$grobidParseRun/cancel" `
                -TimeoutSec 10 |
                Out-Null
        }
    }

    $reportStatus = if ($RequireGrobidParse) {
        "passed"
    }
    else {
        "packaging_passed_ingestion_not_run"
    }
    $certificationScope = if ($RequireGrobidParse) {
        "packaging_and_real_grobid_first_parse"
    }
    else {
        "packaging_lifecycle_only"
    }
    $ingestionPdfSha256 = if ($RequireGrobidParse) {
        (
            Get-FileHash `
                -LiteralPath $ingestionPdfPath `
                -Algorithm SHA256
        ).Hash.ToLowerInvariant()
    }
    else {
        $null
    }
    $report = [ordered]@{
        format = "verified-rag-clean-windows-validation-v2"
        status = $reportStatus
        certification_scope = $certificationScope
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
        grobid_parse_required = [bool]$RequireGrobidParse
        cold_grobid_required = [bool]$RequireColdGrobid
        grobid_parse_run_id = $grobidParseRun
        grobid_parse_passed = $grobidParsePassed
        grobid_parse_terminal_status = $grobidParseTerminalStatus
        grobid_setup_poll_failure_count = $grobidSetupPollFailureCount
        grobid_parse_poll_failure_count = $grobidParsePollFailureCount
        grobid_last_poll_error = $grobidLastPollError
        ingestion_pdf_sha256 = $ingestionPdfSha256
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
