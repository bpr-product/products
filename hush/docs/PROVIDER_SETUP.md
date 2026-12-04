# HUSH provider configuration repair

## Observed failure

The supplied configuration selected the OpenRouter endpoint with a Groq-format key and `openai/gpt-oss-20b`. The local API was reachable, but the upstream language model returned HTTP 401. No live requests using the supplied credentials were made during this repair.

## Apply the patch (Windows PowerShell)

1. Stop the running Uvicorn process (Ctrl+C).
2. Back up the existing source files and extract the update ZIP into the existing HUSH project root, allowing replacement of the included source files. Do **not** delete or replace your actual `.env`, `.venv`, `ui` directory or database.
3. In the project-root `.env`, replace the incorrect LLM base URL. Keep your database connection and namespace unchanged. Use a new, valid Groq key after rotating the exposed credentials.

```dotenv
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=YOUR_VALID_GROQ_API_KEY
LLM_MODEL=openai/gpt-oss-20b
LLM_REASONING_EFFORT=low
LLM_DISABLE_REASONING=false
```

`YOUR_VALID_GROQ_API_KEY` is a placeholder, not a usable key. Keep the existing `DATABASE_URL`, `HUSH_DB_NAMESPACE`, `GEMINI_API_KEY` (rotate if exposed), and embedding settings. For semantic retrieval the Gemini key is separate from the chat key. No migration or dependency change is required for this patch.

Optional provider endpoints (use a matching key and model):

| Provider | LLM_BASE_URL | Alternative credential variable |
|---|---|---|
| Groq | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| OpenRouter | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Gemini (OpenAI-compatible) | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |

`LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` are the preferred canonical settings. `OPENAI_BASE_URL`, `OPENAI_API_KEY` and `MODEL` remain supported legacy aliases. Empty values no longer mask non-empty aliases. Non-empty process environment values override the same name in `.env`; remove stale environment overrides if the checker reports conflicts. `LLM_PROVIDER` is optional; if explicitly set, it must match the base URL. Recognised key prefixes are checked before network requests, but key formats do not prove the credentials are active. Unknown key formats are not rejected solely for their format.

4. Activate the existing virtual environment and check settings. Run from the project root:

```powershell
.\.venv\Scripts\Activate.ps1
python -m scripts.check_setup --config-only
python -m scripts.check_setup --llm --embedding
```

The first command after activation makes no network calls. The second validates the database migration and performs a synthetic JSON completion and embedding request. These may use a small amount of API quota. `--no-db` can isolate provider checks if needed. A successful check reports PostgreSQL OK, LLM OK and Gemini OK. No API keys, database connection strings, raw provider responses or stored memory content are printed.

If the checker reports a stale shell setting for `LLM_BASE_URL` or `LLM_API_KEY`, remove that specific variable for the current PowerShell session, then rerun the checker:

```powershell
Remove-Item Env:LLM_BASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:LLM_API_KEY -ErrorAction SilentlyContinue
```

Only do this for values you intend to load from `.env`. Restart the backend because settings are loaded at process start.

```powershell
python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

5. Test Remember with a synthetic note such as `My project Alpha deadline is December 10, 2026.` Then use Ask to retrieve it and inspect the fact and evidence. A message saved during the earlier extraction failure is not automatically reprocessed. After correcting the provider, submit it as a **new** Remember message, not a replay of the old request ID. The source of the earlier failed extraction may still be stored; ordinary reconciliation applies when processing the new message. Forget requests are not automatically retried.

## Behaviour changes

- Provider/key mismatches are blocked before sending credentials or memory data. Groq GPT-OSS uses the provider's `reasoning_effort` and `max_completion_tokens`, with additional bounded headroom for reasoning. Internal memory requests explicitly select JSON object mode for this model. Other providers retain their existing generic chat-completion payload (with optional OpenRouter-specific reasoning control).
- HTTP 400/401/402/403/404/429/5xx, network errors, empty and truncated responses produce safe diagnostics. Raw exception/provider bodies are not included in memory logs or receipts.
- Remember keeps the established source/receipt contract: an upstream failure is recorded as `extraction: failed`, not successful fact creation. It may legitimately return an HTTP 200 with a partial-failure receipt because a source was persisted. The receipt now includes the relevant provider error and guidance. Forget safeguards remain in place. Ask and embedding failures have safe diagnostics, and lexical search remains available when embeddings fail.
- `/p/system` now includes safe LLM configuration diagnostics. `/health` remains a database health check, not a remote LLM check.
- Failed reindex requests report the embedding failure rather than silently claiming that zero records were indexed.

## Verification

Offline suite: 35 passed, 170 skipped. The skipped tests require an explicitly configured disposable PostgreSQL test database. No live Neon, Groq or Gemini requests were executed with the uploaded credentials. Verify the live providers with the setup checker before further Agentic AI work. The original uploaded archive contained secrets; rotate affected Groq, Gemini and Neon credentials. The update archive contains only source code, an example configuration without secrets, documentation and the regression tests.

References: [Groq OpenAI compatibility](https://console.groq.com/docs/openai), [Groq GPT-OSS 20B](https://console.groq.com/docs/model/openai/gpt-oss-20b), [Groq API reference](https://console.groq.com/docs/api-reference).
