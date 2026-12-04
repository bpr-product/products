"""Test the new pure steps, validation and privacy without LangGraph or live APIs."""
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.source.service.agents import nodes
from backend.source.service.agents.ask_agent import Investigation, MAX_CALLS
from backend.source.service.agents.investigation_graph import InvestigationContext, route_after_select, route_continue, step
from backend.source.service.agents.briefing import collectors
from backend.source.service.agents.briefing.synthesis import synthesize
from backend.source.service.agents.tools import ToolSet
from backend.source.service.integrations.providers.github_mcp import normalize as github_result
from backend.source.service.conversation.context import build_context
from backend.source.utils import metrics
from test_graph_nodes import turn
from test_agent_product import fixture
from test_contextual_integrations import item


def call(name, args, idx):
    return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': f'c{idx}', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}


def operation(model, question='Check memory 7', tools=None):
    if tools is None:
        tools, _ = fixture()
    return InvestigationContext(Investigation(tools, question, None, 'native', model, MagicMock()), metrics.Meter())


def init(ctx):
    return step('initialize', {}, ctx)


def test_multi_round_data_is_carried_in_state():
    model = MagicMock(side_effect=[call('get_source_evidence', {'memory_id': 7}, 1), {'content': 'Budget is 150000 [F7].'}])
    ctx = operation(model)
    state = init(ctx)
    assert route_continue(state) == 'select'
    state.update(step('select', state, ctx))
    assert route_after_select(state) == 'execute'
    assert state['pending'][0]['name'] == 'get_source_evidence'
    state.update(step('execute', state, ctx))
    assert state['attempted'] == 1 and 'F7' in state['evidence']
    assert state['messages'][-1]['tool_call_id'] == 'c1'
    state.update(step('evaluate', state, ctx))
    assert route_continue(state) == 'select'
    state.update(step('select', state, ctx))
    assert route_after_select(state) == 'finalize'
    out = step('finalize', state, ctx)['result']
    assert out['cited'] == ['F7'] and out['investigation_status'] == 'complete'
    assert model.call_count == 2


def test_entire_invalid_batch_fails_before_execution():
    reply = call('get_source_evidence', {'memory_id': 7}, 1)
    reply['tool_calls'] += call('delete_project', {}, 2)['tool_calls']
    tools, repo = fixture()
    ctx = operation(MagicMock(return_value=reply), tools=tools)
    state = init(ctx)
    state.update(step('select', state, ctx))
    assert route_after_select(state) == 'end'
    assert state['result']['investigation_status'] == 'incomplete'
    repo.fact.assert_not_called()


def test_attempt_limit_cannot_be_bypassed_with_duplicate_calls():
    ctx = operation(MagicMock(return_value=call('get_source_evidence', {'memory_id': 7}, 2)))
    state = init(ctx)
    state['attempted'] = MAX_CALLS
    state.update(step('select', state, ctx))
    assert 'result' in state and state['result']['investigation_status'] == 'incomplete'
    assert ctx.operation.native.call_args.kwargs['final'] is True


def test_private_response_never_enters_transcript_even_if_unexpected(capsys):
    tools, _ = fixture()
    service = MagicMock()
    service.account_read.side_effect = [
        {'provider': 'gmail', 'kind': 'messages', 'records': [{'title': 'PRIVATE_MAIL'}]},
        {'provider': 'calendar', 'kind': 'events', 'records': [{'title': 'PRIVATE_EVENT'}]},
    ]
    tools = ToolSet(tools.system, tools.project, user_id='a', integrations=service, external_sources=('gmail', 'calendar'))
    model = MagicMock(side_effect=[call('get_inbox_messages', {}, 1), call('get_calendar_events', {'start_date': '2026-12-03', 'end_date': '2026-12-03'}, 2)])
    ctx = operation(model, 'Mail and meetings', tools)
    state = init(ctx)
    for _ in range(2):
        state.update(step('select', state, ctx))
        state.update(step('execute', state, ctx))
        state.update(step('evaluate', state, ctx))
    assert state['result']['investigation_status'] == 'complete'
    assert 'PRIVATE_MAIL' in json.dumps(state['result'])
    assert 'PRIVATE_MAIL' not in json.dumps(model.call_args_list[1].args[0])
    assert 'PRIVATE_EVENT' not in json.dumps(state['messages'])
    assert 'PRIVATE_' not in capsys.readouterr().out


def test_unexpected_private_error_data_is_stripped_before_model():
    base, _ = fixture()
    tools = ToolSet(base.system, base.project, user_id='a', integrations=MagicMock(), external_sources=('gmail',))
    tools.execute = MagicMock(return_value={'error': 'PRIVATE_BODY', 'other': 'PRIVATE_BODY'})
    model = MagicMock(side_effect=[call('get_inbox_messages', {}, 1), {'content': 'No mail.'}])
    ctx = operation(model, 'Unread messages', tools)
    state = init(ctx)
    state.update(step('select', state, ctx)); state.update(step('execute', state, ctx))
    assert 'PRIVATE_BODY' not in json.dumps(state['messages'])
    assert state['external_errors']['gmail'] == 'integration_unavailable'


def briefing_state():
    return {'day': '2026-12-03', 'as_of': '2026-12-03T08:00:00+05:30', 'timezone_name': 'Asia/Kolkata', 'question': 'What is important today?', 'findings': []}


def findings():
    return [collectors.normalize('memory', {'commitments': [{'ref': 'F7', 'kind': 'TODO', 'status': 'active', 'value': 'Submit proposal', 'when_date': '2026-12-03'}]}),
            collectors.normalize('calendar', {'private_result': {'provider': 'calendar', 'kind': 'events', 'records': [{'title': 'PRIVATE MEETING', 'start': '2026-12-03T10:00:00+05:30', 'end': '2026-12-03T11:00:00+05:30'}], 'limited': False}}),
            collectors.normalize('gmail', {'private_result': {'provider': 'gmail', 'kind': 'messages', 'response': 'summary', 'records': [], 'count': 2, 'answer': '2 unread messages. PRIVATE DIGEST.', 'limited': True}}),
            collectors.normalize('github', {'get_github_issues': github_result([{'number': 12, 'title': 'Review', 'state': 'open'}], ('acme', 'atlas'), 'list_issues', 'open'), 'get_github_pull_requests': github_result([], ('acme', 'atlas'), 'list_pull_requests', 'open')})]


def test_daily_briefing_route_is_real_not_generic_conversation():
    state, ctx = turn('investigate', 'What is important today?', 'briefing')
    state.update(nodes.understand(state, ctx))
    assert state['route'] == 'briefing' and state['mode'] == 'investigate'
    ctx.system.add_message.assert_not_called()


def test_plan_checks_sources_independently_and_scopes_repo():
    _, ctx = turn('investigate', 'What is important today?', 'briefing')
    ws = ctx.workspace
    ws.user_id = 'user-a'
    ws.integrations = MagicMock()
    ws.integrations.list.return_value = [item('gmail', 'not_connected'), item('calendar'), item('github', resources=['acme/atlas'])]
    state = briefing_state()
    state.update(collectors.plan(state, ctx))
    ws.integrations.list.assert_called_once_with('user-a')
    tasks = {t['source']: t for t in state['tasks']}
    assert tasks['gmail']['action']['source'] == 'briefing'
    assert tasks['gmail']['action']['kind'] == 'connect'
    assert tasks['github']['options']['repository'] == ('acme', 'atlas')
    assert tasks['calendar']['options']['external_sources'] == ('calendar',)
    with patch.object(collectors, '_tools') as tools:
        out = collectors.collect('gmail', state, ctx)
        tools.assert_not_called()
    assert out['findings'][0]['status'] == 'unavailable'


def test_combined_briefing_order_evidence_and_local_synthesis():
    state = briefing_state()
    state['findings'] = list(reversed(findings()))
    out = synthesize(state)['result']
    assert out['investigation_status'] == 'complete'
    assert out['supplied_fact_refs'] == [7] and out['cited'] == ['F7', 'G:ISSUES_OPEN', 'G:I12', 'G:PRS_OPEN']
    assert 'PRIVATE MEETING' in out['answer'] and '10:00' in out['answer']
    assert 'PRIVATE DIGEST' in out['answer'] and '2 unread' in out['answer']
    assert '0 open pull requests returned' in out['answer'] and 'First page only' in out['answer']
    assert 'completion has not been verified' in out['answer']
    assert out['repository'] == 'acme/atlas' and len(out['private_results']) == 2
    # Existing context privacy boundary excludes the entire private briefing.
    context = build_context([{'id': 1, 'role': 'assistant', 'mode': 'investigate', 'content': out['answer'], 'payload': {'private_results': out['private_results'], 'external_request': 'briefing'}}])
    assert not context.turns


def test_partial_source_failure_keeps_other_results_and_offer_to_connect():
    state = briefing_state()
    state['findings'] = [f for f in findings() if f['source'] != 'gmail'] + [{'source': 'gmail', 'status': 'unavailable', 'reason': 'Connect Gmail', 'action': {'integration_id': 'gmail', 'kind': 'connect', 'source': 'briefing'}}]
    out = synthesize(state)['result']
    assert out['investigation_status'] == 'incomplete'
    assert out['connection_action']['integration_id'] == 'gmail'
    assert 'Not fully checked' in out['answer'] and 'PRIVATE MEETING' in out['answer']
    assert '0 unread' not in out['answer']


def test_partial_github_failure_preserves_successful_snapshot():
    raw = {'get_github_issues': github_result([], ('acme', 'atlas'), 'list_issues', 'open'), 'get_github_pull_requests': {'error': 'Failed', 'error_code': 'connection_required'}}
    f = collectors.normalize('github', raw)
    state = briefing_state(); state['findings'] = [f]
    out = synthesize(state)['result']
    assert '0 open issues returned' in out['answer'] and 'open pull requests: not verified' in out['answer']
    assert out['connection_action']['kind'] == 'reconnect'


@pytest.mark.parametrize('source,raw', [('gmail', {'private_result': {'provider': 'calendar', 'records': []}}), ('calendar', {}), ('memory', {'error': 'failed'}), ('github', {'get_github_issues': {'snapshot': {'returned_count': 0}, 'records': []}})])
def test_malformed_results_are_not_zero_counts(source, raw):
    assert collectors.normalize(source, raw)['status'] == 'unavailable'


def test_briefing_connection_resume_uses_original_request():
    state, ctx = turn('conversation', 'What is important today?')
    state['resume_source'] = 'briefing'
    state.update(nodes.understand(state, ctx))
    assert state['route'] == 'briefing'
    ctx.system._bounded.assert_not_called()


def test_commitments_query_is_bounded_and_scoped_to_memory_repository():
    from backend.source.dal.repositories.memory_repository import MemoryRepository
    repo = MemoryRepository(MagicMock())
    repo.db.execute.return_value.fetchall.return_value = []
    assert repo.recorded_commitments('2026-12-17') == []
    sql, params = repo.db.execute.call_args.args
    assert 'sensitive=0' in sql and 'ext_id IS NULL' in sql and "status='active'" in sql
    assert params == ('2026-12-17', 12)


def test_memory_collector_only_fetches_commitment_sample():
    base, repo = fixture()
    row = dict(repo.fact(7), kind='TODO', when_date='2026-12-03')
    repo.recorded_commitments.return_value = [row]
    data = collectors.memory(base, briefing_state())
    repo.recorded_commitments.assert_called_once_with('2026-12-17', limit=12)
    assert data['commitments'][0]['ref'] == 'F7'
    repo.db.execute.assert_not_called()


def test_github_second_check_exception_keeps_first_snapshot():
    tools = MagicMock()
    tools.execute.side_effect = [github_result([], ('a','b'), 'list_issues', 'open'), TimeoutError()]
    raw = collectors.github(tools, briefing_state())
    result = collectors.normalize('github', raw)
    assert result['status'] == 'limited' and result['reason']
    assert set(result['data']) == {'get_github_issues'}
