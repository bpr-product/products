"""Projects, conversations and evidence-backed Remember/Ask receipts."""
import logging
import re
import time
import threading
from backend.source.dal.db_session import Database
from backend.source.service.ai.embeddings import Embedder

from backend.source.api.memory_system import MemorySystem
from backend.source.dal.repositories.chat_repository import ChatRepository
from backend.source.dal.repositories.memory_view import snapshot
from backend.source.dal.repositories.project_repository import ProjectRepository
from backend.source.service.memory.intent import may_ask_to_forget
from backend.source.service.agents.routing import SECRET_HINT
from backend.source.service.integrations.access import SOURCES
from backend.source.service.agents.graph import run_conversation
from backend.source.service.actions.service import ActionService, ActionError
from backend.source.service.workflows.service import WorkflowService, WorkflowError
from backend.source.service.workflows.lifecycle import WAIT_CONNECTION, WAIT_APPROVAL
from backend.source.utils.text import STOP, user_view
from backend.source.utils import config, metrics

MODES = {"auto", "tell", "ask", "investigate"}
CONNECTIVE = re.compile(r"^\s*(and|also|what about|how about|then|so|but)\b", re.IGNORECASE)
PRONOUN = re.compile(r"\b(it|its|that|those|them|they|he|she|him|her|there|this one)\b", re.IGNORECASE)
THIN = {"when", "where", "which", "whose", "whom", "why", "does", "tell", "show", "about", "next", "also", "then", "with"}


class WorkspaceError(Exception):
    """A request the caller got wrong (unknown project or chat, bad input): shown to the user as is."""


class Workspace:
    def __init__(self, engine, namespace=None, llm_fn=None, embedder=None, user_id=None, integrations=None):
        self.projects_repo = ProjectRepository(engine, namespace, user_id=user_id)
        self.user_id = user_id
        self.integrations = integrations
        self._llm = llm_fn
        self._embedder = embedder if embedder is not None else Embedder()
        self._systems = {}
        # One app process: serialise workspace operations, including idempotent turns and project deletion.
        self.lock = threading.RLock()
        if not self.projects_repo.list():
            try:
                self.projects_repo.create("General")
            except ValueError:
                if not self.projects_repo.list():
                    raise

    # -- projects -----------------------------------------------------------------
    def list_projects(self) -> list[dict]:
        return self.projects_repo.list()

    def create_project(self, name: str) -> dict:
        try:
            return self.projects_repo.create(name)
        except ValueError as e:
            raise WorkspaceError(str(e))

    def rename_project(self, pid: str, name: str) -> dict:
        try:
            return self.projects_repo.rename(pid, name)
        except KeyError:
            raise WorkspaceError("Unknown project.")
        except ValueError as e:
            raise WorkspaceError(str(e))

    def delete_project(self, pid: str) -> None:
        try:
            self.projects_repo.delete(pid)
        except KeyError:
            raise WorkspaceError("Unknown project.")
        system = self._systems.pop(pid, None)
        if system:
            system.close()
        if not self.projects_repo.list():
            self.projects_repo.create("General")

    def reset_all(self) -> None:
        for p in self.projects_repo.list():
            self.delete_project(p["id"])

    def system(self, pid: str) -> MemorySystem:
        try:
            schema = self.projects_repo.schema(pid)
        except KeyError:
            raise WorkspaceError("Unknown project.")
        if pid not in self._systems:
            self._systems[pid] = MemorySystem(database=Database(self.projects_repo.engine, schema),
                                               llm_fn=self._llm, embedder=self._embedder)
        return self._systems[pid]

    def _chats(self, pid: str) -> ChatRepository:
        return ChatRepository(self.system(pid).database)

    def _workflows(self, pid, chats):
        return WorkflowService.for_chat(chats, self.projects_repo.namespace, pid)

    # -- conversations ------------------------------------------------------------
    def list_chats(self, pid: str) -> list[dict]:
        return self._chats(pid).all_chats()

    def new_chat(self, pid: str) -> dict:
        return self._chats(pid).create()

    def open_chat(self, pid: str, cid: int) -> dict:
        chats = self._chats(pid)
        conv = chats.get(cid)
        if not conv:
            raise WorkspaceError("Unknown conversation.")
        return {**conv, "messages": chats.messages(cid)}

    def rename_chat(self, pid: str, cid: int, title: str) -> None:
        if not self._chats(pid).rename(cid, title):
            raise WorkspaceError("Unknown conversation.")

    def delete_chat(self, pid: str, cid: int) -> None:
        if not self._chats(pid).delete(cid):  # memories stay: a chat is a log, not the memory
            raise WorkspaceError("Unknown conversation.")

    def clear_chats(self, pid: str) -> None:
        self._chats(pid).clear()

    # -- conversation execution ---------------------------------------------------
    def send(self, pid: str, cid: int, mode: str, text: str, request_id=None, timezone_name=None, *, resume_source=None, preferred_repository=None, resume_operation=None) -> dict:
        """Validate and execute one scoped turn. Completed request IDs replay the stored pair."""
        text = (text or "").strip()
        if mode not in MODES or not text or len(text) > 4000:
            raise WorkspaceError("Write a message between 1 and 4000 characters.")
        system, chats = self.system(pid), self._chats(pid)
        if not chats.get(cid):
            raise WorkspaceError("Unknown conversation.")
        rid = re.sub(r"[^A-Za-z0-9]", "", str(request_id or ""))[:32] or None
        if rid and (done := chats.by_request(cid, rid)):
            return {**done, "replayed": True}
        workflows = self._workflows(pid, chats)
        task_anchor = workflows.anchor(cid, workflows.current(cid)) if mode == 'auto' else None
        started, automatic = time.monotonic(), mode == 'auto'
        with metrics.metering() as meter:
            result = run_conversation(self, system, chats, pid, cid, meter, text=text, mode=mode, request_id=rid,
                                      timezone_name=timezone_name, resume_source=resume_source,
                                      preferred_repository=preferred_repository, resume_operation=resume_operation, task_anchor=task_anchor)
        mode, stored_user, reply, payload, used_agent = (result[k] for k in ('mode', 'stored_user', 'reply', 'payload', 'used_agent'))
        if meter.issues:
            if not used_agent:
                payload["diagnostics"] = meter.issues
            stage = "extraction" if payload.get("extraction") == "failed" else "forget" if payload.get("extraction") == "forget_unresolved" else None
            issue = next((entry for entry in meter.issues if entry["stage"] == stage), None)
            if issue:
                if not automatic:
                    reply = payload["headline"] = reply + " " + issue["message"]
                    if stage == "extraction":
                        reply = payload["headline"] = reply + " After fixing the provider, send the information again."
                else:
                    print('[HUSH CONVERSATION] operation_failed', stage, flush=True)
        usage = {**meter.summary(), "latency_ms": round((time.monotonic() - started) * 1000)}
        if automatic:
            print("[HUSH ROUTER] completed", {"route": mode, **usage}, flush=True)
        elif used_agent:
            logging.getLogger("uvicorn.error.hush.agent").info("HUSH agent usage %s", usage)
        else:
            payload["usage"] = usage
        try:
            turn = workflows.commit_turn(cid, mode, stored_user, reply, payload, rid,
                                         continuing=result.get('task_continuation', False))
        except Exception as exc:
            print(f"[HUSH GRAPH {result['run_id']}] persistence_failed", type(exc).__name__, flush=True)
            raise
        print(f"[HUSH GRAPH {result['run_id']}] turn_committed", flush=True)
        return turn

    def resume(self, pid, cid, message_id, request_id, repository=None, timezone_name=None):
        """Resume only the latest server-recorded pending request in this owned chat.
        The client cannot supply the source, question, tool or credential.
        """
        chats = self._chats(pid)
        rid = re.sub(r"[^A-Za-z0-9]", "", str(request_id or ""))[:32]
        if not rid:
            raise WorkspaceError("Missing request identifier.")
        if done := chats.by_request(cid, rid):
            return {**done, 'replayed': True}
        recent = chats.recent_messages(cid, limit=2)
        if len(recent) != 2 or recent[-1]['id'] != message_id or recent[-1]['role'] != 'assistant' or recent[-2]['role'] != 'user':
            raise WorkspaceError('This request is no longer current. Ask your question again.')
        pending = (recent[-1].get('payload') or {}).get('connection_action') or {}
        source = pending.get('source')
        if source not in SOURCES or pending.get('integration_id') not in SOURCES[source]:
            raise WorkspaceError('There is no connected-account request to continue.')
        if repository is not None:
            if pending.get('integration_id') != 'github' or pending.get('kind') not in ('select_resource', 'choose_resource'):
                raise WorkspaceError('That repository selection is not applicable.')
            entry = next((i for i in self.integrations.list(self.user_id) if i['id'] == 'github'), None)
            selected = [r['name'] for r in entry['resources']] if entry and entry['status'] == 'connected' else []
            if repository.casefold() not in {r.casefold() for r in selected}:
                raise WorkspaceError('Choose an authorised repository first.')
        text = recent[-2]['content']
        if not isinstance(text, str) or SECRET_HINT.search(text) or may_ask_to_forget(text):
            raise WorkspaceError('Ask your question again.')
        try:
            self._workflows(pid, chats).resume_gate(cid, recent[-1], WAIT_CONNECTION, 'continue')
        except WorkflowError as exc:
            raise WorkspaceError(str(exc)) from None
        return self.send(pid, cid, 'auto', text, rid, timezone_name, resume_source=source, preferred_repository=repository,
                         resume_operation=pending.get('operation'))

    def decide_action(self, pid, cid, message_id, decision):
        # Project ownership is checked by _chats; the API also requires a
        # current account session, matching origin and a per-account lock.
        chats = self._chats(pid)
        workflows = self._workflows(pid, chats)
        message = chats.action_message(cid, message_id)
        proposal = (message or {}).get('payload', {}).get('action') or {}
        try:
            if proposal.get('status') == 'pending' and decision in ('approve', 'cancel'):
                # Old pending cards may be cancelled, but never approved after
                # another request. Current proposals pass the durable gate.
                if decision == 'approve':
                    workflows.resume_gate(cid, message, WAIT_APPROVAL, decision)
                elif chats.is_latest(cid, message_id):
                    try:
                        workflows.resume_gate(cid, message, WAIT_APPROVAL, decision)
                    except WorkflowError:
                        # Cancellation never writes to a provider. A failed
                        # checkpoint or earlier unexecuted approval must not
                        # prevent revoking the pending proposal.
                        print('[HUSH WORKFLOW] cancel_without_checkpoint', flush=True)
            result = ActionService(self.integrations, self.user_id).decide(chats, cid, message_id, decision)
            if result:
                workflows.settle_action(cid, result)
        except (ActionError, WorkflowError) as exc:
            raise WorkspaceError(str(exc)) from None
        if not result:
            raise WorkspaceError('Unknown action.')
        return result

    def _tool_answer(self, system, out, hint):
        # Keep the existing evidence UI and Forget dependencies; do not save agent traces.
        details = self._ask_view(system, [{"step": "answer", "cited": out["cited"]}])
        evidence = {}
        for c in details["cited"]:
            if c["kind"] == "source" and c["source_kind"] == "chat":
                c["quote"] = user_view(c["quote"])
            quotes = evidence.setdefault(c["message_id"], [])
            if c["quote"] not in quotes:
                quotes.append(c["quote"])
        return out["answer"], {
            "evidence": [{"message_id": mid, "text": " ... ".join(quotes)} for mid, quotes in evidence.items()],
            "cited": details["cited"], "follow_up_of": hint,
            # Conservative: forgetting any supplied memory also redacts this answer.
            "fact_refs": sorted(set(details["fact_refs"]) | set(out["supplied_fact_refs"])),
            "source_refs": out.get("supplied_source_refs", []),
            "external_sources": out.get("external_sources", []),
            "private_results": out.get("private_results", []),
            "investigation_status": out.get("investigation_status", "complete")
        }

    @staticmethod
    def _follow_up_hint(chats: ChatRepository, cid: int, text: str, *, recent=None):
        """For a thin question ("and with whom?", "when is it?", "where?") in a chat that already had an Ask: the previous
        QUESTION, as a hint about what 'it' or 'that' means. A question that carries its own subject is never a follow-up.
        The hint is never evidence and the previous answer is not used at all."""
        own = {w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in STOP and w not in THIN}
        if len(text.split()) > 12 or not (CONNECTIVE.match(text) or not own or (PRONOUN.search(text) and len(own) <= 1)):
            return None
        prior = [m["content"] for m in (recent if recent is not None else chats.messages(cid)) if m["role"] == "user" and m["mode"] in {"ask", "investigate"} and not m["content"].startswith(("[removed", "("))]
        return prior[-1][:200] if prior else None

    # -- Ask details: what was retrieved, supplied and cited, with the memories behind them -----------------
    def _label(self, system: MemorySystem, ref: str) -> dict:
        if ref.startswith("F") and ref[1:].isdigit():
            f = system.repo.fact(int(ref[1:]))
            return {"label": f"{f['subject']} · {f['relation']}: {f['value']}", "status": f["status"], "kind": f["kind"]} if f else {"label": "(removed)"}
        src = system.repo.source(ref[2:])
        return {"label": ((src["text"] if src else "") or "(source text not kept)")[:110], "status": "source", "kind": "source"}

    def _ask_view(self, system: MemorySystem, trace: list) -> dict:
        step = lambda name: next((t for t in trace if t["step"] == name), {})  # noqa: E731
        expand, semantic, retrieve, supply, answer = step("expand"), step("semantic"), step("retrieve"), step("supply"), step("answer")
        cited = []
        for ref in answer.get("cited", []):
            if ref.startswith("F") and (f := system.repo.fact(int(ref[1:]))):
                src = system.repo.source(f["first_message_id"])
                cited.append({"ref": ref, "fact_id": f["id"], "label": f"{f['subject']} · {f['relation']}: {f['value']}", "quote": f["quote"],
                              "kind": f["kind"], "attribution": f["attribution"], "status": f["status"], "message_id": f["first_message_id"],
                              "source_kind": src["kind"] if src else None, "source_origin": src["origin"] if src else None,
                              "noted": f["created_ts"], "replaced": f["ended_ts"]})
            elif ref.startswith("S:"):
                src = system.repo.source(ref[2:])
                cited.append({"ref": ref, "fact_id": None, "label": "source message", "quote": ((src["text"] if src else "") or "")[:300],
                              "kind": "source", "attribution": src["origin"] if src else None, "status": "source", "message_id": ref[2:],
                              "source_kind": src["kind"] if src else None, "source_origin": src["origin"] if src else None})
        # Only facts the answer cited tie a whole answer to a fact: an uncited candidate that is later erased is removed from the
        # answer's retrieval list instead (see MemoryRepository.redact_chats), so unrelated answers are not redacted.
        return {"fact_refs": sorted({c["fact_id"] for c in cited if c["fact_id"]}), "flow": {"expansion": {"terms": expand.get("terms"), "error": expand.get("error")}, "semantic_used": semantic.get("used"),
                         "lexical": retrieve.get("lexical"), "semantic_hits": retrieve.get("semantic"), "fused": retrieve.get("fused"),
                         "rrf_applied": retrieve.get("rrf_applied"),
                         "candidates": [{**c, **self._label(system, c["ref"])} for c in retrieve.get("candidates", [])],
                         "supplied": [{"ref": r, **self._label(system, r)} for r in supply.get("supplied", [])],
                         "supplied_tokens": supply.get("est_tokens"), "extra": [t for t in trace if t["step"] in ("parts", "agenda", "read_only", "abstain")]},
                "cited": cited}

    # -- receipts: what a Tell really did, from before/after states, never from the model's say-so -----------
    @staticmethod
    def _state(system: MemorySystem) -> dict:
        with system.repo.lock:
            facts = {r["id"]: dict(r) for r in system.repo.db.execute(
                "SELECT f.id, f.subject, f.relation, f.value, f.status, f.conflict_with, f.predecessor_id, "
                "(SELECT COUNT(*) FROM evidence e WHERE e.fact_id=f.id) AS ev FROM facts f")}
            forget_max = system.repo.db.execute("SELECT COALESCE(MAX(id), 0) FROM forget_log").fetchone()[0]
        return {"facts": facts, "forget_max": forget_max}

    def _receipt(self, system: MemorySystem, before: dict, mid: str) -> dict:
        after = self._state(system)
        text = lambda f: f"{f['subject']} · {f['relation']}: {f['value']}"  # noqa: E731
        b, a = before["facts"], after["facts"]
        new = {i: f for i, f in a.items() if i not in b}
        updated = [{"was": text(b[f["predecessor_id"]]), "now": text(f), "fact": i} for i, f in new.items()   # real version links only
                   if f["predecessor_id"] in b and b[f["predecessor_id"]]["status"] == "active" and a[f["predecessor_id"]]["status"] == "superseded"]
        new_versions = {u["fact"] for u in updated}
        saved = [text(f) for i, f in new.items() if f["status"] == "active" and i not in new_versions]
        history = [text(f) for f in new.values() if f["status"] != "active"]
        stale = [text(b[i]) for i, f in a.items() if i in b and b[i]["status"] == "active" and f["status"] == "stale"]
        again = [text(f) for i, f in a.items() if i in b and f["ev"] > b[i]["ev"] and f["status"] == "active"]
        conflicts = [text(f) for f in new.values() if f["conflict_with"]]
        with system.repo.lock:
            rows = system.repo.db.execute("SELECT facts_removed, sources_removed, verified, problems FROM forget_log WHERE id>?", (before["forget_max"],)).fetchall()
        src = system.repo.source(mid)
        extraction = src["extraction"] if src else "unknown"
        kept = bool(src and src["text"])  # the raw message stays searchable even when no fact was extracted from it
        removed, erased = sum(r["facts_removed"] for r in rows), sum(r["sources_removed"] for r in rows)
        verified, problems = (all(r["verified"] for r in rows), sum(r["problems"] for r in rows)) if rows else (None, 0)
        if extraction == "forget_unresolved":
            headline = "I couldn't work out what to forget, so nothing was removed. Please say it again more specifically."
        elif rows and removed + erased:
            headline = (f"Forgot {removed} fact(s) and erased {erased} source(s). No matching content remains in the live application tables checked." if verified else
                        f"Removed {removed} fact(s) and {erased} source(s), but the removal check found {problems} problem(s): something may remain, "
                        "so treat it as not fully forgotten.")
        elif extraction == "forget_request":
            headline = "I found nothing stored that matches, so nothing was removed."
        elif extraction == "failed":
            headline = "I couldn't process that just now (the model was unavailable), so no facts were saved. The message itself is kept as a searchable source."
        elif saved or updated or again or history:
            bits = [f"saved {len(saved)}" if saved else "", f"updated {len(updated)}" if updated else "",
                    f"already knew {len(again)}" if again else "", f"kept {len(history)} as history" if history else ""]
            headline = "Done: " + ", ".join(x for x in bits if x) + "." + (" The message itself is also kept as a searchable source." if kept else "")
        elif extraction == "skipped":
            headline = "Nothing to remember in that. The message is kept as a searchable source, but no memory was saved."
        else:
            headline = "No structured facts were extracted from that. The message itself is kept as a searchable source, so Ask can still find it, but nothing was saved as a memory."
        return {"headline": headline, "extraction": extraction, "saved": saved, "updated": updated, "history": history, "stale": stale,
                "already_known": again, "conflicts": conflicts, "forgotten": removed, "sources_erased": erased, "source_kept": kept,
                "fact_refs": sorted(set(new) | {f["predecessor_id"] for f in new.values() if f["predecessor_id"]}
                                    | {i for i, f in a.items() if i in b and (f["status"] == "stale" or f["ev"] > b[i]["ev"])}),
                "verification": None if verified is None else {"verified": bool(verified), "problems": problems}}

    # -- memory timeline, inspection, indexing -----------------------------------------------------------
    def memory(self, pid: str) -> dict:
        return snapshot(self.system(pid).database.db)

    def memory_item(self, pid: str, fid: int) -> dict:
        repo = self.system(pid).repo
        f = repo.fact(fid)
        if not f:
            raise WorkspaceError("Unknown memory.")
        short = lambda r: {"id": r["id"], "label": f"{r['subject']} · {r['relation']}: {r['value']}", "status": r["status"],  # noqa: E731
                           "noted": r["created_ts"], "ended": r["ended_ts"], "quote": r["quote"]}
        evidence = []
        for e in repo.evidence_for(fid):
            src = repo.source(e["message_id"])
            evidence.append({"message_id": e["message_id"], "quote": e["quote"], "source_kind": src["kind"] if src else None,
                             "origin": src["origin"] if src else None, "ts": src["ts"] if src else None,
                             "source_text": ((src["text"] if src else "") or "(source text not kept)")[:600]})
        chain, cur, seen = [], f["predecessor_id"], set()
        while cur and cur not in seen:
            seen.add(cur)
            row = repo.fact(cur)
            if not row:
                break
            chain.append(short(row))
            cur = row["predecessor_id"]
        with repo.lock:
            parents = [r[0] for r in repo.db.execute("SELECT parent_id FROM dependencies WHERE child_id=?", (fid,))]
            children = [r[0] for r in repo.db.execute("SELECT child_id FROM dependencies WHERE parent_id=?", (fid,))]
            successors = [r[0] for r in repo.db.execute("SELECT id FROM facts WHERE predecessor_id=?", (fid,))]
        return {"fact": {k: f[k] for k in ("id", "kind", "subject", "relation", "value", "attribution", "when_date", "when_ts", "status",
                                           "created_ts", "ended_ts", "quote", "sensitive", "conflict_with", "cardinality", "first_message_id")},
                "evidence": evidence, "earlier_versions": chain, "replaced_by": successors,
                "derived_from": [short(repo.fact(i)) for i in parents if repo.fact(i)],
                "derived_facts": [short(repo.fact(i)) for i in children if repo.fact(i)]}

    def _index_counts(self, system: MemorySystem) -> dict:
        db = system.repo.db
        with system.repo.lock:
            n = lambda q: db.execute(q).fetchone()[0]  # noqa: E731
            return {"facts": n("SELECT COUNT(*) FROM facts"), "facts_indexed": n("SELECT COUNT(*) FROM embeddings WHERE ref LIKE 'f:%'"),
                    "sources": n("SELECT COUNT(*) FROM sources WHERE text != ''"), "sources_indexed": n("SELECT COUNT(*) FROM embeddings WHERE ref LIKE 's:%'")}

    def reindex(self, pid: str) -> dict:
        """Embeds whatever has no vector yet (for example after the model became available). No language-model calls."""
        system = self.system(pid)
        emb = system.embedder
        if not getattr(emb, "available", False):
            raise WorkspaceError("Semantic search is not available: " + (getattr(emb, "error", "") or "no embedding model"))
        have = {r[0] for r in system.repo.db.execute("SELECT ref FROM embeddings")}
        todo = {f"f:{r['id']}": f"{r['subject']} {r['relation']} {r['value']} {r['quote']}" for r in system.repo.db.execute("SELECT * FROM facts")}
        todo.update({f"s:{r['message_id']}": r["text"][:500] for r in system.repo.db.execute("SELECT * FROM sources WHERE text != ''")})
        todo = {k: v for k, v in todo.items() if k not in have}
        vecs = emb.embed(list(todo.values())) if todo else []
        if todo and vecs is None:
            raise WorkspaceError(getattr(emb, "error", "") or "Embedding request failed. Check GEMINI_API_KEY and provider access.")
        for ref, vec in zip(todo, vecs or []):
            system.repo.put_embedding(ref, vec)
        return {"indexed_now": len(vecs or []), "still_missing": len(todo) - len(vecs or []), **self._index_counts(system)}

    def system_info(self) -> dict:
        emb = self._embedder
        ready = bool(getattr(emb, "available", False)) if emb else False
        per_project = []
        for p in self.projects_repo.list():
            per_project.append({"id": p["id"], "name": p["name"], **self._index_counts(self.system(p["id"]))})
        return {"projects": len(per_project), "root": f"PostgreSQL / {self.projects_repo.namespace}", "model": config.MODEL,
                "model_configured": bool(config.API_KEY and config.MODEL), "llm": config.safe_config(),
                "semantic": {"ready": ready, "model": config.EMBED_MODEL,
                             "reason": getattr(emb, "error", "") or ("Last embedding request succeeded" if getattr(emb, "verified", False) else "Configured; not yet live-verified" if ready else "Unavailable")},
                "index": per_project}
