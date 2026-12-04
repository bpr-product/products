# HUSH

HUSH is an independent personal assistant with long-term memory and connected application tools. Store facts and decisions, update them over time, ask evidence-backed questions, and forget information from the live application store. Projects isolate their conversations and memory.

This release adds self-service accounts, email verification and recovery, Google sign-in, account settings, and reusable external connections. See [Authentication](docs/AUTHENTICATION.md) for configuration, migration, account lifecycle and release checks. One conversation input automatically routes messages to the existing memory ingestion, retrieval or read-only investigation service, including account-scoped GitHub MCP access. See [Conversation routing](docs/CONVERSATION.md). See [Integrations](docs/INTEGRATIONS.md) for architecture and operator setup, and [Tool calling and investigations](docs/FEATURE_01_TOOL_CALLING.md).

See [Connected applications and contextual access](docs/CONNECTED_APPS.md) for this release: inline connection requests, automatic repository selection, Gmail and Calendar setup, and verification.

See [Email digests and approved actions](docs/EMAIL_ACTIONS.md) for date-aware Gmail queries, scoped authorization and the first approved external write.

See [Personal assistant and connection lifecycle](docs/ASSISTANT.md) for natural conversation, separate OAuth popups, migration 0005 and acceptance tests.

See [LangGraph conversation orchestration](docs/GRAPH.md) for phase 1, the runtime setup, acceptance scenarios and verification limitations. LangGraph is now a required backend dependency.

[LangGraph Phase 2 — investigations and daily briefing](docs/GRAPH_PHASE_02.md) adds a bounded graph-managed investigation loop and a parallel, privacy-preserving multi-source daily overview. No new migration or OAuth scopes are required for this phase.

[LangGraph Phase 3 — context-aware requests and evidence verification](docs/GRAPH_PHASE_03.md) adds validated mailbox queries, scoped follow-ups and pagination, contextual email drafts, local attention ranking, and a bounded verification replan. Existing schemas, OAuth credentials and approval endpoints remain unchanged.

[LangGraph Phase 4 - durable task state and continuation](docs/GRAPH_PHASE_04.md) adds current-task pointers, PostgreSQL-backed connection/approval interrupts and relevance review. Apply migration 0006 and initialize checkpoint storage before starting the backend. Full reasoning state remains transient.

## Stack

- Python / FastAPI / Pydantic / LangGraph
- SQLAlchemy Core and psycopg 3; Neon PostgreSQL
- Alembic registry migration; transactionally provisioned project schemas
- PostgreSQL full-text search (GIN) and pgvector (768-dimensional cosine similarity, HNSW index)
- Gemini `gemini-embedding-001` for document and query embeddings
- Configurable OpenAI-compatible LLM API
- React, TypeScript, Vite; existing UI interaction controller and CSS retained to minimise behavioural changes

The legacy local store is not a runtime dependency. The optional one-time import script is the only application-side utility that reads the former storage format.

## 1. Configure

Use Python 3.11+ and Node.js 20+. Work on a fresh Neon branch or dedicated database first. Do not point destructive project-management operations at an existing data schema. This version uses `hush_v2` as the registry namespace and `hush_v2_p_<id>` as isolated project schemas.

Windows PowerShell, from the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-agents.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Edit `.env` yourself:

```dotenv
DATABASE_URL=postgresql://YOUR_USER:YOUR_PASSWORD@YOUR_NEON_HOST/YOUR_DB?sslmode=require
HUSH_DB_NAMESPACE=hush_v2
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=YOUR_VALID_GROQ_API_KEY
LLM_MODEL=openai/gpt-oss-20b
LLM_REASONING_EFFORT=low
GEMINI_API_KEY=YOUR_OWN_GEMINI_KEY
```

Use your existing Neon connection string, including its SSL parameters, and a model supported by your provider. This example matches Groq; do not send a Groq key to OpenRouter. See [provider setup and troubleshooting](docs/PROVIDER_SETUP.md). A direct Neon connection is recommended for migrations. Existing OpenAI-compatible env aliases are accepted. The model is not hardcoded. The embedding model is pinned to `gemini-embedding-001` with 768 dimensions so incompatible embeddings cannot be mixed silently. No credentials are bundled.

## 2. Migrate the database

If the existing Neon URL uses transaction pooling (`-pooler`), set `CHECKPOINT_DATABASE_URL` to the direct connection for the same database branch and namespace. See [Phase 4 setup and maintenance](docs/GRAPH_PHASE_04.md#installation--upgrade). Keep all existing secrets.

```powershell
python -m alembic upgrade head
python -m scripts.setup_workflows
python -m scripts.check_setup --config-only
python -m scripts.check_setup
```

If you have previous local workspace data to retain, follow the optional import in `docs/MIGRATION.md` **before** creating the first user. The supplied source archive did not contain the live workspace database. Nothing has been imported or deleted on your Neon account.

## 3. Configure account registration

Set `CREDENTIAL_KEYS` once and configure SMTP using [Authentication setup](docs/AUTHENTICATION.md#local-development). Start a local Mailpit instance for development or use a real SMTP provider. Google sign-in is optional and requires a separate OAuth web client. Users register directly in the application, receive a verification email, and sign in. Existing unowned projects are never assigned automatically.

After signing up and verifying your account, use `python -m scripts.claim_projects --list` to inspect old unowned projects. If you own them, explicitly select each ID with `python -m scripts.claim_projects --email you@example.com --project PROJECT_ID --confirm`. No user creation script is required.

## 4. Start the backend

```powershell
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

- API docs: http://127.0.0.1:8000/docs
- Database health: http://127.0.0.1:8000/health

Optional live provider check (sends only synthetic test text and may consume API credits):

```powershell
python -m scripts.check_setup --embedding --llm
```

## 5. Start the UI

Open another terminal at the project root:

```powershell
cd ui
npm install
npm run dev
```

Open http://localhost:5173 (must match APP_URL). Vite proxies `/p` and `/health` to FastAPI. To serve a built UI from FastAPI instead, run `npm run build` in `ui`, then set APP_URL=http://localhost:8000, register the matching OAuth callback, restart the backend and visit that origin.

## 6. Tests and migration acceptance

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Offline tests cover parameter binding, transactions, API request validation, vector dimensions and the provider request contract. PostgreSQL integration tests skip unless you explicitly set `HUSH_TEST_DATABASE_URL` to a **disposable test database/branch**. They use randomly named isolated test schemas and clean them up; they never take the application database URL as their test connection.

```powershell
$env:HUSH_TEST_DATABASE_URL="YOUR_DISPOSABLE_TEST_DATABASE_URL"
python -m pytest -q
```

See `docs/MIGRATION.md` for manual acceptance cases. The integration tests and the Vite production build must be run before calling this a verified migration.

## Security and operation

- Authenticated per-user projects and connections; accounts are self-service and require verification. Transaction-scoped advisory locks coordinate per-user requests across workers. Do not expose the service publicly until the [production release gates](docs/INTEGRATIONS.md#verification-and-production-release-gates) are completed.
- Project removal and reset are destructive within the configured namespace. Back up first. The initial migration refuses destructive downgrades.
- Investigate prints directly to the backend terminal. Local loopback mode includes detailed model payloads; HTTPS deployments automatically minimise logs to metadata. Credentials are masked; never use private data for local learning traces.
- Forget verifies removal from live application tables and indexes, not physical erasure from PostgreSQL storage, WAL, Neon backups, provider logs, terminal output or external copies.
- Data is sent to the configured LLM and Gemini provider when needed. Only use permitted data and provider accounts. `MEMORY_EMBEDDINGS=off` disables Gemini calls while retaining lexical retrieval.
- Previous experimental mock action execution has been removed; Remember, Ask, version history, evidence and Forget remain the focus. Old action transcripts may be displayed if explicitly imported, but cannot execute new actions.

## Project layout

```text
backend/
  main.py                         FastAPI application
  migrations/                     Alembic registry migration
  source/
    api/                          API endpoints and memory facade
    dal/                          SQLAlchemy boundary and repositories
    schemas/                      Memory validation
    service/ai/                   LLM and embedding adapters
    service/agents/               Investigate tool loop and model adapters
    service/accounts/             Account lifecycle, identity providers and session security
    service/notifications/         Durable email delivery
    service/integrations/         Connection lifecycle, encryption and provider adapters
    service/memory/               Ingestion, reconciliation, retrieval, forgetting
    service/projects/             Projects, chats, receipts and inspection
    utils/                        Configuration, metrics, text helpers
ui/
  src/                            React shell, account feature modules, API client and existing controller
scripts/                          Connectivity check; optional data import
tests/                            Offline and PostgreSQL integration tests
docs/                             Migration notes and agentic AI roadmap
```


## Investigation and single source ZIP

Install optional agent and MCP dependencies with `python -m pip install -r requirements-agents.txt`. Keep your existing `.env`. Use the single chat input; the server determines whether the message requires investigation. For live GitHub reads, complete the one-time GitHub App configuration, sign in, connect GitHub from Integrations, select a repository and ask about GitHub; a single selected repository is resolved automatically, and multiple repositories require a choice. No global personal access token is used. Technical execution prints in the backend terminal. See the feature guide for limitations.

To share the entire project (UI and backend), run `python -m scripts.package_source` from the project root. The script writes a single ZIP beside the project and excludes nested build/dist folders, node_modules, virtual environments, caches, database files, common secrets and existing archives. Review the contents before sharing; the packager cannot detect all hardcoded secrets. Keep build directories where their tools expect them.
