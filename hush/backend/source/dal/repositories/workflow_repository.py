"""One active task pointer per conversation. No message or provider data is copied.

The caller already owns the project schema. All changes use its transaction so
that the task pointer and the user/assistant turn commit together. Checkpoint
threads are retired by the registry trigger on replacement or deletion.
"""
from backend.source.utils import config
from backend.source.dal.db_session import project_schema


class WorkflowRepository:
    def __init__(self, database, namespace, project_id):
        self.db = database
        self.namespace = config.namespace(namespace)
        if database.schema != project_schema(self.namespace, project_id):
            raise ValueError('Workflow project scope mismatch.')
        self.project_id = project_id
        self.table = f'"{self.namespace}".workflow_tasks'

    @classmethod
    def from_project_db(cls, database):
        namespace, sep, project_id = database.schema.rpartition('_p_')
        if not sep:
            raise ValueError('Workflow requires a project schema.')
        return cls(database, namespace, 'p_' + project_id)

    def current(self, cid):
        row = self.db.execute(f'SELECT * FROM {self.table} WHERE project_id=? AND conversation_id=?', (self.project_id, cid)).fetchone()
        return dict(row) if row else None

    def put(self, cid, task):
        keys = ('task_id', 'kind', 'source', 'status', 'anchor_message_id', 'latest_message_id', 'checkpoint_id')
        # All column names are developer-defined; user/model values are bound.
        fields = ','.join(keys)
        updates = ','.join(f'{k}=excluded.{k}' for k in keys)
        self.db.execute(f'''INSERT INTO {self.table} AS target(project_id,conversation_id,{fields})
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,conversation_id) DO UPDATE SET
            {updates}, updated_at=now(), created_at=CASE WHEN target.task_id=excluded.task_id
            THEN target.created_at ELSE now() END''', (self.project_id, cid, *(task[k] for k in keys)))
        return self.current(cid)

    def clear(self, cid=None):
        if cid is None:
            self.db.execute(f'DELETE FROM {self.table} WHERE project_id=?', (self.project_id,))
        else:
            self.db.execute(f'DELETE FROM {self.table} WHERE project_id=? AND conversation_id=?', (self.project_id, cid))

    def clear_redacted(self):
        # Anchor and latest response must remain valid in this exact chat. A
        # Forget may redact an earlier answer through its dependency graph.
        self.db.execute(f'''DELETE FROM {self.table} t WHERE t.project_id=? AND
            (NOT EXISTS (SELECT 1 FROM chat_messages m WHERE m.id=t.latest_message_id
              AND m.conversation_id=t.conversation_id AND m.role='assistant' AND m.payload IS NOT NULL)
            OR (t.anchor_message_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM chat_messages m
              WHERE m.id=t.anchor_message_id AND m.conversation_id=t.conversation_id
              AND m.role='assistant' AND m.payload IS NOT NULL)))''', (self.project_id,))
