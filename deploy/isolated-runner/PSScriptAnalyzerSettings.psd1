# PSScriptAnalyzer settings for the isolated runner scripts:
#   Invoke-ScriptAnalyzer -Path deploy/isolated-runner -Recurse -Settings deploy/isolated-runner/PSScriptAnalyzerSettings.psd1
@{
    Severity     = @('Error', 'Warning')
    # These are interactive console scripts for the owner: Write-Host (with colours) is the
    # intended output channel, not a pipeline result.
    ExcludeRules = @('PSAvoidUsingWriteHost')
    Rules        = @{
        PSUseCompatibleSyntax = @{
            Enable         = $true
            TargetVersions = @('5.1', '7.4')
        }
    }
}
