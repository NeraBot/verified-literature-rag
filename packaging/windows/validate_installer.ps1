param(
    [Parameter(Mandatory = $true)]
    [string]$Installer,
    [string]$OutputReport = "artifacts\clean-windows-installer-validation.json",
    [int]$Port = 8875,
    [string]$PythonExecutable = "python",
    [switch]$RequireGrobidParse,
    [switch]$RequireColdGrobid,
    [string]$IngestionPdf
)

$ErrorActionPreference = "Stop"
$workspace = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$installerPath = (Resolve-Path -LiteralPath $Installer).Path
# Keep the isolated root deliberately short. PyTorch ships deeply nested license
# paths that otherwise exceed Windows' legacy MAX_PATH limit during extraction.
$validationRoot = Join-Path $env:TEMP (
    "vri-" + [guid]::NewGuid().ToString("N").Substring(0, 8)
)
$installDirectory = Join-Path $validationRoot "application"
$innoLog = Join-Path $validationRoot "installer.log"
$cleanReport = Join-Path $validationRoot "launcher-validation.json"
New-Item -ItemType Directory -Path $validationRoot | Out-Null

function Invoke-CheckedProcess {
    param(
        [string]$FilePath,
        [string[]]$ArgumentList
    )

    $process = Start-Process `
        -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -Wait `
        -PassThru `
        -WindowStyle Hidden
    if ($process.ExitCode -ne 0) {
        throw "$FilePath exited with code $($process.ExitCode)."
    }
}

$uninstaller = Join-Path $installDirectory "unins000.exe"
try {
    Invoke-CheckedProcess `
        -FilePath $installerPath `
        -ArgumentList @(
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CURRENTUSER",
            "/DIR=$installDirectory",
            "/LOG=$innoLog"
        )
    $executable = Join-Path $installDirectory "VerifiedLiteratureRAG.exe"
    if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
        throw "The installed launcher is missing: $executable"
    }
    if (-not (Test-Path -LiteralPath $uninstaller -PathType Leaf)) {
        throw "The installer did not register an uninstaller."
    }

    & (Join-Path $PSScriptRoot "validate_clean_install.ps1") `
        -LauncherDirectory $installDirectory `
        -OutputReport $cleanReport `
        -Port $Port `
        -PythonExecutable $PythonExecutable `
        -RequireGrobidParse:$RequireGrobidParse `
        -RequireColdGrobid:$RequireColdGrobid `
        -IngestionPdf $IngestionPdf
    if ($LASTEXITCODE -ne 0) {
        throw "Installed launcher validation failed."
    }
    $launcherValidation = Get-Content -Raw -LiteralPath $cleanReport |
        ConvertFrom-Json

    Invoke-CheckedProcess `
        -FilePath $uninstaller `
        -ArgumentList @(
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART"
        )
    if (Test-Path -LiteralPath $executable) {
        throw "Uninstall left the application executable behind."
    }

    $report = [ordered]@{
        format = "verified-rag-clean-windows-installer-validation-v1"
        status = "passed"
        installer_sha256 = (
            Get-FileHash -LiteralPath $installerPath -Algorithm SHA256
        ).Hash.ToLowerInvariant()
        installation_scope = "current-user"
        silent_install = $true
        launcher_validation_status = $launcherValidation.status
        launcher_certification_scope = (
            $launcherValidation.certification_scope
        )
        grobid_parse_required = [bool](
            $launcherValidation.grobid_parse_required
        )
        cold_grobid_required = [bool](
            $launcherValidation.cold_grobid_required
        )
        grobid_parse_passed = [bool](
            $launcherValidation.grobid_parse_passed
        )
        schema_version = $launcherValidation.schema_version
        local_only = [bool]$launcherValidation.local_only
        docker_desktop_required = $true
        docker_desktop_installed = [bool](
            $launcherValidation.docker_desktop_installed
        )
        docker_engine_reachable = [bool](
            $launcherValidation.docker_engine_reachable
        )
        managed_grobid_image_installed = [bool](
            $launcherValidation.managed_grobid_image_installed
        )
        uninstall_passed = $true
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
        ConvertTo-Json -Depth 5 |
        Set-Content -LiteralPath $reportPath -Encoding UTF8
    $report | ConvertTo-Json -Depth 5
}
finally {
    if (Test-Path -LiteralPath $uninstaller -PathType Leaf) {
        try {
            Invoke-CheckedProcess `
                -FilePath $uninstaller `
                -ArgumentList @(
                    "/VERYSILENT",
                    "/SUPPRESSMSGBOXES",
                    "/NORESTART"
                )
        }
        catch {
            Write-Warning "Validation cleanup could not run the uninstaller: $_"
        }
    }
}
