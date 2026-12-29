"""Real local HTTP and sandbox probes; not Qwen and not model-performance evidence."""
import asyncio,json,threading,os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pytest
from crew.trace import Trace
from crew.model import Model,ModelInfrastructureError,ModelOutputError
from crew.provenance import verify_live,DIGEST,MODEL,VERSION

@contextmanager
def serve(callback):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):callback(self,None)
        def do_POST(self):callback(self,json.loads(self.rfile.read(int(self.headers['Content-Length']))))
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:yield f'http://127.0.0.1:{server.server_port}'
    finally:server.shutdown();server.server_close()

def send(h,content,status=200):
    h.send_response(status);h.end_headers();h.wfile.write(content)

@pytest.mark.parametrize('status,expected,count',[(503,'MODEL_HTTP',2),(401,'MODEL_AUTH',1),(429,'MODEL_RATE_LIMIT',2)])
def test_real_transport_failure_budget(tmp_path,status,expected,count):
    calls=[]
    def handler(h,p):
        calls.append(p['options']['seed']);send(h,b'fixture',status)
    with serve(handler) as url:
        client=Model(Trace(tmp_path/'trace.jsonl'),url,'FIXTURE_NOT_QWEN')
        with pytest.raises(ModelInfrastructureError) as error:asyncio.run(client.ask('s','u'))
    assert error.value.kind==expected and client.calls==count and len(set(calls))==1
    assert client.spent>=count*4096 and client.transport_retries==count-1

def test_real_transport_recovery_and_invalid_json(tmp_path):
    calls=[]
    def handler(h,p):
        calls.append(p['options']['seed'])
        if len(calls)==1:send(h,b'fixture',503)
        else:
            body='{"ok":true}' if len(calls)==2 else 'not json'
            send(h,(json.dumps({'message':{'content':body},'done':True,'done_reason':'stop','eval_count':3})+'\n').encode())
    with serve(handler) as url:
        c=Model(Trace(tmp_path/'trace.jsonl'),url,'FIXTURE_NOT_QWEN')
        assert asyncio.run(c.ask('s','u'))=={'ok':True}
        with pytest.raises(ModelOutputError):asyncio.run(c.ask('s','u'))
    assert calls==[11,11,12] and c.transport_retries==1

def test_live_provenance_rejects_stale_record():
    digest=[DIGEST]
    def handler(h,p):
        x={'version':VERSION} if h.path=='/api/version' else {'models':[{'name':MODEL,'digest':digest[0],'size_vram':1}]}
        if h.path=='/api/chat':x={'done':True,'done_reason':'stop','message':{'content':'{"ok":true}'}}
        send(h,json.dumps(x).encode())
    record={'model':MODEL,'digest':DIGEST,'ollama_version':{'version':VERSION},'hardware':'FIXTURE'}
    with serve(handler) as url:
        assert verify_live(record,url,True)==record
        digest[0]='wrong'
        with pytest.raises(RuntimeError,match='Live model digest mismatch'):verify_live(record,url)

@pytest.mark.cloud_sandbox
def test_actual_cloud_isolation(monkeypatch):
    from crew.cloud_sandbox import preflight
    monkeypatch.setenv('CREW_CLOUD_ACK','1')
    assert preflight()['isolation']=='bubblewrap+seccomp'

def test_no_cloud_fallback(monkeypatch,tmp_path):
    from crew.cloud_sandbox import execute
    monkeypatch.setattr('shutil.which',lambda _:None)
    r=execute(tmp_path,'/evaluation','/evaluation',['-c','raise SystemExit(0)'],1)
    assert r['returncode']==125 and 'unavailable' in r['output']
