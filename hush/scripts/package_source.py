"""Create one shareable source ZIP of HUSH without builds, dependencies or secrets.
Run from the HUSH root: python -m scripts.package_source
"""
import argparse
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = {'backend', 'ui', 'scripts', 'tests', 'docs'}
ROOT_FILES = {'README.md', '.env.example', '.gitignore', 'alembic.ini', 'requirements.txt',
              'requirements-dev.txt', 'requirements-agents.txt', 'pyproject.toml', 'LICENSE', 'package.json', 'package-lock.json'}
SKIP_DIRS = {'.git', '.venv', 'venv', 'env', 'node_modules', 'build', 'dist', 'out', 'coverage',
             '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', '.cache', '.vite', '.next',
             '.idea', '.vscode', '.tox', 'logs', 'backups', 'data', 'secrets', 'credentials'}
SKIP_EXT = {'.pyc', '.pyo', '.log', '.zip', '.gz', '.7z', '.rar', '.db', '.sqlite', '.sqlite3', '.dump',
            '.backup', '.pem', '.key', '.pfx', '.p12', '.crt', '.cer', '.der', '.bak', '.tmp', '.exe', '.dll'}


def include(path):
    parts = path.parts
    if not parts or any(p.lower() in SKIP_DIRS for p in parts):
        return False
    if len(parts) == 1:
        return parts[0] in ROOT_FILES
    if parts[0] not in SOURCE_DIRS:
        return False
    name = parts[-1].lower()
    if (name.startswith('.') and name not in {'.gitignore', '.env.example', '.npmrc.example'}) or name in {'credentials.json','secrets.json','service-account.json','id_rsa','id_ed25519'}:
        return False
    if name.startswith(('credentials-', 'service-account-', 'secret-')) or name.endswith(('-wal','-shm','-journal')):
        return False
    return path.suffix.lower() not in SKIP_EXT and not name.endswith(('.db-wal','.db-shm','.sqlite-wal','.sqlite-shm'))


def package(root, output):
    root, output = root.resolve(), output.resolve()
    if output.suffix.lower() != '.zip':
        raise ValueError('Output filename must end in .zip')
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        # Prune excluded directories rather than scanning node_modules / .venv.
        import os
        for current, dirs, files in os.walk(root, followlinks=False):
            here = Path(current)
            dirs[:] = [d for d in sorted(dirs) if d.lower() not in SKIP_DIRS and not d.startswith('.') and not (here/d).is_symlink()
                       and (here != root or d in SOURCE_DIRS)]
            for name in sorted(files):
                file = here/name
                if file.is_symlink() or not file.is_file() or file.resolve() == output:
                    continue
                relative = file.relative_to(root)
                if include(relative):
                    z.write(file, relative.as_posix())
                    count += 1
    return count


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT.parent / f'{ROOT.name}-source.zip')
    args=parser.parse_args()
    count=package(ROOT,args.output)
    print(f'Created {args.output.resolve()} ({count} source files).')
    print('Builds, dependencies and standard secret filenames excluded. Review source for hardcoded secrets before sharing.')


if __name__ == '__main__':
    main()
