param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Validate', 'Plan', 'VerifyPlan', 'Rename', 'Move', 'Test', 'PrepareApply', 'PublishApply',
                 'Review', 'Result', 'PrepareExport', 'FinishExport')]
    [string]$Action,
    [string]$Package,
    [string]$Output,
    [string]$ObjectGuid,
    [string]$Name,
    [string]$ParentGuid,
    [string]$PlanFile,
    [string]$SessionFile,
    [string]$CodesysRoot = 'C:\Program Files\CODESYS 3.5.21.40\CODESYS'
)

$ErrorActionPreference = 'Stop'
# The installed IronPython assemblies target .NET Framework. No IDE is started.
if ($PSVersionTable.PSVersion.Major -ge 6) {
    & "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath @PSBoundParameters
    if ($LASTEXITCODE -ne 0) { throw "Tree command failed (exit $LASTEXITCODE)." }
    return
}
$repoRoot = Split-Path -Parent $PSScriptRoot
$gac = Join-Path $CodesysRoot 'LacBinaries\GAC_MSIL'
$assemblies = @(
    'Microsoft.Scripting\1.3.1.0__7f709c5b713576e1\Microsoft.Scripting.dll',
    'Microsoft.Dynamic\1.3.1.0__7f709c5b713576e1\Microsoft.Dynamic.dll',
    'IronPython\2.7.12.0__7f709c5b713576e1\IronPython.dll',
    'IronPython.Modules\2.7.12.0__7f709c5b713576e1\IronPython.Modules.dll'
)
foreach ($relative in $assemblies) {
    $assembly = Join-Path $gac $relative
    if (-not (Test-Path -LiteralPath $assembly -PathType Leaf)) { throw "Required assembly not found: $assembly" }
    [System.Reflection.Assembly]::LoadFrom($assembly) | Out-Null
}
$engine = [IronPython.Hosting.Python]::CreateEngine()
$engine.SetSearchPaths([string[]]@($repoRoot, (Join-Path $CodesysRoot 'ScriptLib\4.1.0.0')))
$request = @{
    action = $Action.ToLowerInvariant(); package = $Package; output = $Output
    object_guid = $ObjectGuid; name = $Name; parent_guid = $ParentGuid; plan_file = $PlanFile; session_file = $SessionFile
}
$scope = $engine.CreateScope()
$scope.SetVariable('request_json', ($request | ConvertTo-Json -Compress))
try {
    $engine.Execute('import json; from codesys_git.cli import run_request; result = run_request(json.loads(request_json)); print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))', $scope) | Out-Null
} catch {
    throw "Tree $Action failed: $($_.Exception.InnerException.Message)"
}
