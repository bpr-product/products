# HUSH LLM connection repair

Stop the backend. Extract this archive into the existing HUSH root, replacing
files. Keep the existing `.env`, `.venv`, `ui` and Neon database.

In your activated PowerShell virtual environment run:

```powershell
python -m scripts.repair_llm --allow-gemini
```

The repair command sends synthetic JSON prompts only. It first tests the
configured provider with the updated HTTP client. If it works, `.env` is not
changed. If it fails, the flag explicitly permits testing Gemini generation
with the existing Gemini key and, only after a successful JSON response,
switching the LLM settings in `.env` to the verified Gemini model. Future LLM
requests would then send chat/memory context to Gemini. Do not use this flag if
your data policy requires Groq exclusively. The command without the flag only
tests your existing provider. No database calls or data changes occur.

When the repair command reports `LLM: OK`, start the backend:

```powershell
python -m uvicorn backend.main:app --reload
```

Optional independent verification:

```powershell
python -m scripts.check_setup --llm --embedding
```

The previous HTTP 403 handler suppressed the provider's detailed error code.
The new one reports recognised model restrictions and Cloudflare 1010 without
logging raw response bodies, keys or private content. The request now identifies
the actual HUSH application with its User-Agent. This may resolve a client
compatibility problem, but it cannot grant permission to a blocked model or
restore a revoked key. If neither provider accepts a synthetic call, the
command exits without changing `.env`; the printed error category identifies
the remaining external issue.

No new dependencies or migrations are required. Existing credentials are never
included in the package. Rotate any previously shared credentials.

Verification: 44 offline infrastructure/provider tests passed. Live provider
requests from the editing environment failed at the network layer; no real
provider success, database regression suite, or end-to-end run is claimed.
