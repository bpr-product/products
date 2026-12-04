"""Track authorization completion independently of browser window state."""
from alembic import op
from backend.source.utils import config

revision = '0005_authorization_status'
down_revision = '0004_workspace_integrations'
branch_labels = None
depends_on = None


def upgrade():
    ns = config.namespace(config.DB_NAMESPACE)
    op.execute(f'SET LOCAL search_path TO "{ns}"')
    op.execute("ALTER TABLE authorization_requests ADD COLUMN status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','connected','failed','cancelled'))")
    # Old, unfinished authorizations cannot safely be resumed after the upgrade.
    op.execute("UPDATE authorization_requests SET status='cancelled', verifier='' WHERE status='pending'")


def downgrade():
    raise RuntimeError('Destructive downgrade disabled. Restore a verified backup.')
