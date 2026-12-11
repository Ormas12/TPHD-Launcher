# TPHD-Launcher bootstrap: ensures the PORTABLE Python + Pillow + PySide6 inside
# this folder (runtime\python), then opens launcher.py with it.
# Nothing is installed system-wide and nothing is written outside this folder by this script.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pyDir = Join-Path $root 'runtime\python'
$py = Join-Path $pyDir 'python.exe'
$dl = Join-Path $root 'runtime\downloads'
$env:TEMP = Join-Path $root 'runtime\tmp'
$env:TMP = $env:TEMP
$env:PYTHONNOUSERSITE = '1'   # hermetic: never mix in a system/user Python's packages
New-Item -ItemType Directory -Force -Path $dl, $env:TEMP | Out-Null

function Step($t) { Write-Host "`n== $t ==" -ForegroundColor Cyan }

if (-not (Test-Path -LiteralPath $py)) {
    Step 'Downloading portable Python 3.11.9 (embeddable)'
    $zip = Join-Path $dl 'python-3.11.9-embed-amd64.zip'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' -OutFile $zip
    New-Item -ItemType Directory -Force -Path $pyDir | Out-Null
    Expand-Archive -LiteralPath $zip -DestinationPath $pyDir -Force
    $pth = Join-Path $pyDir 'python311._pth'
    (Get-Content -LiteralPath $pth -Raw) -replace '#import site', 'import site' | Set-Content -LiteralPath $pth -Encoding Ascii
}

& $py -m pip --version *> $null
if ($LASTEXITCODE -ne 0) {
    Step 'Installing pip into the portable Python'
    $getpip = Join-Path $dl 'get-pip.py'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getpip
    & $py $getpip --no-warn-script-location
    if ($LASTEXITCODE -ne 0) { throw 'get-pip failed' }
}

$marker = Join-Path $root 'runtime\.deps-ok'
if (-not (Test-Path -LiteralPath $marker)) {
    Step 'Installing Pillow + PySide6 (Qt UI) into the portable Python'
    & $py -m pip install --no-warn-script-location pillow PySide6-Essentials
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
    Set-Content -LiteralPath $marker -Value 'pillow PySide6-Essentials (portable python 3.11.9)' -Encoding Ascii
}

Step 'Opening TPHD Launcher'
& $py (Join-Path $root 'launcher.py') @args
exit $LASTEXITCODE
