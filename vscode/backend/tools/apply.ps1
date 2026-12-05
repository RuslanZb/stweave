param(
    [Parameter(Mandatory = $true)][string]$Package,
    [Parameter(Mandatory = $true)][string]$PlanFile,
    [Parameter(Mandatory = $true)][string]$Output,
    [ValidateRange(30, 1800)][int]$TimeoutSeconds = 300,
    [string]$CodesysRoot = 'C:\Program Files\CODESYS 3.5.21.40\CODESYS'
)

$ErrorActionPreference = 'Stop'
$codesysExe = Join-Path $CodesysRoot 'Common\CODESYS.exe'
if (-not (Test-Path -LiteralPath $codesysExe -PathType Leaf)) { throw "CODESYS not found: $codesysExe" }
$version = (Get-Item -LiteralPath $codesysExe).VersionInfo.FileVersion
if ($version -ne '3.5.21.40') { throw "Apply is verified only for CODESYS 3.5.21.40, found: $version" }
$profile = 'CODESYS V3.5 SP21 Patch 4'
$Package = [IO.Path]::GetFullPath($Package)
$PlanFile = [IO.Path]::GetFullPath($PlanFile)
$Output = [IO.Path]::GetFullPath($Output)
# No IDE is started and no staging directory is created before preflight passes.
& (Join-Path $PSScriptRoot 'tree.ps1') -Action PrepareApply -Package $Package -PlanFile $PlanFile -Output $Output -CodesysRoot $CodesysRoot
$staging = $Output + '.partial'
$sessionPath = Join-Path $staging 'session.json'
if (-not (Test-Path -LiteralPath $sessionPath -PathType Leaf)) { throw 'Apply preparation did not create its session.' }
$script = Join-Path $PSScriptRoot 'apply_tree.py'
$previousSession = $env:CODESYS_GIT_APPLY_SESSION
$process = $null
$launch = [ordered]@{ status = 'starting'; profile = $profile; version = $version }
$launchPath = Join-Path $staging 'launch.json'
try {
    $env:CODESYS_GIT_APPLY_SESSION = $sessionPath
    $arguments = @('--profile="{0}"' -f $profile)
    $arguments += '--culture=en'
    $arguments += '--runscript="{0}"' -f $script
    $arguments += '--noUI'
    $process = Start-Process -FilePath $codesysExe -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $staging 'stdout.log') -RedirectStandardError (Join-Path $staging 'stderr.log')
    $launch.process_id = $process.Id
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        $launch.status = 'timeout'
        throw "CODESYS apply timed out after $TimeoutSeconds seconds; staging: $staging"
    }
    $process.WaitForExit()
    $launch.exit_code = $process.ExitCode
    if ($process.ExitCode -ne 0) { throw "CODESYS apply exited with $($process.ExitCode); staging: $staging" }
    $launch.status = 'process_finished'
} catch {
    if ($launch.status -ne 'timeout') { $launch.status = 'failed' }
    $launch.error = $_.Exception.Message
    throw
} finally {
    # Kill only the process this invocation created, never the user's IDE.
    try {
        if ($null -ne $process -and -not $process.HasExited) {
            $process.Kill()
            $process.WaitForExit()
        }
    } finally {
        $env:CODESYS_GIT_APPLY_SESSION = $previousSession
        $raw = [Text.UTF8Encoding]::new($false).GetBytes(($launch | ConvertTo-Json -Depth 10) + "`n")
        $stream = [IO.File]::Open($launchPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try { $stream.Write($raw, 0, $raw.Length) } finally { $stream.Dispose() }
    }
}
# Logs are closed now, so they can be included in the final hash manifest.
& (Join-Path $PSScriptRoot 'tree.ps1') -Action PublishApply -SessionFile $sessionPath -CodesysRoot $CodesysRoot
