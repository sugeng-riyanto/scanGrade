<#
.SYNOPSIS
    Read-only preflight of the isolated performance runner (Windows side and inside the distro).

.DESCRIPTION
    Changes nothing. Checks WSL, the dedicated distro and its isolation, the users, sudoers,
    the egress block, PostgreSQL/Redis/PostgREST versions, the signing key's ownership and
    isolation, the runner config and policy, the runner service and the resources the distro
    sees. Prints PASS / WARN / FAIL lines and exits 1 when any required check fails.

.EXAMPLE
    PS> .\Test-IsolatedRunner.ps1
#>
[CmdletBinding()]
param(
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')]
    [string]$DistroName = 'scangrade-perf'
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'IsolatedRunner.Common.ps1')

$failed = 0
function Write-Check {
    param([string]$Status, [string]$Name, [string]$Detail)
    $color = 'Green'
    if ($Status -eq 'WARN') { $color = 'Yellow' }
    if ($Status -eq 'FAIL') { $color = 'Red'; $script:failed++ }
    Write-Host ('{0,-5} {1,-26} {2}' -f $Status, $Name, $Detail) -ForegroundColor $color
}

Write-Step 'Windows'
$build = [Environment]::OSVersion.Version.Build
if ($build -ge 19045) { Write-Check 'PASS' 'windows/build' "$build" } else { Write-Check 'FAIL' 'windows/build' "$build (19045+ required)" }
$wslVersion = Get-WslVersionInfo
if ($null -ne $wslVersion -and $wslVersion -ge [version]'2.0.0') { Write-Check 'PASS' 'wsl/version' "$wslVersion" }
else { Write-Check 'FAIL' 'wsl/version' 'Store WSL 2.0+ required (wsl.exe --update)' }

$distros = Get-WslDistroList
if ($distros -contains $DistroName) { Write-Check 'PASS' 'wsl/distro' $DistroName }
else {
    Write-Check 'FAIL' 'wsl/distro' "$DistroName not found (run Setup-IsolatedRunner.ps1)"
    Write-Host ''
    Write-Host "preflight: $failed check(s) FAILED"
    exit 1
}
$ver = Get-WslDistroVersion -Distro $DistroName
if ($ver -eq 2) { Write-Check 'PASS' 'wsl/distro-version' 'WSL 2' } else { Write-Check 'FAIL' 'wsl/distro-version' "WSL $ver" }

$wslconfig = Join-Path $env:USERPROFILE '.wslconfig'
if (Test-Path -LiteralPath $wslconfig) {
    $text = Get-Content -LiteralPath $wslconfig -Raw
    foreach ($key in @('memory', 'processors')) {
        if ($text -match "(?im)^\s*$key\s*=\s*(\S+)") { Write-Check 'PASS' ".wslconfig/$key" $Matches[1] }
        else { Write-Check 'WARN' ".wslconfig/$key" 'not set (see README)' }
    }
    if ($text -match '(?im)^\s*networkingMode\s*=\s*mirrored') {
        Write-Check 'WARN' '.wslconfig/networking' 'mirrored: loopback services are shared with Windows; nat is recommended'
    }
} else {
    Write-Check 'WARN' '.wslconfig' 'absent (WSL uses half the RAM and all CPUs; see README)'
}

Write-Step "Inside $DistroName (read-only)"
$preflightText = [System.IO.File]::ReadAllText((Join-Path $PSScriptRoot 'linux\preflight.sh'), [System.Text.Encoding]::UTF8)
$r = Invoke-InDistro -Distro $DistroName -Command @('/bin/bash', '-s') -InputText $preflightText -Capture
foreach ($line in ($r.Output -split "`r?`n")) {
    if ($line -match '^(PASS|WARN|FAIL)\s+(\S+)\s+(.*)$') { Write-Check $Matches[1] $Matches[2] $Matches[3] }
    elseif ($line.Trim() -ne '' -and $line -notmatch '^preflight:') { Write-Host $line }
}
if ($r.Error.Trim() -ne '') { Write-Host $r.Error -ForegroundColor DarkYellow }
if ($r.ExitCode -ne 0 -and $failed -eq 0) { Write-Check 'FAIL' 'preflight.sh' "exit $($r.ExitCode)" }

Write-Host ''
if ($failed -gt 0) {
    Write-Host "preflight: $failed check(s) FAILED" -ForegroundColor Red
    exit 1
}
Write-Host 'preflight: all required checks passed' -ForegroundColor Green
exit 0
