"""Session-bound OAuth progress API and popup callback contracts."""
from contextlib import nullcontext
from hashlib import sha256
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
import pytest
from backend.main import create_app
from backend.source.service.integrations.service import IntegrationError
from backend.source.utils import config
from test_integrations import service, USER


def test_attempt_id_is_hash_not_oauth_state(service):
    svc, provider = service
    provider.authorize_url.return_value='https://github.com/login/oauth/authorize'
    response=svc.begin(USER,'github')
    state=svc.repo.save_request.call_args.args[2]
    assert response['attempt_id']==sha256(state.encode()).hexdigest()
    assert state!=response['attempt_id']
    assert response['authorization_url'].startswith('https://github.com/')


def test_callback_success_and_failure_mark_server_status(service):
    svc, provider=service
    svc.begin(USER,'github');_,_,state,encrypted=svc.repo.save_request.call_args.args
    svc.repo.consume_request.return_value=encrypted
    svc.complete(USER,'github',state,'synthetic-code')
    svc.repo.finish_request.assert_called_once_with(USER['session_id'],'github',state,True)
    svc.repo.finish_request.reset_mock()
    with pytest.raises(IntegrationError):svc.complete(USER,'github',state,'','access_denied')
    svc.repo.finish_request.assert_called_once_with(USER['session_id'],'github',state,False)


def test_status_and_cancel_use_current_session(service):
    svc,_=service;attempt='a'*64
    svc.repo.request_status.return_value='processing'
    svc.repo.cancel_request.return_value='cancelled'
    assert svc.authorization_status(USER,'github',attempt)=='processing'
    svc.repo.request_status.assert_called_once_with(USER['session_id'],'github',attempt)
    assert svc.cancel_authorization(USER,'github',attempt)=='cancelled'
    svc.repo.cancel_request.assert_called_once_with(USER['session_id'],'github',attempt)
    with pytest.raises(IntegrationError):svc.authorization_status(USER,'github','invalid')


def test_popup_callback_redirect_removes_oauth_code_and_result_is_non_authoritative(monkeypatch):
    monkeypatch.setattr(config,'APP_URL','http://127.0.0.1:5173')
    app=create_app(workspace=MagicMock());accounts=MagicMock();accounts.session.return_value=USER;accounts.lock.return_value=nullcontext()
    svc=MagicMock();app.state.accounts=accounts;app.state.integrations=svc
    with TestClient(app) as client:
        result=client.get('/p/integrations/github/callback?state=synthetic&code=private-code',follow_redirects=False)
        assert result.status_code==303 and result.headers['location']=='http://127.0.0.1:5173/p/integrations/result?status=connected'
        assert 'private-code' not in result.headers['location']
        html=client.get('/p/integrations/result?status=connected')
        assert html.status_code==200 and 'window.close()' in html.text and "'nonce-" in html.headers['content-security-policy']
        assert html.headers['cache-control']=='no-store'
        # A forged display URL cannot change or even look up connection state.
        svc.complete.assert_called_once()
        svc.authorization_status.assert_not_called()


def test_status_requires_session_and_cancel_requires_origin(monkeypatch):
    monkeypatch.setattr(config,'APP_URL','http://127.0.0.1:5173')
    app=create_app(workspace=MagicMock());accounts=MagicMock();accounts.session.return_value=None;accounts.lock.return_value=nullcontext()
    svc=MagicMock();svc.authorization_status.return_value='pending';app.state.accounts=accounts;app.state.integrations=svc
    path='/p/integrations/gmail/authorization/'+'a'*64
    with TestClient(app) as client:
        assert client.get(path).status_code==401
        accounts.session.return_value=USER
        assert client.get(path).json()=={'status':'pending'}
        assert client.post(path+'/cancel',headers={'Origin':'https://invalid.example'}).status_code==403
        svc.cancel_authorization.assert_not_called()
        svc.cancel_authorization.return_value='cancelled'
        assert client.post(path+'/cancel',headers={'Origin':config.APP_URL}).json()=={'status':'cancelled'}
        svc.cancel_authorization.assert_called_once_with(USER,'gmail','a'*64)
