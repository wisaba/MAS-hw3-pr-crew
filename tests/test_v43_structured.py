"""Synthetic engineering fixtures, never measured agent results."""
import asyncio,json,subprocess
from pathlib import Path
import pytest
from crew.structured import public_targets,catalog,compile_edits
from crew.graph import retrieve
from crew.patching import plan

def sample(root):
    (root/'src/taskflow').mkdir(parents=True)
    (root/'tests').mkdir()
    (root/'src/taskflow/__init__.py').write_text('')
    (root/'src/taskflow/a.py').write_text('class A:\n    def alpha(self):\n        return 1\n')
    (root/'src/taskflow/b.py').write_text('class B:\n    def beta(self):\n        return 2\n')
    (root/'tests/test_fixture.py').write_text('from taskflow.a import A\nfrom taskflow.b import B\ndef test_both():\n    assert (A().alpha(),B().beta())==(7,9)\n')
    for args in [['init','-b','main'],['config','user.name','Unit Fixture'],['config','user.email','fixture@example.invalid'],['add','.'],['commit','-m','fixture']]:
        subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)

ISSUE='Requirements: `src/taskflow/a.py` (`A.alpha`) must return 7; `src/taskflow/b.py` (`B.beta`) must return 9.'

def test_public_issue02_targets_present():
    root=Path(__file__).resolve().parents[1]/'vendor/starter'
    issue=next((root/'issues').glob('ISSUE-02*')).read_text()
    ctx=retrieve(root/'target_repo',issue,True,9000,'adaptive')
    targets=public_targets(issue,ctx['chunks'])
    assert [c['symbol'] for c in targets]==['compute_key','_run_single_task']
    entries=catalog(targets)
    assert set(e['target'] for e in entries.values())=={1,2}
    assert all(e['old'] in (root/'target_repo'/e['path']).read_text() for e in entries.values())
    assert all(set(e)=={'old','start_line','path','symbol','target'} for e in entries.values())

def test_exact_statement_compiler_and_scope(tmp_path):
    sample(tmp_path)
    ctx=retrieve(tmp_path,ISSUE,True,9000,'adaptive')
    t=public_targets(ISSUE,ctx['chunks']); c=catalog(t)
    a=next(k for k,e in c.items() if e['target']==1)
    b=next(k for k,e in c.items() if e['target']==2)
    raw={'edits':[{'id':a,'replacement':'result = 7\nreturn result'},{'id':b,'replacement':'return 9'}]}
    es=compile_edits(raw,c,{1,2})
    pending,info=plan(es,lambda name:tmp_path/name)
    assert '        result = 7\n        return result' in pending[tmp_path/'src/taskflow/a.py']
    assert info['applied']==2
    with pytest.raises(ValueError,match='out-of-scope'):
        compile_edits(raw,c,{1})
    with pytest.raises(ValueError,match='missing'):
        compile_edits({'edits':raw['edits'][:1]},c,{1,2})
    with pytest.raises(ValueError,match='unknown'):
        compile_edits({'edits':[{'id':'BAD','replacement':'return 8'}]},c,{1})

@pytest.mark.cloud_sandbox
def test_real_mcp_decomposed_agent_transaction(tmp_path,monkeypatch):
    from crew import runner
    repo=tmp_path/'repo';sample(repo)
    roles=[]
    class Scripted:
        def __init__(self,*a,**k):self.spent=self.calls=0
        async def ask(self,system,user,role='engineer'):
            self.calls+=1;roles.append(role)
            if role=='investigator':
                return {'observations':[{'chunk_id':'src/taskflow/a.py::A::alpha','finding':'fixture'}],
                        'hypotheses':['fixture'],'boundary_checks':['fixture']}
            assert 'ASSIGNED TARGETS:' in user
            import re
            m=re.search(r'(T[12]S\d+):\s+return [12]',user)
            assert m
            return {'edits':[{'id':m.group(1),'replacement':'return '+('7' if m.group(1).startswith('T1') else '9')}]}
    monkeypatch.setattr(runner,'Model',Scripted)
    monkeypatch.setenv('CREW_CLOUD_ACK','1')
    r=asyncio.run(runner.repair(repo,ISSUE,tmp_path/'run','http://127.0.0.1:1','FIXTURE_ONLY',team=True))
    assert r['public_pass'] and r['llm_calls']==3 and roles==['investigator','engineer','engineer']
    assert r['patch_count']==1
    ev=[json.loads(line) for line in (tmp_path/'run/events.jsonl').read_text().splitlines()]
    assert len([e for e in ev if e['kind']=='statement_proposal'])==2
    assert (repo/'src/taskflow/a.py').read_text().endswith('        return 7\n')
    assert (repo/'src/taskflow/b.py').read_text().endswith('        return 9\n')

@pytest.mark.cloud_sandbox
def test_decomposed_rework_joint_four_calls(tmp_path,monkeypatch):
    from crew import runner
    repo=tmp_path/'repo';sample(repo)
    roles=[]
    class Scripted:
        def __init__(self,*a,**k):self.spent=self.calls=0
        async def ask(self,system,user,role='engineer'):
            self.calls+=1;roles.append(role)
            if role=='investigator':
                return {'observations':[{'chunk_id':'src/taskflow/a.py::A::alpha','finding':'fixture'}],
                        'hypotheses':['fixture'],'boundary_checks':['fixture']}
            import re
            matches=re.findall(r'(T[12]S\d+):\s+return [12]',user)
            if self.calls==4:
                assert 'TEST_FAILURE' in user and len(matches)==2
                return {'edits':[{'id':k,'replacement':'return '+('7' if k.startswith('T1') else '9')} for k in matches]}
            return {'edits':[{'id':matches[0],'replacement':'return '+('6' if self.calls==2 else '9')}]}
    monkeypatch.setattr(runner,'Model',Scripted)
    monkeypatch.setenv('CREW_CLOUD_ACK','1')
    r=asyncio.run(runner.repair(repo,ISSUE,tmp_path/'run','http://127.0.0.1:1','FIXTURE_ONLY',team=True))
    assert r['public_pass'] and r['llm_calls']==4 and r['rollback_count']==1
    assert r['failure_counts']=={'TEST_FAILURE':1}
