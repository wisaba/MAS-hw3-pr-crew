"""Engineering regression tests; scripted fixtures are not real model results."""
import asyncio,json,subprocess,sys,os
from pathlib import Path
import pytest
from crew.patching import plan,fingerprint
from crew.feedback import classify,targeted
from crew.graph import retrieve

def test_mixed_noop_and_real_change(tmp_path):
    p=tmp_path/'a.py';p.write_text('x=1\ny=2\n')
    edits=[dict(path='a.py',old='x=1',new='x=3'),dict(path='a.py',old='y=2',new='y=2')]
    pending,info=plan(edits,lambda _:p)
    assert pending[p]=='x=3\ny=2\n'
    assert info['applied']==1 and info['skipped_noop_or_duplicate']==1
    assert fingerprint(edits)==fingerprint(edits[:1])==fingerprint(edits[::-1])
    assert p.read_text()=='x=1\ny=2\n'

def test_ambiguous_line_and_exact_location(tmp_path):
    p=tmp_path/'a.py';p.write_text('x=1\nx=1\n')
    e=dict(path='a.py',old='x=1',new='x=3')
    with pytest.raises(ValueError,match=r'AMBIGUOUS_ANCHOR.*matching_lines.*1, 2'):
        plan([e],lambda _:p)
    pending,_=plan([{**e,'start_line':2}],lambda _:p)
    assert pending[p]=='x=1\nx=3\n'
    with pytest.raises(ValueError,match='ANCHOR_NOT_FOUND'):
        plan([{**e,'start_line':3}],lambda _:p)

def test_overlap_and_atomic_multi_file(tmp_path):
    a=tmp_path/'a.py';a.write_text('x=1\ny=2\n')
    b=tmp_path/'b.py';b.write_text('z=3\n')
    es=[dict(path='a.py',old='x=1',new='x=3'),dict(path='b.py',old='z=3',new='z=4')]
    pending,info=plan(es,lambda name:tmp_path/name)
    assert pending=={a:'x=3\ny=2\n',b:'z=4\n'} and info['applied']==2
    with pytest.raises(ValueError,match='OVERLAPPING_EDITS'):
        plan([es[0],dict(path='a.py',old='1\ny=2',new='2\ny=3')],lambda name:tmp_path/name)
    with pytest.raises(SyntaxError):
        plan([es[0],dict(path='b.py',old='z=3',new='z=(')],lambda name:tmp_path/name)
    assert a.read_text()=='x=1\ny=2\n' and b.read_text()=='z=3\n'

def test_noop_does_not_bypass_path_policy(tmp_path,monkeypatch):
    (tmp_path/'src/taskflow').mkdir(parents=True);(tmp_path/'tests').mkdir()
    (tmp_path/'tests/test_a.py').write_text('x=1')
    monkeypatch.setenv('CREW_REPO',str(tmp_path))
    import importlib,crew.mcp_server as m
    m=importlib.reload(m)
    with pytest.raises(ValueError,match='Access denied'):
        m.apply_edits([dict(path='tests/test_a.py',old='x=1',new='x=1')])
    assert not hasattr(m,'write_regression_test')

def test_duplicate_same_anchor_not_double_applied(tmp_path):
    p=tmp_path/'a.py';p.write_text('x=1\n')
    e=dict(path='a.py',old='x=1',new='x=2')
    pending,info=plan([e,e],lambda _:p)
    assert pending[p]=='x=2\n' and info['applied']==1 and info['skipped_noop_or_duplicate']==1

def test_adaptive_retrieval_exact_bounded_multifile():
    root=Path(__file__).resolve().parents[1]/'vendor/starter/target_repo'
    paths=['src/taskflow/models.py','src/taskflow/runner.py','src/taskflow/parser.py']
    a=retrieve(root,' '.join(paths),True,9000,'adaptive')
    assert a['characters']<=9000 and set(paths)<={c['path'] for c in a['chunks']}
    assert a['characters']==sum(len(c['code']) for c in a['chunks'])
    for c in a['chunks']:
        assert c['code']=='\n'.join((root/c['path']).read_text().splitlines()[c['start']-1:c['end']])
    b=retrieve(root,' '.join(paths),True,14000,'adaptive',[paths[2]])
    assert b['characters']<=14000 and paths[2] in {c['path'] for c in b['chunks']}

def test_targeted_feedback_keeps_test_counterexample_and_valid_json():
    rows=[dict(round=1,failure_type='TEST_FAILURE',public_evidence={'output':'assert alpha()==3'},failed_edits=[]),
          dict(round=2,failure_type='DUPLICATE_PATCH',public_evidence={'error':'duplicate'},failed_edits=[])]
    x=json.loads(targeted(rows))
    assert x['latest_failure']['failure_type']=='DUPLICATE_PATCH'
    assert 'assert alpha()==3' in x['last_test_counterexample']['public_evidence']
    assert classify({'returncode':2},'collection')=='IMPORT_ERROR'
    assert classify({'returncode':125})=='TEST_INFRASTRUCTURE'
    assert classify({'error':'AMBIGUOUS_ANCHOR: foo'})=='AMBIGUOUS_ANCHOR'

def fixture_repo(root):
    (root/'src/taskflow').mkdir(parents=True);(root/'tests').mkdir()
    (root/'src/taskflow/__init__.py').write_text('')
    (root/'src/taskflow/a.py').write_text('def alpha():\n    return 1\n')
    (root/'tests/test_a.py').write_text('from taskflow.a import alpha\ndef test_a():\n    assert alpha()==3\n')
    for args in [['init','-b','main'],['config','user.name','Unit Fixture'],['config','user.email','fixture@example.invalid'],['add','.'],['commit','-m','fixture']]:
        subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)

@pytest.mark.parametrize('team',[False,True])
@pytest.mark.cloud_sandbox
def test_real_mcp_v4_feedback_recovery_and_call_cap(tmp_path,monkeypatch,team):
    from crew import runner
    root=tmp_path/'repo';fixture_repo(root)
    roles=[]; inputs=[]
    class Scripted:
        def __init__(self,*args,**kwargs): self.calls=self.spent=self.engineers=0
        async def ask(self,system,user,role='engineer'):
            self.calls+=1;roles.append(role)
            assert self.calls<=4
            if role=='investigator':
                return {'observations':[{'chunk_id':'src/taskflow/a.py::alpha','finding':'fixture only'}],
                        'hypotheses':['fixture hypothesis'],'boundary_checks':['fixture contract']}
            self.engineers+=1;inputs.append(user)
            n=self.engineers+1
            return {'hypothesis':'fixture','targets':['src/taskflow/a.py'],
                    'edits':[dict(path='src/taskflow/a.py',old='return 1',new=f'return {n}'),
                             dict(path='src/taskflow/a.py',old='def alpha():',new='def alpha():')],
                    'regression_test':None}
    monkeypatch.setattr(runner,'Model',Scripted);monkeypatch.setenv('CREW_CLOUD_ACK','1')
    result=asyncio.run(runner.repair(root,'alpha public contract',tmp_path/'run','http://127.0.0.1:1','FIXTURE_ONLY',team=team))
    assert result['public_pass'] and result['rollback_count']==1 and result['patch_count']==2
    assert result['collection_checks']==2 and result['skipped_noop_or_duplicate']==2
    assert result['failure_counts']=={'TEST_FAILURE':1}
    assert result['investigator_refreshes']==0
    assert roles==(['investigator','engineer','engineer'] if team else ['engineer','engineer'])
    assert '"failure_type": "TEST_FAILURE"' in inputs[1]
    assert (root/'src/taskflow/a.py').read_text()=='def alpha():\n    return 3\n'

@pytest.mark.cloud_sandbox
def test_import_check_rollback_and_duplicate_diff(tmp_path,monkeypatch):
    from crew import runner
    root=tmp_path/'repo';fixture_repo(root)
    old=(root/'src/taskflow/a.py').read_text()
    class Scripted:
        def __init__(self,*a,**k):self.calls=self.spent=0
        async def ask(self,*a,**k):
            self.calls+=1
            # Same resulting file with different anchors; no hardcoded real issue fixes.
            edits=[dict(path='src/taskflow/a.py',old='def alpha():',new='raise ImportError("fixture")\ndef alpha():')]
            if self.calls==2:edits=[dict(path='src/taskflow/a.py',old=old,new='raise ImportError("fixture")\n'+old)]
            if self.calls==3:edits=[dict(path='src/taskflow/a.py',old='return 1',new='return 3')]
            return {'hypothesis':'fixture','targets':['src/taskflow/a.py'],'edits':edits,'regression_test':None}
    monkeypatch.setattr(runner,'Model',Scripted);monkeypatch.setenv('CREW_CLOUD_ACK','1')
    r=asyncio.run(runner.repair(root,'alpha',tmp_path/'run','http://127.0.0.1:1','FIXTURE_ONLY'))
    assert r['public_pass'] and r['failure_counts']=={'IMPORT_ERROR':1,'DUPLICATE_PATCH':1}
    assert r['collection_checks']==2 and r['llm_calls']==3 and r['rollback_count']==2

def test_matplotlib_inline_backend_recovery(tmp_path):
    root=Path(__file__).resolve().parents[1]
    # The render path should load even when the kernel exported an invalid backend.
    env={**os.environ,'MPLBACKEND':'module://matplotlib_inline.backend_inline'}
    p=subprocess.run([sys.executable,str(root/'render_outputs.py'),'--help'],env=env,capture_output=True,text=True)
    assert p.returncode==0,p.stderr

def test_profile_matrix_and_fixed_caps():
    from crew.protocol import settings
    configs=[settings(p) for p in 'ABCD']
    assert [c['prompt_version'] for c in configs]==[3,5,5,5]
    assert [c['adaptive_context'] for c in configs]==[False,False,True,True]
    assert [c['targeted_rework'] for c in configs]==[False,False,False,True]
    assert all(c['max_calls']==4 for c in configs)

def test_finalize_preserves_measured_files_on_render_failure(tmp_path,monkeypatch):
    import run_deployment as deploy
    import zipfile
    from types import SimpleNamespace
    root=tmp_path/'package';root.mkdir()
    out=root/'outputs'/'FIXTURE_ONLY';out.mkdir(parents=True)
    (out/'results.json').write_text('[]')
    (out/'manifest.json').write_text('{"execution":"cloud","model":"FIXTURE_ONLY"}')
    monkeypatch.setattr(deploy,'ROOT',root)
    monkeypatch.setattr(deploy.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout='',stderr='fixture renderer error'))
    deploy.finalize(out,{},'cloud')
    with zipfile.ZipFile(tmp_path/'FIXTURE_ONLY.zip') as archive:
        assert archive.testzip() is None
        assert 'FIXTURE_ONLY/results.json' in archive.namelist()
        assert 'fixture renderer error' in archive.read('FIXTURE_ONLY/render.log').decode()

def test_docker_collect_uses_same_readonly_network_disabled_sandbox(tmp_path,monkeypatch):
    import importlib
    from types import SimpleNamespace
    from crew import docker_runner
    root=tmp_path/'repo';fixture_repo(root)
    monkeypatch.setenv('CREW_REPO',str(root));monkeypatch.setenv('CREW_EXECUTION','docker')
    import crew.mcp_server as m
    m=importlib.reload(m)
    calls=[]
    def capture(cmd,**kwargs):
        calls.append(cmd)
        if cmd[:3]==['docker','rm','-f']:return SimpleNamespace(returncode=0,stdout='',stderr='')
        assert '--network=none' in cmd and '--read-only' in cmd and '--collect-only' in cmd
        assert '1000:1000' in cmd
        mount=cmd[cmd.index('--mount')+1]
        stage=Path(mount.split('src=',1)[1].split(',dst=',1)[0])
        assert (stage/'target_repo/src/taskflow/a.py').exists()
        assert not (stage/'target_repo/.git').exists()
        assert not (stage/'hidden_tests').exists()
        return SimpleNamespace(returncode=0,stdout='fixture only',stderr='')
    monkeypatch.setattr(docker_runner.subprocess,'run',capture)
    result=m.run_tests(collect_only=True)
    assert result['returncode']==0 and result['filesystem_isolation']=='docker' and len(calls)==2
