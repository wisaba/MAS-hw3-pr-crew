"""Explicit infrastructure fixtures, never benchmark outcomes."""
import asyncio,json,os
from pathlib import Path
from unittest.mock import patch
import pytest
from crew.runner import checked_report
from crew.graph import retrieve
from crew.model import Model
from crew.trace import Trace

def test_id_based_peer_validation():
    c={'chunks':[{'id':'src/taskflow/x.py::FULL','path':'src/taskflow/x.py','start':1,'end':4,'code':'x=1'}]}
    r={'observations':[{'chunk_id':'src/taskflow/x.py::FULL','finding':'fixture'}],
       'hypotheses':['unverified'],'boundary_checks':['check']}
    assert checked_report(r,c)['observations'][0]['path']=='src/taskflow/x.py'
    r['observations'][0]['chunk_id']='not-in-context'
    with pytest.raises(ValueError):checked_report(r,c)

def test_retrieval_exact_explicit_file():
    root=Path(__file__).resolve().parents[1]/'vendor/starter/target_repo'
    paths=['src/taskflow/models.py','src/taskflow/runner.py','src/taskflow/parser.py']
    a=retrieve(root,' '.join(paths),True,22000)
    for path in paths:
        chunk=next(c for c in a['chunks'] if c['id']==path+'::FULL')
        assert chunk['code']==(root/path).read_text()

def test_remote_buffered_payload_matches_local_inference_options(tmp_path,monkeypatch):
    from crew.model import buffered_payload
    captured=[]
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def __iter__(self):
            yield json.dumps({'message':{'content':'{"ok":true}'},'done':True,'done_reason':'stop','prompt_eval_count':2,'eval_count':3}).encode()
    class Opener:
        def open(self,req,timeout):
            captured.append((req.full_url,json.loads(req.data),req.get_header('Authorization')))
            return Response()
    monkeypatch.setattr('urllib.request.build_opener',lambda *args:Opener())
    monkeypatch.setenv('LLM_API_KEY','fixture-secret')
    def buffered(url,key,payload):
        captured.append((url,payload,key))
        return '{"ok":true}',{'done_reason':'stop','prompt_eval_count':2,'eval_count':3}
    monkeypatch.setattr('crew.model.buffered_request',buffered)
    for idx,url in enumerate(['http://127.0.0.1:11434','https://fixture.invalid']):
        m=Model(Trace(tmp_path/f'{idx}.jsonl'),url,'qwen3:8b')
        asyncio.run(m.ask('system','user'))
    local,remote=captured
    assert local[1]['think'] is False
    assert remote[1]==buffered_payload(local[1])
    assert remote[1]['stream'] is False
    assert local[2] is None and remote[2]=='fixture-secret'

def test_bridge_native_authentication(monkeypatch):
    from fastapi.testclient import TestClient
    import optional_tunnel
    monkeypatch.setenv('PROXY_API_KEY','fixture-secret')
    with TestClient(optional_tunnel.app) as c:
        assert c.post('/api/chat',json={}).status_code==401
        assert c.get('/provenance').status_code==401
        assert c.post('/api/chat',json={},headers={'Authorization':'Bearer fixture-secret'}).status_code==400
