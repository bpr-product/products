# Connected applications and contextual access

> Earlier baseline documentation. For the current search, context and investigation behavior, see [Phase 3](GRAPH_PHASE_03.md).

> Current release: see [Email digests and approved actions](EMAIL_ACTIONS.md) for Gmail search, summary and sending. [Personal assistant and connection lifecycle](ASSISTANT.md) documents the popup and migration `0005_authorization_status`.

## Product behaviour

The user has one conversation input. When they ask about a connected application, HUSH resolves the account and relevant resource. It displays an inline connection or selection action if permission or context is missing. After authorization, the original question resumes; users do not have to repeat it. OAuth still requires deliberate consent. The integrations page remains the place to review and revoke access.

Examples:

- Are there any open issues or pull requests in my repository?
- How many unread emails do I have? Show my unread inbox messages.
- What meetings are scheduled for tomorrow?
- What is on my calendar this week?

GitHub resolution checks an explicitly named resource, then an authorized repository already used in the conversation, then a sole authorized selection. If no selection exists, HUSH can use the sole verified repository from a complete installation/repository inventory. With multiple possible choices, it shows a picker rather than guessing. This temporary discovery does not silently save a permanent resource grant. HUSH cannot detect a branch checked out on the user's computer. Issue reads are repository-wide, and pull-request branch filters are not implemented.

## Design and implementation

```mermaid
flowchart TD
  A[User message] --> B[Intent and source selection]
  B --> C[Connection and resource preflight]
  C -->|Missing authorization or resource| D[Inline connection or picker]
  D --> E[OAuth or verified resource selection]
  E --> F[Resume original authorized read]
  C -->|Ready| G[Bounded investigation]
  F --> G
  G --> H[Authorized provider tool]
  H --> I[GitHub MCP]
  H --> J[Google read-only APIs]
  I --> K[Evidence-based response]
  J --> L[Private result cards]
```

The classifier chooses a source and the existing agent loop selects a permitted tool and its arguments. Connection authorization is enforced by backend services, not by the model. Resuming validates the latest assistant action against the authenticated user's project and conversation; the server retrieves the original question. A request identifier prevents duplicate successful resumes. The shared popup workflow tracks the exact authorization attempt through an authenticated server status endpoint; the workspace stays open and the original read resumes when authorization succeeds.

- `service/integrations/access.py`: context and connection prerequisites.
- `service/integrations/service.py`: generic provider registry, authorization lifecycle, resource access, account reads and credential refresh.
- `service/integrations/providers/google.py`: shared Google OAuth and individual provider adapters.
- `service/integrations/providers/google_data.py`: bounded mailbox and calendar reads.
- `service/agents/`: intent classification, tool selection, validation and execution.
- `ui/src/features/integrations/`: reusable connection cards, resource picker and private result views.

The generic database tables remain `integrations`, `connections`, `connection_credentials`, `connection_resources`, and `authorization_requests`. Migration `0004_workspace_integrations` seeds two additional provider records; it does not add a Google-specific database schema. One account per integration per HUSH user is supported. Existing user ownership and encrypted credentials are retained.

GitHub investigation uses the real MCP server. Gmail and Calendar use the official Google REST APIs, exposed as agent tools; they are not MCP servers. LangGraph orchestration is still a future milestone, not part of this release.

## Local update

Back up the source and create a disposable Neon branch before migration. Stop backend and UI. Extract the new source into the project root, preserving `.env`, `.venv`, and credential encryption keys. In the activated environment:

```powershell
python -m pip install -r requirements-agents.txt
python -m alembic upgrade head
python -m uvicorn backend.main:app --reload
```

In a separate terminal:

```powershell
cd ui
npm install
npm run dev
```

Open the configured APP_URL exactly. Existing GitHub configuration and connections remain valid if the provider grants have not expired or been revoked. Keep Mailpit running if testing account email flows; it is unrelated to reading Gmail. No PAT is required for GitHub.

## Google setup (one time, by the application developer)

Use [Google Cloud Console](https://console.cloud.google.com/). Create a dedicated OAuth web application client for Gmail and another for Calendar. Do not reuse the Google sign-in client. Separate Cloud projects/grants are recommended to reduce cross-integration revocation effects. Enable the Gmail API in the Gmail project and Google Calendar API in the Calendar project. Configure the OAuth consent screen (External, Testing for development) and add your Google account as a test user. Authorize the exact redirect URIs:

| Application | Local redirect URI |
| --- | --- |
| Gmail | `http://127.0.0.1:5173/p/integrations/gmail/callback` |
| Calendar | `http://127.0.0.1:5173/p/integrations/calendar/callback` |

Replace the origin with your actual APP_URL if different, including the correct host and port. Production uses HTTPS and the registered production origin. Keep the Google sign-in callback separate. Copy each client ID and client secret into the existing `.env`:

```dotenv
GMAIL_CLIENT_ID=YOUR_GMAIL_OAUTH_CLIENT_ID
GMAIL_CLIENT_SECRET=YOUR_GMAIL_OAUTH_CLIENT_SECRET
CALENDAR_CLIENT_ID=YOUR_CALENDAR_OAUTH_CLIENT_ID
CALENDAR_CLIENT_SECRET=YOUR_CALENDAR_OAUTH_CLIENT_SECRET
```

Retain the existing `CREDENTIAL_KEYS`, `APP_URL`, and GitHub App settings. Never commit secrets. Restart the backend. Sign in to HUSH and ask about unread mail or scheduled meetings. Click the appropriate Connect button in chat, approve the requested access at Google, and return to HUSH. Each user authorizes their own account; they never provide client secrets.

OAuth requests use PKCE, one-time state, offline access and verified account identity. Gmail now requests `gmail.readonly`; an explicit send request can trigger additional `gmail.send` authorization. Calendar requests `calendar.events.readonly`, plus identity scopes. Gmail read-only is a restricted scope, and send is sensitive. Older metadata-only grants must be reauthorized. Public release requires applicable Google OAuth verification, privacy and Limited Use compliance, and a security assessment where required. Testing grants may expire quickly; reconnect when prompted. See Google's [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes), [OAuth web server guide](https://developers.google.com/identity/protocols/oauth2/web-server), and [Calendar API](https://developers.google.com/workspace/calendar/api/v3/reference/events/list).

## Data boundaries

Gmail supports timezone-correct date filters, counts, up to ten message headers, and local preview-based digests. Sending one plain-text email is supported after separate permission and explicit draft approval. Full bodies, attachments and arbitrary content search remain unsupported. Calendar returns up to 30 events from the primary calendar within a maximum 31-day range, using browser timezone where available. Other calendars, event changes and email invitations not reflected on that calendar are not supported. The current GitHub reads are capped at ten records per tool invocation. Results can be incomplete; cards mark limited results. A successful empty result is not a connection failure.

For this release, raw Gmail and Calendar records are rendered by the application rather than sent to the configured LLM. Tool arguments and execution status are logged, not fetched mail or event records. Records displayed in result cards are saved in the user's conversation history; the displayed timestamp is the time they were checked, not a promise of continuous synchronization. Disconnect does not erase historical chat data. Delete the relevant chat or account to remove the live stored copies. Existing database backups have their own retention policy. GitHub records continue to enter the configured model as investigation evidence; review that provider's privacy terms and logging before using real private repository data.

## Verification checklist

1. Register/sign in and confirm existing memory answers still work.
2. Disconnect a test integration and ask a relevant question. Confirm an inline connection card appears, then connect and confirm the original read resumes.
3. Test GitHub with one repository, several repositories and an explicit unauthorized repository. Check that another account cannot resume the request or access the connection.
4. Ask about open issues and pull requests. Review `[HUSH ROUTER]`, `[HUSH AGENT]` and `[HUSH MCP]` terminal events; a connection alone does not establish MCP compatibility.
5. Ask for unread email, verify count and headers against Gmail, then mark a test message read in Gmail and ask again.
6. Ask for tomorrow's meetings, compare with the primary calendar, and test an empty day and a timezone boundary.
7. Test cancellation, expired authorization, connection removal, switching account, duplicate resume and a provider outage.
8. Check integration cards and the inline picker on narrow/mobile widths; complete the frontend production build and accessibility/browser tests before release.

## Release status

This is an additive implementation, not a certified production release. Offline tests use controlled provider/model responses. Live provider authorization and reads, the Neon migration and full frontend build are pending. The existing GitHub MCP failure reported by the user still requires its live terminal diagnostic; this release improves connection/resource resolution, not an unverified remote token or server failure. Full-body generative Google summarization, multiple accounts per provider, other external writes, continuous synchronization and LangGraph are outside this release.
