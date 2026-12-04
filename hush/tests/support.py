"""Explicit opt-in PostgreSQL integration-test database. Never read application DATABASE_URL for tests."""
import os
import secrets
import unittest
from unittest.mock import patch
from alembic import command
from alembic.config import Config
from backend.source.dal.db_session import Database, make_engine
from backend.source.dal.repositories.project_repository import ProjectRepository
from backend.source.service.projects.workspace import Workspace
from backend.source.utils import config


class NoEmbedding:
    available = False
    error = 'Disabled in tests'
    def embed(self, texts): return None
    def embed_one(self, text): return None


class PostgresCase(unittest.TestCase):
    def setUp(self):
        url = os.getenv('HUSH_TEST_DATABASE_URL')
        if not url:
            self.skipTest('Set HUSH_TEST_DATABASE_URL to a disposable PostgreSQL/Neon test branch.')
        self.engine = make_engine(url)
        self.ns = 'hush_test_' + secrets.token_hex(8)
        self.addCleanup(self.cleanup_db)
        with patch.object(config, 'DATABASE_URL', url), patch.object(config, 'DB_NAMESPACE', self.ns):
            command.upgrade(Config(str(config.ROOT / 'alembic.ini')), 'head')
        self.registry = ProjectRepository(self.engine, self.ns)

    def cleanup_db(self):
        try:
            # Drop only schemas allocated to this randomly generated test namespace.
            with self.engine.begin() as conn:
                names = conn.exec_driver_sql('SELECT nspname FROM pg_namespace').scalars().all()
                for name in names:
                    if name == self.ns or name.startswith(self.ns + '_p_'):
                        if all(c in 'abcdefghijklmnopqrstuvwxyz0123456789_' for c in name):
                            conn.exec_driver_sql(f'DROP SCHEMA "{name}" CASCADE')
        finally:
            self.engine.dispose()

    def new_database(self, name='Test memory'):
        project = self.registry.create(name)
        return Database(self.engine, self.registry.schema(project['id']))

    def workspace(self, llm_fn=None, embedder=None):
        return Workspace(self.engine, self.ns, llm_fn=llm_fn, embedder=embedder if embedder is not None else NoEmbedding())
