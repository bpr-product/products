"""Durable task and evidence policy tests without live providers or LangGraph."""
from datetime import date
from unittest.mock import MagicMock
from uuid import uuid4
import json
import pytest

from backend.source.service.workflows.lifecycle import next_task, WAIT_APPROVAL, WAIT_CONNECTION
from backend.source.service.workflows.service import WorkflowService, WorkflowError
from backend.source.service.workflows.checkpoints import CheckpointStore, CheckpointError, allowed_decision, checkpoint_url
from backend.source.service.conversation.references import load_references, ReferenceContext
from backend.source.service.conversation.context import build_context
from backend.source.service.agents.request_policy import mail_plan
from backend.source.service.integrations.mail_query import MailQuery, QueryClarification
from backend.source.service.agents.relevance import evaluate_relevance
from backend.source.service.agents import nodes
from backend.source.service.integrations.service import IntegrationService, IntegrationError
from backend.source.service.agents.ask_agent import Investigation
from backend.source.service.agents.investigation_graph import InvestigationContext, step
from backend.source.utils import config, metrics
from test_agent_product import fixture
from test_graph_nodes import turn
from test_phase02_nodes import call

CONTACT = 'person@example.com'


def message(mid, payload, content='response', mode='investigate'):
    return {'id': mid, 'role': 'assistant', 'mode': mode, 'content': content, 'payload': payload}


def mail(mid=2, count=0, token=None):
    return message(mid, {'external_request':'gmail','private_results':[{
        'provider':'gmail','query':MailQuery(sender=CONTACT,mailbox='all').model_dump(),
        'count':count,'limited':bool(token),'continuation_scope':'account-a','timezone':'UTC',
        **({'next_page_token':token} if token else {})}]})


def pending(mid=2, kind='approval'):
    if kind == 'approval':
        return message(mid, {'external_request':'gmail','action':{'status':'pending','draft':{'to':CONTACT,'body':'private draft'}}},mode='action')
    return message(mid, {'connection_action':{'source':'gmail','integration_id':'gmail','kind':'connect'}})


def test_empty_search_is_a_valid_anchor_and_next_page_does_not_replace_it():
    first = mail()
    a = next_task(None,first)
    assert a['status']=='empty' and a['anchor_message_id']==2 and a['checkpoint_id'] is None
    later = message(4,{'external_request':'gmail','task_outcome':'no_more_results','investigation_status':'complete'}, 'No further pages')
    b = next_task(a,later,continuing=True)
    assert a['task_id']==b['task_id'] and b['anchor_message_id']==2 and b['latest_message_id']==4
    refs = load_references([later],build_context([later]),task_anchor=first)
    query,cursor = mail_plan({'sender':'wrong@example.com','start_date':'2026-12-03','end_date':'2026-12-03'},'Summarise them in 3 lines.',date(2026,12,3),refs)
    assert query.sender==CONTACT and query.response=='summary' and query.summary_lines==3
    assert query.start_date is None and cursor is None
    assert 2 in refs.message_ids and refs.prior_mail['result_count']==0
    assert refs.resolve_contact('Send another email to the same person')==CONTACT


def test_independent_query_and_unrelated_chat_supersede_focus():
    old=next_task(None,mail())
    different=next_task(old,message(4,{'external_request':'gmail','investigation_status':'incomplete'}))
    assert different['task_id']!=old['task_id'] and different['anchor_message_id'] is None
    assert next_task(old,message(6,{},mode='conversation')) is None
    with pytest.raises(QueryClarification):
        mail_plan({},'Summarise them in 3 lines',date(2026,12,3),ReferenceContext((CONTACT,),()))
    assert ReferenceContext((CONTACT,),()).resolve_contact('Send another email to the same person') is None


def test_wait_is_an_independent_checkpoint_and_state_contains_no_draft():
    a=next_task(None,pending())
    assert a['status']==WAIT_APPROVAL and a['anchor_message_id']==2
    initial=CheckpointStore._initial(a)
    assert set(initial)=={'checkpoint_id','message_id','kind'} and 'private draft' not in json.dumps(initial)
    b=next_task(a,pending(4),continuing=True)
    assert b['task_id']==a['task_id'] and a['checkpoint_id']!=b['checkpoint_id']
    c=next_task(None,pending(6,'connection'))
    assert c['status']==WAIT_CONNECTION and allowed_decision(c['status'],'continue')
    assert not allowed_decision(c['status'],'approve')
    assert not allowed_decision(a['status'],'continue')


def test_workflow_commit_persists_pointer_before_pause_and_recovers_after_restart():
    repo,chats,checkpoints=MagicMock(),MagicMock(),MagicMock()
    stored={}
    repo.current.side_effect=lambda cid: stored.get(cid)
    def put(cid,task):
        stored[cid]=dict(task); return stored[cid]
    repo.put.side_effect=put
    card=pending()
    chats.append_turn.return_value={'user':{'id':1},'assistant':card}
    chats.action_message.return_value=card
    chats.is_latest.return_value=True
    def pause(task):
        assert stored[1]==task and task['status']==WAIT_APPROVAL
        raise CheckpointError('temporary')
    checkpoints.pause.side_effect=pause
    wf=WorkflowService(chats,repo,checkpoints)
    out=wf.commit_turn(1,'action','send','review',card['payload'],'req')
    assert out['assistant']==card
    # New request-local service, same authoritative repository and saver.
    other=WorkflowService(chats,repo,checkpoints)
    assert other.anchor(1,other.current(1))==card
    other.resume_gate(1,card,WAIT_APPROVAL,'approve')
    checkpoints.resume.assert_called_once_with(stored[1],'approve')
    sent={**card,'payload':{'action':{'status':'sent'}}}
    other.settle_action(1,sent)
    assert stored[1]['status']=='sent' and stored[1]['checkpoint_id'] is None
    with pytest.raises(WorkflowError):other.resume_gate(1,card,WAIT_APPROVAL,'approve')


def test_stale_or_redacted_task_cannot_be_resumed():
    repo,chats,saver=MagicMock(),MagicMock(),MagicMock()
    task=next_task(None,pending());repo.current.return_value=task
    wf=WorkflowService(chats,repo,saver)
    chats.is_latest.return_value=False
    with pytest.raises(WorkflowError):wf.resume_gate(1,pending(),WAIT_APPROVAL,'approve')
    saver.resume.assert_not_called()
    chats.action_message.return_value=message(2,None,'[removed: information]')
    assert wf.anchor(1,task) is None
    repo.clear.assert_called_once_with(1)


def test_no_more_pages_is_a_local_completed_outcome():
    state,runtime=turn('investigate','Next page.','gmail')
    first=mail()
    state['references']=load_references([],build_context([]),task_anchor=first).as_data()
    state.update(nodes.understand(state,runtime))
    result=nodes.resolve_connections(state,runtime)
    assert not result['investigation_ready'] and result['payload']['task_outcome']=='no_more_results'
    assert result['payload']['investigation_status']=='complete'


def test_empty_result_is_account_bound_even_without_a_page_cursor():
    service=IntegrationService(MagicMock(),{'gmail':MagicMock(requires_selection=False)})
    service.token=MagicMock(return_value=({'id':'a','external_id':'x'},'private-token'))
    reader=MagicMock(return_value={'query':MailQuery(sender=CONTACT).model_dump(),'count':0})
    result=service.account_read('u','gmail',reader)
    assert result['continuation_scope'] and result['count']==0
    service.token.return_value=({'id':'b','external_id':'y'},'other-token');reader.reset_mock()
    with pytest.raises(IntegrationError):service.account_read('u','gmail',reader,continuation_scope=result['continuation_scope'])
    reader.assert_not_called()


def test_model_review_distinguishes_provenance_from_relevance():
    tools,repo=fixture()
    tools.system._bounded.return_value.return_value='{"verdict":"irrelevant"}'
    answer='A career goal is our decision [F7]. [S:m1]'
    question='Investigate project decisions and verify supporting evidence for memory 7.'
    model=MagicMock(side_effect=[call('get_source_evidence',{'memory_id':7},1),{'role':'assistant','content':answer},{'role':'assistant','content':answer}])
    op=Investigation(tools,question,None,'native',model,MagicMock()); ctx=InvestigationContext(op,metrics.Meter())
    state=step('initialize',{},ctx)
    for name in ('select','execute','evaluate','select','finalize'):
        state.update(step(name,state,ctx))
    assert 'result' not in state and state['replan_count']==1
    state.update(step('select',state,ctx));state.update(step('finalize',state,ctx))
    assert state['result']['investigation_status']=='incomplete' and not state['result']['cited']
    assert 'career goal' not in state['result']['answer']


@pytest.mark.parametrize('verdict', ['{"verdict":"supported","extra":true}', '{"verdict":true}', 'not json'])
def test_evidence_review_fails_closed(verdict):
    system=MagicMock();system._bounded.return_value.return_value=verdict
    assert evaluate_relevance(system,'q','answer [F1]',{'F1':{'value':'x'},'private':{'body':'PRIVATE_UNCITED_RECORD_123'}},['F1'])=='insufficient'
    assert 'PRIVATE_UNCITED_RECORD_123' not in json.dumps(system._bounded.return_value.call_args.args)


def test_checkpoint_connection_requires_a_direct_neon_url(monkeypatch):
    monkeypatch.setattr(config,'DATABASE_URL','postgresql://u:p@ep-example-pooler.neon.tech/db?sslmode=require')
    monkeypatch.setattr(config,'CHECKPOINT_DATABASE_URL','')
    with pytest.raises(CheckpointError):checkpoint_url()
    monkeypatch.setattr(config,'CHECKPOINT_DATABASE_URL','postgresql://u:p@ep-example.neon.tech/db?sslmode=require')
    assert 'ep-example.neon.tech' in checkpoint_url()
