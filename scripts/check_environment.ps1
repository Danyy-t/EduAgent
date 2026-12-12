param([string]$ProjectRoot = (Join-Path $PSScriptRoot '..'))

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($ProjectRoot)
$exitCode = 0
$requiredComponentsReady = $true
$checks = New-Object System.Collections.Generic.List[object]
function Add-Check([string]$Name,[string]$State,[string]$Detail) {
    $script:checks.Add([PSCustomObject]@{ Check=$Name; State=$State; Detail=$Detail })
}

if ([Environment]::Is64BitOperatingSystem) { Add-Check 'Windows architecture' 'OK' '64-bit operating system' }
else { Add-Check 'Windows architecture' 'FAIL' '64-bit Windows is required'; $exitCode=2 }

$os = $null
$cpu = $null
try { $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop }
catch { Add-Check 'Windows system details' 'UNKNOWN' 'CIM query was unavailable; component checks continue' }
if ($os) { Add-Check 'Windows version' 'INFO' ($os.Caption + ' ' + $os.Version) }
try { $cpu = Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1 }
catch { Add-Check 'Processor' 'UNKNOWN' 'CIM query was unavailable' }
if ($cpu) { Add-Check 'Processor' 'INFO' $cpu.Name }
if ($os) { Add-Check 'Installed RAM' 'INFO' ('{0:N1} GiB' -f ($os.TotalVisibleMemorySize / 1MB)) }
$drive = [IO.Path]::GetPathRoot($root)
$driveName = $drive.TrimEnd(':\')
$freeBytes = $null
try { $freeBytes = (Get-PSDrive -Name $driveName -ErrorAction Stop).Free }
catch { $freeBytes = $null }
if ($null -eq $freeBytes -or $freeBytes -le 0) {
    Add-Check 'Free disk space' 'UNKNOWN' ('Windows did not report available capacity for ' + $drive)
} else {
    Add-Check 'Free disk space' 'INFO' ('{0:N1} GiB on {1}; no fixed minimum has been asserted' -f ($freeBytes / 1GB),$drive)
}

$uv = Get-Command uv -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath (Join-Path $root 'offline_payload\uv.exe')) { $uvPath=Join-Path $root 'offline_payload\uv.exe' }
elseif ($uv) { $uvPath=$uv.Source } else { $uvPath=$null }
if ($uvPath) { $uvVersion=(& $uvPath --version 2>&1 | Out-String).Trim(); Add-Check 'uv' 'OK' $uvVersion }
else { Add-Check 'uv' 'MISSING' 'Not required for the saved-results demo; required for setup' }

$venvPython=Join-Path $root '.venv\Scripts\python.exe'
$venvCli=Join-Path $root '.venv\Scripts\eduagent.exe'
$portablePython=Join-Path $root 'offline_payload\python\python.exe'
$standaloneCli=Join-Path $root 'offline_payload\app\agents\eduagent-sync\eduagent-sync.exe'
$python=$null
if (Test-Path -LiteralPath $venvPython -PathType Leaf) { $python=$venvPython }
elseif (Test-Path -LiteralPath $portablePython -PathType Leaf) { $python=$portablePython }
if ($python) {
    $version=(& $python -c "import platform,struct; print(platform.python_version() + ' ' + str(struct.calcsize('P')*8))" 2>&1 | Out-String).Trim()
    if ($version -eq '3.12.10 64') { Add-Check 'Python runtime' 'OK' $version }
    else { Add-Check 'Python runtime' 'FAIL' ("Expected 3.12.10 x64; found {0}" -f $version); $exitCode=2 }
} else { Add-Check 'Python runtime' 'MISSING' 'Setup has not been completed' }

if (Test-Path -LiteralPath $standaloneCli -PathType Leaf) {
    Add-Check 'Standalone sync executable' 'OK' $standaloneCli
} elseif (Test-Path -LiteralPath $venvCli -PathType Leaf) {
    Add-Check 'Installed CLI' 'OK' $venvCli
} elseif ($python -and (Test-Path -LiteralPath (Join-Path $root 'src\eduagent\entrypoints.py') -PathType Leaf)) {
    Add-Check 'Developer CLI' 'OK' 'python -m eduagent.entrypoints <agent> (source path required)'
} else { Add-Check 'EduAgent CLI' 'MISSING' 'Install from the lockfile or add a standalone build' }

if (Test-Path -LiteralPath (Join-Path $root 'configs\teacher_demo.yaml')) {
    Add-Check 'Demo configuration' 'OK' 'configs/teacher_demo.yaml'
} else { Add-Check 'Demo configuration' 'MISSING' 'configs/teacher_demo.yaml is missing'; $exitCode=2 }

$ffmpeg=$null; $ffprobe=$null; $tesseract=$null
foreach ($candidate in @((Join-Path $root 'offline_payload\tools\ffmpeg\bin\ffmpeg.exe'),(Join-Path $root 'tools\ffmpeg\bin\ffmpeg.exe'))) {
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $ffmpeg=$candidate; break }
}
if (-not $ffmpeg) { $command=Get-Command ffmpeg -ErrorAction SilentlyContinue; if ($command) { $ffmpeg=$command.Source } }
foreach ($candidate in @((Join-Path $root 'offline_payload\tools\ffmpeg\bin\ffprobe.exe'),(Join-Path $root 'tools\ffmpeg\bin\ffprobe.exe'))) {
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $ffprobe=$candidate; break }
}
if (-not $ffprobe) { $command=Get-Command ffprobe -ErrorAction SilentlyContinue; if ($command) { $ffprobe=$command.Source } }
$command=Get-Command tesseract -ErrorAction SilentlyContinue
if ($command) { $tesseract=$command.Source }
foreach ($candidate in @((Join-Path $root 'offline_payload\tools\tesseract\tesseract.exe'),(Join-Path $root 'tools\tesseract\tesseract.exe'))) {
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $tesseract=$candidate; break }
}
foreach ($entry in @(@('FFmpeg',$ffmpeg),@('FFprobe',$ffprobe),@('Tesseract',$tesseract))) {
    if ($entry[1]) { Add-Check $entry[0] 'OK' $entry[1] }
    else { Add-Check $entry[0] 'MISSING' 'Not found in the package or PATH'; $requiredComponentsReady=$false }
}

$tessdata=$null
foreach ($candidate in @((Join-Path $root 'offline_payload\tools\tesseract\tessdata'),(Join-Path $root 'tools\tesseract\tessdata'))) {
    if (Test-Path -LiteralPath $candidate -PathType Container) { $tessdata=$candidate; break }
}
if (-not $tessdata -and $tesseract) {
    $tesseractRoot=Split-Path -Parent $tesseract
    $candidate=Join-Path $tesseractRoot 'tessdata'
    if (Test-Path -LiteralPath $candidate -PathType Container) { $tessdata=$candidate }
}
$requiredLanguages=@('rus.traineddata','eng.traineddata')
$missingLanguages=@($requiredLanguages | Where-Object { -not $tessdata -or -not (Test-Path -LiteralPath (Join-Path $tessdata $_) -PathType Leaf) })
if ($missingLanguages.Count -eq 0) { Add-Check 'Tesseract rus/eng data' 'OK' $tessdata }
else { Add-Check 'Tesseract rus/eng data' 'MISSING' ('Required language files missing: ' + ($missingLanguages -join ', ')); $requiredComponentsReady=$false }

$whisper=Join-Path $root 'models\faster-whisper-base'
if (-not (Test-Path -LiteralPath (Join-Path $whisper 'model.bin'))) { $whisper=Join-Path $root 'offline_payload\models\faster-whisper-base' }
$whisperFiles=@('config.json','model.bin','tokenizer.json','vocabulary.txt')
$missingWhisper=@($whisperFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $whisper $_) -PathType Leaf) })
if ($missingWhisper.Count -eq 0) { Add-Check 'Faster Whisper base' 'OK' $whisper }
else { Add-Check 'Faster Whisper base' 'MISSING' ('Required files missing: ' + ($missingWhisper -join ', ')); $requiredComponentsReady=$false }

$ollama=Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
    $candidate=Join-Path $root 'offline_payload\tools\ollama\ollama.exe'
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $ollama=[PSCustomObject]@{Source=$candidate} }
}
if ($ollama) { Add-Check 'Ollama executable' 'OK' $ollama.Source }
else { Add-Check 'Ollama executable' 'MISSING' 'No bundled or PATH executable; this checker did not start or alter a service' }
$modelAvailable=$false
try {
    $tags=Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -Method Get -TimeoutSec 3
    $modelAvailable=@($tags.models | Where-Object { $_.name -eq 'qwen3.5:4b' }).Count -gt 0
} catch { }
if ($modelAvailable) { Add-Check 'Local Qwen3.5 model' 'OK' 'qwen3.5:4b reported by loopback Ollama' }
else { Add-Check 'Local Qwen3.5 model' 'MISSING' 'qwen3.5:4b was not reported by the loopback server; no pull was attempted'; $requiredComponentsReady=$false }

if ([string]::IsNullOrWhiteSpace($env:EDUAGENT_STORAGE_DSN)) {
    Add-Check 'PostgreSQL DSN' 'MISSING' 'EDUAGENT_STORAGE_DSN is not set in this process'; $requiredComponentsReady=$false
} else { Add-Check 'PostgreSQL DSN' 'PRESENT' 'A DSN is configured; its value is not displayed' }

$checks | Format-Table -AutoSize -Wrap
Write-Host 'This check is read-only. It does not start services, change PATH, connect to PostgreSQL, install packages, or download models.'
if ($exitCode -eq 2) { exit 2 }
if (-not $python -and -not (Test-Path -LiteralPath $standaloneCli)) { exit 2 }
if (-not $requiredComponentsReady) { exit 1 }
exit 0
