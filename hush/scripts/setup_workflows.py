"""Initialize the official LangGraph checkpoint schema after Alembic upgrade."""
from backend.source.service.workflows.checkpoints import setup, check_ready, collect_retired, CheckpointError
from backend.source.utils import config

if __name__ == '__main__':
    try:
        setup(config.DB_NAMESPACE)
        check_ready(config.DB_NAMESPACE)
        collect_retired(config.DB_NAMESPACE)
    except CheckpointError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(f'Checkpoint setup failed ({type(exc).__name__}). Check the direct database URL and migrations.') from None
    print('Workflow checkpoint storage is ready.')
