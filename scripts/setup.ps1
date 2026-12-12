param(
    [switch]$WithTests,
    [string]$EnvironmentPath = ".venv"
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $projectRoot

if (-not [Environment]::Is64BitOperatingSystem) {
    throw 'EduAgent requires 64-bit Windows.'
}
$uvCommand = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCommand) {
    throw 'uv is not available. Install uv before running Developer setup; this script does not download tools.'
}
$uvCache = Join-Path $projectRoot '.uv-cache'
$pythonExe = (& $uvCommand.Source python find 3.12.10 --no-managed-python --no-python-downloads --cache-dir $uvCache 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "Could not locate installed CPython 3.12.10. Install it first; uv downloads are disabled in this step. Details: $pythonExe"
}
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    throw "uv returned a missing Python interpreter path: $pythonExe"
}
$pythonVersion = (& $pythonExe -c "import platform,struct; print(platform.python_version() + ' ' + str(struct.calcsize('P')*8))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $pythonVersion -ne '3.12.10 64') {
    throw "Expected CPython 3.12.10 x64; found '$pythonVersion'."
}
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    throw "Python launcher returned a missing interpreter path: $pythonExe"
}

$target = [IO.Path]::GetFullPath((Join-Path $projectRoot $EnvironmentPath))
$projectPrefix = $projectRoot.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
if (-not $target.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'EnvironmentPath must stay inside the project directory.'
}
$targetPython = Join-Path $target 'Scripts\python.exe'
if (Test-Path -LiteralPath $target) {
    if (-not (Test-Path -LiteralPath $targetPython -PathType Leaf)) {
        throw "The target exists but is not an EduAgent virtual environment: $target"
    }
    $targetVersion = (& $targetPython -c "import platform,struct; print(platform.python_version() + ' ' + str(struct.calcsize('P')*8))" 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $targetVersion -ne '3.12.10 64') {
        throw "The existing environment uses '$targetVersion'; it was not overwritten. Choose another EnvironmentPath."
    }
} else {
    & $uvCommand.Source venv --python $pythonExe $target
    if ($LASTEXITCODE -ne 0) { throw 'uv could not create the virtual environment.' }
}

$drive = [IO.Path]::GetPathRoot($target)
$driveName = $drive.TrimEnd(':\')
$freeBytes = (Get-PSDrive -Name $driveName).Free
if ($null -eq $freeBytes -or $freeBytes -le 0) {
    throw "Windows did not report usable free space for $drive. Setup stopped before installing packages."
}
Write-Host ("Free space on {0}: {1:N1} GiB" -f $drive, ($freeBytes / 1GB))
Write-Host 'No fixed minimum capacity is claimed; verify that the displayed space is suitable for your local package cache and environment.'

$syncArgs = @('sync', '--locked', '--python', $targetPython,
    '--no-install-project', '--extra', 'documents', '--extra', 'local-ai', '--extra', 'asr', '--extra', 'postgres')
if ($WithTests) { $syncArgs += @('--extra', 'test') }
& $uvCommand.Source @syncArgs --cache-dir $uvCache
if ($LASTEXITCODE -ne 0) {
    throw 'uv sync failed. The lockfile was not changed; review the diagnostic above.'
}
$installedVersion = (& $targetPython --version 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $installedVersion -ne 'Python 3.12.10') {
    throw "Environment verification failed: $installedVersion"
}
$env:PYTHONPATH = Join-Path $projectRoot 'src'
& $targetPython -c "import eduagent, fitz, docx, pptx, openpyxl, PIL, faster_whisper, av, sqlalchemy, psycopg"
if ($LASTEXITCODE -ne 0) { throw 'Runtime import verification failed for one or more requested extras.' }
& $uvCommand.Source pip check --python $targetPython --cache-dir $uvCache
if ($LASTEXITCODE -ne 0) { throw 'Dependency consistency check failed.' }
Write-Host 'Developer environment is ready. Test dependencies are included only when -WithTests is specified.'
Write-Host ('Run source CLI with: $env:PYTHONPATH="src"; ' + $targetPython + ' -m eduagent.entrypoints sync --help')
