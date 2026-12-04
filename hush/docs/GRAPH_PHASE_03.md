# HUSH — LangGraph Phase 3: Context-aware requests and evidence verification

## Objective and baseline

Phase 2 user logs confirmed the compiled conversation and investigation graphs, parallel daily briefing, Gmail reads and approved email send, and live GitHub MCP execution. They also showed that schema-valid tool arguments could fail the actual objective: an email sender was omitted, a date was introduced without a request, an evidence investigation went through lookup, and an undated career aspiration was displayed as a pending commitment. Phase 3 integrates context and semantic constraints into the normal workflow rather than creating a separate UI, provider-specific chat mode, or ad hoc endpoint. Baseline: `HUSH_LangGraph_Phase_02.zip`.

## Execution architecture

```
Authenticated FastAPI -> Workspace -> conversation StateGraph
  load_context: bounded dialogue + reference context + immediately preceding query
  understand: model intent + validated route + explicit verification/read constraints
  route
    investigate -> authorize source -> investigation graph
      initialize -> select (model + typed tool schema + request policy)
      select -> execute (validated batch) -> evaluate -> select / END
      select -> finalize (provenance and citations) -> END or bounded replan
    action -> resolve contextual recipient -> existing permission + draft service
      -> pending immutable proposal -> existing approval endpoint
    briefing -> existing parallel collection -> local attention synthesis
    remember / forget / lookup / conversation: existing services
  respond -> commit conversation
```

The existing conversation graph still coordinates routes. The investigation graph now has a conditional edge from `finalize` back to `select` for a premature answer to an explicit source-verification request. The maximum four tool-selection rounds, one final-only round, six attempted calls and 90-second soft investigation budget remain. Tool calls stay read-only. The only implemented external write is approved email sending through the existing separate action endpoint.

### Component boundaries

- `conversation/references.py`: request-local reference contract derived from bounded, privacy-filtered user dialogue and the immediately prior server-recorded action/search. No raw provider result cards become model context. Explicit address/local-part alias and unambiguous contextual recipient resolution. Multiple unresolved candidates require clarification. No inferred cross-project contacts.
- `agents/request_policy.py`: normalize proposed Gmail tool arguments against supported current constraints and validated prior query; prevent invented dates on undated searches, preserve search scope on format follow-ups, require missing subject/keyword constraints, reject ambiguous contacts. This is an explicit capability policy, not a general semantic verifier for every natural-language utterance.
- `integrations/mail_query.py`: strict typed search schema and provider query construction. Only structured filters, no arbitrary query language from the model.
- `agents/ask_agent.py`: validate complete batch before any execution; feed bounded safe dialogue to tool selection; enforce original-source provenance for explicit evidence verification; permit one bounded replan for missing source evidence. The selected tool is still chosen by the model.
- `integrations/providers/google_data.py`: scoped Gmail searches, bounded enumeration, page continuation, local preview/subject digests and Unicode cleanup. Calendar adapter remains separate.
- `integrations/service.py`: bind a provider cursor to the current account and connection identity. No model- or client-selected identity/token.
- `actions/service.py` and `actions/email.py`: reuse an unambiguous user-derived recipient for a new direct send command. The draft must match the resolved recipient. OAuth scope, pending draft, expiry, current-turn validation, atomic claim, provider acceptance and duplicate-send protections remain intact.
- `briefing/`: bounded independent collectors, conservative local subject-based attention categories and priority ordering. Undated plans are not pending tasks.

## Example: sender search and continuation

1. The user previously sent an approved message to `person@example.com`.
2. User asks `Get all messages from person`. `load_context` finds the prior user-supplied address; the router selects Gmail investigate.
3. Model proposes `get_inbox_messages`. The existing tool name is retained for compatibility; its schema is now a generic mailbox-search contract (`MailQuery`). A typed plan may specify sender, recipient, subject, keywords, mailbox (`inbox`, `sent`, `all`), unread, paired local dates, response format, limit and summary length.
4. Request policy resolves the alias, removes an unrequested date, preserves explicit filters and selects all mail for a sender query unless inbox/sent was requested. The backend builds `from:"person@example.com"` and passes it to Gmail's authenticated messages.list endpoint. No raw q, credential, URL or user id is model-generated. All-mail excludes spam and trash by default.
5. A list returns at most 20 message headers per page. When a complete page has a next-page token, the adapter saves the token and account-bound scope in the existing private result payload. Filtered count requests enumerate IDs up to 200 matches (and time/page budgets), not Gmail's approximate estimate or whole-inbox label total. Plain unread inbox count still uses the fast label endpoint. Partial results never become exact counts.
6. `Next page` uses the preceding validated query and its opaque cursor, with connection and timezone validation. `Summarise them in 3 lines` preserves the preceding query's scope and reruns that search with a local preview digest. It is not a summary of a frozen snapshot or of all full bodies. Search/page state is only reused from the immediately preceding matching assistant result; after an unrelated turn, ask a new search. Provider cursor expiration may require a new search.
7. `Send another one saying I will call tomorrow` can reuse the last unambiguous contact from the user-authored conversation or validated action/search. The system prepares a new immutable proposal; approval is still mandatory. An ambiguous or missing contact is clarified; supplying the address as a standalone reply to a missing-recipient question is not yet a durable pending-action workflow. No inferred contact from raw fetched email records.

References: [Gmail messages.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list), [Gmail filtering and timezone guidance](https://developers.google.com/workspace/gmail/api/guides/filtering). The already-required `gmail.readonly` scope enables these searches; `gmail.send` remains a separate optional grant.

## Evidence verification

A focused memory question still uses lookup/RAG. An explicit investigation of decisions and supporting evidence is routed to the read-only investigation graph. The model can discover relevant IDs using memory search/project context, fetch original supporting records using `get_source_evidence`, and cite the memory plus its original source. A premature answer without fetched evidence triggers one corrective round within the existing budget. For explicit verification, any cited memory fact must have an original source fetched by its evidence tool and cited in the response. Unknown citations, sensitive records and unsupported evidence are rejected. Provenance validation is not a formal guarantee that every sentence is semantically entailed. If relevant original evidence does not exist in the selected project, the assistant reports the limitation rather than inventing decisions.

## Privacy and database

No new database tables, migrations, indexes, OAuth scopes, settings or dependencies. Existing project-isolated chat payloads hold validated search filters and opaque page continuation, and context-derived answers retain message dependencies for Forget. Tokens and service objects remain request-local. The cursor is not an access grant; the backend checks the authenticated account and current connection. Raw retrieved Gmail and Calendar records, subjects, bodies, digests and opaque cursors do not enter the external model prompt or terminal logs. User-authored messages can still contain personal information and are sent to the configured model as part of normal conversation. LangSmith tracing remains disabled. Existing non-private development investigation logs retain their prior behavior. Production should restrict and retain logs appropriately.

The daily briefing now samples up to 12 unread subjects (rather than up to 30 previews) and orders local signals such as security notices, time-sensitive subject cues, meetings and dated commitments before lower-priority updates. It cleans HTML entities, invisible formatting and padding. This is intentionally local heuristic prioritization: no model receives retrieved Google records. It is not semantic full-mailbox triage or an inference that a security alert is genuine or urgent. General summaries continue using bounded local previews. There are no new account or calendar writes.

## Run and test

Stop both processes, back up source and database, and extract the complete release to the existing HUSH root. Keep `.env`, `.venv` and encryption keys. No migration required if the prior database is current. Run in the activated environment:

```powershell
python -m pip install -r requirements-agents.txt
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_phase03_context.py tests/test_phase03_runtime.py tests/test_graph_runtime.py tests/test_phase02_runtime.py
python -m uvicorn backend.main:app --reload
```

In a separate terminal: `cd ui` then `npm run dev`.

Acceptance scenarios in the same conversation (use your own authorized test address):

1. `Get all messages from person@example.com` — correct sender, all mail, no invented date; verify against Gmail's search UI. A real zero is allowed; unrelated inbox results are not.
2. `Summarise them in 3 lines` — same sender/scope; digest limited to sampled previews. Try `Next page` after a list with more results. Change account/timezone before trying to continue and verify safe refusal.
3. `Send another email to the same person saying I'll call tomorrow` — inspect the resolved recipient/body; approval required; verify Gmail Sent if approved. Try multiple ambiguous contacts and confirm no send or arbitrary recipient.
4. `Investigate our previous project decisions and verify their supporting evidence` — use a project with recorded decisions and original source notes. Check `[HUSH INVESTIGATION]` nodes and citations; if nothing relevant is saved, an incomplete answer is correct.
5. `What's important for me today?` — security/deadline cues ranked locally, no newsletter padding, no undated career goal counted as a commitment. Calendar unavailable is still a limitation, not zero events.
6. `How many unread emails do I have?` — exact authorized inbox count. Normal memory/forget and natural conversation remain available.

## Verification and limitations

- Existing regression suite plus Phase 3 tests passed through the temporary sequential node QA harness. It is not bundled and is not an application runtime or a replacement for LangGraph.
- The package index in the build environment could not supply the LangGraph wheel. New actual graph tests are included but were skipped here. User's Phase 2 logs are evidence of prior live runtime, not Phase 3 live correctness.
- Python compilation and changed JS syntax checks passed. No production frontend build or browser interaction, database migration, live model/provider requests, performance/load/security audit were performed for this release.
- Mail query validation covers common explicit constraints and bounded follow-ups, not arbitrary natural-language search logic. Multiple-address/complex expressions can require clarification. Counts of filtered results are bounded. Context is per conversation and does not implement account-wide contacts or durable action state.
- Semantic private-data synthesis, general planning, persistent graph checkpoints, graph-managed approval/authorization interruptions and crash-safe cross-service execution remain future milestones. Calendar configuration and the previously observed account-lock 409 errors were not independently resolved by this release.
