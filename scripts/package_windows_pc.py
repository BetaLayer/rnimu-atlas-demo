"""Build a public Windows x64 kit from a committed source revision and verified runtime files.

Run with --runtime pointing to the prepared runtime/ directory and --inventory pointing
at its builder's SHA256SUMS file. The program never copies a checkout or a data directory.
Use --output to select the ZIP path. The adjacent .sha256 file identifies the final asset.
"""
import argparse
import hashlib
import io
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


REPO = Path(__file__).resolve().parents[1]
CLOUDFLARED_DIGEST = 'd0e5ea55d46d0d28e5b55029f5a960b08751594634eb75e43652aeeb0082bcba'
RUNTIME_INVENTORY_DIGEST = '247470313a6d73c9cd0942c0f18785b5b087a6b588364bf2659ea98894177b4a'
LAUNCHERS = ('README.md', 'Start-Atlas.cmd', 'Stop-Atlas.cmd', 'start-atlas.ps1',
             'prepare-runtime.ps1', 'manage_pc.py', 'cloudflared-LICENSE.txt')
SERVER_FILES = {
    'scripts': ('pc_server.py', 'pilot_app.py', 'restore_legacy_atlas.py'),
    'model': ('ATTRIBUTION.txt', 'README.md', 'rnimu.forma'),
    'service': ('SOURCES.md', 'requirements.txt', 'access.py', 'app.py', 'coverage_field.py',
                'join.html', 'manage.py', 'media.py', 'model_view.py', 'moderate.html',
                'pages_gateway.py', 'pages_join.html', 'pipeline.py', 'probabilistic_coverage.py',
                'probability_geometry.py', 'profiles.py', 'rewards.py', 'site_map.py', 'store.py',
                'telegram_auth.py', 'telegram_login.html', 'telegram_mini.py', 'wall_coverage.py'),
    'service/anchors': ('campus-extra.json', 'library-entry.npz', 'mural.npz'),
    'service/geo': ('campus.json', 'coverage-grid.json', 'landmarks.json', 'surface-patches.json'),
    'service/reconstruction': ('auto_controls.py', 'hourly.py', 'register_ply.py'),
    'service/static': ('app.js', 'atlas.svg', 'campus-3d.json.gz', 'context.json', 'coverage.js',
                       'index.html', 'landmarks.js', 'map.js', 'participant-atlas.html',
                       'scene3d.js', 'style.css'),
    'service/static/vendor': ('Inter-OFL.txt', 'THREE-LICENSE.txt', 'atlas-three.js', 'fflate-LICENSE.txt'),
    'service/vision': ('__init__.py', '__main__.py', 'batch.py', 'features.py', 'location.py', 'pairs.py'),
}
REQUIRED_RUNTIME = {'DISTRIBUTIONS.json', 'THIRD-PARTY.txt', 'python/python.exe', 'python/python312.dll',
                    'python/LICENSE.txt', 'ffmpeg/bin/ffmpeg.exe', 'ffmpeg/bin/ffprobe.exe', 'ffmpeg/LICENSE.txt',
                    'forma/node.exe', 'forma/package/bin/forma.mjs', 'forma/package/LICENSE',
                    'forma/LICENSE-Node.txt', 'forma/forma-0.4.5-source.tar.gz'}
RUNTIME_DIRS = {'python', 'forma', 'ffmpeg'}


def safe_runtime_path(text):
    path = PurePosixPath(text)
    if (not text or path.is_absolute() or path.as_posix() != text or '..' in path.parts
            or any(any(ord(c) < 32 or c in '<>:"\\|?*' for c in p) or p.endswith((' ', '.'))
                   or PureWindowsPath(p).is_reserved() for p in path.parts)):
        raise ValueError(f'Invalid Windows archive path: {text!r}')
    if (path.parts[0] not in RUNTIME_DIRS and text not in REQUIRED_RUNTIME
            or any(p.casefold() in {'.git', '__pycache__', 'private-seed', '.atlas-backups'}
                   for p in path.parts)
            or path.name.casefold().startswith('.env') or path.name.casefold().endswith(('.sqlite', '.sqlite3'))):
        raise ValueError(f'Unexpected runtime file: {text}')
    return path


def runtime_files(root, inventory):
    seen = set()
    files = {}
    contents = inventory.read_bytes()
    if hashlib.sha256(contents).hexdigest() != RUNTIME_INVENTORY_DIGEST:
        raise ValueError('Unrecognized Windows runtime inventory')
    for line in contents.decode('utf-8').splitlines():
        match = re.fullmatch(r'([a-f0-9]{64}) [ *](.+)', line)
        if not match:
            raise ValueError('Invalid SHA-256 inventory')
        digest, name = match.groups()
        rel = safe_runtime_path(name.removeprefix('runtime/'))
        folded = str(rel).casefold()
        path = root / rel
        if folded in seen or path.resolve() != path or not path.is_file():
            raise ValueError(f'Duplicate, missing or linked runtime entry: {rel}')
        seen.add(folded)
        files[str(rel)] = (path, digest)
    missing = REQUIRED_RUNTIME - files.keys()
    if missing:
        raise ValueError(f'Missing required runtime entries: {sorted(missing)}')
    cloudflared = root / 'cloudflared.exe'
    if not cloudflared.is_file() or cloudflared.is_symlink():
        raise ValueError('Pinned Windows cloudflared executable is missing')
    files['cloudflared.exe'] = (cloudflared, CLOUDFLARED_DIGEST)
    return files


def git(*args):
    return subprocess.check_output(['git', '-C', REPO, *args])


def source_blobs(revision):
    commit = git('rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    entries = {}
    for item in git('ls-tree', '-rz', commit).split(b'\0'):
        if item:
            info, name = item.split(b'\t', 1)
            mode, typ, sha = info.split()
            if mode in (b'100644', b'100755') and typ == b'blob':
                entries[name.decode()] = sha.decode()
    names = {f'deploy/windows-pc/{name}': name for name in LAUNCHERS}
    for directory, files in SERVER_FILES.items():
        for name in files:
            src = f'{directory}/{name}'
            names[src] = 'server/' + src
    missing = names.keys() - entries.keys()
    if missing:
        raise ValueError(f'Source commit is incomplete: {sorted(missing)}')
    return {dest: entries[src] for src, dest in names.items()}


def write_file(archive, name, stream, expected=None):
    entry = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    entry.compress_type = ZIP_DEFLATED
    entry.create_system = 3
    entry.external_attr = (stat.S_IFREG | 0o644) << 16
    digest = hashlib.sha256()
    with archive.open(entry, 'w') as dest:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            dest.write(block)
            digest.update(block)
    if expected and digest.hexdigest() != expected:
        raise ValueError(f'Unexpected SHA-256 for {name}')


def build(runtime, inventory, target, revision):
    blobs = source_blobs(revision)
    files = runtime_files(runtime.resolve(strict=True), inventory)
    target.parent.mkdir(parents=True, exist_ok=True)
    work = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            work = Path(tmp.name)
        with ZipFile(work, 'w', compression=ZIP_DEFLATED) as archive:
            with inventory.open('rb') as src:
                write_file(archive, 'RUNTIME-SHA256SUMS.txt', src, RUNTIME_INVENTORY_DIGEST)
            for name, sha in sorted(blobs.items()):
                write_file(archive, name, io.BytesIO(git('cat-file', 'blob', sha)))
            for name, (path, expected) in sorted(files.items()):
                with path.open('rb') as source:
                    write_file(archive, 'runtime/' + name, source, expected)
        expected_names = set(blobs) | {'runtime/' + name for name in files} | {'RUNTIME-SHA256SUMS.txt'}
        with ZipFile(work) as archive:
            if set(archive.namelist()) != expected_names or len(archive.infolist()) != len(expected_names):
                raise ValueError('Output ZIP paths differ from the allowlist')
            bad = archive.testzip()
            if bad is not None:
                raise ValueError(f'Corrupt ZIP member: {bad}')
        with work.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        os.replace(work, target)
        target.with_suffix(target.suffix + '.sha256').write_text(f'{digest}  {target.name}\n', encoding='ascii')
        return digest
    finally:
        if work is not None:
            work.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', required=True, type=Path)
    parser.add_argument('--inventory', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--source-ref', default='HEAD')
    args = parser.parse_args()
    print(build(args.runtime, args.inventory, args.output, args.source_ref))
