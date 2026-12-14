<#
.SYNOPSIS
Creates narrowly scoped Windows Defender Firewall outbound block rules for ALL NORYX-owned executables.
.DESCRIPTION
Does not block global Python (e.g., C:\Users\...\Python313\python.exe) and does not alter global
Windows Defender Firewall profiles (Domain, Private, Public).
Blocks all non-loopback IPv4 and IPv6 outbound traffic while preserving 127.0.0.0/8 and ::1 loopback
for local Qwen, TTS workers, Playwright loopback automation, and verified local AI integrations.
Requires explicit user permission & Administrator elevation unless -DryRun is specified.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$ProjectRoot = "E:\j2.0\NORYX",
    [string]$ProgramPath = "E:\j2.0\NORYX\dist\NORYX\NORYX.exe",
    [string[]]$ExtraPrograms = @(),
    [string]$RulePrefix = "NORYX-Outbound-Lockdown",
    [switch]$IncludePrivateToolchainPython,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

# Complementary non-loopback IPv4 + IPv6 ranges (leaves 127.0.0.0/8 and ::1 loopback open)
$NonLoopbackRanges = @(
    "0.0.0.0-126.255.255.255",
    "128.0.0.0-255.255.255.255",
    "::-::0",
    "::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff"
)

function Test-IsDisallowedGlobalPython {
    param([string]$Candidate, [bool]$AllowPrivateToolchain)
    $leaf = [System.IO.Path]::GetFileName($Candidate).ToLowerInvariant()
    if ($leaf -like "python*.exe" -or $leaf -like "pytest*.exe" -or $leaf -like "py.exe") {
        if (-not $AllowPrivateToolchain) {
            return $true
        }
        $norm = [System.IO.Path]::GetFullPath($Candidate).ToLowerInvariant()
        $allowedPrivate = [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot ".toolchain\python")).ToLowerInvariant()
        return (-not $norm.StartsWith($allowedPrivate))
    }
    return $false
}

# Enumerate the full NORYX-owned process tree (Main exe + LLM server + Pocket TTS + Playwright driver & Chromium)
$CandidateEntries = [System.Collections.Generic.List[object]]::new()
$CandidateEntries.Add([pscustomobject]@{ Tag = "MainApp"; Path = $ProgramPath })

$qwenExe = Join-Path $ProjectRoot "models\llm\llama-cpp\llama-server.exe"
if (Test-Path $qwenExe) { $CandidateEntries.Add([pscustomobject]@{ Tag = "QwenServer"; Path = $qwenExe }) }

$pocketExe = Join-Path $ProjectRoot "models\tts\pocket-tts\pocket-tts.exe"
if (Test-Path $pocketExe) { $CandidateEntries.Add([pscustomobject]@{ Tag = "PocketTts"; Path = $pocketExe }) }

$kokoroExe = Join-Path $ProjectRoot "runtime\kokoro\noryx-kokoro-worker.exe"
if (Test-Path $kokoroExe) { $CandidateEntries.Add([pscustomobject]@{ Tag = "KokoroWorker"; Path = $kokoroExe }) }

$pwNodeInternal = Join-Path $ProjectRoot "_internal\playwright\driver\node.exe"
$pwNodeVenv = Join-Path $ProjectRoot ".venv\Lib\site-packages\playwright\driver\node.exe"
if (Test-Path $pwNodeInternal) {
    $CandidateEntries.Add([pscustomobject]@{ Tag = "PlaywrightNode"; Path = $pwNodeInternal })
} elseif (Test-Path $pwNodeVenv) {
    $CandidateEntries.Add([pscustomobject]@{ Tag = "PlaywrightNode"; Path = $pwNodeVenv })
}

$pwRoot = Join-Path $env:LOCALAPPDATA "ms-playwright"
if (Test-Path $pwRoot) {
    Get-ChildItem -Path $pwRoot -Filter "chrome.exe" -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        $CandidateEntries.Add([pscustomobject]@{ Tag = "PlaywrightChromium"; Path = $_.FullName })
    }
}

if ($IncludePrivateToolchainPython) {
    $privPy = Join-Path $ProjectRoot ".toolchain\python\cpython-3.11.14-windows-x86_64-none\python.exe"
    if (Test-Path $privPy) { $CandidateEntries.Add([pscustomobject]@{ Tag = "PrivateToolchainPython311"; Path = $privPy }) }
}

$extraIdx = 0
foreach ($ep in $ExtraPrograms) {
    if (-not [string]::IsNullOrWhiteSpace($ep)) {
        $extraIdx++
        $CandidateEntries.Add([pscustomobject]@{ Tag = "Extra-$extraIdx"; Path = $ep })
    }
}

foreach ($item in $CandidateEntries) {
    if ([string]::IsNullOrWhiteSpace($item.Path)) {
        throw "Empty executable path is not allowed ($($item.Tag))."
    }
    if (Test-IsDisallowedGlobalPython -Candidate $item.Path -AllowPrivateToolchain ([bool]$IncludePrivateToolchainPython)) {
        throw "Refusing to block Python globally ($($item.Path)). Supply the packaged NORYX executable path only."
    }
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

if (-not $DryRun -and -not $WhatIfPreference -and -not $isAdmin) {
    Write-Output "ELEVATION_REQUIRED: Administrator permissions are required to apply Windows Defender Firewall rules. Request explicit user approval before running elevated, or pass -DryRun to preview rules."
    exit 2
}

foreach ($item in $CandidateEntries) {
    $ruleName = "$RulePrefix-$($item.Tag)"
    $desc = "NORYX Scoped Lockdown ($($item.Tag)): blocks non-loopback IPv4/IPv6 outbound connections for '$($item.Path)' while preserving 127.0.0.1/::1 loopback."

    if ($DryRun) {
        Write-Output "[DRY-RUN] Rule '$ruleName' -> $($item.Path)"
        New-NetFirewallRule `
            -DisplayName $ruleName `
            -Description $desc `
            -Direction Outbound `
            -Action Block `
            -Profile Any `
            -Enabled True `
            -Program $item.Path `
            -RemoteAddress $NonLoopbackRanges `
            -WhatIf
    }
    else {
        $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
        if ($existing) {
            Remove-NetFirewallRule -DisplayName $ruleName
        }
        New-NetFirewallRule `
            -DisplayName $ruleName `
            -Description $desc `
            -Direction Outbound `
            -Action Block `
            -Profile Any `
            -Enabled True `
            -Program $item.Path `
            -RemoteAddress $NonLoopbackRanges | Out-Null
        Write-Output "APPLIED_RULE: $ruleName -> $($item.Path)"
    }
}
