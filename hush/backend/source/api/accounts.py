"""Account HTTP boundary: origin checks, rate limits, sessions and lifecycle."""
from contextlib import contextmanager
from uuid import UUID
import secrets
from fastapi import APIRouter, Request, HTTPException, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from backend.source.schemas.account import Email,Login,Registration,Password,Token,TokenPassword,Profile,GoogleStart,Confirmation
from backend.source.service.accounts.security import app_origin,cookie_name,verify_password,password_hash
from backend.source.service.accounts.passwords import DUMMY_HASH,PasswordPolicyError,PasswordCheckUnavailable,minimum_length
from backend.source.service.accounts.lifecycle import AccountService,AccountError,email_address,display_name
from backend.source.service.accounts import notifications,google
from backend.source.dal.repositories.account_repository import AccountBusy
from backend.source.utils import config

router = APIRouter(prefix='/p/account', tags=['Account'])


def same_origin(request):
    if request.method not in ('GET','HEAD','OPTIONS') and request.headers.get('origin') != app_origin():
        raise HTTPException(403,f'Open HUSH at {app_origin()} to continue. The browser address must match the configured application URL.')


def require_user(request, *, touch=True):
    same_origin(request)
    user = request.app.state.accounts.session(request.cookies.get(cookie_name()),touch=touch)
    expected=request.headers.get('x-account-id')
    if not user or (expected and expected!=str(user['user_id'])):
        raise HTTPException(401,'Sign in to HUSH.')
    return user


def repo(request):return request.app.state.accounts

def service(request):return AccountService(repo(request))

def rate(request,action,subject='',limit=6,ip_limit=50):
    same_origin(request)
    host=request.client.host if request.client else 'unknown'
    # Deployment must configure trusted proxy addresses; never trust arbitrary forwarded headers.
    keys=[(action+':ip:'+host,ip_limit)]
    if subject:keys.append((action+':subject:'+subject,limit))
    if not repo(request).rate_limit(keys):raise HTTPException(429,'Too many requests. Try again shortly.')


def device(request):return request.headers.get('user-agent','Browser')[:200]

def set_session(response,token):
    response.set_cookie(cookie_name(),token,httponly=True,secure=app_origin().startswith('https://'),samesite='lax',path='/',max_age=config.SESSION_HOURS*3600)

def clear_session(response):
    response.delete_cookie(cookie_name(),path='/',secure=app_origin().startswith('https://'),httponly=True,samesite='lax')

def sign_in(request,response,uid):
    accounts=repo(request)
    with accounts.db:
        accounts.end(request.cookies.get(cookie_name()));token=accounts.start(uid,device(request));accounts.event(uid,'login')
    set_session(response,token)


def account_call(fn,*args):
    try:return fn(*args)
    except AccountError as exc:raise HTTPException(exc.status,str(exc)) from None
    except PasswordPolicyError as exc:raise HTTPException(400,str(exc)) from None
    except (PasswordCheckUnavailable,notifications.DeliveryError) as exc:raise HTTPException(503,str(exc)) from None
    except AccountBusy as exc:raise HTTPException(409,str(exc)) from None
    except IntegrityError:raise HTTPException(409,'This account operation conflicts with an existing request.') from None


@contextmanager
def operation(request):
    user=require_user(request)
    try:
        with repo(request).lock(user['user_id']):
            # Recheck session after acquiring the same lock used by workspace operations.
            user=require_user(request)
            yield user
    except AccountBusy as exc:raise HTTPException(409,str(exc)) from None


@router.get('/options')
def options():
    try:notifications.validate_settings();email_available=True
    except notifications.DeliveryError:email_available=False
    return {'google':google.configured(),'email':email_available,'password_minimum':minimum_length()}


@router.get('/session')
def session(request:Request,touch:bool=True):
    user=require_user(request,touch=touch)
    return {'email':user['email'],'name':user.get('name',''),'user_id':str(user['user_id'])}


@router.post('/register',status_code=202)
def register(request:Request,body:Registration):
    rate(request,'register',body.email.strip().lower(),4,25)
    account_call(service(request).register,body.name,body.email,body.password)
    return {'ok':True}


@router.post('/verify')
def verify(request:Request,body:TokenPassword):
    rate(request,'verify',body.token,8,40)
    account_call(service(request).verify_email,body.token,body.password)
    return {'ok':True}


@router.post('/verification/resend',status_code=202)
def resend(request:Request,body:Login):
    rate(request,'resend',body.email.strip().lower(),4,25)
    account_call(service(request).request_verification,body.email,body.password)
    return {'ok':True}


@router.post('/recovery',status_code=202)
def recovery(request:Request,body:Email):
    rate(request,'recovery',body.email.strip().lower(),4,25)
    account_call(service(request).recovery,body.email)
    return {'ok':True}


@router.post('/password/reset')
def reset(request:Request,response:Response,body:TokenPassword):
    rate(request,'reset',body.token,6,30)
    account_call(service(request).reset,body.token,body.password)
    clear_session(response)
    return {'ok':True}


@router.post('/login')
def login(request:Request,response:Response,body:Login):
    try:email=email_address(body.email)
    except AccountError:email=body.email.strip().lower()
    rate(request,'login',email,10,80)
    accounts=repo(request);user=accounts.by_email(email)
    valid=verify_password(body.password,user['password_hash'] if user and user['password_hash'] else DUMMY_HASH)
    if not valid or not user or not user['password_hash']:
        accounts.event(user['id'] if user else None,'login_failed')
        raise HTTPException(401,'Incorrect email or password.')
    if user['disabled_at']:
        accounts.event(user['id'],'login_restricted')
        raise HTTPException(403,'This account is unavailable. Contact support.')
    # Existing provisioned accounts need email verification if migrated from the old version.
    if 'email_verified_at' in user and not user['email_verified_at']:
        return {'verification_required':True}
    try:
        with accounts.lock(user['id']):
            # Re-read after acquiring lock to avoid a concurrent password reset race.
            latest=accounts.by_email(email)
            if not latest or latest['password_hash']!=user['password_hash'] or latest['disabled_at'] or ('email_verified_at' in latest and not latest['email_verified_at']):
                raise HTTPException(401,'Incorrect email or password.')
            if user['password_hash'].startswith('scrypt$'):
                accounts.db.execute('UPDATE users SET password_hash=? WHERE id=CAST(? AS uuid)',(password_hash(body.password),str(user['id'])))
            sign_in(request,response,user['id'])
    except AccountBusy as exc:raise HTTPException(409,str(exc)) from None
    return {'email':user['email'],'name':user.get('name',''),'user_id':str(user['id'])}


@router.post('/logout')
def logout(request:Request,response:Response):
    same_origin(request)
    expected=request.headers.get('x-account-id')
    if expected:require_user(request)
    repo(request).end(request.cookies.get(cookie_name()))
    clear_session(response)
    return {'ok':True}


@router.get('/profile')
def profile(request:Request):
    with operation(request) as user:return service(request).profile(user)


@router.post('/profile')
def update_profile(request:Request,body:Profile):
    with operation(request) as user:
        name=account_call(display_name,body.name)
        repo(request).db.execute('UPDATE users SET name=?,updated_at=now() WHERE id=CAST(? AS uuid)',(name,str(user['user_id'])))
        return {'name':name}


@router.post('/reauthenticate')
def reauthenticate(request:Request,response:Response,body:Password):
    rate(request,'reauthenticate',request.cookies.get(cookie_name(),'')[:43],8,40)
    with operation(request) as user:
        row=repo(request).user(user['user_id'])
        if not verify_password(body.password,row['password_hash'] or DUMMY_HASH):raise HTTPException(403,'Incorrect password.')
        if not row['password_hash']:raise HTTPException(403,'Confirm with your linked sign-in method.')
        set_session(response,repo(request).rotate(user,device(request)))
        return {'ok':True}


@router.post('/reauthentication/email',status_code=202)
def reauth_email(request:Request):
    rate(request,'reauth-email',request.cookies.get(cookie_name(),'')[:43],4,20)
    with operation(request) as user:
        account_call(service(request).request_reauthentication,user)
        return {'ok':True}


@router.post('/reauthentication/confirm')
def reauth_confirm(request:Request,response:Response,body:Token):
    rate(request,'reauth-confirm',body.token,6,30)
    with operation(request) as user:
        account_call(service(request).confirm_reauthentication,user,body.token)
        set_session(response,repo(request).rotate(user,device(request)))
        return {'ok':True}


@router.post('/password')
def change_password(request:Request,response:Response,body:Password):
    rate(request,'password',limit=6,ip_limit=30)
    with operation(request) as user:
        account_call(service(request).change_password,user,body.password)
        set_session(response,repo(request).rotate(user,device(request)))
        return {'ok':True}


@router.post('/email',status_code=202)
def change_email(request:Request,body:Email):
    rate(request,'email-change',limit=4,ip_limit=20)
    with operation(request) as user:
        account_call(service(request).request_email_change,user,body.email);return {'ok':True}


@router.post('/email/confirm')
def confirm_email(request:Request,response:Response,body:Token):
    rate(request,'email-confirm',body.token,6,30)
    with operation(request) as user:
        account_call(service(request).confirm_email_change,user,body.token)
        set_session(response,repo(request).rotate(user,device(request)))
        return {'ok':True}


@router.get('/sessions')
def devices(request:Request):
    with operation(request) as user:return {'sessions':repo(request).devices(user)}


@router.post('/sessions/{session_id}/revoke')
def revoke(request:Request,response:Response,session_id:UUID):
    with operation(request) as user:
        account_call(service(request).require_recent,user)
        repo(request).revoke(user['user_id'],session_id);repo(request).event(user['user_id'],'session_revoked')
        if str(session_id)==str(user['public_id']):clear_session(response)
        return {'ok':True}


@router.post('/sessions/revoke-all')
def revoke_all(request:Request,response:Response):
    with operation(request) as user:
        account_call(service(request).require_recent,user)
        repo(request).revoke_all(user['user_id']);repo(request).event(user['user_id'],'sessions_revoked');clear_session(response)
        return {'ok':True}


@router.post('/identities/{provider}/unlink')
def unlink(request:Request,response:Response,provider:str):
    if provider!='google':raise HTTPException(404,'Unknown sign-in method.')
    with operation(request) as user:
        account_call(service(request).unlink,user,provider);set_session(response,repo(request).rotate(user,device(request)))
        return {'ok':True}


def oauth_cookie():return '__Host-identity' if app_origin().startswith('https:') else 'identity'


@router.post('/google/start')
def google_start(request:Request,response:Response,body:GoogleStart):
    rate(request,'google',ip_limit=30)
    browser=secrets.token_urlsafe(32);session_id=None
    if body.purpose!='login':
        user=require_user(request);session_id=user['session_id']
        if body.purpose=='link':account_call(service(request).require_recent,user)
    else:
        if repo(request).session(request.cookies.get(cookie_name())):raise HTTPException(409,'Sign out before switching accounts.')
    url=account_call(google.begin,repo(request),browser,body.purpose,session_id)
    response.set_cookie(oauth_cookie(),browser,httponly=True,secure=app_origin().startswith('https:'),samesite='lax',max_age=600,path='/')
    return {'authorization_url':url}


@router.get('/google/callback',include_in_schema=False)
def google_callback(request:Request,state:str='',code:str='',error:str=''):
    accounts=repo(request);user=accounts.session(request.cookies.get(cookie_name()));session_id=user['session_id'] if user else None
    result='failed'; purpose='login'; new_token=None
    try:
        pending=accounts.consume_identity_request(state,request.cookies.get(oauth_cookie(),''),session_id)
        if not pending or error or not code:raise AccountError('Invalid or cancelled sign-in.')
        purpose=pending['purpose'];claims=google.verify_response(code,pending)
        if purpose!='login':
            if not user:raise AccountError('Sign in again.')
            with accounts.lock(user['user_id']):
                user=require_user(request)
                if user['session_id']!=pending['session_id']:raise AccountError('Session changed.')
                google.resolve(accounts,claims,pending,user)
                new_token=accounts.rotate(user,device(request))
        else:
            uid=google.resolve(accounts,claims,pending)
            with accounts.lock(uid):
                row=accounts.user(uid)
                if not row or row['disabled_at'] or not row['email_verified_at']:raise AccountError('Account unavailable.')
                # Identity must still exist after waiting for a lock.
                if accounts.identity('google',claims['sub'])!=uid:raise AccountError('Sign-in method changed.')
                new_token=accounts.start(uid,device(request),recent=google.recently_authenticated(claims));accounts.event(uid,'google_login')
        result='success'
    except AccountError as exc:
        result='conflict' if exc.status==409 else 'failed'
    except (AccountBusy,IntegrityError,HTTPException):pass
    redirect=RedirectResponse(app_origin()+'/?auth_result='+result+('&page=account' if purpose!='login' else ''),status_code=303,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
    redirect.delete_cookie(oauth_cookie(),path='/',secure=app_origin().startswith('https:'),httponly=True,samesite='lax')
    if new_token:set_session(redirect,new_token)
    return redirect


@router.post('/delete')
def delete(request:Request,response:Response,body:Confirmation):
    with operation(request) as user:
        account_call(service(request).delete,user,body.confirmation,request.app.state.integrations)
        clear_session(response);return {'ok':True}
