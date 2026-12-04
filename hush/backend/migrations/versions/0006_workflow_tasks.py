"""Durable, content-free workflow pointers in the owned project registry."""
from alembic import op
from backend.source.utils import config

revision = '0006_workflow_tasks'
down_revision = '0005_authorization_status'
branch_labels = None
depends_on = None


def upgrade():
    ns = config.namespace(config.DB_NAMESPACE)
    op.execute(f'''CREATE TABLE "{ns}".workflow_tasks (
        project_id TEXT NOT NULL REFERENCES "{ns}".projects(id) ON DELETE CASCADE,
        conversation_id BIGINT NOT NULL CHECK (conversation_id > 0),
        task_id TEXT NOT NULL UNIQUE CHECK (task_id ~ '^[0-9a-f]{{32}}$'),
        kind TEXT NOT NULL CHECK (kind IN ('read','action','investigation','briefing')),
        source TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 40),
        status TEXT NOT NULL CHECK (status IN ('complete','empty','partial','failed','waiting_connection','waiting_approval','sent','cancelled','expired','unknown','executing')),
        anchor_message_id BIGINT CHECK (anchor_message_id > 0),
        latest_message_id BIGINT NOT NULL CHECK (latest_message_id > 0),
        checkpoint_id TEXT UNIQUE CHECK (checkpoint_id ~ '^[0-9a-f]{{32}}$'),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id, conversation_id),
        CHECK ((status IN ('waiting_connection','waiting_approval')) = (checkpoint_id IS NOT NULL))
    )''')
    # The saver owns its tables; a deletion queue lets maintenance call the
    # public delete_thread API rather than coupling our migration to its layout.
    op.execute(f'''CREATE TABLE "{ns}".workflow_checkpoint_gc (
        thread_id TEXT PRIMARY KEY CHECK (thread_id ~ '^[0-9a-f]{{32}}$'),
        queued_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )''')
    op.execute(f'''CREATE FUNCTION "{ns}".queue_workflow_checkpoint() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
          IF OLD.checkpoint_id IS NOT NULL THEN
            IF TG_OP = 'DELETE' THEN
              INSERT INTO "{ns}".workflow_checkpoint_gc(thread_id) VALUES (OLD.checkpoint_id) ON CONFLICT DO NOTHING;
            ELSIF OLD.checkpoint_id IS DISTINCT FROM NEW.checkpoint_id THEN
              INSERT INTO "{ns}".workflow_checkpoint_gc(thread_id) VALUES (OLD.checkpoint_id) ON CONFLICT DO NOTHING;
            END IF;
          END IF;
          RETURN NULL;
        END;
        $$''')
    op.execute(f'''CREATE TRIGGER workflow_checkpoint_retired AFTER UPDATE OF checkpoint_id OR DELETE ON "{ns}".workflow_tasks
        FOR EACH ROW EXECUTE FUNCTION "{ns}".queue_workflow_checkpoint()''')


def downgrade():
    raise RuntimeError('Destructive downgrade disabled. Restore a verified backup.')
