"""The read-only model/tool loop is now controlled by LangGraph."""
from functools import lru_cache
from dataclasses import dataclass
import time

from backend.source.service.agents.ask_agent import Investigation
from backend.source.service.agents.investigation_state import InvestigationState
from backend.source.service.ai.errors import ProviderError
from backend.source.utils import metrics


@dataclass(frozen=True)
class InvestigationContext:
    operation: Investigation
    meter: metrics.Meter | None


def route_after_select(state):
    return 'end' if 'result' in state else 'execute' if state['pending'] else 'finalize'


def route_continue(state):
    return 'end' if 'result' in state else 'select'


def step(name, state, context):
    op = context.operation
    start = time.monotonic()
    print(f'[HUSH INVESTIGATION {op.run_id}] node_start', {'node': name}, flush=True)
    try:
        with metrics.use_meter(context.meter):
            update = getattr(op, name)(state)
    except Exception as exc:
        update = op.fail(state, exc.code if isinstance(exc, ProviderError) else type(exc).__name__)
    print(f'[HUSH INVESTIGATION {op.run_id}] node_end', {'node': name, 'updated': sorted(update), 'elapsed_ms': round((time.monotonic()-start)*1000)}, flush=True)
    return update


@lru_cache(maxsize=1)
def investigation_graph():
    from langgraph.graph import StateGraph, START, END
    from langgraph.runtime import Runtime

    def node(name):
        def invoke(state: InvestigationState, runtime: Runtime[InvestigationContext]) -> dict:
            return step(name, state, runtime.context)
        return invoke

    graph = StateGraph(InvestigationState, context_schema=InvestigationContext)
    for name in ('initialize', 'select', 'execute', 'evaluate', 'finalize'):
        graph.add_node(name, node(name))
    graph.add_edge(START, 'initialize')
    graph.add_conditional_edges('initialize', route_continue, {'end': END, 'select': 'select'})
    graph.add_conditional_edges('select', route_after_select, {'end': END, 'execute': 'execute', 'finalize': 'finalize'})
    graph.add_conditional_edges('execute', lambda s: 'end' if 'result' in s else 'evaluate', {'end': END, 'evaluate': 'evaluate'})
    graph.add_conditional_edges('evaluate', route_continue, {'end': END, 'select': 'select'})
    graph.add_conditional_edges('finalize', route_continue, {'end': END, 'select': 'select'})
    return graph.compile()


def run_investigation(operation):
    from langsmith import tracing_context
    context = InvestigationContext(operation, metrics.current())
    with tracing_context(enabled=False):
        result = investigation_graph().invoke({'round_number': 0}, context=context, config={'recursion_limit': 24})
    return result['result']
