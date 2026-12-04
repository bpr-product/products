"""Actual LangGraph pause/resume tests. Never use application credentials."""
import os
from unittest.mock import patch
from uuid import uuid4
import pytest
pytest.importorskip('langgraph', reason='Install requirements-agents.txt for real graph runtime verification.')
from langgraph.checkpoint.memory import InMemorySaver
from backend.source.service.workflows.checkpoints import CheckpointStore, CheckpointError, gate_graph, setup, collect_retired, saver_connection
from backend.source.service.workflows.lifecycle import next_task, WAIT_APPROVAL
from backend.source.dal.repositories.chat_repository import ChatRepository
from backend.source.dal.repositories.workflow_repository import WorkflowRepository
from backend.source.service.workflows.service import WorkflowService
from backend.source.utils import config
from support import PostgresCase


def test_real_interrupt_and_resume_using_fresh_graph_instances():
    task={'checkpoint_id':uuid4().hex,'latest_message_id':2,'status':WAIT_APPROVAL}
    initial=CheckpointStore._initial(task)
    saver=InMemorySaver(); first=gate_graph(saver)
    CheckpointStore._operate(first,initial)
    cfg={'configurable':{'thread_id':task['checkpoint_id']}}
    snap=first.get_state(cfg)
    assert snap.next and any(t.interrupts for t in snap.tasks)
    second=gate_graph(saver)
    CheckpointStore._operate(second,initial,'approve')
    assert not second.get_state(cfg).next and second.get_state(cfg).values['decision']=='approve'
    CheckpointStore._operate(gate_graph(saver),initial,'approve')
    with pytest.raises(CheckpointError):CheckpointStore._operate(gate_graph(saver),initial,'cancel')


class TestPostgresWorkflow(PostgresCase):
    def test_durable_gate_scope_and_retirement(self):
        pytest.importorskip('langgraph.checkpoint.postgres')
        test_url=os.environ['HUSH_TEST_DATABASE_URL']
        direct=os.getenv('HUSH_TEST_CHECKPOINT_DATABASE_URL') or test_url
        with patch.object(config,'CHECKPOINT_DATABASE_URL',direct),patch.object(config,'DATABASE_URL',test_url):
            setup(self.ns)
            project=self.registry.create('Durable flow')
            from backend.source.dal.db_session import Database
            db=Database(self.engine,self.registry.schema(project['id']))
            chats=ChatRepository(db); cid=chats.create()['id']
            payload={'external_request':'gmail','action':{'status':'pending','draft':{'to':'person@example.com','body':'PRIVATE DRAFT CONTENT'}}}
            wf=WorkflowService.for_chat(chats,self.ns,project['id'])
            turn=wf.commit_turn(cid,'action','Send hello','Review draft',payload,'req1')
            task=wf.current(cid)
            assert task['status']==WAIT_APPROVAL
            initial=CheckpointStore._initial(task)
            # The first connection was closed. A fresh saver/graph must see the pause.
            with saver_connection(self.ns) as (_,saver):
                snap=gate_graph(saver).get_state({'configurable':{'thread_id':task['checkpoint_id']}})
                assert snap.next and 'PRIVATE DRAFT CONTENT' not in str(snap.values)
            restarted=WorkflowService.for_chat(ChatRepository(db),self.ns,project['id'])
            restarted.resume_gate(cid,turn['assistant'],WAIT_APPROVAL,'approve')
            with saver_connection(self.ns) as (_,saver):
                snap=gate_graph(saver).get_state({'configurable':{'thread_id':task['checkpoint_id']}})
                assert snap.values['decision']=='approve' and not snap.next
            with pytest.raises(ValueError):WorkflowRepository(db,self.ns,'p_0123456789abcdef0123')
            assert chats.delete(cid)
            assert not restarted.current(cid)
            assert collect_retired(self.ns)>=1
            with saver_connection(self.ns) as (_,saver):
                assert saver.get_tuple({'configurable':{'thread_id':initial['checkpoint_id']}}) is None
