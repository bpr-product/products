"""Offline security and lifecycle contracts. No real OAuth tokens or external calls."""
import base64
import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs,urlsplit
from unittest.mock import MagicMock,patch
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.source.service.accounts.security import password_hash,verify_password,app_origin,cookie_name
from backend.source.service.integrations.credentials import CredentialStore,CredentialError
from backend.source.service.integrations.contracts import Credential,ProviderFailure
from backend.source.service.integrations.service import IntegrationService,IntegrationError
from backend.source.service.integrations.providers.github import GitHubProvider
from backend.source.service.agents.tools import ToolSet
from backend.source.utils import config
from tests.test_agent_product import fixture

A='11111111-1111-4111-8111-111111111111'
B='22222222-2222-4222-8222-222222222222'
CID='33333333-3333-4333-8333-333333333333'
USER={'user_id':A,'session_id':'a'*64,'email':'alice@example.test'}


def tokens():
    now=datetime.now(timezone.utc)
    return Credential('ghu_synthetic_access_token_for_tests','ghr_synthetic_refresh_token_for_tests',now+timedelta(hours=8),now+timedelta(days=180))


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(config,'CREDENTIAL_KEYS',Fernet.generate_key().decode())
    p=MagicMock(spec=GitHubProvider)
    p.configured=True;p.id='github';p.name='GitHub';p.resource_type='repository'
    p.description='Issues';p.resource_label='repositories';p.container_label='installations'
    p.install_label='Install';p.authorization_origin='https://github.com';p.install_url='https://github.com/apps/hush-test/installations/new'
    p.exchange.return_value=tokens();p.refresh.return_value=tokens();p.identity.return_value=('81','alice')
    s=IntegrationService(MagicMock(),{'github':p});s.repo=MagicMock()
    s.repo.get.return_value=None;s.repo.resources.return_value=[]
    return s,p


def stored(service,expired=False):
    row={'id':CID,'user_id':A,'integration_id':'github','external_id':'81','account_name':'alice','status':'connected'}
    credential=tokens()
    row.update(ciphertext=service._encrypt(row,credential),expires_at=datetime.now(timezone.utc)+timedelta(seconds=-1 if expired else 10000),refresh_expires_at=credential.refresh_expires_at)
    return row


def test_password_hash_is_salted_and_verifiable():
    a=password_hash('sample password long enough');b=password_hash('sample password long enough')
    assert a!=b and 'sample password' not in a
    assert verify_password('sample password long enough',a)
    assert not verify_password('incorrect',a)
    assert not verify_password('anything','broken')


def test_encryption_context_and_key_rotation():
    old=Fernet.generate_key().decode();new=Fernet.generate_key().decode()
    ciphertext=CredentialStore(old).encrypt('user-a:connection-a',{'token':'secret'})
    assert 'secret' not in ciphertext
    assert CredentialStore(new+','+old).decrypt('user-a:connection-a',ciphertext)=={'token':'secret'}
    with pytest.raises(CredentialError): CredentialStore(new).decrypt('user-a:connection-a',ciphertext)
    with pytest.raises(CredentialError): CredentialStore(old).decrypt('user-b:connection-a',ciphertext)
    with pytest.raises(CredentialError): CredentialStore('')


def test_oauth_begin_uses_random_state_and_pkce(service):
    s,p=service
    s.begin(USER,'github');s.begin(USER,'github')
    a,b=s.repo.save_request.call_args_list
    session,key,state,enc=a.args
    assert session==USER['session_id'] and key=='github' and len(state)==43 and b.args[2]!=state
    verifier=s._cipher().decrypt(f'authorization:{session}:{key}:{state}',enc)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    assert p.authorize_url.call_args_list[0].args==(state,challenge)
    assert verifier not in enc


def test_oauth_state_must_match_session_and_be_single_use(service):
    s,p=service;s.begin(USER,'github')
    session,key,state,enc=s.repo.save_request.call_args.args
    pending={(session,key,state):enc}
    s.repo.consume_request.side_effect=lambda sid,k,st:pending.pop((sid,k,st),None)
    with pytest.raises(IntegrationError):s.complete({**USER,'session_id':'b'*64,'user_id':B},'github',state,'code')
    p.exchange.assert_not_called()
    s.complete(USER,'github',state,'code')
    assert p.exchange.call_count==1
    with pytest.raises(IntegrationError):s.complete(USER,'github',state,'replayed')
    assert p.exchange.call_count==1
    args=s.repo.save.call_args.args
    assert args[0]==A and args[3:5]==('81','alice')
    assert tokens().access_token not in args[5]
    assert s._cipher().decrypt(f'connection:{A}:github:{args[2]}',args[5])['access_token']==tokens().access_token


def test_cancelled_authorization_never_exchanges_code(service):
    s,p=service;s.begin(USER,'github');state=s.repo.save_request.call_args.args[2]
    s.repo.consume_request.return_value=s.repo.save_request.call_args.args[3]
    with pytest.raises(IntegrationError):s.complete(USER,'github',state,'','access_denied')
    p.exchange.assert_not_called();s.repo.save.assert_not_called()


def test_reconnect_cannot_swap_external_account(service):
    s,p=service;s.begin(USER,'github');_,_,state,enc=s.repo.save_request.call_args.args
    s.repo.consume_request.return_value=enc
    s.repo.get.return_value={**stored(s),'external_id':'999'}
    with pytest.raises(IntegrationError,match='Disconnect'):s.complete(USER,'github',state,'code')
    s.repo.save.assert_not_called()


def test_status_does_not_expose_credentials(service):
    s,p=service;row=stored(s);s.repo.get.return_value=row
    listing=s.list(A)
    assert listing[0]['status']=='connected' and listing[0]['account_name']=='alice'
    assert row['ciphertext'] not in json.dumps(listing) and 'access_token' not in json.dumps(listing)


def test_refresh_rotates_encrypted_token(service):
    s,p=service;row=stored(s,expired=True);s.repo.get.return_value=row
    refreshed=Credential('ghu_new_synthetic_token','ghr_new_synthetic_token',tokens().expires_at,tokens().refresh_expires_at)
    p.refresh.return_value=refreshed
    _,value=s.token(A,'github')
    assert value==refreshed.access_token
    p.refresh.assert_called_once_with(tokens().refresh_token)
    conn_id,cipher,credential=s.repo.update_credentials.call_args.args
    assert conn_id==CID and refreshed.refresh_token not in cipher
    assert s._cipher().decrypt(s._context(row),cipher)['refresh_token']==refreshed.refresh_token


def test_expired_or_revoked_token_requires_reconnect(service):
    s,p=service;row=stored(s,expired=True);s.repo.get.return_value=row
    p.refresh.side_effect=ProviderFailure('revoked',unauthorized=True)
    with pytest.raises(IntegrationError,match='Reconnect'):s.token(A,'github')
    s.repo.reconnect_required.assert_called_once_with(A,'github')
    s.repo.update_credentials.assert_not_called()


def test_user_can_only_select_returned_provider_resources(service):
    s,p=service;s.repo.get.return_value=stored(s)
    p.list_resources.return_value={'items':[{'external_id':'9','name':'acme/atlas'}],'has_more':False}
    with pytest.raises(IntegrationError):s.add_resource(A,'github','10',1,'unknown')
    s.repo.add_resource.assert_not_called()
    s.add_resource(A,'github','10',1,'9')
    s.repo.add_resource.assert_called_once_with(CID,'repository',{'external_id':'9','name':'acme/atlas','container_id':'10'})


def test_live_access_requires_user_connection_selection_and_current_provider_permission(service):
    s,p=service;row=stored(s)
    s.repo.get.side_effect=lambda uid,key:row if uid==A and key=='github' else None
    s.repo.resource.return_value=None
    with pytest.raises(IntegrationError):s.resource_access(B,'github','acme/atlas')
    with pytest.raises(IntegrationError):s.resource_access(A,'github','acme/atlas')
    resource={'external_id':'9','name':'acme/atlas','container_id':'10'}
    s.repo.resource.return_value=resource;p.verify_resource.return_value=False
    with pytest.raises(IntegrationError):s.resource_access(A,'github','acme/atlas')
    p.verify_resource.return_value=True
    assert s.resource_access(A,'github','acme/atlas')==tokens().access_token
    p.verify_resource.assert_called_with(tokens().access_token,resource)


def test_disconnect_removes_local_access_even_if_remote_revocation_fails(service):
    s,p=service;s.repo.get.return_value=stored(s);p.revoke.return_value=False
    assert s.disconnect(A,'github')=={'provider_revoked':False}
    s.repo.remove.assert_called_once_with(A,'github')


def test_denied_resource_never_reaches_mcp():
    base,_=fixture();svc=MagicMock();svc.resource_access.side_effect=IntegrationError('Denied',403)
    tools=ToolSet(base.system,base.project,'Investigate https://github.com/acme/atlas',user_id=A,integrations=svc)
    with patch('backend.source.service.agents.tools.read_activity') as mcp:
        assert 'error' in tools.execute('get_github_issues',{'state':'open'})
        mcp.assert_not_called()


def test_github_callback_and_pkce_request(monkeypatch):
    monkeypatch.setattr(config,'APP_URL','http://localhost:5173');monkeypatch.setattr(config,'GITHUB_CLIENT_ID','test-client');monkeypatch.setattr(config,'GITHUB_CLIENT_SECRET','test-secret');monkeypatch.setattr(config,'GITHUB_APP_SLUG','hush-test')
    p=GitHubProvider();assert p.configured
    url=urlsplit(p.authorize_url('state','challenge'));query=parse_qs(url.query)
    assert url.netloc=='github.com' and query['code_challenge_method']==['S256'] and query['redirect_uri']==['http://localhost:5173/p/integrations/github/callback']
    credential=tokens();payload={'access_token':credential.access_token,'refresh_token':credential.refresh_token,'expires_in':28800,'refresh_token_expires_in':15552000}
    with patch('backend.source.service.integrations.providers.github.httpx.Client') as client:
        request=client.return_value.__enter__.return_value
        request.post.return_value=MagicMock(status_code=200,json=lambda:payload)
        assert p.exchange('code','verifier').access_token==credential.access_token
        assert request.post.call_args.kwargs['data']['code_verifier']=='verifier'
        assert request.post.call_args.kwargs['data']['client_secret']=='test-secret'
        request.post.return_value=MagicMock(status_code=200,json=lambda:{'access_token':'ghp_pat'})
        with pytest.raises(ProviderFailure):p.exchange('code','verifier')


def test_github_resource_check_uses_immutable_ids():
    p=GitHubProvider()
    resource={'external_id':'9','name':'acme/atlas','container_id':'10'}
    with patch.object(p,'list_resources',return_value={'items':[{'external_id':'99','name':'acme/atlas'}],'has_more':False}):
        assert not p.verify_resource('synthetic',resource)
    with patch.object(p,'list_resources',return_value={'items':[{'external_id':'9','name':'Acme/Atlas'}],'has_more':False}):
        assert p.verify_resource('synthetic',resource)
    assert not p.valid_resource('../anything') and not p.valid_resource('acme/..')


def test_https_origin_required_for_nonlocal_deployment(monkeypatch):
    monkeypatch.setattr(config,'APP_URL','http://hush.example.test')
    with pytest.raises(RuntimeError):app_origin()
    monkeypatch.setattr(config,'APP_URL','https://hush.example.test');assert cookie_name()=='__Host-hush_session'


def test_routes_require_identity_and_same_origin(monkeypatch):
    monkeypatch.setattr(config,'APP_URL','http://localhost:5173')
    accounts=MagicMock();accounts.session.return_value=None;accounts.lock.return_value=nullcontext()
    integrations=MagicMock();integrations.list.return_value=[]
    with patch('backend.source.service.workflows.checkpoints.check_ready'),patch('backend.main.make_engine',return_value=MagicMock()),patch('backend.main.AccountRepository',return_value=accounts),patch('backend.main.IntegrationService',return_value=integrations),patch('backend.source.api.routes.Workspace') as workspace, TestClient(create_app()) as client:
        assert client.get('/p/projects').status_code==401
        assert client.get('/p/integrations').status_code==401
        workspace.assert_not_called();integrations.list.assert_not_called()
        accounts.session.return_value=USER
        assert client.post('/p/integrations/github/connect',headers={'Origin':'https://evil.example.test'}).status_code==403
        assert client.post('/p/projects',json={'name':'Test'}).status_code==403
        assert client.get('/p/integrations').status_code==200
        integrations.list.assert_called_once_with(A)
        workspace.return_value.list_projects.return_value=[]
        assert client.get('/p/projects').status_code==200
        assert workspace.call_args.kwargs['user_id']==A
        assert client.get('/p/projects').headers['Cache-Control']=='no-store'


def test_login_secure_cookie_and_logout(monkeypatch):
    monkeypatch.setattr(config,'APP_URL','https://hush.example.test')
    monkeypatch.setattr(config,'SMTP_HOST','smtp.example.test');monkeypatch.setattr(config,'MAIL_FROM','HUSH <no-reply@example.test>')
    monkeypatch.setattr(config,'SMTP_SECURITY','starttls');monkeypatch.setattr(config,'PASSWORD_BREACH_CHECK',True);monkeypatch.setattr(config,'CREDENTIAL_KEYS',Fernet.generate_key().decode())
    accounts=MagicMock();accounts.rate_limit.return_value=True;accounts.by_email.return_value={'id':A,'email':USER['email'],'password_hash':'hash','disabled_at':None};accounts.start.return_value='secret-browser-session';accounts.lock.return_value=nullcontext()
    with patch('backend.source.service.workflows.checkpoints.check_ready'),patch('backend.main.make_engine',return_value=MagicMock()),patch('backend.main.AccountRepository',return_value=accounts),patch('backend.main.IntegrationService',return_value=MagicMock()),patch('backend.source.api.accounts.verify_password',return_value=True),TestClient(create_app(),base_url='https://hush.example.test') as client:
        r=client.post('/p/account/login',json={'email':USER['email'],'password':'test'},headers={'Origin':'https://hush.example.test'})
        assert r.status_code==200 and 'secret-browser-session' not in r.text
        cookie=r.headers['set-cookie'];assert '__Host-hush_session=' in cookie and 'HttpOnly' in cookie and 'Secure' in cookie and 'SameSite=lax' in cookie
        assert client.post('/p/account/logout',headers={'Origin':'https://hush.example.test'}).status_code==200
        accounts.end.assert_called_with('secret-browser-session')
