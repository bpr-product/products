"""Pure node/edge tests; do not require a LangGraph runtime or a live provider."""
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.source.dal.repositories.chat_repository import ChatRepository
from backend.source.service.agents import nodes
from backend.source.service.agents.graph import _summary
from backend.source.service.agents.state import TurnContext
from backend.source.utils import metrics
from test_conversation_routing import connect, workspace
from test_personal_assistant import install_model, response


def turn(intent, text, source='memory', *, mode='auto'):
    ws, tools, chats = workspace(intent, source)
    ctx = TurnContext(ws, tools.system, chats, 'p_00112233', 1, 'test', metrics.Meter())
    initial = {'text': text, 'mode': mode, 'automatic': mode == 'auto',
               'stored_user': text, 'request_id': 'req1', 'used_agent': False}
    initial.update(nodes.load_context(initial, ctx))
    return initial, ctx


@pytest.mark.parametrize('intent,text,expected', [
    ('remember', 'Our deadline is December 8.', 'remember'),
    ('lookup', 'What is our deadline?', 'lookup'),
    ('investigate', 'Review our project commitments.', 'investigate'),
    ('forget', 'Forget the old budget.', 'forget'),
    ('conversation', 'Hello', 'conversation'),
    ('clarify', 'What do you mean?', 'conversation'),
])
def test_validated_intent_routes(intent, text, expected):
    state, ctx = turn(intent, text)
    state.update(nodes.understand(state, ctx))
    assert nodes.route_request(state) == expected
    ctx.system.add_message.assert_not_called()
    ctx.system.forget_message.assert_not_called()
    ctx.system.answer.assert_not_called()


@pytest.mark.parametrize('mode', ['auto', 'tell', 'ask', 'investigate'])
def test_secret_never_reaches_model_or_mutation_in_any_mode(mode):
    state, ctx = turn('remember', 'My password is synthetic-private-token', mode=mode)
    state.update(nodes.understand(state, ctx))
    assert state['route'] == 'restricted'
    assert 'synthetic-private-token' not in state['stored_user']
    ctx.system._bounded.assert_not_called()
    ctx.system.add_message.assert_not_called()
    assert nodes.respond_to_user(state, ctx)['payload']['conversation']


def test_invalid_or_unavailable_classifier_cannot_write():
    state, ctx = turn('remember', 'Our budget is 100.')
    ctx.system._bounded.return_value.side_effect = TimeoutError()
    state.update(nodes.understand(state, ctx))
    assert state['route'] == 'restricted'
    ctx.system.add_message.assert_not_called()
    ctx.system.forget_message.assert_not_called()
    assert 'Nothing was changed' in nodes.respond_to_user(state, ctx)['reply']


def test_memory_mutation_then_natural_reply_uses_receipt_dependencies():
    state, ctx = turn('remember', 'I want to become a product engineer.')
    ctx.workspace._receipt.return_value = {'headline': 'Saved', 'saved': ['career goal'], 'extraction': 'ok', 'source_kept': True, 'fact_refs': [8]}
    llm = MagicMock(side_effect=['{"intent":"remember"}', response('Build an end-to-end product.')])
    ctx.system._bounded.return_value = llm
    state.update(nodes.understand(state, ctx))
    state.update(nodes.remember(state, ctx))
    final = nodes.respond_to_user(state, ctx)
    assert final['reply'] == 'Build an end-to-end product.'
    assert final['payload']['source_refs'] == ['ureq1']
    assert final['payload']['fact_refs'] == [8]
    assert llm.call_count == 2
    ctx.system.add_message.assert_called_once()
    assert ctx.system.add_message.call_args.kwargs == {'allow_forget': False}


def test_forget_does_not_use_general_reply_or_ingest_request():
    state, ctx = turn('forget', 'Forget the old budget.')
    ctx.workspace._receipt.return_value = {'headline': 'Forgot 1.', 'extraction': 'forget_request'}
    state.update(nodes.understand(state, ctx))
    state.update(nodes.forget(state, ctx))
    assert state['stored_user'] == nodes.FORGOTTEN_REQUEST
    assert nodes.respond_to_user(state, ctx)['reply'] == 'Forgot 1.'
    ctx.system.forget_message.assert_called_once()
    ctx.system.add_message.assert_not_called()
    assert ctx.system._bounded.return_value.call_count == 1


def test_lookup_preserves_evidence_without_second_answer_call():
    state, ctx = turn('lookup', 'What is my name?')
    state.update(nodes.understand(state, ctx))
    state.update(nodes.lookup(state, ctx))
    assert nodes.respond_to_user(state, ctx)['reply'] == 'Existing grounded fallback'
    ctx.system.answer.assert_called_once()
    assert ctx.system._bounded.return_value.call_count == 1


def test_missing_connection_routes_to_reply_not_tool_execution():
    state, ctx = turn('investigate', 'Check GitHub issues.', 'github')
    connect(ctx.workspace, [])
    state.update(nodes.understand(state, ctx))
    state.update(nodes.resolve_connections(state, ctx))
    assert nodes.route_investigation(state) == 'respond'
    assert state['payload']['connection_action']['integration_id'] == 'github'
    ctx.system.answer.assert_not_called()
    assert 'Connect GitHub' in nodes.respond_to_user(state, ctx)['reply']


def test_connected_repository_is_scoped_before_tool_execution():
    state, ctx = turn('investigate', 'Check GitHub issues.', 'github')
    connect(ctx.workspace, ['acme/atlas'])
    state.update(nodes.understand(state, ctx))
    state.update(nodes.resolve_connections(state, ctx))
    assert nodes.route_investigation(state) == 'investigate'
    assert state['scope']['repository'] == ('acme', 'atlas')
    with patch.object(nodes, 'run_tool_ask', return_value={'answer': 'Verified.', 'cited': [], 'supplied_fact_refs': []}) as agent:
        state.update(nodes.investigate(state, ctx))
    assert agent.call_args.args[0].github_repo == ('acme', 'atlas')
    assert nodes.respond_to_user(state, ctx)['payload']['repository'] == 'acme/atlas'
    assert state['used_agent']
    ctx.system.answer.assert_not_called()


def test_action_node_prepares_only_and_keeps_pending_receipt():
    state, ctx = turn('action', 'Send a hi email to test@example.com.', 'gmail')
    state.update(nodes.understand(state, ctx))
    assert nodes.route_request(state) == 'action'
    with patch.object(nodes, 'ActionService') as service:
        service.return_value.prepare_email.return_value = ('Review email.', {'action': {'status': 'pending'}})
        state.update(nodes.prepare_action(state, ctx))
        service.return_value.decide.assert_not_called()
    assert nodes.respond_to_user(state, ctx)['payload']['action']['status'] == 'pending'
    ctx.system.add_message.assert_not_called()


def test_log_summary_does_not_include_private_state_values():
    summary = _summary({'reply': 'private message', 'payload': {'private_results': ['secret'], 'action': {'status': 'pending', 'draft': 'secret'}}})
    assert 'private message' not in json.dumps(summary) and 'secret' not in json.dumps(summary)
    assert summary['approval_required'] is True
    assert summary['reply_chars'] == len('private message')


def test_request_meter_is_bound_and_restored():
    from concurrent.futures import ThreadPoolExecutor
    meter = metrics.Meter()
    def worker():
        with metrics.use_meter(meter):
            assert metrics.current() is meter
            metrics.record_call([{'role': 'user', 'content': 'test'}], 'ok', 0.1)
        assert metrics.current() is None
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(worker).result()
    assert meter.summary()['model_calls'] == 1
    assert metrics.current() is None


def test_append_turn_calls_both_appends_in_one_outer_transaction():
    db = MagicMock()
    chats = ChatRepository(db)
    chats.append = MagicMock(side_effect=[{'id': 1}, {'id': 2}])
    assert chats.append_turn(1, 'ask', 'question', 'answer', {}, request_id='a') == {'user': {'id': 1}, 'assistant': {'id': 2}}
    db.db.__enter__.assert_called_once()
    db.db.__exit__.assert_called_once_with(None, None, None)
    assert chats.append.call_count == 2


def test_append_turn_propagates_failure_to_transaction():
    db = MagicMock()
    chats = ChatRepository(db)
    chats.append = MagicMock(side_effect=[{'id': 1}, RuntimeError('write failed')])
    with pytest.raises(RuntimeError):
        chats.append_turn(1, 'ask', 'question', 'answer', {}, request_id='a')
    assert db.db.__exit__.call_args.args[0] is RuntimeError
