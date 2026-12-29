"""Pristine repository setup and external evaluation helpers; no model access."""
import argparse,asyncio,csv,hashlib,itertools,json,os,random,shutil,subprocess,sys,tempfile,time
from pathlib import Path
from crew.runner import repair,PACKAGE

COMMIT='06a5ca3452c9b487de5a75f9a940e7ac46e5f744'

def git(repo,*args):
    p=subprocess.run(['git',*args],cwd=repo,capture_output=True,text=True,timeout=30)
    if p.returncode: raise RuntimeError(p.stderr)
    return p.stdout.strip()

def prepare(source,repo):
    shutil.copytree(source,repo,ignore=shutil.ignore_patterns('.git','__pycache__','.pytest_cache'))
    git(repo,'init','-b','main');git(repo,'config','user.name','Saba Sattari');git(repo,'config','user.email','student@example.invalid')
    git(repo,'add','.');git(repo,'commit','-m','Baseline: official TaskFlow v0.3.1')
    return git(repo,'rev-parse','HEAD')

def evaluator(repo,oracle_file,out,execution='docker'):
    # Mirror the official run_eval.py layout so __file__-relative fixtures also
    # resolve against the candidate, rather than the pristine starter checkout.
    repo=Path(repo).resolve();oracle_file=Path(oracle_file).resolve();start=time.monotonic()
    if execution=='cloud' and os.environ.get('CREW_CLOUD_ACK')!='1':
        raise ValueError('Cloud oracle execution requires a disposable environment acknowledgment')
    with tempfile.TemporaryDirectory(prefix='crew-oracle-') as temp:
        stage=Path(temp)
        from crew.cloud_sandbox import stage_public,run_cloud
        stage_public(repo,stage/'target_repo')
        (stage/'hidden_tests').mkdir()
        # Copy only the official oracle inputs for the selected issue. No canary or Git.
        for p in oracle_file.parent.iterdir():
            if p.is_file() and not p.is_symlink() and (p==oracle_file or not p.name.startswith('test_issue_')):
                shutil.copyfile(p,stage/'hidden_tests'/p.name)
        stage.chmod(0o755)
        if execution=='docker':
            from crew.docker_runner import run_docker
            runner=run_docker
        elif execution=='cloud': runner=run_cloud
        else: raise ValueError('Unknown oracle execution mode')
        result=runner(stage,'/evaluation','/evaluation/target_repo/src',
            ['-q','/evaluation/hidden_tests/'+oracle_file.name,'--tb=short','-p','no:cacheprovider'],60)
        result.update(passed=result['returncode']==0,execution=execution,
                      layout='official starter layout in a separate temporary evaluation directory')
    Path(out).write_text(json.dumps(result,indent=2));return result

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

