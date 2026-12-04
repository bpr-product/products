"""Google Workspace account authorization; independent of application sign-in.
Each provider has its own OAuth client, scopes and encrypted connection.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import httpx
from backend.source.service.accounts.security import app_origin
from backend.source.service.integrations.contracts import Credential, ProviderFailure
from backend.source.utils import config


GMAIL_READ_SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'
GMAIL_SEND_SCOPE = 'https://www.googleapis.com/auth/gmail.send'


class GoogleProvider:
    authorization_origin = 'https://accounts.google.com'
    install_url = None
    install_label = ''
    resource_type = 'account'
    resource_label = 'account'
    container_label = 'accounts'
    requires_selection = False

    def __init__(self, key, name, description, scope):
        self.id, self.name, self.description, self.scope = key, name, description, scope

    @property
    def client_id(self):
        return getattr(config, self.id.upper() + '_CLIENT_ID')

    @property
    def client_secret(self):
        return getattr(config, self.id.upper() + '_CLIENT_SECRET')

    @property
    def configured(self):
        # Never reuse sign-in or another integration's OAuth client.
        other = config.CALENDAR_CLIENT_ID if self.id == 'gmail' else config.GMAIL_CLIENT_ID
        return (not config.is_placeholder(self.client_id) and not config.is_placeholder(self.client_secret)
                and self.client_id not in (config.GOOGLE_CLIENT_ID, other))

    @property
    def callback_url(self):
        return app_origin() + '/p/integrations/' + self.id + '/callback'

    def authorize_url(self, state, challenge, *, capability=None):
        requested = self.requested_scopes(capability)
        return self.authorization_origin + '/o/oauth2/v2/auth?' + urlencode({
            'client_id': self.client_id, 'redirect_uri': self.callback_url,
            'response_type': 'code', 'scope': 'openid email ' + ' '.join(requested),
            'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256',
            'access_type': 'offline', 'prompt': 'consent select_account'})

    def requested_scopes(self, capability=None):
        if capability is None:
            return (self.scope,)
        if self.id == 'gmail' and capability == 'send':
            return (self.scope, GMAIL_SEND_SCOPE)
        raise ValueError('Unsupported permission request.')

    def _token(self, form, previous=None, *, capability=None, previous_scopes=()):
        try:
            r = httpx.post('https://oauth2.googleapis.com/token', data={
                'client_id': self.client_id, 'client_secret': self.client_secret, **form}, timeout=15)
            if r.status_code != 200:
                revoked = False
                try:
                    revoked = r.json().get('error') == 'invalid_grant'
                except (ValueError, AttributeError):
                    pass
                raise ProviderFailure('Google authorization could not be completed.', unauthorized=revoked)
            data = r.json()
            access, refresh = data.get('access_token'), data.get('refresh_token', previous)
            if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
                raise ProviderFailure('Google did not grant offline access. Reconnect and approve the requested permission.')
            granted = data.get('scope')
            scopes = tuple(granted.split()) if isinstance(granted, str) else tuple(previous_scopes) if previous is not None and granted is None else ()
            # A fresh grant must explicitly contain the required scopes. During
            # refresh a missing scope field preserves the previously verified grant.
            if not set(self.requested_scopes(capability)).issubset(scopes):
                raise ProviderFailure('The required Google permission was not granted.', unauthorized=True)
            seconds = int(data['expires_in'])
            if not 0 < seconds <= 86400:
                raise ValueError()
            now = datetime.now(timezone.utc)
            # Google refresh tokens often have no published expiry. Use a sentinel
            # and rely on invalid_grant to detect revocation/expiration.
            refresh_end = datetime(2099, 1, 1, tzinfo=timezone.utc)
            if data.get('refresh_token_expires_in') is not None:
                refresh_end = now + timedelta(seconds=int(data['refresh_token_expires_in']))
            return Credential(access, refresh, now + timedelta(seconds=seconds), refresh_end, scopes)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise ProviderFailure('Google authorization is temporarily unavailable.') from None

    def exchange(self, code, verifier, *, capability=None):
        return self._token({'grant_type': 'authorization_code', 'code': code,
                            'code_verifier': verifier, 'redirect_uri': self.callback_url}, capability=capability)

    def refresh(self, refresh_token, *, previous_scopes=()):
        # Older Calendar credentials predate scope recording. They were verified
        # during authorization; Gmail's old metadata grants must be reauthorized.
        known = previous_scopes or ((self.scope,) if self.id == 'calendar' else ())
        return self._token({'grant_type': 'refresh_token', 'refresh_token': refresh_token}, refresh_token, previous_scopes=known)

    @staticmethod
    def get(token, url, params=None, *, client=None):
        # Only fixed provider URLs constructed by trusted code are accepted.
        try:
            get = client.get if client else httpx.get
            r = get(url, params=params, headers={'Authorization': 'Bearer ' + token}, timeout=10, follow_redirects=False)
            print('[HUSH INTEGRATION] google_response', {'status': r.status_code}, flush=True)
            if r.status_code != 200:
                raise ProviderFailure('Google could not return the requested information.', unauthorized=r.status_code == 401)
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (httpx.HTTPError, ValueError):
            raise ProviderFailure('Google is temporarily unavailable. Try again.') from None

    def identity(self, token):
        data = self.get(token, 'https://openidconnect.googleapis.com/v1/userinfo')
        if not isinstance(data.get('sub'), str) or not isinstance(data.get('email'), str) or data.get('email_verified') is not True:
            raise ProviderFailure('Could not verify the connected Google account.')
        return data['sub'], data['email'][:254]

    def revoke(self, token):
        try:
            return httpx.post('https://oauth2.googleapis.com/revoke', data={'token': token}, timeout=10).status_code == 200
        except httpx.HTTPError:
            return False

    def list_containers(self, token, page):
        return {'items': [], 'has_more': False}

    def list_resources(self, token, container_id, page):
        return {'items': [], 'has_more': False}

    def verify_resource(self, token, resource):
        return False


class GmailProvider(GoogleProvider):
    def __init__(self):
        super().__init__('gmail', 'Gmail', 'Search your mail, review local digests and send messages you approve.',
                         GMAIL_READ_SCOPE)


class CalendarProvider(GoogleProvider):
    def __init__(self):
        super().__init__('calendar', 'Google Calendar', 'Check meetings and upcoming events in your primary calendar.',
                         'https://www.googleapis.com/auth/calendar.events.readonly')
