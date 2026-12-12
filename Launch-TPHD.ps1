# TPHD-Launcher bootstrap: ensures the PORTABLE Python + pip + Pillow + PySide6 inside
# this folder (runtime\python), then opens launcher.py with it.
# Nothing is installed system-wide and nothing is written outside this folder by this script.
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$root = $PSScriptRoot
$pyDir = Join-Path $root 'runtime\python'
$py = Join-Path $pyDir 'python.exe'
$dl = Join-Path $root 'runtime\downloads'
$env:TEMP = Join-Path $root 'runtime\tmp'
$env:TMP = $env:TEMP
$env:PYTHONNOUSERSITE = '1'   # hermetic: never mix in a system/user Python's packages
# A broken system PYTHONHOME/PYTHONPATH must not divert the portable interpreter.
Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $dl, $env:TEMP | Out-Null

function Step($t) { Write-Host "`n== $t ==" -ForegroundColor Cyan }

# NOTE on $ErrorActionPreference: with 'Stop', PowerShell 5.1 turns ANY stderr
# output from a native command into a terminating NativeCommandError - e.g. the
# "No module named pip" from the check below killed the script before get-pip
# ever ran. Run native commands with 'Continue' and check $LASTEXITCODE instead.
# Runs the portable python, output visible. Callers check $LASTEXITCODE right
# after - returning it would mix with the native command's own output stream.
function Invoke-Py([string[]]$ArgList) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $py -I @ArgList
    $ErrorActionPreference = $prev
}

function Test-Pip {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $py -I -m pip --version *> $null
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prev
    return $ok
}

function Test-Deps {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $py -I -c "import PIL, PySide6" *> $null
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prev
    return $ok
}

if (-not (Test-Path -LiteralPath $py)) {
    Step 'Downloading portable Python 3.11.9 (embeddable)'
    $zip = Join-Path $dl 'python-3.11.9-embed-amd64.zip'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' -OutFile $zip
    New-Item -ItemType Directory -Force -Path $pyDir | Out-Null
    Expand-Archive -LiteralPath $zip -DestinationPath $pyDir -Force
}

# The embeddable Python ships with site-packages disabled ('#import site' in the
# ._pth file). If a previous run was interrupted before enabling it, pip installs
# successfully yet can never be imported ("No module named pip"). Repair every run.
$pth = Join-Path $pyDir 'python311._pth'
if (Test-Path -LiteralPath $pth) {
    $pthText = Get-Content -LiteralPath $pth -Raw
    if ($pthText -match '#\s*import site') {
        ($pthText -replace '#\s*import site', 'import site') | Set-Content -LiteralPath $pth -Encoding Ascii
        Step 'Enabled site-packages in portable Python (python311._pth)'
    }
}

# -I: isolated mode - ignores PYTHON* env vars and user site-packages entirely.
if (-not (Test-Pip)) {
    Step 'Installing pip into the portable Python'
    $getpip = Join-Path $dl 'get-pip.py'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getpip
    Invoke-Py @($getpip, '--no-warn-script-location')
    if ($LASTEXITCODE -ne 0) { throw 'get-pip failed - see messages above' }
    if (-not (Test-Pip)) {
        Step 'pip still unavailable - trying ensurepip'
        $null = Invoke-Py @('-m', 'ensurepip', '--default-pip')
        if (-not (Test-Pip)) { throw 'pip could not be installed into the portable Python - see messages above' }
    }
}

$marker = Join-Path $root 'runtime\.deps-ok'
$depsOk = Test-Path -LiteralPath $marker
if ($depsOk -and -not (Test-Deps)) {
    $depsOk = $false
    Step 'Portable packages are incomplete - reinstalling'
}
if (-not $depsOk) {
    Step 'Installing Pillow + PySide6 (Qt UI) into the portable Python'
    Invoke-Py @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location', 'pillow', 'PySide6-Essentials')
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed - see messages above' }
    if (-not (Test-Deps)) { throw 'Pillow/PySide6 still not importable after pip install - see messages above' }
    Set-Content -LiteralPath $marker -Value 'pillow PySide6-Essentials (portable python 3.11.9)' -Encoding Ascii
}

Step 'Opening TPHD Launcher'
Invoke-Py (@((Join-Path $root 'launcher.py')) + $args)
exit $LASTEXITCODE
