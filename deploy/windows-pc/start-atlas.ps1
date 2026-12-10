$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    & (Join-Path $PSScriptRoot 'prepare-runtime.ps1')
    $python = Join-Path $PSScriptRoot 'runtime\python\python.exe'
    & $python -X utf8 (Join-Path $PSScriptRoot 'manage_pc.py') start
    exit $LASTEXITCODE
} catch {
    Write-Host $_.Exception.Message
    exit 1
} finally {
    Pop-Location
}
