param(
    [string]$PythonPath = ".venv\Scripts\python.exe",
    [string]$OutputPath = "dist\standalone_agents"
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
$python = [IO.Path]::GetFullPath((Join-Path $root $PythonPath))
$output = [IO.Path]::GetFullPath((Join-Path $root $OutputPath))
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Build Python is missing: $python" }
if (Test-Path -LiteralPath $output) { throw "Output already exists; choose an empty path: $output" }
$licenseApproval = Join-Path $root 'distribution_review\REDISTRIBUTION_REVIEW_COMPLETE.txt'
if (-not (Test-Path -LiteralPath $licenseApproval -PathType Leaf)) {
    throw 'Standalone distribution is blocked until the exact PyMuPDF/PyAV/native closure has documented redistribution clearance. See docs\THIRD_PARTY_NOTICES.md.'
}
$version = (& $python -c "import platform,struct; print(platform.python_version() + ' ' + str(struct.calcsize('P')*8))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $version -ne '3.12.10 64') { throw "Expected build Python 3.12.10 x64; found '$version'." }
$buildCheck = (& $python -c "import importlib.metadata as m; print(m.version('pyinstaller'))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller is not installed in the build environment. It is not a runtime dependency.' }
$hatchlingVersion = (& $python -c "import importlib.metadata as m; print(m.version('hatchling'))" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $hatchlingVersion -ne '1.27.0') { throw "The package build backend must be hatchling 1.27.0; found '$hatchlingVersion'." }
$env:PYTHONPATH = Join-Path $root 'src'
$prompts = Join-Path $root 'prompts'
$entry = Join-Path $root 'scripts\standalone_entry.py'
$commands = @(
    'eduagent-inventory','eduagent-doctor','eduagent-extract','eduagent-group','eduagent-prepare',
    'eduagent-enrich','eduagent-analyze','eduagent-moderate','eduagent-policy','eduagent-sync',
    'eduagent-config','eduagent-db-doctor','eduagent-db-init','eduagent-db-status','eduagent-db-export',
    'eduagent-db-export-approved','eduagent-db-import','eduagent-ai-doctor',
    'eduagent-education-features','eduagent-education-graph','eduagent-education-gaps',
    'eduagent-education-generate'
)
$collect = @('eduagent','fitz','pymupdf','PIL','docx','pptx','openpyxl','bs4','faster_whisper','av',
    'ctranslate2','numpy','onnxruntime','huggingface_hub','tokenizers','sqlalchemy','psycopg',
    'psycopg_binary','pydantic','pydantic_settings')
$metadata = @('PyMuPDF','Pillow','python-docx','python-pptx','openpyxl','beautifulsoup4',
    'faster-whisper','av','ctranslate2','numpy','onnxruntime','huggingface-hub','tokenizers',
    'SQLAlchemy','psycopg','psycopg-binary')
$sitePackages = (& $python -c "import site; print(site.getsitepackages()[0])" 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $sitePackages -PathType Container)) {
    throw "Could not locate build environment site-packages: $sitePackages"
}
New-Item -ItemType Directory -Force -Path $output | Out-Null
foreach ($name in $commands) {
    $dist = Join-Path $output $name
    $work = Join-Path $root ('.pyinstaller-work\' + $name)
    $spec = Join-Path $root ('.pyinstaller-spec\' + $name)
    $args = @('-m','PyInstaller','--noconfirm','--clean','--onedir','--name',$name,
        '--distpath',$output,'--workpath',$work,'--specpath',$spec,'--paths',(Join-Path $root 'src'),
        '--add-data',($prompts + ';eduagent/prompts'))
    foreach ($module in $collect) { $args += @('--collect-all',$module) }
    foreach ($package in $metadata) { $args += @('--copy-metadata',$package) }
    foreach ($nativeDir in @('av.libs','numpy.libs','psycopg_binary.libs')) {
        $nativePath = Join-Path $sitePackages $nativeDir
        if (Test-Path -LiteralPath $nativePath -PathType Container) {
            foreach ($nativeFile in Get-ChildItem -LiteralPath $nativePath -Filter '*.dll' -File) {
                $args += @('--add-binary',($nativeFile.FullName + ';' + $nativeDir))
            }
        }
    }
    $args += $entry
    & $python @args
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed for $name with exit code $LASTEXITCODE." }
    $exe = Join-Path (Join-Path $output $name) ($name + '.exe')
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "PyInstaller did not produce $exe" }
    & $exe --help *> $null
    if ($LASTEXITCODE -ne 0) { throw "The built executable failed its offline --help smoke check: $name" }
}
Write-Host ("Built {0} onedir executables under {1}" -f $commands.Count,$output)
Write-Host 'This output does not contain Ollama, models, FFmpeg, Tesseract or tessdata; the offline bundle step must add and verify those separately.'
