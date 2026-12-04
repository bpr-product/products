"""Account/session persistence; only hashes of browser session tokens are stored."""
import hashlib
import json
import secrets
import uuid
import threading
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from sqlalchemy.exc import TimeoutError as PoolTimeout
from backend.source.dal.db_session import Database
from backend.source.utils import config


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class AccountRepository:
    def __init__(self, engine, namespace=None, lock_engine=None):
        self.engine = engine
        self.lock_engine = lock_engine or engine
        self.namespace = namespace or config.DB_NAMESPACE
        self._local = threading.local()

    @property
    def db(self):
        # Separate short-lived transaction contexts per request thread; no global user lock.
        if not hasattr(self._local,'db'):
            self._local.db = Database(self.engine,self.namespace)
        return self._local.db

    def by_email(self,email):
        row = self.db.execute('SELECT id,email,name,password_hash,disabled_at,email_verified_at FROM users WHERE email=?',(email,)).fetchone()
        return dict(row) if row else None

    def rate_limit(self, keys):
        allowed = True
        with self.db:
            for key,limit in sorted(keys):
                row = self.db.execute('''INSERT INTO login_limits(key, attempts, expires_at) VALUES(?,1,now()+(? * interval '1 second'))
                ON CONFLICT(key) DO UPDATE SET attempts=CASE WHEN login_limits.expires_at<=now() THEN 1 ELSE login_limits.attempts+1 END,
                expires_at=CASE WHEN login_limits.expires_at<=now() THEN now()+(? * interval '1 second') ELSE login_limits.expires_at END RETURNING attempts''',(digest(key),config.AUTH_RATE_WINDOW_SECONDS,config.AUTH_RATE_WINDOW_SECONDS)).fetchone()
                allowed &= row[0] <= limit
        return allowed

    def start(self,user_id,device='',recent=True):
        token = secrets.token_urlsafe(32)
        self.db.execute('INSERT INTO sessions(id,user_id,expires_at,device,authenticated_at) VALUES(?,CAST(? AS uuid),?,?,?)',
                        (digest(token),str(user_id),datetime.now(timezone.utc)+timedelta(hours=config.SESSION_HOURS),device[:200],datetime.now(timezone.utc) if recent else datetime(1970,1,1,tzinfo=timezone.utc)))
        self.db.execute('''DELETE FROM sessions WHERE id IN (SELECT id FROM sessions WHERE user_id=CAST(? AS uuid) ORDER BY created_at DESC,id DESC OFFSET 20)''',(str(user_id),))
        return token

    def session(self, token, touch=True):
        if not token or len(token)!=43:
            return None
        row = self.db.execute('''SELECT s.id AS session_id,s.public_id,s.authenticated_at,u.id AS user_id,u.email,u.name,u.email_verified_at FROM sessions s
        JOIN users u ON s.user_id=u.id WHERE s.id=? AND s.expires_at>now() AND s.last_seen_at>now()-(? * interval '1 minute') AND u.disabled_at IS NULL AND u.email_verified_at IS NOT NULL''',(digest(token),config.SESSION_IDLE_MINUTES)).fetchone()
        if row and touch:
            self.db.execute("UPDATE sessions SET last_seen_at=now() WHERE id=? AND last_seen_at<now()-interval '2 minutes'",(digest(token),))
        return dict(row) if row else None

    def end(self, token):
        if token and len(token)==43:
            self.db.execute('DELETE FROM sessions WHERE id=?',(digest(token),))

    def user(self, uid):
        row=self.db.execute('SELECT id,email,name,password_hash,disabled_at,email_verified_at FROM users WHERE id=CAST(? AS uuid)',(str(uid),)).fetchone()
        return dict(row) if row else None

    def event(self, uid, event):
        self.db.execute('INSERT INTO account_events(user_id,event) VALUES(CAST(? AS uuid),?)',(str(uid) if uid else None,event))

    def lock_email(self,email):
        self.db.execute('SELECT pg_advisory_xact_lock(hashtextextended(?,0))',(self.db.schema+':email:'+email,))

    def create_verified(self,email,name,encoded=None):
        uid=str(uuid.uuid4())
        self.db.execute('INSERT INTO users(id,email,name,password_hash,email_verified_at) VALUES(CAST(? AS uuid),?,?,?,now())',(uid,email,name,encoded))
        return uid

    def issue_token(self,purpose,email,uid=None,payload=None,minutes=30):
        raw=secrets.token_urlsafe(32)
        self.db.execute('''INSERT INTO account_tokens(token_hash,user_id,email,purpose,payload,expires_at)
        VALUES(?,CAST(? AS uuid),?,?,CAST(? AS jsonb),now()+(? * interval '1 minute'))''', (digest(raw),str(uid) if uid else None,email,purpose,json.dumps(payload or {}),minutes))
        return raw

    def read_token(self,raw,purposes,lock=True):
        if not isinstance(raw,str) or len(raw)!=43:return None
        row=self.db.execute('SELECT * FROM account_tokens WHERE token_hash=? AND expires_at>now()'+(' FOR UPDATE' if lock else ''),(digest(raw),)).fetchone()
        return dict(row) if row and row['purpose'] in purposes else None

    def consume_token(self,raw):
        self.db.execute('DELETE FROM account_tokens WHERE token_hash=?',(digest(raw),))

    def invalidate_tokens(self,uid,email=None):
        self.db.execute('DELETE FROM account_tokens WHERE user_id=CAST(? AS uuid) OR (email=? AND user_id IS NULL)',(str(uid),email))

    def identities(self,uid):
        return [dict(r) for r in self.db.execute('SELECT provider,created_at FROM account_identities WHERE user_id=CAST(? AS uuid)',(str(uid),))]

    def identity(self,provider,subject):
        row=self.db.execute('SELECT user_id FROM account_identities WHERE provider=? AND subject=?',(provider,subject)).fetchone()
        return str(row[0]) if row else None

    def link(self,uid,provider,subject):
        self.db.execute('INSERT INTO account_identities(user_id,provider,subject) VALUES(CAST(? AS uuid),?,?)',(str(uid),provider,subject))

    def devices(self,user):
        return [dict(r) for r in self.db.execute('''SELECT public_id AS id,device,created_at,last_seen_at,expires_at,(id=?) AS current
          FROM sessions WHERE user_id=CAST(? AS uuid) AND expires_at>now() AND last_seen_at>now()-(? * interval '1 minute') ORDER BY last_seen_at DESC''',(user['session_id'],str(user['user_id']),config.SESSION_IDLE_MINUTES))]

    def revoke(self,uid,public_id):
        self.db.execute('DELETE FROM sessions WHERE user_id=CAST(? AS uuid) AND public_id=CAST(? AS uuid)',(str(uid),str(public_id)))

    def revoke_all(self,uid,except_session=None):
        self.db.execute('DELETE FROM sessions WHERE user_id=CAST(? AS uuid) AND id IS DISTINCT FROM ?',(str(uid),except_session))

    def fresh(self, user):
        at=user.get('authenticated_at')
        return bool(at and at>datetime.now(timezone.utc)-timedelta(minutes=config.REAUTH_MINUTES))

    def rotate(self, user, device=''):
        with self.db:
            deleted=self.db.execute('DELETE FROM sessions WHERE id=? RETURNING id',(user['session_id'],)).fetchone()
            if not deleted:raise AccountBusy('Your session has ended. Sign in again.')
            return self.start(user['user_id'],device)

    def save_identity_request(self,state,browser,purpose,session_id,nonce,verifier):
        self.db.execute('''INSERT INTO identity_requests(state_hash,browser_hash,provider,purpose,session_id,nonce,verifier,expires_at)
          VALUES(?,?,'google',?,?,?,?,now()+interval '10 minutes')''',(digest(state),digest(browser),purpose,session_id,nonce,verifier))

    def consume_identity_request(self,state,browser,session_id):
        if len(state)!=43 or len(browser)!=43:return None
        row=self.db.execute('''DELETE FROM identity_requests WHERE state_hash=? AND browser_hash=? AND session_id IS NOT DISTINCT FROM ? AND expires_at>now() RETURNING *''',(digest(state),digest(browser),session_id)).fetchone()
        return dict(row) if row else None

    @contextmanager
    def lock(self,user_id):
        # Separate transaction-scoped advisory lock across server processes. Do not
        # queue unbounded waiting requests behind a long model invocation.
        try:
            with self.lock_engine.begin() as conn:
                from sqlalchemy import text
                acquired = conn.execute(text('SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))'),
                                        {'key':self.db.schema+':user:'+str(user_id)}).scalar_one()
                if not acquired:
                    raise AccountBusy('Another operation is running. Try again shortly.')
                yield
        except PoolTimeout:
            raise AccountBusy('The workspace is busy. Try again shortly.') from None


class AccountBusy(Exception):
    pass
