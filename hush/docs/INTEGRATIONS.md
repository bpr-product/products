# Integrations

For current Gmail, Calendar and in-chat authorization flows, see [Connected applications](CONNECTED_APPS.md). This document also describes the original GitHub foundation.

## User problem and experience

A project owner wants to compare remembered commitments with current project activity. Asking them to create a personal access token is not a product experience. Instead, users sign into HUSH, open Integrations, install/approve the registered GitHub App, connect their own account, and select the repositories that HUSH may read. They can open a prepared chat question from a selected repository, ask about GitHub directly, or specify a repository by name or URL. They can remove access to a repository, reconnect an expired connection, or disconnect the account. There are no mock connectors or developer labs. The unified chat routes to the existing memory engine and read-only investigations. GitHub investigation data may enter the configured LLM provider; Google mail and calendar records do not. Disconnect does not erase already saved investigation answers.

## Decisions

- HUSH uses its own provisioned user identity, separate from the connected GitHub identity. The previous app had no user authentication. Self-service registration, verification and password recovery are described in [Authentication](AUTHENTICATION.md).
- GitHub App with read-only repository permissions and expiring user-to-server OAuth tokens, not a global PAT. This gives an intersection of app permissions and user permissions. One account per integration per HUSH user; an external account cannot be shared across HUSH accounts in this release. An installed app is required before selecting repositories. Other providers can implement the same adapter contract without changing the account/credential tables.
- Authorization Code + PKCE (S256), random hashed state, encrypted verifier, single-use callback, 10-minute expiry and authenticated-session binding. No callback code or token is returned to the browser application after the redirect.
- Credentials encrypted at rest with Fernet; ciphertext includes a verified connection context. First key in `CREDENTIAL_KEYS` encrypts; all listed keys may decrypt. Back up the key ring separately from the database. Store it in a secret manager for deployment. Do not drop old keys until all rows have been re-encrypted or refreshed. Refresh only on demand; rotating refresh tokens are persisted atomically within the database operation. A crash after provider rotation and before persistence may require reconnecting.
- A project registry row belongs to a user. Existing project schemas and memory IDs remain unchanged. Legacy project rows stay unowned until an administrator explicitly adopts them into the first account; no anonymous access to legacy rows. New project IDs use 80 random bits; legacy IDs remain valid. App-level authorization is checked before accessing a project schema. This is not database row-level security or a shared team workspace implementation.
- Generic provider lifecycle and persistence are separate from the GitHub OAuth/REST/MCP implementation. GitHub REST is used for account identity, installation inventory, repository authorization and revocation; actual investigation data goes through the official read-only MCP endpoint. The existing LangChain/native model loop remains the agent runtime; LangGraph migration is still a separate milestone.

## Database

Migration `0002_accounts_integrations` is additive to the registry, except for replacing the project-name uniqueness index and widening the project identifier check. It does not recreate memory schemas or modify saved content.

| Table | Responsibility / keys |
| --- | --- |
| `users` | UUID primary key, unique normalized email, password hash, timestamps and optional disable date |
| `sessions` | SHA-256 session token hash primary key, user FK, creation/expiry; opaque browser cookie never stored in plaintext |
| `login_limits` | Hashed throttle key, attempt count, expiry (email and source address) |
| `projects` | Existing ID and schema; nullable `user_id` FK for explicit legacy adoption, unique project name per owner |
| `integrations` | Stable provider ID and display name; seeded with `github`, `gmail`, `calendar` after migration 0004 |
| `connections` | UUID, user FK, integration FK, external account ID/name, status, timestamps; unique owner/provider and provider/external account |
| `connection_credentials` | Connection FK/PK, encrypted token bundle, access/refresh expiry and update time |
| `connection_resources` | Connection FK, resource type, immutable provider resource ID, display name, provider container ID; unique resource name per connection/type |
| `authorization_requests` | Hashed OAuth state PK, authenticated session FK, integration FK, encrypted PKCE verifier, expiry |

All new lifecycle timestamps use `TIMESTAMPTZ`, all FK and lookup keys are indexed where used, credential/resource rows cascade when their connection is removed. Expired sessions and authorization requests cannot be used even before cleanup. `python -m scripts.maintenance` deletes expired records. Do not schedule it against an unreviewed database namespace.

## Naming and code layout

Use nouns for data and modules, verbs for operations. Python and PostgreSQL: `snake_case`; TypeScript/JavaScript variables: `camelCase`; types/classes/components: `PascalCase`; stable integration IDs: lower-case, e.g. `github`, `google_drive`. Keep provider names out of generic tables and business services. Use `id` for a primary key, `<entity>_id` for a foreign key, `external_id` for provider IDs, `created_at` / `updated_at` / `expires_at` for lifecycle timestamps. API resources use plural nouns, consistent HTTP paths; preserve legacy `/p` prefix for compatibility.

```text
backend/source/
  api/accounts.py
  api/integrations.py
  dal/repositories/account_repository.py
  dal/repositories/connection_repository.py
  dal/repositories/project_repository.py
  service/accounts/security.py
  service/integrations/
    contracts.py                 Provider contract and credential value type
    credentials.py               Context-bound encryption
    service.py                   Generic lifecycle and authorization
    providers/
      github.py                  GitHub-specific OAuth, REST and inventory
      github_mcp.py              GitHub-specific MCP discovery, calls and normalization
  service/agents/
    tools.py                     Bind current user/project and allowed repository
    ask_agent.py                 Bounded investigation loop
ui/src/integrations.js           Integrations interaction and resource selection
```

## API contracts

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/p/account/session` | Signed-in account |
| POST | `/p/account/login`, `/p/account/logout` | Browser session lifecycle |
| GET | `/p/integrations` | Provider descriptions, safe connection state and selected resources |
| POST | `/p/integrations/{integration_id}/connect` | Start OAuth request, return authorization URL |
| GET | `/p/integrations/{integration_id}/callback` | Consume one-time request and exchange authorization code |
| POST | `/p/integrations/{integration_id}/disconnect` | Revoke grant if possible, remove local credentials/resources/pending states |
| GET | `/p/integrations/{integration_id}/containers?page=1` | Paginated provider container inventory (GitHub installations) |
| GET | `/p/integrations/{integration_id}/resources/available?container_id=...&page=1` | Paginated authorized resource inventory |
| POST | `/p/integrations/{integration_id}/resources` | Select resource by server-verified external ID, container and page |
| POST | `/p/integrations/{integration_id}/resources/{external_id}/remove` | Remove resource selection |

All product data and integration APIs require authenticated identity. Unsafe browser requests require exact configured `Origin`; cookies are HttpOnly, SameSite=Lax, and Secure with HTTPS. Local HTTP is permitted only for a loopback APP_URL. No user IDs, credential tokens, URLs to arbitrary MCP servers, or repository authorization decisions are accepted from model tool arguments. OAuth redirect destinations are fixed. The backend validates resource membership using the provider and checks it again before each MCP call. A repository URL in a question is not permission to read it. The selected resource scope is account-level; the server resolves an explicitly named selected repository or a single selected repository; multiple possible repositories require clarification. No GitHub writes are exposed.

## One-time setup (operator, not each user)

1. Back up the existing Neon branch and HUSH source. Stop the old backend/UI. Install dependencies in the existing virtual environment: `python -m pip install -r requirements-agents.txt`. Keep the working LLM and embedding settings. Remove the obsolete global `GITHUB_TOKEN` from `.env` and revoke it if it was created for HUSH.
2. Run `python -m alembic upgrade head`. Configure email and register through the UI, then verify your email. See [Authentication](AUTHENTICATION.md). If you own old unassigned projects, explicitly assign their IDs with `scripts.claim_projects`; newly registered users cannot inherit them.
3. Register a **GitHub App** at https://github.com/settings/apps/new. Choose a unique app name and homepage URL. Set the callback URL to `http://localhost:5173/p/integrations/github/callback` for Vite development, or exactly the configured HTTPS origin plus the same path. Leave “Request user authorization (OAuth) during installation” unchecked (HUSH explicitly starts the authorization flow after installation). Keep expiring user tokens enabled. Disable device flow and disable active webhooks for this initial version. Set repository permissions: Metadata read, Contents read, Issues read, Pull requests read; leave write permissions off. Choose installability: only your account for local testing, or any permitted account for a distributed product. Generate a client secret in the GitHub App's settings. No installation private key is required for this user-token flow.
4. Append these app settings to the existing `.env` (never commit it). Generate a Fernet key once using the command below. Do not regenerate the key after connecting accounts.

```dotenv
APP_URL=http://localhost:5173
CREDENTIAL_KEYS=YOUR_GENERATED_FERNET_KEY
GITHUB_CLIENT_ID=YOUR_APP_CLIENT_ID
GITHUB_CLIENT_SECRET=YOUR_APP_CLIENT_SECRET
GITHUB_APP_SLUG=your-registered-app-slug
```

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

5. Start `python -m uvicorn backend.main:app --reload`; in another terminal `cd ui; npm install; npm run dev`. Open exactly `http://localhost:5173`. If you serve `ui/dist` through FastAPI instead, adjust `APP_URL` and the registered callback URL to the actual browser origin (e.g. `http://localhost:8000`). A mismatched browser origin will reject login or connection requests.
6. Sign in. Open Integrations. Install/manage the GitHub App, select permitted repositories at GitHub, return and click Connect. Approve the authorization, select a repository in HUSH, and use its investigation shortcut or ask a question in the unified chat. No user needs to copy tokens. Disconnect and reconnect should work without changing `.env`.

## Execution and learning

```
Browser -> session identity -> workspace ownership check
    -> Investigate -> LLM selects a read-only GitHub tool
    -> scoped connection lookup -> decrypt/refresh access token
    -> verify selected repository ID and current installation membership
    -> MCP client initialize -> discover allowed tools -> call tool
    -> normalize cited evidence -> LLM -> answer
```

The LLM receives tool schemas and selected result data, never the token, refresh token or client secret. In local HTTP loopback development, direct terminal prints include full model inputs and returned content for learning; use synthetic or permitted data only. HTTPS deployments automatically limit agent logs to execution metadata, without a logging flag. Disable/redact callback query strings in reverse-proxy and load-balancer access logs as well (Uvicorn's callback access lines are filtered in the app). Source references are checked, not proof of factual correctness. GitHub MCP results cover only the first page of at most ten issues or pull requests per call; no completeness claim. The membership check scans up to 20 pages of 100 with a cooperative deadline and fails closed if it cannot confirm access.

## Verification and production release gates

- Offline tests cover encrypted credentials, context binding, PKCE, state replay, cross-account and unselected-resource checks, refresh/revocation, cookie/CSRF boundaries, provider payloads and agent regression. New PostgreSQL tests exercise adoption, user isolation, OAuth state persistence and cascade deletion. Run `python -m pytest -q` with an explicit disposable `HUSH_TEST_DATABASE_URL` for real database tests.
- A per-user transaction-scoped advisory lock in a separate bounded connection pool prevents simultaneous workspace/connection mutations and refresh races across worker processes. Pool limits and request budgets bound capacity; long investigations occupy a worker and a lock connection. The existing per-project schema model is preserved rather than rewritten. This is a modular monolith suitable for a staged pilot, not a benchmarked high-throughput SaaS service. For larger deployments move long investigations into durable jobs with queue quotas, persisted execution state and recovery; design tenant/team membership, database least privilege/RLS where appropriate, observability, audit/retention, and load-test the database layout.
- Before exposing to customers: validate the actual OAuth and MCP flows against GitHub, migration/rollback-from-backup on Neon, UI build and browser workflows, cross-user authorization on real PostgreSQL, secret management/rotation and backup restore, production HTTPS and reverse-proxy headers, abuse protection and monitoring. Validate self-service authentication and recovery; add MFA or enterprise SSO as required. Perform security review, dependency lock/pinning with vulnerability scan and load tests. Configure shared provider quotas and per-user rate limits; current login throttle is not a general service quota. Add webhook-based revocation/installation events and durable audit events if required. Do not claim production certification or deploy publicly based only on mocked tests.
- Remote MCP token compatibility is not live-verified. GitHub documents custom GitHub App or OAuth App registration for remote OAuth access. If the actual server rejects a user token due to enterprise policy or server support, investigate that failure; do not silently fall back to a shared credential or broaden permissions.

Official references: https://github.com/github/github-mcp-server ; https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app ; https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/refreshing-user-access-tokens ; https://docs.github.com/en/rest/apps/installations ; https://docs.github.com/en/rest/apps/oauth-applications .

## Diagnosing a connected account whose investigation fails

Connection status and live MCP execution are distinct. An OAuth connection may be valid while a repository is not selected, the current installation no longer grants access, a runtime dependency is missing, or the MCP endpoint rejects a tool request.

1. In Integrations, confirm that the repository appears in the selected resources for the signed-in user. Installation in GitHub alone is not enough.
2. Ask the unified chat: `List the open issues in https://github.com/OWNER/REPO.` Then ask for open pull requests separately.
3. In the backend terminal, inspect `[HUSH AGENT]` tool selection and `[HUSH MCP]` events. The actual agent prefix includes a run ID.

| Event | Meaning |
| --- | --- |
| `authorization_verified` | Stored connection and current installation membership verified before accessing MCP. |
| `connecting` | A read-only MCP session is being opened. |
| `http_response` | HTTP method, status and stage; headers and response body are intentionally excluded. |
| `initialized` | MCP protocol handshake succeeded. |
| `tools_discovered` | The expected allowlisted remote tools were discovered. |
| `tools/call` | The backend invokes a discovered tool with validated repository scope and compatible arguments. |
| `completed` | A valid live list was normalized; zero results is a valid response. |
| `failed` | Inspect `code`, `stage`, and `http_status` when available. |

The adapter requests only fields supported by the advertised tool schema and never sends PR-only fields to an issues tool. If the server does not advertise an optional field enumeration, it omits the projection. Unsupported response shapes are errors, not empty lists. The tool result's error code is surfaced in the user response even when the agent found no supporting evidence. Never share access tokens, raw HTTP headers or private repository content when troubleshooting.

A repository-verified connection does not prove that the hosted MCP endpoint accepts the specific user token. A repeated MCP HTTP 401 after successful repository validation must be investigated as an endpoint authentication issue rather than solved by bypassing per-user authorization. No shared token, direct REST data fallback or fake MCP success is introduced here. Branch-specific PR filtering and complete pagination are not yet implemented; issue lists are repository-wide. Live GitHub validation requires the user's configured local environment.
