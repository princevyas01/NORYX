Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$VenvDir = Join-Path $ProjectRoot ".venv"
$ToolchainDir = Join-Path $ProjectRoot ".toolchain"
$PythonInstallDir = Join-Path $ToolchainDir "python"
$UvCacheDir = Join-Path $ToolchainDir "uv-cache"
$ReqFile = Join-Path $ProjectRoot "requirements.txt"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "[!] uv is required but was not found on PATH."
    exit 1
}

New-Item -ItemType Directory -Path $PythonInstallDir -Force | Out-Null
New-Item -ItemType Directory -Path $UvCacheDir -Force | Out-Null

$env:UV_PYTHON_INSTALL_DIR = $PythonInstallDir
$env:UV_CACHE_DIR = $UvCacheDir

Write-Output "[i] Ensuring Python 3.11.14 (x64) is available via uv..."
uv python install 3.11.14 | Out-Null

if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
    Write-Output "[i] Creating isolated virtual environment at $VenvDir..."
    uv venv $VenvDir --python 3.11.14 --python-preference only-managed | Out-Null
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
Write-Output "[i] Synchronizing pinned Phase 1 packages..."
uv pip install --python $VenvPython -r $ReqFile

Write-Output "[OK] NORYX environment is ready."
& $VenvPython -VV
exit 0
