<#
.SYNOPSIS
Removes only NORYX-scoped Windows Defender Firewall lockdown rules cleanly.
.DESCRIPTION
Reverses enable_network_lockdown.ps1 without altering global Windows Firewall settings or other applications.
Supports -DryRun for safe non-admin inspection.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RulePrefix = "NORYX-Outbound-Lockdown",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

$rules = @(Get-NetFirewallRule -DisplayName "$RulePrefix*" -ErrorAction SilentlyContinue)

if ($DryRun) {
    Write-Output "[DRY-RUN] Matched $($rules.Count) rule(s) with prefix '$RulePrefix*'."
    foreach ($r in $rules) {
        Write-Output "[DRY-RUN] Would remove rule: $($r.DisplayName)"
    }
    exit 0
}

if (-not $isAdmin) {
    Write-Output "ELEVATION_REQUIRED: Administrator permissions are required to remove Windows Defender Firewall rules. Run from an elevated terminal with explicit owner approval, or pass -DryRun."
    exit 2
}

if ($rules.Count -eq 0) {
    Write-Output "ROLLBACK_OK: No NORYX firewall rules matched '$RulePrefix*'."
    exit 0
}

Remove-NetFirewallRule -DisplayName "$RulePrefix*"
Write-Output "ROLLBACK_OK: Removed $($rules.Count) NORYX firewall rule(s) matching '$RulePrefix*'."
