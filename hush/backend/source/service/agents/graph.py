"""The actual LangGraph conversation workflow; no second/manual dispatcher.

Compiled StateGraphs use transient state, shared graph definitions
and request-local dependencies. Investigation and daily briefing invoke dedicated subgraphs. The separate workflow gate persists
minimal wait state; approval and connection endpoints remain authoritative.
"""
from functools import lru_cache
import time
import uuid

from backend.source.service.agents import nodes
from backend.source.service.agents.state import TurnContext, TurnState
from backend.source.utils import metrics

RECURSION_LIMIT = 16


def _event(context, event, **fields):
    # Print metadata only, never state values, prompts, identities, credentials,
    # memory contents, email records or tool results. No logging switch required.
    print(f'[HUSH GRAPH {context.run_id}] {event}', fields, flush=True)


def _summary(update):
    result = {'updated': sorted(update.keys())}
    if 'route' in update:
        result['route'] = update['route']
    if 'decision' in update:
        decision = update['decision']
        result.update(intent=decision.get('intent'), source=decision.get('source'))
    if 'context' in update:
        result['context_turns'] = len(update['context']['turns'])
    if 'investigation_ready' in update:
        result['investigation_ready'] = update['investigation_ready']
    if 'reply' in update:
        result['reply_chars'] = len(update['reply'])
    if 'payload' in update:
        payload = update['payload']
        result['connection_required'] = bool(payload.get('connection_action'))
        result['approval_required'] = (payload.get('action') or {}).get('status') == 'pending'
        result['evidence_count'] = len(payload.get('cited', []))
        if 'saved' in payload:
            result['saved_count'] = len(payload['saved'])
            result['updated_count'] = len(payload.get('updated', []))
    return result


@lru_cache(maxsize=1)
def conversation_graph():
    """Compile once per process. Fail clearly when the required library is missing."""
    try:
        from langgraph.graph import END, START, StateGraph
        from langgraph.runtime import Runtime
    except ImportError as exc:
        raise RuntimeError('LangGraph is required. Run python -m pip install -r requirements-agents.txt') from exc

    def traced(name, fn):
        # Runtime is intentionally an actual LangGraph annotation, not a service
        # object embedded in state. This also keeps node logic independently testable.
        def run(state: TurnState, runtime: Runtime[TurnContext]) -> dict:
            context = runtime.context
            started = time.monotonic()
            _event(context, 'node_start', node=name)
            try:
                with metrics.use_meter(context.meter):
                    update = fn(state, context)
            except Exception as exc:
                _event(context, 'node_failed', node=name, error=type(exc).__name__)
                raise
            _event(context, 'node_end', node=name, elapsed_ms=round((time.monotonic() - started) * 1000), **_summary(update))
            return update
        return run

    builder = StateGraph(TurnState, context_schema=TurnContext)
    implementations = {
        'load_context': nodes.load_context, 'understand': nodes.understand,
        'remember': nodes.remember, 'forget': nodes.forget, 'lookup': nodes.lookup,
        'resolve_connections': nodes.resolve_connections, 'investigate': nodes.investigate,
        'prepare_action': nodes.prepare_action, 'briefing': nodes.briefing, 'respond': nodes.respond_to_user,
    }
    for name, fn in implementations.items():
        builder.add_node(name, traced(name, fn))
    builder.add_edge(START, 'load_context')
    builder.add_edge('load_context', 'understand')
    builder.add_conditional_edges('understand', nodes.route_request, {
        'remember': 'remember', 'forget': 'forget', 'lookup': 'lookup',
        'investigate': 'resolve_connections', 'action': 'prepare_action',
        'conversation': 'respond', 'restricted': 'respond', 'briefing': 'briefing',
    })
    builder.add_conditional_edges('resolve_connections', nodes.route_investigation, {
        'investigate': 'investigate', 'lookup': 'lookup', 'respond': 'respond',
    })
    for name in ('remember', 'forget', 'lookup', 'investigate', 'prepare_action', 'briefing'):
        builder.add_edge(name, 'respond')
    builder.add_edge('respond', END)
    return builder.compile()


def run_conversation(workspace, system, chats, project_id, conversation_id, meter, *, text, mode, request_id,
                     timezone_name=None, resume_source=None, preferred_repository=None, resume_operation=None, task_anchor=None):
    context = TurnContext(workspace, system, chats, project_id, conversation_id, uuid.uuid4().hex[:12], meter, task_anchor)
    initial: TurnState = {'text': text, 'mode': mode, 'automatic': mode == 'auto',
                         'request_id': request_id, 'timezone_name': timezone_name,
                         'resume_source': resume_source, 'resume_operation': resume_operation,
                         'preferred_repository': preferred_repository, 'stored_user': text, 'used_agent': False}
    started = time.monotonic()
    _event(context, 'start', mode=mode)
    try:
        # LangGraph depends on LangSmith. Do not export private graph state even
        # if tracing has been enabled globally by another application.
        graph = conversation_graph()
        from langsmith import tracing_context
        with tracing_context(enabled=False):
            result = graph.invoke(initial, config={'recursion_limit': RECURSION_LIMIT}, context=context)
    except Exception as exc:
        _event(context, 'failed', error=type(exc).__name__)
        # Never rerun the old dispatcher or automatically retry a memory mutation.
        raise
    _event(context, 'complete', route=result['route'], elapsed_ms=round((time.monotonic() - started) * 1000), **meter.summary())
    from backend.source.service.integrations.access import SOURCES
    source = result.get('decision', {}).get('source')
    if result['route'] in ('investigate', 'briefing', 'action') and source in SOURCES:
        result['payload'].setdefault('external_request', source)
    from backend.source.service.agents.request_policy import read_follow_up
    from backend.source.service.conversation.references import ReferenceContext
    continuation = (result.get('decision', {}).get('source') == 'gmail' and result.get('route') == 'investigate'
                    and read_follow_up(text, ReferenceContext.from_data(result.get('references'))))
    return {**{key: result[key] for key in ('mode', 'stored_user', 'reply', 'payload', 'used_agent')},
            'run_id': context.run_id, 'task_continuation': bool(continuation or resume_source)}
