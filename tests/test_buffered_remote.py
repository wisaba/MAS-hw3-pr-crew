"""Remote transport regression with actual local HTTP fixture, not Qwen inference."""
import asyncio,json,os
from pathlib import Path
import pytest, requests
from crew.trace import Trace
from crew.model import Model,ModelInfrastructureError,ModelOutputError,buffered_request
from test_v41_regressions import serve,send

def test_full_response_and_usage(monkeypatch,tmp_path):
    seen=[]
    def handler(h,p):
        seen.append((h.path,p,h.headers.get('Authorization')))
        send(h,json.dumps({'model':'qwen3:8b','choices':[{'message':{'content':json.dumps({'answer':'x'*3000})},'finish_reason':'stop'}],
             'usage':{'prompt_tokens':200,'completion_tokens':900}}).encode())
    real=requests.post
    with serve(handler) as url:
        monkeypatch.setattr(requests,'post',lambda endpoint,**kw:real(url+'/v1/chat/completions',**kw))
        monkeypatch.setenv('LLM_API_KEY','fixture-key')
        m=Model(Trace(tmp_path/'trace.jsonl'),'https://fixture.invalid','qwen3:8b')
        assert len(asyncio.run(m.ask('sys','user'))['answer'])==3000
    assert m.spent==1100 and m.calls==1
    route,p,auth=seen[0]
    assert route=='/v1/chat/completions' and auth=='Bearer fixture-key'
    assert p=={'model':'qwen3:8b','messages':[{'role':'system','content':'sys'},{'role':'user','content':'/no_think\nuser'}],
               'stream':False,'max_tokens':4096,'temperature':0.25,'seed':11,'response_format':{'type':'json_object'}}
    trace=(tmp_path/'trace.jsonl').read_text()
    assert 'fixture-key' not in trace and 'buffered_bridge' in trace

@pytest.mark.parametrize('status,kind,retry',[(401,'MODEL_AUTH',False),(503,'MODEL_HTTP',True)])
def test_buffered_status(status,kind,retry):
    with serve(lambda h,p:send(h,b'no',status)) as url:
        with pytest.raises(ModelInfrastructureError) as err:
            buffered_request(url,'fixture',{'model':'qwen3:8b'})
    assert err.value.kind==kind and err.value.retryable==retry

def test_buffered_truncation(monkeypatch,tmp_path):
    def handler(h,p):
        send(h,json.dumps({'model':'qwen3:8b','choices':[{'message':{'content':'{"ok":true}'},'finish_reason':'length'}],
            'usage':{'prompt_tokens':10,'completion_tokens':4096}}).encode())
    real=requests.post
    with serve(handler) as url:
        monkeypatch.setattr(requests,'post',lambda endpoint,**kw:real(url+'/v1/chat/completions',**kw))
        monkeypatch.setenv('LLM_API_KEY','fixture')
        m=Model(Trace(tmp_path/'trace.jsonl'),'https://fixture.invalid','qwen3:8b')
        with pytest.raises(ModelOutputError,match='Truncated'):asyncio.run(m.ask('sys','user'))
    assert m.calls==1 and m.spent==4106
