"""Coordinate durable task pointers, chat commits and approval gates.

Provider access and the actual write claim remain in existing services. The
checkpoint is deliberately a wait/resume boundary, not an authorization token.
"""
from backend.source.service.workflows.checkpoints import CheckpointError, CheckpointStore
from backend.source.service.workflows.lifecycle import WAITING, WAIT_APPROVAL, next_task
from backend.source.dal.repositories.workflow_repository import WorkflowRepository


class WorkflowError(Exception):
    pass


class WorkflowService:
    def __init__(self, chats, repository, checkpoints):
        self.chats, self.repo, self.checkpoints = chats, repository, checkpoints

    @classmethod
    def for_chat(cls, chats, namespace, project_id):
        return cls(chats, WorkflowRepository(chats.db, namespace, project_id), CheckpointStore(namespace))

    def current(self, cid):
        return self.repo.current(cid)

    def anchor(self, cid, task):
        if not task or not task.get('anchor_message_id'):
            return None
        message = self.chats.action_message(cid, task['anchor_message_id'])
        if (not message or not message.get('payload') or str(message.get('content', '')).startswith('[removed:')):
            # The original source was erased or removed. Never recover its data
            # from an execution snapshot or another conversation.
            self.repo.clear(cid)
            return None
        return message

    def commit_turn(self, cid, mode, user_text, reply, payload, request_id, *, continuing=False):
        with self.chats.db:
            previous = self.repo.current(cid)
            turn = self.chats.append_turn(cid, mode, user_text, reply, payload, request_id=request_id)
            task = next_task(previous, turn['assistant'], continuing=continuing)
            if task:
                task = self.repo.put(cid, task)
            elif previous:
                self.repo.clear(cid)
        if task and task['status'] in WAITING:
            # Both the card and its authoritative task row already exist. If
            # the saver is temporarily unavailable, the gate can be initialized
            # from that row on the next explicit user click. Never execute here.
            try:
                self.checkpoints.pause(task)
            except CheckpointError as exc:
                print('[HUSH WORKFLOW] pause_deferred', type(exc).__name__, flush=True)
        return turn

    def resume_gate(self, cid, message, kind, decision):
        mid = message['id']
        if not self.chats.is_latest(cid, mid):
            raise WorkflowError('This task is no longer current. Ask again to start a new task.')
        with self.chats.db:
            task = self.repo.current(cid)
            if task is None:
                # Compatibility for a pending card created before Phase 4, or
                # a card whose checkpoint creation failed. Only a current,
                # validated server response can create a gate.
                candidate = next_task(None, message)
                if not candidate or candidate['status'] != kind:
                    raise WorkflowError('This task is no longer waiting for input.')
                task = self.repo.put(cid, candidate)
            if task['latest_message_id'] != mid or task['status'] != kind or not task.get('checkpoint_id'):
                raise WorkflowError('This task is no longer waiting for input.')
        try:
            self.checkpoints.resume(task, decision)
        except CheckpointError as exc:
            raise WorkflowError(str(exc)) from None

    def settle_action(self, cid, message):
        proposal = (message.get('payload') or {}).get('action') or {}
        status = proposal.get('status')
        if status not in ('sent', 'cancelled', 'expired', 'failed', 'unknown', 'executing'):
            return
        with self.chats.db:
            task = self.repo.current(cid)
            if task and task['latest_message_id'] == message['id'] and task['status'] == WAIT_APPROVAL:
                self.repo.put(cid, {**task, 'status': status, 'checkpoint_id': None})
