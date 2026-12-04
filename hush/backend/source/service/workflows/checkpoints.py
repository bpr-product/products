"""Durable LangGraph continuation gate using the official PostgreSQL saver.

Only opaque server-generated IDs and a validated decision enter this graph.
The actual proposal and authorization live in the application DB. A checkpoint
is never an authorization grant, and this graph never performs external writes.
"""
from contextlib import contextmanager
from typing import Literal, TypedDict
import re
from sqlalchemy.engine import make_url
from backend.source.utils import config
from backend.source.service.workflows.lifecycle import WAIT_CONNECTION, WAIT_APPROVAL


class CheckpointError(RuntimeError):
    pass


class GateState(TypedDict, total=False):
    checkpoint_id: str
    message_id: int
    kind: Literal['waiting_connection', 'waiting_approval']
    decision: Literal['continue', 'approve', 'cancel']


def allowed_decision(kind, decision):
    return (kind == WAIT_CONNECTION and decision == 'continue') or (kind == WAIT_APPROVAL and decision in ('approve', 'cancel'))


def gate_graph(saver):
    from langgraph.graph import StateGraph, START, END
    from langgraph.types import interrupt

    def await_decision(state: GateState):
        # On resume LangGraph re-enters this node. Nothing before interrupt has
        # side effects, and nothing here reads private application data.
        decision = interrupt({'kind': state['kind'], 'message_id': state['message_id']})
        if not isinstance(decision, str) or not allowed_decision(state['kind'], decision):
            raise CheckpointError('Invalid workflow decision.')
        return {'decision': decision}

    graph = StateGraph(GateState)
    graph.add_node('await_decision', await_decision)
    graph.add_edge(START, 'await_decision')
    graph.add_edge('await_decision', END)
    return graph.compile(checkpointer=saver)


def checkpoint_url():
    raw = config.CHECKPOINT_DATABASE_URL or config.DATABASE_URL
    url = make_url(raw)
    if url.drivername not in ('postgres', 'postgresql', 'postgresql+psycopg', 'postgresql+psycopg2'):
        raise CheckpointError('A direct PostgreSQL checkpoint connection is required.')
    # The saver uses session-scoped search_path and its own migration pipeline.
    # Neon transaction pooler connections cannot safely provide that scope.
    if '-pooler' in (url.host or ''):
        raise CheckpointError('Set CHECKPOINT_DATABASE_URL to the direct (non-pooled) connection for the same database branch.')
    return url.set(drivername='postgresql').render_as_string(hide_password=False)


@contextmanager
def saver_connection(namespace):
    from psycopg import connect, sql
    from psycopg.rows import dict_row
    from langgraph.checkpoint.postgres import PostgresSaver
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    namespace = config.namespace(namespace)
    with connect(checkpoint_url(), autocommit=True, row_factory=dict_row, prepare_threshold=0, connect_timeout=10) as conn:
        conn.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(namespace)))
        if conn.execute('SELECT current_schema() AS name').fetchone()['name'] != namespace:
            raise CheckpointError('Checkpoint database namespace does not exist.')
        yield conn, PostgresSaver(conn, serde=JsonPlusSerializer(allowed_msgpack_modules=[]))


def setup(namespace):
    """Explicit deploy-time setup, not DDL inside a user request."""
    with saver_connection(namespace) as (conn, saver):
        # Check that the application migration was run on this database first.
        conn.execute('SELECT task_id FROM workflow_tasks LIMIT 0')
        conn.execute('SELECT pg_advisory_lock(hashtext(%s))', ('hush-checkpoint-setup:' + namespace,))
        try:
            saver.setup()
        finally:
            conn.execute('SELECT pg_advisory_unlock(hashtext(%s))', ('hush-checkpoint-setup:' + namespace,))


def check_ready(namespace):
    with saver_connection(namespace) as (conn, _):
        conn.execute('SELECT task_id FROM workflow_tasks LIMIT 0')
        for name in ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes'):
            if not conn.execute('SELECT to_regclass(%s) AS name', (namespace + '.' + name,)).fetchone()['name']:
                raise CheckpointError('Run python -m scripts.setup_workflows after the database migration.')


class CheckpointStore:
    def __init__(self, namespace):
        self.namespace = config.namespace(namespace)

    @staticmethod
    def _initial(task):
        thread = task.get('checkpoint_id')
        if not isinstance(thread, str) or not re.fullmatch(r'[0-9a-f]{32}', thread) or task.get('status') not in (WAIT_CONNECTION, WAIT_APPROVAL) or type(task.get('latest_message_id')) is not int:
            raise CheckpointError('This workflow is not waiting for input.')
        return {'checkpoint_id': thread, 'message_id': task['latest_message_id'], 'kind': task['status']}

    @staticmethod
    def _operate(graph, initial, decision=None):
        from langgraph.types import Command
        from langsmith import tracing_context
        cfg = {'configurable': {'thread_id': initial['checkpoint_id']}, 'recursion_limit': 6}
        with tracing_context(enabled=False):
            snap = graph.get_state(cfg)
            if not snap.values:
                graph.invoke(initial, config=cfg, durability='sync')
                snap = graph.get_state(cfg)
            if any(snap.values.get(k) != v for k, v in initial.items()):
                raise CheckpointError('Checkpoint identity does not match the current task.')
            # A crash may have saved the input checkpoint before the pure
            # wait node reached interrupt(). Resume that node, not a side effect.
            if snap.next and not any(t.interrupts for t in snap.tasks):
                graph.invoke(None, config=cfg, durability='sync')
                snap = graph.get_state(cfg)
            if decision is None:
                if not snap.next and not snap.values.get('decision'):
                    raise CheckpointError('The workflow is not paused.')
                return
            if not allowed_decision(initial['kind'], decision):
                raise CheckpointError('Invalid workflow decision.')
            if snap.next:
                graph.invoke(Command(resume=decision), config=cfg, durability='sync')
                snap = graph.get_state(cfg)
            # If the process stopped after committing the gate, only the exact
            # same decision may be replayed. The action service still must claim
            # and authorize the underlying proposal before sending anything.
            if snap.next or snap.values.get('decision') != decision:
                raise CheckpointError('The workflow decision could not be resumed.')

    def _run(self, task, decision=None):
        initial = self._initial(task)
        try:
            with saver_connection(self.namespace) as (conn, saver):
                # Protect against a checkpoint URL pointing at a different branch
                # and retired or forged checkpoint IDs. No client supplies a thread.
                row = conn.execute('SELECT status,latest_message_id FROM workflow_tasks WHERE checkpoint_id=%s', (initial['checkpoint_id'],)).fetchone()
                if not row or row['status'] != initial['kind'] or row['latest_message_id'] != initial['message_id']:
                    raise CheckpointError('The pending task is no longer current.')
                self._operate(gate_graph(saver), initial, decision)
            print('[HUSH WORKFLOW] ' + ('resumed' if decision else 'paused'), {'kind': initial['kind']}, flush=True)
        except CheckpointError:
            raise
        except Exception as exc:
            print('[HUSH WORKFLOW] checkpoint_unavailable', type(exc).__name__, flush=True)
            raise CheckpointError('Could not save or resume the task. Try again. No action was executed.') from None

    def pause(self, task):
        self._run(task)

    def resume(self, task, decision):
        self._run(task, decision)


def collect_retired(namespace, limit=100):
    """Bounded idempotent cleanup via the saver API; only retired opaque IDs."""
    with saver_connection(namespace) as (conn, saver):
        ids = conn.execute('SELECT thread_id FROM workflow_checkpoint_gc ORDER BY queued_at LIMIT %s', (max(1, min(1000, int(limit))),)).fetchall()
        for row in ids:
            thread = row['thread_id']
            # Never remove an active checkpoint even if metadata were inconsistent.
            if conn.execute('SELECT 1 FROM workflow_tasks WHERE checkpoint_id=%s', (thread,)).fetchone():
                continue
            saver.delete_thread(thread)
            conn.execute('DELETE FROM workflow_checkpoint_gc WHERE thread_id=%s', (thread,))
        return len(ids)
