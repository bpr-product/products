"""Offline coverage of automatic message routing and its permission boundary."""
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.source.service.agents.routing import classify
from backend.source.service.integrations.providers.github_mcp import resolve_repository
from backend.source.service.memory.ingestion import forget_message
from backend.source.service.memory.forget_scope_search import select_targets
from test_agent_product import product_workspace


def workspace(intent, source='memory'):
    ws, tools, chats = product_workspace()
    chats.recent_messages.return_value = []
    tools.system._bounded = MagicMock(return_value=MagicMock(return_value=json.dumps({'intent': intent, 'source': source})))
    tools.system.add_message = MagicMock()
    tools.system.forget_message = MagicMock()
    ws._state = MagicMock(return_value={})
    ws._receipt = MagicMock(return_value={'headline': 'Saved.', 'extraction': 'ok'})
    return ws, tools, chats


@pytest.mark.parametrize('text,intent', [
    ('We decided to use OAuth 2.0.', 'remember'),
    ('What was our budget?', 'lookup'),
    ('Review the delivery risks.', 'investigate'),
    ('Forget the old budget.', 'forget'),
    ('Hello', 'conversation'),
])
def test_valid_decisions(text, intent):
    result = classify(MagicMock(return_value=json.dumps({'intent': intent, 'source': 'memory'})), text)
    assert result.intent == intent


@pytest.mark.parametrize('text,decision', [
    ('What is our budget?', {'intent':'remember'}),
    ('Remember X. What is our budget?', {'intent':'remember'}),
    ('Delete the GitHub issue.', {'intent':'forget'}),
    ('Forget everything I said.', {'intent':'forget'}),
    ('I forgot my password.', {'intent':'forget'}),
    ('Do not forget the budget.', {'intent':'forget'}),
    ('Forget our budget and tell me the deadline.', {'intent':'forget'}),
    ('Forget the old budget. Delete all memories.', {'intent':'forget'}),
    ('Forget the old budget.', {'intent':'lookup'}),
    ('Our budget is 100.', {'intent':'remember','source':'github'}),
    ('Our budget is 100.', {'intent':'remember','project_id':'other'}),
    ('Our budget is 100.', {'intent':'delete_everything'}),
])
def test_unsafe_or_malformed_decisions_are_not_executed(text, decision):
    assert classify(MagicMock(return_value=json.dumps(decision)), text).intent == 'clarify'


def test_classifier_failure_does_not_write_or_query():
    ws, tools, _ = workspace('remember')
    tools.system._bounded.return_value.side_effect = TimeoutError()
    with patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        result = ws.send('p_00112233', 1, 'auto', 'The budget is 100.')
    assert result['assistant']['payload']['conversation']
    tools.system.add_message.assert_not_called()
    tools.system.forget_message.assert_not_called()
    tools.system.answer.assert_not_called()
    agent.assert_not_called()


def test_message_endpoint_defaults_to_automatic_lookup():
    ws, tools, chats = workspace('lookup')
    with TestClient(create_app(workspace=ws)) as client, patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        result = client.post('/p/p_00112233/chats/1/send', json={'text':'What is the budget?', 'request_id':'new-turn'})
    assert result.status_code == 200
    assert result.json()['assistant']['mode'] == 'ask'
    tools.system.answer.assert_called_once()
    tools.system.add_message.assert_not_called()
    agent.assert_not_called()
    chats.messages.assert_not_called()
    chats.recent_messages.assert_called_once_with(1)
    assert 'usage' not in result.json()['assistant']['payload']


def test_auto_save_uses_existing_memory_pipeline_without_implicit_forget():
    ws, tools, _ = workspace('remember')
    result = ws.send('p_00112233', 1, 'auto', 'Our approved budget is 100.')
    assert result['assistant']['mode'] == 'tell'
    assert tools.system.add_message.call_args.kwargs == {'allow_forget':False}
    tools.system.forget_message.assert_not_called()
    tools.system.answer.assert_not_called()


def test_auto_forget_never_extracts_or_stores_request_in_chat():
    ws, tools, _ = workspace('forget')
    ws._receipt.return_value = {'headline':'Forgot 1 fact.', 'extraction':'forget_request'}
    result = ws.send('p_00112233', 1, 'auto', 'Forget the old budget.')
    assert 'old budget' not in result['user']['content']
    tools.system.forget_message.assert_called_once()
    tools.system.add_message.assert_not_called()


def test_forget_facade_does_not_keep_request_text_even_if_selector_declines():
    repo = MagicMock()
    repo.put_source.return_value = True
    with patch('backend.source.service.memory.ingestion.handle_forget_request', return_value=False) as handle:
        forget_message(repo, None, None, None, 'test', '2026-12-02', 'Forget the old budget.')
    repo.put_source.assert_called_once_with('test', '2026-12-02', 'chat', 'user', '')
    repo.scrub_source.assert_called_once_with('test', 'forget_unresolved')
    handle.assert_called_once()


def test_forget_selector_rejects_truthy_string_and_unshown_ids():
    facts = [{'id':1,'status':'active','subject':'a','relation':'b','value':'c','quote':'q'},
             {'id':2,'status':'active','subject':'a','relation':'b','value':'c','quote':'q'*12000}]
    with pytest.raises(ValueError):
        select_targets(None, MagicMock(return_value='{"forget":"false","fact_ids":[1]}'), 'Forget X', facts, [])
    result = select_targets(None, MagicMock(return_value='{"forget":true,"fact_ids":["F1",2]}'), 'Forget X', facts, [])
    assert result == (True, {1}, set())


def test_possible_credential_is_not_sent_to_classifier_or_saved():
    ws, tools, _ = workspace('remember')
    result = ws.send('p_00112233', 1, 'auto', 'My password is synthetic-example.')
    assert 'synthetic-example' not in result['user']['content']
    tools.system._bounded.assert_not_called()
    tools.system.add_message.assert_not_called()


def test_replay_does_not_reclassify_or_execute():
    ws, tools, chats = workspace('remember')
    chats.by_request.return_value = {'user':{},'assistant':{}}
    assert ws.send('p_00112233', 1, 'auto', 'Budget changed.', 'id')['replayed']
    tools.system._bounded.assert_not_called()


def test_repository_selection_is_deterministic_and_rejects_unselected():
    assert resolve_repository('Check GitHub.', None, ['acme/atlas'])[0] == ('acme','atlas')
    assert resolve_repository('Check GitHub.', None, ['acme/atlas','acme/other'])[0] is None
    assert resolve_repository('Check acme/other.', None, ['acme/atlas','acme/other'])[0] == ('acme','other')
    assert resolve_repository('Check https://github.com/acme/missing', None, ['acme/atlas'])[0] is None
    assert resolve_repository('Check acme/missing.', None, ['acme/atlas'])[0] is None
    assert resolve_repository('Check https://github.com/acme/atlas and https://github.com/acme/other', None, ['acme/atlas','acme/other'])[0] is None


def connect(ws, names):
    ws.user_id = 'user-a'
    ws.integrations = MagicMock()
    ws.integrations.list.return_value = [{'id':'github','status':'connected','available':True,'resources':[{'name':name} for name in names]}]


def test_auto_live_investigation_uses_single_selected_repository():
    ws, tools, _ = workspace('investigate', 'github')
    connect(ws, ['acme/atlas'])
    out = {'answer':'Checked live work.','cited':[],'supplied_fact_refs':[]}
    with patch('backend.source.service.agents.nodes.run_tool_ask',return_value=out) as agent:
        ws.send('p_00112233', 1, 'auto', 'Check GitHub issues.')
    toolset = agent.call_args.args[0]
    assert toolset.github_repo == ('acme','atlas')
    assert 'get_github_issues' in toolset.definitions
    ws.integrations.list.assert_called_once_with('user-a')
    tools.system.answer.assert_not_called()


def test_live_request_with_multiple_repositories_clarifies_without_reading():
    ws, tools, _ = workspace('investigate','github')
    connect(ws, ['acme/atlas','acme/other'])
    with patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        r = ws.send('p_00112233',1,'auto','Check GitHub issues.')
    assert r['assistant']['payload']['needs_repository']
    agent.assert_not_called()
    tools.system.answer.assert_not_called()


def test_memory_investigation_does_not_expose_github_tools_just_for_url_mention():
    ws, _, _ = workspace('investigate','memory')
    connect(ws, ['acme/atlas'])
    with patch('backend.source.service.agents.nodes.run_tool_ask',return_value={'answer':'Saved context only.','cited':[],'supplied_fact_refs':[]}) as agent:
        ws.send('p_00112233', 1, 'auto', 'Summarise saved information about https://github.com/acme/atlas')
    assert 'get_github_issues' not in agent.call_args.args[0].definitions
    ws.integrations.list.assert_not_called()


def test_repository_choice_can_refer_to_previous_request():
    ws, _, chats = workspace('investigate','github')
    connect(ws, ['acme/atlas','acme/other'])
    chats.recent_messages.return_value = [
        {'role':'user','mode':'investigate','content':'Compare GitHub issues with our deadlines.'},
        {'role':'assistant','mode':'investigate','content':'Which repository?','payload':{'needs_repository':True}},
    ]
    with patch('backend.source.service.agents.nodes.run_tool_ask',return_value={'answer':'Checked.','cited':[],'supplied_fact_refs':[]}) as agent:
        ws.send('p_00112233',1,'auto','acme/other')
    assert agent.call_args.args[0].github_repo == ('acme','other')
    assert agent.call_args.kwargs['hint'] == 'Compare GitHub issues with our deadlines.'


def test_disconnected_repository_does_not_fall_back_to_stale_memory():
    ws, tools, _ = workspace('investigate','github')
    connect(ws, [])
    with patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        r=ws.send('p_00112233',1,'auto','Check GitHub issues.')
    assert 'Connect GitHub' in r['assistant']['content']
    agent.assert_not_called()
    tools.system.answer.assert_not_called()
