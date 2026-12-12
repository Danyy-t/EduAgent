param([string]$PayloadPath = "offline_payload", [string]$EnvironmentPath = ".venv")

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $projectRoot
$payload = [IO.Path]::GetFullPath((Join-Path $projectRoot $PayloadPath))
$pythonExe = Join-Path $payload 'python\python.exe'
$uvExe = Join-Path $payload 'uv.exe'
$wheelhouse = Join-Path $payload 'wheelhouse'
$requirements = Join-Path $payload 'requirements-runtime.txt'
$manifest = Join-Path $payload 'SHA256SUMS.txt'
$appWheel = Get-ChildItem -LiteralPath $payload -Filter 'eduagent-*.whl' -File -ErrorAction SilentlyContinue | Select-Object -First 1

foreach ($required in @($pythonExe, $uvExe, $wheelhouse, $requirements, $manifest)) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "Offline payload is incomplete: missing '$required'. Setup will not use the network."
    }
}
if (-not $appWheel) { throw 'Offline payload is incomplete: the EduAgent wheel is missing.' }
if (-not [Environment]::Is64BitOperatingSystem) { throw 'EduAgent requires 64-bit Windows.' }

foreach ($line in Get-Content -LiteralPath $manifest) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    if ($line -notmatch '^([0-9A-Fa-f]{64})\s+\*?(.+)$') { throw 'Invalid checksum manifest line.' }
    $expected = $Matches[1].ToLowerInvariant()
    $relative = $Matches[2].TrimStart('\','/')
    $file = [IO.Path]::GetFullPath((Join-Path $payload $relative))
    $payloadPrefix = $payload.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
    if (-not $file.StartsWith($payloadPrefix,[StringComparison]::OrdinalIgnoreCase)) {
        throw 'Checksum path escapes the offline payload.'
    }
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Checksum file is missing: $relative" }
    $actual = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) { throw "Checksum mismatch: $relative" }
}
$pythonVersion = (& $pythonExe -c "import platform,struct; print(platform.python_version() + ' ' + str(struct.calcsize('P')*8))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $pythonVersion -ne '3.12.10 64') {
    throw "Offline runtime must be CPython 3.12.10 x64; found '$pythonVersion'."
}
$target = [IO.Path]::GetFullPath((Join-Path $projectRoot $EnvironmentPath))
$targetPython = Join-Path $target 'Scripts\python.exe'
if (Test-Path -LiteralPath $target) {
    if (-not (Test-Path -LiteralPath $targetPython -PathType Leaf)) {
        throw "The target exists but is not a virtual environment: $target"
    }
    throw 'The target environment already exists. Select a new EnvironmentPath; setup never deletes it.'
}
$drive = [IO.Path]::GetPathRoot($target)
$driveName = $drive.TrimEnd(':\')
$freeBytes = (Get-PSDrive -Name $driveName).Free
Write-Host ("Free space on {0}: {1:N1} GiB" -f $drive, ($freeBytes / 1GB))
if ($null -eq $freeBytes -or $freeBytes -le 0) {
    throw "Windows did not report usable free space for $drive. Offline setup stopped before writing the environment."
}

& $uvExe venv --python $pythonExe $target
if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment from the included Python runtime.' }
& $uvExe pip install --offline --no-index --find-links $wheelhouse --require-hashes --python $targetPython --requirement $requirements
if ($LASTEXITCODE -ne 0) { throw 'Offline dependency installation failed; no network access was enabled.' }
& $uvExe pip install --offline --no-index --find-links $wheelhouse --no-deps --python $targetPython $appWheel.FullName
if ($LASTEXITCODE -ne 0) { throw 'Offline EduAgent wheel installation failed.' }
& $uvExe pip check --python $targetPython --cache-dir (Join-Path $projectRoot '.uv-cache')
if ($LASTEXITCODE -ne 0) { throw 'Installed versions are inconsistent with the bundled runtime requirements.' }
& $targetPython -c "import eduagent, fitz, docx, pptx, openpyxl, PIL, faster_whisper, av, sqlalchemy, psycopg"
if ($LASTEXITCODE -ne 0) { throw 'One or more requested runtime imports failed.' }
Write-Host 'Offline Python environment is ready. This setup did not contact the network.'
