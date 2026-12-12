[CmdletBinding()]
param(
    [ValidateSet('all','preflight','fixtures','extraction','multimodal','analysis','moderation','postgres','regression')]
    [string]$Group = 'all',
    [string]$RunId,
    [string]$Resume,
    [switch]$RetryFailed,
    [switch]$ConfirmPostgres,
    [switch]$ConfirmRealAI
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Existing project interpreter not found: $Python. This helper does not install Python or dependencies."
}

# Resolve configured tools only when they are already on PATH. Users may set
# EDUAGENT_FFMPEG/EDUAGENT_FFPROBE/EDUAGENT_TESSERACT to explicit paths.
foreach ($Tool in @(@('EDUAGENT_FFMPEG','ffmpeg'), @('EDUAGENT_FFPROBE','ffprobe'), @('EDUAGENT_TESSERACT','tesseract'))) {
    $VariableName = $Tool[0]
    $CommandName = $Tool[1]
    if (-not [Environment]::GetEnvironmentVariable($VariableName)) {
        $Found = Get-Command $CommandName -ErrorAction SilentlyContinue
        if ($Found) { [Environment]::SetEnvironmentVariable($VariableName, $Found.Source, 'Process') }
    }
}

$env:PYTHONPATH = Join-Path $ProjectRoot 'src'
$env:OLLAMA_NO_CLOUD = '1'
$Arguments = @((Join-Path $ProjectRoot 'scripts\run_full_acceptance.py'), '--group', $Group)
if ($RunId) { $Arguments += @('--run-id', $RunId) }
if ($Resume) { $Arguments += @('--resume', $Resume) }
if ($RetryFailed) { $Arguments += '--retry-failed' }
if ($ConfirmPostgres) { $Arguments += '--confirm-postgres' }
if ($ConfirmRealAI) { $Arguments += '--confirm-real-ai' }

Push-Location $ProjectRoot
try {
    & $Python @Arguments
    $ExitCode = $LASTEXITCODE
    if ($ExitCode -ne 0) { throw "Acceptance runner stopped with exit code $ExitCode. Review results/host_acceptance and resume with the same run_id." }
} finally {
    Pop-Location
}
