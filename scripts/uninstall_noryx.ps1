<#
.SYNOPSIS
Cleanly uninstalls NORYX packaged artifacts, shortcuts, and (optionally) user data & scoped firewall rules.
.DESCRIPTION
Safe by default: preserves %LOCALAPPDATA%\NORYX unless -PurgeUserData is specified, and preserves source E:\j2.0\NORYX\models.
Supports -DryRun for non-destructive verification.
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = "E:\j2.0\NORYX",
    [switch]$PurgeUserData,
    [switch]$RemoveBuildEnv,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$distDir = Join-Path $ProjectRoot "dist\NORYX"
$buildDir = Join-Path $ProjectRoot "build"
$distModels = Join-Path $distDir "models"
$startMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\NORYX"
$desktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "NORYX.lnk"
$localDataDir = Join-Path $env:LOCALAPPDATA "NORYX"
$rollbackScript = Join-Path $ProjectRoot "scripts\rollback_network_lockdown.ps1"

$planned = [System.Collections.Generic.List[string]]::new()
if (Test-Path $startMenuDir) { $planned.Add("Remove Start Menu folder: $startMenuDir") }
if (Test-Path $desktopShortcut) { $planned.Add("Remove Desktop shortcut: $desktopShortcut") }
if (Test-Path $distModels) { $planned.Add("Unlink models junction (keeping source models intact): $distModels") }
if (Test-Path $distDir) { $planned.Add("Remove packaged dist bundle: $distDir") }
if (Test-Path $buildDir) { $planned.Add("Remove PyInstaller work folder: $buildDir") }
if ($RemoveBuildEnv -and (Test-Path (Join-Path $ProjectRoot ".build_venv"))) {
    $planned.Add("Remove isolated build venv: $(Join-Path $ProjectRoot '.build_venv')")
}
if ($PurgeUserData -and (Test-Path $localDataDir)) {
    $planned.Add("Purge user config/DPAPI profile/logs: $localDataDir")
}

if ($DryRun) {
    Write-Output "[DRY-RUN] NORYX Clean Uninstall Preview:"
    if ($planned.Count -eq 0) { Write-Output "[DRY-RUN] No installed package artifacts present." }
    foreach ($p in $planned) { Write-Output "[DRY-RUN] $p" }
    if (Test-Path $rollbackScript) {
        & powershell -NoProfile -ExecutionPolicy Bypass -File $rollbackScript -DryRun
    }
    exit 0
}

if (Test-Path $startMenuDir) { Remove-Item -Path $startMenuDir -Recurse -Force }
if (Test-Path $desktopShortcut) { Remove-Item -Path $desktopShortcut -Force }

# Critical: unlink junction first using cmd rmdir so E:\j2.0\NORYX\models is NEVER recursively deleted!
if (Test-Path $distModels) {
    $attr = (Get-Item $distModels -Force).Attributes
    if ($attr -band [IO.FileAttributes]::ReparsePoint) {
        cmd /c rmdir "$distModels" | Out-Null
    }
}
if (Test-Path $distDir) { Remove-Item -Path $distDir -Recurse -Force }
if (Test-Path $buildDir) { Remove-Item -Path $buildDir -Recurse -Force }
if ($RemoveBuildEnv -and (Test-Path (Join-Path $ProjectRoot ".build_venv"))) {
    Remove-Item -Path (Join-Path $ProjectRoot ".build_venv") -Recurse -Force
}
if ($PurgeUserData -and (Test-Path $localDataDir)) {
    Remove-Item -Path $localDataDir -Recurse -Force
}

$rules = @(Get-NetFirewallRule -DisplayName "NORYX-Outbound-Lockdown*" -ErrorAction SilentlyContinue)
if ($rules.Count -gt 0 -and (Test-Path $rollbackScript)) {
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator
    )
    if ($isAdmin) {
        & powershell -NoProfile -ExecutionPolicy Bypass -File $rollbackScript
    } else {
        Write-Output "NOTE: $($rules.Count) NORYX firewall rule(s) remain; run '$rollbackScript' elevated to remove them."
    }
}

Write-Output "UNINSTALL_OK"
