"""PostgreSQL project registry; each registered project owns a separate schema."""
import re
import secrets
from datetime import datetime
from sqlalchemy import exc
from backend.source.dal.db_session import Database, create_project_schema, project_schema, set_scope
from backend.source.utils import config

ID = re.compile(r'^p_(?:[0-9a-f]{8}|[0-9a-f]{20})$')


class ProjectRepository:
    def __init__(self, engine, namespace=None, user_id=None):
        self.engine = engine
        self.user_id = user_id
        self.namespace = config.namespace(namespace or config.DB_NAMESPACE)
        self.db = Database(engine, self.namespace)
        self.lock = self.db.lock

    def schema(self, pid):
        self.get(pid)
        return project_schema(self.namespace, pid)

    def list(self):
        return [dict(r) for r in self.db.execute('SELECT id, name, created_ts FROM projects WHERE user_id IS NOT DISTINCT FROM CAST(? AS uuid) ORDER BY created_ts, id', (self.user_id,))]

    def get(self, pid):
        r = self.db.execute('SELECT id, name, created_ts FROM projects WHERE id=? AND user_id IS NOT DISTINCT FROM CAST(? AS uuid)', (pid,self.user_id)).fetchone() if ID.fullmatch(pid or '') else None
        if not r:
            raise KeyError(pid)
        return dict(r)

    @staticmethod
    def _name(name):
        name = (name or '').strip()
        if not 1 <= len(name) <= 60:
            raise ValueError('A project name must be 1 to 60 characters.')
        return name

    def create(self, name):
        name = self._name(name)
        pid = 'p_' + secrets.token_hex(10)
        try:
            with self.db:
                self.db.execute('INSERT INTO projects(id, name, created_ts, user_id) VALUES(?,?,?,CAST(? AS uuid))',
                                (pid, name, datetime.now().astimezone().isoformat(timespec='seconds'), self.user_id))
                create_project_schema(self.db.connection, project_schema(self.namespace, pid))
                set_scope(self.db.connection, self.namespace)
        except exc.IntegrityError as e:
            raise ValueError('A project with that name already exists.') from e
        return self.get(pid)

    def rename(self, pid, name):
        self.get(pid)
        name = self._name(name)
        try:
            with self.db:
                self.db.execute('UPDATE projects SET name=? WHERE id=? AND user_id IS NOT DISTINCT FROM CAST(? AS uuid)', (name, pid,self.user_id))
        except exc.IntegrityError as e:
            raise ValueError('A project with that name already exists.') from e
        return self.get(pid)

    def delete(self, pid):
        with self.db:
            self.get(pid)
            schema = project_schema(self.namespace, pid)
            self.db.connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
            self.db.execute('DELETE FROM projects WHERE id=? AND user_id IS NOT DISTINCT FROM CAST(? AS uuid)', (pid,self.user_id))
