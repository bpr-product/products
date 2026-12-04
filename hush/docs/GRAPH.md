# Conversation orchestration — LangGraph phase 1

> Earlier baseline documentation. For the current search, context and investigation behavior, see [Phase 3](GRAPH_PHASE_03.md).

This document describes the Phase 1 baseline. For the investigation loop and parallel briefing added in Phase 2, see [Phase 2](GRAPH_PHASE_02.md).

## Objective and scope

HUSH remains a personal assistant with a single chat composer. Replace the manual conversation dispatcher with a real LangGraph StateGraph, without changing the UI, external authorization, memory semantics or approved action endpoints. This is the first orchestration milestone, not a claim of complete agent autonomy.

Baseline: HUSH_Email_Actions.zip. Existing user accounts, project ownership, Gmail/Calendar/GitHub connections, RAG, memory history, Forget, and approved email actions remain. The older explicit tell/ask/investigate API modes are retained for compatibility; the normal UI uses auto.

## Architecture

```
FastAPI (session, project ownership, per-user lock)
  -> Workspace.send (validate, replay completed request ID)
  -> compiled StateGraph.invoke(state, context=runtime)
       START -> load_context -> understand
          remember -> respond
          forget -> respond
          lookup -> respond
          investigate -> resolve_connections -> investigate | respond | lookup
          action -> prepare_action -> respond
          conversation/restricted -> respond
       respond -> END
  -> atomic conversation pair append -> API response
```

- `agents/state.py`: typed transient state and separate request-local runtime dependencies. No database connection, token or service object is a state field.
- `agents/graph.py`: shared compiled graph, named nodes, conditional edges, bounded execution, terminal metadata and invocation. LangSmith tracing is explicitly disabled around the invocation to avoid exporting private workflow state.
- `agents/nodes.py`: thin workflow adapters around existing services; no new provider API implementation.
- `projects/workspace.py`: request validation, existing ownership boundary, completed-turn replay, invocation and persistence. No duplicate manual dispatcher or runtime fallback.
- `dal/repositories/chat_repository.py`: both chat rows committed together. The memory mutation and chat write still have separate transaction boundaries; this is not crash-safe exactly-once execution.
- `utils/metrics.py`: request-local usage meter rebound during node execution.

The graph is compiled once per process under normal app startup. Each invocation has its own context and state. Nodes run sequentially; no fan-out, parallel tools or persistent graph checkpoints yet. The existing investigation service retains its bounded internal tool loop. It is not a LangGraph tool loop in this phase.

The LLM supplies a validated intent decision; Python maps that decision to allowed graph routes. LangGraph executes edges and merges partial state updates. Backend services enforce resource authorization, validation, evidence and mutation rules. Explicit API modes do not need intent classification.

## State and database

`TurnState` includes request text, mode, conversation context, decision, route, access resolution, reply and response payload. Nodes return partial state updates. `TurnContext` carries the already scoped workspace, memory service, chat repository, project and conversation identifiers, meter and trace ID. State is transient, never written as a graph checkpoint in phase 1. Existing PostgreSQL schemas are unchanged; no new migration or environment variable. Existing project-scoped memory is not graph state. Previous conversation rows are still used for context. Future checkpoint persistence must enforce ownership, expiry, Forget and account deletion; do not blindly persist entire state.

## Example: memory lookup

User: What database did we decide to use?

1. Workspace validates project/chat and checks completed request ID.
2. `load_context` loads recent turns and follow-up context.
3. `understand` calls the existing classifier; a possible result is `intent=lookup`.
4. The deterministic conditional edge selects `lookup`.
5. `lookup` invokes the existing RAG answer service; actual retrieval and citations are produced there.
6. `respond` passes through the existing evidence-backed result without an extra response-model call.
7. The graph finishes; Workspace atomically appends the user and assistant rows.

If the request instead asks for GitHub activity, `resolve_connections` checks the signed-in user's authorized repository. Without access, it routes to a connection card; it never invokes the live tool. Existing popup OAuth completion resumes via the existing endpoint, which invokes a new graph with server-validated continuation data. This is not yet `interrupt()` or `Command(resume=...)`.

Email preparation similarly returns an existing approval card. Actual sending remains in the existing authenticated action endpoint. Context-aware recipient resolution and any live send failure remain unresolved; this phase does not claim to fix them.

## Local setup (Windows)

Retain the existing .env, virtual environment and database. Extract the complete source archive into the project root after making a backup. Stop backend and UI before replacing code.

```powershell
python -m pip install -r requirements-agents.txt
python -m pip install -r requirements-dev.txt
python -c "from backend.source.service.agents.graph import conversation_graph; print(conversation_graph().get_graph().draw_mermaid())"
python -m pytest -q tests/test_graph_nodes.py tests/test_graph_runtime.py
python -m pytest -q
python -m uvicorn backend.main:app --reload
```

If an earlier release's migrations were not applied, run `python -m alembic upgrade head` on a backed-up database first. Phase 1 adds no migration. Start the UI normally in a separate terminal (`cd ui`, `npm run dev`). Missing LangGraph is a startup error, not a silent fallback to a manual dispatcher. Use Python 3.11+.

## Acceptance scenarios

Use synthetic data in a test project. Expected paths (intent is model-selected, not forced by test wording):

| Request | Expected path after understand | Check |
|---|---|---|
| Hi, how are you? | respond | Natural response, no memory write |
| We decided to use PostgreSQL. | remember -> respond | Durable fact and conversational receipt |
| Which database did we choose? | lookup -> respond | Grounded answer, no mutation |
| Check open GitHub issues. | resolve_connections -> investigate -> respond | Actual live tool logs, only authorized repo |
| Same GitHub request without connection | resolve_connections -> respond | Inline Connect, no live call |
| How many unread emails do I have? | resolve_connections -> investigate -> respond | Connected tool result |
| Send Hi to test@example.com. | prepare_action -> respond | Draft/authorization only; cancel or approve explicitly |
| Forget the test database decision. | forget -> respond | Controlled deletion; test data only |

Reopen the chat to verify history. Use a second account to test cross-user denial. Replay a completed request ID to check that it returns the saved pair. Do not repeat an uncertain external send without checking its actual outcome.

Terminal example (illustrative):

```
[HUSH GRAPH abc123] start {'mode': 'auto'}
[HUSH GRAPH abc123] node_start {'node': 'load_context'}
[HUSH GRAPH abc123] node_end {'node': 'load_context', ...}
[HUSH GRAPH abc123] node_start {'node': 'understand'}
[HUSH GRAPH abc123] node_end {'node': 'understand', 'route': 'lookup', ...}
[HUSH GRAPH abc123] node_start {'node': 'lookup'}
[HUSH GRAPH abc123] node_start {'node': 'respond'}
[HUSH GRAPH abc123] complete {'route': 'lookup', ...}
[HUSH GRAPH abc123] turn_committed
```

Logs show changed state field names, route, evidence/receipt counts, timings, model usage and failure class. They exclude raw graph state values, message contents and credentials. Existing development-only provider/agent logs are unchanged and may contain private data. Use synthetic data for learning. `complete` means graph finished; `turn_committed` means history was stored. Do not interpret either as proof that an external action executed.

## Verification report and release gates

- 21 direct node/edge/unit tests passed. Runtime test module skipped because LangGraph is unavailable in this build environment.
- 247 tests passed and 179 skipped in an explicitly separate regression run using a temporary QA-only sequential node harness instead of the graph runtime. The harness is not part of the source release; this is service/node regression coverage, not real LangGraph coverage. Skips include the runtime module and database-dependent tests.
- Seven real-runtime tests are included and must be run locally against the installed library: graph compilation, branch selection, mutation/replay, failed mutation, missing access, metrics, and concurrent request context isolation.
- Registry installation failed in this environment. No live LLM, PostgreSQL, OAuth, MCP, frontend browser or load testing was performed. No production-readiness guarantee. Dependency resolution/security audit, runtime tests, live integration tests and database isolation must pass before deployment.
- No crash recovery, graph-managed interrupt, durable checkpoint, parallel fan-out or graph-managed tool loop yet. A crash between a memory mutation and conversation commit is not covered by completed-request replay. No automatic retry of mutation nodes. Existing uncertain email delivery is not automatically retried.
- Phase 2: move the existing bounded investigation loop into a graph/subgraph without losing grounding or tool permissions. Later: contextual action parameters, durable checkpoints and interrupts, action safety and a cross-source daily briefing. Do not introduce specialist agents unless needed.

## References

- https://reference.langchain.com/python/langgraph/graph/state/StateGraph
- https://reference.langchain.com/python/langgraph/runtime/Runtime
- https://pypi.org/project/langgraph/1.0.10/
