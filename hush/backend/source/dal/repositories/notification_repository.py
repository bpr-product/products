"""Durable PostgreSQL delivery queue. Workers compete safely using leased rows."""
from uuid import uuid4
from backend.source.dal.db_session import Database
from backend.source.utils import config

MAX_ATTEMPTS=5

class NotificationRepository:
    def __init__(self,engine,namespace=None):
        self.db=Database(engine,namespace or config.DB_NAMESPACE)

    def claim(self):
        lease=str(uuid4())
        row=self.db.execute('''WITH next AS (
            SELECT n.id FROM notifications n LEFT JOIN account_tokens t ON t.token_hash=n.token_hash
            WHERE n.available_at<=now() AND n.expires_at>now() AND (n.token_hash IS NULL OR t.expires_at>now())
            AND n.attempts<? AND (n.lease_until IS NULL OR n.lease_until<=now())
            ORDER BY n.available_at,n.created_at LIMIT 1 FOR UPDATE OF n SKIP LOCKED
        ) UPDATE notifications n SET lease_until=now()+interval '2 minutes', lease_id=CAST(? AS uuid), attempts=n.attempts+1
          FROM next WHERE n.id=next.id RETURNING n.id,n.ciphertext,n.attempts,n.lease_id''',(MAX_ATTEMPTS,lease)).fetchone()
        return dict(row) if row else None

    def finish(self,row,success):
        key=(str(row['id']),str(row['lease_id']))
        if success or row['attempts']>=MAX_ATTEMPTS:
            self.db.execute('DELETE FROM notifications WHERE id=CAST(? AS uuid) AND lease_id=CAST(? AS uuid)',key)
        else:
            delay=min(300,15*2**row['attempts'])
            self.db.execute("UPDATE notifications SET lease_until=NULL,lease_id=NULL,available_at=now()+(? * interval '1 second') WHERE id=CAST(? AS uuid) AND lease_id=CAST(? AS uuid)",(delay,*key))
