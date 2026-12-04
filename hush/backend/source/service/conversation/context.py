"""Bounded, project-local conversational context. Never pass connected records to the model."""
from dataclasses import dataclass, field
from backend.source.service.agents.routing import SECRET_HINT
from backend.source.service.memory.intent import may_ask_to_forget
from backend.source.utils.text import clip, est_tokens


@dataclass
class ConversationContext:
    turns: list[dict] = field(default_factory=list)
    message_ids: set[int] = field(default_factory=set)
    fact_refs: set[int] = field(default_factory=set)
    source_refs: set[str] = field(default_factory=set)

    def dependencies(self):
        return {'context_message_ids': sorted(self.message_ids),
                'fact_refs': sorted(self.fact_refs), 'source_refs': sorted(self.source_refs)}


def build_context(messages, *, max_turns=10, max_tokens=1200):
    """Keep recent dialogue, not raw result cards, secrets, erasure targets or debug payloads.

    Prior dialogue is context only, not permission to repeat a tool or evidence of a current fact.
    Dependencies are retained for conservative Forget redaction.
    """
    context = ConversationContext()
    budget = max_tokens
    for message in reversed(messages or []):
        text = message.get('content')
        role = message.get('role')
        payload = message.get('payload') or {}
        if role not in ('user', 'assistant') or not isinstance(text, str) or not text.strip():
            continue
        if text.startswith(('[removed:', '(You asked me to forget', '(A possible erasure', '(A message containing')) or SECRET_HINT.search(text) or may_ask_to_forget(text):
            continue
        if role == 'assistant' and (payload.get('private_results') or payload.get('external_sources') or payload.get('external_request') or payload.get('connection_action') or payload.get('verification') or message.get('mode') == 'investigate'):
            continue
        # Old raw memory receipts are not a useful assistant conversation. The
        # actual user statements and current retrieved facts remain available.
        if role == 'assistant' and message.get('mode') == 'tell' and not payload.get('natural_reply'):
            continue
        content = clip(text, min(240, max(0, int(budget) - 8)))
        if not content or budget < 20:
            break
        context.turns.append({'role': role, 'content': content})
        if isinstance(message.get('id'), int):
            context.message_ids.add(message['id'])
        context.fact_refs.update(r for r in payload.get('fact_refs', []) if type(r) is int)
        context.source_refs.update(r for r in payload.get('source_refs', []) if isinstance(r, str))
        budget -= est_tokens(content) + 8
        if len(context.turns) >= max_turns:
            break
    context.turns.reverse()
    return context
