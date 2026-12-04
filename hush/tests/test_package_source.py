from pathlib import Path
import zipfile
from scripts.package_source import package


def test_source_zip_excludes_nested_builds_secrets_and_dependencies(tmp_path):
    root=tmp_path/'HUSH'; root.mkdir()
    included=['README.md','.env.example','backend/main.py','ui/src/App.tsx','ui/package.json','scripts/package_source.py']
    excluded=['.env','.env.local','backend/.env','ui/node_modules/dependency/index.js','backend/build/app.py',
              'ui/dist/index.html','backend/source/__pycache__/a.pyc','backend/private.key','backend/data/local.db',
              '.git/config','.venv/Lib/site-packages/anything.py','ui/build/assets/app.js','backend/credentials.json','backend/old.zip']
    for rel in included+excluded:
        p=root/rel; p.parent.mkdir(parents=True,exist_ok=True); p.write_text('synthetic')
    out=tmp_path/'HUSH-source.zip'
    assert package(root,out)==len(included)
    with zipfile.ZipFile(out) as z:
        assert set(z.namelist())==set(included)
        assert z.testzip() is None
