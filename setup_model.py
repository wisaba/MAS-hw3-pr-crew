"""Start the original qwen3:8b locally; no external credentials or tunnel required."""
import argparse
import json
import os
import shutil
import subprocess
import tarfile
import time
import urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parent
RUNTIME=ROOT/'runtime'
API='http://127.0.0.1:11434'
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def http(path,payload=None,timeout=10):
    req=urllib.request.Request(API+path, data=json.dumps(payload).encode() if payload is not None else None,
                               headers={'Content-Type':'application/json'})
    with OPENER.open(req,timeout=timeout) as response:
        return json.load(response)

def command(cmd,log_path,env=None,timeout=1800):
    with Path(log_path).open('w') as log:
        process=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT,env=env)
    start=time.monotonic()
    while True:
        try:
            code=process.wait(timeout=20)
            break
        except subprocess.TimeoutExpired:
            print(f'  {Path(cmd[0]).name}: working ({int(time.monotonic()-start)}s)',flush=True)
            if time.monotonic()-start>timeout:
                process.kill();process.wait()
                raise TimeoutError('Setup deadline reached; see '+str(log_path))
    if code:
        raise RuntimeError(Path(log_path).read_text(errors='replace')[-2500:])


def setup(model='qwen3:8b',allow_cpu=False):
    RUNTIME.mkdir(exist_ok=True)
    gpu=shutil.which('nvidia-smi')
    gpu_info='CPU'
    if gpu:
        result=subprocess.run([gpu,'--query-gpu=name,memory.total','--format=csv,noheader'],capture_output=True,text=True)
        gpu_info=result.stdout.strip() if result.returncode==0 else 'CPU'
    if gpu_info=='CPU' and not allow_cpu:
        raise RuntimeError('Select Colab Runtime > Change runtime type > T4 GPU, then rerun. CPU is disabled by default.')
    print('Hardware:',gpu_info,flush=True)
    try:
        version=http('/api/version')
        binary=shutil.which('ollama')
        print('Reusing running Ollama:',version,flush=True)
    except Exception:
        binary=shutil.which('ollama')
        if not binary:
            install=RUNTIME/'ollama'
            binary=str(install/'bin/ollama')
            if not Path(binary).exists():
                archive=RUNTIME/'ollama-linux-amd64.tgz'
                url='https://github.com/ollama/ollama/releases/download/v0.13.4/ollama-linux-amd64.tgz'
                print('Installing pinned Ollama v0.13.4...',flush=True)
                command(['curl','-fL','--retry','3','--connect-timeout','20',url,'-o',str(archive)],
                        RUNTIME/'install.log',timeout=900)
                install.mkdir(exist_ok=True)
                with tarfile.open(archive) as tar:
                    tar.extractall(install,filter='data')
                archive.unlink()
        env={**os.environ,'OLLAMA_HOST':'127.0.0.1:11434','OLLAMA_CONTEXT_LENGTH':'16384',
             'OLLAMA_FLASH_ATTENTION':'1','OLLAMA_KV_CACHE_TYPE':'q8_0',
             'OLLAMA_NUM_PARALLEL':'1','OLLAMA_MAX_LOADED_MODELS':'1',
             'OLLAMA_MODELS':str(RUNTIME/'models')}
        with (RUNTIME/'ollama.log').open('a') as log:
            process=subprocess.Popen([binary,'serve'],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        for _ in range(60):
            try:
                version=http('/api/version');break
            except Exception:
                if process.poll() is not None: raise RuntimeError('Ollama stopped; inspect runtime/ollama.log')
                time.sleep(1)
        else: raise RuntimeError('Ollama did not start.')
    tags=http('/api/tags').get('models',[])
    if not any(x['name']==model for x in tags):
        print('Downloading original model:',model,flush=True)
        # /api/pull writes incremental download progress without requiring a global CLI.
        req=urllib.request.Request(API+'/api/pull',data=json.dumps({'model':model,'stream':True}).encode(),
                                    headers={'Content-Type':'application/json'})
        last=0
        with OPENER.open(req,timeout=1800) as response:
            for line in response:
                event=json.loads(line)
                if event.get('error'):raise RuntimeError(event['error'])
                if time.monotonic()-last>15:
                    print(' ',event.get('status'),event.get('completed',''),flush=True);last=time.monotonic()
    if version.get('version')!='0.13.4':
        raise RuntimeError('Unexpected Ollama version; expected pinned 0.13.4. Use a fresh runtime.')
    print('Warming up and checking real generation...',flush=True)
    probe=http('/api/chat',{'model':model,'messages':[{'role':'user','content':'Reply only OK. /no_think'}],
                            'think':False,'stream':False,'keep_alive':'30m',
                            'options':{'num_ctx':16384,'num_predict':128,'temperature':0}},timeout=480)
    if not probe.get('done') or probe.get('done_reason')=='length' or not probe.get('message',{}).get('content','').strip():
        raise RuntimeError('Model generated no complete final answer.')
    models=http('/api/tags')['models']
    item=next(x for x in models if x['name']==model)
    if item['digest']!='500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41':
        raise RuntimeError('Unexpected model digest; stop rather than compare different weights.')
    loaded=http('/api/ps')
    vram=sum(x.get('size_vram',0) for x in loaded.get('models',[]) if x.get('digest')==item['digest'])
    if gpu_info!='CPU' and vram==0 and not allow_cpu:
        raise RuntimeError('GPU exists but Ollama did not allocate GPU memory.')
    provenance={'model':model,'digest':item['digest'],'ollama_version':version,'hardware':gpu_info,
                'size_vram_bytes':vram,'context_length':16384,'thinking':False,
                'endpoint':API,'sample_answer':probe['message']['content'],
                'recorded_at_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())}
    target=ROOT/'model_provenance.json'
    if target.exists():
        prior=json.loads(target.read_text())
        if prior.get('digest')!=provenance['digest']:
            raise RuntimeError('Model digest changed. Use a new experiment directory.')
        invariant=['model','digest','ollama_version','hardware','context_length','thinking','endpoint']
        if all(prior.get(k)==provenance.get(k) for k in invariant):
            provenance=prior
    target.write_text(json.dumps(provenance,indent=2))
    print('MODEL READY:',model,'| answer:',repr(probe['message']['content']),flush=True)
    return provenance

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--allow-cpu',action='store_true');p.add_argument('--model',default='qwen3:8b')
    a=p.parse_args();setup(a.model,a.allow_cpu)
