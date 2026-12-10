$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'kit.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.runtimeSHA256 -notmatch '^[a-f0-9]{64}$' -or $manifest.snapshotSHA256 -notmatch '^[a-f0-9]{64}$') {
    throw 'Invalid kit manifest. Download and extract the kit again.'
}
if (-not [Environment]::Is64BitOperatingSystem) { throw '64-bit Windows 10 or 11 is required.' }
$appRoot = Join-Path $env:LOCALAPPDATA 'PirogovCraft\AtlasServer\app'
$installation = $manifest.runtimeSHA256.Substring(0, 10)
$scene = Join-Path $PSScriptRoot 'campus.forma'
if ($manifest.modelSHA256) {
    if ($manifest.modelSHA256 -notmatch '^[a-f0-9]{64}$' -or
            -not (Test-Path -LiteralPath $scene -PathType Leaf) -or
            (Get-FileHash -LiteralPath $scene -Algorithm SHA256).Hash -ne $manifest.modelSHA256) {
        throw 'The campus model does not match the kit. Extract the entire personal kit.'
    }
    $installation += '-' + $manifest.modelSHA256.Substring(0, 10)
}
$target = Join-Path $appRoot $installation
$seed = Join-Path $PSScriptRoot 'private-inputs.zip'
if (-not (Test-Path -LiteralPath $seed -PathType Leaf)) { throw 'Extract the entire ZIP first.' }
$lock = [Threading.Mutex]::new($false, 'Local\PirogovCraft.AtlasServer.Install.1')
$owned = $false
$staging = $null
try {
    try { $owned = $lock.WaitOne([TimeSpan]::FromMinutes(20)) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { throw 'Another installation is still running.' }
    $marker = Join-Path $target 'installed.sha256'
    if (Test-Path -LiteralPath $target) {
        if (-not (Test-Path -LiteralPath $marker -PathType Leaf) -or
                (Get-Content -LiteralPath $marker -Raw).Trim() -ne $manifest.runtimeSHA256) {
            throw "Incomplete installation in $target. Your photos are stored separately."
        }
    } else {
        [void][IO.Directory]::CreateDirectory($appRoot)
        $staging = Join-Path $appRoot ([Guid]::NewGuid().ToString('N'))
        $unpacked = Join-Path $staging 'unpacked'
        [void][IO.Directory]::CreateDirectory($unpacked)
        $zip = Join-Path $PSScriptRoot 'program.zip'
        if (-not (Test-Path -LiteralPath $zip -PathType Leaf)) { throw 'The program ZIP is missing. Extract the entire personal kit.' }
        Write-Host 'Verifying and extracting the program...'
        if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $manifest.runtimeSHA256) {
            throw 'The program checksum does not match. Installation stopped.'
        }
        $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
        if ($tar) {
            & $tar.Source -xf $zip -C $unpacked
            if ($LASTEXITCODE -ne 0) { throw 'The program ZIP could not be extracted.' }
        } else { Expand-Archive -LiteralPath $zip -DestinationPath $unpacked }
        if (-not (Test-Path -LiteralPath (Join-Path $unpacked 'Start-Atlas.cmd') -PathType Leaf)) {
            throw 'The program ZIP is incomplete.'
        }
        if ($manifest.modelSHA256) {
            [IO.File]::Copy($scene, (Join-Path $unpacked 'server\model\rnimu.forma'), $true)
        }
        [IO.File]::WriteAllText((Join-Path $unpacked 'installed.sha256'), [string]$manifest.runtimeSHA256)
        [IO.Directory]::Move($unpacked, $target)
    }
} finally {
    if ($staging -and (Test-Path -LiteralPath $staging)) {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($owned) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
$env:RNIMU_PC_IMPORT_ARCHIVE = $seed
$env:RNIMU_PC_IMPORT_SHA256 = $manifest.snapshotSHA256
& (Join-Path $target 'start-atlas.ps1')
exit $LASTEXITCODE
