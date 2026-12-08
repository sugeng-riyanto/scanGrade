<#
.SYNOPSIS
    Sets up the dedicated WSL2 distro that serves as ScanGrade's isolated performance runner.

.DESCRIPTION
    Run from an elevated Windows PowerShell 5.1 (or PowerShell 7) prompt in the repository's
    deploy\isolated-runner folder. Steps, each safe to repeat:

      1. checks the prerequisites: administrator, Windows build, virtualization, WSL 2;
      2. imports a dedicated Ubuntu 24.04 distro (default name scangrade-perf) from Canonical's
         WSL image, verified against its SHA256SUMS; an existing distro of that name is reused;
      3. writes /etc/wsl.conf inside it (systemd on, Windows drives NOT mounted, no Windows
         interop, Windows PATH not appended) and restarts the distro;
      4. copies the Linux scripts in and runs linux/setup-distro.sh as root (users, sudoers,
         egress block, PostgreSQL 16, Redis 7.4.7, PostgREST 12.2.3, signer helper);
      5. registers the GitHub Actions runner: the one-time registration token is read with
         Read-Host -AsSecureString, piped to the distro on stdin, and never stored or shown;
      6. generates the Ed25519 signing key inside the distro and prints ONLY the public key.

    It never touches the repository settings, the release host, or any production system.

.PARAMETER DistroName
    Name of the dedicated distro. Default: scangrade-perf.

.PARAMETER InstallPath
    Folder for the distro's virtual disk. Default: C:\WSL\scangrade-perf.

.PARAMETER RunnerName
    Name shown under Settings > Actions > Runners. Default: scangrade-perf-<COMPUTERNAME>.

.PARAMETER SkipRegister
    Do everything except registering the Actions runner.

.PARAMETER SkipKeygen
    Do everything except generating the signing key.

.EXAMPLE
    PS> Set-ExecutionPolicy -Scope Process Bypass
    PS> .\Setup-IsolatedRunner.ps1
#>
[CmdletBinding()]
param(
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')]
    [string]$DistroName = 'scangrade-perf',
    [string]$InstallPath = (Join-Path $env:SystemDrive 'WSL\scangrade-perf'),
    [ValidatePattern('^[A-Za-z0-9._-]{1,60}$')]
    [string]$RunnerName = ('scangrade-perf-' + $env:COMPUTERNAME),
    [switch]$SkipRegister,
    [switch]$SkipKeygen
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'IsolatedRunner.Common.ps1')

$RootfsBase = 'https://cloud-images.ubuntu.com/wsl/releases/24.04/current'
$RootfsName = 'ubuntu-noble-wsl-amd64-wsl.rootfs.tar.gz'
$RepoRunnersUrl = 'https://github.com/sugeng-riyanto/scanGrade/settings/actions/runners/new?arch=x64&os=linux'
$WslConf = @'
# Written by Setup-IsolatedRunner.ps1. The runner must not see or start anything on Windows.
[boot]
systemd=true

[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[network]
generateResolvConf=true
'@

# -- 1. prerequisites --
Write-Step 'Checking prerequisites'
if (-not (Test-IsAdministrator)) {
    throw 'Run this from an elevated PowerShell (Run as administrator).'
}
$build = [Environment]::OSVersion.Version.Build
if ($build -lt 19045) {
    throw "Windows build $build is too old. Windows 10 22H2 (19045) or Windows 11 is required."
}
Write-Host "Windows build $build : OK"

$hyper = (Get-CimInstance -ClassName Win32_ComputerSystem).HypervisorPresent
$fw = @(Get-CimInstance -ClassName Win32_Processor | ForEach-Object { $_.VirtualizationFirmwareEnabled })
if (-not $hyper -and ($fw -notcontains $true)) {
    throw 'Hardware virtualization is off. Enable VT-x/AMD-V (SVM) in the BIOS/UEFI, then run again.'
}
Write-Host 'Virtualization: OK'

foreach ($feature in @('Microsoft-Windows-Subsystem-Linux', 'VirtualMachinePlatform')) {
    $state = (Get-WindowsOptionalFeature -Online -FeatureName $feature).State
    if ($state -ne 'Enabled') {
        throw "Windows feature $feature is $state. Run:  wsl.exe --install --no-distribution  then restart Windows and run this script again."
    }
}
Write-Host 'WSL features: OK'

$wslVersion = Get-WslVersionInfo
if ($null -eq $wslVersion -or $wslVersion -lt [version]'2.0.0') {
    throw 'WSL from the Microsoft Store (2.0 or newer) is required for systemd. Run:  wsl.exe --update'
}
Write-Host "WSL $wslVersion : OK"
[void](Invoke-WslCommand -ArgumentList @('--set-default-version', '2') -Capture)

# -- 2. the dedicated distro --
Write-Step "Distro $DistroName"
if ((Get-WslDistroList) -contains $DistroName) {
    Write-Host "$DistroName already exists; reusing it."
} else {
    $tmp = Join-Path $env:TEMP ('scangrade-perf-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $tar = Join-Path $tmp $RootfsName
        $sums = Join-Path $tmp 'SHA256SUMS'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Write-Host "Downloading $RootfsBase/$RootfsName ..."
        $old = $ProgressPreference
        $ProgressPreference = 'SilentlyContinue'   # the progress bar makes 5.1 downloads very slow
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$RootfsBase/SHA256SUMS" -OutFile $sums
            Invoke-WebRequest -UseBasicParsing -Uri "$RootfsBase/$RootfsName" -OutFile $tar
        } finally {
            $ProgressPreference = $old
        }
        $line = Get-Content -LiteralPath $sums | Where-Object { $_ -match ([regex]::Escape($RootfsName) + '$') } | Select-Object -First 1
        if (-not $line) { throw "SHA256SUMS does not list $RootfsName" }
        $expected = ($line -split '\s+')[0].ToLowerInvariant()
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $tar).Hash.ToLowerInvariant()
        if ($expected -ne $actual) { throw "Checksum mismatch for $RootfsName (expected $expected, got $actual)" }
        Write-Host "SHA256 verified: $actual"
        New-Item -ItemType Directory -Force -Path $InstallPath | Out-Null
        $r = Invoke-WslCommand -ArgumentList @('--import', $DistroName, $InstallPath, $tar, '--version', '2') -Capture
        if ($r.ExitCode -ne 0) { throw "wsl --import failed: $($r.Output) $($r.Error)" }
        Write-Host "Imported $DistroName into $InstallPath"
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}
if ((Get-WslDistroVersion -Distro $DistroName) -ne 2) {
    throw "$DistroName is not a WSL 2 distro. Convert it with:  wsl.exe --set-version $DistroName 2"
}

# -- 3. /etc/wsl.conf --
Write-Step 'Writing /etc/wsl.conf (no Windows drives, no interop, systemd on)'
$r = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/dd', 'of=/etc/wsl.conf', 'status=none') -InputText $WslConf -Capture
if ($r.ExitCode -ne 0) { throw "could not write /etc/wsl.conf: $($r.Error)" }
[void](Invoke-WslCommand -ArgumentList @('--terminate', $DistroName) -Capture)
Start-Sleep -Seconds 3
$r = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/ps', '-o', 'comm=', '-p', '1') -Capture
if ($r.Output.Trim() -ne 'systemd') { throw "systemd did not start in $DistroName (PID 1 is '$($r.Output.Trim())')." }
Write-Host 'systemd is PID 1; Windows drives are not mounted.'

Write-Host ''
Write-Host 'Resources: .wslconfig applies to ALL WSL 2 distros on this PC, so this script does not edit it.' -ForegroundColor Yellow
Write-Host "Recommended in $env:USERPROFILE\.wslconfig (then: wsl.exe --shutdown):"
Write-Host '    [wsl2]'
Write-Host '    memory=8GB'
Write-Host '    processors=4'
Write-Host '    networkingMode=nat'
$wslconfig = Join-Path $env:USERPROFILE '.wslconfig'
if (Test-Path -LiteralPath $wslconfig) {
    Write-Host "Current ${wslconfig}:"
    Get-Content -LiteralPath $wslconfig | ForEach-Object { Write-Host "    $_" }
} else {
    Write-Host "($wslconfig does not exist yet: WSL uses half the RAM and all processors.)"
}

# -- 4. Linux setup --
Write-Step 'Copying the Linux scripts and running setup-distro.sh (several minutes)'
Copy-LinuxFilesToDistro -Distro $DistroName -Root $PSScriptRoot
$r = Invoke-InDistro -Distro $DistroName -Command @('/bin/bash', "$script:DistroSetupDir/linux/setup-distro.sh")
if ($r.ExitCode -ne 0) { throw "setup-distro.sh failed with exit code $($r.ExitCode)" }

# -- 5. runner registration --
if ($SkipRegister) {
    Write-Step 'Runner registration skipped (-SkipRegister)'
} else {
    Write-Step "Registering the Actions runner '$RunnerName'"
    $already = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/test', '-f', '/home/sgperf/actions-runner/.runner') -Capture
    if ($already.ExitCode -eq 0) {
        Write-Host 'Already registered; skipping. (Unregister first to change it; see README.)'
    } else {
        Write-Host "Open $RepoRunnersUrl"
        Write-Host 'and copy ONLY the token from the "./config.sh --url ... --token XXXX" line.'
        Write-Host 'The token is valid for one hour. It is not shown, saved or logged here.'
        $secure = Read-Host -AsSecureString -Prompt 'Registration token'
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try {
            $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            if ([string]::IsNullOrWhiteSpace($plain)) { throw 'No token entered.' }
            $r = Invoke-InDistro -Distro $DistroName -Command @('/bin/bash', "$script:DistroSetupDir/linux/register-runner.sh", $RunnerName) -InputText ($plain.Trim() + "`n")
        } finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            $plain = $null
            $secure.Dispose()
        }
        if ($r.ExitCode -ne 0) { throw "register-runner.sh failed with exit code $($r.ExitCode)" }
    }
}

# -- 6. signing key --
if ($SkipKeygen) {
    Write-Step 'Key generation skipped (-SkipKeygen)'
} else {
    Write-Step 'Generating the Ed25519 signing key (the private key never leaves the distro)'
    $r = Invoke-InDistro -Distro $DistroName -Command @('/bin/bash', "$script:DistroSetupDir/linux/keygen.sh") -Capture
    if ($r.ExitCode -ne 0) { throw "keygen.sh failed: $($r.Error)" }
    $pem = [regex]::Match($r.Output, '-----BEGIN PUBLIC KEY-----[\s\S]+?-----END PUBLIC KEY-----')
    if (-not $pem.Success) { throw 'keygen.sh did not print a public key.' }
    $pubPath = Join-Path $InstallPath 'runner.pub'
    [System.IO.File]::WriteAllText($pubPath, ($pem.Value -replace "`r`n", "`n") + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Write-Host ''
    Write-Host 'PUBLIC key (safe to share; the release host needs it as /etc/scangrade/isolated-perf/runner.pub):' -ForegroundColor Green
    Write-Host $pem.Value
    Write-Host "Saved a copy to $pubPath"
}

Write-Step 'Done'
Write-Host 'Next (see deploy\isolated-runner\README.md):'
Write-Host '  1. .\Test-IsolatedRunner.ps1           (read-only preflight)'
Write-Host '  2. GitHub: create environment "isolated-perf" with you as required reviewer, branch main only'
Write-Host '  3. After the merge: put the tooling revision in policy.json on the release host AND the runner'
Write-Host '  4. .\Start-IsolatedRunner.ps1          (keeps the distro and runner running)'
