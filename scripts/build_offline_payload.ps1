param(
    [Parameter(Mandatory=$true)][string]$PortablePythonRoot,
    [Parameter(Mandatory=$true)][string]$UvPath,
    [Parameter(Mandatory=$true)][string]$AssetsRoot,
    [Parameter(Mandatory=$true)][string]$StandaloneRoot,
    [string]$OutputPath = "offline_payload"
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
function Resolve-Input([string]$Path) {
    if ([IO.Path]::IsPathRooted($Path)) { return [IO.Path]::GetFullPath($Path) }
    return [IO.Path]::GetFullPath((Join-Path $root $Path))
}
$pythonRoot=Resolve-Input $PortablePythonRoot
$uvSource=Resolve-Input $UvPath
$assets=Resolve-Input $AssetsRoot
$standalone=Resolve-Input $StandaloneRoot
$output=Resolve-Input $OutputPath
if (-not [Environment]::Is64BitOperatingSystem) { throw 'The offline payload must be built on Windows x64.' }
if (Test-Path -LiteralPath $output) { throw "Output already exists; choose an empty path: $output" }
$python=Join-Path $pythonRoot 'python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Portable python.exe is missing under $pythonRoot" }
if (-not (Test-Path -LiteralPath $uvSource -PathType Leaf)) { throw "uv.exe is missing: $uvSource" }
$version=(& $python -c "import platform,struct; print(platform.python_version() + ' ' + str(struct.calcsize('P')*8))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $version -ne '3.12.10 64') { throw "Portable Python must be CPython 3.12.10 x64; found '$version'." }
$buildPython=Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $buildPython -PathType Leaf)) { throw 'Developer Python environment is missing.' }
$hatchling=(& $buildPython -c "import importlib.metadata as m; print(m.version('hatchling'))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $hatchling -ne '1.27.0') { throw "Offline wheel build requires already-installed hatchling 1.27.0; found '$hatchling'. No build dependency will be downloaded." }
$licenseRoot=Join-Path $assets 'LICENSES'
if (-not (Test-Path -LiteralPath $licenseRoot -PathType Container) -or
    -not (Get-ChildItem -LiteralPath $licenseRoot -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 1)) {
    throw 'The external component license directory is missing or empty. No payload was created.'
}
$licenseApproval=Join-Path $licenseRoot 'REDISTRIBUTION_REVIEW_COMPLETE.txt'
if (-not (Test-Path -LiteralPath $licenseApproval -PathType Leaf)) {
    throw 'Offline distribution is blocked until exact Python/native binaries and external assets have documented redistribution clearance. No payload was created.'
}
$required = @(
    'tools\ollama\ollama.exe','tools\ffmpeg\bin\ffmpeg.exe','tools\ffmpeg\bin\ffprobe.exe',
    'tools\tesseract\tesseract.exe','tools\tesseract\tessdata\rus.traineddata',
    'tools\tesseract\tessdata\eng.traineddata','models\faster-whisper-base\config.json',
    'models\faster-whisper-base\model.bin','models\faster-whisper-base\tokenizer.json',
    'models\faster-whisper-base\vocabulary.txt',
    'models\ollama\manifests\registry.ollama.ai\library\qwen3.5\4b'
)
foreach ($relative in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $assets $relative) -PathType Leaf)) {
        throw "Required offline component is missing: $relative. No download or placeholder was used."
    }
}
$manifestPath=Join-Path $assets 'models\ollama\manifests\registry.ollama.ai\library\qwen3.5\4b'
$manifest=Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$digests=@($manifest.config.digest)+@($manifest.layers | ForEach-Object { $_.digest })
foreach ($digest in ($digests | Where-Object { $_ } | Select-Object -Unique)) {
    if ($digest -notmatch '^sha256:([0-9a-fA-F]{64})$') { throw 'Invalid Qwen model blob digest in the local manifest.' }
    if (-not (Test-Path -LiteralPath (Join-Path $assets ('models\ollama\blobs\sha256-' + $Matches[1].ToLowerInvariant())) -PathType Leaf)) {
        throw "Qwen model blob is missing: $digest"
    }
}
$commands=@(
    'eduagent-inventory','eduagent-doctor','eduagent-extract','eduagent-group','eduagent-prepare',
    'eduagent-enrich','eduagent-analyze','eduagent-moderate','eduagent-policy','eduagent-sync',
    'eduagent-config','eduagent-db-doctor','eduagent-db-init','eduagent-db-status','eduagent-db-export',
    'eduagent-db-export-approved','eduagent-db-import','eduagent-ai-doctor',
    'eduagent-education-features','eduagent-education-graph','eduagent-education-gaps',
    'eduagent-education-generate'
)
foreach ($name in $commands) {
    if (-not (Test-Path -LiteralPath (Join-Path (Join-Path $standalone $name) ($name + '.exe')) -PathType Leaf)) {
        throw "Standalone executable is missing: $name. No archive will be created."
    }
}

$temporary=Join-Path $root '.offline-payload-build'
if (Test-Path -LiteralPath $temporary) { throw "Build directory already exists; inspect it first: $temporary" }
New-Item -ItemType Directory -Path $temporary | Out-Null
$export = Join-Path $temporary 'requirements-runtime.txt'
$uv = Resolve-Input $UvPath
$exportArgs=@('export','--locked','--offline','--format','requirements.txt','--no-dev','--no-emit-project',
    '--extra','documents','--extra','local-ai','--extra','asr','--extra','postgres','--python',$buildPython,'--output-file',$export,
    '--cache-dir',(Join-Path $root '.uv-cache'))
& $uv @exportArgs
if ($LASTEXITCODE -ne 0) { throw 'Could not export the locked runtime requirements offline.' }
$wheelhouse=Join-Path $temporary 'wheelhouse'; New-Item -ItemType Directory -Path $wheelhouse | Out-Null
& $buildPython -m pip download --only-binary=:all: --require-hashes --dest $wheelhouse --requirement $export
if ($LASTEXITCODE -ne 0) { throw 'Wheelhouse preparation failed. No source builds or runtime downloads are allowed.' }
$appWheelDirectory=Join-Path $temporary 'app-wheel'; New-Item -ItemType Directory -Path $appWheelDirectory | Out-Null
& $uv build --offline --no-build-isolation --wheel --python $buildPython --out-dir $appWheelDirectory --cache-dir (Join-Path $root '.uv-cache')
if ($LASTEXITCODE -ne 0) { throw 'EduAgent wheel build failed without build isolation.' }

New-Item -ItemType Directory -Path $output | Out-Null
Copy-Item -LiteralPath $pythonRoot -Destination (Join-Path $output 'python') -Recurse
Copy-Item -LiteralPath $uvSource -Destination (Join-Path $output 'uv.exe')
Copy-Item -LiteralPath $wheelhouse -Destination (Join-Path $output 'wheelhouse') -Recurse
Copy-Item -LiteralPath $export -Destination (Join-Path $output 'requirements-runtime.txt')
Copy-Item -LiteralPath (Get-ChildItem -LiteralPath $appWheelDirectory -Filter 'eduagent-*.whl' -File | Select-Object -First 1).FullName -Destination $output
$assetItems=Get-ChildItem -LiteralPath $assets -Force
foreach ($item in $assetItems) { Copy-Item -LiteralPath $item.FullName -Destination $output -Recurse }
$agentsTarget=Join-Path $output 'app\agents'
New-Item -ItemType Directory -Force -Path $agentsTarget | Out-Null
foreach ($item in Get-ChildItem -LiteralPath $standalone -Directory) {
    Copy-Item -LiteralPath $item.FullName -Destination $agentsTarget -Recurse
}
$fileList=Get-ChildItem -LiteralPath $output -Recurse -File | Sort-Object FullName
$manifestFile=Join-Path $output 'SHA256SUMS.txt'
$lines=foreach ($file in $fileList) {
    $relative=$file.FullName.Substring($output.TrimEnd('\').Length+1)
    $hash=(Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash *$relative"
}
Set-Content -LiteralPath $manifestFile -Value $lines -Encoding ASCII
$count=(Get-ChildItem -LiteralPath $output -Recurse -File | Measure-Object).Count
Write-Host ("Prepared {0} files. Run Setup_Offline.cmd after this payload is placed beside the review files." -f $count)
Write-Host 'The payload is not zipped by this script. Verify an offline installation and standalone CLI on a second Windows computer first.'
$rootPrefix=$root.TrimEnd('\')+'\'
if (-not $temporary.StartsWith($rootPrefix,[StringComparison]::OrdinalIgnoreCase) -or
    [IO.Path]::GetFileName($temporary) -ne '.offline-payload-build') {
    throw 'Refusing to remove a build directory outside the expected workspace path.'
}
Remove-Item -LiteralPath $temporary -Recurse -Force
