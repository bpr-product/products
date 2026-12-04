"""Integration lifecycle. Only backend services receive decrypted credentials."""
import base64
import hashlib
import secrets
import re
import uuid
from datetime import datetime,timedelta,timezone
from sqlalchemy.exc import IntegrityError
from backend.source.service.integrations.credentials import CredentialStore,CredentialError
from backend.source.service.integrations.providers.github import GitHubProvider
from backend.source.service.integrations.providers.google import GmailProvider, CalendarProvider, GMAIL_READ_SCOPE, GMAIL_SEND_SCOPE
from backend.source.service.integrations.contracts import ProviderFailure, IntegrationProvider
from backend.source.dal.repositories.connection_repository import ConnectionRepository


class IntegrationError(Exception):
    def __init__(self,message,status=400):
        super().__init__(message)
        self.status=status


class IntegrationService:
    def __init__(self,engine,providers: dict[str, IntegrationProvider] | None=None):
        self.repo=ConnectionRepository(engine)
        self.providers=providers if providers is not None else {p.id:p for p in (GitHubProvider(), GmailProvider(), CalendarProvider())}

    def provider(self,key):
        provider=self.providers.get(key)
        if not provider:
            raise IntegrationError('Unknown integration.',404)
        return provider

    def _cipher(self):
        try:
            return CredentialStore()
        except CredentialError as exc:
            raise IntegrationError(str(exc),503) from None

    def _ready(self,provider):
        if not provider.configured:
            raise IntegrationError('This integration has not been configured by your administrator.',503)
        return self._cipher()

    @staticmethod
    def _context(row):
        return f"connection:{row['user_id']}:{row['integration_id']}:{row['id']}"

    def _encrypt(self,row,credential):
        return self._cipher().encrypt(self._context(row),{'access_token':credential.access_token,'refresh_token':credential.refresh_token,'scopes':list(credential.scopes)})

    def _grant(self,row):
        return self._cipher().decrypt(self._context(row),row['ciphertext'])

    def list(self,user_id):
        result=[]
        for key,provider in self.providers.items():
            row=self.repo.get(user_id,key)
            ready=provider.configured
            if ready:
                try: self._cipher()
                except IntegrationError: ready=False
            status=row['status'] if row else 'not_connected'
            if row and status=='connected' and (not row.get('ciphertext') or row['refresh_expires_at']<=datetime.now(timezone.utc)):
                status='reconnect_required'
            can_send = False
            if key == 'gmail' and status == 'connected':
                try:
                    scopes = self._grant(row).get('scopes', [])
                    if GMAIL_READ_SCOPE not in scopes:
                        status = 'reconnect_required'
                    else:
                        can_send = GMAIL_SEND_SCOPE in scopes
                except (CredentialError, IntegrationError, TypeError, AttributeError):
                    status = 'reconnect_required'
            result.append({'id':key,'name':provider.name,'available':ready,'install_url':provider.install_url if ready else None,
                           'description':provider.description,'resource_label':provider.resource_label,'container_label':provider.container_label,
                           'install_label':provider.install_label,'authorization_origin':provider.authorization_origin,
                           'requires_selection':getattr(provider,'requires_selection',True) is not False,
                           'status':status,'account_name':row['account_name'] if row else None,
                           **({'can_send':can_send} if key == 'gmail' else {}),
                           'resources':self.repo.resources(row['id']) if row else []})
        return result

    def begin(self,user,key,capability=None):
        provider=self.provider(key)
        cipher=self._ready(provider)
        if capability is not None and (key != 'gmail' or capability != 'send'):
            raise IntegrationError('Unsupported permission request.')
        state=secrets.token_urlsafe(32)
        verifier=secrets.token_urlsafe(48)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        context=f"authorization:{user['session_id']}:{key}:{state}"
        request = {'verifier':verifier,'capability':capability} if capability else verifier
        self.repo.save_request(user['session_id'],key,state,cipher.encrypt(context,request))
        url = provider.authorize_url(state,challenge,capability=capability) if capability else provider.authorize_url(state,challenge)
        return {'authorization_url': url,
                'attempt_id': hashlib.sha256(state.encode()).hexdigest()}

    def authorization_status(self, user, key, attempt_id):
        self.provider(key)
        if not re.fullmatch(r'[a-f0-9]{64}', attempt_id):
            raise IntegrationError('Invalid authorization request.')
        return self.repo.request_status(user['session_id'], key, attempt_id)

    def cancel_authorization(self, user, key, attempt_id):
        self.provider(key)
        if not re.fullmatch(r'[a-f0-9]{64}', attempt_id):
            raise IntegrationError('Invalid authorization request.')
        return self.repo.cancel_request(user['session_id'], key, attempt_id)

    def complete(self,user,key,state,code,error=None):
        provider=self.provider(key)
        cipher=self._ready(provider)
        if not state or len(state)!=43:
            raise IntegrationError('Authorization expired or invalid. Connect again.')
        encrypted=self.repo.consume_request(user['session_id'],key,state)
        if not encrypted:
            raise IntegrationError('Authorization expired or invalid. Connect again.')
        success = False
        try:
            if error or not code or len(code)>2048:
                raise IntegrationError('Authorization was cancelled or denied.')
            request=cipher.decrypt(f"authorization:{user['session_id']}:{key}:{state}",encrypted)
            if isinstance(request,dict):
                if key != 'gmail' or request.get('capability') != 'send' or not isinstance(request.get('verifier'),str):
                    raise IntegrationError('Invalid permission request.')
                credential=provider.exchange(code,request['verifier'],capability='send')
            else:
                credential=provider.exchange(code,request)
            external_id,name=provider.identity(credential.access_token)
            uid=str(user['user_id'])
            previous=self.repo.get(uid,key)
            if previous and previous['external_id']!=external_id:
                raise IntegrationError('Disconnect the existing account before connecting a different account.',409)
            row={'id':str(previous['id']) if previous else str(uuid.uuid4()),'user_id':uid,'integration_id':key}
            try:
                with self.repo.db:
                    self.repo.save(uid,key,row['id'],external_id,name,self._encrypt(row,credential),credential)
                    self.repo.finish_request(user['session_id'], key, state, True)
            except IntegrityError:
                raise IntegrationError('That external account is already connected to a different HUSH account.',409) from None
            print('[HUSH INTEGRATION] connected',key,flush=True)
            success = True
        finally:
            if not success:
                self.repo.finish_request(user['session_id'], key, state, False)

    def token(self,user_id,key,*,capability=None):
        provider=self.provider(key)
        self._ready(provider)
        row=self.repo.get(user_id,key)
        if not row or row['status']!='connected' or not row.get('ciphertext'):
            raise IntegrationError('Connect or reconnect your account in Integrations.',409)
        data=self._grant(row)
        scopes=data.get('scopes',[])
        if key == 'gmail':
            required={GMAIL_READ_SCOPE} | ({GMAIL_SEND_SCOPE} if capability == 'send' else set())
            if not required.issubset(scopes):
                raise IntegrationError('Approve the requested Gmail permission to continue.',409)
        now=datetime.now(timezone.utc)
        if row['expires_at']>now+timedelta(minutes=2):
            return row,data['access_token']
        if row['refresh_expires_at']<=now:
            self.repo.reconnect_required(user_id,key)
            raise IntegrationError('Your connection expired. Reconnect your account.',409)
        # Account advisory lock is held by all public callers, including agent execution.
        try:
            credential=provider.refresh(data['refresh_token'],previous_scopes=scopes) if key in ('gmail','calendar') else provider.refresh(data['refresh_token'])
        except ProviderFailure as exc:
            if exc.unauthorized:
                self.repo.reconnect_required(user_id,key)
                raise IntegrationError('Your connection expired. Reconnect your account.',409) from None
            raise
        self.repo.update_credentials(row['id'],self._encrypt(row,credential),credential)
        print('[HUSH INTEGRATION] refreshed',key,flush=True)
        if key == 'gmail' and not required.issubset(credential.scopes):
            raise IntegrationError('Approve the requested Gmail permission to continue.',409)
        return row,credential.access_token

    def _provider_read(self,user_id,key,fn):
        row,token=self.token(user_id,key)
        try:
            return fn(self.provider(key),row,token)
        except ProviderFailure as exc:
            if exc.unauthorized:
                self.repo.reconnect_required(user_id,key)
                raise IntegrationError('Your connection is no longer authorized. Reconnect your account.',409) from None
            raise

    def containers(self,user_id,key,page):
        return self._provider_read(user_id,key,lambda p,r,t:p.list_containers(t,page))

    def available_resources(self,user_id,key,container_id,page):
        return self._provider_read(user_id,key,lambda p,r,t:p.list_resources(t,container_id,page))

    def add_resource(self,user_id,key,container_id,page,external_id):
        def add(provider,row,token):
            # A submitted ID is accepted only when present in the provider's authorized inventory.
            listing=provider.list_resources(token,container_id,page)
            resource=next((r for r in listing['items'] if r['external_id']==external_id),None)
            if not resource:
                raise IntegrationError('That resource is not available to this connection.',404)
            self.repo.add_resource(row['id'],provider.resource_type,{**resource,'container_id':container_id})
        return self._provider_read(user_id,key,add)

    def remove_resource(self,user_id,key,external_id):
        provider=self.provider(key)
        row=self.repo.get(user_id,key)
        if row:
            self.repo.remove_resource(row['id'],provider.resource_type,external_id)

    def disconnect(self,user_id,key):
        provider=self.provider(key)
        revoked=False
        try:
            _,token=self.token(user_id,key)
            revoked=provider.revoke(token)
        except (IntegrationError,CredentialError,ProviderFailure):
            if key == 'gmail':
                try:
                    row=self.repo.get(user_id,key)
                    if row and row.get('ciphertext'):
                        revoked=provider.revoke(self._grant(row)['refresh_token'])
                except (IntegrationError,CredentialError,ProviderFailure,KeyError):
                    pass
        # Always delete local access and invalidate outstanding OAuth states.
        self.repo.remove(user_id,key)
        print('[HUSH INTEGRATION] disconnected',key,'provider_revoked=',revoked,flush=True)
        return {'provider_revoked':revoked}

    def unique_resource(self, user_id, key):
        """Find one provider-authorized resource, only when no HUSH selection exists.
        A complete, single-item first page of both inventories is required. No
        selection is written: the user's read request authorizes this one check.
        """
        def discover(provider, row, token):
            if not getattr(provider, 'requires_selection', True) or self.repo.resources(row['id']):
                return None
            containers = provider.list_containers(token, 1)
            if containers['has_more'] or len(containers['items']) != 1:
                return None
            container_id = containers['items'][0]['id']
            listing = provider.list_resources(token, container_id, 1)
            if listing['has_more'] or len(listing['items']) != 1:
                return None
            return {**listing['items'][0], 'container_id': container_id}
        return self._provider_read(user_id, key, discover)

    def resource_access(self,user_id,key,name,*,discovered=None):
        def verify(provider,row,token):
            resource=self.repo.resource(row['id'],provider.resource_type,name)
            # An ephemeral discovery is server-generated and only used when no
            # explicit allowlist exists. Recheck current provider membership.
            if not resource and discovered and not self.repo.resources(row['id']):
                if discovered.get('name','').casefold()==name.casefold():
                    resource=discovered
            if not resource or not provider.verify_resource(token,resource):
                raise IntegrationError('Select this repository in Integrations and verify its GitHub permissions.',403)
            return token
        return self._provider_read(user_id,key,verify)

    def account_read(self, user_id, key, reader, *, continuation_scope=None):
        """Execute an account read; bind any provider cursor to this connection.

        The scope is an opaque server-derived identifier, not an access grant.
        It prevents a saved page from being replayed after switching accounts.
        """
        from hashlib import sha256
        if getattr(self.provider(key), 'requires_selection', True):
            raise IntegrationError('Select a resource first.', 403)
        def scoped(provider, row, token):
            binding = sha256(f"{user_id}:{key}:{row['id']}:{row['external_id']}".encode()).hexdigest()
            if continuation_scope is not None and continuation_scope != binding:
                raise IntegrationError('The account changed. Start a new search.', 422)
            result = reader(provider, token)
            if isinstance(result, dict) and key == 'gmail' and (isinstance(result.get('query'), dict) or result.get('next_page_token')):
                result = {**result, 'continuation_scope': binding}
            return result
        return self._provider_read(user_id, key, scoped)
