<#
.SYNOPSIS
    Starts the isolated runner: keeps the distro alive, loads the egress block, starts the runner.

.DESCRIPTION
    WSL stops an idle distro, which would take the runner offline. This starts a hidden
    keep-alive process for the distro, refuses to start the runner unless the loopback-only
    egress block for sgperf-app is loaded, then starts the runner service.
    -RegisterAtLogon adds a per-user scheduled task that runs this script at sign-in.

.EXAMPLE
    PS> .\Start-IsolatedRunner.ps1
.EXAMPLE
    PS> .\Start-IsolatedRunner.ps1 -RegisterAtLogon
#>
[CmdletBinding()]
param(
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')]
    [string]$DistroName = 'scangrade-perf',
    [string]$InstallPath = (Join-Path $env:SystemDrive 'WSL\scangrade-perf'),
    [switch]$RegisterAtLogon
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'IsolatedRunner.Common.ps1')

if ((Get-WslDistroList) -notcontains $DistroName) { throw "$DistroName not found (run Setup-IsolatedRunner.ps1)." }

$pidFile = Join-Path $InstallPath 'keepalive.pid'
$alive = $false
if (Test-Path -LiteralPath $pidFile) {
    $old = Get-Process -Id ([int](Get-Content -LiteralPath $pidFile -Raw).Trim()) -ErrorAction SilentlyContinue
    if ($null -ne $old -and $old.ProcessName -eq 'wsl') { $alive = $true }
}
if (-not $alive) {
    New-Item -ItemType Directory -Force -Path $InstallPath | Out-Null
    $p = Start-Process -FilePath (Get-WslExePath) -WindowStyle Hidden -PassThru `
        -ArgumentList @('-d', $DistroName, '-u', 'root', '--exec', '/usr/bin/sleep', 'infinity')
    Set-Content -LiteralPath $pidFile -Value $p.Id -Encoding ASCII
    Start-Sleep -Seconds 3
    Write-Host "Keep-alive started (PID $($p.Id))."
} else {
    Write-Host 'Keep-alive already running.'
}

$r = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/systemctl', 'start', 'scangrade-perf-egress.service') -Capture
$t = Invoke-InDistro -Distro $DistroName -Command @('/usr/sbin/nft', 'list', 'table', 'inet', 'scangrade_perf') -Capture
if ($r.ExitCode -ne 0 -or $t.ExitCode -ne 0) {
    throw 'The egress block for sgperf-app is not loaded; the runner was NOT started. Run Test-IsolatedRunner.ps1.'
}
Write-Host 'Egress block loaded (sgperf-app: loopback only).'

$unit = Get-RunnerServiceName -Distro $DistroName
if ($null -eq $unit) { throw 'The runner is not registered yet (Setup-IsolatedRunner.ps1).' }
$r = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/systemctl', 'start', $unit) -Capture
if ($r.ExitCode -ne 0) { throw "Could not start ${unit}: $($r.Error)" }
$s = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/systemctl', 'is-active', $unit) -Capture
Write-Host "$unit : $($s.Output.Trim())"

if ($RegisterAtLogon) {
    $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arg = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -DistroName {1} -InstallPath "{2}"' -f `
        (Join-Path $PSScriptRoot 'Start-IsolatedRunner.ps1'), $DistroName, $InstallPath
    $action = New-ScheduledTaskAction -Execute $exe -Argument $arg
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User ([Environment]::UserDomainName + '\' + [Environment]::UserName)
    Register-ScheduledTask -TaskName 'ScanGrade isolated perf runner' -Action $action -Trigger $trigger `
        -Description 'Starts the scangrade-perf WSL runner at sign-in' -Force | Out-Null
    Write-Host "Scheduled task 'ScanGrade isolated perf runner' registered (runs at sign-in)."
}
