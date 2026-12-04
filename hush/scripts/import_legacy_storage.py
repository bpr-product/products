"""Optional one-time import of a BACKED-UP legacy local HUSH workspace into a new PostgreSQL namespace.
Never changes the original files. Do not import test fixtures. Old vectors are deliberately not copied.
Run from the repository root: python -m scripts.import_legacy_storage /path/to/workspace [--apply]
"""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from sqlalchemy import text
from backend.source.dal.db_session import create_project_schema, make_engine, project_schema, set_scope
from backend.source.utils import config

# Exact column allowlist from the supplied working application. No SQL from source files is executed.
COLUMNS = {
    'sources': 'message_id ts kind origin text extraction',
    'facts': 'id kind subject relation value attribution when_date quote key status predecessor_id first_message_id created_ts cardinality ext_id data ended_ts when_ts sensitive conflict_with vkey skey',
    'evidence': 'fact_id message_id quote',
    'meta': 'k v',
    'conversations': 'id title created_ts updated_ts',
    'chat_messages': 'id conversation_id role mode content payload ts request_id',
    'dependencies': 'child_id parent_id',
    'forget_log': 'id ts message_id facts_removed sources_removed verified problems',
}
IDENTITY_TABLES = ('facts', 'conversations', 'chat_messages', 'forget_log')


def open_legacy(path):
    if not path.is_file():
        raise ValueError(f'Missing required backup file: {path.name}')
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
        db.close()
        raise ValueError(f'Backup integrity check failed: {path.name}')
    return db


def inventory(root):
    ns = config.namespace(config.DB_NAMESPACE)
    with closing(open_legacy(root / 'registry.db')) as registry:
        projects = [dict(r) for r in registry.execute('SELECT id,name,created_ts FROM projects ORDER BY id')]
    names = set()
    for p in projects:
        project_schema(ns, p['id'])  # validates IDs before building file paths
        name = p['name']
        if not 1 <= len(name) <= 60 or name.lower() in names:
            raise ValueError('Invalid or duplicate project name in backup')
        names.add(name.lower())
        with closing(open_legacy(root / 'projects' / (p['id'] + '.db'))) as old:
            p['counts'] = {}
            for table, cols in COLUMNS.items():
                old.execute(f'SELECT {", ".join(cols.split())} FROM {table} LIMIT 0')
                p['counts'][table] = old.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
    return projects


def import_projects(root, projects):
    ns = config.namespace(config.DB_NAMESPACE)
    engine = make_engine()
    try:
        with engine.begin() as conn:
            set_scope(conn, ns)
            conn.exec_driver_sql(f'LOCK TABLE "{ns}".projects IN ACCESS EXCLUSIVE MODE')
            if conn.exec_driver_sql(f'SELECT COUNT(*) FROM "{ns}".projects').scalar_one():
                raise ValueError('Destination registry is not empty. Use a fresh namespace; never overwrite data.')
            for p in projects:
                set_scope(conn, ns)
                conn.execute(text('INSERT INTO projects(id,name,created_ts) VALUES(:id,:name,:created_ts)'),
                             {k: p[k] for k in ('id', 'name', 'created_ts')})
                create_project_schema(conn, project_schema(ns, p['id']))
                with closing(open_legacy(root / 'projects' / (p['id'] + '.db'))) as old:
                    for table, col_string in COLUMNS.items():
                        cols = col_string.split()
                        fields = ','.join(cols)
                        stmt = text(f'INSERT INTO {table} ({fields}) VALUES ({",".join(":" + c for c in cols)})')
                        cursor = old.execute(f'SELECT {fields} FROM {table}')
                        copied = 0
                        while batch := cursor.fetchmany(500):
                            conn.execute(stmt, [dict(row) for row in batch])
                            copied += len(batch)
                        actual = conn.exec_driver_sql(f'SELECT COUNT(*) FROM {table}').scalar_one()
                        if actual != copied or copied != p['counts'][table]:
                            raise ValueError(f'Row count mismatch in {table}; rolling back')
                # Reconstruct full-text rows from the original records, never copy index internals or old embeddings.
                conn.exec_driver_sql("INSERT INTO fts(ref,text) SELECT 's:'||message_id,text FROM sources WHERE coalesce(text,'')<>''")
                conn.exec_driver_sql("INSERT INTO fts(ref,text) SELECT 'f:'||id,concat_ws(' ',subject,relation,value,quote) FROM facts")
                expected = conn.exec_driver_sql("SELECT (SELECT count(*) FROM facts)+(SELECT count(*) FROM sources WHERE coalesce(text,'')<>'')").scalar_one()
                if conn.exec_driver_sql('SELECT count(*) FROM fts').scalar_one() != expected:
                    raise ValueError('Full-text index rebuild count mismatch')
                for table in IDENTITY_TABLES:
                    # Identity sequences must continue beyond imported IDs.
                    conn.execute(text(f"SELECT setval(pg_get_serial_sequence(:table,'id'),coalesce(max(id),1),max(id) IS NOT NULL) FROM {table}"), {'table': table})
                broken = conn.exec_driver_sql("SELECT (SELECT count(*) FROM evidence e WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.id=e.fact_id)) + (SELECT count(*) FROM dependencies d WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.id=d.parent_id) OR NOT EXISTS (SELECT 1 FROM facts f WHERE f.id=d.child_id)) + (SELECT count(*) FROM facts f WHERE predecessor_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM facts p WHERE p.id=f.predecessor_id)) + (SELECT count(*) FROM chat_messages m WHERE NOT EXISTS (SELECT 1 FROM conversations c WHERE c.id=m.conversation_id))").scalar_one()
                if broken:
                    raise ValueError('Invalid fact, version, dependency or conversation links; rolling back all projects')
                print(f"Verified {p['id']}: {sum(p['counts'].values())} rows; full-text rebuilt; vectors deferred.")
        print('Import committed. Original files unchanged. Reindex through the HUSH System page.')
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup_root', type=Path)
    parser.add_argument('--apply', action='store_true', help='Write to a new, empty PostgreSQL registry')
    args = parser.parse_args()
    projects = inventory(args.backup_root)
    print(f'Projects found: {len(projects)}; destination namespace: {config.namespace(config.DB_NAMESPACE)}')
    for p in projects:
        print(f"{p['id']}: {p['counts']}")
    if args.apply:
        import_projects(args.backup_root, projects)
    else:
        print('Dry run only. No PostgreSQL changes or model requests made.')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        # Do not print SQL parameters or connection credentials from provider/database exceptions.
        if isinstance(e, (ValueError, sqlite3.Error)):
            print(f'Import stopped: {type(e).__name__}: {e}')
        else:
            print(f'Import stopped: {type(e).__name__}. Verify configuration and backup; no successful import is reported.')
        raise SystemExit(1) from None
