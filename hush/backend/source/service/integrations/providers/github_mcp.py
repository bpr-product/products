"""Read-only GitHub MCP adapter. Repository scope is resolved from the user's selected resources,
not by the model. No GitHub credentials or memory text enter the MCP payload.
"""
import asyncio
import json
import re
import httpx
from datetime import datetime, timezone
from backend.source.utils import config

URL = 'https://api.githubcopilot.com/mcp/readonly'
REPO_URL = re.compile(r'https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})(?=$|[\s),;!?/#])', re.I)
ALLOWED = {'list_issues', 'list_pull_requests'}

# Fixed, provider-specific projections. Never send a union of issue and PR
# fields; newer GitHub MCP schemas validate every requested field against an enum.
COMMON_FIELDS = ('number', 'title', 'state', 'updated_at', 'assignees', 'user', 'body')
TOOL_FIELDS = {'list_issues': COMMON_FIELDS, 'list_pull_requests': COMMON_FIELDS + ('closed_at', 'merged_at', 'draft', 'head', 'base')}
ERROR_MESSAGES = {
    'dependency_missing': 'The GitHub MCP client is not installed on the server. Install requirements-agents.txt.',
    'connection_required': 'Connect or reconnect GitHub in Integrations.',
    'repository_denied': 'The selected repository could not be verified. Check its GitHub App installation and permissions in Integrations.',
    'integration_unavailable': 'I could not verify your GitHub connection right now. Try again.',
    'mcp_unauthorized': 'Your GitHub account is connected, but the live check was not authorized. Try again or review the connection.',
    'mcp_forbidden': 'GitHub did not allow this read. Review the repository permissions.',
    'mcp_not_found': 'GitHub could not find the requested information.',
    'mcp_rate_limit': 'GitHub is rate-limiting requests. Try again later.',
    'mcp_timeout': 'GitHub did not respond in time. Try again.',
    'mcp_network': 'I could not reach GitHub. Try again shortly.',
    'mcp_tool_unavailable': 'This GitHub feature is temporarily unavailable.',
    'mcp_schema': 'GitHub could not complete this request. Try again later.',
    'mcp_tool_error': 'GitHub could not return this information. Try again later.',
    'mcp_response': 'I could not verify the information returned by GitHub.',
    'mcp_failed': 'I could not complete the live GitHub check. Try again.',
    'mcp_http_error': 'GitHub did not complete the request. Try again later.',
}


class MCPFailure(Exception):
    def __init__(self, code, stage, *, status=None):
        super().__init__(code)
        self.code, self.stage, self.status = code, stage, status


def failure(code, stage, *, status=None, tool=None, exception=None):
    _trace('failed', code=code, stage=stage, http_status=status, name=tool, error=exception)
    return {'error': ERROR_MESSAGES[code], 'error_code': code, 'stage': stage}



def requested_repository(question):
    found = {(m[1].lower(), m[2].rstrip('.').removesuffix('.git').lower()) for m in REPO_URL.finditer(question)}
    found = {r for r in found if r[1] not in ('', '.', '..')}
    return next(iter(found)) if len(found) == 1 else None



def resolve_repository(question, hint, selected):
    """Resolve at most one selected repository, never a model-generated name.
    Explicit URLs/names take precedence. Ambiguity requires clarification.
    The MCP access path still revalidates the repository with GitHub.
    """
    available = {}
    for name in selected:
        if not isinstance(name, str):
            continue
        repo = requested_repository('https://github.com/' + name)
        if repo and '/'.join(repo).casefold() == name.casefold():
            available[repo] = name
    if not available:
        return None, 'Connect GitHub and select a repository in Integrations first. I have not checked live activity.'
    explicit = requested_repository(question)
    if 'github.com/' in question.lower():
        if explicit is None:
            return None, 'Which single GitHub repository should I check? Please include its repository URL.'
        if explicit not in available:
            return None, 'That repository is not selected in your GitHub integration. Add it in Integrations before I can check it.'
        return explicit, None
    # Full owner/repository names in the user's own text are also accepted.
    names = {m.group(0).rstrip('.').casefold() for m in re.finditer(r'(?<![\w./-])[A-Za-z0-9-]+/[A-Za-z0-9_.-]+(?![\w./-])', question)}
    matches = [repo for repo in available if '/'.join(repo).casefold() in names]
    if len(matches) == 1 and len(names) == 1:
        return matches[0], None
    if len(names) > 1:
        return None, 'Which one of those GitHub repositories should I check first?'
    # Never silently use a different repository when the user explicitly names
    # an unselected one. A short follow-up can reuse a prior explicit URL.
    if names:
        return None, 'Please specify a repository selected in Integrations. I have not checked live activity.'
    # A unique short name is useful when the user refers to a repository by
    # name (rather than a URL); exclude generic short words such as "repo".
    short_matches = [repo for repo in available if len(repo[1]) >= 3 and repo[1] not in ('repo','git','issues','pull','branch') and
                     re.search(r'(?<![\w.-])' + re.escape(repo[1]) + r'(?![\w-]|\.[\w.-])', question, re.I)]
    if len(short_matches) == 1:
        return short_matches[0], None
    if len(short_matches) > 1:
        return None, 'Which of those GitHub repositories should I check?'
    # A named but unselected short repository must not silently resolve to the
    # sole selected repository. Only parse explicit "repo NAME" wording.
    named = re.search(r'\b(?:repo(?:sitory)?)\s+["`]?([A-Za-z0-9_.-]+)', question, re.I)
    if named and named[1].casefold() not in {'or','and','has','have','is','are','in','for','with','to','now','please','today','this','that','currently'}:
        return None, 'That repository is not selected in your GitHub integration.'
    previous = requested_repository(hint or '')
    if previous and previous in available:
        return previous, None
    if len(available) == 1:
        return next(iter(available)), None
    choices = ', '.join(list(available.values())[:8])
    suffix = ' (or another selected repository)' if len(available) > 8 else ''
    return None, f'Which GitHub repository should I check? {choices}{suffix}. I have not checked live activity.'

def _trace(event, **data):
    if config.APP_URL.startswith('https://'):
        data = {k:v for k,v in data.items() if k in ('names','name','error','stage','code','http_status','method','status')}
    print('[HUSH MCP]', event, json.dumps(data, ensure_ascii=True, default=str), flush=True)


def _arguments(repo, tool, state, schema):
    properties = schema.get('properties', {})
    if not {'owner', 'repo'} <= set(properties):
        raise MCPFailure('mcp_schema', 'arguments')
    args = {'owner': repo[0], 'repo': repo[1]}
    if 'perPage' in properties:
        args['perPage'] = 10
    if state != 'all' or tool == 'list_pull_requests':
        if 'state' not in properties:
            raise MCPFailure('mcp_schema', 'arguments')
        value = state.upper() if tool == 'list_issues' else state.lower()
        choices = properties['state'].get('enum') or []
        if choices:
            value = next((v for v in choices if str(v).casefold() == value.casefold()), None)
            if value is None:
                raise MCPFailure('mcp_schema', 'arguments')
        args['state'] = value
    # Use the advertised enum when present. If the server doesn't specify a
    # field enum, omit the optional projection rather than guess field names.
    enum = properties.get('fields', {}).get('items', {}).get('enum') or []
    if {'number', 'title', 'state'} <= set(enum):
        args['fields'] = [f for f in TOOL_FIELDS[tool] if f in enum]
    if not set(schema.get('required', [])) <= set(args):
        raise MCPFailure('mcp_schema', 'arguments')
    return args


def _exception_leaves(exc):
    children = getattr(exc, 'exceptions', ())
    if children:
        for child in children:
            yield from _exception_leaves(child)
    else:
        yield exc


def _http_code(status):
    return {401:'mcp_unauthorized', 403:'mcp_forbidden', 404:'mcp_not_found', 429:'mcp_rate_limit'}.get(status, 'mcp_http_error')


def _transport_failure(exc, stage, status=None):
    leaves = list(_exception_leaves(exc))
    known = next((e for e in leaves if isinstance(e, MCPFailure)), None)
    if known:
        return known
    if status is None:
        status = next((e.response.status_code for e in leaves if isinstance(e, httpx.HTTPStatusError)), None)
    if status is not None and status >= 400:
        return MCPFailure(_http_code(status), stage, status=status)
    if any(isinstance(e, (TimeoutError, httpx.TimeoutException)) for e in leaves):
        return MCPFailure('mcp_timeout', stage)
    if any(isinstance(e, httpx.RequestError) for e in leaves):
        return MCPFailure('mcp_network', stage)
    return MCPFailure('mcp_failed', stage)


def _tool_error(result):
    # Provider text is untrusted and may contain private information. Classify
    # known conditions, never print the raw text or headers.
    text = ' '.join(str(getattr(b, 'text', ''))[:1000] for b in result.content[:4]).lower()
    if 'rate limit' in text or '429' in text:
        return 'mcp_rate_limit'
    if 'bad credentials' in text or '401' in text or 'unauthorized' in text:
        return 'mcp_unauthorized'
    if '403' in text or 'resource not accessible' in text or 'forbidden' in text or 'permission' in text or 'insufficient scope' in text:
        return 'mcp_forbidden'
    if '404' in text or 'not found' in text:
        return 'mcp_not_found'
    return 'mcp_tool_error'


async def _call(token, repo, tool, state):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    if tool not in ALLOWED:
        raise MCPFailure('mcp_schema', 'arguments')
    headers = {'Authorization': 'Bearer ' + token, 'X-MCP-Readonly': 'true',
               'X-MCP-Toolsets': 'issues,pull_requests', 'User-Agent': 'HUSH/2.1'}
    stage = 'initialize'
    http_errors = {}
    async def on_response(response):
        method = response.request.method
        _trace('http_response', stage=stage, method=method, http_status=response.status_code)
        # A failed optional GET stream or DELETE cleanup is not the tool result.
        if method == 'POST' and response.status_code >= 400:
            http_errors[stage] = response.status_code
    _trace('connecting', stage=stage, server=URL, name=tool, repository='/'.join(repo))
    try:
        async with httpx.AsyncClient(headers=headers, timeout=20, follow_redirects=False,
                                     event_hooks={'response': [on_response]}) as http:
            async with streamable_http_client(URL, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    _trace('initialized', server=URL, repository='/'.join(repo))
                    stage = 'discovery'
                    discovered = await session.list_tools()
                    allowed = {t.name: t for t in discovered.tools if t.name in ALLOWED}
                    _trace('tools_discovered', names=list(allowed))
                    if tool not in allowed:
                        raise MCPFailure('mcp_tool_unavailable', stage)
                    stage = 'arguments'
                    args = _arguments(repo, tool, state, allowed[tool].inputSchema)
                    stage = 'tool_call'
                    _trace('tools/call', name=tool, arguments=args)
                    result = await session.call_tool(tool, arguments=args)
                    if result.isError:
                        raise MCPFailure(_tool_error(result), stage)
                    stage = 'response'
                    # Some servers supply both structured and text content. A
                    # malformed structured wrapper must not hide a valid list.
                    kind = 'issue' if tool == 'list_issues' else 'pull'
                    data = getattr(result, 'structuredContent', None)
                    if _items(data, kind) is not None:
                        return data
                    for block in result.content:
                        if getattr(block, 'type', '') == 'text':
                            try:
                                candidate = json.loads(block.text)
                            except (ValueError, TypeError):
                                continue
                            if _items(candidate, kind) is not None:
                                return candidate
                    raise MCPFailure('mcp_response', stage)
    except Exception as exc:
        raise _transport_failure(exc, stage, http_errors.get(stage)) from None


def _items(data, kind):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        # GraphQL wrappers and REST arrays are both supported. Do not interpret
        # an unknown response shape as an empty repository.
        for key in ('issues' if kind == 'issue' else 'pull_requests', 'items', 'nodes', 'results', 'data', 'repository', 'pullRequests', 'result'):
            if key in data:
                result = _items(data[key], kind)
                if result is not None:
                    return result
        if isinstance(data.get('edges'), list):
            return [x['node'] for x in data['edges'] if isinstance(x, dict) and isinstance(x.get('node'), dict)]
    return None


def normalize(data, repo, tool, state):
    kind = 'issue' if tool == 'list_issues' else 'pull'
    rows = _items(data, kind)
    if rows is None or any(not isinstance(r, dict) or type(r.get('number')) is not int or r['number'] <= 0 or not isinstance(r.get('title'), str) for r in rows):
        return failure('mcp_response', 'normalize', tool=tool)
    base = 'https://github.com/' + '/'.join(repo)
    observed = datetime.now(timezone.utc).isoformat(timespec='seconds')
    result = []
    for r in rows[:10]:
        number = r['number']
        assignees = r.get('assignees') or []
        if isinstance(assignees, dict):
            assignees = assignees.get('nodes', [])
        result.append({'ref': 'G:' + ('I' if kind == 'issue' else 'P') + str(number),
                       'title': r['title'][:200], 'state': str(r.get('state') or 'unknown').lower(),
                       'merged_at': r.get('merged_at') or r.get('mergedAt'),
                       'updated_at': r.get('updated_at') or r.get('updatedAt'),
                       'assignees': [str(x.get('login'))[:80] for x in assignees[:5] if isinstance(x, dict) and x.get('login')] if isinstance(assignees, list) else [],
                       'description': str(r.get('body') or '')[:350],
                       'url': f'{base}/{"issues" if kind == "issue" else "pull"}/{number}',
                       'observed_at': observed, 'source': 'GitHub MCP'})
    summary = {'ref': 'G:' + ('ISSUES' if kind == 'issue' else 'PRS') + '_' + state.upper(),
               'title': f'{"Issues" if kind == "issue" else "Pull requests"}: {state}, first page',
               'url': base + ('/issues' if kind == 'issue' else '/pulls'), 'observed_at': observed,
               'returned_count': len(result), 'source': 'GitHub MCP',
               'description': 'First page only (up to 10). Not a complete inventory or proof that a task does not exist.'}
    return {'repository': '/'.join(repo), 'snapshot': summary, 'records': result}


def read_activity(token, repo, tool, state):
    if not token or not repo or tool not in ALLOWED or state not in ('open', 'closed', 'all'):
        return failure('connection_required', 'authorization', tool=tool)
    async def bounded():
        return await asyncio.wait_for(_call(token, repo, tool, state), timeout=25)
    try:
        data = normalize(asyncio.run(bounded()), repo, tool, state)
        if not data.get('error'):
            _trace('completed', name=tool, status='verified', count=len(data['records']))
        return data
    except ImportError:
        return failure('dependency_missing', 'dependencies', tool=tool)
    except MCPFailure as exc:
        return failure(exc.code, exc.stage, status=exc.status, tool=tool)
    except Exception as exc:
        issue = _transport_failure(exc, 'transport')
        return failure(issue.code, issue.stage, status=issue.status, tool=tool, exception=type(exc).__name__)
