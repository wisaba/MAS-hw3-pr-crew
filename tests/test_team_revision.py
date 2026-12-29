"""Infrastructure fixtures only; none is a real-model repair result."""
import asyncio,json,subprocess
import pytest
from crew.runner import checked_report

def test_peer_quote_grounding():
    context={'chunks':[{'path':'src/taskflow/a.py','symbol':'f','code':'def f():\n    return 1'}]}
    report={'observations':[{'path':'src/taskflow/a.py','quote':'return 1'}],
            'hypotheses':['an unverified idea'],'boundary_checks':['public contract applies']}
    assert checked_report(report,context)==report
    report['observations'][0]['quote']='invented code'
    with pytest.raises(ValueError,match='not present'):checked_report(report,context)

def test_verified_symbol_alias_is_normalized_without_inventing_evidence():
    context={'chunks':[{'path':'src/taskflow/a.py','symbol':'f','code':'def f():\n    return 1'}]}
    report={'observations':[{'path':'src/taskflow/a.py::Example::f','quote':'return 1'}],
            'hypotheses':['unverified'],'boundary_checks':['public contract']}
    assert checked_report(report,context)['observations'][0]['path']=='src/taskflow/a.py'
    assert report['observations'][0]['path']=='src/taskflow/a.py::Example::f'
    report['observations'][0]['path']='src/taskflow/a.py::unknown'
    with pytest.raises(ValueError,match='not present'):checked_report(report,context)

def test_engineer_seed_is_not_shifted_by_investigator(tmp_path,monkeypatch):
    from crew.model import Model
    from crew.trace import Trace
    seen=[]
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def __iter__(self):
            yield json.dumps({'message':{'content':'{"ok":true}'},'done':True,'done_reason':'stop',
                              'prompt_eval_count':2,'eval_count':2}).encode()
    class Opener:
        def open(self,request,timeout):seen.append(json.loads(request.data));return Response()
    monkeypatch.setattr('urllib.request.build_opener',lambda *args:Opener())
    model=Model(Trace(tmp_path/'trace.jsonl'),'http://127.0.0.1:1/v1','FIXTURE_ONLY',seed=11)
    async def sequence():
        await model.ask('sys','user',role='investigator')
        await model.ask('sys','user',role='engineer')
        await model.ask('sys','user',role='engineer')
    asyncio.run(sequence())
    assert [r['options']['seed'] for r in seen]==[11,11,12]

@pytest.mark.cloud_sandbox
def test_failed_team_candidate_restores_source_and_discards_peer_report(tmp_path,monkeypatch):
    root=tmp_path/'repo';(root/'src/taskflow').mkdir(parents=True);(root/'tests').mkdir()
    (root/'src/taskflow/__init__.py').write_text('')
    (root/'src/taskflow/a.py').write_text('def alpha():\n    return 1\n')
    (root/'tests/test_a.py').write_text('from taskflow.a import alpha\ndef test_a():\n    assert alpha()==3\n')
    for args in [['init','-b','main'],['config','user.name','Unit Fixture'],['config','user.email','fixture@example.invalid'],['add','.'],['commit','-m','fixture']]:
        subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
    import crew.runner as runner
    inputs=[]
    class FixtureModel:
        def __init__(self,*args,**kwargs):self.spent=self.calls=self.engineer_calls=0
        async def ask(self,system,user,role='engineer'):
            self.calls+=1
            if role=='investigator':
                return {'observations':[{'path':'src/taskflow/a.py','quote':'return 1'}],
                        'hypotheses':['UNVERIFIED_PEER_SENTINEL'],'boundary_checks':['satisfy public assertion']}
            self.engineer_calls+=1;inputs.append(user)
            return {'hypothesis':'fixture control flow only','targets':['src/taskflow/a.py'],
                    'edits':[{'path':'src/taskflow/a.py','old':'return 1','new':f'return {self.engineer_calls+1}'}],
                    'regression_test':None}
    monkeypatch.setattr(runner,'Model',FixtureModel);monkeypatch.setenv('CREW_CLOUD_ACK','1')
    result=asyncio.run(runner.repair(root,'alpha public contract',tmp_path/'run','http://127.0.0.1:1/v1',
                                   'FIXTURE_ONLY',team=True,rounds=3,profile='C'))
    assert result['public_pass'] and result['rework_count']==1 and result['rollback_count']==1
    assert 'UNVERIFIED_PEER_SENTINEL' in inputs[0] and 'UNVERIFIED_PEER_SENTINEL' not in inputs[1]
    assert '"source_restored": true' in inputs[1]
    assert (root/'src/taskflow/a.py').read_text()=='def alpha():\n    return 3\n'
    events=[json.loads(line) for line in (tmp_path/'run/events.jsonl').read_text().splitlines()]
    assert any(e['kind']=='peer_report_invalidated' for e in events)
