"""Register account-scoped Google integrations without changing existing data."""
from alembic import op
from backend.source.utils import config
revision = '0004_workspace_integrations'
down_revision = '0003_account_lifecycle'
branch_labels = None
depends_on = None


def upgrade():
    ns = config.namespace(config.DB_NAMESPACE)
    op.execute(f'SET LOCAL search_path TO "{ns}"')
    op.execute("INSERT INTO integrations(id,name) VALUES ('gmail','Gmail'), ('calendar','Google Calendar') ON CONFLICT(id) DO NOTHING")


def downgrade():
    raise RuntimeError('Destructive downgrade disabled. Restore a verified backup.')
