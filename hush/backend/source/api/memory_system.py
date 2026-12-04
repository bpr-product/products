"""Memory service facade; keeps the existing ingestion and retrieval logic."""
import time
from backend.source.dal.db_session import Database
from backend.source.dal.repositories.memory_repository import MemoryRepository
from backend.source.dal.repositories.search_repository import SearchRepository
from backend.source.service.ai.embeddings import Embedder
from backend.source.service.ai.provider import complete
from backend.source.service.memory.ingestion import ingest, forget_message
from backend.source.service.memory.retrieval import answer_question
from backend.source.utils import config, metrics


class MemorySystem:
    def __init__(self, *, database: Database, llm_fn=None, embedder=None):
        self.llm = llm_fn or complete
        self.embedder = embedder if embedder is not None else Embedder()
        self.database = database
        self.repo = MemoryRepository(database)
        self.search = SearchRepository(database, self.repo)

    def _bounded(self, seconds):
        end = time.monotonic() + seconds
        def call(messages, **kw):
            left = end - time.monotonic()
            if left < 2:
                raise TimeoutError('Request deadline reached')
            kw['timeout'] = min(kw.get('timeout', 25), int(left))
            started = time.monotonic()
            try:
                out = self.llm(messages, **kw)
            except Exception:
                metrics.record_call(messages, '', time.monotonic() - started, ok=False)
                raise
            metrics.record_call(messages, out, time.monotonic() - started)
            return out
        return call

    def close(self):
        self.database.close()

    def reset(self):
        self.database.reset()
        self.repo.clear_tombstones()

    def add_message(self, message, *, allow_forget=True):
        ingest(self.repo, self.search, self._bounded(config.REQUEST_TIMEOUT), self.embedder, message, allow_forget=allow_forget)

    def forget_message(self, message_id, ts, text):
        forget_message(self.repo, self.search, self._bounded(config.REQUEST_TIMEOUT), self.embedder, message_id, ts, text)

    def answer(self, question, hint=None, as_of=None):
        return answer_question(self.repo, self.search, self._bounded(config.REQUEST_TIMEOUT), self.embedder, question, hint, as_of=as_of)
