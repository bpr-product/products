"""Actual LangGraph integration tests. No live services needed; do not fake the graph."""
from threading import Barrier
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip('langgraph', reason='Install requirements-agents.txt for real graph runtime verification.')

from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.agents.investigation_graph import investigation_graph
from backend.source.service.agents.briefing.graph import briefing_graph, run_briefing
from backend.source.service.agents.briefing.synthesis import synthesize
from test_agent_product import fixture
from test_phase02_nodes import call, findings
from test_graph_nodes import turn
from test_conversation_routing import workspace


def test_investigation_graph_has_loop_and_runs_multiple_rounds(capsys):
    graph = investigation_graph()
    assert graph is investigation_graph()
    assert {'initialize', 'select', 'execute', 'evaluate', 'finalize'} <= set(graph.get_graph().nodes)
    tools, repo = fixture()
    model = MagicMock(side_effect=[call('get_source_evidence', {'memory_id': 7}, 1), {'content': 'Budget 150000 [F7]'}])
    result = run_tool_ask(tools, 'Check memory 7', native=model, mode='native')
    assert result['cited'] == ['F7']
    assert model.call_count == 2
    repo.fact.assert_called_once_with(7)
    logs = capsys.readouterr().out
    assert logs.count("node_start {'node': 'select'}") == 2


def test_briefing_parallel_join_with_four_independent_workers():
    state, ctx = turn('investigate', 'What is important today?', 'briefing')
    state['timezone_name'] = 'Asia/Kolkata'
    barrier = Barrier(4, timeout=8)
    results = {f['source']: f for f in findings()}
    def collect(source, state, runtime):
        # If the four collectors execute serially, this test fails instead of
        # confusing sequential output with real fan-out.
        barrier.wait()
        return {'findings': [results[source]]}
    with patch('backend.source.service.agents.briefing.graph.plan', return_value={'tasks': []}), patch('backend.source.service.agents.briefing.graph.collect', side_effect=collect), patch('backend.source.service.agents.briefing.graph.synthesize', wraps=synthesize) as join:
        result = run_briefing(state, ctx)
    assert join.call_count == 1
    assert len(result['briefing_sources']) == 4
    assert result['cited'] == ['F7', 'G:ISSUES_OPEN', 'G:I12', 'G:PRS_OPEN']
    assert briefing_graph() is briefing_graph()


def test_normal_send_endpoint_persists_briefing_and_no_raw_graph_state():
    ws, tools, chats = workspace('investigate', 'briefing')
    with patch('backend.source.service.agents.briefing.graph.plan', return_value={'tasks': []}), patch('backend.source.service.agents.briefing.graph.collect', side_effect=lambda source, state, context: {'findings': [next(f for f in findings() if f['source'] == source)]}):
        result = ws.send('p_00112233', 1, 'auto', 'What is important today?', 'brief1', 'Asia/Kolkata')
    payload = result['assistant']['payload']
    assert payload['external_request'] == 'briefing'
    assert len(payload['briefing_sources']) == 4 and len(payload['private_results']) == 2
    assert payload['fact_refs'] == [7]
    assert not {'messages', 'findings', 'tasks', 'state', 'tool_options'} & payload.keys()
    assert tools.system._bounded.return_value.call_count == 1
    chats.append_turn.assert_called_once()
