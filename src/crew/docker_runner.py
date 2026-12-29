"""Constrained Docker test command. No host paths besides disposable test stage."""
import os,subprocess,time,uuid
from pathlib import Path

def run_docker(stage,workdir,pythonpath,args,timeout):
    name='hw3-sandbox-'+uuid.uuid4().hex[:16]
    cmd=['docker','run','--name',name,'--rm','--network=none','--read-only',
         '--user','1000:1000','--cap-drop=ALL','--security-opt=no-new-privileges',
         '--pids-limit=100','--memory=768m','--cpus=2',
         '--tmpfs','/tmp:rw,noexec,nosuid,size=64m',
         '--mount',f'type=bind,src={Path(stage).resolve()},dst=/evaluation,readonly',
         '-w',workdir,'-e','PYTHONPATH='+pythonpath,'-e','PYTEST_DISABLE_PLUGIN_AUTOLOAD=1',
         '-e','PYTHONDONTWRITEBYTECODE=1','-e','HOME=/tmp',
         os.environ.get('CREW_DOCKER_IMAGE','pr-crew-sandbox'),
         'python','-m','pytest',*args]
    start=time.monotonic()
    try:
        p=subprocess.run(cmd,capture_output=True,text=True,timeout=timeout)
        return {'returncode':p.returncode,'output':p.stdout+p.stderr,'timeout':False,
                'seconds':round(time.monotonic()-start,3),'filesystem_isolation':'docker',
                'docker_image':os.environ.get('CREW_DOCKER_IMAGE','pr-crew-sandbox')}
    except subprocess.TimeoutExpired as e:
        return {'returncode':124,'output':str(e.stdout or '')+'\nDocker test timeout','timeout':True,
                'seconds':round(time.monotonic()-start,3),'filesystem_isolation':'docker'}
    finally:
        # Only the uniquely named container created by this invocation is removed.
        try: subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=15)
        except (OSError,subprocess.TimeoutExpired):pass
