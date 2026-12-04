"""Conversation nodes. Business rules remain in the existing scoped services.

Functions return partial state updates; only the graph decides which node runs next.
These functions have no dependency on the graph runtime and can be unit tested.
"""
import re
import uuid
from typing import Literal

from backend.source.dal.repositories.chat_repository import now_iso
from backend.source.service.actions.service import ActionService
from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.agents.routing import Decision, SECRET_HINT, classify
from backend.source.service.agents.state import Route, TurnContext, TurnState
from backend.source.service.agents.tools import ToolSet
from backend.source.service.conversation.context import ConversationContext, build_context
from backend.source.service.conversation.reply import respond
from backend.source.service.conversation.references import ReferenceContext, load_references
from backend.source.service.integrations.access import SOURCES, action, recent_repository, resolve_access
from backend.source.service.memory.intent import is_change_request, looks_like_question, may_ask_to_forget
from backend.source.utils import config

FORGOTTEN_REQUEST = '(You asked me to forget something. The request text was not kept.)'
QUESTION_GUIDANCE = 'That looks like a question, so I did not store it. Tell is for things to remember; use Ask to look something up.'
INTENT_ROUTES = {
    'remember': ('remember', 'tell'), 'forget': ('forget', 'tell'),
    'lookup': ('lookup', 'ask'), 'investigate': ('investigate', 'investigate'),
    'action': ('action', 'action'),
}
LEGACY_ROUTES = {'tell': 'remember', 'ask': 'lookup', 'investigate': 'investigate'}


def load_context(state: TurnState, runtime: TurnContext) -> dict:
    automatic = state['automatic']
    text, mode = state['text'], state['mode']
    recent = runtime.chats.recent_messages(runtime.conversation_id) if automatic else None
    context = build_context(recent)
    hint = runtime.workspace._follow_up_hint(runtime.chats, runtime.conversation_id, text, recent=recent) if mode in {'auto', 'ask', 'investigate'} else None
    if automatic:
        last_turn = recent[-2:]
        if (len(last_turn) == 2 and last_turn[0].get('role') == 'user'
                and last_turn[1].get('role') == 'assistant'
                and (last_turn[1].get('payload') or {}).get('needs_repository')):
            hint = last_turn[0]['content'][:400]
    return {'context': {'turns': context.turns, **context.dependencies()},
            'references': load_references(recent, context, task_anchor=runtime.task_anchor).as_data(),
            'hint': hint, 'previous_repository': recent_repository(recent)}


def _restricted(reply, stored_user, decision=None):
    return {'route': 'restricted', 'mode': 'conversation', 'stored_user': stored_user,
            'reply': reply, 'payload': {'conversation': True}, 'decision': decision or {}}


def understand(state: TurnState, runtime: TurnContext) -> dict:
    text = state['text']
    if SECRET_HINT.search(text):
        return _restricted('Please do not share passwords or access tokens here. I haven\'t saved that message.',
                           '(A message containing a possible credential was not kept.)')
    # Old API clients still have explicit modes. The product UI sends auto only.
    if not state['automatic']:
        return {'route': LEGACY_ROUTES[state['mode']]}
    source = state.get('resume_source')
    # Only the server-side resume endpoint supplies these values, after checking
    # the current owned chat and its saved pending request. They are not API fields.
    if state.get('resume_operation') == 'send_email' and source == 'gmail':
        decision = Decision(intent='action', source='gmail')
    elif source in SOURCES:
        decision = Decision(intent='investigate', source=source)
    else:
        decision = classify(runtime.system._bounded(config.REQUEST_TIMEOUT), text, state.get('hint'),
                            context=state['context']['turns'], references=ReferenceContext.from_data(state.get('references')))
    data = decision.model_dump()
    if decision.intent == 'unavailable':
        stored = '(A possible erasure request was not kept.)' if may_ask_to_forget(text) else text
        return _restricted('I could not process your message just now. Please try again. Nothing was changed.', stored, data)
    if decision.intent == 'clarify' and may_ask_to_forget(text):
        return _restricted('Could you clarify what you want me to forget? Nothing was changed.',
                           '(A possible erasure request was not kept.)', data)
    route, mode = INTENT_ROUTES.get(decision.intent, ('conversation', 'conversation'))
    if route == 'investigate' and decision.source == 'briefing':
        route = 'briefing'
    return {'route': route, 'mode': mode, 'decision': data}


def route_request(state: TurnState) -> Route:
    """A deterministic conditional edge; the model cannot name arbitrary nodes."""
    return state['route']


def remember(state: TurnState, runtime: TurnContext) -> dict:
    ws, system, text = runtime.workspace, runtime.system, state['text']
    if not state['automatic'] and looks_like_question(text):
        return {'reply': QUESTION_GUIDANCE, 'payload': {
            'headline': QUESTION_GUIDANCE, 'guidance': 'ask', 'extraction': 'not_sent', 'saved': [], 'updated': [],
            'history': [], 'stale': [], 'already_known': [], 'conflicts': [], 'forgotten': 0, 'source_kept': False}}
    mid = 'u' + (state.get('request_id') or uuid.uuid4().hex)[:24]
    before = ws._state(system)
    message = {'id': mid, 'ts': now_iso(), 'type': 'chat', 'turns': [{'role': 'user', 'content': text}]}
    if state['automatic']:
        system.add_message(message, allow_forget=False)
    else:
        system.add_message(message)
    payload = ws._receipt(system, before, mid)
    update = {'reply': payload['headline'], 'payload': payload}
    if payload['extraction'] in {'forget_request', 'forget_unresolved'}:
        update['stored_user'] = FORGOTTEN_REQUEST
    elif state['automatic'] and payload.get('source_kept'):
        payload['source_refs'] = sorted(set(payload.get('source_refs', [])) | {mid})
    return update


def forget(state: TurnState, runtime: TurnContext) -> dict:
    ws, system = runtime.workspace, runtime.system
    mid = 'u' + (state.get('request_id') or uuid.uuid4().hex)[:24]
    before = ws._state(system)
    system.forget_message(mid, now_iso(), state['text'])
    receipt = ws._receipt(system, before, mid)
    return {'reply': receipt['headline'], 'payload': receipt, 'stored_user': FORGOTTEN_REQUEST}


def lookup(state: TurnState, runtime: TurnContext) -> dict:
    ws, system = runtime.workspace, runtime.system
    out = system.answer(state['text'], hint=state.get('hint'), as_of=now_iso())
    reply = out['answer']
    if state['automatic'] and any(t.get('step') == 'read_only' for t in out['trace']):
        reply = 'Could you clarify what you want to change or look up? Nothing was changed.'
    return {'reply': reply, 'payload': {'evidence': out['evidence'], 'trace': out['trace'],
            'follow_up_of': state.get('hint'), **ws._ask_view(system, out['trace'])}}


def _connection_required(message, connection_action=None):
    payload = {'conversation': True, 'needs_repository': bool(connection_action and connection_action['kind'] == 'choose_resource')}
    if connection_action:
        payload['connection_action'] = connection_action
        payload['external_request'] = connection_action['source']
    return {'reply': message, 'payload': payload, 'investigation_ready': False}


def resolve_source(state, runtime, source, entries):
    """Shared provider scope resolution for single and multi-source reads."""
    ws = runtime.workspace
    options = {'live_requested': source == 'github', 'timezone_name': state.get('timezone_name')}
    previous = state.get('previous_repository')
    hint = 'https://github.com/' + previous if previous else state.get('hint')
    scope, pending, error = resolve_access(source, state['text'], hint, entries, preferred=state.get('preferred_repository'))
    entry = next((i for i in entries if i['id'] == 'github'), None)
    if source == 'github' and entry and entry['status'] == 'connected' and entry['available'] and not entry['resources']:
        try:
            candidate = ws.integrations.unique_resource(ws.user_id, 'github')
            if isinstance(candidate, dict) and isinstance(candidate.get('name'), str):
                narrowed = [{**i, 'resources': [candidate]} if i['id'] == 'github' else i for i in entries]
                resolved, _, _ = resolve_access(source, state['text'], hint, narrowed, preferred=state.get('preferred_repository'))
                if resolved.get('repository'):
                    scope, pending, error = resolved, None, None
                    options['discovered_resource'] = candidate
                    print('[HUSH ROUTER] unique_resource_resolved', {'provider': 'github'}, flush=True)
        except Exception as exc:
            print('[HUSH ROUTER] unique_resource_unavailable', type(exc).__name__, flush=True)
    options.update(scope)
    return scope, pending, error, options


def resolve_connections(state: TurnState, runtime: TurnContext) -> dict:
    """Read-only access resolution, separate from any LLM tool execution."""
    ws = runtime.workspace
    if ws._llm is not None or is_change_request(state['text']):
        # Preserve the explicit legacy investigate/read-only contract.
        if not state['automatic']:
            return {'investigation_ready': False}
        return _connection_required("I couldn't complete this investigation. No live information was verified and no changes were made.")
    scope, options = {}, {}
    if not state['automatic']:
        return {'investigation_ready': True, 'scope': scope, 'tool_options': options}
    source = state['decision']['source']
    # End-of-pagination is a normal result state, not a failed investigation.
    # The task keeps its previous query anchor; the user may still ask for a
    # summary or switch format. This reports the saved search, not live mail.
    if source == 'gmail':
        from backend.source.service.agents.request_policy import PAGE, read_follow_up
        refs = ReferenceContext.from_data(state.get('references'))
        prior = refs.prior_mail or {}
        if read_follow_up(state['text'], refs) and PAGE.search(state['text']) and not prior.get('next_page_token'):
            if prior.get('response') != 'list':
                reply = 'The previous result was not a paginated list. Ask me to show the matching emails.'
                status = 'partial'
            elif prior.get('result_limited'):
                reply = 'No further page is available from the previous search, which may be incomplete. Try narrowing the search.'
                status = 'partial'
            else:
                reply = 'There are no additional results for the previous search.'
                status = 'no_more_results'
            return {'reply': reply, 'payload': {'conversation': True, 'external_request': 'gmail',
                    'task_outcome': status, 'investigation_status': 'incomplete' if status == 'partial' else 'complete',
                    'context_message_ids': list(refs.message_ids)}, 'investigation_ready': False}
    options = {'live_requested': source == 'github', 'timezone_name': state.get('timezone_name')}
    if source not in SOURCES:
        return {'investigation_ready': True, 'scope': scope, 'tool_options': options}
    try:
        entries = ws.integrations.list(ws.user_id) if getattr(ws, 'integrations', None) and getattr(ws, 'user_id', None) else []
        scope, pending, error, options = resolve_source(state, runtime, source, entries)
        if error:
            return _connection_required(error, pending)
    except Exception as exc:
        print('[HUSH ROUTER] access_resolution_failed', type(exc).__name__, flush=True)
        return _connection_required('I could not check your connection right now. Please try again.')
    return {'investigation_ready': True, 'scope': scope, 'tool_options': options}


def route_investigation(state: TurnState) -> Literal['investigate', 'lookup', 'respond']:
    if state['investigation_ready']:
        return 'investigate'
    return 'respond' if state['automatic'] else 'lookup'


def investigate(state: TurnState, runtime: TurnContext) -> dict:
    ws, system = runtime.workspace, runtime.system
    text, hint = state['text'], state.get('hint')
    out = run_tool_ask(ToolSet(system, ws.projects_repo.get(runtime.project_id), question=text,
                              user_id=getattr(ws, 'user_id', None), integrations=getattr(ws, 'integrations', None),
                              references=ReferenceContext.from_data(state.get('references')),
                              dialogue=state.get('context', {}).get('turns', []),
                              **state['tool_options']), text, hint=hint)
    if out is None:
        if state['automatic']:
            return _connection_required("I couldn't complete this investigation. No live information was verified and no changes were made.")
        # Preserve the old explicit-mode fallback (not a second attempt at live retrieval).
        return lookup(state, runtime)
    reply, payload = ws._tool_answer(system, out, hint)
    if state.get('references', {}).get('message_ids'):
        # Derived answers inherit the source dialogue's Forget dependencies.
        deps = state.get('context', {})
        payload['context_message_ids'] = sorted(set(state['references']['message_ids']) | set(payload.get('context_message_ids', [])))
        prior = state['references'].get('prior_mail') or {}
        if type(prior.get('message_id')) is int:
            payload['context_message_ids'] = sorted(set(payload['context_message_ids']) | {prior['message_id']})
        for key in ('fact_refs', 'source_refs'):
            payload[key] = sorted(set(payload.get(key, [])) | set(deps.get(key, [])))
    if repository := state['scope'].get('repository'):
        payload['repository'] = '/'.join(repository)
        if re.search(r'\bbranch(?:es)?\b', text, re.I):
            reply += '\n\nThis check is repository-wide. I cannot detect your locally checked-out branch.'
    source = state.get('decision', {}).get('source')
    if state['automatic'] and source in SOURCES:
        payload['external_request'] = source
        for key, code in out.get('external_errors', {}).items():
            if key not in SOURCES[source]:
                continue
            kind = 'reconnect' if code == 'connection_required' else 'select_resource' if code == 'repository_denied' else 'retry'
            payload['connection_action'] = action(key, kind, source)
            break
    return {'reply': reply, 'payload': payload, 'used_agent': True}


def briefing(state: TurnState, runtime: TurnContext) -> dict:
    """Read-only multi-source workflow; each source can succeed independently."""
    if is_change_request(state['text']) or may_ask_to_forget(state['text']):
        return _connection_required('Please ask for a read-only daily briefing separately. Nothing was changed.')
    from backend.source.service.agents.briefing.graph import run_briefing
    result = run_briefing(state, runtime)
    reply, payload = runtime.workspace._tool_answer(runtime.system, result, state.get('hint'))
    payload.update(external_request='briefing', briefing_sources=result['briefing_sources'])
    if result.get('connection_action'):
        payload['connection_action'] = result['connection_action']
        payload['needs_repository'] = result['connection_action']['kind'] == 'choose_resource'
    if result.get('repository'):
        payload['repository'] = result['repository']
    return {'reply': reply, 'payload': payload, 'used_agent': True}


def prepare_action(state: TurnState, runtime: TurnContext) -> dict:
    """Prepare only. The existing authenticated approval endpoint executes sends."""
    ws = runtime.workspace
    reply, payload = ActionService(getattr(ws, 'integrations', None), getattr(ws, 'user_id', None)).prepare_email(runtime.system, state['text'], references=ReferenceContext.from_data(state.get('references')))
    return {'reply': reply, 'payload': payload}


def _conversation_context(data):
    return ConversationContext(turns=data['turns'], message_ids=set(data['context_message_ids']),
                               fact_refs=set(data['fact_refs']), source_refs=set(data['source_refs']))


def respond_to_user(state: TurnState, runtime: TurnContext) -> dict:
    """Generate a natural reply only where needed; do not re-answer tool/RAG results."""
    ws, system = runtime.workspace, runtime.system
    decision = state.get('decision', {})
    route = state['route']
    receipt = state.get('payload') if route == 'remember' and state['automatic'] else None
    if receipt is not None and receipt['extraction'] in {'forget_request', 'forget_unresolved'}:
        receipt = None
    if route == 'conversation' or receipt is not None:
        reply, details = respond(system, state['text'], decision['intent'], _conversation_context(state['context']),
                                 memory_query=decision.get('memory_query'), receipt=receipt)
        cited = details.pop('cited_refs', [])
        if receipt is None:
            payload = {'conversation': True, **ws._ask_view(system, [{'step': 'answer', 'cited': cited}]), **details}
            payload.pop('flow', None)
        else:
            payload = dict(receipt)
            if cited:
                payload['cited'] = ws._ask_view(system, [{'step': 'answer', 'cited': cited}])['cited']
            for key in ('fact_refs', 'source_refs'):
                details[key] = sorted(set(details.get(key, [])) | set(payload.get(key, [])))
            payload.update(details)
        return {'reply': reply, 'payload': payload}
    # Other services already produced the evidence-backed reply or a verified
    # pending/approval receipt. An extra LLM call would add cost and risk.
    return {'reply': state['reply'], 'payload': state['payload']}
