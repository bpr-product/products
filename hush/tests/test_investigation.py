"""Product investigation tests: mocked transport only, no network or real secrets."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, AsyncMock
from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.agents.tools import ToolSet
from backend.source.service.integrations.providers import github_mcp
from backend.source.utils import config
from tests.test_agent_product import fixture, product_workspace
from backend.source.service.projects.workspace import Workspace


def call(name, args, n):
    return {'role':'assistant','content':None,'tool_calls':[{'id':f'call_{n}','type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}


def test_multi_round_agent_uses_returned_id_then_finishes(capsys):
    tools, repo = fixture()
    row = repo.fact(7)
    repo.fact.reset_mock()
    tools.system.embedder = MagicMock()
    tools.system.search = MagicMock()
    tools.system.search.search.return_value = ([row], [], [])
    # Model asks to search, uses the returned ID to request evidence, then answers.
    model = MagicMock(side_effect=[call('search_memory', {'query':'budget'}, 1),call('get_source_evidence', {'memory_id':7}, 2),{'role':'assistant','content':'The budget is 150000 [F7]; the original source confirms it [S:m1].'}])
    out = run_tool_ask(tools,'Investigate the budget decision and verify the source.',mode='native',native=model)
    assert out['investigation_status']=='complete' and out['cited']==['F7','S:m1']
    assert model.call_count==3
    tools.system.search.search.assert_called_once()
    assert tools.system.search.search.call_args.args[0]=='budget'
    repo.fact.assert_called_once_with(7)
    messages = model.call_args.args[0]
    assert [m['tool_call_id'] for m in messages if m['role']=='tool']==['call_1','call_2']
    assert 'call_2' in capsys.readouterr().out


def test_repeated_call_does_not_execute_twice():
    tools, repo = fixture()
    model=MagicMock(side_effect=[call('get_source_evidence',{'memory_id':7},1),call('get_source_evidence',{'memory_id':7},2),{'content':'Budget is 150000 [F7].'}])
    result=run_tool_ask(tools,'Check memory 7',mode='native',native=model)
    repo.fact.assert_called_once_with(7)
    assert result['investigation_status']=='incomplete'


def test_unknown_memory_id_must_be_discovered():
    tools, repo=fixture()
    model=MagicMock(side_effect=[call('get_source_evidence',{'memory_id':7},1),{'content':'Cannot find evidence.'}])
    out=run_tool_ask(tools,'Verify the source of our decision',mode='native',native=model)
    assert out['investigation_status']=='incomplete'
    repo.fact.assert_not_called()


def test_agent_reports_missing_live_connection_without_model_calls():
    tools,_=fixture()
    tools=ToolSet(tools.system,tools.project,question='Compare with https://github.com/acme/atlas')
    model=MagicMock()
    result=run_tool_ask(tools,tools.question,mode='native',native=model)
    assert result['investigation_status']=='incomplete' and 'not verified' in result['answer']
    model.assert_not_called()


def test_repository_scope_and_live_tool_round_trip(capsys):
    base,repo=fixture()
    q='Compare memory 7 and live progress from https://github.com/Acme/Atlas'
    secret='github_pat_fake_credential_12345678901234567890'
    response=github_mcp.normalize({'issues':[{'number':12,'title':'API integration','state':'OPEN','body':'Needs review'}]},('acme','atlas'),'list_issues','all')
    service=MagicMock(); service.resource_access.return_value=secret
    with patch('backend.source.service.agents.tools.read_activity',return_value=response) as mcp:
        tools=ToolSet(base.system,base.project,question=q,user_id='user-a',integrations=service)
        assert 'get_github_issues' in tools.definitions
        model=MagicMock(side_effect=[call('get_source_evidence',{'memory_id':7},1),call('get_github_issues',{'state':'all'},2),{'content':'Budget 150000 [F7]. API integration issue is open [G:I12].'}])
        out=run_tool_ask(tools,q,mode='native',native=model)
        assert out['investigation_status']=='complete' and out['cited']==['F7','G:I12']
        assert out['external_sources'][0]['url']=='https://github.com/acme/atlas/issues/12'
        mcp.assert_called_once_with(secret,('acme','atlas'),'list_issues','all')
        service.resource_access.assert_called_once_with('user-a','github','acme/atlas')
        # Model has no owner/repo arguments and cannot switch repositories.
        assert tools.execute('get_github_issues',{'state':'all','repo':'elsewhere'})['error']
    assert secret not in capsys.readouterr().out


def test_external_failure_cannot_silently_claim_current_status():
    base,_=fixture(); q='Compare memory 7 with https://github.com/acme/atlas'
    service=MagicMock(); service.resource_access.return_value='fake'
    with patch('backend.source.service.agents.tools.read_activity',return_value={'error':'Unavailable'}):
        tools=ToolSet(base.system,base.project,q,user_id='user-a',integrations=service)
        model=MagicMock(side_effect=[call('get_source_evidence',{'memory_id':7},1),call('get_github_issues',{'state':'all'},2),{'content':'Budget is 150000 [F7].'}])
        result=run_tool_ask(tools,q,mode='native',native=model)
    assert result['investigation_status']=='incomplete' and 'Live GitHub progress was not verified' in result['answer']
    assert not result['external_sources']


def test_github_payload_shapes_and_empty_page():
    assert github_mcp.requested_repository('See https://github.com/Acme/Atlas.git.')==('acme','atlas')
    assert github_mcp.requested_repository('https://github.com/a/b https://github.com/c/d') is None
    assert github_mcp.requested_repository('https://evil.test/github.com/a/b') is None
    assert github_mcp.normalize({'unexpected':'format'},('a','b'),'list_issues','open')['error']
    empty=github_mcp.normalize({'issues':[]},('a','b'),'list_issues','open')
    assert empty['snapshot']['returned_count']==0 and empty['snapshot']['ref']=='G:ISSUES_OPEN'
    rows=github_mcp.normalize([{'number':4,'title':'Feature','state':'closed','html_url':'https://evil.test'}],('a','b'),'list_pull_requests','closed')
    assert rows['records'][0]['url']=='https://github.com/a/b/pull/4'


def test_mcp_adapter_calls_async_transport_and_normalizes():
    with patch('backend.source.service.integrations.providers.github_mcp._call',new_callable=AsyncMock,return_value=[{'number':1,'title':'Example','state':'open'}]) as call_mcp:
        out=github_mcp.read_activity('fake',('a','b'),'list_issues','open')
    assert out['records'][0]['ref']=='G:I1'
    call_mcp.assert_awaited_once_with('fake',('a','b'),'list_issues','open')


def test_workspace_persists_citations_but_not_traces():
    ws, tools, _ = product_workspace()
    external=github_mcp.normalize([{'number':8,'title':'Review','state':'open'}],('a','b'),'list_issues','all')['records'][0]
    data={'answer':'Budget 150000 [F7]. Issue open [G:I8].','cited':['F7','G:I8'],'supplied_fact_refs':[7],'supplied_source_refs':['m1'],'external_sources':[external],'investigation_status':'complete'}
    with patch('backend.source.service.agents.nodes.run_tool_ask',return_value=data):
        result=ws.send('p_00112233',1,'investigate','Check progress')
    p=result['assistant']['payload']
    assert p['fact_refs']==[7] and p['source_refs']==['m1'] and p['external_sources']==[external]
    assert 'trace' not in p and 'usage' not in p
