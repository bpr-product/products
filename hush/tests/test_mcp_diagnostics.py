"""Regression coverage for GitHub MCP schema and error boundaries (no network)."""
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from backend.source.service.integrations.providers import github_mcp as mcp
from backend.source.service.integrations.service import IntegrationError
from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.agents.tools import ToolSet
from tests.test_agent_product import fixture
from tests.test_investigation import call

REPO = ('acme', 'atlas')
TOKEN = 'ghu_synthetic_do_not_log_123456789'


def schema(states, fields=None):
    properties = {'owner': {'type':'string'}, 'repo': {'type':'string'},
                  'state': {'enum': states}, 'perPage': {'type':'integer'}}
    if fields is not None:
        properties['fields'] = {'type':'array', 'items': {'enum': fields}}
    return {'properties': properties, 'required':['owner','repo']}


def test_issue_projection_only_uses_supported_fields():
    args = mcp._arguments(REPO, 'list_issues', 'open', schema(['OPEN','CLOSED'], ['number','title','state','body','assignees']))
    assert args == {'owner':'acme','repo':'atlas','perPage':10,'state':'OPEN','fields':['number','title','state','assignees','body']}
    assert not {'draft','merged_at','html_url'} & set(args['fields'])


def test_pull_request_projection_uses_supported_pr_fields():
    args = mcp._arguments(REPO, 'list_pull_requests', 'open', schema(['open','closed','all'], ['number','title','state','merged_at','draft','head','base']))
    assert args['state'] == 'open'
    assert args['fields'] == ['number','title','state','merged_at','draft','head','base']


def test_no_field_enum_means_no_optional_projection():
    assert 'fields' not in mcp._arguments(REPO, 'list_issues', 'all', schema(['OPEN','CLOSED']))
    assert 'state' not in mcp._arguments(REPO, 'list_issues', 'all', schema(['OPEN','CLOSED']))


def test_state_filter_cannot_be_silently_removed():
    with pytest.raises(mcp.MCPFailure) as error:
        mcp._arguments(REPO, 'list_issues','open', {'properties':{'owner':{},'repo':{}}})
    assert error.value.code == 'mcp_schema'


@pytest.mark.parametrize('status,code',[(401,'mcp_unauthorized'),(403,'mcp_forbidden'),(404,'mcp_not_found'),(429,'mcp_rate_limit'),(500,'mcp_http_error')])
def test_http_errors_in_task_groups_are_classified(status,code,capsys):
    request = httpx.Request('POST',mcp.URL,headers={'Authorization':'Bearer '+TOKEN})
    err = httpx.HTTPStatusError('private message '+TOKEN,request=request,response=httpx.Response(status,request=request))
    with patch.object(mcp,'_call',new_callable=AsyncMock,side_effect=ExceptionGroup('private', [err])):
        result=mcp.read_activity(TOKEN,REPO,'list_issues','open')
    assert result['error_code'] == code and 'records' not in result
    output=capsys.readouterr().out
    assert str(status) in output and TOKEN not in output and 'private message' not in output


def test_missing_dependency_is_not_misreported_as_permission_failure():
    with patch.object(mcp,'_call',new_callable=AsyncMock,side_effect=ImportError('mcp')):
        result=mcp.read_activity(TOKEN,REPO,'list_issues','open')
    assert result['error_code']=='dependency_missing'


def test_empty_list_is_verified_not_failure(capsys):
    with patch.object(mcp,'_call',new_callable=AsyncMock,return_value={'issues':[], 'totalCount':0}):
        result=mcp.read_activity(TOKEN,REPO,'list_issues','open')
    assert result['snapshot']['returned_count']==0 and result['records']==[]
    assert 'completed' in capsys.readouterr().out


def fake_sdk(session):
    @asynccontextmanager
    async def transport(url, http_client):
        assert url==mcp.URL and http_client.headers['Authorization']=='Bearer '+TOKEN
        yield ('read','write',None)
    @asynccontextmanager
    async def client_session(read,write):
        assert (read,write)==('read','write')
        yield session
    root=ModuleType('mcp'); root.ClientSession=client_session
    client=ModuleType('mcp.client'); streamable=ModuleType('mcp.client.streamable_http'); streamable.streamable_http_client=transport
    return {'mcp':root,'mcp.client':client,'mcp.client.streamable_http':streamable}


def test_actual_adapter_call_uses_discovered_schema_and_text_fallback(capsys):
    session=SimpleNamespace(initialize=AsyncMock(),list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(name='list_issues',inputSchema=schema(['OPEN','CLOSED'],['number','title','state']))])),call_tool=AsyncMock(return_value=SimpleNamespace(isError=False,structuredContent={'unexpected':{}},content=[SimpleNamespace(type='text',text='{"issues": [{"number": 2,"title":"Test issue","state":"OPEN"}]}')])))
    with patch.dict(sys.modules,fake_sdk(session)):
        result=mcp.read_activity(TOKEN,REPO,'list_issues','open')
    session.initialize.assert_awaited_once()
    session.list_tools.assert_awaited_once()
    session.call_tool.assert_awaited_once_with('list_issues',arguments={'owner':'acme','repo':'atlas','perPage':10,'state':'OPEN','fields':['number','title','state']})
    assert result['records'][0]['ref']=='G:I2'
    assert TOKEN not in capsys.readouterr().out


def test_tool_error_is_reported_at_call_stage_without_raw_provider_text(capsys):
    session=SimpleNamespace(initialize=AsyncMock(),list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(name='list_issues',inputSchema=schema(['OPEN','CLOSED']))])),call_tool=AsyncMock(return_value=SimpleNamespace(isError=True,content=[SimpleNamespace(type='text',text='Resource not accessible by integration: '+TOKEN)])))
    with patch.dict(sys.modules,fake_sdk(session)):
        result=mcp.read_activity(TOKEN,REPO,'list_issues','open')
    assert result['error_code']=='mcp_forbidden' and result['stage']=='tool_call'
    assert TOKEN not in capsys.readouterr().out


def test_agent_user_message_preserves_specific_failure_reason():
    base,_=fixture(); q='Check open issues at https://github.com/acme/atlas'
    integration=MagicMock(); integration.resource_access.return_value=TOKEN
    tools=ToolSet(base.system,base.project,q,user_id='user-a',integrations=integration)
    model=MagicMock(side_effect=[call('get_github_issues',{'state':'open'},1),{'content':'Could not retrieve issues.'}])
    with patch('backend.source.service.agents.tools.read_activity',return_value={'error':mcp.ERROR_MESSAGES['dependency_missing'],'error_code':'dependency_missing','stage':'dependencies'}):
        result=run_tool_ask(tools,q,mode='native',native=model)
    assert 'not installed on the server' in result['answer'] and result['investigation_status']=='incomplete'
    assert result['external_sources']==[]


def test_denied_repository_never_calls_transport_and_reports_correct_stage():
    base,_=fixture(); q='Check open issues at https://github.com/acme/atlas'
    integration=MagicMock(); integration.resource_access.side_effect=IntegrationError('Denied',403)
    tools=ToolSet(base.system,base.project,q,user_id='user-a',integrations=integration)
    with patch('backend.source.service.agents.tools.read_activity') as read:
        result=tools.execute('get_github_issues',{'state':'open'})
    assert result['error_code']=='repository_denied' and result['stage']=='authorization'
    read.assert_not_called()
