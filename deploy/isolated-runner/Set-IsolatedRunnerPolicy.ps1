<#
.SYNOPSIS
    Pins the runner's policy (tooling revision and limits) and prints the policy.json for the
    release host. Run after the reviewed runner change is merged, and again whenever the
    runner tooling changes.

.DESCRIPTION
    The release host accepts a report only when its workflow_revision equals the one pinned in
    /etc/scangrade/isolated-perf/policy.json. The runner refuses to measure unless its own
    copy of the policy pins the same revision, so both must be updated together. The tooling
    revision is the last commit on main that changed the runner tooling; compute it on any
    checkout of main with:
        python3 deploy/isolated-runner/job/run_isolated_perf.py --print-tooling-revision
    This script edits only /etc/scangrade-perf-runner/config.json inside the distro.

.EXAMPLE
    PS> .\Set-IsolatedRunnerPolicy.ps1 -WorkflowRevision 0123456789abcdef0123456789abcdef01234567
#>
[CmdletBinding(SupportsShouldProcess = $true, DefaultParameterSetName = 'Repo')]
param(
    [Parameter(Mandatory = $true, ParameterSetName = 'Revision')]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$WorkflowRevision,
    [Parameter(Mandatory = $true, ParameterSetName = 'Repo')]
    [string]$RepoPath,
    [ValidatePattern('^[A-Za-z0-9._-]{1,40}$')]
    [string]$DistroName = 'scangrade-perf',
    [ValidateRange(1024, 65535)][int]$Port = 8030,
    [ValidateRange(60, 2592000)][int]$MaxAgeSeconds = 86400,
    [ValidateRange(1, 500)][int]$MinSessions = 50,
    [ValidateRange(1, 600000)][int]$MaxP95Ms = 4900
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'IsolatedRunner.Common.ps1')

# Must equal TOOL_PATHS in job/run_isolated_perf.py (a unit test checks this).
$ToolPaths = @('.github/workflows/isolated-perf-runner.yml', 'deploy/isolated-runner/job',
    'deploy/perf_gate.py', 'deploy/claims_gate.py', 'loadtest_concurrent.py',
    'deploy/isolated_perf_verifier.py')

if ($PSCmdlet.ParameterSetName -eq 'Repo') {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'git is not on PATH. Install Git for Windows or pass -WorkflowRevision.' }
    & git -C $RepoPath fetch --quiet origin main
    if ($LASTEXITCODE -ne 0) { throw "git fetch origin main failed in $RepoPath" }
    $WorkflowRevision = (& git -C $RepoPath log -1 --format=%H origin/main -- @ToolPaths | Out-String).Trim()
    if ($WorkflowRevision -notmatch '^[0-9a-f]{40}$') { throw "could not compute the tooling revision from origin/main in $RepoPath" }
    Write-Host "Tooling revision on origin/main: $WorkflowRevision"
}

$policy = [ordered]@{
    workflow_revision = $WorkflowRevision
    port              = $Port
    max_age_seconds   = $MaxAgeSeconds
    min_sessions      = $MinSessions
    max_p95_ms        = $MaxP95Ms
}
$policyJson = $policy | ConvertTo-Json -Compress

if ($PSCmdlet.ShouldProcess("${DistroName}:/etc/scangrade-perf-runner/config.json", 'pin policy')) {
    $cfg = '/etc/scangrade-perf-runner/config.json'
    $filter = '.policy = $p | .port = $p.port'
    $r = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/jq', '--argjson', 'p', $policyJson, $filter, $cfg) -Capture
    if ($r.ExitCode -ne 0) { throw "jq failed: $($r.Error)" }
    $w = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/dd', "of=$cfg.new", 'status=none') -InputText $r.Output -Capture
    if ($w.ExitCode -ne 0) { throw "could not write ${cfg}.new: $($w.Error)" }
    $m = Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/mv', "$cfg.new", $cfg) -Capture
    if ($m.ExitCode -ne 0) { throw "could not replace ${cfg}: $($m.Error)" }
    [void](Invoke-InDistro -Distro $DistroName -Command @('/usr/bin/chmod', '0644', $cfg) -Capture)
    Write-Host "Runner policy pinned to $WorkflowRevision."
}

$pretty = $policy | ConvertTo-Json
$out = Join-Path (Get-Location) 'policy.json'
if ($PSCmdlet.ShouldProcess($out, 'write policy.json for the release host')) {
    [System.IO.File]::WriteAllText($out, $pretty + "`n", (New-Object System.Text.UTF8Encoding($false)))
}
Write-Host ''
Write-Host "policy.json for the release host (saved to $out unless -WhatIf):" -ForegroundColor Green
Write-Host $pretty
Write-Host ''
Write-Host 'On the release host: sudo bash deploy/isolated-runner/release-host/install-trust.sh --verifier deploy/isolated_perf_verifier.py --policy policy.json --pub runner.pub --apply'
