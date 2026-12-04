"""Persistent conversations inside one project's database. Chats are a log of what was said, not a memory source:
deleting a chat never deletes memories, and a Forget redacts any chat message that carried the erased information."""
import json
from datetime import datetime

from backend.source.dal.db_session import Database
from backend.source.dal.repositories.workflow_repository import WorkflowRepository


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class ChatRepository:
    def __init__(self, database: Database) -> None:
        self.db, self.lock = database.db, database.lock

    def create(self, title: str = "New chat") -> dict:
        with self.lock, self.db:
            cur = self.db.execute("INSERT INTO conversations(title, created_ts, updated_ts) VALUES(?,?,?) RETURNING id", (title[:80] or "New chat", now_iso(), now_iso()))
        return self.get(cur.fetchone()[0])

    def get(self, cid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        return dict(r) if r else None

    def all_chats(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT c.id, c.title, c.updated_ts, (SELECT COUNT(*) FROM chat_messages m WHERE m.conversation_id=c.id) AS messages "
                "FROM conversations c ORDER BY c.updated_ts DESC, c.id DESC")]

    def rename(self, cid: int, title: str) -> bool:
        with self.lock, self.db:
            return self.db.execute("UPDATE conversations SET title=? WHERE id=?", (title.strip()[:80] or "Untitled", cid)).rowcount > 0

    def delete(self, cid: int) -> bool:
        with self.lock, self.db:
            WorkflowRepository.from_project_db(self.db).clear(cid)
            self.db.execute("DELETE FROM chat_messages WHERE conversation_id=?", (cid,))
            return self.db.execute("DELETE FROM conversations WHERE id=?", (cid,)).rowcount > 0

    def clear(self) -> None:
        with self.lock, self.db:
            WorkflowRepository.from_project_db(self.db).clear()
            self.db.execute("DELETE FROM chat_messages")
            self.db.execute("DELETE FROM conversations")

    def messages(self, cid: int) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM chat_messages WHERE conversation_id=? ORDER BY id", (cid,)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"]) if r["payload"] else None} for r in rows]

    def recent_messages(self, cid: int, limit: int = 20) -> list[dict]:
        """Bounded context for routing; do not load an entire conversation per turn."""
        limit = max(1, min(int(limit), 50))
        with self.lock:
            rows = self.db.execute("SELECT * FROM chat_messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?", (cid, limit)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"]) if r["payload"] else None} for r in reversed(rows)]

    def by_request(self, cid: int, request_id: str):
        """The (user, assistant) pair already stored for this request id, so a retry or double submit changes nothing."""
        with self.lock:
            rows = self.db.execute("SELECT * FROM chat_messages WHERE conversation_id=? AND request_id=? ORDER BY id", (cid, request_id)).fetchall()
        if len(rows) < 2:
            return None
        msgs = [{**dict(r), "payload": json.loads(r["payload"]) if r["payload"] else None} for r in rows]
        return {"user": msgs[0], "assistant": msgs[1]}

    def append(self, cid: int, role: str, mode: str, content: str, payload=None, request_id: str | None = None) -> dict:
        with self.lock, self.db:
            cur = self.db.execute("INSERT INTO chat_messages(conversation_id, role, mode, content, payload, ts, request_id) VALUES(?,?,?,?,?,?,?) RETURNING id",
                                  (cid, role, mode, content, json.dumps(payload, ensure_ascii=False) if payload is not None else None, now_iso(), request_id))
            self.db.execute("UPDATE conversations SET updated_ts=?, title=CASE WHEN title='New chat' AND CAST(? AS text)='user' THEN ? ELSE title END WHERE id=?",
                            (now_iso(), role, content[:40].strip() or "New chat", cid))
        return {"id": cur.fetchone()[0], "role": role, "mode": mode, "content": content, "payload": payload}

    def append_turn(self, cid: int, mode: str, user_text: str, assistant_text: str,
                    payload: dict, request_id: str | None = None) -> dict:
        """Commit the two conversation rows together; no orphan user turn on failure.

        Memory ingestion still has its own transaction boundary. Do not claim
        crash-safe exactly-once execution across both the memory and chat stores.
        """
        with self.lock, self.db:
            user = self.append(cid, 'user', mode, user_text, request_id=request_id)
            assistant = self.append(cid, 'assistant', mode, assistant_text, payload, request_id=request_id)
        return {'user': user, 'assistant': assistant}

    def action_message(self, cid: int, message_id: int):
        with self.lock:
            row = self.db.execute('SELECT * FROM chat_messages WHERE conversation_id=? AND id=? AND role=?',
                                  (cid, message_id, 'assistant')).fetchone()
        return {**dict(row), 'payload': json.loads(row['payload']) if row['payload'] else {}} if row else None

    def is_latest(self, cid: int, message_id: int):
        with self.lock:
            row = self.db.execute('SELECT max(id) FROM chat_messages WHERE conversation_id=?', (cid,)).fetchone()
        return bool(row and row[0] == message_id)

    def transition_action(self, cid: int, message_id: int, expected: str, status: str, content: str,
                          *, latest=False, receipt=None):
        """Atomically claim or settle a stored proposal; never replace its contents."""
        with self.lock, self.db:
            row = self.db.execute('SELECT * FROM chat_messages WHERE conversation_id=? AND id=? AND role=? FOR UPDATE',
                                  (cid, message_id, 'assistant')).fetchone()
            if not row or not row['payload'] or (latest and not self.is_latest(cid, message_id)):
                return None
            payload = json.loads(row['payload'])
            proposal = payload.get('action')
            if not isinstance(proposal, dict) or proposal.get('status') != expected:
                return None
            proposal['status'] = status
            proposal['updated_at'] = now_iso()
            if receipt:
                proposal['receipt'] = receipt
            self.db.execute('UPDATE chat_messages SET content=?,payload=? WHERE conversation_id=? AND id=?',
                            (content, json.dumps(payload, ensure_ascii=False), cid, message_id))
            self.db.execute('UPDATE conversations SET updated_ts=? WHERE id=?', (now_iso(), cid))
        return {**dict(row), 'content': content, 'payload': payload}
