"""GitHub App OAuth adapter. All network destinations are fixed and HTTPS-only."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import re
import time
import httpx
from backend.source.utils import config
from backend.source.service.accounts.security import app_origin
from backend.source.service.integrations.contracts import Credential, ProviderFailure


class GitHubProvider:
    id='github'
    requires_selection=True
    name='GitHub'
    resource_type='repository'
    description='Bring current issues and pull requests into your project investigations.'
    resource_label='repositories'
    container_label='installations'
    install_label='Install or manage GitHub App'
    authorization_origin='https://github.com'

    @property
    def configured(self):
        return bool(config.GITHUB_CLIENT_ID and config.GITHUB_CLIENT_SECRET and re.fullmatch(r'[a-zA-Z0-9-]+',config.GITHUB_APP_SLUG))

    @property
    def install_url(self):
        return 'https://github.com/apps/'+config.GITHUB_APP_SLUG+'/installations/new' if self.configured else None

    @property
    def callback_url(self):
        return app_origin()+'/p/integrations/github/callback'

    def authorize_url(self,state,challenge):
        return 'https://github.com/login/oauth/authorize?'+urlencode({'client_id':config.GITHUB_CLIENT_ID,'redirect_uri':self.callback_url,'state':state,'code_challenge':challenge,'code_challenge_method':'S256','scope':'offline_access'})

    def _token(self, params):
        try:
            with httpx.Client(timeout=15,follow_redirects=False) as client:
                r=client.post('https://github.com/login/oauth/access_token',data={'client_id':config.GITHUB_CLIENT_ID,'client_secret':config.GITHUB_CLIENT_SECRET,**params},headers={'Accept':'application/json','User-Agent':'HUSH'})
                data=r.json()
            if r.status_code!=200 or not isinstance(data,dict) or data.get('error'):
                raise ProviderFailure('GitHub authorization was rejected. Reconnect your account.', unauthorized=r.status_code in (401,403) or (isinstance(data,dict) and data.get('error') in ('bad_refresh_token','bad_verification_code','invalid_grant')))
            # Require rotating, expiring GitHub App user tokens; never accept a PAT or broad OAuth App token.
            a,b=data.get('access_token'),data.get('refresh_token')
            e,f=data.get('expires_in'),data.get('refresh_token_expires_in')
            if not isinstance(a,str) or not a.startswith('ghu_') or not isinstance(b,str) or not b.startswith('ghr_') or type(e) is not int or type(f) is not int or not 0<e<=86400 or not 0<f<=366*86400:
                raise ProviderFailure('Configure a GitHub App with expiring user access tokens enabled.')
            now=datetime.now(timezone.utc)
            return Credential(a,b,now+timedelta(seconds=e),now+timedelta(seconds=f))
        except (httpx.HTTPError,ValueError) as exc:
            raise ProviderFailure('GitHub authorization is unavailable. Try again.') from None

    def exchange(self,code,verifier):
        return self._token({'code':code,'redirect_uri':self.callback_url,'code_verifier':verifier})

    def refresh(self,refresh_token):
        return self._token({'grant_type':'refresh_token','refresh_token':refresh_token})

    def _get(self, token,path,params=None):
        try:
            with httpx.Client(timeout=15,follow_redirects=False) as client:
                r=client.get('https://api.github.com'+path,params=params,headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'HUSH'})
            if r.status_code!=200:
                raise ProviderFailure('GitHub data is unavailable. Check repository access or try again later.', unauthorized=r.status_code==401)
            data=r.json()
            if not isinstance(data,dict):
                raise ProviderFailure('Unexpected GitHub response.')
            return data
        except (httpx.HTTPError,ValueError):
            raise ProviderFailure('GitHub data is unavailable. Try again later.') from None

    def identity(self, token):
        data=self._get(token,'/user')
        if type(data.get('id')) is not int or not isinstance(data.get('login'),str):
            raise ProviderFailure('Could not verify GitHub identity.')
        return str(data['id']),data['login'][:100]

    def list_containers(self,token,page):
        data=self._get(token,'/user/installations',{'per_page':30,'page':page})
        items=data.get('installations')
        if not isinstance(items,list):
            raise ProviderFailure('Unexpected GitHub installations response.')
        return {'items':[{'id':str(i['id']),'name':str(i['account']['login'])[:100]} for i in items if isinstance(i,dict) and type(i.get('id')) is int and isinstance(i.get('account'),dict) and i['account'].get('login') and not i.get('suspended_at')], 'has_more':len(items)==30}

    def list_resources(self,token,installation_id,page,per_page=30):
        if not re.fullmatch(r'[1-9][0-9]{0,19}',installation_id):
            raise ProviderFailure('Invalid installation.')
        data=self._get(token,f'/user/installations/{installation_id}/repositories',{'per_page':per_page,'page':page})
        items=data.get('repositories')
        if not isinstance(items,list):
            raise ProviderFailure('Unexpected GitHub repository response.')
        return {'items':[{'external_id':str(i['id']),'name':i['full_name']} for i in items if isinstance(i,dict) and type(i.get('id')) is int and isinstance(i.get('full_name'),str) and self.valid_resource(i['full_name'])],'has_more':len(items)==per_page}

    @staticmethod
    def valid_resource(name):
        return bool(re.fullmatch(r'[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}',name) and name.split('/')[-1] not in ('.','..'))

    def verify_resource(self,token,resource):
        # Verify immutable identity and current installation membership. Cap the
        # scan rather than interpreting a truncated inventory as authorization.
        deadline=time.monotonic()+12
        for page in range(1,21):
            if time.monotonic()>=deadline:
                break
            listing=self.list_resources(token,resource['container_id'],page,per_page=100)
            if any(r['external_id']==resource['external_id'] and r['name'].lower()==resource['name'].lower() for r in listing['items']):
                return True
            if not listing['has_more']:
                break
        return False

    def revoke(self,token):
        try:
            with httpx.Client(timeout=15,follow_redirects=False) as client:
                r=client.request('DELETE','https://api.github.com/applications/'+config.GITHUB_CLIENT_ID+'/grant',auth=(config.GITHUB_CLIENT_ID,config.GITHUB_CLIENT_SECRET),json={'access_token':token},headers={'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'HUSH'})
            return r.status_code==204
        except httpx.HTTPError:
            return False
