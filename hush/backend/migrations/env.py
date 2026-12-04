"""Migrate the HUSH registry; project schemas are provisioned transactionally by the DAL."""
from alembic import context
from backend.source.dal.db_session import make_engine
from backend.source.utils import config


def run_migrations_online():
    namespace = config.namespace(config.DB_NAMESPACE)
    engine = make_engine()
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{namespace}"')
            context.configure(connection=conn, version_table_schema=namespace,
                              transaction_per_migration=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError('Run migrations with a configured PostgreSQL connection.')
run_migrations_online()
