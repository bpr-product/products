"""Remove expired security records. Schedule periodically in the deployment environment."""
from backend.source.dal.db_session import make_engine, Database
from backend.source.utils import config


def main():
    engine=make_engine()
    try:
        db=Database(engine,config.DB_NAMESPACE)
        with db:
            for table in ('authorization_requests','sessions','login_limits'):
                result=db.execute(f'DELETE FROM {table} WHERE expires_at<=now()')
                print(f'{table}: {result.rowcount} expired records removed.')
    finally:
        engine.dispose()


if __name__=='__main__':
    main()
