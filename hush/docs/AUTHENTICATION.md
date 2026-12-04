# Accounts and authentication

## Scope and implementation report

HUSH previously used operator-created accounts, cookie sessions, per-user project ownership, encrypted external integration credentials, and schema-per-project memory storage. The self-service account feature extends those boundaries rather than replacing the memory engine, GitHub MCP or Investigate. The React application retains its original typography, colours, theme tokens and workspace navigation. The new authentication and account settings are React feature modules; the existing workspace controller is retained to minimise regression risk. This is a production-oriented implementation candidate, not a production certification. See release gates below.

| Requirement | Implemented design |
|---|---|
| Sign-up | Name, email, password, real email verification; account creation only after the challenge is completed |
| Login | Email/password or configured Google OIDC; server-side cookie session |
| Recovery | Expiring password reset challenge; reset revokes sessions |
| Profile | Name, verified email change, password change/addition, account deletion |
| Security | Recent proof of identity, linked sign-in methods, session list and revocation |
| Isolation | Server-derived user ID, owner-scoped project/connection repositories, deny-by-default access, no automatic legacy transfer |
| Email | SMTP adapter, encrypted database outbox, expiring messages, retries and leases |
| UI | Existing design tokens, responsive auth layout, reusable fields/buttons/notices, pending/error/recovery states, reduced-motion styles |

## Local development

From the HUSH root, activate the existing virtual environment and install the updated requirements. Work on a backed-up Neon branch first. Preserve your existing `.env`, database namespace, model, and embedding configuration.

```powershell
python -m pip install -r requirements-agents.txt
python -m alembic upgrade head
```

Merge the account-related settings from `.env.example` into your existing `.env`. Do not replace working secrets. If `CREDENTIAL_KEYS` is already configured, KEEP it: existing GitHub tokens and pending encrypted notifications depend on it. Otherwise generate and securely store a key once:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

For development, use Mailpit, a local SMTP inbox. It really receives the verification messages from the application, but does not deliver them to your real email service. With Docker running:

```powershell
docker run --rm --name hush-mail -p 127.0.0.1:8025:8025 -p 127.0.0.1:1025:1025 axllent/mailpit
```

Or use the Mailpit binary from https://github.com/axllent/mailpit/releases. Keep its listener private. Add these settings to `.env`:

```dotenv
APP_URL=http://localhost:5173
CREDENTIAL_KEYS=YOUR_EXISTING_OR_NEW_KEY
SMTP_HOST=127.0.0.1
SMTP_PORT=1025
SMTP_SECURITY=local
SMTP_USERNAME=
SMTP_PASSWORD=
MAIL_FROM=HUSH <no-reply@example.com>
PASSWORD_BREACH_CHECK=on
```

Local HTTP development accepts any nonempty password of up to 128 characters and skips breach screening. Do not reuse a real password or expose a local development instance to other users. Use a separate development database or branch; local weak passwords do not automatically become stronger when deployment moves to HTTPS. Reset or remove test accounts before a production rollout. On HTTPS, the stronger 15-character minimum and breach screening are mandatory. The production password safety check calls the public Pwned Passwords range API with a five-character SHA-1 prefix and padded responses; the password and its full hash are never sent to that service. The local SMTP exception is only allowed on loopback. Email verification is still required in development; Mailpit receives the real messages. Vite reads the root APP_URL to bind the matching local host and port, and refuses to move silently to another port. Open exactly that URL. If APP_URL is http://127.0.0.1:5173, use that rather than localhost for both the browser and callbacks.

Start the backend and UI in separate terminals:

```powershell
python -m uvicorn backend.main:app --reload
```

```powershell
cd ui
npm install
npm run dev
```

Open http://localhost:5173, select Create an account, enter name/email/password, then open http://localhost:8025 and use the verification link in the email. Enter the same password you selected during sign-up and then sign in. No user creation script is required. Registration and recovery are asynchronous: the email worker automatically polls while the backend runs. Failed messages retry; if the link expires or the message never arrives, request a new one.

### Existing project ownership

Migration `0003_account_lifecycle` preserves project data and its existing ownership. Prior operator-created accounts become unverified and old sessions are revoked; use the existing email/password to request verification or password recovery. Unknown legacy project owners remain NULL. After creating and verifying your account, inspect old projects:

```powershell
python -m scripts.claim_projects --list
python -m scripts.claim_projects --email you@example.com --project p_YOUR_PROJECT_ID --confirm
```

Repeat `--project` for multiple exact IDs. This is a trusted operator action, not an ordinary user-facing API. Only claim projects you own. Already-owned projects are not transferred; account/email/ownership are rechecked inside a transaction. A backup is the rollback mechanism for these schema changes. Do not run on production until a migration rehearsal on a disposable branch succeeds.

### Google identity

Optional. Create a Google Cloud OAuth 2.0 **Web application** client, configure the consent screen and allowed test users if needed. Register the exact redirect URI `http://localhost:5173/p/account/google/callback` (production uses your public HTTPS origin). Enable the `auth_time` claim in Google's session-metadata/ID-token configuration when available. Configure:

```dotenv
GOOGLE_CLIENT_ID=YOUR_WEB_CLIENT_ID
GOOGLE_CLIENT_SECRET=YOUR_WEB_CLIENT_SECRET
```

The backend uses the official Google ID-token verifier, authorization code exchange, PKCE, a nonce and browser/session-bound single-use state. It checks issuer, audience, expiry, nonce and email verification. The stable Google subject is the identity key; it never links accounts merely because emails match. Gmail and Workspace identities may register directly; external-email Google accounts must first verify their email through HUSH and explicitly link from Security. Reauthentication via Google requires a verified recent `auth_time`, not a fresh token alone. Otherwise use the password or same-browser email confirmation path. Google sign-in tokens are not retained as integration credentials. The Google identity configuration is distinct from Gemini and the GitHub App. The real provider callback and account-link flows still require end-to-end verification.

### GitHub integration

Follow [Integrations](INTEGRATIONS.md) to register the GitHub App and set its client ID, secret, slug and exact callback. Google sign-in authenticates the HUSH account. GitHub connection authorizes access to external repositories. They are intentionally separate. Users connect GitHub from the Integrations page; they never paste personal access tokens. Test the complete connection and read-only MCP tool path after verifying account isolation.

## Architecture and naming

```text
Browser (React account feature + existing workspace)
    -> same-origin FastAPI /p/account and private workspace routes
    -> account service / identity providers / notification service
    -> owner-scoped project and connection repositories
    -> PostgreSQL registry + existing private project schemas
    -> asynchronous SMTP delivery (leased PostgreSQL queue)
```

```
users 1 -- * sessions
users 1 -- * account_identities
users 1 -- * account_tokens (registration tokens may have no user yet)
users 1 -- * account_events
users 1 -- * projects (legacy owner may be NULL)
users 1 -- * connections -- 1 integrations
connections 1 -- 1 connection_credentials
connections 1 -- * connection_resources
sessions 1 -- * identity_requests (login request may have no session yet)
account_tokens 1 -- * notifications (security notices may have no challenge)
```

`users.email` is canonicalized, unique and verified before a session can access application data. Password hashes may be NULL for federated-only accounts. Identity uniqueness is enforced on `(provider, subject)` and `(user_id, provider)`. Session IDs and one-time challenge tokens are stored as SHA-256 hashes; public session UUIDs are separate from secrets. Credential ciphertext is authenticated and encrypted with a rotatable key ring. `notifications` are linked to their challenges so consumption/invalidation also removes pending messages. Foreign keys cascade on deletion; indexes cover ownership, expiry, uniqueness and delivery selection. Review migrations for the complete DDL. The existing schema-per-project architecture remains: authorization is enforced in the application/repository boundary, not PostgreSQL RLS. A future high-cardinality shared-table/RLS migration should be designed and load-tested, not assumed necessary today.

Backend: `api/accounts.py`, `schemas/account.py`, `service/accounts/{security,passwords,lifecycle,google,notifications}.py`, `service/notifications/{email,service}.py`, `dal/repositories/{account_repository,notification_repository}.py`, `utils/encryption.py`. Frontend: `ui/src/api/client.ts`, `ui/src/features/account/{AuthView,AccountView,components,mount}.tsx` with existing CSS and workspace controller. Plural snake_case tables, `id` / `user_id`, snake_case Python functions, PascalCase classes/components and camelCase frontend functions. Providers have simple lowercase names. Separate persistence, policy, transport and presentation responsibilities.

## Request lifecycle and API

Registration: frontend POST -> origin and shared DB rate limit -> password policy and Argon2id hash -> transaction locks normalized email, records hashed single-use registration token and encrypted mail job -> SMTP worker sends link -> user opens fragment URL and enters their chosen password -> verification transaction consumes token, creates verified account and removes pending duplicate requests -> user signs in. This avoids creating an unverified workspace or silently attaching a pending attacker's password to an innocent email owner's account. Link scanners cannot complete verification via GET alone.

Login: validate email/password or signed identity -> check verified/active account -> issue new opaque session token, store only digest -> HttpOnly SameSite cookie -> private requests resolve authenticated user in server -> repositories enforce ownership. Authentication and authorization are separate. Password changes, email changes, identity removal and account deletion require recent proof; security changes rotate/revoke sessions. Session timeout defaults: 12-hour absolute, 60-minute idle, 10-minute recent-auth window, up to 20 active sessions. A session may expire during a long investigation; existing in-flight operations are not forcibly cancelled.

All paths below are relative to `/p/account`. State-changing requests require the configured browser Origin. Invalid sessions yield 401, forbidden requests 403, conflict/busy 409, throttled 429, service failure 503. Responses contain safe messages, not raw exceptions, hashes or credentials.

| API | Purpose |
|---|---|
| GET /options, /session | Configured methods; active session status |
| POST /register, /verify, /verification/resend | Sign-up and verification |
| POST /login, /logout | Session creation/revocation |
| POST /recovery, /password/reset | Recovery challenge and reset |
| GET/POST /profile | Personal information |
| POST /reauthenticate, /reauthentication/email, /reauthentication/confirm | Recent identity proof |
| POST /password, /email, /email/confirm | Account changes |
| GET /sessions | Active devices |
| POST /sessions/{session_id}/revoke, /sessions/revoke-all | Revoke one or all |
| POST /google/start, GET /google/callback | OIDC login, link or reauthentication |
| POST /identities/{provider}/unlink | Remove a linked method without removing the last usable one |
| POST /delete | Recent proof and matching email required; delete live account and owned projects |

## Security and operations

- Argon2id via argon2-cffi, 19 MiB, two passes, parallelism 1. Legacy scrypt hashes upgrade on valid login. Production: 15-128 characters, NFC, breached-password screening and no arbitrary composition rules. Loopback HTTP development: 1-128 characters, no breach screening; same Argon2id hashing. Review parameters against actual production memory/concurrency budget. HIBP unavailable => password creation/change fails closed in production.
- Server-owned sessions use secure HTTP-only cookies on HTTPS, same-origin mutation checks, no browser bearer-token persistence, session hashing, expiry and revocation; no password or raw OAuth/challenge credential logging. Reverse proxies must not log sensitive callback query strings. Use trusted proxy configuration and HTTPS; disable debug and restrict DB roles. Local AI trace output may contain memory content; never use real private data in local trace mode.
- PostgreSQL uniqueness, short transactions, advisory locks and per-user ownership checks coordinate multiple processes. Rate limits use shared DB buckets, not process memory. Auth and AI workloads need load testing; tune rate limits, bounded pools, provider quotas and add perimeter protections at scale. Account events do not retain submitted passwords, raw tokens or full provider responses.
- Email is queued with encrypted content, short expiry, leased claims (`SKIP LOCKED`), bounded retries and network timeout. Multiple workers coordinate across PostgreSQL. Delivery is at-least-once; duplicate emails are possible, but one-time challenges cannot be used twice. No provider delivery receipts or bounce feedback are implemented. Failed attempts are logged generically; use an operational dashboard/alerts before external rollout. Configure a verified sender, SPF/DKIM/DMARC and real SMTP in production. Use `SMTP_SECURITY=starttls` (normally 587) or `tls` (normally 465). SMTP authentication credentials must be supplied as required by the provider. `APP_URL` must be your HTTPS origin. Missing encryption/email configuration fails startup on HTTPS.
- Run `python -m scripts.maintain_accounts` daily with a trusted scheduler. It prunes expired challenges, OAuth states, sessions, delivery jobs, rate-limit buckets and audit events older than 90 days. Restrict access to audit and mail storage; align retention and deletion policy with actual deployment obligations.
- Account deletion requires explicit confirmation and attempts provider revocation, deletes the user's own project schemas, sessions and local integration credentials. It does not guarantee deletion from external services, provider logs, database backups, WAL or copies outside the live store. Document backup expiration and provider policies; configure deletion notifications and support workflows for production. Do not point destructive tests at a live database.
- Google sign-in and GitHub authorization have different credentials. Keep encryption key ring, SMTP secret, OAuth client secrets, DB secret and LLM credentials in a secret manager for deployment. Keep old keys during rotation until encrypted records are re-encrypted/expired. Never commit `.env`.
- No MFA/passkeys, enterprise SSO, team sharing, public registration CAPTCHA, delivery receipts, automatic provider webhook revocation, or compliance certification is included. Account disabling is an operator/database lifecycle state, not a new admin console.

## Verification report and acceptance gates

Executed in the delivery environment: 123 offline tests passed; 175 PostgreSQL-dependent tests skipped. The skipped tests include real PostgreSQL registration/verification/recovery/outbox and ownership/session tests. Python compilation and JS/TS syntax checks are performed; frontend package installation was blocked by registry DNS, so full TypeScript type checking, production build, browser accessibility and end-to-end tests were not run. No live SMTP, Google, GitHub, Neon migration, provider/model calls, vulnerability audit, load test or penetration test was performed. No external database was changed. Existing UI interaction controller has not been wholly refactored. Do not expose to customers until the following are verified.

1. Install pinned/reviewed dependencies and run vulnerability, lint, type and build checks. `cd ui; npm install; npm run build`. Use `python -m pytest -q`. On a **disposable** Neon test branch set `HUSH_TEST_DATABASE_URL` and rerun all tests. Rehearse upgrade and restore from backup; check migration `0003_account_lifecycle`.
2. In the real UI, register two distinct test accounts; open emails from Mailpit; check duplicate registration, incorrect password, expired/replayed challenges, verification, recovery and two-browser login. Verify that the new account sees no old projects. Explicitly claim only a known owned test project. Create a memory in each account; attempt direct requests using the other account's project, chat, memory and connection IDs; all must fail. Check multiple tabs, session expiry, logout/back-navigation and revoked sessions.
3. Change name/email/password; verify security notices and that old sessions are invalidated. Test Google registration, login, matching-email conflict, explicit link/unlink, wrong-account callback and stale authentication; verify cancel/retry. Test notification worker restart, invalid SMTP and expiry. Confirm disabled accounts cannot log in. Delete only a disposable account and verify its own project schemas and credentials are removed while the other account remains intact.
4. Connect separate authorized GitHub accounts; verify resource selection, forbidden repository, token renewal, disconnect and read-only MCP investigation. Run existing Remember/Update/Ask/Forget and Investigate cases after migration.
5. Check responsive mobile/desktop, keyboard/focus, screen readers, contrast, reduced motion, loading/error messages, browser password managers and stale tabs. WCAG 2.2 AA is a design target, not a verified conformance claim.
6. Deploy behind HTTPS, validate security headers and trusted proxies, secret rotation, database grants/backup retention, shared throttles and quotas. Set up email delivery monitoring, daily maintenance and account support. Complete review of access paths and load tests (schema-per-project, SMTP workers, synchronous agent requests, DB pools) and external security review before enabling public signup.

Security references: [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html), [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html), [OWASP Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html), [Google OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect), [Google ID token verification](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token), [Pwned Passwords](https://haveibeenpwned.com/API/v3#PwnedPasswords).
