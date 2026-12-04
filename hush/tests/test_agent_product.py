"""Offline product-level tests. Real data/model compatibility is a separate live check."""
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.source.service.agents.tools import ToolSet
from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.agents.model import native_message
from backend.source.service.projects.workspace import Workspace
from backend.source.utils import config, metrics


def fixture():
    repo = MagicMock()
    row = {'id': 7, 'subject': 'Project', 'relation': 'budget', 'value': '150000', 'status': 'active', 'quote': 'Private test: Budget is 150000', 'kind': 'FACT', 'first_message_id':'m1', 'attribution':'self', 'created_ts':'2026-12-01', 'ended_ts':None, 'sensitive':0}
    repo.fact.side_effect = lambda n: row if n == 7 else None
    repo.evidence_for.return_value = [{'message_id': 'm1', 'quote': row['quote']}]
    repo.source.return_value = {'text': 'USER: Private test: Budget is 150000\nASSISTANT: okay', 'ts': '2026-12-01', 'kind':'chat', 'origin':'chat'}
    repo.has_data.return_value = True
    return ToolSet(SimpleNamespace(repo=repo, _bounded=MagicMock(return_value=MagicMock(return_value='{"verdict":"supported"}'))), {'id': 'p_00112233', 'name': 'Test'}), repo


def call(name='get_source_evidence', args=None):
    return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_1', 'type':'function', 'function': {'name': name, 'arguments': json.dumps({'memory_id': 7} if args is None else args)}}]}


def complete():
    return {'role':'assistant', 'content':'Budget is 150000 [F7].'}


def test_schemas_scoped_and_source_user_only():
    tools, repo = fixture()
    assert len(tools.schemas()) == 4
    for schema in tools.schemas():
        assert 'project_id' not in schema['function']['parameters'].get('properties', {})
        assert schema['function']['parameters']['additionalProperties'] is False
    assert 'ASSISTANT' not in tools.get_source_evidence(7)['evidence'][0]['text']
    repo.fact.assert_called_once_with(7)


def test_roundtrip_with_matching_call_id_and_real_record(capsys, monkeypatch):
    tools, repo = fixture()
    native = MagicMock(side_effect=[call(), complete()])
    # Even a stale legacy environment setting must not suppress terminal output.
    monkeypatch.setenv('HUSH_AGENT_LOG_DETAILS', 'off')
    out = run_tool_ask(tools, 'Show evidence for memory 7', native=native, mode='native')
    assert out['answer'] == 'Budget is 150000 [F7].' and out['cited'] == ['F7'] and out['supplied_fact_refs'] == [7]
    assert out['supplied_source_refs'] == ['m1'] and out['investigation_status'] == 'complete'
    assert native.call_count == 2
    msgs = native.call_args.args[0]
    assert msgs[-1]['role'] == 'tool' and msgs[-1]['tool_call_id'] == 'call_1'
    assert native.call_args.kwargs['final'] is False
    assert json.loads(msgs[-1]['content'])['memory']['value'] == '150000'
    output = capsys.readouterr().out
    for event in ('model_request_payload', 'model_response_payload', 'tool_call',
                  'tool_result_payload', 'final_answer', 'complete'):
        assert event in output
    assert 'Private test' in output and 'Show evidence for memory 7' in output and '150000' in output
    assert '"round": 2' in output
    assert not hasattr(config, 'AGENT_LOG_DETAILS')


@pytest.mark.parametrize('args', [{'memory_id':'7'}, {'memory_id':-1}, {'memory_id':7,'project_id':'p_other'}, {}])
def test_invalid_arguments_fall_back(args):
    tools, repo = fixture()
    assert run_tool_ask(tools, 'Show evidence for memory 7', native=MagicMock(return_value=call(args=args)), mode='native')['investigation_status'] == 'incomplete'
    repo.fact.assert_not_called()


def test_unknown_write_tool_never_executes():
    tools, repo = fixture()
    assert run_tool_ask(tools, 'Review the project', native=MagicMock(return_value=call('delete_project', {})), mode='native')['investigation_status'] == 'incomplete'
    repo.fact.assert_not_called()


def test_general_model_response_not_presented_as_memory():
    tools, repo = fixture()
    native = MagicMock(return_value={'role':'assistant','content':'Unverified direct response'})
    assert run_tool_ask(tools, 'What do I remember?', native=native, mode='native')['investigation_status'] == 'incomplete'
    repo.fact.assert_not_called()
    native.reset_mock()
    assert run_tool_ask(tools, 'Remember the budget is 10', native=native, mode='native') is None
    native.assert_not_called()


@pytest.mark.parametrize('final', [{'content':'Invented [F999]'}, {'content':'No citation'}, call()])
def test_bad_final_response_falls_back(final):
    tools, repo = fixture()
    assert run_tool_ask(tools, 'Show evidence for memory 7', native=MagicMock(side_effect=[call(),final]), mode='native')['investigation_status'] == 'incomplete'
    repo.fact.assert_called_once_with(7)


def test_missing_record_uses_existing_ask():
    tools, _ = fixture()
    native = MagicMock(side_effect=[call(args={'memory_id':999}), {'content':'Not found'}])
    assert run_tool_ask(tools, 'Show evidence for memory 999', native=native, mode='native')['investigation_status'] == 'incomplete'
    assert native.call_count == 2


def test_old_only_answer_falls_back_for_current_questions():
    tools, repo = fixture()
    row = repo.fact(7)
    row['status'] = 'superseded'
    assert run_tool_ask(tools, 'What is the current budget of memory 7?', native=MagicMock(side_effect=[call(),complete()]), mode='native')['investigation_status'] == 'incomplete'
    assert run_tool_ask(tools, 'What was the previous budget of memory 7?', native=MagicMock(side_effect=[call(),complete()]), mode='native')['cited'] == ['F7']


def test_langchain_adapter_contract_with_injected_session():
    tools, _ = fixture()
    session = MagicMock()
    session.first.return_value = call()
    session.execute.side_effect = tools.execute
    session.next.return_value = complete()
    assert run_tool_ask(tools, 'Show evidence for memory 7','',mode='langchain',langchain_factory=lambda t:session)['cited'] == ['F7']
    session.execute.assert_called_once_with('get_source_evidence', {'memory_id':7})
    assert session.next.call_args.args[0][0]['tool_call_id'] == 'call_1'


def test_terminal_log_masks_configured_key(capsys):
    tools, _ = fixture()
    secret = 'gsk_test_fake_credential_never_real_12345'
    with patch.object(config,'API_KEY',secret):
        run_tool_ask(tools, f'Show evidence for memory 7 {secret}', native=MagicMock(side_effect=[call(),complete()]), mode='native')
    output = capsys.readouterr().out
    assert secret not in output and '[redacted]' in output and 'tool_result_payload' in output


def test_native_usage_and_provider_payload():
    tools, _ = fixture()
    result = {'choices':[{'message':call(),'finish_reason':'tool_calls'}], 'usage':{'prompt_tokens':123,'completion_tokens':12}}
    with patch.object(config, 'BASE_URL', 'https://api.groq.com/openai/v1'), patch.object(config, 'API_KEY', 'gsk_test_dummy_key'), patch.object(config, 'MODEL', 'openai/gpt-oss-20b'), patch.object(config, 'LLM_PROVIDER', ''), patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(result).encode())) as send, metrics.metering() as meter:
        out = native_message([{'role':'user','content':'test'}], tools.schemas())
        req = send.call_args.args[0]; payload = json.loads(req.data)
        assert payload['tool_choice'] == 'auto' and len(payload['tools']) == 4
        assert payload['parallel_tool_calls'] is False and payload['include_reasoning'] is False
        assert req.headers['User-agent'].startswith('HUSH/') and out['tool_calls'][0]['id'] == 'call_1'
        assert meter.summary()['total_tokens'] == 135


def product_workspace():
    tools, repo = fixture()
    ws = object.__new__(Workspace)
    ws.lock = threading.RLock()
    ws._llm = None
    ws.system = MagicMock(return_value=tools.system)
    ws.projects_repo = MagicMock()
    ws.projects_repo.get.return_value = tools.project
    chats = MagicMock()
    chats.get.return_value = {'id':1}
    chats.by_request.return_value = None
    chats.messages.return_value = []
    from itertools import count
    ids = count(1)
    chats.append.side_effect = lambda cid, role, mode, content, payload=None, request_id=None: {'id':next(ids),'role':role,'mode':mode,'content':content,'payload':payload}
    chats.append_turn.side_effect = lambda cid, mode, user, reply, payload, request_id=None: {
        'user': chats.append(cid, 'user', mode, user, request_id=request_id),
        'assistant': chats.append(cid, 'assistant', mode, reply, payload, request_id=request_id)}
    ws._chats = MagicMock(return_value=chats)
    from backend.source.service.workflows.service import WorkflowService
    task_repo = MagicMock()
    task_repo.current.return_value = None
    task_repo.put.side_effect = lambda cid, task: dict(task)
    ws._workflows = MagicMock(return_value=WorkflowService(chats, task_repo, MagicMock()))
    tools.system.answer = MagicMock(return_value={'answer':'Existing grounded fallback','evidence':[],'trace':[]})
    return ws, tools, chats


def test_existing_chat_endpoint_uses_tool_path_and_persists_only_evidence():
    ws, tools, _ = product_workspace()
    app = create_app(workspace=ws)
    with patch.object(config,'AGENTIC_ASK',True), patch('backend.source.service.agents.nodes.run_tool_ask',return_value={'answer':'Budget 150000 [F7]','cited':['F7'],'supplied_fact_refs':[7,9]}) as run, TestClient(app) as client:
        r=client.post('/p/p_00112233/chats/1/send',json={'mode':'investigate','text':'Show evidence for memory 7','request_id':'req-test'})
        assert r.status_code == 200
        p=r.json()['assistant']['payload']
        assert p['cited'][0]['ref'] == 'F7' and p['fact_refs'] == [7,9]
        assert p['evidence'][0]['message_id'] == 'm1'
        assert not {'trace','flow','tool_calls','usage','diagnostics'} & set(p)
        assert run.called
        assert client.get('/agent-lab').status_code == 404
        assert client.post('/p/p_00112233/agent-lab',json={'question':'test'}).status_code == 404
    tools.system.answer.assert_not_called()


def test_normal_ask_keeps_existing_answer_contract():
    ws, tools, _ = product_workspace()
    with patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        r=ws.send('p_00112233',1,'ask','What is the budget?')
        agent.assert_not_called()
    assert r['assistant']['content'] == 'Existing grounded fallback'
    tools.system.answer.assert_called_once()


def test_change_request_and_simple_ask_skip_agent():
    ws, tools, _ = product_workspace()
    with patch.object(config,'AGENTIC_ASK',True), patch('backend.source.service.agents.nodes.run_tool_ask') as run:
        ws.send('p_00112233',1,'investigate','Remember budget 100')
        tools.system.repo.has_data.return_value=False
        ws.send('p_00112233',1,'ask','What is the budget?')
    run.assert_not_called()


def test_briefing_returns_recent_changes_and_upcoming():
    tools, repo = fixture()
    row = repo.fact(7)
    revised = dict(row, predecessor_id=6)
    prior = dict(row, id=6, value='100000',status='superseded')
    repo.fact.side_effect=lambda n: {6:prior,7:revised}.get(n)
    repo.db.execute.side_effect=[SimpleNamespace(fetchall=lambda:[revised]),SimpleNamespace(fetchone=lambda:[1]),SimpleNamespace(fetchall=lambda:[revised]),SimpleNamespace(fetchall=lambda:[])]
    repo.upcoming.return_value=[]
    result=tools.get_project_context()
    assert result['active_count']==1 and result['recent_changes'][0]['previous']['value']=='100000'
    assert 'sensitive=0' in repo.db.execute.call_args_list[0].args[0]
