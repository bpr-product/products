# Tool calling and project investigations

## Product behaviour

Remember retains the existing storage, reconciliation and Forget flow. Ask retains the original keyword expansion, PostgreSQL hybrid retrieval, evidence and version-aware answer pipeline. Investigate is a distinct read-only product capability for questions needing multiple searches or live information. It uses the selected project only. It never writes to GitHub or memories.

The current UI has no mode selector. See [Conversation routing](CONVERSATION.md) for how these capabilities are selected automatically.

## Try with saved memories

In the unified chat, ask: `Prepare me for our Project Atlas meeting. Check the decisions, budget changes, pending commitments and evidence for the current delivery date.`

The model can call the project context tool, search memory/history and use a discovered memory ID to request evidence. The precise order is not hardcoded. Observe the backend terminal to see `[HUSH AGENT ...] start`, `model_request_payload`, `model_response_payload`, `tool_call`, `tool_result_payload` and `final_answer`. A normal Ask question should not produce those agent events.

The agent is bounded to four tool-selection rounds and at most six distinct tool executions, followed by an optional final answer-only model call. A cooperative 90-second budget prevents new calls after the limit; individual in-flight requests can run beyond it. Duplicate identical calls do not execute again. Tool errors, missing sources and execution limits are reported rather than silently trying the old Ask pipeline. A valid cited ID proves the record was returned, not that the model's inference is correct.

## Live GitHub via MCP

1. `python -m pip install -r requirements-agents.txt` in the existing virtual environment.
2. Follow [Integrations](INTEGRATIONS.md) for the account migration, GitHub App setup, OAuth connect flow and repository selection.
3. In chat, request live GitHub information (a repository URL is optional when exactly one repository is selected): `Compare the saved API integration deadline with the current issues and pull requests at https://github.com/YOUR_OWNER/YOUR_REPO. What is still unverified?`

The model receives read-only tool descriptions for memory plus GitHub. GitHub tools are exposed only for a live investigation with one server-resolved selected repository and an authenticated account context; every external execution additionally checks the user connection and selected repository authorization. The backend extracts owner/repo itself. The model cannot change the repository by supplying tool arguments. The GitHub MCP client opens a Streamable HTTP connection to the official server, initializes a session, discovers tool schemas, and calls only allowlisted `list_issues` / `list_pull_requests` with the repository and state filter. The service requests read-only mode at the server. The credential is not sent to the LLM. Returned records are reduced to short, cited snapshots of the first page (maximum ten per call), with timestamp and source links. Missing a record in a bounded list is not proof it does not exist.

No live GitHub status is verified without a successful external read. The existing LLM provider processes the resulting business data and selected memory context; use only repositories and data approved for that provider. A GitHub App user access token and local repository selection restrict access. Account ownership is enforced before retrieving memories or credentials.

## Implementation map

- `backend/source/service/projects/workspace.py`: route the unified conversation to existing capabilities, persist answer and cited evidence, no agent traces in chat history.
- `backend/source/service/agents/ask_agent.py`: bounded multi-round loop, tool argument validation, matching tool-call IDs, evidence, termination and direct terminal prints.
- `backend/source/service/agents/tools.py`: project-scoped functions using existing services. The model's focused search phrase goes straight into existing lexical + vector retrieval, without another keyword-expansion model call.
- `backend/source/service/agents/model.py`: native OpenAI-compatible requests and actual LangChain `StructuredTool`, `bind_tools`, `AIMessage`, `ToolMessage` integration. The selected model/provider is unchanged. When LangChain packages are installed, Investigate uses them with non-Gemini providers. Gemini OpenAI-compatible requests remain native to preserve thought-signature metadata. If the packages are absent, native tool calling remains available. Inspect the `engine` field in the start log.
- `backend/source/service/integrations/providers/github_mcp.py`: MCP SDK connection, discovery, allowlisting, tool invocation, response normalization. Uses the v1 MCP SDK API.
- `ui/src/App.tsx`, `controller.js`, `styles.css`: single conversation input and evidence cards, not a developer lab.

The orchestration loop is implemented explicitly in Python for learning. It is not yet a LangGraph implementation. The next planned step is to replace the explicit loop with a StateGraph and compare the execution/state semantics; then add controlled actions and approvals.

## Safety and verification

No writes are exposed. The source ZIP contains no credentials. Direct terminal logging is always active. Local loopback logs include memory data; HTTPS deployments minimise logs to metadata. Logs are not erased by Forget, so use only permitted test data locally. Source and fact dependencies are recorded for Forget to redact dependent investigation answers. GitHub snapshots are saved only as cited evidence in the chat, not ingested into long-term memory. Historical snapshots may remain in chat unless removed; they are timestamped and not presented as fresh reads. API credentials are masked in agent logs.

Tests: `python -m pytest -q`. PostgreSQL integration tests require a disposable `HUSH_TEST_DATABASE_URL`. The full model, SDK, GitHub and browser flow requires local verification with the installed dependencies and valid credentials.

References: https://docs.langchain.com/oss/python/langchain/models ; https://github.com/github/github-mcp-server/blob/main/docs/remote-server.md ; https://github.com/modelcontextprotocol/python-sdk/tree/v1.26.0 .
