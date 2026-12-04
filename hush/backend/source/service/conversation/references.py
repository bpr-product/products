"""Resolve user-authored references without copying provider records into prompts.

A reference is not authority to act. Writes still require a current command,
connection permission and approval. Ambiguity is represented explicitly.
"""
import re
from dataclasses import dataclass
from backend.source.service.actions.email import ADDRESS, address

REFERENCE = re.compile(r'\b(?:same (?:person|sender|recipient|email|address|contact)|him|her|them|that person|that address|another (?:one|email|mail)|my other (?:email|address))\b', re.I)
FOLLOW_UP = re.compile(r'\b(?:them|those|these|same (?:emails?|messages?|sender|search)|next page|more results|summari[sz]e (?:it|that)|how many (?:of them|of those))\b', re.I)


def addresses(text):
    found = set()
    for value in ADDRESS.findall(text or ''):
        try:
            found.add(address(value))
        except ValueError:
            continue
    return sorted(found)


@dataclass(frozen=True)
class ReferenceContext:
    contacts: tuple[str, ...] = ()
    message_ids: tuple[int, ...] = ()
    prior_mail: dict | None = None
    focus_contact: str | None = None

    def as_data(self):
        return {'contacts': list(self.contacts), 'message_ids': list(self.message_ids), 'prior_mail': self.prior_mail, 'focus_contact': self.focus_contact}

    @classmethod
    def from_data(cls, data):
        data = data or {}
        return cls(tuple(data.get('contacts', [])), tuple(data.get('message_ids', [])), data.get('prior_mail'), data.get('focus_contact'))

    def resolve_contact(self, text, *, alias=None):
        if alias:
            explicit_alias = addresses(alias)
            if explicit_alias:
                return explicit_alias[0] if len(explicit_alias) == 1 else None
            matching = [a for a in self.contacts if a.split('@', 1)[0].casefold() == alias.casefold()]
            if matching:
                return matching[0] if len(matching) == 1 else None
            if alias.casefold() not in ('him', 'her', 'them', 'same', 'that'):
                return None
        else:
            explicit = addresses(text)
            if explicit:
                return explicit[0] if len(explicit) == 1 else None
        if REFERENCE.search(text):
            # A direct previous action/search is stronger than a bag of old
            # mentions. Never equate a relative identity such as my other email
            # with an unrelated contact.
            if re.search(r'\bmy other (?:email|address)\b', text, re.I):
                return None
            if self.focus_contact:
                return self.focus_contact
        return None


def load_references(messages, dialogue, *, task_anchor=None):
    """Resolve against the active durable task anchor, or the latest legacy turn.

    A failed continuation does not replace its validated query. An unrelated
    new task does. Only the owned, non-redacted assistant anchor is supplied by
    the workflow service; this function never reads another chat.
    """
    contacts = set()
    for turn in dialogue.turns:
        if turn['role'] == 'user':
            contacts.update(addresses(turn['content']))
    prior, focus = None, None
    deps = set(dialogue.message_ids)
    message = task_anchor or next((m for m in reversed(messages or []) if m.get('role') == 'assistant'), None)
    if message and message.get('role') == 'assistant':
        payload = message.get('payload') or {}
        if not str(message.get('content', '')).startswith('[removed:') and payload.get('external_request') == 'gmail':
            proposal = payload.get('action') or {}
            candidate = None
            if proposal.get('status') in ('pending', 'sent'):
                candidate = (proposal.get('draft') or {}).get('to')
            elif proposal.get('status') is None:
                candidate = (payload.get('action_context') or {}).get('recipient')
            if candidate:
                try:
                    focus = address(candidate)
                except ValueError:
                    pass
            for result in payload.get('private_results', []):
                if isinstance(result, dict) and result.get('provider') == 'gmail' and isinstance(result.get('query'), dict):
                    prior = dict(result['query'])
                    # Opaque binding and cursor stay local. Both empty and
                    # non-empty searches have an identity and observation time.
                    if isinstance(result.get('continuation_scope'), str):
                        prior['continuation_scope'] = result['continuation_scope']
                    if isinstance(result.get('next_page_token'), str):
                        prior['next_page_token'] = result['next_page_token']
                    prior['timezone'] = result.get('timezone')
                    prior['result_count'] = result.get('count')
                    prior['result_limited'] = bool(result.get('limited'))
                    if isinstance(message.get('id'), int):
                        prior['message_id'] = message['id']
                    values = {v for key in ('sender', 'recipient') if isinstance(v := prior.get(key), str) and '@' in v}
                    if len(values) == 1:
                        try:
                            focus = address(next(iter(values)))
                        except ValueError:
                            pass
                    break
            if (focus or prior is not None) and isinstance(message.get('id'), int):
                deps.add(message['id'])
                if focus:
                    contacts.add(focus)
    return ReferenceContext(tuple(sorted(contacts)), tuple(sorted(deps)), prior, focus)
