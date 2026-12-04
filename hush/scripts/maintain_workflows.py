"""Collect retired, content-free workflow checkpoints. Safe to run repeatedly."""
from backend.source.service.workflows.checkpoints import collect_retired
from backend.source.utils import config

if __name__ == '__main__':
    try:
        print(f'Processed {collect_retired(config.DB_NAMESPACE, 1000)} retired checkpoint IDs.')
    except Exception as exc:
        raise SystemExit(f'Workflow maintenance failed ({type(exc).__name__}).') from None
