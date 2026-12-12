param([string]$ProjectRoot = (Join-Path $PSScriptRoot '..'))

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($ProjectRoot)
Set-Location -LiteralPath $root
$env:PYTHONUTF8 = '1'
$env:OLLAMA_NO_CLOUD = '1'
$config = Join-Path $root 'configs\teacher_demo.yaml'
if (-not (Test-Path -LiteralPath $config -PathType Leaf)) { throw "Missing configuration: $config" }
if ([string]::IsNullOrWhiteSpace($env:EDUAGENT_STORAGE_DSN)) {
    throw 'Set EDUAGENT_STORAGE_DSN in the current process/user environment before running the pipeline. The value is not read or displayed.'
}

$env:OLLAMA_HOST = '127.0.0.1:11434'
$ollama = Join-Path $root 'offline_payload\tools\ollama\ollama.exe'
$modelRoot = Join-Path $root 'offline_payload\models\ollama'
$manifestPath = Join-Path $modelRoot 'manifests\registry.ollama.ai\library\qwen3.5\4b'
$tags = $null
try { $tags=Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -Method Get -TimeoutSec 3 }
catch { $tags=$null }

if ($tags) {
    $listener=Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $listener) { throw 'Ollama API answered but the owning loopback process could not be verified. No process was changed.' }
    $server=Get-CimInstance Win32_Process -Filter ("ProcessId = {0}" -f $listener.OwningProcess) -ErrorAction SilentlyContinue
    $expectedOllama=[IO.Path]::GetFullPath($ollama)
    if (-not $server -or -not $server.ExecutablePath -or
        -not ([IO.Path]::GetFullPath($server.ExecutablePath)).Equals($expectedOllama,[StringComparison]::OrdinalIgnoreCase)) {
        throw 'A non-bundled Ollama service already occupies loopback. It was left untouched; EduAgent only uses its bundled Ollama started with OLLAMA_NO_CLOUD=1.'
    }
} else {
    $probe=New-Object System.Net.Sockets.TcpClient
    try {
        $async=$probe.BeginConnect('127.0.0.1',11434,$null,$null)
        $connected=$async.AsyncWaitHandle.WaitOne(400)
        if ($connected -and $probe.Connected) {
            throw 'Port 11434 is occupied but did not answer the Ollama API. The existing process was left untouched.'
        }
    } finally { $probe.Close() }

    if (-not (Test-Path -LiteralPath $ollama -PathType Leaf)) {
        throw 'No loopback Ollama service or included ollama.exe was found. EduAgent never installs or pulls Ollama.'
    }
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw 'The bundled qwen3.5:4b manifest is missing. No model download was attempted.'
    }
    $manifest=Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $digests=@()
    if ($manifest.config.digest) { $digests += $manifest.config.digest }
    foreach ($layer in $manifest.layers) { if ($layer.digest) { $digests += $layer.digest } }
    foreach ($digest in ($digests | Select-Object -Unique)) {
        if ($digest -notmatch '^sha256:([0-9a-fA-F]{64})$') { throw 'The model manifest contains an invalid blob digest.' }
        $blob=Join-Path $modelRoot ('blobs\sha256-' + $Matches[1].ToLowerInvariant())
        if (-not (Test-Path -LiteralPath $blob -PathType Leaf)) { throw "A model blob is missing: $digest. No pull was attempted." }
    }
    $env:OLLAMA_MODELS = $modelRoot
    $ollamaDirectory = Split-Path -Parent $ollama
    $null=Start-Process -FilePath $ollama -ArgumentList 'serve' -WorkingDirectory $ollamaDirectory -WindowStyle Hidden
    for ($attempt=0; $attempt -lt 60; $attempt++) {
        Start-Sleep -Seconds 1
        try { $tags=Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -Method Get -TimeoutSec 2; break }
        catch { $tags=$null }
    }
    if (-not $tags) { throw 'The bundled Ollama process did not become ready within 60 seconds. It was not terminated automatically.' }
}

$foundModel=@($tags.models | Where-Object { $_.name -eq 'qwen3.5:4b' }).Count -gt 0
if (-not $foundModel) { throw 'The loopback Ollama server does not report qwen3.5:4b. EduAgent did not pull a model.' }

$standalone=Join-Path $root 'offline_payload\app\agents\eduagent-sync\eduagent-sync.exe'
$developer=Join-Path $root '.venv\Scripts\eduagent-sync.exe'
Write-Host 'Starting EduAgent sync. The configured source directories are rescanned on every run.'
if (Test-Path -LiteralPath $standalone -PathType Leaf) {
    & $standalone --config $config
} elseif (Test-Path -LiteralPath $developer -PathType Leaf) {
    & $developer --config $config
} else {
    $python=Join-Path $root '.venv\Scripts\python.exe'
    $entrypoint=Join-Path $root 'src\eduagent\entrypoints.py'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or -not (Test-Path -LiteralPath $entrypoint -PathType Leaf)) {
        throw 'The sync command is missing. Use Setup_Offline.cmd for a complete offline payload or scripts\setup.ps1 for Developer installation.'
    }
    $env:PYTHONPATH=Join-Path $root 'src'
    $env:PYTHONUTF8='1'
    & $python -m eduagent.entrypoints sync --config $config
}
$result=$LASTEXITCODE
if ($result -ne 0) { Write-Error "EduAgent sync failed with exit code $result." -ErrorAction Continue }
exit $result
