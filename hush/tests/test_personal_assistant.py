"""Actual orchestration with controlled provider responses; no real model or private data."""
import json
from unittest.mock import MagicMock

from backend.source.service.agents.routing import classify
from backend.source.service.conversation.context import build_context
from backend.source.service.conversation.reply import respond
from test_conversation_routing import workspace


def response(answer, used=()):
    return json.dumps({'answer': answer, 'used': list(used)})


def install_model(tools, *outputs):
    llm = MagicMock(side_effect=outputs)
    tools.system._bounded.return_value = llm
    return llm


def test_greeting_is_generated_not_a_fixed_product_intro():
    ws, tools, _ = workspace('conversation')
    llm = install_model(tools, '{"intent":"conversation"}', response('Hey! How is your day going?'))
    result = ws.send('p_00112233', 1, 'auto', 'Hi')
    assert result['assistant']['content'] == 'Hey! How is your day going?'
    assert llm.call_count == 2
    assert result['assistant']['payload']['natural_reply']
    tools.system.add_message.assert_not_called()
    tools.system.answer.assert_not_called()


def test_career_goal_is_saved_then_gets_contextual_response():
    ws, tools, chats = workspace('remember')
    chats.recent_messages.return_value = [{'id':4,'role':'user','mode':'tell','content':'I worked as a data science engineer.'}]
    ws._receipt.return_value = {'headline':'Done: saved 1.','saved':['user | career goal | product engineer'],'extraction':'ok','source_kept':True,'fact_refs':[8]}
    llm = install_model(tools, '{"intent":"remember"}', response('Your engineering background is a good starting point. Are you targeting product-focused full-stack roles?'))
    result = ws.send('p_00112233',1,'auto','Currently wanna get into product engineer','career1')
    payload = result['assistant']['payload']
    assert 'engineering background' in result['assistant']['content']
    assert payload['saved'] and payload['fact_refs']==[8] and payload['source_refs']==['ucareer1'] and payload['context_message_ids']==[4]
    assert tools.system.add_message.call_args.kwargs == {'allow_forget':False}
    request = json.loads(llm.call_args.args[0][1]['content'])
    assert request['conversation'][0]['content']=='I worked as a data science engineer.'
    assert request['memory_operation']['saved']==1


def test_personalized_advice_can_retrieve_prior_chat_memories():
    ws, tools, _ = workspace('conversation')
    tools.system.search = MagicMock()
    tools.system.embedder = None
    row = tools.system.repo.fact(7)
    row.update(subject='user',relation='previous employment',value='data science engineer',status='superseded')
    tools.system.search.search.return_value = ([],[row,{**row,'id':8,'sensitive':1,'value':'secret synthetic value'}],[])
    llm = install_model(tools,'{"intent":"conversation","memory_query":"career employment skills"}',response('Build a product that demonstrates your data engineering experience.', ['F7','F999']))
    result = ws.send('p_00112233',1,'auto','How should I move into product engineering?')
    payload = result['assistant']['payload']
    assert payload['fact_refs']==[7] and payload['source_refs']==['m1']
    assert [c['ref'] for c in payload['cited']]==['F7']
    data = json.loads(llm.call_args.args[0][1]['content'])
    assert data['memory'][0]['status']=='superseded'
    assert 'secret synthetic value' not in json.dumps(data)
    tools.system.add_message.assert_not_called()


def test_context_does_not_send_google_cards_or_erasure_text():
    messages = [
        {'id':1,'role':'user','content':'Hello'},
        {'id':2,'role':'assistant','mode':'investigate','content':'private event title','payload':{'private_results':[{'title':'private event title'}]}},
        {'id':3,'role':'user','content':'My password is secret'},
        {'id':4,'role':'user','content':'[removed: this message contained information you asked me to forget]'},
        {'id':5,'role':'assistant','mode':'tell','content':'Done: raw old receipt'},
        {'id':6,'role':'assistant','mode':'conversation','content':'What are you building?','payload':{'fact_refs':[7], 'source_refs':['m1']}},
        {'id':7,'role':'assistant','content':'Connect Gmail','payload':{'connection_action':{'kind':'connect'}}},
    ]
    ctx=build_context(messages)
    assert ctx.turns==[{'role':'user','content':'Hello'},{'role':'assistant','content':'What are you building?'}]
    assert ctx.dependencies()=={'context_message_ids':[1,6],'fact_refs':[7],'source_refs':['m1']}


def test_context_is_bounded_and_keeps_chronological_order():
    ctx=build_context([{'id':i,'role':'user','content':'x'*1000} for i in range(30)],max_turns=4,max_tokens=400)
    assert len(ctx.turns)<=4 and sum(len(x['content']) for x in ctx.turns)<=1600
    assert max(ctx.message_ids)==29


def test_reply_failure_does_not_undo_committed_memory():
    ws, tools, _ = workspace('remember')
    ws._receipt.return_value={'headline':'Saved','saved':['example'],'source_kept':True,'extraction':'ok'}
    install_model(tools,'{"intent":"remember"}',TimeoutError())
    result=ws.send('p_00112233',1,'auto','I am learning engineering.')
    assert result['assistant']['payload']['saved']==['example']
    assert result['assistant']['content']=='Thanks for the update.'
    tools.system.add_message.assert_called_once()


def test_classifier_still_rejects_write_question_and_wrong_external_scope():
    assert classify(MagicMock(return_value='{"intent":"remember"}'),'What is my goal?').intent=='clarify'
    assert classify(MagicMock(return_value='{"intent":"conversation","source":"gmail"}'),'Hi').intent=='clarify'
    assert classify(MagicMock(return_value='{"intent":"investigate","source":"gmail","memory_query":"career"}'),'Unread email?').memory_query is None


def test_memory_query_is_sent_only_for_personalization_and_no_tool_calls():
    ws,tools,_=workspace('conversation')
    llm=MagicMock(return_value=response('Here is a general explanation.'))
    tools.system._bounded.return_value=llm
    text, payload=respond(tools.system,'Explain databases','conversation',build_context([]))
    assert text=='Here is a general explanation.' and payload['fact_refs']==[]
    assert 'tools' not in llm.call_args.kwargs
