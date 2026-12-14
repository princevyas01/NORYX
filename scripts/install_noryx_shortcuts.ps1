<#
.SYNOPSIS
Installs per-user Start Menu and optional Desktop shortcuts for NORYX without requiring Administrator privileges.
#>
[CmdletBinding()]
param(
    [string]$ExecutablePath = "E:\j2.0\NORYX\dist\NORYX\NORYX.exe",
    [string]$IconPath = "E:\j2.0\NORYX\assets\icons\noryx.ico",
    [switch]$IncludeDesktop,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
if (-not $DryRun -and -not (Test-Path $ExecutablePath)) {
    throw "Packaged NORYX executable not found at '$ExecutablePath'."
}

$startMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\NORYX"
$startShortcut = Join-Path $startMenuDir "NORYX.lnk"
$desktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "NORYX.lnk"

$targets = @($startShortcut)
if ($IncludeDesktop) { $targets += $desktopShortcut }

if ($DryRun) {
    foreach ($t in $targets) {
        Write-Output "[DRY-RUN] Would create shortcut: $t -> $ExecutablePath"
    }
    exit 0
}

New-Item -Path $startMenuDir -ItemType Directory -Force | Out-Null
$ws = New-Object -ComObject WScript.Shell
foreach ($t in $targets) {
    $sc = $ws.CreateShortcut($t)
    $sc.TargetPath = $ExecutablePath
    $sc.WorkingDirectory = Split-Path $ExecutablePath -Parent
    if (Test-Path $IconPath) { $sc.IconLocation = $IconPath }
    $sc.Description = "NORYX Local-Only Windows Voice Operator"
    $sc.Save()
    Write-Output "SHORTCUT_CREATED: $t"
}
