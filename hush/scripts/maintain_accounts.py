"""Delete expired security records only. Run daily from a trusted job scheduler."""
from backend.source.dal.db_session import make_engine,Database
from backend.source.utils import config


def main():
    engine=make_engine();db=Database(engine,config.DB_NAMESPACE)
    try:
        for table,condition in (
            ('notifications','expires_at<=now()'),
            ('account_tokens','expires_at<=now()'),
            ('identity_requests','expires_at<=now()'),
            ('authorization_requests','expires_at<=now()'),
            ('sessions',"expires_at<=now() OR last_seen_at<=now()-interval '2 hours'"),
            ('login_limits','expires_at<=now()'),
            ('account_events',"created_at<now()-interval '90 days'"),
        ):
            count=0
            while True:
                result=db.execute(f'DELETE FROM {table} WHERE ctid IN (SELECT ctid FROM {table} WHERE {condition} LIMIT 1000 FOR UPDATE SKIP LOCKED)')
                count+=result.rowcount
                if result.rowcount<1000:break
            print(f'{table}: {count} expired records removed')
    finally:engine.dispose()


if __name__=='__main__':main()
