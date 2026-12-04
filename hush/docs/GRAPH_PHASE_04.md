# Phase 4 - Durable task state and continuation

## Product outcome

HUSH retains the current external task independently of the last assistant message. For example, an empty sender search remains a valid search. Asking for another page when there is none does not discard its criteria. A subsequent summary refers to the original search, and the user receives an honest empty-result response if it still has no matches. Pending connection requests and approved-write proposals have a durable, server-owned wait/resume boundary. Nothing is sent merely because a graph has resumed.

Phase 4 is an architectural change to the normal conversation flow, not a separate user mode. The UI, provider integrations, memory engine, conversation history and existing approval mechanism are retained.

## Responsibilities and data boundaries

- Long-term knowledge: existing project-scoped facts, sources and embeddings.
- Conversation: existing authorized chat messages, result cards, action proposals and receipts.
- Task lifecycle: one current task pointer per conversation in the owned project registry. The pointer refers to a validated assistant message containing a query or action, not to arbitrary model text.
- LangGraph checkpoints: a dedicated durable continuation graph for connection and approval waits. Only opaque checkpoint IDs, message IDs, wait kind and validated decisions are serialized. Full conversation and investigation graph state remains transient; no private result cards, memory content, OAuth tokens, cursors or drafts are copied into the checkpoint store. Existing conversation history can contain private provider results and user text, and remains subject to its existing authorization and deletion policies.

The latest assistant message and the task anchor are separate pointers. A failed or exhausted pagination attempt updates the task's latest response but does not erase a valid search anchor. A new independent task supersedes the previous task. A non-task conversation ends the current focus. This is not a multi-task queue; users must start a new task if an old pending card is superseded.

## Architecture

```
backend/source/
  dal/repositories/workflow_repository.py
  service/
    workflows/
      lifecycle.py       # provider-independent state transitions
      service.py         # transactional chat/task commit, scoped continuation
      checkpoints.py     # official PostgreSQL saver, pure wait/resume graph
    conversation/references.py
    agents/
      graph.py
      nodes.py
      state.py
      relevance.py       # explicit verification relevance review
      request_policy.py
    projects/workspace.py
backend/migrations/versions/0006_workflow_tasks.py
scripts/setup_workflows.py
scripts/maintain_workflows.py
```

The conversation graph loads the current task's anchor into authorized runtime context, resolves the current objective and executes existing services. The workspace writes the turn and its task pointer in the same application transaction. When the committed result requires authorization or approval, the workflow service creates a durable continuation gate. The gate is deliberately pure and has no provider access.

```
Validated request -> authorized task/context -> graph -> existing services
  -> commit chat turn + task pointer
  -> completed / empty / partial / failed
  OR
  -> durable interrupt: waiting_connection / waiting_approval
  -> explicit user action -> server verifies latest card and task ownership
  -> Command(resume=decision) -> validate saved decision
  -> existing permission checks + scoped read or approved action service
  -> persist outcome and retire the wait checkpoint
```

The checkpoint gate uses the official `StateGraph` and `PostgresSaver` APIs, `interrupt()`, `Command(resume=...)` and synchronous checkpoint durability. The server generates an opaque thread ID per wait; the client and model cannot choose it. On resumption a fresh saver and graph load the state. A replay of the same committed decision is accepted at the gate, while a conflicting decision is rejected. A successful gate never authorizes an external write by itself. The action service still validates the immutable proposal, connection, expiry and atomic execution claim. Cancellation is allowed without executing a write even if the checkpoint is unavailable.

If a process crashes between the chat/task transaction and creation of the wait checkpoint, the committed pending card remains authoritative. On an explicit later click, the gate can be initialized from that exact current card. There is no automatic send or automatic retry of uncertain provider outcomes. On OAuth completion the original scoped request is invoked again; this is not arbitrary mid-node replay of the full conversation graph. Briefing collection may run again. Generic clarification interrupts and multi-step execution recovery are future work.

## Database design

Alembic revision `0006_workflow_tasks` adds two application-managed tables in `HUSH_DB_NAMESPACE`:

| Table | Purpose |
|---|---|
| `workflow_tasks` | One active task per project/conversation; opaque task ID, kind, source, status, anchor and latest assistant message IDs, optional checkpoint ID, timestamps |
| `workflow_checkpoint_gc` | Retired opaque checkpoint thread IDs queued for cleanup |

The task table references the existing project registry with cascading project deletion. The repository validates the exact project schema. Chat deletion, clear/reset and applicable memory redaction remove affected pointers in the same application transaction. The trigger queues retired checkpoints. The library owns its separate checkpoint tables, created by the explicit setup command, not by a request handler. `maintain_workflows` calls the public saver `delete_thread` API; schedule it regularly for production. Until maintenance runs, retired checkpoints contain only opaque IDs and decisions and are no longer usable through the application. Backup retention and physical erasure are deployment responsibilities.

## Installation / upgrade

Back up your existing source and database; use a disposable Neon branch for migration verification first. Keep your existing `.env`, encryption keys, and `.venv`. No new OAuth scopes or provider client credentials are needed.

The saver requires a direct PostgreSQL connection (session-scoped schema and saver migrations). If `DATABASE_URL` is a Neon transaction-pooler URL (hostname contains `-pooler`), set `CHECKPOINT_DATABASE_URL` in `.env` to the direct non-pooled URL for the same branch, database and registry namespace. Copy it from the Neon Connect dialog with pooling disabled. Leave `DATABASE_URL` unchanged. If it already uses a direct URL the additional variable is optional. Never publish connection strings.

```powershell
python -m pip install --upgrade -r requirements-agents.txt
python -m pip check
python -m alembic upgrade head
python -m scripts.setup_workflows
python -m uvicorn backend.main:app --reload
```

The setup command is safe to rerun. It initializes the saver tables under the existing namespace and verifies readiness. Backend startup checks storage readiness. Run the frontend as usual (`cd ui`, `npm run dev`).

Regular maintenance:

```powershell
python -m scripts.maintain_workflows
```

The command processes a bounded batch; rerun or schedule periodic execution for ongoing cleanup. The current implementation uses a short-lived direct connection per gate operation. Connection pooling, worker concurrency and retention policies require production load verification.

## Evidence relevance and result states

Empty provider results, partial results, failed queries and exhausted pagination are different outcomes. A continuation uses the validated original query and the same account binding. Dated continuations also validate the timezone. Legacy result cards without the binding must be searched again. A read of zero messages must not be replaced by a broad inbox query. Contextual actions still resolve only unambiguous conversation references; there is no account-wide address book.

Explicit memory verification now has a bounded relevance review after citation/source validation. The review sees the user's question, proposed answer and only the cited authorized memory records. It returns a strict supported/partial/irrelevant/insufficient verdict. If evidence is inadequate, a remaining investigation round may seek better evidence; otherwise the assistant reports the limitation. A personal goal is not a project decision. This is a model-based check, not a mathematical guarantee; the model can still make a mistake. The extra review costs an additional model call, and a replan can add latency. Gmail and Calendar data continue to stay outside external model prompts. The briefing still uses local deterministic rankings rather than full semantic personalization.

## Acceptance tests

1. In the same chat, search for a sender whose mailbox results are empty. Ask `Next page.` and then `Summarise them in 3 lines.` The valid search anchor remains, and a summary of an empty search is honest about the absence of matching results. If there are matching messages, verify the same sender scope instead. Compare to Gmail search directly; sent mail is not received mail.
2. Ask to prepare a harmless email draft to an address you control. Do not approve yet. Stop and restart the backend, reload the same conversation, and approve or cancel the same current card. Complete the test within the existing 15-minute approval expiry. A cancellation never sends; if approved, check Gmail Sent and the actual provider receipt. Check terminal `[HUSH WORKFLOW] paused` and `resumed`, and existing action outcome logs. Do not retry an uncertain send blindly.
3. For an enabled but disconnected provider, initiate a read, authorize via the existing popup, and continue. Verify the current request resumes only when permissions are valid. A missing provider configuration is not authorization success.
4. Ask to investigate previous project decisions and verify original evidence when the selected project contains only a career goal. Expect an honest limitation rather than mislabeling the career aspiration as a project decision. Inspect `[HUSH EVIDENCE]` verdict logs. Actual model outcomes vary.
5. Verify that unrelated chats and users cannot resume the same task or retrieve its anchor. Delete a disposable conversation and run maintenance; verify the retired wait is gone.

## Verification commands

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_graph_nodes.py tests/test_phase02_nodes.py tests/test_phase03_context.py tests/test_phase04_lifecycle.py
python -m pytest -q tests/test_graph_runtime.py tests/test_phase02_runtime.py tests/test_phase03_runtime.py tests/test_phase04_runtime.py
```

Database integration tests require `HUSH_TEST_DATABASE_URL` for a disposable test database/branch and, if pooled, `HUSH_TEST_CHECKPOINT_DATABASE_URL` for its direct URL. Do not point these at a live workspace database. The tests create and remove isolated test schemas. Use a test database supporting pgvector and the required schema permissions.

Release verification: 65 focused node/policy/lifecycle tests passed. 291 tests passed and 182 skipped in the broader offline node-level regression run using a temporary test harness, not the compiled LangGraph runtime. The harness is not included in the source package. The package registry did not supply LangGraph dependencies in the build environment; actual runtime, checkpoint migration, live authorization, restart/resume, frontend browser and production concurrency/load checks remain pending. No production database or account was accessed.

## Deliberate limitations and next milestone

- One current task per conversation, not a multi-task inbox or autonomous planner.
- Only connection and approval wait boundaries are checkpointed. Full reasoning and tool loops remain transient; missing-input dialogue is not yet a durable graph interrupt.
- No guarantee of exactly-once provider delivery after an ambiguous network or process failure. Existing atomic action claim remains in force; an executing/unknown action may require reconciliation.
- No automatic cleanup scheduler; deployment must schedule maintenance. No production pool/load testing yet.
- No changes to the Calendar configuration requirement, account-level lock conflicts, full email-body access or semantic analysis of private provider data.

Phase 5 should focus on the generic action execution lifecycle, recovery and reconciliation before expanding the number of write integrations.
