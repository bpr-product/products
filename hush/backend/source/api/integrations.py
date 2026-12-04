"""Account-scoped integration API. No credentials are ever serialized to the browser."""
from contextlib import contextmanager
from urllib.parse import urlencode
import secrets
import logging
from fastapi import APIRouter,HTTPException,Request,Query
from fastapi.responses import RedirectResponse, HTMLResponse
from pydantic import BaseModel,Field,ConfigDict
from backend.source.api.accounts import require_user
from backend.source.dal.repositories.account_repository import AccountBusy
from backend.source.service.integrations.service import IntegrationError
from backend.source.service.integrations.credentials import CredentialError
from backend.source.service.integrations.contracts import ProviderFailure
from backend.source.service.accounts.security import app_origin

router=APIRouter(prefix='/p/integrations',tags=['Integrations'])


@contextmanager
def operation(request):
    user=require_user(request)
    try:
        with request.app.state.accounts.lock(user['user_id']):
            user = require_user(request)
            yield user,request.app.state.integrations
    except AccountBusy as exc:
        raise HTTPException(409,str(exc)) from None
    except IntegrationError as exc:
        raise HTTPException(exc.status,str(exc)) from None
    except (CredentialError,ProviderFailure) as exc:
        raise HTTPException(503,str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400,'The integration request could not be completed.') from None


@router.get('')
def integrations(request:Request):
    with operation(request) as (user,service):
        return {'integrations':service.list(user['user_id'])}


class ConnectRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    capability: str | None = Field(default=None,max_length=32)


@router.post('/{integration_id}/connect')
def connect(request:Request,integration_id:str,body:ConnectRequest | None = None):
    with operation(request) as (user,service):
        if not request.app.state.accounts.rate_limit([('integration:connect:'+str(user['user_id']), 12)]):
            raise HTTPException(429, 'Too many connection attempts. Try again shortly.')
        return service.begin(user,integration_id,body.capability) if body and body.capability else service.begin(user,integration_id)


@router.get('/{integration_id}/authorization/{attempt_id}')
def authorization_status(request: Request, integration_id: str, attempt_id: str):
    # A read-only poll does not refresh idle sessions or wait for the account lock.
    user = require_user(request, touch=False)
    try:
        status = request.app.state.integrations.authorization_status(user, integration_id, attempt_id)
    except IntegrationError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {'status': status}


@router.post('/{integration_id}/authorization/{attempt_id}/cancel')
def cancel_authorization(request: Request, integration_id: str, attempt_id: str):
    # Cancel cannot race a callback or undo an already completed connection.
    with operation(request) as (user, service):
        return {'status': service.cancel_authorization(user, integration_id, attempt_id)}


@router.get('/{integration_id}/callback',include_in_schema=False)
def callback(request:Request,integration_id:str,state:str='',code:str='',error:str=''):
    # Never return provider error descriptions, callback code or state in redirect URLs.
    try:
        with operation(request) as (user,service):
            service.complete(user,integration_id,state,code,error)
        result='connected'
    except HTTPException:
        result='failed'
        # If authorization could not start (e.g. the per-account lock was busy),
        # fail only this still-pending, session-bound request. Never alter a
        # completed or processing request, even on a replay.
        if len(state) == 43:
            try:
                current = require_user(request, touch=False)
                request.app.state.integrations.repo.fail_pending_request(current['session_id'], integration_id, state)
            except Exception:
                pass
    except Exception as exc:
        logging.getLogger('hush').warning('Integration callback failed: %s', type(exc).__name__)
        result='failed'
    # Strip authorization codes and state from the location before rendering.
    return RedirectResponse(app_origin()+'/p/integrations/result?'+urlencode({'status':result}),status_code=303,headers={'Referrer-Policy':'no-referrer','Cache-Control':'no-store'})


@router.get('/result', include_in_schema=False, response_class=HTMLResponse)
def authorization_result(status: str = ''):
    # This page is only presentation. The parent trusts the authenticated status
    # endpoint, never this query parameter or a browser message.
    success = status == 'connected'
    title = 'Connected' if success else 'Connection not completed'
    text = 'Return to HUSH to continue.' if success else 'You can try again from HUSH.'
    nonce = secrets.token_urlsafe(24)
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} | HUSH</title>
    <style nonce="{nonce}">html{{color-scheme:light dark}}body{{font:16px system-ui;margin:0;display:grid;place-items:center;min-height:100vh}}main{{max-width:24rem;padding:2rem;text-align:center}}small{{letter-spacing:.2em}}h1{{font:normal 30px Georgia}}p{{opacity:.8}}</style></head>
    <body><main><small>HUSH</small><h1>{title}</h1><p>{text}</p><p>This window will close automatically. If it stays open, close it manually.</p></main>
    <script nonce="{nonce}">setTimeout(function(){{window.close()}},900)</script></body></html>"""
    return HTMLResponse(html, headers={'Content-Security-Policy':f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; frame-ancestors 'none'; base-uri 'none'", 'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


@router.post('/{integration_id}/disconnect')
def disconnect(request:Request,integration_id:str):
    with operation(request) as (user,service):
        return service.disconnect(user['user_id'],integration_id)


@router.get('/{integration_id}/containers')
def containers(request:Request,integration_id:str,page:int=Query(1,ge=1,le=1000)):
    with operation(request) as (user,service):
        return service.containers(user['user_id'],integration_id,page)


@router.get('/{integration_id}/resources/available')
def available(request:Request,integration_id:str,container_id:str=Query(max_length=100),page:int=Query(1,ge=1,le=1000)):
    with operation(request) as (user,service):
        return service.available_resources(user['user_id'],integration_id,container_id,page)


class ResourceSelection(BaseModel):
    model_config=ConfigDict(extra='forbid')
    container_id:str=Field(min_length=1,max_length=100)
    external_id:str=Field(min_length=1,max_length=100)
    page:int=Field(ge=1,le=1000)


@router.post('/{integration_id}/resources')
def add(request:Request,integration_id:str,body:ResourceSelection):
    with operation(request) as (user,service):
        service.add_resource(user['user_id'],integration_id,body.container_id,body.page,body.external_id)
        return {'ok':True}


@router.post('/{integration_id}/resources/{external_id}/remove')
def remove(request:Request,integration_id:str,external_id:str):
    with operation(request) as (user,service):
        service.remove_resource(user['user_id'],integration_id,external_id)
        return {'ok':True}
