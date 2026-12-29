"""One controlled study. No synthetic results, no fallback from Docker to host."""
import argparse, csv, datetime, getpass, json, os, platform, subprocess, sys, tempfile, urllib.request, urllib.error, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent
EXPECTED_DIGEST='500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41'

def http_json(url,key=None):
    req=urllib.request.Request(url,headers={'Authorization':'Bearer '+key} if key else {})
    with urllib.request.urlopen(req,timeout=30) as r:return json.load(r)

def docker_preflight():
    image=os.environ.get('CREW_DOCKER_IMAGE','pr-crew-sandbox')
    subprocess.run(['docker','info','--format','{{.ServerVersion}}'],check=True)
    identity=subprocess.check_output(['docker','image','inspect',image,'--format','{{.Id}}'],text=True).strip()
    version=subprocess.check_output(['docker','run','--rm','--network=none',image,'python','-c',
        'import sys,pytest,json; print(json.dumps({"python":sys.version.split()[0],"pytest":pytest.__version__}))'],text=True)
    v=json.loads(version);v.update(image=image,image_id=identity,execution='docker')
    if v['pytest']!='8.3.3':raise RuntimeError('Expected pytest 8.3.3 in sandbox')
    from crew.docker_runner import run_docker
    with tempfile.TemporaryDirectory(prefix='crew-original-') as tmp:
        import shutil
        stage=Path(tmp);stage.chmod(0o755)
        source=ROOT/'vendor/starter/target_repo'
        target=stage/'target_repo';target.mkdir()
        for name in ['src','tests','workflows','docs','README.md','pyproject.toml']:
            p=source/name
            if p.is_dir():shutil.copytree(p,target/name,ignore=shutil.ignore_patterns('__pycache__','.pytest_cache'))
            elif p.is_file():shutil.copyfile(p,target/name)
        result=run_docker(stage,'/evaluation/target_repo','/evaluation/target_repo/src',['tests','-q','--tb=short','-p','no:cacheprovider'],60)
        print(result['output'])
        if result['returncode']!=0 or '20 passed' not in result['output']:raise RuntimeError('Docker pristine baseline failed')
    (ROOT/'original_public_baseline_docker.txt').write_text(result['output'])
    return v

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--execution',required=True,choices=['cloud','docker']);p.add_argument('--quick',action='store_true')
    p.add_argument('--base-url',default=None);p.add_argument('--output');p.add_argument('--all-paired',action='store_true')
    p.add_argument('--paired-check',action='store_true');p.add_argument('--profile',choices=['A','B','C','D'],default='D')
    p.add_argument('--finalize-only',action='store_true',help='Render and archive existing measured results; never rerun model')
    p.add_argument('--focus-issue',type=int,choices=range(1,8),help='Standalone paired follow-up on one issue (three seeds, no coverage)')
    p.add_argument('--focus-seed',type=int,choices=[11,22,33],help='Repeat only one seed for a paired focus study')
    a=p.parse_args()
    if a.focus_seed is not None and a.focus_issue is None:p.error('--focus-seed requires --focus-issue')
    env={**os.environ,'PYTHONPATH':str(ROOT/'src'),'PYTHONUNBUFFERED':'1','MPLBACKEND':'Agg'}
    if sum((a.quick,a.paired_check,a.all_paired,a.focus_issue is not None))>1:p.error('Choose one study mode')
    if a.finalize_only:
        if not a.output:p.error('--finalize-only requires --output')
        finalize(Path(a.output).resolve(),env,a.execution);return
    sys.path.insert(0,str(ROOT/'src'))
    if a.execution=='docker':
        backend=docker_preflight()
        env['CREW_DOCKER_IMAGE']=backend['image_id']
        url=(a.base_url or os.environ.get('LLM_BASE_URL') or input('Colab HTTPS URL (without /v1): ')).strip().rstrip('/').removesuffix('/v1')
        if not url.startswith('https://'):raise RuntimeError('Use the authenticated HTTPS tunnel URL')
        key=os.environ.get('LLM_API_KEY') or getpass.getpass('Private Colab API key: ')
        env['LLM_API_KEY']=key
        try:provenance=http_json(url+'/provenance',key)
        except urllib.error.HTTPError as e:
            if e.code==401:raise RuntimeError('Unauthorized: copy the current V4.1 private API key (input is hidden; do not include quotes).') from None
            raise
        if provenance.get('model')!='qwen3:8b' or provenance.get('digest')!=EXPECTED_DIGEST or provenance.get('ollama_version',{}).get('version')!='0.13.4':
            raise RuntimeError('Model digest or Ollama version differs')
        (ROOT/'model_provenance.json').write_text(json.dumps(provenance,indent=2))
        # Preflight uses the same complete-response transport as all remote agents.
        from crew.model import buffered_request
        request={'model':'qwen3:8b','messages':[{'role':'user','content':'/no_think\nReturn JSON with ok=true.'}],
            'stream':False,'response_format':{'type':'json_object'},'temperature':0.25,'seed':11,'max_tokens':4096}
        text,final=buffered_request(url,key,request)
        if final['done_reason']!='stop' or json.loads(text).get('ok') is not True:
            raise RuntimeError('Remote buffered generation probe failed')
        backend['model_transport']='authenticated_buffered_bridge'
        print('DOCKER AND REMOTE MODEL PREFLIGHT PASSED',flush=True)
    else:
        if not os.environ.get('COLAB_RELEASE_TAG') and os.environ.get('CREW_CLOUD_ACK')!='1':
            raise RuntimeError('Cloud mode must run only in a disposable Colab environment')
        env['CREW_CLOUD_ACK']='1'
        from crew.cloud_sandbox import preflight
        from crew.provenance import verify_live
        os.environ['CREW_CLOUD_ACK']='1'
        backend=preflight()
        url='http://127.0.0.1:11434'
        provenance=verify_live(json.loads((ROOT/'model_provenance.json').read_text()),generate=True)
        print('CLOUD SANDBOX AND LIVE MODEL PREFLIGHT PASSED',flush=True)
    (ROOT/'test_backend_provenance.json').write_text(json.dumps(backend,indent=2))
    print('Backend:',backend,flush=True)
    output=Path(a.output).resolve() if a.output else ROOT/'outputs'/('v43_'+a.profile+'_'+a.execution+'_'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    issues=[a.focus_issue] if a.focus_issue is not None else [1] if a.quick else list(range(1,8)) if a.all_paired else [1,4]
    seeds=[a.focus_seed] if a.focus_seed is not None else [11] if a.quick or a.paired_check else [11,22,33]
    cmd=[sys.executable,'-m','crew.study','--output',str(output),'--issues',*map(str,issues),'--seeds',*map(str,seeds),
         '--model','qwen3:8b','--base-url',url,'--rounds','3','--budget','65000','--execution',a.execution,'--profile',a.profile]
    if not a.quick and not a.paired_check and not a.all_paired and a.focus_issue is None:cmd.append('--coverage')
    subprocess.run(cmd,cwd=ROOT,env=env,check=True)
    finalize(output,env,a.execution)

def finalize(output,env,execution):
    # Results are written before plotting. A plot failure cannot destroy measured data.
    if not (output/'results.json').is_file():raise RuntimeError('No completed measured results to archive')
    manifest=json.loads((output/'manifest.json').read_text())
    if manifest.get('execution')!=execution:raise RuntimeError('Execution mode differs from saved manifest')
    render=subprocess.run([sys.executable,str(ROOT/'render_outputs.py'),'--study',str(output)],cwd=ROOT,env={**env,'MPLBACKEND':'Agg'},capture_output=True,text=True)
    (output/'render.log').write_text(render.stdout+render.stderr)
    print(render.stdout,render.stderr,flush=True)
    (ROOT/('latest_'+execution+'.txt')).write_text(str(output))
    dest=ROOT.parent/(output.name+'.zip')
    temp=dest.with_suffix('.zip.tmp')
    with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
        for path in output.rglob('*'):
            rel=path.relative_to(output)
            if path.is_file() and not path.is_symlink() and 'workspaces' not in rel.parts:
                z.write(path,output.name+'/'+rel.as_posix())
    with zipfile.ZipFile(temp) as z:
        if z.testzip():raise RuntimeError('Archive CRC failed')
    temp.replace(dest)
    print('STUDY ZIP:',dest,flush=True)
    if render.returncode:
        print('WARNING: measured results archived; rendering failed. See render.log; use --finalize-only to retry.',flush=True)

if __name__=='__main__':main()
