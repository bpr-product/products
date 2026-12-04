# HUSH agentic upgrade

Goal: build product features solving real user problems while learning AI agents, LangChain, LangGraph and MCP. Keep developer execution detail in direct terminal logs; preserve the existing memory and data architecture.

| Stage | Product outcome | Implementation status |
|---|---|---|
| Baseline | Remember, update, forget and evidence-backed Ask | Retained Neon/pgvector/FastAPI/React stack; user confirmed setup working before upgrade |
| 1 | Focused tool selection | Implemented, offline verified |
| 2 | Investigate complex project questions | Bounded multi-round loop; LangChain adapter for compatible providers; live verification needed |
| 3 | Compare memories with live GitHub progress | Read-only MCP with account-scoped OAuth, encrypted credentials and resource selection implemented; live GitHub and database verification pending |
| 3a | Unified conversation | Automatic validated intent routing, single composer, selected repository resolution; offline tests pass |
| 4a | Unified conversation orchestration | LangGraph StateGraph, nodes, edges, transient state implemented; real runtime verification pending |
| 4b | Controlled investigation workflow and daily briefing | Implemented: graph-managed bounded tool loop, parallel read-only collection, local synthesis. User runtime logs confirmed real graph, Gmail reads, approved send and GitHub MCP; Calendar not verified |
| 4c | Context-aware agent requests | Implemented: validated mailbox search, local conversation references, pagination, approved contextual drafts, original-source verification, bounded replan and local briefing ranking. New runtime/live tests pending |
| 4d | Durable resumable actions | Implemented: scoped current-task pointers and durable PostgreSQL wait gates for authorization and approval; evidence relevance review. Real saver/database/runtime tests pending. Full reasoning state stays transient |
| 5 | Plan and replan | Planned |
| 6 | Specialist agents if justified | Planned |
| 7 | Approved write actions | First implementation: approved single-recipient Gmail send (user runtime verified); action recovery and reconciliation are next |
| 8 | HUSH MCP server | Planned |
| 9 | Evaluation and enterprise security | Ongoing |

Do not add features just to demonstrate a framework. Every feature must have a user need, working interaction, evidence, tested execution path and clear limits. Do not reintroduce the old hackathon tool runner or developer-only Tool Lab.
