"""Build a scoped read plan and collect independent sources.

Only approved source adapters may access provider data. A daily overview has a
fixed, bounded read policy, not an arbitrary LLM-generated query plan.
"""
from datetime import date, timedelta

from backend.source.service.agents.tools import ToolSet, fact_view
from backend.source.service.integrations.access import action
from backend.source.service.agents.briefing.state import BriefingState, Finding
from backend.source.service.agents.state import TurnContext

SOURCES = ('memory', 'calendar', 'gmail', 'github')


def plan(state: BriefingState, runtime: TurnContext) -> dict:
    from backend.source.service.agents.nodes import resolve_source
    ws = runtime.workspace
    try:
        entries = ws.integrations.list(ws.user_id) if getattr(ws, 'integrations', None) and getattr(ws, 'user_id', None) else []
        failure = False
    except Exception:
        entries, failure = [], True
    tasks = [{'source': 'memory', 'options': {}}]
    for source in SOURCES[1:]:
        if failure:
            tasks.append({'source': source, 'blocked': 'Connection status could not be verified.', 'action': action(source, 'retry', 'briefing')})
            continue
        try:
            _, pending, error, options = resolve_source({**state, 'text': state['question']}, runtime, source, entries)
            if error:
                tasks.append({'source': source, 'blocked': error, 'action': {**pending, 'source': 'briefing'} if pending else {}})
            else:
                tasks.append({'source': source, 'options': options})
        except Exception:
            tasks.append({'source': source, 'blocked': 'Connection could not be checked.', 'action': action(source, 'retry', 'briefing')})
    return {'tasks': tasks}


def _failure(source, result):
    code = result.get('error_code') if isinstance(result, dict) else None
    kind = 'reconnect' if code == 'connection_required' else 'select_resource' if code == 'repository_denied' else 'retry'
    return {'source': source, 'status': 'unavailable', 'reason': 'Live information could not be verified.', 'action': action(source, kind, 'briefing')}


def _tools(state, runtime, task):
    ws = runtime.workspace
    tools = ToolSet(runtime.system, ws.projects_repo.get(runtime.project_id),
                   user_id=getattr(ws, 'user_id', None), integrations=getattr(ws, 'integrations', None),
                   **{**task['options'], 'timezone_name': state['timezone_name']})
    tools.as_of = state['as_of']
    return tools


def memory(tools, state):
    horizon = (date.fromisoformat(state['day']) + timedelta(days=14)).isoformat()
    rows = tools.system.repo.recorded_commitments(horizon, limit=12)
    return {'commitments': [fact_view(row) for row in rows]}


def calendar(tools, state):
    return tools.execute('get_calendar_events', {'start_date': state['day'], 'end_date': state['day'], 'future_only': False})


def gmail(tools, state):
    # Existing privacy-preserving local digest of unread mail, including backlog.
    # Deliberately not restricted to today: an older unanswered message can matter.
    return tools.get_briefing_mail()


def github(tools, state):
    results = {}
    for name in ('get_github_issues', 'get_github_pull_requests'):
        try:
            results[name] = tools.execute(name, {'state': 'open'})
        except Exception as exc:
            print('[HUSH BRIEFING] github_read_failed', {'tool': name, 'error': type(exc).__name__}, flush=True)
            results[name] = {'error': 'GitHub check failed.'}
    return results


COLLECTORS = {'memory': memory, 'calendar': calendar, 'gmail': gmail, 'github': github}


def collect(source, state: BriefingState, runtime: TurnContext) -> dict:
    task = next(t for t in state['tasks'] if t['source'] == source)
    if task.get('blocked'):
        finding = {'source': source, 'status': 'unavailable', 'reason': task['blocked'], 'action': task.get('action', {})}
    else:
        try:
            raw = COLLECTORS[source](_tools(state, runtime, task), state)
            finding = normalize(source, raw)
        except Exception as exc:
            print('[HUSH BRIEFING] collector_failed', {'source': source, 'error': type(exc).__name__}, flush=True)
            finding = _failure(source, {}) if source != 'memory' else {'source': source, 'status': 'unavailable', 'reason': 'Saved commitments could not be retrieved.'}
    return {'findings': [finding]}


def normalize(source, raw) -> Finding:
    """Reject malformed/failed results. Missing is never represented as zero."""
    if not isinstance(raw, dict) or raw.get('error'):
        return _failure(source, raw) if source != 'memory' else {'source': source, 'status': 'unavailable', 'reason': 'Saved commitments could not be retrieved.'}
    if source in ('gmail', 'calendar'):
        data = raw.get('private_result')
        if not isinstance(data, dict) or data.get('provider') != source or not isinstance(data.get('records'), list):
            return _failure(source, raw)
        if source == 'gmail' and (not isinstance(data.get('answer'), str) or data.get('response') != 'summary'):
            return _failure(source, raw)
        return {'source': source, 'status': 'limited' if data.get('limited') or (source == 'gmail' and type(data.get('count')) is not int) else 'checked', 'data': data}
    if source == 'github':
        ok, failed = {}, []
        for name in ('get_github_issues', 'get_github_pull_requests'):
            result = raw.get(name)
            snapshot = result.get('snapshot') if isinstance(result, dict) else None
            if isinstance(snapshot, dict) and not result.get('error') and type(snapshot.get('returned_count')) is int and snapshot['returned_count'] >= 0 and isinstance(result.get('records'), list):
                expected = 'G:ISSUES_OPEN' if name == 'get_github_issues' else 'G:PRS_OPEN'
                if snapshot.get('ref') == expected:
                    ok[name] = result
                else:
                    failed.append(result)
            else:
                failed.append(result)
        if not ok:
            return _failure(source, next((r for r in failed if isinstance(r, dict) and r.get('error_code')), {}))
        # Even successful first-page results are not exhaustive.
        finding = {'source': source, 'status': 'limited', 'data': ok}
        if failed:
            finding['reason'] = 'One GitHub check failed.'
            finding['action'] = _failure(source, next((r for r in failed if isinstance(r, dict) and r.get('error_code')), {}))['action']
        return finding
    if not isinstance(raw.get('commitments'), list):
        return {'source': source, 'status': 'unavailable', 'reason': 'Saved commitments could not be retrieved.'}
    return {'source': source, 'status': 'limited', 'data': raw}
