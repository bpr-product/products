"""Provider-independent account connection and resource storage."""
from datetime import datetime, timedelta, timezone
import uuid
from backend.source.dal.db_session import Database
from backend.source.dal.repositories.account_repository import digest
from backend.source.utils import config


class ConnectionRepository:
    def __init__(self,engine,namespace=None):
        self.db=Database(engine,namespace or config.DB_NAMESPACE)

    def get(self,user_id,integration_id):
        row=self.db.execute('''SELECT c.id,c.user_id,c.integration_id,c.external_id,c.account_name,c.status,
            k.ciphertext,k.expires_at,k.refresh_expires_at FROM connections c
            LEFT JOIN connection_credentials k ON k.connection_id=c.id WHERE c.user_id=CAST(? AS uuid) AND c.integration_id=?''',(str(user_id),integration_id)).fetchone()
        return dict(row) if row else None

    def save_request(self,session_id,integration_id,state,verifier):
        with self.db:
            self.db.execute('DELETE FROM authorization_requests WHERE expires_at<=now() OR (session_id=? AND integration_id=?)',(session_id,integration_id))
            self.db.execute('INSERT INTO authorization_requests(state_hash,session_id,integration_id,verifier,expires_at) VALUES(?,?,?,?,?)',(digest(state),session_id,integration_id,verifier,datetime.now(timezone.utc)+timedelta(minutes=10)))

    def consume_request(self, session_id, integration_id, state):
        """Claim the state once and scrub its encrypted PKCE verifier immediately."""
        key = (digest(state), session_id, integration_id)
        with self.db:
            row = self.db.execute("""SELECT verifier FROM authorization_requests
                WHERE state_hash=? AND session_id=? AND integration_id=?
                AND status='pending' AND expires_at>now() FOR UPDATE""", key).fetchone()
            if not row:
                return None
            self.db.execute("""UPDATE authorization_requests SET status='processing', verifier=''
                WHERE state_hash=? AND session_id=? AND integration_id=?""", key)
            return row[0]

    def finish_request(self, session_id, integration_id, state, success):
        self.db.execute("""UPDATE authorization_requests SET status=?, verifier='',
            expires_at=now()+interval '2 minutes' WHERE state_hash=? AND session_id=?
            AND integration_id=? AND status='processing'""",
            ('connected' if success else 'failed', digest(state), session_id, integration_id))

    def fail_pending_request(self, session_id, integration_id, state):
        """A callback which cannot start (e.g. account busy) must not look pending forever."""
        self.db.execute("""UPDATE authorization_requests SET status='failed', verifier='',
            expires_at=now()+interval '2 minutes' WHERE state_hash=? AND session_id=?
            AND integration_id=? AND status='pending' AND expires_at>now()""",
            (digest(state), session_id, integration_id))

    def request_status(self, session_id, integration_id, attempt_id):
        row = self.db.execute("""SELECT status FROM authorization_requests WHERE state_hash=?
            AND session_id=? AND integration_id=? AND expires_at>now()""",
            (attempt_id, session_id, integration_id)).fetchone()
        return row[0] if row else 'expired'

    def cancel_request(self, session_id, integration_id, attempt_id):
        self.db.execute("""UPDATE authorization_requests SET status='cancelled', verifier=''
            WHERE state_hash=? AND session_id=? AND integration_id=? AND status='pending'""",
            (attempt_id, session_id, integration_id))
        return self.request_status(session_id, integration_id, attempt_id)

    def save(self,user_id,integration_id,connection_id,external_id,account_name,ciphertext,credential):
        with self.db:
            self.db.execute('''INSERT INTO connections(id,user_id,integration_id,external_id,account_name,status) VALUES(CAST(? AS uuid),CAST(? AS uuid),?,?,?,'connected')
                ON CONFLICT(user_id,integration_id) DO UPDATE SET account_name=excluded.account_name,status='connected',updated_at=now()
                WHERE connections.external_id=excluded.external_id''',(connection_id,str(user_id),integration_id,external_id,account_name))
            row=self.get(user_id,integration_id)
            if not row or str(row['id'])!=connection_id or row['external_id']!=external_id:
                raise ValueError('Disconnect the previous account before connecting a different account.')
            self.update_credentials(connection_id,ciphertext,credential)

    def update_credentials(self,connection_id,ciphertext,credential):
        self.db.execute('''INSERT INTO connection_credentials(connection_id,ciphertext,expires_at,refresh_expires_at) VALUES(CAST(? AS uuid),?,?,?)
        ON CONFLICT(connection_id) DO UPDATE SET ciphertext=excluded.ciphertext,expires_at=excluded.expires_at,refresh_expires_at=excluded.refresh_expires_at,updated_at=now()''',(str(connection_id),ciphertext,credential.expires_at,credential.refresh_expires_at))

    def reconnect_required(self,user_id,integration_id):
        with self.db:
            row=self.get(user_id,integration_id)
            if row:
                self.db.execute("UPDATE connections SET status='reconnect_required',updated_at=now() WHERE id=CAST(? AS uuid)",(str(row['id']),))
                self.db.execute('DELETE FROM connection_credentials WHERE connection_id=CAST(? AS uuid)',(str(row['id']),))

    def resources(self,connection_id):
        return [dict(r) for r in self.db.execute('SELECT external_id,resource_type,name,container_id FROM connection_resources WHERE connection_id=CAST(? AS uuid) ORDER BY lower(name) LIMIT 500',(str(connection_id),))]

    def resource(self,connection_id,kind,name):
        row=self.db.execute('SELECT external_id,resource_type,name,container_id FROM connection_resources WHERE connection_id=CAST(? AS uuid) AND resource_type=? AND lower(name)=lower(?)',(str(connection_id),kind,name)).fetchone()
        return dict(row) if row else None

    def add_resource(self,connection_id,kind,resource):
        with self.db:
            if self.db.execute('SELECT count(*) FROM connection_resources WHERE connection_id=CAST(? AS uuid)',(str(connection_id),)).fetchone()[0]>=500:
                raise ValueError('A connection can have up to 500 selected resources.')
            self.db.execute('''INSERT INTO connection_resources(connection_id,external_id,resource_type,name,container_id) VALUES(CAST(? AS uuid),?,?,?,?)
                ON CONFLICT(connection_id,resource_type,external_id) DO UPDATE SET name=excluded.name,container_id=excluded.container_id''',(str(connection_id),resource['external_id'],kind,resource['name'],resource['container_id']))

    def remove_resource(self,connection_id,kind,external_id):
        self.db.execute('DELETE FROM connection_resources WHERE connection_id=CAST(? AS uuid) AND resource_type=? AND external_id=?',(str(connection_id),kind,external_id))

    def remove(self,user_id,integration_id):
        # Invalidate pending authorizations for this user as well as stored tokens.
        with self.db:
            self.db.execute('DELETE FROM authorization_requests WHERE integration_id=? AND session_id IN (SELECT id FROM sessions WHERE user_id=CAST(? AS uuid))',(integration_id,str(user_id)))
            self.db.execute('DELETE FROM connections WHERE user_id=CAST(? AS uuid) AND integration_id=?',(str(user_id),integration_id))
