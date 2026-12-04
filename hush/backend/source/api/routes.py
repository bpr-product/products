"""Product API. The original /p contracts remain stable for the existing UI."""
from typing import Literal
from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, Field, ConfigDict
from backend.source.service.projects.workspace import WorkspaceError, Workspace
from backend.source.api.accounts import require_user
from backend.source.dal.repositories.account_repository import AccountBusy

router = APIRouter(prefix='/p')


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ProjectName(Payload):
    name: str = Field(max_length=60)


class ChatTitle(Payload):
    title: str = Field(max_length=80)


class Turn(Payload):
    mode: Literal['auto', 'tell', 'ask', 'investigate'] = 'auto'
    text: str = Field(min_length=1, max_length=4000)
    request_id: str | None = Field(default=None, max_length=64)
    timezone: str | None = Field(default=None, max_length=80)


class Resume(Payload):
    message_id: int = Field(gt=0)
    request_id: str = Field(min_length=1, max_length=64)
    repository: str | None = Field(default=None, max_length=150)
    timezone: str | None = Field(default=None, max_length=80)


class ActionDecision(Payload):
    decision: Literal['approve', 'cancel']


def run(request, method, *args):
    ws = request.app.state.workspace
    try:
        if ws is not None:  # Explicitly injected test workspace only, never the running application.
            with ws.lock:
                return getattr(ws, method)(*args)
        user = require_user(request)
        with request.app.state.accounts.lock(user['user_id']):
            user = require_user(request)
            if method in ('send','resume','reindex','decide_action') and not request.app.state.accounts.rate_limit([('workspace:'+('send' if method=='resume' else method)+':'+str(user['user_id']),60 if method in ('send','resume') else 12 if method=='decide_action' else 4)]):
                raise HTTPException(429,'Too many requests. Try again shortly.')
            ws = Workspace(request.app.state.engine, user_id=str(user['user_id']), integrations=request.app.state.integrations)
            return getattr(ws, method)(*args)
    except AccountBusy as e:
        raise HTTPException(409, str(e)) from None
    except WorkspaceError as e:
        raise HTTPException(status_code=404 if 'Unknown' in str(e) else 400, detail=str(e)) from e


@router.get('/system')
def system(request: Request):
    return run(request, 'system_info')


@router.get('/projects')
def projects(request: Request):
    return {'projects': run(request, 'list_projects')}


@router.post('/projects')
def create_project(request: Request, body: ProjectName):
    return run(request, 'create_project', body.name)


@router.post('/projects/{pid}/rename')
def rename_project(request: Request, pid: str, body: ProjectName):
    return run(request, 'rename_project', pid, body.name)


@router.post('/projects/{pid}/delete')
def delete_project(request: Request, pid: str):
    run(request, 'delete_project', pid)
    return {'ok': True}


@router.post('/reset-all')
def reset_all(request: Request):
    run(request, 'reset_all')
    return {'ok': True}


@router.get('/{pid}/chats')
def chats(request: Request, pid: str):
    return {'chats': run(request, 'list_chats', pid)}


@router.post('/{pid}/chats')
def new_chat(request: Request, pid: str):
    return run(request, 'new_chat', pid)


@router.post('/{pid}/chats/clear')
def clear_chats(request: Request, pid: str):
    run(request, 'clear_chats', pid)
    return {'ok': True}


@router.get('/{pid}/chats/{cid}')
def open_chat(request: Request, pid: str, cid: int):
    return run(request, 'open_chat', pid, cid)


@router.post('/{pid}/chats/{cid}/rename')
def rename_chat(request: Request, pid: str, cid: int, body: ChatTitle):
    run(request, 'rename_chat', pid, cid, body.title)
    return {'ok': True}


@router.post('/{pid}/chats/{cid}/delete')
def delete_chat(request: Request, pid: str, cid: int):
    run(request, 'delete_chat', pid, cid)
    return {'ok': True}


@router.post('/{pid}/chats/{cid}/send')
def send(request: Request, pid: str, cid: int, body: Turn):
    args = (pid, cid, body.mode, body.text, body.request_id)
    return run(request, 'send', *args, *((body.timezone,) if body.timezone else ()))


@router.post('/{pid}/chats/{cid}/resume')
def resume(request: Request, pid: str, cid: int, body: Resume):
    return run(request, 'resume', pid, cid, body.message_id, body.request_id, body.repository, body.timezone)


@router.post('/{pid}/chats/{cid}/actions/{message_id}/decision')
def decide_action(request: Request, pid: str, cid: int, message_id: int, body: ActionDecision):
    return run(request, 'decide_action', pid, cid, message_id, body.decision)


@router.get('/{pid}/memory')
def memory(request: Request, pid: str):
    return run(request, 'memory', pid)


@router.get('/{pid}/memory/{fid}')
def memory_item(request: Request, pid: str, fid: int):
    return run(request, 'memory_item', pid, fid)


@router.post('/{pid}/reindex')
def reindex(request: Request, pid: str):
    return run(request, 'reindex', pid)
