"""Read-only GitHub MCP adapter. Repository scope is fixed by the user's URL,
not by the model. No GitHub credentials or memory text enter the MCP payload.
"""
import asyncio
import json
import re
from datetime import datetime, timezone

URL = 'https://api.githubcopilot.com/mcp/'
REPO_URL = re.compile(r'https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})(?=$|[\s),;!?/#])', re.I)
ALLOWED = {'list_issues', 'list_pull_requests'}


def requested_repository(question):
    found = {(m[1].lower(), m[2].rstrip('.').removesuffix('.git').lower()) for m in REPO_URL.finditer(question)}
    found = {r for r in found if r[1] not in ('', '.', '..')}
    return next(iter(found)) if len(found) == 1 else None


def _trace(event, **data):
    print('[HUSH MCP]', event, json.dumps(data, ensure_ascii=True, default=str), flush=True)


async def _call(token, repo, tool, state):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    if tool not in ALLOWED:
        raise ValueError('Tool is not allowed')
    headers = {'Authorization': 'Bearer ' + token, 'X-MCP-Readonly': 'true',
               'X-MCP-Toolsets': 'issues,pull_requests', 'User-Agent': 'HUSH/2.1'}
    import httpx
    args = {'owner': repo[0], 'repo': repo[1], 'perPage': 10}
    if state != 'all':
        args['state'] = state.upper() if tool == 'list_issues' else state.lower()
    elif tool == 'list_pull_requests':
        args['state'] = 'all'
    async with httpx.AsyncClient(headers=headers, timeout=20, follow_redirects=False) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                _trace('initialized', server=URL, repository='/'.join(repo))
                discovered = await session.list_tools()
                allowed = {t.name: t for t in discovered.tools if t.name in ALLOWED}
                _trace('tools_discovered', names=list(allowed))
                if tool not in allowed:
                    raise ValueError('Required read tool not available')
                schema = allowed[tool].inputSchema
                properties = schema.get('properties', {})
                if 'fields' in properties:
                    args['fields'] = ['number', 'title', 'state', 'html_url', 'url', 'updated_at', 'closed_at', 'merged_at', 'assignees', 'user', 'draft', 'body']
                # Validate scope even if the server changes its schemas.
                if not {'owner', 'repo'} <= set(properties):
                    raise ValueError('Unexpected MCP schema')
                args = {k: v for k, v in args.items() if k in properties}
                if 'state' in args:
                    choices = properties['state'].get('enum') or []
                    if choices:
                        args['state'] = next((v for v in choices if str(v).lower() == str(args['state']).lower()), args['state'])
                _trace('tools/call', name=tool, arguments=args)
                result = await session.call_tool(tool, arguments=args)
                if result.isError:
                    raise ValueError('GitHub MCP returned a tool error')
                data = getattr(result, 'structuredContent', None)
                if data is not None:
                    return data
                for block in result.content:
                    if getattr(block, 'type', '') == 'text':
                        try:
                            return json.loads(block.text)
                        except ValueError:
                            continue
                raise ValueError('GitHub MCP returned an unsupported response')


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
        return {'error': 'GitHub returned an unrecognised list format. No live status was verified.'}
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
        return {'error': 'GitHub is not connected for this request.'}
    async def bounded():
        return await asyncio.wait_for(_call(token, repo, tool, state), timeout=25)
    try:
        return normalize(asyncio.run(bounded()), repo, tool, state)
    except ImportError:
        return {'error': 'GitHub integration dependencies are missing. Install requirements-agents.txt.'}
    except Exception as exc:
        _trace('failed', error=type(exc).__name__)
        return {'error': 'Could not verify live GitHub data. Check connectivity and repository permissions.'}
