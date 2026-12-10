param([switch]$WithTests)
$ErrorActionPreference = 'Stop'
Set-Location (Resolve-Path (Join-Path $PSScriptRoot '..'))
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv not found. Install uv or create the environment manually.' }
uv venv .venv --python 3.12
if ($LASTEXITCODE -ne 0) { throw 'Could not create Python environment. Install Python 3.12 or run uv python install 3.12.' }
if ($WithTests) { uv pip install --python .venv\Scripts\python.exe -e '.[test]' } else { uv pip install --python .venv\Scripts\python.exe -e . }
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
Write-Host 'EduAgent environment is ready. Run .venv\Scripts\eduagent.exe --help'
