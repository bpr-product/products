"""Parallel fan-out / fan-in graph with an explicit join and a list reducer."""
from datetime import datetime
from functools import lru_cache
import time
from zoneinfo import ZoneInfo

from backend.source.service.agents.briefing.collectors import SOURCES, plan, collect
from backend.source.service.agents.briefing.state import BriefingState
from backend.source.service.agents.briefing.synthesis import synthesize
from backend.source.service.agents.state import TurnContext
from backend.source.utils import metrics


def step(name, state, context):
    start = time.monotonic()
    print(f'[HUSH BRIEFING {context.run_id}] node_start', {'node': name}, flush=True)
    with metrics.use_meter(context.meter):
        result = plan(state, context) if name == 'plan' else synthesize(state, context) if name == 'synthesize' else collect(name, state, context)
    print(f'[HUSH BRIEFING {context.run_id}] node_end', {'node': name, 'elapsed_ms': round((time.monotonic()-start)*1000), 'updated': sorted(result)}, flush=True)
    return result


@lru_cache(maxsize=1)
def briefing_graph():
    from langgraph.graph import StateGraph, START, END
    from langgraph.runtime import Runtime

    def node(name):
        def invoke(state: BriefingState, runtime: Runtime[TurnContext]) -> dict:
            return step(name, state, runtime.context)
        return invoke

    graph = StateGraph(BriefingState, context_schema=TurnContext)
    for name in ('plan', *SOURCES, 'synthesize'):
        graph.add_node(name, node(name))
    graph.add_edge(START, 'plan')
    for source in SOURCES:
        graph.add_edge('plan', source)
    graph.add_edge(list(SOURCES), 'synthesize')  # barrier: wait for all source nodes
    graph.add_edge('synthesize', END)
    return graph.compile()


def run_briefing(state, runtime):
    from langsmith import tracing_context
    try:
        zone = ZoneInfo(state.get('timezone_name') or 'UTC')
    except (KeyError, ValueError):
        zone = ZoneInfo('UTC')
    now = datetime.now(zone)
    initial = {'day': now.date().isoformat(), 'as_of': now.isoformat(timespec='seconds'), 'timezone_name': zone.key,
               'question': state['text'], 'hint': state.get('hint'), 'previous_repository': state.get('previous_repository'),
               'preferred_repository': state.get('preferred_repository'), 'findings': []}
    with tracing_context(enabled=False):
        out = briefing_graph().invoke(initial, context=runtime, config={'recursion_limit': 8, 'max_concurrency': 4})
    return out['result']
