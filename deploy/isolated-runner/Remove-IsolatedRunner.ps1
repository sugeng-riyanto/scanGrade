<#
.SYNOPSIS
    Deregisters the Actions runner (and optionally deletes the distro).

.DESCRIPTION
    Reads the one-time removal token (Settings > Actions > Runners > the runner > Remove)
    with Read-Host -AsSecureString and pipes it to the distro; it is never stored or shown.
    -DeleteDistro then unregisters the distro, which destroys its disk INCLUDING the signing
    key. A new key means updating runner.pub on the release host.

.EXAMPLE
    PS> .\Remove-IsolatedRunner.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')]
    [string]$DistroName = 'scangrade-perf',
    [switch]$DeleteDistro
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'IsolatedRunner.Common.ps1')

if ((Get-WslDistroList) -notcontains $DistroName) { throw "$DistroName not found." }
if ($PSCmdlet.ShouldProcess($DistroName, 'deregister the GitHub Actions runner')) {
    Copy-LinuxFilesToDistro -Distro $DistroName -Root $PSScriptRoot
    $secure = Read-Host -AsSecureString -Prompt 'Removal token'
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        if ([string]::IsNullOrWhiteSpace($plain)) { throw 'No token entered.' }
        $r = Invoke-InDistro -Distro $DistroName -Command @('/bin/bash', "$script:DistroSetupDir/linux/unregister-runner.sh") -InputText ($plain.Trim() + "`n")
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        $plain = $null
        $secure.Dispose()
    }
    if ($r.ExitCode -ne 0) { throw "unregister-runner.sh failed with exit code $($r.ExitCode)" }
}
if ($DeleteDistro -and $PSCmdlet.ShouldProcess($DistroName, 'DELETE the distro and its signing key')) {
    $u = Invoke-WslCommand -ArgumentList @('--unregister', $DistroName) -Capture
    if ($u.ExitCode -ne 0) { throw "wsl --unregister failed: $($u.Error)" }
    Write-Host "$DistroName deleted."
}
