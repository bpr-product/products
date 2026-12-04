# HUSH — LangGraph phase 2

> Earlier baseline documentation. For the current search, context and investigation behavior, see [Phase 3](GRAPH_PHASE_03.md).

## Product objective

A user should not open four apps and manually assemble a daily overview. They can ask in the existing conversation: "What is important for me today?" HUSH checks the current project's saved commitments, connected primary calendar, Gmail unread inbox and one authorized GitHub repository. It returns a combined briefing and conservative next steps, including what could not be verified. This is the first cross-source daily overview in HUSH, not an arbitrary multi-agent planner. Existing read-only investigations now use actual graph-controlled model/tool rounds as well.

Baseline: `HUSH_LangGraph_Phase_01.zip`. No new DB migration, dependencies, environment variables, scopes or user-facing developer modes. Existing accounts, memory, integration adapters, OAuth popups and approved email action endpoints are retained. All three compiled graphs are initialized at normal application startup. There is no manual fallback when LangGraph is missing.

## Architecture

```
FastAPI -> authorized Workspace.send -> conversation_graph
  load_context -> understand -> conditional route
    remember / forget / lookup / conversation / action (existing services)
    investigate -> resolve_connections -> investigate
      investigation_graph: initialize -> select
        select -> execute -> evaluate -> select   (loop)
        select -> finalize -> END                 (answer)
        any validated failure/stop -> END         (bounded partial result)
    briefing -> briefing_graph
      plan -> [memory, calendar, gmail, github] (independent branches)
           -> synthesize (join) -> END
  respond -> END -> append user/assistant pair
```

`investigation_graph.py` orchestrates individual model, tool and evaluation steps. `investigation_state.py` defines the transient data. `ask_agent.py` contains the validated step implementations, existing native/LangChain transport adapter selection and result policy. `run_tool_ask` remains the public service entry point, but no longer contains the model/tool round loop. Only one validated batch is executed in the execute node. `briefing/` contains the typed task/finding contract, graph, collectors and local synthesis. `nodes.py` shares account/repository scope resolution between existing single-source requests and briefing. `MemoryRepository.recorded_commitments()` performs the bounded SQL read; the database schema is unchanged.

## Investigation loop: actual mechanics

For "Check memory 7 and verify its source", the existing intent classifier selects investigate. The investigation initialize node constructs a bounded, read-only tool set and prompt. Select makes exactly one model request and validates the complete returned batch against the available tool schemas before executing anything. Execute runs only the approved read tools, retains evidence, appends matching tool call IDs and increments the attempted-call counter. Evaluate decides whether the private source results suffice, the soft time budget is reached, or another selection round is necessary. If the model returns a final answer without tools, finalize validates its references and reports missing evidence. No unrestricted tool names, user IDs or provider credentials come from the model.

Limits: at most four tool-selection rounds and one final-only model round, six attempted calls, at most four calls in a batch, 90-second soft elapsed budget, and graph recursion limit 24. Individual provider requests have their own existing timeouts. The soft elapsed budget is checked between operations, not a hard cancellation deadline. Duplicate calls do not re-execute. Existing native Gemini metadata replay and optional LangChain session adapter are preserved. LangChain session objects live in invocation-local runtime dependencies, not state. A full cross-provider write/action plan is not included.

## Daily briefing: actual mechanics

1. The LLM classifier recognizes a general daily overview as `intent=investigate, source=briefing`. Narrow, single-source questions retain their existing routes. The first briefing is deliberately limited to today plus the current unread backlog and saved commitments; it is not a generic parser for arbitrary date ranges or source combinations.
2. `plan` lists the signed-in user's existing connections and resolves each provider independently. GitHub uses existing approved repository resolution/selection rules, including a sole verified resource when applicable. Missing, expired or ambiguous connections are marked blocked, not empty. No new authorization is granted by the graph.
3. The graph schedules four source nodes in the same superstep, with `max_concurrency=4`. Each returns a single-element findings list. No branch writes another branch's state. Only the memory branch queries the project memory repository. GitHub's issue and PR reads inside its branch remain sequential. Provider authorization is checked again at tool execution.
4. `findings: Annotated[list[Finding], operator.add]` is the reducer that merges each branch's independent update. `add_edge(list(SOURCES), 'synthesize')` waits for all source nodes. Synthesis explicitly orders the results, independent of completion order.
5. Local synthesis formats a concise overview, citations and recommended reviews, with a disclosure of missing data. It does not ask an external LLM to analyze fetched Google data. The user prompt and prior eligible chat text can still go to the configured LLM for classification. Retrieved Gmail and Calendar records and digests are excluded from model transcripts and from graph trace logs. They are stored in the resulting conversation as before, not inserted into structured long-term memory. The existing account security, conversation UI, source links and Forget dependencies remain in use.
6. An unavailable source gets at most one appropriate connection/retry card (prioritizing actionable connect/reconnect/select choices over an unavailable integration). Other sources still display. Continuing the request runs a fresh briefing through the existing authenticated resume endpoint; it does not resume a persisted graph checkpoint. No emails are sent and no calendar/GitHub records are written.

## Data scope and limitations

| Source | Actual coverage |
|---|---|
| Memory | Up to 12 active non-sensitive, non-imported PLAN/TODO facts with dates up to 14 days ahead (including overdue), or no date. Ordered by date. Completion is not verified. Retain dependencies on all included candidates. |
| Calendar | Primary calendar for current local day, existing adapter's up-to-30 events, with a next/in-progress timed event if available. All-day events and exact returned count can be shown; this is not a complete cross-calendar agenda. |
| Gmail | Unread inbox, including backlog, using existing local preview digest (up to 30 previews, subject/sender grouping, up to four summary lines). Count comes from Gmail's inbox label when returned. No full email-body understanding or claim of urgency. |
| GitHub | Open issues and open PRs for one authorized repo, each first page/up to 10 rows. Counts are returned-page counts, not repo-wide totals. Up to two titles per type plus verified source references. Not an assignment/urgency detector. |

The ranking is a deterministic, conservative ordering of calendar commitments, saved due work, unread review and open repository work. It does not infer relationships between private emails and meetings. Arbitrary multi-source planning, semantic mailbox analysis, schedule conflict detection, contextual action parameters, LangGraph interrupts/checkpoints, crash-safe sends and proactive scheduling remain later phases. The existing email recipient/delivery issues have not been resolved in this phase.

The briefing subgraph state is transient. No service instances, plaintext credentials or DB handles are persisted in graph state. Results are stored through the existing chat persistence contract (with `briefing_sources` and `external_request=briefing`). There are no provider-specific workflow tables or redundant new schema. Project memory remains project-scoped. For future durable state, explicitly design tenant ownership, retention, Forget, checkpoint encryption and deletion before adding persistence. Existing per-account advisory lock still serializes request/mutation lifecycle across processes. The new fan-out is bounded per request; provider and DB capacity still require actual production load tests.

## Run and verify on Windows

Stop both processes and back up your code and database. Extract the complete release to your HUSH root, retaining `.env`, `.venv` and existing database. Use a test Neon branch when available. No migration is required if the prior release's migrations were applied.

```powershell
python -m pip install -r requirements-agents.txt
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_graph_nodes.py tests/test_graph_runtime.py tests/test_phase02_nodes.py tests/test_phase02_runtime.py
python -c "from backend.source.service.agents.investigation_graph import investigation_graph; print(investigation_graph().get_graph().draw_mermaid())"
python -c "from backend.source.service.agents.briefing.graph import briefing_graph; print(briefing_graph().get_graph().draw_mermaid())"
python -m uvicorn backend.main:app --reload
```

Separate terminal:

```powershell
cd ui
npm run dev
```

Try:
- "What is important for me today?" Expect a combined overview, sources and suggested reviews, not four separate queries. Verify date, next calendar event, counts, memory and GitHub source links in the actual applications. No invented zeroes for missing sources.
- "Give me my daily briefing." Try with one disconnected source; available data must remain. Connect the missing app and see the original question run again. Try multiple selected repositories: no arbitrary repo choice.
- "Investigate our budget decision and verify the original evidence." Expect selection, execution, evaluation and possibly another selection, followed by a cited answer; exact rounds depend on the model.
- "How many unread emails do I have?" Expect only the existing Gmail read flow. "What is my career goal?" Expect normal retrieval, not a daily briefing.

Terminal prefixes `[HUSH GRAPH <run>]`, `[HUSH INVESTIGATION <run>]`, `[HUSH BRIEFING <run>]` show node names, update keys and durations. For the new briefing, source starts should precede completion of all branches; join executes once. No model-provider export of retrieved Google data. Existing non-private investigation development logs retain their prior detailed behavior; do not post real private logs publicly. LangSmith tracing is disabled on graph invocations.

## Release verification

- 39 direct node/edge tests passed (21 existing + 18 new).
- Broader offline regression using a temporary sequential node QA harness: 265 passed, 180 skipped. The harness exercised step functions, not the actual LangGraph executor. It is NOT included in the package or used at runtime.
- Python compile checks passed.
- Real LangGraph runtime test modules skipped (dependency unavailable in this environment; pip could not find a matching distribution). Included runtime tests cover loop execution, a four-worker barrier proving actual parallel fan-out, and the normal conversation persistence contract. Run them locally; do not interpret skipped as passed.
- No real credentials/database/provider calls, frontend build, browser UI tests, latency benchmark or production load/security acceptance completed here. The UI source is unchanged. The graph topology, latency and live integration correctness must be verified before claiming production readiness.
