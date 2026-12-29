"""Integrity receipts for completed attempts; detects accidental tampering, not a signature."""
import json, hashlib, subprocess, shutil
from pathlib import Path
from crew.cloud_sandbox import PUBLIC

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write(path,obj):
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(obj,sort_keys=True,indent=2));tmp.replace(path)

def files(root, paths=PUBLIC):
    result={}
    for name in paths:
        p=root/name
        for f in ([p] if not p.is_dir() else sorted(p.rglob('*'))):
            if f.is_symlink(): raise RuntimeError('Symlink in evaluation inputs: '+str(f))
            if f.is_file() and not any(x in ('.git','__pycache__','.pytest_cache') for x in f.relative_to(root).parts):
                result[f.relative_to(root).as_posix()]=sha(f)
    return result

def git(repo,*args):
    return subprocess.check_output(['git',*args],cwd=repo,text=True,stderr=subprocess.STDOUT,timeout=30).strip()

def snapshot(folder,repo,r):
    if git(repo,'rev-parse','HEAD')!=r['commit'] or git(repo,'status','--porcelain','--untracked-files=all'):
        raise RuntimeError('Workspace not at clean frozen commit: '+r['run'])
    if git(repo,'diff',r['baseline_commit'],r['commit'])!=(folder/'patch.diff').read_text():
        raise RuntimeError('Frozen git diff mismatch: '+r['run'])
    return {'commit':r['commit'],'files':files(repo),'artifacts':{p:sha(folder/p) for p in 
            ('attempt_complete.json','patch.diff','attempt.bundle','events.jsonl') if (folder/p).is_file()}}

def verify(folder,repo,restore=True):
    receipt=folder/'integrity.json'
    if not receipt.is_file():raise RuntimeError('Missing attempt integrity receipt: '+folder.name)
    stored=json.loads(receipt.read_text())
    for name,digest in stored['artifacts'].items():
        if not (folder/name).is_file() or sha(folder/name)!=digest:raise RuntimeError('Attempt artifact changed: '+folder.name+'/'+name)
    r=json.loads((folder/'attempt_complete.json').read_text())
    if not repo.exists():
        if not restore:raise RuntimeError('Missing frozen workspace')
        temp=repo.with_name(repo.name+'.restore')
        if temp.exists():raise RuntimeError('Interrupted workspace restoration: '+str(temp))
        subprocess.run(['git','clone','-q','--branch',r['branch'],str(folder/'attempt.bundle'),str(temp)],check=True,timeout=60)
        try:
            if snapshot(folder,temp,r)!=stored:raise RuntimeError('Restored workspace mismatch')
            temp.rename(repo)
        except BaseException:
            shutil.rmtree(temp);raise
    if snapshot(folder,repo,r)!=stored:raise RuntimeError('Frozen workspace or evidence changed: '+folder.name)
    return r
