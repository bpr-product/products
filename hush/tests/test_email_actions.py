"""Date-aware inbox requests and user-approved external writes; no live calls."""
import base64
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
import httpx
import pytest

from backend.source.service.actions.email import plan_email, recipient_from_text
from backend.source.service.actions.service import ActionError, ActionService
from backend.source.service.agents.routing import classify
from backend.source.service.agents.tools import ToolSet
from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.integrations.contracts import Credential, ProviderFailure
from backend.source.service.integrations.providers.google import GmailProvider, GMAIL_READ_SCOPE, GMAIL_SEND_SCOPE
from backend.source.service.integrations.providers.google_data import read_mail
from backend.source.service.integrations.providers.google_mail import DeliveryError, send_mail
from backend.source.service.integrations.service import IntegrationService, IntegrationError
from backend.source.utils import config
from test_agent_product import fixture
from test_contextual_integrations import tool_call
from test_conversation_routing import workspace


DAY = '2026-12-02'
ZONE = 'Asia/Kolkata'
DRAFT = {'to':'recipient@example.com','subject':'Hi','body':'Hi'}
QUESTION = 'Send a hi message to recipient@example.com.'
ROW = {'id':'connection-a','user_id':'user-a','external_id':'google-a','account_name':'sender@example.com'}


def item(subject, received, *, sender='Google <sender@example.com>', preview='Private preview text'):
    return {'internalDate':str(int(datetime.fromisoformat(received).timestamp()*1000)),
            'payload':{'headers':[{'name':'Subject','value':subject},{'name':'From','value':sender}]},
            'labelIds':['INBOX'],'snippet':preview}


def test_dated_listing_uses_local_day_not_whole_inbox():
    p=MagicMock();p.get.side_effect=[{'messages':[{'id':'one'},{'id':'two'}]},
        item('Security alert','2026-12-02T14:00:00+05:30'),item('Setup reminder','2026-12-02T14:30:00+05:30')]
    out=read_mail(p,'token',False,start_date=DAY,end_date=DAY,zone=ZONE)
    lower=int(datetime(2026,12,2,tzinfo=ZoneInfo(ZONE)).timestamp())
    assert p.get.call_args_list[0].args[2]['q']==f'after:{lower} before:{lower+86400}'
    assert p.get.call_args_list[0].args[2]['labelIds']==['INBOX']
    assert out['count']==2 and len(out['records'])==2 and DAY in out['answer']
    assert not any('/labels/' in c.args[1] for c in p.get.call_args_list)


def test_outside_date_is_excluded_and_not_reported_as_exact():
    p=MagicMock();p.get.side_effect=[{'messages':[{'id':'one'},{'id':'two'}]},
        item('Yesterday','2026-12-02T23:59:59+05:30'),item('Old message','2026-12-01T23:59:59+05:30')]
    out=read_mail(p,'token',False,start_date=DAY,end_date=DAY,zone=ZONE)
    assert [r['title'] for r in out['records']]==['Yesterday']
    assert out['count'] is None and out['limited']


def test_summary_groups_messages_and_never_returns_a_raw_record_list():
    p=MagicMock();p.get.side_effect=[{'messages':[{'id':'one'},{'id':'two'}]},
        item('Security alert','2026-12-02T14:00:00+05:30'),item('Setup reminder','2026-12-02T14:30:00+05:30')]
    out=read_mail(p,'token',False,start_date=DAY,end_date=DAY,zone=ZONE,response='summary',summary_lines=5)
    assert out['response']=='summary' and out['records']==[] and out['count']==2
    assert 'Google sent 2 messages' in out['answer'] and 'Security alert' in out['answer']
    assert len([line for line in out['answer'].splitlines() if line])<=5
    fields=p.get.call_args_list[1].args[2]['fields'];assert 'snippet' in fields and 'body' not in fields


def test_dated_count_paginates_without_reading_message_contents():
    p=MagicMock();p.get.side_effect=[{'messages':[{'id':'a'}],'nextPageToken':'page2'},{'messages':[{'id':'b'}]}]
    out=read_mail(p,'token',False,start_date=DAY,end_date=DAY,zone=ZONE,response='count')
    assert out['count']==2 and out['records']==[] and p.get.call_count==2
    assert p.get.call_args.args[2]['pageToken']=='page2'


def test_empty_dated_inbox_has_zero_not_total_or_failure():
    p=MagicMock();p.get.return_value={'resultSizeEstimate':0}
    out=read_mail(p,'token',False,start_date=DAY,end_date=DAY,zone=ZONE,response='summary')
    assert out['count']==0 and out['records']==[] and 'No matching' in out['answer'] and not out['limited']


def test_unread_count_does_not_open_messages():
    p=MagicMock();p.get.return_value={'messagesUnread':17,'messagesTotal':1746}
    out=read_mail(p,'token',True,response='count')
    assert out['count']==17 and p.get.call_count==1 and out['records']==[]


def test_actual_user_typo_and_format_override_model_defaults(capsys):
    base,_=fixture();integration=MagicMock();provider=MagicMock()
    integration.account_read.side_effect=lambda uid,key,reader:reader(provider,'private-token')
    provider.get.side_effect=[{'messages':[{'id':'one'}]}, item('Private subject','2026-12-02T10:00:00+05:30',preview='PRIVATE_PREVIEW_CONTENT')]
    question='give me summary of yesterdays mail, like 5 lines'
    tools=ToolSet(base.system,base.project,question=question,user_id='a',integrations=integration,external_sources=('gmail',),timezone_name=ZONE)
    tools.as_of='2026-12-03T00:20:00+05:30'
    model=MagicMock(return_value=tool_call('get_inbox_messages',{'unread':True},1))
    out=run_tool_ask(tools,question,mode='native',native=model)
    assert out['private_results'][0]['start_date']==DAY and out['private_results'][0]['response']=='summary'
    assert out['private_results'][0]['records']==[] and 'PRIVATE_PREVIEW_CONTENT' in out['answer']
    assert 'PRIVATE_PREVIEW_CONTENT' not in capsys.readouterr().out and model.call_count==1
    assert 'UNREAD' not in provider.get.call_args_list[0].args[2]['labelIds']


def test_latest_message_is_not_filtered_to_unread():
    base,_=fixture();integration=MagicMock();provider=MagicMock()
    integration.account_read.side_effect=lambda uid,key,reader:reader(provider,'token')
    provider.get.side_effect=[{'messages':[{'id':'one'}]},{'messagesTotal':100},item('Latest','2026-12-02T10:00:00+05:30')]
    tools=ToolSet(base.system,base.project,question='give me last one mail that came ?',user_id='a',integrations=integration,external_sources=('gmail',))
    out=tools.execute('get_inbox_messages',{'unread':True,'limit':10})['private_result']
    assert len(out['records'])==1 and provider.get.call_args_list[0].args[2]['labelIds']==['INBOX']
    assert provider.get.call_args_list[0].args[2]['maxResults']==1


def test_gmail_send_scope_is_not_requested_until_needed(monkeypatch):
    monkeypatch.setattr(config,'GMAIL_CLIENT_ID','gmail-client');monkeypatch.setattr(config,'GMAIL_CLIENT_SECRET','client-secret')
    p=GmailProvider();read=parse_qs(urlsplit(p.authorize_url('state','challenge')).query)['scope'][0]
    send=parse_qs(urlsplit(p.authorize_url('state','challenge',capability='send')).query)['scope'][0]
    assert GMAIL_READ_SCOPE in read and GMAIL_SEND_SCOPE not in read and GMAIL_SEND_SCOPE in send
    response=MagicMock(status_code=200);response.json.return_value={'access_token':'a','refresh_token':'r','expires_in':3600,'scope':GMAIL_READ_SCOPE}
    with patch('backend.source.service.integrations.providers.google.httpx.post',return_value=response):
        with pytest.raises(ProviderFailure):p.exchange('code','verifier',capability='send')
        assert p.exchange('code','verifier').scopes==(GMAIL_READ_SCOPE,)
        response.json.return_value['scope']=GMAIL_READ_SCOPE+' '+GMAIL_SEND_SCOPE
        assert GMAIL_SEND_SCOPE in p.exchange('code','verifier',capability='send').scopes


def test_legacy_metadata_connection_reconnect_and_send_grant_are_enforced(monkeypatch):
    monkeypatch.setattr(config,'CREDENTIAL_KEYS',Fernet.generate_key().decode())
    monkeypatch.setattr(config,'GMAIL_CLIENT_ID','gmail-client');monkeypatch.setattr(config,'GMAIL_CLIENT_SECRET','client-secret')
    s=IntegrationService(MagicMock(),{'gmail':GmailProvider()});s.repo=MagicMock();s.repo.resources.return_value=[]
    now=datetime.now(timezone.utc);row={**ROW,'integration_id':'gmail','status':'connected','expires_at':now+timedelta(hours=1),'refresh_expires_at':now+timedelta(days=3)}
    def grant(scopes):
        row['ciphertext']=s._encrypt(row,Credential('a','r',row['expires_at'],row['refresh_expires_at'],scopes));s.repo.get.return_value=row
    grant(('https://www.googleapis.com/auth/gmail.metadata',))
    assert s.list('user-a')[0]['status']=='reconnect_required'
    with pytest.raises(IntegrationError):s.token('user-a','gmail')
    grant((GMAIL_READ_SCOPE,))
    assert s.list('user-a')[0]['status']=='connected' and not s.list('user-a')[0]['can_send']
    with pytest.raises(IntegrationError):s.token('user-a','gmail',capability='send')
    grant((GMAIL_READ_SCOPE,GMAIL_SEND_SCOPE))
    assert s.list('user-a')[0]['can_send'] and s.token('user-a','gmail',capability='send')[1]=='a'


def test_send_scope_is_bound_to_oauth_attempt(monkeypatch):
    monkeypatch.setattr(config,'CREDENTIAL_KEYS',Fernet.generate_key().decode())
    monkeypatch.setattr(config,'GMAIL_CLIENT_ID','gmail-client');monkeypatch.setattr(config,'GMAIL_CLIENT_SECRET','client-secret')
    p=GmailProvider();s=IntegrationService(MagicMock(),{'gmail':p});s.repo=MagicMock();s.repo.get.return_value=None
    user={'user_id':'user-a','session_id':'session-a'};s.begin(user,'gmail','send')
    _,_,state,encrypted=s.repo.save_request.call_args.args
    payload=s._cipher().decrypt(f'authorization:session-a:gmail:{state}',encrypted)
    assert payload['capability']=='send' and len(payload['verifier'])>=43
    s.repo.consume_request.return_value=encrypted
    with patch.object(p,'exchange',side_effect=ProviderFailure('Denied')) as exchange:
        with pytest.raises(ProviderFailure):s.complete(user,'gmail',state,'code')
    exchange.assert_called_once_with('code',payload['verifier'],capability='send');s.repo.save.assert_not_called()


def test_draft_uses_only_current_explicit_recipient():
    system=MagicMock();system._bounded.return_value.return_value=json.dumps(DRAFT)
    assert recipient_from_text(QUESTION)==DRAFT['to'] and plan_email(system,QUESTION)[0]==DRAFT
    assert recipient_from_text('"Send a hi message to recipient@example.com"') is None
    assert recipient_from_text('Send email to recipient@example.com and other@example.com') is None
    system._bounded.return_value.return_value=json.dumps({**DRAFT,'to':'other@example.com'})
    assert plan_email(system,QUESTION)[0] is None


def test_direct_email_action_routing_never_saves_as_memory():
    out=classify(MagicMock(return_value='{"intent":"conversation"}'),QUESTION)
    assert out.intent=='action' and out.source=='gmail'
    out=classify(MagicMock(return_value='{"intent":"action","source":"gmail"}'),'How does Gmail sending work?')
    assert out.intent=='clarify'


def test_workspace_proposes_permission_and_resume_instead_of_sending():
    ws,tools,chats=workspace('action','gmail');ws.user_id='user-a';ws.integrations=MagicMock()
    ws.integrations.list.return_value=[{'id':'gmail','available':True,'status':'connected','can_send':False}]
    out=ws.send('p_00112233',1,'auto',QUESTION)
    action=out['assistant']['payload']['connection_action'];assert action['capability']=='send' and action['operation']=='send_email'
    ws.integrations.token.assert_not_called();tools.system.add_message.assert_not_called()
    chats.recent_messages.return_value=[{'id':1,'role':'user','mode':'action','content':QUESTION},
        {'id':2,'role':'assistant','mode':'action','payload':{'connection_action':action}}]
    ws.integrations.list.return_value[0]['can_send']=True;ws.integrations.token.return_value=(ROW,'token')
    tools.system._bounded.return_value.return_value=json.dumps(DRAFT)
    with patch('backend.source.service.actions.service.send_mail') as send:
        out=ws.resume('p_00112233',1,2,'resume-send')
    assert out['assistant']['payload']['action']['draft']==DRAFT and out['assistant']['payload']['action']['status']=='pending'
    send.assert_not_called()


class ChatState:
    def __init__(self, proposal):
        self.message={'id':5,'role':'assistant','payload':{'action':proposal}}
        self.latest=True
    def action_message(self,cid,mid):
        return self.message if (cid,mid)==(1,5) else None
    def is_latest(self,cid,mid):return self.latest
    def transition_action(self,cid,mid,expected,status,content,**kw):
        msg=self.action_message(cid,mid)
        if not msg or msg['payload']['action']['status']!=expected or (kw.get('latest') and not self.latest):return None
        msg['payload']['action']['status']=status
        msg['content']=content
        if kw.get('receipt'):msg['payload']['action']['receipt']=kw['receipt']
        return msg


def pending():
    integrations=MagicMock();integrations.token.return_value=(ROW,'token');integrations.list.return_value=[{'id':'gmail','available':True,'status':'connected','can_send':True}]
    system=MagicMock();system._bounded.return_value.return_value=json.dumps(DRAFT)
    service=ActionService(integrations,'user-a');_,payload=service.prepare_email(system,QUESTION)
    return service,ChatState(payload['action'])


def test_approval_claims_before_send_and_replay_does_not_send_twice():
    service,chats=pending()
    def execute(token,sender,draft):
        assert chats.message['payload']['action']['status']=='executing'
        assert token=='token' and sender==ROW['account_name'] and draft==DRAFT
        return 'gmail-id'
    with patch('backend.source.service.actions.service.send_mail',side_effect=execute) as send:
        assert service.decide(chats,1,5,'approve')['payload']['action']['status']=='sent'
        assert service.decide(chats,1,5,'approve')['payload']['action']['receipt']=='gmail-id'
    send.assert_called_once()


@pytest.mark.parametrize('case,status',[('cancel','cancelled'),('expired','expired'),('account_changed','failed'),('unknown','unknown')])
def test_approval_edge_cases_never_retry(case,status):
    service,chats=pending();proposal=chats.message['payload']['action']
    if case=='expired':proposal['expires_at']='2020-01-01T00:00:00+00:00'
    if case=='account_changed':service.integrations.token.return_value=({**ROW,'external_id':'other'},'token')
    with patch('backend.source.service.actions.service.send_mail',side_effect=DeliveryError('unknown','Check Sent.')) as send:
        out=service.decide(chats,1,5,'cancel' if case=='cancel' else 'approve')
        assert out['payload']['action']['status']==status
        service.decide(chats,1,5,'approve')
    assert send.call_count==(1 if case=='unknown' else 0)


def test_approval_rejects_stale_and_wrong_conversation():
    service,chats=pending();chats.latest=False
    with patch('backend.source.service.actions.service.send_mail') as send:
        with pytest.raises(ActionError):service.decide(chats,1,5,'approve')
        with pytest.raises(ActionError):service.decide(chats,2,5,'approve')
    send.assert_not_called()


def test_provider_sends_exact_approved_mime_message(capsys):
    response=MagicMock(status_code=200);response.json.return_value={'id':'receipt123'}
    with patch('backend.source.service.integrations.providers.google_mail.httpx.post',return_value=response) as post:
        assert send_mail('private-token',ROW['account_name'],DRAFT)=='receipt123'
    assert post.call_args.args[0].endswith('/messages/send')
    raw=base64.urlsafe_b64decode(post.call_args.kwargs['json']['raw']);msg=BytesParser(policy=policy.default).parsebytes(raw)
    assert msg['To']==DRAFT['to'] and msg['From']==ROW['account_name'] and msg['Subject']=='Hi' and msg.get_content().strip()=='Hi'
    assert 'private-token' not in capsys.readouterr().out


def test_provider_does_not_retry_network_timeout():
    with patch('backend.source.service.integrations.providers.google_mail.httpx.post',side_effect=httpx.ReadTimeout('timeout')) as post:
        with pytest.raises(DeliveryError) as err:send_mail('token',ROW['account_name'],DRAFT)
    assert err.value.status=='unknown' and post.call_count==1
