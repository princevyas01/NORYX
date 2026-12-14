<#
.SYNOPSIS
Builds the portable Windows x64 NORYX desktop bundle at E:\j2.0\NORYX\dist\NORYX\NORYX.exe.
.DESCRIPTION
Uses the isolated build-only .build_venv PyInstaller environment so runtime .venv stays clean.
Externalizes config/, scripts/, docs/, and links models/ alongside NORYX.exe without duplicating multi-GB weights.
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = "E:\j2.0\NORYX",
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$pyi = Join-Path $ProjectRoot ".build_venv\Scripts\pyinstaller.exe"
$spec = Join-Path $ProjectRoot "packaging\noryx.spec"
$distDir = Join-Path $ProjectRoot "dist\NORYX"
$workDir = Join-Path $ProjectRoot "build"

if (-not (Test-Path $pyi)) {
    throw "Isolated PyInstaller executable missing at '$pyi'. Initialize .build_venv first."
}

# Remove existing models junction before cleaning/rebuilding so source E:\j2.0\NORYX\models is never touched
$distModels = Join-Path $distDir "models"
if (Test-Path $distModels) {
    $item = Get-Item $distModels -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        cmd /c rmdir "$distModels" | Out-Null
    }
}

if ($Clean -and (Test-Path $distDir)) {
    Remove-Item -Path $distDir -Recurse -Force
}

Write-Output "Building NORYX packaged bundle..."
& $pyi --noconfirm --workpath "$workDir" --distpath (Join-Path $ProjectRoot "dist") "$spec"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

foreach ($folder in @("config", "scripts", "docs", "runtime")) {
    $src = Join-Path $ProjectRoot $folder
    if (-not (Test-Path $src)) { continue }
    $dst = Join-Path $distDir $folder
    if (Test-Path $dst) { Remove-Item -Path $dst -Recurse -Force }
    Copy-Item -Path $src -Destination $dst -Recurse -Force
}

$srcAud = Join-Path $ProjectRoot "data\voice_audition"
if (Test-Path $srcAud) {
    $dstAud = Join-Path $distDir "data\voice_audition"
    New-Item -ItemType Directory -Force -Path (Split-Path $dstAud) | Out-Null
    if (Test-Path $dstAud) { Remove-Item -Path $dstAud -Recurse -Force }
    Copy-Item -Path $srcAud -Destination $dstAud -Recurse -Force
}

$srcModels = Join-Path $ProjectRoot "models"
if (-not (Test-Path $distModels)) {
    cmd /c mklink /J "$distModels" "$srcModels" | Out-Null
}

$exePath = Join-Path $distDir "NORYX.exe"
if (-not (Test-Path $exePath)) {
    throw "Expected packaged binary missing at '$exePath'"
}
Write-Output "BUILD_OK: $exePath"
