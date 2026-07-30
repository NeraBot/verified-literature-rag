param(
    [string]$OutputDirectory = "dist",
    [string]$PythonExecutable = "python"
)

$ErrorActionPreference = "Stop"
$workspace = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$output = Join-Path $workspace $OutputDirectory
$work = Join-Path $workspace "tmp\pyinstaller-work"
$spec = Join-Path $workspace "tmp\pyinstaller-spec"
$entry = Join-Path $PSScriptRoot "launcher_entry.py"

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
        Join-Path $workspace "docs\alpha-release-notes-v0.1.0-alpha.1.md"
    ) `
    -Destination (
        Join-Path $output "VerifiedLiteratureRAG\RELEASE_NOTES.md"
    ) `
    -Force
