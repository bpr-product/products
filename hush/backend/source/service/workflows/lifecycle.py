"""Application task lifecycle, independent of the selected LLM or provider."""
from uuid import uuid4

WAIT_CONNECTION = 'waiting_connection'
WAIT_APPROVAL = 'waiting_approval'
WAITING = {WAIT_CONNECTION, WAIT_APPROVAL}


def mail_result(payload):
    for result in payload.get('private_results', []):
        if isinstance(result, dict) and result.get('provider') == 'gmail' and isinstance(result.get('query'), dict):
            return result
    return None


def task_status(payload, result):
    if (payload.get('action') or {}).get('status') == 'pending':
        return WAIT_APPROVAL
    if payload.get('connection_action'):
        return WAIT_CONNECTION
    if payload.get('task_outcome') == 'no_more_results':
        return 'complete'
    if result is not None:
        if result.get('count') == 0 and not result.get('limited'):
            return 'empty'
        if result.get('limited') or payload.get('investigation_status') == 'incomplete':
            return 'partial'
    if payload.get('investigation_status') == 'incomplete':
        return 'partial' if payload.get('cited') or payload.get('external_sources') or payload.get('private_results') else 'failed'
    if payload.get('task_outcome') == 'partial':
        return 'partial'
    return 'complete'


def next_task(previous, message, *, continuing=False):
    """Transition from a committed, server-authored response; never model state.

    The original query anchor survives failed/empty continuation attempts.
    A new independent task supersedes the old one. A non-task turn ends focus.
    """
    p = message.get('payload') or {}
    mid = message['id']
    result = mail_result(p)
    source = p.get('external_request') or (p.get('connection_action') or {}).get('source')
    if not isinstance(source, str):
        source = 'memory' if message.get('mode') == 'investigate' else None
    if source is None:
        return None
    kind = 'action' if message.get('mode') == 'action' or p.get('action') or (p.get('connection_action') or {}).get('operation') else 'briefing' if source == 'briefing' else 'investigation' if source == 'memory' else 'read'
    if p.get('action_context') and not result:
        kind = 'action'
    same = bool(continuing and previous and previous['kind'] == kind and previous['source'] == source)
    status = task_status(p, result)
    if kind == 'action' and not (p.get('action') or p.get('connection_action')):
        status = 'failed'
    # An anchor is a validated query or a prepared contact/action; not arbitrary
    # model-generated text. A failed next page or clarification does not erase it.
    anchor = mid if result is not None or p.get('action') or p.get('action_context') else previous.get('anchor_message_id') if same else None
    return {'task_id': previous['task_id'] if same else uuid4().hex,
            'kind': kind, 'source': source, 'status': status,
            'anchor_message_id': anchor, 'latest_message_id': mid,
            'checkpoint_id': uuid4().hex if status in WAITING else None}
