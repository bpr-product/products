# Email digests and approved actions

> Earlier baseline documentation. For the current search, context and investigation behavior, see [Phase 3](GRAPH_PHASE_03.md).

This release extends the existing HUSH Personal Assistant with date-specific inbox reads and a first external write action. The unified composer, account ownership, OAuth popup and all other providers are retained. This is not a production-certified release.

## What changed and why

Previously Gmail tools only accepted `unread` and `limit`; the private result handler always returned a generic response and a list of headers. Google's `gmail.metadata` scope does not allow the `q` search parameter. Sending was intentionally unsupported.

The agent now selects `get_inbox_messages` and date, unread, limit, response (`list`, `count`, `summary`) and summary-length arguments. The backend protects explicit today/yesterday and output-format requirements from omitted model arguments. For explicit date ranges, local midnight boundaries become epoch seconds; fetched messages are checked against `internalDate`. Dated counts come from the filtered IDs, not the entire inbox label. Dates use the browser's IANA timezone (UTC fallback). Reads are scoped to the inbox, not archived mail, spam, trash or all mail.

The summary is an **extractive preview-based digest**, grouped by sender and topic. It is not a full-body semantic LLM summary. It displays concise highlights instead of a second list of email cards, and marks limited samples. No fetched email content is sent to the configured LLM or printed in terminal logs. Only the digest and source metadata are stored for a summary. To offer full semantic summarization later, an approved privacy-preserving processor and an affirmative consent/data-use flow are needed. Do not silently send Google data to a general-purpose model or train models on it.

## OAuth permissions (one-time developer change)

In the existing Gmail Google Cloud project, open https://console.cloud.google.com/auth/scopes and add:

- `https://www.googleapis.com/auth/gmail.readonly` (restricted; enables date filters and previews)
- `https://www.googleapis.com/auth/gmail.send` (sensitive; requested only for sending)

Keep `openid` and `https://www.googleapis.com/auth/userinfo.email`. The old metadata scope is no longer needed for this application. The existing OAuth client, callback `/p/integrations/gmail/callback`, client ID, client secret, test users and encryption keys are reused. No new environment variables, client or database migration are required relative to HUSH Personal Assistant. Existing metadata-only credentials must reconnect; the read-only scope is requested by default. Asking to send an email starts a separate grant request including the send permission. Granting that permission alone cannot send a message. The backend records verified scopes in the existing encrypted credential payload, verifies them after refresh, and binds the requested capability to the single-use OAuth state. If reconnecting to read only removes the send grant, HUSH requests it again when needed.

Google API user data policy and applicable verification/security assessment remain launch prerequisites. Refer to the [Gmail scope list](https://developers.google.com/workspace/gmail/api/auth/scopes), [date filtering](https://developers.google.com/workspace/gmail/api/guides/filtering), [sending guide](https://developers.google.com/workspace/gmail/api/guides/sending), and [Google Workspace Limited Use policy](https://developers.google.com/workspace/workspace-api-user-data-developer-policy).

## Approved external actions

```mermaid
flowchart TD
  A[User asks to send email] --> B[Classify direct action]
  B --> C[Verify one explicit recipient and owned account]
  C -->|Permission missing| D[Inline allow sending popup]
  D --> C
  C -->|Authorized| E[Model prepares draft]
  E --> F[Validate recipient and persist pending proposal]
  F --> G[User reviews sender, recipient, subject, body]
  G -->|Cancel| H[Cancelled]
  G -->|Approve| I[Verify session, ownership, grant, draft and expiry]
  I --> J[Commit pending-to-executing transition]
  J --> K[Gmail messages.send once]
  K --> L[Persist sent, failed or unknown receipt]
```

A proposal is immutable. It is saved in the existing project-owned chat message payload, linked to the verified connection ID and external account. The client only submits an approve/cancel decision; it cannot override the recipient, sender, subject or body. Pending proposals expire after 15 minutes. The current proposal must still be the last assistant turn to approve; cancellation and terminal receipts are replay-safe. The endpoint checks the existing session, same-origin rule, project ownership, shared account rate limit and account advisory lock. The repository locks the proposal row and commits its status before sending. Google only accepts the authorized account token; there is no model-controlled URL or token. Email construction uses the standard Python MIME library, base64url and the official Gmail send endpoint. A validated 200 receipt confirms provider acceptance, not delivery to the recipient's inbox.

Gmail send is not inherently idempotent. The app never automatically retries a write. A timeout, lost response, unexpected receipt or process crash after the claim may leave the action unknown or executing. The UI directs the user to check Sent before attempting another message. A later action is a new proposal, not a retry. No bulk sends, CC/BCC, replies, attachments, scheduled mail or other provider mutations in this release. In higher-volume production, use a dedicated action/outbox ledger with operational reconciliation; this release uses existing durable chat state and a synchronous bounded send to avoid premature infrastructure.

## Relevant modules

- `service/agents/routing.py`: automatic read/action intent and direct-send guard.
- `service/agents/tools.py`: agent's date-aware Gmail read tool schema and argument validation.
- `service/integrations/providers/google_data.py`: bounded date searches, counts, local preview digest.
- `service/integrations/providers/google.py`: capability-specific Google authorization.
- `service/actions/email.py`: model-generated draft with strict recipient validation.
- `service/actions/service.py`: proposal, approval, account recheck and receipt.
- `service/integrations/providers/google_mail.py`: single Gmail write.
- `dal/repositories/chat_repository.py`: durable conditional action transitions.
- `ui/src/features/actions/`: reusable approval card.

## Local verification

Back up the project. Extract over the latest Personal Assistant source while preserving `.env`, `.venv` and local tools. Restart backend and frontend. Update the Google scopes as described above. Ask in the same chat:

1. `Did I receive any emails yesterday?` — approve the read-only grant when prompted. Compare dates and count with Gmail's date search in your timezone.
2. `Give me a summary of yesterday's emails in 5 lines.` — the response is a short preview digest and compact Gmail source, not ten email cards. Test an empty day too.
3. `How many unread emails do I have?` — count only. Then `Show me the latest email.` — one inbox message, regardless of read status.
4. `Send a hi message to [your own test address].` — approve optional sending permission in the popup. Verify that the original question resumes and only a draft appears. Nothing should appear in Gmail Sent yet.
5. Check the sender, recipient, subject and body, then press Send email. Check the Gmail Sent folder and the recipient inbox. Confirm the card shows a receipt. Do not repeat sends on ambiguous outcomes.
6. Test cancellation, duplicate approval, disconnect/account change before approval, expired or stale proposal, and network errors. Use test email addresses and a disposable database.

Terminal events include `[HUSH INTEGRATION] mail_filters`, `[HUSH ACTION] planning_email`, `draft_prepared`, `executing`, `gmail_send_response`, and `status`. Private email contents, addresses and tokens are not printed by these new paths. The user sees only meaningful information and action states.

## Verification limitations

Offline tests exercise controlled Gmail, model, OAuth and action-state behaviour. Live Google authorization, date query results, actual sending and browser UX require local verification. PostgreSQL-dependent tests require a disposable database. The implementation does not execute a send on behalf of this code review. The previous frontend build dependencies were not present here; syntax checks do not substitute for a production frontend build. Do not use as a public production deployment without the existing release checks and Google verification.
