"""Context and outcome contracts: deterministic tests with mocked provider I/O."""
from datetime import date
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.source.service.agents import nodes
from backend.source.service.agents.ask_agent import Investigation
from backend.source.service.agents.investigation_graph import InvestigationContext, step, route_continue
from backend.source.service.agents.request_policy import mail_plan
from backend.source.service.agents.routing import classify
from backend.source.service.agents.tools import ToolSet
from backend.source.service.agents.briefing.synthesis import synthesize
from backend.source.service.actions.service import ActionService
from backend.source.service.conversation.context import build_context
from backend.source.service.conversation.references import ReferenceContext, load_references
from backend.source.service.integrations.mail_query import MailQuery, QueryClarification
from backend.source.service.integrations.providers.google_data import read_mail, text
from backend.source.service.integrations.service import IntegrationService, IntegrationError
from backend.source.utils import metrics
from test_agent_product import fixture
from test_email_actions import item, DAY, ZONE, ROW, DRAFT
from test_graph_nodes import turn
from test_phase02_nodes import call, briefing_state, findings

TODAY = date(2026, 12, 3)
CONTACT = 'person@example.com'
OTHER = 'another@example.com'


def test_sender_search_preserves_actual_objective_even_if_model_invents_today():
    context = ReferenceContext((CONTACT,), (1,))
    proposed = {'start_date': '2026-12-03', 'end_date': '2026-12-03'}
    for name in ('person', CONTACT):
        query, cursor = mail_plan(proposed, f'Get all the messages from {name}', TODAY, context)
        assert query.sender == CONTACT and query.mailbox == 'all'
        assert query.start_date is None and query.end_date is None and query.limit == 20 and not cursor


def test_context_is_not_a_new_unrequested_filter():
    context = ReferenceContext((CONTACT,), (1,))
    with pytest.raises(QueryClarification):
        mail_plan({'sender': CONTACT}, 'How many unread emails do I have?', TODAY, context)
    with pytest.raises(QueryClarification):
        mail_plan({}, 'Find mail about the interview', TODAY, context)


def test_ambiguous_alias_and_pronoun_do_not_query():
    context = ReferenceContext((CONTACT, 'person@example.org'), (1, 2))
    for q in ('Show messages from person', 'Show messages from him'):
        with pytest.raises(QueryClarification):
            mail_plan({}, q, TODAY, context)


def test_followup_changes_format_not_search_scope():
    prior = MailQuery(sender=CONTACT, mailbox='inbox', unread=True, start_date=DAY, end_date=DAY).model_dump()
    ctx = ReferenceContext((CONTACT,), (1,), prior)
    query, cursor = mail_plan({'sender': OTHER, 'mailbox': 'sent'}, 'Summarise them in 3 lines', TODAY, ctx)
    assert query.sender == CONTACT and query.mailbox == 'inbox' and query.unread
    assert query.start_date == query.end_date == DAY and query.response == 'summary' and query.summary_lines == 3
    assert cursor is None
    out = classify(MagicMock(return_value='{"intent":"conversation"}'), 'Summarise them in 3 lines', references=ctx)
    assert out.intent == 'investigate' and out.source == 'gmail'


def test_filtered_search_calls_provider_with_exact_from_and_no_inbox_total():
    p = MagicMock()
    p.get.side_effect = [{'messages': [{'id': 'one'}]}, item('Project update', '2026-12-02T10:00:00+05:30', sender=f'Contact <{CONTACT}>')]
    out = read_mail(p, 'token', False, mailbox='all', sender=CONTACT)
    params = p.get.call_args_list[0].args[2]
    assert params['q'] == f'from:"{CONTACT}"' and params['labelIds'] == []
    assert out['count'] == 1 and out['records'][0]['title'] == 'Project update' and CONTACT in out['answer']
    assert p.get.call_count == 2 and not any('/labels/' in c.args[1] for c in p.get.call_args_list)


def test_sent_mail_and_keyword_filters():
    q, _ = mail_plan({'subject': 'invoice'}, f'Show emails I sent to {CONTACT} with subject invoice', TODAY)
    assert q.mailbox == 'sent' and q.recipient == CONTACT and q.subject == 'invoice'
    assert q.provider_filters() == (['SENT'], [f'to:"{CONTACT}"', 'subject:"invoice"'])
    with pytest.raises(ValueError):
        MailQuery(sender='person@example.com" OR in:sent')


def test_provider_address_mismatch_is_not_returned_as_exact_count():
    p = MagicMock(); p.get.side_effect = [{'messages': [{'id': 'one'}]}, item('Wrong person', '2026-12-02T10:00:00+05:30', sender=OTHER)]
    out = read_mail(p, 'token', False, mailbox='all', sender=CONTACT)
    assert out['count'] is None and not out['records'] and out['limited']
    assert 'Wrong person' not in json.dumps(out)


def test_filtered_count_paginates_without_using_estimate_or_label_total():
    p = MagicMock(); p.get.side_effect = [{'messages': [{'id': 'one'}], 'nextPageToken': 'cursor2', 'resultSizeEstimate': 999}, {'messages': [{'id': 'two'}]}]
    out = read_mail(p, 'token', False, mailbox='all', sender=CONTACT, response='count')
    assert out['count'] == 2 and p.get.call_count == 2
    assert p.get.call_args.args[2]['pageToken'] == 'cursor2'


def test_page_is_provider_bound_and_not_in_model_arguments():
    p = MagicMock(); p.get.side_effect = [{'messages': [{'id': 'one'}], 'nextPageToken': 'opaque-next'}, item('Private result', '2026-12-02T10:00:00+05:30', sender=CONTACT)]
    page = read_mail(p, 'token', False, limit=1, mailbox='all', sender=CONTACT)
    assert page['next_page_token'] == 'opaque-next' and page['count'] is None and page['limited']
    page['continuation_scope'] = 'scope'
    recent = [{'id': 1, 'role': 'user', 'content': f'Get email from {CONTACT}'}, {'id': 2, 'role': 'assistant', 'mode': 'investigate', 'content': 'Private result', 'payload': {'external_request': 'gmail', 'private_results': [page]}}]
    ctx = load_references(recent, build_context(recent))
    base, _ = fixture()
    tools = ToolSet(base.system, base.project, question='Next page', user_id='a', integrations=MagicMock(), external_sources=('gmail',), timezone_name='UTC', references=ctx)
    query, cursor = tools.plan_mail({})
    assert cursor == 'opaque-next' and query.sender == CONTACT and query.limit == 1
    assert 'page_token' not in MailQuery.model_fields
    op = Investigation(tools, 'Next page', None, 'native', MagicMock(), MagicMock())
    assert 'opaque-next' not in json.dumps(op.initialize({})['messages'])
    assert 'Private result' not in json.dumps(op.initialize({})['messages'])
    with pytest.raises(QueryClarification):
        tools.timezone_name = ZONE
        tools.plan_mail({})


def test_connection_change_rejects_old_page_before_read():
    service = IntegrationService(MagicMock(), {'gmail': MagicMock(requires_selection=False)})
    service.token = MagicMock(return_value=({'id':'a', 'external_id':'x'}, 'private-token'))
    reader = MagicMock(return_value={'next_page_token': 'cursor'})
    result = service.account_read('u','gmail',reader)
    assert 'continuation_scope' in result
    reader.reset_mock(); service.token.return_value = ({'id':'b','external_id':'y'}, 'other-token')
    with pytest.raises(IntegrationError):
        service.account_read('u','gmail',reader,continuation_scope=result['continuation_scope'])
    reader.assert_not_called()


def test_local_attention_ranking_and_unicode_cleanup():
    assert text('Hi &#39;there&#39; \u034f\u200b\ufeff\u200d') == "Hi 'there'"
    p = MagicMock(); p.get.side_effect = [{'messages':[{'id':'one'},{'id':'two'}]}, {'messagesUnread': 500},
        item('Product newsletter', '2026-12-02T10:00:00+05:30'), item('Security alert', '2026-12-02T10:00:00+05:30', preview='PRIVATE_BODY')]
    result = read_mail(p,'token',True,limit=12,response='summary',digest_style='priority',summary_lines=4)
    assert result['answer'].index('Security notices') < result['answer'].index('News and updates')
    assert result['summary_basis']=='sampled subjects' and 'PRIVATE_BODY' not in json.dumps(result)
    assert all(c.args[2]['format']=='metadata' for c in p.get.call_args_list[2:])
    state=briefing_state(); state['findings']=[f for f in findings() if f['source'] not in ('gmail','memory')]+[
        {'source':'gmail','status':'limited','data':result}, {'source':'memory','status':'checked','data':{'commitments':[{'ref':'F2','status':'active','kind':'PLAN','value':'Become a product engineer','when_date':None}]}}]
    out=synthesize(state)['result']
    assert 'Become a product engineer' not in out['answer'] and 'F2' not in out['cited']
    assert 'Review the sampled security notices' in out['answer']


def test_contextual_action_prepares_but_does_not_send():
    context=ReferenceContext((CONTACT, OTHER), (1,2), focus_contact=CONTACT)
    system=MagicMock(); system._bounded.return_value.return_value=json.dumps({**DRAFT,'to':CONTACT})
    integrations=MagicMock(); integrations.list.return_value=[{'id':'gmail','available':True,'status':'connected','can_send':True}]
    integrations.token.return_value=(ROW,'private-token')
    service=ActionService(integrations,'u')
    out=classify(MagicMock(return_value='{"intent":"conversation"}'),'Send another one saying I will call tomorrow',references=context)
    assert out.intent=='action'
    with patch('backend.source.service.actions.service.send_mail') as send:
        _,payload=service.prepare_email(system,'Send another one saying I will call tomorrow',references=context)
        assert payload['action']['status']=='pending' and payload['action']['draft']['to']==CONTACT
        assert payload['context_message_ids']==[1,2]
        send.assert_not_called()
    assert classify(MagicMock(return_value='{"intent":"unsupported"}'),'Send him a Slack message',references=context).intent=='unsupported'
    reply, payload=service.prepare_email(system,'Send another email saying hi',references=ReferenceContext((CONTACT,OTHER),(1,2)))
    assert 'Which email' in reply and 'action' not in payload


def test_memory_verification_routes_to_actual_investigation_and_replans():
    question='Investigate our previous project decisions and verify supporting evidence.'
    state, runtime=turn('lookup',question)
    assert nodes.understand(state,runtime)['route']=='investigate'
    tools,_=fixture()
    model=MagicMock(side_effect=[{'role':'assistant','content':'Unverified answer'}, call('get_source_evidence',{'memory_id':7},1), {'role':'assistant','content':'Budget [F7] verified by [S:m1].'}])
    op=Investigation(tools,question+' Check memory 7.',None,'native',model,MagicMock())
    ctx=InvestigationContext(op,metrics.Meter())
    s=step('initialize',{},ctx);s.update(step('select',s,ctx));s.update(step('finalize',s,ctx))
    assert 'result' not in s and s['replan_count']==1 and route_continue(s)=='select'
    s.update(step('select',s,ctx));s.update(step('execute',s,ctx));s.update(step('evaluate',s,ctx));s.update(step('select',s,ctx));s.update(step('finalize',s,ctx))
    assert s['result']['cited']==['F7','S:m1'] and s['result']['investigation_status']=='complete'


def test_missing_original_evidence_never_claims_verified():
    tools,_=fixture(); model=MagicMock(return_value={'role':'assistant','content':'Everything is verified.'})
    op=Investigation(tools,'Verify the supporting evidence for our project decisions',None,'native',model,MagicMock())
    ctx=InvestigationContext(op,metrics.Meter());s=step('initialize',{},ctx)
    for _ in range(2):
        s.update(step('select',s,ctx));s.update(step('finalize',s,ctx))
    assert s['result']['investigation_status']=='incomplete' and not s['result']['cited']
