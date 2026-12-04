"""Non-destructive setup checks; optional live calls use only synthetic data."""
import argparse
from backend.source.service.ai.embeddings import Embedder
from backend.source.service.ai.provider import complete
from backend.source.service.ai.errors import ProviderError
from backend.source.utils import config
from backend.source.utils.text import parse_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--embedding', action='store_true', help='Test Gemini with synthetic text')
    parser.add_argument('--llm', action='store_true', help='Test JSON completion with a synthetic prompt')
    parser.add_argument('--config-only', action='store_true', help='Validate settings without network calls')
    parser.add_argument('--no-db', action='store_true', help='Skip PostgreSQL check')
    args = parser.parse_args(argv)
    if args.config_only and (args.llm or args.embedding):
        parser.error('--config-only cannot be combined with live checks')
    state = config.safe_config()
    print(f"LLM: {state['provider']} / {state['model'] or '(not set)'}")
    for name in ('BASE_URL', 'LLM_BASE_URL', 'LLM_API_KEY', 'LLM_MODEL', 'GEMINI_API_KEY'):
        if name in state['sources']:
            print(f"  {name}: {state['sources'][name]}")
    for warning in state['warnings']:
        print('WARNING:', warning)
    for issue in state['issues']:
        print('LLM CONFIG ERROR:', issue)
    for issue in state['embedding_issues']:
        print('EMBEDDING:', issue)
    failed = bool(state['issues']) or (config.EMBEDDINGS != 'off' and bool(state['embedding_issues']))
    if args.config_only:
        if not failed:
            print('Configuration: OK (credentials have not been tested).')
        return int(failed)
    if not args.no_db:
        engine = None
        try:
            from backend.source.dal.db_session import make_engine
            engine = make_engine()
            ns = config.namespace(config.DB_NAMESPACE)
            with engine.connect() as conn:
                vector = conn.exec_driver_sql("SELECT extversion FROM pg_extension WHERE extname='vector'").scalar()
                version = conn.exec_driver_sql(f'SELECT version_num FROM "{ns}".alembic_version').scalar()
                projects = conn.exec_driver_sql(f'SELECT COUNT(*) FROM "{ns}".projects').scalar()
            if not vector or not version:
                raise RuntimeError('Database not migrated')
            print(f'PostgreSQL: OK; pgvector: {vector}; migration: {version}; projects: {projects}')
        except Exception as exc:
            print(f'DATABASE ERROR ({type(exc).__name__}): check DATABASE_URL, SSL and alembic upgrade head.')
            failed = True
        finally:
            if engine is not None:
                engine.dispose()
    if args.llm and not state['issues']:
        try:
            result = complete([{'role': 'user', 'content': 'Return only JSON: {"ok": true}'}], max_tokens=200, temperature=0, json_mode=True)
            if parse_json(result).get('ok') is not True:
                raise ValueError('Unexpected test JSON')
            print('LLM: OK; structured JSON returned.')
        except ProviderError as exc:
            print('LLM ERROR:', exc)
            failed = True
        except Exception:
            print('LLM ERROR: model did not return the expected JSON. Check model compatibility.')
            failed = True
    if args.embedding:
        emb = Embedder()
        vec = emb.embed_one('Synthetic HUSH connection test')
        if vec and len(vec) == config.EMBED_DIM:
            print(f'Gemini: OK; {config.EMBED_DIM}-dimensional vector returned.')
        else:
            print('EMBEDDING ERROR:', emb.error or 'No vector returned.')
            failed = True
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
