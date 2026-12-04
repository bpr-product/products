"""Google OpenID Connect adapter. Verify signed identity, not browser-supplied email."""
import base64
import hashlib
import hmac
import secrets
import json
import time
from urllib.parse import urlencode
import httpx
from backend.source.utils import config
from .security import app_origin
from .lifecycle import AccountError,email_address,display_name
from backend.source.utils.encryption import CredentialStore,CredentialError
from backend.source.dal.repositories.account_repository import digest


def configured():
    if not (config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET):return False
    try:CredentialStore()
    except CredentialError:return False
    return True


def callback_url():
    return app_origin()+'/p/account/google/callback'


def begin(repo,browser,purpose,session_id=None):
    if not configured():raise AccountError('Google sign-in is not configured.',503)
    state=secrets.token_urlsafe(32); nonce=secrets.token_urlsafe(32); verifier=secrets.token_urlsafe(48)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    repo.save_identity_request(state,browser,purpose,session_id,nonce,CredentialStore().encrypt('identity:'+digest(state),{'verifier':verifier}))
    return 'https://accounts.google.com/o/oauth2/v2/auth?'+urlencode({'client_id':config.GOOGLE_CLIENT_ID,'redirect_uri':callback_url(),'response_type':'code','scope':'openid email profile','state':state,'nonce':nonce,'code_challenge':challenge,'code_challenge_method':'S256','prompt':'select_account','claims':json.dumps({'id_token':{'auth_time':{'essential':True}}})})


def verify_response(code,pending):
    try:
        from google.oauth2 import id_token
        from google.auth.transport.requests import Request
        import requests
        class BoundedRequest(Request):
            def __call__(self,*args,**kwargs):
                kwargs['timeout']=8
                return super().__call__(*args,**kwargs)
        verifier=CredentialStore().decrypt('identity:'+pending['state_hash'],pending['verifier'])['verifier']
        response=httpx.post('https://oauth2.googleapis.com/token',data={'code':code,'client_id':config.GOOGLE_CLIENT_ID,'client_secret':config.GOOGLE_CLIENT_SECRET,'redirect_uri':callback_url(),'grant_type':'authorization_code','code_verifier':verifier},timeout=10,follow_redirects=False)
        response.raise_for_status()
        with requests.Session() as session:
            claims=id_token.verify_oauth2_token(response.json()['id_token'],BoundedRequest(session=session),config.GOOGLE_CLIENT_ID)
        if not hmac.compare_digest(str(claims.get('nonce','')),pending['nonce']) or claims.get('email_verified') is not True:
            raise ValueError('Invalid claims')
        if not isinstance(claims.get('email'),str):raise ValueError('Invalid email claim')
        if not isinstance(claims.get('sub'),str) or not claims['sub'] or len(claims['sub'])>255:
            raise ValueError('Invalid subject')
        return claims
    except Exception:
        # Provider exceptions can contain credentials; never include them in response/logs.
        raise AccountError('Google could not verify your sign-in. Try again.',400) from None


def recently_authenticated(claims):
    value=claims.get('auth_time')
    return isinstance(value,(int,float)) and not isinstance(value,bool) and 0 <= time.time()-value <= config.REAUTH_MINUTES*60


def resolve(repo,claims,pending,user=None):
    subject=claims['sub']; email=email_address(claims['email'])
    with repo.db:
        repo.lock_email(email)
        # Serialize by provider subject as well as email.
        repo.db.execute('SELECT pg_advisory_xact_lock(hashtextextended(?,0))',(repo.db.schema+':identity:google:'+subject,))
        linked=repo.identity('google',subject)
        purpose=pending['purpose']
        if purpose=='reauth':
            if not recently_authenticated(claims):raise AccountError('Google has not recently authenticated you. Use email confirmation instead.',403)
            if not user or linked!=str(user['user_id']):raise AccountError('Choose the Google account linked to your HUSH account.',403)
            return linked
        if purpose=='link':
            if not user or not repo.fresh(user):raise AccountError('Confirm your identity before linking Google.',403)
            uid=str(user['user_id'])
            if linked and linked!=uid:raise AccountError('This Google account is already linked to another account.',409)
            if not linked:
                if any(row['provider']=='google' for row in repo.identities(uid)):raise AccountError('Remove your existing Google sign-in method first.',409)
                repo.link(uid,'google',subject);repo.invalidate_tokens(uid,user['email']);repo.revoke_all(uid,user['session_id']);repo.event(uid,'identity_linked')
            return uid
        if linked:
            existing=repo.user(linked)
            if not existing or existing['disabled_at'] or not existing['email_verified_at']:raise AccountError('This account is unavailable.',403)
            return linked
        if repo.by_email(email):
            raise AccountError('Sign in to the existing account first, then link Google in Security.',409)
        # Google is authoritative for Gmail and Google Workspace addresses. For external
        # email addresses require independent email verification via password registration.
        if not (email.endswith('@gmail.com') or claims.get('hd')):
            raise AccountError('Create an account with email verification first, then link Google.',409)
        name=display_name(str(claims.get('name') or 'New user')[:100])
        uid=repo.create_verified(email,name);repo.link(uid,'google',subject);repo.event(uid,'google_registration')
        return uid
