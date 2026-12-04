"""Resolve a conversation's requested capability against account-owned connections.
Decisions here are deterministic; the model cannot grant itself access.
"""
from backend.source.service.integrations.providers.github_mcp import resolve_repository, requested_repository

SOURCES = {'github': ('github',), 'gmail': ('gmail',), 'calendar': ('calendar',),
           'google_workspace': ('gmail', 'calendar'), 'briefing': ('gmail', 'calendar', 'github')}
NAMES = {'github': 'GitHub', 'gmail': 'Gmail', 'calendar': 'Google Calendar'}


def action(key, kind, source, **fields):
    return {'integration_id': key, 'kind': kind, 'source': source, **fields}


def resolve_access(source, question, hint, entries, *, preferred=None):
    """Return (scope, action, human message). Never auto-authorize a resource."""
    by_id = {entry['id']: entry for entry in entries}
    repo = None
    for key in SOURCES.get(source, ()):
        item = by_id.get(key, {})
        name = NAMES[key]
        if not item.get('available'):
            return {}, action(key, 'unavailable', source), f'{name} is not available yet. I have not checked live information.'
        if item.get('status') != 'connected':
            reconnect = item.get('status') == 'reconnect_required'
            return {}, action(key, 'reconnect' if reconnect else 'connect', source), f'{"Reconnect" if reconnect else "Connect"} {name} to let me check this for you.'
        if key != 'github':
            continue
        selected = [r['name'] for r in item.get('resources', [])]
        if preferred and preferred.casefold() in {r.casefold() for r in selected}:
            repo, error = resolve_repository('https://github.com/' + preferred, None, selected)
        else:
            repo, error = resolve_repository(question, hint, selected)
        if not repo:
            if not selected:
                return {}, action(key, 'select_resource', source), 'Connect GitHub to a repository by selecting it below. Your GitHub account is already connected.'
            # Explicit unselected names must not fall through to another repo.
            if error and ('not selected' in error or 'specify a repository selected' in error):
                return {}, action(key, 'select_resource', source), 'That repository has not been selected. Choose it below if you want HUSH to access it.'
            return {}, action(key, 'choose_resource', source, options=selected[:100]), 'Which repository would you like me to check?'
    return {'repository': repo, 'external_sources': SOURCES.get(source, ())}, None, None


def recent_repository(messages):
    """Use a previous resolved scope in this conversation, not a guessed local checkout."""
    for message in reversed(messages or []):
        if message.get('role') == 'assistant':
            name = (message.get('payload') or {}).get('repository')
            if isinstance(name, str) and requested_repository('https://github.com/' + name):
                return name
    return None
