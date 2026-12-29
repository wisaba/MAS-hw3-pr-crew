"""Engineering-only validation. No real bug solution or fabricated model result."""
import asyncio
from pathlib import Path
import json
import pytest
from crew.patching import plan
from crew.graph import retrieve

def test_unique_exact_line_hint_relocated(tmp_path):
    p=tmp_path/'a.py'
    p.write_text('x=1\ny=2\nz=3\n')
    edits=[dict(path='a.py',old='y=2',new='y=5',start_line=1)]
    pending,info=plan(edits,lambda _:p)
    assert pending[p]=='x=1\ny=5\nz=3\n'
    assert info['exact_anchor_relocations']==[dict(path='a.py',requested_line=1,actual_line=2)]
    assert p.read_text()=='x=1\ny=2\nz=3\n'

def test_no_fuzzy_or_ambiguous_relocation(tmp_path):
    p=tmp_path/'a.py';p.write_text('x=1\nx=1\n')
    for old in ['x=1','x=9']:
        with pytest.raises(ValueError,match='ANCHOR_NOT_FOUND'):
            plan([dict(path='a.py',old=old,new='x=2',start_line=5)],lambda _:p)
    with pytest.raises(ValueError,match='AMBIGUOUS_ANCHOR'):
        plan([dict(path='a.py',old='x=1',new='x=2')],lambda _:p)

def test_issue02_public_context_contains_both_required_symbols():
    starter=Path(__file__).resolve().parents[1]/'vendor/starter'
    issue=next((starter/'issues').glob('ISSUE-02*')).read_text()
    result=retrieve(starter/'target_repo',issue,True,9000,'adaptive')
    assert result['characters']<=9000
    assert {'compute_key','_run_single_task'} <= {c['symbol'] for c in result['chunks']}
    assert result['relations']

@pytest.mark.cloud_sandbox
def test_team_has_three_engineer_rounds_and_relocation_trace(tmp_path,monkeypatch):
    from crew import runner
    from test_v4_regressions import fixture_repo
    repo=tmp_path/'repo';fixture_repo(repo)
    roles=[]
    class Scripted:
        def __init__(self,*args,**kwargs): self.calls=self.spent=self.engineers=0
        async def ask(self,system,user,role='engineer'):
            self.calls+=1;roles.append(role)
            if role=='investigator':
                return {'observations':[{'chunk_id':'src/taskflow/a.py::alpha','finding':'fixture only'}],
                        'hypotheses':['fixture hypothesis'],'boundary_checks':['fixture contract']}
            self.engineers+=1
            value=[4,5,3][self.engineers-1]
            return {'hypothesis':'fixture','targets':['src/taskflow/a.py'],
                    'edits':[dict(path='src/taskflow/a.py',old='return 1',new=f'return {value}',start_line=10)],
                    'regression_test':None}
    monkeypatch.setattr(runner,'Model',Scripted);monkeypatch.setenv('CREW_CLOUD_ACK','1')
    r=asyncio.run(runner.repair(repo,'alpha public contract',tmp_path/'run','http://127.0.0.1:1','FIXTURE_ONLY',team=True))
    assert r['public_pass'] and r['rollback_count']==2 and r['llm_calls']==4
    assert roles==['investigator','engineer','engineer','engineer']
    events=[json.loads(line) for line in (tmp_path/'run/events.jsonl').read_text().splitlines()]
    assert len([e for e in events if e['kind']=='exact_anchor_relocated'])==3

def test_focus_only_schedules_paired_three_seeds(tmp_path,monkeypatch):
    import run_deployment as d
    import sys
    from crew import cloud_sandbox,provenance
    monkeypatch.setenv('CREW_CLOUD_ACK','1')
    monkeypatch.setattr(d,'ROOT',tmp_path)
    (tmp_path/'model_provenance.json').write_text('{}')
    monkeypatch.setattr(cloud_sandbox,'preflight',lambda:{'execution':'cloud'})
    monkeypatch.setattr(provenance,'verify_live',lambda *a,**k:{})
    calls=[]
    monkeypatch.setattr(d.subprocess,'run',lambda cmd,**kw:calls.append(cmd))
    monkeypatch.setattr(d,'finalize',lambda *a:None)
    monkeypatch.setattr(sys,'argv',['run_deployment.py','--execution','cloud','--profile','D','--focus-issue','2'])
    d.main()
    cmd=calls[0]
    assert cmd[cmd.index('--issues')+1:cmd.index('--seeds')]==['2']
    assert cmd[cmd.index('--seeds')+1:cmd.index('--model')]==['11','22','33']
    assert '--coverage' not in cmd and 'v43_' in cmd[cmd.index('--output')+1]
