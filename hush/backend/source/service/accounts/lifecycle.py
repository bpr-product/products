"""Account lifecycle. Public challenges never adopt existing unowned data."""
from email_validator import validate_email, EmailNotValidError
from .passwords import validate, hash_password, DUMMY_HASH
from .security import verify_password
from . import notifications


class AccountError(ValueError):
    def __init__(self,message,status=400):
        super().__init__(message); self.status=status


def email_address(value):
    try:
        result=validate_email(value.strip(),check_deliverability=False,allow_smtputf8=False,test_environment=False)
        return result.ascii_email.lower()
    except EmailNotValidError:
        raise AccountError('Enter a valid email address.') from None


def display_name(value):
    value=value.strip()
    if not 1<=len(value)<=100 or any(ord(c)<32 for c in value):
        raise AccountError('Enter a name between 1 and 100 characters.')
    return value


class AccountService:
    def __init__(self, repo):
        self.repo=repo

    def register(self,name,email,password):
        notifications.validate_settings()
        name,email=display_name(name),email_address(email)
        encoded=hash_password(validate(password,email))
        with self.repo.db:
            self.repo.lock_email(email)
            # Never alter an existing account in response to a public signup.
            if self.repo.by_email(email):return
            token=self.repo.issue_token('registration',email,payload={'name':name,'password_hash':encoded},minutes=60)
            notifications.send_link(self.repo.db,email,'registration',token)

    def request_verification(self,email,password):
        notifications.validate_settings()
        email=email_address(email)
        user=self.repo.by_email(email)
        valid=verify_password(password,user['password_hash'] if user and user['password_hash'] else DUMMY_HASH)
        if user and user['password_hash'] and valid and not user['disabled_at'] and not user['email_verified_at']:
            with self.repo.db:
                token=self.repo.issue_token('verification',email,user['id'],minutes=60)
                notifications.send_link(self.repo.db,email,'verification',token,user['id'])

    def verify_email(self,token,password):
        from contextlib import nullcontext
        with self.repo.db:
            candidate=self.repo.read_token(token,('registration','verification'),lock=False)
        if not candidate:raise AccountError('This link is invalid or expired. Request a new one.')
        guard=self.repo.lock(str(candidate['user_id'])) if candidate['user_id'] else nullcontext()
        with guard, self.repo.db:
            self.repo.lock_email(candidate['email'])
            row=self.repo.read_token(token,('registration','verification'))
            if not row:raise AccountError('This link is invalid or expired. Request a new one.')
            email=row['email']
            user=self.repo.by_email(email)
            if row['purpose']=='registration':
                if user:raise AccountError('An account already exists. Sign in or reset your password.',409)
                data=row['payload']
                if not verify_password(password,data['password_hash']):raise AccountError('Enter the password chosen when registering.')
                uid=self.repo.create_verified(email,data['name'],data['password_hash'])
            else:
                if not user or user['disabled_at'] or str(user['id'])!=str(row['user_id']) or not verify_password(password,user['password_hash']):
                    raise AccountError('This verification request could not be confirmed.')
                uid=user['id']
                self.repo.db.execute('UPDATE users SET email_verified_at=now(),updated_at=now() WHERE id=CAST(? AS uuid)',(str(uid),))
            self.repo.consume_token(token)
            self.repo.invalidate_tokens(uid,email)
            self.repo.event(uid,'email_verified')
        return True

    def recovery(self,email):
        notifications.validate_settings()
        email=email_address(email)
        user=self.repo.by_email(email)
        if user and not user['disabled_at']:
            with self.repo.db:
                token=self.repo.issue_token('recovery',email,user['id'])
                notifications.send_link(self.repo.db,email,'recovery',token,user['id'])

    def reset(self,token,password):
        # Resolve user before taking the shared per-account lock; revalidate token inside it.
        with self.repo.db:
            first=self.repo.read_token(token,('recovery',),lock=False)
        if not first:raise AccountError('This link is invalid or expired. Request a new one.')
        uid=str(first['user_id'])
        encoded=hash_password(validate(password,first['email']))
        with self.repo.lock(uid), self.repo.db:
            row=self.repo.read_token(token,('recovery',)); user=self.repo.user(uid)
            if not row or not user or user['disabled_at'] or user['email']!=row['email']:
                raise AccountError('This link is invalid or expired. Request a new one.')
            self.repo.db.execute('UPDATE users SET password_hash=?,email_verified_at=COALESCE(email_verified_at,now()),updated_at=now() WHERE id=CAST(? AS uuid)',(encoded,uid))
            self.repo.invalidate_tokens(uid,user['email']); self.repo.revoke_all(uid)
            self.repo.event(uid,'password_reset')
        notifications.notify(self.repo.db,user['email'],'Password reset','Your HUSH password was reset. All previous sessions were signed out.',uid)

    def profile(self,user):
        row=self.repo.user(user['user_id'])
        return {'name':row['name'],'email':row['email'],'has_password':bool(row['password_hash']), 'identities':self.repo.identities(row['id']), 'recent_authentication':self.repo.fresh(user)}

    def require_recent(self,user):
        if not self.repo.fresh(user):raise AccountError('Confirm your identity in Security before continuing.',403)

    def request_reauthentication(self,user):
        notifications.validate_settings()
        with self.repo.db:
            token=self.repo.issue_token('reauthentication',user['email'],user['user_id'],payload={'session_id':user['session_id']},minutes=10)
            notifications.send_link(self.repo.db,user['email'],'reauthentication',token,user['user_id'])

    def confirm_reauthentication(self,user,token):
        with self.repo.db:
            row=self.repo.read_token(token,('reauthentication',))
            if not row or str(row['user_id'])!=str(user['user_id']) or row['email']!=user['email'] or row['payload'].get('session_id')!=user['session_id']:
                raise AccountError('This confirmation is invalid or expired. Request a new link from this browser.')
            self.repo.consume_token(token)
            self.repo.event(user['user_id'],'reauthenticated')

    def change_password(self,user,password):
        self.require_recent(user)
        uid=str(user['user_id']); encoded=hash_password(validate(password,user['email']))
        with self.repo.db:
            self.repo.db.execute('UPDATE users SET password_hash=?,updated_at=now() WHERE id=CAST(? AS uuid)',(encoded,uid))
            self.repo.invalidate_tokens(uid,user['email']); self.repo.revoke_all(uid,user['session_id']); self.repo.event(uid,'password_changed')
        notifications.notify(self.repo.db,user['email'],'Password changed','Your HUSH password was changed. Other devices have been signed out.',uid)

    def request_email_change(self,user,email):
        self.require_recent(user); notifications.validate_settings(); email=email_address(email)
        if email==user['email']:raise AccountError('Enter a different email address.')
        if self.repo.by_email(email):raise AccountError('That email cannot be used.',409)
        with self.repo.db:
            token=self.repo.issue_token('email_change',email,user['user_id'])
            notifications.send_link(self.repo.db,email,'email_change',token,user['user_id'])
        notifications.notify(self.repo.db,user['email'],'Email change requested','An email change was requested for your HUSH account.',user['user_id'])

    def confirm_email_change(self,user,token):
        self.require_recent(user); uid=str(user['user_id'])
        with self.repo.db:
            row=self.repo.read_token(token,('email_change',))
            if not row or str(row['user_id'])!=uid:raise AccountError('This email change link is invalid or expired.')
            self.repo.lock_email(row['email'])
            if self.repo.by_email(row['email']):raise AccountError('That email cannot be used.',409)
            self.repo.db.execute('UPDATE users SET email=?,email_verified_at=now(),updated_at=now() WHERE id=CAST(? AS uuid)',(row['email'],uid))
            self.repo.invalidate_tokens(uid,user['email']); self.repo.revoke_all(uid,user['session_id']); self.repo.event(uid,'email_changed')
        notifications.notify(self.repo.db,user['email'],'Email changed','Your HUSH account email address was changed.',uid)

    def unlink(self,user,provider):
        self.require_recent(user); uid=str(user['user_id'])
        with self.repo.db:
            row=self.repo.user(uid)
            identities=self.repo.identities(uid)
            if not row['password_hash'] and len(identities)<=1:raise AccountError('Add a password before removing your last sign-in method.')
            self.repo.db.execute('DELETE FROM account_identities WHERE user_id=CAST(? AS uuid) AND provider=?',(uid,provider))
            self.repo.invalidate_tokens(uid,user['email']);self.repo.revoke_all(uid,user['session_id']); self.repo.event(uid,'identity_unlinked')
        notifications.notify(self.repo.db,user['email'],'Sign-in method removed','A linked sign-in method was removed from your HUSH account.',uid)

    def delete(self,user,confirmation,integrations):
        self.require_recent(user);uid=str(user['user_id'])
        if confirmation.strip().lower()!=user['email']:raise AccountError('Enter your account email to confirm deletion.')
        from backend.source.dal.db_session import project_schema
        # Revoke remote access best-effort. Local deletion remains authoritative.
        for item in self.repo.db.execute('SELECT integration_id FROM connections WHERE user_id=CAST(? AS uuid)',(uid,)):
            try:integrations.disconnect(uid,item['integration_id'])
            except Exception:pass
        with self.repo.db:
            rows=self.repo.db.execute('SELECT id FROM projects WHERE user_id=CAST(? AS uuid)',(uid,)).fetchall()
            for row in rows:
                schema=project_schema(self.repo.db.schema,row['id'])
                self.repo.db.connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
            self.repo.db.execute('DELETE FROM projects WHERE user_id=CAST(? AS uuid)',(uid,))
            self.repo.invalidate_tokens(uid,user['email'])
            self.repo.db.execute('DELETE FROM users WHERE id=CAST(? AS uuid)',(uid,))
        notifications.notify(self.repo.db,user['email'],'Account deleted','Your HUSH account and its live project data were deleted. Backups may be retained according to the service retention policy.')
