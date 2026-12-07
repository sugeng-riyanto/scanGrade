<#
.SYNOPSIS
    Stops the isolated runner service and the distro.

.DESCRIPTION
    Refuses while a job is running (that would cancel a measurement) unless -Force is given.
    Stops the runner service, ends the keep-alive process and terminates the distro.
    -UnregisterLogonTask also removes the scheduled task created by Start-IsolatedRunner.ps1.

.EXAMPLE
    PS> .\Stop-IsolatedRunner.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')]
    [string]$DistroName = 'scangrade-perf',
    [string]$InstallPath = (Join-Path $env:SystemDrive 'WSL\scangrade-perf'),
    [switch]$Force,
    [switch]$UnregisterLogonTask
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'IsolatedRunner.Common.ps1')

if ((Get-WslDistroList) -notcontains $DistroName) { throw "$DistroName not found." }

$busy = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/pgrep', '-f', 'Runner.Worker') -Capture
if ($busy.ExitCode -eq 0 -and -not $Force) {
    throw 'A job is running on the runner. Wait for it to finish, or use -Force to cancel it.'
}

if ($PSCmdlet.ShouldProcess($DistroName, 'stop the runner service and terminate the distro')) {
    $unit = Get-RunnerServiceName -Distro $DistroName
    if ($null -ne $unit) {
        [void](Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/systemctl', 'stop', $unit) -Capture)
        Write-Host "$unit stopped."
    }
    $pidFile = Join-Path $InstallPath 'keepalive.pid'
    if (Test-Path -LiteralPath $pidFile) {
        $p = Get-Process -Id ([int](Get-Content -LiteralPath $pidFile -Raw).Trim()) -ErrorAction SilentlyContinue
        if ($null -ne $p -and $p.ProcessName -eq 'wsl') { Stop-Process -Id $p.Id -Force }
        Remove-Item -LiteralPath $pidFile -Force
    }
    [void](Invoke-WslCommand -ArgumentList @('--terminate', $DistroName) -Capture)
    Write-Host "$DistroName terminated."
    if ($UnregisterLogonTask) {
        Unregister-ScheduledTask -TaskName 'ScanGrade isolated perf runner' -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host 'Scheduled task removed.'
    }
}
