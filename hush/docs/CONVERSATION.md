# Unified conversation

> Current release: [Personal assistant and connection lifecycle](ASSISTANT.md) describes natural response generation, bounded relevant memory and compact receipts. The original intent-routing design below remains the foundation.

## Product goal

A user describes a need in one conversation. They do not choose Remember, Ask, or Investigate. Memory receipts and source evidence remain visible; execution details do not appear in the chat interface. Integrations remain a separate permission and connection management screen.

## Request and execution flow

```mermaid
flowchart TD
    A[Conversation message] --> B[Authenticated project and chat]
    B --> C[Completed request replay check]
    C --> D[Bounded recent conversation context]
    D --> E[Intent classification using configured LLM]
    E --> F[Validate decision and safety gates]
    F --> G[Memory ingestion and reconciliation]
    F --> H[Existing evidence-backed retrieval]
    F --> I[Read-only investigation loop]
    F --> J[Explicit forget service]
    F --> K[Clarification or conversational reply]
    I --> L[Resolve selected resource if needed]
    L --> M[Revalidate permission and call MCP]
    G --> N[Persist reply and receipt]
    H --> N
    M --> N
    J --> N
    K --> N
```

The classifier proposes an enum (`remember`, `lookup`, `investigate`, `forget`, `conversation`, `clarify`, `unsupported`) and source (`memory`, `github`). `unavailable` is a safe failure state. The model does not receive repository credentials or determine account ownership. Python validates the decision and dispatches existing services. The classifier is not an agent that can directly execute arbitrary Python. Only an investigation enters the existing bounded native/LangChain tool loop. GitHub read tools remain fixed to the server-selected repository, with provider membership checked again at execution.

The existing `/p/{pid}/chats/{cid}/send` endpoint now defaults to automatic routing. The frontend sends:

```json
{"text":"What is our current deadline?","request_id":"unique-client-request"}
```

Legacy `mode` values remain accepted for backwards compatibility and existing tests. Stored response modes keep legacy transcript and evidence contracts compatible. No database migration is introduced. The repository adds a bounded recent-message query, not a new table.

## Implementation map

- `backend/source/service/agents/routing.py`: structured intent classification and deterministic safety checks.
- `backend/source/service/projects/workspace.py`: authenticated message dispatch and evidence/receipt persistence.
- `backend/source/dal/repositories/chat_repository.py`: bounded recent context and existing request replay.
- `backend/source/service/memory/ingestion.py`: separate explicit forget path; automatic saving cannot invoke erasure implicitly.
- `backend/source/service/memory/forget_scope_search.py`: validate selector boolean and IDs actually supplied to it.
- `backend/source/service/integrations/providers/github_mcp.py`: deterministic selected repository resolution; existing MCP adapter.
- `backend/source/service/agents/tools.py`: expose only appropriate read-only tools.
- `ui/src/App.tsx`, `controller.js`, `styles.css`: single composer; existing theme and account/integration experience.

## Test with an existing project

Submit these messages in the same conversation, using non-sensitive sample information:

| Message | Expected classification and effect |
| --- | --- |
| We decided to use OAuth 2.0 for authentication. | remember; existing validated extraction and receipt |
| What authentication method did we decide to use? | lookup; existing retrieval; no investigation tool round |
| Our approved budget is 100000 INR. | remember; save the fact |
| The approved budget has changed from 100000 INR to 150000 INR. | remember; reconciliation and version update |
| What was the previous budget? | lookup; version-aware evidence |
| Prepare a project briefing covering decisions, changes and commitments. | investigate; memory tools and evidence |
| Check the current open GitHub issues. | investigate/github; one selected repository or clarification |
| Compare saved deadlines with live GitHub issues and pull requests. | investigate/github; multi-round investigation |
| Forget the old test budget. | explicit forget; only the existing scoped erasure service decides targets |
| Forget everything. | clarification; no automatic blanket deletion |
| Create a GitHub issue. | unsupported; external writes are not exposed |

For GitHub, first connect and select a repository from Integrations. If more than one repository is selected, include its full owner/repository name or URL, or respond to the repository-choice prompt. To prove live retrieval, create a synthetic issue in GitHub, ask for open issues, close it at GitHub, and repeat. Use only permitted test data.

## Logs

Direct terminal output, no logging setting:

- `[HUSH ROUTER] model_request`: bounded input metadata, not raw private text.
- `[HUSH ROUTER] decision`: model proposal and validated decision.
- `[HUSH AGENT ...] tool_call`, `tool_result_payload`, `final_answer`: existing investigation execution.
- `[HUSH MCP] initialized`, `tools_discovered`, `tools/call`: actual SDK operations when connected.
- `[HUSH ROUTER] completed`: final route and usage.

No new credentials, provider settings or schema changes are required. Local agent logs can contain business data. HTTPS deployments use reduced metadata; neither provider logs nor backups are erased by the live Forget operation.

## Tradeoffs and release gates

- Routing adds one bounded model call per ordinary message. Simple lookup still bypasses the agent loop, but classification adds latency/tokens relative to manually chosen Ask. Measure this before optimizing.
- Classification accuracy is probabilistic. Questions, possible credentials and ambiguous destructive commands are guarded, but these rules are not a comprehensive DLP system. Explicit deletion still goes through existing scoped model selection and deterministic erasure/verification. A false classification can still be unhelpful. Evaluate on real examples before release.
- Compound save-plus-question requests ask for clarification rather than executing uncertain mixed mutations. Greetings/capability questions use a safe short response, not an unrestricted general assistant.
- Only one repository per investigation is supported. GitHub reads are bounded to the first page of up to ten records per tool call. No external writes, broad monitoring or multi-agent execution is added.
- Existing account locks, per-project schemas, request replay, chat storage and synchronous request processing are retained. They have not been redesigned for distributed durable job execution or crash-atomic multi-action orchestration.
- LangGraph remains the next orchestration milestone; this change supplies the routing boundary for a future StateGraph. It does not claim LangGraph has been added.
- Live model classification, PostgreSQL integration tests, real GitHub OAuth/MCP and frontend production build/browser tests must be completed locally. Offline tests inject synthetic model decisions and do not establish model accuracy or external service compatibility.
