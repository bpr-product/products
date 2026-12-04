"""Execute the real compiled LangGraph with isolated fake services.

These tests must run against the installed library, never a mock graph. They
require no API keys or database. The regular product tests also use the graph.
"""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip('langgraph', reason='Install requirements-agents.txt to execute the real runtime tests.')

from backend.source.service.agents.graph import conversation_graph
from backend.source.utils import metrics
from test_conversation_routing import workspace, connect
from test_personal_assistant import install_model, response


def test_compiled_graph_is_reused_and_contains_real_nodes():
    graph = conversation_graph()
    assert graph is conversation_graph()
    assert {'load_context', 'understand', 'remember', 'forget', 'lookup', 'resolve_connections', 'investigate', 'prepare_action', 'respond'} <= set(graph.get_graph().nodes)


def test_actual_runtime_executes_only_selected_nodes(capsys):
    ws, tools, chats = workspace('lookup')
    result = ws.send('p_00112233', 1, 'auto', 'What is our budget?', 'test1')
    assert result['assistant']['content'] == 'Existing grounded fallback'
    assert tools.system.answer.call_count == 1
    tools.system.add_message.assert_not_called()
    chats.append_turn.assert_called_once()
    logs = capsys.readouterr().out
    assert all(f"'node': '{node}'" in logs for node in ('load_context', 'understand', 'lookup', 'respond'))
    assert "'node': 'remember'" not in logs
    assert "'node': 'investigate'" not in logs
    assert 'turn_committed' in logs
    assert 'What is our budget?' not in logs
    assert 'run_id' not in result['assistant']['payload']


def test_actual_runtime_remember_and_reply_without_duplicate_execution():
    ws, tools, chats = workspace('remember')
    ws._receipt.return_value = {'headline': 'Saved', 'extraction': 'ok', 'source_kept': True, 'saved': ['goal']}
    llm = install_model(tools, '{"intent":"remember"}', response('Nice goal.'))
    result = ws.send('p_00112233', 1, 'auto', 'I want to become a product engineer.', 'id')
    assert result['assistant']['content'] == 'Nice goal.'
    assert result['assistant']['payload']['saved'] == ['goal']
    assert llm.call_count == 2
    tools.system.add_message.assert_called_once()
    chats.by_request.return_value = result
    assert ws.send('p_00112233', 1, 'auto', 'I want to become a product engineer.', 'id')['replayed']
    tools.system.add_message.assert_called_once()


def test_actual_runtime_does_not_retry_failed_mutation_or_commit_turn(capsys):
    ws, tools, chats = workspace('remember')
    tools.system.add_message.side_effect = RuntimeError('synthetic failure')
    with pytest.raises(RuntimeError):
        ws.send('p_00112233', 1, 'auto', 'We chose PostgreSQL.', 'fail1')
    tools.system.add_message.assert_called_once()
    chats.append_turn.assert_not_called()
    assert 'node_failed' in capsys.readouterr().out


def test_actual_runtime_disconnected_github_never_enters_investigation(capsys):
    ws, _, _ = workspace('investigate', 'github')
    connect(ws, [])
    with patch('backend.source.service.agents.nodes.run_tool_ask') as agent:
        result = ws.send('p_00112233', 1, 'auto', 'Check GitHub issues.')
    assert result['assistant']['payload']['connection_action']
    agent.assert_not_called()
    logs = capsys.readouterr().out
    assert "'node': 'resolve_connections'" in logs
    assert "'node': 'investigate'" not in logs


def test_runtime_metrics_survive_worker_execution(capsys):
    ws, tools, _ = workspace('lookup')
    def answer(*args, **kwargs):
        assert metrics.current() is not None
        metrics.record_call([{'role': 'user', 'content': 'test'}], 'test answer', 0.1)
        return {'answer': 'Test answer', 'evidence': [], 'trace': []}
    tools.system.answer.side_effect = answer
    ws.send('p_00112233', 1, 'auto', 'What is our budget?')
    assert "'model_calls': 1" in capsys.readouterr().out


def test_compiled_runtime_does_not_mix_concurrent_request_contexts():
    def request(value):
        ws, tools, chats = workspace('lookup')
        ws.user_id = value
        tools.system.answer.return_value = {'answer': value, 'evidence': [], 'trace': []}
        result = ws.send('p_00112233', 1, 'auto', 'What is my name?')
        assert chats.append_turn.call_args.args[3] == value
        return result['assistant']['content']
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(request, ['user-a', 'user-b'])) == ['user-a', 'user-b']
