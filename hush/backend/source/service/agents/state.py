"""Request-local workflow data. Runtime services and credentials are not graph state."""
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from backend.source.api.memory_system import MemorySystem
from backend.source.dal.repositories.chat_repository import ChatRepository
from backend.source.utils.metrics import Meter


Route = Literal['remember', 'forget', 'lookup', 'investigate', 'action', 'conversation', 'restricted', 'briefing']


class ContextData(TypedDict):
    turns: list[dict]
    context_message_ids: list[int]
    fact_refs: list[int]
    source_refs: list[str]


class TurnState(TypedDict, total=False):
    """Only data, never database sessions, service objects, access tokens or callables.

    Reasoning state stays transient. Durable wait gates use a separate minimal state
    schema and authoritative message references; private data never enters checkpoints.
    """
    text: str
    mode: str
    automatic: bool
    request_id: str | None
    timezone_name: str | None
    resume_source: str | None
    resume_operation: str | None
    preferred_repository: str | None
    stored_user: str
    context: ContextData
    references: dict
    hint: str | None
    previous_repository: str | None
    decision: dict
    route: Route
    scope: dict
    tool_options: dict
    investigation_ready: bool
    used_agent: bool
    reply: str
    payload: dict


@dataclass(frozen=True)
class TurnContext:
    """Server-created dependencies, scoped to an already authorized project and chat.

    The compiled graph can be shared across requests; this context never is.
    Workspace is the existing facade providing evidence views and memory receipts.
    """
    workspace: Any
    system: MemorySystem
    chats: ChatRepository
    project_id: str
    conversation_id: int
    run_id: str
    meter: Meter
    task_anchor: dict | None = None
