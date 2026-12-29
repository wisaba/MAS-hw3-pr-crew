"""Verify the live Ollama service; recorded metadata alone is not proof."""
import json,urllib.request
MODEL='qwen3:8b'
DIGEST='500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41'
VERSION='0.13.4'

def verify_live(record,base_url='http://127.0.0.1:11434',generate=False):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def http(path,payload=None):
        request=urllib.request.Request(base_url+path,data=json.dumps(payload).encode() if payload is not None else None,headers={'Content-Type':'application/json'})
        with opener.open(request,timeout=120 if payload else 15) as response:return json.load(response)
    if record.get('model')!=MODEL or record.get('digest')!=DIGEST or record.get('ollama_version',{}).get('version')!=VERSION:
        raise RuntimeError('Recorded model provenance mismatch')
    if http('/api/version').get('version')!=VERSION:raise RuntimeError('Live Ollama version mismatch')
    def item(path):
        return next((m for m in http(path).get('models',[]) if m.get('name')==MODEL or m.get('model')==MODEL),{})
    if item('/api/tags').get('digest')!=DIGEST:raise RuntimeError('Live model digest mismatch')
    if generate:
        result=http('/api/chat',{'model':MODEL,'messages':[{'role':'user','content':'/no_think\nReturn JSON with ok=true.'}],
            'think':False,'stream':False,'format':'json','keep_alive':'30m',
            'options':{'temperature':0.25,'seed':11,'num_predict':128,'num_ctx':16384}})
        if result.get('done') is not True or result.get('done_reason')=='length' or json.loads(result.get('message',{}).get('content','')).get('ok') is not True:
            raise RuntimeError('Live generation probe failed')
    loaded=item('/api/ps')
    if loaded.get('digest')!=DIGEST or (record.get('hardware')!='CPU' and loaded.get('size_vram',0)<=0):
        raise RuntimeError('Live model not loaded with expected weights/GPU; rerun model setup')
    return record
