$ErrorActionPreference = 'Stop'
$manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'kit.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.runtimeSHA256 -notmatch '^[a-f0-9]{64}$') { throw 'Invalid kit manifest.' }
$appRoot = Join-Path $env:LOCALAPPDATA 'PirogovCraft\AtlasServer\app'
$installation = $manifest.runtimeSHA256.Substring(0, 10)
if ($manifest.modelSHA256) {
    if ($manifest.modelSHA256 -notmatch '^[a-f0-9]{64}$') { throw 'Invalid model checksum.' }
    $installation += '-' + $manifest.modelSHA256.Substring(0, 10)
}
$target = Join-Path $appRoot $installation
$python = Join-Path $target 'runtime\python\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { Write-Host 'Atlas has not been installed.'; exit 0 }
& $python -X utf8 (Join-Path $target 'manage_pc.py') stop
exit $LASTEXITCODE
