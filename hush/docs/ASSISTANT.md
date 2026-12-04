# Personal assistant and connection lifecycle

## Objective

One conversational assistant should understand the user's message, remember durable information, answer naturally, and use authorized applications when required. Users do not choose execution modes. Memory receipts are separate from generated replies. Connections are deliberate permission grants, not agent-generated actions.

## Conversation flow

```mermaid
flowchart TD
  A[Authenticated conversation] --> B[Bounded recent dialogue]
  B --> C[Structured intent classification]
  C --> D{Validated intent}
  D -->|Personal information or goal| E[Existing memory ingestion]
  D -->|Advice or conversation| F[Natural response]
  E --> F
  D -->|Memory question| G[Existing RAG retrieval]
  D -->|External information| H[Authorized investigation]
  D -->|Explicit deletion| I[Existing forget service]
  F --> J[Persist reply and separate receipt]
  G --> J
  H --> J
  I --> J
```

The classifier recognizes names, preferences, employment history and current goals, as well as ordinary conversation and advice. It may propose a focused memory query. The Python service validates the decision and owns all mutations. The response model receives the latest message, bounded recent dialogue, relevant current/historical facts and a summary of the completed operation. It cannot execute tools or mutate data. Memory receipts are generated from the actual operation, not the model's claims. Existing memory retrieval and agent investigation routes remain in place. If the model fails, a truthful fallback is shown and already committed memory is not rolled back.

Examples (expected behavior, not captured live responses):
- `Hi, I'm Alex Morgan` -> natural greeting and save the stated name.
- `I previously worked as a data engineer` -> save employment history without treating it as current employment.
- `I want to become a product engineer` -> save aspiration as a goal and offer relevant help.
- `What should I focus on next?` -> use recent dialogue and relevant career memories; provide practical recommendations.
- `What career goal did I mention?` -> existing evidence-backed memory retrieval.
- `How many unread emails do I have?` -> authorize Gmail if necessary, then execute the existing read-only tool.

Context is scoped to the authenticated user's current project, including its saved facts across chats. This is not yet global cross-project personal memory. Previously misclassified messages are not automatically reprocessed into memories. Recent context is bounded to ten turns and a token budget, excludes private integration cards and investigation results, and filters recognizable secret patterns. Memory references and prior message dependencies are persisted for conservative Forget redaction, including downstream dependent responses. This filtering is not a universal PII or secret detector. User-provided conversation and relevant memory can be sent to the configured LLM, so provider data handling still matters. Email and calendar result cards remain outside response-generation context. No generated HTML is inserted into the UI.

## Authorization lifecycle

```mermaid
sequenceDiagram
  participant U as User / workspace
  participant A as HUSH API
  participant P as Authorization popup
  participant G as Provider
  participant D as PostgreSQL
  U->>P: Open separate window on click
  U->>A: Begin connection
  A->>D: Store session-bound expiring request
  A-->>U: Authorization URL and attempt ID
  U->>P: Navigate to provider
  P->>G: Sign in and grant consent
  G->>A: OAuth callback
  A->>D: Claim state once; save encrypted credentials and outcome
  A-->>P: Result page; close window
  loop While pending
    U->>A: Check exact authorization attempt
    A-->>U: Verified status
  end
  U->>A: Resume original conversation action
  A-->>U: Revalidate and execute original permitted read
```

The shared popup controller serves both integration settings and inline conversation cards. It opens synchronously in the click handler, validates the provider destination, detaches the opener, renders a spinner and provides cancellation. It never stores OAuth tokens, state or pending questions in browser storage. The parent trusts only the authenticated status endpoint, not the popup URL or a cross-window message. The callback result page attempts to close itself. The server records `pending`, `processing`, `connected`, `failed` and `cancelled` outcomes; expiry is computed from the request lifetime. Status reads and cancellation are scoped to the originating user/session/provider. OAuth state is claimed once and its PKCE verifier is cleared. Successful connection and completion status are committed together. The original question is resumed through the existing authorization and ownership checks, only if it is still the applicable action in the current conversation. If it has been superseded or the user has navigated away, the workspace is not hijacked.

Browsers can open a new tab instead of a popup, refuse a popup or sever its window reference through cross-origin isolation. A closed reference alone cannot safely establish cancellation. Explicit Cancel and a bounded wait handle that case; browser-controlled windows may need manual closure. If the connection succeeds but resuming fails, Continue retries without asking for consent again. This workflow applies to connected applications, not the separate Google account sign-in flow.

## Implementation map

| File/module | Responsibility |
|---|---|
| `backend/source/service/agents/routing.py` | Intent and memory-query selection, decision validation |
| `backend/source/service/conversation/context.py` | Bounded safe conversation context and dependencies |
| `backend/source/service/conversation/reply.py` | Natural response generation with relevant project memory |
| `backend/source/service/projects/workspace.py` | Orchestration, verified writes, evidence and reply persistence |
| `backend/source/dal/repositories/memory_repository.py` | Memory operations and dependent transcript redaction |
| `backend/source/dal/repositories/connection_repository.py` | Authorization lifecycle and stored connections |
| `backend/source/service/integrations/service.py` | Provider authorization and permission enforcement |
| `backend/source/api/integrations.py` | Begin, status, cancel, OAuth callback and result page |
| `ui/src/features/integrations/authorization.js` | Shared popup, loading, polling, retry and cancellation |
| `ui/src/features/conversation/messages.js` | Safe response rendering, compact memory receipt and evidence |
| `ui/src/controller.js`, `ui/src/styles.css` | Existing conversation UX integration and responsive styles |

## Database and setup

Migration `0005_authorization_status` adds a constrained status field to the existing `authorization_requests` table. Unfinished pre-upgrade authorization requests are cancelled and their verifiers cleared. Existing connected accounts, encrypted credentials, users and project data are preserved. No new provider credentials or configuration variables are needed. Stop both services and back up the source and database (preferably verify on a disposable Neon branch). Extract the source ZIP at the project root, retaining the existing `.env`, encryption keys and `.venv`. Run:

```powershell
python -m alembic upgrade head
python -m uvicorn backend.main:app --reload
```

In another terminal:

```powershell
cd ui
npm run dev
```

Keep the original registered redirect URIs. If dependencies are not already installed, use `python -m pip install -r requirements-agents.txt` and `npm install` in `ui`.

## Verification

Executed `python -m pytest -q`: 204 offline tests passed; 177 PostgreSQL-dependent tests skipped. New offline tests cover the assistant context and response contract, persistence/routing behavior, authorization attempt security and callback response; two new database tests await a disposable test database. Python compilation and JavaScript syntax checks passed. Package installation was blocked by registry DNS failure. A Chromium fixture was attempted, but navigation to the local test page returned `ERR_BLOCKED_BY_ADMINISTRATOR`. Consequently the full frontend build, browser interaction and visual QA, live LLM behavior, migration, real provider OAuth and tool execution remain unverified. Do not represent this release as production-certified.

Local acceptance tests:
1. Start a test conversation. Introduce yourself, state past experience and a career aspiration. Expect natural replies and independent compact memory receipts where applicable.
2. Ask for career advice and then ask what career goal you mentioned, including from another conversation in the same project. Check accuracy and evidence. Verify previous misclassified facts by restating them if necessary.
3. Use an unconnected test provider/account. Ask about unread mail or meetings. Click Connect, check the main workspace remains in place and the button shows progress. Grant consent; check popup closure, original question resume and real tool result.
4. Cancel or deny consent, block popups, and retry. Switch conversations while a popup is open and ensure the old request does not hijack the current conversation. Verify connection and cancellation are isolated between two users.
5. Test memory Forget with dependent replies, login, GitHub repository access and ordinary retrieval as regression checks.

## Trade-offs and next milestone

The separate response model adds latency (typically classification plus reply, and memory extraction when a write is required); additional retrieval may be required. No streaming or durable generalized agent checkpointing is introduced in this release. Existing synchronous orchestration, project schema isolation and provider access limitations remain. Measure latency and run live security/integration and load tests before production. Once the live behavior is confirmed, move the real conversation and authorization workflow into LangGraph rather than adding unrelated features.
