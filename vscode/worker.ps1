$ErrorActionPreference = 'Stop'
$root = 'C:\Program Files\CODESYS 3.5.21.40\CODESYS'
$gac = Join-Path $root 'LacBinaries/GAC_MSIL'
$backend = Join-Path $PSScriptRoot 'backend'
$engine = $null
try {
    foreach ($name in 'Microsoft.Scripting', 'Microsoft.Dynamic', 'IronPython', 'IronPython.Modules') {
        $version = if ($name -like 'IronPython*') { '2.7.12.0' } else { '1.3.1.0' }
        [Reflection.Assembly]::LoadFrom("$gac/$name/${version}__7f709c5b713576e1/$name.dll") | Out-Null
    }
    $engine = [IronPython.Hosting.Python]::CreateEngine()
    $engine.SetSearchPaths([string[]]@($backend, "$root/ScriptLib/4.1.0.0", $PSScriptRoot))
    [Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $scope = $engine.CreateScope()
    $scope.SetVariable('request_json', [Console]::In.ReadToEnd())
    $scope.SetVariable('backend', $backend)
    $scope.SetVariable('codesys', $root)
    # IronPython's ASCII JSON encoder can try to decode an already decoded ST diff.
    # stdout is explicitly UTF-8, so preserve the Unicode response directly.
    $result = $engine.Execute('import json; from bridge import run; response = json.dumps(run(json.loads(request_json), backend, codesys), ensure_ascii=False, sort_keys=True)', $scope)
    [Console]::WriteLine($scope.GetVariable('response'))
} catch {
    $message = if ($_.Exception.InnerException) { $_.Exception.InnerException.Message } else { $_.Exception.Message }
    [Console]::Error.WriteLine("STWeave: $($message -replace '[\r\n]+', ' | ')")
    [Console]::Error.WriteLine($_.Exception.ToString())
    exit 1
}
