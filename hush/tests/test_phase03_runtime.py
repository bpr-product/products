"""Execute actual LangGraph edges using mocked services; no live credentials."""
from unittest.mock import MagicMock
import pytest
pytest.importorskip('langgraph', reason='Install requirements-agents.txt for real graph runtime verification.')

from backend.source.service.agents.ask_agent import run_tool_ask
from backend.source.service.agents.tools import ToolSet
from backend.source.service.conversation.references import ReferenceContext
from test_agent_product import fixture
from test_phase02_nodes import call


def test_graph_replans_after_premature_final_answer():
    tools, repo = fixture()
    model = MagicMock(side_effect=[{'role':'assistant','content':'Unverified answer'}, call('get_source_evidence',{'memory_id':7},1), {'role':'assistant','content':'Budget [F7] supported by [S:m1].'}])
    result=run_tool_ask(tools,'Verify supporting evidence for memory 7',mode='native',native=model)
    assert result['investigation_status']=='complete' and result['cited']==['F7','S:m1']
    assert model.call_count==3
    repo.fact.assert_called_once_with(7)


def test_graph_semantically_validates_sender_before_tool_execution():
    base,_=fixture(); integrations=MagicMock()
    def read(user,provider,reader):
        adapter=MagicMock(); adapter.get.return_value={'resultSizeEstimate':0}
        result=reader(adapter,'private-token')
        assert adapter.get.call_args.args[2]['q']=='from:"person@example.com"'
        assert 'after:' not in adapter.get.call_args.args[2]['q']
        return result
    integrations.account_read.side_effect=read
    tools=ToolSet(base.system,base.project,question='Get all messages from person',user_id='a',integrations=integrations,external_sources=('gmail',),references=ReferenceContext(('person@example.com',),(1,)))
    model=MagicMock(return_value=call('get_inbox_messages',{'start_date':'2026-12-03','end_date':'2026-12-03'},1))
    result=run_tool_ask(tools,tools.question,mode='native',native=model)
    assert result['private_results'][0]['count']==0
    assert result['private_results'][0]['query']['sender']=='person@example.com'
    assert result['private_results'][0]['query']['start_date'] is None
