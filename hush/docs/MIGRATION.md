# Baseline restoration and acceptance

## What changed

| Area | Supplied source | Standalone baseline |
| --- | --- | --- |
| Persistence | Local SQLite registry and one file per project | PostgreSQL registry and one schema per project |
| Lexical retrieval | FTS5/BM25 | PostgreSQL `tsvector`, GIN and `ts_rank_cd` |
| Semantic retrieval | Local sentence embeddings, blob storage, Python cosine | Gemini 768-dimensional embeddings, pgvector cosine SQL |
| Database access | SQLite driver and transactions | SQLAlchemy Core, psycopg, scoped transactions, pooled connections |
| Deployment | Temporary HTTP wrappers | FastAPI with the existing `/p` product contracts |
| UI | Static HTML and JavaScript | React/TypeScript/Vite layout, preserved JavaScript controller and styles |
| Action layer | Temporary mock external tools | Removed until the real agentic feature is implemented |
| Model | Fixed runtime model | Environment-configurable model; no bundled secrets |

The fact extraction prompt, validation, reconciliation, duplicate detection, version links, dependency logic, hybrid RRF, evidence packaging, source/chats lifecycle and forget planning were retained. PostgreSQL query syntax, embedding storage, project provisioning, time handling in product Ask, and the API/storage boundary were changed. The UI retains the memory inspector, theme, chat history and project management. Its internal controller has not been fully rewritten into React hooks; that is intentional to reduce migration risk.

## Data isolation

The registry is created with Alembic. Each project's schema is provisioned in the same transaction as registry insertion. Identifiers are generated and validated; the transaction-local search path contains only the project schema (PostgreSQL built-ins remain available implicitly). pgvector types and operators are schema-qualified. The application does not point at old public-schema tables. Project schemas start at `schema_version = 1`; subsequent structural revisions must explicitly upgrade each project schema, not just the registry.

No external database has been changed as part of producing this package. Use a new Neon branch, back up the old database and old local workspace, verify the migration, then decide whether to switch your active application. An existing pre-restoration Neon schema is not automatically transformed by these migrations.

## Optional: preserve your local workspace data

The source archive contained code and test fixtures, but no live product registry/project database. If you have the previous application running locally, find the directory that held its product storage (the old `HUSH_PRODUCT_DIR`, or the `hush_product` directory under the system temporary directory).

1. Stop the old application and make a consistent backup of the entire directory. Include any required journal/WAL files or use a proper database backup. Do not import from a live database. Keep the original untouched.
2. Configure a new, empty Neon namespace, then run `alembic upgrade head`. Import before provisioning the first HUSH account.
3. Preview the import. It opens only the backup files read-only, checks their integrity and expected schema, and prints counts, not content.

```powershell
python -m scripts.import_legacy_storage "C:\path\to\hush_product_backup"
```

4. After reviewing the counts, apply the import into the empty namespace:

```powershell
python -m scripts.import_legacy_storage "C:\path\to\hush_product_backup" --apply
```

The script preserves project IDs, fact IDs, sources, evidence, dependencies, version links, chat records, metadata and forget receipts. It copies no old vector blobs, rebuilds full-text entries, advances identity sequences, compares row counts and checks important references. The import transaction is all-or-nothing and refuses nonempty destinations. It does not erase the old backup or import evaluation fixtures. Historical action transcripts, if present in your real backup, remain historical only. The script targets the exact supplied legacy schema, not arbitrary older database versions.

5. Configure email, start the application, create and verify an account in the UI, explicitly assign the imported project IDs using `scripts.claim_projects` (see [Authentication](AUTHENTICATION.md)), then sign in, open System, and use the per-project index button to generate new Gemini vectors. This sends the relevant saved text to Gemini; do not reindex material you are not authorised to send. Lexical search works while vectors are missing. Do not copy embeddings from a different model into the new 768-dimensional index.

For existing pre-restoration Neon data, the schemas may have a different model. Export/inspect that schema separately before designing a compatible data migration; the new schema does not overwrite it.

## Acceptance tests on the new Neon branch

| Test | Expected outcome |
| --- | --- |
| Run `alembic upgrade head` twice | Idempotent registry migration; no records removed |
| Run `python -m scripts.check_setup` | PostgreSQL, pgvector and migration verified |
| Run optional provider check | Real LLM response and 768-dimensional Gemini vector |
| Create two projects | Different PostgreSQL schemas; no cross-project memory |
| Remember `Project Atlas budget is 100000` | Fact/source/evidence and retrieval index created; inspect receipt |
| Ask for budget | Answer grounded in stored evidence |
| Remember `Project Atlas budget is now 150000` | Current and previous version retained as appropriate |
| Ask for old and current budget | Temporal evidence and version chain retained |
| Ask a paraphrase with no shared keywords | Semantic retrieval tested with real embeddings |
| Inspect Memory timeline and Ask details | Candidate, supplied and cited items visible |
| Restart backend | Same projects, chats and memory remain |
| Repeat the same successful request ID | Existing stored turn returned, no duplicate successful turn |
| Forget the budget | Matching live fact, source, index and chat data removed/redacted, with an honest receipt |
| Delete test project | Only that project's schema removed |
| Switch off embeddings | Lexical retrieval still works, no Gemini calls |
| Start with wrong provider key | Failure visible; no fabricated facts or successful live check |

## Verification status at handoff

- Python compilation and import, API route tests, mock provider contract tests, database boundary unit tests and JS controller syntax checks: run offline.
- PostgreSQL integration suite: retained and adapted, not executed against a PostgreSQL server here (test URL and driver unavailable).
- Frontend dependency install/build and browser interaction checks: not executed; package registry unavailable here.
- Live Neon connection, extension/DDL execution, provider requests, import execution and retrieval quality against real vectors: not verified here.

References for the migration: [Gemini Embeddings API](https://ai.google.dev/api/embeddings), [pgvector on Neon](https://neon.com/docs/extensions/pgvector).

For registry upgrade `0002_accounts_integrations`, see [Integrations](INTEGRATIONS.md). Existing Neon projects are not recreated. Explicit first-account adoption is required; never adopt another person's data.
