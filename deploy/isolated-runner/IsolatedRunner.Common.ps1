# Shared helpers for the isolated runner PowerShell scripts. Windows PowerShell 5.1 compatible.
# Dot-sourced by Setup-, Test-, Start- and Stop-IsolatedRunner.ps1; not meant to be run alone.

Set-StrictMode -Version 2.0

$script:LinuxFiles = @(
    'linux/setup-distro.sh', 'linux/register-runner.sh', 'linux/unregister-runner.sh',
    'linux/keygen.sh', 'linux/preflight.sh', 'linux/sign-report', 'linux/job-started-hook.sh',
    'runner.config.example.json'
)
$script:DistroSetupDir = '/opt/scangrade-perf/setup'

function Get-WslExePath {
    return (Join-Path $env:SystemRoot 'System32\wsl.exe')
}

function ConvertTo-WindowsArgument {
    # Quote one argument the way the Windows C runtime parses a command line.
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Value)
    if ($Value -ne '' -and $Value -notmatch '[\s"]') { return $Value }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $slashes = 0
    foreach ($ch in $Value.ToCharArray()) {
        if ($ch -eq '\') { $slashes++; continue }
        if ($ch -eq '"') { [void]$sb.Append('\' * ($slashes * 2 + 1)); [void]$sb.Append('"'); $slashes = 0; continue }
        if ($slashes -gt 0) { [void]$sb.Append('\' * $slashes); $slashes = 0 }
        [void]$sb.Append($ch)
    }
    if ($slashes -gt 0) { [void]$sb.Append('\' * ($slashes * 2)) }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Invoke-WslCommand {
    <#
      Runs wsl.exe with the given arguments. Optional -InputText is written to its stdin as
      UTF-8 without BOM, with LF line endings (so a token or a script arrives byte-exact and
      never appears on a command line). -Capture returns stdout/stderr instead of streaming.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string[]]$ArgumentList,
        [string]$InputText,
        [switch]$Capture
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = Get-WslExePath
    $psi.Arguments = ($ArgumentList | ForEach-Object { ConvertTo-WindowsArgument $_ }) -join ' '
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.EnvironmentVariables['WSL_UTF8'] = '1'
    if ($Capture) {
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
        $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    }
    $proc = [System.Diagnostics.Process]::Start($psi)
    if ($PSBoundParameters.ContainsKey('InputText') -and $null -ne $InputText) {
        $bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes(($InputText -replace "`r`n", "`n"))
        $proc.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
        $proc.StandardInput.BaseStream.Flush()
    }
    $proc.StandardInput.Close()
    $out = ''
    $err = ''
    if ($Capture) {
        $errTask = $proc.StandardError.ReadToEndAsync()
        $out = $proc.StandardOutput.ReadToEnd()
        $err = $errTask.Result
    }
    $proc.WaitForExit()
    return [pscustomobject]@{
        ExitCode = $proc.ExitCode
        Output   = ($out -replace "`0", '')
        Error    = ($err -replace "`0", '')
    }
}

function Invoke-InDistro {
    # Runs a program inside the distro as root, without a shell in between (--exec).
    param(
        [Parameter(Mandatory = $true)][string]$Distro,
        [Parameter(Mandatory = $true)][AllowEmptyString()][string[]]$Command,
        [string]$InputText,
        [switch]$Capture,
        [string]$User = 'root'
    )
    $argList = @('-d', $Distro, '-u', $User, '--exec') + $Command
    if ($PSBoundParameters.ContainsKey('InputText')) {
        return Invoke-WslCommand -ArgumentList $argList -InputText $InputText -Capture:$Capture
    }
    return Invoke-WslCommand -ArgumentList $argList -Capture:$Capture
}

function Test-IsAdministrator {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($id)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-WslDistroList {
    $r = Invoke-WslCommand -ArgumentList @('--list', '--quiet') -Capture
    if ($r.ExitCode -ne 0) { return @() }
    return @($r.Output -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' })
}

function Get-WslDistroVersion {
    param([Parameter(Mandatory = $true)][string]$Distro)
    $r = Invoke-WslCommand -ArgumentList @('--list', '--verbose') -Capture
    foreach ($line in ($r.Output -split "`r?`n")) {
        $parts = @($line.Trim().TrimStart('*').Trim() -split '\s+')
        if ($parts.Count -ge 3 -and $parts[0] -eq $Distro) { return [int]$parts[-1] }
    }
    return 0
}

function Get-WslVersionInfo {
    $r = Invoke-WslCommand -ArgumentList @('--version') -Capture
    if ($r.ExitCode -ne 0) { return $null }
    $m = [regex]::Match($r.Output, '(?m)^\s*WSL[^:\r\n]*:\s*([0-9]+(\.[0-9]+)+)')
    if (-not $m.Success) { return $null }
    return [version]$m.Groups[1].Value
}

function Copy-FileToDistro {
    # Copies a text file into the distro through stdin (automount is off, so the distro
    # cannot read Windows paths). Line endings become LF.
    param(
        [Parameter(Mandatory = $true)][string]$Distro,
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination,
        [string]$Mode = '0644'
    )
    $text = [System.IO.File]::ReadAllText($Source, [System.Text.Encoding]::UTF8)
    $dir = $Destination.Substring(0, $Destination.LastIndexOf('/'))
    $r = Invoke-InDistro -Distro $Distro -Command @('/usr/bin/install', '-d', '-m', '0755', $dir) -Capture
    if ($r.ExitCode -ne 0) { throw "mkdir $dir failed in ${Distro}: $($r.Error)" }
    $r = Invoke-InDistro -Distro $Distro -Command @('/usr/bin/dd', "of=$Destination", 'status=none') -InputText $text -Capture
    if ($r.ExitCode -ne 0) { throw "copy to $Destination failed: $($r.Error)" }
    $r = Invoke-InDistro -Distro $Distro -Command @('/usr/bin/chmod', $Mode, $Destination) -Capture
    if ($r.ExitCode -ne 0) { throw "chmod $Destination failed: $($r.Error)" }
}

function Copy-LinuxFilesToDistro {
    param([Parameter(Mandatory = $true)][string]$Distro, [Parameter(Mandatory = $true)][string]$Root)
    foreach ($rel in $script:LinuxFiles) {
        $src = Join-Path $Root ($rel -replace '/', '\')
        if (-not (Test-Path -LiteralPath $src)) { throw "missing $src" }
        $name = Split-Path -Leaf $src
        $dest = "$script:DistroSetupDir/$rel"
        $mode = '0644'
        if ($name -like '*.sh' -or $name -eq 'sign-report') { $mode = '0755' }
        Copy-FileToDistro -Distro $Distro -Source $src -Destination $dest -Mode $mode
    }
}

function Write-Step {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host ''
    Write-Host "== $Message" -ForegroundColor Cyan
}

function Get-RunnerServiceName {
    param([Parameter(Mandatory = $true)][string]$Distro)
    $r = Invoke-InDistro -Distro $Distro -Command @('/usr/bin/cat', '/home/sgperf/actions-runner/.service') -Capture
    if ($r.ExitCode -ne 0) { return $null }
    $name = $r.Output.Trim()
    if ($name -match '^actions\.runner\.[A-Za-z0-9._-]+\.service$') { return $name }
    return $null
}
