"""Add authenticated accounts and provider-independent connections without deleting existing data."""
from alembic import op
from backend.source.utils import config

revision = '0002_accounts_integrations'
down_revision = '0001_hush_registry'
branch_labels = None
depends_on = None


def upgrade():
    ns = config.namespace(config.DB_NAMESPACE)
    op.execute(f'SET LOCAL search_path TO "{ns}"')
    statements = [
        """CREATE TABLE users (
            id UUID PRIMARY KEY, email TEXT NOT NULL UNIQUE CHECK(email=lower(email)),
            password_hash TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            disabled_at TIMESTAMPTZ)""",
        """CREATE TABLE sessions (
            id CHAR(64) PRIMARY KEY, user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL)""",
        'CREATE INDEX sessions_user ON sessions(user_id)',
        'CREATE INDEX sessions_expiry ON sessions(expires_at)',
        """CREATE TABLE login_limits (
            key CHAR(64) PRIMARY KEY, attempts INTEGER NOT NULL, expires_at TIMESTAMPTZ NOT NULL)""",
        'CREATE INDEX login_limits_expiry ON login_limits(expires_at)',
        'ALTER TABLE projects ADD COLUMN user_id UUID REFERENCES users(id) ON DELETE RESTRICT',
        'ALTER TABLE projects DROP CONSTRAINT projects_id_check',
        "ALTER TABLE projects ADD CONSTRAINT projects_id_check CHECK (id ~ '^p_([0-9a-f]{8}|[0-9a-f]{20})$')",
        'DROP INDEX projects_name_ci',
        'CREATE UNIQUE INDEX projects_user_name ON projects(user_id, lower(name)) WHERE user_id IS NOT NULL',
        'CREATE UNIQUE INDEX projects_legacy_name ON projects(lower(name)) WHERE user_id IS NULL',
        'CREATE INDEX projects_user ON projects(user_id, created_ts)',
        """CREATE TABLE integrations (
            id TEXT PRIMARY KEY, name TEXT NOT NULL)""",
        "INSERT INTO integrations(id,name) VALUES ('github','GitHub')",
        """CREATE TABLE connections (
            id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            integration_id TEXT NOT NULL REFERENCES integrations(id),
            external_id TEXT NOT NULL, account_name TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('connected','reconnect_required')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE(user_id,integration_id), UNIQUE(integration_id,external_id))""",
        """CREATE TABLE connection_credentials (
            connection_id UUID PRIMARY KEY REFERENCES connections(id) ON DELETE CASCADE,
            ciphertext TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL,
            refresh_expires_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
        """CREATE TABLE connection_resources (
            connection_id UUID NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
            external_id TEXT NOT NULL, resource_type TEXT NOT NULL, name TEXT NOT NULL, container_id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY(connection_id,resource_type,external_id))""",
        'CREATE UNIQUE INDEX connection_resource_name ON connection_resources(connection_id,resource_type,lower(name))',
        """CREATE TABLE authorization_requests (
            state_hash CHAR(64) PRIMARY KEY, session_id CHAR(64) NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            integration_id TEXT NOT NULL REFERENCES integrations(id), verifier TEXT NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL)""",
        'CREATE INDEX authorization_requests_session ON authorization_requests(session_id)',
        'CREATE INDEX authorization_requests_expiry ON authorization_requests(expires_at)',
    ]
    for sql in statements:
        op.execute(sql)


def downgrade():
    raise RuntimeError('Destructive downgrade disabled. Restore a verified database backup.')
