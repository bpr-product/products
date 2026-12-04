"""Feature 01: existing project-scoped HUSH services exposed as read-only tools."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from backend.source.service.integrations.providers.google_data import read_mail, read_calendar
from backend.source.service.integrations.mail_query import MailQuery, QueryClarification
from backend.source.service.agents.request_policy import mail_plan, read_follow_up
from backend.source.service.conversation.references import ReferenceContext
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from backend.source.service.integrations.providers.github_mcp import read_activity, requested_repository, failure, _trace
from backend.source.utils.text import user_view
from backend.source.dal.repositories.chat_repository import now_iso
from backend.source.utils import config
from backend.source.service.integrations.service import IntegrationError
from backend.source.service.integrations.contracts import ProviderFailure


class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class SearchArgs(Arguments):
    query: str = Field(min_length=2, max_length=240, description='Specific search phrase about the selected project')


class EvidenceArgs(Arguments):
    memory_id: int = Field(gt=0, description='Known numeric memory ID, without the F prefix. Never guess an ID.')


class GitHubArgs(Arguments):
    state: Literal["open", "closed", "all"] = Field(default="all", description="State filter for the first page of GitHub records")


MailArgs = MailQuery


class CalendarArgs(Arguments):
    start_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$', description='First local calendar date YYYY-MM-DD')
    end_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$', description='Last local calendar date, inclusive; maximum 31 days')
    future_only: bool = Field(default=False, description='Only events not yet ended; use for upcoming meetings')


class EmptyArgs(Arguments):
    pass


def fact_view(row):
    fields = ('subject', 'relation', 'value', 'kind', 'status', 'attribution', 'created_ts', 'ended_ts', 'when_date', 'predecessor_id', 'first_message_id', 'quote', 'conflict_with')
    return {'ref': 'F' + str(row['id']), 'memory_id': row['id'],
            **{k: row[k][:600] if isinstance(row[k], str) else row[k] for k in fields if k in row.keys()}}


class ToolSet:
    """The selected project is resolved by the API, never by model-generated arguments."""
    definitions = {
        'search_memory': (SearchArgs, 'Search current stored project facts and relevant source notes. Use for questions about previous decisions, commitments or preferences.'),
        'search_memory_history': (SearchArgs, 'Search current and earlier versions of a fact by topic. Use for changes, previous values and historical comparisons.'),
        'get_project_context': (EmptyArgs, 'Prepare a project briefing: recent active memories, upcoming commitments and recently revised facts in the selected project. Use for project handoffs and status summaries; not an exhaustive inventory or a live external status check.'),
        'get_source_evidence': (EvidenceArgs, 'Retrieve supporting quotes and original source details for a known memory ID obtained from a previous tool result or the user. Never guess IDs.')
    }

    def __init__(self, system, project, question=None, user_id=None, integrations=None, *, repository=None, live_requested=None, external_sources=(), timezone_name=None, discovered_resource=None, references=None, dialogue=None):
        self.system, self.project = system, project
        self.question = question
        self.references = references or ReferenceContext()
        self.dialogue = list(dialogue or [])
        self.user_id, self.integrations = user_id, integrations
        self.as_of = now_iso()
        self.timezone_name = 'UTC'
        if timezone_name:
            try:
                zone = ZoneInfo(timezone_name)
                self.timezone_name = timezone_name
                self.as_of = datetime.now(zone).isoformat(timespec='seconds')
            except (KeyError, ValueError):
                pass
        self.discovered_resource = discovered_resource
        self.external_requested = tuple(external_sources)
        self.private_requested = tuple(key for key in self.external_requested if key in ('gmail', 'calendar'))
        if self.private_requested and self.timezone_name == 'UTC':
            self.as_of = datetime.now(timezone.utc).isoformat(timespec='seconds')
        self.definitions = dict(type(self).definitions)
        self.github_requested = ('github.com/' in (question or '').lower()) if live_requested is None else live_requested
        self.github_repo = (repository or requested_repository(question or '')) if self.github_requested else None
        if self.github_repo and self.user_id and self.integrations:
            self.definitions.update({
                'get_github_issues': (GitHubArgs, 'Read the first page of live GitHub issues for the repository selected by the user and resolved by the server.'),
                'get_github_pull_requests': (GitHubArgs, 'Read the first page of live pull requests for the repository selected by the user and resolved by the server.')})
        # Private Google tools do not expose arbitrary URLs, user IDs or account IDs.
        if self.private_requested and self.user_id and self.integrations:
            # No unrelated memory retrieval for an inbox/calendar-only request.
            self.definitions = {}
            if 'gmail' in self.private_requested:
                self.definitions['get_inbox_messages'] = (MailArgs, 'Search messages by sender, recipient, subject, literal keywords, mailbox and optional dates. Omit dates unless requested. Use mailbox=sent for sent messages, all for a sender search across archived and inbox mail. For summaries choose summary; for counts count; for explicit lists list. For all messages use limit=20; results are paginated. Use only user-supplied or context-resolved filters, never invent an address, topic or date. Private previews are summarized locally.')
            if 'calendar' in self.private_requested:
                self.definitions['get_calendar_events'] = (CalendarArgs, 'Show events in the connected primary calendar within a date range in the user timezone. Results are displayed directly by HUSH.')


    def schemas(self):
        return [{'type': 'function', 'function': {'name': name, 'description': description,
                  'parameters': cls.model_json_schema()}} for name, (cls, description) in self.definitions.items()]

    def execute(self, name, args):
        if name not in self.definitions:
            return {'error': 'Unknown or unavailable tool.'}
        try:
            validated = self.definitions[name][0].model_validate(args)
        except Exception:
            return {'error': 'Invalid tool arguments.'}
        return getattr(self, name)(**validated.model_dump())

    def _search(self, query, history=False):
        s = self.system
        # The model has already formed a focused query. Do not call another LLM
        # for keyword expansion; use the existing PostgreSQL hybrid search directly.
        qvec = s.embedder.embed_one(query) if s.embedder and s.repo.has_data() else None
        diag = {}
        facts, past, sources = s.search.search(query, qvec=qvec, n_history=8, diag=diag)
        trace = {'query': query, 'semantic_used': qvec is not None, **diag}
        return {'current': [fact_view(f) for f in facts[:8]],
                'earlier_versions': [fact_view(f) for f in past[:8]] if history else [],
                'sources': [{'ref': 'S:' + r['message_id'], 'message_id': r['message_id'],
                             'text': user_view(r['text'])[:450], 'ts': r['ts'], 'origin': r['origin'], 'kind': r['kind']} for r in sources[:4]],
                'retrieval_trace': trace}

    def search_memory(self, query):
        return self._search(query)

    def search_memory_history(self, query):
        return self._search(query, history=True)

    def get_project_context(self):
        repo = self.system.repo
        today = datetime.fromisoformat(self.as_of).date()
        with repo.lock:
            rows = repo.db.execute("SELECT * FROM facts WHERE status='active' AND sensitive=0 ORDER BY id DESC LIMIT 10").fetchall()
            total = repo.db.execute("SELECT COUNT(*) FROM facts WHERE status='active' AND sensitive=0").fetchone()[0]
            revised = repo.db.execute("SELECT * FROM facts WHERE status='active' AND sensitive=0 AND predecessor_id IS NOT NULL ORDER BY id DESC LIMIT 5").fetchall()
            pending = repo.db.execute("SELECT * FROM facts WHERE status='active' AND sensitive=0 AND kind='TODO' ORDER BY when_date NULLS LAST,id LIMIT 5").fetchall()
        upcoming = repo.upcoming(today.isoformat(), (today + timedelta(days=14)).isoformat(), 6)
        changes = []
        for row in revised:
            earlier = repo.fact(row['predecessor_id'])
            if earlier and not earlier['sensitive']:
                changes.append({'current': fact_view(row), 'previous': fact_view(earlier)})
        return {'project': {'id': self.project['id'], 'name': self.project['name']},
                'active_count': total, 'latest_active_memories': [fact_view(r) for r in rows],
                'upcoming_14_days': [fact_view(r) for r in upcoming if not r['sensitive']],
                'recorded_open_todos': [fact_view(r) for r in pending], 'recent_changes': changes,
                'note': 'A bounded briefing from saved, non-private memories only. To-dos may have changed outside HUSH. It is not a complete inventory or live system status.'}

    def get_github_issues(self, state='all'):
        return self._github('list_issues', state)

    def get_github_pull_requests(self, state='all'):
        return self._github('list_pull_requests', state)

    def get_source_evidence(self, memory_id):
        repo = self.system.repo
        row = repo.fact(memory_id)
        if not row or ('sensitive' in row.keys() and row['sensitive']):
            return {'error': 'Memory not found in this project.'}
        evidence = []
        for e in repo.evidence_for(memory_id)[:8]:
            src = repo.source(e['message_id'])
            if src:
                evidence.append({'ref': 'S:' + e['message_id'], 'message_id': e['message_id'],
                                 'quote': (e['quote'] or '')[:600], 'text': user_view(src['text'])[:450], 'ts': src['ts'], 'origin': src.get('origin') if isinstance(src, dict) else src['origin']})
        return {'memory': fact_view(row), 'evidence': evidence}

    def _github(self, tool, state):
        # Repository scope and credential identity are fixed outside the LLM.
        try:
            scope = {'discovered':self.discovered_resource} if self.discovered_resource else {}
            token = self.integrations.resource_access(self.user_id, 'github', '/'.join(self.github_repo), **scope)
        except IntegrationError as exc:
            code = {403:'repository_denied', 409:'connection_required'}.get(exc.status, 'integration_unavailable')
            return failure(code, 'authorization', status=exc.status, tool=tool)
        except ProviderFailure as exc:
            return failure('integration_unavailable', 'authorization', tool=tool, exception=type(exc).__name__)
        except Exception as exc:
            return failure('integration_unavailable', 'authorization', tool=tool, exception=type(exc).__name__)
        _trace('authorization_verified', stage='authorization', name=tool)
        return read_activity(token, self.github_repo, tool, state)

    def _private_read(self, key, reader, *, continuation_scope=None):
        try:
            result = self.integrations.account_read(self.user_id, key, reader, **({'continuation_scope': continuation_scope} if continuation_scope is not None else {}))
            print('[HUSH INTEGRATION] read_completed', {'provider': key}, flush=True)
            return {'private_result': result}
        except IntegrationError as exc:
            if exc.status == 422:
                return {'error': 'Start a new search.', 'error_code': 'request_incomplete', 'clarification': 'The account changed. Please start a new email search.'}
            code = 'connection_required' if exc.status == 409 else 'integration_unavailable'
            print('[HUSH INTEGRATION] read_failed', {'provider': key, 'code': code, 'status': exc.status}, flush=True)
            return {'error': 'Could not access the connected account.', 'error_code': code, 'provider': key}
        except ProviderFailure as exc:
            print('[HUSH INTEGRATION] read_failed', {'provider': key, 'code': 'provider_failed'}, flush=True)
            return {'error': 'Could not retrieve live information.', 'error_code': 'integration_unavailable', 'provider': key}

    def plan_mail(self, args):
        query, cursor = mail_plan(args, self.question, datetime.fromisoformat(self.as_of).date(), self.references)
        if cursor and (not self.references.prior_mail.get('continuation_scope') or self.references.prior_mail.get('timezone') != self.timezone_name):
            raise QueryClarification('The previous search page is no longer valid. Please start a new search.')
        return query, cursor

    def get_inbox_messages(self, unread=False, limit=10, start_date=None, end_date=None, response='list', summary_lines=5,
                           mailbox='inbox', sender=None, recipient=None, subject=None, keywords=None):
        proposed = MailQuery(unread=unread, limit=limit, start_date=start_date, end_date=end_date,
                             response=response, summary_lines=summary_lines, mailbox=mailbox, sender=sender,
                             recipient=recipient, subject=subject, keywords=keywords)
        try:
            query, cursor = self.plan_mail(proposed.model_dump())
            # A continuation, even a count/summary without a cursor, must be
            # bound to the original connected account. Legacy unbound cards
            # require an explicit fresh search.
            follow = read_follow_up(self.question, self.references)
            binding = (self.references.prior_mail or {}).get('continuation_scope') if follow else None
            if follow and not binding:
                raise QueryClarification('Please start a new email search to verify the connected account.')
            if follow and (query.start_date or query.end_date) and self.references.prior_mail.get('timezone') != self.timezone_name:
                raise QueryClarification('The previous search used a different timezone. Please start a new dated search.')
        except (ValueError, QueryClarification) as exc:
            return {'error': 'Email search needs clarification.', 'error_code': 'request_incomplete',
                    'clarification': str(exc) if isinstance(exc, QueryClarification) else 'Please specify a valid search range.'}
        # No identities, phrases or opaque provider cursors in logs.
        print('[HUSH INTEGRATION] mail_filters', {'mailbox': query.mailbox, 'start_date': query.start_date,
              'end_date': query.end_date, 'response': query.response, 'unread': query.unread, 'limit': query.limit,
              'has_sender': bool(query.sender), 'has_recipient': bool(query.recipient),
              'has_subject': bool(query.subject), 'has_keywords': bool(query.keywords), 'continuation': bool(cursor)}, flush=True)
        return self._private_read('gmail', lambda provider, token: read_mail(provider, token,
            zone=self.timezone_name, page_token=cursor, **query.model_dump()),
            continuation_scope=binding)

    def get_briefing_mail(self):
        # Fixed bounded collection policy uses the same typed mail adapter. No
        # provider data or ranking cues are sent to an external model.
        query = MailQuery(unread=True, limit=12, response='summary', summary_lines=4)
        return self._private_read('gmail', lambda provider, token: read_mail(provider, token,
            zone=self.timezone_name, digest_style='priority', **query.model_dump()))

    def get_calendar_events(self, start_date, end_date, future_only=False):
        return self._private_read('calendar', lambda provider, token: read_calendar(provider, token, start_date, end_date, self.timezone_name, future_only))
