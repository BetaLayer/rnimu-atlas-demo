# Portable x64 kit. Only the owner kit sets the two private import variables.
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitOperatingSystem) {
    throw 'The atlas requires 64-bit Windows 10 or 11.'
}
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is unavailable.' }
$program = $PSScriptRoot
$python = Join-Path $program 'runtime\python\python.exe'
$base = Join-Path $env:LOCALAPPDATA 'PirogovCraft\AtlasServer'
$data = Join-Path $base 'data'
$lock = [Threading.Mutex]::new($false, 'Local\PirogovCraft.AtlasServer.Prepare.1')
$owned = $false
try {
    try { $owned = $lock.WaitOne([TimeSpan]::FromMinutes(3)) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { throw 'Another copy of the atlas is still preparing the server.' }
    foreach ($file in @('runtime\python\python.exe', 'runtime\ffmpeg\bin\ffmpeg.exe',
            'runtime\ffmpeg\bin\ffprobe.exe', 'runtime\cloudflared.exe',
            'server\scripts\pc_server.py', 'server\scripts\restore_legacy_atlas.py')) {
        if (-not (Test-Path -LiteralPath (Join-Path $program $file) -PathType Leaf)) {
            throw "Missing file: $file. Extract the entire kit and run it again."
        }
    }
    [void][IO.Directory]::CreateDirectory($base)
    $seed = $env:RNIMU_PC_IMPORT_ARCHIVE
    $digest = $env:RNIMU_PC_IMPORT_SHA256
    if ($seed -or $digest) {
        if (-not $seed -or $digest -notmatch '^[a-fA-F0-9]{64}$' -or
                -not (Test-Path -LiteralPath $seed -PathType Leaf)) {
            throw 'The private snapshot or its checksum is missing. Extract the whole owner kit.'
        }
        & $python -I -X utf8 (Join-Path $program 'server\scripts\restore_legacy_atlas.py') --archive $seed --sha256 $digest --data $data
        if ($LASTEXITCODE -ne 0) {
            throw 'The snapshot could not be restored. The existing photo collection has been kept.'
        }
    }
} finally {
    if ($owned) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
