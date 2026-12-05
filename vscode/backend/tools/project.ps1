[CmdletBinding(DefaultParameterSetName = 'Export')]
param(
    [Parameter(Mandatory = $true)][ValidateSet('Export', 'Review', 'Apply', 'Result')][string]$Action,
    [Parameter(Mandatory = $true, ParameterSetName = 'Export')][string]$Project,
    [Parameter(Mandatory = $true, ParameterSetName = 'Review')]
    [Parameter(Mandatory = $true, ParameterSetName = 'Apply')][string]$Package,
    [Parameter(Mandatory = $true, ParameterSetName = 'Apply')][string]$PlanFile,
    [Parameter(Mandatory = $true, ParameterSetName = 'Result')][string]$Result,
    [Parameter(Mandatory = $true, ParameterSetName = 'Export')]
    [Parameter(Mandatory = $true, ParameterSetName = 'Review')]
    [Parameter(Mandatory = $true, ParameterSetName = 'Apply')][string]$Output,
    [Parameter(ParameterSetName = 'Export')]
    [Parameter(ParameterSetName = 'Apply')][ValidateRange(30, 1800)][int]$TimeoutSeconds = 300,
    [string]$CodesysRoot = 'C:\Program Files\CODESYS 3.5.21.40\CODESYS'
)

$ErrorActionPreference = 'Stop'
if ($Action -ne $PSCmdlet.ParameterSetName) {
    throw "Arguments do not match the $Action action. See README.md."
}
$tree = Join-Path $PSScriptRoot 'tree.ps1'
switch ($Action) {
    'Apply' {
        $Package = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Package)
        $PlanFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PlanFile)
        $Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
        & (Join-Path $PSScriptRoot 'apply.ps1') -Package $Package -PlanFile $PlanFile -Output $Output -CodesysRoot $CodesysRoot -TimeoutSeconds $TimeoutSeconds
        return
    }
    'Review' {
        $Package = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Package)
        $Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
        & $tree -Action Review -Package $Package -Output $Output -CodesysRoot $CodesysRoot
        return
    }
    'Result' {
        $Result = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Result)
        $details = (& $tree -Action Result -Package $Result -CodesysRoot $CodesysRoot | Out-String) | ConvertFrom-Json
        Write-Output "$($details.status) | $($details.summary)"
        foreach ($change in $details.changes) {
            Write-Output "  $($change.operation) $($change.part) $($change.before_path) -> $($change.after_path) [$($change.guid)]"
        }
        $builds = $details.builds | ForEach-Object { "$($_.phase) $($_.errors)/$($_.warnings)" }
        Write-Output "  Builds (errors/warnings): $($builds -join ', ')"
        Write-Output "  Native: $($details.preservation_checks -join ', '); repeat export OK"
        Write-Output "  Project $($details.project)"
        Write-Output "  Tree    $($details.tree)"
        Write-Output "  SHA-256 $($details.completion_sha256) | $($details.file_count) files"
        Write-Output $details.limitations
        return
    }
}

$codesysExe = Join-Path $CodesysRoot 'Common\CODESYS.exe'
if (-not (Test-Path -LiteralPath $codesysExe -PathType Leaf)) { throw "CODESYS not found: $codesysExe" }
$version = (Get-Item -LiteralPath $codesysExe).VersionInfo.FileVersion
if ($version -ne '3.5.21.40') { throw "Export requires CODESYS 3.5.21.40, found: $version" }
$profile = 'CODESYS V3.5 SP21 Patch 4'
$Project = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Project)
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
& $tree -Action PrepareExport -Package $Project -Output $Output -CodesysRoot $CodesysRoot | Out-Null
$staging = $Output + '.partial'
$sessionPath = Join-Path $staging 'session.json'
$script = Join-Path $PSScriptRoot 'export_tree.py'
$previousSession = $env:CODESYS_GIT_EXPORT_SESSION
$process = $null
$launch = [ordered]@{ status = 'starting'; profile = $profile; version = $version }
try {
    $env:CODESYS_GIT_EXPORT_SESSION = $sessionPath
    $arguments = @(('--profile="{0}"' -f $profile), '--culture=en', ('--runscript="{0}"' -f $script), '--noUI')
    $process = Start-Process -FilePath $codesysExe -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $staging 'stdout.log') -RedirectStandardError (Join-Path $staging 'stderr.log')
    $launch.process_id = $process.Id
    # Keep the native handle before the worker can exit. Start-Process can
    # otherwise return a Process whose ExitCode is unavailable after WaitForExit.
    $null = $process.Handle
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        $launch.status = 'timeout'
        throw "CODESYS export timed out after $TimeoutSeconds seconds; staging: $staging"
    }
    $process.WaitForExit()
    $launch.exit_code = $process.ExitCode
    if ($null -eq $launch.exit_code -or $launch.exit_code -ne 0) {
        throw "CODESYS export did not report exit code 0 (exit: $($launch.exit_code)); staging: $staging"
    }
    $launch.status = 'process_finished'
} catch {
    if ($launch.status -ne 'timeout') { $launch.status = 'failed' }
    $launch.error = $_.Exception.Message
    throw
} finally {
    try {
        if ($null -ne $process -and -not $process.HasExited) {
            $process.Kill()
            $process.WaitForExit()
        }
    } finally {
        $env:CODESYS_GIT_EXPORT_SESSION = $previousSession
        $raw = [Text.UTF8Encoding]::new($false).GetBytes(($launch | ConvertTo-Json -Depth 10) + "`n")
        $stream = [IO.File]::Open((Join-Path $staging 'launch.json'), [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try { $stream.Write($raw, 0, $raw.Length) } finally { $stream.Dispose() }
    }
}
& $tree -Action FinishExport -SessionFile $sessionPath -CodesysRoot $CodesysRoot
