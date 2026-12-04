"""Offline tests of account policy, service contracts, OAuth correlation and HTTP boundary."""
import base64
import hashlib
import secrets
import time
from contextlib import nullcontext
from datetime import datetime,timezone,timedelta
from urllib.parse import urlsplit,parse_qs
from unittest.mock import MagicMock,patch
import pytest
import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.source.service.accounts import passwords,google,notifications
from backend.source.service.accounts.lifecycle import AccountService,AccountError,email_address,display_name
from backend.source.service.accounts.security import password_hash,verify_password,legacy_password_hash
from backend.source.dal.repositories.account_repository import digest,AccountRepository
from backend.source.service.notifications import service as delivery
from backend.source.service.notifications.email import DeliveryError,validate_settings
from backend.source.utils import config
from backend.source.utils.encryption import CredentialStore

A='11111111-1111-4111-8111-111111111111'
B='22222222-2222-4222-8222-222222222222'
PASS='a long unique passphrase for tests'
EMAIL='alice@example.com'
TOKEN='a'*43
USER={'user_id':A,'email':EMAIL,'name':'Alice','session_id':'1'*64,'public_id':B,'authenticated_at':datetime.now(timezone.utc)}

@pytest.fixture
def settings(monkeypatch):
    for k,v in {'APP_URL':'http://localhost:5173','SMTP_HOST':'localhost','SMTP_PORT':1025,'SMTP_SECURITY':'local','SMTP_USERNAME':'','SMTP_PASSWORD':'','MAIL_FROM':'HUSH <no-reply@example.com>','CREDENTIAL_KEYS':Fernet.generate_key().decode(),'GOOGLE_CLIENT_ID':'synthetic-client','GOOGLE_CLIENT_SECRET':'synthetic-secret','PASSWORD_BREACH_CHECK':False}.items():monkeypatch.setattr(config,k,v)

@pytest.fixture
def repo():
    r=MagicMock();r.db.schema='hush_test';r.lock.return_value=nullcontext();r.by_email.return_value=None;r.identity.return_value=None;r.identities.return_value=[];r.create_verified.return_value=A;r.fresh.return_value=True;r.issue_token.return_value=TOKEN
    r.user.return_value={'id':A,'email':EMAIL,'name':'Alice','password_hash':password_hash(PASS),'disabled_at':None,'email_verified_at':datetime.now(timezone.utc)}
    return r


def test_password_policy_and_legacy_upgrade(settings):
    assert password_hash(PASS).startswith('$argon2id$')
    assert verify_password(PASS,password_hash(PASS))
    assert verify_password(PASS,legacy_password_hash(PASS))
    assert not verify_password('wrong',password_hash(PASS))
    assert passwords.validate('short')=='short'
    assert passwords.validate('123456789012345')=='123456789012345'
    with pytest.raises(passwords.PasswordPolicyError):passwords.validate('')
    with pytest.raises(passwords.PasswordPolicyError):passwords.validate('x'*129)
    assert passwords.validate(PASS)==PASS


def test_breach_screen_sends_prefix_only(settings,monkeypatch):
    monkeypatch.setattr(config,'APP_URL','https://hush.example.com')
    monkeypatch.setattr(config,'PASSWORD_BREACH_CHECK',True)
    h=hashlib.sha1(PASS.encode()).hexdigest().upper()
    response=httpx.Response(200,text=h[5:]+':20\r\n',request=httpx.Request('GET','https://api.pwnedpasswords.com/range/'+h[:5]))
    with patch.object(httpx,'get',return_value=response) as get,pytest.raises(passwords.PasswordPolicyError):passwords.validate(PASS)
    assert get.call_args.args[0].endswith('/'+h[:5])
    assert PASS not in str(get.call_args) and h not in str(get.call_args)
    assert get.call_args.kwargs['headers']['Add-Padding']=='true'


def test_breach_service_failure_fails_closed(settings,monkeypatch):
    monkeypatch.setattr(config,'APP_URL','https://hush.example.com')
    monkeypatch.setattr(config,'PASSWORD_BREACH_CHECK',True)
    with patch.object(httpx,'get',side_effect=httpx.ConnectError('network')),pytest.raises(passwords.PasswordCheckUnavailable):passwords.validate(PASS)


def test_email_canonicalization():
    assert email_address(' Alice@Example.com ') == EMAIL
    assert email_address('a@b\u00fccher.de')=='a@xn--bcher-kva.de'
    with pytest.raises(AccountError):email_address('wrong-address')
    with pytest.raises(AccountError):display_name(' ')


def test_registration_is_pending_and_never_adopts_projects(settings,repo):
    with patch.object(notifications,'send_link') as mail:AccountService(repo).register('Alice',EMAIL,PASS)
    repo.create_verified.assert_not_called();repo.lock_email.assert_called_once_with(EMAIL)
    args=repo.issue_token.call_args
    assert args.args==('registration',EMAIL) and verify_password(PASS,args.kwargs['payload']['password_hash'])
    assert PASS not in str(args);mail.assert_called_once_with(repo.db,EMAIL,'registration',TOKEN)


def test_duplicate_registration_never_overwrites_existing(settings,repo):
    repo.by_email.return_value=repo.user.return_value
    with patch.object(notifications,'send_link') as mail:AccountService(repo).register('Other',EMAIL,PASS)
    repo.issue_token.assert_not_called();repo.create_verified.assert_not_called();mail.assert_not_called()


def test_verification_requires_original_password_and_consumes_token(settings,repo):
    row={'email':EMAIL,'user_id':None,'purpose':'registration','payload':{'name':'Alice','password_hash':password_hash(PASS)}}
    repo.read_token.return_value=row
    with pytest.raises(AccountError):AccountService(repo).verify_email(TOKEN,'bad')
    repo.consume_token.assert_not_called();repo.create_verified.assert_not_called()
    assert AccountService(repo).verify_email(TOKEN,PASS)
    repo.create_verified.assert_called_once_with(EMAIL,'Alice',row['payload']['password_hash']);repo.consume_token.assert_called_once_with(TOKEN)
    repo.read_token.return_value=None
    with pytest.raises(AccountError):AccountService(repo).verify_email(TOKEN,PASS)


def test_verify_never_links_matching_email(settings,repo):
    repo.by_email.return_value=repo.user.return_value
    repo.read_token.return_value={'email':EMAIL,'user_id':None,'purpose':'registration','payload':{'name':'Alice','password_hash':password_hash(PASS)}}
    with pytest.raises(AccountError):AccountService(repo).verify_email(TOKEN,PASS)
    repo.create_verified.assert_not_called()


def test_unknown_email_recovery_does_not_issue_token(settings,repo):
    with patch.object(notifications,'send_link') as mail:AccountService(repo).recovery(EMAIL)
    repo.issue_token.assert_not_called();mail.assert_not_called()


def test_password_reset_revokes_every_session(settings,repo):
    repo.read_token.return_value={'user_id':A,'email':EMAIL,'purpose':'recovery'}
    with patch.object(notifications,'notify'):AccountService(repo).reset(TOKEN,PASS)
    repo.revoke_all.assert_called_once_with(A);repo.invalidate_tokens.assert_called_once_with(A,EMAIL)


def test_email_reauth_is_bound_to_browser_session(settings,repo):
    repo.read_token.return_value={'user_id':A,'email':EMAIL,'payload':{'session_id':'different'}}
    with pytest.raises(AccountError):AccountService(repo).confirm_reauthentication(USER,TOKEN)
    repo.consume_token.assert_not_called()
    repo.read_token.return_value['payload']['session_id']=USER['session_id']
    AccountService(repo).confirm_reauthentication(USER,TOKEN);repo.consume_token.assert_called_once_with(TOKEN)


def test_sensitive_actions_require_recent_proof(settings,repo):
    repo.fresh.return_value=False
    for method,args in [(AccountService(repo).change_password,(USER,PASS)),(AccountService(repo).request_email_change,(USER,'new@example.com')),(AccountService(repo).unlink,(USER,'google')),(AccountService(repo).delete,(USER,EMAIL,MagicMock()))]:
        with pytest.raises(AccountError) as error:method(*args)
        assert error.value.status==403


def test_cannot_remove_final_signin_method(settings,repo):
    repo.user.return_value['password_hash']=None;repo.identities.return_value=[{'provider':'google'}]
    with pytest.raises(AccountError):AccountService(repo).unlink(USER,'google')
    repo.revoke_all.assert_not_called()


def test_google_request_pkce_and_encrypted_verifier(settings,repo):
    url=google.begin(repo,'b'*43,'login')
    q=parse_qs(urlsplit(url).query);state,browser,purpose,session,nonce,encrypted=repo.save_identity_request.call_args.args
    verifier=CredentialStore().decrypt('identity:'+digest(state),encrypted)['verifier']
    assert q['code_challenge'][0]==base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    assert q['state']==[state] and q['nonce']==[nonce] and verifier not in encrypted and browser=='b'*43
    assert q['scope']==['openid email profile'] and session is None


def test_google_matching_email_never_automatically_links(settings,repo):
    repo.by_email.return_value=repo.user.return_value
    with pytest.raises(AccountError) as error:google.resolve(repo,{'email':EMAIL,'sub':'123','hd':'example.com'},{'purpose':'login'})
    assert error.value.status==409;repo.link.assert_not_called();repo.create_verified.assert_not_called()


def test_google_authoritative_account_creates_identity(settings,repo):
    assert google.resolve(repo,{'email':'alice@gmail.com','sub':'123','name':'Alice'},{'purpose':'login'})==A
    repo.create_verified.assert_called_once_with('alice@gmail.com','Alice');repo.link.assert_called_once_with(A,'google','123')


def test_google_external_email_requires_separate_verification(settings,repo):
    with pytest.raises(AccountError):google.resolve(repo,{'email':EMAIL,'sub':'123'},{'purpose':'login'})
    repo.create_verified.assert_not_called()


def test_google_link_cannot_take_existing_identity(settings,repo):
    repo.identity.return_value=B
    with pytest.raises(AccountError):google.resolve(repo,{'email':EMAIL,'sub':'123'},{'purpose':'link'},USER)
    repo.link.assert_not_called()


def test_google_reauthentication_checks_actual_provider_auth_time(settings,repo):
    repo.identity.return_value=A
    with pytest.raises(AccountError):google.resolve(repo,{'email':EMAIL,'sub':'123','auth_time':time.time()-7200},{'purpose':'reauth'},USER)
    assert google.resolve(repo,{'email':EMAIL,'sub':'123','auth_time':time.time()-2},{'purpose':'reauth'},USER)==A


def test_notification_contains_only_encrypted_payload(settings,repo):
    notifications.send_link(repo.db,EMAIL,'registration',TOKEN)
    sql,params=repo.db.execute.call_args.args
    key,uid,token_hash,cipher=params
    assert uid is None and token_hash==digest(TOKEN) and TOKEN not in cipher and EMAIL not in cipher
    decoded=CredentialStore().decrypt('notification:'+key,cipher)
    assert decoded['link'].endswith('#auth=verify&token='+TOKEN) and decoded['email']==EMAIL


def test_notification_retry_never_logs_token(settings,repo,capsys):
    row={'id':A,'lease_id':B,'attempts':1,'ciphertext':CredentialStore().encrypt('notification:'+A,{'email':EMAIL,'subject':'Verify','text':'hello','link':'https://example.com/#'+TOKEN,'action':'Verify'})}
    repo.claim.return_value=row
    with patch.object(delivery,'send',side_effect=DeliveryError('failed')):assert delivery.deliver_one(repo)
    repo.finish.assert_called_once_with(row,False)
    assert TOKEN not in capsys.readouterr().out


def test_production_rejects_insecure_mail_transport(settings,monkeypatch):
    monkeypatch.setattr(config,'APP_URL','https://hush.example.com')
    with pytest.raises(DeliveryError):validate_settings()


def test_missing_encryption_disables_email_and_google(settings,monkeypatch):
    monkeypatch.setattr(config,'CREDENTIAL_KEYS','')
    with pytest.raises(DeliveryError):validate_settings()
    assert not google.configured()


@pytest.fixture
def client(settings,repo):
    repo.session.return_value=None;repo.rate_limit.return_value=True
    with patch('backend.source.service.workflows.checkpoints.check_ready'),patch('backend.main.make_engine',return_value=MagicMock()),patch('backend.main.AccountRepository',return_value=repo),patch('backend.main.IntegrationService',return_value=MagicMock()),patch('backend.source.service.notifications.service.worker',return_value=None),TestClient(create_app()) as client:
        yield client


ORIGIN={'Origin':'http://localhost:5173'}


def test_private_account_routes_require_authentication(client):
    assert client.get('/p/account/profile').status_code==401
    assert client.get('/p/account/sessions').status_code==401
    assert client.post('/p/account/delete',json={'confirmation':EMAIL},headers=ORIGIN).status_code==401
    assert client.post('/p/account/register',json={'name':'Alice','email':EMAIL,'password':PASS}).status_code==403


def test_public_registration_rejects_identity_mass_assignment(client):
    r=client.post('/p/account/register',headers=ORIGIN,json={'name':'Alice','email':EMAIL,'password':PASS,'user_id':B})
    assert r.status_code==400 and PASS not in r.text


def test_registration_accepted_without_session_cookie(client,repo):
    r=client.post('/p/account/register',headers=ORIGIN,json={'name':'Alice','email':EMAIL,'password':PASS})
    assert r.status_code==202 and r.json()=={'ok':True} and 'set-cookie' not in r.headers
    repo.create_verified.assert_not_called()


def test_stale_tab_cannot_act_as_different_account(client,repo):
    repo.session.return_value=USER
    r=client.post('/p/account/profile',headers={**ORIGIN,'X-Account-Id':B},json={'name':'Different'})
    assert r.status_code==401


def test_public_recovery_respects_distributed_rate_limit(client,repo):
    repo.rate_limit.return_value=False
    assert client.post('/p/account/recovery',headers=ORIGIN,json={'email':EMAIL}).status_code==429
    repo.issue_token.assert_not_called()


def test_google_callback_rejects_missing_state(client,repo):
    repo.consume_identity_request.return_value=None
    r=client.get('/p/account/google/callback?state=bad&code=secret',follow_redirects=False)
    assert r.status_code==303 and 'auth_result=failed' in r.headers['location'] and 'secret' not in r.headers['location']


def test_sql_bind_count_for_session_and_rate_limit(settings):
    from backend.source.dal.db_session import bind_sql,Result,Row
    repo=AccountRepository(MagicMock());db=MagicMock()
    repo._local.db=db
    def execute(sql,params=()):
        bind_sql(sql,params)
        return Result([Row(['attempts'],[1])])
    db.execute.side_effect=execute
    assert repo.rate_limit([('login',10)])
    assert len(repo.start(A))==43


def test_local_password_skips_breach_check_even_if_enabled(settings,monkeypatch):
    monkeypatch.setattr(config,'PASSWORD_BREACH_CHECK',True)
    with patch.object(httpx,'get') as get:
        assert passwords.minimum_length()==1
        for value in ('a','1234','password','A','!'):
            assert passwords.validate(value)==value
            assert verify_password(value,password_hash(value))
        get.assert_not_called()


def test_production_password_policy_still_enforced(settings,monkeypatch):
    monkeypatch.setattr(config,'APP_URL','https://hush.example.com')
    monkeypatch.setattr(config,'PASSWORD_BREACH_CHECK',True)
    assert passwords.minimum_length()==15
    with patch.object(httpx,'get') as get:
        for value in ('1234','123456789012345'):
            with pytest.raises(passwords.PasswordPolicyError):passwords.validate(value)
        get.assert_not_called()
    monkeypatch.setattr(config,'PASSWORD_BREACH_CHECK',False)
    with pytest.raises(passwords.PasswordCheckUnavailable):passwords.validate(PASS)


def test_local_registration_with_simple_password(client,repo):
    r=client.get('/p/account/options')
    assert r.json()['password_minimum']==1
    r=client.post('/p/account/register',headers=ORIGIN,json={'name':'Alice','email':EMAIL,'password':'1234'})
    assert r.status_code==202
    assert verify_password('1234',repo.issue_token.call_args.kwargs['payload']['password_hash'])
    repo.create_verified.assert_not_called()


def test_origin_error_explains_correct_address(client,repo):
    r=client.post('/p/account/register',headers={'Origin':'http://127.0.0.1:5173'},json={'name':'Alice','email':EMAIL,'password':'1234'})
    assert r.status_code==403 and 'http://localhost:5173' in r.json()['error']
    repo.issue_token.assert_not_called()
