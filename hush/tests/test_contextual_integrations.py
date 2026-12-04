"""Offline checks for contextual authorization, private read tools and resume boundaries."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from backend.source.service.integrations.access import resolve_access
from backend.source.service.integrations.providers.google import GmailProvider, CalendarProvider
from backend.source.service.integrations.providers.google_data import read_mail, read_calendar
from backend.source.service.integrations.contracts import ProviderFailure
from backend.source.service.integrations.service import IntegrationService, IntegrationError
from backend.source.service.agents.tools import ToolSet
from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.projects.workspace import WorkspaceError
from backend.source.service.integrations.providers.github_mcp import resolve_repository
from backend.source.utils import config
from test_agent_product import fixture
from test_conversation_routing import workspace, connect


def item(key, status='connected', resources=(), available=True):
    return {'id':key, 'status':status, 'available':available, 'resources':[{'name':name} for name in resources]}


@pytest.mark.parametrize('status,available,expected', [('not_connected',True,'connect'),('reconnect_required',True,'reconnect'),('not_connected',False,'unavailable')])
def test_connection_action_is_structured(status, available, expected):
    scope, action, text = resolve_access('gmail','My unread mail?',None,[item('gmail',status,available=available)])
    assert not scope and action == {'integration_id':'gmail','kind':expected,'source':'gmail'} and text


def test_multiple_required_connections_and_existing_selected_repository():
    _, action, _ = resolve_access('google_workspace','Mail and meetings?',None,[item('gmail'),item('calendar','not_connected')])
    assert action['integration_id']=='calendar' and action['source']=='google_workspace'
    scope, action, _ = resolve_access('google_workspace','Mail and meetings?',None,[item('gmail'),item('calendar')])
    assert not action and scope['external_sources']==('gmail','calendar')
    scope, action, _ = resolve_access('github','Any open PRs in my repo?',None,[item('github',resources=['acme/atlas'])])
    assert scope['repository']==('acme','atlas') and action is None


def test_repo_short_name_and_prior_context():
    assert resolve_repository('Check atlas.',None,['acme/atlas','acme/other'])[0]==('acme','atlas')
    assert resolve_repository('Any PRs in my repo or branch?', 'https://github.com/acme/other',['acme/atlas','acme/other'])[0]==('acme','other')
    assert resolve_repository('Check repo missing.',None,['acme/atlas'])[0] is None
    assert resolve_repository('Check https://github.com/acme/missing',None,['acme/atlas'])[0] is None


def test_connected_no_resource_produces_picker_instead_of_connection_error():
    _, action, _ = resolve_access('github','Any open PRs?',None,[item('github')])
    assert action['kind']=='select_resource'
    _, action, _ = resolve_access('github','Any open PRs?',None,[item('github',resources=['acme/atlas','acme/other'])])
    assert action['kind']=='choose_resource' and action['options']==['acme/atlas','acme/other']


def test_unique_discovery_is_ephemeral_and_agent_uses_it():
    ws, _, _ = workspace('investigate','github');connect(ws,[])
    candidate={'external_id':'12','name':'acme/atlas','container_id':'5'}
    ws.integrations.unique_resource.return_value=candidate
    with patch('backend.source.service.agents.nodes.run_tool_ask',return_value={'answer':'Checked.','cited':[],'supplied_fact_refs':[]}) as agent:
        ws.send('p_00112233',1,'auto','Any open issues in my repo?')
    tools=agent.call_args.args[0]
    assert tools.github_repo==('acme','atlas') and tools.discovered_resource==candidate
    ws.integrations.unique_resource.assert_called_once_with('user-a','github')
    ws.integrations.add_resource.assert_not_called()


def test_explicit_unselected_repo_cannot_silently_use_unique_other():
    ws, _, _ = workspace('investigate','github');connect(ws,[])
    ws.integrations.unique_resource.return_value={'external_id':'12','name':'acme/atlas','container_id':'5'}
    with patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        out=ws.send('p_00112233',1,'auto','Any issues in https://github.com/acme/missing?')
    assert out['assistant']['payload']['connection_action']['kind']=='select_resource'
    agent.assert_not_called()


def test_unique_discovery_requires_complete_inventory_and_no_selection():
    service=object.__new__(IntegrationService);service.repo=MagicMock();service.repo.resources.return_value=[]
    provider=MagicMock();provider.requires_selection=True
    provider.list_containers.return_value={'items':[{'id':'5'}],'has_more':False}
    provider.list_resources.return_value={'items':[{'external_id':'12','name':'acme/atlas'}],'has_more':False}
    service._provider_read=lambda uid,key,fn:fn(provider,{'id':'connection'},'token')
    assert service.unique_resource('a','github')['container_id']=='5'
    provider.list_resources.return_value['has_more']=True
    assert service.unique_resource('a','github') is None
    provider.list_resources.return_value['has_more']=False
    service.repo.resources.return_value=[{'name':'acme/other'}]
    assert service.unique_resource('a','github') is None
    service.repo.add_resource.assert_not_called()


def test_ephemeral_scope_is_reverified_and_cannot_override_allowlist():
    service=object.__new__(IntegrationService);service.repo=MagicMock();service.repo.resource.return_value=None;service.repo.resources.return_value=[]
    provider=MagicMock();provider.resource_type='repository';provider.verify_resource.return_value=True
    service._provider_read=lambda uid,key,fn:fn(provider,{'id':'connection'},'token')
    candidate={'name':'acme/atlas','external_id':'12','container_id':'5'}
    assert service.resource_access('a','github','acme/atlas',discovered=candidate)=='token'
    provider.verify_resource.assert_called_once_with('token',candidate)
    service.repo.resources.return_value=[{'name':'acme/other'}]
    with pytest.raises(IntegrationError):service.resource_access('a','github','acme/atlas',discovered=candidate)
    service.repo.resources.return_value=[];provider.verify_resource.return_value=False
    with pytest.raises(IntegrationError):service.resource_access('a','github','acme/atlas',discovered=candidate)


def test_resume_uses_saved_question_and_rejects_stale_message():
    ws, tools, chats = workspace('remember');connect(ws,['acme/atlas','acme/other'])
    chats.recent_messages.return_value=[{'id':10,'role':'user','mode':'investigate','content':'Any PRs?'},
        {'id':11,'role':'assistant','mode':'investigate','payload':{'connection_action':{'integration_id':'github','kind':'choose_resource','source':'github'}}}]
    with pytest.raises(WorkspaceError):ws.resume('p_00112233',1,12,'resume-id','acme/atlas')
    with pytest.raises(WorkspaceError):ws.resume('p_00112233',1,11,'resume-id','acme/missing')
    with patch('backend.source.service.agents.nodes.run_tool_ask',return_value={'answer':'Checked.','cited':[],'supplied_fact_refs':[]}) as agent:
        ws.resume('p_00112233',1,11,'resume-id','acme/other')
    assert agent.call_args.args[0].github_repo==('acme','other') and agent.call_args.args[1]=='Any PRs?'
    tools.system.add_message.assert_not_called();tools.system._bounded.assert_not_called()


def test_resume_idempotent():
    ws, _, chats=workspace('lookup');chats.by_request.return_value={'user':{},'assistant':{}}
    assert ws.resume('p_00112233',1,11,'resume-id')['replayed']
    chats.recent_messages.assert_not_called()


def test_google_connections_have_separate_clients_and_read_scopes(monkeypatch):
    monkeypatch.setattr(config,'GMAIL_CLIENT_ID','gmail-client');monkeypatch.setattr(config,'GMAIL_CLIENT_SECRET','secret')
    monkeypatch.setattr(config,'CALENDAR_CLIENT_ID','calendar-client');monkeypatch.setattr(config,'CALENDAR_CLIENT_SECRET','secret')
    monkeypatch.setattr(config,'GOOGLE_CLIENT_ID','login-client')
    gmail,calendar=GmailProvider(),CalendarProvider()
    for p in (gmail,calendar):
        assert p.configured
        url=urlsplit(p.authorize_url('state','challenge'));args=parse_qs(url.query)
        assert url.netloc=='accounts.google.com' and args['code_challenge_method']==['S256'] and args['access_type']==['offline']
        assert args['redirect_uri'][0].endswith('/'+p.id+'/callback')
        assert p.scope in args['scope'][0]
    assert 'gmail.readonly' in gmail.scope and 'calendar.events.readonly' in calendar.scope
    monkeypatch.setattr(config,'GMAIL_CLIENT_ID','login-client');assert not gmail.configured


def test_google_token_rejects_missing_scope_and_preserves_refresh_token(monkeypatch):
    p=GmailProvider();response=MagicMock(status_code=200)
    response.json.return_value={'access_token':'test-access','refresh_token':'test-refresh','expires_in':3600,'scope':'openid email'}
    with patch('backend.source.service.integrations.providers.google.httpx.post',return_value=response):
        with pytest.raises(ProviderFailure):p.exchange('code','verifier')
        response.json.return_value={'access_token':'new-access','expires_in':3600,'scope':p.scope}
        assert p.refresh('old-refresh').refresh_token=='old-refresh'


def test_gmail_read_is_header_only_and_labels_filtered():
    p=MagicMock();p.get.side_effect=[{'messages':[{'id':'m1'}],'resultSizeEstimate':1}, {'messagesUnread':1},
        {'payload':{'headers':[{'name':'Subject','value':'Private appointment'},{'name':'From','value':'Sender'},{'name':'Date','value':'Today'}]},'labelIds':['UNREAD'],'snippet':'must not include','body':'must not include'}]
    result=read_mail(p,'private-token')
    assert result['records'][0]['title']=='Private appointment' and result['count']==1
    assert 'must not include' not in json.dumps(result)
    assert p.get.call_args_list[0].args[2]['labelIds']==['INBOX','UNREAD']
    assert p.get.call_args_list[2].args[2]['format']=='metadata'
    p.get.reset_mock();p.get.side_effect=[{'resultSizeEstimate':0},{'messagesUnread':0}]
    assert read_mail(p,'token')['records']==[]


def test_calendar_resolves_local_date_and_limits_fields():
    p=MagicMock();p.get.return_value={'items':[{'summary':'Review','start':{'dateTime':'2026-12-02T10:00:00+05:30'},'end':{'dateTime':'2026-12-02T11:00:00+05:30'},'description':'private body'}]}
    result=read_calendar(p,'token','2026-12-02','2026-12-02','Asia/Kolkata')
    assert result['records'][0]['title']=='Review' and 'private body' not in json.dumps(result)
    args=p.get.call_args.args[2];assert args['timeMin']=='2026-12-02T00:00:00+05:30' and args['timeMax']=='2026-12-03T00:00:00+05:30'
    assert 'description' not in args['fields']
    p.get.return_value={'items':[]};assert not read_calendar(p,'token','2026-12-02','2026-12-02')['records']
    with pytest.raises(ProviderFailure):read_calendar(p,'token','2026-12-02','2027-12-02')


def tool_call(name,args,i):
    return {'role':'assistant','tool_calls':[{'id':f'call_{i}','type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}


def test_private_google_results_are_never_sent_back_to_llm_or_logs(capsys):
    base,_=fixture();integrations=MagicMock();secret='PRIVATE_MAIL_SUBJECT_123'
    integrations.account_read.side_effect=[{'provider':'gmail','kind':'messages','title':'Unread inbox messages','count':1,'records':[{'title':secret}]},
        {'provider':'calendar','kind':'events','title':'Calendar events','records':[{'title':'PRIVATE_MEETING_321'}]}]
    tools=ToolSet(base.system,base.project,user_id='a',integrations=integrations,external_sources=('gmail','calendar'),timezone_name='Asia/Kolkata')
    assert set(tools.definitions)=={'get_inbox_messages','get_calendar_events'}
    model=MagicMock(side_effect=[tool_call('get_inbox_messages',{'unread':True},1),tool_call('get_calendar_events',{'start_date':'2026-12-02','end_date':'2026-12-02'},2)])
    out=run_tool_ask(tools,'Unread mail and meetings today?',mode='native',native=model)
    assert out['investigation_status']=='complete' and len(out['private_results'])==2 and secret in json.dumps(out)
    assert secret not in json.dumps(model.call_args_list[1].args[0])
    logs=capsys.readouterr().out;assert secret not in logs and 'PRIVATE_MEETING_321' not in logs and 'read_filters' in logs
    assert integrations.account_read.call_args_list[0].args[:2]==('a','gmail')
    assert tools.execute('get_inbox_messages',{'user_id':'other'})['error']


def test_private_query_failure_is_not_reported_as_empty_inbox():
    base,_=fixture();s=MagicMock();s.account_read.side_effect=IntegrationError('Reconnect',409)
    tools=ToolSet(base.system,base.project,user_id='a',integrations=s,external_sources=('gmail',))
    model=MagicMock(side_effect=[tool_call('get_inbox_messages',{},1),{'content':'You have zero emails.'}])
    out=run_tool_ask(tools,'Unread messages?',mode='native',native=model)
    assert out['investigation_status']=='incomplete' and not out['private_results'] and out['external_errors']=={'gmail':'connection_required'}
    assert 'zero emails' not in out['answer']
