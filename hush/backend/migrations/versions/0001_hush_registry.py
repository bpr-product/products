"""Create independent HUSH registry and enable pgvector."""
from alembic import op
from backend.source.utils import config

revision = '0001_hush_registry'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    ns = config.namespace(config.DB_NAMESPACE)
    op.execute('CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public')
    extension_schema = op.get_bind().exec_driver_sql("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'").scalar_one()
    if extension_schema != 'public':
        raise RuntimeError('This baseline expects pgvector in the public schema. Use a dedicated branch or review the extension schema before migrating.')
    op.execute(f'''CREATE TABLE "{ns}".projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, created_ts TEXT NOT NULL,
        CHECK (id ~ '^p_[0-9a-f]{{8}}$'), CHECK (length(name) BETWEEN 1 AND 60))''')
    op.execute(f'CREATE UNIQUE INDEX projects_name_ci ON "{ns}".projects (lower(name))')


def downgrade():
    # Refuse destructive downgrades. Existing data is never removed by a migration.
    raise RuntimeError('Destructive downgrade is disabled. Restore a verified backup on a separate branch instead.')
