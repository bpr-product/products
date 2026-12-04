"""Add self-service account lifecycle without assigning legacy data."""
from alembic import op
from backend.source.utils import config
revision = '0003_account_lifecycle'
down_revision = '0002_accounts_integrations'
branch_labels = None
depends_on = None


def upgrade():
    ns = config.namespace(config.DB_NAMESPACE)
    op.execute(f'SET LOCAL search_path TO "{ns}"')
    for sql in (
        "ALTER TABLE users ADD COLUMN name TEXT NOT NULL DEFAULT '' CHECK(length(name)<=100)",
        'ALTER TABLE users ADD COLUMN email_verified_at TIMESTAMPTZ',
        'ALTER TABLE users ADD CONSTRAINT users_email_length_check CHECK(email=lower(email) AND length(email)<=254)',
        'ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL',
        'ALTER TABLE users ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT now()',
        'ALTER TABLE sessions ADD COLUMN public_id UUID NOT NULL DEFAULT gen_random_uuid() UNIQUE',
        'ALTER TABLE sessions ADD COLUMN last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()',
        'ALTER TABLE sessions ADD COLUMN authenticated_at TIMESTAMPTZ NOT NULL DEFAULT now()',
        "ALTER TABLE sessions ADD COLUMN device TEXT NOT NULL DEFAULT '' CHECK(length(device)<=200)",
        'DELETE FROM sessions', # prior accounts must verify first
        '''CREATE TABLE account_identities (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(), user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            provider TEXT NOT NULL, subject TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE(provider,subject), UNIQUE(user_id,provider))''',
        '''CREATE TABLE account_tokens (
            token_hash CHAR(64) PRIMARY KEY, user_id UUID REFERENCES users(id) ON DELETE CASCADE,
            email TEXT NOT NULL, purpose TEXT NOT NULL CHECK(purpose IN ('registration','verification','recovery','email_change','reauthentication')),
            payload JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL)''',
        'CREATE INDEX account_tokens_expiry ON account_tokens(expires_at)',
        'CREATE INDEX account_tokens_user ON account_tokens(user_id,purpose)',
        'CREATE INDEX account_tokens_email ON account_tokens(email,purpose)',
        '''CREATE TABLE identity_requests (
            state_hash CHAR(64) PRIMARY KEY, browser_hash CHAR(64) NOT NULL,
            provider TEXT NOT NULL, purpose TEXT NOT NULL CHECK(purpose IN ('login','link','reauth')),
            session_id CHAR(64) REFERENCES sessions(id) ON DELETE CASCADE, nonce TEXT NOT NULL,
            verifier TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL)''',
        'CREATE INDEX identity_requests_expiry ON identity_requests(expires_at)',
        '''CREATE TABLE account_events (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id UUID REFERENCES users(id) ON DELETE CASCADE,
            event TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now())''',
        'CREATE INDEX account_events_user ON account_events(user_id,created_at DESC)',
        'CREATE INDEX account_events_expiry ON account_events(created_at)',
        """CREATE TABLE notifications (
            id UUID PRIMARY KEY, user_id UUID REFERENCES users(id) ON DELETE CASCADE,
            token_hash CHAR(64) REFERENCES account_tokens(token_hash) ON DELETE CASCADE,
            ciphertext TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
            available_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL,
            lease_until TIMESTAMPTZ, lease_id UUID, created_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
        'CREATE INDEX notifications_available ON notifications(available_at,lease_until)',
        'CREATE INDEX notifications_expiry ON notifications(expires_at)',
        'CREATE INDEX notifications_token ON notifications(token_hash)',
        'CREATE INDEX notifications_user ON notifications(user_id)',

    ):
        op.execute(sql)


def downgrade():
    raise RuntimeError('Restore a verified backup for rollback.')
