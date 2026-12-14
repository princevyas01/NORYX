Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "[!] Virtual environment not found. Run .\scripts\setup.ps1 first."
    exit 1
}

Push-Location $ProjectRoot
try {
    & $VenvPython -m app.main @args
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
